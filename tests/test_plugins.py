"""Web-only saved queries, migration and plain chat behavior with synthetic data."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

import pytest
from starlette.testclient import TestClient

from everything import ha_guard
from everything.chat import Chat
from everything.conversations import Conversations
from everything.generator import Model
from everything.memory import LEGACY_EXPIRED, PLUGIN_EXPIRED, PLUGIN_MODEL, Memory
from everything.plugins import Plugins
from everything.qq_config import Bot
from everything.qq_live import QQService, iso
from everything.retrieval import QUESTION_SOURCE
from everything.webapp import create_app
from tools.snapshot_db import snapshot

BASE = "http://127.0.0.1:18428"
PATH = "/api/plugins"
RULE = {"name": "摄影决策", "kind": "decision", "query": "摄影"}
FIELDS = {"name", "description", "kind", "query", "days", "limit"}
BOT = uuid5(NAMESPACE_URL, "plugin-test-peer")


class Main:
    name = "fake-go"
    local = False

    def __init__(self):
        self.calls = []

    def status(self):
        return {"ready": True, "model": self.name, "local": False}

    def complete(self, messages, *, session_id):
        self.calls.append(messages)
        return "聊聊日常。"


def qq(message, n):
    return BOT.hex, message, str(uuid5(BOT, str(n)))


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    return Memory(tmp_path / "synthetic.sqlite3")


@pytest.fixture
def web(memory):
    cloud = Main()
    with TestClient(create_app(memory, cloud, summary_model=Model("", "")), base_url=BASE) as client:
        yield client
    assert not cloud.calls


def test_web_lifecycle_and_read_only_preview(web, memory):
    photo = memory.capture("我决定继续摄影项目。", kind="decision")
    memory.capture("准备在海边摄影。", kind="plan")
    catalog = web.get(PATH)
    assert catalog.headers["cache-control"] == "no-store"
    builtins = catalog.json()["items"]
    assert {p["id"] for p in builtins} == {"search", "plans", "recent", "pending"}
    assert all(p["builtin"] and p["version"] == 1 for p in builtins)
    assert all(set(p) == FIELDS | {"id", "version", "builtin", "mode"} for p in builtins)
    created = web.post(PATH, json=RULE).json()
    assert not created["builtin"] and created["version"] == 1
    assert set(created) == FIELDS | {"id", "version", "builtin", "mode"}
    item = PATH + "/" + created["id"]
    assert web.post(PATH, json=RULE).status_code == 409
    assert web.post(PATH, json=RULE | {"name": "我的计划"}).status_code == 409
    edited = web.patch(item, json={"expected_version": 1, "days": 60, "limit": 1}).json()
    assert edited["days"] == 60 and edited["version"] == 2
    assert web.patch(item, json={"expected_version": 2, "days": 60}).json() == edited
    assert web.patch(item, json={"expected_version": 1, "limit": 3}).status_code == 409
    assert web.post(item + "/delete", json={"expected_version": 1}).status_code == 409
    assert edited in Plugins(Memory(memory.path)).list()
    preview = web.post(item + "/preview", json={}).json()
    assert preview["refs"] == [{k: photo[k] for k in ("id", "kind", "version", "text")}]
    assert photo["text"] in preview["answer"] and "海边" not in preview["answer"]
    assert f"#{photo['id']}" in preview["answer"]
    assert not web.get("/api/chats").json()["items"] and memory.count() == 2
    assert web.post(item + "/delete", json={"expected_version": 2}).json() == {"deleted": True}
    assert web.post(item + "/preview", json={}).status_code == 404
    assert web.get(PATH).json()["items"] == builtins
    exported = {k: created[k] for k in FIELDS}
    reimported = web.post(PATH, json=exported).json()
    assert reimported["id"] != created["id"]
    assert all(reimported[k] == v for k, v in exported.items())


@pytest.mark.parametrize(
    "change",
    [
        {"command": "Photo"},
        {"web": True},
        {"qq": False},
        {"name": ""},
        {"name": "名字" * 13},
        {"description": "a" * 121},
        {"description": "password=testing123"},
        {"name": "api_key=example1234"},
        {"query": "x" * 121},
        {"query": "<script>1</script>"},
        {"query": "从\u202e后向前"},
        {"kind": "outcome"},
        {"kind": "x' OR 1=1 --"},
        {"days": -1},
        {"days": 3651},
        {"limit": True},
        {"limit": 11},
        {"limit": 0},
        {"web": 1},
        {"qq": "true"},
        {"qq": None},
        {"mode": "help"},
        {"builtin": True},
        {"id": "help"},
        {"url": "https://example.invalid"},
        {"script": "return 1"},
        {"sql": "SELECT 1"},
    ],
)
def test_untrusted_import_is_data_only(web, change):
    response = web.post(PATH, json=RULE | change)
    assert response.status_code == 422 and "example1234" not in response.text
    assert len(web.get(PATH).json()["items"]) == 4


def test_protected_admin_surface_and_builtin_invariants(web):
    for headers in (
        {"origin": "https://example.invalid"},
        {"sec-fetch-site": "cross-site"},
        {"host": "example.invalid"},
    ):
        assert web.post(PATH, json=RULE, headers=headers).status_code == 403
        assert web.get(PATH, headers=headers).status_code == 403
    assert web.post(PATH, content="{}").status_code == 415
    assert web.post(PATH, json=[]).status_code == 422
    plans = PATH + "/plans"
    assert web.post(plans + "/delete", json={"expected_version": 1}).status_code == 400
    for data in (
        {},
        [],
        {"qq": True},
        {"expected_version": 1},
        {"expected_version": True, "qq": True},
        {"expected_version": 1, "web": True},
        {"expected_version": 1, "qq": False},
        {"expected_version": 1, "kind": "fact"},
        {"expected_version": 1, "command": "诊断"},
        {"expected_version": 1, "query": "固定"},
        {"expected_version": 1, "mode": "help"},
    ):
        assert web.patch(plans, json=data).is_error
    assert web.patch(PATH + "/help", json={"expected_version": 1, "limit": 2}).status_code == 404
    assert web.post(PATH + "/help/preview", json={}).status_code == 404
    for data in ({"recipient": "x"}, {"argument": "x" * 501}, {"argument": "密码是测试口令"}):
        assert web.post(plans + "/preview", json=data).is_error
    assert web.patch(PATH + "/unknown", json={"expected_version": 1, "qq": False}).status_code == 404
    assert web.patch(plans, json={"expected_version": 1, "days": 30, "limit": 2}).json()["version"] == 2


def test_guard_and_replication_headers_only_for_mutations(web, monkeypatch):
    calls = []
    monkeypatch.setattr(ha_guard, "primary", lambda: True)
    monkeypatch.setattr(ha_guard, "confirmed", lambda: calls.append(True) or False)
    monkeypatch.setattr(ha_guard, "permitted", lambda margin: False)
    assert web.post(PATH, json=RULE).status_code == 503
    assert "X-Everything-Replica" not in web.post(PATH + "/plans/preview", json={}).headers
    assert not calls and len(web.get(PATH).json()["items"]) == 4
    monkeypatch.setattr(ha_guard, "permitted", lambda margin: True)
    response = web.post(PATH, json=RULE)
    assert response.headers["X-Everything-Replica"] == "pending" and calls == [True]
    item = PATH + "/" + response.json()["id"]
    monkeypatch.setattr(ha_guard, "confirmed", lambda: calls.append(True) or True)
    modified = web.patch(item, json={"expected_version": 1, "limit": 2})
    assert modified.headers["X-Everything-Replica"] == "confirmed"
    assert (
        web.post(item + "/delete", json={"expected_version": 2}).headers["X-Everything-Replica"]
        == "confirmed"
    )
    assert len(calls) == 3


def test_legacy_settings_are_read_without_mutating_history_or_exposing_old_fields(web, memory):
    key = "1" * 32
    rows = [
        ("help", 2, json.dumps({"web": False, "qq": True})),
        ("plans", 7, json.dumps({"days": 90, "limit": 3, "web": False, "qq": True})),
        (key, 4, json.dumps({**RULE, "command": "photo", "web": False, "qq": True})),
    ]
    with memory._db(write=True) as db:
        db.executemany("INSERT INTO plugin_settings(id,version,spec) VALUES (?,?,?)", rows)
    record = memory.capture("摄影项目定在草海", kind="decision")
    history = Conversations(memory)
    old = history.append(None, "/photo", "旧结果", PLUGIN_MODEL, "legacy", remember=False)
    rules = {p["id"]: p for p in web.get(PATH).json()["items"]}
    assert "help" not in rules and rules["plans"]["days"] == 90 and rules["plans"]["version"] == 7
    assert rules[key]["version"] == 4 and rules[key]["name"] == RULE["name"]
    assert not any({"web", "qq", "command"}.intersection(p) for p in rules.values())
    assert web.post(PATH + "/help/preview", json={}).status_code == 404
    assert web.post(PATH + "/help/delete", json={"expected_version": 2}).status_code == 404
    item = PATH + "/" + key
    assert web.post(item + "/preview", json={}).json()["refs"][0]["id"] == record["id"]
    for rejected in ({"command": "photo"}, {"web": True}, {"qq": False}):
        assert web.patch(item, json={"expected_version": 4, **rejected}).is_error
    with memory._db() as db:
        assert sorted(map(tuple, db.execute("SELECT id,version,spec FROM plugin_settings"))) == sorted(
            rows
        )
    assert history.by_request("legacy") == old
    updated = web.patch(item, json={"expected_version": 4, "name": "新名称"}).json()
    assert updated["version"] == 5 and updated["name"] == "新名称"
    assert history.by_request("legacy") == old
    with memory._db() as db:
        spec = db.execute("SELECT spec FROM plugin_settings WHERE id=?", (key,)).fetchone()[0]
        assert set(json.loads(spec)) == FIELDS


def test_rule_names_are_unique_for_create_and_rename(web):
    first = web.post(PATH, json={"name": "Photo Notes"}).json()
    for name in ("photo notes", "PHOTO  NOTES", "　Ｐｈｏｔｏ Ｎｏｔｅｓ　", "Photo\u2060 Notes"):
        assert web.post(PATH, json={"name": name}).status_code == 409
    for hidden in ("\u2060", "\u200d", "\ufe0f"):
        assert web.post(PATH, json={"name": hidden}).is_error
    other = web.post(PATH, json={"name": "练习"}).json()
    item = PATH + "/" + other["id"]
    assert web.patch(item, json={"expected_version": 1, "name": first["name"]}).status_code == 409
    assert web.patch(item, json={"expected_version": 1, "name": "近期回顾"}).status_code == 409
    assert web.patch(item, json={"expected_version": 1, "name": "阅读"}).json()["version"] == 2


def test_legacy_duplicate_display_names_can_still_be_edited_and_disambiguated(memory):
    old = [("1" * 32, "photo-a"), ("2" * 32, "photo-b")]
    with memory._db(write=True) as db:
        for key, command in old:
            db.execute(
                "INSERT INTO plugin_settings(id,version,spec) VALUES(?,1,?)",
                (key, json.dumps({**RULE, "command": command, "web": False, "qq": True})),
            )
    views = Plugins(memory)
    assert sum(p["name"] == RULE["name"] for p in views.list()) == 2
    assert views.update(old[0][0], 1, {"days": 42})["version"] == 2
    assert views.update(old[1][0], 1, {"name": "新的相册决定"})["version"] == 2
    with pytest.raises(ValueError, match="冲突"):
        views.update(old[1][0], 2, {"name": RULE["name"]})


def test_concurrent_creates_cannot_install_ambiguous_names(memory):
    def install(name):
        try:
            return Plugins(Memory(memory.path)).create({"name": name})
        except ValueError as exc:
            assert "冲突" in str(exc)
            return None

    names = ["Photo", "PHOTO", "Ｐｈｏｔｏ", "Pho\u2060to"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(install, names))
    assert sum(r is not None for r in results) == 1
    assert len([p for p in Plugins(memory).list() if not p["builtin"]]) == 1


@pytest.mark.parametrize("message", ["/计划", "／计划", "/帮助", "/usr/local/bin", "普通文字"])
def test_all_web_chat_text_obeys_cloud_consent_context_and_memory(memory, message, monkeypatch):
    cloud = Main()
    original = Plugins.preview
    monkeypatch.setattr(Plugins, "preview", lambda *a, **kw: pytest.fail("Unexpected plugin preview"))
    with TestClient(create_app(memory, cloud, summary_model=Model("", "")), base_url=BASE) as client:
        data = {"request_id": "web-1", "message": message}
        assert client.post("/api/chat", json=data).status_code == 400
        assert client.post("/api/chat", json=data | {"use_go": False}).status_code == 400
        assert not cloud.calls and not client.get("/api/chats").json()["items"]
        payload = data | {"use_go": True, "remember": True}
        first = client.post("/api/chat", json=payload).json()
        assert first["model"] == cloud.name and first["summary_status"] == "pending"
        assert first["assistant"] == "聊聊日常。" and cloud.calls[0][-1]["content"] == message
        assert client.post("/api/chat", json=payload).json() == first
        assert client.post("/api/chat", json=payload | {"remember": False}).status_code == 400
        assert len(cloud.calls) == 1
        follow = client.post(
            "/api/chat",
            json={
                "use_go": True,
                "remember": False,
                "message": "继续聊",
                "request_id": "web-2",
                "thread_id": first["thread_id"],
            },
        ).json()
        assert follow["model"] == cloud.name and follow["summary_status"] == "disabled"
        assert [m["content"] for m in cloud.calls[-1]][1:3] == [message, first["assistant"]]
        assert (
            client.post("/api/ingest", json=data | {"request_id": "ingest"}).json()["summary_status"]
            == "pending"
        )
    with TestClient(create_app(memory, Model("", "")), base_url=BASE) as offline:
        assert offline.post("/api/chat", json=data | {"request_id": "no-model"}).status_code == 503
        monkeypatch.setattr(Plugins, "preview", original)
        assert offline.post(PATH + "/plans/preview", json={}).status_code == 200


def test_qq_slash_text_is_normal_chat_with_deduplication_and_thread_boundary(memory, monkeypatch):
    main = Main()
    chat = Chat(memory, main)
    monkeypatch.setattr(Plugins, "preview", lambda *a, **kw: pytest.fail("Plugins are web-only"))
    assert not hasattr(Plugins, "run") and not hasattr(chat, "plugins")
    first = chat.send_qq(*qq("/计划", 1))
    assert first["model"] == main.name and not first["replayed"] and first["summary_status"] == "pending"
    assert chat.send_qq(*qq("/计划", 1))["replayed"]
    follow = chat.send_qq(*qq("／帮助", 2))
    assert follow["thread_id"] == first["thread_id"] and follow["channel"] == "qq"
    assert [m["content"] for m in main.calls[-1]][1:] == ["/计划", first["assistant"], "／帮助"]
    assert len(main.calls) == 2
    with pytest.raises(ValueError):
        chat.send_qq(*qq("/其他", 1))
    with pytest.raises(ValueError):
        chat.send("/计划", "web-cross", thread_id=first["thread_id"])
    with pytest.raises(ValueError):
        chat.send("/计划", first["request_id"])
    assert chat.store.claim()["user"] == "/计划"


def test_only_legacy_plugin_turns_are_excluded_from_context(memory):
    main = Main()
    chat = Chat(memory, main)
    first = chat.send("/普通记录", "ordinary", remember=False)
    tid = first["thread_id"]
    for i in range(7):
        chat.store.append(tid, "/旧插件", f"历史快照 {i}", PLUGIN_MODEL, f"legacy-{i}", remember=False)
    chat.send("今天怎么样", "next", tid, remember=False)
    assert len(main.calls) == 2
    messages = [m["content"] for m in main.calls[-1]]
    assert messages[1:] == ["/普通记录", first["assistant"], "今天怎么样"]
    assert "旧插件" not in str(messages) and "历史快照" not in str(messages)
    assert len(chat.store.get(tid)["turns"]) == 9 and not chat.work_once()


def test_stored_legacy_expiry_is_displayed_without_a_command_or_stale_references(memory):
    record = memory.capture("历史引用")
    chats = Conversations(memory)
    result = chats.append(
        None,
        "/旧查询",
        LEGACY_EXPIRED,
        PLUGIN_MODEL,
        "retired",
        remember=False,
        expected_records={record["id"]: record["updated_at"]},
    )
    assert result["assistant"] == PLUGIN_EXPIRED and not result["refs"]
    assert "命令" not in result["assistant"]
    with memory._db() as db:
        stored = db.execute("SELECT assistant FROM chat_turns WHERE id=?", (result["id"],)).fetchone()[0]
    assert stored == LEGACY_EXPIRED


def test_pending_uses_current_feedback_and_exact_conversation_quotes(memory):
    plugins = Plugins(memory)
    question = memory.capture("旧提问", kind="hypothesis", source=QUESTION_SOURCE)
    test = memory.capture("午后跑步可能更好", kind="hypothesis")
    note = memory.capture("计划出门", kind="plan")
    chats = Conversations(memory)
    chats.append(None, "我平时独自绘画", "收到", "fake", "quote")
    task = chats.claim()
    rid = chats.finish(task["id"], "自动摘要示例", task["user"])["memory_id"]

    def pending():
        return {item["id"] for item in plugins.preview("pending")["refs"]}

    assert pending() == {test["id"], rid}
    preview = plugins.preview("pending")
    assert "自动摘要示例" not in str(preview) and task["user"] in preview["answer"]
    assert question["text"] not in plugins.preview("recent")["answer"]
    memory.revise(rid, "周末跟朋友画画")
    memory.outcome(note["id"], "等朋友确认", "uncertain")
    memory.outcome(test["id"], "实测不错", "supports")
    assert pending() == {note["id"]}
    memory.outcome(test["id"], "另一次很差", "contradicts")
    assert pending() == {note["id"], test["id"]}
    memory.revise(note["id"], "改为在家")
    assert pending() == {test["id"]}
    current = plugins.preview("recent")
    assert "等朋友确认" not in str(current) and "独自绘画" not in str(current)
    assert "周末跟朋友画画" in str(current)
    assert "反例" in str(current) and "支持" in str(current)


@pytest.mark.parametrize("mutation", ["revise", "delete", "revise_parent", "delete_parent"])
def test_plugin_history_is_invalidated_when_referenced_text_expires(memory, mutation):
    chat = Chat(memory, Main())
    parent = memory.capture("打印明信片", kind="plan")
    child = memory.outcome(parent["id"], "蓝墨试印成功", "supports")
    initial = chat.store.append(
        None,
        "/检索 蓝墨试印",
        child["text"],
        PLUGIN_MODEL,
        "first",
        remember=False,
        expected_records={child["id"]: child["updated_at"]},
    )
    assert initial["refs"] == [child["id"]] and "蓝墨" in initial["assistant"]
    rid = parent["id"] if mutation.endswith("_parent") else child["id"]
    if mutation.startswith("revise"):
        memory.revise(rid, "已改为红色")
    else:
        memory.forget(rid, confirm=True)
    old = chat.store.by_request("first")
    assert old["assistant"] == PLUGIN_EXPIRED and not old["refs"]
    assert chat.send("/检索 蓝墨试印", "first") == old
    assert not chat.model.calls
    assert chat.send("/检索 蓝墨试印", "next")["model"] == chat.model.name
    assert len(chat.model.calls) == 1


def test_custom_limit_excludes_the_retired_help_setting(memory):
    with memory._db(write=True) as db:
        db.execute("INSERT INTO plugin_settings(id,version,spec) VALUES ('help',1,'{}')")
    views = Plugins(memory)
    for i in range(32):
        views.create({"name": f"阅读主题 {i}"})
    assert len(views.list()) == 36
    with pytest.raises(ValueError, match="32"):
        views.create({"name": "更多"})


def test_filter_before_ranking_and_secret_screening(memory, web):
    target = memory.capture("雨林项目中的摄影", kind="decision")
    for i in range(140):
        memory.capture(f"摄影 {i}")
    memory.capture("摄影 password=sample0001", kind="decision")
    memory.capture("摄影 提问", kind="decision", source=QUESTION_SOURCE)
    item = web.post(PATH, json=RULE).json()
    result = web.post(PATH + "/" + item["id"] + "/preview", json={}).json()
    assert [r["id"] for r in result["refs"]] == [target["id"]]
    assert "password" not in str(result) and "提问" not in str(result)
    # Library filters also run before ranking, without clipping matching decisions.
    hits = web.get("/api/memories", params={"q": "摄影", "kind": "decision"}).json()["items"]
    assert {r["kind"] for r in hits} == {"decision"} and target["id"] in {r["id"] for r in hits}


def test_search_prompt_days_limit_and_relevance(memory):
    plugins = Plugins(memory)
    old = memory.capture("古道", kind="plan")
    with memory._db(write=True) as db:
        db.execute("UPDATE records SET updated_at=? WHERE id=?", ("2001-01-01T00:00:00Z", old["id"]))
    memory.capture("码头", kind="plan")
    latest = memory.capture("阅读散文", kind="plan")
    assert len(plugins.preview("recent")["refs"]) == 2
    assert len(plugins.preview("plans")["refs"]) == 3
    assert not plugins.preview("recent", "古道")["refs"]
    assert "关键词" in plugins.preview("search")["answer"]
    assert not plugins.preview("search", "高铁")["refs"]
    with pytest.raises(ValueError, match="500"):
        plugins.preview("search", "甲" * 501)
    plugins.update("plans", 1, {"days": 30, "limit": 1})
    assert [r["id"] for r in plugins.preview("plans")["refs"]] == [latest["id"]]
    assert not plugins.preview("plans", "古道")["refs"]
    assert "码头" in plugins.preview("plans", "码头")["answer"]
    assert "码头" not in plugins.preview("plans", "阅读散文")["answer"]


def test_parallel_updates_optimistic_guard_and_snapshot_restore(memory, tmp_path):
    def attempt(n):
        try:
            return Plugins(Memory(memory.path)).update("plans", 1, {"days": n})
        except ValueError as exc:
            assert "冲突" in str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        accepted = [r for r in pool.map(attempt, range(1, 9)) if r]
    assert len(accepted) == 1 and accepted[0]["version"] == 2
    plugins = Plugins(memory)
    custom = plugins.create(RULE)
    content = memory.capture("摄影项目定为夏景", kind="decision")
    saved = tmp_path / "snapshot.sqlite3"
    assert snapshot(memory.path, saved)["ok"]
    restored = Plugins(Memory(saved))
    assert restored.list() == plugins.list() and custom in restored.list()
    assert content["text"] in restored.preview(custom["id"])["answer"]
    with sqlite3.connect(saved) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_offline_official_gateway_dispatch_uses_the_existing_recipient_and_duplicate_rules(memory):
    """Exercise C2C filtering and reply routing without a client, token, socket or provider."""
    from time import time

    bot = replace(Bot("123456789", "fake-credential-for-tests"), mode="open")
    cloud = Main()
    memory.capture("周末去湖边摄影", kind="plan")
    sent = []

    class Settings:
        def load(self):
            return bot

    class Reply:
        def reply_to(self, recipient, mid, text, stamp):
            sent.append((recipient, mid, text))
            return True

    async def simulate():
        service = QQService(settings=Settings())
        service.bot, service.chat, service.client = bot, Chat(memory, cloud), Reply()
        service.queue = asyncio.Queue()
        sample = {
            "op": 0,
            "t": "C2C_MESSAGE_CREATE",
            "d": {
                "id": "synthetic-mid",
                "timestamp": iso(time() - 1),
                "author": {"user_openid": "synthetic-user", "bot": False},
                "message_type": 0,
                "content": "/计划",
            },
        }
        service.receive(sample | {"t": "GROUP_AT_MESSAGE_CREATE"})
        assert service.queue.empty()
        for _ in range(2):
            service.receive(sample)
            incoming = service.queue.get_nowait()
            await service.handle(incoming)
        assert service.chat.store.claim() is None
        assert "周末去湖边摄影" not in str(cloud.calls)
        assert "/计划" not in str(service.chat.store.threads())

    asyncio.run(simulate())
    assert len(sent) == 1 and sent[0][:2] == ("synthetic-user", "synthetic-mid")
    assert sent[0][2] == "聊聊日常。" and len(cloud.calls) == 1 and memory.count() == 1
    assert cloud.calls[0][-1]["content"] == "/计划"
