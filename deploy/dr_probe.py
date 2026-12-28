"""Run from the isolated Linux restore root with python -B -X utf8 -m deploy.dr_probe."""

from __future__ import annotations

import asyncio
import importlib
import json
import math
import os
import platform
import sqlite3
import sys
import tempfile
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "我决定从下周开始，每周六早晨去青松公园练习羽毛球。"
QUERY = "我每周六在青松公园练习什么运动？"
REQUEST = "synthetic-dr-probe"


class InvalidProbe(Exception):
    """The expected application invariant was not met."""


def require(condition):
    if not condition:
        raise InvalidProbe()


def _check_root():
    require(sys.platform == "linux" and platform.machine() == "x86_64")
    require(Path.cwd().resolve() == ROOT)
    # Never allow local_chat to select a configured endpoint instead of our own process.
    require(not os.getenv("EVERYTHING_CHAT_URL", "").strip())


def _summary(memory, model):
    from everything.chat import Chat
    from everything.generator import Model

    # Process exactly one synthetic job in a brand-new store. Never start a worker on the restore.
    require(memory.count() == 0)

    class MeasuredSummary:
        local = True
        status = model.status

        def complete(self, *args, **kwargs):
            raw = model.complete(*args, **kwargs)
            # The application's extractive fallback can mask a broken model in a drill.
            require("羽毛球" in json.loads(raw).get("summary", ""))
            return raw

    chat = Chat(memory, Model("", ""), summary_model=MeasuredSummary())
    chat.ingest(MESSAGE, REQUEST)
    require(chat.work_once())
    turn = chat.store.by_request(REQUEST)
    require(turn["summary_status"] == "done" and turn["quote"] == MESSAGE)
    require("羽毛球" in turn["summary"])
    record = memory.get(turn["memory_id"])
    require(record["conversation"]["quote"] == MESSAGE and turn["summary"] in record["text"])
    return record["id"]


def _vectors(memory, key):
    from everything.encoder import LocalEncoder

    require(memory.encoder.name == LocalEncoder.name)
    hits = memory.search(QUERY)
    require(
        any(
            hit["id"] == key
            and hit["semantic_score"] is not None
            and math.isfinite(hit["semantic_score"])
            for hit in hits
        )
    )


async def _plugins(client, memory, key):
    # Only the one-row synthetic database may be queried. A separate read-only
    # connection detects even writes which restore the original row count.
    path = Path(memory.path).resolve()
    require(path.name == "synthetic.sqlite3" and memory.count() == 1)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as observer:
        before = observer.execute("PRAGMA data_version").fetchone()
        catalog = await client.get("/api/plugins")
        require(catalog.status_code == 200)
        items = catalog.json()["items"]
        require(len(items) == 4 and {p["id"] for p in items} == {"plans", "recent", "search", "pending"})
        require(
            all(p["builtin"] is True and not {"command", "web", "qq"}.intersection(p) for p in items)
        )
        response = await client.post("/api/plugins/search/preview", json={"argument": "羽毛球"})
        require(response.status_code == 200)
        result = response.json()
        refs = result["refs"]
        require(
            len(refs) == 1
            and refs[0]["id"] == key
            and refs[0]["text"] == MESSAGE
            and MESSAGE in result["answer"]
        )
        require(observer.execute("PRAGMA data_version").fetchone() == before)


async def _extensions(client, page, memory, key):
    # Older format-1 bundles predate both the workspace and saved queries.
    # A referenced file must still be fetched even if it is missing on disk.
    plugin_ui = b'id="plugin-grid"' in page
    if plugin_ui:
        require(b"/workspace.js" in page and b"/workspace.css" in page)
    for name, marker in (
        ("workspace.js", b"window.workspace"),
        ("workspace.css", b".plugin-card"),
        ("scene.svg", b"<svg"),
    ):
        url = "/" + name
        linked = url.encode("ascii") in page
        if linked or (ROOT / "web" / name).is_file():
            require(linked)
            asset = await client.get(url)
            require(asset.status_code == 200 and marker in asset.content)
    if plugin_ui or (ROOT / "everything/plugins.py").is_file():
        await _plugins(client, memory, key)
    if b'id="companion"' in page or (ROOT / "everything/companion.py").is_file():
        # Only the synthetic drill may create data. Verify the complete read path
        # without enabling delivery or touching the actual recovered identity.
        require(b'id="companion"' in page)
        response = await client.get("/api/companion")
        require(response.status_code == 200)
        data = response.json()
        require(data["identity"]["thread_id"] is None and not data["care"]["qq_push"])
        require(len(data["people"]) == 1 and data["people"][0]["id"] == 0 and not data["relations"])
        require(not data["care"]["items"])
        require((await client.get("/api/companion/identity")).json() == data["identity"])


async def _web(memory, model, key):
    import httpx

    from everything.generator import Model
    from everything.webapp import create_app

    app = create_app(memory, model=Model("", ""), summary_model=model, qq=None)
    # ASGITransport exercises routing and HTTP serialization without a listener or a QQ lifecycle.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False
    ) as client:
        response = await client.get("/api/status")
        response.raise_for_status()
        status = response.json()
        require(status["app"] == "everything-memory" and not status["demo"] and status["count"] == 1)
        require(status["chat"]["summary_ready"] and status["chat"]["summary_local"])
        require(status["chat"]["summary_model"] == model.name)
        require(status["qq"]["state"] == "unconfigured")
        home = await client.get("/")
        require(home.status_code == 200 and b'id="chat-composer"' in home.content)
        for url, marker in (
            ("/app.js", b"chat-composer"),
            ("/style.css", b".chat-turn"),
            ("/brand.svg", b"<svg"),
        ):
            asset = await client.get(url)
            require(asset.status_code == 200 and marker in asset.content)
        await _extensions(client, home.content, memory, key)


def probe():
    step = "environment"
    try:
        _check_root()
        if expected := os.getenv("EVERYTHING_VERIFY_RUNTIME_ID"):
            step = "runtime"
            from deploy.dr_runtime import runtime_id

            require(runtime_id(ROOT) == expected)
        step = "imports"
        from deploy import check_restored
        from everything import local_model
        from everything.runtime import open_memory

        for name in ("everything.qq_live", "everything.qq_gateway", "everything.go_chat", "uvicorn"):
            importlib.import_module(name)
        if (ROOT / "deploy/ha_host.py").is_file():
            # Import checks the archived controller's dependencies without starting any role.
            importlib.import_module("deploy.ha_host")

        step = "restore"
        restored = check_restored.check(ROOT / "data" / "restored.sqlite3")
        if not restored["ok"]:
            category = restored.get("error")
            if category not in {"source", "snapshot", "indexes", "records", "mcp"}:
                category = "invalid"
            return {"ok": False, "step": step, "error": category}

        step = "bge_load"
        with tempfile.TemporaryDirectory(prefix="everything-dr-") as temp:
            memory = open_memory(Path(temp) / "synthetic.sqlite3")
            require(memory.encoder is not None)
            step = "qwen_load"
            with local_model.local_chat() as model:
                require(model.process is not None and model.device == "CPU" and model.local)
                require(model.name == local_model.NAME and model.status()["ready"])
                require(urlsplit(model.url).hostname == "127.0.0.1")
                step = "summary"
                key = _summary(memory, model)
                step = "bge_search"
                _vectors(memory, key)
                step = "web"
                asyncio.run(_web(memory, model, key))
                step = "cleanup"
        return {
            "ok": True,
            "restored": restored,
            "qwen_ready": True,
            "summary_ready": True,
            "bge_ready": True,
            "web_ready": True,
            "qq_imports": True,
        }
    except Exception as exc:  # noqa: BLE001 - never include provider, filesystem or database details
        return {"ok": False, "step": step, "error": type(exc).__name__}


def main():
    with open(os.devnull, "w") as sink, redirect_stderr(sink), redirect_stdout(sink):
        result = probe()
    print(json.dumps(result, sort_keys=True, separators=(",", ":")), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
