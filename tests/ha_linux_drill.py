"""Run with python3 -IB beside ha_lease.py. Real clocks and locks, temporary state only."""

from __future__ import annotations

import importlib.util
import json
import multiprocessing
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

STEP = "init"
READY = {"snapshot_ok": True, "app_ready": True}


def require(ok):
    if not ok:
        raise RuntimeError("drill_failed")


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def wait_until(deadline):
    while (left := deadline - now()) > 0:
        time.sleep(min(0.5, left))


def load(directory):
    # Isolated mode omits the script directory from sys.path. Pin the one sibling.
    sys.dont_write_bytecode = True
    path = Path(__file__).resolve().with_name("ha_lease.py")
    require(path.is_file() and not path.is_symlink())
    spec = importlib.util.spec_from_file_location("ha_lease", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(module.TTL == 40 and module.WINDOW == 70)
    return module.Lease(directory)


def worker(directory, action, channel, deadline):
    import fcntl

    try:
        lease = load(directory)
        if action == "lock":
            with (directory / "lease.lock").open("r+b") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    channel.send(("blocked", now()))
                else:
                    raise RuntimeError("lock_not_held")
            result = lease.renew()
        elif action == "primary":
            # Only this final grant starts the timed outage. No further renewal is sent.
            start = now()
            permit = lease.renew()
            end = now()
            require(permit["granted"] and permit["ttl"] == 40)
            channel.send(("renewed", start, end))
            wait_until(start + permit["ttl"])
            result = "expired"
        elif action == "elect":
            channel.send(("ready",))
            wait_until(deadline)
            result = lease.tick(**READY)
        elif action == "restart":
            require(lease.restart()["mode"] == "promoted")
            require(lease.standby()["mode"] == "promoted")
            result = lease.renew()
        else:
            require(action == "stale")
            result = lease.renew()
        channel.send(("result", now(), result))
    except Exception:  # noqa: BLE001 - no paths or tracebacks on the output stream
        channel.send(("error",))
    finally:
        channel.close()


@contextmanager
def child(directory, action, deadline=0):
    # spawn ensures children do not inherit the parent's flock or in-memory lease state.
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    process = ctx.Process(target=worker, args=(directory, action, writer, deadline))
    process.start()
    writer.close()
    try:
        yield reader
        process.join(5)
        require(process.exitcode == 0)
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        reader.close()
        process.close()


def read(channel, expected, timeout=8):
    require(channel.poll(timeout))
    event = channel.recv()
    require(event[0] == expected)
    return event[1:]


def drill(directory):
    import fcntl

    global STEP
    STEP = "standby"
    lease = load(directory)
    require(lease.standby()["mode"] == "standby")
    STEP = "flock"
    with (directory / "lease.lock").open("r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with child(directory, "lock") as blocked:
            (attempt,) = read(blocked, "blocked")
            require(not blocked.poll(0.35))
            unlocked = now()
            fcntl.flock(lock, fcntl.LOCK_UN)
            completed, first = read(blocked, "result")
            require(completed >= unlocked and first["granted"])

    STEP = "renew"
    with child(directory, "primary") as primary:
        start, granted = read(primary, "renewed")
        require(lease.tick(**READY)["stage"] == "leased")
        STEP = "expiry"
        wait_until(start + 39.5)
        require(lease.tick(**READY)["stage"] == "leased")
        expired, outcome = read(primary, "result")
        require(outcome == "expired" and expired - start >= 40)
        wait_until(granted + 40)
        grace = lease.tick(**READY)
        observed = now()
        require(grace["stage"] == "grace" and not grace["remaining"] and grace["renew_allowed"])
        require(not grace["promote"] and not grace["can_promote"])

    STEP = "fencing_window"
    deadline = granted + 70
    with child(directory, "elect", deadline) as left, child(directory, "elect", deadline) as right:
        read(left, "ready")
        read(right, "ready")
        wait_until(start + 69.5)
        barrier = lease.tick(**READY)
        require(barrier["stage"] == "grace" and barrier["wait"] >= 1)
        STEP = "election"
        votes = [read(channel, "result") for channel in (left, right)]
        require(all(state["mode"] == "promoted" for _, state in votes))
        winners = [stamp for stamp, state in votes if state["promote"]]
        require(len(winners) == 1 and winners[0] - start >= 70)

    for STEP in ("stale", "restart"):
        with child(directory, STEP) as reader:
            _, result = read(reader, "result")
            require(result["mode"] == "promoted" and not result["renew_allowed"])
            require(not result["granted"] and result["ttl"] == 0)
    return {
        "ok": True,
        "flock_blocked_s": round(completed - attempt, 3),
        "primary_deadline_s": round(expired - start, 3),
        "witness_expiry_s": round(observed - start, 3),
        "promotion_s": round(winners[0] - start, 3),
        "election_winners": len(winners),
        "old_primary_denied": True,
        "promoted_after_arbiter_restart": True,
    }


def main():
    try:
        require(sys.platform == "linux" and len(sys.argv) == 1)
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="everything-ha-drill-", dir="/var/tmp") as folder:
            result = drill(Path(folder))
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - only static phase names leave the drill
        print(json.dumps({"ok": False, "step": STEP}), flush=True)
        return 1
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
