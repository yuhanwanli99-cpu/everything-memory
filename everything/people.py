"""User-confirmed, directed relationships over versioned local evidence.

Zero denotes the owner. The edge (A, 妹妹, B) reads “A 的妹妹是 B”.
Display names never identify accounts. Only an explicit write can add an edge.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256

from . import identity
from .text_guard import sensitive

_LOCAL = timezone(timedelta(hours=8))
_DDL = (
    """CREATE TABLE IF NOT EXISTS people_meta (
           id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS people_person (
           id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS people_alias (
           person_id INTEGER NOT NULL REFERENCES people_person(id) ON DELETE CASCADE,
           name TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(person_id,position)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS people_relation (
           id INTEGER PRIMARY KEY AUTOINCREMENT,
           subject_id INTEGER NOT NULL REFERENCES people_person(id) ON DELETE CASCADE,
           relation TEXT NOT NULL,
           object_id INTEGER NOT NULL REFERENCES people_person(id) ON DELETE CASCADE,
           record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
           version INTEGER NOT NULL, valid_from TEXT, valid_to TEXT,
           CHECK(subject_id<>object_id), CHECK(valid_from<=valid_to))""",
    "CREATE INDEX IF NOT EXISTS people_record ON people_relation(record_id)",
    """CREATE TABLE IF NOT EXISTS people_known_role (
           digest BLOB PRIMARY KEY CHECK(length(digest)=32)) WITHOUT ROWID""",
    """CREATE TRIGGER IF NOT EXISTS people_revise AFTER UPDATE OF version ON records
       WHEN NEW.version<>OLD.version AND EXISTS(SELECT 1 FROM people_relation WHERE record_id=OLD.id)
       BEGIN
           DELETE FROM people_relation WHERE record_id=OLD.id;
           UPDATE people_meta SET revision=revision+1 WHERE id=1;
       END""",
    """CREATE TRIGGER IF NOT EXISTS people_forget BEFORE DELETE ON records
       WHEN EXISTS(SELECT 1 FROM people_relation WHERE record_id=OLD.id)
       BEGIN
           DELETE FROM people_relation WHERE record_id=OLD.id;
           UPDATE people_meta SET revision=revision+1 WHERE id=1;
       END""",
)


def schema(conn):
    """Install into an existing memory database without committing another caller's transaction."""
    # A standby, reader or parallel worker opening an initialized store needs no
    # writer reservation. Even INSERT OR IGNORE can promote a deferred transaction.
    complete = (
        conn.execute(
            """SELECT count(*) FROM sqlite_master WHERE name IN (
               'people_meta','people_person','people_alias','people_relation',
               'people_record','people_revise','people_forget','people_known_role')"""
        ).fetchone()[0]
        == 8
    )
    if (
        complete
        and conn.execute(
            "SELECT 1 FROM people_meta m, people_person p WHERE m.id=1 AND p.id=0"
        ).fetchone()
    ):
        return
    outer = conn.in_transaction
    conn.execute("SAVEPOINT install_people" if outer else "BEGIN IMMEDIATE")
    try:
        for statement in _DDL:
            conn.execute(statement)
        if not conn.execute("SELECT 1 FROM people_meta WHERE id=1").fetchone():
            conn.execute("INSERT INTO people_meta(id) VALUES(1)")
        if not conn.execute("SELECT 1 FROM people_person WHERE id=0").fetchone():
            conn.execute("INSERT INTO people_person(id,name) VALUES(0,'我')")
        for (role,) in conn.execute("SELECT DISTINCT relation FROM people_relation WHERE subject_id=0"):
            _register_role(conn, role)
    except BaseException:
        conn.execute("ROLLBACK TO install_people" if outer else "ROLLBACK")
        if outer:
            conn.execute("RELEASE install_people")
        raise
    conn.execute("RELEASE install_people" if outer else "COMMIT")


def revision(conn):
    return conn.execute("SELECT revision FROM people_meta WHERE id=1").fetchone()[0]


def _changed(db):
    db.execute("UPDATE people_meta SET revision=revision+1 WHERE id=1")


def _id(value, *, owner=False):
    if type(value) is not int or not (0 if owner else 1) <= value < 2**63:
        raise ValueError("编号或版本无效")
    return value


def _normal(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _role_digest(role):
    key = _normal(role)
    canonical = _FORMS.get(key, (key,))[0]
    return sha256(b"people-role-v1\0" + canonical.encode("utf-8")).digest()


def _register_role(db, role):
    # Keep only the existence of previous owner-role confirmations. After an edge disappears,
    # FTS must not reconstruct it from an old note. No name, text, record id or account is kept.
    db.execute("INSERT OR IGNORE INTO people_known_role(digest) VALUES(?)", (_role_digest(role),))


_RESERVED = {"我", "本人", "自己", "你", "他", "她", "它", "他们", "她们", "我们", "ta", "谁"}


def _label(text, limit=32):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("姓名、别名或关系名称无效")
    text = unicodedata.normalize("NFKC", text.strip())
    if (
        not 1 <= len(text) <= limit
        or not re.fullmatch(r"[\w· .'-]+", text)
        or not any(c.isalpha() for c in text)
        or _normal(text) in _RESERVED
        or sensitive(text)
        or identity.is_proof(text)
    ):
        raise ValueError(f"姓名、别名或关系名称须为 1 到 {limit} 字，避免代词及特殊符号")
    return text


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("请使用 YYYY-MM-DD 格式的日期")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError("日期无效") from None


def _people(db):
    rows = {
        pid: {"id": pid, "name": name, "aliases": []}
        for pid, name in db.execute("SELECT id,name FROM people_person ORDER BY id")
    }
    for pid, alias in db.execute("SELECT person_id,name FROM people_alias ORDER BY person_id,position"):
        rows[pid]["aliases"].append(alias)
    return rows


def _confirmed(db):
    # Do not interpret an arbitrary QQ private chat as a statement by the owner.
    if db.execute("SELECT 1 FROM qq_chat_sessions LIMIT 1").fetchone():
        return identity.snapshot(db)[1]
    return None


_SOURCES = """
    FROM records r LEFT JOIN chat_turns t ON t.memory_id=r.id
    LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id
    WHERE r.target_id IS NULL AND r.source<>'问答提问' AND (
        (t.id IS NULL AND r.actor='owner') OR
        (t.id IS NOT NULL AND t.model NOT IN ('本地收件','本地插件')
         AND (q.thread_id IS NULL OR q.thread_id=?))
    )"""
_TEXT = "CASE WHEN t.id IS NOT NULL AND r.version=1 THEN t.quote ELSE r.text END"


def _relations(db):
    today = datetime.now(_LOCAL).date().isoformat()
    confirmed = _confirmed(db)
    rows = db.execute(
        """SELECT e.*,r.updated_at,
                  CASE WHEN r.version=1 AND t.id IS NOT NULL THEN t.created_at ELSE r.updated_at END AS stamp,
                  q.thread_id AS qq
           FROM people_relation e JOIN records r ON r.id=e.record_id AND r.version=e.version
           LEFT JOIN chat_turns t ON t.memory_id=r.id LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id
           ORDER BY e.id"""
    )
    for row in rows:
        item = dict(row)
        qq = item.pop("qq")
        item["active"] = (
            (not qq or qq == confirmed)
            and (not item["valid_from"] or item["valid_from"] <= today)
            and (not item["valid_to"] or today <= item["valid_to"])
        )
        yield item


def _public(edge):
    return {k: v for k, v in edge.items() if k not in ("updated_at", "stamp")}


def snapshot(memory):
    with memory._db() as db:
        return {
            "revision": revision(db),
            "people": list(_people(db).values()),
            "relations": [_public(edge) for edge in _relations(db)],
        }


def _invalidate(db, *, person=None, edge=None):
    # Later replies can repeat an earlier assistant's copy without a direct record reference.
    db.execute(
        """INSERT OR IGNORE INTO stale_context(turn_id)
           SELECT t.id FROM (
               SELECT cited.thread_id,min(cited.id) AS first_id
               FROM people_relation e JOIN chat_refs c ON c.record_id=e.record_id
               JOIN chat_turns cited ON cited.id=c.turn_id
               WHERE e.id=? OR e.subject_id=? OR e.object_id=?
               GROUP BY cited.thread_id
           ) used JOIN chat_turns t ON t.thread_id=used.thread_id AND t.id>=used.first_id""",
        (edge, person, person),
    )


def _check_revision(db, expected_revision):
    # The loopback UI must submit the displayed revision. Trusted callers can
    # still make unconditional changes by ID.
    if expected_revision is not None and _id(expected_revision, owner=True) != revision(db):
        raise ValueError("人物或关系已变化，请刷新后重新确认。")


def save_person(memory, name, aliases=(), *, person_id=None, expected_revision=None):
    name = _label(name)
    if not isinstance(aliases, (list, tuple)) or len(aliases) > 12:
        raise ValueError("每人最多 12 个别名")
    unique = {}
    for value in aliases:
        alias = _label(value)
        if _normal(alias) != _normal(name):
            unique.setdefault(_normal(alias), alias)
    with memory._db(write=True) as db:
        _check_revision(db, expected_revision)
        if person_id is None:
            if db.execute("SELECT count(*) FROM people_person WHERE id>0").fetchone()[0] >= 300:
                raise ValueError("最多可建立 300 个人物")
            person_id = db.execute("INSERT INTO people_person(name) VALUES(?)", (name,)).lastrowid
        else:
            _id(person_id)
            _invalidate(db, person=person_id)
            if not db.execute("UPDATE people_person SET name=? WHERE id=?", (name, person_id)).rowcount:
                raise KeyError("未找到人物")
            db.execute("DELETE FROM people_alias WHERE person_id=?", (person_id,))
        db.executemany(
            "INSERT INTO people_alias(person_id,name,position) VALUES(?,?,?)",
            ((person_id, alias, i) for i, alias in enumerate(unique.values())),
        )
        _changed(db)
        return {"id": person_id, "name": name, "aliases": list(unique.values())}


def save_relation(
    memory,
    subject_id,
    relation,
    object_id,
    record_id,
    *,
    expected_version,
    valid_from=None,
    valid_to=None,
    replace_id=None,
):
    _id(subject_id, owner=True)
    _id(object_id, owner=True)
    _id(record_id)
    _id(expected_version)
    relation = _label(relation, 16)
    start, end = _date(valid_from), _date(valid_to)
    if start and end and start > end:
        raise ValueError("关系结束日期早于起始日期")
    if subject_id == object_id:
        raise ValueError("关系两端须为不同人物")
    with memory._db(write=True) as db:
        if (
            db.execute(
                "SELECT count(*) FROM people_person WHERE id IN (?,?)", (subject_id, object_id)
            ).fetchone()[0]
            != 2
        ):
            raise KeyError("未找到人物")
        row = db.execute(
            f"SELECT r.version,{_TEXT} {_SOURCES} AND r.id=?", (_confirmed(db), record_id)
        ).fetchone()
        if not row or not row[1] or sensitive(row[1]) or identity.is_proof(row[1]):
            raise ValueError("请选择本人的有效记忆作为关系依据")
        if row[0] != expected_version:
            raise ValueError("依据版本已变化，请刷新后确认")
        if replace_id is not None:
            _id(replace_id)
            _invalidate(db, edge=replace_id)
            if not db.execute("DELETE FROM people_relation WHERE id=?", (replace_id,)).rowcount:
                raise KeyError("原关系已不存在")
        fields = (subject_id, relation, object_id, record_id, expected_version, start, end)
        duplicate = db.execute(
            """SELECT id FROM people_relation WHERE subject_id=? AND relation=? AND object_id=?
               AND record_id=? AND version=? AND valid_from IS ? AND valid_to IS ?""",
            fields,
        ).fetchone()
        if duplicate:
            rid = duplicate[0]
        else:
            if db.execute("SELECT count(*) FROM people_relation").fetchone()[0] >= 1200:
                raise ValueError("最多可建立 1200 条人物关系")
            rid = db.execute(
                """INSERT INTO people_relation(subject_id,relation,object_id,record_id,version,valid_from,valid_to)
                   VALUES(?,?,?,?,?,?,?)""",
                fields,
            ).lastrowid
        if subject_id == 0:
            _register_role(db, relation)
        _changed(db)
        return next(_public(edge) for edge in _relations(db) if edge["id"] == rid)


def remove_person(memory, person_id, *, expected_revision=None):
    _id(person_id)
    with memory._db(write=True) as db:
        _check_revision(db, expected_revision)
        _invalidate(db, person=person_id)
        if not db.execute("DELETE FROM people_person WHERE id=?", (person_id,)).rowcount:
            raise KeyError("未找到人物")
        _changed(db)
        return {"id": person_id, "deleted": True}


def remove_relation(memory, relation_id, *, expected_revision=None):
    _id(relation_id)
    with memory._db(write=True) as db:
        _check_revision(db, expected_revision)
        _invalidate(db, edge=relation_id)
        if not db.execute("DELETE FROM people_relation WHERE id=?", (relation_id,)).rowcount:
            raise KeyError("未找到关系")
        _changed(db)
        return {"id": relation_id, "deleted": True}


_KIN = (
    "妹妹|姐姐|弟弟|哥哥|女儿|儿子|母亲|父亲|妈妈|爸爸|妈|爸|爷爷|奶奶|外公|外婆|"
    "妻子|丈夫|爱人|男朋友|女朋友|同学|同事|室友|朋友|老师|导师|表姐|表妹|表哥|表弟"
)
_NAME = r"[\u3400-\u9fff]{2,4}|[A-Za-z][A-Za-z'-]{1,19}"
_NAMED = re.compile(rf"我(?:的)?({_KIN})(?:名叫|叫做|叫|名字是|名字叫)\s*({_NAME})[。.!！]?")
_IS_KIN = re.compile(rf"({_NAME})是我(?:的)?({_KIN})[。.!！]?")


def suggest(memory):
    """Read-only candidates from a small set of explicit first-person sentences."""
    result, seen = [], set()
    with memory._db() as db:
        rows = db.execute(
            f"""SELECT r.id,r.version,{_TEXT} AS quote {_SOURCES}
                AND r.kind IN ('note','fact')
                AND NOT EXISTS(SELECT 1 FROM people_relation p WHERE p.record_id=r.id)
                ORDER BY r.updated_at DESC,r.id DESC LIMIT 100""",
            (_confirmed(db),),
        )
        for rid, version, text in rows:
            if not text or len(text) > 80 or sensitive(text) or identity.is_proof(text):
                continue
            if match := _NAMED.fullmatch(text.strip()):
                relation, name = match.groups()
            elif match := _IS_KIN.fullmatch(text.strip()):
                name, relation = match.groups()
            else:
                continue
            if re.search(
                "我|你|他|她|别人|什么|不|可能|也许|难道|好像|据说|谁|假如|如果|应该|吗|呢|吧|一个|还是|"
                "明天|今天|回家|起床|帮忙|[才曾又也]$",
                name,
            ):
                continue
            key = (_normal(name), relation)
            if key in seen or key[0] in _RESERVED:
                continue
            seen.add(key)
            result.append(
                {
                    "subject_id": 0,
                    "relation": relation,
                    "name": name,
                    "record_id": rid,
                    "version": version,
                    "quote": text,
                }
            )
            if len(result) >= 8:
                break
    return result


_SYNONYMS = (
    ("妈妈", "母亲", "妈"),
    ("爸爸", "父亲", "爸"),
    ("姐姐", "姐"),
    ("妹妹", "妹"),
    ("哥哥", "哥"),
    ("弟弟", "弟"),
    ("妻子", "老婆"),
    ("丈夫", "老公"),
)
_FORMS = {word: group for group in _SYNONYMS for word in group}
_PRONOUN = re.compile(r"^(?:那|那么|所以|请问|还有)?(?:她|他|ta)(?!们)")
_PLURAL = re.compile("哪些|都有谁|有谁|几位|所有|列出|分别|都叫")
_WEATHER = re.compile(r"天气|降水|预报|下(?:小|大|中|暴)?雨|有(?:小|大|中|暴)雨")
_PROFILE = re.compile("是谁|关系|关于|什么人|介绍|认识|记得|哪些人")
_RELATION_QUESTION = re.compile(
    "是谁|谁是|什么关系|什么人|叫什[么麽]|叫啥|哪位|都有谁|哪一个|名字叫|名字是什么"
)
_ADDITIONAL_ROLES = (
    "老板|上司|领导|经理|搭档|同桌|邻居|同伴|姐夫|嫂子|弟媳|女婿|儿媳|舅舅|表兄|堂哥|堂姐|叔叔|阿姨"
)
_AMBIGUOUS = "人物同名待澄清"
_UNCONFIRMED = "人物关系未确认"


class _Ambiguous(Exception):
    """Never include candidate names, ids or quotes in a clarification."""


class _UnknownPath(Exception):
    """A missing directed hop must not retrieve a different neighbour as a substitute."""


def _previous(db, history, thread):
    """A pronoun may refer only to the immediately preceding, current user turn in this chat."""
    if not history or not thread:
        return ""
    from .conversations import _CURRENT

    last = dict(history[-1])
    row = db.execute(
        f"""SELECT t.id,t.user,t.created_at FROM chat_turns t
            WHERE t.thread_id=? AND t.id=(SELECT max(id) FROM chat_turns WHERE thread_id=?)
              AND t.model NOT IN ('本地收件','本地插件') AND {_CURRENT}""",
        (thread, thread),
    ).fetchone()
    if not row or row["id"] != last.get("id") or row["user"] != last.get("user"):
        return ""
    age = datetime.now(UTC) - datetime.fromisoformat(row["created_at"])
    if not timedelta(0) <= age <= timedelta(days=1) or sensitive(row["user"]):
        return ""
    return _normal(row["user"][:1024])


def _word(c):
    return c.isascii() and (c.isalnum() or c == "_")


class _Graph:
    """A bounded, read-only snapshot. No fuzzy matching or inferred inverse edges."""

    def __init__(self, db):
        self.people = _people(db)
        self.owner_roles = {row[0] for row in db.execute("SELECT digest FROM people_known_role")}
        all_edges = list(_relations(db))
        self.edges = [edge for edge in all_edges if edge["active"]]
        self.known = set()
        self.roles = set((_KIN + "|" + _ADDITIONAL_ROLES).split("|")) | set(_FORMS)
        self.names = defaultdict(set)
        self.tokens = defaultdict(list)
        self.outgoing = defaultdict(lambda: defaultdict(list))
        for pid, person in self.people.items():
            if pid != 0:
                for name in (person["name"], *person["aliases"]):
                    self.names[_normal(name)].add(pid)
        for alias in sorted(self.names, key=len, reverse=True):
            self.tokens[alias[0]].append(alias)
        for edge in all_edges:
            role = _normal(edge["relation"])
            for key in _FORMS.get(role, (role,)):
                self.roles.add(key)
                self.known.add((edge["subject_id"], key))
                if edge["active"]:
                    self.outgoing[edge["subject_id"]][key].append(edge)

    def mentions(self, text):
        """Prefer 小雨姐 over 小雨 and avoid Ann inside Joanne."""
        end = 0
        for pos, char in enumerate(text):
            if pos < end:
                continue
            for key in self.tokens.get(char, ()):
                if not text.startswith(key, pos):
                    continue
                stop = pos + len(key)
                if _word(char) and pos and _word(text[pos - 1]):
                    continue
                if _word(key[-1]) and stop < len(text) and _word(text[stop]):
                    continue
                if (
                    len(key) == 1
                    and not _word(char)
                    and (
                        (pos and text[pos - 1].isalnum())
                        or (stop < len(text) and text[stop] not in "的是，。？ ")
                    )
                ):
                    continue
                end = stop
                yield pos, stop, key
                break

    def walk(self, pid, suffix):
        """Read successive directed labels. Multiple unresolved intermediate people stop traversal."""
        path = []
        for step in range(4):
            tail = re.sub(r"^(?:的|['’]s)\s*", "", suffix.lstrip())
            by_role = self.outgoing[pid]
            role = max((k for k in self.roles if tail.startswith(k)), key=len, default="")
            # A custom role need no longer exist as text in the database.
            if (
                pid == 0
                and not path
                and role not in by_role
                and self.owner_roles
                and any(
                    _role_digest(tail[:n]) in self.owner_roles for n in range(1, min(48, len(tail)) + 1)
                )
            ):
                raise _UnknownPath
            if not role:
                break
            if role not in by_role or step == 3:
                if pid or path or (pid, role) in self.known:
                    raise _UnknownPath
                break
            suffix = tail[len(role) :].lstrip()
            matches = by_role[role]
            qualifier = next(self.mentions(suffix), None)
            if qualifier and qualifier[0] == 0 and not suffix.startswith("的"):
                matches = [e for e in matches if e["object_id"] in self.names[qualifier[2]]]
                if not matches:
                    raise _Ambiguous
                suffix = suffix[qualifier[1] :]
            targets = {e["object_id"] for e in matches}
            if len(targets) != 1:
                if not _PLURAL.search(suffix) or suffix.startswith("的"):
                    raise _Ambiguous
                return path + matches, None
            pid = matches[0]["object_id"]
            path.append(matches[0])
        return path, pid

    def explicit(self, text):
        """Return just the matched path and its unique endpoint, if present."""
        if _WEATHER.search(text):
            return [], None
        mentions = list(self.mentions(text))
        # The owner role can qualify a name shared by different people, e.g. 我妹妹小雨.
        own = re.search(r"(?:我|本人)(?:的)?", text)
        if own and (not mentions or own.start() < mentions[0][0]):
            path, endpoint = self.walk(0, text[own.end() :])
            if path:
                return path, endpoint
        if not own and (not mentions or mentions[0][0] > 0):
            path, endpoint = self.walk(0, text)
            if path:
                return path, endpoint
        if not mentions:
            return [], None
        if any(len(self.names[key]) != 1 for _, _, key in mentions):
            raise _Ambiguous
        ids = {next(iter(self.names[key])) for _, _, key in mentions}
        if len(ids) > 1:
            if len(ids) != 2:
                return [], None
            return [e for e in self.edges if {e["subject_id"], e["object_id"]} == ids], None
        pid = ids.pop()
        path, endpoint = self.walk(pid, text[mentions[-1][1] :])
        if path:
            return path, endpoint
        direct = [e for e in self.edges if {e["subject_id"], e["object_id"]} == {0, pid}]
        if direct:
            return direct, pid
        if _PROFILE.search(text) or text == mentions[0][2]:
            return [e for e in self.edges if pid in (e["subject_id"], e["object_id"])], pid
        return [], pid

    def select(self, db, text, history, thread):
        pronoun = _PRONOUN.match(text)
        if not pronoun or any(self.mentions(text)):
            return self.explicit(text)
        previous = _previous(db, history, thread)
        if not previous:
            return [], None
        if re.search(r"和|以及|还有|跟|、|他们|她们", previous):
            if any(self.mentions(previous)) or any(r in previous for _, r in self.known):
                raise _Ambiguous
            return [], None
        base, pid = self.explicit(previous)
        if pid is None or pid == 0:
            if base or any(self.mentions(previous)):
                raise _Ambiguous
            return [], None
        path, endpoint = self.walk(pid, text[pronoun.end() :])
        return base + path, endpoint


def _permitted(db, query, thread):
    if not query or sensitive(query) or identity.is_proof(query):
        return False
    return not (
        thread
        and db.execute("SELECT 1 FROM qq_chat_sessions WHERE thread_id=?", (thread,)).fetchone()
        and thread != _confirmed(db)
    )


def focus(memory, query, history=(), *, thread=None):
    """Local search labels only. Never send this dictionary to a model or client."""
    with memory._db() as db:
        if not _permitted(db, query, thread):
            return None
        graph = _Graph(db)
        text = _normal(query[:1024])
        try:
            edges, pid = graph.select(db, text, history, thread)
        except (_Ambiguous, _UnknownPath):
            return None
        if not pid:
            return None
        path = {pid} | {p for e in edges for p in (e["subject_id"], e["object_id"])}
        if any(not graph.names[key].intersection(path) for _, _, key in graph.mentions(text)):
            return None
        owners = defaultdict(set)
        display = {}

        def add(value, target):
            key = _normal(value)
            owners[key].add(target)
            display.setdefault(key, value)

        for target, person in graph.people.items():
            if target:
                for label in (person["name"], *person["aliases"]):
                    add(label, target)
        for role, edges in graph.outgoing[0].items():
            for edge in edges:
                if len(role) > 1:
                    add(role, edge["object_id"])
                add("我" + role, edge["object_id"])
                add("我的" + role, edge["object_id"])

        name = graph.people[pid]["name"]
        if owners[_normal(name)] != {pid}:
            return None
        labels, others = [], []
        for key in sorted(owners, key=lambda k: (-len(k), k)):
            (labels if owners[key] == {pid} else others).append(display[key])
        return {"name": name, "labels": labels, "others": others}


def _selection(db, query, history, thread):
    if not _permitted(db, query, thread):
        return {}, [], None
    graph = _Graph(db)
    text = _normal(query[:1024])
    try:
        edges, endpoint = graph.select(db, text, history, thread)
    except _Ambiguous:
        return {}, [], _AMBIGUOUS
    except _UnknownPath:
        if any(len(graph.names[key]) > 1 for _, _, key in graph.mentions(text)):
            return {}, [], _AMBIGUOUS
        return {}, [], _UNCONFIRMED if _RELATION_QUESTION.search(text) else None
    if not edges and _RELATION_QUESTION.search(text) and any(graph.mentions(text)):
        return {}, [], _UNCONFIRMED
    edges = list({e["id"]: e for e in edges}.values())[:6]
    ids = {pid for e in edges for pid in (e["subject_id"], e["object_id"])}
    if endpoint is not None:
        ids.add(endpoint)
    return {pid: graph.people[pid] for pid in sorted(ids)}, edges, None


def resolve(memory, query, history=(), *, thread=None):
    """Local structured view. No unselected people or raw conversation identifiers."""
    with memory._db() as db:
        people, edges, status = _selection(db, query, history, thread)
        return {
            "people": list(people.values()),
            "relations": [_public(e) for e in edges],
            "record_ids": list(dict.fromkeys(e["record_id"] for e in edges)),
            "ambiguous": status == _AMBIGUOUS,
        }


def evidence(memory, query, history=(), *, thread=None):
    """Return minimal chat evidence and the exact source revisions it depends on."""
    with memory._db() as db:
        people, edges, status = _selection(db, query, history, thread)
        if status:
            text = (
                "称呼或指代不能唯一确定人物。"
                if status == _AMBIGUOUS
                else "该关系缺少当前有效的确认依据。"
            )
            return [{"记忆层": status, "内容": text}], {}
        entries, versions = [], {}
        for edge in edges:
            subject = people[edge["subject_id"]]["name"]
            target = people[edge["object_id"]]["name"]
            item = {
                "记忆层": "人物关系",
                "来源": "本人确认",
                "编号": edge["record_id"],
                "版本": edge["version"],
                "记录时间": datetime.fromisoformat(edge["stamp"])
                .astimezone(_LOCAL)
                .isoformat(timespec="seconds"),
                "内容": f"{subject}的{edge['relation']}是{target}。",
            }
            if edge["valid_from"] or edge["valid_to"]:
                item["有效期"] = [edge["valid_from"], edge["valid_to"]]
            entries.append(item)
            versions[edge["record_id"]] = edge["updated_at"]
        return entries, versions
