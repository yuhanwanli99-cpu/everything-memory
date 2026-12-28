"""Small, fixed-command SSH companion endpoint. No DB or service-manager privileges."""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import stat
import sys
import tempfile
import time
from pathlib import Path

FOLDER = Path("/run/everything-witness")
VIEW = Path("/run/everything-ha-standby/term")
PERMIT = Path("/run/everything-ha/permit.json")
IDENTIFIER = re.compile(r"[0-9a-f]{32}")
FRESH = 14
AUX_TTL = 30


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def check(value):
    if not value:
        raise ValueError("invalid_heartbeat")


def read_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1024)
        result = json.loads(stream.read(1025))
    check(isinstance(result, dict))
    return result


def pulse(role):
    """All deadlines are on *this* host. Missing and invalid votes grant no authority."""
    if sys.platform != "linux":
        return None
    try:
        doc = read_file(FOLDER / "pulse")
        check(doc["role"] == role and doc["boot"] == boot())
        check(IDENTIFIER.fullmatch(doc["session"]))
        check(doc["retired"] == "" or IDENTIFIER.fullmatch(doc["retired"]))
        check(doc["session"] != doc["retired"])
        check(type(doc["ready"]) is bool)
        check(doc["ready"] or (role == "standby" and doc["retired"]))
        check(type(doc["start"]) in (int, float) and 0 <= now() - doc["start"] < FRESH)
        return doc
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


def publish(role, start, session, retired, ready=True):
    doc = {
        "role": role,
        "start": start,
        "boot": boot(),
        "session": session,
        "retired": retired,
        "ready": ready,
    }
    fd, name = tempfile.mkstemp(dir=FOLDER)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(doc, output)
            output.flush()
            os.fchmod(output.fileno(), 0o644)
        os.replace(name, FOLDER / "pulse")
    finally:
        Path(name).unlink(missing_ok=True)


def view(role):
    try:
        if role == "standby":
            info = read_file(VIEW)
            check(0 <= now() - info["at"] < FRESH)
            term = info["assist"]
            check(term == "" or IDENTIFIER.fullmatch(term))
            return {"assist": term, "ready": info["ready"] is True}
        info = read_file(PERMIT)
        return {"assist": "", "ready": info["healthy"] is True and 0 < info["until"] - now() <= 41}
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return {"assist": "", "ready": False}


def validate(role, request, nonce, term, start):
    check(set(request) == {"session", "retired", "nonce"})
    check(request["nonce"] == nonce and 0 <= now() - start < 5)
    session, retired = request["session"], request["retired"]
    check(IDENTIFIER.fullmatch(session))
    check(retired == "" or (role == "standby" and retired == term and IDENTIFIER.fullmatch(retired)))
    check(session != retired)
    return session, retired


def main():
    # Only one fixed operation is permitted, using its own Unix identity.
    import pwd

    role = sys.argv[1]
    check(role in ("primary", "standby") and os.geteuid() == pwd.getpwnam("everything-witness").pw_uid)
    check(os.getenv("SSH_ORIGINAL_COMMAND") == "vote")
    os.umask(0o077)
    while True:
        signal.alarm(35)
        line = sys.stdin.buffer.readline(16)
        if not line:
            return
        check(line == b"poll\n")
        start = now()
        nonce = secrets.token_hex(16)
        status = view(role)
        print(json.dumps(dict(status, role=role, nonce=nonce)), flush=True)
        signal.alarm(6)
        data = sys.stdin.buffer.readline(513)
        check(len(data) <= 512 and data.endswith(b"\n"))
        session, retired = validate(role, json.loads(data), nonce, status["assist"], start)
        publish(role, start, session, retired, status["ready"])
        print('{"ok":true}', flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - never expose caller data, paths, or exception text
        raise SystemExit(1) from None
