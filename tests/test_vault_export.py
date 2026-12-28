"""Offline forced-command checks with synthetic files and a simulated Linux directory fd."""

import hashlib
import io
import json
import os
import stat
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from deploy import vault_export as vault

DATA = vault.MAGIC + b"\x00\xff\xfe\r\n" * 60000
PRIVATE = "synthetic-sensitive-path"


def name(data=DATA, stamp="20261227T013000Z"):
    return f"everything-{stamp}-{hashlib.sha256(data).hexdigest()}.sqlite3.age"


def metadata(data=DATA, *, mode=stat.S_IFREG, links=1, size=None, inode=1):
    return SimpleNamespace(
        st_dev=1, st_ino=inode, st_mode=mode, st_nlink=links, st_size=len(data) if size is None else size
    )


@pytest.fixture
def files(monkeypatch):
    state = SimpleNamespace(entries={}, contents={}, opened=[], closed=[], replaced=None)

    def file_stat(filename, *, dir_fd, follow_symlinks):
        assert dir_fd == 21 and follow_symlinks is False
        if filename not in state.entries:
            raise FileNotFoundError(PRIVATE)
        return state.entries[filename]

    def entry(filename):
        def lstat(*, follow_symlinks):
            return file_stat(filename, dir_fd=21, follow_symlinks=follow_symlinks)

        return SimpleNamespace(name=filename, stat=lstat)

    def scan(fd):
        assert fd == 21
        return nullcontext(map(entry, state.entries))

    def open_fd(target, flags, *, dir_fd=None):
        if dir_fd is None:
            assert target == "/var/lib/everything-vault/incoming"
            assert flags == fs.O_RDONLY | fs.O_DIRECTORY | fs.O_NOFOLLOW
            return 21
        assert dir_fd == 21 and flags == fs.O_RDONLY | fs.O_NOFOLLOW | fs.O_NONBLOCK
        state.opened.append(target)
        return 22

    def fdopen(fd, mode):
        assert fd == 22 and mode == "rb"
        return io.BytesIO(state.contents[state.opened[-1]])

    fs = SimpleNamespace(
        O_RDONLY=0,
        O_NOFOLLOW=2,
        O_DIRECTORY=4,
        O_NONBLOCK=8,
        path=os.path,
        stat=file_stat,
        open=open_fd,
        scandir=scan,
        fdopen=fdopen,
        fstat=lambda fd: state.replaced or state.entries[state.opened[-1]],
        close=state.closed.append,
        environ={},
    )
    monkeypatch.setattr(vault, "os", fs)
    return state


def run(monkeypatch, command):
    stdout = io.BytesIO()
    stderr = io.StringIO()
    monkeypatch.setattr(
        vault, "sys", SimpleNamespace(stdout=SimpleNamespace(buffer=stdout), stderr=stderr)
    )
    vault.os.environ["SSH_ORIGINAL_COMMAND"] = command
    status = vault.main()
    if status:
        assert stdout.getvalue() == b"" and stderr.getvalue() == "unavailable\n"
    else:
        assert stderr.getvalue() == ""
    return status, stdout.getvalue()


def test_list_excludes_invalid_names_and_links_and_sorts(files, monkeypatch):
    first = name(stamp="20240229T103000Z")
    files.entries = {
        first: metadata(),
        name(): metadata(),
        name(stamp="20260229T103000Z"): metadata(),
        name(stamp="20261231T253000Z"): metadata(),
        name(stamp="20261227T013001Z"): metadata(links=2),
        name(stamp="20261227T013002Z"): metadata(mode=stat.S_IFLNK),
        name(stamp="20261227T013003Z"): metadata(mode=stat.S_IFDIR),
        name().upper(): metadata(),
        name() + ".part": metadata(),
        PRIVATE: metadata(),
    }
    status, raw = run(monkeypatch, "list")
    assert status == 0 and raw.endswith(b"\n") and len(raw.splitlines()) == 1
    assert json.loads(raw) == {"ok": True, "names": [name(), first]}
    assert not files.opened and files.closed == [21]


def test_list_limit_keeps_newest(files, monkeypatch):
    item = metadata()
    for i in range(3660):
        files.entries[f"everything-20260101T020000Z-{i:064x}.sqlite3.age"] = item
    status, raw = run(monkeypatch, "list")
    assert status == 0
    assert json.loads(raw)["names"] == sorted(files.entries, reverse=True)[:3650]


def test_get_only_unaltered_ciphertext(files, monkeypatch):
    files.entries[name()] = metadata()
    files.contents[name()] = DATA
    assert run(monkeypatch, "get " + name()) == (0, DATA)
    assert files.opened == [name()] and files.closed == [21]


@pytest.mark.parametrize(
    "command",
    [
        "",
        " list",
        "list\n",
        "List",
        "list extra",
        "list-runtime extra",
        "list-system\n",
        "list-sqlite3",
        "has-runtime " + "f" * 64 + " 1024",
        "put-runtime " + "f" * 64 + " 1024",
        "put-system " + "f" * 64 + " 1024",
        "get",
        "get  " + name(),
        "get ../" + name(),
        "get ../" + name().replace(".sqlite3.", ".runtime."),
        "get " + name().replace(".sqlite3.", ".system.runtime."),
        "get " + name().replace(".sqlite3.", ".unknown."),
        "get /" + name(),
        "get " + name() + "\n",
        "get " + name() + ";pwd",
        "get " + name(stamp="20260229T120000Z"),
        "get " + name().replace(hashlib.sha256(DATA).hexdigest(), "B" * 64),
        "get " + name().replace(hashlib.sha256(DATA).hexdigest(), "b" * 63),
        "rm " + name(),
        "put " + "f" * 64 + " 1024",
        "scp -f " + name(),
    ],
)
def test_reject_command_before_touching_directory(files, monkeypatch, command):
    assert run(monkeypatch, command)[0] == 1
    assert not files.closed and not files.opened


@pytest.mark.parametrize(
    "info",
    [
        metadata(mode=stat.S_IFLNK),
        metadata(mode=stat.S_IFIFO),
        metadata(mode=stat.S_IFDIR),
        metadata(links=2),
        metadata(size=(1 << 30) + 1),
        metadata(size=0),
        metadata(size=len(DATA) + 1),
    ],
)
def test_no_data_for_untrusted_file(files, monkeypatch, info):
    files.entries[name()] = info
    files.contents[name()] = DATA
    assert run(monkeypatch, "get " + name())[0] == 1
    assert files.closed == [21]


@pytest.mark.parametrize(
    "data", [b"age-encryption.org/v2\nsecrets", b"SQLite format 3\x00" * 12, vault.MAGIC]
)
def test_no_data_for_bad_magic_or_empty_payload(files, monkeypatch, data):
    files.entries[name(data)] = metadata(data)
    files.contents[name(data)] = data
    assert run(monkeypatch, "get " + name(data))[0] == 1


def test_missing_replaced_or_corrupt_file_fails_without_emitting_bytes(files, monkeypatch):
    command = "get " + name()
    assert run(monkeypatch, command)[0] == 1
    files.entries[name()] = metadata()
    files.contents[name()] = DATA
    files.replaced = metadata(inode=999)
    assert run(monkeypatch, command)[0] == 1
    files.replaced = None
    files.contents[name()] = DATA[:-1] + b"!"
    assert run(monkeypatch, command)[0] == 1


def test_list_commands_are_disjoint_and_get_returns_exact_bytes(files, monkeypatch):
    commands = {"list": "sqlite3", "list-system": "system", "list-runtime": "runtime"}
    names = {}
    for command, kind in commands.items():
        names[command] = []
        for stamp in ("20261227T013001Z", "20261227T013000Z"):
            item = name(stamp=stamp).replace(".sqlite3.", f".{kind}.")
            files.entries[item] = metadata()
            files.contents[item] = DATA
            names[command].append(item)
        files.entries[item.replace(stamp, "20260229T013000Z")] = metadata()
        files.entries[item.replace(stamp, "20261227T023000Z")] = metadata(links=2)
    for command in commands:
        status, raw = run(monkeypatch, command)
        assert status == 0 and json.loads(raw) == {"ok": True, "names": names[command]}
    assert not files.opened
    for items in names.values():
        for item in items:
            assert run(monkeypatch, "get " + item) == (0, DATA)


@pytest.mark.parametrize(("kind", "limit"), [("runtime", 4 << 30), ("system", 512 << 20)])
def test_each_export_checks_size_age_and_hash_before_emitting_bytes(files, monkeypatch, kind, limit):
    assert vault.LIMITS[kind] == limit
    item = name().replace(".sqlite3.", f".{kind}.")
    files.entries[item] = metadata(size=limit + 1)
    files.contents[item] = DATA
    assert run(monkeypatch, "get " + item)[0] == 1
    files.entries[item] = metadata()
    files.contents[item] = DATA[:-1] + b"!"
    assert run(monkeypatch, "get " + item)[0] == 1
    invalid = b"SQLite format 3\x00" * 12
    item = name(invalid).replace(".sqlite3.", f".{kind}.")
    files.entries[item] = metadata(invalid)
    files.contents[item] = invalid
    assert run(monkeypatch, "get " + item)[0] == 1
