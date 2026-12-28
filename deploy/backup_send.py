"""Send one verified, age-encrypted SQLite snapshot. Scheduling belongs to systemd."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from tools.snapshot_db import SnapshotError, snapshot

SOURCE = Path("/var/lib/everything/personal.sqlite3")
RUNTIME = Path("/run/everything-backup")
RECIPIENT = Path("/etc/everything-backup/recipient.txt")
SSH_CONFIG = "/etc/everything-backup/ssh_config"
MAX_RECEIPT = 1024


class BackupError(Exception):
    """Only fixed error categories may reach the journal."""


def _interrupt(signum, _frame):
    raise BackupError(
        "snapshot_timeout" if signum == getattr(signal, "SIGALRM", None) else "interrupted"
    )


@contextmanager
def _private_workspace():
    mask = os.umask(0o077)
    old_temp = os.environ.get("SQLITE_TMPDIR")
    handlers = {}
    try:
        if hasattr(signal, "SIGALRM"):
            for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
                handlers[sig] = signal.signal(sig, _interrupt)
        with tempfile.TemporaryDirectory(dir=RUNTIME, prefix="send-") as folder:
            os.environ["SQLITE_TMPDIR"] = folder
            yield Path(folder)
    finally:
        if old_temp is None:
            os.environ.pop("SQLITE_TMPDIR", None)
        else:
            os.environ["SQLITE_TMPDIR"] = old_temp
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        os.umask(mask)


def _snapshot(destination):
    if hasattr(signal, "SIGALRM"):
        signal.alarm(120)
    try:
        report = snapshot(SOURCE, destination)
    except (SnapshotError, sqlite3.Error, OSError):
        raise BackupError("snapshot_failed") from None
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)
    if not report["ok"] or report["wal_bytes"] or report["bytes"] != destination.stat().st_size:
        raise BackupError("snapshot_invalid")
    return report


def _command(stage, args, *, folder, stdin, stdout, timeout):
    try:
        subprocess.run(
            args,
            cwd=folder,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TMPDIR": str(folder)},
            stdin=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
    except subprocess.TimeoutExpired:
        raise BackupError(stage + "_timeout") from None
    except (OSError, subprocess.CalledProcessError):
        raise BackupError(stage + "_failed") from None


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise BackupError("invalid_receipt")
    return result


def _receipt(raw, digest, size):
    line = raw.removesuffix(b"\n")
    if len(raw) > MAX_RECEIPT or b"\n" in line or b"\r" in line:
        raise BackupError("invalid_receipt")
    try:
        reply = json.loads(line.decode("ascii"), object_pairs_hook=_unique_fields)
        if (
            not isinstance(reply, dict)
            or set(reply) != {"ok", "name", "sha256", "bytes"}
            or reply["ok"] is not True
            or reply["sha256"] != digest
            or type(reply["bytes"]) is not int
            or reply["bytes"] != size
            or not isinstance(reply["name"], str)
        ):
            raise BackupError("invalid_receipt")
        match = re.fullmatch(
            r"everything-([0-9]{8}T[0-9]{6}Z)-" + digest + r"\.sqlite3\.age", reply["name"]
        )
        if not match:
            raise BackupError("invalid_receipt")
        datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
    except (ValueError, RecursionError):
        raise BackupError("invalid_receipt") from None
    return reply


def _send(folder):
    # Reject additional recipients, comments, SSH keys and plugins. age checks the checksum.
    with RECIPIENT.open("rb") as recipients:
        if not re.fullmatch(rb"age1[ac-hj-np-z02-9]{58}(?:\r?\n)?", recipients.read(128)):
            raise BackupError("invalid_recipient")
    clear = folder / "snapshot.sqlite3"
    encrypted = folder / "snapshot.sqlite3.age"
    report = _snapshot(clear)
    _command(
        "age",
        ["/usr/bin/age", "-R", str(RECIPIENT), "-o", str(encrypted), str(clear)],
        folder=folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        timeout=120,
    )
    clear.unlink()
    with encrypted.open("rb") as stream, tempfile.TemporaryFile(dir=folder) as output:
        size = os.fstat(stream.fileno()).st_size
        if size <= report["bytes"] or stream.readline(64) != b"age-encryption.org/v1\n":
            raise BackupError("invalid_ciphertext")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        _command(
            "ssh",
            ["/usr/bin/ssh", "-T", "-F", SSH_CONFIG, "everything-vault", "put", digest, str(size)],
            folder=folder,
            stdin=stream,
            stdout=output,
            timeout=300,
        )
        output.seek(0)
        receipt = _receipt(output.read(MAX_RECEIPT + 1), digest, size)
    return {
        **receipt,
        "snapshot_sha256": report["sha256"],
        "rows": report["rows"],
        "summary_status": report["summary_status"],
    }


def main():
    try:
        with _private_workspace() as folder:
            result = _send(folder)
    except Exception as exc:  # noqa: BLE001 - keep raw SQLite, subprocess and file errors out of logs
        category = exc.args[0] if isinstance(exc, BackupError) else "backup_failed"
        print(json.dumps({"ok": False, "error": category}), file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
