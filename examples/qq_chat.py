"""把已验证、获授权的 OneBot 私聊事件逐行交给本机 Everything 收件箱。

python examples/qq_chat.py --owner 10001 --personal

由已有机器人提供 UTF-8 JSONL 标准输入。每行输出 ok、ignored 或 error。
成功时只返回收件编号与提炼状态。可在本机 GET /api/chats/{thread_id} 按 request_id
查看后台进度。请先脱敏。仅使用本地摘要模型，不生成回复、不登录 QQ、不发消息。
"""

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx

if __package__:
    from .chat_to_mcp import local_url
    from .qq_import import ROOT, capture_args, owner_id
else:
    from chat_to_mcp import local_url
    from qq_import import ROOT, capture_args, owner_id

DEMO = ROOT / "data" / "demo.sqlite3"
PERSONAL = ROOT / "data" / "personal.sqlite3"
RECEIPT_MODEL = "本地收件"
RECEIPT_TEXT = "已接收这条消息，仅在本机整理。"
SUMMARY_STATES = ("pending", "processing", "done", "skipped", "failed", "disabled")


def private_message(event, owner):
    capture = capture_args(event, owner)
    if not capture or len(capture["text"]) > 3000:
        return None
    bot = str(event.get("self_id", ""))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", bot) or bot == owner:
        return None
    if event.get("sub_type", "friend") != "friend" or not str(event["message_id"]).isascii():
        return None
    if "raw_message" in event and not capture_args({**event, "message": event["raw_message"]}, owner):
        return None
    text = capture["text"]
    if re.search(rf"(?<!\d)({owner}|{bot})(?!\d)", unicodedata.normalize("NFKC", text)):
        return None
    # Scope retries to the source event, independent of text and process lifetime.
    request_id = str(uuid5(NAMESPACE_URL, "everything:qq:" + capture["external_id"]))
    return bot, text, request_id


def ingest(web, db, threads, message):
    """Use the local inbox even when interactive chat is routed to a cloud model."""
    bot, text, request_id = message
    # The service on this port can change while a long-lived bot is running.
    info = web.get("/api/status").raise_for_status().json()
    if (
        info.get("app") != "everything-memory"
        or info.get("demo") is not (db == DEMO)
        or Path(info.get("db") or "") != db
    ):
        return {"status": "error", "code": "database_mismatch"}
    chat = info.get("chat", {})
    if (
        chat.get("summary_ready") is not True
        or chat.get("summary_local") is not True
        or not isinstance(chat.get("summary_model"), str)
        or not chat["summary_model"].strip()
    ):
        return {"status": "error", "code": "local_summary_unavailable"}

    payload = {
        "thread_id": threads.get(bot),
        "message": text,
        "request_id": request_id,
        "remember": True,
    }
    response = web.post("/api/ingest", json=payload)
    if response.status_code == 404:
        threads.pop(bot, None)
    turn = response.raise_for_status().json()
    rid = turn.get("memory_id")
    if (
        turn.get("request_id") != request_id
        or turn.get("user") != text
        or turn.get("model") != RECEIPT_MODEL
        or turn.get("assistant") != RECEIPT_TEXT
        or not isinstance(turn.get("thread_id"), str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", turn["thread_id"])
        or threads.get(bot, turn["thread_id"]) != turn["thread_id"]
        or turn.get("summary_status") not in SUMMARY_STATES
        or (rid is not None and (type(rid) is not int or rid < 1))
        or (turn["summary_status"] == "done") != (rid is not None)
    ):
        return {"status": "error", "code": "receipt_mismatch"}
    threads[bot] = turn["thread_id"]
    return {
        "status": "ok",
        "request_id": request_id,
        "thread_id": turn["thread_id"],
        "summary_status": turn["summary_status"],
        "memory_id": rid,
    }


def relay(web, db, owner, lines, output):
    threads = {}
    failed = False
    for line in lines:
        try:
            message = private_message(json.loads(line), owner)
        except (ValueError, RecursionError):
            message = None
        try:
            result = ingest(web, db, threads, message) if message else {"status": "ignored"}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            # Never echo an exception, HTTP body or input line to the bot's logs.
            result = {"status": "error", "code": "request_failed"}
        print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
        failed |= result["status"] == "error"
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--owner", type=owner_id, required=True, help="仅处理此账号发来的私聊")
    parser.add_argument("--url", type=local_url, help="本机 Everything 网页地址")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--personal", action="store_true", help="核对个人库，默认端口 18428")
    target.add_argument("--demo", action="store_true", help="核对演示库，默认端口 18427")
    target.add_argument("--db", type=Path, help="核对自定义库路径，默认端口 18427")
    args = parser.parse_args(argv)
    db = args.db or (PERSONAL if args.personal else DEMO)
    if str(db).startswith(("\\\\", "//")):
        parser.error("请指定本地数据库路径。")
    port = 18428 if args.personal else 18427
    with httpx.Client(
        base_url=args.url or f"http://127.0.0.1:{port}",
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(180, connect=5),
    ) as web:
        return relay(web, db.expanduser().resolve(), args.owner, sys.stdin, sys.stdout)


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
