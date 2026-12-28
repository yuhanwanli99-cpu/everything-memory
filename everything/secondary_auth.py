"""Authenticate the Unix bridge separately from the human-only owner confirmation UI."""

import hmac
import json
import re
import secrets
import time
from pathlib import Path
from threading import Lock

from . import group_policy, ha_guard, secondary
from .memory import _now

_CONFIG = Path("/etc/everything-secondary/app.json")
_LOCK = Lock()
_FIELDS = {"mode", "text", "account", "peer", "event_id"}


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS secondary_owner(
        id INTEGER PRIMARY KEY CHECK(id=1), binding BLOB NOT NULL,
        candidate TEXT NOT NULL, first_at TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
        config_id BLOB NOT NULL
    )""")


def _config():
    try:
        config = json.loads(_CONFIG.read_bytes())
        key = bytes.fromhex(config["key"])
        if (
            len(key) == 32
            and type(config["groups"]) is int
            and 0 <= config["groups"] <= 100
            and re.fullmatch(r"[0-9]{4}", config["owner_tail"])
        ):
            return key, config["groups"], config["owner_tail"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, 0, ""


def authorized(headers, payload):
    key, _, _ = _config()
    stamp = headers.get("x-eqq-time", "")
    signature = headers.get("x-eqq-signature", "")
    if (
        not key
        or not re.fullmatch("[0-9]{10}", stamp)
        or abs(time.time() - int(stamp)) > 15
        or not re.fullmatch("[a-f0-9]{64}", signature)
    ):
        return False
    return hmac.compare_digest(
        signature, hmac.digest(key, stamp.encode() + b"\n" + payload, "sha256").hex()
    )


def _config_id():
    key, _, tail = _config()
    return hmac.digest(key, ("config:" + tail).encode(), "sha256") if key else None


def status(memory):
    key, groups, tail = _config()
    with memory._db() as db:
        row = (
            db.execute(
                "SELECT * FROM secondary_owner WHERE id=1 AND config_id=?", (_config_id(),)
            ).fetchone()
            if key
            else None
        )
    pending = bool(row and not row["approved"])
    return {
        "available": bool(key),
        "groups": groups,
        "owner_tail": tail,
        "paired": bool(row and row["approved"]),
        "pending": pending,
        "candidate": row["candidate"] if pending else "",
        "candidate_at": row["first_at"] if row else "",
    }


def change(memory, body):
    if not isinstance(body, dict) or body.get("confirm") is not True or not _config()[0]:
        raise ValueError("小号未配置或未确认。")
    with _LOCK, memory._db(write=True) as db:
        if body.keys() == {"action", "candidate", "confirm"} and body["action"] == "approve":
            if (
                not isinstance(body["candidate"], str)
                or not db.execute(
                    "UPDATE secondary_owner SET approved=1 WHERE id=1 AND approved=0 AND candidate=? AND config_id=?",
                    (body["candidate"], _config_id()),
                ).rowcount
            ):
                raise ValueError("待确认账号已变化，请刷新后核对。")
        elif body == {"action": "revoke", "confirm": True}:
            db.execute("DELETE FROM secondary_owner")
        else:
            raise ValueError("确认方式有误。")
    return status(memory)


def dispatch(chat, body):
    """Only called after request signature and lease checks. Never trust a supplied owner mode."""
    if (
        not isinstance(body, dict)
        or body.keys() != _FIELDS
        or body.get("mode") not in ("candidate", "group", "friend")
    ):
        raise ValueError("小号消息格式错误。")
    ha_guard.allow_write()
    if body["mode"] == "candidate":
        guest = {**body, "mode": "friend"}
        secondary._validate(guest)
        key = _config()[0]
        if not key:
            raise ValueError("小号未配置。")
        binding = hmac.digest(key, ("owner:" + body["account"] + body["peer"]).encode(), "sha256")
        with _LOCK:
            with chat.memory._db(write=True) as db:
                request = secondary.request_key(body["account"], body["event_id"])
                if db.execute(
                    "SELECT 1 FROM secondary_dispatch WHERE request_id=?", (request,)
                ).fetchone():
                    return {"reply": ""}
                config_id = _config_id()
                db.execute("DELETE FROM secondary_owner WHERE config_id<>?", (config_id,))
                db.execute(
                    "INSERT OR IGNORE INTO secondary_owner VALUES(1,?,?,?,0,?)",
                    (binding, secrets.token_hex(16), _now(), config_id),
                )
                row = db.execute("SELECT binding,approved FROM secondary_owner WHERE id=1").fetchone()
            if row["approved"] and hmac.compare_digest(row["binding"], binding):
                return secondary.reply(chat, {**body, "mode": "owner"})
            return secondary.reply(chat, guest)
    if body["mode"] == "group":
        secondary._validate(body)
        with chat.memory._db() as db:
            if not group_policy.longhun_group_enabled(db, body["account"], body["peer"]):
                return {"reply": ""}
        result = secondary.reply(chat, body)
        with chat.memory._db() as db:
            if not group_policy.longhun_group_enabled(db, body["account"], body["peer"]):
                return {"reply": ""}
        return result
    return secondary.reply(chat, body)
