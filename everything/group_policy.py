"""Scope switches and receipts. This module cannot send QQ messages."""

import hashlib
import json
import re
from datetime import datetime
from time import time

from . import group_summary, longterm
from .text_guard import sensitive

HASH = re.compile("[a-f0-9]{64}")


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS restored_group_pause(
        digest BLOB PRIMARY KEY CHECK(length(digest)=32)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS group_controls (
        account TEXT NOT NULL, grp TEXT NOT NULL, enabled INTEGER NOT NULL,
        PRIMARY KEY(account,grp))""")
    db.execute("""CREATE TABLE IF NOT EXISTS official_intake (
        account TEXT PRIMARY KEY, enabled INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS longterm_turns (
        turn_id INTEGER PRIMARY KEY REFERENCES chat_turns(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL)""")


def _key(*parts):
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def account_for(bot):
    return _key("everything:qq:group:account:v1", bot.app_id) if bot else None


def official_enabled(db, account):
    return (
        db.execute("SELECT 1 FROM official_intake WHERE account=? AND enabled=1", (account,)).fetchone()
        is not None
    )


def longhun_group_enabled(db, account, group):
    return (
        db.execute(
            """SELECT 1 FROM group_controls WHERE account=?1 AND grp=?2 AND enabled=0
               UNION ALL SELECT 1 FROM restored_group_pause WHERE digest=erasure_digest(?1,?2) LIMIT 1""",
            (account, group),
        ).fetchone()
        is None
    )


def _digest(value):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise ValueError("请核对群范围。")
    return value


def official_event(event, bot):
    """Normalize an authenticated GROUP_AT_MESSAGE_CREATE, never a C2C owner identity."""
    from examples.qq_official import OPEN_ID, RICH_FIELDS

    if (
        not bot
        or not bot.enabled
        or not isinstance(event, dict)
        or event.get("t") != "GROUP_AT_MESSAGE_CREATE"
        or type(event.get("op")) is not int
        or event["op"] != 0
        or str(event.get("app_id", bot.app_id)) != bot.app_id
    ):
        return None
    data = event.get("d")
    if not isinstance(data, dict) or not isinstance(data.get("author"), dict):
        return None
    author = data["author"]
    group, member = data.get("group_openid"), author.get("member_openid")
    if author.get("bot", False) is not False or any(
        not isinstance(x, str) or x in (".", "..") or not OPEN_ID.fullmatch(x) for x in (group, member)
    ):
        return None
    if any(type(data.get(k, 0)) is not int or data.get(k, 0) for k in ("message_type", "msg_type")):
        return None
    if any(data.get(k) not in (None, "", []) for k in RICH_FIELDS - {"mentions"}):
        return None
    mid, text = data.get("id"), data.get("content")
    if not isinstance(mid, str) or not re.fullmatch(r"[!-~]{1,512}", mid):
        return None
    try:
        stamp = datetime.fromisoformat(data.get("timestamp"))
        if not stamp.tzinfo or not time() - 3300 < stamp.timestamp() < time() + 60:
            return None
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    if not isinstance(text, str) or len(text) > 1700:
        return None
    text = re.sub(r"^\s*<@!?[A-Za-z0-9_.-]{1,128}>\s*", "", text).strip()
    if (
        not text
        or sensitive(text)
        or bot.secret in text
        or "<@" in text
        or re.search(r"绑定\s*[A-Z2-9]{5}\s*[-‐‑‒–—−]?\s*[A-Z2-9]{5}", text, re.IGNORECASE)
        or re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", text, re.IGNORECASE)
    ):
        return None
    account = account_for(bot)
    grp = _key("qq:g", account, group)
    speaker = _key("qq:s", grp, member)
    return {
        "account": account,
        "group": grp,
        "speaker": speaker,
        "event_id": _key("qq:e", speaker, mid),
        "text": text,
    }


def overview(memory, account):
    with memory._db() as db:
        enabled = official_enabled(db, account)
        rows = db.execute("""
            WITH observed AS (
                SELECT account,grp,COUNT(*) AS received,MAX(created_at) AS latest,
                       SUM(status IN ('pending','processing')) AS queued,
                       SUM(status='failed') AS failed, SUM(status='done') AS done
                FROM group_summary_queue GROUP BY account,grp
            ), scopes AS (
                SELECT account,grp FROM observed UNION SELECT account,grp FROM group_controls
            )
            SELECT s.account,s.grp AS 'group',o.latest,COALESCE(o.received,0) AS received,
                   COALESCE(o.queued,0) AS queued,COALESCE(o.failed,0) AS failed,
                   COALESCE(o.done,0) AS done,COALESCE(c.enabled,1) AS enabled,
                   EXISTS(SELECT 1 FROM official_intake i WHERE i.account=s.account) AS official
            FROM scopes s LEFT JOIN observed o USING(account,grp)
                LEFT JOIN group_controls c USING(account,grp)
            ORDER BY latest DESC,s.account,s.grp
        """)
        scopes = [dict(row) for row in rows]
    return {
        "official_available": bool(account),
        "official_enabled": enabled,
        "groups": scopes,
        "queue": group_summary.stats(memory),
    }


def _fields(body, *keys):
    if not isinstance(body, dict) or set(body) != set(keys):
        raise ValueError("操作字段不正确。")


def change(memory, account, body):
    action = body.get("action") if isinstance(body, dict) else None
    if action == "retry":
        _fields(body, "action")
        return group_summary.retry(memory)
    if action == "official":
        _fields(body, "action", "enabled")
        if not account or type(body["enabled"]) is not bool:
            raise ValueError("请先连接 QQ 官方机器人。")
        with memory._db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO official_intake VALUES (?,?)", (account, body["enabled"]))
        return {"ok": True}
    if action not in ("switch", "forget_scope"):
        return longterm.change(memory, body)
    option = "enabled" if action == "switch" else "confirm"
    _fields(body, "action", "account", "group", option)
    owner, group = _digest(body["account"]), _digest(body["group"])
    if type(body[option]) is not bool or (option == "confirm" and body[option] is not True):
        raise ValueError("请先确认要操作的范围。")
    with memory._db(write=True) as db:
        if not db.execute(
            """SELECT 1 FROM group_controls WHERE account=?1 AND grp=?2
               UNION ALL SELECT 1 FROM group_summary_queue WHERE account=?1 AND grp=?2
               UNION ALL SELECT 1 FROM restored_group_pause WHERE digest=erasure_digest(?1,?2) LIMIT 1""",
            (owner, group),
        ).fetchone():
            raise KeyError()
        db.execute(
            "INSERT OR REPLACE INTO group_controls VALUES (?,?,?)",
            (owner, group, body.get("enabled", False)),
        )
        if body.get("enabled"):
            db.execute(
                "DELETE FROM restored_group_pause WHERE digest=erasure_digest(?,?)", (owner, group)
            )
        if action == "forget_scope":
            return {"ok": True, "removed": longterm.forget_scope(db, owner, group)}
        return {"ok": True}


def recall(memory, body):
    _fields(body, "account", "group", "speaker", "query")
    account, group, speaker = (_digest(body[k]) for k in ("account", "group", "speaker"))
    query = body["query"]
    if not isinstance(query, str) or not 0 < len(query.strip()) <= 1500 or sensitive(query):
        raise ValueError("请使用普通群文字检索。")
    with memory._db() as db:
        if (
            not longhun_group_enabled(db, account, group)
            or db.execute("SELECT 1 FROM official_intake WHERE account=?", (account,)).fetchone()
        ):
            return {"context": ""}
        revision = longterm.revision(db)
    value = longterm.context(memory, query[:1024], account=account, group=group, speaker=speaker)
    with memory._db() as db:
        if (
            revision != longterm.revision(db)
            or not longhun_group_enabled(db, account, group)
            or db.execute("SELECT 1 FROM official_intake WHERE account=?", (account,)).fetchone()
        ):
            return {"context": ""}
    return {"context": value}
