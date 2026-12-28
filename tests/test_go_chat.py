"""Offline regression tests for the strictly separated cloud and local paths."""

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from everything import go_chat
from everything.chat import Chat
from everything.generator import Model, ModelError
from everything.go_credentials import USAGE_URL
from everything.memory import Memory
from everything.webapp import create_app

SECRET = "fake-private-key-never-in-prompt"
MSG = "我把摄影项目叫青桐相册。"
TEXT = "要不要先做一个月度精选？"
LOCAL = "Qwen-summary-test"
BASE = "http://127.0.0.1:18429"


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(go_chat, "load_key", lambda: (SECRET, "DSH"))
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    monkeypatch.delenv("EVERYTHING_PROMPT_FILE", raising=False)
    requests = []
    response = {
        "usage": {"cost": 0, "opencode": {"billing_source": "go"}},
        "choices": [{"message": {"content": TEXT, "reasoning_content": "hidden"}}],
    }
    meters = {k: {"status": "ok", "percent": 20} for k in ("rolling", "weekly", "monthly")}
    data = SimpleNamespace(
        requests=requests,
        response=response,
        meters=meters,
        usage_code=200,
        chat_code=200,
        memory=Memory(tmp_path / "test.sqlite3"),
        local_calls=[],
        model=go_chat.GoChat(),
    )

    def transport(_transport, request):
        requests.append(request)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["user-agent"] == go_chat.USER_AGENT
        assert SECRET.encode() not in request.content
        if request.method == "GET":
            assert str(request.url) == USAGE_URL and not request.content
            return httpx.Response(
                data.usage_code,
                json={"usage": meters, "error": SECRET},
                headers={"Location": "https://example.org/"},
            )
        assert str(request.url) == go_chat.URL
        assert request.method == "POST" and request.headers["x-opencode-session"].startswith("ses_")
        return httpx.Response(
            data.chat_code,
            json={**response, "error": SECRET},
            headers={"Location": "https://example.org/"},
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)

    def summarize(messages, **options):
        data.local_calls.append(messages)
        assert options["schema"] and len(messages) == 2
        assert json.loads(messages[1]["content"])["原文"] == MSG
        return json.dumps({"kind": "note", "summary": "个人摄影项目叫青桐相册。"})

    data.summary = SimpleNamespace(
        name=LOCAL,
        local=True,
        complete=summarize,
        status=lambda: {"ready": True, "model": LOCAL, "local": True},
    )
    return data


def wait_for_note(web, turn):
    for _ in range(100):
        item = web.get("/api/chats/" + turn["thread_id"]).json()["turns"][0]
        if item["summary_status"] == "done":
            return item
        time.sleep(0.025)
    raise AssertionError("Missing local note")


def test_cloud_only_for_interactive_user_requests(api):
    with TestClient(create_app(api.memory, api.model, summary_model=api.summary), base_url=BASE) as w:
        status = w.get("/api/status").json()
        assert status["chat"]["local"] is False and status["chat"]["model_id"] == "hy4-flash"
        assert status["chat"]["summary_model"] == LOCAL and SECRET not in str(status)
        body = {"message": MSG, "request_id": "a"}
        assert w.post("/api/chat", json=body).status_code == 400  # stale local-only page
        assert w.post("/api/ingest", json={**body, "use_go": True}).status_code == 422
        assert not api.requests and not api.local_calls
        body["use_go"] = True
        turn = w.post("/api/chat", json=body).json()
        assert turn["assistant"] == TEXT and turn["model"] == api.model.name
        done = wait_for_note(w, turn)
        assert done["quote"] == MSG and TEXT not in str(api.memory.get(done["memory_id"]))
        assert len(api.requests) == 2 and len(api.local_calls) == 1
        assert w.post("/api/chat", json=body).json() == done
        assert "青桐" in w.post("/api/ask", json={"query": "摄影项目"}).json()["answer"]
        assert len(api.requests) == 2 and len(api.local_calls) == 1
        follow = {"message": "摄影项目", "request_id": "b", "use_go": True, "remember": False}
        assert w.post("/api/chat", json={**follow, "thread_id": turn["thread_id"]}).json()["refs"] == [
            done["memory_id"]
        ]
        assert w.post("/api/chat", json={**follow, "request_id": "c"}).json()["refs"] == [
            done["memory_id"]
        ]
        assert len(api.requests) == 6 and len(api.local_calls) == 1
        first, second, third = api.requests[1::2]
        session = lambda r: r.headers["x-opencode-session"]
        assert session(first) == session(second) != session(third)
        assert turn["thread_id"] not in session(first)
        assert json.loads(first.content)["model"] == "hy4-flash"
        assert len(json.loads(second.content)["messages"]) == 4
        assert len(json.loads(third.content)["messages"]) == 2 and MSG in third.content.decode()
        assert TEXT not in third.content.decode()


def test_intake_never_calls_go(api):
    with TestClient(create_app(api.memory, api.model, summary_model=api.summary), base_url=BASE) as w:
        body = {"message": MSG, "request_id": "private"}
        turn = w.post("/api/ingest", json=body).json()
        assert turn["model"] == "本地收件"
        assert wait_for_note(w, turn)["quote"] == MSG
        assert w.post("/api/ingest", json=body).json()["id"] == turn["id"]
        assert w.post("/api/chat", json={**body, "use_go": True}).is_error
        assert not api.requests and len(api.local_calls) == 1


def test_summary_outage_never_routes_queue_to_go(api):
    with pytest.raises(ValueError):
        Chat(api.memory, api.model, api.model)
    with pytest.raises(ValueError):
        Model("https://example.org/v1/chat/completions", "not-local")
    with TestClient(create_app(api.memory, api.model), base_url=BASE) as web:
        assert web.get("/api/status").json()["chat"]["summary_ready"] is False
        turn = web.post("/api/chat", json={"request_id": "user", "message": MSG, "use_go": True}).json()
        assert turn["summary_status"] == "pending" and len(api.requests) == 2
    with TestClient(create_app(api.memory, api.model, summary_model=api.summary), base_url=BASE) as web:
        wait_for_note(web, turn)
    assert len(api.requests) == 2 and len(api.local_calls) == 1


@pytest.mark.parametrize("code", [301, 401, 403, 429, 500])
@pytest.mark.parametrize("where", ["usage_code", "chat_code"])
def test_http_errors_never_spill_or_resend(api, code, where):
    setattr(api, where, code)
    chat = Chat(api.memory, api.model, api.summary)
    with pytest.raises(ModelError) as exc:
        chat.send(MSG, "one")
    assert SECRET not in str(exc.value) and str(code) in str(exc.value)
    assert len(api.requests) == (1 if where == "usage_code" else 2)
    assert not api.local_calls and not chat.store.threads()


@pytest.mark.parametrize("value", ["monthly", "rolling", "weekly"])
def test_exhausted_allowance_never_sends_prompt(api, value):
    api.meters[value]["percent"] = 100
    with pytest.raises(ModelError, match="额度"):
        Chat(api.memory, api.model, api.summary).send(MSG, "one")
    assert len(api.requests) == 1 and api.requests[0].method == "GET"
    assert not api.local_calls


@pytest.mark.parametrize("billing", [None, "balance", "byok", "unrecognized"])
def test_unexpected_charges_pause_more_requests(api, billing):
    if billing is None:
        del api.response["usage"]
    else:
        api.response["usage"]["opencode"]["billing_source"] = billing
    for _ in range(2):
        with pytest.raises(ModelError, match="暂停"):
            api.model.complete([{"role": "user", "content": "demo"}], session_id="sample")
    assert len(api.requests) == 2 and not api.model.status()["ready"]


def test_block_credentials_in_retrieved_record(api):
    api.memory.capture("青桐相册的密钥为 FAKE_ONLY_001")
    with pytest.raises(ValueError, match="凭据"):
        Chat(api.memory, api.model, api.summary).send("青桐相册", "one")
    assert not api.requests


def test_no_key_no_request_or_fallback(api, monkeypatch):
    monkeypatch.setattr(go_chat, "load_key", lambda: ("", ""))
    assert not api.model.status()["ready"]
    with pytest.raises(ModelError, match="Go 凭据"):
        Chat(api.memory, api.model, api.summary).send(MSG, "one")
    assert not api.requests and not api.local_calls
