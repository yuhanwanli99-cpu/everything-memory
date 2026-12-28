"""No QQ network calls. All IDs, keys, and messages are synthetic."""

import argparse
import json
import secrets
import time
from contextlib import nullcontext
from threading import Event

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient

import qq_webhook
from everything.memory import Memory
from examples import verify_qq
from qq_webhook import ACK, LIMIT, Inbox, create_callback, deliver

OWNER = "user_abc"
APP_ID = "123456789"
HEADERS = {"x-bot-appid": APP_ID, "content-type": "application/json"}


def event():
    return {
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "d": {
            "id": "test-001",
            "message_type": 0,
            "author": {"user_openid": OWNER},
            "content": "我周日要去松林步道拍照。",
            "message_scene": {"ext": {"msg_idx": 7, "private": "discard-meta"}},
        },
    }


def signed(body, key, delta=0):
    stamp = str(int(time.time()) + delta)
    return {
        **HEADERS,
        "x-signature-timestamp": stamp,
        "x-signature-ed25519": key.sign(stamp.encode() + body).hex(),
    }


@pytest.fixture
def harness(tmp_path):
    path = tmp_path / "test.sqlite3"
    Memory(path)
    secret = secrets.token_hex(8)
    key = Ed25519PrivateKey.from_private_bytes((secret * 2).encode())
    app = create_callback(APP_ID, OWNER, secret, path, worker=False)
    with TestClient(app) as web:
        yield web, key, app.state.inbox, path


def test_challenge_signs_only_handshake_without_record(harness):
    web, key, inbox, _ = harness
    data = {"event_ts": str(int(time.time())), "plain_token": "demoChallengeToken"}
    res = web.post("/qq/events", headers=HEADERS, json={"op": 13, "d": data})
    assert res.status_code == 200
    assert res.json()["plain_token"] == data["plain_token"]
    key.public_key().verify(
        bytes.fromhex(res.json()["signature"]), (data["event_ts"] + data["plain_token"]).encode()
    )
    data["plain_token"] = '{"op":0}'
    assert web.post("/qq/events", headers=HEADERS, json={"op": 13, "d": data}).status_code == 400
    assert not inbox.next()


def test_verify_before_enqueue(harness):
    web, key, inbox, _ = harness
    raw = json.dumps(event(), ensure_ascii=False).encode()
    h = signed(raw, key)
    for headers, body in [
        (HEADERS, raw),
        ({**h, "x-bot-appid": "1"}, raw),
        (signed(raw, key, -301), raw),
        (signed(raw, key, 305), raw),
        (signed(raw, Ed25519PrivateKey.generate()), raw),
        (h, raw + b" "),
        ({**h, "x-signature-ed25519": "00"}, raw),
    ]:
        assert web.post("/qq/events", headers=headers, content=body).status_code == 403
    assert web.post("/qq/events", headers=HEADERS, content=b"x" * (LIMIT + 1)).status_code == 413
    assert web.post("/qq/events", headers=HEADERS, content=b"bad").status_code == 400
    forged = {**event(), "gateway_verified": True, "app_id": APP_ID}
    assert web.post("/qq/events", headers=HEADERS, json=forged).status_code == 403
    assert not inbox.next()


def test_only_owner_text_deduplicated_and_recoverable(harness):
    web, key, inbox, db = harness
    ev = event()

    def post(e):
        raw = json.dumps(e, ensure_ascii=False, indent=1).encode()
        result = web.post("/qq/events", headers=signed(raw, key), content=raw)
        assert result.json() == ACK

    for changed in [
        {"author": {"user_openid": "somebody"}},
        {"message_type": 104},
        {"content": "验证码 000000"},
    ]:
        post({**ev, "d": {**ev["d"], **changed}})
    post({**ev, "t": "GROUP_AT_MESSAGE_CREATE"})
    assert not inbox.next()
    post(ev)
    post(ev)
    pending = Inbox(inbox.path).next()
    assert pending[1] == ev["d"]["content"]
    assert all(field not in str(pending) for field in (OWNER, APP_ID, "discard-meta"))

    def unavailable(request):
        assert request.method == "GET" and request.url.path == "/api/status"
        return httpx.Response(
            200,
            json={
                "app": "everything-memory",
                "demo": False,
                "db": str(db),
                "chat": {"ready": True, "local": False, "summary_ready": False},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(unavailable), base_url="http://127.0.0.1") as client:
        assert not deliver(client, db, {}, inbox)
    assert inbox.next() == pending

    def local(request):
        assert request.url.host == "127.0.0.1"
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "app": "everything-memory",
                    "demo": False,
                    "db": str(db),
                    "chat": {
                        "ready": False,
                        "summary_ready": True,
                        "summary_local": True,
                        "summary_model": "test-local",
                    },
                },
            )
        assert request.url.path == "/api/ingest"
        sent = json.loads(request.content)
        assert sent["message"] == pending[1] and sent["remember"] and sent["request_id"] == pending[2]
        return httpx.Response(
            200,
            json={
                "thread_id": "thread",
                "request_id": pending[2],
                "user": pending[1],
                "assistant": "已接收这条消息，仅在本机整理。",
                "model": "本地收件",
                "summary_status": "pending",
            },
        )

    threads = {}
    with httpx.Client(transport=httpx.MockTransport(local), base_url="http://127.0.0.1") as client:
        assert deliver(client, db, threads, inbox)
    assert threads == {pending[0]: "thread"} and not inbox.next()


def test_refuses_remote_backend(harness):
    with pytest.raises(ValueError):
        create_callback(APP_ID, OWNER, "", harness[3])
    with pytest.raises(argparse.ArgumentTypeError) as exc:
        create_callback(APP_ID, OWNER, secrets.token_hex(16), harness[3], url="https://example.org")
    assert "本机" in str(exc.value)


def test_background_delivery_wakes_and_does_not_return_model_output(tmp_path, monkeypatch):
    db = tmp_path / "test.sqlite3"
    Memory(db)
    delivered = Event()
    secret = secrets.token_hex(16)
    key = Ed25519PrivateKey.from_private_bytes(secret.encode("ascii"))

    def local_ingest(web, path, threads, message):
        assert path == db and message[1] == event()["d"]["content"]
        delivered.set()
        return {"status": "ok", "summary_status": "pending"}

    monkeypatch.setattr(qq_webhook, "ingest", local_ingest)
    app = create_callback(APP_ID, OWNER, secret, db)
    with TestClient(app) as web:
        body = json.dumps(event()).encode()
        reply = web.post("/qq/events", headers=signed(body, key), content=body)
        assert reply.json() == ACK
        assert delivered.wait(5)
    assert not app.state.inbox.next()


def test_signed_callback_reaches_read_only_mcp_without_an_interactive_reply(tmp_path, monkeypatch):
    calls = []

    class SummaryOnly:
        name = "synthetic-summary"

        def status(self):
            return {"ready": True, "model": self.name, "local": True, "provider": "test"}

        def complete(self, messages, *, schema, **kwargs):
            assert schema and verify_qq.SENTENCE in messages[-1]["content"]
            calls.append(messages)
            return json.dumps({"kind": "plan", "summary": "松针书架计划每周六读三十页书。"})

    # Use the same signed callback and independent stdio reader as the manual smoke test.
    # Disable both live generation and vector models for the automated test.
    stdio = verify_qq.client
    monkeypatch.setattr(verify_qq, "open_memory", Memory)
    monkeypatch.setattr(verify_qq, "local_chat", lambda: nullcontext(SummaryOnly()))
    monkeypatch.setattr(verify_qq, "client", lambda db, *flags: stdio(db, *flags, "--no-vector"))
    monkeypatch.setattr(verify_qq.Model, "complete", lambda *a, **kw: pytest.fail("unexpected chat"))
    db = tmp_path / "signed-qq.sqlite3"
    verify_qq.test_flow(db)
    assert len(calls) == Memory(db).count() == 1
