"""QQ C2C passive replies. Call only after verifying the event and its sender.

API and retries: https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html
Message constraints: https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from threading import Lock

import httpx

from . import ha_guard
from .text_guard import sensitive

_BASE = "https://api.bot.qq.com"
_TOKEN = "/app/getAppAccessToken"
_GATEWAY = "/gateway"
_GATEWAYS = {
    "wss://api.bot.qq.com/websocket",
    "wss://api.bot.qq.com/websocket/",
    "wss://api.sgroup.qq.com/websocket",
}
REPLY_SECONDS = 3600
# Tencent's openclaw-qqbot/src/channel.ts uses a 5000-JS-character chunk limit.
# HTTP may report a tighter limit. Never silently split or truncate an answer.
TEXT_LIMIT = 5000

_MESSAGES = {
    "credentials": "QQ 机器人凭据不正确，或账号不可用。",
    "invalid_owner": "QQ 单聊对象配置无效。",
    "owner_unbound": "尚未绑定本人，未发送回复。",
    "invalid_message": "缺少有效的 QQ 单聊消息编号。",
    "invalid_timestamp": "QQ 消息时间无效，未发送回复。",
    "expired": "QQ 被动回复时限或次数已用尽。",
    "stale": "会话或引用的记忆已变化，已取消本次回复。",
    "invalid_text": "回复为空或包含无效字符。",
    "sensitive": "回复含有机器人凭据，已阻止发送。",
    "too_long": "回复过长，未拆分发送。",
    "token_expired": "QQ 访问令牌无效或已过期。",
    "invalid_gateway": "QQ 网关地址未通过校验。",
    "network": "QQ 请求未完成，发送结果可能未知。",
    "invalid_response": "无法确认 QQ 平台的处理结果。",
    "server_error": "QQ 平台暂时无法处理请求。",
    "rate_limited": "QQ 请求已被限流。",
    "rejected": "QQ 平台拒绝了请求。",
    "duplicate": "QQ 平台已处理这条回复。",
    "closed": "QQ 客户端已关闭。",
}
_CODES = {
    100001: "rate_limited",
    100007: "credentials",
    100016: "credentials",
    10004: "credentials",
    40011027: "token_expired",
    304103: "expired",
    40034005: "expired",
    40034128: "expired",
    40054005: "duplicate",
    40054007: "too_long",
    40054018: "too_long",
}


class QQReplyError(Exception):
    """A safe error for the caller. Never expose raw HTTP responses, IDs or secrets."""

    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code if code in _MESSAGES else "rejected"
        self.before_body = False
        self.retryable = retryable
        super().__init__(_MESSAGES[self.code])


def _deadline(timestamp: str | float) -> float:
    try:
        if isinstance(timestamp, str):
            dt = datetime.fromisoformat(timestamp)
            if dt.tzinfo is None:
                raise ValueError
            stamp = dt.timestamp()
        elif type(timestamp) in (float, int):
            stamp = float(timestamp)
        else:
            raise ValueError
    except (ValueError, OSError, OverflowError):
        raise QQReplyError("invalid_timestamp") from None
    if not math.isfinite(stamp) or stamp > time.time():
        raise QQReplyError("invalid_timestamp")
    return stamp + REPLY_SECONDS


def _number(value: object) -> int:
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        return int(value)
    raise QQReplyError("invalid_response")


def _validate_owner(owner_openid: str) -> None:
    if (
        not isinstance(owner_openid, str)
        or not re.fullmatch("[A-Za-z0-9_.-]{1,128}", owner_openid)
        or owner_openid in (".", "..")
    ):
        raise QQReplyError("invalid_owner")


class QQReplyClient:
    """A fixed owner restricts all replies. Otherwise each verified C2C must supply its own sender.

    The caller may retry a retryable server error with bounded exponential backoff
    and jitter. Keep the same message ID, timestamp and answer across those attempts.
    """

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        owner_openid: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        if (
            not isinstance(app_id, str)
            or not re.fullmatch("[1-9][0-9]{0,19}", app_id)
            or not isinstance(app_secret, str)
            or not re.fullmatch("[!-~]{8,256}", app_secret)
        ):
            raise QQReplyError("credentials")
        if owner_openid is not None:
            _validate_owner(owner_openid)
        self._app = app_id
        self._secret = app_secret
        self._owner = owner_openid
        self._lock = Lock()
        self._token = ""
        self._refresh_at = self._next_send = 0.0
        self._done: OrderedDict[bytes, tuple[float, str]] = OrderedDict()
        # Direct transport avoids redirects, cookies and HTTPX URL logs containing the owner ID.
        self._transport = transport or httpx.HTTPTransport(trust_env=False, retries=0)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._secret:
                self._secret = self._token = ""
                self._done.clear()
                self._transport.close()

    def _request(self, path: str, body: dict | None, token: str = "") -> dict:
        headers = {"User-Agent": "Everything-QQ/1.0", "Content-Type": "application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = "QQBot " + token
        request = httpx.Request(
            "GET" if body is None else "POST",
            _BASE + path,
            headers=headers,
            json=body,
            extensions={"timeout": httpx.Timeout(12.0, connect=5.0).as_dict()},
        )
        try:
            response = self._transport.handle_request(request)
            try:
                status = response.status_code
                if 500 <= status <= 599:
                    raise QQReplyError("server_error", retryable=True)
                if 300 <= status < 400:
                    raise QQReplyError("rejected")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 65536:
                        raise QQReplyError("invalid_response")
                    raw.extend(chunk)
                data = json.loads(raw)
            finally:
                response.close()
        except (httpx.HTTPError, httpx.InvalidURL, OSError, RuntimeError):
            raise QQReplyError("network") from None
        except (TypeError, ValueError, OverflowError):
            raise QQReplyError("invalid_response") from None
        if not isinstance(data, dict):
            raise QQReplyError("invalid_response")
        # Token errors may be HTTP 200 with code. OpenAPI uses err_code.
        code = _number(data.get("err_code", 0)) or _number(data.get("code", 0))
        if 50_000_000 <= code <= 59_999_999:
            raise QQReplyError("server_error", retryable=True)
        if code:
            raise QQReplyError(_CODES.get(code, "rejected"))
        if status != 200:
            raise QQReplyError("rate_limited" if status == 429 else "rejected")
        return data

    def _access_token(self) -> str:
        if not self._secret:
            raise QQReplyError("closed")
        now = time.monotonic()
        if self._token and now < self._refresh_at:
            return self._token
        data = self._request(_TOKEN, {"appId": self._app, "clientSecret": self._secret})
        token = data.get("access_token")
        ttl = _number(data.get("expires_in"))
        if not isinstance(token, str) or not re.fullmatch("[!-~]+", token) or not 0 < ttl <= 7200:
            raise QQReplyError("invalid_response")
        self._token = token
        self._refresh_at = now + max(0, ttl - 60)
        return token

    def _authorized(
        self,
        path: str,
        body: dict | None = None,
        deadline: float = 0,
        *,
        current: Callable[[], bool] | None = None,
    ) -> dict:
        for attempt in range(2):
            try:
                token = self._access_token()
            except QQReplyError as exc:
                exc.before_body = True
                raise
            if body is not None:
                if token in body["content"]:
                    raise QQReplyError("sensitive")
                delay = self._next_send - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if current is not None and not current():
                    raise QQReplyError("stale")
                if time.time() >= deadline:
                    raise QQReplyError("expired")
                if not ha_guard.permitted(2):
                    raise QQReplyError("expired")
                self._next_send = time.monotonic() + 0.01  # At most 100 sends/s per client.
            try:
                return self._request(path, body, token)
            except QQReplyError as exc:
                if exc.code != "token_expired":
                    raise
                self._token = ""
                if attempt:
                    raise
        raise QQReplyError("token_expired")

    def gateway(self) -> tuple[str, str]:
        """Return the allowlisted WSS endpoint and raw token for Identify/Resume."""
        with self._lock:
            url = self._authorized(_GATEWAY).get("url")
            if not isinstance(url, str) or url not in _GATEWAYS:
                raise QQReplyError("invalid_gateway")
            return url, self._token

    def send_care(self, recipient: str, text: str, *, current: Callable[[], bool]) -> bool:
        """One opt-in C2C attempt to the verified owner. Never reuse an old message id."""
        with self._lock:
            _validate_owner(recipient)
            if self._owner is not None and recipient != self._owner:
                raise QQReplyError("invalid_owner")
            if not self._secret:
                raise QQReplyError("closed")
            if (
                not text
                or len(text) > 180
                or sensitive(text)
                or self._secret in text
                or recipient in text
            ):
                raise QQReplyError("sensitive")
            if not current():
                raise QQReplyError("stale")
            response = self._authorized(
                f"/v2/users/{recipient}/messages",
                {"msg_type": 0, "content": text},
                time.time() + 45,
                current=current,
            )
            if not isinstance(response.get("id"), str) or not response["id"].strip():
                raise QQReplyError("invalid_response")
            return True

    def reply(self, msg_id: str, text: str, timestamp: str | float) -> bool:
        """Compatibility entry point for a client configured with a fixed recipient."""
        if self._owner is None:
            raise QQReplyError("owner_unbound")
        return self.reply_to(self._owner, msg_id, text, timestamp)

    def reply_to(
        self,
        owner_openid: str,
        msg_id: str,
        text: str,
        timestamp: str | float,
        *,
        current: Callable[[], bool] | None = None,
    ) -> bool:
        """Use d.author.user_openid and d.id from the same verified C2C. False means duplicate."""
        with self._lock:
            if not self._secret:
                raise QQReplyError("closed")
            _validate_owner(owner_openid)
            if self._owner is not None and owner_openid != self._owner:
                raise QQReplyError("invalid_owner")
            # The ID is opaque. Bound it by the gateway frame size, not an assumed token length.
            if (
                not isinstance(msg_id, str)
                or len(msg_id) > 256 * 1024
                or not re.fullmatch("[!-~]+", msg_id)
            ):
                raise QQReplyError("invalid_message")
            deadline = _deadline(timestamp)
            if time.time() >= deadline:
                raise QQReplyError("expired")
            now = time.monotonic()
            while self._done and next(iter(self._done.values()))[0] <= now:
                self._done.popitem(last=False)
            identity = hashlib.sha256(f"{owner_openid}\0{msg_id}".encode("ascii")).digest()
            if identity in self._done:
                error = self._done[identity][1]
                if error:
                    raise QQReplyError(error)
                return False
            if (
                not isinstance(text, str)
                or not text.strip()
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", text)
            ):
                raise QQReplyError("invalid_text")
            if len(text.encode("utf-16-le")) > 2 * TEXT_LIMIT:
                raise QQReplyError("too_long")
            if self._secret in text:
                raise QQReplyError("sensitive")
            # QQ allows up to four replies in 60 min. We deliberately use just one slot.
            # This pair remains invariant on retries and after a process restart.
            body = {"msg_type": 0, "content": text, "msg_id": msg_id, "msg_seq": 1}
            try:
                data = self._authorized(
                    f"/v2/users/{owner_openid}/messages", body, deadline, current=current
                )
                if not isinstance(data.get("id"), str) or not data["id"].strip():
                    raise QQReplyError("invalid_response")
            except QQReplyError as exc:
                if exc.code == "duplicate":
                    self._done[identity] = (now + REPLY_SECONDS, "")
                    return False
                if not exc.retryable:
                    self._done[identity] = (now + REPLY_SECONDS, exc.code)
                raise
            self._done[identity] = (now + REPLY_SECONDS, "")
            return True
