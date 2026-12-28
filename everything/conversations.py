"""Durable local chat history, with one independently claimable summary job per turn."""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from threading import local
from time import time
from uuid import uuid4

from . import care, identity, longterm, people, secondary
from .memory import (
    CHAT_SOURCE,
    LEGACY_EXPIRED,
    PLUGIN_EXPIRED,
    PLUGIN_MODEL,
    Memory,
    _now,
    _number,
    _string,
    _verify_scope,
)

_LEASE_SECONDS = 300
_TURNS = """
    SELECT t.*, (SELECT channel FROM chat_channels WHERE id=t.id) AS channel,
    (SELECT text FROM records WHERE id=t.memory_id AND version>1) AS correction, (
        SELECT group_concat(ref.record_id) FROM chat_refs ref
        JOIN memory_state r ON r.id=ref.record_id AND r.updated_at=ref.updated_at
        WHERE ref.turn_id=t.id AND r.is_current
    ) AS refs FROM chat_turns t
"""


def _title(user):
    return " ".join(user.split())[:32]


def _turn(row):
    # Leases belong only to the worker that obtained them via claim().
    turn = {
        k: value for k, value in dict(row).items() if k not in ("lease_token", "lease_until", "remember")
    }
    turn["summary"] = turn.pop("correction") or turn["summary"]
    turn["refs"] = sorted(map(int, row["refs"].split(","))) if row["refs"] else []
    if turn["model"] == PLUGIN_MODEL and turn["assistant"] in (PLUGIN_EXPIRED, LEGACY_EXPIRED):
        turn["assistant"] = PLUGIN_EXPIRED
        turn["refs"] = []
    if turn["channel"] is None:
        del turn["channel"]
    return turn


def _request_digest(request_id):
    return sha256(request_id.encode("utf-8")).digest()


# Once excluded, an old turn remains visible in history but is not evidence.
# The last two checks also cover revisions made before invalidation was installed.
_CURRENT = """
    NOT EXISTS (SELECT 1 FROM stale_context sc WHERE sc.turn_id=t.id)
    AND NOT EXISTS (
        SELECT 1 FROM longterm_turns lt WHERE lt.turn_id=t.id AND (
          lt.revision<>(SELECT revision FROM longterm_meta WHERE id=1)
          OR (EXISTS(SELECT 1 FROM qq_chat_sessions q WHERE q.thread_id=t.thread_id)
              AND NOT EXISTS(SELECT 1 FROM qq_identity i WHERE i.thread_id=t.thread_id))
        )
    )
    AND NOT (t.remember=1 AND t.summary_status='disabled')
    AND NOT EXISTS (SELECT 1 FROM records r WHERE r.id=t.memory_id AND r.version>1)
    AND NOT EXISTS (
        SELECT 1 FROM chat_refs c JOIN memory_state r ON r.id=c.record_id
        WHERE c.turn_id=t.id AND (c.updated_at<>r.updated_at OR NOT r.is_current)
    )
"""


def _check_context(db, thread_id, turns, expected_identity, expected_people, expected_layers):
    if expected_identity is not None and identity.snapshot(db) != expected_identity:
        raise ValueError("跨端身份已变化，请重新发送。")
    if expected_people is not None and people.revision(db) != expected_people:
        raise ValueError("人物关系已变化，请重新发送。")
    if expected_layers is not None and longterm.revision(db) != expected_layers:
        raise ValueError("社交记忆或交流偏好已变化，请重新发送。")
    for prior_id in turns or ():
        if not db.execute(
            "SELECT 1 FROM chat_turns t WHERE t.id=? AND t.thread_id=? AND " + _CURRENT,
            (prior_id, thread_id),
        ).fetchone():
            raise ValueError("近期对话引用的记忆已变化，请重新发送")
        if db.execute("SELECT 1 FROM longterm_turns WHERE turn_id=?", (prior_id,)).fetchone():
            expected_layers = longterm.revision(db)
    return expected_layers


def _check_feedback(db, expected_feedback):
    for rid, observed in (expected_feedback or {}).items():
        now = db.execute(
            "SELECT id FROM memory_state WHERE target_id=? AND is_current ORDER BY id",
            (rid,),
        )
        if observed != [r[0] for r in now]:
            raise ValueError("回答依据的反馈已变化，请重新发送")


def _check_route(db, thread_id, qq_peer, secondary_scope):
    # A conversation belongs to its first turn, including older threads that
    # accepted some web replies before the secondary route was enforced.
    route = db.execute(
        """SELECT qq_peer,secondary_scope FROM chat_channels
           WHERE thread_id=? ORDER BY id LIMIT 1""",
        (thread_id,),
    ).fetchone()
    if route is None:
        raise KeyError("没有找到会话")
    if route["qq_peer"] != qq_peer or route["secondary_scope"] != secondary_scope:
        raise ValueError("不能从其他入口续写 QQ 会话")


def _check_request(db, request_id, *, qq_peer=None, secondary_scope=None):
    secondary.check_request(db, request_id, secondary_scope)
    digest = _request_digest(request_id)
    if db.execute("SELECT 1 FROM forgotten_chat_requests WHERE digest=?", (digest,)).fetchone():
        raise ValueError("该请求关联的会话已删除，请使用新的请求编号")
    if db.execute("SELECT 1 FROM qq_identity_events WHERE digest=?", (digest,)).fetchone():
        raise ValueError("该请求已经处理过")
    attempt = db.execute(
        "SELECT peer,expires FROM qq_chat_attempts WHERE digest=?", (digest,)
    ).fetchone()
    if qq_peer is None:
        if attempt:
            raise ValueError("该消息已尝试处理，为避免重复请求不会再次发送")
    elif not attempt or attempt["peer"] != qq_peer or attempt["expires"] <= time():
        raise ValueError("QQ 消息的处理权已失效")


class Conversations:
    def __init__(self, memory: Memory):
        self.memory = memory
        self._claims = local()

    def threads(self):
        with self.memory._db() as db:
            rows = db.execute(
                """SELECT first.thread_id AS id, first.user, last.created_at AS updated_at, turn_count,
                          (SELECT channel FROM chat_channels WHERE id=first.id) AS channel
                   FROM (
                       SELECT min(id) AS start, max(id) AS end, count(*) AS turn_count
                       FROM chat_turns GROUP BY thread_id
                   ) t JOIN chat_turns first ON first.id=t.start
                       JOIN chat_turns last ON last.id=t.end
                   ORDER BY last.id DESC"""
            )
            return [
                {
                    "id": row["id"],
                    "title": _title(row["user"]),
                    "updated_at": row["updated_at"],
                    "turn_count": row["turn_count"],
                    **({"channel": row["channel"]} if row["channel"] else {}),
                }
                for row in rows
            ]

    def get(self, thread_id: str):
        thread_id = _string(thread_id, "会话编号", 128)
        with self.memory._db() as db:
            rows = db.execute(_TURNS + " WHERE thread_id=? ORDER BY id", (thread_id,))
            turns = [_turn(r) for r in rows]
        if not turns:
            raise KeyError("没有找到会话")
        return {
            "id": thread_id,
            "title": _title(turns[0]["user"]),
            "updated_at": turns[-1]["created_at"],
            "turns": turns,
            **({"channel": turns[0]["channel"]} if turns[0].get("channel") else {}),
        }

    def context(self, thread_id, *, qq_peer=None, secondary_scope=None):
        """Only current conversation pairs are eligible for the short-term window."""
        thread_id = _string(thread_id, "会话编号", 128)
        with self.memory._db() as db:
            _check_route(db, thread_id, qq_peer, secondary_scope)
            rows = db.execute(
                f"""SELECT t.id,t.user,t.assistant,t.model,t.memory_id,t.created_at FROM chat_turns t
                    WHERE t.thread_id=? AND t.model<>? AND {_CURRENT}
                    AND (SELECT secondary_scope FROM chat_channels WHERE id=t.id) IS ?
                    ORDER BY t.id DESC LIMIT 6""",
                (thread_id, PLUGIN_MODEL, secondary_scope),
            )
            return rows.fetchall()[::-1]

    def check_context(self, thread_id, turns, versions, layers):
        """Reject a revoked projection before sending it to the model as well as at commit."""
        with self.memory._db() as db:
            for rid, stamp in versions.items():
                if not db.execute(
                    "SELECT 1 FROM memory_state WHERE id=? AND is_current AND updated_at=?",
                    (rid, stamp),
                ).fetchone():
                    raise ValueError("回答依据的记忆已变化，请重新发送")
            _check_feedback(db, versions.outcomes)
            return _check_context(db, thread_id, turns, versions.identity, versions.people, layers)

    def by_request(self, request_id: str, *, reject_deleted=False, secondary_scope=None):
        request_id = _string(request_id, "请求编号", 256)
        with self.memory._db() as db:
            if reject_deleted:
                _check_request(db, request_id, secondary_scope=secondary_scope)
            row = db.execute(_TURNS + " WHERE request_id=?", (request_id,)).fetchone()
            return _turn(row) if row else None

    def current_qq_reply(self, turn):
        """Recheck evidence and thread after replication and QQ authentication delays."""
        with self.memory._db() as db:
            row = db.execute(_TURNS + " WHERE t.id=? AND " + _CURRENT, (turn["id"],)).fetchone()
            if not row or row["channel"] != "qq":
                return False
            current = _turn(row)
            return all(current[k] == turn[k] for k in ("assistant", "refs", "request_id", "thread_id"))

    @contextmanager
    def qq_dispatch(self, bot: str, user: str, request_id: str):
        """Reserve one trusted event across processes, without locking SQLite during inference."""
        peer = _request_digest(bot)
        digest = _request_digest(request_id)
        with self.memory._db(write=True) as db:
            _check_request(db, request_id)
            route = db.execute("SELECT thread_id FROM qq_chat_sessions WHERE peer=?", (peer,)).fetchone()
            thread_id = route["thread_id"] if route else None
            old = db.execute(_TURNS + " WHERE request_id=?", (request_id,)).fetchone()
            if old:
                if old["channel"] != "qq" or old["thread_id"] != thread_id or old["user"] != user:
                    raise ValueError("QQ 消息编号已对应另一条消息或入口")
            else:
                # After a crash, release the peer for different events. Never resend the old one.
                now = time()
                db.execute(
                    "UPDATE qq_chat_attempts SET peer=NULL,expires=NULL WHERE peer=? AND expires<=?",
                    (peer, now),
                )
                if db.execute("SELECT 1 FROM qq_chat_attempts WHERE peer=?", (peer,)).fetchone():
                    raise BlockingIOError("该 QQ 会话正在处理上一条消息，请稍后重试")
                db.execute(
                    "INSERT INTO qq_chat_attempts(digest,peer,expires) VALUES(?,?,?)",
                    (digest, peer, now + _LEASE_SECONDS),
                )
        try:
            yield peer, thread_id, _turn(old) if old else None
        except BaseException:
            if not old:
                with self.memory._db(write=True) as db:
                    db.execute(
                        "UPDATE qq_chat_attempts SET peer=NULL,expires=NULL WHERE digest=?", (digest,)
                    )
            raise

    def append(
        self,
        thread_id: str | None,
        user: str,
        assistant: str,
        model: str,
        request_id: str,
        remember: bool = True,
        *,
        expected_records: dict[int, str] | None = None,
        expected_context: list[int] | None = None,
        expected_feedback: dict[int, list[int]] | None = None,
        expected_identity=None,
        expected_people=None,
        expected_layers=None,
        followup=None,
        new_thread_id: str | None = None,
        _qq_peer: bytes | None = None,
        _secondary_scope: bytes | None = None,
    ):
        if thread_id is not None:
            thread_id = _string(thread_id, "会话编号", 128)
        _string(user, "用户原话", 100000)
        _string(assistant, "助手回复", 100000)
        model = _string(model, "模型名称", 256)
        request_id = _string(request_id, "请求编号", 256)
        if type(remember) is not bool:
            raise ValueError("是否记忆必须是布尔值")
        with self.memory._db(write=True) as db:
            _check_request(db, request_id, qq_peer=_qq_peer, secondary_scope=_secondary_scope)
            old = db.execute(_TURNS + " WHERE request_id=?", (request_id,)).fetchone()
            if old:
                # Concurrent redeliveries may have received different model completions.
                if db.execute("SELECT 1 FROM longterm_turns WHERE turn_id=?", (old["id"],)).fetchone():
                    _check_context(db, old["thread_id"], [old["id"]], None, None, None)
                if (
                    old["channel"] is not None
                    or _qq_peer is not None
                    or _secondary_scope is not None
                    or (thread_id is not None and old["thread_id"] != thread_id)
                    or old["user"] != user
                    or old["remember"] != remember
                ):
                    raise ValueError("请求编号已对应另一条消息")
                _check_route(db, old["thread_id"], _qq_peer, _secondary_scope)
                return _turn(old)
            new_thread = thread_id is None
            if new_thread:
                thread_id = new_thread_id or uuid4().hex
                if (
                    new_thread_id
                    and db.execute(
                        "SELECT 1 FROM chat_turns WHERE thread_id=?", (new_thread_id,)
                    ).fetchone()
                ):
                    raise ValueError("会话编号冲突，请重新发送")
            else:
                _check_route(db, thread_id, _qq_peer, _secondary_scope)
            expected_layers = _check_context(
                db, thread_id, expected_context, expected_identity, expected_people, expected_layers
            )
            _check_feedback(db, expected_feedback)
            status = "pending" if remember else "disabled"
            turn_id = db.execute(
                """INSERT INTO chat_turns(
                       thread_id,request_id,user,assistant,model,created_at,remember,summary_status
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (thread_id, request_id, user, assistant, model, _now(), remember, status),
            ).lastrowid
            if expected_layers is not None:
                db.execute("INSERT INTO longterm_turns VALUES (?,?)", (turn_id, expected_layers))
            if _qq_peer is not None:
                if new_thread:
                    db.execute(
                        "INSERT INTO qq_chat_sessions(peer,thread_id,first_turn) VALUES(?,?,?)",
                        (_qq_peer, thread_id, turn_id),
                    )
                db.execute("DELETE FROM qq_chat_attempts WHERE digest=?", (_request_digest(request_id),))
            # Recheck every source after model generation and commit the reply with its links.
            for rid, stamp in (expected_records or {}).items():
                inserted = db.execute(
                    """INSERT INTO chat_refs(turn_id,record_id,updated_at)
                       SELECT ?,id,updated_at FROM memory_state
                       WHERE id=? AND is_current AND updated_at=?""",
                    (turn_id, _number(rid), _string(stamp, "记忆时间", 64)),
                )
                if inserted.rowcount != 1:
                    raise ValueError("回答依据的记忆已变化，请重新发送")
            if followup:
                care.commit(db, followup, turn_id)
            return _turn(self._row(db, turn_id))

    @staticmethod
    def _row(db, turn_id):
        row = db.execute(_TURNS + " WHERE id=?", (_number(turn_id, "轮次编号"),)).fetchone()
        if row is None:
            raise KeyError("没有找到聊天轮次")
        return row

    def claim(self):
        """Reserve one pending or abandoned job. No write lock survives the model call."""
        with self.memory._db(write=True) as db:
            now = time()
            job = db.execute(
                """SELECT id FROM chat_turns WHERE summary_status IN ('pending','processing')
                   AND (lease_until IS NULL OR lease_until<=?) ORDER BY id LIMIT 1""",
                (now,),
            ).fetchone()
            if job is None:
                return None
            token = uuid4().hex
            expires = now + _LEASE_SECONDS
            db.execute(
                """UPDATE chat_turns SET summary_status='processing',lease_token=?,lease_until=?
                   WHERE id=?""",
                (token, expires, job["id"]),
            )
            # Same-thread callers may omit a token, but cannot complete a different worker's job.
            self._claims.active = {
                key: lease
                for key, lease in getattr(self._claims, "active", {}).items()
                if lease[1] > now
            }
            self._claims.active[job["id"]] = (token, expires)
            return {**_turn(self._row(db, job["id"])), "lease_token": token}

    def _check_claim(self, row, lease_token):
        active = getattr(self._claims, "active", {})
        if lease_token is None and row["id"] in active:
            lease_token = active[row["id"]][0]
        if (
            row["summary_status"] != "processing"
            or lease_token != row["lease_token"]
            or row["lease_until"] <= time()
        ):
            raise ValueError("摘要任务已结束、超时或已被其他进程领取")

    def finish(
        self,
        turn_id: int,
        summary: str,
        quote: str = "",
        kind: str = "note",
        *,
        lease_token=None,
    ):
        if kind not in ("note", "plan", "decision", "hypothesis"):
            raise ValueError("无效的摘要类型")
        if isinstance(summary, str) and not summary.strip():
            summary = quote = None
        else:
            summary = _string(summary, "摘要", 4000)
            quote = _string(quote, "用户原话", 4000)
            text = f"用户原话「{quote}」\nAI 摘要（待核实） {summary}"
            # Vectorize outside the transaction. Validate the lease and evidence when committing.
            prepared = self.memory._prepare(text)
        with self.memory._db(write=True) as db:
            row = self._row(db, turn_id)
            self._check_claim(row, lease_token)
            memory_id = None
            if summary:
                if quote not in row["user"]:
                    raise ValueError("引用必须逐字出自本轮用户原话")
                memory_id = self.memory._write_record(
                    db, prepared, text, kind, "agent", CHAT_SOURCE, f"turn:{turn_id}"
                )
            db.execute(
                """UPDATE chat_turns SET summary_status=?,summary=?,quote=?,memory_id=?,
                       lease_token=NULL,lease_until=NULL WHERE id=?""",
                ("done" if summary else "skipped", summary, quote, memory_id, turn_id),
            )
            care.on_summary(db, memory_id, quote, kind, row)
            getattr(self._claims, "active", {}).pop(turn_id, None)
            return _turn(self._row(db, turn_id))

    def fail(self, turn_id: int, error: str, *, lease_token=None):
        error = _string(error, "错误信息", 1024)
        with self.memory._db(write=True) as db:
            self._check_claim(self._row(db, turn_id), lease_token)
            db.execute(
                """UPDATE chat_turns SET summary_status='failed',error=?,
                       lease_token=NULL,lease_until=NULL WHERE id=?""",
                (error, turn_id),
            )
            getattr(self._claims, "active", {}).pop(turn_id, None)
            return _turn(self._row(db, turn_id))

    def retry(self, turn_id: int):
        with self.memory._db(write=True) as db:
            if self._row(db, turn_id)["summary_status"] != "failed":
                raise ValueError("只能重试失败的摘要任务")
            db.execute(
                "UPDATE chat_turns SET summary_status='pending',error=NULL WHERE id=?", (turn_id,)
            )
            return _turn(self._row(db, turn_id))

    def forget(
        self,
        thread_id: str,
        confirm=False,
        expected_ids=None,
        expected_count=None,
        expected_versions=None,
    ):
        thread_id = _string(thread_id, "会话编号", 128)
        if type(confirm) is not bool:
            raise ValueError("是否确认必须是布尔值")
        with self.memory._db(write=confirm) as db:
            count = db.execute(
                "SELECT count(*) FROM chat_turns WHERE thread_id=?", (thread_id,)
            ).fetchone()[0]
            if count == 0:
                raise KeyError("没有找到会话")
            rows = db.execute(
                """WITH roots AS (
                       SELECT memory_id AS id FROM chat_turns WHERE thread_id=? AND memory_id IS NOT NULL
                   )
                   SELECT id,version FROM records
                   WHERE id IN (SELECT id FROM roots) OR target_id IN (SELECT id FROM roots)
                   ORDER BY id""",
                (thread_id,),
            ).fetchall()
            ids = [row["id"] for row in rows]
            versions = [row["version"] for row in rows]
            if expected_count is not None and _number(expected_count, "轮次数") != count:
                raise ValueError("聊天轮次已变化，请重新预览删除范围")
            _verify_scope(ids, versions, expected_ids, expected_versions)
            if not confirm:
                return {"deleted": False, "ids": ids, "versions": versions, "turn_count": count}
            db.executemany(
                "INSERT INTO forgotten_chat_requests(digest) VALUES(?)",
                (
                    (_request_digest(row["request_id"]),)
                    for row in db.execute(
                        "SELECT request_id FROM chat_turns WHERE thread_id=?", (thread_id,)
                    )
                ),
            )
            db.execute(
                "DELETE FROM records WHERE id IN (SELECT memory_id FROM chat_turns WHERE thread_id=?)",
                (thread_id,),
            )
            db.execute("DELETE FROM chat_turns WHERE thread_id=?", (thread_id,))
            return {"deleted": confirm, "ids": ids, "turn_count": count}
