"""One authenticated, outbound QQ WebSocket. No public callback or local listener."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import sys
from dataclasses import dataclass

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from .qq_reply import QQReplyError

# QQ bundles friend and group events. The optional group sink has no reply path.
C2C_INTENT = 1 << 25
TERMINAL = {4001, 4002, 4010, 4011, 4012, 4013, 4014, 4914, 4915}
# Uvicorn can re-enable registered loggers when it applies dictConfig after
# QQService is imported. Keep the WebSocket logger outside that registry.
NO_LOG = logging.Logger("everything.qq.ws")  # noqa: LOG001 - intentionally unregistered
NO_LOG.disabled = True


class DirectConnection(connect):
    def process_redirect(self, exc):
        # The API returned an allowlisted gateway. Never identify at a redirect target.
        return exc


@dataclass(repr=False)
class Session:
    session_id: str = ""
    seq: int | None = None
    bot_name: str = ""

    def clear(self):
        self.session_id, self.seq, self.bot_name = "", None, ""

    def identify(self, token):
        auth = {"token": "QQBot " + token}
        if self.session_id and self.seq is not None:
            return {"op": 6, "d": {**auth, "session_id": self.session_id, "seq": self.seq}}
        return {
            "op": 2,
            "d": {
                **auth,
                "shard": [0, 1],
                "intents": C2C_INTENT,
                "properties": {"$os": sys.platform, "$device": "Everything", "$browser": "Everything"},
            },
        }


class Halt(Exception):
    """No retry until the owner resolves the condition."""


async def listen(ws, token: str, session: Session, ready, receive, observe=None, group_sink=None):
    hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
    if (
        not isinstance(hello, dict)
        or type(hello.get("op")) is not int
        or hello.get("op") != 10
        or not isinstance(hello.get("d"), dict)
    ):
        raise ValueError
    period = hello["d"].get("heartbeat_interval")
    if type(period) is not int or not 1000 <= period <= 300_000:
        raise ValueError
    period /= 1000
    auth = session.identify(token)
    resuming = auth["op"] == 6
    await ws.send(json.dumps(auth))
    now = asyncio.get_running_loop().time
    next_beat = now() + period
    auth_deadline = now() + 30
    waiting_ack = online = False
    while True:
        deadline = next_beat if online else min(next_beat, auth_deadline)
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(0, deadline - now()))
        except TimeoutError:
            if (not online and now() >= auth_deadline) or waiting_ack:
                raise
            await ws.send(json.dumps({"op": 1, "d": session.seq}))
            waiting_ack = True
            next_beat = now() + period
            continue
        event = json.loads(raw)
        if not isinstance(event, dict) or type(event.get("op")) is not int:
            continue
        op, data = event["op"], event.get("d")
        if observe and op in (0, 11):
            category = event.get("t")
            if category not in (
                "C2C_MESSAGE_CREATE",
                "DIRECT_MESSAGE_CREATE",
                "READY",
                "RESUMED",
                "GROUP_AT_MESSAGE_CREATE",
            ):
                category = "other"
            observe("heartbeat" if op == 11 else category)
        if op == 1:
            await ws.send(json.dumps({"op": 1, "d": session.seq}))
        elif op == 11:
            waiting_ack = False
        elif op == 7:
            return
        elif op == 9:
            session.clear()
            if not resuming:
                raise Halt("QQ 未允许建立会话，请检查机器人状态和单聊权限。")
            return
        elif op == 0:
            name = event.get("t")
            if name == "READY":
                if (
                    not isinstance(data, dict)
                    or not isinstance(data.get("session_id"), str)
                    or not data["session_id"]
                ):
                    raise ValueError
                session.session_id = data["session_id"]
                user = data.get("user")
                nick = user.get("username") if isinstance(user, dict) else ""
                session.bot_name = nick[:64] if isinstance(nick, str) and nick.isprintable() else ""
                online = True
                ready(session.bot_name)
            elif name == "RESUMED" and resuming:
                online = True
                ready(session.bot_name)
            elif name == "C2C_MESSAGE_CREATE" and (online or resuming):
                # On resume, QQ replays missed events before sending RESUMED.
                receive(event)
            elif name == "GROUP_AT_MESSAGE_CREATE" and (online or resuming) and group_sink:
                await group_sink(event)
            if type(event.get("s")) is int:
                session.seq = event["s"]


async def gateway(
    client, ready, receive, report, *, dial=DirectConnection, observe=None, group_sink=None
):
    session = Session()
    failures = 0
    while True:
        started = asyncio.get_running_loop().time()
        try:
            url, token = await asyncio.to_thread(client.gateway)
            async with dial(
                url,
                proxy=None,
                compression=None,
                open_timeout=12,
                close_timeout=3,
                ping_interval=None,
                max_size=256 * 1024,
                logger=NO_LOG,
            ) as ws:
                await listen(ws, token, session, ready, receive, observe, group_sink)
        except Halt as exc:
            report("error", str(exc))
            return
        except QQReplyError as exc:
            if exc.code not in ("network", "server_error", "rate_limited"):
                report("error", str(exc))
                return
        except InvalidStatus as exc:
            code = exc.response.status_code
            if 300 <= code < 400 or code in (401, 403, 404):
                report("error", f"QQ 握手被拒绝（HTTP {code}），请检查机器人和网关配置。")
                return
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else 0
            if code in TERMINAL:
                report("error", f"QQ 网关拒绝连接（{code}），请核对机器人状态和单聊权限。")
                return
            if code in (4006, 4007) or 4900 <= code <= 4913:
                session.clear()
        except (OSError, WebSocketException, ValueError, RecursionError):
            pass
        if asyncio.get_running_loop().time() - started > 90:
            failures = 0
        failures += 1
        if failures > 2:
            session.clear()
        report("offline", "QQ 连接中断，正在自动重连。")
        await asyncio.sleep(min(60, 2 ** min(6, failures)) + random.random())
