"""python -m examples.verify_qq — signed synthetic callback → local summary → stdio MCP."""

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

from everything.generator import Model
from everything.local_model import local_chat
from everything.runtime import ROOT, open_memory
from everything.webapp import create_app
from examples.mcp_client import call, client
from examples.qq_chat import RECEIPT_MODEL, RECEIPT_TEXT
from qq_webhook import create_callback, deliver

OWNER = "SYNTHETIC_OWNER"
APP = "123456789"
SENTENCE = "我把自己的读书计划命名为松针书架，计划每周六读三十页书。"


async def verify_lookup(db):
    async with client(db, "--read-only") as agent:
        hits = (await call(agent, "memory_search", query="松针书架"))["results"]
        if len(hits) != 1 or hits[0]["conversation"]["quote"] != SENTENCE:
            raise RuntimeError("MCP 没有找到对应用户原话。")
        print("独立只读 MCP 核对原话成功。")


def test_flow(db):
    memory = open_memory(db)
    secret = secrets.token_hex(16)
    key = Ed25519PrivateKey.from_private_bytes(secret.encode("ascii"))
    gateway = create_callback(APP, OWNER, secret, db, worker=False)
    event = {
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "d": {
            "author": {"user_openid": OWNER},
            "id": "sample-id",
            "message_type": 0,
            "content": SENTENCE,
        },
    }
    stamp = str(int(time.time()))
    raw = json.dumps(event, ensure_ascii=False).encode()
    headers = {
        "x-bot-appid": APP,
        "x-signature-timestamp": stamp,
        "content-type": "application/json",
        "x-signature-ed25519": key.sign(stamp.encode() + raw).hex(),
    }
    with TestClient(gateway) as ingress:
        res = ingress.post("/qq/events", headers=headers, content=raw + b" ")
        if res.status_code != 403:
            raise RuntimeError("没有拒绝签名不匹配的请求。")
        for _ in range(2):
            ingress.post("/qq/events", headers=headers, content=raw).raise_for_status()
    print("合成回调验签通过，已拒绝改动后的请求。")
    with (
        local_chat() as llm,
        TestClient(
            create_app(memory, model=Model("", ""), summary_model=llm),
            base_url="http://127.0.0.1",
        ) as app,
    ):
        inbox = gateway.state.inbox
        if not deliver(app, db, {}, inbox) or inbox.next():
            raise RuntimeError("回调去重或本机收件失败，请检查本地摘要模型状态。")
        (thread,) = app.get("/api/chats").json()["items"]
        deadline = time.monotonic() + 150
        while True:
            (turn,) = app.get("/api/chats/" + thread["id"]).json()["turns"]
            if turn["summary_status"] == "done":
                break
            if turn["summary_status"] not in ("pending", "processing") or time.monotonic() > deadline:
                raise RuntimeError("提炼未成功。")
            time.sleep(0.4)
        if turn["model"] != RECEIPT_MODEL or turn["assistant"] != RECEIPT_TEXT:
            raise RuntimeError("未收到本地收件回执。")
        print(llm.name, "自动摘要", turn["summary"])
        asyncio.run(verify_lookup(db))


if __name__ == "__main__":
    if os.getenv("EVERYTHING_CHAT_URL"):
        raise SystemExit("自测仅使用本项目内置的本机模型，请先移除 EVERYTHING_CHAT_URL。")
    (ROOT / ".work").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".work", prefix="qq-verify-") as temp:
        test_flow(Path(temp) / "isolated.sqlite3")
    print("临时库已清理。没有连接 QQ 或对外发送消息。")
