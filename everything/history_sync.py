"""Control of signed group history delivery, independent of QQ chats and replies."""

from __future__ import annotations

import json
from threading import Lock

from . import group_summary, ha_guard, history
from .memory import _now, _number

_LOCK = Lock()
_KEYS = (
    "groups",
    "finished",
    "paused",
    "errors",
    "pages",
    "scanned",
    "accepted",
    "duplicate",
    "filtered",
    "conflict",
    "forgotten",
)
_PHASES = ("waiting", "running", "complete", "partial", "error")


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS history_control(
           id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
           run_id INTEGER NOT NULL DEFAULT 1, updated_at TEXT, progress TEXT
       )""")
    db.execute("INSERT OR IGNORE INTO history_control(id) VALUES(1)")


def _state(memory, *, full=False):
    with memory._db() as db:
        row = db.execute("SELECT * FROM history_control WHERE id=1").fetchone()
    status = {"enabled": bool(row["enabled"]), "run_id": row["run_id"]}
    if full:
        status.update(dict.fromkeys(_KEYS, 0))
        status.update(phase="waiting", updated_at=row["updated_at"])
        status.update(json.loads(row["progress"] or "{}"))
        if not status["enabled"]:
            status["phase"] = "paused"
    return status


def _hold(memory):
    # Full HA resync is bounded by MAX_WIRE (128 MiB), even if incremental
    # transmission is currently small. Leave space for indexing and live writes.
    health = ha_guard.health() or {}
    if health.get("role") == "promoted" or health.get("witness") == "assisting":
        return "当前处于主备保护状态，恢复双机同步后继续拉取。"
    if not ha_guard.primary():
        return ""
    lag = health.get("last_check_seconds")
    if not health.get("lease_valid") or lag is None or lag >= 3:
        return "主备同步正在追赶，暂缓新页，恢复后自动继续。"
    with memory._db() as db:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
    if pages * (size + 8) + 88 >= 96 * 1024 * 1024:
        return "剩余整库同步容量不足，已保留断点。"
    return ""


def overview(memory):
    info = _state(memory, full=True)
    return {
        **info,
        **history.stats(memory),
        **history.coverage(memory),
        "hold": _hold(memory) if info["enabled"] else "",
    }


def change(memory, body):
    if (
        not isinstance(body, dict)
        or body.keys() != {"action", "confirm", "run_id"}
        or body.get("confirm") is not True
        or body["action"] not in ("pause", "resume", "rescan")
    ):
        raise ValueError("请确认群历史操作。")
    run_id = _number(body["run_id"])
    with _LOCK, memory._db(write=True) as db:
        if body["action"] == "rescan":
            changed = db.execute(
                "UPDATE history_control SET run_id=run_id+1,progress=NULL,updated_at=NULL,enabled=1 WHERE id=1 AND run_id=?",
                (run_id,),
            )
        else:
            changed = db.execute(
                "UPDATE history_control SET enabled=? WHERE id=1 AND run_id=?",
                (body["action"] == "resume", run_id),
            )
        if not changed.rowcount:
            raise ValueError("历史任务已变化，请刷新后重试。")
    return overview(memory)


def _progress(memory, data):
    if (
        not isinstance(data, dict)
        or data.keys() != {*_KEYS, "phase"}
        or data["phase"] not in _PHASES
        or any(type(data[k]) is not int or not 0 <= data[k] < 2**53 for k in _KEYS)
        or data["finished"] + data["errors"] + data["paused"] > data["groups"]
    ):
        raise ValueError("历史进度无效。")
    with memory._db(write=True) as db:
        db.execute(
            "UPDATE history_control SET progress=?,updated_at=? WHERE id=1",
            (json.dumps(data, separators=(",", ":")), _now()),
        )


def dispatch(chat, body):
    """Only the signed, pinned bridge may submit historical pages. There is no send path."""
    if not isinstance(body, dict) or body.get("mode") not in ("plan", "page", "poll", "report"):
        raise ValueError("历史投递类型无效。")
    memory = chat.memory
    ha_guard.allow_write()
    with _LOCK:
        info = _state(memory)
        result = {"ok": True, **info}
        if body["mode"] != "report" and info["enabled"] and _hold(memory):
            return {**result, "enabled": False, "stopped": True}
        if body == {"mode": "poll"}:
            return result
        if body["mode"] == "plan":
            groups = body.get("groups")
            if (
                body.keys() != {"mode", "account", "groups"}
                or not isinstance(groups, list)
                or len(groups) > 3000
                or not all(
                    isinstance(s, str) and group_summary._HASH.fullmatch(s)
                    for s in [body["account"], *groups]
                )
            ):
                raise ValueError("历史群范围无效。")
            with memory._db(write=True) as db:
                # A signed plan can identify a group that did not exist in the
                # image. Expose its off switch without accepting any content.
                if db.execute("SELECT 1 FROM restored_group_pause LIMIT 1").fetchone():
                    db.executemany(
                        """INSERT OR IGNORE INTO group_controls(account,grp,enabled)
                           SELECT ?1,?2,0 WHERE EXISTS (
                               SELECT 1 FROM restored_group_pause WHERE digest=erasure_digest(?1,?2))""",
                        ((body["account"], group) for group in groups),
                    )
                paused = {
                    r[0]
                    for r in db.execute(
                        "SELECT grp FROM group_controls WHERE account=? AND enabled=0",
                        (body["account"],),
                    )
                }
            return {**result, "blocked": [i for i, g in enumerate(groups) if g in paused]}
        if not info["enabled"] or _number(body.get("run_id")) != info["run_id"]:
            return {**result, "stopped": True}
        if body.keys() == {"mode", "run_id", "progress"} and body["mode"] == "report":
            _progress(memory, body["progress"])
            return result
        if body.keys() == {"mode", "run_id", "data"} and body["mode"] == "page":
            receipt = history.ingest(memory, body["data"])
            if not receipt["paused"] and body["data"]["done"]:
                chat.wake.set()
            return {**result, **receipt}
        raise ValueError("历史投递格式无效。")
