"""Linux SSH forced command. List sealed backups or export one ciphertext, never plaintext."""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import signal
import stat
import sys
from datetime import datetime

INCOMING = "/var/lib/everything-vault/incoming"
MAX_BYTES = 1 << 30
LIMITS = {"sqlite3": MAX_BYTES, "system": 512 << 20, "runtime": 4 << 30}
LISTS = {"list": "sqlite3", "list-system": "system", "list-runtime": "runtime"}
TIMEOUT = 3600
MAX_NAMES = 3650
BLOCK = 256 * 1024
MAGIC = b"age-encryption.org/v1\n"
NAME = re.compile(r"everything-([0-9]{8}T[0-9]{6}Z)-([a-f0-9]{64})\.(sqlite3|system|runtime)\.age")


class Rejected(Exception):
    pass


def _parse(name):
    match = NAME.fullmatch(name)
    if match:
        try:
            datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
        except ValueError:
            return None
        return match[2], match[3]
    return None


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _names(directory, kind):
    with os.scandir(directory) as entries:
        for entry in entries:
            parsed = _parse(entry.name)
            if not parsed or parsed[1] != kind:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if _regular(info):
                yield entry.name


def _blocks(source, remaining):
    # Keep each pass bounded even if someone changes the file while it is open.
    while remaining:
        data = source.read(min(BLOCK, remaining))
        if not data:
            raise Rejected
        remaining -= len(data)
        yield data


def _get(directory, name, expected, kind, output):
    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not _regular(before):
        raise Rejected
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=directory)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not _regular(info) or not os.path.samestat(before, info):
            raise Rejected
        if not len(MAGIC) < info.st_size <= LIMITS[kind] or source.read(len(MAGIC)) != MAGIC:
            raise Rejected
        # Reject incomplete or corrupted backups before emitting even a prefix.
        digest = hashlib.sha256(MAGIC)
        for block in _blocks(source, info.st_size - len(MAGIC)):
            digest.update(block)
        after = os.fstat(fd)
        if digest.hexdigest() != expected or not _regular(after) or after.st_size != info.st_size:
            raise Rejected
        source.seek(0)
        for block in _blocks(source, info.st_size):
            output.write(block)


def export(command, output):
    name = command.removeprefix("get ")
    parsed = _parse(name) if command.startswith("get ") else None
    if command not in LISTS and parsed is None:
        raise Rejected
    directory = os.open(INCOMING, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if parsed is None:
            # The fixed-width UTC timestamp sorts lexically, newest first.
            result = {"ok": True, "names": heapq.nlargest(MAX_NAMES, _names(directory, LISTS[command]))}
            output.write(json.dumps(result, separators=(",", ":")).encode("ascii") + b"\n")
        else:
            _get(directory, name, *parsed, output)
    finally:
        os.close(directory)


def main():
    try:
        export(os.environ.get("SSH_ORIGINAL_COMMAND", ""), sys.stdout.buffer)
        sys.stdout.buffer.flush()
    except (OSError, Rejected, ValueError, KeyboardInterrupt):
        print("unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Also bound a stalled SSH consumer during the second, streaming pass.
    signal.alarm(TIMEOUT)
    raise SystemExit(main())
