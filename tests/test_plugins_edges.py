"""Offline regression cases for saved view privacy, plain chat and delayed QQ delivery."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest

from everything import ha_guard
from everything.chat import Chat
from everything.generator import Model
from everything.memory import PLUGIN_EXPIRED, PLUGIN_MODEL, Memory
from everything.plugins import Plugins
from everything.qq_config import Bot
from everything.qq_live import Incoming, QQService
from everything.qq_reply import QQReplyClient
from everything.text_guard import sensitive

BOT = Bot("123456789", "synthetic-plugin-credential", mode="open")


def event(n, message="/计划", user="one"):
    peer = uuid5(NAMESPACE_URL, user)
    return peer.hex, message, str(uuid5(peer, str(n)))


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    calls = []

    def complete(messages, *, session_id):
        calls.append(messages)
        return "模拟回复" + (" · 合成蓝湖计划" if "合成蓝湖计划" in messages[0]["content"] else "")

    model = SimpleNamespace(
        name="mock-main",
        local=False,
        status=lambda: {"ready": True},
        complete=complete,
        calls=calls,
    )
    return Chat(Memory(tmp_path / "isolated.sqlite3"), model, Model("", ""))


@pytest.mark.parametrize(
    "prefix", ["/", "／", "\u200d/", "\u200e/", "\u202e/", "\u2060／", "⁄", "∕", "\ufeff/"]
)
def test_unicode_prefixes_are_plain_chat_and_can_be_summarized(chat, prefix):
    text = prefix + "计划 周末准备去公园 🌸"
    web = chat.send(text, "web", remember=False)
    qq = chat.send_qq(*event(1, text))
    assert web["summary_status"] == "disabled" and qq["summary_status"] == "pending"
    assert web["model"] == qq["model"] == chat.model.name
    assert [prompt[-1]["content"] for prompt in chat.model.calls] == [text, text]
    summaries = []

    def summarize(prompt, **options):
        summaries.append(json.loads(prompt[-1]["content"])["原文"])
        return json.dumps({"kind": "plan", "summary": "周末准备去公园"})

    chat.summary_model = SimpleNamespace(complete=summarize)
    assert chat.work_once() and not chat.work_once()
    assert summaries == [text] and chat.memory.count() == 1
    saved = chat.store.by_request(qq["request_id"])
    assert saved["quote"] == text and saved["summary_status"] == "done"


@pytest.mark.parametrize(
    "value",
    [
        "密\u200e码是错误示例",
        "API\u200d_KEY=synthetic",
        "ａｐｉ＿ｋｅｙ＝example1234",
        "ＳＫ－ｅｘａｍｐｌｅ１２３４５６７８",
        "令\u202d牌为示例文本",
        "https://账户:示例口令@host.invalid",
        "ssh://demo:password-with:colons@example.invalid",
    ],
)
def test_unicode_guard_blocks_sensitive_inputs_and_results(chat, value):
    assert sensitive(value)
    with pytest.raises(ValueError):
        chat.send("/检索 " + value, "web")
    with pytest.raises(ValueError):
        chat.send_qq(*event(1, "/检索 " + value))
    with pytest.raises(ValueError):
        Plugins(chat.memory).create({"name": "自建", "query": value})
    with pytest.raises(ValueError):
        Plugins(chat.memory).preview("search", value)
    chat.memory.capture("私密计划 " + value, kind="plan")
    assert not Plugins(chat.memory).preview("plans")["refs"]
    assert not chat.store.threads() and not chat.model.calls


def test_screening_is_applied_before_result_limits(chat):
    m = chat.memory
    safe = m.capture("小花园", kind="plan")
    for n in range(30):
        m.capture(f"小花园 token=synthetic-{n}", kind="plan")
    for key, argument in (("plans", ""), ("search", "小花园"), ("recent", "")):
        view = Plugins(m).preview(key, argument)
        assert [r["id"] for r in view["refs"]] == [safe["id"]] and "synthetic" not in str(view)
    assert not chat.store.threads() and not chat.model.calls


def test_long_text_snippets_show_matching_terms_and_preserve_unicode(chat):
    content = "甲" * (312 * 318 + 271) + "冬季摄影营 🎥" + "乙" * 40
    original = chat.memory.capture(content)
    assert 99000 < len(content) < 100000
    for query in ("我曾参加冬季摄影营吗", "摄影营 什么时候", "冬季摄影营"):
        view = Plugins(chat.memory).preview("search", query)
        assert [r["id"] for r in view["refs"]] == [original["id"]]
        assert "摄影营 🎥" in view["answer"] and len(view["answer"]) < 256
    assert not chat.store.threads() and not chat.model.calls
    assert not sensitive("A" * 100000)
    assert sensitive("A" * 99960 + " https://a:b@sample.invalid")


def test_counterexamples_follow_current_versions_and_expire_historical_copies(chat):
    memory = chat.memory
    queries = Plugins(memory)
    root = memory.capture("午后长跑能提升效率", kind="hypothesis")
    good = memory.outcome(root["id"], "昨天更快完成", "supports")
    bad = memory.outcome(root["id"], "今天反而更慢", "contradicts")
    expected = {r["id"]: r["updated_at"] for r in (root, good, bad)}
    for view in (queries.preview("search", "午后长跑"), queries.preview("pending")):
        assert [r["id"] for r in view["refs"]] == [root["id"]]
        assert f"反例 #{bad['id']}" in view["answer"] and "今天反而更慢" in view["answer"]
        assert f"支持 #{good['id']}" in view["answer"]
    assert not chat.store.threads() and not chat.model.calls

    # Reconstruct only the old storage shape. The live chat entry points no
    # longer have any way to create plugin turns.
    legacy = chat.store.append(
        None,
        "/检索 午后长跑",
        "今天反而更慢",
        PLUGIN_MODEL,
        "old-web",
        remember=False,
        expected_records=expected,
    )
    historical_event = event(1, "/待核实", "east")
    with chat.store.qq_dispatch(*historical_event) as (peer, tid, previous):
        assert not previous
        legacy_qq = chat.store.append(
            tid,
            historical_event[1],
            "今天反而更慢",
            PLUGIN_MODEL,
            historical_event[2],
            remember=False,
            expected_records=expected,
            _qq_peer=peer,
        )
    assert legacy["thread_id"] != legacy_qq["thread_id"]
    assert chat.store.current_qq_reply(legacy_qq)
    memory.revise(bad["id"], "今天速度相同")
    for turn in (legacy, legacy_qq):
        history = chat.store.get(turn["thread_id"])["turns"][0]
        assert history["assistant"] == PLUGIN_EXPIRED and not history["refs"]
    assert not chat.store.current_qq_reply(legacy_qq)
    assert chat.send_qq(*historical_event)["replayed"]
    assert not chat.model.calls
    updated = queries.preview("pending")
    assert "今天速度相同" in updated["answer"] and "今天反而更慢" not in str(updated)
    memory.revise(root["id"], "午后长跑与效率暂无关联")
    assert "今天速度相同" not in queries.preview("search", "午后长跑")["answer"]


def test_counterpoint_does_not_surface_private_feedback(chat):
    record = chat.memory.capture("纳凉计划", kind="hypothesis")
    chat.memory.outcome(record["id"], "密码为示例不公开", "contradicts")
    view = Plugins(chat.memory).preview("search", "纳凉计划")
    assert [r["id"] for r in view["refs"]] == [record["id"]] and "示例" not in str(view)
    assert not chat.store.threads()


def test_maximum_preview_returns_ten_sources_even_with_long_astral_emoji(chat):
    queries = Plugins(chat.memory)
    queries.update("pending", 1, {"limit": 10})
    for i in range(12):
        record = chat.memory.capture(f"{i} " + "🌸" * 250, kind="hypothesis")
        chat.memory.outcome(record["id"], "🌱" * 100, "supports")
        chat.memory.outcome(record["id"], "🍁" * 100, "contradicts")
    result = queries.preview("pending")
    assert len(result["refs"]) == 10 and result["answer"].count("反例") == 10
    assert "🍁" in result["answer"] and all(len(r["text"]) <= 240 for r in result["refs"])
    assert not chat.store.threads() and not chat.model.calls


def test_concurrent_duplicate_messages_and_distinct_qq_users(chat):
    chat.memory.capture("灯塔拍摄", kind="plan")
    with ThreadPoolExecutor(max_workers=8) as workers:
        repeated = list(workers.map(lambda n: chat.send_qq(*event(7)), range(12)))
        different = list(workers.map(lambda n: chat.send_qq(*event(8, user=f"peer{n}")), range(12)))
    assert len({t["id"] for t in repeated}) == 1 and sum(t["replayed"] for t in repeated) == 11
    assert len({t["thread_id"] for t in different}) == 12
    assert all(not t["replayed"] for t in different)
    assert len(chat.model.calls) == 13 and all(p[-1]["content"] == "/计划" for p in chat.model.calls)
    with pytest.raises(ValueError):
        chat.send_qq(event(7, user="intruder")[0], "/计划", event(7)[2])
    assert len(chat.store.threads()) == 13 and chat.store.claim()["user"] == "/计划"


def test_busy_model_does_not_block_web_only_previews(chat):
    busy, release = Event(), Event()
    record = chat.memory.capture("田园计划", kind="plan")
    queries = Plugins(chat.memory)

    def wait(*args, **kwargs):
        busy.set()
        assert release.wait(10)
        return "模拟回答"

    chat.model.complete = wait
    with ThreadPoolExecutor(max_workers=3) as pool:
        ordinary = pool.submit(chat.send, "请稍后作答", "normal", remember=False)
        try:
            assert busy.wait(5)
            local = pool.submit(queries.preview, "plans")
            search = pool.submit(queries.preview, "search", "田园计划")
            for view in (local, search):
                assert view.result(timeout=4)["refs"][0]["id"] == record["id"]
        finally:
            release.set()
        assert ordinary.result()["assistant"] == "模拟回答"
    assert len(chat.store.threads()) == 1 and not chat.work_once()


def test_preview_uses_one_snapshot_without_persisting_obsolete_counterpoints(chat, monkeypatch):
    from everything import plugins

    root = chat.memory.capture("摄影活动报销", kind="hypothesis")
    ref = chat.memory.outcome(root["id"], "实测没能省下费用", "contradicts")
    editor = Memory(chat.memory.path)
    original = plugins._counterpoint

    def edit(db, row):
        if row["id"] == root["id"]:
            editor.revise(ref["id"], "已核对，结果不同")
        return original(db, row)

    queries = Plugins(chat.memory)
    monkeypatch.setattr(plugins, "_counterpoint", edit)
    first = queries.preview("search", "摄影活动报销")
    assert "实测没能省下费用" in first["answer"] and "已核对" not in first["answer"]
    second = queries.preview("search", "摄影活动报销")
    assert "已核对" in second["answer"] and "实测没能省下费用" not in second["answer"]
    assert not chat.store.threads() and not chat.model.calls


@pytest.mark.parametrize(
    "change",
    [
        "control",
        "unrelated",
        "forget",
        "correct",
        "new_feedback",
        "delete_thread",
        "auth",
        "pause_bot",
        "owner_changed",
        "auth_retry",
        "send_retry",
    ],
)
def test_qq_rechecks_evidence_and_channel_before_each_delayed_delivery(chat, monkeypatch, change):
    from everything import identity

    slot = chat.send_qq(*event(99, "我是访客"), True)
    code = identity.begin(chat.memory, slot["thread_id"], 0)["code"]
    assert identity.consume(chat.memory, *event(98, code), stamp=time.time())
    chat.model.calls.clear()
    plan = chat.memory.capture("合成蓝湖计划", kind="plan")
    requests = []
    auth = []
    settings = SimpleNamespace(load=lambda: BOT)
    service = QQService(settings=settings)
    service.bot, service.chat = BOT, chat
    incoming = Incoming("mid", time.time() - 1, event(1, "合成蓝湖计划"), "synthetic-user")

    def ack():
        if change == "forget":
            chat.memory.forget(plan["id"], confirm=True)
        elif change == "correct":
            chat.memory.revise(plan["id"], "改用另一方案")
        elif change == "new_feedback":
            chat.memory.outcome(plan["id"], "计划取消", "contradicts")
        elif change == "unrelated":
            Plugins(chat.memory).update("recent", 1, {"days": 30})
        elif change == "delete_thread":
            chat.store.forget(service.thread_id, confirm=True)
        return True

    def transport(request):
        if request.url.path == "/app/getAppAccessToken":
            auth.append(True)
            if change == "pause_bot":
                settings.load = lambda: replace(BOT, enabled=False)
            if change == "owner_changed":
                settings.load = lambda: replace(BOT, mode="chat", owner="another-user")
            if change == "auth" or (change == "auth_retry" and len(auth) == 2):
                chat.memory.forget(plan["id"], confirm=True)
            return httpx.Response(200, json={"access_token": "mocked-bot-token", "expires_in": 3600})
        assert request.url.path == "/v2/users/synthetic-user/messages"
        requests.append(json.loads(request.content))
        if change == "auth_retry":
            return httpx.Response(200, json={"code": 40011027})
        if change == "send_retry":
            return httpx.Response(200, json={"code": 50000001})
        return httpx.Response(200, json={"id": "delivered"})

    async def during_retry(_seconds):
        assert change == "send_retry"
        chat.memory.forget(plan["id"], confirm=True)

    monkeypatch.setattr(ha_guard, "primary", lambda: True)
    monkeypatch.setattr(ha_guard, "permitted", lambda margin: True)
    monkeypatch.setattr(ha_guard, "confirmed", ack)
    if change == "send_retry":
        monkeypatch.setattr("everything.qq_live.asyncio.sleep", during_retry)
    with QQReplyClient(BOT.app_id, BOT.secret, None, transport=httpx.MockTransport(transport)) as client:
        service.client = client
        asyncio.run(service.handle(incoming))
    assert len(chat.model.calls) == 1 and "合成蓝湖计划" in chat.model.calls[0][0]["content"]
    assert len(requests) == int(change in {"control", "unrelated", "auth_retry", "send_retry"})
    if change in {"control", "unrelated"}:
        assert "合成蓝湖计划" in requests[0]["content"] and service.replied
    else:
        assert not service.replied and "已取消" in service.detail


def test_corrupt_vector_does_not_silently_realign_neighboring_embeddings(chat):
    import numpy as np

    class Synthetic:
        name = "test-encoder"

        def encode(self, texts, query=False):
            return np.ones((len(texts), 3), dtype=np.float32)

    m = Memory(chat.memory.path, encoder=Synthetic())
    m.capture("向量一")
    m.capture("向量二")
    with m._db(write=True) as db:
        db.execute("UPDATE chunks SET embedding=zeroblob(8) WHERE id=1")
        db.execute("UPDATE chunks SET embedding=zeroblob(16) WHERE id=2")
    with pytest.raises(sqlite3.DatabaseError):
        Plugins(m).preview("search", "向量")
