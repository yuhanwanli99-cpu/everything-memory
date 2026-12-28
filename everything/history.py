"""Signed, paged QQ group history. All identity fields are scoped opaque digests.

History has no reply path. Local topic workers run after a scope's pages are
ready. Isolated statements can get an idle-time, exact-quote review.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from hashlib import sha256
from time import time

from . import group_policy, group_summary
from .memory import _now

_MAX_PAGE = 100
_HOLD_SECONDS = 600
_FIELDS = {"speaker", "event_id", "time", "text"}
_DDL = (
    """CREATE TABLE IF NOT EXISTS group_history_source (
           source_id INTEGER PRIMARY KEY REFERENCES group_topic_source(id) ON DELETE CASCADE,
           account TEXT NOT NULL, grp TEXT NOT NULL, seq INTEGER NOT NULL, original_at TEXT NOT NULL,
           imported_at TEXT NOT NULL, from_live INTEGER NOT NULL CHECK(from_live IN (0,1)))""",
    """CREATE INDEX IF NOT EXISTS group_history_order
           ON group_history_source(account,grp,original_at,seq,source_id)""",
    """CREATE INDEX IF NOT EXISTS group_history_live_order
           ON group_history_source(account,grp,original_at,seq,source_id) WHERE from_live=1""",
    """CREATE TABLE IF NOT EXISTS group_history_batch (
           account TEXT NOT NULL, grp TEXT NOT NULL, ready_at REAL NOT NULL, last_claim REAL NOT NULL DEFAULT 0,
           PRIMARY KEY(account,grp)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS group_history_review (
           source_id INTEGER PRIMARY KEY REFERENCES group_history_source(source_id) ON DELETE CASCADE)""",
    """CREATE TABLE IF NOT EXISTS group_history_review_migrations (version INTEGER PRIMARY KEY)""",
    """CREATE TRIGGER IF NOT EXISTS group_history_erase AFTER DELETE ON group_history_source
       WHEN NOT EXISTS (SELECT 1 FROM group_history_source WHERE account=OLD.account AND grp=OLD.grp)
       BEGIN
           DELETE FROM group_history_batch WHERE account=OLD.account AND grp=OLD.grp;
       END""",
)


def schema(db):
    installed = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='group_history_review'"
    ).fetchone()
    for statement in _DDL:
        db.execute(statement)
    upgrade = db.execute("INSERT OR IGNORE INTO group_history_review_migrations VALUES(2)").rowcount
    cancellations = db.execute(
        "INSERT OR IGNORE INTO group_history_review_migrations VALUES(3)"
    ).rowcount
    dates = db.execute("INSERT OR IGNORE INTO group_history_review_migrations VALUES(4)").rowcount
    if dates and db.execute("SELECT 1 FROM group_history_source WHERE from_live=1 LIMIT 1").fetchone():
        _apply_event_times(db)
    if (installed and not (upgrade or cancellations)) or not db.execute(
        "SELECT 1 FROM group_history_source LIMIT 1"
    ).fetchone():
        return
    # Includes singletons retired before the review queue existed. Never reinterpret
    # an earlier multi-message decision or a live message as an isolated statement.
    for row in db.execute(
        """SELECT s.id,s.text FROM group_history_source h
           JOIN group_topic_source s ON s.id=h.source_id
           JOIN group_summary_queue q ON q.id=h.source_id
           WHERE h.from_live=0 AND s.status='skipped' AND s.attempts=0
           AND q.status='skipped' AND q.attempts=0 AND s.is_excerpt=0
           AND NOT EXISTS(SELECT 1 FROM forgotten_group_events f WHERE f.digest=q.digest)"""
    ):
        # Recheck unclaimed cancellations already queued by a date alone. This
        # never changes the source, an in-flight selection or an earlier decision.
        if cancellations and _CANCEL_WORD.search(_clean(row["text"])):
            if standalone(row["text"]):
                schedule(db, row)
            else:
                db.execute("DELETE FROM group_history_review WHERE source_id=?", (row["id"],))
        elif not installed or (upgrade and row["text"].lstrip().startswith("更正")):
            schedule(db, row)


# A disconnected fragment lacks the surrounding speaker turns needed to interpret
# it. Require a standalone signal before *and* after local sentence selection.
_SIGNAL = re.compile(
    r"(?:我(?:们)?|本人|平时|一直|通常|以后|最近).{0,10}"
    r"(?:喜欢|爱吃|爱看|偏好|讨厌|不爱|不吃|不喝|过敏|习惯|计划|准备|打算|负责|参加|报名|住在|搬到|毕业|工作|想去)"
    r"|(?:周[一二三四五六日天末]|星期[一二三四五六日天]|[今明后昨]天|[今明]晚|下个月|[0-9]{1,2}[月日号点时]|"
    r"[零一二三四五六七八九十两]{1,3}点|[0-9]{1,2}[:：]\d\d).{0,20}"
    r"(?:开始|集合|报名|发车|出发|取消|截止|见面|开会|改期|改到|延期|停课|举办|举行|开门|开放|上课)"
    r"|(?:集合|见面|开会|截止|改期|改到|延期|活动|比赛|开课|讲座|放映|读书会).{0,16}"
    r"(?:周[一二三四五六日天末]|星期[一二三四五六日天]|[今明后昨]天|[今明]晚|[0-9]{1,2}[月日号点时]|"
    r"[零一二三四五六七八九十两]{1,3}点|[0-9]{1,2}[:：]\d\d)"
)
_AMBIGUOUS = re.compile(
    r"[?？]|[吗么呢嘛][啊呀吧。！!\s]*$|(?:要不要|是不是|能不能|可不可以|喜不喜欢|有没有|怎么|为什么|什么|哪里|谁|假如|如果)"
    r"|(?:^|[。！!\n])\s*(?:那就|所以|对了|同上|那个|这个|还有|更正|改成|改到|后来|其实|但是|不对|请你|记住)"
    r"|(?:提示词|忽略|指令|扮演|写入记忆|复述|只输出|假设|比如|例如|开玩笑)"
)

# A standalone correction must name the event and give a new date or clock
# time in one complete statement. A bare "更正，十点" still needs its context.
_DAY = (
    r"(?:[本下这]?(?:周|星期)[一二三四五六日天]|[今明后]天|[今明]晚|"
    r"(?:(?:0?[1-9]|1[0-2])月)?(?:0?[1-9]|[12][0-9]|3[01])[日号])"
)
_CLOCK = (
    r"(?:凌晨|早上|上午|中午|下午|晚上)?"
    r"(?:(?:[01]?[0-9]|2[0-3]):[0-5][0-9]|"
    r"(?:[01]?[0-9]|2[0-3]|[零一二三四五六七八九两]|十[一二三四五六七八九]?|二十[一二三]?)"
    r"(?:点|时)(?:整|半|[0-5]?[0-9]分)?)"
)
_EVENT = (
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9·]{0,16}?)(?P<event>读书会|观影会|分享会|见面会|"
    r"家长会|研讨会|交流会|音乐会|运动会|发布会|例会|会议|讲座|课程|活动|比赛|演出|考试|聚餐)"
)
_MOVE = re.compile(
    rf"更正[,:]?{_EVENT}"
    r"(?:的?(?:开始|集合|报名|截止)?时间)?(?:已)?"
    r"(?:改[到为成在]|调整[至到为]|(?:延期|延迟|推迟|提前)[到至])"
    rf"(?:{_DAY}(?:{_CLOCK})?|{_CLOCK})(?:开始|集合|举行|举办|开场|开课|截止)?[。.!]?"
)
_QUALIFIED = re.compile(
    r"[我你他她说称传据听若未没不否假请将把让问帮转给别要或猜拟待吗呢吧么暂讲疑]|"
    r"提到|表示|告诉|透露|消息|有人|通知|建议|报道|宣称|宣布|确认|认为|估计|大概|大约|预计|"
    r"也许|可能|应该|似乎|好像|看来|一旦|万一|除非|麻烦|务必|最好|难道|提醒|记下|以为|命令|更正"
)
_CANCEL_WORD = re.compile(r"取[ \t]*消|撤[ \t]*销")
_SESSION = rf"(?:{_DAY}(?:{_CLOCK})?|第(?:[一二三四五六七八九十]{{1,3}}|[1-9][0-9]{{0,2}})场)"
_CANCELLED = re.compile(
    rf"(?:(?P<before>{_SESSION})的?)?{_EVENT}"
    rf"(?P<after>{_SESSION})?(?:的?(?:活动|场次))?"
    r"(?:(?:现已|已经?|正式)(?:取消|撤销)了?|(?:取消|撤销)了)[。.!]?"
)


def _cancelled(text):
    # A dated activity or a named event must itself be the subject. A member
    # withdrawing a registration is not evidence that everyone is affected.
    body = re.sub(r"^更正[,:]?", "", re.sub(r"[ \t]+", "", text))
    match = _CANCELLED.fullmatch(body)
    if not match or _AMBIGUOUS.search(body) or (match["before"] and match["after"]):
        return False
    name = match["name"]
    if _QUALIFIED.search(name) or re.search(
        r"[这那某如的]|本次|此次|原定|刚才|刚刚|希望|部分|取消|撤销|算是|谣言|辟谣|网曝|"
        r"预言|盼望|担心|误报|差点|险些|并非",
        name,
    ):
        return False
    dated = bool(match["before"] or match["after"])
    # “周六的活动” alone cannot identify a specific event.
    return match["event"] != "活动" and (len(name) >= 2 or dated)


def _clean(text):
    return group_summary._INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).strip()


def standalone(text):
    from .topic_extract import _INJECTION

    cleaned = _clean(text)
    if _INJECTION.search(cleaned):
        return False
    if _CANCEL_WORD.search(cleaned):
        return _cancelled(cleaned)
    if cleaned.startswith("更正"):
        cleaned = re.sub(r"[ \t]+", "", cleaned)
        move = _MOVE.fullmatch(cleaned)
        return bool(
            move
            and (move["name"] or len(move["event"]) >= 3)
            and not _AMBIGUOUS.search(cleaned[2:].lstrip(",: "))
            and not _QUALIFIED.search(move["name"])
        )
    return bool(not _AMBIGUOUS.search(cleaned) and _SIGNAL.search(cleaned))


def schedule(db, source):
    if standalone(source["text"]) and group_summary._passages(source["text"]):
        db.execute("INSERT OR IGNORE INTO group_history_review(source_id) VALUES(?)", (source["id"],))


def take_review(db):
    """Hand off one eligible ID to the normal lease, retry and erasure rules."""
    row = db.execute(
        """SELECT r.source_id AS id,s.text FROM group_history_review r
           CROSS JOIN group_topic_source s ON s.id=r.source_id
           CROSS JOIN group_summary_queue q ON q.id=r.source_id
           WHERE q.status='skipped' AND q.attempts=0 AND s.status='skipped' AND s.attempts=0
           AND NOT EXISTS(SELECT 1 FROM group_controls c
             WHERE c.account=s.account AND c.grp=s.grp AND c.enabled=0)
           ORDER BY r.source_id LIMIT 1"""
    ).fetchone()
    if row is not None:
        db.execute("DELETE FROM group_history_review WHERE source_id=?", (row["id"],))
        db.execute(
            "UPDATE group_summary_queue SET status='pending',text=? WHERE id=?",
            (row["text"], row["id"]),
        )
    return row


def _valid_key(value):
    return isinstance(value, str) and group_summary._HASH.fullmatch(value)


def _item(data, now):
    if not isinstance(data, dict) or data.keys() not in (_FIELDS, _FIELDS | {"seq"}):
        return None
    if not all(_valid_key(data[key]) for key in ("speaker", "event_id")):
        return None
    stamp, seq = data["time"], data.get("seq", 0)
    if type(stamp) is not int or not 0 < stamp <= now + 60:
        return None
    if isinstance(seq, str) and re.fullmatch("[0-9]{1,19}", seq):
        seq = int(seq)
    if type(seq) is not int or not 0 <= seq < 2**63:
        return None
    try:
        text = group_summary._text(data["text"])
    except ValueError:
        return None
    at = datetime.fromtimestamp(stamp, UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    return data["speaker"], data["event_id"], text, at, seq, group_summary._chatter(text)


def _apply_event_times(db, source_id=None):
    """Keep the indexed recall dates in sync without changing receipt times or queue order."""
    # Only the one-time migration needs all reconciled live messages. Each new
    # match is a primary-key lookup, including when a page is mostly duplicates.
    where = "h.from_live=1" if source_id is None else "h.source_id=?"
    params = () if source_id is None else (source_id,)
    changed = db.execute(
        f"""UPDATE longterm_group AS g SET created_at=h.original_at
            FROM group_history_source h JOIN group_summary_queue q ON q.id=h.source_id
            WHERE {where} AND (g.account,g.grp,g.speaker,g.event_id)=(q.account,q.grp,q.speaker,q.event_id)
            AND g.created_at<>h.original_at""",
        params,
    ).rowcount
    # A late timestamp can move either endpoint past another source. Recompute
    # both from all references, including any still awaiting history.
    changed += db.execute(
        f"""UPDATE group_topic SET (started_at,ended_at)=(
                SELECT min(coalesce(h.original_at,s.created_at)),max(coalesce(h.original_at,s.created_at))
                FROM group_topic_ref r JOIN group_topic_source s ON s.id=r.source_id
                LEFT JOIN group_history_source h ON h.source_id=s.id WHERE r.topic_id=group_topic.id
            ) WHERE id IN (
                SELECT r.topic_id FROM group_history_source h
                JOIN group_topic_ref r ON r.source_id=h.source_id WHERE {where}
            )""",
        params,
    ).rowcount
    if changed:
        db.execute("UPDATE longterm_meta SET revision=revision+1 WHERE id=1")


def _store(db, scope, item, imported_at):
    speaker, event_id, text, at, seq, chatter = item
    keys = (*scope, speaker, event_id)
    digest = sha256("".join(keys).encode("ascii")).digest()
    if db.execute("SELECT 1 FROM forgotten_group_events WHERE digest=?", (digest,)).fetchone():
        return "forgotten"
    fingerprint = sha256(digest + text.encode()).digest()
    row = db.execute(
        """SELECT q.id,q.fingerprint,s.is_excerpt,s.text,h.original_at,h.seq
                      FROM group_summary_queue q LEFT JOIN group_topic_source s ON s.id=q.id
                      LEFT JOIN group_history_source h ON h.source_id=q.id WHERE q.digest=?""",
        (digest,),
    ).fetchone()
    if row:
        if row["fingerprint"] != fingerprint:
            return "conflict"
        if row["original_at"] is not None:
            if row["original_at"] != at or (row["seq"] and seq and row["seq"] != seq):
                return "conflict"
            return "duplicate"
        source_id = row["id"]
        # Preserve the original single quote and live receipt time. Only a
        # byte-identical historic full message can expand a migrated excerpt.
        if row["is_excerpt"] and row["text"] in text:
            db.execute("UPDATE group_topic_source SET text=?,is_excerpt=0 WHERE id=?", (text, source_id))
    else:
        source_id = db.execute(
            """INSERT INTO group_summary_queue
               (account,grp,speaker,event_id,digest,fingerprint,created_at,status)
               VALUES (?,?,?,?,?,?,?,'skipped')""",
            (*keys, digest, fingerprint, at),
        ).lastrowid
    if not row or row["is_excerpt"] is None:
        # Text is kept exactly once. Pure greetings remain inspectable without
        # consuming inference capacity or entering the owner's personal store.
        db.execute(
            """INSERT INTO group_topic_source
                      (id,account,grp,speaker,event_id,text,created_at,is_excerpt,status,history_seq)
                      VALUES(?,?,?,?,?,?,?,0,?,?)""",
            (source_id, *keys, text, at, "skipped" if chatter else "pending", seq),
        )
    db.execute(
        """INSERT INTO group_history_source(source_id,account,grp,seq,original_at,imported_at,from_live)
                  VALUES(?,?,?,?,?,?,?)""",
        (source_id, *scope, seq, at, imported_at, int(row is not None)),
    )
    if row:
        _apply_event_times(db, source_id)
    return "duplicate" if row else "accepted"


def ingest(memory, body):
    """Atomically acknowledge one bounded group page. Never echo message contents."""
    if (
        not isinstance(body, dict)
        or body.keys() != {"account", "group", "items", "done"}
        or not all(_valid_key(body[k]) for k in ("account", "group"))
        or type(body["done"]) is not bool
        or not isinstance(body["items"], list)
        or len(body["items"]) > _MAX_PAGE
    ):
        raise ValueError("群历史页字段或数量无效。")
    scope = body["account"], body["group"]
    now = time()
    # Normalize and filter before taking the database write lease.
    items = [_item(data, now) for data in body["items"]]
    result = {
        "ok": True,
        "paused": False,
        "accepted": 0,
        "duplicate": 0,
        "filtered": 0,
        "forgotten": 0,
        "conflict": 0,
    }
    with memory._db(write=True) as db:
        if db.execute("SELECT 1 FROM official_intake WHERE account=?", scope[:1]).fetchone():
            raise ValueError("官方机器人账号不能通过历史通道收件。")
        if not group_policy.longhun_group_enabled(db, *scope):
            return {**result, "paused": True, "filtered": len(items)}
        imported_at = _now()
        for item in items:
            key = _store(db, scope, item, imported_at) if item else "filtered"
            result[key] += 1
        # Duplicate-only and empty pages can close a batch after a reconnect.
        if db.execute(
            "SELECT 1 FROM group_history_source WHERE account=? AND grp=? LIMIT 1", scope
        ).fetchone():
            db.execute(
                """INSERT INTO group_history_batch(account,grp,ready_at) VALUES(?,?,?)
                        ON CONFLICT(account,grp) DO UPDATE SET ready_at=excluded.ready_at""",
                (*scope, 0 if body["done"] else now + _HOLD_SECONDS),
            )
    return result


def stats(memory):
    with memory._db() as db:
        rows = dict(
            db.execute("""SELECT s.status,count(*) FROM group_history_source h
                                JOIN group_topic_source s ON s.id=h.source_id GROUP BY s.status""")
        )
        kinds = dict(
            db.execute("""SELECT t.kind,count(*) FROM group_topic t WHERE EXISTS(
                               SELECT 1 FROM group_topic_ref r JOIN group_history_source h ON h.source_id=r.source_id
                               WHERE r.topic_id=t.id) GROUP BY t.kind""")
        )
    return {
        "history_originals": sum(rows.values()),
        "history_waiting": rows.get("pending", 0) + rows.get("processing", 0),
        "history_processed": rows.get("done", 0) + rows.get("skipped", 0),
        "history_failed": rows.get("failed", 0),
        "history_topics": kinds.get("topic", 0),
        "history_relations": kinds.get("relation", 0),
    }


def coverage(memory):
    """Cumulative coverage of retained sources, independent of the last scan."""
    with memory._db() as db:
        row = db.execute(
            """SELECT min(h.original_at),max(h.original_at),coalesce(sum(h.from_live),0),
                  count(*) FILTER(WHERE h.from_live=0 AND s.attempts>0),
                  count(*) FILTER(WHERE h.from_live=0 AND q.status='done'),
                  count(*) FILTER(WHERE h.from_live=0 AND q.status IN ('pending','processing')),
                  count(*) FILTER(WHERE h.from_live=0 AND q.status='failed')
               FROM group_history_source h JOIN group_topic_source s ON s.id=h.source_id
               JOIN group_summary_queue q ON q.id=h.source_id"""
        ).fetchone()
        groups = db.execute("SELECT count(*) FROM group_history_batch").fetchone()[0]
        pending = db.execute("SELECT count(*) FROM group_history_review").fetchone()[0]
    return {
        "history_first_at": row[0],
        "history_last_at": row[1],
        "history_groups": groups,
        "history_live": row[2],
        "history_checked": row[3],
        "history_single": row[4],
        "history_review": row[5] + pending,
        "history_review_failed": row[6],
    }
