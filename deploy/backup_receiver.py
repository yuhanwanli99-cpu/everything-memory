"""Linux SSH forced command for uploads and a boolean runtime integrity check.

The administrator creates the private incoming directory. No command can
return backup contents or list names. The export key uses a separate script.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import select
import signal
import stat
import sys
import time
from contextlib import contextmanager
from datetime import datetime

INCOMING = "/var/lib/everything-vault/incoming"
MAX_BYTES = 1 << 30
RUNTIME_BYTES = 4 << 30
KINDS = {
    "put": ("sqlite3", MAX_BYTES),
    "put-runtime": ("runtime", RUNTIME_BYTES),
    "put-system": ("system", 512 << 20),
}
RESERVE = 2 << 30
TIMEOUT = 3600
BLOCK = 256 * 1024
MAGIC = b"age-encryption.org/v1\n"
COMMAND = re.compile(r"(put|put-runtime|put-system|has-runtime) ([0-9a-f]{64}) ([1-9][0-9]{0,9})")
RUNTIME = re.compile(r"everything-([0-9]{8}T[0-9]{6}Z)-([0-9a-f]{64})\.runtime\.age")


class Rejected(Exception):
    """Only constant diagnostic codes may be returned to the SSH client."""


@contextmanager
def _locked_directory():
    import fcntl

    directory = os.open(INCOMING, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("busy") from None
        yield directory
    finally:
        os.close(directory)


def _read(fd, limit, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
        raise Rejected("timeout")
    return os.read(fd, limit)


def _copy(fd, output, size, expected):
    deadline = time.monotonic() + TIMEOUT
    digest = hashlib.sha256()
    received = 0
    while True:
        # Also require EOF after the declared bytes. A sender cannot hold the
        # lock indefinitely by withholding EOF or sending one byte per minute.
        block = _read(fd, min(BLOCK, size - received + 1), deadline)
        if not block:
            break
        if received + len(block) > size:
            raise Rejected("length")
        if received < len(MAGIC):
            prefix = block[: len(MAGIC) - received]
            if not MAGIC.startswith(prefix, received):
                raise Rejected("age_header")
        output.write(block)
        digest.update(block)
        received += len(block)
    if received != size:
        raise Rejected("length")
    if digest.hexdigest() != expected:
        raise Rejected("digest")
    output.flush()
    os.fsync(output.fileno())


def _utc_stamp():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _available(directory):
    stats = os.fstatvfs(directory)
    return stats.f_bavail * stats.f_frsize


def _runtime_matches(directory, name, expected, size, deadline):
    def suitable(info):
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size

    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not suitable(before):
        return False
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as source:
        opened = os.fstat(fd)
        if not suitable(opened) or not os.path.samestat(before, opened):
            return False
        if source.read(len(MAGIC)) != MAGIC:
            return False
        digest = hashlib.sha256(MAGIC)
        remaining = size - len(MAGIC)
        while remaining:
            if time.monotonic() >= deadline:
                raise Rejected("timeout")
            block = source.read(min(BLOCK, remaining))
            if not block:
                return False
            remaining -= len(block)
            digest.update(block)
        current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        return (
            digest.hexdigest() == expected
            and suitable(current)
            and os.path.samestat(opened, current)
            and current.st_mtime_ns == opened.st_mtime_ns
        )


def _has_runtime(expected, size):
    if not len(MAGIC) < size <= RUNTIME_BYTES:
        return False
    deadline = time.monotonic() + TIMEOUT
    with _locked_directory() as directory, os.scandir(directory) as entries:
        for entry in entries:
            if time.monotonic() >= deadline:
                raise Rejected("timeout")
            match = RUNTIME.fullmatch(entry.name)
            if not match or match[2] != expected:
                continue
            try:
                datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
                if _runtime_matches(directory, entry.name, expected, size, deadline):
                    return True
            except (ValueError, FileNotFoundError):
                continue
    return False


def receive(command: str, fd: int):
    match = COMMAND.fullmatch(command)
    if not match:
        raise Rejected("command")
    action, expected, count = match.groups()
    size = int(count)
    if action == "has-runtime":
        return {"ok": _has_runtime(expected, size)}
    kind, limit = KINDS[action]
    if not len(MAGIC) < size <= limit:
        raise Rejected("size")

    with _locked_directory() as directory:
        if _available(directory) < size + RESERVE:
            raise Rejected("space")
        part = ".upload-" + secrets.token_hex(16) + ".part"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        temporary = os.open(part, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(temporary, "wb") as output:
                _copy(fd, output, size, expected)
            name = f"everything-{_utc_stamp()}-{expected}.{kind}.age"
            try:
                # linkat publishes a verified inode or fails if the name is taken.
                os.link(part, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                raise Rejected("exists") from None
        finally:
            # O_EXCL succeeded. This process only unlinks its own staging name.
            os.unlink(part, dir_fd=directory)
        os.fsync(directory)
    return {"ok": True, "name": name, "sha256": expected, "bytes": size}


def _interrupted(_signum, _frame):
    raise Rejected("interrupted")


def main():
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        result = receive(command, sys.stdin.fileno())
    except (Rejected, OSError, KeyboardInterrupt, ImportError) as exc:
        if command.startswith("has-runtime ") and COMMAND.fullmatch(command):
            # A failed check must not expose the directory or its lock status.
            print('{"ok":false}', flush=True)
        else:
            print(str(exc) if isinstance(exc, Rejected) else "unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    for signum in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(signum, _interrupted)
    raise SystemExit(main())
