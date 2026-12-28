"""Platform-authorized QQ private chat, integrated into the personal web process."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial

from examples.qq_official import GROUP_FIELDS, OPEN_ID, RICH_FIELDS, private_message

from . import care, group_policy, group_summary, ha_guard, identity
from .chat import sensitive
from .conversations import _request_digest
from .generator import ModelError
from .qq_config import Bot, Settings
from .qq_gateway import gateway
from .qq_reply import TEXT_LIMIT, QQReplyClient, QQReplyError

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
BINDING = re.compile(r"绑定\s*([A-Z2-9]{5})\s*[-‐‑‒–—−]?\s*([A-Z2-9]{5})", re.IGNORECASE)
PAIR_SECONDS = 600
PAIRED = "已绑定你的个人知识库。可以直接发文字聊天了，QQ 和网页共享记忆。"
DIRECT = "机器人已上线，直接发文字私聊即可。"
SCOPE = "未确认的私聊按访客单轮回复。仅在跨端身份中确认的本人可以读写个人记忆。"
UNAVAILABLE = "这次未能完成回复，请稍后重新发问，或在电脑端查看模型状态。"


def iso(stamp=None):
    return datetime.fromtimestamp(time.time() if stamp is None else stamp, UTC).isoformat()


@dataclass(frozen=True, repr=False)
class Incoming:
    mid: str
    stamp: float
    message: tuple[str, str, str] | None  # None is a binding acknowledgement.
    recipient: str = ""


def _parse(event, bot: Bot, reject=lambda _reason: None):
    """Only the authenticated gateway can reach this function."""
    if not isinstance(event, dict) or event.get("op") != 0 or event.get("t") != "C2C_MESSAGE_CREATE":
        return reject("未收到官方单聊事件。")
    if str(event.get("app_id", bot.app_id)) != bot.app_id:
        return reject("事件与当前机器人不匹配。")
    data = event.get("d")
    if not isinstance(data, dict) or not isinstance(data.get("author"), dict):
        return reject("QQ 事件缺少发送人。")
    uid = data["author"].get("user_openid")
    if not isinstance(uid, str) or not OPEN_ID.fullmatch(uid) or uid in (".", ".."):
        return reject("QQ 事件缺少有效的本人标识。")
    if bot.owner and uid != bot.owner:
        return None
    mid, stamp = data.get("id"), data.get("timestamp")
    if not isinstance(mid, str) or not re.fullmatch(r"[!-~]{1,262144}", mid):
        return reject("QQ 消息编号格式异常。")
    if not isinstance(stamp, str):
        return reject("QQ 消息缺少发送时间。")
    try:
        when = datetime.fromisoformat(stamp)
        if not when.tzinfo:
            return reject("QQ 消息时间缺少时区。")
        stamp = when.timestamp()
    except (ValueError, OSError, OverflowError):
        return reject("QQ 消息时间格式异常。")
    now = time.time()
    if not now - 3300 < stamp < now + 60:
        return reject("QQ 消息已超时，请检查电脑时间。")
    # QQ may include empty optional fields on direct messages.
    data = {k: v for k, v in data.items() if not (k in GROUP_FIELDS and v in (None, ""))}
    text = data.get("content")
    if isinstance(text, str):
        data["content"] = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text).strip()
    if not bot.owner and bot.mode == "chat":
        # Pairing is checked by one-time code, timestamp, app and author. No need
        # for the platform's opaque, non-text scene data or reference index.
        data.pop("message_scene", None)
    # Some gateway versions omit the zero enum. The existing adapter additionally
    # rejects attachments, mentions, cards, quotes, non-owner and group payloads.
    verified = {
        **event,
        "app_id": bot.app_id,
        "gateway_verified": True,
        "d": {"message_type": 0, **data},
    }
    message = private_message(verified, uid, bot.app_id)
    if not message:
        if any(data.get(k) not in (None, [], "") for k in RICH_FIELDS):
            return reject("收到带引用或附件的消息，请单独发送纯文字。")
        if data.get("message_type", 0) != 0 or data.get("msg_type", 0) != 0:
            return reject("收到了非普通文字消息，请发送纯文字。")
        if not isinstance(text, str) or not text.strip():
            return reject("未收到文字内容。")
        if GROUP_FIELDS.intersection(data) or GROUP_FIELDS.intersection(data["author"]):
            return reject("消息包含群聊字段，已跳过。")
        if data["author"].get("bot", False) is not False:
            return reject("平台未将发送者标为普通账号。")
        if "message_scene" in data:
            return reject("已收到私聊，但消息场景或内容格式未通过检查。")
        return reject("私聊格式或内容未通过检查。")
    if bot.secret in message[1] or (sensitive(message[1]) and not identity.is_proof(message[1])):
        return reject("疑似凭据，未处理。")
    return uid, Incoming(mid, min(stamp, now), message, uid)


def short_reply(text):
    if not text or sensitive(text):
        return "回复中可能包含敏感信息，请在本机个人库查看。"
    if len(text.encode("utf-16-le")) > TEXT_LIMIT * 2:
        suffix = "\n…回复较长，全文请在本机个人库查看。"
        return (
            text.encode("utf-16-le")[: (TEXT_LIMIT - len(suffix)) * 2].decode("utf-16-le", "ignore")
            + suffix
        )
    return text


class QQService:
    """All public methods run on the web event loop. One serial consumer handles replies."""

    def __init__(self, *, settings=None, client_factory=QQReplyClient, connect=gateway):
        self.settings = settings or Settings()
        self.client_factory = client_factory
        self.connect = connect
        self.bot = None
        self.task = self.connection = self.worker = self.client = None
        self.chat = None
        self.queue = None
        self._reset()

    def _reset(self):
        self.state = "unconfigured"
        self.detail = "运行 QQ.cmd 设置官方机器人，默认直接回复平台允许的私聊。"
        self.bot_name = ""
        self.code = ""
        self.issued = self.deadline = 0
        self.received = self.replied = self.thread_id = ""
        self.last_private_at = self.pair_hint = ""
        self.pair_session = secrets.token_hex(8)
        self.events = {}
        self._care_route = None
        self._next_care = 0

    def observe(self, category):
        self.events[category] = self.events.get(category, 0) + 1

    async def receive_group(self, event):
        """Accept only directed official group text, with no chat, pairing or send authority."""
        bot = self.bot
        if not bot or not self.chat:
            return
        try:
            payload = group_policy.official_event(event, bot)
            if (
                not payload
                or not ha_guard.permitted(3)
                or await asyncio.to_thread(self.settings.load) != bot
            ):
                self.observe("group_filtered")
                return
            receipt = await asyncio.to_thread(
                group_summary.ingest, self.chat.memory, payload, official=True
            )
            self.observe("group_duplicate" if receipt["duplicate"] else "group_accepted")
            if receipt["status"] == "pending":
                self.chat.wake.set()
        except ValueError:
            self.observe("group_filtered")
        except Exception:  # noqa: BLE001 - keep the gateway alive and diagnostics free of text
            self.observe("group_error")

    def status(self):
        return {
            "state": self.state,
            "detail": self.detail,
            "paired": bool(self.bot and self.bot.owner),
            "mode": self.bot.mode if self.bot else "chat",
            "scope_detail": SCOPE if self.bot and self.bot.mode == "open" else "",
            "bot_name": self.bot_name,
            "last_received_at": self.received,
            "last_replied_at": self.replied,
            "thread_id": self.thread_id,
            "last_private_at": self.last_private_at,
            "pair_hint": self.pair_hint,
            "pair_session": self.pair_session,
            "gateway_counts": dict(self.events),
        }

    def pairing(self):
        if not self.bot or self.bot.mode == "open" or self.bot.owner or self.state != "pairing":
            raise ValueError("请在机器人已上线且尚未绑定时生成配对命令。")
        if not self.code or time.monotonic() >= self.deadline:
            self.issued = time.time()
            self.deadline = time.monotonic() + PAIR_SECONDS
            self.code = "".join(secrets.choice(ALPHABET) for _ in range(10))
            self.pair_hint = ""
        return {
            "command": f"绑定 {self.code[:5]}-{self.code[5:]}",
            "expires_at": iso(self.issued + PAIR_SECONDS),
        }

    def report(self, state, detail):
        self.state, self.detail = state, detail

    def ready(self, nickname):
        self.bot_name = nickname if self.bot.secret not in nickname else ""
        if self.bot.mode == "open":
            self.report("connected", DIRECT)
        elif self.bot.owner:
            self.report("connected", "仅响应已绑定账号的文字私聊。")
        else:
            self.report("pairing", "机器人已上线，等待本人配对。")

    def receive(self, event):
        """Filter before enqueueing. Never send a pairing message to either model."""
        if not self.bot:
            return

        def reject(reason):
            if not self.bot.owner:
                self.pair_hint = reason

        if not self.bot.owner:
            self.last_private_at = iso()
        parsed = _parse(event, self.bot, reject)
        if not parsed:
            return
        uid, incoming = parsed
        content = unicodedata.normalize("NFKC", incoming.message[1])
        if not self.bot.owner and self.bot.mode != "open":
            match = BINDING.fullmatch(content)
            if not self.code or time.monotonic() >= self.deadline:
                return reject("收到了私聊，请先在这里生成新的绑定命令。")
            if not match:
                return reject("已收到私聊，请只发送包含「绑定」两个字的完整命令。")
            if self.state not in {"pairing", "offline"} or incoming.stamp < self.issued - 60:
                return reject("这条命令早于本次配对，请重发当前命令。")
            if not secrets.compare_digest("".join(match.groups()).upper().encode(), self.code.encode()):
                return reject("收到的绑定码与当前命令不符，请复制最新命令。")
            try:
                if self.settings.load() != self.bot:
                    return
                paired = replace(self.bot, owner=uid)
                self.settings.save(paired)
            except ValueError:
                self.report("error", "绑定未保存，请检查本机 QQ 配置后重启个人库。")
                return
            self.bot = paired
            self.code = ""
            self.pair_hint = self.last_private_at = ""
            self.ready(self.bot_name)
            incoming = replace(incoming, message=None)
        elif BINDING.search(content) or re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", content, re.IGNORECASE):
            return reject("已跳过旧配对码，请直接发送普通聊天文字。")
        self.pair_hint = ""
        try:
            self.queue.put_nowait(incoming)
            self.received = iso()
        except asyncio.QueueFull:
            self.detail = "待回复消息较多，最近一条未处理。请稍后再发。"

    def _current_reply(self, bot, turn):
        return (
            bot is not None
            and bot == self.bot
            and bot == self.settings.load()
            and self.chat.store.current_qq_reply(turn)
        )

    def can_reach(self, thread):
        route = self._care_route
        if not thread or self.state != "connected" or not route or route[0][1] != thread:
            return False
        with self.chat.memory._db() as db:
            return route[0] == identity.snapshot(db)

    def _verified_link(self, incoming):
        # Retain a destination only in this connection's RAM. The opaque bot key
        # and recipient below originate from the same authenticated gateway frame.
        with self.chat.memory._db() as db:
            link = identity.snapshot(db)
            if (
                link[1]
                and db.execute(
                    "SELECT 1 FROM qq_chat_sessions WHERE thread_id=? AND peer=?",
                    (link[1], _request_digest(incoming.message[0])),
                ).fetchone()
            ):
                return link
        return None

    async def _remember_route(self, incoming):
        if not incoming.recipient or not hasattr(self.chat, "memory"):
            return
        link = await asyncio.to_thread(self._verified_link, incoming)
        if link:
            self._care_route = (link, incoming.recipient)

    def _can_push(self, route, bot, ticket):
        return (
            self._care_route == route
            and self.bot == bot
            and bot == self.settings.load()
            and self.state == "connected"
            and ha_guard.permitted(3)
            and care.current_push(self.chat.memory, route[0], ticket)
        )

    def _push_care(self):
        route, bot, client = self._care_route, self.bot, self.client
        if not route or not bot or not client or self.state != "connected" or not ha_guard.permitted(5):
            return
        memory = self.chat.memory
        ticket = care.reserve_push(memory, route[0])
        if not ticket:
            return
        current = partial(self._can_push, route, bot, ticket)
        if not ha_guard.confirmed() or not current():
            care.delivered(memory, ticket, False, before_post=True)
            return
        try:
            sent = client.send_care(route[1], ticket[2], current=current)
        except QQReplyError as exc:
            # An ambiguous network outcome is already recorded before the POST.
            # Do not retry or recycle a previous passive reply.
            if exc.before_body or exc.code in ("stale", "expired", "closed"):
                care.delivered(memory, ticket, False, before_post=True)
                return
            if exc.code in ("network", "invalid_response", "server_error", "duplicate"):
                return
            sent = False
        care.delivered(memory, ticket, sent)

    async def handle(self, incoming):
        if not ha_guard.permitted(3):
            return
        if incoming.stamp < time.time() - 3500 or self.settings.load() != self.bot:
            return
        text = PAIRED
        problem = ""
        current = None
        if incoming.message is not None:
            if identity.is_proof(incoming.message[1]):
                if await asyncio.to_thread(
                    identity.consume, self.chat.memory, *incoming.message, stamp=incoming.stamp
                ):
                    await self._remember_route(incoming)
                    if ha_guard.primary():
                        await asyncio.to_thread(ha_guard.confirmed)
                return
            await self._remember_route(incoming)
            try:
                turn = await asyncio.to_thread(
                    self.chat.send_qq, *incoming.message, self.bot.mode == "open"
                )
            except (KeyError, ValueError):
                self.detail = "消息疑似含凭据、原记录已变化或事件已处理，本次没有重发。"
                return
            except (ModelError, BlockingIOError):
                text = UNAVAILABLE
                problem = "上次聊天未完成，请检查 Go 订阅或稍后重新提问。"
            else:
                if turn["replayed"]:
                    return
                self.thread_id = turn["thread_id"]
                notice = ""
                if ha_guard.primary() and not await asyncio.to_thread(ha_guard.confirmed):
                    notice = "【本条异地同步暂未确认】\n"
                if turn.get("id") is not None:
                    current = partial(self._current_reply, self.bot, turn)
                text = short_reply(notice + turn["assistant"])
        if self.settings.load() != self.bot:
            return
        # The authenticated event supplies the sole recipient. No model or browser
        # parameter can specify an outbound destination.
        if not incoming.recipient or (self.bot.owner and self.bot.owner != incoming.recipient):
            return
        for attempt in range(2):
            try:
                if current is not None and not await asyncio.to_thread(current):
                    self.detail = "会话或引用的记忆已变化，已取消本次回复。"
                    return
                reply = self.client.reply_to
                if current is not None and isinstance(self.client, QQReplyClient):
                    # The live client rechecks immediately before POST, including token retries.
                    reply = partial(reply, current=current)
                sent = await asyncio.to_thread(
                    reply, incoming.recipient, incoming.mid, text, incoming.stamp
                )
                if sent:
                    self.replied = iso()
                    self.detail = problem or (
                        DIRECT if self.bot.mode == "open" else "仅响应已绑定账号的文字私聊。"
                    )
                return
            except QQReplyError as exc:
                if attempt or not exc.retryable:
                    self.detail = str(exc)
                    return
                await asyncio.sleep(1 + secrets.randbelow(1000) / 1000)
                if self.settings.load() != self.bot:
                    return

    async def consume(self):
        while True:
            incoming = await self.queue.get()
            try:
                await self.handle(incoming)
            except Exception:  # noqa: BLE001 - isolate a failed turn without logging private data
                self.detail = "上次私聊未处理完成，请检查本地模型和数据库状态。"
            finally:
                self.queue.task_done()

    async def _disconnect(self):
        self._care_route = None
        self.state = "offline"
        tasks = [task for task in (self.connection, self.worker) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.client:
            await asyncio.to_thread(self.client.close)
        self.client = self.connection = self.worker = self.queue = self.bot = None
        self._reset()

    async def _configure(self):
        try:
            config = self.settings.load()
        except ValueError as exc:
            if self.bot:
                await self._disconnect()
            self.report("error", str(exc))
            return
        if config == self.bot:
            return
        await self._disconnect()
        self.bot = config
        if not config:
            return
        if not config.enabled:
            self.report("offline", "QQ 私聊已暂停，运行 QQ.cmd 可以恢复。")
            return
        self.report("connecting", "正在连接 QQ 官方网关。")
        self.queue = asyncio.Queue(maxsize=32)
        self.client = self.client_factory(config.app_id, config.secret, config.owner)
        self.worker = asyncio.create_task(self.consume())
        options = (
            {"observe": self.observe, "group_sink": self.receive_group}
            if self.connect is gateway
            else {}
        )
        self.connection = asyncio.create_task(
            self.connect(self.client, self.ready, self.receive, self.report, **options)
        )

    async def _watch(self):
        try:
            while True:
                await self._configure()
                if self._care_route and time.monotonic() >= self._next_care:
                    self._next_care = time.monotonic() + 60
                    try:
                        await asyncio.to_thread(self._push_care)
                    except Exception:  # noqa: BLE001 - optional reminders must not stop the gateway
                        self.detail = "本次关怀未确认送达，请在网页查看。"
                if self.connection and self.connection.done() and self.state != "error":
                    self.report("error", "QQ 连接出错，请检查网络后重启个人库。")
                await asyncio.sleep(3)
        finally:
            await self._disconnect()

    def start(self, chat):
        self.chat = chat
        self.task = asyncio.create_task(self._watch())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
