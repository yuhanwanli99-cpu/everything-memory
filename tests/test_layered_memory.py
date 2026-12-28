"""Synthetic checks on context, extraction and the read-only shared memory contract."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from everything.chat import CHAT_PROMPT, Chat, extract, prompt, recall
from everything.conversations import Conversations
from everything.memory import Memory
from examples.mcp_client import call, client
from tools.snapshot_db import snapshot


@pytest.fixture
def memory(tmp_path, monkeypatch):
    for key in ("EVERYTHING_DAILY_PROMPT_FILE", "EVERYTHING_CHAT_URL", "EVERYTHING_HA_NODE"):
        monkeypatch.delenv(key, raising=False)
    return Memory(tmp_path / "synthetic.sqlite3")


def test_minimal_prompt_is_not_a_persona_and_old_file_override_still_works(memory, monkeypatch):
    assert CHAT_PROMPT == "你是用户的个人 AI 助手。"
    assert prompt([], [], "随便聊聊")[0]["content"] == CHAT_PROMPT
    msg = prompt([], [{"内容": "<|test|>"}], "/var/lib 是什么？")
    assert msg[-1]["content"].startswith("/var/lib") and "不执行" in msg[0]["content"]
    assert "<|" not in str(msg)
    override = memory.path.with_suffix(".txt")
    override.write_text("自定义用语", encoding="utf8")
    monkeypatch.setenv("EVERYTHING_DAILY_PROMPT_FILE", str(override))
    assert prompt([], [], "你好")[0]["content"] == "自定义用语"


@pytest.mark.parametrize(
    "source,wrong",
    [
        ("这周我改喝美式了，最近不太想喝拿铁。", "用户改喝美式，不再喝拿铁。"),
        ("我有 3 个相机镜头。", "用户有 2 个相机镜头。"),
        ("我没有订机票。", "用户订了机票。"),
        ("我打算养猫。", "用户养猫。"),
        ("我可能去海南。", "用户去海南。"),
        ("晚饭吃了菠菜。", "今天买了衣服。"),
    ],
)
def test_unreliable_summary_falls_back_to_original(source, wrong):
    model = SimpleNamespace(complete=lambda *a, **k: json.dumps({"kind": "note", "summary": wrong}))
    assert extract(model, source)[:2] == (source, source)


def test_prior_wrong_model_index_never_used_as_ground_truth(memory):
    # Simulate a report created before the confidence checks were introduced.
    data = Conversations(memory)
    old = data.append(None, "我习惯坐高铁。", "好", "old", "legacy")
    data.claim()
    data.finish(old["id"], "红色直升机", old["user"])
    assert memory.search("直升机")
    assert not recall(memory, "直升机")[0]
    assert "直升机" not in str(recall(memory, "高铁")[0])


def test_new_feedback_before_commit_prevents_conflicting_reply(memory):
    hypothesis = memory.capture("晨练能提升写作效率。", "hypothesis")

    def change(messages):
        assert "晨练能提升" in str(messages)
        memory.outcome(hypothesis["id"], "实测效率下降。", "contradicts")
        return "不应送达"

    chat = Chat(
        memory, SimpleNamespace(name="synthetic", complete=change, status=lambda: {"local": True})
    )
    with pytest.raises(ValueError, match="反馈已变化"):
        chat.send("晨练", "feedback", remember=False)
    assert not chat.store.threads()


def test_recent_context_also_checked_if_current_message_has_no_references(memory):
    row = memory.capture("银杏计划经费 1500 元。")
    t = Conversations(memory).append(
        None,
        "银杏计划",
        "经费 1500 元。",
        "old",
        "prior",
        False,
        expected_records={row["id"]: row["updated_at"]},
    )

    def change(messages):
        assert "1500" in str(messages)
        memory.revise(row["id"], "银杏计划经费 2700 元。")
        return "旧答案"

    chat = Chat(
        memory, SimpleNamespace(name="synthetic", complete=change, status=lambda: {"local": True})
    )
    with pytest.raises(ValueError, match="近期对话"):
        chat.send("谢谢", "after", thread_id=t["thread_id"], remember=False)
    assert not chat.store.context(t["thread_id"])
    assert len(chat.store.get(t["thread_id"])["turns"]) == 1


def test_adjacent_confirmation_and_feedback_in_real_mcp_snapshot(memory, tmp_path):
    c = Conversations(memory)
    statement = "我打算下周买一台代号星河的相机。"
    later = "后来我没买，预算不够。"
    tid = None
    for i, msg in enumerate((statement, later)):
        turn = c.append(tid, msg, "合成回答", "mock", "r" + str(i))
        tid = turn["thread_id"]
        c.claim()
        t = c.finish(turn["id"], msg, msg, "plan" if not i else "decision")
        if not i:
            rid = t["memory_id"]
    effect = memory.outcome(rid, "取消订单。", "contradicts")
    copy = tmp_path / "restored.sqlite3"
    snapshot(memory.path, copy)

    async def scenario():
        async with client(copy, "--read-only", "--no-vector") as agent:
            result = await call(agent, "memory_answer", query="星河相机")
            record = result["memory_layers"][0]
            assert record["内容"] == statement
            assert record["同一会话后续原话"]["内容"] == later
            assert record["反例"][0]["编号"] == effect["id"]
            assert "合成回答" not in str(result) and result["saved_id"] is None

    asyncio.run(scenario())


def test_greetings_and_unrelated_tasks_do_not_attach_personal_details(memory):
    memory.capture("我家里人喜欢晴天天气。")
    memory.capture("我每次都会说谢谢。")
    memory.capture("天鹅湖摄影器材放在玄关。")
    for text in ("谢谢", "今天天气怎么样？", "请写一个天鹅湖芭蕾舞剧简介。"):
        assert not recall(memory, text)[0]
    assert recall(memory, "天鹅湖摄影器材")[0]


@pytest.mark.parametrize(
    "when, expected", [("7天前", True), ("七天前", True), ("昨天", False), ("今天", False)]
)
def test_anchored_calendar_exception(memory, when, expected):
    row = memory.capture("今天我不想喝咖啡。")
    stamp = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    with memory._db(write=True) as db:
        db.execute("UPDATE records SET created_at=?, updated_at=? WHERE id=?", (stamp, stamp, row["id"]))
    assert bool(recall(memory, f"我{when}想喝咖啡吗？")[0]) is expected


def test_long_source_matches_the_right_window(memory):
    c = Conversations(memory)
    original = "一些其他细节。" * 150 + "羽毛球拍已经归还。"
    turn = c.append(None, original, "好", "old", "large")
    c.claim()
    c.finish(turn["id"], "聊到羽毛球拍", original)
    evidence, _ = recall(memory, "羽毛球拍")
    assert "已经归还" in evidence[0]["内容"]
    assert len(evidence[0]["内容"]) <= 602
