"""Signed, isolated historical delivery from QQ through the web API. No real accounts."""

import asyncio
import hmac
import json
import runpy
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from everything import group_summary, history_sync, secondary_auth, topics
from everything.generator import Model
from everything.memory import Memory
from everything.webapp import create_app

ROOT = Path(__file__).resolve().parents[1]
B = runpy.run_path(str(ROOT / "integrations/server-qq/bridge.py"))
KEY = bytes(range(32))
ACCOUNT = "u_ExampleUser"
GROUP = "1234567"
OTHER = "6543210"
STAMP = 1678901234
PATH = "/api/secondary/history"


def item(index=1):
    return {
        "account": ACCOUNT,
        "group": GROUP,
        "speaker": "u_FakeContact",
        "event_id": str(10**18 + index),
        "seq": str(900 + index),
        "time": STAMP + index,
        "text": "林间活动的分工在周六确认。",
    }


def call(client, body, key=KEY):
    raw = json.dumps(body, ensure_ascii=False).encode()
    stamp = str(int(time.time()))
    signature = hmac.digest(key, stamp.encode() + b"\n" + raw, "sha256").hex()
    return client.post(
        PATH,
        content=raw,
        headers={"Content-Type": "application/json", "X-Eqq-Time": stamp, "X-Eqq-Signature": signature},
    )


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    assert len(KEY) == 32
    path = tmp_path / "app.json"
    path.write_text(json.dumps({"key": KEY.hex(), "groups": 1, "owner_tail": "1234"}))
    monkeypatch.setattr(secondary_auth, "_CONFIG", path)
    memory = Memory(tmp_path / "private.db")
    web = TestClient(create_app(memory, Model("", "")), base_url="http://127.0.0.1")

    def start():
        bridge = B["Bridge"](storage=tmp_path, runtime=tmp_path)
        bridge.chat_config = (KEY, "123456", set())
        bridge.archive.post = lambda data, key: call(web, data, key).json()
        assert bridge.receive({"kind": "state", "client": "ready", "uid": ACCOUNT})["ok"]
        return bridge

    return start, web, memory


def send(bridge, action, **kwargs):
    return asyncio.run(
        bridge.archive.handle({"kind": "history", "action": action, "account": ACCOUNT, **kwargs})
    )


def page(bridge, items, before="0", cursor="100", group=GROUP, run=1):
    return send(
        bridge,
        "page",
        before=before,
        cursor=cursor,
        group=group,
        run_id=run,
        scanned=len(items),
        items=items,
        done=cursor is None,
    )


def test_scope_and_resume(fixture):
    start, web, m = fixture
    b = start()
    assert not page(b, [item()])["ok"]
    assert send(b, "begin", groups=[GROUP, OTHER])["jobs"] == [[0, "0"], [1, "0"]]
    assert not page(b, [item()], group=OTHER)["ok"]
    assert not page(b, [{**item(), "mention": True}])["ok"]
    assert not page(b, [item()], cursor="0")["ok"]
    assert page(b, [item(), item(), {**item(2), "text": "密码是这个"}])["ok"]
    assert not page(b, [item()])["ok"]
    assert page(b, [], group=OTHER, cursor=None)["ok"]
    persisted = b.archive.path.read_text()
    for field in [ACCOUNT, GROUP, OTHER, item()["speaker"], item()["text"]]:
        assert field not in persisted
    b = start()
    assert send(b, "begin", groups=[OTHER, GROUP])["jobs"] == [[1, "100"]]
    assert page(b, [item(3)], before="100", cursor=None)["ok"]
    p = web.get("/api/history").json()
    assert p["phase"] == "complete" and p["finished"] == 2 and p["scanned"] == 4
    assert p["accepted"] == 2 and p["duplicate"] == 1 and p["filtered"] == 1
    assert p["history_originals"] == 2 and p["history_waiting"] == 2
    rows = topics.originals(m)["items"]
    assert all(r["history"] and r["original_at"].startswith("2023-") for r in rows)
    scoped = web.get(f"/api/topics/originals/by-source/{rows[0]['id']}").json()
    assert [s["id"] for s in scoped["items"]] == [r["id"] for r in rows]
    assert [s["original_at"] for s in scoped["items"]] == [r["original_at"] for r in rows]
    assert all(s["history"] and s["full"] for s in scoped["items"])
    assert not web.get("/api/chats").json()["items"]
    assert not m.count()
    assert b.counts["chat_requests"] == b.counts["accepted"] == 0
    with m._db() as db:
        assert db.execute("SELECT count(*) FROM secondary_dispatch").fetchone()[0] == 0


def test_live_dedup_erasure_and_rescan(fixture):
    start, web, m = fixture
    b = start()
    live = {k: v for k, v in item().items() if k != "seq"}
    live["time"] = int(time.time())
    data = B["normalize_native"](
        live, account_id=ACCOUNT, key=b.key, allowed_groups=None, now=time.time()
    )
    assert group_summary.ingest(m, data)["status"] == "pending"
    send(b, "begin", groups=[GROUP])
    page(b, [item()], cursor=None)
    assert web.get("/api/history").json()["duplicate"] == 1
    rid = topics.originals(m)["items"][0]["id"]
    path = f"/api/topics/originals/by-source/{rid}"
    assert len(web.get(path).json()["items"]) == 1
    assert web.post(
        "/api/topics", json={"action": "forget_source", "id": rid, "confirm": True}
    ).is_success

    def op(action, run_id):
        return web.post("/api/history", json={"action": action, "run_id": run_id, "confirm": True})

    assert op("rescan", 1).json()["run_id"] == 2
    assert op("pause", 1).status_code == 409
    assert send(b, "begin", groups=[GROUP])["jobs"] == [[0, "0"]]
    assert not page(b, [item()], run=1)["ok"]
    assert not op("pause", 2).json()["enabled"]
    assert page(b, [item()], run=2)["stop"]
    assert op("resume", 2).json()["enabled"]
    assert page(b, [item()], cursor=None, run=2)["ok"]
    assert web.get("/api/history").json()["forgotten"] == 1 and not topics.originals(m)["items"]
    assert web.get(path).status_code == 404


def test_auth_and_storage_holds(fixture, monkeypatch):
    start, web, m = fixture
    b = start()
    assert call(web, {"mode": "poll"}, b"bad").status_code == 403
    assert call(web, {"mode": "owner"}).status_code == 400
    assert web.post("/api/history", json={"action": "pause", "run_id": 1}).status_code == 400
    send(b, "begin", groups=[GROUP])
    monkeypatch.setattr(history_sync, "_hold", lambda _: "主备同步中")
    assert not send(b, "poll")["enabled"]
    assert page(b, [item()])["stop"]
    assert not topics.originals(m)["items"]
    assert web.get("/api/history").json()["hold"]


def test_account_switch_and_blocked_group(fixture):
    start, web, m = fixture
    b = start()
    scope = B["_projection"]["native_scope"]
    with m._db(write=True) as db:
        db.execute(
            "INSERT INTO group_controls VALUES (?,?,0)",
            (scope(b.key, ACCOUNT), scope(b.key, ACCOUNT, GROUP)),
        )
    assert send(b, "begin", groups=[GROUP])["jobs"] == []
    assert web.get("/api/history").json()["paused"] == 1
    assert not page(b, [item()])["ok"]
    b.receive({"kind": "state", "client": "ready", "uid": "u_DifferentAccount"})
    assert not send(b, "poll")["ok"]


def test_retry_unconfirmed_page_and_resume_cursor(fixture):
    start, web, m = fixture
    b = start()
    send(b, "begin", groups=[GROUP])
    old = b.archive.post

    def unreliable(data, key):
        old(data, key)
        return ""

    b.archive.post = unreliable
    with pytest.raises(ValueError):
        page(b, [item()])
    b = start()
    assert send(b, "begin", groups=[GROUP])["jobs"] == [[0, "0"]]
    assert page(b, [item()], cursor=None)["ok"]
    assert len(topics.originals(m)["items"]) == 1
    assert web.get("/api/history").json()["duplicate"] == 1
