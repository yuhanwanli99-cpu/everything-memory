"""Persistent encrypted streams. Requests are serialized with no transparent retransmit."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from . import ha_replica
    from .ha_wire import HEAD, MAX_WIRE, now, require, write
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ha_replica
    from ha_wire import HEAD, MAX_WIRE, now, require, write

DB = Path("/var/lib/everything/personal.sqlite3")
CACHE = Path("/var/lib/everything-replica")
ACK = Path("/run/everything-replica/ack.json")


def expired(*_):
    raise TimeoutError()


class Transport:
    def __init__(self, mode):
        require(mode in ("lease", "replicate"))
        self.mode = mode
        self.child = None

    def close(self):
        child, self.child = self.child, None
        if child:
            child.kill()
            child.wait(timeout=1)
            child.stdin.close()
            child.stdout.close()

    def call(self, msg, blob=b""):
        require(len(blob) <= MAX_WIRE)
        signal.signal(signal.SIGALRM, expired)
        signal.alarm(6 if self.mode == "lease" else 90)
        try:
            if self.child is None:
                key = str(Path(os.environ["CREDENTIALS_DIRECTORY"]) / "ha.key")
                self.child = subprocess.Popen(
                    [
                        "/usr/bin/ssh",
                        "-T",
                        "-F",
                        "/etc/everything-ha/ssh_config",
                        "-i",
                        key,
                        "ha-replica",
                        self.mode,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                )
            child = self.child
            child.stdin.write(json.dumps(dict(msg, n=len(blob))).encode("ascii") + b"\n")
            if blob:
                child.stdin.write(blob)
            child.stdin.flush()
            line = child.stdout.readline(HEAD + 1)
            require(len(line) <= HEAD and line.endswith(b"\n"))
            reply = json.loads(line)
            require(isinstance(reply, dict))
            return reply
        except Exception:
            signal.alarm(0)
            self.close()
            raise
        finally:
            signal.alarm(0)


def watch(source, client, ack=ACK, pause=time.sleep):
    response = client.call({"op": "head"})
    if response.get("closed"):
        return
    remote = response["sha"]
    due = 0
    metadata = {}
    while True:
        checked = now()
        if due and not source.changed():
            if checked < due:
                pause(0.25)
                continue
            msg = {"op": "ping", "previous": remote, "sha": remote}
            data = b""
        else:
            info = source.prepare(remote)
            require(info["bytes"] <= MAX_WIRE)
            data = info["path"].read_bytes()
            msg = {"op": "put", "previous": remote, "sha": info["sha256"]}
            metadata = {
                "update": checked,
                "transfer": info["mode"],
                "bytes": len(data),
                "db_bytes": info["db_bytes"],
            }
        result = client.call(msg, data)
        if result.get("closed"):
            return
        require(result.get("sha") == msg["sha"])
        remote = msg["sha"]
        done = now()
        # A ping after a concurrent commit must not acknowledge that commit.
        if not source.changed():
            write(
                ack,
                dict(metadata, checked=checked, sha=remote, latency_ms=round((done - checked) * 1000)),
                0o644,
            )
            due = done + 1
            pause(0.25)
        else:
            due = 0


def main():
    client = Transport("replicate")
    delay = 1
    while True:
        try:
            with ha_replica.Source(DB, CACHE) as source:
                watch(source, client)
                print("standby promoted, synchronization sealed", flush=True)
                return 0
        except Exception as exc:  # noqa: BLE001
            print("replication retry", type(exc).__name__, flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 10)
        finally:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
