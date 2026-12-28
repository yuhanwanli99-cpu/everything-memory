import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from everything import go_credentials as go

KEY = "fake-go-key-not-for-output"
PRIVATE = "sensitive-response-or-path"
HOME = Path.cwd() / PRIVATE
DSH = HOME / ".dsh" / ".credentials.yaml"
LEGACY = HOME / ".local" / "share" / "opencode" / "auth.json"
GOOD_DSH = f"refs:\n  OPENCODE_GO_API_KEY: {KEY}\n"
GOOD_LEGACY = json.dumps({"opencode-go": {"type": "api", "key": "legacy-key"}})


@pytest.fixture(autouse=True)
def isolated(monkeypatch, capsys, caplog):
    files, env, reads = {}, {}, []
    monkeypatch.setattr(go, "getenv", env.get)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: HOME))
    drive = Mock(return_value=3)
    if sys.platform == "win32":
        import ctypes

        monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", drive)

    def read_text(path, encoding):
        assert encoding == "utf-8-sig"
        reads.append(path)
        content = files.get(path, FileNotFoundError(PRIVATE))
        if isinstance(content, Exception):
            raise content
        return content

    monkeypatch.setattr(Path, "read_text", read_text)
    yield SimpleNamespace(files=files, env=env, reads=reads, drive=drive)
    capture = capsys.readouterr()
    assert capture.out == capture.err == ""
    for hidden in (KEY, PRIVATE, "legacy-key"):
        assert hidden not in caplog.text


def test_lazy_resolution_and_rotation(isolated):
    isolated.files.update({DSH: GOOD_DSH, LEGACY: GOOD_LEGACY})
    isolated.env["OPENCODE_GO_API_KEY"] = "  env-key  "
    assert go.load_key() == ("env-key", "env")
    assert not isolated.reads
    isolated.env.clear()
    assert go.load_key() == (KEY, "DSH")
    isolated.files[DSH] = GOOD_DSH.replace(KEY, "rotated")
    assert go.load_key() == ("rotated", "DSH")
    assert isolated.reads == [DSH, DSH]
    isolated.files.pop(DSH)
    assert go.load_key() == ("legacy-key", "OpenCode")
    assert isolated.reads[-2:] == [DSH, LEGACY]


def test_custom_local_directories(isolated):
    isolated.env.update(DSH_HOME=str(HOME / "custom"), XDG_DATA_HOME=str(HOME / "data"))
    dsh = HOME / "custom" / ".credentials.yaml"
    legacy = HOME / "data" / "opencode" / "auth.json"
    isolated.files.update({dsh: GOOD_DSH, legacy: GOOD_LEGACY})
    assert go.load_key() == (KEY, "DSH")
    isolated.files[dsh] = PermissionError(PRIVATE)
    assert go.load_key() == ("legacy-key", "OpenCode")
    assert isolated.reads == [dsh, dsh, legacy]


@pytest.mark.parametrize(
    "root",
    [".", "dir", "C:relative", "https://example.invalid", "//host/share", r"\\host\share", r"\\?\C:\a"],
)
def test_rejects_remote_or_relative_locations(isolated, root):
    isolated.env.update(DSH_HOME=root, XDG_DATA_HOME=root)
    assert go.load_key() == ("", "")
    assert isolated.reads == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows mapped drive")
def test_network_drive_never_opened(isolated):
    isolated.drive.return_value = 4
    assert go.load_key() == ("", "")
    assert isolated.reads == []


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[unclosed",
        "refs: [1, 2]",
        "refs:\n  OPENCODE_GO_API_KEY: 123",
        "refs:\n  OPENCODE_GO_API_KEY: null",
        "refs:\n  OPENCODE_GO_API_KEY: {access_token: mock}",
        "refs:\n  OPENCODE_GO_API_KEY: !!python/object/apply:builtins.str [mock]",
        'refs:\n  OPENCODE_GO_API_KEY: "bad\\nheader"',
        "refs:\n  OPENCODE_API_KEY: not-a-go-key",
        "OPENCODE_GO_API_KEY: not-a-ref",
        OSError(PRIVATE),
    ],
)
def test_only_plain_go_ref_accepted(isolated, content):
    isolated.env["OPENCODE_API_KEY"] = KEY
    isolated.files[DSH] = content
    isolated.files[LEGACY] = json.dumps({"opencode-go": {"type": "oauth", "access": KEY, "key": KEY}})
    assert go.load_key() == ("", "")


def client_for(reply):
    def handle(request):
        assert str(request.url) == "https://opencode.ai/inference/go/v1/usage"
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer " + KEY
        if isinstance(reply, Exception):
            raise reply
        return reply

    return httpx.Client(
        transport=httpx.MockTransport(handle),
        trust_env=False,
        follow_redirects=True,
        auth=("test", "test"),
    )


def test_meter_response_is_allowlisted():
    windows = {
        "rolling": {"status": "ok", "percent": 0},
        "weekly": {"status": "rate-limited", "percent": 100},
        "monthly": {"status": "ok", "percent": 75},
    }
    meters = {name: {**value, "resetsAt": PRIVATE} for name, value in windows.items()}
    payload = {"usage": {**meters, "extra": PRIVATE}, "message": PRIVATE}
    with client_for(httpx.Response(200, json=payload)) as client:
        assert go.usage(client, KEY) == windows


@pytest.mark.parametrize("code", [301, 307, 401, 403, 429, 503])
def test_usage_no_redirect_and_safe_error(code):
    response = httpx.Response(code, text=PRIVATE, headers={"Location": "https://example.invalid/" + KEY})
    with client_for(response) as client, pytest.raises(go.GoError) as raised:
        go.usage(client, KEY)
    assert raised.value.status_code == code
    assert str(code) in str(raised.value)
    assert PRIVATE not in str(raised.value) and KEY not in repr(raised.value)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text=PRIVATE),
        httpx.Response(200, json={"usage": {"rolling": {"status": PRIVATE, "percent": 0}}}),
        httpx.ReadTimeout(PRIVATE),
        httpx.InvalidURL(KEY),
    ],
)
def test_usage_network_and_validation_errors_are_redacted(reply):
    with client_for(reply) as client, pytest.raises(go.GoError) as raised:
        go.usage(client, KEY)
    assert raised.value.status_code is None
    assert PRIVATE not in str(raised.value) and KEY not in repr(raised.value)


def test_no_request_without_valid_key():
    client = Mock()
    with pytest.raises(go.GoError):
        go.usage(client, "")
    client.get.assert_not_called()
