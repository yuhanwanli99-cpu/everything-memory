"""Synthetic evidence only. No QQ accounts, real databases or model providers."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from everything import group_summary, longterm, topic_extract
from everything import topic_store as store
from everything.memory import Memory

ACCOUNT = "a" * 64
GROUP = "b" * 64


def event(index, text="周五的读书会约在图书馆北门。", *, account=ACCOUNT, group=GROUP, speaker="c"):
    return {
        "account": account,
        "group": group,
        "speaker": speaker * 64,
        "event_id": f"{index:064x}",
        "text": text,
    }


def digest(*ids, kind="topic"):
    return {"kind": kind, "title": "周五读书会", "summary": "约在北门见面。", "sources": list(ids)}


def rows(memory, query):
    with memory._db() as db:
        return [tuple(row) for row in db.execute(query)]


class Local:
    name = "test-local"
    local = True

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, *args, **kwargs):
        return '{"index":1}'


@pytest.fixture
def memory():
    return Memory(":memory:")


@pytest.fixture
def model(monkeypatch):
    def extract(local, messages):
        local.calls.append(messages)
        if local.callback:
            local.callback()
        return local.results

    monkeypatch.setattr(topic_extract, "extract", extract)
    local = Local()
    local.calls = []
    local.results = [digest(1, 2)]
    local.callback = None
    return local


@pytest.fixture
def clock(monkeypatch):
    seconds = [1_800_000_000]

    def stamp():
        return (
            datetime.fromtimestamp(seconds[0], UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )

    monkeypatch.setattr(group_summary, "_now", stamp)
    monkeypatch.setattr(store, "_now", stamp)
    monkeypatch.setattr(store, "time", lambda: seconds[0])
    return seconds


def test_sources_outlive_single_extraction_and_erase_cascades(memory, model):
    events = [event(1), event(2, "我负责带书和便签。", speaker="d"), event(3, "我带黑板。", speaker="e")]
    for payload in events:
        receipt = group_summary.ingest(memory, payload)
        assert receipt["status"] == "pending"
        assert group_summary.ingest(memory, payload)["duplicate"]
        assert group_summary.work_once(memory, model)
    assert group_summary.ingest(memory, event(4, "大家好！"))["status"] == "skipped"
    assert rows(memory, "SELECT text FROM group_summary_queue WHERE text IS NOT NULL") == []
    assert rows(memory, "SELECT id,text,is_excerpt FROM group_topic_source ORDER BY id") == [
        (i, payload["text"], 0) for i, payload in enumerate(events, 1)
    ]
    assert not store.work_once(memory, model)
    assert store.flush(memory) == {"queued": 1}
    model.results = [digest(3, 2), digest(2, 3), digest(2, 3, kind="relation")]
    assert store.work_once(memory, model)
    assert not store.work_once(memory, model)
    assert store.stats(memory) == {
        "pending": 0,
        "processing": 0,
        "failed": 0,
        "done": 2,
        "skipped": 1,
        "topics": 1,
        "relations": 1,
    }
    (messages,) = model.calls
    assert [m["id"] for m in messages] == [1, 2, 3]
    for msg, payload in zip(messages, events, strict=True):
        assert msg.keys() == {"id", "text", "speaker", "created_at"}
        assert msg["speaker"] == payload["speaker"] and msg["text"] == payload["text"]
        assert msg["created_at"].endswith("Z")
    assert rows(
        memory, "SELECT source_id,position,member FROM group_topic_ref ORDER BY topic_id,position"
    ) == [(2, 1, 2), (3, 2, 3), (2, 1, 2), (3, 2, 3)]
    assert (
        rows(memory, "SELECT model,started_at,ended_at FROM group_topic")
        == [(model.name, messages[1]["created_at"], messages[2]["created_at"])] * 2
    )
    assert rows(memory, "SELECT COUNT(*) FROM group_topic_fts WHERE terms MATCH '便签'") == [(2,)]
    assert not memory.search("便签")
    with memory._db(write=True) as db:
        rev = longterm.revision(db)
        assert group_summary.forget_event(
            db, ACCOUNT, GROUP, events[1]["speaker"], events[1]["event_id"]
        )
        assert longterm.revision(db) > rev
        store.schema(db)
    for table in ("group_topic", "group_topic_ref", "group_topic_fts"):
        assert not rows(memory, f"SELECT * FROM {table}")
    assert rows(memory, "SELECT id FROM group_topic_source ORDER BY id") == [(1,), (3,)]
    with pytest.raises(ValueError, match="清除"):
        group_summary.ingest(memory, events[1])
    with memory._db(write=True) as db:
        longterm.forget_scope(db, ACCOUNT, GROUP)
    assert not rows(memory, "SELECT * FROM group_topic_source")
    assert not rows(memory, "PRAGMA foreign_key_check")


def test_upgrade_identifies_full_quotes_by_fingerprint_only(monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "schema", lambda db: None)
        legacy.setattr(store, "capture", lambda db, queue_id: None)
        memory = Memory(":memory:")
        for payload in (event(1), event(2, "周五集合。请记得带书。"), event(3, "大家好！"), event(4)):
            group_summary.ingest(memory, payload)
        assert group_summary.work_once(memory, Local())
        assert group_summary.work_once(memory, Local())
    with memory._db(write=True) as db:
        store.schema(db)
        store.schema(db)
    assert rows(memory, "SELECT id,text,is_excerpt FROM group_topic_source ORDER BY id") == [
        (1, event(1)["text"], 0),
        (2, "周五集合。", 1),
        (4, event(4)["text"], 0),
    ]
    assert (
        rows(
            memory,
            """SELECT s.id FROM group_topic_source s JOIN group_summary_queue q USING(id)
           WHERE s.created_at<>q.created_at OR s.speaker<>q.speaker OR s.event_id<>q.event_id""",
        )
        == []
    )


def test_extractor_and_storage_share_window_numbers(memory):
    texts = ("我下周准备去骑车。", "读书会我负责准备绘本。", "读书会我负责布置会场。")
    for i, text in enumerate(texts):
        group_summary.ingest(memory, event(i, text, speaker="cde"[i]))
    store.flush(memory)

    def complete(messages, **kwargs):
        assert all(value not in repr(messages) for value in (ACCOUNT, GROUP, "c" * 64, "d" * 64))
        return json.dumps({"items": [digest(2, 3)]}, ensure_ascii=False)

    local = Local()
    local.complete = complete
    assert store.work_once(memory, local)
    assert store.stats(memory)["topics"] == store.stats(memory)["relations"] == 1
    assert (
        rows(memory, "SELECT source_id,member FROM group_topic_ref ORDER BY topic_id,position")
        == [(2, 2), (3, 3)] * 2
    )
    for (summary,) in rows(memory, "SELECT summary FROM group_topic"):
        assert "群友2" in summary and "群友3" in summary and "群友1" not in summary


def test_no_cloud_and_wait_for_quiet_or_maximum_age(memory, model, clock):
    group_summary.ingest(memory, event(1))
    clock[0] += 100
    assert store.flush(memory) == {"queued": 0}
    group_summary.ingest(memory, event(2))
    clock[0] += 44
    assert not store.work_once(memory, model)
    clock[0] += 1
    model.local = False
    assert not store.work_once(memory, model)
    model.local = True
    for info in ({"local": True, "ready": False}, {"local": False, "ready": True}, {"ready": True}):
        model.status = lambda value=info: value
        assert not store.work_once(memory, model)
    assert not model.calls and store.stats(memory)["pending"] == 2
    del model.status
    assert store.work_once(memory, model)
    group_summary.ingest(memory, event(3, group="e" * 64))
    clock[0] += 181
    group_summary.ingest(memory, event(4, group="e" * 64))
    model.results = [digest(3, 4)]
    assert store.work_once(memory, model)
    assert store.stats(memory)["topics"] == 2


def test_no_cross_account_group_or_day(memory, model, clock):
    group_summary.ingest(memory, event(1))
    clock[0] += 86400
    group_summary.ingest(memory, event(2))
    group_summary.ingest(memory, event(3, account="d" * 64))
    group_summary.ingest(memory, event(4, group="e" * 64))
    assert store.flush(memory) == {"queued": 0}
    assert store.work_once(memory, model)
    assert not model.calls and not store.work_once(memory, model)
    group_summary.ingest(memory, event(5))
    assert store.flush(memory) == {"queued": 1}
    model.results = [digest(2, 5)]
    assert store.work_once(memory, model)
    assert [m["id"] for m in model.calls[0]] == [2, 5]
    assert store.stats(memory)["pending"] == 2


def test_busy_window_overlaps_only_two_and_never_repeats_old_sources(memory, model):
    for i in range(13):
        group_summary.ingest(memory, event(i))
    model.results = [digest(11, 12)]
    assert store.work_once(memory, model)
    assert store.flush(memory) == {"queued": 1}
    model.results = [digest(11, 12), digest(12, 13)]
    assert store.work_once(memory, model)
    assert [[m["id"] for m in batch] for batch in model.calls] == [list(range(1, 13)), [11, 12, 13]]
    assert store.stats(memory)["topics"] == 2
    assert not store.work_once(memory, model)


def test_character_budget_never_truncates_a_message(memory, model):
    body = ("读书" * 199 + "会。") * 2
    for i in range(4):
        group_summary.ingest(memory, event(i, body))
    assert store.work_once(memory, model)
    assert len(model.calls[0]) == 3 and all(m["text"] == body for m in model.calls[0])
    assert sum(len(m["text"]) for m in model.calls[0]) == 2400


@pytest.mark.parametrize(
    "invalid",
    [
        digest(1, 1),
        digest(1),
        digest(1, 3),
        digest(True, 2),
        digest(1, 2, kind="relation"),
        {**digest(1, 2), "title": "题" * 31},
        {**digest(1, 2), "summary": "文" * 361},
    ],
)
def test_bad_evidence_rolls_back_entire_batch_and_retries(memory, model, clock, invalid):
    for i in (1, 2):
        group_summary.ingest(memory, event(i))
    store.flush(memory)
    model.results = [digest(1, 2), invalid]
    for delay in (30, 180, 10000):
        assert store.work_once(memory, model)
        assert store.stats(memory)["failed"] == 2
        assert not rows(memory, "SELECT rowid FROM group_topic_fts")
        assert not store.work_once(memory, model)
        clock[0] += delay
    assert not store.work_once(memory, model)
    assert store.retry(memory) == {"retried": 2}
    model.results = [digest(1, 2)]
    assert store.work_once(memory, model)
    assert store.stats(memory)["topics"] == 1


def test_deletion_during_inference_invalidates_all_outputs(memory, model):
    for i in (1, 2, 3):
        group_summary.ingest(memory, event(i))
    store.flush(memory)

    def erase_uncited_input():
        assert store.stats(memory)["processing"] == 3
        assert not store.work_once(memory, model)
        with memory._db(write=True) as db:
            group_summary.forget_event(db, ACCOUNT, GROUP, "c" * 64, event(3)["event_id"])

    model.callback = erase_uncited_input
    assert store.work_once(memory, model)
    assert store.stats(memory)["topics"] == 0
    assert store.stats(memory)["pending"] == 2
    model.callback = None
    assert store.work_once(memory, model)
    assert store.stats(memory)["topics"] == 1


def test_expired_lease_cannot_overwrite_newer_worker(memory, model, clock):
    group_summary.ingest(memory, event(1))
    group_summary.ingest(memory, event(2))
    store.flush(memory)

    def reclaim():
        model.callback = None
        clock[0] += 301
        model.results = []
        assert store.work_once(memory, model)
        model.results = [digest(1, 2)]

    model.callback = reclaim
    assert store.work_once(memory, model)
    assert len(model.calls) == 2 and store.stats(memory)["skipped"] == 2
    assert not rows(memory, "SELECT id FROM group_topic")
