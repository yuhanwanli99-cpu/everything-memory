"""Authenticate the Unix bridge separately from the human-only owner confirmation UI."""

import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from . import group_policy, ha_guard, secondary
from .memory import _now

_CONFIG = Path("/etc/everything-secondary/app.json")
_CANDIDATES = Lock()
_FIELDS = {"mode", "text", "account", "peer", "event_id"}
_ROUTE = ("account", "peer", "event_id")


@dataclass(frozen=True)
class _OwnerReply:
    """Never serialize an unchecked owner response, even during a rolling upgrade."""

    text: str
    delivery: str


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


def _config_id(config=None):
    key, _, tail = config or _config()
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
    with memory._db(write=True) as db:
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
            # Invalidate the owner's active reservation before an outstanding
            # model call can append. Never wait for the provider to revoke access.
            db.execute(
                "UPDATE secondary_dispatch SET expires=NULL WHERE guest=0 AND expires IS NOT NULL"
            )
        else:
            raise ValueError("确认方式有误。")
    return status(memory)


def _binding(key, body):
    return hmac.digest(key, ("owner:" + body["account"] + body["peer"]).encode(), "sha256")


def _ticket(key, candidate, request):
    # A fresh candidate is assigned on every new approval cycle, even for
    # the same peer. The bridge only sees an opaque, single-event projection.
    message = ("delivery:" + candidate + ":" + request).encode("ascii")
    return hmac.digest(key, message, "sha256").hex()


def current(memory, body):
    """Read-only check immediately before handoff. No text, new model call or replay."""
    from .conversations import _CURRENT

    if (
        not isinstance(body, dict)
        or body.keys() != {*_ROUTE, "delivery"}
        or not all(
            isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in body.values()
        )
    ):
        raise ValueError("小号投递凭据无效。")
    config = _config()
    key = config[0]
    if not key or not ha_guard.permitted(2):
        return False
    request = secondary.request_key(body["account"], body["event_id"])
    with memory._db() as db:
        row = db.execute(
            f"""SELECT o.candidate FROM secondary_owner o, secondary_dispatch d
                JOIN chat_turns t USING(request_id)
                WHERE o.id=1 AND o.approved=1 AND o.binding=? AND o.config_id=?
                AND d.request_id=? AND d.guest=0 AND d.expires IS NULL AND d.received>=?
                AND {_CURRENT}""",
            (_binding(key, body), _config_id(config), request, time.time() - 120),
        ).fetchone()
    return bool(row and hmac.compare_digest(_ticket(key, row[0], request), body["delivery"]))


def finish(memory, body, result, synced=True):
    """Run after the replica wait, with the authorization that actually generated the answer."""
    if isinstance(result, _OwnerReply):
        check = {field: body[field] for field in _ROUTE}
        if not current(memory, {**check, "delivery": result.delivery}):
            return {"reply": ""}, None
        notice = "" if synced else "【本条异地同步暂未确认】\n"
        return {"reply": secondary.clip(notice + result.text)}, result.delivery
    if body["mode"] == "group" and result["reply"]:
        with memory._db() as db:
            if not group_policy.longhun_group_enabled(db, body["account"], body["peer"]):
                return {"reply": ""}, None
    return result, None


def dispatch(chat, body):
    """Synchronous entry point for callers without a separate replication wait."""
    return finish(chat.memory, body, prepare(chat, body))[0]


def prepare(chat, body):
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
        # Preserve ordering between messages, independently of UI revocation.
        with _CANDIDATES:
            config = _config()
            key = config[0]
            if not key:
                raise ValueError("小号未配置。")
            binding = _binding(key, body)
            with chat.memory._db(write=True) as db:
                request = secondary.request_key(body["account"], body["event_id"])
                if db.execute(
                    "SELECT 1 FROM secondary_dispatch WHERE request_id=?", (request,)
                ).fetchone():
                    return {"reply": ""}
                config_id = _config_id(config)
                db.execute("DELETE FROM secondary_owner WHERE config_id<>?", (config_id,))
                db.execute(
                    "INSERT OR IGNORE INTO secondary_owner VALUES(1,?,?,?,0,?)",
                    (binding, secrets.token_hex(16), _now(), config_id),
                )
                row = db.execute(
                    "SELECT binding,approved,candidate FROM secondary_owner WHERE id=1"
                ).fetchone()
            if row["approved"] and hmac.compare_digest(row["binding"], binding):
                candidate = row["candidate"]
                result = secondary.reply(chat, {**body, "mode": "owner"}, candidate=candidate)
                if result["reply"]:
                    return _OwnerReply(result["reply"], _ticket(key, candidate, request))
                return result
            return secondary.reply(chat, guest)
    if body["mode"] == "group":
        secondary._validate(body)
        with chat.memory._db() as db:
            if not group_policy.longhun_group_enabled(db, body["account"], body["peer"]):
                return {"reply": ""}
    return secondary.reply(chat, body)
