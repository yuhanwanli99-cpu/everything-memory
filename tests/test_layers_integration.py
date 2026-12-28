"""Exercise both group entrances and the real owner projections, entirely offline."""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import NAMESPACE_DNS, uuid5

import pytest
from starlette.testclient import TestClient

from everything import group_policy, group_summary, identity, longterm, qq_gateway
from everything.chat import Chat
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_live import QQService
from everything.webapp import create_app

TEXT = "读书会约定周六上午九点在青禾图书馆北门集合。"
STYLE = "叫我小渔，先给结论。"
BOT = Bot("123456789", "SYNTHETIC_SECRET", mode="open")
SCOPE = {"account": "a" * 64, "group": "b" * 64, "speaker": "c" * 64}
DESKTOP = {**SCOPE, "event_id": "d" * 64, "text": TEXT}
QUERY = {"query": "青禾图书馆", **SCOPE}


class Extractor:
    local = True
    name = "local"

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, messages, **kwargs):
        assert TEXT in messages[-1]["content"]
        assert "index" in kwargs["schema"]["properties"]
        return '{"index":1}'


class Daily:
    local = False
    name = "cloud"

    def __init__(self):
        self.calls = []

    def complete(self, messages, *, session_id):
        self.calls.append(messages)
        return "已阅。"

    def last(self):
        return json.dumps(self.calls[-1], ensure_ascii=False)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    memory = Memory(tmp_path / "isolated.sqlite")
    chat = Chat(memory, Daily(), Extractor())
    qq = QQService(settings=Mock(load=Mock(return_value=BOT)))
    qq.chat = chat
    qq.bot = BOT
    api = TestClient(
        create_app(memory, chat.model, summary_model=chat.summary_model, qq=qq),
        base_url="http://127.0.0.1",
    )
    return memory, chat, qq, api


def official():
    return {
        "op": 0,
        "t": "GROUP_AT_MESSAGE_CREATE",
        "s": 2,
        "d": {
            "group_openid": "fake-group-01",
            "author": {"member_openid": "fake-member-01"},
            "content": "<@!123456789> " + TEXT,
            "id": "message-1",
            "timestamp": datetime.now(UTC).isoformat(),
        },
    }


def test_qq_gateway_to_local_queue_only(bundle):
    memory, chat, qq, api = bundle
    event = official()
    asyncio.run(qq.receive_group(event))
    assert qq.events == {"group_filtered": 1}
    payload = group_policy.official_event(event, BOT)
    assert api.post("/api/longhun/ingest", json=payload).status_code >= 400
    assert api.post("/api/layers", json={"action": "official", "enabled": True}).json()["ok"]
    frames = [
        {"op": 10, "d": {"heartbeat_interval": 45000}},
        event,
        {"op": 0, "t": "READY", "s": 1, "d": {"session_id": "mock-session"}},
        event,
        event,
        {"op": 7},
    ]
    ws = AsyncMock()
    ws.recv.side_effect = [json.dumps(f) for f in frames]
    receiver = Mock()
    asyncio.run(
        qq_gateway.listen(
            ws, "mock", qq_gateway.Session(), Mock(), receiver, group_sink=qq.receive_group
        )
    )
    receiver.assert_not_called()
    assert ws.send.await_count == 1
    assert qq.events == {"group_filtered": 1, "group_accepted": 1, "group_duplicate": 1}
    assert chat.wake.is_set() and chat.work_once() and not chat.work_once()
    assert not chat.model.calls
    out = api.get("/api/layers").json()
    assert not out["personal"] and not out["persona"]
    assert out["official_enabled"] and out["groups"][0]["official"]
    assert out["queue"]["done"] == 1 and out["social"][0]["quote"] == TEXT
    assert "fake-member" not in str(out)
    src = {k: out["social"][0][k] for k in SCOPE}
    assert not api.post("/api/longhun/recall", json={**QUERY, **src}).json()["context"]
    assert api.post("/api/longhun/ingest", json={**DESKTOP, **src}).status_code >= 400
    assert group_summary.stats(memory)["done"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", ""),
        ("group_openid", None),
        ("author", {"user_openid": "fake-user"}),
        ("author", {"member_openid": "x", "bot": True}),
        ("timestamp", "2010-11-01T00:00:00+00:00"),
        ("attachments", ["file"]),
        ("content", "绑定 ABCDE-ABCDE"),
        ("content", BOT.secret),
    ],
)
def test_ignored_qq_group_messages(field, value):
    event = official()
    event["d"][field] = value
    assert group_policy.official_event(event, BOT) is None


def test_plugin_to_owner_and_scope_erasure(bundle):
    memory, chat, _qq, api = bundle

    def post(action, **fields):
        data = api.post("/api/layers", json={"action": action, **fields})
        assert data.status_code == 200, data.text
        return data.json()

    def recall(**fields):
        return api.post("/api/longhun/recall", json={**QUERY, **fields}).json()["context"]

    post("add", scope="personal", text=STYLE)
    assert api.post("/api/longhun/ingest", json=DESKTOP).json()["status"] == "pending"
    assert chat.work_once()
    assert api.post("/api/longhun/ingest", json=DESKTOP).json()["duplicate"]
    assert TEXT in recall() and STYLE not in recall()
    for key in SCOPE:
        assert not recall(**{key: "e" * 64})
    post("add", scope="speaker", text="群内只给时间地点", **SCOPE)
    assert "群内只给时间地点" in recall()
    turn = chat.send("群里提到青禾图书馆了吗？", "web-first", remember=False)
    assert STYLE in chat.model.last() and TEXT in chat.model.last()
    assert "群内只给时间地点" not in chat.model.last()
    assert all(TEXT not in msg["content"] for msg in chat.model.calls[-1] if msg["role"] == "system")
    scope = {k: SCOPE[k] for k in ["account", "group"]}
    post("switch", **scope, enabled=False)
    assert not recall()
    post("forget_scope", **scope, confirm=True)
    post("switch", **scope, enabled=True)
    assert not recall()
    assert api.post("/api/longhun/ingest", json=DESKTOP).status_code >= 400
    assert not chat.store.context(turn["thread_id"])
    assert not longterm.overview(memory)["social"]
    assert TEXT not in str(api.get("/api/layers").json())
    assert not sum(group_summary.stats(memory).values())
    with pytest.raises(ValueError):
        chat.send("群里提到青禾图书馆了吗？", "web-first", remember=False)


def test_revoked_layer_blocked_before_calling_provider(bundle, monkeypatch):
    from everything import chat as chat_module

    memory, chat, _qq, _api = bundle
    item = longterm.change(memory, {"action": "add", "scope": "personal", "text": STYLE})
    first = chat.send("随便聊聊", "web1", remember=False)
    original = chat_module.recall

    def revoke(*args, **kwargs):
        longterm.change(memory, {"action": "delete", "id": item["id"]})
        return original(*args, **kwargs)

    monkeypatch.setattr(chat_module, "recall", revoke)
    with pytest.raises(ValueError, match="已变化"):
        chat.send("再说两句", "web2", first["thread_id"], remember=False)
    assert len(chat.model.calls) == 1


@pytest.mark.parametrize("operation", ["forget", "revise", "feedback"])
def test_changed_evidence_blocked_before_provider(bundle, monkeypatch, operation):
    from everything import chat as chat_module

    memory, chat, _qq, _api = bundle
    rid = memory.capture("青禾读书会周六在北门集合。", kind="fact", actor="owner")["id"]
    original = chat_module.recall

    def revoke(*args, **kwargs):
        evidence, versions = original(*args, **kwargs)
        assert rid in versions
        if operation == "forget":
            memory.forget(
                rid,
                confirm=True,
                expected_ids=memory.forget(rid)["ids"],
                expected_versions=memory.forget(rid)["versions"],
            )
        elif operation == "revise":
            memory.revise(rid, "读书会已取消。")
        else:
            memory.outcome(rid, "具体地点尚未决定。", "uncertain")
        return evidence, versions

    monkeypatch.setattr(chat_module, "recall", revoke)
    with pytest.raises(ValueError, match="已变化"):
        chat.send("青禾读书会周六在哪里集合？", "web-once", remember=False)
    assert not chat.model.calls


def test_owner_confirmation_and_revocation(bundle):
    memory, chat, _qq, _api = bundle
    longterm.change(memory, {"action": "add", "scope": "personal", "text": STYLE})

    def dispatch(seed):
        return "a" * 32, "今天聊点什么", str(uuid5(NAMESPACE_DNS, seed))

    first = chat.send_qq(*dispatch("one"))
    assert STYLE not in chat.model.last()
    proof = identity.begin(memory, first["thread_id"], identity.status(memory)["revision"])
    bot, _, rid = dispatch("proof")
    identity.consume(memory, bot, proof["code"], rid, stamp=identity.time())
    second = chat.send_qq(*dispatch("two"))
    assert STYLE in chat.model.last()
    identity.revoke(memory, identity.status(memory)["revision"])
    chat.send_qq(*dispatch("three"))
    assert STYLE not in chat.model.last()
    with memory._db() as db:
        assert db.execute("SELECT 1 FROM longterm_turns WHERE turn_id=?", (second["id"],)).fetchone()
