"""No SSH, age binary, real keys, personal databases or external services."""

import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import backup_send as sender
from everything.conversations import Conversations
from everything.memory import Memory

PRIVATE = "synthetic-private-message"
PUBLIC = b"age1" + b"q" * 58
DIGEST = "f" * 64


def receipt(digest, size):
    return {
        "ok": True,
        "name": f"everything-20261227T013000Z-{digest}.sqlite3.age",
        "sha256": digest,
        "bytes": size,
    }


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir()
    source = tmp_path / (PRIVATE + ".sqlite3")
    recipient = tmp_path / "recipient.txt"
    recipient.write_bytes(PUBLIC + b"\n")
    monkeypatch.setattr(sender, "SOURCE", source)
    monkeypatch.setattr(sender, "RUNTIME", runtime)
    monkeypatch.setattr(sender, "RECIPIENT", recipient)
    monkeypatch.setenv("SQLITE_TMPDIR", str(tmp_path))
    monkeypatch.setenv("UNRELATED_PRIVATE_KEY", PRIVATE)
    state = SimpleNamespace(calls=[], fail="", memory=Memory(source))

    def fake_run(args, *, stdin, stdout, stderr, check, timeout, env, cwd):
        assert cwd.parent == runtime and os.environ["SQLITE_TMPDIR"] == str(cwd)
        assert check is True and timeout > 0 and stderr == subprocess.DEVNULL
        assert env["TMPDIR"] == str(cwd) and "UNRELATED_PRIVATE_KEY" not in env
        stage = Path(args[0]).name
        state.calls.append(stage)
        if state.fail == stage + "_timeout":
            raise subprocess.TimeoutExpired(args, timeout, stderr=PRIVATE.encode())
        if state.fail == stage + "_failed":
            raise subprocess.CalledProcessError(1, args, stderr=PRIVATE.encode())
        if stage == "age":
            assert stdin == stdout == subprocess.DEVNULL
            assert args[:4] == ["/usr/bin/age", "-R", str(recipient), "-o"]
            cipher, state.clear = map(Path, args[4:])
            assert cipher.parent == state.clear.parent == cwd
            data = state.clear.read_bytes()
            state.snapshot_digest = hashlib.sha256(data).hexdigest()
            state.payload = b"age-encryption.org/v1\n" + b"\x00\xff" * (len(data) // 2)
            cipher.write_bytes(data if state.fail == "invalid_ciphertext" else state.payload)
            return
        assert not state.clear.exists()
        payload = stdin.read()
        assert payload == state.payload and PRIVATE.encode() not in payload
        digest = hashlib.sha256(payload).hexdigest()
        assert args == [
            "/usr/bin/ssh",
            "-T",
            "-F",
            "/etc/everything-backup/ssh_config",
            "everything-vault",
            "put",
            digest,
            str(len(payload)),
        ]
        state.reply = receipt(digest, len(payload))
        encoded = json.dumps(state.reply).encode() + b"\n"
        stdout.write(encoded if state.fail != "invalid_receipt" else encoded + PRIVATE.encode())

    monkeypatch.setattr(sender.subprocess, "run", fake_run)
    yield state
    assert not list(runtime.iterdir())
    assert os.environ["SQLITE_TMPDIR"] == str(tmp_path)


def test_real_synthetic_wal_snapshot_and_exact_receipt(isolated, capsys):
    with closing(sqlite3.connect(sender.SOURCE)) as keeper:
        keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        isolated.memory.capture(PRIVATE)
        Conversations(isolated.memory).append(None, PRIVATE, "test", "test", "request")
        assert Path(str(sender.SOURCE) + "-wal").stat().st_size > 0
        assert sender.main() == 0
    output = capsys.readouterr()
    assert not output.err and len(output.out.splitlines()) == 1
    assert PRIVATE not in output.out and PUBLIC.decode() not in output.out
    data = json.loads(output.out)
    assert set(data) == set(isolated.reply) | {"snapshot_sha256", "rows", "summary_status"}
    assert data.items() >= isolated.reply.items()
    assert data["rows"]["records"] == data["rows"]["chat_turns"] == 1
    assert data["summary_status"]["pending"] == 1
    assert data["snapshot_sha256"] == isolated.snapshot_digest != data["sha256"]
    assert isolated.calls == ["age", "ssh"]


@pytest.mark.parametrize(
    "error,expected",
    [
        ("age_failed", ["age"]),
        ("age_timeout", ["age"]),
        ("invalid_ciphertext", ["age"]),
        ("ssh_failed", ["age", "ssh"]),
        ("ssh_timeout", ["age", "ssh"]),
        ("invalid_receipt", ["age", "ssh"]),
        ("snapshot_failed", []),
        ("invalid_recipient", []),
    ],
)
def test_failure_is_private_clean_and_never_retried(isolated, capsys, error, expected):
    isolated.fail = error
    if error == "snapshot_failed":
        sender.SOURCE.write_bytes(PRIVATE.encode() * 20)
    if error == "invalid_recipient":
        sender.RECIPIENT.write_bytes(PUBLIC + b"\n" + PUBLIC + b"\n")
    assert sender.main() == 1
    output = capsys.readouterr()
    assert not output.out and json.loads(output.err) == {"ok": False, "error": error}
    assert isolated.calls == expected


@pytest.mark.parametrize(
    "change",
    [
        {"ok": 1},
        {"ok": False},
        {"bytes": True},
        {"bytes": 1.0},
        {"bytes": 2},
        {"sha256": DIGEST.upper()},
        {"extra": PRIVATE},
        {"name": "../" + receipt(DIGEST, 1)["name"]},
        {"name": receipt("0" * 64, 1)["name"]},
        {"name": receipt(DIGEST, 1)["name"].replace("20261227", "20260230")},
    ],
)
def test_untrusted_receipt_fields(change):
    with pytest.raises(sender.BackupError, match="invalid_receipt"):
        sender._receipt(json.dumps(receipt(DIGEST, 1) | change).encode(), DIGEST, 1)


def test_reject_duplicate_keys_multiple_lines_and_oversized_output():
    valid = json.dumps(receipt(DIGEST, 1)).encode()
    for raw in (b"", b"\xff", valid + b"\n\n", valid + b" " * 1024, b'{"ok":false,' + valid[1:]):
        with pytest.raises(sender.BackupError, match="invalid_receipt"):
            sender._receipt(raw, DIGEST, 1)
