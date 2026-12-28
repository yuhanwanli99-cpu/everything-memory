"""Restricted persistent SSH protocol. Runs as an unprivileged replica user."""

from __future__ import annotations

import io
import json
import os
import signal
import sys
import time
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from . import ha_lease, ha_replica, ha_vote
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ha_lease
    import ha_replica
    import ha_vote

HOME = Path("/var/lib/everything-ha")
MAX_WIRE = 128 * 1024 * 1024
HEAD = 4096


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def require(ok):
    if not ok:
        raise ValueError("invalid_ha_request")


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, doc, mode=0o600, *, durable=False):
    import tempfile

    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(doc, output, separators=(",", ":"), allow_nan=False)
            output.flush()
            os.fchmod(output.fileno(), mode)
            if durable:
                os.fsync(output.fileno())
        os.replace(name, path)
        if durable:
            sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def exclusive(folder):
    import fcntl

    fd = os.open(folder / "copy.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class Receiver:
    def __init__(self, folder=HOME):
        self.folder = folder
        self.lease = ha_lease.Lease(folder)
        self.db = folder / "standby.sqlite3"
        self.pulse = folder / "replicated.json"
        self.cached = None
        self.validated = 0
        self.meta = None

    def inspect(self, *, force=False):
        try:
            st = self.db.lstat()
            key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if force or self.cached != key or now() - self.validated >= 60:
                self.meta = ha_replica.inspect(self.db)
                self.cached = key
                self.validated = now()
            return self.meta
        except (OSError, ha_replica.ReplicaError):
            self.cached = self.meta = None
            return None

    def recently_synced(self, sha=None, max_age=8):
        try:
            pulse = json.loads(self.pulse.read_bytes())
            return (
                isinstance(pulse["sha"], str)
                and len(pulse["sha"]) == 64
                and (sha is None or pulse["sha"] == sha)
                and type(pulse["clock"]) in (int, float)
                and 0 <= now() - pulse["clock"] <= max_age
                and pulse["boot"] == Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            )
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return False

    def request(self, client, msg, payload):
        op = msg["op"]
        if client == "lease":
            if op == "negotiate":
                require(set(msg) == {"op", "healthy", "revision", "assist"} and not payload)
                p = ha_vote.pulse("standby")
                observed = p["session"] if p and p.get("ready", True) else ""
                result = self.lease.negotiate(
                    msg["healthy"],
                    msg["revision"],
                    msg["assist"],
                    observed,
                    drain=msg["healthy"] is True or self.recently_synced(),
                )
                return dict(result, visible=bool(observed and observed == msg["assist"]))
            require(op == "renew" and set(msg) == {"op", "healthy"} and not payload)
            return self.lease.renew(
                healthy=msg["healthy"], drain=msg["healthy"] is True or self.recently_synced()
            )
        require(client == "replicate")
        with exclusive(self.folder):
            if self.lease.status()["mode"] == "promoted":
                return {"closed": True}
            info = self.inspect()
            before = info["sha256"] if info else None
            if op == "head":
                require(not payload)
                return {"sha": before}
            require(op in {"put", "ping"})
            if msg["previous"] != before:
                return {"retry": True}
            if op == "put":
                require(payload)
                require(
                    len(payload) >= ha_replica.HEADER.size
                    and ha_replica.HEADER.unpack_from(payload)[-1].hex() == msg["sha"]
                )
                info = ha_replica.receive(io.BytesIO(payload), self.db)
            else:
                require(not payload and info)
            require(info and info["sha256"] == msg["sha"])
            write(
                self.pulse,
                {
                    "clock": now(),
                    "sha": info["sha256"],
                    "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                },
            )
            return {"sha": info["sha256"]}

    def tick(self, app_ready):
        # Freeze the last validated image before electing. No packet can overwrite it afterwards.
        with exclusive(self.folder):
            current = self.lease.status()
            if current["mode"] == "promoted":
                return current
            info = self.inspect(force=current["wait"] == 0)
            fresh = bool(info and self.recently_synced(info["sha256"], 25))
            # A broken replication link alone is never a reason to discard newer
            # data on a healthy, reachable writer. Report lag and let it retry.
            p = ha_vote.pulse("standby")
            result = self.lease.tick(
                snapshot_ok=bool(info), app_ready=app_ready, retired=p["retired"] if p else ""
            )
            result["witness_seen"] = bool(p)
            result["fresh"] = fresh
            return result


def main():
    os.umask(0o077)
    command = os.getenv("SSH_ORIGINAL_COMMAND")
    if os.geteuid() == 0 or command not in ("lease", "replicate"):
        return 1
    source = sys.stdin.buffer
    server = Receiver()
    try:
        while True:
            signal.alarm(120)
            line = source.readline(HEAD + 1)
            if not line:
                return 0
            require(len(line) <= HEAD and line.endswith(b"\n"))
            msg = json.loads(line)
            size = msg.pop("n")
            require(type(size) is int and 0 <= size <= (MAX_WIRE if command == "replicate" else 0))
            payload = source.read(size)
            require(len(payload) == size)
            answer = server.request(command, msg, payload)
            print(json.dumps(answer, separators=(",", ":")), flush=True)
    except Exception:  # noqa: BLE001 - never emit diagnostics on the data channel
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
