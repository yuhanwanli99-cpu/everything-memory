"""Local group digests with durable source messages and revocable evidence."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from time import time
from uuid import uuid4

from . import longterm
from .memory import _now, _terms

_QUIET_SECONDS = 45
_MAX_WAIT = 180
_WINDOW_SECONDS = 30 * 60
_MAX_MESSAGES = 12
_MAX_CHARS = 2400
_OVERLAP = 2
_LEASE_SECONDS = 300
_RETRY_DELAYS = (30, 180)
_ACTIVE = "status IN ('pending','processing') OR (status='failed' AND next_attempt IS NOT NULL)"
_LIVE = f"history_seq IS NULL AND ({_ACTIVE})"
_HISTORY = f"history_seq IS NOT NULL AND ({_ACTIVE})"
_DDL = (
    """CREATE TABLE IF NOT EXISTS group_topic_source (
           id INTEGER PRIMARY KEY REFERENCES group_summary_queue(id) ON DELETE CASCADE,
           account TEXT NOT NULL, grp TEXT NOT NULL, speaker TEXT NOT NULL, event_id TEXT NOT NULL,
           text TEXT NOT NULL, created_at TEXT NOT NULL, is_excerpt INTEGER NOT NULL CHECK(is_excerpt IN (0,1)),
           status TEXT NOT NULL DEFAULT 'pending'
               CHECK(status IN ('pending','processing','done','skipped','failed')),
           forced INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, history_seq INTEGER,
           lease_token TEXT, lease_until REAL, next_attempt REAL,
           CHECK ((status='processing') = (lease_token IS NOT NULL AND lease_until IS NOT NULL)))""",
    """CREATE INDEX IF NOT EXISTS group_topic_scope
           ON group_topic_source(account,grp,created_at,id)""",
    # QQ speaker keys already encode the account and group. SQLite includes rowid
    # in the index, so it can page backwards without copying two more 64-byte keys.
    # The query still checks the full scope for other sources and reused speakers.
    """CREATE INDEX IF NOT EXISTS group_topic_speaker ON group_topic_source(speaker)""",
    f"""CREATE INDEX IF NOT EXISTS group_topic_live
           ON group_topic_source(account,grp,created_at,id) WHERE {_LIVE}""",
    """CREATE INDEX IF NOT EXISTS group_topic_live_context
           ON group_topic_source(account,grp,created_at,id)
           WHERE history_seq IS NULL AND status IN ('done','skipped')""",
    f"""CREATE INDEX IF NOT EXISTS group_topic_archived
           ON group_topic_source(account,grp,created_at,history_seq,id) WHERE {_HISTORY}""",
    """CREATE INDEX IF NOT EXISTS group_topic_wait
           ON group_topic_source(account,grp,coalesce(lease_until,next_attempt,0))
           WHERE history_seq IS NOT NULL AND (lease_until IS NOT NULL OR next_attempt IS NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS group_topic (
           id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, grp TEXT NOT NULL,
           kind TEXT NOT NULL CHECK(kind IN ('topic','relation')), title TEXT NOT NULL,
           summary TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
           created_at TEXT NOT NULL, model TEXT NOT NULL, source_key TEXT NOT NULL,
           UNIQUE(account,grp,kind,source_key))""",
    """CREATE INDEX IF NOT EXISTS group_topic_recent ON group_topic(account,grp,ended_at DESC,id DESC)""",
    """CREATE INDEX IF NOT EXISTS group_topic_chronology ON group_topic(ended_at DESC,id DESC)""",
    """CREATE TABLE IF NOT EXISTS group_topic_ref (
           topic_id INTEGER NOT NULL REFERENCES group_topic(id) ON DELETE CASCADE,
           source_id INTEGER NOT NULL REFERENCES group_topic_source(id) ON DELETE CASCADE,
           position INTEGER NOT NULL, member INTEGER NOT NULL,
           PRIMARY KEY(topic_id,source_id)) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS group_topic_by_source ON group_topic_ref(source_id)""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS group_topic_fts USING fts5(terms)",
    """CREATE TRIGGER IF NOT EXISTS group_topic_forget BEFORE DELETE ON group_topic_source BEGIN
           DELETE FROM group_topic WHERE id IN
               (SELECT topic_id FROM group_topic_ref WHERE source_id=OLD.id);
           UPDATE longterm_meta SET revision=revision+1 WHERE id=1;
       END""",
    """CREATE TRIGGER IF NOT EXISTS group_topic_unindex AFTER DELETE ON group_topic BEGIN
           DELETE FROM group_topic_fts WHERE rowid=OLD.id;
           UPDATE longterm_meta SET revision=revision+1 WHERE id=1;
       END""",
)


def schema(db):
    """Install and backfill once, in the caller's schema transaction."""
    exists = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='group_topic_source'"
    ).fetchone()
    if exists and not any(
        c[1] == "history_seq" for c in db.execute("PRAGMA table_info(group_topic_source)")
    ):
        # Nullable indexed copy of the QQ sequence identifies historical work.
        # A large import must never turn each live claim into a full backlog scan.
        db.execute("ALTER TABLE group_topic_source ADD COLUMN history_seq INTEGER")
    for statement in _DDL:
        db.execute(statement)
    if exists:
        return
    db.execute(
        """INSERT INTO group_topic_source(id,account,grp,speaker,event_id,text,created_at,is_excerpt)
           SELECT id,account,grp,speaker,event_id,text,created_at,0 FROM group_summary_queue
           WHERE text IS NOT NULL"""
    )
    # Old completed jobs discarded the original. Never promote an excerpt to a full message
    # unless its bytes reproduce the fingerprint made at intake.
    rows = db.execute(
        """SELECT q.id,q.account,q.grp,q.speaker,q.event_id,g.quote,q.created_at,q.digest,q.fingerprint
           FROM group_summary_queue q JOIN longterm_group g USING(account,grp,speaker,event_id)
           WHERE q.status='done'"""
    )
    db.executemany(
        """INSERT INTO group_topic_source(id,account,grp,speaker,event_id,text,created_at,is_excerpt)
           VALUES(?,?,?,?,?,?,?,?)""",
        ((*row[:7], sha256(row[7] + row[5].encode()).digest() != row[8]) for row in rows),
    )


def capture(db, queue_id):
    """Keep approved text in the same transaction as the intake job."""
    db.execute(
        """INSERT OR IGNORE INTO group_topic_source
           (id,account,grp,speaker,event_id,text,created_at,is_excerpt)
           SELECT id,account,grp,speaker,event_id,text,created_at,0 FROM group_summary_queue
           WHERE id=? AND text IS NOT NULL""",
        (queue_id,),
    )


def stats(memory):
    with memory._db() as db:
        counts = dict.fromkeys(("pending", "processing", "done", "skipped", "failed"), 0)
        counts.update(db.execute("SELECT status,COUNT(*) FROM group_topic_source GROUP BY status"))
        kinds = dict(db.execute("SELECT kind,COUNT(*) FROM group_topic GROUP BY kind"))
        return {**counts, "topics": kinds.get("topic", 0), "relations": kinds.get("relation", 0)}


def retry(memory):
    with memory._db(write=True) as db:
        count = db.execute(
            """UPDATE group_topic_source SET status='pending',forced=1,attempts=0,next_attempt=NULL
               WHERE status='failed'"""
        ).rowcount
    return {"retried": count}


def _stamp(row):
    return datetime.fromisoformat(row["created_at"]).timestamp()


def _order(row):
    return row["created_at"], row["history_seq"] or 0, row["id"]


def _nearby_sources(db, first, after):
    """Bound both index seeks even when many events lack a sequence number."""
    op, direction = (">", "ASC") if after else ("<", "DESC")
    anchor = (first["account"], first["grp"], first["created_at"], first["history_seq"])
    budget = _MAX_MESSAGES
    # SQLite omits the rowid from the range seek in a three-column comparison.
    # Consume exact timestamp/sequence ties by rowid first, then walk earlier/later keys.
    for condition, params in (
        (f"h.original_at=? AND h.seq=? AND h.source_id{op}?", (*anchor, first["id"])),
        (f"(h.original_at,h.seq){op}(?,?)", anchor),
    ):
        rows = db.execute(
            f"""SELECT s.id,s.speaker,s.account,s.grp,s.text,h.original_at AS created_at,h.seq AS history_seq,
                       s.is_excerpt,s.history_seq IS NULL AS live,s.status,
                       h.from_live=0 AND s.status='skipped' AND s.attempts=0 AS isolated
                FROM group_history_source h INDEXED BY group_history_order
                CROSS JOIN group_topic_source s ON s.id=h.source_id
                WHERE h.account=? AND h.grp=? AND {condition}
                ORDER BY h.original_at {direction},h.seq {direction},h.source_id {direction} LIMIT ?""",
            (*params, budget),
        )
        for row in rows:
            yield row
            budget -= 1
            if not budget:
                return


def _neighbors(db, first, *, after=False):
    from .topic_extract import _prepare

    limit = _OVERLAP
    for row in _nearby_sources(db, first, after):
        if abs(_stamp(row) - _stamp(first)) > _WINDOW_SECONDS:
            break
        if row["is_excerpt"] or not (row["live"] or row["status"] in ("done", "skipped")):
            continue
        # Retired singletons and greetings both have zero attempts. Apply exactly
        # the model's eligibility filter before spending one of the overlap slots.
        if not _prepare([row])[0]:
            continue
        yield row
        limit -= 1
        if not limit:
            return


def _batches(db, now, archived):
    if archived:
        # Use one marker per group, not a GROUP BY over every queued historical message.
        scopes = db.execute(
            f"""SELECT b.account,b.grp FROM group_history_batch b
                WHERE b.ready_at<=? AND EXISTS(
                    SELECT 1 FROM group_topic_source INDEXED BY group_topic_archived
                    WHERE account=b.account AND grp=b.grp AND {_HISTORY})
                AND NOT EXISTS(
                    SELECT 1 FROM group_topic_source INDEXED BY group_topic_wait
                    WHERE account=b.account AND grp=b.grp AND history_seq IS NOT NULL
                    AND (lease_until IS NOT NULL OR next_attempt IS NOT NULL)
                    AND coalesce(lease_until,next_attempt,0)>?)
                ORDER BY b.last_claim,b.account,b.grp""",
            (now, now),
        )
        take = f"""SELECT * FROM group_topic_source INDEXED BY group_topic_archived
                   WHERE account=? AND grp=? AND {_HISTORY}
                   ORDER BY created_at,history_seq,id LIMIT ?"""
    else:
        scopes = db.execute(
            f"""SELECT account,grp FROM group_topic_source INDEXED BY group_topic_live WHERE {_LIVE}
                GROUP BY account,grp HAVING MAX(coalesce(lease_until,next_attempt,0))<=?
                ORDER BY MIN(id)""",
            (now,),
        )
        take = f"""SELECT * FROM group_topic_source INDEXED BY group_topic_live
                   WHERE account=? AND grp=? AND {_LIVE} ORDER BY created_at,id LIMIT ?"""
    for account, grp in scopes:
        rows = db.execute(take, (account, grp, _MAX_MESSAGES)).fetchall()
        first = rows[0]
        if archived:
            # A later pull can supply earlier messages. Reserve room for a retired
            # singleton on either side before filling up a busy 12-turn window.
            adjacent = (*_neighbors(db, first), *_neighbors(db, first, after=True))
            previous = sorted(
                adjacent, key=lambda r: (not r["isolated"], abs(_stamp(r) - _stamp(first)))
            )
        else:
            previous = db.execute(
                """SELECT * FROM group_topic_source INDEXED BY group_topic_live_context
                   WHERE account=? AND grp=? AND (created_at,id)<(?,?)
                   AND status IN ('done','skipped') AND history_seq IS NULL ORDER BY created_at DESC,id DESC LIMIT ?""",
                (account, grp, first["created_at"], first["id"], _OVERLAP),
            )
        yield rows, previous


def _windows(db, now, *, force=False, prefer_history=False):
    """Empty context plus one source means age it out; archive sweeps never delay live claims."""
    for archived in (prefer_history, not prefer_history):
        yield from _lane(db, now, force, archived)


def _lane(db, now, force, archived):
    for rows, previous in _batches(db, now, archived):
        first = rows[0]
        # Prefer two new messages when possible. Reserve at most two adjacent turns for
        # continuity at busy boundaries, never clip a turn or cross a long gap.
        context, fresh = [], [first]
        size = len(first["text"])
        if (
            len(rows) > 1
            and _stamp(rows[1]) - _stamp(first) <= _WINDOW_SECONDS
            and size + len(rows[1]["text"]) <= _MAX_CHARS
        ):
            fresh.append(rows[1])
            size += len(rows[1]["text"])
        start, end = _stamp(first), _stamp(fresh[-1])
        for row in previous:
            stamp = _stamp(row)
            left, right = min(start, stamp), max(end, stamp)
            if size + len(row["text"]) > _MAX_CHARS or right - left > _WINDOW_SECONDS:
                if archived:
                    continue
                break
            start, end = left, right
            size += len(row["text"])
            context.insert(0, row)
            if len(context) == _OVERLAP:
                break
        for row in rows[len(fresh) :]:
            if (
                len(context) + len(fresh) >= _MAX_MESSAGES
                or size + len(row["text"]) > _MAX_CHARS
                or _stamp(row) - start > _WINDOW_SECONDS
            ):
                break
            fresh.append(row)
            size += len(row["text"])
        if archived and len(fresh) < len(rows):
            # Don't show later evidence across an unprocessed intervening turn.
            # Leave that edge for the next window with its immediate neighbor.
            stop = _order(rows[len(fresh)])
            context = [row for row in context if _order(row) < stop]
        n = len(context) + len(fresh)
        if n == 1:
            if not force and (archived or len(rows) > 1 or now - start >= _WINDOW_SECONDS):
                yield context, fresh
            continue
        if (
            force
            or archived
            or any(row["forced"] or row["attempts"] for row in fresh)
            or n == _MAX_MESSAGES
            or size == _MAX_CHARS
            or len(fresh) < len(rows)
            or now - _stamp(fresh[-1]) >= _QUIET_SECONDS
            or now - _stamp(first) >= _MAX_WAIT
        ):
            yield context, fresh


def flush(memory):
    """Make each currently eligible window runnable without the quiet period."""
    with memory._db(write=True) as db:
        heads = [fresh[0]["id"] for _, fresh in _windows(db, time(), force=True)]
        db.executemany("UPDATE group_topic_source SET forced=1 WHERE id=?", ((i,) for i in heads))
    return {"queued": len(heads)}


def _claim(memory):
    prefer_history = getattr(memory, "_live_topic_jobs", 0) >= 3
    with memory._db() as db:
        if next(_windows(db, time(), prefer_history=prefer_history), None) is None:
            return None
    with memory._db(write=True) as db:
        now = time()
        window = next(_windows(db, now, prefer_history=prefer_history), None)
        if not window:
            return None
        context, fresh = window
        if fresh[0]["history_seq"] is not None:
            db.execute(
                "UPDATE group_history_batch SET last_claim=? WHERE account=? AND grp=?",
                (now, fresh[0]["account"], fresh[0]["grp"]),
            )
            memory._live_topic_jobs = 0
        else:
            memory._live_topic_jobs = getattr(memory, "_live_topic_jobs", 0) + 1
        token = uuid4().hex
        if not context and len(fresh) == 1:
            if fresh[0]["history_seq"] is not None:
                from . import history

                history.schedule(db, fresh[0])
            db.execute(
                """UPDATE group_topic_source SET status='skipped',lease_token=NULL,lease_until=NULL,
                   forced=0,next_attempt=NULL WHERE id=?""",
                (fresh[0]["id"],),
            )
            return token, [], []
        db.executemany(
            """UPDATE group_topic_source SET status='processing',lease_token=?,lease_until=?,
               forced=0,next_attempt=NULL,attempts=attempts+1 WHERE id=?""",
            ((token, now + _LEASE_SECONDS, row["id"]) for row in fresh),
        )
        return token, context, fresh


def _current(db, token, context, fresh):
    """Any erased input invalidates the entire in-flight inference, including overlap."""
    ids = [row["id"] for row in context + fresh]
    count, leased = db.execute(
        f"""SELECT COUNT(*),SUM(lease_token=? AND lease_until>?)
            FROM group_topic_source WHERE id IN ({",".join("?" for _ in ids)})""",
        (token, time(), *ids),
    ).fetchone()
    if count == len(ids) and leased == len(fresh):
        return True
    db.execute(
        """UPDATE group_topic_source SET status='pending',lease_token=NULL,lease_until=NULL
           WHERE lease_token=?""",
        (token,),
    )
    return False


def _ordered(context, fresh):
    return sorted(context + fresh, key=_order)


def _save(db, model, context, fresh, results):
    if not isinstance(results, list):
        raise TypeError("群聊归纳格式异常。")
    window = _ordered(context, fresh)
    # History can arrive while the model is working. Resolve the bounded window
    # again inside the commit transaction without changing cited positions.
    original = dict(
        db.execute(
            f"""SELECT source_id,original_at FROM group_history_source
                WHERE source_id IN ({",".join("?" for _ in window)})""",
            tuple(row["id"] for row in window),
        )
    )
    members = {}
    for row in window:
        members.setdefault(row["speaker"], len(members) + 1)
    new_ids = {row["id"] for row in fresh}
    cited = set()
    for result in results:
        kind, ids = result["kind"], result["sources"]
        if (
            kind not in ("topic", "relation")
            or not isinstance(ids, list)
            or not 2 <= len(ids) <= len(window)
            or not all(type(i) is int for i in ids)
        ):
            raise ValueError("群聊归纳来源格式无效。")
        refs = [row for row in window if row["id"] in ids]
        if len(refs) != len(ids) or (kind == "relation" and len({r["speaker"] for r in refs}) < 2):
            raise ValueError("群聊归纳来源不完整。")
        if new_ids.isdisjoint(ids):
            continue
        title = longterm._safe(result["title"], "标题", 30)
        summary = longterm._safe(result["summary"], "群聊归纳", 360)
        key = ",".join(str(row["id"]) for row in refs)
        stamps = [original.get(row["id"], row["created_at"]) for row in refs]
        insert = db.execute(
            """INSERT INTO group_topic
               (account,grp,kind,title,summary,started_at,ended_at,created_at,model,source_key)
               VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(account,grp,kind,source_key) DO NOTHING""",
            (
                refs[0]["account"],
                refs[0]["grp"],
                kind,
                title,
                summary,
                min(stamps),
                max(stamps),
                _now(),
                model.name,
                key,
            ),
        )
        cited.update(ids)
        if not insert.rowcount:
            continue
        db.executemany(
            "INSERT INTO group_topic_ref(topic_id,source_id,position,member) VALUES(?,?,?,?)",
            ((insert.lastrowid, r["id"], i, members[r["speaker"]]) for i, r in enumerate(refs, 1)),
        )
        index_text = " ".join([title, summary, *(r["text"] for r in refs)])
        terms = " ".join(dict.fromkeys(_terms(index_text, index=True)))
        db.execute("INSERT INTO group_topic_fts(rowid,terms) VALUES(?,?)", (insert.lastrowid, terms))
    if fresh[0]["history_seq"] is not None:
        # A previously isolated source can now have direct evidence. Retain any
        # completed quote, but retire outstanding isolated work only when cited.
        for row in context:
            if row["isolated"] and row["id"] in cited:
                key = (row["id"],)
                db.execute("UPDATE group_topic_source SET status='done',attempts=1 WHERE id=?", key)
                db.execute("DELETE FROM group_history_review WHERE source_id=?", key)
                db.execute(
                    """UPDATE group_summary_queue SET status='skipped',text=NULL,
                       lease_token=NULL,lease_until=NULL,next_attempt=NULL
                       WHERE id=? AND status IN ('pending','processing','failed')""",
                    key,
                )
    db.executemany(
        """UPDATE group_topic_source SET status=?,lease_token=NULL,lease_until=NULL WHERE id=?""",
        (("done" if i in cited else "skipped", i) for i in new_ids),
    )


def work_once(memory, model):
    """Run one bounded local inference without holding any database locks."""
    if getattr(model, "local", False) is not True:
        return False
    info = model.status()
    if info.get("local") is not True or info.get("ready") is not True:
        return False
    claim = _claim(memory)
    if not claim:
        return False
    token, context, fresh = claim
    if not fresh:
        return True
    try:
        from .topic_extract import extract

        messages = [
            {k: row[k] for k in ("id", "text", "speaker", "created_at")}
            for row in _ordered(context, fresh)
        ]
        results = extract(model, messages)
        with memory._db(write=True) as db:
            if _current(db, token, context, fresh):
                _save(db, model, context, fresh, results)
    except Exception:  # noqa: BLE001 - no provider errors or message contents in status
        with memory._db(write=True) as db:
            if _current(db, token, context, fresh):
                for row in fresh:
                    n = row["attempts"]
                    due = time() + _RETRY_DELAYS[n] if n < len(_RETRY_DELAYS) else None
                    db.execute(
                        """UPDATE group_topic_source SET status='failed',lease_token=NULL,
                           lease_until=NULL,next_attempt=? WHERE id=?""",
                        (due, row["id"]),
                    )
    return True
