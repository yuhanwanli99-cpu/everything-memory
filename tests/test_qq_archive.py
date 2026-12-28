"""Isolated synthetic QQ filesystem. No account, production key or operational host is used."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import qq_archive as archive

NOW = 1_900_000_000
IDS = archive._Ids(4201, 4202, 4203, 4204)
MARKER = "forbidden-chat-and-session"
HEADER = (
    b"age-encryption.org/v1\n-> X25519 " + b"A" * 43 + b"\n" + b"B" * 43 + b"\n--- " + b"C" * 43 + b"\n"
)


def _fixture_files():
    job = dict.fromkeys(archive._COUNTS, 0)
    job.update(cursor="15", status="running", pages=2, scanned=5, accepted=2, duplicate=2, filtered=1)
    history = {"account": "a" * 64, "run_id": 4, "jobs": {"b" * 64: job}}
    return {
        **dict.fromkeys(archive._PROGRAMS, b"# synthetic source text\n"),
        archive._MANIFEST: archive._json(
            {"slug": "everything_inbox", "injects": {"main": "./plugin.cjs"}}
        ),
        archive._KEY: bytes(range(32)),
        archive._PIN: b"f" * 64,
        archive._BRIDGE: archive._json({"owner": "10001", "groups": ["20001"], "key": "c" * 64}),
        archive._APP: archive._json({"owner_tail": "0001", "groups": 1, "key": "c" * 64}),
        archive._HISTORY: archive._json(history),
        archive._RECIPIENT: b"age1" + b"a" * 58 + b"\n",
    }


@pytest.fixture
def machine(tmp_path, monkeypatch):
    root = tmp_path / "isolated"
    output = root / "run/everything-qq-archive/secondary.age"
    output.parent.mkdir(parents=True)
    raw_files = _fixture_files()
    for name in (
        "var/lib/eqqclient/login",
        "run/eqqbridge/status.json",
        "var/lib/eqqbridge/message.txt",
        "opt/everything-qq/profile/history.db",
        "opt/everything-qq/linux/opt/QQ/qq",
    ):
        raw_files[name] = MARKER.encode()
    for name, data in raw_files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    attrs = {}
    for path in root.rglob("*"):
        attrs[path.stat().st_ino] = (0, 0, 0o755 if path.is_dir() else 0o644)

    def own(name, owner):
        attrs[(root / name).stat().st_ino] = owner

    own(archive._STATE, (IDS.bridge, IDS.receive_group, 0o700))
    for name in (archive._PIN, archive._KEY, archive._HISTORY):
        own(name, (IDS.bridge, IDS.receive_group, 0o600))
    own(archive._CONFIG, (0, 0, 0o711))
    own(archive._BRIDGE, (IDS.bridge, 0, 0o400))
    own(archive._APP, (IDS.app, 0, 0o400))
    own(archive._RECIPIENT, (0, IDS.app_group, 0o640))
    own("run/everything-qq-archive", (0, IDS.app_group, 0o750))

    def permissions(info):
        return attrs.get(info.st_ino, (0, IDS.app_group, 0o600))

    def encrypt(command, *, input, **kwargs):
        assert command == ["/usr/bin/age", "-R", str(root / archive._RECIPIENT)]
        assert kwargs["stderr"] == subprocess.DEVNULL and kwargs["stdout"] == subprocess.PIPE
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"} and kwargs["timeout"] <= 60
        archive.validate_plaintext(input)
        assert MARKER.encode() not in input
        return SimpleNamespace(returncode=0, stdout=HEADER + b"x" * len(input))

    def chmod(fd, mode):
        attrs[os.fstat(fd).st_ino] = (0, IDS.app_group, mode)

    def utime(fd, *, times):
        temp = next(p for p in output.parent.iterdir() if p.stat().st_ino == os.fstat(fd).st_ino)
        os.utime(temp, times)

    # Keep real regular-file reads, links, timestamps and atomic replace. Emulate
    # only Linux UID/GID, flags, directory fsync and open-file chmod on Windows.
    platform = SimpleNamespace(
        O_RDONLY=os.O_RDONLY | getattr(os, "O_BINARY", 0),
        O_NOFOLLOW=getattr(os, "O_NOFOLLOW", 0),
        O_NONBLOCK=getattr(os, "O_NONBLOCK", 0),
        open=os.open,
        fdopen=os.fdopen,
        fstat=os.fstat,
        path=os.path,
        fsync=os.fsync,
        replace=os.replace,
        fchmod=chmod,
        utime=utime,
        geteuid=lambda: 0,
        getegid=lambda: IDS.app_group,
        umask=lambda _: 0,
    )
    monkeypatch.setattr(archive, "sys", SimpleNamespace(platform="linux", argv=["offline-exporter"]))
    monkeypatch.setattr(archive, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(archive, "os", platform)
    monkeypatch.setattr(archive, "_ids", lambda: IDS)
    monkeypatch.setattr(archive, "_permissions", permissions)
    monkeypatch.setattr(archive, "_sync_parent", lambda: None)
    monkeypatch.setattr(archive, "_ROOT", root)
    monkeypatch.setattr(archive, "ARCHIVE", output)
    monkeypatch.setitem(
        sys.modules, "grp", SimpleNamespace(getgrnam=lambda name: SimpleNamespace(gr_gid=IDS.app_group))
    )
    monkeypatch.setattr(
        archive,
        "subprocess",
        SimpleNamespace(run=encrypt, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL),
    )
    return SimpleNamespace(root=root, output=output, own=own)


def test_only_allowlisted_files_and_fresh_encrypted_output(machine, capsys):
    assert archive.read_fresh() is None
    raw = archive._collect(IDS, NOW)
    assert archive.validate_plaintext(raw, expected_created=NOW) == {
        "created": NOW,
        "files": 20,
        "history": True,
    }
    assert MARKER.encode() not in raw
    assert archive.main() == 0
    created, blob = archive.read_fresh()
    assert created == NOW and blob == machine.output.read_bytes() and blob.startswith(HEADER)
    assert raw not in blob and list(machine.output.parent.iterdir()) == [machine.output]
    assert not any(capsys.readouterr())


def test_missing_cursors_allowed_missing_source_key_not_allowed(machine, capsys):
    (machine.root / archive._HISTORY).unlink()
    assert archive.validate_plaintext(archive._collect(IDS, NOW))["history"] is False
    assert archive.main() == 0
    (machine.root / archive._KEY).unlink()
    assert archive.main() == 1 and not machine.output.exists()
    assert not any(capsys.readouterr())


@pytest.mark.parametrize(
    "field",
    [
        "timestamp",
        "unknown",
        "path",
        "digest",
        "key",
        "tail",
        "extra_config",
        "cursor",
        "extra_history",
        "count",
        "missing_program",
        "bad_pin",
    ],
)
def test_reject_invalid_unsealed_content(machine, field):
    doc = json.loads(archive._collect(IDS, NOW))
    files = doc["files"]

    def change(name, text):
        files[name] = {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}

    if field == "timestamp":
        doc["created"] += 1
    elif field == "unknown":
        doc["original_messages"] = MARKER
    elif field == "path":
        files["../../outside"] = files.pop(archive._BRIDGE)
    elif field == "digest":
        files[archive._APP]["sha256"] = "0" * 64
    elif field in ("tail", "key", "extra_config"):
        obj = json.loads(files[archive._APP]["text"])
        obj[{"tail": "owner_tail", "key": "key", "extra_config": "login"}[field]] = MARKER
        change(archive._APP, json.dumps(obj))
    elif field in ("cursor", "extra_history", "count"):
        obj = json.loads(files[archive._HISTORY]["text"])
        job = next(iter(obj["jobs"].values()))
        job[{"cursor": "cursor", "extra_history": "text", "count": "pages"}[field]] = True
        change(archive._HISTORY, json.dumps(obj))
    elif field == "missing_program":
        del files[archive._MANIFEST]
    else:
        change(archive._PIN, "0")
    with pytest.raises(archive.ArchiveError, match="^invalid_qq_archive$"):
        archive.validate_plaintext(archive._json(doc), expected_created=NOW)


@pytest.mark.parametrize(
    "name,owner",
    [
        (archive._KEY, (IDS.app, 0, 0o600)),
        (archive._APP, (IDS.app, 0, 0o440)),
        (archive._STATE, (IDS.bridge, IDS.receive_group, 0o750)),
        (archive._RECIPIENT, (IDS.app, IDS.app_group, 0o640)),
        ("opt/everything-qq", (0, 0, 0o777)),
        (archive._MANIFEST, (IDS.bridge, IDS.receive_group, 0o644)),
    ],
)
def test_permissions_are_mandatory(machine, name, owner):
    machine.own(name, owner)
    assert archive.main() == 1 and not machine.output.exists()


def test_hardlinks_and_bad_parent_paths_rejected(machine):
    os.link(machine.root / archive._BRIDGE, machine.root / "unexpected")
    assert archive.main() == 1 and not machine.output.exists()
    for bad in (machine.root.parent / "outside", machine.root / ".." / "outside"):
        with pytest.raises(archive.ArchiveError):
            archive._parents(bad, IDS)


def test_symbolic_directory_and_file_are_rejected(machine, monkeypatch):
    original = Path.lstat
    for target in (machine.root / archive._PIN, machine.root / archive._STATE):

        def fake(path, *, target=target):
            info = original(path)
            return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777) if path == target else info

        monkeypatch.setattr(Path, "lstat", fake)
        assert archive.main() == 1 and not machine.output.exists()


def test_age_failure_never_exposes_input_or_leaves_previous_blob(machine, capsys):
    assert archive.main() == 0

    def broken(*args, **kwargs):
        raise OSError(MARKER)

    archive.subprocess.run = broken
    assert archive.main() == 1 and archive.read_fresh() is None
    assert not any(capsys.readouterr())


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"age-encryption.org/v1\n",
        HEADER + b"x",
        b"not-age" * 300,
        HEADER + bytes(archive.MAX_BYTES),
    ],
    ids=["empty", "header-only", "short", "wrong-header", "oversized"],
)
def test_malformed_ciphertext_rejected(bad):
    with pytest.raises(archive.ArchiveError):
        archive.validate_ciphertext(bad)


@pytest.mark.parametrize("offset", [-1, 901])
def test_future_and_stale_output_rejected(machine, offset):
    assert archive.main() == 0
    archive.time.time = lambda: NOW + offset
    with pytest.raises(archive.ArchiveError, match="stale_qq_archive"):
        archive.read_fresh()


def test_real_age_roundtrip_with_disposable_identity(machine):
    if sys.platform == "win32":
        folder = Path(os.environ["LOCALAPPDATA"]) / "EverythingMemory/age-v1.4.0"
        age, keygen = folder / "age.exe", folder / "age-keygen.exe"
    else:
        age, keygen = Path("/usr/bin/age"), Path("/usr/bin/age-keygen")
    if not (age.is_file() and keygen.is_file()):
        pytest.skip("age unavailable")

    def command(args, data=b""):
        response = subprocess.run(args, input=data, capture_output=True, timeout=15, check=False)
        if response.returncode:
            raise RuntimeError("synthetic age operation failed")
        return response.stdout

    try:
        identity = command([keygen, "-pq=false"])
    except RuntimeError:
        identity = command([keygen])
    recipient = command([keygen, "-y"], identity)
    payload = archive._collect(IDS, NOW)
    synthetic = machine.root / archive._RECIPIENT
    synthetic.write_bytes(recipient)
    ciphertext = command([age, "-R", synthetic], payload)
    archive.validate_ciphertext(ciphertext)
    machine.output.write_bytes(ciphertext)
    clear = command([age, "-d", "-i", "-", machine.output], identity)
    summary = archive.validate_plaintext(clear, expected_created=NOW)
    assert summary["files"] == 20 and summary["history"]
    damaged = bytearray(ciphertext)
    damaged[-1] ^= 1
    machine.output.write_bytes(damaged)
    with pytest.raises(RuntimeError, match="synthetic age operation failed"):
        command([age, "-d", "-i", "-", machine.output], identity)
