"""No OS processes, network access, browser launches or real markers."""

import json
import sys
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import windows_link as link

VALID = {"app": "everything-memory", "demo": False, "deployment": {"kind": "vps"}}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    marker = tmp_path / "data" / ".link-18428.running"
    browser = Mock()
    http = Mock()
    spawn = Mock(side_effect=AssertionError("unplanned ssh launch"))
    timer = SimpleNamespace(now=0)

    def tick(delay):
        timer.now += delay
        assert timer.now < 90, "the manager did not stop"

    monkeypatch.setattr(link, "MARKER", marker)
    monkeypatch.setattr(link, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setattr(link, "webbrowser", browser)
    monkeypatch.setattr(link, "http", SimpleNamespace(client=http))
    monkeypatch.setattr(link, "time", SimpleNamespace(sleep=tick, monotonic=lambda: timer.now))
    monkeypatch.setattr(link, "_manager", lambda: nullcontext(True))
    http.HTTPException = ValueError
    http.HTTPConnection.side_effect = AssertionError("unplanned HTTP connection")
    monkeypatch.setattr(link, "_api", spawn)
    return SimpleNamespace(marker=marker, browser=browser, http=http, timer=timer, spawn=spawn)


@pytest.mark.parametrize(
    ("data", "status", "ok"),
    [
        (VALID, 200, True),
        (VALID, 302, False),
        (VALID, 500, False),
        ({**VALID, "demo": True}, 200, False),
        ({**VALID, "demo": 0}, 200, False),
        ({**VALID, "deployment": {"kind": "desktop"}}, 200, False),
        ({**VALID, "deployment": None}, 200, False),
        ({**VALID, "app": "other-app"}, 200, False),
        ({"app": "everything-memory", "demo": False}, 200, False),
        (None, 200, False),
    ],
)
def test_only_verified_vps_is_opened_and_no_existing_marker_is_removed(fake, data, status, ok):
    fake.marker.parent.mkdir()
    fake.marker.write_text("prior")
    fake.http.HTTPConnection.side_effect = None
    connection = fake.http.HTTPConnection.return_value
    response = Mock(status=status)
    response.read.return_value = json.dumps(data).encode()
    connection.getresponse.return_value = nullcontext(response)
    assert link.main(["--open-qq"]) == (0 if ok else 1)
    fake.http.HTTPConnection.assert_called_once_with("127.0.0.1", 18428, timeout=4.0)
    connection.request.assert_called_once_with("GET", "/api/status")
    connection.close.assert_called_once()
    if ok:
        fake.browser.open.assert_called_once_with("http://127.0.0.1:18428/#qq")
    else:
        fake.browser.open.assert_not_called()
    assert fake.marker.read_text() == "prior"
    fake.spawn.assert_not_called()


def test_only_refused_tcp_means_port_is_free(fake):
    fake.http.HTTPConnection.side_effect = None
    connection = fake.http.HTTPConnection.return_value
    connection.connect.side_effect = ConnectionRefusedError()
    assert link._probe() is None
    connection.connect.side_effect = TimeoutError()
    assert link._probe() is False
    connection.connect.side_effect = None
    connection.request.side_effect = ConnectionRefusedError()
    assert link._probe() is False


def test_concurrent_open_waits_without_replacing_marker(fake, monkeypatch):
    fake.marker.parent.mkdir()
    fake.marker.write_text("original")
    monkeypatch.setattr(link, "_manager", lambda: nullcontext(False))
    monkeypatch.setattr(link, "_probe", Mock(side_effect=[None, False, True]))
    assert link.main(["--open"]) == 0
    assert fake.marker.read_text() == "original"
    fake.browser.open.assert_called_once_with(link.URL)
    fake.spawn.assert_not_called()


def test_stop_is_idempotent_and_does_not_touch_other_services(fake):
    fake.marker.parent.mkdir()
    other = fake.marker.with_name(".web-18428.running")
    other.write_text("other")
    fake.marker.write_text("not-a-real-pid")
    assert link.main(["--stop"]) == link.main(["--stop"]) == 0
    assert not fake.marker.exists() and other.read_text() == "other"
    fake.browser.open.assert_not_called()
    fake.spawn.assert_not_called()


def test_reconnect_after_outage_opens_once_then_stop_releases_child(fake, monkeypatch):
    events = []

    @contextmanager
    def ssh():
        assert fake.marker.is_file()
        events.append("start")
        if len(events) == 1:
            alive = Mock(side_effect=[True, True, True, False])
        else:

            def alive():
                if link._probe.call_count == 5:
                    fake.marker.unlink()
                return True

        try:
            yield alive
        finally:
            events.append("close")

    monkeypatch.setattr(link, "_probe", Mock(side_effect=[None, False, True, None, True]))
    monkeypatch.setattr(link, "_ssh", ssh)
    assert link.main(["--open"]) == 0
    assert events == ["start", "close", "start", "close"]
    assert not fake.marker.exists()
    fake.browser.open.assert_called_once_with(link.URL)


def test_new_occupant_during_reconnect_is_left_alone(fake, monkeypatch):
    monkeypatch.setattr(link, "_probe", Mock(side_effect=[None, False]))
    spawn = Mock(return_value=nullcontext(lambda: False))
    monkeypatch.setattr(link, "_ssh", spawn)
    assert link.main(["--open"]) == 1
    assert not fake.marker.exists()
    spawn.assert_called_once()
    fake.browser.open.assert_not_called()


def test_launch_failure_retires_own_marker_only(fake, monkeypatch):
    monkeypatch.setattr(link, "_probe", lambda: None)
    monkeypatch.setattr(link, "_ssh", Mock(side_effect=OSError("private diagnostics")))
    assert link.main([]) == 1
    assert not fake.marker.exists()

    def replaced():
        fake.marker.write_text("replacement")
        raise KeyboardInterrupt

    monkeypatch.setattr(link, "_ssh", replaced)
    assert link.main([]) == 0
    assert fake.marker.read_text() == "replacement"


def test_ssh_is_created_inside_a_private_kill_on_close_job(fake, monkeypatch):
    calls = []

    def invoke(name, *args):
        calls.append(name)
        if name == "CreateJobObjectW":
            return 55
        if name == "SetInformationJobObject":
            assert args[1] == 9 and args[2]._obj.flags == 0x2000
        if name == "InitializeProcThreadAttributeList" and args[0] is None:
            args[3]._obj.value = 256
            return False
        if name == "UpdateProcThreadAttribute":
            assert args[2] == 0x2000D and args[3]._obj.value == 55
        if name == "CreateProcessW":
            assert args[0].endswith("ssh.exe")
            assert args[1].value == (
                "ssh.exe -NT -o BatchMode=yes -o ExitOnForwardFailure=yes "
                "-o StrictHostKeyChecking=yes -o ServerAliveInterval=20 -o ServerAliveCountMax=3 "
                "-L 127.0.0.1:18428:/run/everything-ui/web.sock everything-web"
            )
            assert args[4] is False and args[5] == 0x08080000
            assert args[8]._obj.attributes
            args[9]._obj.process, args[9]._obj.thread = 11, 12
        if name == "WaitForSingleObject":
            return 258
        if name == "CloseHandle":
            calls.append(getattr(args[0], "value", args[0]))
        return True

    monkeypatch.setenv("SystemRoot", "synthetic")
    monkeypatch.setattr(link, "_api", lambda name, *_: lambda *args: invoke(name, *args))
    with link._ssh() as alive:
        assert alive() and "CreateProcessW" in calls
        assert 12 in calls and 55 not in calls
    assert calls.index(55) < calls.index(11)


@pytest.fixture
def ha(fake, monkeypatch):
    fake.marker.parent.mkdir()
    fake.marker.with_name("ha.json").write_text("not-a-hostname", encoding="ascii")
    fake.routes, fake.closed = [], []
    fake.active = None
    fake.alive = lambda: True
    fake.health = lambda _: True

    @contextmanager
    def tunnel(alias):
        assert fake.active is None and alias in link.WEB_ALIASES
        fake.routes.append(alias)
        fake.active = alias
        try:
            yield lambda: fake.alive()
        finally:
            fake.active = None
            fake.closed.append(alias)

    def status():
        return fake.health(fake.active) if fake.active else None

    monkeypatch.setattr(link, "_ssh", tunnel)
    monkeypatch.setattr(link, "_probe", status)
    return fake


def test_ha_lost_remote_socket_switches_after_three_failures_and_keeps_healthy_route(ha):
    checks = []

    def health(alias):
        checks.append(alias)
        if alias == "everything-web":
            return len(checks) == 1
        if len(checks) == 10:
            ha.marker.unlink()
        return True

    ha.health = health
    assert link.main(["--open-qq"]) == 0
    assert ha.routes == ha.closed == ["everything-web", "everything-web-ha"]
    assert checks == [ha.routes[0]] * 4 + [ha.routes[1]] * 6
    ha.browser.open.assert_called_once_with(link.URL + "#qq")


def test_ha_short_http_fault_does_not_replace_a_live_tunnel(ha):
    samples = iter([True, False, False, True, False, True])

    def health(_):
        try:
            return next(samples)
        except StopIteration:
            ha.marker.unlink()
            return True

    ha.health = health
    assert link.main([]) == 0
    assert ha.routes == ha.closed == ["everything-web"]


def test_ha_ssh_connection_refused_and_both_unavailable_back_off(ha):
    ha.alive = lambda: len(ha.routes) >= 3

    def health(_):
        assert ha.timer.now >= 1
        ha.marker.unlink()
        return True

    ha.health = health
    assert link.main([]) == 0
    assert ha.routes == ha.closed == ["everything-web", "everything-web-ha", "everything-web"]


def test_ha_missing_socket_on_first_start_does_not_wait_forever_for_ssh_exit(ha):
    def health(alias):
        if alias == "everything-web":
            return False
        if ha.browser.open.called:
            ha.marker.unlink()
        else:
            assert 10 <= ha.timer.now < 15
        return True

    ha.health = health
    assert link.main(["--open"]) == 0
    assert ha.routes == ha.closed == ["everything-web", "everything-web-ha"]
    ha.browser.open.assert_called_once_with(link.URL)


def test_ha_tries_the_last_healthy_node_once_after_transport_loss(ha):
    ha.alive = lambda: len(ha.routes) > 1 or ha.timer.now < 1

    def health(_):
        if len(ha.routes) == 2:
            ha.marker.unlink()
        return True

    ha.health = health
    assert link.main(["--open"]) == 0
    assert ha.routes == ha.closed == ["everything-web", "everything-web"]
    ha.browser.open.assert_called_once_with(link.URL)


def test_ha_only_allows_pinned_aliases_and_same_loopback_port():
    for alias in link.WEB_ALIASES:
        args = link._command(alias)
        assert args[-3:] == ("-L", "127.0.0.1:18428:/run/everything-ui/web.sock", alias)
        assert {
            "ConnectTimeout=5",
            "BatchMode=yes",
            "StrictHostKeyChecking=yes",
            "ExitOnForwardFailure=yes",
        } <= set(args)
    with pytest.raises(ValueError):
        link._command("untrusted")
