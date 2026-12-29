"""Internal QQ text replies. Only a trusted bridge may authenticate the mode and route.

Never expose this handler as a web or MCP endpoint. The bridge owns the recipient,
checks group mentions and authorizes the owner before constructing this envelope.
"""

from __future__ import annotations

import re
import unicodedata
from hashlib import sha256
from time import time
from uuid import uuid4

from .group_summary import _INVISIBLE, _UNSAFE
from .text_guard import sensitive

_SCOPE = ("account", "peer", "event_id")
_KEY = re.compile("[a-f0-9]{64}")
_RATES = {"owner": 24, "friend": 6, "group": 4}
_GUEST_LIMIT = 20
_LEASE_SECONDS = 300
_GUEST_PROMPT = "你是聊天助手。请用简短、自然的纯文字回复。"
_RICH = re.compile(r"<@|<qqbot-|@全体成员|@everyone\b|[\ud800-\udfff]", re.IGNORECASE)

_DDL = (
    """CREATE TABLE IF NOT EXISTS secondary_dispatch (
           request_id TEXT PRIMARY KEY, scope BLOB, guest INTEGER, received REAL, expires REAL
       ) WITHOUT ROWID""",
    """CREATE UNIQUE INDEX IF NOT EXISTS secondary_inflight ON secondary_dispatch(scope)
       WHERE expires IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS secondary_route ON secondary_dispatch(scope,received)""",
    """CREATE INDEX IF NOT EXISTS secondary_guest ON secondary_dispatch(received) WHERE guest=1""",
    # Resolve historical turns from the trusted bridge reservation, never from a
    # client-supplied request prefix. Keep the two QQ identity systems separate.
    """CREATE VIEW IF NOT EXISTS chat_channels AS
       SELECT t.id,t.thread_id,q.peer AS qq_peer,d.scope AS secondary_scope,
              CASE WHEN q.peer IS NOT NULL THEN 'qq'
                   WHEN d.scope IS NOT NULL THEN 'secondary' END AS channel
       FROM chat_turns t LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id
       LEFT JOIN secondary_dispatch d ON d.request_id=t.request_id AND d.guest=0""",
    """CREATE TRIGGER IF NOT EXISTS secondary_unlink AFTER DELETE ON chat_turns
       WHEN OLD.request_id GLOB 'secondary-v1:*' BEGIN
           UPDATE secondary_dispatch SET scope=NULL,guest=NULL,received=NULL,expires=NULL
           WHERE request_id=OLD.request_id;
       END""",
)


def schema(db):
    for statement in _DDL:
        db.execute(statement)


def _safe(text, keys):
    if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
        return False
    normalized = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).casefold()
    return not (
        not normalized.strip()
        or _RICH.search(normalized)
        or _UNSAFE.search(text)
        or _UNSAFE.search(normalized)
        or sensitive(text)
        or any(k in normalized for k in keys)
    )


def _validate(body):
    if not isinstance(body, dict) or body.keys() != {"mode", "text", *_SCOPE}:
        raise ValueError("小号消息字段不匹配。")
    mode, text = body["mode"], body["text"]
    keys = tuple(body[k] for k in _SCOPE)
    if (
        not isinstance(mode, str)
        or mode not in _RATES
        or not all(isinstance(k, str) and _KEY.fullmatch(k) for k in keys)
    ):
        raise ValueError("小号消息来源无效。")
    limit = 3000 if mode == "owner" else 1500
    if (
        not isinstance(text, str)
        or len(text) > limit
        or not _safe(text, keys)
        or len(text.encode("utf-16-le")) > 2 * limit
    ):
        raise ValueError("仅接受长度合规、已脱敏的纯文字。")
    return mode, keys, text.strip()


def request_key(account, event_id):
    return "secondary-v1:" + sha256((account + event_id).encode("ascii")).hexdigest()


def check_request(db, request_id, scope):
    """Only the active owner reservation may use the bridge request namespace."""
    if scope is None:
        if request_id.startswith("secondary-v1:"):
            raise ValueError("小号请求编号不能从其他入口使用。")
        return
    if not db.execute(
        """SELECT 1 FROM secondary_dispatch
           WHERE request_id=? AND scope=? AND guest=0 AND expires>?""",
        (request_id, scope, time()),
    ).fetchone():
        raise ValueError("小号消息的处理权已失效。")


def _reserve(memory, mode, keys, candidate=None):
    """Reserve once across workers and restarts, without storing any guest text."""
    account, peer, event_id = keys
    scope = sha256((account + peer + mode).encode("ascii")).digest()
    # The bridge's event HMAC includes the sender. Reclassification after pairing
    # must never replay a previous guest message into the owner's conversation.
    request_id = request_key(account, event_id)
    with memory._db(write=True) as db:
        # Approval can be withdrawn between classifying the event and claiming it.
        if (
            candidate is not None
            and not db.execute(
                "SELECT 1 FROM secondary_owner WHERE id=1 AND approved=1 AND candidate=?", (candidate,)
            ).fetchone()
        ):
            return None
        if db.execute(
            """SELECT 1 FROM secondary_dispatch WHERE request_id=?
               UNION ALL SELECT 1 FROM chat_turns WHERE request_id=?""",
            (request_id, request_id),
        ).fetchone():
            return None
        now = time()
        db.execute("UPDATE secondary_dispatch SET expires=NULL WHERE expires<=?", (now,))
        # Only an opaque replay tombstone survives the guest rate window.
        db.execute(
            """UPDATE secondary_dispatch SET scope=NULL,guest=NULL,received=NULL
               WHERE guest=1 AND received<=? AND expires IS NULL""",
            (now - 60,),
        )
        active = db.execute(
            "SELECT 1 FROM secondary_dispatch WHERE scope=? AND expires IS NOT NULL", (scope,)
        ).fetchone()
        recent = db.execute(
            "SELECT count(*) FROM secondary_dispatch WHERE scope=? AND received>?", (scope, now - 60)
        ).fetchone()[0]
        if active or recent >= _RATES[mode]:
            return None
        thread_id = None
        if mode == "owner":
            prior = db.execute(
                """SELECT t.thread_id FROM secondary_dispatch d JOIN chat_turns t USING(request_id)
                   WHERE d.scope=? AND d.guest=0 ORDER BY d.received DESC LIMIT 1""",
                (scope,),
            ).fetchone()
            if prior:
                thread_id = prior[0]
        else:
            count = db.execute(
                "SELECT count(*) FROM secondary_dispatch WHERE guest=1 AND received>?", (now - 60,)
            ).fetchone()[0]
            if count >= _GUEST_LIMIT:
                return None
        db.execute(
            "INSERT INTO secondary_dispatch(request_id,scope,guest,received,expires) VALUES(?,?,?,?,?)",
            (request_id, scope, mode != "owner", now, now + _LEASE_SECONDS),
        )
    return request_id, thread_id, scope


def _guest(chat, text):
    # Neither the custom daily prompt nor any retrieval, histories or tools
    # belong on this path. Use a fresh provider session even for the same peer.
    messages = [{"role": "system", "content": _GUEST_PROMPT}, {"role": "user", "content": text}]
    if not chat.lock.acquire(timeout=10):
        return ""
    try:
        if chat.cloud:
            return chat.model.complete(messages, session_id=uuid4().hex)
        return chat.model.complete(messages)
    finally:
        chat.lock.release()


def clip(answer):
    """Keep the complete reply, including any replication notice, inside QQ's UTF-16 limit."""
    encoded = answer.encode("utf-16-le")
    if len(encoded) > 3000:
        return encoded[:2998].decode("utf-16-le", errors="ignore").rstrip() + "…"
    return answer


def reply(chat, body, *, candidate=None):
    """Return an empty reply for duplicates, rate limits and ambiguous failures."""
    mode, keys, text = _validate(body)
    reservation = _reserve(chat.memory, mode, keys, candidate)
    if reservation is None:
        return {"reply": ""}
    request_id, thread_id, scope = reservation
    answer = ""
    try:
        if mode == "owner":
            turn = chat.send(text, request_id, thread_id, remember=True, _secondary_scope=scope)
            history = chat.store.context(turn["thread_id"], secondary_scope=scope)
            if any(t["id"] == turn["id"] for t in history):
                answer = turn["assistant"]
        else:
            answer = _guest(chat, text)
        if not _safe(answer, keys):
            answer = ""
        else:
            answer = clip(answer.strip())
    except Exception:  # noqa: BLE001 - never deliver provider diagnostics or other users' data
        answer = ""
    finally:
        with chat.memory._db(write=True) as db:
            released = db.execute(
                """UPDATE secondary_dispatch SET expires=NULL WHERE request_id=? AND expires>?""",
                (request_id, time()),
            ).rowcount
    return {"reply": answer if released else ""}
