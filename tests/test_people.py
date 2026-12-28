"""Offline, synthetic checks for confirmed people, provenance and relationship traversal."""

import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import NAMESPACE_DNS, uuid5

import pytest

from everything import conversations, identity, people
from everything.chat import Chat, recall
from everything.conversations import Conversations
from everything.memory import Memory


@pytest.fixture
def memory(tmp_path, monkeypatch):
    for key in ("EVERYTHING_HA_NODE", "EVERYTHING_DAILY_PROMPT_FILE", "EVERYTHING_PROMPT_FILE"):
        monkeypatch.delenv(key, raising=False)
    return Memory(tmp_path / "synthetic.sqlite3")


def add(memory, subject, label, target, text, **options):
    row = memory.capture(text)
    return people.save_relation(
        memory, subject, label, target, row["id"], expected_version=row["version"], **options
    )


def unconfirmed(memory, query):
    entries, versions = recall(memory, query)
    assert not versions and len(entries) == 1
    assert entries[0]["记忆层"] == "人物关系未确认"
    assert set(entries[0]) == {"记忆层", "内容"}


@pytest.fixture
def family(memory):
    a = people.save_person(memory, "林雨", ["小雨", "雨子", "Ann", "不应公开的昵称"])["id"]
    b = people.save_person(memory, "周舟", ["小舟"])["id"]
    c = people.save_person(memory, "王颖", ["小雨", "小雨姐"])["id"]
    sister = add(memory, 0, "妹妹", a, "我妹妹叫林雨。还有私人备注不应外发。")
    coworker = add(memory, a, "同事", b, "林雨的同事是周舟。")
    boss = add(memory, b, "上司", c, "周舟的上司是王颖。")
    mentor = add(memory, 0, "导师", c, "王颖是我导师。")
    return sister, coworker, boss, mentor


def test_existing_database_upgrade_is_repeatable_and_respects_callers_transaction(tmp_path):
    with sqlite3.connect(tmp_path / "existing.sqlite3") as db:
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, version INTEGER)")
        db.execute("INSERT INTO records VALUES(5, 2)")
        people.schema(db)
        people.schema(db)
        assert people.revision(db) == 0
        assert db.execute("SELECT * FROM people_person").fetchall() == [(0, "我")]
        assert db.execute("SELECT * FROM records").fetchall() == [(5, 2)]
        db.rollback()
        assert not db.execute("SELECT * FROM records").fetchall()
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='people_person'").fetchone()
        people.schema(db)
        assert people.revision(db) == 0


def test_repeat_installation_stays_read_only_during_another_write(memory):
    with memory._db(write=True) as writer, sqlite3.connect(memory.path, timeout=0) as reader:
        writer.execute("INSERT INTO people_person(name) VALUES('测试用户')")
        reader.execute("PRAGMA query_only=ON")
        statements = []
        reader.set_trace_callback(statements.append)
        people.schema(reader)
        assert statements and all(sql.lstrip().startswith("SELECT") for sql in statements)
        assert reader.total_changes == 0
        assert not reader.in_transaction
    with memory._db(write=True) as db:
        db.execute("DROP TRIGGER people_revise")
        db.execute("DELETE FROM people_person WHERE id=0")
        people.schema(db)
        assert db.in_transaction
        assert db.execute("SELECT name FROM people_person WHERE id=0").fetchone()[0] == "我"
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='people_revise'").fetchone()


def test_three_directed_hops_are_backed_by_exact_record_versions(memory, family):
    sister, coworker, boss, mentor = family
    answer, versions = people.evidence(memory, "我的妹妹的同事的上司是谁？")
    assert [item["内容"] for item in answer] == [
        "我的妹妹是林雨。",
        "林雨的同事是周舟。",
        "周舟的上司是王颖。",
    ]
    assert versions == {r["record_id"]: memory.get(r["record_id"])["updated_at"] for r in family[:3]}
    assert [item["编号"] for item in answer] == list(versions)
    assert all(item["版本"] == 1 for item in answer)
    assert not any(text in str(answer) for text in ("私人备注", "不应公开", "导师", "别名"))
    assert people.resolve(memory, "我妹妹的同事是谁")["relations"] == [sister, coworker]
    assert people.resolve(memory, "小舟的上司是谁")["relations"] == [boss]
    assert people.resolve(memory, "我导师的同事是谁")["relations"] == []
    assert people.resolve(memory, "小舟和王颖是什么关系")["relations"] == [boss]
    assert people.resolve(memory, "我导师是谁")["relations"] == [mentor]
    assert people.resolve(memory, "小舟的同事是谁")["relations"] == []  # Never infer an inverse.
    for query in ("Ann 的同事是谁？", "Ann's 同事是谁？", "ＡＮＮ’s同事是谁？"):
        assert people.resolve(memory, query)["relations"] == [coworker]


def test_focus_uses_only_unique_aliases_and_roles_for_one_target(memory, family):
    focus = people.focus(memory, "雨子平时喝什么？")
    assert focus["name"] == "林雨"
    assert {"林雨", "Ann", "雨子", "妹妹", "我妹", "我的妹妹"} <= set(focus["labels"])
    assert {"王颖", "周舟", "小雨", "小雨姐", "导师", "我的导师"} <= set(focus["others"])
    assert set(focus["labels"]).isdisjoint(focus["others"])
    assert people.focus(memory, "我妹妹的同事喜欢什么？")["name"] == "周舟"
    for query in ("小雨爱喝什么", "林雨和王颖在做什么", "我妹妹林雨和王颖在做什么", "Joanne是谁？"):
        assert people.focus(memory, query) is None
    people.save_person(memory, "林雨", ["另一个称呼"])
    assert people.focus(memory, "雨子平时喝什么？") is None


def test_same_topic_queries_attributed_by_name_nickname_and_kinship(memory, family):
    target = memory.capture("林雨平时最喜欢喝茉莉花茶。")
    memory.capture("王颖平时最喜欢喝乌龙茶。")
    memory.capture("林雨和王颖平时都爱喝普洱茶。")
    for label in ("林雨", "雨子", "Ann", "我妹妹"):
        entries, versions = recall(memory, f"{label}平时最喜欢喝什么茶？")
        assert set(versions) == {family[0]["record_id"], target["id"]}
        assert target["text"] in str(entries)
        assert not any(word in str(entries) for word in ("乌龙茶", "普洱茶", "王颖", "不应公开"))


def test_withdrawn_role_blocks_plain_text_reconstruction_and_can_be_reconfirmed(memory):
    a = people.save_person(memory, "林雨")["id"]
    r = add(memory, 0, "轮滑教练", a, "我的轮滑教练是林雨，还有一句私人备注。")
    # Simulate opening a database created before role withdrawal markers were introduced.
    with memory._db(write=True) as db:
        db.execute("DROP TABLE people_known_role")
    reopened = Memory(memory.path)
    people.remove_person(reopened, a)
    unconfirmed(reopened, "我的轮滑教练是谁？")
    unconfirmed(reopened, "谁是我的轮滑教练？")
    assert "私人备注" in reopened.get(r["record_id"])["text"]
    with reopened._db() as db:
        markers = db.execute("SELECT * FROM people_known_role").fetchall()
        assert len(markers) == 1 and markers[0].keys() == ["digest"]
        assert isinstance(markers[0][0], bytes) and len(markers[0][0]) == 32
    assert people.evidence(reopened, "我姑姑是谁？") == ([], {})
    updated = add(
        reopened, 0, "轮滑教练", people.save_person(reopened, "晓风")["id"], "教练换成晓风了。"
    )
    entries, versions = recall(reopened, "我的轮滑教练是谁？")
    assert set(versions) == {updated["record_id"]}
    assert "晓风" in str(entries) and "林雨" not in str(entries)
    people.remove_relation(reopened, updated["id"])
    unconfirmed(reopened, "我的轮滑教练是谁？")


def test_name_collision_requires_qualification_and_leaks_no_candidates(memory, family):
    sister, _, _, mentor = family
    for query in ("小雨是谁？", "你知道小雨的同事吗？", "我同事小雨是谁？"):
        answer, versions = people.evidence(memory, query)
        assert not versions and len(answer) == 1
        assert set(answer[0]) == {"记忆层", "内容"} and "澄清" in answer[0]["记忆层"]
        assert not any(word in str(answer) for word in ("林雨", "王颖", "周舟", "妹妹", "导师"))
        assert people.resolve(memory, query) == {
            "ambiguous": True,
            "people": [],
            "relations": [],
            "record_ids": [],
        }
    assert people.resolve(memory, "我妹妹小雨是谁")["relations"] == [sister]
    assert people.resolve(memory, "我的导师小雨是谁")["relations"] == [mentor]
    assert people.resolve(memory, "小雨姐是谁")["relations"] == [mentor]
    assert people.resolve(memory, "ＡＮＮ是谁")["relations"] == [sister]
    assert people.evidence(memory, "Joanne是谁") == ([], {})
    assert people.evidence(memory, "天气预报明天有小雨吗") == ([], {})


def test_missing_direction_blocks_adjacent_fts_but_unrelated_topics_still_recall(memory, family):
    unconfirmed(memory, "小舟的同事是谁？")
    unconfirmed(memory, "我妹妹的同事的老板是谁？")
    tea = memory.capture("我妹妹喜欢喝玫瑰茶。")
    entries, versions = recall(memory, "妹妹喜欢喝玫瑰茶吗？")
    assert tea["id"] in versions and tea["text"] in str(entries)
    other = memory.capture("我姑姑喜欢喝柠檬茶。")
    assert people.evidence(memory, "我姑姑喜欢喝柠檬茶吗？") == ([], {})
    assert other["id"] in recall(memory, "我姑姑喜欢喝柠檬茶吗？")[1]


def test_ambiguity_suppresses_both_fts_and_prior_chat_then_revocation_prevents_stale_commit(
    memory, family
):
    calls = []

    def complete(messages):
        calls.append(messages)
        return "上一轮助手提及林雨。"

    model = SimpleNamespace(
        local=True, name="synthetic", status=lambda: {"local": True}, complete=complete
    )
    chat = Chat(memory, model)
    memory.capture("小雨的私人备忘叫山茶花。")
    first = chat.send("我妹妹的同事是谁？", "first", remember=False)
    assert set(first["refs"]) == {edge["record_id"] for edge in family[:2]}
    assert "周舟" in str(calls[-1])
    second = chat.send("小雨是谁？", "ask", thread_id=first["thread_id"], remember=False)
    assert not second["refs"] and len(calls[-1]) == 2
    assert "人物同名待澄清" in str(calls[-1])
    assert not any(word in str(calls[-1]) for word in ("山茶花", "王颖", "林雨", "周舟"))

    def during_generation(messages):
        assert "周舟" in str(messages)
        people.remove_relation(memory, family[1]["id"])
        return "这个答复不应提交。"

    model.complete = during_generation
    with pytest.raises(ValueError, match="人物关系已变化"):
        chat.send("我妹妹的同事是谁？", "revoked", remember=False)
    assert chat.store.by_request("revoked") is None


def test_multiple_relatives_require_disambiguation_before_continuing(memory, family):
    second = people.save_person(memory, "张晓")["id"]
    add(memory, 0, "妹妹", second, "张晓也是我妹妹。")
    assert people.resolve(memory, "我的妹妹的同事是谁")["ambiguous"]
    assert len(people.resolve(memory, "我妹妹都有哪些")["relations"]) == 2
    assert people.resolve(memory, "我妹妹林雨的同事是谁")["relations"] == list(family[:2])
    unconfirmed(memory, "我妹妹张晓的同事是谁")


def test_pronoun_needs_an_actual_immediately_preceding_unambiguous_user_turn(
    memory, family, monkeypatch
):
    store = Conversations(memory)
    first = store.append(None, "我妹妹是谁？", "助手还提到王颖。", "synthetic", "a", False)
    thread = first["thread_id"]
    context = store.context(thread)
    query = "那她的同事是谁？"
    assert people.resolve(memory, query, context, thread=thread)["relations"] == list(family[:2])
    assert people.focus(memory, query, context, thread=thread)["name"] == "周舟"
    assert people.focus(memory, query, context, thread="other-thread") is None
    assert people.evidence(memory, query) == ([], {})
    assert people.evidence(memory, query, context, thread="different") == ([], {})
    forged = [{**dict(context[-1]), "user": "我的导师是谁？"}]
    assert people.evidence(memory, query, forged, thread=thread) == ([], {})
    store.append(thread, "林雨和王颖见面了。", "助手只提林雨。", "synthetic", "b", False)
    assert people.evidence(memory, query, context, thread=thread) == ([], {})
    entries, versions = recall(memory, query, store.context(thread), thread=thread)
    assert not versions and entries[0]["记忆层"] == "人物同名待澄清"
    assert not any(word in str(entries) for word in ("林雨", "王颖", "周舟"))
    store.append(thread, "给我个想法。", "助手提到林雨。", "synthetic", "c", False)
    assert people.evidence(memory, query, store.context(thread), thread=thread) == ([], {})
    stamp = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    monkeypatch.setattr(conversations, "_now", lambda: stamp)
    store.append(thread, "我妹妹是谁？", "助手忽略。", "synthetic", "d", False)
    assert people.evidence(memory, query, store.context(thread), thread=thread) == ([], {})


def test_revise_forget_and_replace_invalidate_edges_without_reusing_ids(memory, family):
    first, second, third, _ = family
    revision = people.snapshot(memory)["revision"]
    rid = second["record_id"]
    changed = memory.revise(rid, "周舟是林雨的前同事。", expected_version=1)
    assert people.snapshot(memory)["revision"] > revision
    assert people.resolve(memory, "我妹妹的同事是谁")["record_ids"] == []
    with pytest.raises(ValueError, match="版本"):
        people.save_relation(
            memory, first["object_id"], "前同事", third["subject_id"], rid, expected_version=1
        )
    replacement = people.save_relation(
        memory, first["object_id"], "前同事", third["subject_id"], rid, expected_version=2
    )
    answer, versions = people.evidence(memory, "我妹妹的前同事是谁")
    assert answer[-1]["版本"] == 2 and versions[rid] == changed["updated_at"]
    assert replacement["id"] != second["id"]
    before = people.snapshot(memory)["revision"]
    memory.forget(rid, confirm=True, expected_ids=[rid], expected_versions=[memory.get(rid)["version"]])
    assert people.snapshot(memory)["revision"] > before
    assert rid not in people.resolve(memory, "我妹妹的前同事是谁")["record_ids"]
    assert all(r["record_id"] != rid for r in people.snapshot(memory)["relations"])
    with pytest.raises(KeyError):
        people.remove_relation(memory, replacement["id"])


def test_temporal_bounds_replace_rollback_and_local_withdrawal(memory):
    today = datetime.now(timezone(timedelta(hours=8))).date()
    x = people.save_person(memory, "晓妍", ["Anne", "anne", "晓妍"])
    assert x["aliases"] == ["Anne"]
    row = memory.capture("晓妍是我的同事。")
    kwargs = {"expected_version": 1, "record_id": row["id"]}
    old = people.save_relation(
        memory, 0, "同事", x["id"], valid_to=str(today - timedelta(days=1)), **kwargs
    )
    future = people.save_relation(
        memory, 0, "同学", x["id"], valid_from=str(today + timedelta(days=1)), **kwargs
    )
    assert not old["active"] and not future["active"]
    unconfirmed(memory, "晓妍是谁")
    current = people.save_relation(
        memory,
        0,
        "同事",
        x["id"],
        replace_id=old["id"],
        valid_from=str(today),
        valid_to=str(today),
        **kwargs,
    )
    assert current["id"] != old["id"] and current["active"]
    answer, versions = people.evidence(memory, "Anne是谁")
    assert answer[0]["有效期"] == [str(today), str(today)]
    thread = Conversations(memory).append(
        None, "Anne是谁", "旧称呼晓妍", "test", "q", False, expected_records=versions
    )
    with pytest.raises(ValueError):
        people.save_relation(
            memory, 0, "同事", x["id"], replace_id=current["id"], valid_from="2030-02-30", **kwargs
        )
    assert people.resolve(memory, "Anne是谁")["relations"] == [current]
    new = people.save_person(memory, "晓言", ["燕子"], person_id=x["id"])
    assert new["id"] == x["id"]
    assert not Conversations(memory).context(thread["thread_id"])
    assert people.evidence(memory, "Anne是谁") == ([], {})
    assert people.resolve(memory, "燕子是谁")["relations"] == [current]
    people.remove_relation(memory, current["id"])
    unconfirmed(memory, "燕子是谁")
    people.remove_person(memory, new["id"])
    assert not people.snapshot(memory)["relations"]
    assert memory.get(row["id"])["text"] == row["text"]
    assert people.save_person(memory, "晓言")["id"] > x["id"]


def _message(store, text, key, *, bot=None, model="synthetic"):
    request_id = str(uuid5(NAMESPACE_DNS, key))
    if bot:
        with store.qq_dispatch(bot, text, request_id) as (peer, thread, _):
            turn = store.append(thread, text, "助手回复", model, request_id, True, _qq_peer=peer)
    else:
        turn = store.append(None, text, "助手回复", model, request_id)
    claim = store.claim()
    return store.finish(turn["id"], "我妹妹叫伪造名。", text, lease_token=claim["lease_token"])


def test_suggestions_are_read_only_and_follow_verified_qq_identity(memory):
    store = Conversations(memory)
    manual = memory.capture("林雨是我的妹妹。")
    web = _message(store, "我妈妈叫晓岚。", "web")
    _message(store, "我同事叫旧收件。", "inbox", model="本地收件")
    bot = "a" * 32
    trusted = _message(store, "我的导师叫方元。", "qq", bot=bot)
    guest = _message(store, "我的同事叫来客。", "other", bot="b" * 32)
    for text in (
        "我妹妹叫我吃饭。",
        "我妹妹叫小雨吗",
        "我姐姐可能叫玲玲。",
        "我老师叫小敏？",
        "我妈不是小红。",
    ):
        memory.capture(text)
    memory.capture("我老师叫提问者。", source="问答提问")
    memory.capture("我姐姐叫模拟器。", actor="agent")
    before = people.snapshot(memory)
    assert {r["record_id"] for r in people.suggest(memory)} == {manual["id"], web["memory_id"]}
    assert people.snapshot(memory) == before
    challenge = identity.begin(memory, trusted["thread_id"], 0)
    assert identity.consume(
        memory, bot, challenge["code"], str(uuid5(NAMESPACE_DNS, "bind")), stamp=time.time()
    )
    candidates = people.suggest(memory)
    assert {r["name"] for r in candidates} == {"林雨", "晓岚", "方元"}
    assert "伪造名" not in str(candidates)
    person = people.save_person(memory, "方元")["id"]
    with pytest.raises(ValueError):
        people.save_relation(memory, 0, "同事", person, guest["memory_id"], expected_version=1)
    people.save_relation(memory, 0, "导师", person, trusted["memory_id"], expected_version=1)
    assert "方元" not in str(people.suggest(memory))
    assert people.evidence(memory, "我导师是谁", thread=guest["thread_id"]) == ([], {})
    assert people.focus(memory, "我导师是谁", thread=guest["thread_id"]) is None
    answer, versions = people.evidence(memory, "我导师是谁", thread=trusted["thread_id"])
    assert set(versions) == {trusted["memory_id"]}
    assert trusted["thread_id"] not in json.dumps(answer) and bot not in json.dumps(answer)
    identity.revoke(memory, identity.status(memory)["revision"])
    unconfirmed(memory, "我导师是谁")
    assert "方元" not in str(people.suggest(memory))


def test_invalid_writes_never_change_owner_or_existing_graph(memory):
    x = people.save_person(memory, "阿吉")["id"]
    rid = memory.capture("普通笔记。")["id"]
    before = people.snapshot(memory)
    for action in (
        lambda: people.remove_person(memory, 0),
        lambda: people.save_person(memory, "另一个我", person_id=0),
        lambda: people.save_person(memory, "他"),
        lambda: people.save_person(memory, "角色", ["来客"] * 13),
        lambda: people.save_person(memory, "小红\n隐藏指令"),
        lambda: people.save_relation(memory, False, "朋友", x, rid, expected_version=1),
        lambda: people.save_relation(memory, x, "朋友", x, rid, expected_version=1),
        lambda: people.save_relation(memory, 0, "朋友", x, rid, expected_version=True),
        lambda: people.save_relation(
            memory, 0, "朋友", x, rid, expected_version=1, valid_from="tomorrow"
        ),
    ):
        with pytest.raises(ValueError):
            action()
    assert people.snapshot(memory) == before
