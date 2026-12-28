"""Scripted QQ gateway tests. No account, network transport or wall-clock waits."""

import asyncio
import json
import logging
import subprocess
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.frames import Close
from websockets.http11 import Response

from everything import qq_gateway as qq
from everything.qq_reply import QQReplyError

URL = "wss://api.sgroup.qq.com/websocket"
TOKEN = "mock-private-token"
SID = "mock-private-session"
PRIVATE = "mock-private-message"
HELLO = {"op": 10, "d": {"heartbeat_interval": 45000}}
READY = {"op": 0, "t": "READY", "s": 1, "d": {"session_id": SID, "user": {"username": "测试机器人"}}}
MESSAGE = {"op": 0, "t": "C2C_MESSAGE_CREATE", "s": 2, "d": {"content": PRIVATE}}


def closed(code):
    return ConnectionClosed(Close(code, PRIVATE), None)


class Clock:
    """Only replace this module's asyncio references. No global event-loop changes."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []
        self.timeouts = []

    def get_running_loop(self):
        return self

    def time(self):
        return self.now

    async def wait_for(self, task, timeout):
        self.timeouts.append(timeout)
        try:
            return await task
        except TimeoutError:
            self.now += timeout
            raise

    async def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay

    async def to_thread(self, function, *args):
        return function(*args)


class Socket:
    def __init__(self, *frames, handshake_error=None):
        self.frames = deque(frames)
        self.handshake_error = handshake_error
        self.sent = []
        self.closed = False

    async def __aenter__(self):
        if self.handshake_error is not None:
            self.closed = True
            raise self.handshake_error
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def recv(self):
        assert self.frames, "unexpected receive"
        frame = self.frames.popleft()
        if isinstance(frame, BaseException):
            raise frame
        return frame if isinstance(frame, str) else json.dumps(frame)

    async def send(self, raw):
        self.sent.append(json.loads(raw))


@pytest.fixture
def harness(monkeypatch, caplog, capsys):
    clock = Clock()
    monkeypatch.setattr(qq, "asyncio", clock)
    monkeypatch.setattr(qq, "random", SimpleNamespace(random=lambda: 0.25))
    monkeypatch.setattr(qq.DirectConnection, "create_connection", AsyncMock(side_effect=AssertionError))
    caplog.set_level(logging.DEBUG)
    reports, messages, names, options = [], [], [], []

    def run(*steps):
        pending = deque(steps)

        def credentials():
            assert pending, "unexpected reconnect"
            first = pending.popleft()
            if isinstance(first, Exception):
                raise first
            return URL, TOKEN + str(len(options))

        sockets = deque(step for step in steps if isinstance(step, Socket))

        def dial(url, **kwargs):
            assert url == URL
            options.append(kwargs)
            return sockets.popleft()

        asyncio.run(
            qq.gateway(
                SimpleNamespace(gateway=credentials),
                names.append,
                messages.append,
                lambda state, message: reports.append((state, message)),
                dial=dial,
            )
        )
        assert not pending and not sockets
        assert all(step.closed for step in steps if isinstance(step, Socket))

    yield SimpleNamespace(
        run=run, clock=clock, reports=reports, messages=messages, names=names, options=options
    )
    streams = capsys.readouterr()
    for value in (TOKEN, SID, PRIVATE):
        assert value not in caplog.text + streams.out + streams.err + repr(reports)


def test_web_server_setup_cannot_reenable_qq_wire_logs():
    # Use the startup order in run.py, without changing the test runner's logging.
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import logging
import uvicorn
from everything.qq_gateway import NO_LOG
uvicorn.Config(object(), log_level="warning", access_log=False, proxy_headers=False, ws="none")
assert NO_LOG.disabled and not NO_LOG.isEnabledFor(logging.CRITICAL)
""",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=30,
    )


def test_identify_accepts_only_private_dispatches_after_ready(harness):
    ws = Socket(
        HELLO,
        MESSAGE,
        READY,
        MESSAGE,
        MESSAGE | {"t": "GROUP_AT_MESSAGE_CREATE", "s": 3},
        MESSAGE | {"t": "DIRECT_MESSAGE_CREATE", "s": 4},
        MESSAGE | {"op": False, "s": 5},
        {"op": 1},
        closed(4014),
    )
    harness.run(ws)
    assert harness.names == ["测试机器人"] and harness.messages == [MESSAGE]
    identify, beat = ws.sent
    assert identify["op"] == 2
    assert identify["d"]["token"] == "QQBot " + TOKEN + "0"
    assert identify["d"]["intents"] == 1 << 25
    assert identify["d"]["shard"] == [0, 1]
    assert beat == {"op": 1, "d": 4}
    (opts,) = harness.options
    assert opts["proxy"] is None and opts["compression"] is None and opts["ping_interval"] is None
    assert opts["max_size"] == 256 * 1024 and opts["open_timeout"] > 0
    assert not opts["logger"].isEnabledFor(logging.CRITICAL)
    assert SID not in repr(qq.Session(session_id=SID))


@pytest.mark.parametrize(
    "hello",
    [
        [],
        {"op": 0, "d": HELLO["d"]},
        {"op": 10.0, "d": HELLO["d"]},
        {"op": 10},
        {"op": 10, "d": []},
        *({"op": 10, "d": {"heartbeat_interval": value}} for value in (None, True, 999, 300001, "1000")),
    ],
)
def test_bad_hello_rejected_before_identification(harness, hello):
    ws = Socket(hello)
    with pytest.raises(ValueError):
        asyncio.run(qq.listen(ws, TOKEN, qq.Session(), harness.names.append, harness.messages.append))
    assert not ws.sent


def test_initial_auth_timeout_without_acknowledgement_of_login(harness):
    ws = Socket(HELLO, TimeoutError())
    with pytest.raises(TimeoutError):
        asyncio.run(qq.listen(ws, TOKEN, qq.Session(), harness.names.append, harness.messages.append))
    assert harness.clock.timeouts == [15, 30]
    assert len(ws.sent) == 1 and not harness.names


@pytest.mark.parametrize("data", [None, [], {}, {"session_id": ""}, {"session_id": 1}])
def test_invalid_ready_never_marks_bot_as_online(harness, data):
    ws = Socket(HELLO, READY | {"d": data})
    with pytest.raises(ValueError):
        asyncio.run(qq.listen(ws, TOKEN, qq.Session(), harness.names.append, harness.messages.append))
    assert not harness.names


def test_dispatch_failure_cannot_advance_resume_sequence(harness):
    session = qq.Session()
    ws = Socket(HELLO, READY, MESSAGE)
    with pytest.raises(OSError):
        asyncio.run(
            qq.listen(ws, TOKEN, session, harness.names.append, Mock(side_effect=OSError(PRIVATE)))
        )
    assert session.seq == 1


def test_heartbeat_ack_lapse_reconnects_and_resumes_before_resumed(harness):
    first = Socket(
        {"op": 10, "d": {"heartbeat_interval": 1500}},
        TimeoutError(),
        {"op": 11},
        READY,
        TimeoutError(),
        {"op": 11},
        MESSAGE,
        TimeoutError(),
        TimeoutError(),
    )
    replay = MESSAGE | {"s": 3}
    second = Socket(HELLO, replay, {"op": 0, "t": "RESUMED", "s": 4}, {"op": 1}, closed(4013))
    harness.run(first, second)
    assert first.sent[1:] == [{"op": 1, "d": value} for value in (None, 1, 2)]
    assert harness.clock.sleeps == [2.25] and harness.clock.now == 4 * 1.5 + 2.25
    assert second.sent == [
        {"op": 6, "d": {"session_id": SID, "seq": 2, "token": "QQBot " + TOKEN + "1"}},
        {"op": 1, "d": 4},
    ]
    assert harness.names == ["测试机器人"] * 2 and harness.messages == [MESSAGE, replay]
    assert [state for state, _ in harness.reports] == ["offline", "error"]


def test_server_reconnect_and_invalid_resume_fall_back_to_fresh_identify(harness):
    first = Socket(HELLO, READY, {"op": 7})
    second = Socket(HELLO, {"op": 9})
    third = Socket(HELLO, {"op": 9})
    harness.run(first, second, third)
    assert [ws.sent[0]["op"] for ws in (first, second, third)] == [2, 6, 2]
    assert "session_id" not in third.sent[0]["d"]
    assert harness.clock.sleeps == [2.25, 4.25] and harness.reports[-1][0] == "error"


def test_repeated_short_drops_stop_reusing_stale_session(harness):
    first = Socket(HELLO, READY, {"op": 7})
    second = Socket(HELLO, closed(4009))
    third = Socket(HELLO, closed(4009))
    last = Socket(HELLO, {"op": 9})
    harness.run(first, second, third, last)
    assert [ws.sent[0]["op"] for ws in (first, second, third, last)] == [2, 6, 6, 2]


def test_stable_connection_resets_backoff(harness):
    ack = {"op": 11}
    stable = Socket(HELLO, READY, *([TimeoutError(), ack] * 3), {"op": 7})
    harness.run(Socket(OSError(PRIVATE)), stable, Socket(HELLO, closed(4914)))
    assert harness.clock.sleeps == [2.25, 2.25]


@pytest.mark.parametrize("code", [4001, 4002, 4010, 4011, 4012, 4013, 4014, 4914, 4915])
def test_terminal_closures_are_not_retried_or_logged(harness, code):
    harness.run(Socket(HELLO, closed(code)))
    assert not harness.clock.sleeps
    ((state, detail),) = harness.reports
    assert state == "error" and str(code) in detail


@pytest.mark.parametrize(
    "code,next_op", [(4006, 2), (4007, 2), (4008, 6), (4009, 6), (4900, 2), (4913, 2)]
)
def test_gateway_close_codes_choose_resume_or_identify(harness, code, next_op):
    second = Socket(HELLO, closed(4914))
    harness.run(Socket(HELLO, READY, closed(code)), second)
    assert second.sent[0]["op"] == next_op
    assert harness.clock.sleeps == [2.25]


def test_backoff_is_bounded_and_bad_credentials_stop_retries(harness):
    harness.run(
        QQReplyError("network"),
        QQReplyError("rate_limited"),
        QQReplyError("server_error"),
        Socket(OSError(PRIVATE)),
        Socket(WebSocketException(PRIVATE)),
        Socket("invalid " + PRIVATE),
        Socket(TimeoutError()),
        QQReplyError("credentials"),
    )
    assert harness.clock.sleeps == [2.25, 4.25, 8.25, 16.25, 32.25, 60.25, 60.25]
    assert [state for state, _ in harness.reports] == ["offline"] * 7 + ["error"]


def test_cancel_closes_connection_without_retry(harness):
    ws = Socket(HELLO, READY, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        harness.run(ws)
    assert ws.closed and not harness.reports and not harness.clock.sleeps


@pytest.mark.parametrize("status", [300, 301, 302, 303, 307, 308, 399, 401, 403, 404])
def test_permanent_http_handshake_errors_stop_reconnect(harness, status):
    error = InvalidStatus(
        Response(status, PRIVATE, Headers({"Location": "wss://example.invalid/" + TOKEN}))
    )
    socket = Socket(handshake_error=error)
    harness.run(socket)
    assert not socket.sent
    assert harness.clock.sleeps == []
    assert len(harness.reports) == 1 and harness.reports[0][0] == "error"


def test_temporary_http_failure_waits_before_new_handshake(harness):
    unavailable = Socket(handshake_error=InvalidStatus(Response(503, PRIVATE, Headers())))
    harness.run(unavailable, Socket(HELLO, READY, closed(4014)))
    assert not unavailable.sent and harness.clock.sleeps == [2.25]
    assert harness.names == ["测试机器人"]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_handshake_redirects_never_dial_another_target(harness, status):
    target = "wss://example.invalid/" + PRIVATE
    response = Response(status, "Redirect", Headers({"Location": target}))
    error = InvalidStatus(response)
    transport = Mock()
    handshake = AsyncMock(side_effect=error)
    fake = SimpleNamespace(transport=transport, handshake=handshake)

    async def attempt():
        dial = qq.DirectConnection(URL, proxy=None, logger=qq.NO_LOG)
        dial.create_connection = AsyncMock(return_value=fake)
        with pytest.raises(InvalidStatus) as caught:
            await dial
        assert caught.value is error and dial.uri == URL
        dial.create_connection.assert_awaited_once()
        handshake.assert_awaited_once()
        transport.abort.assert_called_once()

    asyncio.run(attempt())
