"""SQLite memory store shared by the local web app and MCP processes."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from heapq import nlargest
from itertools import batched, islice
from pathlib import Path
from uuid import uuid4

import numpy as np

from . import erasure, ha_guard
from .summarize import summarize

KINDS = ("fact", "plan", "hypothesis", "decision", "note")
ACTORS = ("owner", "agent", "other", "tool")
RELATIONS = ("supports", "contradicts", "uncertain")
CHAT_SOURCE = "对话摘要"
PLUGIN_MODEL = "本地插件"
LEGACY_EXPIRED = "引用的记忆已更正或删除。请重新运行命令查看最新结果。"
PLUGIN_EXPIRED = "引用的记忆已更正或删除。可在网页的常用查询中查看最新结果。"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL,
    source TEXT NOT NULL, external_id TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, reason TEXT,
    target_id INTEGER REFERENCES records(id) ON DELETE CASCADE,
    target_version INTEGER, relation TEXT,
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS records_target ON records(target_id, target_version);
CREATE INDEX IF NOT EXISTS records_recent ON records(updated_at DESC, id DESC);
CREATE VIEW IF NOT EXISTS memory_state AS
    SELECT r.*, (r.target_id IS NULL OR t.version=r.target_version) AS is_current
    FROM records r LEFT JOIN records t ON t.id=r.target_id;

CREATE TABLE IF NOT EXISTS history (
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    version INTEGER NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL,
    updated_at TEXT NOT NULL, reason TEXT, superseded_at TEXT NOT NULL,
    PRIMARY KEY(record_id, version)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    excerpt TEXT NOT NULL, model TEXT, embedding BLOB
);
CREATE INDEX IF NOT EXISTS chunks_record ON chunks(record_id);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(terms);
CREATE TRIGGER IF NOT EXISTS unindex_chunk AFTER DELETE ON chunks BEGIN
    DELETE FROM memory_fts WHERE rowid=OLD.id;
END;

CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE,
    user TEXT NOT NULL, assistant TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL,
    remember INTEGER NOT NULL,
    summary_status TEXT NOT NULL CHECK (
        summary_status IN ('pending','processing','failed','done','skipped','disabled')
    ),
    summary TEXT, quote TEXT, memory_id INTEGER UNIQUE REFERENCES records(id), error TEXT,
    lease_token TEXT, lease_until REAL,
    CHECK ((summary_status='done') = (memory_id IS NOT NULL)),
    CHECK ((summary_status='processing') = (lease_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS chat_by_thread ON chat_turns(thread_id,id);
CREATE INDEX IF NOT EXISTS chat_queue ON chat_turns(id)
    WHERE summary_status IN ('pending','processing');
CREATE TABLE IF NOT EXISTS chat_refs (
    turn_id INTEGER NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL, PRIMARY KEY(turn_id,record_id)
);
CREATE INDEX IF NOT EXISTS chat_refs_record ON chat_refs(record_id);
-- Tombstones carry no memory text. They survive a cascading chat_refs deletion
-- until the source conversation itself is removed.
CREATE TABLE IF NOT EXISTS stale_context (
    turn_id INTEGER PRIMARY KEY REFERENCES chat_turns(id) ON DELETE CASCADE
);
-- An assistant can repeat what it saw in the previous answer without a fresh
-- search. Retire all already existing downstream replies in the same thread.
CREATE TRIGGER IF NOT EXISTS retire_later_context AFTER INSERT ON stale_context
BEGIN
    INSERT OR IGNORE INTO stale_context(turn_id)
        SELECT t.id FROM chat_turns t
        WHERE t.thread_id=(SELECT thread_id FROM chat_turns WHERE id=NEW.turn_id)
          AND t.id>NEW.turn_id;
END;
CREATE TRIGGER IF NOT EXISTS context_new_outcome AFTER INSERT ON records
WHEN NEW.target_id IS NOT NULL BEGIN
    INSERT OR IGNORE INTO stale_context(turn_id)
        SELECT turn_id FROM chat_refs WHERE record_id=NEW.target_id;
END;
CREATE TABLE IF NOT EXISTS plugin_settings (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL CHECK(version >= 1),
    spec TEXT NOT NULL
) WITHOUT ROWID;
-- A delayed delivery must not recreate erased chat. Keep no text or original request ids.
CREATE TABLE IF NOT EXISTS forgotten_chat_requests (
    digest BLOB PRIMARY KEY
) WITHOUT ROWID;
-- Private QQ identity is not a user-supplied message field. The first turn owns the
-- dedicated thread, so deleting it also retires its remote conversation identifier.
CREATE TABLE IF NOT EXISTS qq_chat_sessions (
    peer BLOB PRIMARY KEY, thread_id TEXT NOT NULL UNIQUE,
    first_turn INTEGER NOT NULL UNIQUE REFERENCES chat_turns(id) ON DELETE CASCADE
);
-- Reserve before dispatching to the model. An ambiguous attempt only retains its digest.
CREATE TABLE IF NOT EXISTS qq_chat_attempts (
    digest BLOB PRIMARY KEY, peer BLOB UNIQUE, expires REAL
);
-- Forgetting a derived memory preserves the conversation without re-queuing the turn.
CREATE TRIGGER IF NOT EXISTS detach_chat_turn BEFORE DELETE ON records BEGIN
    UPDATE chat_turns SET memory_id=NULL, summary=NULL, quote=NULL, summary_status='disabled'
    WHERE memory_id=OLD.id;
END;
"""

# A local plugin reply is a copy of source excerpts. Withdraw the copy when
# a source changes or disappears, including outcomes superseded by a revision.
for _event, _operation in (("delete", "BEFORE DELETE"), ("revise", "AFTER UPDATE OF version")):
    _SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS invalidate_context_{_event} {_operation} ON records BEGIN
        INSERT OR IGNORE INTO stale_context(turn_id)
            SELECT turn_id FROM chat_refs WHERE record_id=OLD.id OR record_id IN (
                SELECT id FROM records WHERE target_id=OLD.id AND target_version=OLD.version
            );
        INSERT OR IGNORE INTO stale_context(turn_id)
            SELECT id FROM chat_turns WHERE memory_id=OLD.id;
    END;
    CREATE TRIGGER IF NOT EXISTS expire_plugin_{_event} {_operation} ON records BEGIN
        UPDATE chat_turns SET assistant='{PLUGIN_EXPIRED}'
        WHERE model='{PLUGIN_MODEL}' AND id IN (
            SELECT turn_id FROM chat_refs WHERE record_id=OLD.id OR record_id IN (
                SELECT id FROM records WHERE target_id=OLD.id AND target_version=OLD.version
            )
        );
    END;
    """


def _now():
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _string(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise ValueError(f"{label}需为 1 到 {limit} 个字符的非空文本")
    return value.strip()


def _number(value, label="记录编号", minimum=1, maximum=2**63 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label}超出范围")
    return value


def _verify_scope(ids, versions, expected_ids, expected_versions):
    # Trusted direct deletions can skip preview. A preview is valid only for its exact versions.
    if expected_ids is None and expected_versions is None:
        return
    if (
        not isinstance(expected_ids, (list, tuple))
        or not isinstance(expected_versions, (list, tuple))
        or list(map(_number, expected_ids)) != ids
        or list(map(_number, expected_versions)) != versions
    ):
        raise ValueError("关联记录或版本已变化，请重新预览删除范围")


def _normal(text):
    return unicodedata.normalize("NFKC", text).casefold()


_WORD = re.compile(r"[\u3400-\u9fff]+|[a-z]+|[0-9]+|[^\W_]")
# Match the full question marker first. A leftover “样” would retrieve unrelated 样品 records.
_QUESTION = re.compile("我想知道|你知道|为什么|什么|多少|哪里|如何|怎么样|怎么")
_STOP = frozenset("我的你他她它是了有吗吧和在也呢啊这那")
_ALIASES = {"云主机": "云服务器", "显卡内存": "显存", "加班": "延长工时"}


def query_terms(text):
    expanded = text + "".join(" " + term for key, term in _ALIASES.items() if key in text)
    return list(dict.fromkeys(_terms(expanded)))[:80]


def _terms(text, *, index=False):
    """Han bigrams + alphanumeric words. Index unigrams for single-character search."""
    text = _normal(text)
    if not index:
        text = _QUESTION.sub(" ", text)
    for word in _WORD.findall(text):
        if not "\u3400" <= word[0] <= "\u9fff":
            yield word
            continue
        if index or (len(word) == 1 and word not in _STOP):
            yield from word
        for pos in range(len(word) - 1):
            pair = word[pos : pos + 2]
            if index or not any(char in _STOP for char in pair):
                yield pair


def _split(text, width=360, overlap=48):
    """Overlap protects phrases which straddle a chunk boundary."""
    for start in range(0, len(text), width - overlap):
        yield text[start : start + width]
        if start + width >= len(text):
            break


def _record(db, row, *, original=False):
    result = {**dict(row), "is_current": bool(row["is_current"])}
    if row["source"] == CHAT_SOURCE:
        origin = db.execute(
            """SELECT t.id AS turn_id,t.thread_id,t.quote,t.created_at,
                      (SELECT channel FROM chat_channels WHERE id=t.id) AS channel
               FROM chat_turns t WHERE t.memory_id=?""",
            (row["id"],),
        ).fetchone()
        if origin:
            result["conversation"] = dict(origin)
            if origin["channel"]:
                result["channel"] = origin["channel"]
            else:
                del result["conversation"]["channel"]
            if row["version"] > 1 and not original:
                # Preserve the link, but keep superseded text out of current search and RAG.
                del result["conversation"]["quote"]
    return result


class Memory:
    """Each operation uses its own transaction, including version and index changes."""

    def __init__(self, db_path: str | Path, encoder=None, *, historical_restore=False):
        self.encoder = encoder
        self._temporary = str(db_path) == ":memory:"
        if self._temporary:
            self.path = f"file:memory-{uuid4().hex}?mode=memory&cache=shared"
            self._anchor = self._connect()
        else:
            self.path = Path(db_path).expanduser().resolve()
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.journal = None
        if not self._temporary:
            erasure.prepare_promotion(self.path)
        db = self._connect(startup=True)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            from . import (
                care,
                group_policy,
                group_summary,
                history,
                history_sync,
                identity,
                longterm,
                people,
                secondary,
                secondary_auth,
                topic_store,
            )

            # Install the entire additive schema as one unit. A deferred read followed by a
            # schema write can otherwise deadlock two simultaneous MCP and chat openings.
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + care.SCHEMA)
            identity.schema(db)
            people.schema(db)
            longterm.schema(db)
            group_summary.schema(db)
            group_policy.schema(db)
            topic_store.schema(db)
            history.schema(db)
            history_sync.schema(db)
            secondary.schema(db)
            secondary_auth.schema(db)
            if not self._temporary:
                self.journal = erasure.startup(db, self.path, historical_restore=historical_restore)
            db.commit()
        finally:
            db.close()
        if encoder is not None:
            self._fill_missing_embeddings()

    def _connect(self, *, startup=False):
        db = sqlite3.connect(self.path, timeout=15, uri=self._temporary)
        erasure.register(db, live=not startup)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        return db

    @contextmanager
    def _db(self, write=False):
        if write:
            ha_guard.allow_write()
        db = self._connect()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if write and self.journal:
                    previous = erasure.last_event(db)
                yield db
                if write:
                    if self.journal:
                        erasure.publish_changes(db, self.journal, previous)
                    ha_guard.allow_write()
        finally:
            db.close()

    def _fill_missing_embeddings(self):
        # A keyword-only writer may have added records before the model was installed.
        last = 0
        while True:
            with self._db() as db:
                rows = db.execute(
                    "SELECT id,excerpt FROM chunks WHERE id>? AND model IS NOT ? ORDER BY id LIMIT 16",
                    (last, self.encoder.name),
                ).fetchall()
            if not rows:
                return
            vectors = self.encoder.encode([row["excerpt"] for row in rows])
            with self._db(write=True) as db:
                db.executemany(
                    "UPDATE chunks SET model=?,embedding=? WHERE id=? AND excerpt=?",
                    [
                        (self.encoder.name, v.astype("<f4").tobytes(), row["id"], row["excerpt"])
                        for row, v in zip(rows, vectors, strict=True)
                    ],
                )
            last = rows[-1]["id"]

    def _prepare(self, text):
        chunks = list(_split(text))
        vectors = []
        if self.encoder is not None:
            for start in range(0, len(chunks), 16):
                batch = self.encoder.encode(chunks[start : start + 16])
                vectors.extend(v.astype("<f4").tobytes() for v in batch)
        else:
            vectors = [None] * len(chunks)
        return list(zip(chunks, vectors, strict=True))

    def _index(self, db, record_id, prepared):
        model = self.encoder.name if self.encoder is not None else None
        for excerpt, embedding in prepared:
            chunk_id = db.execute(
                "INSERT INTO chunks(record_id,excerpt,model,embedding) VALUES(?,?,?,?)",
                (record_id, excerpt, model, embedding),
            ).lastrowid
            terms = " ".join(_terms(excerpt, index=True))
            db.execute("INSERT INTO memory_fts(rowid,terms) VALUES(?,?)", (chunk_id, terms))

    @staticmethod
    def _get(db, id, *, original=False):
        row = db.execute("SELECT * FROM memory_state WHERE id=?", (_number(id),)).fetchone()
        if row is None:
            raise KeyError(f"没有找到记录 #{id}")
        return _record(db, row, original=original)

    def _with_history(self, db, id):
        record = self._get(db, id, original=True)
        rows = db.execute("SELECT * FROM history WHERE record_id=? ORDER BY version DESC", (id,))
        record["history"] = [{**record, **dict(row), "is_current": False} for row in rows]
        return record

    def get(self, id):
        with self._db() as db:
            record = self._with_history(db, id)
        record["summary"] = summarize(record["text"])
        return record

    @staticmethod
    def _filter(kind):
        if kind is None:
            return "", ()
        if kind not in (*KINDS, "outcome"):
            raise ValueError("无效的记录类型")
        return " WHERE kind=?", (kind,)

    def list_records(self, limit=100, offset=0, kind=None):
        condition, params = self._filter(kind)
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM memory_state"
                + condition
                + " ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?",
                (*params, _number(limit, "条数", maximum=1000), _number(offset, "偏移量", minimum=0)),
            )
            return [_record(db, row) for row in rows]

    def count(self, kind=None):
        condition, params = self._filter(kind)
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM records" + condition, params).fetchone()[0]

    def capture(self, text, kind="note", actor="owner", source="手动记录", external_id=None):
        if kind not in KINDS:
            raise ValueError("无效的记录类型，请使用 outcome 添加结果")
        return self._insert(text, kind, actor, source, external_id)

    def outcome(
        self,
        target_id,
        text,
        relation,
        source="实际反馈",
        actor="owner",
        external_id=None,
        expected_version=None,
    ):
        if relation not in RELATIONS:
            raise ValueError("反馈关系必须是 supports、contradicts 或 uncertain")
        if actor == "agent" and relation != "uncertain":
            raise ValueError("Agent 的判断仅能作为待核实的反馈")
        return self._insert(
            text, "outcome", actor, source, external_id, _number(target_id), relation, expected_version
        )

    def _insert(
        self,
        text,
        kind,
        actor,
        source,
        external_id,
        target_id=None,
        relation=None,
        expected_version=None,
    ):
        text = _string(text, "内容", 100000)
        source = _string(source, "来源", 128)
        if source == CHAT_SOURCE:
            raise ValueError("对话摘要仅能由对应聊天轮次生成")
        if actor not in ACTORS:
            raise ValueError("无效的作者类型")
        if actor == "agent" and kind == "fact":
            raise ValueError("Agent 推测请标记为假设")
        if external_id is not None:
            external_id = _string(external_id, "来源事件编号", 256)
        prepared = self._prepare(text)
        with self._db(write=True) as db:
            if external_id is not None:
                old = db.execute(
                    "SELECT * FROM memory_state WHERE source=? AND external_id=?",
                    (source, external_id),
                ).fetchone()
                if old is not None:
                    # Compare to the original payload even after subsequent corrections.
                    original = (
                        old
                        if old["version"] == 1
                        else db.execute(
                            "SELECT * FROM history WHERE record_id=? AND version=1", (old["id"],)
                        ).fetchone()
                    )
                    if (
                        original["text"],
                        original["kind"],
                        old["actor"],
                        old["target_id"],
                        old["relation"],
                    ) != (text, kind, actor, target_id, relation):
                        raise ValueError("相同来源的事件编号已对应另一条内容，请显式更正")
                    return _record(db, old)
            target_version = None
            if target_id is not None:
                target = self._get(db, target_id)
                if target["kind"] == "outcome":
                    raise ValueError("请把反馈关联到原始记录")
                target_version = target["version"]
                if (
                    expected_version is not None
                    and _number(expected_version, "目标版本") != target_version
                ):
                    raise ValueError("原始记录版本冲突，请重新打开后补充反馈")
            id = self._write_record(
                db, prepared, text, kind, actor, source, external_id, target_id, target_version, relation
            )
            return self._get(db, id)

    def _write_record(
        self,
        db,
        prepared,
        text,
        kind,
        actor,
        source,
        external_id,
        target_id=None,
        target_version=None,
        relation=None,
    ):
        """Commit an already validated record and its indexes in the caller's transaction."""
        from .identity import is_proof

        if any(is_proof(value) for value in (text, source, external_id) if value):
            raise ValueError("身份确认码不能作为记忆保存")
        now = _now()
        id = db.execute(
            """INSERT INTO records(text,kind,actor,source,external_id,created_at,updated_at,
                   target_id,target_version,relation) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (text, kind, actor, source, external_id, now, now, target_id, target_version, relation),
        ).lastrowid
        self._index(db, id, prepared)
        return id

    def revise(self, id, text, reason="更正", kind=None, expected_version=None):
        text = _string(text, "内容", 100000)
        reason = _string(reason, "更正原因", 256)
        from .identity import is_proof

        if is_proof(text) or is_proof(reason):
            raise ValueError("身份确认码不能作为记忆保存")
        if expected_version is not None:
            _number(expected_version, "版本号")
        prepared = self._prepare(text)
        with self._db(write=True) as db:
            old = self._get(db, id, original=True)
            if expected_version is not None and expected_version != old["version"]:
                raise ValueError("版本冲突，请刷新后重试")
            if kind is None:
                kind = old["kind"]
            if kind != old["kind"] and (kind not in KINDS or old["kind"] == "outcome"):
                raise ValueError("记录类型无效，反馈不能与普通记录互转")
            if old["actor"] == "agent" and kind == "fact":
                raise ValueError("Agent 推测不能直接更正为事实")
            if (old["text"], old["kind"]) == (text, kind):
                return old
            now = _now()
            # Chat references use updated_at as a version stamp, even on a coarse or reset clock.
            if now <= old["updated_at"]:
                later = datetime.fromisoformat(old["updated_at"]) + timedelta(microseconds=1)
                now = later.isoformat(timespec="microseconds").replace("+00:00", "Z")
            db.execute(
                """INSERT INTO history(record_id,version,text,kind,updated_at,reason,superseded_at)
                   SELECT id,version,text,kind,updated_at,reason,? FROM records WHERE id=?""",
                (now, id),
            )
            db.execute(
                "UPDATE records SET text=?,kind=?,reason=?,updated_at=?,version=version+1 WHERE id=?",
                (text, kind, reason, now, id),
            )
            db.execute("DELETE FROM chunks WHERE record_id=?", (id,))
            self._index(db, id, prepared)
            return self._get(db, id, original=True)

    def review(self, id, *, full=False):
        """Read the current record, matching feedback and optional history in one snapshot."""
        with self._db() as db:
            record = self._with_history(db, id) if full else self._get(db, id)
            result = {"record": record, **{key: [] for key in RELATIONS}}
            rows = db.execute(
                "SELECT * FROM memory_state WHERE target_id=? AND is_current ORDER BY updated_at DESC,id DESC",
                (id,),
            )
            for row in rows:
                result[row["relation"]].append(_record(db, row))
        if full:
            record["summary"] = summarize(record["text"])
        return result

    def forget(self, id, confirm=False, expected_ids=None, expected_versions=None):
        if type(confirm) is not bool:
            raise ValueError("是否确认必须是布尔值")
        with self._db(write=confirm) as db:
            root = self._get(db, id)
            rows = db.execute(
                "SELECT id,version FROM records WHERE target_id=? ORDER BY id", (id,)
            ).fetchall()
            ids = [id, *(row["id"] for row in rows)]
            versions = [root["version"], *(row["version"] for row in rows)]
            _verify_scope(ids, versions, expected_ids, expected_versions)
            if not confirm:
                return {"deleted": False, "ids": ids, "versions": versions}
            db.execute("DELETE FROM records WHERE id=?", (id,))
            return {"deleted": confirm, "ids": ids}

    @staticmethod
    def _current_filter(exclude_source, kind, since, pending):
        """Apply scope before FTS/vector candidate limits, using bound values only."""
        where, params = "r.is_current", []
        if exclude_source is not None:
            where += " AND r.source<>?"
            params.append(_string(exclude_source, "排除来源", 128))
        if kind is not None:
            if kind not in (*KINDS, "outcome"):
                raise ValueError("无效的记录类型")
            where += " AND r.kind=?"
            params.append(kind)
        if since is not None:
            where += " AND r.updated_at>=?"
            params.append(_string(since, "起始时间", 64))
        if pending:
            # Only feedback attached to this exact version can resolve or dispute it.
            where += """
                AND r.target_id IS NULL AND CASE (
                    SELECT COUNT(DISTINCT o.relation) FROM records o
                    WHERE o.target_id=r.id AND o.target_version=r.version AND o.relation<>'uncertain'
                )
                WHEN 2 THEN 1
                WHEN 1 THEN 0
                ELSE r.kind='hypothesis' OR (r.source=? AND r.version=1) OR EXISTS (
                    SELECT 1 FROM records o WHERE o.target_id=r.id
                    AND o.target_version=r.version AND o.relation='uncertain'
                ) END"""
            params.append(CHAT_SOURCE)
        return where, params

    @staticmethod
    def _take(db, records, limit, project):
        # Process optional local views in the same snapshot as their evidence.
        # Private rows are skipped before the result limit is applied.
        if project:
            projected = (project(db, record) for record in records)
            return list(islice((item for item in projected if item is not None), limit))
        return list(islice(records, limit))

    def recent(
        self, limit=6, *, exclude_source=None, kind=None, since=None, pending=False, project=None
    ):
        _number(limit, "条数", maximum=100)
        where, params = self._current_filter(exclude_source, kind, since, pending)
        with self._db() as db:
            rows = db.execute(
                f"SELECT * FROM memory_state r WHERE {where} ORDER BY r.updated_at DESC,r.id DESC",
                params,
            )
            records = (_record(db, row) for row in rows)
            return self._take(db, records, limit, project)

    def _semantic(self, db, query, pool, where, params, *, scoped, lexical=()):
        if self.encoder is None:
            return {}
        q = np.asarray(self.encoder.encode([query], query=True)[0], dtype=np.float32)
        # For a filtered view, select smaller metadata rows first. CROSS JOIN
        # keeps SQLite from reading every vector blob before testing the scope.
        source = (
            "memory_state r CROSS JOIN chunks c ON r.id=c.record_id"
            if scoped
            else "chunks c JOIN memory_state r ON r.id=c.record_id"
        )
        rows = db.execute(
            f"""SELECT c.id,c.embedding FROM {source}
                WHERE c.model=? AND c.embedding IS NOT NULL AND {where}""",
            (self.encoder.name, *params),
        )

        def scored():
            while batch := rows.fetchmany(512):
                vectors = [r["embedding"] for r in batch]
                if not q.size or any(len(v) != q.nbytes for v in vectors):
                    raise sqlite3.DatabaseError("invalid_embedding")
                mat = np.frombuffer(b"".join(vectors), dtype="<f4").reshape(len(batch), q.size)
                yield from ((r["id"], float(score)) for r, score in zip(batch, mat @ q, strict=True))

        # Only the management view needs all matches. 0.44 is the lowest possible
        # semantic threshold. Retain lower scores only for existing lexical hits.
        if pool is None:
            return {cid: score for cid, score in scored() if score >= 0.44 or cid in lexical}
        return dict(nlargest(pool, scored(), key=lambda item: item[1]))

    def search(
        self, query, limit=6, *, exclude_source=None, kind=None, since=None, pending=False, project=None
    ):
        _number(limit, "返回数量", maximum=100)
        pool = min(400, max(64, limit * 8))
        with self._db() as db:
            ranked, best = self._rank(db, query, pool, exclude_source, kind, since, pending)
            records = ({**self._get(db, rid), **best[rid]} for rid in ranked)
            return self._take(db, records, limit, project)

    def search_page(self, query, *, limit=100, offset=0, kind=None):
        """Count distinct hits and read one page from the same SQLite snapshot."""
        _number(limit, "返回数量", maximum=100)
        _number(offset, "偏移量", minimum=0)
        with self._db() as db:
            ranked, best = self._rank(db, query, None, None, kind, None, False)
            page = ranked[offset : offset + limit]
            excerpts = {
                row["record_id"]: row["excerpt"]
                for row in self._candidate_rows(db, (best[rid]["chunk_id"] for rid in page))
            }
            items = []
            for rid in page:
                best[rid].pop("chunk_id")
                items.append({**self._get(db, rid), **best[rid], "excerpt": excerpts[rid]})
            return {"items": items, "total": len(ranked)}

    @staticmethod
    def _candidate_rows(db, candidates):
        for batch in batched(sorted(candidates), 400):
            marks = ",".join("?" for _ in batch)
            yield from db.execute(
                f"SELECT id,record_id,excerpt FROM chunks WHERE id IN ({marks}) ORDER BY id", batch
            )

    def _rank(self, db, query, pool, exclude_source, kind, since, pending):
        query = _string(query, "问题", 1024)
        where, params = self._current_filter(exclude_source, kind, since, pending)
        terms = query_terms(query)
        if not terms and _WORD.fullmatch(query) and len(query) == 2:
            terms = [_normal(query)]
        lexical = {}
        if terms:
            # Only normalized alphanumeric tokens enter the MATCH expression.
            match = " OR ".join(f'"{term}"' for term in terms)
            rows = db.execute(
                f"""SELECT memory_fts.rowid FROM memory_fts
                    JOIN chunks c ON c.id=memory_fts.rowid JOIN memory_state r ON r.id=c.record_id
                    WHERE memory_fts MATCH ? AND {where} ORDER BY rank,memory_fts.rowid LIMIT ?""",
                (match, *params, -1 if pool is None else pool),
            )
            lexical = {row[0]: rank for rank, row in enumerate(rows)}
        semantic = self._semantic(
            db,
            query,
            pool,
            where,
            params,
            lexical=lexical,
            scoped=kind is not None or since is not None or pending,
        )
        # Let close paraphrases survive when the lexical pass found nothing.
        top = max(semantic.values(), default=0.0)
        threshold = max(0.44, top - 0.12) if not lexical and top >= 0.52 else 0.49
        candidates = set(lexical)
        candidates.update(key for key, score in semantic.items() if score >= threshold)
        tokens = set(terms)
        normalized = _normal(query)
        best = {}
        for row in self._candidate_rows(db, candidates):
            cid, rid, excerpt = row["id"], row["record_id"], row["excerpt"]
            sim = semantic.get(cid)
            rank = lexical.get(cid)
            coverage = len(tokens.intersection(_terms(excerpt, index=True))) / max(len(terms), 1)
            keyword = 0.8 * coverage + (0.2 / (1 + rank / 8) if rank is not None else 0)
            exact = normalized in _normal(excerpt)
            score = keyword if self.encoder is None else 0.42 * keyword + 0.58 * max(0, sim or 0)
            if exact:
                score += (1 - score) * 0.35
            if rid not in best or score > best[rid]["score"]:
                best[rid] = {
                    # Hold text only for bounded retrieval. The library fetches one page after ranking.
                    **({"chunk_id": cid} if pool is None else {"excerpt": excerpt}),
                    "score": round(min(1.0, score), 5),
                    "semantic_score": None if sim is None else round(sim, 5),
                    "keyword_score": round(keyword, 5),
                }
        ranked = sorted(best, key=lambda rid: (best[rid]["score"], rid), reverse=True)
        return ranked, best
