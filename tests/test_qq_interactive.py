"""Synthetic owner events only. No QQ, hosted models, provider settings or personal database."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import NAMESPACE_URL, uuid5

import pytest
from starlette.testclient import TestClient

from everything.chat import Chat
from everything.generator import Model, ModelError
from everything.memory import Memory
from everything.webapp import create_app
from examples.mcp_client import call, client

BOT = uuid5(NAMESPACE_URL, "synthetic-test-peer")
OTHER = uuid5(NAMESPACE_URL, "another-test-peer")
MESSAGE = "我计划周末去白鹭湾拍照。"
ANSWER = "拍摄之前请确认开放时间。"


def event(index=1, message=MESSAGE, bot=BOT):
    return bot.hex, message, str(uuid5(bot, str(index)))


class FakeGo:
    local = False
    name = "synthetic-go"

    def __init__(self):
        self.calls = []
        self.on_call = None

    def status(self):
        return {"ready": True, "model": self.name, "provider": "synthetic", "local": False}

    def complete(self, messages, *, session_id):
        self.calls.append((messages, session_id))
        if self.on_call:
            self.on_call()
        return ANSWER


class LocalSummary:
    name = "synthetic-local"
    local = True

    def status(self):
        return {"ready": True, "local": True, "model": self.name}

    def complete(self, messages, *, schema, **kwargs):
        assert schema and json.loads(messages[-1]["content"]) == {"原文": MESSAGE}
        assert ANSWER not in str(messages)
        return json.dumps({"kind": "plan", "summary": "周末计划去白鹭湾拍照。"})


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    return Chat(Memory(tmp_path / "isolated.sqlite3"), FakeGo(), LocalSummary())


def test_qq_uses_shared_rag_local_summary_and_stable_independent_session(chat):
    web = chat.send("仅限网页的上下文", "web-only", remember=False)
    note = chat.memory.capture(MESSAGE + "需要预约。")
    first = chat.send_qq(*event())
    assert first["channel"] == "qq" and not first["replayed"]
    assert first["model"] == chat.model.name and first["refs"] == [note["id"]]
    assert first["assistant"] == ANSWER and first["summary_status"] == "pending"
    prompt, session = chat.model.calls[-1]
    assert "需要预约" in str(prompt) and "仅限网页的上下文" not in str(prompt)
    assert session == first["thread_id"] != web["thread_id"]
    assert BOT.hex not in str([first, chat.model.calls])
    assert chat.work_once() and not chat.work_once()
    again = Chat(Memory(chat.memory.path), FakeGo(), LocalSummary())
    replay = again.send_qq(*event())
    assert replay["replayed"] and replay["id"] == first["id"]
    assert replay["summary_status"] == "done" and not again.model.calls
    follow = again.send_qq(*event(2, "还要准备什么？"))
    assert follow["thread_id"] == session == again.model.calls[0][1]
    assert [m["content"] for m in again.model.calls[0][0]][1:3] == [MESSAGE, ANSWER]
    other = again.send_qq(*event(1, "你好", OTHER))
    assert other["thread_id"] != session and ANSWER not in str(again.model.calls[-1][0])
    assert chat.store.get(session)["channel"] == "qq"
    assert all(t["channel"] == "qq" for t in chat.store.get(session)["turns"])
    assert len(chat.model.calls) == 2

    async def check_reader():
        async with client(chat.memory.path, "--read-only", "--no-vector") as agent:
            rid = replay["memory_id"]
            hits = (await call(agent, "memory_search", query="白鹭湾"))["results"]
            hit = next(row for row in hits if row["id"] == rid)
            record = await call(agent, "memory_get", id=rid)
            assert hit["channel"] == record["conversation"]["channel"] == "qq"
            assert record["conversation"]["quote"] == MESSAGE
            assert record["conversation"]["thread_id"] == session
            assert record["actor"] == "agent" and ANSWER not in str(record)

    asyncio.run(check_reader())


def test_web_can_read_but_cannot_forge_replay_or_append_qq(chat):
    turn = chat.send_qq(*event())
    app = create_app(chat.memory, chat.model, summary_model=Model("", ""))
    with TestClient(app, base_url="http://127.0.0.1") as web:
        assert web.get("/api/chats").json()["items"][0]["channel"] == "qq"
        assert web.get("/api/chats/" + turn["thread_id"]).json()["turns"][0]["channel"] == "qq"
        for endpoint in ("/api/chat", "/api/ingest"):
            payload = {"message": MESSAGE, "request_id": "from-http"}
            if endpoint == "/api/chat":
                payload["use_go"] = True
            assert web.post(endpoint, json=payload | {"channel": "qq"}).status_code == 422
            for extra in ({"thread_id": turn["thread_id"]}, {"request_id": turn["request_id"]}):
                assert web.post(endpoint, json=payload | extra).status_code == 400
    assert len(chat.model.calls) == 1 and chat.store.threads()[0]["turn_count"] == 1
    with pytest.raises(ValueError):
        chat.store.append(turn["thread_id"], MESSAGE, ANSWER, "web", "forged")


def test_deduplication_and_conflicting_events(chat):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: chat.send_qq(*event()), range(6)))
    assert sum(not r["replayed"] for r in results) == 1
    assert len({r["id"] for r in results}) == 1
    for args in (event(1, "篡改内容"), (OTHER.hex, MESSAGE, event()[2])):
        with pytest.raises(ValueError):
            chat.send_qq(*args)
    assert len(chat.model.calls) == 1 and chat.store.threads()[0]["turn_count"] == 1
    assert chat.work_once() and not chat.work_once() and chat.memory.count() == 1


def test_live_reservation_prevents_a_second_model_call_across_clients(chat):
    peer = Chat(Memory(chat.memory.path), FakeGo())
    entered, release = Event(), Event()

    def wait():
        entered.set()
        assert release.wait(5)

    chat.model.on_call = wait
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(chat.send_qq, *event())
        try:
            assert entered.wait(5)
            with pytest.raises(ValueError):
                peer.send_qq(*event())
            with pytest.raises(ValueError):
                peer.send(MESSAGE, event()[2])
            with pytest.raises(BlockingIOError):
                peer.send_qq(*event(2))
        finally:
            release.set()
        first = job.result()
    assert peer.send_qq(*event())["replayed"] and not peer.model.calls
    assert peer.send_qq(*event(2))["thread_id"] == first["thread_id"]


def test_timeout_or_interruption_never_retries_an_ambiguous_request(chat, monkeypatch):
    def timeout():
        raise ModelError("模拟超时")

    chat.model.on_call = timeout
    with pytest.raises(ModelError):
        chat.send_qq(*event())
    peer = Chat(Memory(chat.memory.path), FakeGo())
    with pytest.raises(ValueError):
        peer.send_qq(*event())
    assert not peer.store.threads() and not peer.model.calls
    monkeypatch.setattr("everything.conversations.time", lambda: 1000)
    with chat.store.qq_dispatch(*event(2)):
        pass  # Process exited after reserving, before a result was committed.
    monkeypatch.setattr("everything.conversations.time", lambda: 1400)
    with pytest.raises(ValueError):
        peer.send_qq(*event(2))
    assert not peer.send_qq(*event(3))["replayed"] and len(peer.model.calls) == 1
    with sqlite3.connect(chat.memory.path) as db:
        attempts = db.execute("SELECT digest,peer FROM qq_chat_attempts").fetchall()
        assert len(attempts) == 2 and all(
            len(digest) == 32 and scope is None for digest, scope in attempts
        )


def test_deleted_summary_does_not_regenerate_and_deleting_thread_retires_session(chat):
    first = chat.send_qq(*event())
    assert chat.work_once()
    chat.memory.forget(chat.store.by_request(event()[2])["memory_id"], True)
    replay = chat.send_qq(*event())
    assert replay["replayed"] and replay["summary_status"] == "disabled"
    assert not chat.work_once() and not chat.memory.count()
    chat.store.forget(first["thread_id"], True)
    with pytest.raises(ValueError, match="已删除"):
        chat.send_qq(*event())
    fresh = chat.send_qq(*event(2))
    assert fresh["thread_id"] != first["thread_id"] and len(chat.model.calls) == 2


def test_deleted_during_generation_cannot_reappear(chat):
    first = chat.send_qq(*event())
    chat.model.on_call = lambda: chat.store.forget(first["thread_id"], True)
    with pytest.raises(KeyError):
        chat.send_qq(*event(2))
    with pytest.raises(ValueError):
        chat.send_qq(*event(2))
    assert not chat.store.threads() and not chat.work_once()


def test_no_private_pastes_provider_fallback_or_replay_of_an_old_inbox_event(chat):
    with pytest.raises(ValueError):
        chat.send_qq(*event(1, "密码为测试占位内容"))
    with pytest.raises(ValueError):
        chat.send_qq("not-an-opaque-id", MESSAGE, event()[2])
    chat.ingest(MESSAGE, event()[2])
    with pytest.raises(ValueError):
        chat.send_qq(*event())
    with pytest.raises(ModelError):
        Chat(chat.memory, LocalSummary()).send_qq(*event(2))
    assert not chat.model.calls
