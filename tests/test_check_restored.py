"""Application restore drills using only synthetic isolated snapshots."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy.check_restored import _check_search_page, check, check_records
from everything import longterm, people, secondary
from everything.chat import Chat
from everything.conversations import Conversations
from everything.plugins import Plugins
from everything.runtime import open_memory
from tools.snapshot_db import TABLES, SnapshotError, snapshot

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
    assert not any(report["profile_rows"].values())


def test_mcp_sample_outside_search_window(tmp_path):
    memory = open_memory(tmp_path / "live.sqlite3")
    text = "蓝月读书会周日签到"
    for i in range(101):
        last = memory.capture(text, external_id=f"event-{i}")
    page = memory.search(text, limit=100)
    assert len(page) == 100 and last["id"] not in {hit["id"] for hit in page}
    image = tmp_path / "restored.sqlite3"
    snapshot(memory.path, image)
    report = cli(image)
    assert report["ok"] and report["mcp_get"] and report["mcp_search"]
    assert report["fts_ok"] and report["bge_vectors"] == 101
    for broken in (page[1:], [*page[1:], page[1]], [{**page[0], "excerpt": "错误内容"}, *page[1:]]):
        with pytest.raises(ValueError):
            _check_search_page(memory.path, text, broken)


@pytest.mark.parametrize("table", ["people_person", "longterm_style", "plugin_settings"])
def test_profile_only_backup_is_not_empty(tmp_path, table):
    memory = open_memory(tmp_path / "live.sqlite3")
    if table == "people_person":
        people.save_person(memory, "测试甲", ["合成别名"])
    elif table == "longterm_style":
        longterm.change(memory, {"action": "add", "scope": "personal", "text": "请简洁回答"})
    else:
        Plugins(memory).create({"name": "合成查询", "query": "图书馆"})
    path = tmp_path / "restored.sqlite3"
    original = snapshot(memory.path, path)
    report = check(path)
    assert report["ok"] and not report["empty"] and not report["mcp_get"]
    assert report["rows"] == original["rows"] and set(report["rows"]) == set(TABLES)
    assert report["profile_rows"][table] == 1
    assert report["profile_rows"]["people_alias"] == int(table == "people_person")
    assert "合成" not in json.dumps(report, ensure_ascii=False)


def test_secondary_provenance_survives_restore_and_mapping_loss_is_detected(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    memory = open_memory(tmp_path / "live.sqlite3")
    model = SimpleNamespace(name="mock", local=False, complete=lambda *a, **kw: "合成答复")
    chat = Chat(memory, model)
    for i in (1, 2):
        request = {
            "mode": "owner",
            "account": "a" * 64,
            "peer": "b" * 64,
            "event_id": f"{i:064x}",
            "text": "周六去图书馆",
        }
        assert secondary.reply(chat, request) == {"reply": "合成答复"}
        chat.store.finish(chat.store.claim()["id"], "阅读安排", request["text"])
    assert len(chat.store.threads()) == 1
    path = tmp_path / "restored.sqlite3"
    snapshot(memory.path, path)
    assert check(path)["ok"]
    for i, fault in enumerate(
        (
            "DELETE FROM secondary_dispatch",
            "DROP TABLE secondary_dispatch",
            "UPDATE secondary_dispatch SET scope=NULL",
            "UPDATE secondary_dispatch SET guest=1",
            "UPDATE secondary_dispatch SET scope=x''",
            "UPDATE secondary_dispatch SET scope=zeroblob(32) WHERE request_id=(SELECT min(request_id) FROM chat_turns)",
            "DELETE FROM secondary_dispatch WHERE request_id=(SELECT max(request_id) FROM chat_turns)",
        )
    ):
        damaged = tmp_path / f"damaged-{i}.sqlite3"
        damaged.write_bytes(path.read_bytes())
        with closing(sqlite3.connect(damaged)) as db, db:
            db.execute(fault)
        with pytest.raises(SnapshotError, match="secondary_route_check"):
            snapshot(damaged, tmp_path / "never-published.sqlite3")
        assert not (tmp_path / "never-published.sqlite3").exists()
        assert check(damaged) == {"ok": False, "error": "snapshot"}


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
