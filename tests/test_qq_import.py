import json
import subprocess
import sys
from pathlib import Path

import pytest

from everything.memory import Memory
from examples.qq_import import capture_args, main

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "qq_sample.jsonl"
OWNER = "10001"
EVENT = {
    "post_type": "message",
    "message_type": "private",
    "user_id": 10001,
    "message_id": -5,
    "self_id": 90001,
    "message": "模拟私聊",
}


def test_owner_and_destination_are_explicit():
    for argv in ([], ["--demo"], ["--owner", OWNER], ["--owner", "0", "--demo"]):
        with pytest.raises(SystemExit) as error:
            main(argv)
        assert error.value.code == 2


def test_only_authorized_plain_text_messages_are_accepted():
    assert capture_args(EVENT, OWNER) == {
        "text": "模拟私聊",
        "kind": "note",
        "actor": "owner",
        "source": "QQ 私聊",
        "external_id": "onebot:90001:10001:-5",
    }
    for patch in [
        {"user_id": 20002},
        {"sender": {"user_id": 20002}},
        {"post_type": "message_sent"},
        {"message_type": "group"},
        {"sub_type": "group"},
        {"group_id": 12345},
        {"message_id": None},
        {"message": None},
        {"message": "   "},
        {"message": "[CQ:reply,id=5]消息"},
        {"message": [{"type": "text", "data": {"text": "混合内容"}}, {"type": "image"}]},
        {"message": "口令为占位符"},
        {"message": "API_KEY = placeholder"},
        {"message": "123456"},
        {"message": [{"type": "text", "data": {"text": s}} for s in ("密", "码是占位符")]},
    ]:
        assert capture_args(EVENT | patch, OWNER) is None


def test_qq_file_and_stdin_deduplicate_across_mcp_processes(tmp_path):
    db = tmp_path / "测试库.sqlite3"
    args = [
        sys.executable,
        "-X",
        "utf8",
        str(ROOT / "examples" / "qq_import.py"),
        "--owner",
        OWNER,
        "--db",
        str(db),
        "--no-vector",
    ]
    for extra, payload in (([str(SAMPLE)], ""), ([], "\ufeff" + SAMPLE.read_text(encoding="utf-8"))):
        run = subprocess.run(
            args + extra,
            input=payload,
            capture_output=True,
            encoding="utf-8",
            cwd=tmp_path,
            timeout=60,
            check=True,
        )
        assert "本批确认 2 条" in run.stdout
        assert "批内重复 1 条" in run.stdout and "过滤 6 条" in run.stdout
        assert "验证码" not in run.stdout + run.stderr
    store = Memory(db)
    assert store.count() == 2
    hits = store.search("雾松")
    assert len(hits) == 2
    assert all(r["actor"] == "owner" and r["source"] == "QQ 私聊" for r in hits)
    assert any("验收标准是换一种说法" in r["text"] for r in hits)
    # A source event with equal ID but different content must not overwrite history.
    conflict = json.dumps(EVENT | {"message_id": 101, "message": "冲突内容"}, ensure_ascii=False)
    run = subprocess.run(
        args + ["-"],
        check=False,
        input=conflict,
        capture_output=True,
        encoding="utf-8",
        cwd=tmp_path,
        timeout=60,
    )
    assert run.returncode == 1 and "失败 1 条" in run.stdout
    assert "冲突内容" not in run.stdout + run.stderr
    assert store.count() == 2 and not store.search("冲突内容")
