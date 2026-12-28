"""Synthetic QQ responses only. The fixture blocks construction of real network transports."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from everything import qq_reply
from everything.qq_reply import QQReplyClient, QQReplyError

APP = "123456789"
SECRET = "fake-private-app-secret"
OWNER = "fake-private-owner_123"
SECOND = "fake-private-owner_456"
MSG = "ROBOT1.0_fake_private_msg=="
TOKEN = "fake-private-access-token"
ANSWER = "周五要取书。"
NOW = 1798761600
WSS = "wss://api.bot.qq.com/websocket/"
TOKEN_DATA = {"access_token": TOKEN, "expires_in": "7200"}
OK = {"id": "ROBOT1.0_sent", "timestamp": "2027-01-01T08:00:00+08:00"}


@pytest.fixture(autouse=True)
def stub(monkeypatch, capsys, caplog):
    class Clock:
        elapsed = 0.0

        def monotonic(self):
            return self.elapsed

        def time(self):
            return NOW + self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds

    clock = Clock()
    monkeypatch.setattr(qq_reply, "time", clock)
    requests, replies = [], []

    def dispatch(request):
        requests.append(request)
        assert request.url.scheme == "https" and request.url.host == "api.bot.qq.com"
        assert not request.url.query and request.url.port is None
        assert request.url.path in (
            "/app/getAppAccessToken",
            "/gateway",
            f"/v2/users/{OWNER}/messages",
            f"/v2/users/{SECOND}/messages",
        )
        assert "cookie" not in request.headers
        assert request.extensions["timeout"]["read"] > 0
        assert replies, "unexpected request or automatic retry"
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        if callable(result):
            result = result()
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    def offline(*, trust_env, retries):
        assert trust_env is False and retries == 0
        return httpx.MockTransport(dispatch)

    monkeypatch.setattr(httpx, "HTTPTransport", offline)
    yield SimpleNamespace(
        clock=clock, requests=requests, replies=replies, transport=httpx.MockTransport(dispatch)
    )
    captured = capsys.readouterr()
    for value in (SECRET, OWNER, SECOND, MSG, TOKEN, ANSWER):
        assert value not in captured.out + captured.err + caplog.text


def test_gateway_then_passive_reply_reuses_memory_token(stub):
    stub.replies.extend([TOKEN_DATA, {"url": WSS}, OK])
    with QQReplyClient(APP, SECRET, OWNER, transport=stub.transport) as client:
        assert client.gateway() == (WSS, TOKEN)
        assert client.reply(MSG, ANSWER, "2027-01-01T08:00:00+08:00") is True
        assert client.reply(MSG, "不同文本也不重发", NOW) is False
        assert SECRET not in repr(client) and TOKEN not in repr(client)
    auth, gateway, reply = stub.requests
    assert auth.method == "POST" and auth.url.path == "/app/getAppAccessToken"
    assert json.loads(auth.content) == {"appId": APP, "clientSecret": SECRET}
    assert "authorization" not in auth.headers
    assert gateway.method == "GET" and gateway.url.path == "/gateway" and not gateway.content
    assert reply.method == "POST" and reply.url.path == f"/v2/users/{OWNER}/messages"
    for request in (gateway, reply):
        assert request.headers["authorization"] == "QQBot " + TOKEN
        assert SECRET.encode() not in request.content
    assert json.loads(reply.content) == {"msg_type": 0, "content": ANSWER, "msg_id": MSG, "msg_seq": 1}


@pytest.mark.parametrize("url", [WSS, WSS[:-1], "wss://api.sgroup.qq.com/websocket"])
def test_unbound_requires_explicit_recipient_for_each_reply(stub, url):
    stub.replies.extend([TOKEN_DATA, {"url": url}])
    with QQReplyClient(APP, SECRET, None) as client:
        with pytest.raises(QQReplyError) as err:
            client.reply(MSG, ANSWER, NOW)
        assert err.value.code == "owner_unbound" and not stub.requests
        assert client.gateway() == (url, TOKEN)
    client.close()
    with pytest.raises(QQReplyError) as err:
        client.gateway()
    assert err.value.code == "closed" and not client._token and not client._secret


@pytest.mark.parametrize(
    "url",
    [
        "ws://api.bot.qq.com/websocket",
        "wss://api.bot.qq.com.invalid/websocket",
        "wss://api.bot.qq.com@invalid.example/websocket",
        "wss://api.sgroup.qq.com/other",
        WSS + "?api_key=" + TOKEN,
        WSS + "#fragment",
        [],
        None,
    ],
)
def test_wss_is_strictly_allowlisted(stub, url):
    stub.replies.extend([TOKEN_DATA, {"url": url}])
    with QQReplyClient(APP, SECRET, None) as client, pytest.raises(QQReplyError) as err:
        client.gateway()
    assert err.value.code == "invalid_gateway"


@pytest.mark.parametrize("owner", ["", "..", ".", "a/b", "a%2fb", "a:b", "x#y", "x?test", "a\n", 123])
def test_owner_cannot_inject_an_api_path(stub, owner):
    with pytest.raises(QQReplyError) as err:
        QQReplyClient(APP, SECRET, owner)
    assert err.value.code == "invalid_owner" and not stub.requests


@pytest.mark.parametrize("app,secret", [("", SECRET), ("x", SECRET), (APP, ""), (APP, SECRET + "\n")])
def test_invalid_credentials_never_sent(stub, app, secret):
    with pytest.raises(QQReplyError) as err:
        QQReplyClient(app, secret, OWNER)
    assert err.value.code == "credentials" and not stub.requests


@pytest.mark.parametrize(
    "msg,text,stamp,code",
    [
        ("", ANSWER, NOW, "invalid_message"),
        ("a\n", ANSWER, NOW, "invalid_message"),
        (None, ANSWER, NOW, "invalid_message"),
        (MSG, "", NOW, "invalid_text"),
        (MSG, "\n\t", NOW, "invalid_text"),
        (MSG, "\ud800", NOW, "invalid_text"),
        (MSG, SECRET, NOW, "sensitive"),
        (MSG, "中" * 5001, NOW, "too_long"),
        (MSG, "😀" * 2501, NOW, "too_long"),
        (MSG, ANSWER, NOW - 3600, "expired"),
        (MSG, ANSWER, NOW + 600, "invalid_timestamp"),
        (MSG, ANSWER, True, "invalid_timestamp"),
        (MSG, ANSWER, None, "invalid_timestamp"),
        (MSG, ANSWER, float("nan"), "invalid_timestamp"),
        (MSG, ANSWER, "2027-01-01T00:00:00", "invalid_timestamp"),
    ],
)
def test_local_rejections_precede_token_request(stub, msg, text, stamp, code):
    with QQReplyClient(APP, SECRET, OWNER) as client, pytest.raises(QQReplyError) as err:
        client.reply(msg, text, stamp)
    assert err.value.code == code and not err.value.retryable
    assert not stub.requests


def test_text_limit_and_last_second(stub):
    stub.replies.extend([TOKEN_DATA, OK])
    stamp = datetime.fromtimestamp(NOW - 3599, UTC).isoformat().replace("+00:00", "Z")
    with QQReplyClient(APP, SECRET, OWNER) as client:
        assert client.reply(MSG, "😀" * 2500, stamp)


def test_expiry_rechecked_after_token_request(stub):
    def delayed_token():
        stub.clock.sleep(1)
        return TOKEN_DATA

    stub.replies.append(delayed_token)
    with QQReplyClient(APP, SECRET, OWNER) as client, pytest.raises(QQReplyError) as err:
        client.reply(MSG, ANSWER, NOW - 3599.5)
    assert err.value.code == "expired" and len(stub.requests) == 1


def test_cached_token_refreshes_in_last_minute(stub):
    stub.replies.extend(
        [TOKEN_DATA, {"url": WSS}, {"url": WSS}, {"access_token": "new", "expires_in": 7200}, OK]
    )
    with QQReplyClient(APP, SECRET, OWNER) as client:
        assert client.gateway()[1] == TOKEN
        stub.clock.sleep(7139)
        assert client.gateway()[1] == TOKEN
        stub.clock.sleep(1)
        assert client.reply(MSG, ANSWER, stub.clock.time())
    assert stub.requests[-1].headers["authorization"] == "QQBot new"


def test_expired_token_retried_once_with_same_payload(stub):
    expired = {"err_code": 40011027}
    stub.replies.extend([TOKEN_DATA, expired, TOKEN_DATA | {"access_token": "new"}, expired])
    with QQReplyClient(APP, SECRET, OWNER) as client, pytest.raises(QQReplyError) as err:
        client.reply(MSG, ANSWER, NOW)
    assert err.value.code == "token_expired" and not err.value.retryable
    assert len(stub.requests) == 4
    assert stub.requests[1].content == stub.requests[3].content
    assert stub.requests[3].headers["authorization"] == "QQBot new"


def test_expired_gateway_token_is_refreshed_for_identify(stub):
    stub.replies.extend(
        [
            TOKEN_DATA,
            httpx.Response(401, json={"err_code": 40011027}),
            TOKEN_DATA | {"access_token": "fresh"},
            {"url": WSS},
        ]
    )
    with QQReplyClient(APP, SECRET, None) as client:
        assert client.gateway() == (WSS, "fresh")
    assert stub.requests[-1].headers["authorization"] == "QQBot fresh"


def test_text_posts_respect_rate_limit(stub):
    times = []

    def sent():
        times.append(stub.clock.monotonic())
        return OK

    stub.replies.extend([TOKEN_DATA, *([sent] * 101)])
    with QQReplyClient(APP, SECRET, OWNER) as client:
        for index in range(101):
            assert client.reply(f"msg_{index}", ANSWER, NOW)
    assert len(times) == 101 and times[-1] - times[0] >= 1.0


@pytest.mark.parametrize(
    "bad_token",
    [
        {"code": 100016, "message": SECRET},
        {"access_token": TOKEN, "expires_in": True},
        {"access_token": TOKEN, "expires_in": "wrong"},
        {"access_token": TOKEN, "expires_in": 0},
        {"access_token": TOKEN + "\n", "expires_in": 7200},
        {},
        httpx.Response(307, headers={"Location": "https://example.invalid/" + TOKEN}),
    ],
)
def test_bad_token_does_not_forward_credentials(stub, bad_token):
    stub.replies.append(bad_token)
    with QQReplyClient(APP, SECRET, OWNER) as client, pytest.raises(QQReplyError) as err:
        client.reply(MSG, ANSWER, NOW)
    assert len(stub.requests) == 1 and SECRET not in str(err.value)


def test_access_token_not_allowed_in_answer(stub):
    stub.replies.append(TOKEN_DATA)
    with QQReplyClient(APP, SECRET, OWNER) as client, pytest.raises(QQReplyError) as err:
        client.reply(MSG, TOKEN, NOW)
    assert err.value.code == "sensitive" and len(stub.requests) == 1


@pytest.mark.parametrize(
    "failure,code",
    [
        ({"err_code": 40034005, "message": SECRET}, "expired"),
        ({"err_code": 40034128}, "expired"),
        ({"err_code": 40054007}, "too_long"),
        ({"err_code": 40054013}, "rejected"),
        ({"code": 40034024}, "rejected"),
        (httpx.Response(307, headers={"Location": "https://example.invalid"}), "rejected"),
        (httpx.Response(401, json={"message": SECRET}), "rejected"),
        (httpx.Response(429, json={}), "rate_limited"),
        (httpx.Response(200, text=SECRET), "invalid_response"),
        (httpx.Response(200, json={"id": ""}), "invalid_response"),
        (httpx.ReadTimeout(SECRET), "network"),
    ],
)
def test_terminal_or_unknown_delivery_is_not_resent(stub, failure, code):
    stub.replies.extend([TOKEN_DATA, failure])
    with QQReplyClient(APP, SECRET, OWNER) as client:
        for _ in range(2):
            with pytest.raises(QQReplyError) as err:
                client.reply(MSG, ANSWER, NOW)
            assert err.value.code == code and not err.value.retryable
            assert SECRET not in str(err.value)
    assert len(stub.requests) == 2


def test_server_retry_and_remote_deduplication(stub):
    stub.replies.extend([TOKEN_DATA, {"err_code": 50055002}, {"err_code": 40054005}])
    with QQReplyClient(APP, SECRET, OWNER) as client:
        with pytest.raises(QQReplyError) as err:
            client.reply(MSG, ANSWER, NOW)
        assert err.value.retryable
        stub.clock.sleep(1.1)
        assert client.reply(MSG, ANSWER, NOW) is False
        assert client.reply(MSG, ANSWER, NOW) is False
    assert len(stub.requests) == 3 and stub.requests[1].content == stub.requests[2].content


def test_concurrent_replays_share_one_send(stub):
    stub.replies.extend([TOKEN_DATA, OK])
    with QQReplyClient(APP, SECRET, OWNER) as client, ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: client.reply(MSG, ANSWER, NOW), range(10)))
    assert sum(results) == 1 and len(stub.requests) == 2


def test_fixed_owner_cannot_be_overridden_by_explicit_target(stub):
    stub.replies.extend([TOKEN_DATA, OK])
    with QQReplyClient(APP, SECRET, OWNER) as client:
        with pytest.raises(QQReplyError) as err:
            client.reply_to(SECOND, MSG, ANSWER, NOW)
        assert err.value.code == "invalid_owner" and not stub.requests
        assert client.reply_to(OWNER, MSG, ANSWER, NOW) is True
        assert client.reply(MSG, ANSWER, NOW) is False
    assert len(stub.requests) == 2


@pytest.mark.parametrize("target", [None, "", "../other", "a/b", ".", "..", "x?x", "x%2f", 123, "a\n"])
def test_explicit_target_is_validated_before_loading_token(stub, target):
    with QQReplyClient(APP, SECRET, None) as client, pytest.raises(QQReplyError) as err:
        client.reply_to(target, MSG, ANSWER, NOW)
    assert err.value.code == "invalid_owner" and not stub.requests


def test_concurrent_senders_do_not_swap_answers_or_share_dedup_keys(stub):
    count = 10
    stub.replies.extend([TOKEN_DATA, {"url": WSS}, *([OK] * (count * 2))])
    events = [
        (sender, f"{MSG}{i}", f"{label}-{i}")
        for i in range(count)
        for sender, label in ((OWNER, "甲"), (SECOND, "乙"))
    ]
    with QQReplyClient(APP, SECRET, None) as client, ThreadPoolExecutor(max_workers=6) as pool:
        assert client.gateway() == (WSS, TOKEN)
        results = list(pool.map(lambda item: client.reply_to(*item, NOW), events * 2))
        assert sum(results) == len(events)
        with pytest.raises(QQReplyError) as err:
            client.reply(MSG, ANSWER, NOW)
        assert err.value.code == "owner_unbound"
    assert len(stub.requests) == len(events) + 2
    expected = {(f"/v2/users/{sender}/messages", msg_id): answer for sender, msg_id, answer in events}
    for request in stub.requests[2:]:
        assert request.headers["authorization"] == "QQBot " + TOKEN
        payload = json.loads(request.content)
        assert payload["content"] == expected.pop((request.url.path, payload["msg_id"]))
        assert payload["msg_type"] == 0 and payload["msg_seq"] == 1
    assert not expected


def test_recipient_rejection_does_not_poison_other_user(stub):
    stub.replies.extend([TOKEN_DATA, {"err_code": 40054013}, OK])
    with QQReplyClient(APP, SECRET, None) as client:
        with pytest.raises(QQReplyError) as err:
            client.reply_to(OWNER, MSG, ANSWER, NOW)
        assert err.value.code == "rejected" and not err.value.retryable
        assert client.reply_to(SECOND, MSG, ANSWER, NOW) is True
        with pytest.raises(QQReplyError):
            client.reply_to(OWNER, MSG, ANSWER, NOW)
    assert [req.url.path for req in stub.requests[1:]] == [
        f"/v2/users/{OWNER}/messages",
        f"/v2/users/{SECOND}/messages",
    ]


def test_long_opaque_message_id_survives_token_refresh_and_dedup(stub):
    msg_id = "ROBOT1.0_" + "ab+/Cz" * 1050 + "=="
    stub.replies.extend([TOKEN_DATA, {"err_code": 40011027}, TOKEN_DATA | {"access_token": "new"}, OK])
    with QQReplyClient(APP, SECRET, None) as client:
        assert client.reply_to(SECOND, msg_id, ANSWER, NOW) is True
        assert client.reply_to(SECOND, msg_id, ANSWER, NOW) is False
    assert len(stub.requests) == 4
    for req in stub.requests[1::2]:
        assert req.url.path == f"/v2/users/{SECOND}/messages"
        assert json.loads(req.content) == {
            "msg_id": msg_id,
            "content": ANSWER,
            "msg_seq": 1,
            "msg_type": 0,
        }


@pytest.mark.parametrize(
    "msg_id", ["", None, "x" * (256 * 1024 + 1)], ids=["empty", "missing", "oversize"]
)
def test_explicit_recipient_does_not_allow_unanchored_sends(stub, msg_id):
    with QQReplyClient(APP, SECRET, None) as client, pytest.raises(QQReplyError) as err:
        client.reply_to(OWNER, msg_id, ANSWER, NOW)
    assert err.value.code == "invalid_message" and not stub.requests
