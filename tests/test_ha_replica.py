"""Offline page replication with synthetic SQLite stores and byte streams."""

import hashlib
import io
import os
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import ha_replica as ha
from everything.conversations import Conversations
from everything.memory import _SCHEMA, Memory


@pytest.fixture
def pair(tmp_path):
    db = tmp_path / "source #1 测试.sqlite3"
    root = tmp_path / "standby"
    root.mkdir(mode=0o700)
    return SimpleNamespace(
        db=db, memory=Memory(db), work=tmp_path / "work", standby=root / "ready.sqlite3"
    )


def apply(info, path):
    packet = info["path"].read_bytes()
    assert len(packet) == info["bytes"] <= ha.MAX_PACKET
    report = ha.receive(io.BytesIO(packet), path)
    assert report == ha.inspect(path)
    assert report["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest() == info["sha256"]
    assert report["db_bytes"] == path.stat().st_size == info["db_bytes"]
    assert report["summary_status"] == info["summary_status"]
    assert not any(Path(str(path) + suffix).exists() for suffix in ha.SIDECARS)
    return packet


def test_wal_initial_snapshot_delta_and_qq_replay_metadata(pair):
    p = pair
    with closing(sqlite3.connect(p.db)) as writer, ha.Source(p.db, p.work) as sender:
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert sender.changed()
        first = sender.prepare()
        assert first["mode"] == "full" and first["base_sha256"] is None
        initial = apply(first, p.standby)
        assert not sender.changed()
        chats = Conversations(p.memory)
        with chats.qq_dispatch("bot", "周日整理照片", "unique") as (peer, tid, _):
            turn = chats.append(tid, "周日整理照片", "收到", "synthetic", "unique", _qq_peer=peer)
        assert Path(str(p.db) + "-wal").stat().st_size > 0 and sender.changed()
        second = sender.prepare(first["sha256"])
        assert second["mode"] == "delta" and second["base_sha256"] == first["sha256"]
        assert second["summary_status"]["pending"] == 1 and not sender.changed()
        delta = apply(second, p.standby)
        assert len(delta) < len(initial)
        assert ha.inspect(ha.previous(p.standby))["sha256"] == first["sha256"]
        assert apply(second, p.standby) == delta  # Lost acknowledgement.
        assert ha.inspect(ha.previous(p.standby))["sha256"] == first["sha256"]
        chats.finish(chats.claim()["id"], "周日整理", "周日整理照片", "plan")
        assert sender.changed()
        third = sender.prepare(second["sha256"])
        apply(third, p.standby)
        assert ha.inspect(ha.previous(p.standby))["sha256"] == second["sha256"]
        assert third["summary_status"]["done"] == 1
        assert not ha.previous(ha.previous(p.standby)).exists()
        with closing(sqlite3.connect(p.standby.as_uri() + "?mode=ro", uri=True)) as check:
            assert check.execute("SELECT first_turn FROM qq_chat_sessions").fetchone() == (turn["id"],)
            assert check.execute("SELECT quote FROM chat_turns").fetchone() == ("周日整理照片",)


def test_restart_same_base_and_missing_cache_fall_back_to_full(pair):
    p = pair
    with ha.Source(p.db, p.work) as sender:
        first = sender.prepare()
        apply(first, p.standby)
    p.memory.capture("重启后的一条记录")
    with ha.Source(p.db, p.work) as sender:
        assert sender.changed()
        delta = sender.prepare(first["sha256"])
        assert delta["mode"] == "delta"
        apply(delta, p.standby)
        unchanged = sender.prepare(delta["sha256"])
        assert unchanged["bytes"] == ha.HEADER.size
        apply(unchanged, p.standby)
    with ha.Source(p.db, p.work.with_name("empty-cache")) as sender:
        complete = sender.prepare(delta["sha256"])
        assert complete["mode"] == "full"
        apply(complete, p.standby)
    with pytest.raises(ha.ReplicaError, match="closed"):
        sender.changed()


def test_updates_during_sending_are_not_missed(pair, monkeypatch):
    real = ha._packet

    def write_during_pack(*args):
        pair.memory.capture("later")
        return real(*args)

    with ha.Source(pair.db, pair.work) as sender:
        with monkeypatch.context() as patch:
            patch.setattr(ha, "_packet", write_during_pack)
            first = sender.prepare()
        assert first["rows"]["records"] == 0 and sender.changed()
        assert sender.prepare(first["sha256"])["rows"]["records"] == 1


def test_delta_growth_and_vacuum_shrink_do_not_leave_trailing_pages(pair):
    with closing(sqlite3.connect(pair.db)) as db, ha.Source(pair.db, pair.work) as sender:
        first = sender.prepare()
        apply(first, pair.standby)
        db.execute("CREATE TABLE test_padding(payload BLOB)")
        db.execute("INSERT INTO test_padding VALUES (randomblob(262144))")
        db.commit()
        grown = sender.prepare(first["sha256"])
        assert grown["mode"] == "delta" and grown["db_bytes"] > first["db_bytes"]
        apply(grown, pair.standby)
        db.execute("DROP TABLE test_padding")
        db.execute("VACUUM")
        assert sender.changed()
        small = sender.prepare(grown["sha256"])
        assert small["mode"] == "delta" and small["db_bytes"] < grown["db_bytes"]
        apply(small, pair.standby)
        assert ha.inspect(ha.previous(pair.standby))["sha256"] == grown["sha256"]


def test_corrupted_current_rejects_patch_and_keeps_good_previous_on_repair(pair):
    with ha.Source(pair.db, pair.work) as sender:
        first = sender.prepare()
        apply(first, pair.standby)
        pair.memory.capture("first change")
        second = sender.prepare(first["sha256"])
        apply(second, pair.standby)
        pair.standby.write_bytes(b"corrupt")
        with pytest.raises(ha.ReplicaError, match="invalid_database"):
            ha.inspect(pair.standby)
        pair.memory.capture("next change")
        third = sender.prepare(second["sha256"])
        with pytest.raises(ha.ReplicaError, match="base_mismatch"):
            ha.receive(io.BytesIO(third["path"].read_bytes()), pair.standby)
        apply(sender.prepare(), pair.standby)
        assert ha.inspect(pair.standby)["rows"]["records"] == 2
        assert ha.inspect(ha.previous(pair.standby))["sha256"] == first["sha256"]


def test_delta_refuses_absent_or_mismatched_base_then_full_recovers(pair):
    p = pair
    with ha.Source(p.db, p.work) as sender:
        first = sender.prepare()
        original = apply(first, p.standby)
        p.memory.capture("one")
        second = sender.prepare(first["sha256"])
        p.memory.capture("two")
        third = sender.prepare(second["sha256"])
        for candidate in (p.standby, p.standby.with_name("absent")):
            with pytest.raises(ha.ReplicaError, match="base_mismatch"):
                ha.receive(io.BytesIO(third["path"].read_bytes()), candidate)
        assert ha.inspect(p.standby)["sha256"] == first["sha256"] and original
        apply(sender.prepare(), p.standby)
        assert ha.inspect(p.standby)["rows"]["records"] == 2


def test_truncation_reorder_corruption_and_oversize_leave_current_unchanged(pair):
    p = pair
    with ha.Source(p.db, p.work) as sender:
        first = sender.prepare()
        packet = apply(first, p.standby)
    n = ha.HEADER.size
    header = list(ha.HEADER.unpack(packet[:n]))
    width = header[2]
    attack = zlib.compress(b"x" * (width + 1))
    bad = [
        packet[:5],
        packet[:-1],
        packet + b"tail",
        b"!" + packet[1:],
        packet[:n] + ha.PAGE.pack(0, len(attack)) + attack,
        packet[:n] + ha.PAGE.pack(0, width + 1),
        packet[:n] + ha.PAGE.pack(header[3], 1) + b"x",
        packet[: n - 1] + bytes([packet[n - 1] ^ 1]) + packet[n:],
    ]
    for field, value in ((1, ha.MAX_DB + width), (2, 0), (2, 513), (3, 0)):
        modified = header.copy()
        modified[field] = value
        bad.append(ha.HEADER.pack(*modified) + packet[n:])
    for raw in bad:
        with pytest.raises(ha.ReplicaError):
            ha.receive(io.BytesIO(raw), p.standby)
        assert ha.inspect(p.standby)["sha256"] == first["sha256"]
    assert not ha.previous(p.standby).exists()


def test_publish_failure_and_replay_are_safe(pair, monkeypatch):
    p = pair
    with ha.Source(p.db, p.work) as sender:
        initial = sender.prepare()
        apply(initial, p.standby)
        p.memory.capture("replacement")
        delta = sender.prepare(initial["sha256"])
        normal = Path.replace

        def fail(path, dest):
            if dest == p.standby:
                raise OSError("synthetic failure")
            return normal(path, dest)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", fail)
            with pytest.raises(ha.ReplicaError, match="io_error"):
                ha.receive(io.BytesIO(delta["path"].read_bytes()), p.standby)
        assert ha.inspect(p.standby)["sha256"] == initial["sha256"]
        apply(delta, p.standby)
        assert not list(p.standby.parent.glob("*.replica-part"))


def test_source_never_creates_missing_database_or_publishes_foreign_schema(tmp_path):
    path = tmp_path / "absent"
    with pytest.raises(ha.ReplicaError, match="source_missing"):
        ha.Source(path, tmp_path / "cache")
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE unrelated (value)")
    with ha.Source(path, tmp_path / "cache") as sender:
        with pytest.raises(ha.ReplicaError, match="unexpected_schema"):
            sender.prepare()
        assert not sender.packet.exists() and sender.changed()


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("DROP TABLE group_topic_fts", "unexpected_schema"),
        ("DELETE FROM longterm_group_fts", "fts_check"),
        ("UPDATE longterm_group_fts SET rowid=99", "fts_check"),
        ("DELETE FROM group_topic_fts", "fts_check"),
        ("UPDATE group_topic_fts SET rowid=99", "fts_check"),
        ("DELETE FROM group_topic_ref WHERE position=3", "group_reference_check"),
        ("UPDATE group_topic_ref SET position=1", "group_reference_check"),
        ("UPDATE group_topic SET grp='other'", "group_reference_check"),
        ("UPDATE group_topic_source SET speaker='same'", "group_reference_check"),
    ],
)
def test_group_damage_blocks_replication_and_promotion(tmp_path, sql, code):
    from test_group_restore_indexes import group_db

    live = group_db(tmp_path)
    standby = tmp_path / "standby.sqlite3"
    with ha.Source(live.path, tmp_path / "work") as sender:
        first = sender.prepare()
        assert set(first["rows"]) == set(ha.TABLES)
        packet = apply(first, standby)
        for path in (live.path, standby):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(sql)
        with pytest.raises(ha.ReplicaError, match=code):
            sender.prepare(first["sha256"])
        assert sender.packet.read_bytes() == packet
        with pytest.raises(ha.ReplicaError, match=code):
            ha.inspect(standby)


def test_replication_accepts_legacy_schema_without_group_tables(tmp_path):
    source = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.executescript(_SCHEMA)
    with ha.Source(source, tmp_path / "work") as sender:
        apply(sender.prepare(), tmp_path / "standby.sqlite3")


@pytest.mark.parametrize("suffix", ha.SIDECARS)
def test_inactive_standby_cannot_have_a_sqlite_sidecar(pair, suffix):
    dest = pair.standby
    with ha.Source(pair.db, pair.work) as sender:
        packet = apply(sender.prepare(), dest)
    sidecar = Path(str(dest) + suffix)
    sidecar.write_bytes(b"preserve")
    with pytest.raises(ha.ReplicaError, match="sidecar"):
        ha.inspect(dest)
    with pytest.raises(ha.ReplicaError, match="sidecar"):
        ha.receive(io.BytesIO(packet), dest)
    assert sidecar.read_bytes() == b"preserve"


def test_standby_never_follows_hard_links(pair):
    pair.standby.write_bytes(b"private")
    os.link(pair.standby, pair.standby.with_name("unrelated"))
    with ha.Source(pair.db, pair.work) as sender:
        info = sender.prepare()
        with pytest.raises(ha.ReplicaError, match="unsafe_file"):
            ha.receive(io.BytesIO(info["path"].read_bytes()), pair.standby)
    assert pair.standby.read_bytes() == b"private"
