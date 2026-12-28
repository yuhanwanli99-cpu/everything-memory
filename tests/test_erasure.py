"""P04: verified deletion replay before restored data can be queried."""

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from everything import group_summary, longterm, topic_store
from everything.conversations import Conversations
from everything.memory import PLUGIN_EXPIRED, PLUGIN_MODEL, Memory
from everything.runtime import open_memory
from tools.snapshot_db import snapshot


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_RECOVERED", raising=False)
    return Memory(tmp_path / "live.sqlite3")


def test_replay_before_query_preserves_other_evidence_and_removes_indexes(live, tmp_path):
    note = live.capture("青灯四号")
    rid = note["id"]
    live.revise(rid, "青灯五号")
    feedback = live.outcome(rid, "完成核实", "supports")
    keep = live.capture("银桥二号")
    chats = Conversations(live)
    cached = chats.append(
        None,
        "回顾",
        "青灯五号",
        PLUGIN_MODEL,
        "cached",
        remember=False,
        expected_records={rid: live.get(rid)["updated_at"]},
    )
    archive = tmp_path / "archive.sqlite3"
    digest = snapshot(live.path, archive)["sha256"]
    live.forget(rid, True)
    target = tmp_path / "recovered.sqlite3"
    shutil.copyfile(archive, target)
    for _ in range(2):
        restored = open_memory(target, vectors=False)
        assert restored.search("银桥")[0]["id"] == keep["id"]
        assert not restored.search("青灯") and not restored.search("核实")
        for key in (rid, feedback["id"]):
            with pytest.raises(KeyError):
                restored.get(key)
        assert Conversations(restored).by_request("cached")["assistant"] == PLUGIN_EXPIRED
        assert not Conversations(restored).context(cached["thread_id"])
        with restored._db() as db:
            assert not db.execute("SELECT * FROM history").fetchall()
            assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM memory_fts").fetchone()[0] == 1
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    assert "青灯".encode() not in live.journal.read_bytes()


def test_replay_before_and_after_summary_finish_and_whole_chat(live, tmp_path):
    chats = Conversations(live)
    first = chats.append(None, "青灯四号", "好", "mock", "erase-req")
    chats.append(None, "银桥二号", "好", "mock", "detach-req")
    pending = tmp_path / "pending.db"
    snapshot(live.path, pending)
    chats.finish(chats.claim()["id"], "灯具", "青灯四号")
    detach = chats.finish(chats.claim()["id"], "桥梁", "银桥二号")
    done = tmp_path / "done.db"
    snapshot(live.path, done)
    chats.forget(first["thread_id"], True)
    live.forget(detach["memory_id"], True)
    assert b"erase-req" not in live.journal.read_bytes()
    for image in (pending, done):
        restored = Conversations(Memory(image))
        assert restored.memory.count() == 0 and restored.claim() is None
        assert restored.by_request("erase-req") is None
        with pytest.raises(ValueError, match="已删除"):
            restored.append(None, "重试", "好", "mock", "erase-req")
        kept = restored.by_request("detach-req")
        assert kept["summary_status"] == "disabled" and kept["user"] == "银桥二号"
        assert kept["summary"] is None and kept["memory_id"] is None


def test_replay_group_forget_erases_source_and_all_derived_indexes(live, tmp_path):
    scope = {"account": "a" * 64, "group": "b" * 64}
    events = [
        dict(scope, speaker=f"{n:064x}", event_id=f"{n + 100:064x}", text=f"参加活动第{n}组")
        for n in (1, 2)
    ]
    for ev in events:
        group_summary.ingest(live, ev)
    with live._db(write=True) as db:
        sources = db.execute("SELECT * FROM group_topic_source ORDER BY id").fetchall()
        topic_store._save(
            db,
            SimpleNamespace(name="mock"),
            [],
            sources,
            [{"kind": "relation", "title": "活动", "summary": "报名", "sources": [1, 2]}],
        )
        item = events[0]
        longterm.add_group(
            db,
            **scope,
            speaker=item["speaker"],
            event_id=item["event_id"],
            summary="活动",
            quote=item["text"],
            created_at="2026-01-01T12:00:00Z",
        )
    longterm.change(live, dict(scope, action="add", scope="group", text="简洁回复"))
    image = tmp_path / "old.db"
    snapshot(live.path, image)
    assert longterm.change(live, dict(scope, action="forget_scope"))["events"] == 2
    restored = Memory(image)
    with restored._db() as db:
        for table in (
            "group_summary_queue",
            "group_topic_source",
            "group_topic_ref",
            "group_topic",
            "group_topic_fts",
            "longterm_group",
            "longterm_group_fts",
            "longterm_style",
        ):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    with pytest.raises(ValueError, match="清除"):
        group_summary.ingest(restored, events[0])


def test_copy_to_new_machine_needs_same_lineage_and_valid_journal(live, tmp_path):
    rid = live.capture("删除")["id"]
    folder = tmp_path / "new"
    folder.mkdir()
    image = folder / "restored.db"
    snapshot(live.path, image)
    live.forget(rid, True)
    with pytest.raises(sqlite3.DatabaseError, match="erasure_ledger_missing"):
        Memory(image)
    journal = folder / live.journal.name
    unrelated = Memory(tmp_path / "other.db")
    shutil.copyfile(unrelated.journal, journal)
    with pytest.raises(sqlite3.DatabaseError, match="erasure_ledger_invalid"):
        Memory(image)
    shutil.copyfile(live.journal, journal)
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("DELETE FROM erasure_log")
    with pytest.raises(sqlite3.DatabaseError, match="erasure_ledger_invalid"):
        Memory(image)
    shutil.copyfile(live.journal, journal)
    assert Memory(image).count() == 0


def test_numeric_id_reuse_on_restore_does_not_erase_unrelated_item(live, tmp_path):
    image = tmp_path / "earlier.db"
    snapshot(live.path, image)
    key = live.capture("原始条目")["id"]
    other = Memory(image)
    assert other.capture("不同内容")["id"] == key
    live.forget(key, True)
    assert Memory(image).get(key)["text"] == "不同内容"


def test_guard_rejection_rolls_back_main_and_external_receipts(live, tmp_path, monkeypatch):
    rid = live.capture("保留")["id"]
    image = tmp_path / "old.db"
    snapshot(live.path, image)
    calls = []

    def guard():
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("lease")

    monkeypatch.setattr("everything.ha_guard.allow_write", guard)
    with pytest.raises(sqlite3.OperationalError, match="lease"):
        live.forget(rid, True)
    assert len(calls) == 2 and Memory(live.path).count() == Memory(image).count() == 1


def test_lost_key_blocks_deletion_and_reopening(live):
    number = live.capture("保留")["id"]
    with closing(sqlite3.connect(live.path)) as db, db:
        db.execute("DELETE FROM erasure_keys")
    with pytest.raises(sqlite3.DatabaseError, match="erasure_key_missing"):
        live.forget(number, True)
    assert live.count() == 1
    with pytest.raises(sqlite3.DatabaseError, match="erasure_ledger_invalid"):
        Memory(live.path)


def test_verified_ha_image_can_seed_exactly_once(live, tmp_path, monkeypatch):
    rid = live.capture("已遗忘")["id"]
    older = tmp_path / "old.db"
    snapshot(live.path, older)
    live.forget(rid, True)
    folder = tmp_path / "ha"
    folder.mkdir()
    target = folder / "personal.sqlite3"
    report = snapshot(live.path, target)
    marker = folder / ".ha-erasure-seed"
    monkeypatch.setenv("EVERYTHING_HA_NODE", "standby")
    monkeypatch.setenv("EVERYTHING_RECOVERED", "1")
    marker.write_text(json.dumps({"sha": "0" * 64}))
    with pytest.raises(sqlite3.DatabaseError):
        Memory(target)
    marker.write_text(json.dumps({"sha": report["sha256"]}))
    promoted = Memory(target)
    assert promoted.count() == 0 and promoted.journal.exists() and not marker.exists()
    shutil.copyfile(older, folder / "earlier.db")
    assert Memory(folder / "earlier.db").count() == 0


def test_legacy_recovery_cannot_silently_seed_empty_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERYTHING_RECOVERED", "1")
    with pytest.raises(sqlite3.DatabaseError, match="legacy_restore_requires_review"):
        Memory(tmp_path / "legacy.db")


def test_offline_windows_recovery_rechecks_and_keeps_a_clean_standalone_copy(live, tmp_path):
    from deploy.restore_backup import RestoreError, _replay

    rid = live.capture("青灯四号")["id"]
    live.capture("银桥二号")
    folder = tmp_path / "quarantine"
    folder.mkdir()
    path = folder / "copy.db"
    snapshot(live.path, path)
    other = Memory(tmp_path / "other.db")
    with pytest.raises(RestoreError, match="erasure"):
        _replay(path, other.journal)
    live.forget(rid, True)
    before = live.journal.read_bytes()
    _replay(path, live.journal)
    assert before == live.journal.read_bytes()
    assert path.read_bytes()[18:20] == b"\x01\x01"
    assert snapshot(path)["rows"]["records"] == 1
    assert Memory(path).list_records()[0]["text"] == "银桥二号"
