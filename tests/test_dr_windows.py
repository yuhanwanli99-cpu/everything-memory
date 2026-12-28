"""Offline recovery controller checks. Only temporary profiles and synthetic bundles."""

from __future__ import annotations

import hashlib
import json
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from deploy import dr_common as fmt

PRIVATE = "synthetic-never-print"
AGE = b"age-encryption.org/v1\n"
DB = b"temporary synthetic snapshot"
RUNTIME = AGE + b"synthetic-runtime"
SEALED_DB = AGE + b"synthetic-db"
WRAPPED = AGE + b"synthetic-runtime-key"
SEALED_SECRETS = AGE + b"synthetic-secrets"
RECIPIENT = "age1" + "a" * 58


def sha(data):
    return hashlib.sha256(data).hexdigest()


def reference(data, extension):
    digest = sha(data)
    return {
        "name": f"everything-20261220T120000Z-{digest}.{extension}.age",
        "sha256": digest,
        "bytes": len(data),
    }


def ssh_public():
    key = Ed25519PrivateKey.generate().public_key()
    return key.public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode("ascii")


def make_bundle():
    signing = Ed25519PrivateKey.generate()
    values = {
        "go.key": PRIVATE.encode(),
        "qq.json": fmt.dump(
            {"mode": "open", "enabled": True, "owner": None, "app_id": "123", "secret": PRIVATE}
        ),
        "sign.key": signing.private_bytes_raw(),
    }
    doc = {
        "format": 1,
        "platform": "debian13-x86_64-python3.13",
        "created_at": "2026-12-20T12:00:00+00:00",
        "runtime": dict(
            reference(RUNTIME, "runtime"),
            id=sha(b"manifest"),
            recipient=RECIPIENT,
            wrapped=fmt.encode(WRAPPED),
        ),
        "database": dict(reference(SEALED_DB, "sqlite3"), snapshot_sha256=sha(DB)),
        "access": {"web": ssh_public(), "mcp": ssh_public()},
        "files": {
            name: fmt.encode(b"fixture")
            for name in fmt.FILES | {"everything/__init__.py", "examples/__init__.py"}
        },
        "units": {name: fmt.encode(b"fixture") for name in fmt.UNITS},
        "secrets": fmt.encode(SEALED_SECRETS),
    }
    return SimpleNamespace(
        doc=doc,
        public=signing.public_key().public_bytes_raw(),
        signed=fmt.sign(doc, values["sign.key"]),
        secrets=fmt.dump({k: fmt.encode(v) for k, v in values.items()}),
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    for variable in ("HOME", "USERPROFILE", "LOCALAPPDATA", "SystemRoot"):
        monkeypatch.setenv(variable, str(tmp_path))

    from deploy import dr_switch
    from deploy import dr_windows as controller

    private = tmp_path / ".ssh" / "everything-recovery"
    private.mkdir(parents=True)
    bundle = make_bundle()
    (private / "sign.pub").write_bytes(bundle.public)
    system = AGE + b"synthetic-system"
    name = reference(system, "system")["name"]
    database = bundle.doc["database"]["name"]
    state = SimpleNamespace(
        api=controller,
        bundle=bundle,
        name=name,
        database=database,
        names=[name],
        sealed={name: system, database: SEALED_DB},
        clear={
            system: bundle.signed,
            WRAPPED: b"AGE-SECRET-KEY-1SYNTHETIC",
            SEALED_SECRETS: bundle.secrets,
            SEALED_DB: DB,
        },
        requests=[],
        downloads=[],
        decrypts=[],
        connections=[],
        phase="empty",
        online=False,
        confirmed=True,
        revive=False,
        pending=None,
        active=True,
        web=True,
        switch=Mock(),
    )

    def connect(address, *, timeout):
        assert address == (controller.PRIMARY, 22) and timeout > 0
        state.connections.append(address)
        if state.online:
            return nullcontext()
        raise ConnectionRefusedError(PRIVATE)

    def download(command, *, output):
        assert output == subprocess.PIPE
        state.downloads.append(command)
        if command == ["list-system"]:
            return fmt.dump({"ok": True, "names": state.names})
        assert command[0] == "get" and len(command) == 2
        return state.sealed[command[1]]

    def run(args, *, input, capture_output, check, timeout):
        assert timeout > 0 and capture_output and PRIVATE not in str(args)
        if "-d" in args:
            assert check and args[1:] == ["-d", "-i", str(private / "identity.txt")]
            state.decrypts.append(input)
            return SimpleNamespace(stdout=state.clear[input])
        assert not check and args[-2] == "root@" + controller.STANDBY
        assert "StrictHostKeyChecking=yes" in args and "BatchMode=yes" in args
        action = args[-1].split()[-1]
        assert action in {"status", "drill", "activate", "resume"}
        state.requests.append((action, input))
        if action == "status":
            result = {"phase": state.phase, "pending": state.pending}
        elif action == "drill":
            result = {"created_at": bundle.doc["created_at"]}
        else:
            state.phase = "active" if state.active else "installed"
            result = {"phase": state.phase, "web_ready": state.web}
        return SimpleNamespace(returncode=0, stdout=fmt.dump({"ok": True, **result}))

    def confirm(_label):
        if state.revive:
            state.online = True
        return state.confirmed

    state.confirm = Mock(side_effect=confirm)
    monkeypatch.setattr(controller, "PRIVATE", private)
    monkeypatch.setattr(controller, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(controller, "socket", SimpleNamespace(create_connection=connect))
    monkeypatch.setattr(controller, "subprocess", SimpleNamespace(run=run, PIPE=subprocess.PIPE))
    monkeypatch.setattr(controller.backup, "_download", download)
    monkeypatch.setattr(controller, "confirm", state.confirm)
    monkeypatch.setattr(dr_switch, "switch_clients", state.switch)
    return state


def payload(client, action):
    assert len(client.requests) == 2
    assert client.requests[0] == ("status", b"") and client.requests[1][0] == action
    line, data = client.requests[1][1].split(b"\n", 1)
    header = json.loads(line)
    assert data == DB and header["db_bytes"] == len(DB)
    assert fmt.verify(fmt.decode(header["signed"]), client.bundle.public) == client.bundle.doc
    assert fmt.decode(header["runtime_key"]) == client.clear[WRAPPED]
    return header


def failure(client, capsys, expected):
    assert client.api.main(["--activate", "--json"]) == 1
    captured = capsys.readouterr()
    assert not captured.err and PRIVATE not in captured.out
    assert json.loads(captured.out) == {"ok": False, "step": expected}


def test_optional_qq_archive_is_checked_only_locally(client, monkeypatch):
    from deploy import qq_archive

    blob = (
        AGE + b"-> X25519 " + b"A" * 43 + b"\n" + b"B" * 43 + b"\n--- " + b"C" * 43 + b"\n" + b"f" * 500
    )
    sealed = {"format": 1, "created": 1_700_000_000, "sealed": fmt.encode(blob)}
    client.bundle.doc["secondary"] = sealed
    private = fmt.dump(
        {"files": {qq_archive._HISTORY: {"text": '{"account":"private-secondary-data","run_id":1}'}}}
    )
    client.clear[blob] = private
    key = fmt.decode(json.loads(client.bundle.secrets)["sign.key"])
    client.clear[client.sealed[client.name]] = fmt.sign(client.bundle.doc, key)

    def verify(raw, *, expected_created):
        assert raw == private and expected_created == sealed["created"]
        return {"history": True, "files": 20, "created": expected_created}

    monkeypatch.setattr(qq_archive, "validate_plaintext", verify)
    for activate in (True, False):
        packed = client.api.prepare(client.name, activate)
        assert private not in packed and fmt.encode(private).encode() not in packed
        header = json.loads(packed.split(b"\n", 1)[0])
        assert "secondary" not in header
        assert set(header.get("credentials", {})).issubset(fmt.CREDENTIALS)
        assert (
            fmt.decode(
                fmt.verify(fmt.decode(header["signed"]), client.bundle.public)["secondary"]["sealed"]
            )
            == blob
        )
    info = client.api.recover()
    assert info["secondary"] == {
        "status": "verified",
        "history": True,
        "files": 20,
        "checkpoint": "unchecked",
    }
    assert blob in client.decrypts
    assert all(
        private not in data and fmt.encode(private).encode() not in data for _, data in client.requests
    )
    assert "secondary" not in payload(client, "drill")


def test_secondary_scan_checkpoint_belongs_to_database(client):
    import sqlite3
    from contextlib import closing

    if not hasattr(sqlite3.Connection, "serialize"):
        pytest.skip("SQLite serialization unavailable")
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE history_control(id INTEGER PRIMARY KEY,run_id INTEGER);
            CREATE TABLE group_history_source(account TEXT);
            INSERT INTO history_control VALUES(1, 7);
            INSERT INTO group_history_source VALUES('same_account');
            """)
        database = db.serialize()
    state = {"account": "same_account", "run_id": 7}
    assert client.api._checkpoint(state, database) == "aligned"
    assert client.api._checkpoint({**state, "run_id": 6}, database) == "rescan"
    assert client.api._checkpoint({**state, "run_id": 8}, database) == "rescan"
    assert client.api._checkpoint({**state, "account": "other"}, database) == "rescan"
    assert client.api._checkpoint(state, b"invalid") == "unchecked"
    assert client.api._checkpoint(state, None) == "unchecked"


@pytest.mark.parametrize(
    "item",
    [
        None,
        {},
        {"format": 1, "sealed": "bad", "created": 1},
        {"format": 1, "sealed": "", "created": True},
        {"format": 1, "sealed": "", "created": 9_000_000_000},
    ],
)
def test_optional_qq_archive_damage_is_distinct_from_legacy_absence(client, item):
    assert client.api.secondary_status(client.bundle.doc) == {"status": "absent"}
    assert client.api.secondary_status({**client.bundle.doc, "secondary": item}) == {"status": "invalid"}
    assert not client.decrypts


def test_default_drill_does_not_send_credentials_or_redirect_clients(client, capsys):
    client.online = True
    assert client.api.main([]) == 0
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out and not captured.err
    assert not client.connections
    client.confirm.assert_not_called()
    client.switch.assert_not_called()
    header = payload(client, "drill")
    assert header["name"] == client.name
    assert set(header) == {"name", "signed", "runtime_key", "db_bytes"}
    for value in json.loads(client.bundle.secrets).values():
        assert value.encode() not in client.requests[-1][1]
    assert SEALED_SECRETS in client.decrypts


def test_explicit_activation_sends_verified_secrets_only_after_confirmation(client):
    report = client.api.recover(activate=True)
    assert report["phase"] == "active"
    header = payload(client, "activate")
    assert header["name"] == client.name
    assert header["credentials"] == json.loads(client.bundle.secrets)
    assert len(client.connections) == 4
    client.confirm.assert_called_once()
    client.switch.assert_called_once_with()


def test_interrupted_install_uses_its_pinned_snapshot_not_a_newer_upload(client):
    client.phase = "installing"
    client.pending = client.name
    newer = client.name.replace("20261220", "20261221")
    client.names.append(newer)
    client.api.recover(activate=True)
    assert payload(client, "activate")["name"] == client.pending
    assert ["get", newer] not in client.downloads


def test_unavailable_pending_snapshot_never_falls_back_to_another_database(client, capsys):
    client.phase = "installing"
    client.pending = client.name.replace("20261220", "20261219")
    failure(client, capsys, "unknown_backup")
    assert client.requests == [("status", b"")]
    assert client.downloads == [["list-system"]] and not client.decrypts
    client.confirm.assert_not_called()
    client.switch.assert_not_called()


def test_catalog_does_not_contact_admin_or_decrypt_anything(client, capsys):
    assert client.api.main(["--list"]) == 0
    assert capsys.readouterr().out.strip() == client.name
    assert client.downloads == [["list-system"]]
    assert not client.connections and not client.requests and not client.decrypts
    client.switch.assert_not_called()


@pytest.mark.parametrize("phase", ["empty", "installed", "active"])
def test_reachable_primary_blocks_before_standby_or_decryption(client, capsys, phase):
    client.phase = phase
    client.online = True
    failure(client, capsys, "primary_online")
    assert not client.requests and not client.downloads and not client.decrypts
    client.switch.assert_not_called()
    client.confirm.assert_not_called()


@pytest.mark.parametrize("phase", ["empty", "installed", "active"])
def test_primary_returns_during_confirmation_blocks_takeover(client, capsys, phase):
    client.phase = phase
    client.revive = True
    failure(client, capsys, "primary_online")
    client.confirm.assert_called_once()
    assert client.requests == [("status", b"")]
    client.switch.assert_not_called()


@pytest.mark.parametrize("phase", ["empty", "installed", "active"])
def test_decline_never_sends_secrets_or_starts_standby(client, capsys, phase):
    client.phase = phase
    client.confirmed = False
    failure(client, capsys, "cancelled")
    assert client.requests == [("status", b"")]
    client.switch.assert_not_called()


@pytest.mark.parametrize("fault", ["signature", "system_hash", "sealed_db_hash", "snapshot_hash", "key"])
def test_tampering_never_reaches_standby_or_confirmation(client, capsys, fault):
    system = client.sealed[client.name]
    if fault == "signature":
        signed = bytearray(client.clear[system])
        signed[len(fmt.MAGIC)] ^= 1
        client.clear[system] = bytes(signed)
    elif fault == "system_hash":
        client.sealed[client.name] += b"corruption"
    elif fault == "sealed_db_hash":
        client.sealed[client.database] += b"corruption"
    elif fault == "snapshot_hash":
        client.clear[SEALED_DB] += b"corruption"
    else:
        client.clear[SEALED_SECRETS] = fmt.dump(
            {
                **json.loads(client.bundle.secrets),
                "sign.key": fmt.encode(Ed25519PrivateKey.generate().private_bytes_raw()),
            }
        )
    failure(client, capsys, "verification")
    assert client.requests == [("status", b"")]
    if fault == "system_hash":
        assert not client.decrypts
    elif fault == "signature":
        assert client.decrypts == [system]
    elif fault == "sealed_db_hash":
        assert SEALED_DB not in client.decrypts
    client.confirm.assert_not_called()
    client.switch.assert_not_called()


@pytest.mark.parametrize("phase", ["installed", "active"])
def test_resume_never_replays_old_snapshot_even_when_a_backup_is_named(client, phase):
    client.phase = phase
    client.api.recover(activate=True, name=client.name)
    assert client.requests == [("status", b""), ("resume", b"")]
    assert not client.downloads and not client.decrypts
    client.switch.assert_called_once_with()


def test_failed_local_switch_retries_only_resume(client, capsys):
    client.switch.side_effect = [RuntimeError(PRIVATE), None]
    failure(client, capsys, "clients")
    assert client.phase == "active"
    client.requests.clear()
    client.downloads.clear()
    client.decrypts.clear()
    assert client.api.recover(activate=True)["phase"] == "active"
    assert client.requests == [("status", b""), ("resume", b"")]
    assert not client.downloads and not client.decrypts
    assert client.switch.call_count == 2


@pytest.mark.parametrize("field", ["active", "web"])
def test_clients_wait_for_active_and_ready_report(client, capsys, field):
    setattr(client, field, False)
    failure(client, capsys, "verification")
    client.switch.assert_not_called()
