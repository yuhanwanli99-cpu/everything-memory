"""Regression checks using synthetic turns, independent connections and no model service."""

import sqlite3
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from everything.answer import ask
from everything.chat import Chat, recall
from everything.conversations import Conversations
from everything.memory import Memory
from everything.webapp import create_app


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    return Memory(tmp_path / "isolated.sqlite3")


def model(complete):
    return SimpleNamespace(name="test", complete=complete, status=lambda: {"ready": False})


def summarized(chats):
    chats.append(None, "代号叫旧山谷", "收到", "test", "source")
    job = chats.claim()
    return chats.finish(job["id"], "项目名为旧山谷", job["user"], lease_token=job["lease_token"])


def test_correction_hides_old_quote_from_current_results_and_turn_card(memory):
    chats = Conversations(memory)
    original = summarized(chats)
    rid = original["memory_id"]
    memory.revise(rid, "代号改成晴川")
    assert chats.by_request("source")["summary"] == "代号改成晴川"
    assert memory.get(rid)["conversation"]["quote"] == original["user"]
    assert memory.get(rid)["history"][0]["version"] == 1
    assert memory.search("旧山谷") == []
    feedback = memory.outcome(rid, "发布成功", "supports")
    detail = memory.review(rid, full=True)
    assert detail["record"] == memory.get(rid) and detail["supports"] == [feedback]
    for result in (
        memory.search("晴川"),
        memory.list_records(),
        memory.review(rid),
        recall(memory, "晴川"),
        ask(memory, "发布成功", model=model(None)),
        ask(memory, "总结我的记忆", model=model(None)),
    ):
        assert "晴川" in str(result) and "旧山谷" not in str(result)


def test_deleted_thread_cannot_be_recreated_by_an_old_request(memory):
    chats = Conversations(memory)
    turn = summarized(chats)
    chats.append(turn["thread_id"], "再来一轮", "好的", "test", "next")
    saved_reply = chats.by_request("source")
    Conversations(Memory(memory.path)).forget(turn["thread_id"], True)
    assert chats.by_request("source") is None
    # Even if replay had already loaded the previous result, the final write rechecks it.
    with pytest.raises(ValueError, match="已删除"):
        chats.append(None, turn["user"], saved_reply["assistant"], "test", "source")
    chat = Chat(Memory(memory.path), model(lambda _: pytest.fail("不应再次调用模型")))
    with pytest.raises(ValueError, match="已删除"):
        chat.send("再来一轮", "next")
    assert chats.threads() == [] and chats.claim() is None and memory.count() == 0
    with sqlite3.connect(memory.path) as db:
        erased = db.execute("SELECT digest FROM forgotten_chat_requests").fetchall()
        assert len(erased) == 2 and all(len(row[0]) == 32 for row in erased)
    assert chats.append(None, turn["user"], "新对话", "test", "fresh")["summary_status"] == "pending"


def test_unleased_client_and_expired_worker_cannot_commit(memory, monkeypatch):
    owner = Conversations(memory)
    other = Conversations(Memory(memory.path))
    owner.append(None, "打算去划船", "好的", "test", "boat")
    monkeypatch.setattr("everything.conversations.time", lambda: 1000)
    job = owner.claim()
    with pytest.raises(ValueError):
        other.finish(job["id"], "冒领摘要", "划船")
    monkeypatch.setattr("everything.conversations.time", lambda: 1400)
    with pytest.raises(ValueError):
        owner.finish(job["id"], "过期摘要", "划船", lease_token=job["lease_token"])
    current = other.claim()
    with pytest.raises(ValueError):
        owner.fail(job["id"], "过期失败")
    other.finish(current["id"], "新摘要", "划船", lease_token=current["lease_token"])
    assert memory.count() == 1 and owner.by_request("boat")["summary"] == "新摘要"


def test_live_refs_exclude_superseded_outcomes_even_when_the_clock_stalls(memory, monkeypatch):
    root = memory.capture("摄影项目")
    result = memory.outcome(root["id"], "已经启动", "supports")
    chat = Chat(memory, model(lambda _: "看过了"))
    turn = chat.send("摄影项目", "question", remember=False)
    assert turn["refs"] == [root["id"], result["id"]]
    monkeypatch.setattr("everything.memory._now", lambda: root["updated_at"])
    Memory(memory.path).revise(root["id"], "项目暂停")
    assert chat.store.get(turn["thread_id"])["turns"][0]["refs"] == []
    assert chat.send("摄影项目", "question", remember=False)["refs"] == []
    with pytest.raises(ValueError, match="已变化"):
        chat.store.append(
            None,
            "过期反馈",
            "无效",
            "test",
            "stale",
            expected_records={result["id"]: result["updated_at"]},
        )
    assert chat.store.by_request("stale") is None


def test_reference_cascades_do_not_delete_other_threads_or_original_memory(memory):
    chats = Conversations(memory)
    origin = summarized(chats)
    rid = origin["memory_id"]
    expected = {rid: memory.get(rid)["updated_at"]}
    for key in ("a", "b"):
        turn = chats.append(None, "查询", "收到", "test", key, remember=False, expected_records=expected)
        assert turn["refs"] == [rid]
    assert chats.forget(turn["thread_id"], True)["ids"] == []
    assert memory.get(rid)["id"] == rid and chats.by_request("a")["refs"] == [rid]
    with sqlite3.connect(memory.path) as db:
        assert db.execute("SELECT count(*) FROM chat_refs").fetchone()[0] == 1
        chats.forget(origin["thread_id"], True)
        assert db.execute("SELECT count(*) FROM chat_refs").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert chats.by_request("a")["refs"] == [] and len(chats.threads()) == 1


@pytest.mark.parametrize("changed", ["root", "feedback", "deleted"])
def test_http_chat_rejects_replies_based_on_changed_evidence(memory, changed):
    root = memory.capture("摄影项目")
    result = memory.outcome(root["id"], "周日启动", "supports")
    editor = Memory(memory.path)

    def generate(messages):
        assert "周日启动" in messages[0]["content"]
        if changed == "deleted":
            editor.forget(result["id"], True)
        else:
            editor.revise(root["id"] if changed == "root" else result["id"], "目前暂停")
        return "周日启动"

    with TestClient(create_app(memory, model(generate)), base_url="http://127.0.0.1") as web:
        reply = web.post("/api/chat", json={"message": "摄影项目", "request_id": "q"})
        assert reply.status_code == 409 and "已变化" in reply.json()["detail"]
        assert web.get("/api/chats").json()["items"] == []
    with sqlite3.connect(memory.path) as db:
        assert db.execute("SELECT count(*) FROM chat_refs").fetchone()[0] == 0
