"""No SSH, loopback API calls, user configuration or real stdio handles."""

import io
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import ha_client as client

READY = b"everything-mcp-ready\n"
PRIMARY, STANDBY = client.ALIASES


@pytest.fixture
def fake(monkeypatch, tmp_path):
    marker = tmp_path / "synthetic.running"
    flag = marker.with_name("ha.json")
    flag.write_text("untrusted-host", encoding="ascii")
    state = SimpleNamespace(
        flag=flag,
        status=Mock(return_value=None),
        probes=[],
        sessions=[],
        answers={PRIMARY: READY, STANDBY: READY},
        result=0,
        stderr=io.StringIO(),
    )

    def run(args, **opts):
        assert args[0] == str(tmp_path / "System32" / "OpenSSH" / "ssh.exe")
        assert "-T" in args and "StrictHostKeyChecking=yes" in args
        assert "ClearAllForwardings=yes" in args and "BatchMode=yes" in args
        assert opts["creationflags"] == 0x08000000
        if args[-1] == "ha-probe":
            assert opts["stdin"] == opts["stderr"] == subprocess.DEVNULL
            assert opts["stdout"] == subprocess.PIPE and 0 < opts["timeout"] < 15
            alias = args[-2]
            state.probes.append(alias)
            reply = state.answers[alias]
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(returncode=0 if reply else 1, stdout=reply)
        # Only the real SSH session receives the original binary file descriptors.
        assert opts["stdin"] == 0 and opts["stdout"] == 1 and opts["stderr"] == 2
        assert not {"text", "encoding", "input", "timeout", "capture_output"}.intersection(opts)
        assert args[-1] in client.ALIASES
        state.sessions.append(args[-1])
        if isinstance(state.result, Exception):
            raise state.result
        return SimpleNamespace(returncode=state.result)

    monkeypatch.setattr(client.link, "MARKER", marker)
    monkeypatch.setattr(client.link, "deployment", state.status)
    monkeypatch.setattr(client, "sys", SimpleNamespace(platform="win32", stderr=state.stderr))
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(
        client,
        "subprocess",
        SimpleNamespace(
            run=run,
            TimeoutExpired=subprocess.TimeoutExpired,
            SubprocessError=subprocess.SubprocessError,
            DEVNULL=subprocess.DEVNULL,
            PIPE=subprocess.PIPE,
        ),
    )
    return state


def test_legacy_config_never_probes(fake):
    fake.flag.unlink()
    assert client.main() == 0
    assert fake.sessions == [PRIMARY] and fake.probes == []
    fake.status.assert_not_called()


@pytest.mark.parametrize("hint", [None, False, {"kind": "vps"}, {"role": "attacker", "alias": "other"}])
def test_primary_first_if_no_confirmed_recovered_web_hint(fake, hint):
    fake.status.return_value = hint
    assert client.main() == 0
    assert fake.sessions == fake.probes == [PRIMARY]


def test_recovered_web_hint_still_requires_independent_mcp_check(fake):
    fake.status.return_value = {"kind": "vps", "role": "recovered"}
    fake.answers[STANDBY] = b"everything-mcp-ready\r\n"
    assert client.main() == 0
    assert fake.sessions == fake.probes == [STANDBY]
    fake.answers[STANDBY] = b""
    assert client.main() == 0
    assert fake.probes == [STANDBY, STANDBY, PRIMARY]
    assert fake.sessions == [STANDBY, PRIMARY]


@pytest.mark.parametrize(
    "failure",
    [
        b"",
        b"not-ready",
        b"unsolicited\n" + READY,
        READY + b"unexpected\n",
        subprocess.TimeoutExpired("synthetic", 8),
        OSError("synthetic"),
    ],
)
def test_failed_primary_probe_keeps_client_input_for_standby(fake, failure):
    fake.answers[PRIMARY] = failure
    assert client.main() == 0
    assert fake.probes == [PRIMARY, STANDBY]
    assert fake.sessions == [STANDBY]


def test_no_healthy_endpoint_fails_without_starting_session_or_printing_protocol(fake, capsys):
    fake.answers = {PRIMARY: b"private", STANDBY: b""}
    assert client.main() != 0
    assert fake.probes == [PRIMARY, STANDBY] and not fake.sessions
    assert "private" not in fake.stderr.getvalue()
    assert not capsys.readouterr().out


@pytest.mark.parametrize(("outcome", "expected"), [(255, 255), (7, 7), (OSError("private"), 1)])
def test_real_session_failure_never_replays_or_tries_another_node(fake, outcome, expected):
    fake.result = outcome
    assert client.main() == expected
    assert fake.probes == fake.sessions == [PRIMARY]
    assert "private" not in fake.stderr.getvalue()


def test_absolute_script_entrypoint_from_unrelated_cwd(fake, tmp_path, monkeypatch):
    script = Path(client.__file__).resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "windows_link", client.link)
    script_main = runpy.run_path(str(script))["main"]
    monkeypatch.setitem(script_main.__globals__, "sys", client.sys)
    monkeypatch.setitem(script_main.__globals__, "subprocess", client.subprocess)
    assert script_main() == 0
    assert fake.sessions == [PRIMARY]


def test_binary_pipe_roundtrip_with_a_synthetic_ssh_process():
    # Only Python children. The disposable probe is given EOF even with a full client pipe.
    endpoint = """
import sys
if sys.argv[-1] == "ha-probe":
    if sys.stdin.buffer.read(1):
        raise SystemExit(9)
    print("everything-mcp-ready")
else:
    while data := sys.stdin.buffer.read1(8192):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
"""
    wrapper = """
import os
import sys
from types import SimpleNamespace
from deploy import ha_client as client
client.link.ha_enabled = lambda: True
client.link.deployment = lambda timeout: None
client._args = lambda alias: [sys.executable, "-I", "-B", "-c", sys.argv[1], alias]
client.sys = SimpleNamespace(platform="win32", stderr=sys.stderr)
if os.name != "nt":
    client.NO_WINDOW = 0
raise SystemExit(client.main())
"""
    payload = "中文\r\n".encode() + bytes(range(256)) * 513 + b"\x00\n\x1a\xff"
    proc = subprocess.run(
        [sys.executable, "-B", "-c", wrapper, endpoint],
        cwd=Path(client.__file__).resolve().parents[1],
        input=payload,
        capture_output=True,
        timeout=15,
        check=True,
    )
    assert proc.stdout == payload and not proc.stderr
