import json
from io import StringIO
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from examples import qq_official as official

OWNER = "synthetic-openid-example"
APP = "123456789"
DATA = {
    "id": "synthetic-message-a",
    "message_type": 0,
    "author": {"user_openid": OWNER, "bot": False},
    "content": "  周末想去拍湖边的晚霞。  ",
    "message_scene": {"ext": {"msg_idx": 123, "other": "do-not-forward"}},
}
EVENT = {
    "gateway_verified": True,
    "app_id": APP,
    "op": 0,
    "t": "C2C_MESSAGE_CREATE",
    "id": "synthetic-dispatch-1",
    "d": DATA,
}
INFO = {
    "app": "everything-memory",
    "db": str(official.qq_chat.DEMO),
    "demo": True,
    "chat": {
        "ready": True,
        "local": False,
        "model": "cloud-test",
        "summary_ready": True,
        "summary_local": True,
        "summary_model": "local-test",
    },
}
ARGS = ["--owner-openid", OWNER, "--app-id", APP]


def run(monkeypatch, events, handler):
    source = StringIO()
    for event in events:
        print(event if isinstance(event, str) else json.dumps(event), file=source)
    source.seek(0)
    sink = StringIO()
    client = httpx.Client

    def local_mock(**kwargs):
        assert kwargs["base_url"] == "http://127.0.0.1:18427"
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(**kwargs, transport=httpx.MockTransport(handler))

    with monkeypatch.context() as patch:
        patch.setattr(official.httpx, "Client", local_mock)
        patch.setattr(official, "sys", SimpleNamespace(stdin=source, stdout=sink))
        code = official.main(ARGS + ["--demo"])
    rows = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert len(rows) == len(events)
    return code, rows


def test_requires_local_service_owner_app_and_destination(monkeypatch):
    monkeypatch.setattr(official.httpx, "Client", lambda **kwargs: pytest.fail("unexpected client"))
    for argv in [
        ARGS,
        ["--app-id", APP, "--demo"],
        ["--owner-openid", OWNER, "--demo"],
        ARGS + ["--demo", "--personal"],
        ARGS + ["--demo", "--url", "https://example.invalid"],
        ARGS + ["--demo", "--url", "http://127.0.0.1@example.invalid"],
    ]:
        with pytest.raises(SystemExit) as exc:
            official.main(argv)
        assert exc.value.code == 2


def test_untrusted_or_non_text_lines_make_no_requests(monkeypatch):
    raw = {k: v for k, v in EVENT.items() if k != "gateway_verified"}
    events = [
        "{",
        None,
        raw,
        EVENT | {"gateway_verified": 1},
        EVENT | {"gateway_verified": False},
        EVENT | {"app_id": "123456780"},
        EVENT | {"op": 13},
        EVENT | {"op": False},
        EVENT | {"t": "GROUP_AT_MESSAGE_CREATE"},
        EVENT | {"t": "DIRECT_MESSAGE_CREATE"},
        EVENT | {"d": {}},
        EVENT | {"d": {k: v for k, v in DATA.items() if k != "message_type"}},
        EVENT | {"id": None, "d": DATA | {"id": None}},
    ]
    changes = [
        {"author": {"user_openid": "other"}},
        {"author": {"id": OWNER}},
        {"author": {"user_openid": OWNER, "bot": True}},
        {"group_openid": "group"},
        {"guild_id": "guild"},
        {"attachments": [{"url": "https://example.invalid/test.png"}]},
        {"msg_elements": [{"type": "text"}]},
        {"ark_data": {"template_id": 20}},
        {"nudge": {"target": "other"}},
        {"nudge": {}},
        {"markdown": {"content": "富文本"}},
        {"content": ""},
        {"content": "a" * 3001},
        {"content": "密\u200b码占位符"},
        {"content": "API_KEY=example"},
        {"content": "[CQ:image,file=test]"},
        {"content": OWNER},
        {"content": APP},
    ]
    changes.extend({"message_type": value} for value in [False, "0", None, 3, 101, 102, 103, 104])
    events.extend(EVENT | {"d": DATA | change} for change in changes)
    code, rows = run(monkeypatch, events, lambda req: pytest.fail("unexpected HTTP request"))
    assert code == 0 and rows == [{"status": "ignored"}] * len(events)


def test_message_identity_uses_app_owner_and_message_id():
    parse = official.private_message
    bot, text, rid = parse(EVENT, OWNER, APP)
    assert text == DATA["content"].strip() and UUID(rid).version == 5
    assert parse(EVENT | {"id": "redelivery", "app_id": int(APP)}, OWNER, APP)[2] == rid
    assert parse(EVENT | {"d": DATA | {"content": "修改内容"}}, OWNER, APP)[2] == rid
    assert parse(EVENT | {"d": DATA | {"id": "another"}}, OWNER, APP)[2] != rid
    fallback = EVENT | {"d": {k: v for k, v in DATA.items() if k != "id"}}
    assert parse(fallback, OWNER, APP)[2] != rid
    other = EVENT | {"d": DATA | {"author": {"user_openid": "other"}}}
    for message in [
        parse(other, "other", APP),
        parse(EVENT | {"app_id": "123456780"}, OWNER, "123456780"),
    ]:
        assert message[0] != bot and message[2] != rid


def test_message_index_distinguishes_segments_but_not_redeliveries():
    def parse(ext):
        event = EVENT | {"d": DATA | {"message_scene": {"ext": ext}}}
        return official.private_message(event, OWNER, APP)

    base = parse({"msg_idx": 0, "ignored": "opaque data"})
    assert base and base == parse({"msg_idx": "0"}) == parse('{"msg_idx":0,"other":"discarded"}')
    assert base[2] != parse({"msg_idx": 1})[2]
    assert base[2] != parse({"msg_idx": "segment-two"})[2]
    assert base[2] != parse({})[2]
    assert parse({}) == parse(None)
    for invalid in [True, -1, None, [], {}, "", "  ", "x" * 129]:
        assert parse({"msg_idx": invalid}) is None
    for invalid in ["not-json", "[]", " " * 4097, [1]]:
        assert parse(invalid) is None


def test_local_thread_replay_and_no_account_metadata(monkeypatch):
    sent = []

    def handler(req):
        if req.method == "GET":
            assert req.url.path == "/api/status"
            return httpx.Response(200, json=INFO)
        assert req.url.path == "/api/ingest"
        payload = json.loads(req.content)
        sent.append(payload)
        assert payload["remember"] is True
        assert set(payload) == {"request_id", "thread_id", "message", "remember"}
        return httpx.Response(
            200,
            json={
                "request_id": payload["request_id"],
                "user": payload["message"],
                "assistant": official.qq_chat.RECEIPT_TEXT,
                "model": official.qq_chat.RECEIPT_MODEL,
                "thread_id": "local-thread",
                "summary_status": "pending",
            },
        )

    follow = EVENT | {"d": DATA | {"id": "next", "content": "西湖。"}}
    code, rows = run(monkeypatch, [EVENT, follow, EVENT | {"id": "redelivery"}], handler)
    _, replay = run(monkeypatch, [EVENT], handler)
    assert code == 0 and all(r["status"] == "ok" and r["summary_status"] == "pending" for r in rows)
    assert all("assistant" not in r and "user" not in r for r in rows)
    assert sent[0]["message"] == DATA["content"].strip()
    assert [p["thread_id"] for p in sent] == [None, "local-thread", "local-thread", None]
    assert rows[0]["request_id"] == rows[2]["request_id"] == replay[0]["request_id"]
    for field in [OWNER, APP, DATA["id"], "do-not-forward", "msg_idx"]:
        assert field not in json.dumps([sent, rows, replay])


def test_wrong_database_and_unexpected_receipts_are_not_forwarded(monkeypatch):
    changes = [
        {"assistant": OWNER},
        {"model": "an-interactive-model"},
        {"memory_id": APP},
        {"summary_status": "untrusted text"},
    ]
    responses = iter(changes)
    statuses = iter([INFO | {"demo": False}] + [INFO] * len(changes))

    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=next(statuses))
        assert req.url.path == "/api/ingest"
        payload = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "request_id": payload["request_id"],
                "thread_id": "local-thread",
                "user": payload["message"],
                "assistant": official.qq_chat.RECEIPT_TEXT,
                "model": official.qq_chat.RECEIPT_MODEL,
                "summary_status": "done",
                "memory_id": 32,
                **next(responses),
            },
        )

    code, rows = run(monkeypatch, [EVENT] * (len(changes) + 1), handler)
    assert code == 1
    assert rows[0] == {"status": "error", "code": "database_mismatch"}
    assert rows[1:] == [{"status": "error", "code": "receipt_mismatch"}] * len(changes)
