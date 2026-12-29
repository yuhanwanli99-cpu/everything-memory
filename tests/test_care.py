"""Synthetic multi-day tests. No real gateway or cloud model is used."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from uuid import NAMESPACE_DNS, uuid5

import httpx
import pytest
from starlette.testclient import TestClient

from everything import care, identity, people, qq_live
from everything.answer import ask
from everything.chat import CHAT_PROMPT, Chat
from everything.conversations import Conversations
from everything.generator import Model, ModelError
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_reply import QQReplyClient
from everything.webapp import create_app
from tools.snapshot_db import snapshot

START = datetime(2026, 12, 27, 11, tzinfo=care.LOCAL)
A = "a" * 32
B = "b" * 32


@pytest.fixture()
def demo(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    m = Memory(tmp_path / "sample.sqlite3")
    clock = [START.timestamp()]
    monkeypatch.setattr(care, "time", lambda: clock[0])
    model = SimpleNamespace(
        name="test",
        local=False,
        history=[],
        status=lambda: {"ready": True, "model": "test", "local": False},
    )

    def generate(messages, **kw):
        model.history.append(messages)
        return "嗨。"

    model.complete = generate
    return m, clock, Chat(m, model)


def key(k):
    return str(uuid5(NAMESPACE_DNS, k))


def make(m, text="我妹妹下周三要面试。", peer=None, thread=None, k="1"):
    c = Conversations(m)
    if not peer:
        t = c.append(thread, text, "synthetic", "mock", k)
    else:
        with c.qq_dispatch(peer, text, key(k)) as (route, tid, _):
            t = c.append(tid, text, "synthetic", "mock", key(k), _qq_peer=route)
    with m._db(write=True) as db:
        db.execute("UPDATE chat_turns SET created_at=? WHERE id=?", (START.isoformat(), t["id"]))
    c.claim()
    return c.finish(t["id"], text, text, "plan")


def bind(m, peer, thread, k):
    now = identity.time()
    begin = identity.begin(m, thread, identity.status(m)["revision"])
    assert identity.consume(m, peer, begin["code"], key(k), stamp=now)
    with m._db() as db:
        return identity.snapshot(db)


@pytest.mark.parametrize(
    "text,when",
    [
        ("我妹妹下周三去面试。", "2026-12-31"),
        ("明天我要去参加合唱比赛。", "2026-12-29"),
        ("我十二月三十一号考试。", "2027-01-01"),
        ("我准备下个月开始学车。", "2027-02-01"),
        ("我打算五月份去厦门旅行。", "2027-06-01"),
        ("我明年五月二十号搬家。", "2027-05-21"),
        ("我打算三天后跑步。", "2026-12-31"),
        ("我打算开始学车。", "2026-12-30"),
    ],
)
def test_dates(text, when):
    _, due, inbox = care.plan(text, START.isoformat(), "plan")
    assert datetime.fromtimestamp(due, care.LOCAL).isoformat() == when + "T10:00:00+08:00"
    assert not inbox


@pytest.mark.parametrize(
    "text",
    [
        "我明天要去医院复查。",
        "我这次考试已经通过了。",
        "如果我下周面试应该注意什么？",
        "我打算下周去比赛，不用再问。",
        "别记，我明天要去面试。",
        "我朋友昨天搬家了。",
        "我想知道明天的考试会不会难。",
        "比如我明天要去面试。",
        "我下周三没有去比赛。",
    ],
)
def test_do_not_interrupt(text):
    assert care.plan(text, START.isoformat(), "note") is None


def test_delayed_question_cooldown_no_repeats_and_withdrawal(demo):
    m, clock, chat = demo
    t = make(m)
    clock[0] += 4 * care.DAY
    assert care.count(m) == 1
    for i, q in enumerate(["请帮我写一首诗", "今天天气怎么样？", "谢谢"]):
        assert chat.send(q, str(i) + "skip", remember=False)["refs"] == []
    first = chat.send("你好", "hello", remember=False)
    assert first["refs"] == [t["memory_id"]]
    assert "妹妹的面试" in first["assistant"]
    assert "到期关怀" in str(chat.model.history[-1])
    assert CHAT_PROMPT in str(chat.model.history[-1])
    assert care.snapshot(m)["items"][0]["state"] == "asked"
    assert care.count(m) == 0
    care.add(m, m.capture("我要准备摄影展")["id"], 0)
    assert chat.send("你好", "two", remember=False)["refs"] == []
    chat.send("这件事不想再聊了。", "done", thread_id=first["thread_id"], remember=False)
    assert (
        next(i for i in care.snapshot(m)["items"] if i["source_id"] == t["memory_id"])["state"]
        == "dismissed"
    )
    assert not any(t["id"] == first["id"] for t in chat.store.context(first["thread_id"]))
    clock[0] += care.DAY
    assert "摄影展" in chat.send("你好", "three", remember=False)["assistant"]


def test_edit_forget_and_feedback_remove_due(demo):
    m, _clock, _chat = demo
    r = m.capture("我要录音。")
    care.add(m, r["id"], 0)
    assert care.count(m) == 1
    m.revise(r["id"], "不用录了。")
    assert not care.snapshot(m)["items"]
    with pytest.raises(ValueError):
        care.add(m, r["id"], 0, expected_version=1)
    care.add(m, r["id"], 0)
    m.outcome(r["id"], "已结束", "supports")
    assert care.snapshot(m)["items"][0]["state"] == "done"
    m.forget(r["id"], confirm=True)
    assert not care.snapshot(m)["items"]


def test_hold_and_pause_and_expire(demo):
    m, clock, chat = demo
    t = make(m, "我准备春节搬家。")
    clock[0] += 3 * care.DAY
    assert care.count(m) == 1 and care.snapshot(m)["items"][0]["inbox_only"]
    assert not chat.send("你好", "hello", remember=False)["refs"]
    care.update(m, 1, "snooze", 3)
    clock[0] += 3 * care.DAY
    care.setting(m, False)
    assert care.count(m) == 0
    care.setting(m, True)
    assert care.count(m) == 1
    clock[0] += 12 * 3600
    assert not chat.send("你好", "night", remember=False)["refs"]
    clock[0] += 12 * 3600
    assert chat.send("你好", "morning", remember=False)["refs"] == [t["memory_id"]]
    care.update(m, 1, "reopen")
    clock[0] += 31 * care.DAY
    assert not chat.send("你好", "late", remember=False)["refs"]


def test_provider_failure_no_consume_and_late_pause_rejects(demo):
    m, _clock, chat = demo
    care.add(m, m.capture("准备面试")["id"], 0)

    def unavailable(*a, **k):
        raise ModelError("offline")

    chat.model.complete = unavailable
    with pytest.raises(ModelError):
        chat.send("你好", "bad")
    assert care.count(m) == 1

    def pause(*args, **kwargs):
        care.setting(m, False)
        return "你好"

    chat.model.complete = pause
    with pytest.raises(ValueError, match="关怀安排"):
        chat.send("你好", "paused")
    assert not chat.store.threads()


def test_account_boundaries_and_confirmed_switch(demo):
    m, clock, chat = demo
    t = make(m, peer=A)
    b = make(m, "我爱喝绿茶", B, k="b")
    clock[0] += 4 * care.DAY
    assert not chat.send("你好", "hi", remember=False)["refs"]
    assert not chat.send_qq(B, "你好", key("hi-b"))["refs"]
    link = bind(m, A, t["thread_id"], "confirm-a")
    assert not care.snapshot(m)["qq_push"]
    rev = identity.status(m)["revision"]
    care.set_push(m, True, rev)
    assert care.snapshot(m)["qq_push"]
    assert not chat.send_qq(B, "你好", key("hi-b2"))["refs"]
    assert chat.send("你好", "hi2", remember=False)["refs"] == [t["memory_id"]]
    bind(m, B, b["thread_id"], "confirm-b")
    assert not care.snapshot(m)["qq_push"]
    assert not care.reserve_push(m, link)
    with pytest.raises(ValueError):
        care.set_push(m, True, rev)


def test_finished_event_and_locked_out_topic(demo):
    m, _clock, chat = demo
    t = make(m, "我下周三要去面试。")
    chat.send("我的面试已经通过了。", "success", t["thread_id"], False)
    assert care.snapshot(m)["items"][0]["state"] == "done"
    make(m, "我准备下个月搬家。", k="m")
    chat.send("不要再问我搬家的事。", "stop", remember=False)
    make(m, "我打算下个月搬家。", k="m2")
    assert [r["state"] for r in care.snapshot(m)["items"] if "搬家" in r["subject"]] == ["dismissed"]


def test_web_and_mcp_use_verified_graph(demo, tmp_path):
    m, _, _chat = demo
    r = m.capture("我妹妹叫小雨。")
    other = m.capture("小雨的同事叫小晴。")
    with TestClient(create_app(m, Model("", "")), base_url="http://127.0.0.1:18428") as web:

        def post(path, **kw):
            return web.post("/api/companion/" + path, json=kw)

        def ok(path, **kw):
            return post(path, **kw).raise_for_status().json()["item"]

        data = web.get("/api/companion").json()
        assert data["suggestions"][0]["name"] == "小雨" and not data["care"]["qq_push"]
        p = ok("person", name="小雨", aliases=["雨雨"])
        q = ok("person", name="小晴")
        e = ok(
            "relation",
            subject_id=0,
            object_id=p["id"],
            relation="妹妹",
            record_id=r["id"],
            expected_version=1,
        )
        ok(
            "relation",
            subject_id=p["id"],
            object_id=q["id"],
            relation="同事",
            record_id=other["id"],
            expected_version=1,
        )
        question = "我妹妹的同事是谁？"
        assert "小晴" in web.post("/api/ask", json={"query": question}).json()["answer"]
        item = ok("care/add", record_id=r["id"], days=0)
        ok("care/update", id=item["id"], revision=item["revision"], action="snooze", days=4)
        cp = tmp_path / "restored.sqlite3"
        snapshot(m.path, cp)
        restored = Memory(cp)
        assert care.snapshot(restored)["items"][0]["state"] == "snoozed"
        result = ask(restored, question, model=Model("", ""))
        assert result["mode"] == "人物关系" and "小晴" in result["answer"]
        assert [row["编号"] for row in result["memory_layers"]] == [r["id"], other["id"]]
        ok("relation/remove", id=e["id"], revision=web.get("/api/companion").json()["revision"])
        ok("person/remove", id=p["id"], revision=web.get("/api/companion").json()["revision"])
        assert not people.snapshot(m)["relations"]
        assert post("care/qq", enabled=True, revision=0).status_code == 400
        assert post("care/qq", enabled=True, revision=0, recipient="bad").status_code == 422
        assert post("care/setting", enabled="yes").status_code == 422
        assert post("identity/consume", code="bad").status_code == 404
        assert web.get("/api/companion", headers={"Origin": "https://example.org"}).status_code == 403


@pytest.mark.parametrize("close", ["dismiss", "done"])
def test_only_explicit_current_reopen_can_reactivate_closed_care(demo, close):
    memory, clock, _ = demo
    entry = care.add(memory, memory.capture("准备读书会")["id"], 0)
    with TestClient(create_app(memory), base_url="http://127.0.0.1") as web:

        def update(action, **fields):
            return web.post(
                "/api/companion/care/update", json={"id": entry["id"], "action": action, **fields}
            )

        for fields in ({}, {"revision": None}):
            assert update("snooze", **fields).status_code == 409
        for invalid in (True, "1", 0, -1, 2**63):
            assert update("snooze", revision=invalid).status_code == 422
        current = update("snooze", revision=entry["revision"], days=1).json()["item"]
        assert current["revision"] > entry["revision"]
        assert update(close, revision=entry["revision"]).status_code == 409
        closed = update(close, revision=current["revision"]).json()["item"]
        assert update("snooze", revision=current["revision"]).status_code == 409
        assert update("snooze", revision=closed["revision"]).status_code == 409
        assert update("reopen", revision=current["revision"]).status_code == 409
        with pytest.raises(ValueError, match="已变化"):
            care.update(memory, entry["id"], "snooze")
        clock[0] += 2 * care.DAY
        assert care.snapshot(memory)["items"] == [closed]
        assert not care.offer(memory, "你好", None, False, (0, None))
        assert update("reopen", revision=closed["revision"]).json()["item"]["state"] == "pending"
        assert care.offer(memory, "你好", None, False, (0, None))["id"] == entry["id"]


def test_care_pages_include_every_item_and_clamp_after_completing_the_last_row(demo):
    memory, _, _ = demo
    records = [care.add(memory, memory.capture(f"读书会第{i}场")["id"], 0) for i in range(252)]
    care.update(memory, records[0]["id"], "done")
    with TestClient(create_app(memory), base_url="http://127.0.0.1") as web:

        def page(view, offset=0, limit=100):
            params = {"care_view": view, "care_offset": offset, "care_limit": limit}
            return web.get("/api/companion", params=params).raise_for_status().json()["care"]

        assert len(web.get("/api/companion").json()["care"]["items"]) == len(records)
        assert web.get("/api/status").json()["care_due"] == 251
        live = [page("live", n) for n in (0, 100, 200)]
        assert all(p["counts"] == {"live": 251, "closed": 1} for p in live)
        assert [item for p in live for item in p["items"]] == records[1:]
        hidden = page("closed")["items"][0]
        assert hidden["id"] == records[0]["id"]
        assert page("live", 250, 25)["items"] == [records[-1]]
        care.update(memory, records[-1]["id"], "dismiss")
        last_page = page("live", 250, 25)
        assert last_page["offset"] == 225 and last_page["items"] == records[-26:-1]
        assert page("closed", 1, 1)["items"] == [hidden]
        assert page("closed")["counts"] == {"live": 250, "closed": 2}
        for query in (
            "care_view=bad",
            "care_limit=0",
            "care_limit=101",
            "care_offset=-1",
            "care_offset=a",
        ):
            assert web.get("/api/companion?" + query).status_code == 400


def test_unverified_private_chat_cannot_take_web_offer_or_pause_globally(demo):
    m, _clock, chat = demo
    t = make(m, "我带了书", A)
    care.add(m, t["memory_id"], 0, "网页添加的私人关注事项")
    assert not chat.send_qq(A, "你好", key("private"))["refs"]
    chat.send_qq(A, "不要再给我发消息", key("not-owner"))
    assert care.snapshot(m)["enabled"]
    chat.send("不要再给我发消息", "web-stop", remember=False)
    assert not care.snapshot(m)["enabled"]


@pytest.mark.parametrize("text", ["更换门禁口令 2468", "备份令牌 abc", "工作密码是12345", "恢复助记词"])
def test_sensitive_never_scheduled(demo, text):
    m, _, _ = demo
    assert not care.plan("我打算" + text, START.isoformat(), "plan")
    with pytest.raises(ValueError):
        care.add(m, m.capture("整理工作资料")["id"], 0, text)


def test_global_stop_and_skip_all_ambiguous_followups(demo):
    m, _clock, chat = demo
    for _ in range(2):
        care.add(m, m.capture("计划去面试")["id"], 0, "面试")
    chat.send("别再提醒我面试", "no", remember=False)
    assert {r["state"] for r in care.snapshot(m)["items"]} == {"dismissed"}


@pytest.mark.parametrize(
    "mode", ["success", "pause", "wrong", "revoke", "ha", "auth", "uncertain", "denied", "disconnect"]
)
def test_mocked_delivery_no_unverified_or_repeated_posts(demo, mode, monkeypatch):
    m, _clock, chat = demo
    bot = Bot("123456789", "dummy-secret-test", mode="open")
    service = qq_live.QQService(settings=SimpleNamespace(load=lambda: bot))
    service.bot = bot
    service.chat = chat
    service.ready("测试")
    owner = "author-for-tests"

    def incoming(text, mid):
        event = {
            "op": 0,
            "t": "C2C_MESSAGE_CREATE",
            "d": {
                "author": {"user_openid": owner},
                "id": mid,
                "message_type": 0,
                "timestamp": qq_live.iso(),
                "content": text,
            },
        }
        return qq_live._parse(event, bot)[1]

    initial = incoming("我有一本杂志", "initial")
    t = make(m, initial.message[1], initial.message[0])
    challenge = identity.begin(m, t["thread_id"], 0)
    asyncio.run(service.handle(incoming(challenge["code"], "proof")))
    assert service.can_reach(t["thread_id"]) and not chat.model.history
    r = care.add(m, m.capture("明天办画展")["id"], 0, "画展")
    rev = identity.status(m)["revision"]
    out = []

    def server(request):
        if request.url.path.endswith("getAppAccessToken"):
            if mode == "pause":
                care.set_push(m, False, rev)
                care.set_push(m, True, rev)
            if mode == "revoke":
                identity.revoke(m, rev)
            if mode == "wrong":
                care.update(m, r["id"], "snooze")
            if mode == "auth":
                raise httpx.ConnectTimeout("mock")
            if mode == "disconnect":
                service._care_route = None
            if mode == "success":
                care.add(m, m.capture("有次记录")["id"], 0, "个人事务")
                assert not chat.send("你好", "during", remember=False)["refs"]
            return httpx.Response(200, json={"access_token": "stub-token", "expires_in": 7200})
        assert request.url.path == f"/v2/users/{owner}/messages"
        out.append(json.loads(request.content))
        if mode == "uncertain":
            return httpx.Response(503, json={})
        if mode == "denied":
            return httpx.Response(403, json={})
        return httpx.Response(200, json={"id": "sent"})

    if mode == "ha":
        monkeypatch.setattr(qq_live.ha_guard, "confirmed", lambda: False)
    with QQReplyClient(bot.app_id, bot.secret, None, transport=httpx.MockTransport(server)) as client:
        service.client = client
        service._push_care()
        assert not out
        care.set_push(m, True, rev)
        service._push_care()
        service._push_care()
    count = int(mode in ("success", "denied", "uncertain"))
    assert len(out) == count
    if out:
        assert out[0] == {"msg_type": 0, "content": care.question("画展")}
    state = next(row for row in care.snapshot(m)["items"] if row["id"] == r["id"])
    if mode == "uncertain":
        assert state["delivery"] == "attempted" and state["state"] == "asked"
    if mode == "denied":
        assert state["delivery"] == "failed" and state["state"] == "pending"
    if mode == "success":
        assert state["delivery"] == "sent"
    if mode in ("ha", "auth", "pause", "revoke"):
        assert state["state"] == "pending" and not state["delivery"]


@pytest.mark.parametrize("label", ["我妹妹", "雨子", "Ann", "林雨"])
def test_single_person_preference_by_alias_or_role(demo, label):
    m, _, chat = demo
    source = m.capture("我妹妹叫林雨。")
    rain = people.save_person(m, "林雨", ["Ann", "雨子"])
    people.save_person(m, "王颖")
    people.save_relation(m, 0, "妹妹", rain["id"], source["id"], expected_version=1)
    m.capture("林雨平时最喜欢喝茉莉花茶。")
    m.capture("王颖平时最喜欢喝乌龙茶。")
    query = label + "平时最喜欢喝什么茶？"
    chat.send(query, "tea", remember=False)
    result = ask(m, query, model=Model("", ""))
    for data in [result["answer"], str(result["evidence"]), str(chat.model.history)]:
        assert "茉莉花茶" in data
        assert "乌龙茶" not in data


@pytest.mark.parametrize("action", ["revise", "forget"])
def test_invalidate_indirect_repetition_and_hide_internal_identifier(demo, action):
    m, _, chat = demo
    origin = make(m, "我最喜欢的收藏品是青山砚台。")
    tid = origin["thread_id"]
    result = ask(m, "青山砚台", model=Model("", ""))
    assert result["evidence"] and tid not in str(result)
    ref = m.get(origin["memory_id"])
    first = chat.store.append(
        None,
        "聊聊我的收藏品",
        "你喜欢青山砚台。",
        "test",
        "one",
        False,
        expected_records={ref["id"]: ref["updated_at"]},
    )
    chat.store.append(first["thread_id"], "谢谢", "青山砚台的事不用客气。", "test", "two", False)
    if action == "forget":
        m.forget(ref["id"], confirm=True)
    else:
        m.revise(ref["id"], "我不收藏物件。")
    fresh = chat.send("嗨", "three", thread_id=first["thread_id"], remember=False)
    assert "青山砚台" not in str(chat.model.history)
    assert len(chat.store.get(fresh["thread_id"])["turns"]) == 3
