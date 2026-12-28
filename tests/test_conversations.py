import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from everything.conversations import Conversations
from everything.memory import Memory


@pytest.fixture
def chats(tmp_path):
    return Conversations(Memory(tmp_path / "chat.sqlite3"))


def test_chat_threads_and_opt_out_survive_restart(chats):
    assert chats.threads() == []
    private = chats.append(None, "今天\n闲聊", "好。", "local", "one", remember=False)
    other = chats.append(None, "另一个主题", "收到。", "local", "two")
    tid = private["thread_id"]
    last = chats.append(tid, "  原话保留空格  ", "  助手回复  ", "local", "three")
    chats = Conversations(Memory(chats.memory.path))
    assert chats.threads()[0] == {
        "id": tid,
        "title": "今天 闲聊",
        "updated_at": last["created_at"],
        "turn_count": 2,
    }
    assert chats.get(tid)["turns"] == [private, last]
    assert last["user"] == "  原话保留空格  " and last["assistant"] == "  助手回复  "
    assert private["summary_status"] == "disabled"
    assert chats.claim()["id"] == other["id"]
    assert chats.claim()["id"] == last["id"]
    assert chats.claim() is None
    assert chats.finish(other["id"], "")["summary_status"] == "skipped"
    assert chats.memory.count() == 0
    for turn in (other, private):
        with pytest.raises(ValueError):
            chats.retry(turn["id"])
    with pytest.raises(KeyError):
        chats.append("missing", "请求", "回复", "local", "four")
    with pytest.raises(ValueError):
        chats.append(None, "请求", "回复", "local", "four", remember="false")


def test_summary_needs_user_evidence_and_cannot_become_an_owned_fact(chats):
    turn = chats.append(None, "我想周六去青岛。别记下我的午饭。", "建议坐高铁。", "local", "one")
    job = chats.claim()
    assert "lease_token" not in chats.by_request("one")
    for quote, kind in (("", "note"), ("建议坐高铁", "plan"), ("去青岛", "fact"), ("青岛", "other")):
        with pytest.raises(ValueError):
            chats.finish(job["id"], "周末出行", quote, kind, lease_token=job["lease_token"])
    assert chats.memory.count() == 0
    quote = "我想周六去青岛"
    done = chats.finish(job["id"], "周末出行", quote, "plan", lease_token=job["lease_token"])
    assert done["summary_status"] == "done"
    store = Memory(chats.memory.path)
    (hit,) = store.search("青岛")
    assert (hit["actor"], hit["kind"], hit["source"]) == ("agent", "plan", "对话摘要")
    assert quote in hit["text"] and "周末出行" in hit["text"]
    assert "午饭" not in str(hit) and "高铁" not in str(hit)
    rid = done["memory_id"]
    assert (
        store.get(rid)["conversation"]
        == hit["conversation"]
        == {
            "thread_id": turn["thread_id"],
            "turn_id": turn["id"],
            "quote": quote,
            "created_at": turn["created_at"],
        }
    )
    with pytest.raises(ValueError):
        store.capture("冒充自动摘要", source="对话摘要")
    with pytest.raises(ValueError):
        store.revise(rid, "已经去过", kind="fact")
    revised = store.revise(rid, "行程取消")
    assert revised["conversation"] == hit["conversation"]
    assert store.search("青岛") == []
    with pytest.raises(ValueError):
        chats.finish(job["id"], "旧结果", quote, lease_token=job["lease_token"])
    assert store.get(rid)["text"] == "行程取消"
    assert chats.claim() is None


def test_job_and_index_commit_atomically_and_retry_is_explicit(chats, monkeypatch):
    chats.append(None, "选用海棠计划", "同意", "local", "one")
    job = chats.claim()
    original = chats.memory._index

    def broken_index(*args):
        original(*args)
        raise RuntimeError("模拟索引失败")

    with monkeypatch.context() as patch:
        patch.setattr(chats.memory, "_index", broken_index)
        with pytest.raises(RuntimeError):
            chats.finish(job["id"], "选定计划", "海棠计划", lease_token=job["lease_token"])
    assert chats.memory.count() == 0
    assert chats.memory.search("海棠计划") == []
    failed = chats.fail(job["id"], "索引失败", lease_token=job["lease_token"])
    assert failed["summary_status"] == "failed" and failed["error"] == "索引失败"
    assert chats.claim() is None
    assert chats.retry(job["id"])["error"] is None
    next_job = chats.claim()
    assert next_job["lease_token"] != job["lease_token"]
    done = chats.finish(next_job["id"], "选定计划", "海棠计划", lease_token=next_job["lease_token"])
    assert chats.memory.search("海棠")[0]["id"] == done["memory_id"]


def test_redelivery_and_claim_are_serialized_across_clients(chats):
    clients = [Conversations(Memory(chats.memory.path)) for _ in range(4)]

    def append(i):
        return clients[i].append(None, "预约会议", f"回复 {i}", "local", "same")

    with ThreadPoolExecutor(max_workers=4) as pool:
        appended = list(pool.map(append, range(4)))
        jobs = list(pool.map(lambda client: client.claim(), clients))
    assert appended == [appended[0]] * 4
    assert sum(job is not None for job in jobs) == 1
    assert chats.threads()[0]["turn_count"] == 1
    with pytest.raises(ValueError):
        chats.append(None, "改成别的请求", "回复", "local", "same")
    with pytest.raises(ValueError):
        chats.append(None, "预约会议", "回复", "local", "same", remember=False)
    with pytest.raises(ValueError):
        chats.append("other", "预约会议", "回复", "local", "same")


def test_expired_worker_cannot_write_over_reclaimed_job(chats, monkeypatch):
    turn = chats.append(None, "明天写作", "好", "local", "one")
    monkeypatch.setattr("everything.conversations.time", lambda: 1000)
    old = chats.claim()
    monkeypatch.setattr("everything.conversations.time", lambda: 1500)
    other = Conversations(Memory(chats.memory.path))
    new = other.claim()
    assert old["id"] == new["id"] == turn["id"]
    with pytest.raises(ValueError):
        chats.finish(old["id"], "过期摘要", "写作", lease_token=old["lease_token"])
    with pytest.raises(ValueError):
        chats.fail(old["id"], "过期失败", lease_token=old["lease_token"])
    other.finish(new["id"], "新摘要", "写作", lease_token=new["lease_token"])
    assert chats.memory.count() == 1
    assert chats.by_request("one")["summary"] == "新摘要"


def test_forgetting_memory_disables_rebuild_but_preserves_chat(chats):
    turn = chats.append(None, "我想读书", "好", "local", "one")
    done = chats.finish(chats.claim()["id"], "阅读计划", "读书")
    Memory(chats.memory.path).forget(done["memory_id"], confirm=True)
    kept = chats.get(turn["thread_id"])["turns"][0]
    assert kept == {**turn, "summary_status": "disabled"}
    assert chats.append(None, "我想读书", "再次回复", "local", "one") == kept
    with pytest.raises(ValueError):
        chats.retry(turn["id"])
    assert chats.claim() is None
    assert not chats.memory.search("阅读")


def test_thread_delete_rechecks_scope_cascades_and_fences_late_writers(chats):
    store = chats.memory
    keep = store.capture("保留的数据")
    other = chats.append(None, "保留的聊天", "好", "local", "keep", remember=False)
    tid = chats.append(None, "画荷花", "好", "local", "one")["thread_id"]
    rid = chats.finish(chats.claim()["id"], "画画", "荷花")["memory_id"]
    first_feedback = store.outcome(rid, "开始了", "supports")
    store.revise(rid, "改画牡丹")
    preview = chats.forget(tid)
    assert preview == {
        "deleted": False,
        "turn_count": 1,
        "versions": [2, 1],
        "ids": [rid, first_feedback["id"]],
    }
    chats.append(tid, "吃点心", "好", "local", "two")
    with pytest.raises(ValueError, match="轮次"):
        chats.forget(tid, True, preview["ids"], preview["turn_count"], preview["versions"])
    rid2 = chats.finish(chats.claim()["id"], "午后", "点心")["memory_id"]
    preview = chats.forget(tid)
    second_feedback = store.outcome(rid, "还没开始", "contradicts")
    with pytest.raises(ValueError, match="关联记录"):
        chats.forget(tid, True, preview["ids"], preview["turn_count"], preview["versions"])
    chats.append(tid, "准备睡觉", "好", "local", "three")
    late = chats.claim()
    expected = [rid, first_feedback["id"], rid2, second_feedback["id"]]
    assert chats.forget(tid, True, expected, 3, chats.forget(tid)["versions"]) == {
        "deleted": True,
        "turn_count": 3,
        "ids": expected,
    }
    with pytest.raises(KeyError):
        chats.finish(late["id"], "晚安", "睡觉", lease_token=late["lease_token"])
    with pytest.raises(KeyError):
        chats.get(tid)
    assert chats.by_request("one") is None
    assert chats.by_request("keep") == other
    assert store.list_records() == [keep]
    with sqlite3.connect(store.path) as db:
        for table in ("chat_turns", "records", "chunks", "memory_fts"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
