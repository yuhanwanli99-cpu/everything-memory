"""Offline deployment routing. All paths, credentials, SSH and launchers are synthetic."""

import json
import subprocess
import sys
import tomllib
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from starlette.testclient import TestClient

import run
from deploy import windows_link
from everything import deployment, go_credentials, mcp_server, qq_config, runtime, webapp
from everything.generator import Model
from everything.memory import Memory

GO = "synthetic-go-value"
QQ = "synthetic-qq-value"
BOT = {"app_id": "12345", "secret": QQ, "mode": "open"}
SSH = [
    "ssh.exe",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "everything-mcp",
]


@pytest.fixture
def site(tmp_path, monkeypatch, capsys, caplog):
    data = tmp_path / "synthetic data"
    data.mkdir()
    personal, demo = data / "personal.sqlite3", data / "demo.sqlite3"
    flag = data / "server.json"
    creds = tmp_path / "synthetic credentials"
    creds.mkdir()
    env = {"CREDENTIALS_DIRECTORY": str(creds), go_credentials.KEY_NAME: "synthetic-desktop"}
    platform = SimpleNamespace(name="nt", getenv=env.get)
    monkeypatch.setattr(deployment, "os", platform)
    monkeypatch.setattr(deployment, "LINK_FLAG", flag)
    for module in (deployment, runtime):
        monkeypatch.setattr(module, "PERSONAL_DB", personal)
    for module in (runtime, webapp, mcp_server):
        monkeypatch.setattr(module, "DEFAULT_DB", demo)
    monkeypatch.setattr(go_credentials, "getenv", env.get)
    for module, method in (
        (go_credentials, "_dsh_key"),
        (go_credentials, "_legacy_key"),
        (qq_config.Settings, "load"),
        (mcp_server, "open_memory"),
        (runtime, "open_memory"),
    ):
        monkeypatch.setattr(module, method, Mock(side_effect=AssertionError(method)))
    ssh = Mock(return_value=0)
    monkeypatch.setattr(subprocess, "call", ssh)
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "socket", Mock(socket=Mock(side_effect=AssertionError("local listener"))))
    monkeypatch.setattr(windows_link, "main", Mock(return_value=0))
    yield SimpleNamespace(
        personal=personal,
        demo=demo,
        flag=flag,
        creds=creds,
        env=env,
        platform=platform,
        ssh=ssh,
        link=windows_link.main,
    )
    logs = capsys.readouterr()
    for value in (GO, QQ):
        assert value not in logs.out + logs.err + caplog.text


def test_hosted_credentials_are_allowlisted_and_never_fall_back_to_desktop(site):
    key = site.creds / "go.key"
    key.write_text(f" {GO}\n", encoding="utf-8")
    (site.creds / "other.key").write_text("another service", encoding="utf-8")
    for disabled in ("0", "true", " 1", ""):
        site.env["EVERYTHING_VPS"] = disabled
        assert not deployment.hosted()
        assert deployment.credential("go.key") == ""
        assert go_credentials.load_key() == ("synthetic-desktop", "env")
    site.env["EVERYTHING_VPS"] = "1"
    assert deployment.hosted()
    for name in ("other.key", "../go.key", "./go.key", str(key)):
        assert deployment.credential(name) == ""
    assert go_credentials.load_key() == (GO, "systemd")
    key.write_text("rotated-value", encoding="utf-8")
    assert go_credentials.load_key() == ("rotated-value", "systemd")
    for invalid in (b"", b"bad\nvalue", b"\xff"):
        key.write_bytes(invalid)
        assert go_credentials.load_key() == ("", "")
    key.unlink()
    assert go_credentials.load_key() == ("", "")
    key.write_text(GO, encoding="utf-8")
    for invalid in ("", "relative", None):
        site.env["CREDENTIALS_DIRECTORY"] = invalid
        assert go_credentials.load_key() == ("", "")


def test_server_qq_is_enabled_open_and_immutable(site):
    settings = qq_config.ServerSettings()
    config = site.creds / "qq.json"
    config.write_text(json.dumps(BOT), encoding="utf-8")
    with pytest.raises(ValueError):
        settings.load()
    site.env["EVERYTHING_VPS"] = "1"
    bot = settings.load()
    assert bot == qq_config.Bot(**BOT)
    assert bot.owner is None and bot.enabled and QQ not in repr(bot)
    with pytest.raises(ValueError, match="只读"):
        settings.save(qq_config.Bot("54321", "different"))
    assert settings.load() == bot
    for invalid in (
        {**BOT, "mode": "chat"},
        {**BOT, "owner": "someone"},
        {**BOT, "enabled": False},
        {**BOT, "enabled": 1},
        {**BOT, "extra": GO},
        None,
    ):
        config.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(ValueError, match="QQ 私聊凭据") as exc:
            settings.load()
        assert QQ not in str(exc.value) and GO not in str(exc.value)
    config.unlink()
    with pytest.raises(ValueError, match="QQ 私聊凭据"):
        settings.load()


def test_link_flag_routes_only_the_resolved_personal_database_on_windows(site):
    assert not deployment.linked(site.personal)
    site.flag.write_text("{}", encoding="utf-8")
    assert deployment.linked(site.personal.parent / "dir" / ".." / site.personal.name)
    assert not deployment.linked(site.demo)
    assert not deployment.linked(site.creds / site.personal.name)
    site.platform.name = "posix"
    assert not deployment.linked(site.personal)


@pytest.mark.parametrize("hosted", [False, True])
def test_web_status_and_all_client_formats_agree_on_transport(site, hosted):
    site.env["EVERYTHING_VPS"] = "1" if hosted else "0"
    memory = Memory(site.personal)
    with TestClient(
        webapp.create_app(memory, model=Model("", "")), base_url="http://127.0.0.1:18428"
    ) as client:
        response = client.get("/api/status")
        assert response.status_code == 200
        status = response.json()
    assert status["app"] == "everything-memory" and status["demo"] is False
    assert status["deployment"]["kind"] == ("vps" if hosted else "local")
    configs = webapp.client_configs(site.personal, vectors=False)
    assert all(status[key] == value for key, value in configs.items())
    generic = configs["mcp"]["mcpServers"]["everything"]
    command = [generic["command"], *generic["args"]]
    codex = tomllib.loads(configs["codex"])["mcp_servers"]["everything"]
    assert [codex["command"], *codex["args"]] == command
    assert configs["opencode"]["mcp"]["servers"]["everything"]["command"] == command
    assert configs["opencode_v1"]["mcp"]["everything"]["command"] == command
    if hosted:
        assert command == SSH and codex["startup_timeout_sec"] >= 45
        assert status["deployment"]["mcp_alias"] == SSH[-1]
        assert configs == webapp.client_configs(site.personal, vectors=True)
    else:
        assert command[1].endswith("everything_mcp.py")
        assert command[2:] == ["--read-only", "--db", str(site.personal.resolve()), "--no-vector"]
    site.ssh.assert_not_called()


@pytest.mark.parametrize("exit_code", [0, 255])
def test_linked_read_only_mcp_propagates_ssh_exit_without_local_fallback(site, exit_code):
    site.flag.touch()
    site.ssh.return_value = exit_code
    with pytest.raises(SystemExit) as exc:
        mcp_server.main(["--db", str(site.personal), "--read-only", "--no-vector"])
    assert exc.value.code == exit_code
    site.ssh.assert_called_once_with(SSH)
    mcp_server.open_memory.assert_not_called()
    assert not site.personal.exists()


@pytest.mark.parametrize("flags", [[], ["--allow-delete"], ["--read-only", "--allow-delete"]])
def test_linked_mcp_rejects_write_and_delete_before_starting_any_server(site, flags):
    site.flag.touch()
    with pytest.raises(SystemExit) as exc:
        mcp_server.main(["--db", str(site.personal), *flags])
    assert exc.value.code == 2
    site.ssh.assert_not_called()
    mcp_server.open_memory.assert_not_called()


def test_demo_mcp_is_still_local_after_migration(site, monkeypatch):
    site.flag.touch()
    store = Mock()
    build = Mock()
    monkeypatch.setattr(mcp_server, "open_memory", store)
    monkeypatch.setattr(mcp_server, "build_server", build)
    mcp_server.main(["--db", str(site.demo), "--read-only", "--no-vector"])
    store.assert_called_once_with(site.demo, vectors=False)
    build.assert_called_once_with(store.return_value, read_only=True, allow_delete=False)
    build.return_value.run.assert_called_once_with(transport="stdio")
    site.ssh.assert_not_called()


@pytest.mark.parametrize("flags", [[], ["--open"], ["--open-qq"], ["--stop"]])
def test_personal_launcher_routes_to_tunnel_without_opening_old_database(site, flags, monkeypatch):
    site.flag.touch()
    site.link.return_value = 7
    monkeypatch.setattr(sys, "argv", ["run.py", "--personal", *flags])
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == 7
    site.link.assert_called_once_with(flags)
    assert not site.personal.exists()


@pytest.mark.parametrize(
    "flags",
    [
        ["--no-chat"],
        ["--no-summary"],
        ["--no-vector"],
        ["--port", "18429"],
        ["--port", "18429", "--stop"],
        [],
    ],
)
def test_personal_migration_cannot_be_bypassed_with_other_local_flags(site, flags, monkeypatch):
    site.flag.touch()
    args = ["--personal", *flags] if flags else ["--db", str(site.personal)]
    monkeypatch.setattr(sys, "argv", ["run.py", *args])
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == 2
    site.link.assert_not_called()
    assert not site.personal.exists()


@pytest.mark.parametrize("empty", [False, True])
def test_hosted_launcher_never_creates_or_starts_an_empty_database(site, empty, monkeypatch):
    site.platform.name = "posix"
    site.env["EVERYTHING_VPS"] = "1"
    if empty:
        site.personal.touch()
    monkeypatch.setattr(sys, "argv", ["run.py", "--personal"])
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == 2
    site.link.assert_not_called()
    assert site.personal.exists() is empty


def test_supervision_distinguishes_stopped_workers_from_platform_denials():
    qq = Mock()
    model = Mock()
    model.process.poll.return_value = None
    for task in (qq.task, qq.connection, qq.worker):
        task.done.return_value = False
    qq.chat.worker.is_alive.return_value = True
    assert not run._worker_failed(qq, model)
    qq.connection.done.return_value = True
    qq.connection.cancelled.return_value = False
    qq.connection.exception.return_value = None
    assert not run._worker_failed(qq, model)
    qq.connection.exception.return_value = RuntimeError()
    assert run._worker_failed(qq, model)
    qq.connection.cancelled.return_value = True
    qq.connection.exception.side_effect = AssertionError("called on cancelled task")
    assert run._worker_failed(qq, model)
    qq.connection = None
    for task in (qq.task, qq.worker):
        task.done.return_value = True
        assert run._worker_failed(qq, model)
        task.done.return_value = False
    qq.chat.worker.is_alive.return_value = False
    assert run._worker_failed(qq, model)
    qq.chat.worker.is_alive.return_value = True
    model.process.poll.return_value = 1
    assert run._worker_failed(qq, model)


def test_systemd_heartbeats_only_use_the_notify_socket(monkeypatch):
    sockets = MagicMock()
    monkeypatch.setattr(run, "socket", sockets)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    run._notify_systemd(b"WATCHDOG=1")
    sockets.socket.assert_not_called()
    for configured, address in (("/run/status", "/run/status"), ("@test", "\0test")):
        monkeypatch.setenv("NOTIFY_SOCKET", configured)
        run._notify_systemd(b"WATCHDOG=1")
        peer = sockets.socket.return_value.__enter__.return_value
        peer.sendto.assert_called_with(b"WATCHDOG=1", address)
