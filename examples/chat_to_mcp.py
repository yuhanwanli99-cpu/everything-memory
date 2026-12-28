"""对已启动的本机聊天服务做一次端到端验证。只接受显式指定的空白测试库。

python examples/chat_to_mcp.py --db .work/test-chat.sqlite3 --url http://127.0.0.1:18429 --use-go
"""

import argparse
import asyncio
import re
from contextlib import AsyncExitStack
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx

if __package__:
    from .mcp_client import call, client
else:
    from mcp_client import call, client

PROJECT = "青桐相册"
MESSAGE = f"我把个人摄影项目起名为{PROJECT}，计划每个周日整理二十张照片。"
QUESTION = "我的个人摄影项目叫什么名字？"
ROOT = Path(__file__).resolve().parents[1]


def local_url(value):
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?/?", value)
    if not match or int(match[1] or "80") > 65535:
        raise argparse.ArgumentTypeError("只支持本机 HTTP 地址，例如 http://127.0.0.1:18429")
    return value.rstrip("/").replace("localhost", "127.0.0.1")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


async def request(web, path, body=None):
    response = await web.get(path) if body is None else await web.post(path, json=body)
    return response.raise_for_status().json()


async def remove_chat(web, turn):
    # Limit deletion to the turn created by this request and its own derived summary.
    path = "/api/chats/" + turn["thread_id"]
    turns = (await request(web, path))["turns"]
    require(
        len(turns) == 1
        and turns[0]["request_id"] == turn["request_id"]
        and turns[0]["id"] == turn["id"],
        "会话内容有变，已停止自动清理。",
    )
    rid = turns[0]["memory_id"]
    ids = [rid] if rid else []
    preview = await request(web, path + "/forget", {})
    require(preview["ids"] == ids and preview["turn_count"] == 1, "删除范围有变，已停止自动清理。")
    result = await request(
        web,
        path + "/forget",
        {
            "confirm": True,
            "expected_ids": ids,
            "expected_versions": preview["versions"],
            "expected_count": 1,
        },
    )
    require(result["deleted"] and (await web.get(path)).status_code == 404, "临时会话未删除。")


async def send(web, cleanup, message, remember, use_go):
    payload = {"request_id": str(uuid4()), "message": message, "remember": remember, "use_go": use_go}
    turn = await request(web, "/api/chat", payload)
    require(
        turn["request_id"] == payload["request_id"]
        and turn["user"] == message
        and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", turn["thread_id"]),
        "聊天请求不匹配。",
    )
    cleanup.push_async_callback(remove_chat, web, turn)
    return turn


async def wait_for_summary(web, turn):
    deadline = monotonic() + 180
    while turn["summary_status"] in {"pending", "processing"}:
        require(monotonic() < deadline, "等待后台摘要超时。")
        await asyncio.sleep(0.5)
        thread = await request(web, "/api/chats/" + turn["thread_id"])
        turn = next((t for t in thread["turns"] if t["request_id"] == turn["request_id"]), None)
        require(turn, "未能找到当前聊天轮次。")
    require(turn["summary_status"] == "done", f"未生成摘要，状态为 {turn['summary_status']}。")
    return turn


async def verify_memory(agent, turn):
    rid = turn["memory_id"]
    rows = (await call(agent, "memory_search", query=PROJECT))["results"]
    hit = next((row for row in rows if row["id"] == rid), None)
    require(hit and hit.get("conversation"), "MCP 未检索到带出处的聊天摘要。")
    origin = hit["conversation"]
    require(
        origin["turn_id"] == turn["id"]
        and origin["thread_id"] == turn["thread_id"]
        and origin["quote"] == turn["quote"]
        and origin["quote"]
        and origin["quote"] in MESSAGE,
        "MCP 引用与用户原话不匹配。",
    )
    record = await call(agent, "memory_get", id=rid)
    require(
        record["id"] == rid
        and record["conversation"] == origin
        and record["actor"] == "agent"
        and record["source"] == "对话摘要"
        and record["kind"] != "fact"
        and PROJECT in record["text"],
        "MCP 记录的内容或来源不符合预期。",
    )
    print(f"MCP 读到记忆 #{rid}，引用「{origin['quote']}」。")
    answer = await call(agent, "memory_answer", query=QUESTION)
    require(
        PROJECT in answer["answer"] and any(row["id"] == rid for row in answer["evidence"]),
        "MCP 回答未命中项目名或缺少原始证据。",
    )
    print("MCP 问答", answer["answer"])


async def check(web, db, use_go=False):
    status = await request(web, "/api/status")
    models = status["chat"]
    require(
        models["ready"] and models["summary_ready"] and models["summary_local"],
        "请先准备主模型和本机摘要模型。",
    )
    require(models["local"] is not use_go, "使用 Go 进行两次合成对话需传入 --use-go。")
    require(not (await request(web, "/api/chats"))["items"], "只使用没有历史会话的独立测试库。")
    require(
        status.get("app") == "everything-memory"
        and status.get("demo") is False
        and Path(status.get("db") or "") == db
        and db.is_file()
        and status.get("count") == 0,
        "本机服务必须正在使用 --db 指定的空白测试库。",
    )
    # Start MCP only after the web worker commits. Keep it open to test live deletion.
    async with AsyncExitStack() as processes:
        async with AsyncExitStack() as cleanup:
            first = await send(web, cleanup, MESSAGE, True, use_go)
            turn = await wait_for_summary(web, first)
            print(
                f"聊天模型 {turn['model']}，本机 {models['summary_model']} 自动摘要「{turn['summary']}」。"
            )
            agent = await processes.enter_async_context(client(db, "--read-only", "--no-vector"))
            await verify_memory(agent, turn)
            reply = await send(web, cleanup, QUESTION, False, use_go)
            require(
                reply["thread_id"] != first["thread_id"]
                and reply["summary_status"] == "disabled"
                and reply["memory_id"] is None
                and PROJECT in reply["assistant"],
                "新会话未能独立找回项目名，或追问被写入了记忆库。",
            )
            print("新会话回答", reply["assistant"])
        hits = (await call(agent, "memory_search", query=PROJECT))["results"]
        gone = await agent.call_tool("memory_get", {"id": turn["memory_id"]})
        require(not hits and gone.is_error, "清理后 MCP 仍可读取测试记忆。")
        print("已删除两个临时会话，并确认 MCP 无法再检索或读取测试记忆。")


async def demo(url, db, use_go=False):
    require(not db.drive.startswith("\\\\"), "请使用本地数据库路径。")
    db = db.expanduser().resolve()
    require(
        db not in {ROOT / "data" / name for name in ("demo.sqlite3", "personal.sqlite3")},
        "请使用独立测试库。",
    )
    async with httpx.AsyncClient(
        base_url=local_url(url),
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(180, connect=5),
    ) as web:
        await check(web, db, use_go)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="验证自动摘要、MCP 共享、跨会话回忆和清理。")
    parser.add_argument("--db", type=Path, required=True, help="服务使用的空白测试库路径")
    parser.add_argument("--url", type=local_url, default="http://127.0.0.1:18429")
    parser.add_argument("--use-go", action="store_true", help="允许为两个合成问题使用 Go 订阅额度。")
    args = parser.parse_args()
    try:
        asyncio.run(demo(args.url, args.db, args.use_go))
    except (OSError, KeyError, ValueError, RuntimeError, httpx.HTTPError, ExceptionGroup) as exc:
        # The MCP transport wraps failures inside the context in a task group.
        while isinstance(exc, ExceptionGroup) and len(exc.exceptions) == 1:
            exc = exc.exceptions[0]
        raise SystemExit(f"联调失败，{exc}") from exc
