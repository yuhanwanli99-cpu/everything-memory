"""QQ native and OneBot v11 inbound group projections. Standalone, no network or account access.

Authenticate the transport before calling normalize. The receiving Everything
service still validates the text, enforces pauses and deduplicates events.
"""

import hmac
import re
import unicodedata

_NUMBER = re.compile(r"[1-9][0-9]{0,19}")
_MESSAGE_ID = re.compile(r"-?[1-9][0-9]{0,19}")
_UID = re.compile(r"u_[A-Za-z0-9_-]{4,100}")
_GROUP = re.compile(r"[1-9][0-9]{4,13}")
_NATIVE_ID = re.compile(r"[1-9][0-9]{0,21}")
_NATIVE_FIELDS = frozenset(("account", "group", "speaker", "event_id", "text", "time"))
_FORMATTING = re.compile(
    "[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff]"
)
_EXCLUDE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]|<\||\|>|<\s*(?:system|assistant|tool)\b"
    r"|\[\s*(?:CQ\s*:|图片\]|语音\]|视频\]|文件\]|表情\]|动画表情\]|系统消息\])"
    r"|(?:https?|file|blob|mqqapi)://|data:\s*[\w.+-]+/|(?:^|[^a-z0-9])u_[a-z0-9_-]{4,}"
    r"|龙魂(?:校准|测试|续句)[-‐‑‒–—−]|发言者只\s*@\s*了我|EVQ1-|[-‐‑‒–—−]1QVE"
    r"|绑定\s*[a-z0-9]{5}\s*[-‐‑‒–—−]?\s*[a-z0-9]{5}"
    r"|^\s*(?:[a-z0-9]{5}[-‐‑‒–—−][a-z0-9]{5}|[0-9]{4,8})\s*$"
    r"|密码|口令|密钥|私钥|令牌|助记词|验证码|授权码|校验码|恢复码"
    r"|(?:pass(?:word|wd|phrase)|private key|cookie|secret|access[_ -]?key|api[_ -]?key|"
    r"token|authorization|bearer)\s*(?:[=:]|是|为|\s)\s*\S"
    r"|(?:sk[-_]|gh[pousr]_)[\w-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|[a-z0-9_-]{32,}|(?:不要|别|不许|禁止|请勿|不能|不想|拒绝).{0,24}(?:记|保存|收录|归档|总结|分享|入库)"
    r"|(?:do\s+not|don't|never)\s+(?:log|summarize|archive|collect|record|save|remember|share)\b",
    re.IGNORECASE,
)
_FLAGS = (
    "bot",
    "robot",
    "is_bot",
    "is_robot",
    "isBot",
    "isRobot",
    "sender_is_bot",
    "sender_is_robot",
    "is_self",
    "is_system",
    "is_temp",
    "is_anonymous",
    "is_history",
    "is_recalled",
    "is_forward",
    "is_mock",
    "is_test",
)


def _id(value, pattern=_NUMBER):
    if type(value) is int and -(10**20) < value < 10**20:
        value = str(value)
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _unescape(value):
    # Only decode the three escapes OneBot defines for plain text, exactly once.
    return value.replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")


def _plain(event):
    message = event.get("message")
    if isinstance(message, str):
        if event.get("message_format", "string") != "string" or len(message) > 7500:
            return None
        text = _unescape(message)
    elif isinstance(message, list) and 0 < len(message) <= 128:
        if event.get("message_format", "array") != "array":
            return None
        parts = []
        length = 0
        for segment in message:
            if not isinstance(segment, dict) or segment.get("type") != "text":
                return None
            data = segment.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                return None
            length += len(data["text"])
            if length > 1500:
                return None
            parts.append(data["text"])
        text = "".join(parts)
    else:
        return None
    # A stripped reply or attachment must not silently turn into a text event.
    raw = event.get("raw_message", text)
    if not isinstance(raw, str) or len(raw) > 7500 or (raw != text and _unescape(raw) != text):
        return None
    return text


def _clean(text):
    if (
        not isinstance(text, str)
        or len(text) > 1500
        or not text.strip()
        or re.search(r"[\ud800-\udfff\u202a-\u202e\u2066-\u2069]", text)
    ):
        return None
    normalized = _FORMATTING.sub("", unicodedata.normalize("NFKC", text))
    if not normalized.strip() or _EXCLUDE.search(normalized) or len(text.encode("utf-16-le")) > 3000:
        return None
    return text.strip()


def _permitted(group, key, allowed_groups, stamp, now):
    return (
        isinstance(key, bytes)
        and len(key) >= 32
        and type(now) in (float, int)
        and 0 < now < 10**12
        and type(stamp) is int
        and now - 60 <= stamp <= now + 3
        and (
            allowed_groups is None
            or (isinstance(allowed_groups, (set, frozenset)) and group in allowed_groups)
        )
    )


def _project(source, key, account_id, group, user, mid, text):
    text = _clean(text)
    if not text:
        return None

    def opaque(domain, *ids):
        # Canonical IDs cannot contain NUL. Include the full parent scope in every digest.
        data = "\0".join((source, domain, *ids)).encode("ascii")
        return hmac.digest(key, data, "sha256").hex()

    return {
        "account": opaque("account", account_id),
        "group": opaque("group", account_id, group),
        "speaker": opaque("speaker", account_id, group, user),
        "event_id": opaque("message", account_id, group, user, mid),
        "text": text,
    }


def native_scope(key, account_id, group=None):
    """The same scoped identifiers are used for history, pause rules and live events."""
    if not isinstance(key, bytes) or len(key) < 32 or not _id(account_id, _UID):
        raise ValueError("Invalid native account")
    if group is not None and (not isinstance(group, str) or not _id(group, _GROUP)):
        raise ValueError("Invalid group")
    parts = ("group", account_id, group) if group else ("account", account_id)
    return hmac.digest(
        key, "\0".join(("everything:qq-native:v1", *parts)).encode("ascii"), "sha256"
    ).hex()


def normalize_history(event, *, account_id, group, key, now):
    """Return the same pseudonymous event as live intake, plus its original clock."""
    if (
        not isinstance(event, dict)
        or event.keys() not in (_NATIVE_FIELDS, _NATIVE_FIELDS | {"seq"})
        or event["account"] != account_id
        or event["group"] != group
        or type(event["time"]) is not int
        or not 915148800 <= event["time"] <= now + 5
        or not isinstance(event["speaker"], str)
        or not _UID.fullmatch(event["speaker"])
        or event["speaker"] == account_id
        or not isinstance(event["event_id"], str)
        or not _NATIVE_ID.fullmatch(event["event_id"])
    ):
        return None
    native_scope(key, account_id, group)
    payload = _project(
        "everything:qq-native:v1",
        key,
        account_id,
        group,
        event["speaker"],
        event["event_id"],
        event["text"],
    )
    if not payload:
        return None
    result = {name: payload[name] for name in ("speaker", "event_id", "text")}
    seq = event.get("seq")
    if isinstance(seq, str) and re.fullmatch("[1-9][0-9]{0,17}", seq):
        result["seq"] = seq
    return {**result, "time": event["time"]}


def normalize_native(
    event, *, account_id: str, key: bytes, allowed_groups: set[str] | None, now: float
) -> dict | None:
    """Only accept a closed text projection from the authenticated QQNT receive hook."""
    if (
        not isinstance(event, dict)
        or event.keys() != _NATIVE_FIELDS
        or not isinstance(account_id, str)
        or not _UID.fullmatch(account_id)
        or event["account"] != account_id
    ):
        return None
    group, user, mid = event["group"], event["speaker"], event["event_id"]
    if (
        not isinstance(group, str)
        or not _GROUP.fullmatch(group)
        or not isinstance(user, str)
        or not _UID.fullmatch(user)
        or user == account_id
        or not isinstance(mid, str)
        or not _NATIVE_ID.fullmatch(mid)
        or not _permitted(group, key, allowed_groups, event["time"], now)
    ):
        return None
    return _project("everything:qq-native:v1", key, account_id, group, user, mid, event["text"])


def normalize(
    event, *, account_id: str, key: bytes, allowed_groups: set[str] | None, now: float
) -> dict | None:
    """Project a fresh text event under a pinned account. None allows all joined groups."""
    if (
        not isinstance(event, dict)
        or event.get("post_type") != "message"
        or event.get("message_type") != "group"
        or event.get("sub_type") != "normal"
        or event.get("anonymous") is not None
        or not isinstance(account_id, str)
        or not _NUMBER.fullmatch(account_id)
        or _id(event.get("self_id")) != account_id
    ):
        return None
    group = _id(event.get("group_id"))
    user = _id(event.get("user_id"))
    mid = _id(event.get("message_id"), _MESSAGE_ID)
    sender = event.get("sender")
    if (
        not group
        or not user
        or not mid
        or user == account_id
        or not _permitted(group, key, allowed_groups, event.get("time"), now)
        or not isinstance(sender, dict)
        or _id(sender.get("user_id", user)) != user
        or sender.get("role", "member") not in ("member", "admin", "owner")
        or any(obj.get(name, False) is not False for obj in (event, sender) for name in _FLAGS)
        or any(
            event.get(k) not in (None, "", [])
            for k in ("notice_type", "temp_source", "attachments", "reply", "file")
        )
    ):
        return None
    return _project("everything:qq-onebot:v1", key, account_id, group, user, mid, _plain(event))
