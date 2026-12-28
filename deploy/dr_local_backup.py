"""Provision loopback-only uploads after a successful Debian vault takeover."""

from __future__ import annotations

import base64
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

DIRECTORY = Path("/etc/everything-backup")
VAULT = Path("/var/lib/everything-vault")
HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")
RUNTIME = Path("/run")
COMMENT = b"everything-dr-local-uploader"
OPTIONS = (
    b'from="127.0.0.1",restrict,command="/usr/bin/python3 -I /opt/everything-vault/backup_receiver.py" '
)
SSH_CONFIG = b"""Host everything-vault
    HostName 127.0.0.1
    User everything-vault
    AddressFamily inet
    HostKeyAlgorithms ssh-ed25519
    IdentityFile /run/credentials/everything-backup.service/ssh.key
    UserKnownHostsFile /etc/everything-backup/known_hosts
    GlobalKnownHostsFile /dev/null
    UpdateHostKeys no
    IdentitiesOnly yes
    IdentityAgent none
    PreferredAuthentications publickey
    StrictHostKeyChecking yes
    BatchMode yes
    ClearAllForwardings yes
    RequestTTY no
    ConnectTimeout 15
    ServerAliveInterval 20
    ServerAliveCountMax 3
"""


class LocalBackupError(RuntimeError):
    """Static codes only. Never report command output, credentials or public keys."""


def _ids():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise LocalBackupError("local_backup_requires_root")
    import grp
    import pwd

    return grp.getgrnam("everything").gr_gid, pwd.getpwnam("everything-vault").pw_uid


def _public(raw):
    parts = raw.rstrip(b"\r\n").split(None, 2)
    if len(parts) < 2 or parts[0] != b"ssh-ed25519" or b"\n" in raw.rstrip(b"\r\n"):
        raise LocalBackupError("local_backup_invalid_public_key")
    decoded = base64.b64decode(parts[1], validate=True)
    if len(decoded) != 51 or not decoded.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise LocalBackupError("local_backup_invalid_public_key")
    return b"ssh-ed25519 " + parts[1]


@contextmanager
def _authorization(vault_uid):
    import fcntl

    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    home = os.open(VAULT, flags)
    try:
        ssh = os.open(".ssh", flags, dir_fd=home)
    finally:
        os.close(home)
    try:
        flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open("authorized_keys", flags, dir_fd=ssh)
    finally:
        os.close(ssh)
    with os.fdopen(fd, "r+b", buffering=0) as handle:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid not in (0, vault_uid)
            or info.st_mode & 0o022
            or info.st_size > 1 << 20
        ):
            raise LocalBackupError("local_backup_unsafe_authorization")
        yield handle


def _keypair():
    # Only the encrypted credential and the public half leave the private tmpfs workspace.
    with tempfile.TemporaryDirectory(dir=RUNTIME, prefix=".everything-uploader-") as folder:
        key = Path(folder) / "id_ed25519"
        options = {
            "stdin": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "cwd": folder,
            "env": {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TMPDIR": folder},
            "timeout": 30,
        }
        subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                COMMENT.decode(),
                "-f",
                str(key),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            **options,
        )
        public = _public(key.with_suffix(".pub").read_bytes()) + b" " + COMMENT + b"\n"
        encrypted = subprocess.run(
            ["/usr/bin/systemd-creds", "encrypt", "--with-key=host", "--name=ssh.key", str(key), "-"],
            check=True,
            stdout=subprocess.PIPE,
            **options,
        ).stdout
        if not encrypted.strip():
            raise LocalBackupError("local_backup_empty_credential")
        return public, encrypted


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(public_files, gid):
    public, credential = _keypair()
    files = {**public_files, "uploader.pub": public, "ssh.cred": credential}
    with tempfile.TemporaryDirectory(dir=DIRECTORY.parent, prefix=".everything-backup-") as folder:
        stage = Path(folder)
        for name, data in files.items():
            secret = name == "ssh.cred"
            with (stage / name).open("xb") as target:
                target.write(data)
                target.flush()
                os.fchown(target.fileno(), 0, 0 if secret else gid)
                os.fchmod(target.fileno(), 0o600 if secret else 0o640)
                os.fsync(target.fileno())
        os.chown(stage, 0, gid)
        os.chmod(stage, 0o750)
        _sync_directory(stage)
        stage.rename(DIRECTORY)
        _sync_directory(DIRECTORY.parent)


def _verify(path, gid, mode):
    info = os.lstat(path)
    if mode == 0o750:
        valid = stat.S_ISDIR(info.st_mode)
    else:
        valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 65536
    if not valid or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, gid, mode):
        raise LocalBackupError("local_backup_unsafe_configuration")


def _installed_key(public_files, gid):
    _verify(DIRECTORY, gid, 0o750)
    _verify(DIRECTORY / "ssh.cred", 0, 0o600)
    for name, data in public_files.items():
        path = DIRECTORY / name
        _verify(path, gid, 0o640)
        if path.read_bytes() != data:
            raise LocalBackupError("local_backup_configuration_conflict")
    path = DIRECTORY / "uploader.pub"
    _verify(path, gid, 0o640)
    raw = path.read_bytes()
    if raw != _public(raw) + b" " + COMMENT + b"\n":
        raise LocalBackupError("local_backup_unknown_uploader")
    return raw


def _authorize(handle, existing, public):
    line = OPTIONS + public
    head, _, tail = existing.rpartition(b"\n")
    # A power loss or short write can leave the append partially complete.
    partial = bool(tail and line.startswith(tail))
    previous = head if partial else existing
    blob = public.split()[1]
    found = [row for row in previous.splitlines() if COMMENT in row or blob in row]
    if found:
        if found != [line.rstrip()] or partial:
            raise LocalBackupError("local_backup_authorization_conflict")
        return
    remaining = line[len(tail) :] if partial else (b"\n" if tail else b"") + line
    while remaining:
        written = handle.write(remaining)
        if not written:
            raise LocalBackupError("local_backup_authorization_write")
        remaining = remaining[written:]
    os.fsync(handle.fileno())


def setup_local_backup(recipient: bytes) -> None:
    """Install a fresh local uploader once. Retry safely after an interrupted takeover."""
    if not isinstance(recipient, bytes) or not re.fullmatch(
        rb"age1[ac-hj-np-z02-9]{58}(?:\r?\n)?", recipient
    ):
        raise LocalBackupError("local_backup_invalid_recipient")
    try:
        gid, vault_uid = _ids()
        files = {
            "ssh_config": SSH_CONFIG,
            "known_hosts": b"127.0.0.1 " + _public(HOST_KEY.read_bytes()) + b"\n",
            "recipient.txt": recipient.rstrip(b"\r\n") + b"\n",
        }
        with _authorization(vault_uid) as handle:
            existing = handle.read((1 << 20) + 1)
            if (
                len(existing) > 1 << 20
                or len(re.findall(rb"(?:^|,)restrict(?:,| )", existing, re.MULTILINE)) < 2
            ):
                raise LocalBackupError("local_backup_missing_authorizations")
            if not DIRECTORY.exists() and not DIRECTORY.is_symlink():
                if COMMENT in existing:
                    raise LocalBackupError("local_backup_missing_configuration")
                _publish(files, gid)
            _authorize(handle, existing, _installed_key(files, gid))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise LocalBackupError("local_backup_setup_failed") from None
