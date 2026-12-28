import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from everything import go_credentials
from tools import check_go

SECRET = "mock-secret-never-print"
LEGACY = "mock-old-secret-never-print"
PRIVATE = "response-body-never-print"
DSH_KEY = "mock-dsh-secret-never-print"


def meters():
    return {
        "usage": {
            name: {"status": "ok", "percent": used, "resetsAt": PRIVATE}
            for name, used in (("rolling", 7), ("weekly", 22), ("monthly", 45))
        },
        "message": PRIVATE,
    }


@pytest.fixture
def probe(monkeypatch, capsys):
    """No real environment lookup, credential storage, proxies or outbound HTTP."""
    env = {
        "OPENCODE_GO_API_KEY": SECRET,
        "DSH_HOME": str(Path.cwd() / PRIVATE),
        "XDG_DATA_HOME": str(Path.cwd() / PRIVATE),
    }
    monkeypatch.setattr(go_credentials, "getenv", env.get)
    legacy = Mock(return_value=json.dumps({"opencode-go": {"type": "api", "key": LEGACY}}))
    dsh = Mock(return_value="refs: {}")

    def read_text(path, **kwargs):
        assert path.parent == Path.cwd() / PRIVATE or path.parent == Path.cwd() / PRIVATE / "opencode"
        return {".credentials.yaml": dsh, "auth.json": legacy}[path.name]()

    monkeypatch.setattr(Path, "read_text", read_text)
    requests = []
    replies = [httpx.Response(200, json=meters())]

    def handle(request):
        requests.append(request)
        assert request.url.scheme == "https" and request.url.host == "opencode.ai"
        assert request.url.port is None and not request.url.query
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    real_client = httpx.Client

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(check_go.httpx, "Client", client)
    yield SimpleNamespace(env=env, dsh=dsh, legacy=legacy, requests=requests, replies=replies)
    captured = capsys.readouterr()
    for hidden in (SECRET, LEGACY, PRIVATE, DSH_KEY):
        assert hidden not in captured.out + captured.err


def output(capsys):
    captured = capsys.readouterr()
    text = captured.out + captured.err
    for hidden in (SECRET, LEGACY, PRIVATE, DSH_KEY):
        assert hidden not in text
    return text


def test_default_sends_only_usage_and_prefers_environment(probe, capsys):
    probe.env["OPENCODE_BASE_URL"] = "https://example.invalid/"
    assert check_go.main([]) == 0
    probe.legacy.assert_not_called()
    probe.dsh.assert_not_called()
    (request,) = probe.requests
    assert request.method == "GET"
    assert str(request.url) == "https://opencode.ai/inference/go/v1/usage"
    assert request.headers["Authorization"] == f"Bearer {SECRET}"
    assert not request.content
    result = output(capsys)
    assert all(item in result for item in ("7%", "22%", "45%", "ok", "来源 env"))


def test_dsh_source_and_authentication_failure_do_not_retry_other_keys(probe, capsys):
    probe.env.pop("OPENCODE_GO_API_KEY")
    probe.dsh.return_value = f"refs:\n  OPENCODE_GO_API_KEY: {DSH_KEY}"
    probe.replies[0] = httpx.Response(401, text=PRIVATE)
    assert check_go.main([]) == 1
    probe.legacy.assert_not_called()
    probe.dsh.assert_called_once()
    (request,) = probe.requests
    assert request.headers["Authorization"] == f"Bearer {DSH_KEY}"
    result = output(capsys)
    assert "来源 DSH" in result and "401" in result


def test_dsh_vector_uses_same_key_once(probe, capsys):
    probe.env.pop("OPENCODE_GO_API_KEY")
    probe.dsh.return_value = f"refs:\n  OPENCODE_GO_API_KEY: {DSH_KEY}"
    probe.replies.append(httpx.Response(200, json={"data": [{"embedding": [1.0]}]}))
    assert check_go.main(["--test-vector"]) == 0
    probe.legacy.assert_not_called()
    probe.dsh.assert_called_once()
    assert len(probe.requests) == 2
    assert all(req.headers["Authorization"] == f"Bearer {DSH_KEY}" for req in probe.requests)
    assert "来源 DSH" in output(capsys)


def test_legacy_api_key_only(probe, capsys):
    probe.env.pop("OPENCODE_GO_API_KEY")
    assert check_go.main([]) == 0
    probe.legacy.assert_called_once()
    assert probe.requests[0].headers["Authorization"] == f"Bearer {LEGACY}"
    assert "来源 OpenCode" in output(capsys)


@pytest.mark.parametrize(
    "saved",
    [
        "broken",
        "[]",
        json.dumps({"opencode": {"type": "api", "key": LEGACY}}),
        json.dumps({"opencode-go": {"type": "oauth", "access": LEGACY, "key": LEGACY}}),
        json.dumps({"opencode-go": {"type": "api", "key": "invalid\nheader"}}),
    ],
)
def test_ignores_other_credentials_and_malformed_files(probe, saved):
    probe.env.pop("OPENCODE_GO_API_KEY")
    probe.env["OPENCODE_API_KEY"] = SECRET
    probe.legacy.return_value = saved
    assert check_go.main(["--test-vector"]) == 1
    assert not probe.requests


@pytest.mark.parametrize("args", [["--test"], ["--test-vector", SECRET], [SECRET]])
def test_only_exact_flag_accepted(probe, args):
    assert check_go.main(args) == 2
    assert not probe.requests
    probe.legacy.assert_not_called()


@pytest.mark.parametrize("code", [302, 307, 401, 403, 429, 500])
def test_http_failure_neither_redirects_nor_echoes_details(probe, capsys, code):
    probe.replies[0] = httpx.Response(
        code, text=PRIVATE, headers={"Location": f"https://example.invalid/{SECRET}"}
    )
    assert check_go.main(["--test-vector"]) == 1
    assert len(probe.requests) == 1
    assert str(code) in output(capsys)


@pytest.mark.parametrize("error", [httpx.InvalidURL(SECRET), RuntimeError(PRIVATE)])
def test_unexpected_errors_are_redacted(probe, error):
    probe.replies[0] = error
    assert check_go.main(["--test-vector"]) == 1
    assert len(probe.requests) == 1


def test_read_only_still_reports_exhausted_allowance(probe, capsys):
    data = meters()
    data["usage"]["weekly"] = {"status": "rate-limited", "percent": 100}
    probe.replies[0] = httpx.Response(200, json=data)
    assert check_go.main([]) == 0
    assert "rate-limited" in output(capsys)
    assert len(probe.requests) == 1


@pytest.mark.parametrize("window", ["rolling", "weekly", "monthly"])
@pytest.mark.parametrize(
    "meter",
    [
        None,
        {"status": PRIVATE, "percent": 42},
        {"status": "rate-limited", "percent": 71},
        {"status": "ok", "percent": 100},
        {"status": "ok", "percent": -1},
        {"status": "ok", "percent": True},
        {"status": "ok", "percent": PRIVATE},
    ],
)
def test_all_three_windows_must_show_headroom(probe, window, meter):
    data = meters()
    data["usage"][window] = meter
    probe.replies[0] = httpx.Response(200, json=data)
    assert check_go.main(["--test-vector"]) == 1
    assert len(probe.requests) == 1


@pytest.mark.parametrize(
    "source,label",
    [("go", "是"), ("go-plus", "是"), ("balance", "否"), (None, "不确定"), (PRIVATE, "不确定")],
)
def test_explicit_vector_reports_dimension_and_billing_only(probe, capsys, source, label):
    payload = {"data": [{"embedding": [0.123456, 0.36, 0.77]}], "message": PRIVATE}
    if source:
        payload["usage"] = {"opencode": {"billing_source": source}}
    probe.replies.append(httpx.Response(200, json=payload))
    assert check_go.main(["--test-vector"]) == 0
    usage, vector = probe.requests
    assert usage.method == "GET" and vector.method == "POST"
    assert str(vector.url) == "https://opencode.ai/inference/go/openai/v1/embeddings"
    assert json.loads(vector.content) == {
        "model": "text-embedding-3-small",
        "input": ["小猫在窗边晒太阳。"],
    }
    result = output(capsys)
    assert "向量维度 3" in result and f"计入 Go 额度 {label}" in result
    assert "0.123456" not in result


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError(SECRET),
        httpx.Response(200, text=PRIVATE),
        httpx.Response(200, json={"data": [{"embedding": [PRIVATE]}]}),
        httpx.Response(307, headers={"Location": f"https://example.invalid/{SECRET}"}),
    ],
)
def test_vector_error_never_retries_or_leaks(probe, error):
    probe.replies.append(error)
    assert check_go.main(["--test-vector"]) == 1
    assert len(probe.requests) == 2
