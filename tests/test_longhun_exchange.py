"""Real loopback Web API, two independent SQLite stores and read-only MCP. Synthetic data only."""

import asyncio
import json
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from mcp import Client, StdioServerParameters
from starlette.testclient import TestClient

from everything import webapp
from everything.generator import Model
from everything.memory import Memory

ROOT = Path(__file__).resolve().parents[1]


def test_longhun_restricted_view(tmp_path):
    memory = Memory(tmp_path / "projection.sqlite")
    old = memory.capture("不能再转发的过期内容" * 4000, source="龙魂共享")
    approved = memory.revise(old["id"], "戏剧社周六排练")
    memory.outcome(approved["id"], "不要转发这条反馈", "supports")
    model = Model("", "")
    with TestClient(
        webapp.create_app(memory, model, summary_model=model), base_url="http://127.0.0.1"
    ) as app:

        def read(row):
            return app.get(f"/api/memories/{row['id']}?projection=longhun")

        response = read(approved)
        assert response.status_code == 200 and len(response.content) < 1000
        assert response.json()["record"] == {
            "id": approved["id"],
            "version": 2,
            "is_current": True,
            "actor": "owner",
            "kind": "note",
            "source": "龙魂共享",
            "text": "戏剧社周六排练",
        }
        assert "不要转发" not in response.text
        original = app.get(f"/api/memories/{approved['id']}").json()
        assert original["record"]["history"] and original["supports"]
        memory.outcome(approved["id"], "时间尚待确定", "uncertain")
        for row in [
            approved,
            memory.capture("私人日记"),
            memory.capture("别人的说法", source="龙魂共享", actor="other"),
            memory.capture("本人的计划", source="龙魂共享", kind="plan"),
            memory.capture("口令：只是测试用的模拟口令", source="龙魂共享"),
            memory.capture("😀" * 301, source="龙魂共享"),
        ]:
            assert read(row).status_code == 404


async def read_only_search(db: Path, record_id: int):
    async with Client(
        StdioServerParameters(
            command=sys.executable,
            args=[
                "-X",
                "utf8",
                "-m",
                "everything.mcp_server",
                "--db",
                str(db),
                "--no-vector",
                "--read-only",
            ],
            cwd=ROOT,
        ),
        read_timeout_seconds=45,
    ) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert "memory_search" in names and "memory_capture" not in names
        result = await client.call_tool("memory_search", {"query": "天文台"})
        assert not result.is_error
        hits = result.structured_content["results"]
        assert any(h["id"] == record_id and h["actor"] == "other" for h in hits)


def test_longhun_exchange(tmp_path, monkeypatch):
    node = shutil.which("node")
    if (
        not node
        or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 24
    ):
        pytest.skip("Longhun requires Node 24+")
    marker = secrets.token_hex(16)
    db = tmp_path / "private-test.sqlite3"
    memory = Memory(db)
    memory.capture(marker, source="私人测试标记")
    # Emulate the tunnel's deployment flag only. No real SSH/QQ/Go/HA connection or credentials.
    monkeypatch.setattr(webapp, "hosted", lambda: True)
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_RECOVERED", raising=False)
    app = webapp.create_app(memory, model=Model("", ""), summary_model=Model("", ""))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        assert port not in (18428, 18429)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, ws="none", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            result = subprocess.run(
                [node, "integrations/verify-longhun.mjs", str(port), str(tmp_path.resolve()), marker],
                cwd=ROOT,
                check=False,
                timeout=50,
                capture_output=True,
                encoding="utf-8",
            )
            assert result.returncode == 0, result.stderr
            receipt = json.loads(result.stdout)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
    assert receipt["revised"] == 2
    assert memory.count() == 2
    saved = memory.get(receipt["saved"])
    assert saved["source"] == "龙魂群聊 · 已审核" and "周日开放天文台" in saved["text"]
    assert saved["kind"] == "note" and saved["actor"] == "other"
    print("龙魂与 Everything 双向交换通过，已核对重复提交、隔离、更正、重新授权、解除和删除。")
    asyncio.run(read_only_search(db, saved["id"]))
    print("独立的只读 MCP 客户端检索到了同一条群友笔记。")
