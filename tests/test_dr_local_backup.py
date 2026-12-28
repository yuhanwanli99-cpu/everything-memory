"""Isolated takeover setup tests. Never invoke a key tool or inspect the host's account files."""

import base64
import os
import re
import stat
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import dr_local_backup as local

RECIPIENT = b"age1" + b"a" * 58
PRIVATE = b"synthetic temporary key never print"
CREDENTIAL = b"synthetic encrypted credential"
GROUP = 4191
VAULT_UID = 4192
EXISTING = (
    b'# Preserve all bytes\nfrom="192.0.2.1",restrict,command="original upload" ssh-ed25519 one\n'
    b'restrict,command="original export" ssh-ed25519 two\n'
)


def ed25519(byte):
    return b"ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + byte * 32)


PUBLIC = ed25519(b"a") + b" everything-dr-local-uploader\n"
HOST = ed25519(b"b")
LOCAL = (
    b'from="127.0.0.1",restrict,command="/usr/bin/python3 -I '
    b'/opt/everything-vault/backup_receiver.py" ' + PUBLIC
)


@pytest.fixture
def machine(tmp_path, monkeypatch, capsys):
    etc, runtime = tmp_path / "etc", tmp_path / "run"
    etc.mkdir()
    runtime.mkdir()
    config = etc / "everything-backup"
    auth = tmp_path / "synthetic-authorized-keys"
    auth.write_bytes(EXISTING)
    host = etc / "host.pub"
    host.write_bytes(HOST + b" host comment\n")
    monkeypatch.setattr(local, "DIRECTORY", config)
    monkeypatch.setattr(local, "RUNTIME", runtime)
    monkeypatch.setattr(local, "HOST_KEY", host)
    monkeypatch.setattr(local, "_ids", lambda: (GROUP, VAULT_UID))
    monkeypatch.setattr(local, "_sync_directory", Mock())
    monkeypatch.setattr(local, "_authorization", lambda uid: auth.open("r+b", buffering=0))
    metadata = {}

    def owner(target, uid, gid):
        metadata[os.stat(target).st_ino] = (uid, gid, None)

    def mode(target, bits):
        inode = os.stat(target).st_ino
        metadata[inode] = (*metadata[inode][:2], bits)

    def lstat(path):
        info = path.lstat()
        uid, gid, bits = metadata.get(info.st_ino, (-1, -1, 0))
        return SimpleNamespace(
            st_uid=uid,
            st_gid=gid,
            st_mode=stat.S_IFMT(info.st_mode) | bits,
            st_nlink=info.st_nlink,
            st_size=info.st_size,
        )

    platform = SimpleNamespace(
        chown=owner, fchown=owner, chmod=mode, fchmod=mode, lstat=lstat, fsync=os.fsync
    )
    monkeypatch.setattr(local, "os", platform)

    def command(args, *, check, stderr, stdin, stdout, cwd, env, timeout):
        assert check and stdin == stderr == subprocess.DEVNULL and 0 < timeout <= 60
        assert Path(cwd).parent == runtime and env["TMPDIR"] == cwd
        key = Path(cwd) / "id_ed25519"
        if args[0] == "/usr/bin/ssh-keygen":
            assert args[1:] == [
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                "everything-dr-local-uploader",
                "-f",
                str(key),
            ]
            assert stdout == subprocess.DEVNULL
            key.write_bytes(PRIVATE)
            key.with_suffix(".pub").write_bytes(PUBLIC)
            return None
        assert args == [
            "/usr/bin/systemd-creds",
            "encrypt",
            "--with-key=host",
            "--name=ssh.key",
            str(key),
            "-",
        ]
        assert stdout == subprocess.PIPE and key.read_bytes() == PRIVATE
        return SimpleNamespace(stdout=CREDENTIAL)

    calls = Mock(side_effect=command)
    monkeypatch.setattr(local.subprocess, "run", calls)
    yield SimpleNamespace(
        auth=auth, host=host, config=config, runtime=runtime, calls=calls, metadata=metadata
    )
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
    assert not list(runtime.iterdir())


def test_fresh_upload_key_has_local_scope_and_exact_permissions(machine):
    before = machine.auth.stat()
    local.setup_local_backup(RECIPIENT + b"\r\n")
    after = machine.auth.stat()
    assert (before.st_mode, before.st_ino) == (after.st_mode, after.st_ino)
    assert machine.auth.read_bytes() == EXISTING + LOCAL
    template = Path(local.__file__).with_name("backup_ssh_config").read_text(encoding="ascii")
    loopback = re.sub(r"HostName \S+", "HostName 127.0.0.1", template).encode()
    expected = {
        "ssh_config": loopback,
        "uploader.pub": PUBLIC,
        "recipient.txt": RECIPIENT + b"\n",
        "known_hosts": b"127.0.0.1 " + HOST + b"\n",
        "ssh.cred": CREDENTIAL,
    }
    assert {item.name: item.read_bytes() for item in machine.config.iterdir()} == expected
    assert machine.metadata[machine.config.stat().st_ino] == (0, GROUP, 0o750)
    for path in machine.config.iterdir():
        desired = (0, 0, 0o600) if path.name == "ssh.cred" else (0, GROUP, 0o640)
        assert machine.metadata[path.stat().st_ino] == desired
    local.setup_local_backup(RECIPIENT)
    assert machine.auth.read_bytes() == EXISTING + LOCAL
    assert machine.calls.call_count == 2


@pytest.mark.parametrize("prefix", [b"", LOCAL[:5], LOCAL[:80], LOCAL[:-1], LOCAL])
def test_resume_publication_or_short_append_does_not_rotate_key(machine, monkeypatch, prefix):
    with monkeypatch.context() as patch:
        patch.setattr(local, "_authorize", Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            local.setup_local_backup(RECIPIENT)
    assert machine.auth.read_bytes() == EXISTING
    machine.auth.write_bytes(EXISTING + prefix)
    other = machine.config / "unrelated.cred"
    other.write_bytes(b"unrelated")
    local.setup_local_backup(RECIPIENT)
    assert machine.auth.read_bytes() == EXISTING + LOCAL
    assert other.read_bytes() == b"unrelated"
    assert machine.calls.call_count == 2


def test_missing_final_newline_preserves_both_original_keys(machine):
    machine.auth.write_bytes(EXISTING.rstrip())
    local.setup_local_backup(RECIPIENT)
    assert machine.auth.read_bytes() == EXISTING + LOCAL


def test_failed_encryption_cleans_private_workspace_and_never_authorizes(machine):
    command = machine.calls.side_effect

    def fail(args, **kwargs):
        if args[0] == "/usr/bin/systemd-creds":
            raise subprocess.CalledProcessError(1, args, stderr=PRIVATE)
        return command(args, **kwargs)

    machine.calls.side_effect = fail
    with pytest.raises(local.LocalBackupError, match="local_backup_setup_failed") as err:
        local.setup_local_backup(RECIPIENT)
    assert PRIVATE.decode() not in str(err.value)
    assert not machine.config.exists() and not list(machine.runtime.iterdir())
    assert machine.auth.read_bytes() == EXISTING


@pytest.mark.parametrize("bad", [b"", b"age1", RECIPIENT + b"\n" + RECIPIENT, RECIPIENT + b" ", "age1"])
def test_invalid_recipient_rejected_before_any_change(machine, bad):
    with pytest.raises(local.LocalBackupError):
        local.setup_local_backup(bad)
    machine.calls.assert_not_called()
    assert machine.auth.read_bytes() == EXISTING and not machine.config.exists()


@pytest.mark.parametrize("conflict", ["key", "recipient", "host", "permissions", "scope"])
def test_existing_configuration_conflicts_never_overwrite_either_side(machine, conflict):
    local.setup_local_backup(RECIPIENT)
    if conflict == "key":
        (machine.config / "uploader.pub").write_bytes(HOST)
    elif conflict == "recipient":
        (machine.config / "recipient.txt").write_bytes(b"unexpected")
    elif conflict == "host":
        machine.host.write_bytes(ed25519(b"c"))
    elif conflict == "permissions":
        machine.metadata[(machine.config / "ssh.cred").stat().st_ino] = (0, GROUP, 0o640)
    else:
        machine.auth.write_bytes(EXISTING + PUBLIC)
    before = machine.auth.read_bytes()
    with pytest.raises(local.LocalBackupError):
        local.setup_local_backup(RECIPIENT)
    assert machine.auth.read_bytes() == before
    assert machine.calls.call_count == 2


@pytest.mark.parametrize(
    ("mode", "links", "owner", "accepted"),
    [
        (stat.S_IFREG | 0o600, 1, VAULT_UID, True),
        (stat.S_IFREG | 0o644, 1, 0, True),
        (stat.S_IFREG | 0o600, 1, 999, False),
        (stat.S_IFREG | 0o600, 2, VAULT_UID, False),
        (stat.S_IFREG | 0o620, 1, VAULT_UID, False),
        (stat.S_IFLNK | 0o600, 1, VAULT_UID, False),
    ],
)
def test_authorization_open_is_anchored_append_only_and_locked(
    monkeypatch, mode, links, owner, accepted
):
    meta = SimpleNamespace(st_mode=mode, st_nlink=links, st_uid=owner, st_size=len(EXISTING))
    handle = object()
    fs = SimpleNamespace(
        O_DIRECTORY=1,
        O_RDONLY=0,
        O_NOFOLLOW=2,
        O_RDWR=4,
        O_APPEND=8,
        O_NONBLOCK=16,
        open=Mock(side_effect=[30, 31, 32]),
        close=Mock(),
        fstat=Mock(return_value=meta),
        fdopen=Mock(return_value=nullcontext(handle)),
    )
    fcntl = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=Mock())
    monkeypatch.setitem(sys.modules, "fcntl", fcntl)
    monkeypatch.setattr(local, "os", fs)
    if accepted:
        with local._authorization(VAULT_UID) as opened:
            assert opened is handle
    else:
        with pytest.raises(local.LocalBackupError), local._authorization(VAULT_UID):
            pytest.fail("unsafe authorization was writable")
    assert fs.open.call_count == 3
    first, second, third = fs.open.call_args_list
    assert first.args == (local.VAULT, 3)
    assert second.args == (".ssh", 3) and second.kwargs == {"dir_fd": 30}
    assert third.args == ("authorized_keys", 30) and third.kwargs == {"dir_fd": 31}
    fcntl.flock.assert_called_once_with(32, 3)


def test_foreign_directory_or_incomplete_original_keys_are_not_adopted(machine):
    machine.config.mkdir()
    alien = machine.config / "somebody-else"
    alien.write_bytes(b"preserve")
    with pytest.raises(local.LocalBackupError):
        local.setup_local_backup(RECIPIENT)
    assert alien.read_bytes() == b"preserve" and machine.auth.read_bytes() == EXISTING
    machine.auth.write_bytes(EXISTING.splitlines()[-1])
    with pytest.raises(local.LocalBackupError, match="missing_authorizations"):
        local.setup_local_backup(RECIPIENT)
    machine.calls.assert_not_called()
