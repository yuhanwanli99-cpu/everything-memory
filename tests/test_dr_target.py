"""Standby controller tests. Synthetic signed data, isolated paths, no native services."""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from deploy import dr_common as fmt

DB = b"synthetic SQLite recovery fixture"
RUNTIME = b"age-encryption.org/v1\nsynthetic archive"
AGE_KEY = b"AGE-SECRET-KEY-1-DO-NOT-PRINT"
PRIVATE = b"synthetic-secret-never-print"
RECIPIENT = "age1" + "a" * 58
NAME = "everything-20261220T010203Z-" + "a" * 64 + ".system.age"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _reference(data, kind):
    return {
        "name": f"everything-20261220T010203Z-{sha(data)}.{kind}.age",
        "sha256": sha(data),
        "bytes": len(data),
    }


def _public():
    return (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
        .decode()
    )


def _controller(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "deploy" / "dr_target.py"
    spec = importlib.util.spec_from_file_location("deploy._isolated_dr_target", path)
    controller = importlib.util.module_from_spec(spec)
    # Never replace native modules for unrelated tests, even when running on Windows.
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=Mock()))
        patch.setitem(
            sys.modules, "pwd", SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=41, pw_gid=42))
        )
        spec.loader.exec_module(controller)
    return controller


def _sandbox(t, tmp):
    """Model Unix ownership and directory links without changing host privileges."""
    owners, modes, links = {}, {}, {}

    class SandboxPath(type(tmp)):
        def chmod(self, mode, **kwargs):
            modes[os.lstat(self).st_ino] = mode

        def lstat(self):
            info = os.lstat(self)
            fields = list(info)
            fields[0] = stat.S_IFMT(info.st_mode) | modes.get(info.st_ino, 0o644)
            fields[4:6] = owners.get(info.st_ino, (0, 0))
            return os.stat_result(fields)

        def symlink_to(self, target, target_is_directory=False):
            assert target_is_directory and target == t.DATA
            self.mkdir()
            links[os.stat(self).st_ino] = target

        def resolve(self, strict=False):
            if self.name == "data" and self.exists() and os.stat(self).st_ino in links:
                return links[os.stat(self).st_ino]
            return super().resolve(strict=strict)

    def own(path, uid, gid):
        assert path.is_relative_to(tmp)
        owners[os.lstat(path).st_ino] = uid, gid

    def temp(*, dir, **kwargs):
        parent = tmp / "run" if str(dir) == "/run" else Path(dir)
        assert parent.is_relative_to(tmp)
        return tempfile.TemporaryDirectory(dir=parent, **kwargs)

    def open_read(path, flags):
        assert path.is_relative_to(tmp)
        if path == t.STATE:
            return -1
        assert path.parent == t.VAULT
        return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))

    root = SandboxPath(tmp)
    for name in ("STATE", "VAULT", "APP", "DATA", "SECRETS", "BACKUP", "CACHE", "UNITS"):
        setattr(t, name, root / name)
    t.TRUST = root / "sign.pub"
    t.ACCESS = root / "link" / "authorized_keys"
    for path in (t.STATE, t.VAULT, t.UNITS, t.ACCESS.parent, root / "run"):
        path.mkdir()
    t.Path = SandboxPath
    t.os = SimpleNamespace(
        path=os.path,
        O_RDONLY=0,
        O_DIRECTORY=1,
        O_NOFOLLOW=2,
        O_NONBLOCK=4,
        open=open_read,
        fdopen=os.fdopen,
        fstat=os.fstat,
        link=os.link,
        fsencode=os.fsencode,
        fsync=Mock(),
        close=lambda fd: None if fd == -1 else os.close(fd),
        getuid=lambda: 0,
        geteuid=lambda: 0,
        chown=own,
        umask=Mock(),
        urandom=lambda size: b"x" * size,
    )
    t.tempfile = SimpleNamespace(TemporaryDirectory=temp)
    t.shutil = SimpleNamespace(
        copyfile=shutil.copyfile, disk_usage=Mock(return_value=SimpleNamespace(free=10**11))
    )
    t.time = SimpleNamespace(sleep=Mock())
    return owners, modes


@pytest.fixture
def host(tmp_path, monkeypatch, capsys):
    t = _controller(monkeypatch)
    owners, modes = _sandbox(t, tmp_path)
    key = Ed25519PrivateKey.generate()
    t.TRUST.write_bytes(key.public_key().public_bytes_raw())
    credentials = {
        "sign.key": key.private_bytes_raw(),
        "go.key": PRIVATE,
        "qq.json": fmt.dump(
            {"mode": "open", "enabled": True, "owner": None, "app_id": "123", "secret": PRIVATE.decode()}
        ),
    }
    doc = {
        "format": 1,
        "platform": "debian13-x86_64-python3.13",
        "created_at": "2026-12-20T01:02:03+00:00",
        "runtime": dict(
            _reference(RUNTIME, "runtime"),
            id=sha(b"id"),
            recipient=RECIPIENT,
            wrapped=fmt.encode(RUNTIME),
        ),
        "database": dict(
            _reference(RUNTIME + DB, "sqlite3"),
            snapshot_sha256=sha(DB),
            rows={"chat_turns": 2, "records": 1},
            summary_status={"done": 1},
        ),
        "access": {"web": _public(), "mcp": _public()},
        "units": {name: fmt.encode(b"synthetic unit\n") for name in fmt.UNITS},
        "files": {
            name: fmt.encode(b"synthetic file\n")
            for name in fmt.FILES
            | {"everything/__init__.py", "everything/erasure.py", "examples/__init__.py"}
        },
        "secrets": fmt.encode(RUNTIME),
    }
    doc["files"]["everything/erasure.py"] = fmt.encode(
        b"# synthetic\r\nHISTORICAL_CONSENT_VERSION = 1\r\n"
    )
    (t.VAULT / doc["runtime"]["name"]).write_bytes(RUNTIME)
    restored = {
        "ok": True,
        "sha256": sha(DB),
        "rows": dict(doc["database"]["rows"]),
        "summary_status": {"done": 1},
        "qq_turns": 1,
        "bge_vectors": 1,
        "mcp_search": True,
        "mcp_get": True,
        "mcp_read_only": True,
        "fts_ok": True,
    }
    h = SimpleNamespace(
        t=t,
        doc=doc,
        db=t.DATA / "personal.sqlite3",
        owners=owners,
        modes=modes,
        timer=0,
        erasure_modes=[],
        curl_error=False,
        report={
            "ok": True,
            "restored": restored,
            "web_ready": True,
            "qwen_ready": True,
            "summary_ready": True,
            "bge_ready": True,
            "qq_imports": True,
        },
        web={
            "app": "everything-memory",
            "deployment": {"role": "recovered", "kind": "vps"},
            "chat": {"summary_ready": True, "ready": True},
            "demo": False,
            "qq": {"state": "connected"},
        },
    )
    sealed = {}

    def packet(activate=True, **changes):
        header = {
            "name": NAME,
            "signed": fmt.encode(fmt.sign(doc, key.private_bytes_raw())),
            "runtime_key": fmt.encode(AGE_KEY),
            "db_bytes": len(DB),
        }
        if activate:
            header["credentials"] = {name: fmt.encode(value) for name, value in credentials.items()}
        return fmt.dump({**header, **changes}) + b"\n" + DB

    def run(args, *, data=b"", **kwargs):
        exe = args[0]
        output, rc = b"", 0
        if exe == "/usr/bin/age":
            assert data == AGE_KEY and kwargs["pass_fds"]
            tar = Path(args[args.index("-o") + 1])
            assert tar.is_relative_to(tmp_path)
            tar.write_bytes(b"mock archive")
        elif exe == "/usr/bin/systemd-analyze":
            assert args[1] == "verify" and len(args[2:]) == len(fmt.UNITS)
        elif exe == "/usr/bin/systemd-creds":
            if args[1] == "encrypt":
                dest = Path(args[-1])
                assert dest.is_relative_to(tmp_path)
                token = sha(data).encode()
                sealed[token] = data
                dest.write_bytes(token)
            else:
                assert args[1] == "decrypt" and Path(args[-2]).is_relative_to(tmp_path)
                output = sealed[Path(args[-2]).read_bytes()]
        elif exe == "/usr/bin/systemd-run":
            assert {
                "User=everything",
                "PrivateNetwork=yes",
                "NoNewPrivileges=yes",
                "ProtectSystem=strict",
            } <= set(args)
            if "everything.erasure" in args:
                assert args[-1] == str(h.db) and "--setenv=EVERYTHING_RECOVERED=1" in args
                options = args[args.index("everything.erasure") + 1 : -1]
                assert options in ([], ["--verify-current"])
                h.erasure_modes.append("verify" if options else "reset")
                if getattr(h, "bad_journal", False):
                    raise ValueError("erasure")
                h.replayed = True
            else:
                assert args[-1] == "deploy.dr_probe"
                output = fmt.dump(h.report)
        elif exe == "systemctl":
            assert h.replayed
            assert t.state()["phase"] in {"installed", "active"}
            assert t.state()["consent_reset"] is True
            if "everything-backup.timer" in args:
                rc = h.timer
            if "everything-backup.service" in args:
                rc = getattr(h, "backup_exit", 0)
        elif exe == "curl":
            assert "--unix-socket" in args
            if h.curl_error:
                raise OSError(PRIVATE)
            output = fmt.dump(h.web)
        else:
            pytest.fail("unexpected command")
        return SimpleNamespace(stdout=output, returncode=rc)

    def call(action, payload=b"", *, error=False):
        t.sys = SimpleNamespace(
            argv=["controller", action], stdin=SimpleNamespace(buffer=io.BytesIO(payload))
        )
        rc = t.main()
        captured = capsys.readouterr()
        assert captured.err == "" and len(captured.out.splitlines()) == 1
        assert PRIVATE.decode() not in captured.out and AGE_KEY.decode() not in captured.out
        result = json.loads(captured.out)
        assert (rc, result["ok"]) == ((1, False) if error else (0, True)), result
        if error:
            assert set(result) == {"ok", "step"}
        return result

    t.run = Mock(side_effect=run)
    t.restore_runtime = Mock()
    t.runtime_id = Mock(return_value=doc["runtime"]["id"])
    t.setup_local_backup = Mock(side_effect=lambda _: t.BACKUP.mkdir(exist_ok=True))
    h.packet, h.call = packet, call
    return h


def test_drill_uses_isolated_probe_and_never_installs_or_starts_services(host):
    h, t = host, host.t
    assert h.call("status")["phase"] == "empty"
    report = h.call("drill", h.packet(False))
    assert report["phase"] == "drill" and report["database_identical"] and report["network_isolated"]
    assert report["turns"] == 2 and report["memories"] == 1
    assert t.state() == {"phase": "empty"}
    assert not any(p.exists() for p in (t.APP, t.DATA, t.BACKUP, t.CACHE, t.SECRETS, t.ACCESS))
    assert not list(t.APP.parent.glob(".everything-dr-*"))
    t.setup_local_backup.assert_not_called()
    for invocation in t.run.call_args_list:
        assert invocation.args[0][0] not in ("systemctl", "curl")
        assert PRIVATE not in invocation.kwargs.get("data", b"")


@pytest.mark.parametrize("source", [None, b"# legacy\n", b"HISTORICAL_CONSENT_VERSION = 10\n"])
def test_old_signed_archives_are_drill_only(host, source):
    files = host.doc["files"]
    if source is None:
        del files["everything/erasure.py"]
    else:
        files["everything/erasure.py"] = fmt.encode(source)
    assert host.call("drill", host.packet(False))["phase"] == "drill"
    host.t.run.reset_mock()
    for action in ("activate", "stage-ha"):
        assert host.call(action, host.packet(), error=True)["step"] == "erasure"
        assert host.t.state() == {"phase": "empty"}
        assert not (host.t.STATE / "ha-managed").exists()
        assert not host.t.APP.exists() and not host.t.SECRETS.exists()
    host.t.run.assert_not_called()


def test_stage_ha_keeps_automatic_takeover_separate(host):
    result = host.call("stage-ha", host.packet())
    assert result["phase"] == "installed" and result["automatic"]
    assert host.call("resume", error=True)["step"] == "automatic"
    assert not host.erasure_modes
    assert not any(c.args[0][0] == "systemctl" for c in host.t.run.call_args_list)


def test_activate_then_resume_does_not_import_again_even_after_new_writes(host):
    h, t = host, host.t
    packet = h.packet()
    report = h.call("activate", packet)
    assert report["phase"] == "active" and report["qq_ready"] and report["backup_ready"]
    assert h.db.read_bytes() == DB and t.state()["phase"] == "active"
    assert t.ACCESS.read_bytes() == t.access(h.doc)
    assert (t.UNITS / "everything.service").read_bytes().endswith(t.SERVICE_LIMITS)
    h.db.write_bytes(b"new conversation")
    h.call("activate", packet, error=True)
    assert h.call("resume")["phase"] == "active"
    assert h.erasure_modes == ["reset", "verify"]
    assert h.db.read_bytes() == b"new conversation"
    t.restore_runtime.assert_called_once()


@pytest.mark.parametrize("problem", ["old_app", "unmarked", "invalid_flag"])
def test_resume_rejects_unsupported_installed_app_or_unknown_reset_state(host, problem):
    assert host.call("activate", host.packet())["phase"] == "active"
    if problem == "old_app":
        (host.t.APP / "everything/erasure.py").write_bytes(b"# legacy\n")
    else:
        state = host.t.state()
        if problem == "unmarked":
            del state["consent_reset"]
        else:
            state["consent_reset"] = 1
        host.t.commit(state)
    host.t.run.reset_mock()
    assert host.call("resume", error=True)["step"] == "erasure"
    host.t.run.assert_not_called()


def test_resume_still_requires_current_ledger_without_resetting_grants(host):
    assert host.call("activate", host.packet())["phase"] == "active"
    host.t.run.reset_mock()
    host.bad_journal = True
    assert host.call("resume", error=True)["step"] == "erasure"
    assert not any(c.args[0][0] == "systemctl" for c in host.t.run.call_args_list)
    host.bad_journal = False
    assert host.call("resume")["phase"] == "active"
    assert host.erasure_modes == ["reset", "verify", "verify"]


@pytest.mark.parametrize("phase", ["empty", "installing"])
def test_resume_cannot_start_uninstalled_target(host, phase):
    if phase == "installing":
        host.t.commit({"phase": phase, "pending": NAME})
    host.call("resume", error=True)
    host.t.run.assert_not_called()


@pytest.mark.parametrize("bad", ["missing_secrets", "extra_secrets", "type", "name", "signature", "key"])
def test_reject_bad_manifest_and_drill_secrets_before_extraction(host, bad):
    changes = {
        "type": {"db_bytes": True},
        "name": {"name": NAME.replace("system", "runtime")},
        "signature": {"signed": fmt.encode(b"unsigned")},
        "key": {"runtime_key": fmt.encode(b"bad")},
    }
    data = host.packet(bad != "missing_secrets", **changes.get(bad, {}))
    action = "drill" if bad == "extra_secrets" else "activate"
    assert host.call(action, data, error=True)["step"] == "manifest"
    host.t.run.assert_not_called()


@pytest.mark.parametrize("body", [DB[:-1], DB + b"x", b"x" + DB[1:]])
def test_db_length_hash_and_trailing_bytes_are_checked_before_restore(host, body):
    data = host.packet()[: -len(DB)] + body
    assert host.call("activate", data, error=True)["step"] == "database"
    host.t.run.assert_not_called()
    assert not host.db.exists()


def test_disk_capacity_runtime_and_lock_fail_closed_without_printing_private_details(host):
    h, t = host, host.t
    t.fcntl.flock.side_effect = BlockingIOError(PRIVATE)
    assert h.call("activate", h.packet(), error=True)["step"] == "lock"
    t.fcntl.flock.side_effect = None
    t.shutil.disk_usage.return_value.free = 0
    assert h.call("activate", h.packet(), error=True)["step"] == "space"
    t.shutil.disk_usage.return_value.free = 10**11
    (t.VAULT / h.doc["runtime"]["name"]).write_bytes(b"!" + RUNTIME[1:])
    assert h.call("activate", h.packet(), error=True)["step"] == "runtime_integrity"
    t.run.assert_not_called()


@pytest.mark.parametrize("collision", ["APP", "DATA", "BACKUP", "CACHE", "ACCESS", "SECRETS", "unit"])
def test_initial_install_will_not_overwrite_existing_paths(host, collision):
    t = host.t
    path = t.UNITS / fmt.UNITS[0] if collision == "unit" else getattr(t, collision)
    path.write_bytes(b"keep")
    assert host.call("activate", host.packet(), error=True)["step"] == "install_guard"
    assert path.read_bytes() == b"keep" and t.state()["phase"] == "empty"
    t.setup_local_backup.assert_not_called()


def test_web_outage_leaves_installed_state_and_resume_preserves_database(host):
    host.curl_error = True
    assert host.call("activate", host.packet(), error=True)["step"] == "web"
    assert host.t.state()["phase"] == "installed"
    host.db.write_bytes(b"later")
    host.curl_error = False
    assert host.call("resume")["phase"] == "active"
    assert host.erasure_modes == ["reset", "verify"]
    assert host.db.read_bytes() == b"later"


@pytest.mark.parametrize(
    "flag",
    [
        "mcp_read_only",
        "mcp_search",
        "mcp_get",
        "fts_ok",
        "qwen_ready",
        "bge_ready",
        "web_ready",
        "summary_ready",
        "qq_imports",
    ],
)
def test_passing_probe_requires_every_reported_invariant(host, flag):
    fields = host.report if flag in host.report else host.report["restored"]
    fields[flag] = False
    assert host.call("activate", host.packet(), error=True)["step"] == "probe"
    assert host.t.state()["phase"] == "empty"
    assert not host.db.exists()
    host.t.setup_local_backup.assert_not_called()


def test_empty_snapshot_may_have_no_record_to_fetch_and_drill_does_not_touch_live_db(host):
    host.doc["database"]["rows"]["records"] = 0
    host.report["restored"]["rows"]["records"] = 0
    host.report["restored"]["mcp_get"] = False
    host.t.DATA.mkdir()
    host.db.write_bytes(b"unrelated existing database")
    result = host.call("drill", host.packet(False))
    assert result["memories"] == 0 and result["mcp_get"] is False
    assert host.db.read_bytes() == b"unrelated existing database"


def _pause_before_start(host, monkeypatch):
    t = host.t
    real_commit = t.commit

    def interrupt(doc):
        if doc["phase"] == "installed":
            raise OSError(PRIVATE)
        real_commit(doc)

    with monkeypatch.context() as patch:
        patch.setattr(t, "commit", interrupt)
        host.call("activate", host.packet(), error=True)
    state = t.state()
    assert state["phase"] == "installing" and state["pending"] == NAME
    assert state["manifest_sha256"] == sha(fmt.dump(host.doc))
    assert state["snapshot_sha256"] == sha(DB)
    assert host.db.read_bytes() == DB
    assert not any(call.args[0][0] == "systemctl" for call in t.run.call_args_list)


def test_resume_installation_requires_same_name_manifest_and_snapshot(host, monkeypatch):
    _pause_before_start(host, monkeypatch)
    original = host.db.stat().st_ino
    other = NAME.replace("010203", "010204")
    assert host.call("activate", host.packet(name=other), error=True)["step"] == "install_guard"
    old = host.doc["created_at"]
    host.doc["created_at"] = "2026-12-20T03:00:00+00:00"
    assert host.call("activate", host.packet(), error=True)["step"] == "install_guard"
    host.doc["created_at"] = old
    assert host.call("activate", host.packet())["phase"] == "active"
    assert host.db.stat().st_ino == original
    assert host.db.read_bytes() == DB


@pytest.mark.parametrize("conflict", ["-wal", "-shm", "-journal", "link", "content", "owner", "mode"])
def test_install_retry_never_replaces_existing_database_or_sidecars(host, monkeypatch, conflict):
    _pause_before_start(host, monkeypatch)
    inode = host.db.stat().st_ino
    if conflict.startswith("-"):
        Path(str(host.db) + conflict).write_bytes(b"journal content")
    elif conflict == "link":
        os.link(host.db, host.db.parent / "another-link")
    elif conflict == "content":
        host.db.write_bytes(b"new conversation")
    elif conflict == "owner":
        host.owners[inode] = (1, 1)
    else:
        host.modes[inode] = 0o644
    expected = {item.name: item.read_bytes() for item in host.db.parent.iterdir()}
    assert host.call("activate", host.packet(), error=True)["step"] == "install_database"
    assert host.t.state()["phase"] == "installing" and host.db.stat().st_ino == inode
    assert {item.name: item.read_bytes() for item in host.db.parent.iterdir()} == expected


@pytest.mark.parametrize("failed", ["qq", "timer", "backup"])
def test_partial_start_can_resume_without_reinstalling(host, failed):
    if failed == "qq":
        host.web["qq"]["state"] = "offline"
    elif failed == "backup":
        host.backup_exit = 1
    else:
        host.timer = 1
    data = host.packet()
    result = host.call("activate", data)
    assert result["phase"] == "installed" and result["web_ready"]
    assert result["qq_ready" if failed == "qq" else "backup_ready"] is False
    assert host.t.state()["phase"] == "installed"
    host.db.write_bytes(b"messages accepted while partially online")
    host.call("activate", data, error=True)
    host.web["qq"]["state"] = "connected"
    host.timer = 0
    host.backup_exit = 0
    assert host.call("resume")["phase"] == "active"
    assert host.erasure_modes == ["reset", "verify"]
    assert host.db.read_bytes() == b"messages accepted while partially online"
    host.t.restore_runtime.assert_called_once()


def test_conflicting_unit_after_interrupted_install_is_never_replaced(host, monkeypatch):
    _pause_before_start(host, monkeypatch)
    unit = host.t.UNITS / "everything.service"
    unit.write_bytes(b"replacement")
    assert host.call("activate", host.packet(), error=True)["step"] == "install_app"
    assert unit.read_bytes() == b"replacement"
    assert host.t.state()["phase"] == "installing"


def test_missing_ledger_prevents_start_until_valid_resume(host):
    host.bad_journal = True
    assert host.call("activate", host.packet(), error=True)["step"] == "erasure"
    assert host.t.state()["phase"] == "installed"
    assert host.t.state()["consent_reset"] is False
    assert not any(c.args[0][0] == "systemctl" for c in host.t.run.call_args_list)
    host.bad_journal = False
    assert host.call("resume")["phase"] == "active"
    assert host.erasure_modes == ["reset", "reset"]
    assert b"EVERYTHING_RECOVERED=1" in (host.t.UNITS / "everything-mcp@.service").read_bytes()
