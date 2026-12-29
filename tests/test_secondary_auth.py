"""Exercise the local secondary bridge and owner UI with synthetic requests only."""

import hmac
import json
import time

import pytest
from starlette.testclient import TestClient

from everything import ha_guard, secondary_auth
from everything.memory import Memory
from everything.webapp import create_app

KEY = bytes(range(32))
ACCOUNT, PEER = "a" * 64, "b" * 64
CONTROL = "/api/secondary"
CHAT = CONTROL + "/chat"
DELIVERY = CONTROL + "/delivery"
GUEST = "一条合成的访客请求。"
OWNER = "周六我准备去郊外骑车。"


class FakeChat:
    local = False
    name = "fake-chat"

    def __init__(self):
        self.calls = []

    def complete(self, messages, *, session_id):
        self.calls.append((messages, session_id))
        return "测试回复"


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    config = tmp_path / "synthetic.json"
    config.write_text(
        json.dumps({"key": KEY.hex(), "groups": 2, "owner_tail": "1234"}), encoding="utf-8"
    )
    monkeypatch.setattr(secondary_auth, "_CONFIG", config)
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    memory = Memory(tmp_path / "synthetic.sqlite3")
    fake = FakeChat()
    with TestClient(create_app(memory, fake), base_url="http://127.0.0.1:18428") as client:
        yield client, fake


def signed(index=1, *, key=KEY, age=0, **changes):
    body = {
        "mode": "candidate",
        "account": ACCOUNT,
        "peer": PEER,
        "event_id": f"{index:064x}",
        "text": GUEST,
        **changes,
    }
    return signed_json(body, key=key, age=age)


def signed_json(body, *, key=KEY, age=0):
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    stamp = str(int(time.time()) - age)
    tag = hmac.digest(key, stamp.encode() + b"\n" + payload, "sha256").hex()
    return {
        "content": payload,
        "headers": {"content-type": "application/json", "x-eqq-time": stamp, "x-eqq-signature": tag},
    }


def test_only_current_signatures_over_exact_payload_are_accepted(bridge):
    client, fake = bridge
    assert client.post(CHAT, json={}).status_code == 403
    for request in (signed(key=KEY[::-1]), signed(age=60), signed(age=-60)):
        assert client.post(CHAT, **request).status_code == 403
    altered = signed()
    altered["content"] += b" "
    assert client.post(CHAT, **altered).status_code == 403
    assert not fake.calls
    assert not client.get(CONTROL).json()["pending"]
    request = signed(mode="friend")
    assert client.post(CHAT, **request).json() == {"reply": "测试回复"}
    assert client.post(CHAT, **request).json() == {"reply": ""}
    assert client.post(CHAT, **signed(age=1, mode="friend")).json() == {"reply": ""}
    assert len(fake.calls) == 1 and not client.get("/api/chats").json()["items"]


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "owner"},
        {"mode": "candidate", "extra": "owner"},
        {"mode": "candidate", "peer": "not-a-peer"},
        {"mode": "candidate", "text": "密码=fake-example-only"},
    ],
)
def test_signed_request_cannot_select_owner_or_seed_bad_candidate(bridge, changes):
    client, fake = bridge
    assert client.post(CHAT, **signed(**changes)).status_code == 400
    state = client.get(CONTROL).json()
    assert not state["pending"] and not state["paired"] and not fake.calls


def test_candidate_requires_local_approval_and_revoke_restores_guest_access(bridge):
    client, fake = bridge
    initial = client.get(CONTROL).json()
    assert initial["available"] and initial["groups"] == 2 and initial["owner_tail"] == "1234"
    assert not initial["pending"] and not initial["paired"]
    guest = signed()
    assert client.post(CHAT, **guest).json() == {"reply": "测试回复"}
    assert not client.get("/api/chats").json()["items"]
    pending = client.get(CONTROL).json()
    assert pending["pending"] and not pending["paired"]
    assert all(secret not in str(pending) for secret in (ACCOUNT, PEER, KEY.hex(), GUEST))
    command = {"action": "approve", "candidate": pending["candidate"], "confirm": True}
    assert (
        client.post(CONTROL, headers={"origin": "https://example.invalid"}, json=command).status_code
        == 403
    )
    assert client.post(CONTROL, json={**command, "confirm": False}).status_code == 400
    assert client.post(CONTROL, json={**command, "candidate": "stale"}).status_code == 409
    approved = client.post(CONTROL, json=command).json()
    assert approved["paired"] and not approved["pending"] and not approved["candidate"]
    assert client.post(CHAT, **guest).json() == {"reply": ""}
    assert client.post(CHAT, **signed(2, mode="owner")).status_code == 400
    for request in (signed(3, peer="c" * 64), signed(4, account="d" * 64), signed(5, mode="friend")):
        assert client.post(CHAT, **request).json() == {"reply": "测试回复"}
    assert not client.get("/api/chats").json()["items"]
    owner = signed(6, text=OWNER)
    assert client.post(CHAT, **owner).json() == {"reply": "测试回复"}
    assert client.post(CHAT, **owner).json() == {"reply": ""}
    (thread,) = client.get("/api/chats").json()["items"]
    (turn,) = client.get("/api/chats/" + thread["id"]).json()["turns"]
    assert thread["channel"] == turn["channel"] == "secondary"
    assert turn["user"] == OWNER and turn["summary_status"] == "pending"
    assert GUEST not in repr(fake.calls[-1])
    before = len(fake.calls)
    web = {"message": OWNER, "request_id": "web", "use_go": True}
    assert client.post("/api/chat", json={**web, "thread_id": thread["id"]}).status_code == 400
    assert client.post("/api/chat", json={**web, "request_id": turn["request_id"]}).status_code == 400
    assert client.post("/api/chat", json={**web, "channel": "secondary"}).status_code == 422
    assert len(fake.calls) == before
    revoked = client.post(CONTROL, json={"action": "revoke", "confirm": True}).json()
    assert not revoked["paired"] and not revoked["pending"]
    assert client.post(CHAT, **owner).json() == {"reply": ""}
    assert not client.get(CONTROL).json()["pending"]
    assert client.post(CHAT, **signed(7)).json() == {"reply": "测试回复"}
    assert OWNER not in repr(fake.calls[-1])
    assert client.get("/api/chats").json()["items"] == [thread]
    pending_again = client.get(CONTROL).json()
    assert pending_again["pending"] and pending_again["candidate"] != pending["candidate"]
    assert client.post(CONTROL, json=command).status_code == 409


def test_paused_group_cannot_trigger_model(bridge):
    client, fake = bridge
    source = {
        "account": ACCOUNT,
        "group": PEER,
        "speaker": "c" * 64,
        "event_id": "d" * 64,
        "text": "这是群聊的原始话题，仅作收件测试。",
    }
    assert client.post("/api/longhun/ingest", json=source).is_success
    command = {"action": "switch", "account": ACCOUNT, "group": PEER, "enabled": False}
    assert client.post("/api/layers", json=command).is_success
    assert client.post(CHAT, **signed(mode="group")).json() == {"reply": ""}
    assert not fake.calls
    assert client.post("/api/layers", json={**command, "enabled": True}).is_success
    assert client.post(CHAT, **signed(2, mode="group")).json() == {"reply": "测试回复"}
    assert len(fake.calls) == 1 and source["text"] not in repr(fake.calls)
    assert not client.get("/api/chats").json()["items"]
    original = fake.complete

    def pause_while_generating(*args, **kwargs):
        assert client.post("/api/layers", json=command).is_success
        return original(*args, **kwargs)

    fake.complete = pause_while_generating
    assert client.post(CHAT, **signed(3, mode="group")).json() == {"reply": ""}


@pytest.mark.parametrize(("key", "tail"), [(KEY[::-1], "1234"), (KEY, "5678")])
def test_rotated_configuration_requires_a_new_local_confirmation(bridge, key, tail):
    client, fake = bridge
    assert client.post(CHAT, **signed()).is_success
    pending = client.get(CONTROL).json()
    command = {"action": "approve", "candidate": pending["candidate"], "confirm": True}
    assert client.post(CONTROL, json=command).json()["paired"]
    secondary_auth._CONFIG.write_text(
        json.dumps({"key": key.hex(), "groups": 2, "owner_tail": tail}), encoding="utf-8"
    )
    rotated = client.get(CONTROL).json()
    assert rotated["available"] and not rotated["paired"] and not rotated["pending"]
    if key != KEY:
        assert client.post(CHAT, **signed(2)).status_code == 403
    assert client.post(CHAT, **signed(2, key=key)).json() == {"reply": "测试回复"}
    assert not client.get("/api/chats").json()["items"] and len(fake.calls) == 2
    replacement = client.get(CONTROL).json()
    assert replacement["pending"] and replacement["candidate"] != pending["candidate"]
    assert client.post(CONTROL, json=command).status_code == 409


@pytest.mark.parametrize("content", [None, "bad json", '{"key":"00","groups":0,"owner_tail":"1234"}'])
def test_absent_or_invalid_temporary_config_fails_closed(bridge, content):
    client, fake = bridge
    if content is None:
        secondary_auth._CONFIG.unlink()
    else:
        secondary_auth._CONFIG.write_text(content, encoding="utf-8")
    assert not client.get(CONTROL).json()["available"]
    assert client.post(CHAT, **signed()).status_code == 403
    assert client.post(CONTROL, json={"action": "revoke", "confirm": True}).status_code == 400
    assert not fake.calls


def approve(client, index=1):
    first = client.post(CHAT, **signed(index))
    assert first.json() == {"reply": "测试回复"} and "X-Eqq-Delivery" not in first.headers
    candidate = client.get(CONTROL).json()["candidate"]
    command = {"action": "approve", "confirm": True, "candidate": candidate}
    assert client.post(CONTROL, json=command).json()["paired"]
    return candidate


def revoke(client):
    assert not client.post(CONTROL, json={"action": "revoke", "confirm": True}).json()["paired"]


@pytest.mark.parametrize("replace", [False, True])
def test_owner_revocation_while_waiting_for_replica_withholds_previous_reply(
    bridge, monkeypatch, replace
):
    client, _ = bridge
    candidate = approve(client)

    def during_replication():
        # The owner turn has committed. The HTTP reply is still held by the replica wait.
        assert len(client.get("/api/chats").json()["items"]) == 1
        with monkeypatch.context() as local:
            local.setattr(ha_guard, "primary", lambda: False)
            revoke(client)
            if replace:
                assert approve(client, 3) != candidate
        return True

    monkeypatch.setattr(ha_guard, "primary", lambda: True)
    monkeypatch.setattr(ha_guard, "permitted", lambda margin=0: True)
    monkeypatch.setattr(ha_guard, "confirmed", during_replication)
    result = client.post(CHAT, **signed(2, text=OWNER))
    assert result.status_code == 200 and result.json() == {"reply": ""}
    assert "X-Eqq-Delivery" not in result.headers


def test_owner_revocation_during_inference_cancels_the_reservation(bridge):
    client, fake = bridge
    approve(client)

    def cancel(*args, **kwargs):
        revoke(client)
        return "旧答复"

    fake.complete = cancel
    assert client.post(CHAT, **signed(2, text=OWNER)).json() == {"reply": ""}
    assert not client.get(CONTROL).json()["paired"]
    assert not client.get("/api/chats").json()["items"]


def test_pending_warning_only_for_current_owner_even_at_utf16_limit(bridge, monkeypatch):
    client, fake = bridge
    monkeypatch.setattr(ha_guard, "primary", lambda: True)
    monkeypatch.setattr(ha_guard, "permitted", lambda margin=0: True)
    monkeypatch.setattr(ha_guard, "confirmed", lambda: False)
    approve(client)
    for i, other in enumerate(({"mode": "friend"}, {"mode": "group"}, {"peer": "c" * 64}), 2):
        response = client.post(CHAT, **signed(i, **other))
        assert response.json() == {"reply": "测试回复"}
        assert response.headers["X-Everything-Replica"] == "pending"
        assert "X-Eqq-Delivery" not in response.headers
    fake.complete = lambda *a, **kw: "😀" * 750
    response = client.post(CHAT, **signed(5, text=OWNER))
    assert response.headers["X-Everything-Replica"] == "pending"
    answer = response.json()["reply"]
    assert answer.startswith("【本条异地同步暂未确认】\n😀") and answer.endswith("…")
    assert len(answer.encode("utf-16-le")) <= 3000
    assert client.post(CHAT, **signed(5, text=OWNER)).json() == {"reply": ""}
    monkeypatch.setattr(ha_guard, "confirmed", lambda: True)
    assert client.post(CHAT, **signed(6, text=OWNER)).json() == {"reply": "😀" * 750}


def test_delivery_recheck_only_valid_for_same_event_and_same_approval(bridge, monkeypatch):
    client, fake = bridge
    first = approve(client)
    response = client.post(CHAT, **signed(2, text=OWNER))
    ticket = response.headers["X-Eqq-Delivery"]
    assert first not in ticket and ticket not in response.text
    check = {"account": ACCOUNT, "peer": PEER, "event_id": f"{2:064x}", "delivery": ticket}
    assert client.post(DELIVERY, json=check).status_code == 403
    assert client.post(DELIVERY, **signed_json({**check, "text": OWNER})).status_code == 400
    assert client.post(DELIVERY, **signed_json(check, age=60)).status_code == 403

    def current(**changes):
        return client.post(DELIVERY, **signed_json({**check, **changes})).json()["current"]

    with monkeypatch.context() as patch:
        patch.setattr(ha_guard, "primary", lambda: True)
        patch.setattr(ha_guard, "permitted", lambda margin=0: True)
        patch.setattr(ha_guard, "confirmed", lambda: pytest.fail("read-only confirmation must not wait"))
        assert current()
        patch.setattr(ha_guard, "permitted", lambda margin=0: False)
        assert not current()
    assert not current(peer="c" * 64) and not current(delivery="c" * 64)
    assert client.post(CHAT, **signed(3, text=OWNER)).json() == {"reply": "测试回复"}
    assert not current(event_id=f"{3:064x}")
    revoke(client)
    assert not current()
    assert approve(client, 4) != first and not current()
    assert len(fake.calls) == 4
