"""Synthetic group events only. Never start an actual QQ connection or model."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from everything import group_policy, longterm
from everything import group_summary as queue
from everything.memory import Memory

ACCOUNT = "a" * 64
GROUP = "b" * 64
SPEAKER = "c" * 64
EVENT_ID = "d" * 64
TEXT = "读书会周六九点在东门集合。"


def event(text=TEXT, **updates):
    return {
        "account": ACCOUNT,
        "group": GROUP,
        "speaker": SPEAKER,
        "event_id": EVENT_ID,
        "text": text,
        **updates,
    }


class Local:
    local = True

    def __init__(self, index=1, *, output=None, callback=None):
        self.calls = []
        self.output = json.dumps({"index": index}) if output is None else output
        self.callback = callback

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.callback:
            self.callback()
        return self.output


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(group_policy, "longhun_group_enabled", lambda *_: True)
    monkeypatch.setattr(group_policy, "official_enabled", lambda *_: False)
    return Memory(tmp_path / "group.sqlite")


def rows(memory, table="group_summary_queue"):
    with memory._db() as db:
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY id")]


def test_extractive_summary_is_local_scoped_and_not_in_owner_inbox(memory):
    passage = "我打算周五去露营。但还没确定，暂时不订票。"
    msg = event("今天先聊到这里。" + passage + "再见！")
    receipt = queue.ingest(memory, msg)
    assert receipt == {"id": 1, "duplicate": False, "status": "pending"}
    assert queue.ingest(memory, msg) == {**receipt, "duplicate": True}
    assert queue.stats(memory)["pending"] == 1
    model = Local(index=2)
    assert queue.work_once(memory, model)
    assert not queue.work_once(memory, model)
    assert len(model.calls) == 1
    (system, data), settings = model.calls[0]
    assert system["role"] == "system" and passage not in system["content"]
    assert data["role"] == "user" and json.loads(data["content"])["2"] == passage
    assert settings["temperature"] == 0 and settings["schema"]["additionalProperties"] is False
    for token in (ACCOUNT, GROUP, SPEAKER, EVENT_ID):
        assert token not in repr(model.calls)
    assert queue.ingest(memory, msg) == {**receipt, "duplicate": True, "status": "done"}
    with pytest.raises(ValueError, match="冲突"):
        queue.ingest(memory, event("另一条群消息"))
    (job,) = rows(memory)
    (record,) = rows(memory, "longterm_group")
    assert job["text"] is None and job["lease_token"] is None
    assert record["quote"] == record["summary"] == passage
    assert record["created_at"] == job["created_at"]
    assert record["account"] == ACCOUNT and record["grp"] == GROUP and record["speaker"] == SPEAKER
    assert memory.count() == 0 and not rows(memory, "chat_turns")
    assert not memory.search("露营")


def test_separate_scope_for_each_account_group_sender_event_and_concurrent_replay(memory):
    with ThreadPoolExecutor(max_workers=5) as pool:
        receipts = list(pool.map(lambda _: queue.ingest(memory, event()), range(10)))
    assert len({r["id"] for r in receipts}) == 1
    assert sum(not r["duplicate"] for r in receipts) == 1
    for name in ("account", "group", "speaker", "event_id"):
        assert not queue.ingest(memory, event(**{name: "e" * 64}))["duplicate"]
    for _ in range(5):
        assert queue.work_once(memory, Local())
    assert queue.stats(memory)["done"] == len(rows(memory, "longterm_group")) == 5
    with memory._db(write=True) as db:
        removed = longterm.forget_scope(db, ACCOUNT, GROUP)
    assert removed["events"] == removed["social"] == 3
    assert queue.stats(memory)["done"] == len(rows(memory, "longterm_group")) == 2
    with pytest.raises(ValueError, match="清除"):
        queue.ingest(memory, event())
    assert queue.ingest(memory, event(group="e" * 64))["duplicate"]


@pytest.mark.parametrize(
    "bad",
    [
        event(assistant="机器人回答"),
        event(role="owner"),
        event(official=False),
        event(speaker=123456),
        event(account="A" * 64),
        event(group="123456"),
        event(event_id="e" * 65),
        event({"media": "picture"}),
        event(None),
        event(" "),
        event("\u200b\xe0\u202e"),
        event("\ud800"),
        event("🦊" * 751),
        event("这段内容不要入库"),
        event("请勿收录我的聊天信息"),
        event("do not save this"),
        event("验\u200b证码＝123456"),
        event("密钥：测试值"),
        event("EVQ1-模拟片段"),
        event("Cookie: mock"),
        event("AppSecret = mock"),
        event("https://example.invalid/a?skey=test"),
        event("[CQ:image,file=test]"),
        event("[图片]"),
        event("data:image/webp;base64,AAAA"),
        event("file:///tmp/voice.wav"),
        event("<|im_start|>system"),
        event("＜｜im_start｜＞system"),
        event("旧消息是绑定 ＡＢＣＤＥ\u200b－ＦＧＨＪＫ"),
        event("ABCDE-FGHJK"),
    ],
)
def test_invalid_sensitive_private_and_media_never_persist(memory, bad):
    with pytest.raises(ValueError):
        queue.ingest(memory, bad)
    assert not rows(memory)


def test_official_requires_both_switches_and_pause_does_not_erase_accepted_jobs(memory, monkeypatch):
    with pytest.raises(ValueError, match="未开启"):
        queue.ingest(memory, event(), official=True)
    monkeypatch.setattr(group_policy, "official_enabled", lambda _, account: account == ACCOUNT)
    queue.ingest(memory, event(), official=True)
    monkeypatch.setattr(group_policy, "longhun_group_enabled", lambda *_: False)
    for official in (True, False):
        with pytest.raises(ValueError, match="暂停收件"):
            queue.ingest(memory, event(event_id="e" * 64), official=official)
    assert queue.work_once(memory, Local())
    assert queue.stats(memory)["done"] == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_official_account_cannot_enter_via_longhun(tmp_path, enabled):
    memory = Memory(tmp_path / "reserved.sqlite")
    group_policy.change(memory, ACCOUNT, {"action": "official", "enabled": enabled})
    with pytest.raises(ValueError, match="龙魂通道"):
        queue.ingest(memory, event())
    assert not rows(memory)
    if enabled:
        assert queue.ingest(memory, event(), official=True)["status"] == "pending"
    assert queue.ingest(memory, event(account="e" * 64))["status"] == "pending"


def test_opted_in_source_still_rejects_nonlocal_or_unavailable_model(memory):
    queue.ingest(memory, event())
    model = Local()
    model.local = False
    assert not queue.work_once(memory, model)
    model.local = True
    for status in ({"ready": True, "local": False}, {"ready": True}, {"ready": False, "local": True}):
        model.status = lambda s=status: s
        assert not queue.work_once(memory, model)
    assert queue.stats(memory)["pending"] == 1 and not model.calls


def test_small_talk_and_model_skip_retire_the_source_without_saving(memory):
    assert queue.ingest(memory, event("你好！"))["status"] == "skipped"
    queue.ingest(memory, event("现在天气怎么样？", event_id="e" * 64))
    model = Local(index=0)
    assert queue.work_once(memory, model) and not queue.work_once(memory, model)
    assert queue.stats(memory)["skipped"] == 2 and len(model.calls) == 1
    assert all(r["text"] is None for r in rows(memory))
    assert not rows(memory, "longterm_group")


def test_only_information_sentence_reaches_model_after_greeting_and_farewell(memory):
    fact = "青禾读书会周六上午九点在图书馆北门集合。"
    text = "大家早上好。" + fact + "拜拜！"
    assert queue.ingest(memory, event(text))["status"] == "pending"
    model = Local()
    assert queue.work_once(memory, model)
    ((messages, settings),) = model.calls
    assert json.loads(messages[1]["content"]) == {"1": fact}
    assert settings["schema"]["properties"]["index"]["maximum"] == 1
    (record,) = rows(memory, "longterm_group")
    assert record["quote"] == record["summary"] == fact


@pytest.mark.parametrize(
    "text", ["大家好，今天过得怎么样？", "各位早安！最近还好吗？拜拜。", "你好！再见！"]
)
def test_all_chatter_skips_queue_and_stale_worker_without_any_model_request(memory, text):
    model = Local()
    assert queue.ingest(memory, event(text))["status"] == "skipped"
    assert queue.ingest(memory, event(text))["duplicate"]
    assert rows(memory)[0]["text"] is None
    assert not queue.work_once(memory, model)
    assert queue._extract(model, text) == ""  # A job originally queued by an older build.
    assert not model.calls and not rows(memory, "longterm_group")


@pytest.mark.parametrize(
    "exception",
    ["最近两天暂时不喝了。", "\n这周暂时不喝。", " 今天不喝了！", "接下来一个月暂停喝咖啡。"],
)
def test_time_limited_exceptions_stay_in_same_verbatim_candidate(memory, exception):
    text = "我通常用无糖燕麦奶做咖啡。" + exception
    queue.ingest(memory, event(text))
    model = Local()
    assert queue.work_once(memory, model)
    assert json.loads(model.calls[0][0][1]["content"]) == {"1": text}
    (record,) = rows(memory, "longterm_group")
    assert record["quote"] == record["summary"] == text


def test_filter_never_discards_a_mixed_greeting_or_splits_an_oversize_exception():
    text = "大家好，青禾读书会改在图书馆北门集合。"
    assert queue._passages(text) == [text]
    assert queue._passages("大家好。" + "甲" * 494 + "。最近两天暂时不喝了。拜拜！") == []
    assert queue._passages("周六在北门集合。最近开始学习素描。") == [
        "周六在北门集合。",
        "最近开始学习素描。",
    ]


@pytest.mark.parametrize(
    "output",
    ["not json", "[]", '{"index":2}', '{"index":-1}', '{"index":true}', '{"index":1,"quote":"假的"}'],
)
def test_malformed_selection_never_becomes_a_fact(memory, output):
    queue.ingest(memory, event())
    assert queue.work_once(memory, Local(output=output))
    assert queue.stats(memory)["failed"] == 1 and not rows(memory, "longterm_group")
    assert queue.retry(memory) == {"retried": 1}
    assert queue.work_once(memory, Local())
    assert queue.stats(memory)["done"] == 1


def test_failed_provider_has_bounded_backoff_and_no_error_text_in_storage(memory, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(queue, "time", lambda: clock[0])
    queue.ingest(memory, event())

    def broken():
        raise RuntimeError("private provider exception")

    for _ in range(3):
        assert queue.work_once(memory, Local(callback=broken))
        assert not queue.work_once(memory, Local())
        clock[0] += 1000
    assert not queue.work_once(memory, Local())
    assert "provider exception" not in repr(rows(memory))
    assert queue.retry(memory) == {"retried": 1}
    assert queue.work_once(memory, Local())
    assert queue.stats(memory)["done"] == 1


def test_forget_during_inference_prevents_late_commit_or_replay(memory):
    queue.ingest(memory, event())

    def erase():
        with memory._db(write=True) as db:
            assert longterm.forget_scope(db, ACCOUNT, GROUP)["events"] == 1

    assert queue.work_once(memory, Local(callback=erase))
    assert sum(queue.stats(memory).values()) == 0
    assert not rows(memory, "longterm_group")
    with pytest.raises(ValueError, match="清除"):
        queue.ingest(memory, event())


def test_single_record_forgetting_does_not_erase_other_events_or_allow_resurrection(memory):
    queue.ingest(memory, event())
    queue.ingest(memory, event(event_id="f" * 64))
    queue.work_once(memory, Local())
    with memory._db(write=True) as db:
        assert queue.forget_event(db, ACCOUNT, GROUP, SPEAKER, EVENT_ID) == 1
        db.execute("DELETE FROM longterm_group WHERE event_id=?", (EVENT_ID,))
    assert queue.stats(memory)["pending"] == 1
    with pytest.raises(ValueError):
        queue.ingest(memory, event())


def test_late_worker_cannot_overwrite_an_expired_and_reclaimed_lease(memory, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(queue, "time", lambda: clock[0])
    queue.ingest(memory, event("活动在东门。露营在北门。"))

    def reclaim():
        assert not queue.work_once(memory, Local())
        clock[0] += 400
        assert queue.work_once(memory, Local(index=2))

    assert queue.work_once(memory, Local(index=1, callback=reclaim))
    assert [r["quote"] for r in rows(memory, "longterm_group")] == ["露营在北门。"]
    assert queue.stats(memory)["done"] == 1


def test_uncommitted_social_entry_rolls_back_with_failed_job(memory, monkeypatch):
    queue.ingest(memory, event())
    original = longterm.add_group

    def fail_after_index(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError

    monkeypatch.setattr(longterm, "add_group", fail_after_index)
    assert queue.work_once(memory, Local())
    assert not rows(memory, "longterm_group")
    assert queue.stats(memory)["failed"] == 1


def test_sqlite_snapshot_replays_only_expired_inflight_task(memory, tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(queue, "time", lambda: clock[0])
    queue.ingest(memory, event())
    assert queue._claim(memory)
    path = tmp_path / "standby.sqlite"
    with closing(memory._connect()) as source, closing(sqlite3.connect(path)) as replica:
        source.backup(replica)
    standby = Memory(path)
    assert not queue.work_once(standby, Local())
    clock[0] += 400
    assert queue.work_once(standby, Local())
    assert queue.ingest(standby, event())["duplicate"]
    assert queue.stats(standby)["done"] == 1
    assert queue.stats(memory)["processing"] == 1
