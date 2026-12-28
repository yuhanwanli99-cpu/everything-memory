import json
from io import StringIO
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from examples import qq_chat

OWNER = "10001"
EVENT = {
    "post_type": "message",
    "message_type": "private",
    "self_id": 90001,
    "user_id": 10001,
    "message_id": -8,
    "message": "周日打算去骑车",
}
INFO = {
    "app": "everything-memory",
    "demo": False,
    "db": str(qq_chat.PERSONAL),
    "chat": {
        "ready": False,
        "summary_local": True,
        "summary_ready": True,
        "summary_model": "test-local",
    },
}


def run(monkeypatch, events, handler, *options):
    stream = StringIO()
    for event in events:
        print(event if isinstance(event, str) else json.dumps(event), file=stream)
    stream.seek(0)
    output = StringIO()
    client = httpx.Client

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(**kwargs, transport=httpx.MockTransport(handler))

    with monkeypatch.context() as patch:
        patch.setattr(qq_chat.httpx, "Client", mock_client)
        patch.setattr(qq_chat, "sys", SimpleNamespace(stdin=stream, stdout=output))
        code = qq_chat.main(["--owner", OWNER, *options])
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert len(rows) == len(events)
    return code, rows


def test_cli_rejects_implicit_destination_or_remote_url(monkeypatch):
    monkeypatch.setattr(qq_chat.httpx, "Client", lambda **kwargs: pytest.fail("unexpected client"))
    args = ["--owner", OWNER]
    for argv in [
        args,
        ["--personal"],
        ["--owner", "0", "--demo"],
        args + ["--demo", "--personal"],
        args + ["--personal", "--url", "http://example.invalid"],
        args + ["--personal", "--url", "http://127.0.0.1@example.invalid"],
        args + ["--personal", "--url", "http://127.0.0.1:99999"],
    ]:
        with pytest.raises(SystemExit) as error:
            qq_chat.main(argv)
        assert error.value.code == 2


def test_rejected_messages_make_no_requests(monkeypatch):
    events = [
        "invalid",
        None,
        {k: v for k, v in EVENT.items() if k != "self_id"},
        EVENT | {"user_id": 20002},
        EVENT | {"sender": {"user_id": 20002}},
        EVENT | {"self_id": OWNER},
        EVENT | {"post_type": "message_sent"},
        EVENT | {"message_type": "group"},
        EVENT | {"group_id": 1},
        EVENT | {"sub_type": "group"},
        EVENT | {"message": "验证码为示例"},
        EVENT | {"message": "账号 １０００１"},
        EVENT | {"message": "a" * 3001},
        EVENT | {"raw_message": "[CQ:image,file=a]"},
        EVENT | {"message": [{"type": "image"}]},
    ]
    code, rows = run(monkeypatch, events, lambda req: pytest.fail("unexpected request"), "--demo")
    assert code == 0
    assert rows == [{"status": "ignored"}] * len(events)


def test_private_chat_scopes_threads_and_replays(monkeypatch):
    sent = []

    def handler(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 18428
        if request.method == "GET":
            assert request.url.path == "/api/status"
            return httpx.Response(200, json=INFO)
        assert request.url.path == "/api/ingest"
        payload = json.loads(request.content)
        assert payload["remember"] is True
        assert UUID(payload["request_id"])
        assert set(payload) == {"request_id", "thread_id", "message", "remember"}
        sent.append(payload)
        return httpx.Response(
            200,
            json={
                "request_id": payload["request_id"],
                "user": payload["message"],
                "assistant": qq_chat.RECEIPT_TEXT,
                "model": qq_chat.RECEIPT_MODEL,
                "thread_id": payload["thread_id"] or ("second" if len(sent) == 2 else "first"),
                "summary_status": "pending",
                "memory_id": None,
            },
        )

    second = EVENT | {"self_id": 90002}
    follow = EVENT | {"message_id": -9, "message": [{"type": "text", "data": {"text": "沿江骑"}}]}
    code, rows = run(monkeypatch, [EVENT, second, follow, EVENT], handler, "--personal")
    assert code == 0
    assert all(r["status"] == "ok" and r["summary_status"] == "pending" for r in rows)
    assert all(
        set(r) == {"status", "request_id", "thread_id", "summary_status", "memory_id"} for r in rows
    )
    assert [v["thread_id"] for v in sent] == [None, None, "first", "first"]
    assert [r["thread_id"] for r in rows] == ["first", "second", "first", "first"]
    assert sent[2]["message"] == "沿江骑"
    assert len({r["request_id"] for r in rows}) == 3
    assert "10001" not in json.dumps([sent, rows]) and "90001" not in json.dumps([sent, rows])
    _, replay = run(monkeypatch, [EVENT], handler, "--personal")
    assert rows[0]["request_id"] == rows[3]["request_id"] == replay[0]["request_id"]


def test_recheck_database_and_model_before_every_post(monkeypatch):
    db = qq_chat.ROOT / "fake.sqlite3"
    valid = INFO | {"db": str(db)}
    checks = iter(
        [
            valid,
            INFO,
            valid | {"demo": True},
            valid | {"app": "other"},
            valid | {"chat": {"ready": True}},
        ]
    )
    posts = []

    def handler(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 18429
        if request.method == "GET":
            return httpx.Response(200, json=next(checks))
        posts.append(request)
        return httpx.Response(307, headers={"Location": "http://example.invalid"}, text="请勿回显")

    code, rows = run(
        monkeypatch, [EVENT] * 5, handler, "--db", str(db), "--url", "http://localhost:18429"
    )
    assert len(posts) == 1 and code == 1
    assert [r["code"] for r in rows] == ["request_failed"] + ["database_mismatch"] * 3 + [
        "local_summary_unavailable"
    ]
    assert all(set(row) == {"status", "code"} for row in rows)


@pytest.mark.parametrize(
    "change",
    [
        {"summary_ready": False},
        {"summary_ready": 1},
        {"summary_local": False},
        {"summary_local": None},
        {"summary_model": ""},
        {"summary_model": "  "},
        {"summary_model": None},
    ],
)
def test_no_post_even_when_cloud_chat_is_available(monkeypatch, change):
    def handler(request):
        assert request.method == "GET" and request.url.path == "/api/status"
        chat = INFO["chat"] | {"ready": True, "local": False} | change
        return httpx.Response(200, json=INFO | {"chat": chat})

    code, rows = run(monkeypatch, [EVENT], handler, "--personal")
    assert code == 1 and rows == [{"status": "error", "code": "local_summary_unavailable"}]


def test_demo_rejects_wrong_receipt_and_reports_completed_memory(monkeypatch):
    replies = iter([False, True])

    def handler(request):
        assert request.url.port == 18427
        if request.method == "GET":
            return httpx.Response(200, json=INFO | {"demo": True, "db": str(qq_chat.DEMO)})
        assert request.url.path == "/api/ingest"
        payload = json.loads(request.content)
        assert payload["thread_id"] is None
        correct = next(replies)
        return httpx.Response(
            200,
            json={
                "request_id": payload["request_id"] if correct else "different-request",
                "user": payload["message"],
                "assistant": qq_chat.RECEIPT_TEXT,
                "model": qq_chat.RECEIPT_MODEL,
                "thread_id": "demo-thread",
                "memory_id": 42,
                "summary_status": "done",
            },
        )

    code, rows = run(monkeypatch, [EVENT, EVENT], handler, "--demo")
    assert code == 1
    assert rows[0] == {"status": "error", "code": "receipt_mismatch"}
    assert rows[1]["summary_status"] == "done" and rows[1]["memory_id"] == 42
