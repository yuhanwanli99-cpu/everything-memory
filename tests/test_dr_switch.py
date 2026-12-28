"""Temporary SSH settings, mock transport and fake managed processes only."""

import json
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import dr_switch as switch

SECRET = "synthetic-private"
CONFIG = (
    "# Previous address 192.0.2.71\r\n"
    "Host everything-web\r\n"
    "  HostName  192.0.2.71 # edge\r\n"
    "  User everything-link\r\n"
    "  IdentityFile ~/.ssh/synthetic-private\r\n"
    "\r\nHost everything-backups\r\n"
    "  HostName 198.51.100.72\r\n"
    "  User vault\r\n"
    "\nHost everything-mcp\n"
    "\tuser everything-link\n"
    "\thostname=192.0.2.71"
).encode("ascii")
UPDATED = CONFIG.replace(b"  192.0.2.71", b"  198.51.100.72").replace(b"=192.0.2.71", b"=198.51.100.72")
VALID = {
    "app": "everything-memory",
    "demo": False,
    "deployment": {"kind": "vps", "role": "recovered"},
}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    profile = tmp_path / SECRET
    config = profile / ".ssh" / "config"
    config.parent.mkdir(parents=True)
    config.write_bytes(CONFIG)
    root = tmp_path / "synthetic project"
    marker = root / "data" / ".link-18428.running"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"123")
    marker.with_name("server.json").touch()
    python = root / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    (root / "run.py").touch()
    state = SimpleNamespace(
        marker=marker,
        config=config,
        python=python,
        root=root,
        events=[],
        now=0,
        idle=False,
        status="occupied",
        ready=True,
        shutdown=None,
    )
    monkeypatch.setattr(switch, "ROOT", root)
    monkeypatch.setattr(switch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setattr(switch.link, "MARKER", marker)
    monkeypatch.setattr(switch.link, "_manager", lambda: nullcontext(state.idle))
    monkeypatch.setattr(switch, "_status", lambda: state.status)

    def replace(target, staged, backup, flags, reserved1, reserved2):
        assert target == str(config) and not flags and not backup and not reserved1 and not reserved2
        assert [p.read_bytes() for p in config.parent.glob("*.bak")] == [config.read_bytes()]
        state.events.append("replace")
        os.replace(staged, target)
        return True

    def write(path, data):
        state.events.append(path.suffix)
        with path.open("xb") as output:
            output.write(data)

    def sleep(seconds):
        state.now += seconds
        assert state.now < 100
        if state.shutdown and state.now >= state.shutdown:
            state.shutdown = None
            state.idle, state.status = True, "free"

    stop = switch.link.main

    def stop_managed(args):
        assert args == ["--stop"] and marker.is_file()
        state.events.append("stop")
        state.shutdown = state.now + 1
        return stop(args)

    def spawn(*args, **kwargs):
        assert not marker.exists() and state.idle and state.status == "free"
        state.events.append("start")
        marker.write_bytes(b"456")
        state.idle = False
        state.status = "recovered" if state.ready else "occupied"
        return Mock(poll=Mock(return_value=None))

    state.launch = Mock(side_effect=spawn)
    monkeypatch.setattr(switch, "_write_private", write)
    monkeypatch.setattr(switch.link, "_api", lambda name, *_: {"ReplaceFileW": replace}[name])
    monkeypatch.setattr(switch.link, "main", stop_managed)
    monkeypatch.setattr(switch, "time", SimpleNamespace(monotonic=lambda: state.now, sleep=sleep))
    monkeypatch.setattr(switch, "subprocess", SimpleNamespace(Popen=state.launch, DEVNULL=-3))
    return state


def test_atomic_switch_order_and_verified_retry(fake):
    assert switch.switch_clients() is None
    assert fake.events == [".bak", ".tmp", "replace", "stop", "start"]
    assert fake.now >= 1
    assert fake.config.read_bytes() == UPDATED
    fake.launch.assert_called_once_with(
        [str(fake.python), "-B", "-X", "utf8", "run.py", "--personal"],
        cwd=fake.root,
        stdin=-3,
        stdout=-3,
        stderr=-3,
        creationflags=0x08000000,
    )
    assert switch.switch_clients() is None
    assert fake.events == [".bak", ".tmp", "replace", "stop", "start"]
    assert [p.read_bytes() for p in fake.config.parent.glob("*.bak")] == [CONFIG]
    assert not list(fake.config.parent.glob("*.tmp"))


def test_marker_created_before_pid_is_flushed_during_start(fake):
    start = fake.launch.side_effect

    def flush_pid():
        fake.marker.write_bytes(b"456")

    def delayed_marker(*args, **kwargs):
        process = start(*args, **kwargs)
        fake.marker.write_bytes(b"")
        process.poll.side_effect = flush_pid
        return process

    fake.launch.side_effect = delayed_marker
    assert switch.switch_clients() is None
    assert fake.marker.read_bytes() == b"456"
    fake.launch.assert_called_once()


def test_unconfirmed_start_keeps_new_address_and_retry_skips_rewrite(fake):
    fake.ready = False
    with pytest.raises(RuntimeError, match="^dr_switch_start$"):
        switch.switch_clients()
    assert fake.config.read_bytes() == UPDATED
    fake.ready = True
    switch.switch_clients()
    assert fake.events == [".bak", ".tmp", "replace", "stop", "start", "stop", "start"]


def test_unmanaged_occupant_never_stopped_and_missing_link_flag_fails_closed(fake):
    fake.marker.unlink()
    fake.idle = True
    fake.marker.with_name("server.json").unlink()
    with pytest.raises(RuntimeError, match="^dr_switch_environment$"):
        switch.switch_clients()
    assert not fake.events
    fake.marker.with_name("server.json").touch()
    with pytest.raises(RuntimeError, match="^dr_switch_stop$"):
        switch.switch_clients()
    assert fake.events == [".bak", ".tmp", "replace"]
    fake.status = "free"
    switch.switch_clients()
    assert fake.events[-1] == "start"
    assert "stop" not in fake.events


@pytest.mark.parametrize(
    "invalid",
    [
        CONFIG.replace(b"everything-web", b"everything-else"),
        CONFIG.replace(b"everything-web", b"everything-web other"),
        CONFIG.replace(b"everything-mcp", b"everything-web"),
        CONFIG.replace(b"192.0.2.71", b"192.0.2.10"),
        CONFIG.replace(b"192.0.2.71", b"192.0.2.71#ambiguous"),
        CONFIG.replace(b"User everything-link", b"User wrong"),
        CONFIG.replace(b"User everything-link", b""),
        CONFIG + b"\n  Hostname 192.0.2.71\n",
        CONFIG + b"\n  User everything-link\n",
        b"Host *\n  Hostname 192.0.2.71\n" + CONFIG,
        b"Include other-config\n" + CONFIG,
        CONFIG + b"\nMatch all\n",
    ],
)
def test_ambiguous_or_incomplete_config_leaves_everything_untouched(fake, invalid):
    fake.config.write_bytes(invalid)
    with pytest.raises(RuntimeError, match="^dr_switch_config$"):
        switch.switch_clients()
    assert fake.config.read_bytes() == invalid
    assert not fake.events


def test_partial_cutover_only_updates_remaining_old_alias():
    assert switch._rewrite(CONFIG.replace(b"=192.0.2.71", b"=198.51.100.72")) == UPDATED


def test_concurrent_edit_and_acl_failure_are_not_overwritten_or_leaked(fake, monkeypatch):
    write = switch._write_private
    monkeypatch.setattr(switch, "_write_private", Mock(side_effect=OSError(SECRET)))
    with pytest.raises(RuntimeError, match="^dr_switch_config$"):
        switch.switch_clients()
    assert fake.config.read_bytes() == CONFIG and not fake.events

    def concurrent(path, data):
        write(path, data)
        if path.suffix == ".tmp":
            fake.config.write_bytes(CONFIG + b"\n# other edit")

    monkeypatch.setattr(switch, "_write_private", concurrent)
    with pytest.raises(RuntimeError, match="^dr_switch_config$"):
        switch.switch_clients()
    assert fake.config.read_bytes().endswith(b"# other edit")
    assert not list(fake.config.parent.glob("*.tmp"))
    assert fake.events == [".bak", ".tmp"]


@pytest.mark.parametrize(
    ("info", "code", "result"),
    [
        (VALID, 200, "recovered"),
        (VALID, 302, "occupied"),
        ({**VALID, "demo": True}, 200, "occupied"),
        ({**VALID, "app": "other"}, 200, "occupied"),
        ({**VALID, "deployment": {"kind": "vps"}}, 200, "occupied"),
        ({**VALID, "deployment": {"kind": "local", "role": "recovered"}}, 200, "occupied"),
        (None, 200, "occupied"),
    ],
)
def test_only_accepts_recovered_vps_without_proxy_or_redirect(monkeypatch, info, code, result):
    client = Mock(HTTPException=ValueError)
    conn = client.HTTPConnection.return_value
    response = Mock(status=code)
    response.read.return_value = json.dumps(info).encode("ascii")
    conn.getresponse.return_value = nullcontext(response)
    monkeypatch.setattr(switch, "http", SimpleNamespace(client=client))
    assert switch._status() == result
    client.HTTPConnection.assert_called_once_with("127.0.0.1", 18428, timeout=4)
    conn.request.assert_called_once_with("GET", "/api/status")
    conn.request.side_effect = ConnectionRefusedError
    assert switch._status() == "occupied"
    conn.connect.side_effect = ConnectionRefusedError
    assert switch._status() == "free"


def test_owner_only_security_descriptor_precedes_exclusive_write(monkeypatch, tmp_path):
    api, security, files = Mock(), Mock(), Mock()
    attributes = SimpleNamespace()
    security.ConvertSidToStringSid.return_value = "fake-sid"
    security.GetTokenInformation.return_value = ["synthetic-owner"]
    security.ConvertStringSecurityDescriptorToSecurityDescriptor.return_value = "owner-only"
    files.WriteFile.return_value = (0, len(CONFIG))
    for name, module in {
        "win32api": api,
        "win32security": security,
        "win32file": files,
        "win32con": SimpleNamespace(GENERIC_WRITE=1, CREATE_NEW=2, FILE_ATTRIBUTE_NORMAL=3),
        "pywintypes": SimpleNamespace(SECURITY_ATTRIBUTES=lambda: attributes),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    target = tmp_path / "mock-backup"
    switch._write_private(target, CONFIG)
    security.ConvertStringSecurityDescriptorToSecurityDescriptor.assert_called_once_with(
        "D:P(A;;FA;;;fake-sid)", security.SDDL_REVISION_1
    )
    assert attributes.SECURITY_DESCRIPTOR == "owner-only" and not attributes.bInheritHandle
    files.CreateFile.assert_called_once_with(str(target), 1, 0, attributes, 2, 3, None)
    files.FlushFileBuffers.assert_called_once_with(files.CreateFile.return_value)
    files.CreateFile.return_value.Close.assert_called_once()
