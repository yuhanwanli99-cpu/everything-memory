"""Recovery controller tests with fake transport and synthetic data only."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from deploy import restore_backup as recovery

DATA = b"synthetic backup"
SHA = hashlib.sha256(DATA).hexdigest()
NAME = "everything-20260101T012345Z-" + SHA + ".sqlite3.age"
CLEAR = b"synthetic private data"
EXPECTED = hashlib.sha256(CLEAR).hexdigest()


@pytest.fixture
def client(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir()
    (private / "identity.txt").write_text("synthetic", encoding="ascii")
    monkeypatch.setattr(recovery, "PRIVATE", private)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def get(cmd, *, output):
        if cmd == ["list"]:
            assert output == subprocess.PIPE
            return json.dumps({"ok": True, "names": [NAME]}).encode()
        assert cmd == ["get", NAME]
        output.write(DATA)

    def decrypt(cmd, **options):
        assert options["stage"] == "decrypt"
        assert "--decrypt" in cmd
        assert Path(cmd[-1]).read_bytes() == DATA
        Path(cmd[-2]).write_bytes(CLEAR)

    def validate(path):
        assert path.read_bytes() == CLEAR and path.parent.parent == private
        return {"ok": True, "sha256": EXPECTED}

    monkeypatch.setattr(recovery, "_download", get)
    monkeypatch.setattr(recovery, "_run", decrypt)
    monkeypatch.setattr(recovery, "check", validate)
    return private


def test_isolated_restore_verifies_then_removes_both_files(client):
    before = tempfile.tempdir
    report = recovery.restore(expected=EXPECTED)
    assert report["source_verified"] and report["ciphertext_verified"] and not report["kept"]
    assert [p.name for p in client.iterdir()] == ["identity.txt"]
    assert tempfile.tempdir == before


def test_explicit_keep_never_overwrites_existing_copy(client):
    report = recovery.restore(keep=True)
    saved = client / report["saved_as"]
    assert saved.read_bytes() == CLEAR
    saved.write_bytes(b"later changes")
    with pytest.raises(recovery.RestoreError, match="already_restored"):
        recovery.restore(keep=True)
    assert saved.read_bytes() == b"later changes"


@pytest.mark.parametrize("stage", ["ciphertext", "snapshot_digest", "validation", "decrypt"])
def test_faults_never_publish_a_decrypted_copy(client, monkeypatch, stage):
    expected = EXPECTED
    if stage == "ciphertext":
        monkeypatch.setattr(recovery, "_download", lambda cmd, output: output.write(b"wrong"))
    elif stage == "snapshot_digest":
        expected = SHA
    elif stage == "validation":
        monkeypatch.setattr(recovery, "check", lambda _: {"ok": False})
    else:

        def fail(*args, **kwargs):
            raise recovery.RestoreError("decrypt")

        monkeypatch.setattr(recovery, "_run", fail)
    with pytest.raises(recovery.RestoreError, match=stage):
        recovery.restore(NAME, expected, keep=True)
    assert [p.name for p in client.iterdir()] == ["identity.txt"]


@pytest.mark.parametrize(
    "invalid", ["../" + NAME, NAME + " ", NAME + "\n", NAME.replace("012345", "999999")]
)
def test_untrusted_name_rejected_before_ssh(client, invalid):
    with pytest.raises(recovery.RestoreError):
        recovery.restore(invalid)
    assert [p.name for p in client.iterdir()] == ["identity.txt"]
