"""Private, disposable fixture started by node tests/workspace_e2e.cjs.

Run the Node entry point from the repository root with playwright-core on NODE_PATH.
The fixture binds an OS-assigned loopback port and exits when its parent's pipe closes.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
from pathlib import Path

import uvicorn
from starlette.datastructures import MutableHeaders
from starlette.responses import PlainTextResponse

ROOT = Path(__file__).resolve().parents[1]
HEADER = "x-everything-workspace-fixture"
NAME = "everything-workspace-synthetic-v1"


class OfflineModel:
    """Stand-in for a cloud assistant and an idle local summarizer."""

    def __init__(self, local):
        self.local = local
        self.name = "Synthetic summary" if local else "Synthetic chat"

    def status(self):
        return {
            "local": self.local,
            "model": self.name,
            "ready": True,
            "provider": "offline",
            "detail": NAME,
        }

    def complete(self, messages, *, session_id):
        # The server runs with lifespan off, leaving queued summaries inspectable.
        assert not self.local and session_id and messages[-1]["role"] == "user"
        return "合成聊天回复"


def make_app(folder, marker):
    # Even if launched from an operator's shell, this process cannot select a
    # configured DB, live bot, external provider, replica marker, or systemd secret.
    for key in list(os.environ):
        if key.startswith("EVERYTHING_") or key == "CREDENTIALS_DIRECTORY":
            os.environ.pop(key)
    sys.path.insert(0, str(ROOT))
    from everything import ha_guard, operations
    from everything.conversations import Conversations
    from everything.memory import Memory
    from everything.webapp import create_app

    ha_guard.PERMIT = folder / "permit.json"
    ha_guard.ACK = folder / "ack.json"
    ha_guard.clock = lambda: 100.0
    ha_guard.PERMIT.write_text('{"healthy":true,"assisted":true,"via":"standby","until":140}')
    ha_guard.ACK.write_text('{"checked":100}')
    operations.BACKUP = folder / "synthetic-delivery"
    operations.BACKUP.touch()
    os.environ["EVERYTHING_HA_NODE"] = "primary"

    memory = Memory(folder / "workspace-synthetic.sqlite3")
    memory.capture("下周六带相机去海边徒步，记得提前看天气。", "plan")
    memory.capture("明年春天参加第一次城市半程马拉松。", "plan")
    memory.capture("喝咖啡喜欢不加糖的拿铁。", "fact")
    chats = Conversations(memory)
    chats.append(None, "/旧查询", "跨版本历史查询示例", "本地插件", "disabled", remember=False)
    chats.append(None, "我想去听一场音乐会。", "已收到", NAME, "done")
    chats.finish(chats.claim()["id"], "想去听音乐会。", "想去听一场音乐会")
    chats.append(None, "重试提炼的例子", "已收到", NAME, "failed")
    chats.fail(chats.claim()["id"], "合成测试错误")
    with chats.qq_dispatch("fixture", "只读对话", "processing") as (peer, thread, _):
        chats.append(thread, "只读对话", "已收到", NAME, "processing", _qq_peer=peer)
    chats.claim()
    chats.append(None, "排队示例", "已收到", NAME, "pending")
    app = create_app(memory, model=OfflineModel(False), summary_model=OfflineModel(True), qq=None)

    async def isolated(scope, receive, send):
        if dict(scope["headers"]).get(HEADER.encode()) != marker.encode():
            await PlainTextResponse("Fixture only", status_code=403)(scope, receive, send)
            return

        async def tagged(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[HEADER] = marker
            await send(message)

        await app(scope, receive, tagged)

    return isolated


async def serve(folder, listener):
    marker = secrets.token_hex(24)
    port = listener.getsockname()[1]
    config = uvicorn.Config(
        make_app(folder, marker),
        host="127.0.0.1",
        port=port,
        # Freeze the four seeded queue states. Never start the summary worker or QQ lifecycle.
        lifespan="off",
        ws="none",
        proxy_headers=False,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    def stop_on_eof():
        try:
            os.read(sys.stdin.fileno(), 1)
        finally:
            server.should_exit = True

    threading.Thread(target=stop_on_eof, daemon=True).start()
    task = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started and not task.done():
        await asyncio.sleep(0.02)
    if server.started:
        print(json.dumps({"fixture": NAME, "port": port, "marker": marker}), flush=True)
    await task


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="everything-workspace-") as tmp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        asyncio.run(serve(Path(tmp), sock))
