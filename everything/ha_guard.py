"""Only a leased writer can acknowledge a primary change or send a QQ reply."""

import json
import os
import sqlite3
import time
from pathlib import Path

PERMIT = Path("/run/everything-ha/permit.json")
ACK = Path("/run/everything-replica/ack.json")


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def primary():
    return os.getenv("EVERYTHING_HA_NODE") == "primary"


def _read(path):
    try:
        obj = json.loads(path.read_bytes())
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def permitted(margin=0):
    if not primary():
        return True
    until = _read(PERMIT).get("until")
    return type(until) in (int, float) and margin < until - clock() <= 41


def allow_write():
    if not permitted(2):
        raise sqlite3.OperationalError("write_lease_expired")


def confirmed(timeout=5.0):
    """Wait for a remote fsync from a check which started after the SQLite commit."""
    if not primary():
        return True
    start = clock()
    if _read(PERMIT).get("via") == "pc":
        previous = _read(ACK).get("checked")
        if type(previous) not in (int, float) or not 0 <= start - previous < 8:
            return False
    while permitted(2):
        stamp = _read(ACK).get("checked")
        now = clock()
        if type(stamp) in (int, float):
            if not 0 <= stamp <= now:
                return False
            if start <= stamp:
                return permitted(2)
        if now - start >= timeout:
            break
        time.sleep(0.07)
    return False


def health():
    role = os.getenv("EVERYTHING_HA_NODE")
    if role == "standby":
        return {"role": "promoted", "replica_confirmed": False}
    if not primary():
        return None
    stamp = _read(ACK).get("checked")
    current = clock()
    lag = current - stamp if type(stamp) in (int, float) and 0 <= stamp <= current else None
    permit = _read(PERMIT)
    additional = {}
    if "assisted" in permit:
        additional["witness"] = "online" if permit.get("assisted") else "dual"
        if permit.get("via") == "pc":
            additional["witness"] = "assisting"
    return {
        "role": "primary",
        **additional,
        "lease_valid": permitted(),
        "replica_confirmed": lag is not None and lag < 8,
        "last_check_seconds": round(lag, 2) if lag is not None else None,
    }
