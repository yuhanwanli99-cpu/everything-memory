"""Run the cross-app rehearsal in isolation, using only local synthetic fixtures."""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "integrations" / "longhun-next"


def test_group_bridge(tmp_path, monkeypatch):
    """Run the production plugin and background worker against an isolated, ephemeral Web API."""
    import uvicorn

    from everything import webapp
    from everything.generator import Model
    from everything.memory import Memory

    class FakeSelector:
        name = "fixture-selector"
        local = True

        def __init__(self):
            self.calls = []

        def status(self):
            return {"local": True, "ready": True, "model": self.name}

        def complete(self, messages, *, schema, max_tokens, temperature):
            # Return an index into the real worker's passages. Skip both mention questions.
            assert schema["required"] == ["index"] and temperature == 0
            choices = json.loads(messages[-1]["content"])
            self.calls.append(tuple(choices.values()))
            index = next((int(k) for k, text in choices.items() if text.startswith("观星社周六")), 0)
            return json.dumps({"index": index})

    node = shutil.which("node")
    assert node, "需要安装 Node.js 24 或更新版本"
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_RECOVERED", raising=False)
    monkeypatch.setattr(webapp, "hosted", lambda: True)
    marker = secrets.token_hex(16)
    memory = Memory(tmp_path / "groups.sqlite3")
    memory.capture(marker)
    memory.capture("观星社私人资料，仅供网页本人查看。")
    selector = FakeSelector()
    app = webapp.create_app(memory, model=Model("", ""), summary_model=selector, qq=None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        assert port not in (18428, 18429)
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            result = subprocess.run(
                [node, "integrations/verify-groups.mjs", str(port), marker],
                cwd=ROOT,
                capture_output=True,
                encoding="utf-8",
                timeout=45,
                check=False,
            )
            assert result.returncode == 0, result.stderr
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
    assert len(selector.calls) == 4 and memory.count() == 2
    with memory._db() as db:
        assert not db.execute("SELECT 1 FROM group_summary_queue").fetchone()
        assert db.execute("SELECT COUNT(*) FROM forgotten_group_events").fetchone()[0] == 4
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    print("龙魂群聊回归通过。已核对本地后台摘录、成员隔离、定向召回、暂停、清除和重放保护。")


def main():
    node = shutil.which("node")
    if (
        not node
        or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 24
    ):
        print("需要已安装的 Node.js 24 或更高版本。")
        return 1
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="longhun-rehearsal-", dir=work) as temp:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
        }
        env.update(TEMP=temp, TMP=temp, TMPDIR=temp, HOME=temp, USERPROFILE=temp, PYTHONUTF8="1")
        print("正在使用模拟账号、临时数据库和随机本机端口自检。", flush=True)
        commands = (
            ([node, "scripts/release-check.mjs"], PLUGIN),
            (
                [
                    node,
                    "--test",
                    "--test-name-pattern",
                    "Everything|group intake|group recall",
                    "test/everything-memory.test.js",
                    "test/settings.test.js",
                    "test/connection.test.js",
                ],
                PLUGIN,
            ),
            (
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    "-m",
                    "pytest",
                    "-p",
                    "no:cacheprovider",
                    "-qs",
                    "--tb=short",
                    "--basetemp=" + str(Path(temp) / "pytest"),
                    "tests/test_longhun_exchange.py",
                    "integrations/check_longhun.py",
                ],
                ROOT,
            ),
        )
        for args, cwd in commands:
            result = subprocess.run(args, cwd=cwd, env=env, check=False)
            if result.returncode:
                print("自检未通过。请核对上方结果，未对真实 QQ 或个人库发起联调。")
                return result.returncode
    print("离线自检通过。真实 QQ 的收发、持续运行及素材授权仍需单独验收。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
