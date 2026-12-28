"""Synthetic Ed25519 keys and offline substitutes for the DB, age, and SSH."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from deploy import dr_common as fmt
from deploy import dr_send as send

MAGIC = b"age-encryption.org/v1\n"
PRIVATE = b"SYNTHETIC-NOT-FOR-LOGS-0123456789"
IDENTITY = b"synthetic-identity-" + PRIVATE
RECIPIENT = "age1" + "q" * 58
STAMP = "20261227T013000Z"
PACKAGES = {"everything/__init__.py", "examples/__init__.py", "everything/example.py"}
REJECTED = (ValueError, send.db.BackupError)


def access_key():
    key = Ed25519PrivateKey.generate().public_key()
    return key.public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode("ascii")


def reference(kind, data):
    digest = hashlib.sha256(data).hexdigest()
    return {
        "name": f"everything-{STAMP}-{digest}.{kind}.age",
        "sha256": digest,
        "bytes": len(data),
    }


@pytest.fixture
def document():
    return {
        "format": 1,
        "platform": "debian13-x86_64-python3.13",
        "created_at": "2026-12-27T01:30:00+00:00",
        "runtime": {
            **reference("runtime", MAGIC + b"runtime"),
            "id": "b" * 64,
            "recipient": RECIPIENT,
            "wrapped": fmt.encode(MAGIC + b"sealed identity"),
        },
        "database": {
            **reference("sqlite3", MAGIC + b"database"),
            "ok": True,
            "snapshot_sha256": "a" * 64,
            "rows": {"records": 2},
            "summary_status": {"done": 1},
        },
        "access": {"web": access_key(), "mcp": access_key()},
        "units": {name: fmt.encode(b"unit") for name in fmt.UNITS},
        "files": {name: fmt.encode(b"code") for name in fmt.FILES | PACKAGES},
        "secrets": fmt.encode(MAGIC + b"sealed credentials"),
    }


def test_signature_rejects_changed_contents_header_and_wrong_verification_key(document):
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw()
    bundle = fmt.sign(document, signer.private_bytes_raw())
    assert fmt.verify(bundle, public) == document
    assert bundle == fmt.sign(dict(reversed(document.items())), signer.private_bytes_raw())
    for position in (0, len(fmt.MAGIC), -2):
        changed = bytearray(bundle)
        changed[position] ^= 1
        with pytest.raises((InvalidSignature, ValueError)):
            fmt.verify(bytes(changed), public)
    with pytest.raises(InvalidSignature):
        fmt.verify(bundle, Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    # Even a valid signature cannot authorize an unsafe restore path.
    document["files"]["../outside"] = fmt.encode(b"no")
    raw = fmt.dump(document)
    with pytest.raises(ValueError):
        fmt.verify(fmt.MAGIC + signer.sign(fmt.MAGIC + raw) + raw, public)


@pytest.mark.parametrize(
    "path",
    [
        "/etc/config",
        "everything/../run.py",
        r"examples\outside.py",
        "data/private.sqlite3",
        "everything/a.py\n",
        "examples/folder/script.py",
        ".venv/bin/python",
        "deploy/unknown.py",
    ],
)
def test_application_manifest_cannot_choose_arbitrary_paths(document, path):
    document["files"][path] = fmt.encode(b"bad")
    with pytest.raises(ValueError):
        fmt.validate(document)


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("database", "snapshot_sha256", "a" * 63),
        ("database", "bytes", True),
        ("database", "bytes", -2),
        ("runtime", "bytes", (4 << 30) + 1),
        ("runtime", "sha256", "0" * 64),
        ("runtime", "recipient", RECIPIENT + "\nextra"),
        ("runtime", "wrapped", fmt.encode(b"not age")),
        ("runtime", "id", "A" * 64),
        ("access", "mcp", "ssh-ed25519 " + "A" * 68),
        ("access", "web", access_key() + " comment"),
        ("access", "admin", access_key()),
        ("units", "unexpected.service", fmt.encode(b"bad")),
    ],
)
def test_invalid_references_access_keys_and_units(document, section, key, value):
    document[section][key] = value
    with pytest.raises(ValueError):
        fmt.validate(document)


@pytest.mark.parametrize("section", ["database", "runtime"])
@pytest.mark.parametrize("invalid", ["20260230T013000Z", "20261227T235999Z", "yesterday"])
def test_backup_date_must_be_exportable(document, section, invalid):
    ref = document[section]
    ref["name"] = ref["name"].replace(STAMP, invalid)
    with pytest.raises(ValueError):
        fmt.validate(document)


def test_references_and_access_roles_cannot_be_swapped_or_shared(document):
    database = document["database"]
    database["name"] = database["name"].replace(".sqlite3.age", ".runtime.age")
    with pytest.raises(ValueError):
        fmt.validate(document)
    database["name"] = database["name"].replace(".runtime.age", ".sqlite3.age")
    document["access"]["mcp"] = document["access"]["web"]
    with pytest.raises(ValueError):
        fmt.validate(document)


@pytest.fixture
def host(tmp_path, monkeypatch, document):
    # No lookup of runtime credentials, SSH configuration, live databases, or deployed source.
    for name in ("ROOT", "STATE", "SYSTEMD", "CONFIG"):
        path = tmp_path / name
        path.mkdir()
        monkeypatch.setattr(send, name, path)
    monkeypatch.setattr(send, "ACCESS", tmp_path / "access")
    monkeypatch.setattr(send.db, "RECIPIENT", send.CONFIG / "recipient.txt")
    monkeypatch.setattr(send.db, "RUNTIME", tmp_path / "scratch")
    send.db.RUNTIME.mkdir()
    send.db.RECIPIENT.write_text(RECIPIENT + "\n", encoding="ascii")
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw()
    (send.CONFIG / "sign.pub").write_bytes(public)
    secrets = {
        "sign.key": signer.private_bytes_raw(),
        "go.key": PRIVATE,
        "qq.json": fmt.dump(
            {
                "app_id": "12345",
                "secret": PRIVATE.decode(),
                "mode": "open",
                "enabled": True,
                "owner": None,
            }
        ),
    }
    for name, data in secrets.items():
        (credentials / name).write_bytes(data)
    monkeypatch.setattr(
        send,
        "os",
        SimpleNamespace(environ={"CREDENTIALS_DIRECTORY": str(credentials)}, umask=lambda mode: 0o077),
    )
    for name, value in document["files"].items():
        path = send.ROOT / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(fmt.decode(value))
    for name, value in document["units"].items():
        (send.SYSTEMD / name).write_bytes(fmt.decode(value))
    (send.ROOT / "data").mkdir()
    (send.ROOT / "data" / "private").write_bytes(PRIVATE)
    (send.ROOT / ".env").write_bytes(PRIVATE)
    (send.ROOT / "everything" / "config.json").write_bytes(PRIVATE)
    web, mcp = document["access"]["web"], document["access"]["mcp"]
    send.ACCESS.write_text(
        f"# ignored\n{access_key()} unrelated\n"
        f'restrict,command="/usr/bin/python3 -I /opt/everything/deploy/stdio_bridge.py" {mcp} mcp\n'
        f'restrict,command="/usr/bin/socat STDIO UNIX-CONNECT:/run/everything-ui/web.sock" {web} web\n',
        encoding="utf8",
    )
    state = SimpleNamespace(
        events=[],
        envelopes={},
        published={},
        secrets=secrets,
        public=public,
        fail=None,
        current=document["runtime"]["id"],
        exists=b'{"ok":true}\n',
        ack=fmt.dump,
    )

    def event(stage):
        state.events.append(stage)
        if stage == state.fail:
            raise RuntimeError(PRIVATE.decode())

    def database(folder):
        assert folder == send.db.RUNTIME
        event("database")
        return document["database"]

    def write_runtime(root, destination):
        assert root == send.ROOT
        event("build")
        destination.write_bytes(b"synthetic tar")
        return state.current

    def envelope(data):
        sealed = MAGIC + hashlib.sha256(data).digest()
        state.envelopes[sealed] = data
        return sealed

    def process(args, *, check, timeout, capture_output, env, stdin=None, input=None):
        assert check is True and timeout > 0 and capture_output is True
        assert "CREDENTIALS_DIRECTORY" not in env and PRIVATE.decode() not in str(args)
        if args == ["/usr/bin/age-keygen"]:
            result = IDENTITY
        elif args == ["/usr/bin/age-keygen", "-y"]:
            assert input == IDENTITY
            result = ("age1" + "p" * 58 + "\n").encode("ascii")
        elif args[:2] == [send.AGE, "-r"]:
            assert args[2:4] == ["age1" + "p" * 58, "-o"]
            Path(args[4]).write_bytes(envelope(Path(args[5]).read_bytes()))
            result = b""
        elif args == [send.AGE, "-R", str(send.db.RECIPIENT)]:
            event("wrap")
            result = envelope(input)
        else:
            assert args[: len(send.SSH)] == send.SSH
            action, digest, size = args[len(send.SSH) :]
            event(action)
            if action == "has-runtime":
                assert stdin == subprocess.DEVNULL
                uploaded = state.published["runtime"]
                assert size == str(len(uploaded)) and digest == hashlib.sha256(uploaded).hexdigest()
                result = state.exists
            else:
                assert action in {"put-runtime", "put-system"}
                kind = action.removeprefix("put-")
                raw = stdin.read()
                assert raw in state.envelopes and PRIVATE not in raw
                assert size == str(len(raw)) and digest == hashlib.sha256(raw).hexdigest()
                state.published[kind] = raw
                result = state.ack({"ok": True, **reference(kind, raw)})
        return SimpleNamespace(stdout=result)

    monkeypatch.setattr(send.db, "_private_workspace", lambda: nullcontext(send.db.RUNTIME))
    monkeypatch.setattr(send.db, "_send", database)
    monkeypatch.setattr(send.dr_runtime, "runtime_id", lambda root: state.current)
    monkeypatch.setattr(send.dr_runtime, "write_runtime", write_runtime)
    monkeypatch.setattr(send, "subprocess", SimpleNamespace(run=process, DEVNULL=subprocess.DEVNULL))
    yield state
    assert not list(send.db.RUNTIME.iterdir())
    assert not list(send.STATE.glob("build-*"))


def test_end_to_end_uses_independent_envelopes_and_only_intended_assets(host, document, capsys):
    assert send.main() == 0
    assert (send.STATE / "last-system-delivery").read_bytes() == b""
    output = capsys.readouterr()
    assert not output.err and PRIVATE.decode() not in output.out
    snapshot, status = map(json.loads, output.out.splitlines())
    assert snapshot == document["database"]
    assert status["ok"] is status["runtime_uploaded"] is True
    assert host.events[0] == "database" and host.events[-1] == "put-system"
    signed = host.envelopes[host.published["system"]]
    assert PRIVATE not in signed and fmt.encode(PRIVATE).encode() not in signed
    doc = fmt.verify(signed, host.public)
    assert doc["database"] == snapshot and doc["access"] == document["access"]
    assert doc["files"] == document["files"] and doc["units"] == document["units"]
    inner = host.envelopes[fmt.decode(doc["secrets"])]
    assert {name: fmt.decode(data) for name, data in json.loads(inner).items()} == host.secrets
    cached = (send.STATE / "runtime.json").read_bytes()
    assert PRIVATE not in cached and fmt.encode(IDENTITY).encode() not in cached
    assert json.loads(cached) == doc["runtime"]
    assert host.envelopes[fmt.decode(doc["runtime"]["wrapped"])] == IDENTITY


def test_optional_bridge_snapshot_precedes_sqlite_and_stays_encrypted(host, monkeypatch):
    from deploy import qq_archive

    (send.ROOT / "deploy/qq_archive.py").write_bytes(b"# optional export reader")
    sealed = (
        MAGIC
        + b"-> X25519 "
        + b"A" * 43
        + b"\n"
        + b"B" * 43
        + b"\n--- "
        + b"C" * 43
        + b"\n"
        + b"f" * 500
    )

    def snapshot():
        assert not host.events
        return 1_700_000_000, sealed

    monkeypatch.setattr(qq_archive, "read_fresh", snapshot)
    assert send.main() == 0
    doc = fmt.verify(host.envelopes[host.published["system"]], host.public)
    assert doc["secondary"] == {"format": 1, "created": 1_700_000_000, "sealed": fmt.encode(sealed)}
    assert "deploy/qq_archive.py" not in doc["files"]
    assert "secondary" not in doc["units"]
    assert PRIVATE not in fmt.dump(doc)


@pytest.mark.parametrize(
    "failure", ["absent", "invalid", "bad_tuple", "plaintext", "bad_time", "too_large"]
)
def test_secondary_problem_does_not_drop_core_backup(host, monkeypatch, capsys, failure):
    from deploy import qq_archive

    (send.ROOT / "deploy/qq_archive.py").write_bytes(b"# optional export reader")

    def snapshot():
        if failure == "invalid":
            raise ValueError(PRIVATE.decode())
        if failure == "bad_tuple":
            return (1_700_000_000,)
        if failure == "plaintext":
            return 1_700_000_000, PRIVATE * 100
        if failure == "bad_time":
            return True, PRIVATE
        if failure == "too_large":
            return 1_700_000_000, (
                MAGIC
                + b"-> X25519 "
                + b"A" * 43
                + b"\n"
                + b"B" * 43
                + b"\n--- "
                + b"C" * 43
                + b"\n"
                + b"q" * 90_000
            )
        return None

    if failure == "too_large":
        monkeypatch.setattr(fmt, "APP_LIMIT", 100_000)
    monkeypatch.setattr(qq_archive, "read_fresh", snapshot)
    assert send.main() == 0
    doc = fmt.verify(host.envelopes[host.published["system"]], host.public)
    assert "secondary" not in doc
    warning = capsys.readouterr().err
    assert "secondary_export" in warning and PRIVATE.decode() not in warning
    if failure == "too_large":
        assert "secondary_export_too_large" in warning


def test_access_duplicates_and_symlinked_source_are_rejected(host):
    with send.ACCESS.open("a", encoding="utf8") as file:
        file.write(
            f'restrict,command="/usr/bin/python3 -I /opt/everything/deploy/stdio_bridge.py" {access_key()}\n'
        )
    with pytest.raises(ValueError):
        send.access()
    os.symlink("../data/private", send.ROOT / "examples" / "fake.py")
    with pytest.raises(ValueError):
        send.packaged_files()


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": 1},
        {"enabled": False},
        {"mode": "chat"},
        {"owner": "unexpected"},
        {"app_id": "01"},
        {"secret": "tiny"},
    ],
)
def test_invalid_bot_configuration_rejected_before_wrapping(host, document, change):
    cred = Path(send.os.environ["CREDENTIALS_DIRECTORY"]) / "qq.json"
    cred.write_bytes(fmt.dump(json.loads(host.secrets["qq.json"]) | change))
    with pytest.raises(ValueError):
        send.package(document["database"], document["runtime"])
    assert not host.events


@pytest.mark.parametrize("bad_key", [b"  ", b"line1\nline2", b"x" * 4097])
def test_invalid_go_key_rejected(host, bad_key):
    with pytest.raises(ValueError):
        fmt.check_secrets(host.secrets | {"go.key": bad_key}, host.public)


def test_unexpected_credentials_and_signing_key_mismatch_are_rejected(host):
    for values in (
        {k: v for k, v in host.secrets.items() if k != "qq.json"},
        host.secrets | {"ssh.key": PRIVATE},
        host.secrets | {"sign.key": Ed25519PrivateKey.generate().private_bytes_raw()},
    ):
        with pytest.raises(ValueError):
            fmt.check_secrets(values, host.public)


def test_missing_credentials_never_publish_system_or_log_input(host, capsys):
    del send.os.environ["CREDENTIALS_DIRECTORY"]
    assert send.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.err) == {"ok": False, "error": "application"}
    assert PRIVATE.decode() not in output.err + output.out
    assert "put-system" not in host.events
    assert not (send.STATE / "last-system-delivery").exists()


def test_manifest_size_limit_enforced_before_sign_and_verify(document, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    key = signer.private_bytes_raw()
    signed = fmt.sign(document, key)
    monkeypatch.setattr(fmt, "APP_LIMIT", 32)
    with pytest.raises(ValueError):
        fmt.sign(document, key)
    with pytest.raises(ValueError):
        fmt.verify(signed, signer.public_key().public_bytes_raw())


def test_reuse_requires_unchanged_id_recipient_and_existing_remote_ciphertext(host):
    first, changed = send.runtime()
    assert changed is True
    host.events.clear()
    assert send.runtime() == (first, False)
    assert host.events == ["has-runtime"]
    host.exists = b'{"ok":false}'
    assert send.runtime()[1] is True
    assert host.events[-3:] == ["build", "put-runtime", "wrap"]
    host.events.clear()
    host.current = "c" * 64
    assert send.runtime()[0]["id"] == host.current
    send.db.RECIPIENT.write_text("age1" + "p" * 58, encoding="ascii")
    assert send.runtime()[0]["recipient"] != RECIPIENT
    assert host.events.count("build") == 2 and "has-runtime" not in host.events


@pytest.mark.parametrize("reply", [b'{"ok":1}', b'{"ok":false,"ok":true}', b'{"ok":true}' + b" " * 1500])
def test_malformed_existence_ack_never_reuses_cached_reference(host, reply):
    send.runtime()
    host.exists = reply
    try:
        _, uploaded = send.runtime()
    except REJECTED:
        return
    assert uploaded is True


@pytest.mark.parametrize(
    "mutation",
    [
        lambda ack: fmt.dump(ack | {"ok": 1}),
        lambda ack: fmt.dump(ack | {"sha256": "0" * 64}),
        lambda ack: fmt.dump(ack | {"bytes": ack["bytes"] + 1}),
        lambda ack: fmt.dump(ack | {"bytes": float(ack["bytes"])}),
        lambda ack: fmt.dump(ack | {"name": "../" + ack["name"]}),
        lambda ack: fmt.dump(ack | {"name": ack["name"].replace(".runtime.", ".sqlite3.")}),
        lambda ack: fmt.dump(ack | {"extra": PRIVATE.decode()}),
        lambda ack: b'{"ok":false,' + fmt.dump(ack)[1:],
        lambda ack: fmt.dump(ack) + b" " * 1500,
    ],
)
def test_forged_publish_ack_does_not_replace_known_good_cache(host, mutation):
    send.runtime()
    cache = send.STATE / "runtime.json"
    original = cache.read_bytes()
    host.current = "d" * 64
    host.ack = mutation
    with pytest.raises(REJECTED):
        send.runtime()
    assert cache.read_bytes() == original


@pytest.mark.parametrize(
    "failure,stage",
    [
        ("database", "database"),
        ("build", "runtime"),
        ("put-runtime", "runtime"),
        ("signing_key", "application"),
        ("put-system", "publish"),
    ],
)
def test_failure_only_exposes_stage_and_prior_verified_snapshot(host, capsys, failure, stage):
    host.fail = failure
    if failure == "signing_key":
        (send.CONFIG / "sign.pub").write_bytes(PRIVATE)
    assert send.main() == 1
    output = capsys.readouterr()
    assert json.loads(output.err) == {"ok": False, "error": stage}
    assert PRIVATE.decode() not in output.out + output.err
    assert len(output.out.splitlines()) == int(stage != "database")
    assert "system" not in host.published
