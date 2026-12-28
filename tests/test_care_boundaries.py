"""Cross-account and concurrent QQ care delivery with an in-process transport."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from everything import care, ha_guard, identity, qq_live
from everything.chat import Chat
from everything.generator import ModelError
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_reply import QQReplyClient

A = "synthetic-author-alpha"
B = "synthetic-author-bravo"
NOW = datetime(2026, 12, 27, 11, tzinfo=care.LOCAL)


class Offline:
    name = "unavailable"
    local = False

    def complete(self, *_args, **_kwargs):
        raise ModelError("synthetic model outage")


class Bridge:
    """Exercise the official C2C parser and real retry logic, never open a socket."""

    def __init__(self, db):
        self.db = db
        self.bot = Bot("9876543210", "mock-credential-only", mode="open")
        self.clock = NOW.timestamp()
        self.messages = []
        self.auth_count = 0
        self.before_token = None
        self.response = None
        self.connect()
        self.origins = {account: self.seed(account) for account in (A, B)}
        self.confirm(A)

    def connect(self):
        self.service = qq_live.QQService(settings=SimpleNamespace(load=lambda: self.bot))
        self.service.bot = self.bot
        self.service.chat = Chat(self.db, Offline())
        self.service.client = QQReplyClient(
            self.bot.app_id, self.bot.secret, None, transport=httpx.MockTransport(self.http)
        )
        self.service.ready("测试助手")

    def http(self, request):
        if request.url.path.endswith("/getAppAccessToken"):
            self.auth_count += 1
            if self.before_token:
                self.before_token(self.auth_count)
            return httpx.Response(
                200, json={"access_token": f"stub-{self.auth_count}", "expires_in": 7200}
            )
        assert request.method == "POST"
        self.messages.append((request.url.path, json.loads(request.content)))
        return self.response() if self.response else httpx.Response(200, json={"id": "synthetic-id"})

    def event(self, account, text):
        return qq_live._parse(
            {
                "op": 0,
                "t": "C2C_MESSAGE_CREATE",
                "app_id": self.bot.app_id,
                "d": {
                    "author": {"user_openid": account},
                    "id": uuid4().hex,
                    "message_type": 0,
                    "content": text,
                    "timestamp": qq_live.iso(),
                },
            },
            self.bot,
        )[1]

    def seed(self, account):
        store = self.service.chat.store
        sender, text, key = self.event(account, "我的相机包是灰色的。").message
        with store.qq_dispatch(sender, text, key) as (peer, thread, _):
            turn = store.append(thread, text, "收到", "synthetic", key, _qq_peer=peer)
        task = store.claim()
        return store.finish(turn["id"], "相机包的颜色", text, lease_token=task["lease_token"])

    def confirm(self, account):
        thread = self.origins[account]["thread_id"]
        proof = identity.begin(self.db, thread, identity.status(self.db)["revision"])
        asyncio.run(self.service.handle(self.event(account, proof["code"])))
        assert self.service.can_reach(thread)
        care.set_push(self.db, True, identity.status(self.db)["revision"])

    def add(self, subject, account=None):
        rid = self.origins[account]["memory_id"] if account else self.db.capture("合成日程记录")["id"]
        return care.add(self.db, rid, 0, subject)["id"]

    def item(self, key):
        return next(row for row in care.snapshot(self.db)["items"] if row["id"] == key)

    def say(self, account, text):
        with pytest.raises(ModelError):
            self.service.chat.send_qq(*self.event(account, text).message)


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    rig = Bridge(Memory(tmp_path / "synthetic.db"))
    monkeypatch.setattr(care, "time", lambda: rig.clock)
    try:
        yield rig
    finally:
        if rig.service.client:
            rig.service.client.close()


def test_switch_owner_during_token_refresh_drops_the_first_topic(bridge):
    h = bridge
    first = h.add("甲的摄影展", A)
    second = h.add("乙的骑行", B)

    def switch(count):
        if count == 2:
            h.confirm(B)

    h.before_token = switch
    h.response = lambda: httpx.Response(401, json={"err_code": 40011027})
    h.service._push_care()
    assert h.auth_count == 2
    assert h.messages == [
        (f"/v2/users/{A}/messages", {"content": care.question("甲的摄影展"), "msg_type": 0})
    ]
    assert not h.service.can_reach(h.origins[A]["thread_id"])
    assert h.item(first)["state"] == "pending" and not h.item(first)["delivery"]
    h.response = None
    h.clock += 901
    h.service._push_care()
    assert h.messages[1:] == [
        (f"/v2/users/{B}/messages", {"content": care.question("乙的骑行"), "msg_type": 0})
    ]
    assert h.item(second)["delivery"] == "sent" and not h.item(first)["delivery"]


@pytest.mark.parametrize("new_account", [A, B])
def test_old_delivery_cannot_be_closed_by_a_different_confirmation(bridge, new_account):
    h = bridge
    key = h.add("网页画册")
    h.service._push_care()
    assert h.item(key)["delivery"] == "sent"
    identity.revoke(h.db, identity.status(h.db)["revision"])
    assert not h.service.can_reach(h.origins[A]["thread_id"])
    h.confirm(new_account)
    h.say(new_account, "过几天再问。")
    h.say(new_account, "已经完成了。")
    assert h.item(key)["state"] == "asked" and h.item(key)["delivery"] == "sent"


def test_disconnect_while_token_request_is_in_flight_then_restart_without_model(bridge, monkeypatch):
    h = bridge
    key = h.add("户外写生")
    started, closing, release = Event(), Event(), Event()
    real_close = h.service.client.close

    def close():
        closing.set()
        real_close()

    def hold(_):
        started.set()
        assert release.wait(12)

    monkeypatch.setattr(h.service.client, "close", close)
    h.before_token = hold
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(h.service._push_care)
        try:
            assert started.wait(6)
            stopping = pool.submit(asyncio.run, h.service._disconnect())
            assert closing.wait(6)
        finally:
            release.set()
        pending.result(timeout=10)
        stopping.result(timeout=10)
    assert not h.messages and not h.item(key)["delivery"]
    h.before_token = None
    h.clock += 901
    h.db = Memory(h.db.path)
    h.connect()
    # Only a verified event from the owner can rehydrate the in-memory address.
    for account in (B, A):
        asyncio.run(h.service.handle(h.event(account, "请帮我分析一下天气。")))
        assert h.service.can_reach(h.origins[A]["thread_id"]) == (account == A)
        h.service._push_care()
    unsolicited = [(path, body) for path, body in h.messages if "msg_id" not in body]
    assert unsolicited == [
        (f"/v2/users/{A}/messages", {"content": care.question("户外写生"), "msg_type": 0})
    ]


def test_stop_before_model_failure_belongs_to_current_owner_only(bridge):
    h = bridge
    h.add("家庭相册")
    h.confirm(B)
    h.say(A, "以后不要再主动联系我了。")
    assert care.snapshot(h.db)["qq_push"] and care.snapshot(h.db)["enabled"]
    h.say(B, "以后不要再主动联系我了。")
    assert not care.snapshot(h.db)["qq_push"] and not care.snapshot(h.db)["enabled"]
    care.setting(h.db, True)
    assert not care.snapshot(h.db)["qq_push"]
    h.service._push_care()
    assert not h.messages


def test_same_named_topics_from_both_private_conversations_stay_independent(bridge):
    h = bridge
    own = h.add("拍摄", A)
    other = h.add("拍摄", B)
    shared = h.add("拍摄")
    h.say(A, "别再提醒我拍摄。")
    assert h.item(own)["state"] == h.item(shared)["state"] == "dismissed"
    assert h.item(other)["state"] == "pending"
    h.service._push_care()
    assert not h.messages
    h.confirm(B)
    h.service._push_care()
    assert h.item(other)["delivery"] == "sent"
    assert [p for p, _ in h.messages] == [f"/v2/users/{B}/messages"]


def test_explicit_topic_stop_is_not_limited_to_the_latest_page(monkeypatch):
    monkeypatch.setattr(care, "time", NOW.timestamp)
    h = Bridge(Memory(":memory:"))
    try:
        for _ in range(205):
            h.add("拍摄")
        h.say(A, "别再提醒我拍摄。")
        assert care.count(h.db) == 0
        h.service._push_care()
        assert not h.messages
    finally:
        h.service.client.close()


@pytest.mark.parametrize("failure", ["timeout", "missing-id"])
def test_concurrent_dispatch_and_unknown_ack_never_send_twice(bridge, failure):
    h = bridge
    first = h.add("试拍")
    second = h.add("展览")
    started, release = Event(), Event()

    def hold(_):
        started.set()
        assert release.wait(12)

    def lost():
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic response lost")
        return httpx.Response(200, json={"id": " "})

    h.before_token = hold
    h.response = lost
    with ThreadPoolExecutor(max_workers=6) as pool:
        first_send = pool.submit(h.service._push_care)
        try:
            assert started.wait(6)
            races = [pool.submit(h.service._push_care) for _ in range(4)]
            for attempt in races:
                attempt.result(timeout=6)
            reopened = Memory(h.db.path)
            with reopened._db() as db:
                link = identity.snapshot(db)
            assert not care.reserve_push(reopened, link)
            assert not care.offer(reopened, "你好", None, False, link)
        finally:
            release.set()
        first_send.result(timeout=10)
    assert len(h.messages) == 1
    assert h.item(first)["delivery"] == "attempted" and h.item(first)["state"] == "asked"
    h.response = None
    h.before_token = None
    h.clock += care.DAY + 1
    h.service._push_care()
    assert [body["content"] for _, body in h.messages] == [care.question("试拍"), care.question("展览")]
    assert h.item(second)["delivery"] == "sent"


@pytest.mark.parametrize("guard", ["lease", "token"])
def test_unattempted_failure_recovers_after_backoff(bridge, monkeypatch, guard):
    h = bridge
    key = h.add("露营")

    def reject(_):
        raise httpx.ConnectTimeout("no token acquired")

    with monkeypatch.context() as patch:
        if guard == "lease":
            patch.setattr(ha_guard, "confirmed", lambda: False)
        else:
            patch.setattr(h, "before_token", reject)
        h.service._push_care()
    assert not h.messages and not h.item(key)["delivery"]
    h.clock += 899
    h.service._push_care()
    assert not h.messages
    h.clock += 2
    h.service._push_care()
    assert len(h.messages) == 1 and h.item(key)["delivery"] == "sent"


@pytest.mark.parametrize(
    "subject", ["设备口\u200b令 2468", "设备ＰＩＮ 2468", "设备 PIN码 2468", "备份令\u2060牌 TEST"]
)
def test_sensitive_topic_rejected_even_if_loaded_from_older_data(bridge, subject):
    h = bridge
    assert not care.plan("我打算明天整理" + subject, NOW.isoformat(), "plan")
    record = h.db.capture("合成手工资料")
    with pytest.raises(ValueError):
        care.add(h.db, record["id"], 0, subject)
    key = h.add("先前正常的日程")
    with h.db._db(write=True) as db:
        db.execute("UPDATE care_items SET subject=? WHERE id=?", (subject, key))
        link = identity.snapshot(db)
    assert not care.offer(h.db, "你好", None, False, link)
    h.service._push_care()
    assert not h.messages
