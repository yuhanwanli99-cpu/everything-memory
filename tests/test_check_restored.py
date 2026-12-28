"""Application restore drills using only synthetic isolated snapshots."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from deploy.check_restored import check, check_records
from everything.conversations import Conversations
from everything.runtime import open_memory
from tools.snapshot_db import snapshot

SECRET = "synthetic-private-736482"


def fixture_db(tmp_path, empty=False):
    source = tmp_path / "synthetic.sqlite3"
    restored = tmp_path / f"{SECRET} 已恢复.sqlite3"
    memory = open_memory(source)
    if not empty:
        chats = Conversations(memory)
        for request in ("a", "b"):
            with chats.qq_dispatch("demo", SECRET, request) as (peer, thread, _):
                chats.append(
                    thread, SECRET + " 测试对话" + request, "测试确认", "mock", request, _qq_peer=peer
                )
            done = chats.finish(chats.claim()["id"], "合成备忘" + request, SECRET)
        memory.revise(done["memory_id"], "修订测试")
        memory.capture("较新的手动笔记")
        chats.append(None, "等待中", "测试", "mock", "pending")
    snapshot(source, restored)
    return restored


def cli(path):
    files = set(path.parent.iterdir())
    before = path.read_bytes(), path.stat().st_mtime_ns
    run = subprocess.run(
        [sys.executable, "-B", "-m", "deploy.check_restored", str(path)],
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
        timeout=75,
        check=False,
    )
    assert set(path.parent.iterdir()) == files
    assert before == (path.read_bytes(), path.stat().st_mtime_ns)
    assert not run.stderr
    assert SECRET.encode() not in run.stdout and str(path.parent).encode() not in run.stdout
    result = json.loads(run.stdout)
    assert run.returncode == (0 if result["ok"] else 1)
    return result


@pytest.mark.parametrize("empty", [False, True])
def test_real_mcp_restored_copy(tmp_path, empty):
    path = fixture_db(tmp_path, empty)
    report = cli(path)
    assert report["ok"], report
    assert report["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert report["empty"] is empty and report["fts_ok"] and report["mcp_search"]
    assert report["mcp_read_only"] and report["mcp_get"] != empty
    assert report["mcp_qq"] != empty
    assert report["qq_turns"] == (0 if empty else 2)
    assert report["bge_vectors"] == report["rows"]["chunks"] == (0 if empty else 3)


def test_legacy_secondary_thread_with_web_continuation(tmp_path):
    live = tmp_path / "legacy.sqlite3"
    memory = open_memory(live)
    store = Conversations(memory)
    first = store.append(None, "手机私聊", "答复", "mock", "one", False)
    store.append(first["thread_id"], "早期网页续写", "答复", "mock", "two", False)
    with memory._db(write=True) as db:
        db.execute("UPDATE chat_turns SET request_id='secondary-v1:example' WHERE id=?", (first["id"],))
        db.execute(
            "INSERT INTO secondary_dispatch VALUES('secondary-v1:example',?,0,1,NULL)", (b"scope",)
        )
    restored = tmp_path / "restored.sqlite3"
    counts = snapshot(live, restored)["rows"]
    assert check_records(restored, counts, 0) == (0, None)


@pytest.mark.parametrize(
    ("sql", "stage"),
    [
        ("UPDATE chunks SET embedding=zeroblob(2048)", "indexes"),
        ("UPDATE memory_fts SET terms='mismatch'", "indexes"),
        ("UPDATE chat_turns SET quote='not evidence' WHERE summary_status='done'", "records"),
        (
            "UPDATE chat_turns SET summary=NULL WHERE memory_id IN (SELECT id FROM records WHERE version>1)",
            "records",
        ),
    ],
)
def test_corruption_does_not_get_repaired_on_startup(tmp_path, sql, stage):
    path = fixture_db(tmp_path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)
    before = path.read_bytes()
    assert check(path) == {"ok": False, "error": stage}
    assert path.read_bytes() == before


def test_reject_live_names_and_links_and_redact_errors(tmp_path):
    path = tmp_path / (SECRET + ".sqlite3")
    path.write_bytes(SECRET.encode())
    assert cli(path) == {"ok": False, "error": "source"}
    exported = fixture_db(tmp_path, empty=True)
    for name in ("personal.sqlite3", "demo.sqlite3"):
        path = tmp_path / name
        path.write_bytes(exported.read_bytes())
        assert check(path) == {"ok": False, "error": "source"}
    assert check(tmp_path / "synthetic.sqlite3") == {"ok": False, "error": "source"}
    Path(str(exported) + "-journal").touch()
    assert check(exported) == {"ok": False, "error": "source"}
    hard = tmp_path / "hardlink.sqlite3"
    hard.hardlink_to(path)
    assert check(hard) == {"ok": False, "error": "source"}
    target = tmp_path / "target.sqlite3"
    target.write_bytes(exported.read_bytes())
    link = tmp_path / "symlink.sqlite3"
    try:
        link.symlink_to(target)
    except OSError:
        return  # Windows may not permit creating symlinks.
    assert check(link) == {"ok": False, "error": "source"}
