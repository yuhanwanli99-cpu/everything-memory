"""python -m examples.verify_qq_chat --use-go

用三次合成对话验证 Go 主聊天、本机摘要、网页与只读 MCP。无需 QQ 账号或网络回调。
"""

import argparse
import asyncio
import os
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from starlette.testclient import TestClient

from everything.chat import Chat
from everything.generator import ModelError
from everything.local_model import local_chat
from everything.memory import Memory
from everything.runtime import ROOT
from everything.webapp import create_app
from examples.chat_to_mcp import MESSAGE, PROJECT, QUESTION, require
from examples.mcp_client import call, client
from examples.qq_official import private_message

BOOK = "松针书架"
QQ_TEXT = f"我把自己的读书计划命名为{BOOK}，计划每周六读三十页书。"


def synthetic_event(number, text):
    app_id, owner = "123456789", "SYNTHETIC_OWNER"
    envelope = {
        "gateway_verified": True,
        "app_id": app_id,
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "d": {
            "id": f"synthetic-{number}",
            "message_type": 0,
            "message_scene": {"ext": ["msg_idx=REFIDX_example=="]},
            "author": {"user_openid": owner},
            "content": text,
        },
    }
    result = private_message(envelope, owner, app_id)
    require(result, "合成的 QQ 单聊事件未通过解析。")
    return result


def settled(web, turn, *, allow_skip=False):
    deadline = time.monotonic() + 180
    while turn["summary_status"] in ("pending", "processing"):
        require(time.monotonic() < deadline, "本机摘要超时。")
        time.sleep(0.3)
        thread = web.get("/api/chats/" + turn["thread_id"]).raise_for_status().json()
        turn = next(row for row in thread["turns"] if row["id"] == turn["id"])
    if not (allow_skip and turn["summary_status"] == "skipped"):
        require(turn["summary_status"] == "done" and turn["memory_id"], "本机未成功提炼记忆。")
        require(turn["quote"] == turn["user"], "摘要出处不匹配。")
    return turn


async def verify_mcp(db, web_turn, qq_turn):
    async with client(db, "--read-only", "--no-vector") as reader:
        tools = (await reader.list_tools()).tools
        require(all(t.annotations.read_only_hint for t in tools), "MCP 存在可写工具。")
        for query, turn in ((PROJECT, web_turn), (BOOK, qq_turn)):
            rows = (await call(reader, "memory_search", query=query))["results"]
            rid = turn["memory_id"]
            require(any(row["id"] == rid for row in rows), "MCP 未检索到测试记忆。")
            origin = (await call(reader, "memory_get", id=rid))["conversation"]
            require(
                origin["turn_id"] == turn["id"]
                and origin["thread_id"] == turn["thread_id"]
                and origin["quote"] == turn["user"]
                and origin.get("channel") == turn.get("channel"),
                "MCP 记忆的消息来源不匹配。",
            )
    print("独立只读 MCP 已核对网页与 QQ 两条记忆的原文和出处。")


def verify(go, summary, *, use_go=False):
    require(use_go is True, "请显式传入 --use-go。")
    require(go.status()["ready"] and not go.local, "请先核对 Go 订阅和连接。")
    local = summary.status()
    require(local["ready"] and local["local"], "请先准备本机 Qwen 摘要模型。")
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=work, prefix="qq-chat-verify-") as directory:
        db = Path(directory) / "isolated.sqlite3"
        memory = Memory(db)
        app = create_app(memory, model=go, summary_model=summary)
        with (
            TestClient(app, base_url="http://127.0.0.1") as web,
            closing(Chat(memory, go, summary)) as qq,
        ):
            qq.start()
            payload = {"message": MESSAGE, "request_id": str(uuid4()), "remember": True, "use_go": True}
            response = web.post("/api/chat", json=payload)
            require(response.is_success, "网页对话失败，请核对 Go 状态。")
            first = settled(web, response.json())
            print(f"网页通过 {go.name} 聊天，{summary.name} 在本机提炼了记忆 #{first['memory_id']}。")

            event = synthetic_event(1, QQ_TEXT)
            received = settled(web, qq.send_qq(*event))
            replay = qq.send_qq(*event)
            require(replay["replayed"] and replay["id"] == received["id"], "QQ 重投未去重。")
            require(
                received["channel"] == "qq" and received["thread_id"] != first["thread_id"],
                "QQ 未分配独立的聊天会话。",
            )
            evidence = (
                web.post("/api/ask", json={"query": "我的读书计划叫什么名字？"})
                .raise_for_status()
                .json()
            )
            require(
                BOOK in evidence["answer"]
                and any(r["id"] == received["memory_id"] for r in evidence["evidence"]),
                "网页未能查回 QQ 中保存的读书计划。",
            )
            print(f"网页从 QQ 记忆 #{received['memory_id']} 查到「{BOOK}」，重投没有重复入库。")

            follow = settled(web, qq.send_qq(*synthetic_event(2, QUESTION)), allow_skip=True)
            require(
                follow["thread_id"] == received["thread_id"]
                and first["memory_id"] in follow["refs"]
                and PROJECT in follow["assistant"],
                "QQ 未能引用网页中的摄影项目记忆。",
            )
            threads = web.get("/api/chats").raise_for_status().json()["items"]
            require(
                len(threads) == 2
                and any(t.get("channel") == "qq" and t["turn_count"] == 2 for t in threads),
                "网页会话列表与实际轮次不一致。",
            )
            print(f"QQ 在原会话中引用网页记忆 #{first['memory_id']} 回答了「{PROJECT}」。")
            asyncio.run(verify_mcp(db, first, received))
    print("临时库已清理。未连接 QQ，也没有向 QQ 用户发消息。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--use-go", action="store_true", required=True, help="允许三次合成对话使用 Go 额度"
    )
    args = parser.parse_args(argv)
    if os.getenv("EVERYTHING_CHAT_URL") or os.getenv("EVERYTHING_DAILY_PROMPT_FILE"):
        parser.error("请在未设置自定义模型地址和个人聊天提示词的环境中进行合成验证。")
    from everything.go_chat import GoChat

    try:
        with local_chat() as summary:
            verify(GoChat(), summary, use_go=args.use_go)
    except (ModelError, RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(f"联调失败，{exc}") from exc


if __name__ == "__main__":
    main()
