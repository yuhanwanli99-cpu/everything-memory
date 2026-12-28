"""Synthetic conversations through the real SQLite, summary queue and chat evidence path."""

import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import NAMESPACE_DNS, uuid5

import pytest

from everything import conversations
from everything.chat import Chat, recall
from everything.encoder import LocalEncoder
from everything.memory import Memory

QQ_A, QQ_B = "a" * 32, "b" * 32
CAMERA = "我打算买一台胶片相机。"
WRONG_SUMMARY = "用户从此只喝蓝莓汁。"
ADVICE = "我建议你一直用象牙白。"


class Daily:
    """Record the actual outgoing prompt locally, without any QQ or model transport."""

    name = "synthetic-chat"
    local = False
    during_reply = None

    def complete(self, messages, **options):
        self.messages = messages
        if self.during_reply:
            self.during_reply()
        return ADVICE


class Summarizer:
    name = "synthetic-local"
    local = True
    kind = "note"

    def status(self):
        return {"local": True, "ready": True}

    def complete(self, messages, **options):
        self.input = json.loads(messages[-1]["content"])["原文"]
        return json.dumps({"kind": self.kind, "summary": WRONG_SUMMARY}, ensure_ascii=False)


@pytest.fixture(scope="module", params=["fts", "bge"])
def encoder(request):
    return LocalEncoder() if request.param == "bge" else None


@pytest.fixture
def chat(tmp_path, monkeypatch, encoder):
    for name in ("EVERYTHING_HA_NODE", "EVERYTHING_DAILY_PROMPT_FILE", "EVERYTHING_PROMPT_FILE"):
        monkeypatch.delenv(name, raising=False)
    return Chat(Memory(tmp_path / "synthetic.sqlite3", encoder=encoder), Daily(), Summarizer())


def remember(chat, text, *, peer=None, thread=None, kind="note"):
    key = str(uuid5(NAMESPACE_DNS, f"{peer}-{chat.memory.count()}-{text}"))
    if peer:
        chat.send_qq(peer, text, key)
    else:
        chat.send(text, key, thread_id=thread)
    chat.summary_model.kind = kind
    assert chat.work_once()
    turn = chat.store.by_request(key)
    assert turn["summary_status"] == "done" and turn["memory_id"]
    assert chat.summary_model.input == turn["quote"] == text
    assert turn["summary"] == text and WRONG_SUMMARY not in turn["summary"]
    return turn


def sent_evidence(chat):
    system = chat.model.messages[0]["content"]
    assert WRONG_SUMMARY not in system and ADVICE not in system
    return json.loads(system.splitlines()[-1])


def received_at(monkeypatch, when):
    # Fake receipt time only. The worker still commits the summary at the real current time.
    stamp = when.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    monkeypatch.setattr(conversations, "_now", lambda: stamp)


def test_shared_qq_disagreement_keeps_speaker_without_exposing_ids(chat):
    a = remember(chat, "我平时喜欢喝酸梅汤。", peer=QQ_A)
    b = remember(chat, "我平时不喜欢喝酸梅汤。", peer=QQ_B)
    assert a["thread_id"] != b["thread_id"]
    for peer, own, other in ((QQ_A, a, b), (QQ_B, b, a), (None, a, b)):
        key = str(uuid5(NAMESPACE_DNS, f"query-{peer}"))
        if peer:
            turn = chat.send_qq(peer, "酸梅汤", key)
            assert turn["thread_id"] == own["thread_id"]
            assert other["user"] not in str(chat.model.messages[1:])
        else:
            turn = chat.send("酸梅汤", key, remember=False)
        entries = sent_evidence(chat)
        assert set(turn["refs"]) == {a["memory_id"], b["memory_id"]}
        by_text = {entry["内容"]: entry for entry in entries}
        mine, theirs = by_text[own["user"]], by_text[other["user"]]
        assert ("当前" if peer else "身份未确认") in mine["来源"]
        assert "身份未确认" in theirs["来源"]
        assert mine["会话来源"] != theirs["会话来源"]
        for secret in (QQ_A, QQ_B, a["thread_id"], b["thread_id"]):
            assert secret not in str(entries)
    assert recall(chat.memory, "蓝莓汁")[0] == []
    assert recall(chat.memory, "象牙白")[0] == []


def test_expired_exception_is_historical_and_does_not_replace_preference(chat, monkeypatch):
    local = timezone(timedelta(hours=8))
    # Use a local date just past midnight so using the UTC calendar would be incorrect.
    then = (datetime.now(local) - timedelta(days=3)).replace(hour=0, minute=15)
    with monkeypatch.context() as patch:
        received_at(patch, then - timedelta(days=8))
        usual = remember(chat, "我平时最爱喝酸梅汤。")
        received_at(patch, then)
        exception = remember(chat, "今晚暂时不喝酸梅汤。")
    entries, versions = recall(chat.memory, "酸梅汤")
    assert set(versions) == {usual["memory_id"]}
    assert entries[0]["内容"] == usual["user"]
    entries, versions = recall(chat.memory, "以前的酸梅汤")
    assert set(versions) == {usual["memory_id"], exception["memory_id"]}
    prior = next(item for item in entries if item["编号"] == exception["memory_id"])
    assert prior["内容"] == exception["user"]
    assert prior["原话时间范围"] == [then.date().isoformat()] * 2
    assert datetime.fromisoformat(prior["记录时间"]).date() == then.date()


def test_same_qq_thread_does_not_reintroduce_an_expired_exception_as_recent_context(chat, monkeypatch):
    with monkeypatch.context() as patch:
        received_at(patch, datetime.now(UTC) - timedelta(days=5))
        exception = remember(chat, "今晚暂时不喝酸梅汤。", peer=QQ_A)
    recent = remember(chat, "我想听一段故事。", peer=QQ_A)
    check = chat.send_qq(QQ_A, "酸梅汤", str(uuid5(NAMESPACE_DNS, "after-expiry")))
    assert check["thread_id"] == exception["thread_id"] == recent["thread_id"]
    assert exception["memory_id"] not in check["refs"]
    assert exception["user"] not in str(chat.model.messages)
    assert recent["user"] in str(chat.model.messages[1:-1])


def test_changed_mind_preserves_original_and_does_not_change_a_relatives_preference(chat):
    first = remember(chat, "我习惯喝乌龙茶。")
    relative = remember(chat, "我的妹妹喜欢喝乌龙茶。")
    latest = remember(chat, "我现在不喝乌龙茶了，改喝柠檬水。", kind="decision")
    entries, versions = recall(chat.memory, "乌龙茶")
    assert entries[0]["内容"] == latest["user"]
    assert {item["编号"]: item["内容"] for item in entries} == {
        turn["memory_id"]: turn["user"] for turn in (first, relative, latest)
    }
    family = next(item for item in entries if item["编号"] == relative["memory_id"])
    assert family["原话提及的人"] == "妹妹"
    assert all(item["版本"] == 1 for item in entries)
    assert set(versions) == {first["memory_id"], latest["memory_id"], relative["memory_id"]}


def test_new_affirmation_outranks_an_old_explicit_rejection(chat):
    old = remember(chat, "我现在不喜欢喝乌龙茶。")
    new = remember(chat, "我又喜欢喝乌龙茶了。")
    entries, versions = recall(chat.memory, "乌龙茶")
    assert entries[0]["内容"] == new["user"]
    assert set(versions) == {old["memory_id"], new["memory_id"]}


def test_old_color_finds_changed_color_only_for_same_qq_speaker_and_subject(chat):
    old = remember(chat, "我肩背包的配色是抹茶绿。", peer=QQ_A)
    new = remember(chat, "我现在把肩背包改成海蓝色。", peer=QQ_A)
    # Both distractors are newer than the user's own update.
    remember(chat, "我妹妹现在把肩背包改成宝蓝色。", peer=QQ_A)
    remember(chat, "我现在把肩背包改成橘红色。", peer=QQ_B)
    entries, versions = recall(chat.memory, "抹茶绿")
    assert [item["内容"] for item in entries] == [new["user"], old["user"]]
    assert entries[0]["会话来源"] == entries[1]["会话来源"]
    assert set(versions) == {old["memory_id"], new["memory_id"]}


def test_retrying_failed_summary_does_not_turn_older_statement_into_latest_change(chat, monkeypatch):
    with monkeypatch.context() as patch:
        received_at(patch, datetime.now(UTC) - timedelta(days=1))
        patch.setattr(chat.summary_model, "complete", lambda *args, **options: "not JSON")
        first = chat.send("我肩背包的配色是抹茶绿。", "retry-color")
        assert chat.work_once()
        assert chat.store.by_request("retry-color")["summary_status"] == "failed"
    new = remember(chat, "我现在把肩背包改成海蓝色。")
    chat.retry(first["id"])
    assert chat.work_once()
    old = chat.store.by_request("retry-color")
    assert old["summary_status"] == "done" and old["memory_id"] > new["memory_id"]
    entries, versions = recall(chat.memory, "抹茶绿")
    assert [item["内容"] for item in entries] == [new["user"], old["user"]]
    assert set(versions) == {old["memory_id"], new["memory_id"]}


def test_qq_continuation_and_web_followup_keep_the_same_two_sources(chat):
    plan = remember(chat, CAMERA, peer=QQ_A, kind="plan")
    decoy = remember(chat, "后来没买。", peer=QQ_B)
    reversal = remember(chat, "后来没买。", peer=QQ_A, kind="decision")
    wanted = {plan["memory_id"], reversal["memory_id"]}
    web = chat.send("胶片相机", "camera", remember=False)
    assert set(web["refs"]) == wanted
    (root,) = sent_evidence(chat)
    follow = root["同一会话后续原话"]
    assert root["内容"] == CAMERA and follow["内容"] == reversal["user"]
    assert follow["编号"] == reversal["memory_id"] != decoy["memory_id"]
    assert "身份未确认" in follow["来源"]
    assert follow["会话来源"] == root["会话来源"]
    more = chat.send("后来呢？", "follow", thread_id=web["thread_id"], remember=False)
    assert set(more["refs"]) == wanted
    assert all(t in str(sent_evidence(chat)) for t in (CAMERA, reversal["user"]))
    fresh = chat.send("后来呢？", "no-anchor", remember=False)
    assert not fresh["refs"] and reversal["user"] not in str(chat.model.messages)
    if chat.memory.encoder is not None:
        paraphrase = chat.send("我之前想买的照相机有了么？", "semantic", remember=False)
        assert set(paraphrase["refs"]) == wanted


@pytest.mark.parametrize(
    ("source", "next_text", "gap_hours"),
    [
        (CAMERA, "后来没买牛奶。", 1),
        (CAMERA, "后来没买？", 1),
        (CAMERA, "后来没买。", 25),
        ("我妹妹打算买一台胶片相机。", "我后来没买。", 1),
    ],
)
def test_adjacent_turn_is_not_automatically_the_result(chat, monkeypatch, source, next_text, gap_hours):
    with monkeypatch.context() as patch:
        received_at(patch, datetime.now(UTC) - timedelta(hours=gap_hours))
        plan = remember(chat, source, kind="plan")
    remember(chat, next_text, thread=plan["thread_id"])
    entries, versions = recall(chat.memory, "胶片相机")
    assert set(versions) == {plan["memory_id"]}
    assert entries[0]["内容"] == source and next_text not in str(entries)


def test_recent_plan_window_uses_receipt_not_delayed_summary_time(chat, monkeypatch):
    with monkeypatch.context() as patch:
        received_at(patch, datetime.now(UTC) - timedelta(days=90))
        old = remember(chat, CAMERA, kind="plan")
    current = remember(chat, "我想周六去看水母展。", kind="plan")
    for query in ("我最近有哪些计划？", "我最近做了什么？"):
        entries, versions = recall(chat.memory, query)
        assert set(versions) == {current["memory_id"]}
        assert entries[0]["内容"] == current["user"]
    assert old["memory_id"] in recall(chat.memory, "胶片相机")[1]


def test_correction_invalidates_past_feedback_and_recent_pairs_then_forget_survives_restart(chat):
    original = remember(chat, "我原本计划周末在香山徒步。", kind="plan")
    rid, thread = original["memory_id"], original["thread_id"]
    feedback = chat.memory.outcome(rid, "已打印旧地图。", "supports")
    first = chat.send("香山徒步", "before", thread_id=thread, remember=False)
    assert set(first["refs"]) == {rid, feedback["id"]}
    assert feedback["text"] in str(sent_evidence(chat))
    corrected = chat.memory.revise(rid, "香山徒步改到下个月。", "日期更正", expected_version=1)
    entries, versions = recall(chat.memory, "香山徒步")
    assert versions == {rid: corrected["updated_at"]}
    assert entries[0]["版本"] == 2 and entries[0]["内容"] == corrected["text"]
    assert "更正" in entries[0]["记忆层"]
    after = chat.send("香山徒步", "after", thread_id=thread, remember=False)
    assert after["refs"] == [rid] and corrected["text"] in str(sent_evidence(chat))
    for stale in (original["user"], feedback["text"], ADVICE):
        assert stale not in str(chat.model.messages)
    preview = chat.memory.forget(rid)
    chat.memory.forget(
        rid, confirm=True, expected_ids=preview["ids"], expected_versions=preview["versions"]
    )
    reopened = Chat(Memory(chat.memory.path, encoder=chat.memory.encoder), Daily(), Summarizer())
    final = reopened.send("香山徒步", "forgotten", thread_id=thread, remember=False)
    assert final["refs"] == []
    assert len(reopened.model.messages) == 2
    for stale in (original["user"], feedback["text"], corrected["text"]):
        assert stale not in str(reopened.model.messages)


def test_forgotten_followup_cannot_be_committed_during_generation(chat):
    plan = remember(chat, CAMERA, kind="plan")
    reversal = remember(chat, "后来没买。", thread=plan["thread_id"])
    rid = reversal["memory_id"]
    chat.model.during_reply = lambda: chat.memory.forget(
        rid, confirm=True, expected_ids=[rid], expected_versions=[chat.memory.get(rid)["version"]]
    )
    with pytest.raises(ValueError, match="依据的记忆已变化"):
        chat.send("胶片相机", "recheck", remember=False)
    assert reversal["user"] in str(sent_evidence(chat))
    assert chat.store.by_request("recheck") is None
    chat.model.during_reply = None
    retry = chat.send("胶片相机", "recheck", remember=False)
    assert retry["refs"] == [plan["memory_id"]]
    assert reversal["user"] not in str(sent_evidence(chat))
