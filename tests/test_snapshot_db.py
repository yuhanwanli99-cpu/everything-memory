"""Exercise the standalone migration CLI only against disposable synthetic stores."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from everything.conversations import Conversations
from everything.memory import Memory
from tools import snapshot_db

SCRIPT = Path(snapshot_db.__file__).resolve()
PRIVATE = "synthetic-private-value"


def cli(*args, ok=True):
    run = subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *map(str, args)],
        check=False,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
    )
    assert PRIVATE not in run.stdout + run.stderr
    assert run.returncode == (0 if ok else 1), run.stderr
    assert not (run.stderr if ok else run.stdout)
    result = json.loads(run.stdout if ok else run.stderr)
    assert result["ok"] is ok
    return result


def test_live_wal_snapshot_preserves_tasks_history_and_qq_dedup(tmp_path):
    source = tmp_path / f"{PRIVATE} 测试 #1.sqlite3"
    dest = tmp_path / "独立 快照.sqlite3"
    memory = Memory(source)
    chats = Conversations(memory)
    original = memory.capture("合成条目")
    with closing(sqlite3.connect(source)) as keeper:
        assert keeper.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        keeper.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        current = memory.revise(original["id"], PRIVATE)
        with chats.qq_dispatch("bot", PRIVATE, "seen") as (peer, thread, _):
            turn = chats.append(
                thread,
                PRIVATE,
                "合成回答",
                "fake",
                "seen",
                expected_records={current["id"]: current["updated_at"]},
                _qq_peer=peer,
            )
        done = chats.finish(chats.claim()["id"], "仅测试", PRIVATE)
        erased = chats.append(None, PRIVATE, "合成回答", "fake", "forgotten", False)
        chats.forget(erased["thread_id"], confirm=True)
        for key in ("failed", "processing", "pending"):
            chats.append(None, PRIVATE, "合成回答", "fake", key)
        chats.fail(chats.claim()["id"], PRIVATE)
        claimed = chats.claim()
        with chats.qq_dispatch("bot", PRIVATE, "ambiguous"):
            pass  # Simulate a crash after reserving the event, before saving a reply.
        before = cli("--check", source)
        assert before["wal_bytes"] > 0
        result = cli(source, dest)
        assert before["rows"] == result["rows"]
        assert before["summary_status"] == result["summary_status"]
        assert cli("--check", dest) == result
        assert result["wal_bytes"] == 0
        assert result["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
        assert result["bytes"] == dest.stat().st_size
        assert result["integrity_check"] == result["foreign_key_check"] == "ok"
        assert result["summary_status"] == {
            "pending": 1,
            "processing": 1,
            "failed": 1,
            "done": 1,
            "disabled": 0,
            "skipped": 0,
        }
        assert result["rows"] == {
            "records": 2,
            "chunks": 2,
            "memory_fts": 2,
            "history": 1,
            "chat_turns": 4,
            "chat_refs": 1,
            "qq_chat_sessions": 1,
            "qq_chat_attempts": 1,
            "forgotten_chat_requests": 1,
        }
        assert list(tmp_path.glob(dest.name + "*")) == [dest]
        memory.capture("快照后新增")

    restored = Conversations(Memory(dest))
    assert restored.memory.count() == 2
    assert restored.memory.get(original["id"])["history"][0]["text"] == "合成条目"
    assert restored.memory.search("仅测试")[0]["id"] == done["memory_id"]
    with restored.qq_dispatch("bot", PRIVATE, "seen") as (_, thread, replay):
        assert thread == turn["thread_id"] and replay == done
    for request in ("ambiguous", "forgotten"):
        with pytest.raises(ValueError), restored.qq_dispatch("bot", PRIVATE, request):
            pytest.fail("A duplicate request reached processing")
    assert restored.claim()["request_id"] == "pending"
    assert restored.claim() is None
    assert restored.by_request("processing")["id"] == claimed["id"]
    assert restored.retry(restored.by_request("failed")["id"])["summary_status"] == "pending"


def test_missing_source_and_destination_parent_are_never_created(tmp_path):
    source, dest = tmp_path / PRIVATE, tmp_path / "out"
    cli("--check", source, ok=False)
    cli(source, dest, ok=False)
    assert not source.exists() and not dest.exists()
    Memory(source)
    cli(source, dest / "copy", ok=False)
    assert not dest.exists()
    cli(source, source, ok=False)
    cli(source, str(source) + "-wal", ok=False)


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_does_not_replace_an_existing_destination_or_sidecar(tmp_path, suffix):
    source, dest = tmp_path / "source", tmp_path / PRIVATE
    Memory(source)
    existing = Path(str(dest) + suffix)
    existing.write_bytes(b"preserve")
    assert cli(source, dest, ok=False)["error"] == "destination_exists"
    assert existing.read_bytes() == b"preserve"
    assert dest.exists() == (suffix == "")


@pytest.mark.parametrize(
    "fault",
    [
        "missing_summary",
        "summary_check",
        "foreign_key_check",
        "fts_check",
        "qq_session_check",
        "unexpected_schema",
        "corrupt",
    ],
)
def test_invalid_snapshot_is_never_published_or_logged(tmp_path, fault):
    source, dest = tmp_path / PRIVATE, tmp_path / "out"
    if fault == "corrupt":
        source.write_bytes(PRIVATE.encode() * 50)
    else:
        memory = Memory(source)
        memory.capture(PRIVATE)
        turn = Conversations(memory).append(None, PRIVATE, PRIVATE, "fake", "example")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("PRAGMA foreign_keys=OFF")
            if fault == "missing_summary":
                db.execute("PRAGMA ignore_check_constraints=ON")
                db.execute("UPDATE chat_turns SET summary_status='done' WHERE memory_id IS NULL")
            elif fault == "summary_check":
                db.execute("UPDATE chat_turns SET lease_token=?", (PRIVATE,))
            elif fault == "foreign_key_check":
                db.execute("UPDATE chunks SET record_id=999")
            elif fault == "fts_check":
                db.execute("UPDATE chunks SET id=999")
            elif fault == "qq_session_check":
                db.execute("INSERT INTO qq_chat_sessions VALUES(?,?,?)", (b"peer", PRIVATE, turn["id"]))
            else:
                db.execute("DROP TABLE qq_chat_sessions")
    for args in (("--check", source), (source, dest)):
        result = cli(*args, ok=False)
        if fault == "missing_summary":
            assert result["error"] in ("integrity_check", "summary_check")
        elif fault != "corrupt":
            assert result["error"] == fault
    assert not dest.exists()
    assert not list(tmp_path.glob(".snapshot-*"))
