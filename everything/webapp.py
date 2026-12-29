"""Small loopback-only web interface to the personal memory tools."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from threading import Lock
from time import monotonic

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import (
    care,
    companion,
    group_policy,
    group_summary,
    ha_guard,
    history_sync,
    identity,
    longterm,
    secondary_auth,
    topics,
)
from .answer import ask
from .chat import Chat, sensitive
from .deployment import MCP_ARGS, hosted
from .generator import Model, ModelError
from .operations import overview
from .plugins import Plugins
from .runtime import DEFAULT_DB, ROOT
from .samples import EXAMPLES


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Question(Payload):
    query: str = Field(min_length=1, max_length=1024)
    save: bool = False


class Create(Payload):
    text: str
    kind: str = "note"
    actor: str = "owner"
    source: str = "手动记录"
    external_id: str | None = None


class Change(Payload):
    text: str
    expected_version: int
    reason: str = "更正"
    kind: str | None = None


class Result(Payload):
    text: str
    relation: str
    actor: str = "owner"
    source: str = "实际反馈"
    external_id: str | None = None
    expected_version: int | None = None


class Forget(Payload):
    confirm: bool = False
    expected_ids: list[int] | None = None
    expected_versions: list[int] | None = None


class DeleteChat(Forget):
    expected_count: int | None = Field(default=None, ge=1)


class Send(Payload):
    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=3000)
    remember: bool = True


class Interactive(Send):
    use_go: bool = False


class PluginVersion(Payload):
    expected_version: int = Field(ge=1)


class PluginPreview(Payload):
    argument: str = Field(default="", max_length=500)


def client_configs(db_path: Path, vectors: bool = True) -> dict:
    executable = str(Path(sys.executable).absolute())
    args = [str(ROOT / "everything_mcp.py"), "--read-only", "--db", str(db_path.resolve())]
    if hosted() and (client := os.getenv("EVERYTHING_HA_CLIENT_ROOT")):
        root = PureWindowsPath(client)
        executable = str(root / ".venv/Scripts/python.exe")
        args = ["-B", str(root / "deploy/ha_client.py")]
    elif hosted():
        executable, args = "ssh.exe", list(MCP_ARGS)
    elif not vectors:
        args.append("--no-vector")
    opencode = {"type": "local", "command": [executable, *args]}
    codex = (
        "[mcp_servers.everything]\n"
        + "command = "
        + json.dumps(executable, ensure_ascii=False)
        + "\nargs = "
        + json.dumps(args, ensure_ascii=False)
        + ("\nstartup_timeout_sec = 45\n" if hosted() else "\nstartup_timeout_sec = 30\n")
    )
    return {
        "mcp": {"mcpServers": {"everything": {"command": executable, "args": args}}},
        "opencode": {"mcp": {"servers": {"everything": opencode}}},
        "opencode_v1": {"mcp": {"everything": opencode}},
        "codex": codex,
    }


def error(message, code=400):
    return JSONResponse({"detail": message}, status_code=code)


def _longhun_note(memory, rid):
    """Only the current explicitly shareable note may reach the desktop plugin."""
    data = memory.review(rid)
    row = data["record"]
    if (
        not row["is_current"]
        or row["actor"] != "owner"
        or row["kind"] != "note"
        or row["source"] != "龙魂共享"
        or len(row["text"].encode("utf-16-le")) > 1200
        or sensitive(row["text"])
        or data["contradicts"]
        or data["uncertain"]
    ):
        raise KeyError(rid)
    fields = ("id", "version", "is_current", "actor", "kind", "source", "text")
    return {"record": {k: row[k] for k in fields}, "contradicts": [], "uncertain": []}


def create_app(memory, model=None, *, summary_model=None, qq=None):
    path = Path(memory.path).resolve()
    demo = path == DEFAULT_DB.resolve()
    model = model or Model.configured()
    chat = Chat(memory, model, summary_model)
    plugins = Plugins(memory)
    evidence_only = Model("", "")
    probe_lock = Lock()

    @asynccontextmanager
    async def lifespan(app):
        chat.start()
        try:
            if qq is not None:
                qq.start(chat)
            yield
        finally:
            if qq is not None:
                await qq.close()
            await asyncio.to_thread(chat.close)

    def handle(action, method, rid, params, body):
        if action == "history":
            return (
                history_sync.overview(memory) if method == "GET" else history_sync.change(memory, body)
            )
        if action == "history_ingest":
            return history_sync.dispatch(chat, body)
        if action == "secondary":
            return (
                secondary_auth.status(memory) if method == "GET" else secondary_auth.change(memory, body)
            )
        if action == "secondary_chat":
            return secondary_auth.prepare(chat, body)
        if action == "secondary_delivery":
            return {"current": secondary_auth.current(memory, body)}
        if action == "topics":
            if method == "POST":
                return topics.change(chat, body)
            return topics.overview(
                memory,
                chat.summary_model,
                query=params.get("q", ""),
                kind=params.get("kind", "all"),
                before=params.get("before"),
            )
        if action == "topic_detail":
            return topics.detail(memory, rid)
        if action == "topic_source":
            return topics.original(memory, rid)
        if action in ("topic_originals", "topic_by_source"):
            if set(params) - {"q", "before"} or len(params.multi_items()) != len(params):
                raise ValueError("原文筛选参数无效。")
            if action == "topic_by_source":
                if not re.fullmatch(r"[1-9][0-9]{0,18}", rid):
                    raise ValueError("原文编号无效。")
                return topics.by_source(
                    memory, int(rid), query=params.get("q", ""), before=params.get("before")
                )
            return topics.originals(memory, query=params.get("q", ""), before=params.get("before"))
        if action == "layers":
            account = group_policy.account_for(getattr(qq, "bot", None))
            if method == "GET":
                return {
                    **longterm.overview(memory, query=params.get("q", "")),
                    **group_policy.overview(memory, account),
                }
            result = group_policy.change(memory, account, body)
            if body.get("action") == "retry":
                chat.wake.set()
            return result
        if action in {"group_ingest", "group_recall"}:
            reserved = group_policy.account_for(getattr(qq, "bot", None))
            if reserved and isinstance(body, dict) and body.get("account") == reserved:
                if action == "group_recall":
                    return {"context": ""}
                raise ValueError("官方群消息仅由 QQ 网关收取。")
        if action == "group_ingest":
            result = group_summary.ingest(memory, body)
            if result["status"] == "pending":
                chat.wake.set()
            return result
        if action == "group_recall":
            return group_policy.recall(memory, body)
        if action == "probe":
            if body != {}:
                raise ValueError("连接自测不接受外部命令或参数。")
            if not probe_lock.acquire(blocking=False):
                raise ValueError("自测正在运行。")
            try:
                from examples.mcp_client import demo as probe

                start = monotonic()
                verified = asyncio.run(probe())
                return {
                    "seconds": round(monotonic() - start, 1),
                    "claim": verified["record"]["text"],
                    "counter": verified["contradicts"][0]["text"],
                }
            except Exception as exc:
                raise ValueError(
                    "本机 MCP 自测失败，请在项目目录运行 examples/mcp_client.py 查看详情。"
                ) from exc
            finally:
                probe_lock.release()
        if action == "companion":
            return companion.read(memory, qq, params)
        if action == "identity":
            return identity.status(memory)
        if action == "companion_change":
            return companion.change(memory, rid, body)
        if action == "operations":
            return overview(memory)
        if action == "status":
            info = chat.status()
            return {
                "app": "everything-memory",
                "deployment": (
                    {
                        "kind": "vps",
                        "mcp_transport": "ssh",
                        "mcp_alias": "everything-mcp",
                        **({"role": "recovered"} if os.getenv("EVERYTHING_RECOVERED") == "1" else {}),
                    }
                    if hosted()
                    else {"kind": "local"}
                ),
                "demo": demo,
                "db": str(path),
                "chat": info,
                "count": memory.count(),
                "care_due": care.count(memory),
                "encoder": "中文语义 + 关键词" if memory.encoder else "关键词检索",
                "generator": "本地证据摘录",
                "examples": EXAMPLES if demo else [],
                **client_configs(path, memory.encoder is not None),
            }
        if action == "ask":
            question = Question.model_validate(body)
            if sensitive(question.query):
                raise ValueError("疑似包含凭据，未发送、未保存。请先移除敏感信息。")
            return ask(memory, **question.model_dump(), model=evidence_only)
        if action == "chats":
            return {"items": chat.store.threads()}
        if action == "thread":
            return chat.store.get(rid)
        if action == "plugins":
            if method == "POST":
                return plugins.create(body)
            return {"items": plugins.list()}
        if action == "plugin":
            if not isinstance(body, dict) or "expected_version" not in body:
                raise ValueError("请先读取查询版本。")
            version = body.pop("expected_version")
            return plugins.update(rid, version, body)
        if action == "plugin_delete":
            return plugins.delete(rid, **PluginVersion.model_validate(body).model_dump())
        if action == "plugin_preview":
            return plugins.preview(rid, **PluginPreview.model_validate(body).model_dump())
        if action == "chat":
            message = Interactive.model_validate(body)
            if message.use_go != chat.cloud:
                raise ValueError("聊天模型已切换。请刷新页面，确认消息的发送范围后再发送。")
            return chat.send(**message.model_dump(exclude={"use_go"}))
        if action == "ingest":
            return chat.ingest(**Send.model_validate(body).model_dump())
        if action == "retry":
            if body != {}:
                raise ValueError("重新提炼不接受额外参数。")
            return chat.retry(rid)
        if action == "delete_chat":
            cmd = DeleteChat.model_validate(body)
            if cmd.confirm and (
                cmd.expected_ids is None or cmd.expected_count is None or cmd.expected_versions is None
            ):
                raise ValueError("请先预览聊天轮次和对应的记忆。")
            return chat.store.forget(rid, **cmd.model_dump())
        if action == "memories":
            if method == "POST":
                return memory.capture(**Create.model_validate(body).model_dump())
            try:
                limit = int(params.get("limit", 100))
                offset = int(params.get("offset", 0))
            except ValueError:
                raise ValueError("分页参数需要使用整数。") from None
            if not 1 <= limit <= 100 or not 0 <= offset < 2**63:
                raise ValueError("分页参数超出范围。")
            query = params.get("q", "").strip()
            kind = params.get("kind") or None
            if query:
                return memory.search_page(query, limit=limit, offset=offset, kind=kind)
            return {
                "items": memory.list_records(limit=limit, offset=offset, kind=kind),
                "total": memory.count(kind=kind),
            }
        if action == "detail":
            if method == "PATCH":
                return memory.revise(rid, **Change.model_validate(body).model_dump())
            if params.get("projection") == "longhun":
                return _longhun_note(memory, rid)
            return memory.review(rid, full=True)
        if action == "outcomes":
            return memory.outcome(rid, **Result.model_validate(body).model_dump())
        if action == "forget":
            cmd = Forget.model_validate(body)
            if cmd.confirm and (not cmd.expected_ids or not cmd.expected_versions):
                raise ValueError("请先预览需要删除的记忆和反馈。")
            return memory.forget(rid, **cmd.model_dump())
        raise KeyError

    async def api(request: Request, action: str):
        try:
            body = None
            if request.method in {"POST", "PATCH"}:
                if (
                    request.headers.get("content-type", "").split(";")[0].strip().lower()
                    != "application/json"
                ):
                    return error("接口只接受 JSON。", 415)
                payload = bytearray()
                async for data in request.stream():
                    if len(payload) + len(data) > 800_000:
                        return error("单次内容过长，请分段保存。", 413)
                    payload.extend(data)
                if action in (
                    "secondary_chat",
                    "secondary_delivery",
                    "history_ingest",
                ) and not secondary_auth.authorized(request.headers, payload):
                    return error("小号通道未授权。", 403)
                body = json.loads(payload)
            if action == "qq_pairing":
                if body != {} or qq is None:
                    return error("请在本机个人库使用 QQ 配对功能。")
                return JSONResponse(qq.pairing())
            result = await run_in_threadpool(
                handle,
                action,
                request.method,
                request.path_params.get("id"),
                request.query_params,
                body,
            )
            if action == "status":
                if ha := ha_guard.health():
                    result["deployment"]["ha"] = ha
                result["qq"] = (
                    qq.status()
                    if qq is not None
                    else {
                        "state": "unconfigured",
                        "paired": False,
                        "mode": "chat",
                        "detail": "仅默认端口的个人库支持 QQ 私聊。请运行 Personal.cmd。",
                    }
                )
            headers = {}
            synced = True
            if (
                ha_guard.primary()
                and request.method in {"POST", "PATCH"}
                and action
                not in {"probe", "qq_pairing", "plugin_preview", "group_recall", "secondary_delivery"}
                and (action != "history_ingest" or body.get("mode") == "page")
                and (action != "ask" or result.get("saved_id") is not None)
            ):
                synced = await run_in_threadpool(ha_guard.confirmed)
                headers["X-Everything-Replica"] = "confirmed" if synced else "pending"
            if action == "secondary_chat":
                result, ticket = await run_in_threadpool(
                    secondary_auth.finish, memory, body, result, synced
                )
                if ticket:
                    headers["X-Eqq-Delivery"] = ticket
            if action in ("secondary_chat", "history_ingest") and not ha_guard.permitted(2):
                return error("当前节点暂不可用。", 503)
            return JSONResponse(result, headers=headers)
        except (json.JSONDecodeError, ValidationError, UnicodeError, RecursionError):
            return error("输入格式有误，请核对必填项和文本长度。", 422)
        except KeyError:
            if action.startswith("plugin"):
                return error("查询不存在，可能已被其他客户端删除。", 404)
            return error("记录不存在，可能已被其他客户端删除。", 404)
        except ModelError as exc:
            return error(str(exc), 503)
        except ValueError as exc:
            return error(str(exc), 409 if "冲突" in str(exc) or "已变化" in str(exc) else 400)
        except sqlite3.Error:
            return error("本地记忆库暂时不可用，请稍后再试。", 503)

    def route(name, endpoint, methods):
        async def handler(request):
            return await api(request, name)

        return Route("/api/" + endpoint, handler, methods=methods, name=name)

    app = Starlette(
        lifespan=lifespan,
        routes=[
            route("status", "status", ["GET"]),
            route("layers", "layers", ["GET", "POST"]),
            route("secondary", "secondary", ["GET", "POST"]),
            route("secondary_chat", "secondary/chat", ["POST"]),
            route("secondary_delivery", "secondary/delivery", ["POST"]),
            route("history", "history", ["GET", "POST"]),
            route("history_ingest", "secondary/history", ["POST"]),
            route("topics", "topics", ["GET", "POST"]),
            route("topic_originals", "topics/originals", ["GET"]),
            route("topic_by_source", "topics/originals/by-source/{id:str}", ["GET"]),
            route("topic_source", "topics/source/{id:int}", ["GET"]),
            route("topic_detail", "topics/{id:int}", ["GET"]),
            route("group_ingest", "longhun/ingest", ["POST"]),
            route("group_recall", "longhun/recall", ["POST"]),
            route("operations", "operations", ["GET"]),
            route("companion", "companion", ["GET"]),
            route("identity", "companion/identity", ["GET"]),
            route("companion_change", "companion/{id:path}", ["POST"]),
            route("qq_pairing", "qq/pairing", ["POST"]),
            route("plugins", "plugins", ["GET", "POST"]),
            route("plugin", "plugins/{id:str}", ["PATCH"]),
            route("plugin_preview", "plugins/{id:str}/preview", ["POST"]),
            route("plugin_delete", "plugins/{id:str}/delete", ["POST"]),
            route("chats", "chats", ["GET"]),
            route("thread", "chats/{id:str}", ["GET"]),
            route("delete_chat", "chats/{id:str}/forget", ["POST"]),
            route("chat", "chat", ["POST"]),
            route("ingest", "ingest", ["POST"]),
            route("retry", "turns/{id:int}/retry", ["POST"]),
            route("probe", "mcp-check", ["POST"]),
            route("ask", "ask", ["POST"]),
            route("memories", "memories", ["GET", "POST"]),
            route("detail", "memories/{id:int}", ["GET", "PATCH"]),
            route("outcomes", "memories/{id:int}/outcomes", ["POST"]),
            route("forget", "memories/{id:int}/forget", ["POST"]),
            Mount("/", app=StaticFiles(directory=ROOT / "web", html=True)),
        ],
    )
    return LocalOnly(app)


class LocalOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Request(scope).headers
        host = headers.get("host", "").lower()
        origin = headers.get("origin")
        if (
            not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", host)
            or (origin and origin != "http://" + host)
            or (scope["path"].startswith("/api/") and headers.get("sec-fetch-site") == "cross-site")
        ):
            return await error("只接受本机同源请求。", 403)(scope, receive, send)

        async def secure_send(event):
            if event["type"] == "http.response.start":
                event["headers"].extend(
                    [
                        (b"cache-control", b"no-store"),
                        (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                        (
                            b"content-security-policy",
                            (
                                b"default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                b"object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
                            ),
                        ),
                    ]
                )
            await send(event)

        await self.app(scope, receive, secure_send)
