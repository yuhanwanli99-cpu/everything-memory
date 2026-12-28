"""Recover a hung listener. Never sign in, respond to QQ, or restart Everything."""

import json
import os
import stat
import subprocess
import time
from pathlib import Path

STATUS = Path("/run/eqqbridge/status.json")
LAST = Path("/run/eqqwatch/last")
BRIDGE = "everything-qq-bridge.service"
CLIENT = "everything-qq-client.service"


def decide(*, now, last, bridge_age, client_age, status_age, heartbeat_age):
    # Service crash and boot are handled by systemd. Respect an operator's stop,
    # login requests, and account changes. Only retry if an active process hangs.
    if bridge_age < 135 or now - last < 900:
        return None
    if status_age > 90:
        return BRIDGE
    if client_age >= 135 and heartbeat_age > 120:
        return CLIENT
    return None


def active_age(unit, now):
    proc = subprocess.run(
        ["/usr/bin/systemctl", "show", unit, "-p", "ActiveState", "-p", "ActiveEnterTimestampMonotonic"],
        capture_output=True,
        text=True,
        check=True,
        timeout=8,
    )
    props = dict(line.split("=", 1) for line in proc.stdout.splitlines())
    if props.get("ActiveState") != "active":
        return -1
    return now - int(props["ActiveEnterTimestampMonotonic"]) / 1_000_000


def ages(wall):
    try:
        fd = os.open(STATUS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                return 0, 0
            data = json.loads(os.read(fd, 4096))
        finally:
            os.close(fd)
        return wall - info.st_mtime, wall - int(data["seen_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return float("inf"), 0


def check():
    start = time.monotonic()
    try:
        last = float(LAST.read_text())
    except (OSError, ValueError):
        last = -1000
    status_age, heartbeat_age = ages(time.time())
    target = decide(
        now=start,
        last=last,
        bridge_age=active_age(BRIDGE, start),
        client_age=active_age(CLIENT, start),
        status_age=status_age,
        heartbeat_age=heartbeat_age,
    )
    if target:
        LAST.write_text(str(start))
        subprocess.run(
            ["/usr/bin/systemctl", "try-restart", "--no-block", target], check=True, timeout=8
        )


if __name__ == "__main__":
    check()
