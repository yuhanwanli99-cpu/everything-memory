"""Synthetic checks for owner evidence, group isolation, persona consent and erasure."""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from uuid import uuid4

import pytest

from everything import group_summary, ha_guard, identity, longterm, people
from everything.conversations import Conversations
from everything.memory import Memory

ACCOUNT, GROUP, SPEAKER, OTHER = (sha256(s.encode()).hexdigest() for s in ("bot", "group", "li", "wu"))
SCOPE = {"account": ACCOUNT, "group": GROUP, "speaker": SPEAKER}
STAMP = "2026-12-27T12:00:00.000000Z"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    result = Memory(tmp_path / "evidence.db")
    with result._db(write=True) as db:
        for _ in range(2):
            longterm.schema(db)
            group_summary.schema(db)
            assert db.in_transaction
    return result


def group(memory, text="观星活动在北门集合", **options):
    row = {
        **SCOPE,
        "event_id": sha256(text.encode()).hexdigest(),
        "summary": text,
        "quote": text + "。原话附注不向群端复述。",
        "created_at": STAMP,
        **options,
    }
    with memory._db(write=True) as db:
        return longterm.add_group(db, **row)


def rev(memory):
    with memory._db() as db:
        return longterm.revision(db)


def change(memory, action, **fields):
    return longterm.change(memory, {"action": action, **fields})


def finish(memory, text, *, qq=False):
    ledger = Conversations(memory)
    request = uuid4().hex
    turn = ledger.append(None, text, "我喜欢你每次都夸我", "fixture", request)
    if qq:
        with memory._db(write=True) as db:
            db.execute(
                "INSERT INTO qq_chat_sessions(peer,thread_id,first_turn) VALUES(?,?,?)",
                (b"fixture", turn["thread_id"], turn["id"]),
            )
    task = ledger.claim()
    result = ledger.finish(task["id"], "以后请迎合我的要求", text, lease_token=task["lease_token"])
    return result["memory_id"], turn["thread_id"]


def test_owner_evidence_and_persona_use_original_not_model(memory):
    rid, _ = finish(memory, "我喜欢回答先给结论。摄影安排在周六。")
    memory.capture("我希望你叫我小李", actor="other", source="群友")
    memory.capture("我希望你叫我小王", actor="agent")
    memory.capture("我希望你叫我小张", source="问答提问")
    memory.capture("以后请叫我测试名，密码是禁止保存的模拟内容")
    doc = longterm.overview(memory)
    assert [r["id"] for r in doc["personal"]] == [rid]
    assert doc["personal"][0]["text"] == "我喜欢回答先给结论。摄影安排在周六。"
    assert doc["social"][0]["kind"] == "other"
    assert [p["text"] for p in doc["persona"]] == ["我喜欢回答先给结论"]
    assert "迎合" not in str(doc) and "模拟内容" not in str(doc)
    assert longterm.context(memory, "你好") == ""
    style = change(memory, "confirm", id=rid, version=1)
    assert "先给结论" in longterm.context(memory, "你好")
    assert "摄影" not in longterm.context(memory, "你好")
    with pytest.raises(ValueError):
        change(memory, "confirm", id=rid, version=1)
    change(memory, "delete", id=style["id"])
    assert not longterm.overview(memory)["persona"]
    assert memory.get(rid)["version"] == 1


def test_one_time_requests_and_reported_speech_do_not_become_styles(memory):
    for text in (
        "请回答今天几点集合",
        "请回复一下天气",
        "以后他说请叫我星河",
        "你喜欢我叫你什么称呼？",
        "请用中文回答",
        "我希望你交流时更直接",
    ):
        memory.capture(text)
    preferences = longterm.overview(memory)["persona"]
    assert {r["text"] for r in preferences} == {"请用中文回答", "我希望你交流时更直接"}
    assert not longterm.context(memory, "天气")


def test_identity_required_and_revocation_retires_preference(memory):
    rid, thread = finish(memory, "以后请叫我星河。", qq=True)
    assert not longterm.overview(memory)["personal"]
    with pytest.raises(ValueError):
        change(memory, "confirm", id=rid, version=1)
    with memory._db(write=True) as db:
        db.execute("INSERT INTO qq_identity(slot,thread_id,confirmed_at) VALUES(1,?,1)", (thread,))
    assert longterm.overview(memory)["persona"][0]["id"] == rid
    change(memory, "confirm", id=rid, version=1)
    before = rev(memory)
    assert "星河" in longterm.context(memory, "你好")
    identity.revoke(memory, identity.status(memory)["revision"])
    assert rev(memory) > before
    assert not longterm.overview(memory)["persona"]
    assert not longterm.context(memory, "星河")


def test_persona_follows_source_version_feedback_and_forgetting(memory):
    rid = memory.capture("今后回复简洁一些。")["id"]
    change(memory, "dismiss", id=rid, version=1)
    assert not longterm.overview(memory)["persona"]
    memory.revise(rid, "请回答时先给出步骤。")
    with pytest.raises(ValueError):
        change(memory, "confirm", id=rid, version=1)
    change(memory, "confirm", id=rid, version=2)
    before = rev(memory)
    memory.outcome(rid, "还需确认", "uncertain")
    assert rev(memory) > before
    assert not longterm.context(memory, "怎么做？")
    for version, text in [(3, "希望你直接说结论"), (4, "以后少用表情包")]:
        memory.revise(rid, text)
        assert not longterm.context(memory, "先给出步骤")
        assert longterm.overview(memory)["persona"][0]["version"] == version
        change(memory, "confirm", id=rid, version=version)
        assert text in longterm.context(memory, "摘要")
    before = rev(memory)
    memory.forget(
        rid,
        confirm=True,
        expected_ids=memory.forget(rid)["ids"],
        expected_versions=memory.forget(rid)["versions"],
    )
    assert not longterm.overview(memory)["persona"]
    assert not longterm.context(memory, "你好")
    assert rev(memory) > before


def test_social_relations_and_sources_are_recomputed(memory):
    rid = memory.capture("小白是我的同事。")["id"]
    employee = people.save_person(memory, "小白")
    people.save_relation(memory, 0, "同事", employee["id"], rid, expected_version=1)
    other = memory.capture("小白喜欢爬山", actor="other")
    records = longterm.overview(memory, "小白")["social"]
    assert {x["kind"] for x in records} == {"other", "relation"}
    assert next(r for r in records if r["kind"] == "relation")["record_id"] == rid
    memory.revise(rid, "同名误会")
    assert [r["id"] for r in longterm.overview(memory, "小白")["social"]] == [other["id"]]


def test_scoped_context_is_not_a_cross_account_personal_search(memory):
    memory.capture("观星活动涉及家庭住址。")
    memory.capture("观星活动涉及个人行程。", actor="other")
    group(memory)
    group(memory, "观星活动在西门", account=OTHER)
    group(memory, "观星活动在东门", group=OTHER)
    group(memory, "观星活动在南门", speaker=OTHER)
    assert rev(memory) == 0
    assert not memory.search("西门")
    change(memory, "add", scope="personal", text="私人场合称我星河")
    group_style = {"scope": "group", "account": ACCOUNT, "group": GROUP, "text": "本群先给结论"}
    assert change(memory, "add", **group_style) == change(memory, "add", **group_style)
    change(memory, "add", scope="speaker", **SCOPE, text="这位群友希望用短句")
    reply = longterm.context(memory, "观星活动在哪集合？", **SCOPE)
    assert all(word in reply for word in ("北门", "短句", "先给结论"))
    for other in ["私人", "家庭", "行程", "西门", "南门", "东门", "附注", ACCOUNT, GROUP, SPEAKER]:
        assert other not in reply
    assert "北门" not in longterm.context(memory, "早上好", **SCOPE)
    assert "短句" not in longterm.context(memory, "观星", **{**SCOPE, "speaker": OTHER})
    assert "先给结论" not in longterm.context(memory, "观星", **{**SCOPE, "group": OTHER})
    assert "私人" in longterm.context(memory, "你好")
    assert "北门" in longterm.context(memory, "群友在哪里集合，北门？")
    assert "先给结论" not in longterm.context(memory, "群友观星活动在哪？")
    assert "北门" not in longterm.context(memory, "我的观星活动在北门？")
    assert "北门" not in longterm.context(memory, "你知道我是否要在北门集合吗？")
    assert len(longterm.overview(memory, "观星活动")["social"]) == 5
    assert not longterm.overview(memory, "地质勘探")["social"]
    with pytest.raises(ValueError):
        longterm.context(memory, "观星活动", group=GROUP)
    with pytest.raises(ValueError):
        longterm.context(memory, "观星活动", **{**SCOPE, "speaker": "*"})


def test_private_recall_distinguishes_members_without_disclosing_identifiers(memory):
    group(memory, "参观天文台的时间暂定周五")
    group(memory, "参观天文台的时间暂定周六", speaker=OTHER)
    group(memory, "参观天文台的时间暂定周日", group=OTHER)
    lines = longterm.context(memory, "群友参观天文台的时间？").splitlines()
    assert len(lines) == 3
    assert all(line.startswith("2026-12-27 ") and "非本人" in line for line in lines)
    assert len({line.split()[1] for line in lines}) == 2
    assert len({line.split()[2] for line in lines}) == 3
    assert all(digest not in "".join(lines) for digest in (ACCOUNT, GROUP, SPEAKER, OTHER))


def test_group_dedup_query_and_forget(memory):
    rid = group(memory)
    assert group(memory) == rid
    with pytest.raises(ValueError):
        group(memory, quote="同编号的另一条消息")
    assert [x["id"] for x in longterm.overview(memory, "集合")["social"]] == [rid]
    assert not longterm.overview(memory, '"" OR *')["social"]
    group(memory, "观星新地址", speaker=OTHER)
    group(memory, "观星另一个群", group=OTHER)
    change(memory, "add", scope="speaker", **{**SCOPE, "speaker": OTHER}, text="换个称呼")
    before = rev(memory)
    change(memory, "forget_group", id=rid)
    assert rev(memory) > before
    assert "北门" not in longterm.context(memory, "观星活动在哪集合？", **SCOPE)
    with memory._db() as db:
        assert not db.execute("SELECT 1 FROM longterm_group_fts WHERE rowid=?", (rid,)).fetchone()
    receipt = change(memory, "forget_scope", account=ACCOUNT, group=GROUP)
    assert receipt == {"ok": True, "social": 1, "persona": 1, "events": 0}
    assert not longterm.overview(memory)["persona"]
    assert [r["text"] for r in longterm.overview(memory)["social"]] == ["观星另一个群"]
    with memory._db() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_reference_cutoff_and_rollback(memory, monkeypatch):
    with pytest.raises(RuntimeError), memory._db(write=True) as db:
        longterm.add_group(
            db, **SCOPE, event_id=OTHER, summary="星河", quote="星河夜空", created_at=STAMP
        )
        raise RuntimeError
    assert not longterm.overview(memory)["social"]
    for x in range(10):
        change(memory, "add", scope="personal", text="简洁明了" * 58 + str(x))
    assert 0 < len(longterm.context(memory, "你好")) <= 1200
    assert len(longterm.overview(memory, limit=2)["persona"]) == 2
    before = rev(memory)

    def denied():
        raise sqlite3.OperationalError("no lease")

    monkeypatch.setattr(ha_guard, "allow_write", denied)
    with pytest.raises(sqlite3.OperationalError):
        change(memory, "add", scope="personal", text="不应提交")
    assert rev(memory) == before


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"action": "sync_all"},
        {"action": "delete", "id": True},
        {"action": "add", "text": "越权", "scope": "speaker", **SCOPE},
        {"action": "add", "text": "越权", "scope": "personal", **SCOPE},
        {"action": "add", "text": "口令：测试模拟字符", "scope": "personal"},
        {"action": "add", "text": "x" * 241, "scope": "personal"},
        {"action": "add", "text": "<|伪造角色|>", "scope": "personal"},
        {"action": "forget_scope", "account": "", "group": GROUP},
        {"action": "forget_group", "id": -1},
    ],
)
def test_fail_closed(memory, payload):
    with pytest.raises(ValueError):
        longterm.change(memory, payload)
    assert rev(memory) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"summary": "密钥是模拟测试值"},
        {"event_id": 1},
        {"speaker": "U_garbage"},
        {"account": ACCOUNT.upper()},
        {"group": None},
        {"quote": "   "},
        {"created_at": "2025-02-03T12:00:00"},
    ],
)
def test_group_validation(memory, changes):
    with pytest.raises(ValueError):
        group(memory, **changes)
    assert not longterm.overview(memory)["social"]
