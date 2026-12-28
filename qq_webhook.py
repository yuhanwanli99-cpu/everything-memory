"""Local-only, receive-only QQ callback. Never logs in or calls QQ APIs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from getpass import getpass
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
import uvicorn
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from everything.runtime import PERSONAL_DB
from examples.chat_to_mcp import local_url
from examples.qq_chat import ingest
from examples.qq_official import APP_ID, OPEN_ID, private_message

ACK = {"op": 12, "d": 0}
LIMIT = 128 * 1024


def signing_key(secret: str):
    # QQ's published seed derivation for the callback handshake and verification.
    if not re.fullmatch(r"[!-~]{8,256}", secret):
        raise ValueError("需要有效的机器人 AppSecret。")
    return Ed25519PrivateKey.from_private_bytes((secret.encode("ascii") * 4)[:32])


def fresh(value) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch("[0-9]{10}", value) is not None
        and abs(time.time() - int(value)) <= 300
    )


class Inbox:
    """Persist only filtered owner text and opaque IDs before acknowledging receipt."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS pending(
                id INTEGER PRIMARY KEY, bot TEXT NOT NULL, message TEXT NOT NULL,
                request_id TEXT UNIQUE NOT NULL)""")

    def put(self, message):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM pending WHERE request_id=?", (message[2],)).fetchone():
                return
            if db.execute("SELECT count(*) FROM pending").fetchone()[0] >= 256:
                raise BufferError
            db.execute("INSERT INTO pending(bot,message,request_id) VALUES(?,?,?)", message)

    def next(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT bot,message,request_id FROM pending ORDER BY id LIMIT 1"
            ).fetchone()

    def discard(self, request_id):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM pending WHERE request_id=?", (request_id,))


def deliver(web, db, threads, inbox):
    """Queue for local summarization only. Keep pending events if the summarizer is down."""
    msg = inbox.next()
    if not msg:
        return False
    try:
        result = ingest(web, db, threads, msg)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in {400, 422}:
            raise
        # A deleted request, credential paste or invalid text must not block later turns.
        print("已丢弃无法接收的私聊事件。", flush=True)
    else:
        if result["status"] != "ok":
            return False
    inbox.discard(msg[2])
    return True


def create_callback(app_id, owner, secret, db, *, url="http://127.0.0.1:18428", worker=True):
    if not APP_ID.fullmatch(app_id) or not OPEN_ID.fullmatch(owner):
        raise ValueError("请在本机配置机器人 AppID 和本人的 OpenID。")
    if str(db).startswith(("\\\\", "//")):
        raise ValueError("只支持本机数据库。")
    db = Path(db).resolve()
    if not db.is_file():
        raise ValueError("请先启动目标知识库。")
    url = local_url(url)
    key = signing_key(secret)
    public = key.public_key()
    scope = uuid5(NAMESPACE_URL, f"qq-inbox:{app_id}:{owner}").hex
    inbox = Inbox(db.with_name(f"{db.name}.{scope}.qq-inbox.sqlite3"))
    wake = asyncio.Event()
    stop = asyncio.Event()

    async def consume():
        threads = {}
        with httpx.Client(base_url=url, trust_env=False, follow_redirects=False, timeout=180) as web:
            while not stop.is_set():
                wake.clear()
                try:
                    if await asyncio.to_thread(deliver, web, db, threads, inbox):
                        continue
                except (httpx.HTTPError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
                    pass  # Retry locally without logging request data or HTTP errors.
                try:
                    await asyncio.wait_for(wake.wait(), timeout=10)
                except TimeoutError:
                    pass

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(consume()) if worker else None
        try:
            yield
        finally:
            stop.set()
            wake.set()
            if task:
                await task

    async def callback(request: Request):
        if request.headers.getlist("x-bot-appid") != [app_id]:
            return Response(status_code=403)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return Response(status_code=415)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > LIMIT:
                return Response(status_code=413)
            raw.extend(chunk)
        try:
            envelope = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            return Response(status_code=400)
        if not isinstance(envelope, dict) or type(envelope.get("op")) is not int:
            return Response(status_code=400)
        if envelope["op"] == 13:
            # This challenge contains no message. It must never reach the memory store.
            d = envelope.get("d")
            if not isinstance(d, dict) or not fresh(d.get("event_ts")):
                return Response(status_code=403)
            plain = d.get("plain_token")
            if not isinstance(plain, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", plain):
                return Response(status_code=400)
            signed = key.sign((d["event_ts"] + plain).encode("ascii"))
            return JSONResponse({"plain_token": plain, "signature": signed.hex()})

        stamps = request.headers.getlist("x-signature-timestamp")
        signatures = request.headers.getlist("x-signature-ed25519")
        if (
            len(stamps) != 1
            or not fresh(stamps[0])
            or len(signatures) != 1
            or not re.fullmatch(r"[a-fA-F0-9]{128}", signatures[0])
        ):
            return Response(status_code=403)
        try:
            public.verify(bytes.fromhex(signatures[0]), stamps[0].encode("ascii") + bytes(raw))
        except InvalidSignature:
            return Response(status_code=403)
        if envelope["op"] == 0:
            verified = {**envelope, "gateway_verified": True, "app_id": app_id}
            message = private_message(verified, owner, app_id)
            if message:
                try:
                    await asyncio.to_thread(inbox.put, message)
                except (BufferError, sqlite3.Error):
                    return Response(status_code=503)
                wake.set()
        return JSONResponse(ACK)

    app = Starlette(routes=[Route("/qq/events", callback, methods=["POST"])], lifespan=lifespan)
    app.state.inbox = inbox
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅接收本机转发的 QQ 官方机器人回调")
    parser.add_argument("--db", type=Path, default=PERSONAL_DB)
    parser.add_argument("--url", type=local_url, default="http://127.0.0.1:18428")
    parser.add_argument("--port", type=int, default=18439)
    args = parser.parse_args()
    app_id = os.getenv("QQ_BOT_APP_ID", "").strip()
    owner = os.getenv("QQ_OWNER_OPENID", "").strip()
    if not app_id or not owner:
        parser.error("请先设置 QQ_BOT_APP_ID 和 QQ_OWNER_OPENID。")
    try:
        app = create_callback(
            app_id,
            owner,
            os.environ.pop("QQ_BOT_APP_SECRET", "") or getpass("AppSecret: "),
            args.db,
            url=args.url,
        )
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False, ws="none")
