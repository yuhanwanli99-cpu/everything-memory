"""Lease boundaries, durable acknowledgement and QQ delivery with no external services."""

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

from everything import ha_guard as guard
from everything.conversations import Conversations
from everything.generator import Model
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_live import Incoming, QQService
from everything.qq_reply import QQReplyClient, QQReplyError
from everything.webapp import create_app

HEADER = "X-Everything-Replica"
BOT = Bot("123456", "synthetic-secret", mode="open")
OWNER = "synthetic-owner"


class Clock:
    now = 100.0
    on_sleep = None

    def sleep(self, seconds):
        self.now += seconds
        assert self.now < 200
        if self.on_sleep:
            self.on_sleep()

    def lease(self, seconds):
        guard.PERMIT.write_text(json.dumps({"until": self.now + seconds}), encoding="ascii")

    def acknowledge(self):
        guard.ACK.write_text(json.dumps({"checked": self.now}), encoding="ascii")


@pytest.fixture
def clock(tmp_path, monkeypatch):
    timer = Clock()
    monkeypatch.setenv("EVERYTHING_HA_NODE", "primary")
    monkeypatch.setenv("EVERYTHING_VPS", "1")
    monkeypatch.delenv("EVERYTHING_HA_CLIENT_ROOT", raising=False)
    monkeypatch.delenv("EVERYTHING_RECOVERED", raising=False)
    monkeypatch.setattr(guard, "PERMIT", tmp_path / "permit.json")
    monkeypatch.setattr(guard, "ACK", tmp_path / "ack.json")
    monkeypatch.setattr(guard, "clock", lambda: timer.now)
    monkeypatch.setattr(guard, "time", timer)
    timer.lease(40)
    return timer


@pytest.fixture
def memory(clock, tmp_path):
    return Memory(tmp_path / "synthetic.sqlite3")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "{",
        "[]",
        "null",
        "{}",
        '{"until":true}',
        '{"until":"110"}',
        '{"until":Infinity}',
        '{"until":NaN}',
        '{"until":99}',
        '{"until":100}',
        '{"until":142}',
    ],
)
def test_malformed_absent_expired_or_out_of_range_permit_is_never_valid(clock, raw):
    if raw is None:
        guard.PERMIT.unlink()
    else:
        guard.PERMIT.write_text(raw, encoding="ascii")
    assert not guard.permitted()
    assert not guard.health()["lease_valid"]
    clock.acknowledge()
    assert not guard.confirmed()
    with pytest.raises(sqlite3.OperationalError, match="write_lease_expired"):
        guard.allow_write()


def test_expiry_margin_blocks_opening_a_write_but_allows_reads(clock, memory, monkeypatch):
    previous = memory.capture("first")
    clock.lease(2)
    assert guard.permitted() and not guard.permitted(2)
    with monkeypatch.context() as patch:
        patch.setattr(memory, "_connect", Mock(side_effect=AssertionError("lease checked too late")))
        with pytest.raises(sqlite3.OperationalError, match="write_lease_expired"):
            memory.capture("blocked")
    clock.now += 3
    assert memory.get(previous["id"])["text"] == "first" and memory.count() == 1
    clock.lease(40)
    assert memory.capture("after renewal")


def expire_after_index(memory, clock, monkeypatch):
    index = memory._index

    def expire(db, record_id, prepared):
        index(db, record_id, prepared)
        assert db.in_transaction
        clock.now += 40

    monkeypatch.setattr(memory, "_index", expire)


def test_commit_guard_rolls_back_revision_history_and_fts(clock, memory, monkeypatch):
    original = memory.capture("alpha")
    expire_after_index(memory, clock, monkeypatch)
    with pytest.raises(sqlite3.OperationalError, match="write_lease_expired"):
        memory.revise(original["id"], "omega", expected_version=1)
    saved = memory.get(original["id"])
    assert saved["version"] == 1 and saved["text"] == "alpha" and not saved["history"]
    assert memory.search("alpha")[0]["id"] == original["id"]
    assert not memory.search("omega")


def test_commit_guard_cannot_publish_a_partial_chat_summary(clock, memory, monkeypatch):
    chats = Conversations(memory)
    chats.append(None, "合成内容", "模拟回答", "mock", "request")
    task = chats.claim()
    expire_after_index(memory, clock, monkeypatch)
    with pytest.raises(sqlite3.OperationalError, match="write_lease_expired"):
        chats.finish(task["id"], "合成摘要", "合成内容", lease_token=task["lease_token"])
    turn = chats.by_request("request")
    assert turn["summary_status"] == "processing"
    assert turn["memory_id"] is None and not memory.count() and not memory.search("合成内容")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "{",
        "[]",
        "{}",
        '{"checked":false}',
        '{"checked":"100"}',
        '{"checked":99.999}',
        '{"checked":100.01}',
        '{"checked":NaN}',
        '{"checked":Infinity}',
        '{"checked":-1}',
    ],
)
def test_bad_or_precommit_ack_never_confirms_a_write(clock, raw):
    if raw is not None:
        guard.ACK.write_text(raw, encoding="ascii")
    # A recent precommit check may indicate healthy replication, but cannot cover this write.
    if raw != '{"checked":99.999}':
        assert not guard.health()["replica_confirmed"]
    assert not guard.confirmed(timeout=0.25)


def test_permit_lost_during_ack_read_cannot_confirm(clock, monkeypatch):
    clock.acknowledge()
    read = guard._read

    def revoke(path):
        data = read(path)
        if path == guard.ACK:
            guard.PERMIT.unlink(missing_ok=True)
        return data

    monkeypatch.setattr(guard, "_read", revoke)
    assert not guard.confirmed()


def test_web_status_and_postcommit_ack_are_distinct(clock, memory):
    clock.acknowledge()
    clock.now += 0.5
    web = TestClient(create_app(memory, model=Model("", "")), base_url="http://127.0.0.1")
    status = web.get("/api/status")
    assert HEADER not in status.headers
    assert status.json()["deployment"]["ha"] == {
        "role": "primary",
        "lease_valid": True,
        "replica_confirmed": True,
        "last_check_seconds": 0.5,
    }
    response = web.post("/api/memories", json={"text": "first"})
    assert response.status_code == 200 and response.headers[HEADER] == "pending"
    key = response.json()["id"]
    assert memory.get(key)["text"] == "first"

    def after_commit():
        assert memory.get(key)["text"] == "second"
        clock.acknowledge()

    clock.on_sleep = after_commit
    changed = web.patch(f"/api/memories/{key}", json={"text": "second", "expected_version": 1})
    assert changed.status_code == 200 and changed.headers[HEADER] == "confirmed"
    clock.now += 8
    assert not web.get("/api/status").json()["deployment"]["ha"]["replica_confirmed"]
    clock.lease(0)
    blocked = web.post("/api/memories", json={"text": "blocked"})
    assert blocked.status_code == 503 and HEADER not in blocked.headers
    assert web.get("/api/memories").json()["total"] == 1


@pytest.mark.parametrize("query", ["记住，合成项目叫白帆。", "合成项目叫什么？"])
def test_ask_waits_for_replication_only_when_actually_saved(clock, memory, query):
    web = TestClient(create_app(memory, model=Model("", "")), base_url="http://127.0.0.1")
    preview = web.post("/api/ask", json={"query": query, "save": False})
    assert preview.status_code == 200 and not preview.json()["saved_id"]
    assert HEADER not in preview.headers and clock.now == 100
    clock.on_sleep = clock.acknowledge
    saved = web.post("/api/ask", json={"query": query, "save": True})
    assert saved.status_code == 200 and saved.json()["saved_id"]
    assert saved.headers[HEADER] == "confirmed" and clock.now > 100


@pytest.mark.parametrize("role", [None, "standby"])
def test_local_and_promoted_nodes_do_not_require_an_old_primary_lease(clock, memory, monkeypatch, role):
    if role:
        monkeypatch.setenv("EVERYTHING_HA_NODE", role)
    else:
        monkeypatch.delenv("EVERYTHING_HA_NODE")
    guard.PERMIT.unlink()
    assert guard.permitted() and guard.confirmed()
    web = TestClient(create_app(memory, model=Model("", "")), base_url="http://127.0.0.1")
    response = web.post("/api/memories", json={"text": "synthetic"})
    assert response.status_code == 200 and HEADER not in response.headers
    ha = web.get("/api/status").json()["deployment"].get("ha")
    assert ha == ({"role": "promoted", "replica_confirmed": False} if role else None)


@pytest.fixture
def qq(clock):
    sent = []

    def transport(request):
        if request.url.path == "/app/getAppAccessToken":
            return httpx.Response(200, json={"access_token": "synthetic-token", "expires_in": 3600})
        assert request.url.path == f"/v2/users/{OWNER}/messages"
        sent.append(json.loads(request.content)["content"])
        return httpx.Response(200, json={"id": "synthetic"})

    service = QQService(settings=SimpleNamespace(load=lambda: BOT))
    service.bot = BOT
    service.chat = SimpleNamespace(
        send_qq=Mock(return_value={"replayed": False, "thread_id": "thread", "assistant": "模拟回答"})
    )
    event = Incoming("message", time.time() - 1, ("bot", "测试消息", "request"), OWNER)
    with QQReplyClient(BOT.app_id, BOT.secret, None, transport=httpx.MockTransport(transport)) as client:
        service.client = client
        yield SimpleNamespace(service=service, event=event, sent=sent)


@pytest.mark.parametrize("confirmed", [True, False])
def test_qq_only_acknowledges_a_fresh_remote_check(clock, qq, confirmed):
    if confirmed:
        clock.on_sleep = clock.acknowledge
    else:
        clock.acknowledge()
        clock.now += 0.1
    asyncio.run(qq.service.handle(qq.event))
    assert len(qq.sent) == 1 and qq.sent[0].endswith("模拟回答")
    assert ("异地同步暂未确认" in qq.sent[0]) is not confirmed


def test_qq_does_not_start_or_deliver_after_expiry(clock, qq):
    clock.lease(3)
    asyncio.run(qq.service.handle(qq.event))
    qq.service.chat.send_qq.assert_not_called()
    clock.lease(40)

    def expire(*_):
        clock.now += 40
        return {"replayed": False, "thread_id": "thread", "assistant": "模拟回答"}

    qq.service.chat.send_qq.side_effect = expire
    asyncio.run(qq.service.handle(qq.event))
    qq.service.chat.send_qq.assert_called_once()
    assert not qq.sent and not qq.service.replied


@pytest.mark.parametrize("refresh", [False, True])
def test_qq_rechecks_lease_after_auth_and_before_token_retry(clock, refresh):
    attempts = []

    def transport(request):
        if request.url.path == "/app/getAppAccessToken":
            if not refresh or attempts:
                clock.lease(2)
            return httpx.Response(200, json={"access_token": "stub-token", "expires_in": 3600})
        attempts.append(request.url.path)
        return httpx.Response(200, json={"code": 40011027})

    with (
        QQReplyClient(BOT.app_id, BOT.secret, OWNER, transport=httpx.MockTransport(transport)) as client,
        pytest.raises(QQReplyError) as error,
    ):
        client.reply("message", "模拟回答", time.time() - 1)
    assert error.value.code == "expired" and len(attempts) == int(refresh)
