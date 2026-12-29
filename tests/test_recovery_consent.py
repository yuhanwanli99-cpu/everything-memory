"""Historical recovery, consent withdrawals and graph erasure. Synthetic data only."""

import json
import shutil
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace
from uuid import NAMESPACE_DNS, uuid5

import pytest

from everything import care, group_policy, group_summary, history_sync, identity, people, secondary_auth
from everything.chat import Chat
from everything.conversations import Conversations
from everything.erasure import main as replay
from everything.memory import Memory
from everything.plugins import Plugins
from tools.snapshot_db import snapshot

SCOPE = {"account": "a" * 64, "group": "b" * 64}
EVENT = {**SCOPE, "speaker": "c" * 64, "event_id": "d" * 64, "text": "青灯读书会下周集合。"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    for key in ("EVERYTHING_HA_NODE", "EVERYTHING_RECOVERED", "EVERYTHING_DAILY_PROMPT_FILE"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "synthetic.json"
    config.write_text(json.dumps({"key": bytes(range(32)).hex(), "groups": 1, "owner_tail": "1234"}))
    monkeypatch.setattr(secondary_auth, "_CONFIG", config)
    return Memory(tmp_path / "synthetic.db")


def pair(m):
    bot = "a" * 32
    store = Conversations(m)
    rid = str(uuid5(NAMESPACE_DNS, "synthetic-first"))
    with store.qq_dispatch(bot, "测试", rid) as (peer, thread, _):
        turn = store.append(thread, "测试", "合成", "fake", rid, False, _qq_peer=peer)
    tid = turn["thread_id"]
    code = identity.begin(m, tid, 0)["code"]
    proof = str(uuid5(NAMESPACE_DNS, "synthetic-proof"))
    assert identity.consume(m, bot, code, proof, stamp=identity.time())
    revision = identity.status(m)["revision"]
    care.set_push(m, True, revision)
    identity.begin(m, tid, revision)
    model = SimpleNamespace(name="fake", local=False, complete=lambda *a, **kw: "模拟回答")
    envelope = {
        "mode": "candidate",
        "text": "合成",
        "account": "d" * 64,
        "peer": "e" * 64,
        "event_id": "f" * 64,
    }
    secondary_auth.dispatch(Chat(m, model), envelope)
    secondary_auth.change(
        m, {"action": "approve", "candidate": secondary_auth.status(m)["candidate"], "confirm": True}
    )
    group_summary.ingest(m, EVENT)
    group_policy.change(m, "e" * 64, {"action": "official", "enabled": True})


def assert_grants(m, active):
    assert bool(identity.status(m)["thread_id"]) is active
    assert bool(identity.status(m)["pending_thread_id"]) is active
    assert secondary_auth.status(m)["paired"] is active
    assert not secondary_auth.status(m)["pending"]
    assert care.snapshot(m)["qq_push"] is active
    assert history_sync.overview(m)["enabled"] is active
    with m._db() as con:
        assert group_policy.longhun_group_enabled(con, SCOPE["account"], SCOPE["group"]) is active
        assert group_policy.official_enabled(con, "e" * 64) is active


def test_withdrawals_precede_snapshot_reads_and_new_messages(db, tmp_path):
    pair(db)
    old = tmp_path / "image.db"
    snapshot(db.path, old)
    identity.revoke(db, identity.status(db)["revision"])
    secondary_auth.change(db, {"action": "revoke", "confirm": True})
    group_policy.change(db, None, dict(action="forget_scope", confirm=True, **SCOPE))
    group_policy.change(db, "e" * 64, {"action": "official", "enabled": False})
    history_sync.change(db, {"action": "pause", "run_id": 1, "confirm": True})
    before = db.journal.read_bytes()
    for _ in range(2):
        restored = Memory(old)
        assert_grants(restored, False)
        with pytest.raises(ValueError, match="暂停"):
            group_summary.ingest(restored, dict(EVENT, event_id="0" * 64))
        assert not group_policy.overview(restored, None)["groups"][0]["received"]
    assert db.journal.read_bytes() == before
    assert SCOPE["account"].encode() not in before and SCOPE["group"].encode() not in before


def test_only_historical_restore_resets_unverified_permissions(db, tmp_path, monkeypatch):
    pair(db)
    assert_grants(Memory(db.path), True)
    folder = tmp_path / "standby"
    folder.mkdir()
    promoted = folder / "personal.sqlite3"
    meta = snapshot(db.path, promoted)
    (folder / ".ha-erasure-seed").write_text(json.dumps({"sha": meta["sha256"]}))
    monkeypatch.setenv("EVERYTHING_HA_NODE", "standby")
    monkeypatch.setenv("EVERYTHING_RECOVERED", "1")
    assert_grants(Memory(promoted), True)
    assert_grants(Memory(promoted), True)
    image = tmp_path / "archive.db"
    snapshot(db.path, image)
    assert_grants(Memory(image, historical_restore=True), False)
    recovered = Memory(image)
    assert_grants(recovered, False)
    assert not care.snapshot(recovered)["enabled"]
    group_policy.change(recovered, None, dict(action="switch", enabled=True, **SCOPE))
    assert group_policy.overview(Memory(image), None)["groups"][0]["enabled"]
    assert_grants(Memory(db.path), True)


def test_group_pause_can_predate_first_known_group_and_repeat(db, tmp_path):
    old = tmp_path / "before.db"
    snapshot(db.path, old)
    group_summary.ingest(db, EVENT)
    for index in range(2):
        group_policy.change(db, None, dict(action="switch", enabled=False, **SCOPE))
        recovered = Memory(old)
        with pytest.raises(ValueError, match="暂停"):
            group_summary.ingest(recovered, EVENT)
        plan = history_sync.dispatch(
            SimpleNamespace(memory=recovered),
            {"mode": "plan", "account": SCOPE["account"], "groups": ["e" * 64, SCOPE["group"]]},
        )
        assert plan["blocked"] == [1]
        scopes = group_policy.overview(recovered, None)["groups"]
        assert len(scopes) == 1 and scopes[0]["group"] == SCOPE["group"]
        assert not scopes[0]["enabled"] and scopes[0]["received"] == index
        group_policy.change(recovered, None, dict(action="switch", enabled=True, **SCOPE))
        if not index:
            group_policy.change(db, None, dict(action="switch", enabled=True, **SCOPE))
            old = tmp_path / "second.db"
            snapshot(db.path, old)


def test_replay_first_care_opt_out_into_default_image(db, tmp_path):
    with db._db() as con:
        assert not con.execute("SELECT 1 FROM care_settings").fetchone()
    old = tmp_path / "default.db"
    snapshot(db.path, old)
    care.setting(db, False)
    for _ in range(2):
        assert not care.snapshot(Memory(old))["enabled"]


def test_resume_does_not_revoke_new_decisions(db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["erasure", str(db.path)])
    assert replay() == 0
    assert not care.snapshot(db)["enabled"]
    care.setting(db, True)
    pair(db)
    monkeypatch.setattr(sys, "argv", ["erasure", "--verify-current", str(db.path)])
    assert replay() == 0
    assert care.snapshot(db)["qq_push"]
    assert secondary_auth.status(db)["paired"]
    monkeypatch.setattr(sys, "argv", ["erasure", "--other", str(db.path)])
    assert replay() == 2


def test_opt_out_of_push_without_losing_pairing(db, tmp_path):
    pair(db)
    snap = tmp_path / "snapshot.db"
    snapshot(db.path, snap)
    care.set_push(db, False, identity.status(db)["revision"])
    restored = Memory(snap)
    assert not care.snapshot(restored)["qq_push"]
    assert identity.status(restored)["thread_id"]
    assert secondary_auth.status(restored)["paired"]


def graph(m):
    pid = people.save_person(m, "合成甲", ["合成昵称"])["id"]
    record = m.capture("合成甲是我的同事。")
    edge = people.save_relation(m, 0, "同事", pid, record["id"], expected_version=1)
    saved = Plugins(m).create({"name": "合成检索", "query": "合成甲"})
    return pid, record, edge, saved


@pytest.mark.parametrize("remove_person", [True, False])
def test_replay_profiles_and_retire_derived_answers(db, tmp_path, remove_person):
    pid, record, edge, saved = graph(db)
    turn = Conversations(db).append(
        None,
        "合成询问",
        "合成回答",
        "mock",
        "ref-edge",
        False,
        expected_records={record["id"]: record["updated_at"]},
    )
    old = tmp_path / "graph.db"
    snapshot(db.path, old)
    if remove_person:
        people.remove_person(db, pid)
    else:
        people.remove_relation(db, edge["id"])
    Plugins(db).delete(saved["id"], saved["version"])
    for _ in range(2):
        recovered = Memory(old)
        state = people.snapshot(recovered)
        assert len(state["people"]) == (1 if remove_person else 2)
        assert not state["relations"]
        assert recovered.get(record["id"])["text"] == record["text"]
        assert not Conversations(recovered).context(turn["thread_id"])
        assert all(p["id"] != saved["id"] for p in Plugins(recovered).list())
        with recovered._db() as con:
            assert con.execute("SELECT count(*) FROM people_alias").fetchone()[0] == int(
                not remove_person
            )
            assert not con.execute("PRAGMA foreign_key_check").fetchall()
    assert "合成".encode() not in db.journal.read_bytes()


def test_upgrade_same_preexisting_profile_on_both_images(db, tmp_path):
    pid, _, _, _ = graph(db)
    with closing(sqlite3.connect(db.path)) as con, con:
        for kind in ("person", "relation"):
            for action in ("track", "erase"):
                con.execute(f"DROP TRIGGER {action}_{kind}")
        con.execute("DELETE FROM erasure_keys WHERE kind IN ('person','relation')")
        con.execute("DROP TABLE erasure_profiles")
    older = tmp_path / "pre-existing.db"
    shutil.copyfile(db.path, older)
    updated = Memory(db.path)
    assert len(people.snapshot(updated)["people"]) == 2
    people.remove_person(updated, pid)
    state = people.snapshot(Memory(older))
    assert len(state["people"]) == 1 and not state["relations"]
