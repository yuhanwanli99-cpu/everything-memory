"""Event-time recall on synthetic QQ history. No chat account or cloud model required."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from everything import group_summary, history, longterm, retrieval, topic_store, topics
from everything.chat import Chat
from everything.mcp_server import build_server
from everything.memory import Memory

SCOPE = {"account": "a" * 64, "group": "b" * 64}
DAY = datetime(2024, 3, 4, tzinfo=retrieval._LOCAL)
ASK = "群里青禾读书会几点开始？"


class Offline:
    local = True
    name = "local-time-test"
    prompt = None

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, messages, **kw):
        if "schema" not in kw:
            self.prompt = [m["content"] for m in messages]
            return "模拟短答"
        if "items" in kw["schema"]["properties"]:
            return json.dumps(
                {
                    "items": [
                        {"sources": [1, 2], "kind": "topic", "title": "读书会", "summary": "活动安排"}
                    ]
                }
            )
        return '{"index":1}'


@pytest.fixture
def example(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (DAY + timedelta(hours=15)).astimezone(tz)

    monkeypatch.setattr(retrieval, "datetime", Clock)
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    return Memory(tmp_path / "synthetic.db"), Offline()


def fill(example, since, *texts, scope=None):
    m, model = example
    start = int((DAY + since).timestamp())
    entries = [
        {
            "event_id": f"{start + i:064x}",
            "speaker": "c" * 64,
            "time": start + i,
            "seq": start + i,
            "text": text,
        }
        for i, text in enumerate(texts)
    ]
    assert history.ingest(m, {**(scope or SCOPE), "items": entries, "done": True})["accepted"] == len(
        texts
    )
    while topic_store.work_once(m, model):
        pass
    while group_summary.work_once(m, model, review=True):
        pass


def series(example):
    # Simulate a late backfill. The largest IDs and most literal matches are old.
    for hours, when, gate in [(3, "十", "北"), (-2, "九", "南"), (-27, "八", "西")]:
        fill(
            example,
            timedelta(hours=hours),
            f"青禾读书会周六{when}点开始。",
            f"青禾读书会集合地点在图书馆{gate}门。",
        )


def mcp(memory, query, *, layer="social", limit=1):
    async def search():
        answer = await build_server(memory, read_only=True).call_tool(
            "memory_search", {"query": query, "layer": layer, "limit": limit}
        )
        assert not answer.is_error
        return answer.structured_content["results"]

    return asyncio.run(search())


@pytest.mark.parametrize(
    ("question", "expected", "stamp"),
    [
        ("今天群里聊了什么？", "北门", "2024-03-04 03:00"),
        ("群聊昨天说了什么", "南门", "2024-03-03 22:00"),
        ("前天群内都在聊什么", "西门", "2024-03-02 21:00"),
        ("这周群里有哪些话题", "北门", "2024-03-04 03:00"),
    ],
)
def test_own_day_only_in_context_and_both_mcp_layers(example, question, expected, stamp):
    series(example)
    m, model = example
    context = longterm.context(m, question)
    assert expected in context and stamp in context
    assert all(gate not in context for gate in {"北门", "南门", "西门"} - {expected})
    Chat(m, model).send(question, str(uuid4()), remember=False)
    assert any(context in part for part in model.prompt)
    for layer in ("topics", "social"):
        (hit,) = mcp(m, question, layer=layer, limit=6)
        assert expected in hit["text"] and hit["verified"] is False
        assert not ({"account", "speaker", "group", "event_id"} & hit.keys())
    assert not m.search(expected)


def test_no_automatic_expansion_in_scoped_or_missing_day(example):
    m, _ = example
    fill(example, timedelta(days=-7), "茶席周六八点开始。", "茶席在西馆。")
    assert not longterm.context(m, "今天群里聊了什么")
    assert not mcp(m, "今天群里聊了什么", layer="topics")
    assert not mcp(m, "今天群里聊了什么")
    assert not longterm.context(m, "最近群里聊了什么", **SCOPE, speaker="c" * 64)
    assert longterm.group_question("转发这句话：今天群里聊了什么？") is None
    assert longterm.group_question("昨天群里今天说了什么") is None
    assert longterm.group_question("我的青禾读书会几点开始？") is None


def test_import_order_never_wins_over_source_time(example):
    series(example)
    m, model = example
    for question in ("群里最近聊了什么", ASK, "群聊青禾读书会最终定在几点？"):
        assert "北门" in longterm.context(m, question).splitlines()[0]
        for layer in ("topics", "social"):
            assert "北门" in mcp(m, question, layer=layer)[0]["text"]
    # The management cursor remains an arrival ID, including on the older page.
    page = topics.overview(m, model)["items"]
    assert "西门" in page[0]["summary"]
    assert topics.overview(m, model, before=str(page[0]["id"]))["items"] == page[1:]


def test_latest_specific_single_can_outrank_older_topic_without_cross_group_leak(example):
    m, _ = example
    series(example)
    fill(example, timedelta(hours=5), "青禾读书会改到周六十一点。")
    fill(
        example,
        timedelta(hours=7),
        "青禾游园会周六十二点开始。",
        "青禾游园会集合地点在车站。",
        scope=dict(SCOPE, group="e" * 64),
    )
    context = longterm.context(m, ASK)
    assert "十一点" in context.splitlines()[0] and "游园会" not in context
    (latest,) = mcp(m, ASK)
    assert latest["kind"] == "group" and "十一点" in latest["text"]
    assert "北门" in mcp(m, ASK, layer="topics")[0]["text"]
    assert not mcp(m, "今天群里有什么关系？")
    assert not longterm.context(m, ASK, **SCOPE, speaker="d" * 64)


def test_midnight_is_local_and_exclusive_at_the_end(example):
    m, _ = example
    for index, (seconds, word) in enumerate([(-1, "红"), (0, "青"), (86399, "白"), (86400, "蓝")]):
        fill(
            example,
            timedelta(seconds=seconds),
            f"我喜欢{word}茶。",
            scope=dict(SCOPE, group="bcde"[index] * 64),
        )
    rows = mcp(m, "今天群里聊了什么？", limit=6)
    assert [row["text"] for row in rows] == ["我喜欢白茶。", "我喜欢青茶。"]
    assert "红茶" in longterm.context(m, "昨天群里聊了什么？")


def test_cross_midnight_digest_shows_both_days_and_uses_last_message(example):
    m, _ = example
    fill(example, timedelta(seconds=-1), "青禾读书会周六六点开始。", "青禾读书会会场在南楼。")
    context = longterm.context(m, "今天群里聊了什么？")
    assert "2024-03-03 23:59 至 2024-03-04 00:00" in context
    assert not longterm.context(m, "昨天群里聊了什么？")


def test_recent_phrases_are_bounded_not_an_unrestricted_backfill(example):
    m, _ = example
    fill(example, timedelta(hours=14, minutes=41), "春分讲座周六七点开始。", "春分讲座地点在西馆。")
    fill(example, timedelta(hours=13), "立春讲座周六十点开始。", "立春讲座地点在东馆。")
    fill(example, timedelta(days=-7), "冬至讲座周六十点开始。", "冬至讲座地点在南馆。")
    for q in ("群里刚都在聊什么", "刚才群里聊了什么", "刚刚群内聊什么？"):
        (result,) = mcp(m, q, layer="topics", limit=6)
        assert "春分讲座" in result["text"]
    assert len(mcp(m, "这几天群里有哪些话题", layer="topics", limit=6)) == 2
    assert len(mcp(m, "最近群里有哪些话题", layer="topics", limit=6)) == 3


def utc(seconds):
    stamp = (DAY + timedelta(seconds=seconds)).astimezone(UTC)
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


def receive(m, monkeypatch, text, *, received, sent):
    item = {"event_id": f"{received:064x}", "speaker": "c" * 64, "text": text}
    monkeypatch.setattr(group_summary, "_now", lambda: utc(received))
    assert group_summary.ingest(m, {**SCOPE, **item})["status"] == "pending"
    return {**item, "time": int(DAY.timestamp()) + sent}


def reconcile(m, *items):
    page = {**SCOPE, "items": list(items), "done": True}
    assert history.ingest(m, page)["duplicate"] == len(items)


def test_late_live_verification_moves_quote_across_midnight_week_and_order(example, monkeypatch):
    m, model = example
    newer = receive(m, monkeypatch, "我喜欢青茶。", received=0, sent=0)
    older = receive(m, monkeypatch, "我喜欢红茶。", received=1, sent=-2)
    assert group_summary.work_once(m, model) and group_summary.work_once(m, model)
    query = "最近群里聊了什么"
    assert mcp(m, query)[0]["text"] == older["text"]
    assert not longterm.context(m, "昨天群里聊了什么")
    reconcile(m, older)
    (result,) = mcp(m, "昨天群里聊了什么")
    assert result["text"] == older["text"] and result["created_at"] == utc(-2)
    assert mcp(m, "上周群里聊了什么")[0] == result
    context = longterm.context(m, "昨天群里聊了什么")
    assert "2024-03-03" in context and "23:59" in context
    for recent in (query, "今天群里聊了什么", "这周群里聊了什么"):
        assert mcp(m, recent)[0]["text"] == newer["text"]
    source = topics.original(m, result["id"])["source"]
    assert source["created_at"] == utc(1) and source["original_at"] == utc(-2)


@pytest.mark.parametrize("stage", ["inflight", "finished", "upgrade"])
def test_topic_bounds_and_quotes_use_verified_times_without_changing_receipts(
    example, monkeypatch, stage
):
    m, model = example
    first = receive(m, monkeypatch, "青禾读书会周六六点开始。", received=1, sent=-1)
    last = receive(m, monkeypatch, "青禾读书会会场在南楼。", received=2, sent=-2)
    if stage == "inflight":
        complete = model.complete

        def hook(*args, **kwargs):
            # Verify one message during selection and the other during topic extraction.
            reconcile(m, last if "items" in kwargs["schema"]["properties"] else first)
            return complete(*args, **kwargs)

        monkeypatch.setattr(model, "complete", hook)
    assert group_summary.work_once(m, model) and group_summary.work_once(m, model)
    assert topic_store.work_once(m, model)
    if stage != "inflight":
        reconcile(m, last)
        (mixed,) = mcp(m, "今天群里聊了什么", layer="topics")
        assert (mixed["first_at"], mixed["last_at"]) == (utc(-2), utc(1))
        reconcile(m, first)
    if stage == "upgrade":
        # The previous schema already stored verified timestamps on source rows.
        with m._db(write=True) as db:
            db.execute("DELETE FROM group_history_review_migrations WHERE version=4")
            db.execute("UPDATE longterm_group SET created_at=?", (utc(1),))
            db.execute("UPDATE group_topic SET started_at=?,ended_at=?", (utc(1), utc(2)))
        m = Memory(m.path)
    assert not mcp(m, "今天群里聊了什么", limit=6)
    (topic,) = mcp(m, "上周群里聊了什么", layer="topics")
    assert (topic["first_at"], topic["last_at"]) == (utc(-2), utc(-1))
    quotes = longterm.overview(m, "昨天群里聊了什么")["social"]
    assert [row["created_at"] for row in quotes] == [utc(-1), utc(-2)]
    with m._db() as db:
        revision = longterm.revision(db)
        for table in ("group_topic_source", "group_summary_queue"):
            rows = db.execute(f"SELECT created_at FROM {table} ORDER BY id")
            assert [row[0] for row in rows] == [utc(1), utc(2)]
    reconcile(m, first, last)
    with Memory(m.path)._db() as db:
        assert longterm.revision(db) == revision
