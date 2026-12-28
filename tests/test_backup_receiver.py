"""Disposable encrypted-looking fixtures. No SSH, real snapshots or credentials."""

import hashlib
import json
import os
import re
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import backup_receiver as receiver

PAYLOAD = b"age-encryption.org/v1\nsynthetic-data\r\n\x00\xff" * 8
SHA = hashlib.sha256(PAYLOAD).hexdigest()
PUT = f"put {SHA} {len(PAYLOAD)}"
STAMP = "20261227T013000Z"
NAME = f"everything-{STAMP}-{SHA}.sqlite3.age"
HAS = f"has-runtime {SHA} {len(PAYLOAD)}"
RUNTIME = NAME.replace(".sqlite3.", ".runtime.")


def _windows_shim(root, monkeypatch):
    """Emulate Linux dir_fd, flock and pipe readiness on Windows. Use actual file I/O."""
    lock = set()
    directory_flag, nofollow = 1 << 24, 1 << 25

    def open_at(path, flags, mode=0, *, dir_fd=None):
        if dir_fd is None:
            assert path == str(root) and flags == directory_flag | nofollow | os.O_RDONLY
            return object()
        if flags & platform.O_NONBLOCK:
            assert dir_fd in lock and receiver.RUNTIME.fullmatch(path)
            assert flags == os.O_RDONLY | nofollow | platform.O_NONBLOCK
            return os.open(root / path, os.O_RDONLY | os.O_BINARY)
        assert dir_fd in lock and re.fullmatch(r"\.upload-[0-9a-f]{32}\.part", path)
        assert flags == os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow
        assert mode == 0o600
        return os.open(root / path, (flags & ~nofollow) | os.O_BINARY, mode)

    def link_at(source, dest, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert src_dir_fd is dst_dir_fd and src_dir_fd in lock and not follow_symlinks
        assert re.fullmatch(r"everything-\d{8}T\d{6}Z-[0-9a-f]{64}\.(sqlite3|system|runtime)\.age", dest)
        os.link(root / source, root / dest)

    def file_stat(name, *, dir_fd, follow_symlinks):
        assert dir_fd in lock and receiver.RUNTIME.fullmatch(name) and not follow_symlinks
        return os.stat(root / name, follow_symlinks=False)

    def scan(directory):
        assert directory in lock
        return os.scandir(root)

    def unlink_at(path, *, dir_fd):
        assert dir_fd in lock and path.endswith(".part")
        (root / path).unlink()

    def flock(fd, flags):
        assert flags == 3
        if lock:
            raise BlockingIOError
        lock.add(fd)

    platform = Mock(wraps=os)
    platform.O_DIRECTORY, platform.O_NOFOLLOW = directory_flag, nofollow
    platform.O_NONBLOCK = 1 << 26
    platform.scandir, platform.stat, platform.path = scan, file_stat, os.path
    platform.O_WRONLY, platform.O_CREAT, platform.O_EXCL = os.O_WRONLY, os.O_CREAT, os.O_EXCL
    platform.O_RDONLY = os.O_RDONLY
    platform.environ = os.environ
    platform.open, platform.link, platform.unlink = open_at, link_at, unlink_at
    platform.close = lock.discard
    platform.fsync = lambda fd: None if fd in lock else os.fsync(fd)
    monkeypatch.setattr(receiver, "os", platform)
    monkeypatch.setattr(receiver, "select", SimpleNamespace(select=lambda r, w, x, _: (r, w, x)))
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=flock, LOCK_EX=1, LOCK_NB=2))


@pytest.fixture
def vault(tmp_path, monkeypatch, capsys):
    root = tmp_path / "incoming"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(receiver, "INCOMING", str(root))
    monkeypatch.setattr(receiver, "_utc_stamp", lambda: STAMP)
    monkeypatch.setattr(receiver, "_available", lambda _: 3 << 30)
    if os.name == "nt":
        _windows_shim(root, monkeypatch)

    def run(command=PUT, payload=PAYLOAD, error=None):
        monkeypatch.setenv("SSH_ORIGINAL_COMMAND", command)
        with tempfile.TemporaryFile(dir=tmp_path) as source:
            source.write(payload)
            source.seek(0)
            monkeypatch.setattr(receiver, "sys", SimpleNamespace(stdin=source, stderr=sys.stderr))
            code = receiver.main()
        out = capsys.readouterr()
        if error:
            if error == "probe_failure":
                assert code == 1 and out.out == '{"ok":false}\n' and out.err == ""
                return None
            assert code == 1 and out.out == "" and out.err == error + "\n"
            return None
        assert code == 0 and out.err == "" and len(out.out.splitlines()) == 1
        return json.loads(out.out)

    return SimpleNamespace(root=root, run=run)


def test_binary_fragments_and_atomic_no_replace(vault, monkeypatch):
    monkeypatch.setattr(receiver, "BLOCK", 3)
    assert vault.run() == {"ok": True, "name": NAME, "sha256": SHA, "bytes": len(PAYLOAD)}
    published = vault.root / NAME
    assert published.read_bytes() == PAYLOAD
    if os.name == "posix":
        assert published.stat().st_mode & 0o777 == 0o600
    published.write_bytes(b"existing snapshot must survive")
    vault.run(error="exists")
    assert published.read_bytes() == b"existing snapshot must survive"
    assert list(vault.root.iterdir()) == [published]


@pytest.mark.parametrize(
    "command",
    [
        "",
        "ls",
        "get backup",
        "rm ../file",
        PUT + " > file",
        PUT + "\n",
        PUT + ";id",
        " " + PUT,
        PUT.replace(SHA, SHA.upper()),
        PUT.replace(SHA, SHA[1:]),
        f"put {SHA} 0",
        f"put {SHA} 0123",
        f"put {SHA} -1",
        f"put {SHA} １２３",
        f"has-system {SHA} 32",
        f"has-runtime ../{SHA} 32",
        f"has-runtime {SHA} 32\n",
        f"put-runtime {SHA.upper()} 32",
        f"put-system {SHA} 32 ../file",
        f"get {RUNTIME}",
        "list-runtime",
    ],
)
def test_only_exact_put_accepted(vault, command):
    vault.run(command, error="command")
    assert not list(vault.root.iterdir())


@pytest.mark.parametrize("size", [1, len(receiver.MAGIC), (1 << 30) + 1])
def test_size_limit_precedes_input(vault, size, monkeypatch):
    monkeypatch.setattr(receiver, "_read", Mock(side_effect=AssertionError("read before validation")))
    vault.run(f"put {SHA} {size}", error="size")
    assert not list(vault.root.iterdir())


def test_available_counts_unprivileged_bytes(monkeypatch):
    stats = SimpleNamespace(f_bavail=19, f_bfree=100, f_frsize=4096, f_bsize=512)
    monkeypatch.setattr(receiver, "os", SimpleNamespace(fstatvfs=lambda _fd: stats))
    assert receiver._available(17) == 19 * 4096


def test_reserve_checked_under_lock_before_reading_any_bytes(vault, monkeypatch):
    remaining = len(PAYLOAD) + (2 << 30)
    free = Mock(return_value=remaining - 1)
    read = Mock(wraps=receiver._read)
    monkeypatch.setattr(receiver, "_available", free)
    monkeypatch.setattr(receiver, "_read", read)
    vault.run(error="space")
    read.assert_not_called()
    assert not list(vault.root.iterdir())
    free.return_value = remaining
    assert vault.run()["name"] == NAME


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        (PAYLOAD[:-1], "length"),
        (PAYLOAD + b"x", "length"),
        (PAYLOAD[:-1] + b"x", "digest"),
        (b"SQLite format 3" + PAYLOAD[15:], "age_header"),
        (b"", "length"),
    ],
)
def test_failed_transfer_never_changes_existing_files(vault, bad, error):
    previous = vault.root / "previous.sqlite3.age"
    previous.write_bytes(b"prior data")
    vault.run(payload=bad, error=error)
    assert list(vault.root.iterdir()) == [previous]
    assert previous.read_bytes() == b"prior data"


def test_lock_and_total_deadline_including_eof(vault, monkeypatch):
    with receiver._locked_directory():
        vault.run(error="busy")
    with monkeypatch.context() as patch:
        patch.setattr(receiver, "select", SimpleNamespace(select=lambda *_: ([], [], [])))
        vault.run(error="timeout")
    with monkeypatch.context() as patch:
        clock = Mock(side_effect=[0, 0, receiver.TIMEOUT])
        patch.setattr(receiver, "time", SimpleNamespace(monotonic=clock))
        vault.run(error="timeout")
    assert not list(vault.root.iterdir())
    assert vault.run()["sha256"] == SHA


def test_interruption_cleans_only_owned_staging_file(vault, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(receiver, "_read", Mock(side_effect=[PAYLOAD[:10], OSError("private path")]))
        vault.run(error="unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(receiver, "_read", lambda *_: receiver._interrupted(None, None))
        vault.run(error="interrupted")
    assert not list(vault.root.iterdir())
    old = vault.root / (".upload-" + "c" * 32 + ".part")
    old.write_bytes(b"other upload")
    monkeypatch.setattr(receiver, "secrets", SimpleNamespace(token_hex=lambda _: "c" * 32))
    vault.run(error="unavailable")
    assert old.read_bytes() == b"other upload"


@pytest.mark.parametrize(("kind", "limit"), [("runtime", 4 << 30), ("system", 512 << 20)])
def test_additional_uploads_have_independent_limits_and_names(vault, monkeypatch, kind, limit):
    monkeypatch.setattr(receiver, "_available", lambda _: limit + (2 << 30) - 1)
    vault.run(f"put-{kind} {SHA} {limit + 1}", error="size")
    vault.run(f"put-{kind} {SHA} {limit}", error="space")
    monkeypatch.setattr(receiver, "_available", lambda _: limit + (2 << 30))
    vault.run(f"put-{kind} {SHA} {limit}", payload=b"", error="length")
    command = f"put-{kind} {SHA} {len(PAYLOAD)}"
    name = NAME.replace(".sqlite3.", f".{kind}.")
    vault.run(command, payload=b"!" + PAYLOAD[1:], error="age_header")
    vault.run(command, payload=PAYLOAD[:-1] + b"!", error="digest")
    assert vault.run(command) == {"ok": True, "name": name, "sha256": SHA, "bytes": len(PAYLOAD)}
    vault.run(command, error="exists")
    assert (vault.root / name).read_bytes() == PAYLOAD
    assert list(vault.root.iterdir()) == [vault.root / name]


def test_runtime_probe_is_boolean_only_and_cannot_match_other_kinds(vault, monkeypatch):
    vault.run()
    vault.run(PUT.replace("put", "put-system"))
    (vault.root / RUNTIME.replace(STAMP, "20260229T013000Z")).write_bytes(PAYLOAD)
    (vault.root / (RUNTIME + ".part")).write_bytes(PAYLOAD)
    assert vault.run(HAS) == {"ok": False}
    vault.run(PUT.replace("put", "put-runtime"))
    monkeypatch.setattr(receiver, "_read", Mock(side_effect=AssertionError("probe read stdin")))
    monkeypatch.setattr(
        receiver, "_available", Mock(side_effect=AssertionError("probe asked for space"))
    )
    monkeypatch.setattr(receiver, "BLOCK", 5)
    assert vault.run(HAS) == {"ok": True}
    assert vault.run(f"has-runtime {SHA} {len(PAYLOAD) + 1}") == {"ok": False}
    assert vault.run(f"has-runtime {SHA} {(4 << 30) + 1}") == {"ok": False}
    assert vault.run(HAS.replace(SHA, "0" * 64)) == {"ok": False}
    (vault.root / RUNTIME).write_bytes(PAYLOAD[:-1] + b"!")
    assert vault.run(HAS) == {"ok": False}
    (vault.root / RUNTIME.replace(STAMP, "20270228T013000Z")).write_bytes(PAYLOAD)
    assert vault.run(HAS) == {"ok": True}


def test_runtime_probe_rejects_hardlinks_directories_and_non_age(vault):
    path = vault.root / RUNTIME
    path.mkdir()
    assert vault.run(HAS) == {"ok": False}
    path.rmdir()
    path.write_bytes(PAYLOAD)
    os.link(path, vault.root / "other")
    assert vault.run(HAS) == {"ok": False}
    plaintext = b"!" + PAYLOAD[1:]
    digest = hashlib.sha256(plaintext).hexdigest()
    (vault.root / RUNTIME.replace(SHA, digest)).write_bytes(plaintext)
    assert vault.run(HAS.replace(SHA, digest)) == {"ok": False}


def test_runtime_probe_cannot_hold_the_receiver_lock_indefinitely(vault, monkeypatch):
    (vault.root / RUNTIME).write_bytes(PAYLOAD)
    clock = Mock(side_effect=[0, 0, receiver.TIMEOUT])
    monkeypatch.setattr(receiver, "time", SimpleNamespace(monotonic=clock))
    vault.run(HAS, error="probe_failure")
    with receiver._locked_directory():
        monkeypatch.setattr(receiver.time, "monotonic", lambda: 0)
        vault.run(HAS, error="probe_failure")
