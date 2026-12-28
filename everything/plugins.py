"""Saved, read-only memory queries for the web workspace."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from unicodedata import category, normalize
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .memory import KINDS, Memory, _number, query_terms
from .retrieval import QUESTION_SOURCE, SPEAKERS, _sufficient
from .text_guard import sensitive

_CUSTOM_LIMIT = 32
_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufeff]")
_KINDS = {"plan": "计划", "hypothesis": "假设", "fact": "事实", "decision": "决定", "note": "笔记"}
_FEEDBACK = {"supports": "支持", "contradicts": "反例", "uncertain": "待定"}
_LOCAL = timezone(timedelta(hours=8))
_LEGACY_FIELDS = frozenset({"command", "web", "qq"})


class Rule(BaseModel):
    """The whole extension language: data fields, no code or external destinations."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, frozen=True)
    name: str = Field(min_length=1, max_length=24)
    description: str = Field(default="", max_length=120)
    kind: str = ""
    query: str = Field(default="", max_length=120)
    days: int = Field(default=0, ge=0, le=3650)
    limit: int = Field(default=5, ge=1, le=10)

    @field_validator("name", "description", "query")
    @classmethod
    def check_text(cls, value):
        if _TEXT.search(value) or sensitive(value) or "<" in value or ">" in value:
            raise ValueError("请移除异常字符、标记或凭据。")
        return value

    @field_validator("kind")
    @classmethod
    def check_kind(cls, value):
        if value and value not in KINDS:
            raise ValueError("无效的记录类型。")
        return value


_BUILTINS = {
    "plans": Rule(
        name="我的计划",
        description="按最近更新列出计划，可追加关键词。",
        kind="plan",
    ),
    "recent": Rule(name="近期回顾", description="回看近期更新的记忆和实际反馈。", days=7),
    "search": Rule(name="记忆检索", description="用关键词或一句话查找相关记忆。"),
    "pending": Rule(
        name="待核实",
        description="查找缺少明确反馈的假设、聊天摘要和反馈相互矛盾的记录。",
    ),
}


@dataclass(frozen=True)
class Plugin:
    id: str
    version: int
    rule: Rule

    @property
    def mode(self):
        return self.id if self.id in {"search", "pending"} else "recent"

    @property
    def editable(self):
        if self.id not in _BUILTINS:
            return set(Rule.model_fields)
        return {"days", "limit"}

    def public(self):
        return {
            "id": self.id,
            "builtin": self.id in _BUILTINS,
            "version": self.version,
            "mode": self.mode,
            **self.rule.model_dump(),
        }


def _load(db):
    items = {key: Plugin(key, 1, rule) for key, rule in _BUILTINS.items()}
    # Older snapshots contain retired channel metadata. Project it out on
    # read, preserving the original rows, versions and historical conversations.
    for key, version, spec in db.execute("SELECT id,version,spec FROM plugin_settings ORDER BY id"):
        if key == "help":
            continue
        values = json.loads(spec)
        if isinstance(values, dict):
            values = {k: v for k, v in values.items() if k not in _LEGACY_FIELDS}
        if key in items:
            # Persist only overrides. Descriptions and built-in behavior follow updates.
            if not isinstance(values, dict) or values.keys() - items[key].editable:
                raise ValueError("内置查询设置无效。")
            values = {**items[key].rule.model_dump(), **values}
        elif not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError("查询编号无效。")
        items[key] = Plugin(key, version, Rule.model_validate(values))
    return items


def _name_key(name):
    # Invisible clipboard marks must not create indistinguishable saved views.
    visible = "".join(
        c
        for c in normalize("NFKC", name).casefold()
        if category(c) != "Cf" and not "\ufe00" <= c <= "\ufe0f"
    )
    return " ".join(visible.split())


def _save(db, items, plugin):
    name = _name_key(plugin.rule.name)
    if not any(category(c)[0] in "LNSP" for c in name):
        raise ValueError("请输入可见的查询名称。")
    # Legacy rules could share a display name. Keep them editable while
    # preventing new collisions on creation or rename.
    renamed = plugin.id not in items or _name_key(items[plugin.id].rule.name) != name
    if renamed and any(_name_key(p.rule.name) == name for p in items.values()):
        raise ValueError("查询名称冲突，请换一个名称。")
    db.execute(
        """INSERT INTO plugin_settings(id,version,spec) VALUES(?,?,?)
           ON CONFLICT(id) DO UPDATE SET version=excluded.version,spec=excluded.spec""",
        (plugin.id, plugin.version, plugin.rule.model_dump_json(include=plugin.editable)),
    )
    return plugin.public()


def _checked(items, key, version):
    plugin = items[key]
    if plugin.version != _number(version, "查询版本"):
        raise ValueError("查询版本冲突，请刷新后重试。")
    return plugin


def _match_position(text, query, terms):
    normalized = normalize("NFKC", text).casefold()
    start = normalized.find(normalize("NFKC", query).casefold())
    if start >= 0:
        return start
    # Natural-language questions frequently match only part of an indexed
    # chunk. Center on the densest group of relevant terms within that chunk.
    matches = [at for term in terms if (at := normalized.find(term)) >= 0]
    return max(matches, key=lambda at: (sum(abs(p - at) < 48 for p in matches), -at), default=0)


def _snippet(record, query, terms):
    """Keep a useful match in view, never reuse an obsolete conversation quote."""
    label = _KINDS.get(record["kind"], "")
    text = (record.get("excerpt") if query else None) or record["text"]
    if record.get("conversation") and record["version"] == 1:
        label += " · 聊天原话"
        text = record["conversation"]["quote"]
    elif record.get("conversation"):
        label += " · 已更正"
    elif record["actor"] in SPEAKERS:
        label += " · " + SPEAKERS[record["actor"]]
    if record["target_id"] is not None:
        label = f"{_FEEDBACK[record['relation']]} #{record['target_id']}" + label
    text = " ".join(_TEXT.sub(" ", text).split())
    if len(text) > 136:
        position = _match_position(text, query, terms) if query else 0
        start = max(0, min(position - 56, len(text) - 136))
        end = start + 136
        text = ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")
    return label, text


def _counterpoint(db, record):
    """A query can match the claim but miss feedback phrased in different words."""
    if record["target_id"] is not None:
        return ""
    statement = """
        SELECT id,text FROM records
        WHERE target_id=? AND target_version=? AND relation=? AND source<>?
        ORDER BY updated_at DESC,id DESC LIMIT 1"""

    def latest(relation):
        return db.execute(
            statement, (record["id"], record["version"], relation, QUESTION_SOURCE)
        ).fetchone()

    negative = latest("contradicts")
    if not negative or sensitive(negative["text"]):
        return ""
    detail = " ".join(_TEXT.sub(" ", negative["text"]).split())
    if not detail or sensitive(detail):
        return ""
    if len(detail) > 48:
        detail = detail[:48].rstrip() + "…"
    positive = latest("supports")
    hint = ""
    if positive and not sensitive(positive["text"]):
        hint = f"有支持 #{positive['id']}，也有"
    return f"\n{hint}反例 #{negative['id']} · {detail}"


class Plugins:
    def __init__(self, memory: Memory):
        self.memory = memory

    def list(self):
        with self.memory._db() as db:
            items = _load(db)
        return [p.public() for p in items.values()]

    def create(self, payload):
        rule = Rule.model_validate(payload)
        with self.memory._db(write=True) as db:
            items = _load(db)
            if len(items) >= _CUSTOM_LIMIT + len(_BUILTINS):
                raise ValueError(f"最多可创建 {_CUSTOM_LIMIT} 个自建查询。")
            return _save(db, items, Plugin(uuid4().hex, 1, rule))

    def update(self, key, expected_version, changes):
        with self.memory._db(write=True) as db:
            items = _load(db)
            plugin = _checked(items, key, expected_version)
            if not changes or changes.keys() - plugin.editable:
                raise ValueError("请仅提交当前查询可修改的设置。")
            rule = Rule.model_validate({**plugin.rule.model_dump(), **changes})
            if rule == plugin.rule:
                return plugin.public()
            return _save(db, items, Plugin(key, plugin.version + 1, rule))

    def delete(self, key, expected_version):
        with self.memory._db(write=True) as db:
            items = _load(db)
            _checked(items, key, expected_version)
            if key in _BUILTINS:
                raise ValueError("内置查询无法删除。")
            db.execute("DELETE FROM plugin_settings WHERE id=?", (key,))
            return {"deleted": True}

    def preview(self, key, argument=""):
        """Read the saved view without creating a conversation or a summary job."""
        if not isinstance(argument, str) or len(argument) > 500:
            raise ValueError("查询内容最多 500 字。")
        argument = argument.strip()
        if sensitive(argument) or _TEXT.search(argument):
            raise ValueError("请先移除凭据或异常字符。")
        with self.memory._db() as db:
            plugin = _load(db)[key]
        rule = plugin.rule
        if plugin.mode == "search" and not argument:
            return {"answer": "请输入关键词或一句话，例如「读书计划」。", "refs": []}
        query = " ".join(s for s in (rule.query, argument) if s)
        since = None
        if rule.days:
            since = (
                (datetime.now(UTC) - timedelta(days=rule.days))
                .isoformat(timespec="microseconds")
                .replace("+00:00", "Z")
            )
        terms = set(query_terms(query))

        refs = []

        def present(db, row):
            if (query and not _sufficient(row, terms)) or sensitive(row["text"]):
                return None
            label, text = _snippet(row, query, terms)
            if not text or sensitive(text):
                return None
            if plugin.mode in {"pending", "search"}:
                text += _counterpoint(db, row)
            stamp = datetime.fromisoformat(row["updated_at"]).astimezone(_LOCAL).date()
            refs.append({k: row[k] for k in ("id", "version", "kind")} | {"text": text})
            return f"#{row['id']} · {stamp} · {label}\n{text}"

        filters = {
            "exclude_source": QUESTION_SOURCE,
            "kind": rule.kind or None,
            "since": since,
            "pending": plugin.mode == "pending",
            "limit": rule.limit,
            "project": present,
        }
        lines = self.memory.search(query, **filters) if query else self.memory.recent(**filters)
        title = rule.name + (f" · 近 {rule.days} 天" if rule.days else "")
        return {
            "answer": "\n\n".join([title, *lines]) if lines else "没有找到符合条件的记忆。",
            "refs": refs,
        }
