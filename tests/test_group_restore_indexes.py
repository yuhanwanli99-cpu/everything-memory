"""Verify group evidence on disposable stores, including stores without personal notes."""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from deploy.check_restored import check
from everything import group_summary, longterm, topic_store, topics
from everything.memory import _SCHEMA, Memory
from tools.snapshot_db import TABLES, SnapshotError, snapshot

SCOPE = {"account": "a" * 64, "group": "b" * 64}
EVENT = {**SCOPE, "speaker": "c" * 64, "event_id": "d" * 64}
QUOTE = "周六在青禾书店集合。"


def group_db(tmp_path, *, with_topic=True):
    source = tmp_path / "synthetic.sqlite3"
    memory = Memory(source)
    with memory._db(write=True) as db:
        longterm.add_group(
            db, **EVENT, summary="仅凭这句话不能命中", quote=QUOTE, created_at="2026-01-01T00:00:00Z"
        )
    if with_topic:
        for i, text in enumerate(("我负责准备海报。", "我来布置会场。", "还有一场音乐会。")):
            event = dict(SCOPE, speaker=f"{i:064x}", event_id=f"{10 + i:064x}", text=text)
            assert group_summary.ingest(memory, event)["status"] == "pending"
        with memory._db(write=True) as db:
            sources = db.execute("SELECT * FROM group_topic_source ORDER BY id").fetchall()
            result = {
                "kind": "relation",
                "title": "活动分工",
                "summary": "共同准备",
                "sources": [1, 2, 3],
            }
            topic_store._save(db, SimpleNamespace(name="mock"), [], sources, [result])
    return memory


@pytest.mark.parametrize("with_topic", [False, True])
def test_only_group_evidence_is_not_empty(tmp_path, with_topic):
    memory = group_db(tmp_path, with_topic=with_topic)
    path = tmp_path / "backup.sqlite3"
    report = snapshot(memory.path, path)
    assert set(report["rows"]) == set(TABLES)
    assert report["rows"]["records"] == report["rows"]["memory_fts"] == 0
    assert report["group_rows"]["longterm_group"] == 1
    assert report["group_rows"]["group_topic"] == int(with_topic)
    before = path.read_bytes()
    restored = check(path)
    assert restored["ok"] and restored["fts_ok"] and not restored["empty"]
    assert not restored["mcp_get"] and restored["group_rows"] == report["group_rows"]
    assert QUOTE not in json.dumps(restored, ensure_ascii=False)
    assert path.read_bytes() == before
    copy = Memory(path)
    assert longterm.overview(copy, "青禾")["social"][0]["quote"] == QUOTE
    assert not longterm.overview(copy, "不能命中")["social"]
    assert bool(topics.search(copy, "音乐会")) is with_topic


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("DROP TABLE group_topic_fts", "group_schema"),
        ("DELETE FROM longterm_group_fts", "group_fts_check"),
        ("DELETE FROM group_topic_fts", "group_fts_check"),
        ("UPDATE longterm_group_fts SET rowid=99", "group_fts_check"),
        ("UPDATE group_topic_fts SET rowid=99", "group_fts_check"),
        ("DELETE FROM group_topic_ref WHERE position=3", "group_reference_check"),
        ("UPDATE group_topic_ref SET position=1", "group_reference_check"),
        ("UPDATE group_topic SET grp='other'", "group_reference_check"),
        ("UPDATE group_topic_source SET speaker='same'", "group_reference_check"),
    ],
)
def test_damaged_groups_cannot_pass_snapshot_or_restore(tmp_path, sql, code):
    memory = group_db(tmp_path)
    path = tmp_path / "damaged.sqlite3"
    dest = tmp_path / "never-published.sqlite3"
    snapshot(memory.path, path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)
    with pytest.raises(SnapshotError, match=code):
        snapshot(path, dest)
    assert not dest.exists()
    assert check(path) == {"ok": False, "error": "snapshot"}


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE longterm_group_fts SET terms='incorrect'",
        "UPDATE group_topic_fts SET terms='incorrect'",
        "UPDATE group_topic_source SET text='来源已变化' WHERE id=3",
    ],
)
def test_wrong_group_terms_fail_before_startup(tmp_path, sql):
    path = tmp_path / "mismatch.sqlite3"
    snapshot(group_db(tmp_path).path, path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)
    before = path.read_bytes()
    assert check(path) == {"ok": False, "error": "indexes"}
    assert path.read_bytes() == before


def test_pre_group_schema_is_still_restorable(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(_SCHEMA)
    report = check(path)
    assert report["ok"] and report["empty"] and report["group_rows"] == {}
