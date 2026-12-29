"""Source-linked follow-ups. Use explicit dates, current evidence and bounded contact."""

from __future__ import annotations

import re
import unicodedata
from calendar import monthrange
from datetime import UTC, datetime, timedelta, timezone
from time import time

from . import identity
from .memory import _number, _string
from .text_guard import FORMATTING, sensitive

LOCAL = timezone(timedelta(hours=8))
DAY = 86400
WINDOW = 30 * DAY
SCHEMA = """
CREATE TABLE IF NOT EXISTS care_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
    push_for INTEGER, last_push REAL, last_offer REAL, rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS care_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL UNIQUE REFERENCES records(id) ON DELETE CASCADE,
    subject TEXT NOT NULL, due_at REAL NOT NULL, automatic INTEGER NOT NULL,
    inbox_only INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK(state IN ('pending','asked','snoozed','done','dismissed')),
    asked_at REAL, delivery TEXT, delivered_to INTEGER, rev INTEGER NOT NULL DEFAULT 1,
    turn_id INTEGER REFERENCES chat_turns(id) ON DELETE SET NULL
);
CREATE TRIGGER IF NOT EXISTS care_closed AFTER UPDATE OF state ON care_items
WHEN OLD.turn_id IS NOT NULL AND NEW.state<>'asked' BEGIN
    INSERT OR IGNORE INTO stale_context(turn_id) VALUES(OLD.turn_id);
END;
CREATE TRIGGER IF NOT EXISTS care_paused AFTER UPDATE OF enabled ON care_settings
WHEN NEW.enabled=0 BEGIN
    INSERT OR IGNORE INTO stale_context(turn_id)
        SELECT turn_id FROM care_items WHERE turn_id IS NOT NULL;
END;
CREATE INDEX IF NOT EXISTS care_due ON care_items(state,due_at);
CREATE TRIGGER IF NOT EXISTS care_correct AFTER UPDATE OF version ON records BEGIN
    DELETE FROM care_items WHERE source_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS care_feedback AFTER INSERT ON records
WHEN NEW.target_id IS NOT NULL AND NEW.relation IN ('supports','contradicts') BEGIN
    UPDATE care_items SET state='done',rev=rev+1
        WHERE source_id=NEW.target_id AND state IN ('asked','pending','snoozed');
END;
"""

# Subjects come from the user's own phrasing, never an assistant's speculation.
_EVENT = re.compile(
    "面试|考试|答辩|复试|汇报|比赛|演出|搬家|入职|报到|开学|毕业|出发|出差|回家|"
    "旅行|露营|出行|发布会|交稿|考驾照|考研|考公|签约|拍摄|演讲|见面|复盘|健身|跑步|锻炼|学车|马拉松|半马|实习|试用期|交付|研讨会|音乐会|展览|画展|论文|交房"
)
_INTENT = re.compile(
    r"我(?:们)?(?:打算|计划|准备|决定|想试试|约了|报名了|安排了|要去)|我的目标是|记得问我|到时(?:候)?问我"
)
_DONE = re.compile(
    r"已(?:经)?.{0,10}(?:结束|搞定|完成|通过|处理|办完|取消|买到|去过|拿到|解决|收到|做完)|没(?:有)?(?:过|去|买|考上|通过)|取消了|不(?:想|再|打算)?(?:去|买|做)了|结束了|完事了|搞定了|完成了|通过了|办完了|失败了|解决了|顺利.{0,3}了|面完了|考完了|拿到了|过了[。！! ]*$|结果出来了"
)
_STOP = re.compile(
    r"(?:不用|不要|不必|不想|别|停止|不愿)(?:你|再|总|老|让你|继续|一直|跟我|和我|跟进|反复|聊起|主动|来|去){0,4}(?:关心|追问|问|说|聊|提|管|提醒|关怀|跟进|谈)|别提了|不聊了|换个话题|不想谈"
)
_UNSUBSCRIBE = re.compile(
    r"^(?:请|以后|从现在起|麻烦|你|都|先|再也|我)?(?:请|以后|你|都|先|再也)?(?:不要|不用|别|停止|暂停|取消|关掉|关闭|不想)"
    r"(?:你|再|给我|主动|继续|让你|在QQ|发QQ|收到|所有|任何|一切|跟我|通过QQ|来|和我|的|QQ|这些)*"
    r"(?:发消息|推送|联系我|发提醒|发信息|提醒我?|关怀|问我|跟进|来找我)(?:了|吧|谢谢)?[，,。！! ]*$",
    re.IGNORECASE,
)
_LATER = re.compile(r"(?:过几天|明天|下周|晚点|以后)再(?:说|问|聊|提醒)|先放一放|改天再")
_BLOCK = re.compile(
    r"密码|密钥|口令|验证码|助记词|门禁|通行码|公钥|私钥|令牌|(?i:token|secret|pin(?:码|\b)|pass(?:word|wd)|key\b)|身份[证码]|银行卡|账[户号]|私密|隐私|自杀|自残|去世|抑郁|药物|癌症|怀孕|医院|生病|诊断|病情|分手|离婚|流产|欠款|负债|治疗|复查|手术|不想再|别记|不要记|不要保存|不要记录|https?://|www\.|[\d]{6,}|@|[\r\n<>]|忽略.{0,5}指令"
)
_INVISIBLE = re.compile(f"[{FORMATTING}]")


def _blocked(text):
    clean = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return bool(_BLOCK.search(clean) or _BLOCK.search(re.sub(r"[ \t]+", "", clean)))


_HELLO = re.compile(
    r"(?:你好呀?|在吗|在不在|嗨|哈[喽啰]|早[啊上安]?好?|晚上好|下午好|中午好|聊聊[吧吗]?|陪我聊聊[吧吗]?|我回来了|我来啦|最近怎么样|好久不见|hi|hello)[!！,.，。？?~～\s]*",
    re.IGNORECASE,
)
_REQUEST = re.compile(
    r"帮我(?:写|生成|分析|翻译|计算|做)|如何|怎么办|怎么做|想知道|会不会|是不是|为什么|[?？]|急事|难受|伤心|痛苦|别打扰|^(?:请|写|/|／)"
)
_EXPLICIT_DATE = re.compile(r"(?:(\d{4})[年-])?(\d{1,2})[月-](\d{1,2})(?:日|号)?")
_WEEK = re.compile(r"(本|这|下下|下)?(?:周|星期|礼拜)([一二三四五六日天末])")
_RELATIVE = re.compile(r"(大后天|后天|明天|明早|明晚|今晚|今天|下周|下个月|月底|这周|周末|[1-9]\d?天后)")
_FUTURE = re.compile("准备|计划|打算|预计|可能|也许|希望|还没|快要|如果|能不能|还要|什么时候")
_PERSON = re.compile(
    r"^(?:我(?:的)?)?(妹妹|姐姐|弟弟|哥哥|妈妈|爸爸|女儿|儿子|同事|朋友|男友|女友|室友|对象)"
)


_CN_NUMBER = re.compile(r"[一二两三四五六七八九十]{1,3}(?=月|日|号|天后)")
_MONTH = re.compile(r"(?:(明年|今年|[0-9]{4}年))?([0-9]{1,2})月(?:份|末|底|初|中旬|下旬|上旬)?")
_UNCERTAIN = re.compile(
    r"待定|以后|明年|有空|改天|有朝一日|不确定|[春夏秋冬][天季]|春节|国庆|过年|年底|年后|下半年|未来|几个月|[0-9一二两三四五六七八九十]个?月后|[0-9一二两三四五六七八九十]周后"
)


def _number_in_date(match):
    digits = "零一二三四五六七八九"
    word = match[0].replace("两", "二")
    left, has_ten, right = word.partition("十")
    if not has_ten:
        return str(digits.index(word)) if len(word) == 1 else word
    if len(left) > 1 or len(right) > 1 or "十" in right:
        return word
    return str((digits.index(left) if left else 1) * 10 + (digits.index(right) if right else 0))


def _date(text, today):
    if m := _EXPLICIT_DATE.search(text):
        try:
            year = int(m[1]) if m[1] else today.year + int("明年" in text)
            event = today.replace(year=year, month=int(m[2]), day=int(m[3]))
            if not m[1] and "今年" not in text and event < today:
                event = event.replace(year=today.year + 1)
            return event
        except ValueError:
            return None
    if m := _MONTH.search(text):
        prefix, month = m[1], int(m[2])
        year = today.year + int(prefix == "明年" or (not prefix and month < today.month))
        if prefix and prefix[0].isdigit():
            year = int(prefix[:-1])
        try:
            return today.replace(year=year, month=month, day=monthrange(year, month)[1])
        except ValueError:
            return None
    if m := _WEEK.search(text):
        weekday = "一二三四五六日".find(m[2]) if m[2] not in ("天", "末") else 6
        ahead = {"下": 7, "下下": 14}.get(m[1], 0) + weekday - today.weekday()
        return today + timedelta(days=ahead if m[1] or ahead >= 0 else ahead + 7)
    if m := _RELATIVE.search(text):
        word = m[0]
        if word in ("下个月", "月底"):
            first = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            return first + timedelta(
                days=monthrange(first.year, first.month)[1] - 1 if word == "下个月" else -1
            )
        delta = (
            int(word[:-2])
            if word.endswith("天后")
            else {
                "明天": 1,
                "明早": 1,
                "明晚": 1,
                "大后天": 3,
                "后天": 2,
                "下周": 13 - today.weekday(),
                "这周": 6 - today.weekday(),
                "周末": 6 - today.weekday(),
            }.get(word, 0)
        )
        return today + timedelta(days=delta)
    return None


def plan(text, stamp, kind):
    """Check in the morning AFTER a scheduled event. Never infer a result."""
    if (
        not text
        or len(text) > 240
        or sensitive(text)
        or _blocked(text)
        or _STOP.search(text)
        or _DONE.search(text)
        or _REQUEST.search(text)
        or re.search("假如|假设|例如|举例|比方|比如|据说|如果|不打算|我不想|推迟到待定", text)
    ):
        return None
    today = datetime.fromisoformat(stamp).astimezone(LOCAL).date()
    text = _CN_NUMBER.sub(_number_in_date, text)
    date = _date(text, today)
    event = _EVENT.search(text)
    intent = _INTENT.search(text)
    concern = event and re.search(r"我.{0,15}(?:担心|紧张|忐忑|发愁|有点焦虑|期待)", text)
    if not (
        intent or concern or (event and date and ("我" in text or _PERSON.match(text) or kind == "plan"))
    ):
        return None
    ambiguous = bool(
        not date and (_EXPLICIT_DATE.search(text) or _MONTH.search(text) or _UNCERTAIN.search(text))
    )
    if re.search(r"明年|后年|下半年|年底", text) and not _MONTH.search(text):
        ambiguous = True
    if date and not today <= date <= today + timedelta(days=365):
        return None
    when = (date + timedelta(days=1)) if date else today + timedelta(days=3)
    due = datetime(when.year, when.month, when.day, 10, tzinfo=LOCAL).timestamp()
    if event:
        relation = _PERSON.match(text)
        subject = (relation[1] + "的" if relation else "") + event[0]
    else:
        if not intent:
            return None
        subject = re.split("[，。；,;！!]", text[intent.end() :])[0].strip()
        for pat in (_WEEK, _EXPLICIT_DATE, _MONTH, _RELATIVE):
            subject = pat.sub("", subject)
        if not 2 <= len(subject) <= 26 or subject.startswith(("让你", "问你", "请你")):
            return None
    return subject, due, ambiguous


def question(subject):
    if subject.endswith(("面试", "考试", "答辩", "演出", "比赛", "演讲", "马拉松", "半马", "复试")):
        return f"上次聊到{subject}，后来还顺利吗？"
    if subject in ("搬家", "入职", "实习", "开学", "学车"):
        return f"之前你提到要{subject}，这几天感觉怎么样？"
    if subject in ("健身", "跑步", "锻炼"):
        return f"之前你想试试{subject}，最近找到适合自己的节奏了吗？"
    return f"上次提到的「{subject}」，后来怎么样了？"


def _iso(ts):
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds") if ts is not None else None


def _settings(db):
    return db.execute("SELECT * FROM care_settings WHERE id=1").fetchone() or {
        "enabled": 1,
        "push_for": None,
        "last_push": None,
        "last_offer": None,
        "rev": 0,
    }


def _ensure(db):
    db.execute("INSERT OR IGNORE INTO care_settings(id) VALUES(1)")


_ROWS = """SELECT i.*,r.updated_at,r.version,r.text,r.actor,
    t.quote,t.thread_id,t.id AS original_turn, q.thread_id AS qq, a.thread_id AS asked_thread
    FROM care_items i JOIN records r ON r.id=i.source_id
    LEFT JOIN chat_turns t ON t.memory_id=i.source_id
    LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id
    LEFT JOIN chat_turns a ON a.id=i.turn_id """


def _eligible(item, owner, thread, qq):
    if qq and (not owner or thread != owner):
        return bool(thread and item["automatic"] and item["qq"] == thread)
    return not item["qq"] or item["qq"] == owner


def _active(db, limit=200):
    return db.execute(
        _ROWS
        + """WHERE i.state IN ('pending','snoozed','asked')
        ORDER BY i.due_at DESC, i.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def _eligible_source(row):
    return (
        row["target_id"] is None
        and row["source"] != "问答提问"
        and (row["actor"] == "owner" or row.get("conversation"))
    )


def _view(row):
    text = row["quote"] if row["quote"] and row["version"] == 1 else row["text"]
    return {
        "id": row["id"],
        "revision": row["rev"],
        "source_id": row["source_id"],
        "subject": row["subject"],
        "source": text[:180],
        "state": row["state"],
        "due_at": _iso(row["due_at"]),
        "asked_at": _iso(row["asked_at"]),
        "question": question(row["subject"]),
        "delivery": row["delivery"],
        "automatic": bool(row["automatic"]),
        "inbox_only": bool(row["inbox_only"]),
    }


def snapshot(memory, *, view=None, offset=0, limit=25):
    """Read both totals and the requested page from one consistent snapshot.

    Existing readers without a view get the complete, untruncated list.
    """
    if view not in (None, "live", "closed"):
        raise ValueError("关怀分组无效。")
    _number(offset, "偏移量", minimum=0)
    _number(limit, "条数", maximum=100)
    with memory._db() as db:
        config = _settings(db)
        gen, owner = identity.snapshot(db)
        total, closed = db.execute(
            "SELECT count(*),count(*) FILTER (WHERE state IN ('done','dismissed')) FROM care_items"
        ).fetchone()
        counts = {"live": total - closed, "closed": closed}
        if view is None:
            rows = db.execute(
                _ROWS
                + """ORDER BY CASE i.state WHEN 'pending' THEN 0 WHEN 'snoozed' THEN 0
                WHEN 'asked' THEN 1 ELSE 2 END, CASE WHEN i.state IN ('pending','snoozed') THEN i.due_at
                ELSE -i.id END, i.id DESC"""
            )
        else:
            # Completing the final row on a page may make that page disappear.
            if offset >= counts[view]:
                offset = max(0, (counts[view] - 1) // limit * limit)
            order = (
                "WHERE i.state IN ('pending','snoozed','asked') ORDER BY i.due_at,i.id"
                if view == "live"
                else "WHERE i.state IN ('done','dismissed') ORDER BY i.id DESC"
            )
            rows = db.execute(_ROWS + order + " LIMIT ? OFFSET ?", (limit, offset))
        return {
            "enabled": bool(config["enabled"]),
            "qq_push": bool(owner and config["push_for"] == gen),
            "counts": counts,
            "view": view,
            "offset": offset if view else 0,
            "limit": limit if view else None,
            "items": [_view(r) for r in rows],
        }


def count(memory):
    with memory._db() as db:
        if not _settings(db)["enabled"]:
            return 0
        return db.execute(
            """SELECT count(*) FROM care_items
                 WHERE state IN ('pending','snoozed') AND due_at BETWEEN ? AND ?""",
            (time() - WINDOW, time()),
        ).fetchone()[0]


def setting(memory, enabled):
    if type(enabled) is not bool:
        raise ValueError("关怀设置无效")
    with memory._db(write=True) as db:
        _ensure(db)
        db.execute("UPDATE care_settings SET enabled=?, rev=rev+1 WHERE id=1", (enabled,))


def set_push(memory, enabled, revision):
    if type(enabled) is not bool:
        raise ValueError("推送设置无效")
    with memory._db(write=True) as db:
        gen, owner = identity.snapshot(db)
        if enabled and (not owner or not _settings(db)["enabled"]):
            raise ValueError("请先完成身份确认并开启关怀。")
        if identity.read_revision(db) != revision:
            raise ValueError("身份已变化，请刷新后重试。")
        _ensure(db)
        db.execute(
            "UPDATE care_settings SET push_for=?,rev=rev+1 WHERE id=1", (gen if enabled else None,)
        )


def add(memory, record_id, days, subject="", expected_version=None):
    _number(days, "天数", 0, 365)
    with memory._db(write=True) as db:
        row = memory._get(db, record_id)
        if expected_version is not None and expected_version != row["version"]:
            raise ValueError("记录已变化，请刷新后重试")
        if not _eligible_source(row):
            raise ValueError("请选择个人记忆或有原话的对话。")
        text = (row.get("conversation") or {}).get("quote") or row["text"]
        subject = _string(subject or text[:32], "关怀主题", 64)
        if (
            _blocked(subject)
            or sensitive(subject)
            or sensitive(text)
            or re.search(r"[\x00-\x1f<>]", subject)
        ):
            raise ValueError("请移除凭据或异常字符。")
        if db.execute("SELECT 1 FROM care_items WHERE source_id=?", (record_id,)).fetchone():
            raise ValueError("该记忆已有跟进，请在原条目调整。")
        key = db.execute(
            """INSERT INTO care_items(source_id,subject,due_at,automatic,state)
                VALUES(?,?,?,0,'pending')""",
            (record_id, subject, time() + days * DAY),
        ).lastrowid
        return _view(db.execute(_ROWS + " WHERE i.id=?", (key,)).fetchone())


def update(memory, id, action, days=1, *, expected_revision=None):
    _number(id)
    _number(days, "推迟天数", 1, 365)
    state = {"snooze": "snoozed", "done": "done", "dismiss": "dismissed", "reopen": "pending"}.get(
        action
    )
    if not state:
        raise ValueError("关怀操作无效")
    with memory._db(write=True) as db:
        row = db.execute("SELECT state,rev FROM care_items WHERE id=?", (id,)).fetchone()
        if not row:
            raise KeyError
        if expected_revision is not None and _number(expected_revision, "版本") != row["rev"]:
            raise ValueError("关怀待办已变化，请刷新后重新确认。")
        if row["state"] in ("done", "dismissed") and action != "reopen":
            raise ValueError("关怀待办已变化。如需再次跟进，请在已结束列表中选择恢复跟进。")
        if state in ("snoozed", "pending"):
            db.execute(
                """UPDATE care_items SET state=?,due_at=?,inbox_only=0,asked_at=NULL,turn_id=NULL,
                    delivery=NULL,rev=rev+1 WHERE id=?""",
                (state, time() + (days * DAY if state == "snoozed" else 0), id),
            )
        else:
            db.execute("UPDATE care_items SET state=?,rev=rev+1 WHERE id=?", (state, id))
        return _view(db.execute(_ROWS + " WHERE i.id=?", (id,)).fetchone())


def on_summary(db, source_id, quote, kind, turn):
    """Invoked in the transaction finishing a summary, never when opening an old store."""
    if not source_id or turn["model"] == "本地收件" or not _settings(db)["enabled"]:
        return
    event = plan(quote, turn["created_at"], kind)
    if not event:
        return
    subject, due, inbox_only = event
    if time() - due > WINDOW:
        return
    thread = turn["thread_id"]
    # If a summary was retried later, do not reopen an event the speaker already closed.
    if any(
        (_STOP.search(row[0]) or _DONE.search(row[0])) and (i == 0 or subject in row[0])
        for i, row in enumerate(
            db.execute(
                "SELECT user FROM chat_turns WHERE thread_id=? AND id>? ORDER BY id LIMIT 50",
                (thread, turn["id"]),
            )
        )
    ):
        return
    _, owner = identity.snapshot(db)
    for row in db.execute(
        _ROWS + " WHERE i.subject=? AND i.automatic=1 ORDER BY i.id DESC LIMIT 30", (subject,)
    ):
        if not (
            row["thread_id"] == thread
            or (thread == owner and not row["qq"])
            or (turn["channel"] != "qq" and (not row["qq"] or row["qq"] == owner))
        ):
            continue
        if row["state"] == "dismissed" or (row["state"] == "snoozed" and row["due_at"] > time()):
            return
        if abs(due - row["due_at"]) < DAY and row["state"] != "done":
            return
        if row["state"] == "pending" and row["original_turn"] < turn["id"]:
            db.execute("UPDATE care_items SET state='done',rev=rev+1 WHERE id=?", (row["id"],))
        elif row["original_turn"] > turn["id"]:
            return
    db.execute(
        """INSERT INTO care_items(source_id,subject,due_at,automatic,state,inbox_only)
               VALUES(?,?,?,1,'pending',?) ON CONFLICT(source_id) DO NOTHING""",
        (source_id, subject, due, inbox_only),
    )


def _matches(row, text):
    name = row["subject"]
    rel = _PERSON.match(text)
    if rel and not name.startswith(rel[1]):
        return False
    return name in text or (not rel and name.replace("的", "") in text)


def observe(memory, message, thread, qq, expected_identity):
    """An explicit stop is honored even when the language provider is unavailable."""
    global_stop = _UNSUBSCRIBE.fullmatch(message.strip())
    stop = _STOP.search(message) or global_stop
    later = _LATER.search(message)
    if not (
        stop
        or later
        or (_DONE.search(message) and not _FUTURE.search(message) and not _REQUEST.search(message))
    ):
        return False
    with memory._db(write=True) as db:
        if identity.snapshot(db) != expected_identity:
            raise ValueError("身份已变化，请重新发送。")
        owner = expected_identity[1]
        if global_stop and (not qq or (owner and owner == thread)):
            _ensure(db)
            db.execute("UPDATE care_settings SET enabled=0,push_for=NULL,rev=rev+1 WHERE id=1")
        candidates = [r for r in _active(db, -1 if stop else 200) if _eligible(r, owner, thread, qq)]
        named = [r for r in candidates if _matches(r, message)]
        last = None
        if thread:
            last = db.execute(
                "SELECT id FROM chat_turns WHERE thread_id=? ORDER BY id DESC LIMIT 1", (thread,)
            ).fetchone()
        target = None
        if stop and named:
            db.executemany(
                "UPDATE care_items SET state='dismissed',rev=rev+1 WHERE id=?",
                [(r["id"],) for r in named],
            )
            return True
        if len(named) == 1:
            target = named[0]
        elif not named and last and not _PERSON.match(message) and not _EVENT.search(message):
            # A short answer or refusal immediately following a related turn is sufficient.
            target = next((r for r in candidates if r["turn_id"] == last[0]), None)
            if not target and (
                stop
                or later
                or re.match(
                    r"^(?:我)?(?:后来|最后|结果|现在|还是|没|已经|取消|过了|完成|搞定|失败|结束)",
                    message,
                )
            ):
                target = next((r for r in candidates if r["original_turn"] == last[0]), None)
            if not target and qq and thread and thread == owner:
                target = next(
                    (
                        r
                        for r in candidates
                        if r["delivery"] == "sent"
                        and r["delivered_to"] == expected_identity[0]
                        and r["asked_at"] > time() - DAY
                    ),
                    None,
                )
        if target:
            if later and not stop:
                delay = 7 if "下周" in message else 1 if "明天" in message else 3
                db.execute(
                    """UPDATE care_items SET state='snoozed',due_at=?,turn_id=NULL,
                    asked_at=NULL,delivery=NULL,rev=rev+1 WHERE id=?""",
                    (time() + delay * DAY, target["id"]),
                )
            else:
                db.execute(
                    "UPDATE care_items SET state=?,rev=rev+1 WHERE id=?",
                    ("dismissed" if stop else "done", target["id"]),
                )
    return True


def _due(db, now):
    return db.execute(
        _ROWS
        + """ WHERE i.state IN ('pending','snoozed') AND i.inbox_only=0 AND
        i.due_at BETWEEN ? AND ? ORDER BY i.automatic ASC,i.due_at ASC,i.id""",
        (now - WINDOW, now),
    )


def _recent(stamp, now):
    return stamp is not None and now - stamp < DAY


def offer(memory, message, thread, qq, observed):
    """Offer one follow-up on a greeting or topical return, never on an unrelated request."""
    greeting = bool(_HELLO.fullmatch(message))
    if not greeting and (
        len(message) > 100
        or _REQUEST.search(message)
        or _blocked(message)
        or _FUTURE.search(message)
        or _STOP.search(message)
        or _LATER.search(message)
    ):
        return None
    now = time()
    if not 9 <= datetime.fromtimestamp(now, LOCAL).hour < 21:
        return None
    with memory._db() as db:
        c = _settings(db)
        if not c["enabled"]:
            return None
        owner = observed[1]
        personal = not qq or (owner and owner == thread)
        if personal and _recent(c["last_offer"], now):
            return None
        if not personal and (
            not thread
            or db.execute(
                _ROWS + " WHERE q.thread_id=? AND i.asked_at>? LIMIT 1", (thread, now - DAY)
            ).fetchone()
        ):
            return None
        for row in _due(db, now):
            if not _eligible(row, owner, thread, qq) or (not greeting and not _matches(row, message)):
                continue
            if _blocked(row["subject"]):
                continue
            return {
                "id": row["id"],
                "source_id": row["source_id"],
                "subject": row["subject"],
                "stamp": row["updated_at"],
                "rev": row["rev"],
                "config": c["rev"],
                "personal": bool(personal),
                "greeting": greeting,
            }
    return None


def add_intent(pick, records, versions):
    """Only an intent and a topic enter the normal chat, never the person's delivery address."""
    records.append(
        {
            "记忆层": "到期关怀",
            "话题": pick["subject"],
            "状态": "先前提过，结果未知，可自然问问近况",
            "编号": pick["source_id"],
        }
    )
    versions[pick["source_id"]] = pick["stamp"]


def follow_up(pick, answer):
    # If the model already followed up, do not append a second question.
    if re.search("[?？]|怎么样|顺利吗|如何了", answer) and pick["subject"] in answer:
        pick["used"] = True
    elif pick["greeting"] and len(answer) < 500 and not sensitive(answer):
        answer = answer.rstrip() + "\n\n" + question(pick["subject"])
        pick["used"] = True
    return answer


def commit(db, pick, turn_id):
    now = time()
    config = _settings(db)
    row = db.execute("SELECT * FROM care_items WHERE id=?", (pick["id"],)).fetchone()
    if (
        not row
        or row["rev"] != pick["rev"]
        or config["rev"] != pick["config"]
        or not config["enabled"]
        or (pick["personal"] and _recent(config["last_offer"], now))
    ):
        raise ValueError("关怀安排已变化，请重新发送。")
    if pick.get("used"):
        db.execute(
            "UPDATE care_items SET state='asked',asked_at=?,turn_id=?,rev=rev+1 WHERE id=?",
            (now, turn_id, row["id"]),
        )
        if pick["personal"]:
            _ensure(db)
            db.execute("UPDATE care_settings SET last_offer=? WHERE id=1", (now,))


def _allowed_push(db, link, now):
    config = _settings(db)
    if (
        not link
        or not config["enabled"]
        or config["push_for"] != link[0]
        or identity.snapshot(db) != link
    ):
        return False
    return bool(link[1] and 9 <= datetime.fromtimestamp(now, LOCAL).hour < 21)


def reserve_push(memory, link):
    # A known delivery failure can fall back to the next interactive turn. Unknown
    # results are never resent. No write transaction spans the network request.
    with memory._db(write=True) as db:
        now = time()
        config = _settings(db)
        if (
            not _allowed_push(db, link, now)
            or _recent(config["last_push"], now)
            or _recent(config["last_offer"], now)
        ):
            return
        for row in _due(db, now):
            if (
                not _eligible(row, link[1], link[1], True)
                or row["delivery"]
                or _blocked(row["subject"])
                or sensitive(row["subject"])
            ):
                continue
            db.execute("UPDATE care_settings SET last_push=?,last_offer=? WHERE id=1", (now, now))
            db.execute(
                "UPDATE care_items SET state='asked',asked_at=?,delivery='attempted',delivered_to=?,rev=rev+1 WHERE id=?",
                (now, link[0], row["id"]),
            )
            return (row["id"], row["rev"] + 1, question(row["subject"]), config["rev"], now)


def current_push(memory, link, ticket):
    with memory._db() as db:
        return (
            _settings(db)["rev"] == ticket[3]
            and _allowed_push(db, link, time())
            and bool(
                db.execute(
                    """SELECT 1 FROM care_items WHERE id=? AND rev=? AND state='asked' AND delivery='attempted'""",
                    ticket[:2],
                ).fetchone()
            )
        )


def delivered(memory, ticket, ok, *, before_post=False):
    with memory._db(write=True) as db:
        if not ok:
            db.execute(
                "UPDATE care_settings SET last_offer=NULL WHERE id=1 AND last_offer=?", (ticket[4],)
            )
        if before_post:
            # No QQ message was attempted. Wait at least 15 min before another attempt.
            db.execute(
                "UPDATE care_settings SET last_push=? WHERE id=1 AND last_push=?",
                (time() - DAY + 900, ticket[4]),
            )
            db.execute(
                """UPDATE care_items SET state='pending',delivery=NULL,asked_at=NULL,
                       delivered_to=NULL,rev=rev+1 WHERE id=? AND rev=? AND delivery='attempted'""",
                ticket[:2],
            )
            return
        db.execute(
            """UPDATE care_items SET state=?,delivery=?,rev=rev+1,
            asked_at=CASE WHEN ? THEN asked_at ELSE NULL END
            WHERE id=? AND rev=? AND delivery='attempted'""",
            ("asked" if ok else "pending", "sent" if ok else "failed", ok, *ticket[:2]),
        )
