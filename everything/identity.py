"""One QQ conversation can be attributed to the owner of the trusted web UI.

The open QQ gateway requires a confirmed thread for personal memory access.
It never selects a reply destination or authenticates an event. Only the verified QQ gateway may
call consume(). Do not expose that operation on the web or through MCP.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import UTC, datetime
from hashlib import sha256
from time import time

_TTL = 300
_ATTEMPTS = 5
# Exclude S so an unlucky group ending in "SK-" cannot be mistaken for a
# credential by the upstream QQ adapter. Keep 32 symbols for 120 random bits.
_ALPHABET = "023456789ABCDEFGHJKLMNPQRTUVWXYZ"
_BOT = re.compile("[a-f0-9]{32}")
_REQUEST = re.compile("[a-f0-9]{8}-[a-f0-9]{4}-5[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
_FULL = re.compile(rf"EVQ1-(?:[{_ALPHABET}]{{6}}-){{4}}1QVE")
# Mark both ends. Reject even a clipped or quoted proof at ordinary text inputs.
_BARE = re.compile(rf"[{_ALPHABET}]{{6}}(?:-[{_ALPHABET}]{{6}}){{3}}")
_INVISIBLE = re.compile(
    r"[\s\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff]"
)
_DASHES = str.maketrans("‐‑‒–—−", "------")

# The only association is to a local application thread. No raw QQ identity,
# challenge text, conversation title or delivery destination is stored here.
_STATE = """
CREATE TABLE IF NOT EXISTS qq_identity (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    revision INTEGER NOT NULL DEFAULT 0,
    generation INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT REFERENCES qq_chat_sessions(thread_id),
    confirmed_at REAL,
    pending_thread_id TEXT REFERENCES qq_chat_sessions(thread_id),
    issued_at REAL,
    proof BLOB,
    attempts_left INTEGER NOT NULL DEFAULT 0,
    CHECK ((thread_id IS NULL) = (confirmed_at IS NULL)),
    CHECK ((pending_thread_id IS NULL AND issued_at IS NULL AND proof IS NULL AND attempts_left=0)
        OR (pending_thread_id IS NOT NULL AND issued_at IS NOT NULL
            AND proof IS NOT NULL AND length(proof)=32 AND attempts_left BETWEEN 1 AND 5))
)
"""
_EVENTS = """
CREATE TABLE IF NOT EXISTS qq_identity_events (
    digest BLOB PRIMARY KEY,
    expires REAL NOT NULL
) WITHOUT ROWID
"""
_CANCEL = "pending_thread_id=NULL, issued_at=NULL, proof=NULL, attempts_left=0"
# A deleted first turn retires the QQ route. A fresh conversation with that
# same peer must prove ownership again, even when a challenge was outstanding.
_UNLINK = f"""
CREATE TRIGGER IF NOT EXISTS identity_unlink BEFORE DELETE ON qq_chat_sessions
BEGIN
    UPDATE qq_identity SET revision=revision+1,
        generation=generation+CASE WHEN thread_id=OLD.thread_id THEN 1 ELSE 0 END,
        confirmed_at=CASE WHEN thread_id=OLD.thread_id THEN NULL ELSE confirmed_at END,
        thread_id=CASE WHEN thread_id=OLD.thread_id THEN NULL ELSE thread_id END,
        {_CANCEL}
    WHERE thread_id=OLD.thread_id OR pending_thread_id=OLD.thread_id;
END
"""


# A later answer may have relied on a prior assistant reply even when it no
# longer cites a source directly. Start at the first affected turn per thread.
# Earlier turns, unrelated threads and the historical ledger are untouched.
def _invalidate(matches):
    return f"""
    INSERT OR IGNORE INTO stale_context(turn_id)
        SELECT t.id FROM (
            SELECT cited.thread_id, min(cited.id) AS first_id
            FROM chat_refs ref JOIN chat_turns cited ON cited.id=ref.turn_id
            WHERE ref.record_id IN (
                WITH roots(id) AS ({matches})
                SELECT id FROM roots
                UNION ALL SELECT id FROM records WHERE target_id IN (SELECT id FROM roots)
            )
            GROUP BY cited.thread_id
        ) affected JOIN chat_turns t ON t.thread_id=affected.thread_id AND t.id>=affected.first_id;
    """


_CHANGED = f"""
CREATE TRIGGER IF NOT EXISTS identity_changed AFTER UPDATE OF thread_id ON qq_identity
WHEN OLD.thread_id IS NOT NEW.thread_id
BEGIN
    INSERT OR IGNORE INTO stale_context(turn_id)
        SELECT id FROM chat_turns WHERE thread_id=OLD.thread_id;
    {_invalidate("SELECT memory_id FROM chat_turns WHERE thread_id IN (OLD.thread_id, NEW.thread_id) AND memory_id IS NOT NULL")}
END
"""
# Conversations.forget deletes records before the QQ session. Capture the
# descendants while chat_refs still exists, before SQLite cascades the delete.
_DETACH = f"""
CREATE TRIGGER IF NOT EXISTS identity_detach AFTER UPDATE OF memory_id ON chat_turns
WHEN OLD.memory_id IS NOT NULL AND NEW.memory_id IS NULL
    AND EXISTS(SELECT 1 FROM qq_identity WHERE thread_id=OLD.thread_id)
BEGIN
    {_invalidate("SELECT OLD.memory_id")}
END
"""


def schema(conn):
    """Install inside the caller's transaction without an implicit COMMIT."""
    for sql in (_STATE, _EVENTS, _UNLINK, _CHANGED, _DETACH):
        conn.execute(sql)


def snapshot(conn):
    """Compare this tuple again inside the transaction that commits a reply."""
    row = conn.execute("SELECT generation,thread_id FROM qq_identity WHERE slot=1").fetchone()
    return tuple(row) if row else (0, None)


def read_revision(conn):
    """Check optimistic web actions inside the caller's own transaction."""
    row = conn.execute("SELECT revision FROM qq_identity WHERE slot=1").fetchone()
    return row[0] if row else 0


def _iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).isoformat() if stamp is not None else None


def _state(db):
    return db.execute("SELECT * FROM qq_identity WHERE slot=1").fetchone()


def _live(row, now):
    return (
        row is not None
        and row["issued_at"] is not None
        and row["issued_at"] <= now < row["issued_at"] + _TTL
    )


def _status(db, now):
    row = _state(db)
    pending = _live(row, now)
    return {
        "revision": row["revision"] if row else 0,
        "thread_id": row["thread_id"] if row else None,
        "confirmed_at": _iso(row["confirmed_at"]) if row else None,
        "pending_thread_id": row["pending_thread_id"] if pending else None,
        "expires_at": _iso(row["issued_at"] + _TTL) if pending else None,
        "attempts_left": row["attempts_left"] if pending else 0,
    }


def status(memory):
    with memory._db() as db:
        return _status(db, time())


def _check(db, revision):
    if type(revision) is not int or not 0 <= revision < 2**63 - 1:
        raise ValueError("确认版本无效。")
    db.execute("INSERT OR IGNORE INTO qq_identity(slot) VALUES(1)")
    if read_revision(db) != revision:
        raise ValueError("确认状态已变化，请刷新后重试。")


def _digest(thread_id, code):
    return sha256(f"everything:qq-proof:v1:{thread_id}:{code}".encode("ascii")).digest()


def begin(memory, thread_id, revision):
    """A trusted web user selects an existing QQ conversation, never a peer ID."""
    if not isinstance(thread_id, str) or not _BOT.fullmatch(thread_id):
        raise ValueError("请选择已有的 QQ 私聊。")
    with memory._db(write=True) as db:
        _check(db, revision)
        if not db.execute(
            """SELECT 1 FROM qq_chat_sessions q JOIN chat_turns first ON first.id=q.first_turn
               WHERE q.thread_id=? AND first.thread_id=q.thread_id""",
            (thread_id,),
        ).fetchone():
            raise ValueError("请选择已有的 QQ 私聊。")
        groups = ["".join(secrets.choice(_ALPHABET) for _ in range(6)) for _ in range(4)]
        code = "-".join(["EVQ1", *groups, "1QVE"])
        now = time()
        db.execute(
            """UPDATE qq_identity SET revision=revision+1, pending_thread_id=?, issued_at=?,
               proof=?, attempts_left=? WHERE slot=1""",
            (thread_id, now, _digest(thread_id, code), _ATTEMPTS),
        )
        db.execute("DELETE FROM qq_identity_events WHERE expires<=?", (now,))
        return {**_status(db, now), "code": code}


def revoke(memory, revision):
    """Invalidate all open challenges and the current attribution atomically."""
    with memory._db(write=True) as db:
        _check(db, revision)
        db.execute(
            f"""UPDATE qq_identity SET revision=revision+1,
                generation=generation+(thread_id IS NOT NULL),
                thread_id=NULL,confirmed_at=NULL,{_CANCEL} WHERE slot=1"""
        )
        return _status(db, time())


def _normalized(text):
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text).translate(_DASHES)).upper()


def _marked(value):
    return "EVQ1" in value or "1QVE" in value or _BARE.search(value) is not None


def is_proof(text):
    """Guard accidental pastes everywhere, even after success or expiry."""
    return isinstance(text, str) and _marked(_normalized(text))


def _seen(db, request_id, now):
    digest = sha256(request_id.encode("ascii")).digest()
    if db.execute(
        """SELECT 1 FROM chat_turns WHERE request_id=?
           UNION ALL SELECT 1 FROM forgotten_chat_requests WHERE digest=?
           UNION ALL SELECT 1 FROM qq_chat_attempts WHERE digest=? LIMIT 1""",
        (request_id, digest, digest),
    ).fetchone():
        return True
    # The gateway rejects ordinary QQ deliveries older than 3300 seconds. Retain
    # only the opaque event digest for a little longer to deduplicate retries.
    return (
        db.execute(
            "INSERT OR IGNORE INTO qq_identity_events(digest,expires) VALUES(?,?)",
            (digest, now + 3600),
        ).rowcount
        != 1
    )


def consume(memory, bot, text, request_id, *, stamp):
    """Verified C2C ingress only. None means ordinary chat. Never echo a proof.

    Both True and False consume the event, including malformed, expired, replayed
    and wrong-account attempts. Neither outcome belongs in the chat transcript.
    """
    value = _normalized(text) if isinstance(text, str) else ""
    if not _marked(value):
        return None
    if (
        not isinstance(bot, str)
        or not _BOT.fullmatch(bot)
        or not isinstance(request_id, str)
        or not _REQUEST.fullmatch(request_id)
        or type(stamp) not in (float, int)
        or not 0 < stamp < 2**63
    ):
        return False
    peer = sha256(bot.encode("ascii")).digest()
    with memory._db(write=True) as db:
        now = time()
        row = _state(db)
        if row and row["issued_at"] is not None and now >= row["issued_at"] + _TTL:
            # Once observed expired, do not revive a challenge after a clock correction.
            db.execute(f"UPDATE qq_identity SET {_CANCEL} WHERE slot=1")
            return False
        # QQ timestamps can be rounded to a second. Do not use a delayed
        # delivery to spend attempts on a later challenge for a different user.
        if not _live(row, now) or not row["issued_at"] - 2 <= stamp <= now + 1:
            return False
        target = row["pending_thread_id"]
        if not db.execute(
            "SELECT 1 FROM qq_chat_sessions WHERE thread_id=? AND peer=?", (target, peer)
        ).fetchone():
            return False
        if _seen(db, request_id, now):
            return False
        if not _FULL.fullmatch(value) or not secrets.compare_digest(
            row["proof"], _digest(target, value)
        ):
            change = _CANCEL if row["attempts_left"] == 1 else "attempts_left=attempts_left-1"
            db.execute(f"UPDATE qq_identity SET revision=revision+1,{change} WHERE slot=1")
            return False
        db.execute(
            f"""UPDATE qq_identity SET revision=revision+1,
                generation=generation+(thread_id IS NOT pending_thread_id),
                thread_id=pending_thread_id,confirmed_at=?,{_CANCEL} WHERE slot=1""",
            (now,),
        )
        return True
