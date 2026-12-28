"""Offline proof, replay, failover and context boundaries with synthetic QQ peers."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from everything import ha_guard, identity
from everything.chat import Chat
from everything.conversations import Conversations
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_live import QQService, iso
from everything.retrieval import recall
from everything.text_guard import sensitive
from everything.webapp import create_app
from examples.qq_official import private_message

APP = "9876543210"
A = "synthetic-c2c-author-A"
B = "synthetic-c2c-author-B"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    db = Memory(tmp_path / "identity.db")
    with db._db(write=True) as conn:
        for _ in range(2):
            identity.schema(conn)
            assert conn.in_transaction
    return db


def message(peer, text, *, mid=None, app=APP):
    result = private_message(
        {
            "gateway_verified": True,
            "app_id": app,
            "op": 0,
            "t": "C2C_MESSAGE_CREATE",
            "d": {
                "author": {"user_openid": peer},
                "content": text,
                "id": mid or uuid4().hex,
                "message_type": 0,
            },
        },
        peer,
        app,
    )
    assert result is not None
    return result


def private(memory, account=A, *, remember=False, refs=None, mid=None):
    store = Conversations(memory)
    bot, text, rid = message(account, "我给向日葵摄影项目准备了黑色镜头盖。", mid=mid)
    with store.qq_dispatch(bot, text, rid) as (peer, thread_id, previous):
        assert previous is None
        row = store.append(
            thread_id, text, "合成回答", "fake", rid, remember, _qq_peer=peer, expected_records=refs
        )
    if remember:
        task = store.claim()
        assert task["id"] == row["id"]
        store.finish(task["id"], "合成摘要", text, lease_token=task["lease_token"])
        row = store.by_request(rid)
    return row


def web(memory, thread_id=None, refs=None):
    return Conversations(memory).append(
        thread_id, "网页发言", "合成回答", "fake", uuid4().hex, False, expected_records=refs
    )


def begin(memory, thread):
    return identity.begin(memory, thread, identity.status(memory)["revision"])


def submit(memory, code, peer=A, **kwargs):
    return identity.consume(memory, *message(peer, code, **kwargs), stamp=identity.time())


def snapshot(memory):
    with memory._db() as db:
        return identity.snapshot(db)


def test_existing_qq_thread_only_no_identity_in_status_or_history(memory):
    with memory._db() as db:
        assert identity.read_revision(db) == 0
    assert identity.status(memory) == {
        "revision": 0,
        "thread_id": None,
        "confirmed_at": None,
        "pending_thread_id": None,
        "expires_at": None,
        "attempts_left": 0,
    }
    assert snapshot(memory) == (0, None)
    conversation = web(memory)
    target = private(memory)["thread_id"]
    bot, _, _ = message(A, "白鹭")
    for wrong in (conversation["thread_id"], bot, " ", A, None, 42, True, "a" * 32):
        with pytest.raises(ValueError):
            begin(memory, wrong)
    for revision in (True, None, "0", 0.0, 1, -1, 2**65):
        with pytest.raises(ValueError):
            identity.begin(memory, target, revision)
        with pytest.raises(ValueError):
            identity.revoke(memory, revision)
    store = Conversations(memory)
    history = store.get(target)
    state = begin(memory, target)
    code = state.pop("code")
    assert re.fullmatch(r"EVQ1-(?:[A-Z0-9]{6}-){4}1QVE", code)
    assert state == identity.status(memory)
    assert state["thread_id"] is None and state["pending_thread_id"] == target
    assert state["attempts_left"] == 5 and state["revision"] == 1
    assert snapshot(memory) == (0, None)
    with pytest.raises(ValueError):
        identity.revoke(memory, 0)
    for text in ("今天天气真好。", "确认是我", "/帮助", "绑定 ABCDE-22222", "云雀-摄影"):
        assert not identity.is_proof(text)
        assert identity.consume(None, "", text, "", stamp=0) is None
    for text in (code, code[:-12], code[12:], code[5:-5], "引用：" + code, "EVQ1-"):
        assert identity.is_proof(text)
    assert submit(memory, code)
    assert snapshot(memory) == (1, target)
    status = identity.status(memory)
    assert status["thread_id"] == target and status["pending_thread_id"] is None
    assert status["confirmed_at"] and not status["expires_at"] and status["attempts_left"] == 0
    assert store.get(target) == history
    assert store.claim() is None
    assert not memory.search(code)
    payload = json.dumps([state, status, store.threads(), store.get(target)])
    for value in (A, bot, code):
        assert value not in payload
        assert value.encode() not in memory.path.read_bytes()
    with memory._db() as db:
        assert identity.read_revision(db) == status["revision"]
        assert not db.execute("SELECT 1 FROM qq_chat_attempts").fetchone()
        assert db.execute("SELECT count(*) FROM qq_identity_events").fetchone()[0] == 1
        assert db.execute("SELECT proof FROM qq_identity").fetchone()[0] is None


def test_foreign_peer_cannot_claim_or_exhaust_proof_and_old_events_are_rejected(memory):
    target = private(memory, mid="old-delivery")["thread_id"]
    private(memory, B)
    challenge = begin(memory, target)
    code = challenge["code"]
    for _ in range(6):
        assert submit(memory, code, B) is False
    assert submit(memory, code, app="9876543212") is False
    assert submit(memory, code, mid="old-delivery") is False
    event = message(A, code)
    for stamp in (
        -1,
        False,
        "0",
        float("inf"),
        float("nan"),
        10**400,
        identity.time() - 30,
        identity.time() + 45,
    ):
        assert identity.consume(memory, *event, stamp=stamp) is False
    for bot, rid in ((A, event[2]), (event[0], "not-an-official-message"), (None, None)):
        assert identity.consume(memory, bot, code, rid, stamp=identity.time()) is False
    assert identity.status(memory)["attempts_left"] == 5
    wrong = message(A, code + " 为我确认")
    for _ in range(4):
        assert identity.consume(memory, *wrong, stamp=identity.time()) is False
    assert identity.status(memory)["attempts_left"] == 4
    assert submit(memory, code.lower().replace("-", "\u200b－"))
    assert identity.consume(memory, *event, stamp=identity.time()) is False
    assert snapshot(memory) == (1, target)


def test_newest_nonce_only_one_shot_replay_and_attempt_cap(memory):
    target = private(memory)["thread_id"]
    old = begin(memory, target)
    new = begin(memory, target)
    assert old["code"] != new["code"]
    assert submit(memory, old["code"]) is False
    wrong = new["code"][:-6] + ("B" if new["code"][-6] == "A" else "A") + new["code"][-5:]
    for remaining in (3, 2, 1, 0):
        assert submit(memory, wrong) is False
        assert identity.status(memory)["attempts_left"] == remaining
    assert submit(memory, new["code"]) is False
    assert snapshot(memory) == (0, None)
    third = begin(memory, target)
    assert submit(memory, third["code"], mid="success")
    revoked = identity.revoke(memory, identity.status(memory)["revision"])
    assert not revoked["thread_id"] and snapshot(memory) == (2, None)
    fourth = begin(memory, target)
    assert submit(memory, fourth["code"], mid="success") is False
    assert submit(memory, third["code"]) is False
    assert submit(memory, fourth["code"])
    assert snapshot(memory) == (3, target)


def test_expiry_clock_and_restart(memory, monkeypatch):
    target = private(memory)["thread_id"]
    now = [1_800_000_000.75]
    monkeypatch.setattr(identity, "time", lambda: now[0])
    state = begin(memory, target)
    assert datetime.fromisoformat(state["expires_at"]).timestamp() == now[0] + 300
    now[0] += 300
    assert not identity.status(memory)["pending_thread_id"]
    assert submit(memory, state["code"]) is False
    now[0] -= 10
    assert submit(memory, state["code"]) is False
    now[0] += 10
    replacement = begin(memory, target)
    now[0] -= 5
    assert submit(memory, replacement["code"]) is False
    now[0] += 6
    reopened = Memory(memory.path)
    with reopened._db(write=True) as conn:
        identity.schema(conn)
    assert submit(reopened, replacement["code"])
    assert snapshot(memory) == (1, target)


def test_replacement_retains_old_identity_until_proven_and_cancels_pending(memory):
    a = private(memory)
    b = private(memory, B)
    other = web(memory)
    assert submit(memory, begin(memory, a["thread_id"])["code"])
    first = snapshot(memory)
    pending = begin(memory, b["thread_id"])
    assert pending["thread_id"] == first[1] and snapshot(memory) == first
    assert submit(memory, pending["code"], A) is False
    assert submit(memory, pending["code"], B)
    store = Conversations(memory)
    assert not store.current_qq_reply(a) and store.current_qq_reply(b)
    assert snapshot(memory) == (2, b["thread_id"])
    assert private(memory, A)["thread_id"] == a["thread_id"]
    pending = begin(memory, a["thread_id"])
    identity.revoke(memory, pending["revision"])
    assert submit(memory, pending["code"]) is False
    assert snapshot(memory) == (3, None)
    assert not store.current_qq_reply(b)
    assert store.context(other["thread_id"])[0]["id"] == other["id"]
    assert len(store.get(a["thread_id"])["turns"]) == 2


@pytest.mark.parametrize("action", ["revoke", "forget", "switch"])
def test_only_related_history_is_invalidated_including_indirect_replies(memory, action):
    owner = private(memory, remember=True)
    tid = owner["thread_id"]
    record = memory.get(owner["memory_id"])
    refs = {record["id"]: record["updated_at"]}
    unrelated = web(memory)
    start = web(memory)
    thread = start["thread_id"]
    web(memory, thread, refs)
    web(memory, thread)
    store = Conversations(memory)
    assert len(store.context(thread)) == 3
    assert submit(memory, begin(memory, tid)["code"])
    assert [r["id"] for r in store.context(thread)] == [start["id"]]
    recent = web(memory, thread, refs)
    web(memory, thread)
    peer_start = private(memory, B)
    cited = private(memory, B, refs=refs)
    dependent = private(memory, B)
    assert store.current_qq_reply(cited) and store.current_qq_reply(dependent)
    if action == "revoke":
        identity.revoke(memory, identity.status(memory)["revision"])
    elif action == "forget":
        store.forget(tid, confirm=True)
    else:
        assert submit(memory, begin(memory, cited["thread_id"])["code"], B)
    assert snapshot(memory)[0] == 2
    assert [r["id"] for r in store.context(thread)] == [start["id"]]
    assert len(store.get(thread)["turns"]) == 5
    assert store.get(thread)["turns"][3]["id"] == recent["id"]
    assert store.current_qq_reply(peer_start)
    assert not store.current_qq_reply(cited)
    assert not store.current_qq_reply(dependent)
    assert store.context(unrelated["thread_id"])[0]["id"] == unrelated["id"]
    if action != "forget":
        assert memory.get(owner["memory_id"]) == record
    with memory._db() as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_forgetting_routes_does_not_rebind_a_new_thread_for_the_same_peer(memory):
    a = private(memory)["thread_id"]
    b = private(memory, B)["thread_id"]
    assert submit(memory, begin(memory, a)["code"])
    pending = begin(memory, b)["code"]
    store = Conversations(memory)
    store.forget(b, confirm=True)
    assert snapshot(memory) == (1, a)
    assert private(memory, B)["thread_id"] != b
    assert submit(memory, pending, B) is False
    assert identity.status(memory)["pending_thread_id"] is None
    store.forget(a, confirm=True)
    assert private(memory)["thread_id"] != a
    assert snapshot(memory) == (2, None)


def test_failover_lease_loss_rolls_back_acceptance_and_invalidation(memory, monkeypatch):
    target = private(memory)["thread_id"]
    code = begin(memory, target)["code"]
    event = message(A, code)
    calls = []

    def lose_lease():
        if calls:
            raise sqlite3.OperationalError("write_lease_expired")
        calls.append(1)

    with monkeypatch.context() as patch:
        patch.setattr(ha_guard, "allow_write", lose_lease)
        with pytest.raises(sqlite3.OperationalError, match="write_lease_expired"):
            identity.consume(memory, *event, stamp=identity.time())
    assert snapshot(memory) == (0, None)
    assert identity.consume(memory, *event, stamp=identity.time())


def test_concurrent_begin_and_consume_only_one_winner(memory):
    target = private(memory)["thread_id"]

    def compete(_):
        try:
            return identity.begin(memory, target, 0)["code"]
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(filter(None, pool.map(compete, range(6))))
        assert len(codes) == 1
        outcomes = list(pool.map(lambda _: submit(memory, codes[0]), range(6)))
    assert outcomes.count(True) == 1 and outcomes.count(False) == 5
    assert snapshot(memory) == (1, target)


def test_existing_turn_is_reclassified_without_rewriting_it_and_aba_is_rejected(memory):
    origin = private(memory, remember=True)
    tid = origin["thread_id"]
    record = memory.get(origin["memory_id"])
    other = private(memory, B, remember=True)
    second = memory.get(other["memory_id"])

    def evidence(row):
        records, version = recall(memory, "向日葵摄影项目", roots=[row])
        assert len(records) == 1
        assert records[0]["内容"] == origin["user"]
        assert tid not in str(records) and other["thread_id"] not in str(records)
        return records[0]["来源"], version.identity

    unconfirmed, original = evidence(record)
    assert "身份未确认" in unconfirmed and original == (0, None)
    assert submit(memory, begin(memory, tid)["code"])
    first, old = evidence(record)
    assert "本人已确认" in first
    assert evidence(second)[0] == unconfirmed
    identity.revoke(memory, identity.status(memory)["revision"])
    assert evidence(record)[0] == unconfirmed
    assert submit(memory, begin(memory, tid)["code"])
    assert snapshot(memory) == (3, tid) and old == (1, tid)
    assert memory.get(origin["memory_id"]) == record
    with pytest.raises(ValueError):
        Conversations(memory).append(
            None, "待提交问题", "上一轮身份的答复", "fake", uuid4().hex, False, expected_identity=old
        )
    assert len(Conversations(memory).threads()) == 2


def test_feedback_only_citations_cannot_outlive_attribution(memory):
    source = private(memory, remember=True)
    assert submit(memory, begin(memory, source["thread_id"])["code"])
    outcome = memory.outcome(source["memory_id"], "准备工作已完成。", "supports")
    cited = web(memory, refs={outcome["id"]: outcome["updated_at"]})
    web(memory, cited["thread_id"])
    identity.revoke(memory, identity.status(memory)["revision"])
    assert not Conversations(memory).context(cited["thread_id"])
    assert len(Conversations(memory).get(cited["thread_id"])["turns"]) == 2


class NoCalls:
    local = False
    name = "offline"

    def complete(self, *_args, **_kwargs):
        pytest.fail("proof reached the model")

    def reply_to(self, *_args, **_kwargs):
        pytest.fail("the identity handshake sent an outbound message")


def test_proof_never_enters_chat_summary_or_memory_even_as_an_accidental_paste(memory):

    chat = Chat(memory, NoCalls())
    target = private(memory)["thread_id"]
    code = begin(memory, target)["code"]
    note = memory.capture("我的蓝色标签")
    for text in (code, "请记得 " + code, code[:-10], code[12:], code.replace("-", "\u2060‐")):
        assert sensitive(text)
        with pytest.raises(ValueError):
            chat.send(text, uuid4().hex)
        with pytest.raises(ValueError):
            chat.send_qq(*message(A, text))
        with pytest.raises(ValueError):
            chat.ingest(text, uuid4().hex)
        with pytest.raises(ValueError):
            memory.capture(text)
        with pytest.raises(ValueError):
            memory.capture("普通内容", source=text)
        with pytest.raises(ValueError):
            memory.revise(note["id"], text)
        with pytest.raises(ValueError):
            memory.outcome(note["id"], text, "uncertain")
    assert memory.count() == 1
    assert chat.store.claim() is None
    assert len(chat.store.threads()) == 1
    assert identity.status(memory)["attempts_left"] == 5


def test_loopback_challenge_to_official_private_event_no_outbound_activity(memory, caplog):
    route = private(memory)
    tid = route["thread_id"]
    bot = Bot(APP, "fake-credential-for-synthetic-tests", mode="open")
    service = QQService(settings=SimpleNamespace(load=lambda: bot))
    service.bot = bot
    service.client = NoCalls()
    service.chat = Chat(memory, NoCalls())
    service.ready("离线合成机器人")
    # Exercise the real ASGI and gateway handlers, with no server, socket,
    # application lifespan, background worker or external credentials.
    app = create_app(memory, NoCalls(), qq=service)

    async def dispatch(code, peer=A, expected=True, **extra):
        service.receive(
            {
                "op": 0,
                "t": "C2C_MESSAGE_CREATE",
                "app_id": APP,
                "d": {
                    "author": {"user_openid": peer},
                    "id": uuid4().hex,
                    "timestamp": iso(),
                    "content": code,
                    "message_type": 0,
                    **extra,
                },
            }
        )
        if not expected:
            assert service.queue.empty()
            return
        incoming = service.queue.get_nowait()
        await service.handle(incoming)
        service.queue.task_done()

    async def run():
        service.queue = asyncio.Queue()
        path = "/api/companion/identity"
        body = {"thread_id": tid, "revision": 0}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18428", trust_env=False
        ) as client:
            blocked = await client.post(
                path + "/begin", json=body, headers={"Origin": "https://invalid.example"}
            )
            assert blocked.status_code == 403
            assert (await client.post(path + "/begin", json={**body, "owner": A})).status_code == 422
            issued = await client.post(path + "/begin", json=body)
            assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store"
            code = issued.json()["code"]
            assert (await client.post(path + "/begin", json=body)).status_code == 409
            assert (await client.post(path + "/consume", json={"code": code})).status_code == 404
            await dispatch(code, expected=False, group_id="synthetic-group")
            await dispatch(code, expected=False, attachments=[{"url": "synthetic"}])
            await dispatch(code, peer=B)
            assert (await client.get(path)).json()["attempts_left"] == 5
            await dispatch("引用：" + code)
            assert (await client.get(path)).json()["attempts_left"] == 4
            await dispatch(code)
            await dispatch(code)
            current = await client.get(path)
            assert current.json()["thread_id"] == tid
            assert service.can_reach(tid)
            assert service.settings.load().mode == "open" and service.settings.load().owner is None
            assert not service.replied
            assert not service.chat.store.claim()
            assert service.chat.store.get(tid)["turns"] == [route]
            assert memory.count() == 0
            for hidden in (code, A, B, APP):
                assert hidden not in current.text + str(service.status()) + caplog.text
            revoked = await client.post(path + "/revoke", json={"revision": current.json()["revision"]})
            assert revoked.status_code == 200 and not revoked.json()["thread_id"]
            await dispatch(code)
            assert not (await client.get(path)).json()["thread_id"]

    asyncio.run(run())
