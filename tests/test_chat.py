import time
import tomllib

import httpx
import pytest
from starlette.testclient import TestClient

from everything.answer import ask
from everything.chat import Chat, extract
from everything.conversations import Conversations
from everything.generator import Model, ModelError
from everything.memory import Memory
from everything.webapp import create_app

BASE = "http://127.0.0.1:18429"
MESSAGE = "我计划周末维护青苹果相册。"
ANSWER = "可以再买一台新电脑。"
NOTE = '{"kind":"plan","summary":"周末维护青苹果相册。"}'


class FakeModel:
    name = "test-model"

    def __init__(self, results=None):
        self.calls = []
        self.results = results or []

    def status(self):
        return {"ready": True, "model": self.name, "provider": "test", "local": True, "detail": ""}

    def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def memory(tmp_path, monkeypatch):
    for key in ["EVERYTHING_CHAT_URL", "EVERYTHING_DAILY_PROMPT_FILE", "EVERYTHING_PROMPT_FILE"]:
        monkeypatch.delenv(key, raising=False)
    return Memory(tmp_path / "test.sqlite3")


def completed(web, thread_id):
    for _ in range(180):
        t = web.get("/api/chats/" + thread_id).json()["turns"][-1]
        if t["summary_status"] not in ("pending", "processing"):
            return t
        time.sleep(0.02)
    pytest.fail("summary timed out")


def test_http_to_durable_memory_and_new_chat(memory):
    model = FakeModel([ANSWER, NOTE, "答案", "后续"])
    payload = {"request_id": "unique", "message": MESSAGE}
    with TestClient(create_app(memory, model), base_url=BASE) as web:
        cfg = web.get("/api/status").json()
        assert cfg["db"] == str(memory.path) and cfg["chat"]["ready"] and not model.calls
        args = cfg["mcp"]["mcpServers"]["everything"]["args"]
        assert "--read-only" in args and str(memory.path) in args
        assert tomllib.loads(cfg["codex"])["mcp_servers"]["everything"]["args"] == args
        assert cfg["opencode"]["mcp"]["servers"] == cfg["opencode_v1"]["mcp"]
        assert (
            web.post("/api/chat", json=payload, headers={"origin": "https://example.org"}).status_code
            == 403
        )
        first = web.post("/api/chat", json=payload).json()
        assert first["summary_status"] == "pending" and not first["refs"]
        tid = first["thread_id"]
        done = completed(web, tid)
        assert done["summary_status"] == "done" and done["quote"] == MESSAGE
        assert "lease_token" not in done and memory.count() == 1
        assert web.post("/api/chat", json=payload).json() == done
        assert web.post("/api/chat", json={**payload, "remember": False}).status_code == 400
        assert len(model.calls) == 2
        summary_prompt, opts = model.calls[1]
        assert opts["schema"] and MESSAGE in str(summary_prompt) and ANSWER not in str(summary_prompt)
        saved = memory.get(done["memory_id"])
        assert ANSWER not in str(saved) and saved["conversation"]["thread_id"] == tid
        assert saved["kind"] == "plan" and saved["actor"] == "agent"
        assert ask(memory, "青苹果相册")["answer"] == f"你曾说过「{MESSAGE}」"
        assert ask(memory, "总结我最近的记忆")["evidence"][0]["id"] == saved["id"]
        again = web.post(
            "/api/chat", json={"message": "青苹果相册", "request_id": "new", "remember": False}
        ).json()
        assert again["refs"] == [saved["id"]] and again["thread_id"] != tid
        assert again["summary_status"] == "disabled"
        assert MESSAGE in model.calls[-1][0][0]["content"] and ANSWER not in str(model.calls[-1][0])
        follow = web.post(
            "/api/chat",
            json={"message": "接着聊", "request_id": "follow", "thread_id": tid, "remember": False},
        ).json()
        assert [m["role"] for m in model.calls[-1][0]] == ["system", "user", "assistant", "user"]
        assert follow["thread_id"] == tid and len(web.get("/api/chats").json()["items"]) == 2
        path = "/api/chats/" + tid + "/forget"
        preview = web.post(path, json={}).json()
        cmd = {
            "confirm": True,
            "expected_count": preview["turn_count"],
            "expected_ids": preview["ids"],
            "expected_versions": preview["versions"],
        }
        assert web.post(path, json={"confirm": True}).status_code == 400
        assert web.post(path, json={**cmd, "expected_count": 1}).status_code == 409
        memory.revise(saved["id"], "改过的摘要")
        assert web.post(path, json=cmd).status_code == 409
        assert memory.get(saved["id"])["text"] == "改过的摘要"
        cmd["expected_versions"] = web.post(path, json={}).json()["versions"]
        assert web.post(path, json=cmd).json()["deleted"] and not memory.count()
        assert web.post("/api/chat", json=payload).is_error
        assert len(model.calls) == 4 and completed(web, again["thread_id"])["refs"] == []


def test_failed_jobs_retry_and_restart(memory):
    old = Conversations(memory).append(None, MESSAGE, ANSWER, "old", "work")
    model = FakeModel(["provider-error-must-not-leak", NOTE])
    with TestClient(create_app(memory, model), base_url=BASE) as web:
        failed = completed(web, old["thread_id"])
        assert failed["summary_status"] == "failed" and "provider-error" not in str(failed)
        assert not memory.count()
        endpoint = f"/api/turns/{old['id']}/retry"
        assert web.post(endpoint, json={"extra": True}).status_code == 400
        assert web.post(endpoint, json={}).json()["summary_status"] == "pending"
        assert completed(web, old["thread_id"])["memory_id"] and memory.count() == 1
        assert web.post(endpoint, json={}).is_error


def test_fail_closed_and_no_secrets(memory):
    with TestClient(create_app(memory, Model("", "")), base_url=BASE) as web:
        assert (
            web.post("/api/chat", json={"message": "我习惯画画", "request_id": "no-model"}).status_code
            == 503
        )
        assert (
            web.post("/api/chat", json={"message": "x" * 3001, "request_id": "long"}).status_code == 422
        )
        assert (
            web.post(
                "/api/chat", json={"message": MESSAGE, "request_id": "type", "remember": "no"}
            ).status_code
            == 422
        )
        for msg in ["密码是 test-demo-1234", "API_KEY=example0000", "Bearer Test12345678"]:
            assert (
                web.post("/api/chat", json={"message": msg, "request_id": "secret"}).status_code == 400
            )
            assert web.post("/api/ask", json={"query": msg, "save": True}).status_code == 400
        assert not web.get("/api/chats").json()["items"] and not memory.count()


def test_chat_and_summary_isolate_user_from_assistant():
    model = FakeModel(
        [
            '{"kind":"skip","summary":""}',
            '{"kind":"fact","summary":"伪造"}',
            '{"kind":"plan","summary":""}',
        ]
    )
    for msg in ["你好", "别记下我的计划", "不要把这段保存到知识库"]:
        assert not extract(model, msg)[0]
    assert not model.calls
    assert not extract(model, "下雨吗？")[0]
    with pytest.raises(ValueError):
        extract(model, MESSAGE)
    with pytest.raises(ValueError):
        extract(model, MESSAGE)


def test_deleted_during_extraction_does_not_reappear(memory):
    chat = Chat(memory, FakeModel())
    task = chat.store.append(None, MESSAGE, ANSWER, "fake", "work")

    def delete_then_return(*args, **kwargs):
        chat.store.forget(task["thread_id"], confirm=True)
        return NOTE

    chat.model.complete = delete_then_return
    assert chat.work_once() and not chat.work_once()
    assert not memory.count() and not chat.store.threads()


def test_http_model_errors_do_not_disclose_raw_text(monkeypatch):
    def transport(url, **kwargs):
        assert kwargs["trust_env"] is False and not kwargs["follow_redirects"]
        return httpx.Response(500, request=httpx.Request("POST", url), text="server-secret")

    monkeypatch.setattr(httpx, "post", transport)
    with pytest.raises(ModelError) as exc:
        Model("http://127.0.0.1:8012/v1/chat/completions", "some", token="key-secret").complete([])
    assert "secret" not in str(exc.value)
