"""Synthetic streams only, without the transport, channels or any real account data."""

from __future__ import annotations

from datetime import datetime

import pytest

from everything import group_policy, group_summary, history, longterm, topic_extract, topic_store, topics
from everything.memory import Memory

ACCOUNT = "a" * 64
GROUP = "b" * 64
BASE = 1_700_000_000


def item(i, *, delta=0, text=None, who="c"):
    return {
        "speaker": who * 64,
        "event_id": f"{i:064x}",
        "text": text or f"读书会场地第{i}号。",
        "time": BASE + delta,
        "seq": i,
    }


def page(*messages, done=True, account=ACCOUNT, group=GROUP):
    return {"account": account, "group": group, "items": list(messages), "done": done}


def live(event, *, group=GROUP):
    return {"account": ACCOUNT, "group": group, **{k: event[k] for k in ("speaker", "event_id", "text")}}


def rows(memory, sql):
    with memory._db() as db:
        return [tuple(x) for x in db.execute(sql)]


class Model:
    local = True
    name = "local-history-fixture"

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, *args, **kwargs):
        return '{"index":1}'


@pytest.fixture
def memory(tmp_path):
    return Memory(tmp_path / "fixture.db")


@pytest.fixture
def model(monkeypatch):
    def extract(local, messages):
        local.calls.append(messages)
        if local.hook:
            local.hook()
        result = {
            "kind": "topic",
            "title": "读书会",
            "summary": "读书会场地",
            "sources": [x["id"] for x in messages],
        }
        if local.relation:
            return [result, {**result, "kind": "relation"}]
        return [result]

    local = Model()
    local.calls = []
    local.hook = None
    local.relation = False
    monkeypatch.setattr(topic_extract, "extract", extract)
    return local


def test_unordered_pages_wait_then_use_real_time_sequence_and_references(memory, model):
    events = [item(55, delta=-10), item(2), item(4, who="d"), item(8)]
    assert history.ingest(memory, page(events[3], events[2], done=False))["accepted"] == 2
    assert not topic_store.work_once(memory, model)
    assert topic_store.flush(memory) == {"queued": 0}
    doc = page(events[2], {**events[1], "seq": "2"}, events[0], done=False)
    assert history.ingest(memory, doc) == {
        "ok": True,
        "paused": False,
        "accepted": 2,
        "duplicate": 1,
        "filtered": 0,
        "forgotten": 0,
        "conflict": 0,
    }
    assert history.ingest(memory, doc)["duplicate"] == 3
    assert not topic_store.work_once(memory, model)
    assert history.stats(memory)["history_waiting"] == 4
    assert not group_summary.work_once(memory, model)
    assert history.ingest(memory, page())["accepted"] == 0
    model.local = False
    assert not topic_store.work_once(memory, model)
    model.local = True
    model.relation = True
    assert topic_store.work_once(memory, model)
    assert not topic_store.work_once(memory, model)
    assert [x["text"] for x in model.calls[0]] == [e["text"] for e in events]
    assert history.stats(memory) == {
        "history_originals": 4,
        "history_processed": 4,
        "history_waiting": 0,
        "history_failed": 0,
        "history_topics": 1,
        "history_relations": 1,
    }
    for note in topics.search(memory, "读书会"):
        refs = topics.evidence(memory, note["id"])["sources"]
        assert [x["text"] for x in refs] == [e["text"] for e in events]
        assert [datetime.fromisoformat(x["created_at"]).timestamp() for x in refs] == [
            e["time"] for e in events
        ]
    assert not memory.search("读书会")
    assert not rows(memory, "SELECT 1 FROM chat_turns")
    assert not rows(memory, "SELECT text FROM group_summary_queue WHERE text IS NOT NULL")
    assert rows(memory, "SELECT source_id,seq,from_live FROM group_history_source ORDER BY seq") == [
        (3, 2, 0),
        (2, 4, 0),
        (1, 8, 0),
        (4, 55, 0),
    ]


def test_history_duplicate_live_and_late_live_use_one_receipt_and_no_rewrite(memory, model):
    a, b = item(20), item(22, text=item(20)["text"])
    assert group_summary.ingest(memory, live(a))["status"] == "pending"
    original = rows(memory, "SELECT created_at,text FROM group_topic_source")
    receipt = history.ingest(memory, page(a, b))
    assert receipt["accepted"] == 1 and receipt["duplicate"] == 1
    assert rows(memory, "SELECT created_at,text FROM group_topic_source WHERE id=1") == original
    assert rows(memory, "SELECT from_live FROM group_history_source ORDER BY source_id") == [(1,), (0,)]
    assert group_summary.ingest(memory, live(b)) == {"duplicate": True, "id": 2, "status": "skipped"}
    assert group_summary.work_once(memory, model)
    assert not group_summary.work_once(memory, model)
    assert history.ingest(memory, page(a, b))["duplicate"] == 2
    assert (
        history.ingest(
            memory, page({**a, "text": "篡改后的原话"}, {**b, "time": BASE + 1}, {**b, "seq": 100})
        )["conflict"]
        == 3
    )
    assert rows(memory, "SELECT text FROM group_topic_source") == [(a["text"],), (a["text"],)]
    assert history.ingest(memory, page(a, group="f" * 64))["accepted"] == 1
    assert history.ingest(memory, page(a, account="e" * 64))["accepted"] == 1


def test_restore_full_pre_migration_excerpt_only_with_original_digest(memory, model):
    msg = item(1, text="周日我们在阅览室碰面。记得带绘本。")
    group_summary.ingest(memory, live(msg))
    assert group_summary.work_once(memory, model)
    with memory._db(write=True) as db:
        db.execute("UPDATE group_topic_source SET is_excerpt=1,text=(SELECT quote FROM longterm_group)")
    assert history.ingest(memory, page({**msg, "text": msg["text"] + "伪造"}))["conflict"] == 1
    assert rows(memory, "SELECT is_excerpt FROM group_topic_source") == [(1,)]
    assert history.ingest(memory, page(msg))["duplicate"] == 1
    assert rows(memory, "SELECT is_excerpt,text FROM group_topic_source") == [(0, msg["text"])]
    assert rows(memory, "SELECT quote FROM longterm_group") == [("周日我们在阅览室碰面。",)]


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        {},
        page(done=1),
        {**page(), "items": {}},
        {**page(), "mode": "reply"},
        page(group="12345678"),
        page(account=False),
        page(*(item(i) for i in range(101))),
    ],
)
def test_closed_page_shape_and_limit(memory, bad):
    with pytest.raises(ValueError):
        history.ingest(memory, bad)
    assert not rows(memory, "SELECT 1 FROM group_history_source")


def test_filter_per_item_and_keep_only_safe_sources(memory, model):
    regular = item(3, text="大家早上好！")
    bad = [
        None,
        [],
        {},
        {**regular, "secret": "x"},
        {**regular, "speaker": "abc"},
        {**regular, "event_id": None},
        {**regular, "seq": True},
        {**regular, "seq": -1},
        {**regular, "seq": "8" * 20},
        {**regular, "time": -1},
        {**regular, "time": BASE * 1000},
        {**regular, "time": True},
        {**regular, "text": "含有密码=secret"},
        {**regular, "text": "请勿记录此消息。"},
        {**regular, "text": "长" * 1501},
    ]
    result = history.ingest(memory, page(*bad, regular))
    assert result["filtered"] == len(bad) and result["accepted"] == 1
    assert not topic_store.work_once(memory, model)
    assert rows(memory, "SELECT text,status FROM group_topic_source") == [(regular["text"], "skipped")]
    assert history.stats(memory)["history_processed"] == 1
    group_policy.change(memory, "d" * 64, {"action": "official", "enabled": False})
    with pytest.raises(ValueError, match="官方"):
        history.ingest(memory, page(item(4), account="d" * 64))


def test_pause_forget_cascades_and_tombstones(memory, model):
    events = [item(1), item(2)]
    history.ingest(memory, page(*events))
    assert topic_store.work_once(memory, model)
    assert history.stats(memory)["history_topics"] == 1
    with memory._db(write=True) as db:
        group_summary.forget_event(db, ACCOUNT, GROUP, events[0]["speaker"], events[0]["event_id"])
    assert not history.stats(memory)["history_topics"]
    assert history.ingest(memory, page(*events))["forgotten"] == 1
    assert not topics.search(memory, "读书会")
    body = {"account": ACCOUNT, "group": GROUP}
    group_policy.change(memory, None, {**body, "action": "forget_scope", "confirm": True})
    assert not rows(memory, "SELECT * FROM group_history_batch")
    assert history.ingest(memory, page(*events))["paused"]
    group_policy.change(memory, None, {**body, "action": "switch", "enabled": True})
    assert history.ingest(memory, page(*events))["forgotten"] == 2
    assert not history.stats(memory)["history_originals"]
    assert not rows(memory, "PRAGMA foreign_key_check")


def test_forget_during_inference_and_cross_group_isolation(memory, model):
    history.ingest(memory, page(item(1), item(2)))
    history.ingest(memory, page(item(1, who="d"), item(2, who="d"), group="e" * 64))

    def erase():
        with memory._db(write=True) as db:
            longterm.forget_scope(db, ACCOUNT, GROUP)

    model.hook = erase
    assert topic_store.work_once(memory, model)
    assert not topics.search(memory, "读书会")
    model.hook = None
    assert topic_store.work_once(memory, model)
    assert len(topics.search(memory, "读书会")) == 1
    assert all(len({m["speaker"] for m in batch}) == 1 for batch in model.calls)


def test_on_interrupted_import_timeout_then_local_retry(memory, model, monkeypatch):
    now = [BASE + 10000]
    for module in (topic_store, history):
        monkeypatch.setattr(module, "time", lambda: now[0])
    history.ingest(memory, page(item(1), item(2), done=False))
    now[0] += 599
    assert not topic_store.work_once(memory, model)
    now[0] += 1

    def fail():
        raise ValueError("fake provider error")

    model.hook = fail
    assert topic_store.work_once(memory, model)
    assert history.stats(memory)["history_failed"] == 2
    assert not topic_store.work_once(memory, model)
    now[0] += 30
    model.hook = None
    assert topic_store.work_once(memory, model)
    assert history.stats(memory)["history_topics"] == 1


def test_live_first_but_archive_not_starved(memory, model):
    history.ingest(memory, page(item(1), item(2)))
    history.ingest(memory, page(item(3), item(4), group="e" * 64, done=False))
    for i in range(50):
        group_summary.ingest(memory, live(item(i + 100), group="e" * 64))
    for _ in range(4):
        assert topic_store.work_once(memory, model)
    assert [batch[0]["id"] for batch in model.calls] == [5, 15, 25, 1]
    assert history.stats(memory)["history_waiting"] == 2
    assert history.stats(memory)["history_processed"] == 2


def test_upgrade_keeps_existing_sources_in_live_lane(memory):
    group_summary.ingest(memory, live(item(1)))
    with memory._db(write=True) as db:
        db.execute("DROP INDEX group_topic_live")
        db.execute("DROP INDEX group_topic_live_context")
        db.execute("DROP INDEX group_topic_archived")
        db.execute("DROP INDEX group_topic_wait")
        db.execute("ALTER TABLE group_topic_source DROP COLUMN history_seq")
        for _ in range(2):
            topic_store.schema(db)
            history.schema(db)
    assert rows(memory, "SELECT history_seq,text FROM group_topic_source") == [(None, item(1)["text"])]
    assert history.ingest(memory, page(item(1)))["duplicate"] == 1


@pytest.mark.parametrize("live_id", [1, 2])
def test_live_and_archive_overlap_once_in_chronological_order(memory, model, live_id):
    events = [item(1), item(2, who="d")]
    group_summary.ingest(memory, live(events[live_id - 1]))
    history.ingest(memory, page(*reversed(events)))
    assert topic_store.work_once(memory, model)
    assert [m["text"] for m in model.calls[0]] == [e["text"] for e in events]
    assert history.ingest(memory, page(*events))["duplicate"] == 2
    assert history.stats(memory)["history_topics"] == 1
    assert not topic_store.work_once(memory, model)
    assert rows(memory, "SELECT COUNT(*) FROM group_topic_source") == [(2,)]
    assert rows(memory, "SELECT COUNT(*) FROM group_topic_ref") == [(2,)]
