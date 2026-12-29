"""QQNT bridge with synthetic UIDs, isolated files, and fake Unix streams. No QQ or database."""

import asyncio
import hmac
import importlib.util
import io
import json
import os
import re
import stat
import struct
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "integrations" / "server-qq" / "bridge.py"
spec = importlib.util.spec_from_file_location("eqq_bridge", SCRIPT)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

ACCOUNT = "u_Synthetic_Account"
OTHER = "u_Synthetic_Other"
NOW = 1_900_000_000
EVENT = {
    "account": ACCOUNT,
    "group": "1234567890",
    "speaker": "u_Synthetic_Speaker",
    "event_id": "7000000000000000001",
    "time": NOW,
    "text": "青禾读书会周六在图书馆北门集合。",
}


def state(uid=ACCOUNT, client="ready"):
    return {"kind": "state", "client": client, "uid": uid}


def message(**changes):
    return {"kind": "message", "event": {**EVENT, **changes}}


def test_reply_permissions_do_not_restrict_inbox(build, monkeypatch):
    app = build()
    app.receive(state())
    app.chat_config = (b"x" * 32, "87654321", {EVENT["group"]})
    captured = []

    def fake(data, key):
        captured.append(data)
        return "合成回复"

    monkeypatch.setattr(bridge, "generate", fake)

    def ask(event):
        return asyncio.run(app.chat({"kind": "chat", "event": event}))

    tagged = {**EVENT, "mention": True}
    assert not ask(EVENT)["ok"]
    assert not ask({**tagged, "group": "9876543"})["ok"]
    assert app.receive(message(group="9876543"))["ok"]
    assert ask(tagged)["reply"] == "合成回复"
    assert not ask(tagged)["ok"]
    direct = {**EVENT, "direct": True, "group": "", "uin": "87654321"}
    assert not ask({**direct, "mode": "owner"})["ok"]
    assert not ask({**direct, "speaker": ACCOUNT})["ok"]
    assert not ask({**direct, "text": "不要记录私聊"})["ok"]
    assert ask(direct)["ok"]
    assert ask({**direct, "event_id": "555", "uin": ""})["ok"]
    assert [c["mode"] for c in captured] == ["group", "candidate", "friend"]
    assert not any(
        t in str(captured) for t in (ACCOUNT, EVENT["speaker"], "87654321", EVENT["event_id"])
    )
    assert app.counts["pending"] == 1
    app.receive(state(None, "login"))
    assert not ask({**direct, "event_id": "556"})["ok"]


@pytest.fixture
def build(tmp_path, monkeypatch):
    root = tmp_path / "state"
    run = tmp_path / "run"
    root.mkdir()
    run.mkdir()
    monkeypatch.setattr(bridge, "RETRY", (0, 0, 0))

    def make(deliver=None):
        app = bridge.Bridge(
            root, run, clock=lambda: make.time, deliver=deliver or Mock(return_value=("accepted", False))
        )
        app.publish()
        return app

    make.time = NOW
    return make


def read(app):
    app.publish()
    return json.loads(app.status_path.read_text())


async def work(app):
    workers = [asyncio.create_task(app.worker(q)) for q in app.queues]
    try:
        async with asyncio.timeout(4):
            for q in app.queues:
                await q.join()
    finally:
        for t in workers:
            t.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def test_only_ready_binds_permanently_with_no_cleartext_on_disk(build, tmp_path):
    app = build()
    assert read(app)["state"] == "offline"
    assert not app.receive(message())["ok"]
    for phase in ["login", "loaded"]:
        assert app.receive(state(None, phase)) == {"ok": True, "status": phase}
        assert not read(app)["pinned"]
    assert app.receive(state()) == {"ok": True, "status": "ready"}
    assert read(app)["pinned"]
    pin = (app.storage / "account").read_bytes()
    assert re.fullmatch(rb"[0-9a-f]{64}", pin)
    assert len((app.storage / "key").read_bytes()) == 32
    assert app.receive(message())["status"] == "queued"
    assert read(app)["pending"] == 1
    asyncio.run(work(app))
    delivered = app.deliver.call_args.args[0]
    assert delivered["text"] == EVENT["text"]
    assert not any(
        v in str(delivered) for v in [ACCOUNT, EVENT["speaker"], EVENT["group"], EVENT["event_id"]]
    )
    after = build()
    assert not after.receive(message())["ok"]
    assert after.receive(state(OTHER)) == {"ok": False, "status": "mismatch"}
    assert read(after)["state"] == "mismatch"
    assert not after.receive(message(account=OTHER))["ok"]
    assert not after.receive(message())["ok"]
    assert (after.storage / "account").read_bytes() == pin
    assert after.receive(state())["ok"]
    assert after.receive(message())["ok"]
    asyncio.run(work(after))
    assert after.deliver.call_args.args[0] == delivered
    status = read(after)
    assert status["accepted"] == 1 and status["pending"] == 0 and status["seen_at"] == NOW
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert sorted(p.name for p in files) == ["account", "key", "status.json"]
    for file in files:
        if os.name == "posix":
            assert stat.S_IMODE(file.stat().st_mode) == 0o600
        assert not any(
            v.encode() in file.read_bytes() for v in [ACCOUNT, OTHER, EVENT["text"], EVENT["speaker"]]
        )


@pytest.mark.parametrize("file", ["key", "account"])
def test_corrupt_or_missing_secret_does_not_rebind(build, file):
    app = build()
    app.receive(state())
    (app.storage / file).write_bytes(b"invalid")
    with pytest.raises(ValueError):
        build()
    if file == "key":
        (app.storage / "key").unlink()
        with pytest.raises(ValueError):
            build()


@pytest.mark.parametrize(
    "doc",
    [
        None,
        [],
        {},
        {"kind": "other"},
        state(None),
        state(123),
        state("u_bad"),
        state(ACCOUNT, "online"),
        {**state(), "extra": None},
        message(),
        {"kind": "message", "event": None},
    ],
)
def test_untrusted_envelope_never_claims_an_account(build, doc):
    app = build()
    assert app.receive(doc) == {"ok": False, "status": "rejected"}
    assert not (app.storage / "account").exists()
    assert read(app)["pending"] == 0


def test_stale_or_mismatched_uid_cannot_enqueue_or_resume_previous_work(build):
    app = build()
    app.receive(state())
    for doc in [
        message(account=OTHER),
        message(speaker=ACCOUNT),
        message(time=NOW - 6),
        message(time=NOW + 4),
        message(msg="unexpected"),
        message(text="不要记下这条"),
        {**message(), "id": "field"},
    ]:
        assert not app.receive(doc)["ok"]
    assert app.receive(message())["ok"]
    build.time += 36
    assert not app.receive(message(event_id="77", time=build.time))["ok"]
    assert read(app)["state"] == "offline"
    assert app.receive(state())["ok"]
    assert app.receive(message(event_id="78", time=build.time))["ok"]
    assert app.receive(state(OTHER))["status"] == "mismatch"
    assert app.receive(state())["ok"]
    asyncio.run(work(app))
    assert not app.deliver.called
    assert app.counts["pending"] == 0


def test_replay_conflicting_and_out_of_order_events_are_scoped_and_bounded(build, monkeypatch):
    app = build()
    app.receive(state())
    assert app.receive(message()) == {"ok": True, "status": "queued"}
    assert app.receive(message()) == {"ok": True, "status": "duplicate"}
    assert not app.receive(message(text="修改内容"))["ok"]
    assert not app.receive(message(event_id="4", time=NOW - 1))["ok"]
    assert app.receive(message(event_id="5"))["ok"]
    assert app.receive(message(group="19999", event_id="4", time=NOW - 1))["ok"]
    assert app.receive(message(speaker=OTHER, event_id="4", time=NOW - 1))["ok"]
    monkeypatch.setattr(bridge, "CAPACITY", 4)
    assert app.receive(message(event_id="6")) == {"ok": False, "status": "busy"}
    assert app.counts["pending"] == 4
    asyncio.run(work(app))
    assert app.deliver.call_count == 4
    assert app.receive(message())["status"] == "duplicate"
    assert app.counts["duplicate"] == 2


@pytest.mark.parametrize(
    "outcomes,final",
    [
        (["retry", "accepted"], "accepted"),
        (["retry", "retry", "duplicate"], "duplicate"),
        (["retry", "retry", "retry"], "failed"),
        (["rejected"], "rejected"),
    ],
)
def test_only_retry_transient_errors_same_projection(build, outcomes, final):
    deliver = Mock(side_effect=[(code, code == "accepted") for code in outcomes])
    app = build(deliver)
    app.receive(state())
    app.receive(message())
    asyncio.run(work(app))
    assert deliver.call_count == len(outcomes)
    assert all(call.args[0] == deliver.call_args.args[0] for call in deliver.call_args_list)
    assert app.counts[final] == 1 and app.counts["pending"] == 0
    assert app.counts["replica_pending"] == int(final == "accepted")
    if final == "rejected":
        assert not app.receive(message())["ok"]
    if final == "failed":
        assert app.receive(message())["status"] == "queued"


def test_slow_delivery_does_not_block_heartbeat_or_leak_provider_errors(build, capsys):
    started = threading.Event()
    release = threading.Event()

    def deliver(_):
        started.set()
        if not release.wait(3):
            pytest.fail("heartbeat blocked")
        raise RuntimeError(EVENT["text"])

    async def scenario(app):
        task = asyncio.create_task(work(app))
        try:
            async with asyncio.timeout(2):
                while not started.is_set():
                    await asyncio.sleep(0.01)
                build.time += 10
                assert app.receive(state())["ok"]
                assert read(app)["pending"] == 2 and read(app)["seen_at"] == build.time
                assert app.receive(state(None, "login"))["ok"]
        finally:
            release.set()
            await task

    app = build(deliver)
    app.receive(state())
    app.receive(message())
    app.receive(message(event_id="2"))
    asyncio.run(scenario(app))
    assert read(app)["failed"] == 1 and read(app)["rejected"] == 1
    captured = capsys.readouterr()
    assert EVENT["text"] not in captured.err + captured.out


def stream(app, monkeypatch, raw, user=1234):
    monkeypatch.setattr(bridge.socket, "SO_PEERCRED", 17, raising=False)

    class Writer:
        def __init__(self):
            self.sent = b""
            self.closed = False

        def get_extra_info(self, key):
            assert key == "socket"
            return self

        def getsockopt(self, level, opt, n):
            assert (level, opt, n) == (bridge.socket.SOL_SOCKET, 17, 12)
            return struct.pack("3i", 500, user, 999)

        def write(self, body):
            self.sent += body

        async def drain(self):
            pass

        def close(self):
            self.closed = True

    async def run():
        reader = asyncio.StreamReader(limit=bridge.MAX_LINE)
        writer = Writer()
        reader.feed_data(raw)
        reader.feed_eof()
        await bridge.handle(reader, writer, app, 1234)
        assert writer.closed and app.connections == 0
        if writer.sent:
            assert writer.sent.count(b"\n") == 1
            assert ACCOUNT.encode() not in writer.sent
            return json.loads(writer.sent)

    return asyncio.run(run())


def test_only_authorized_peer_can_pin_one_frame_per_connection(build, monkeypatch):
    app = build()
    doc = json.dumps(state()).encode() + b"\n"
    assert stream(app, monkeypatch, doc, user=1235) is None
    assert not read(app)["pinned"]
    assert stream(app, monkeypatch, doc + json.dumps(message()).encode() + b"\n") == {
        "ok": True,
        "status": "ready",
    }
    assert read(app)["pinned"] and not app.counts["pending"]
    assert stream(app, monkeypatch, json.dumps(message()).encode() + b"\n")["status"] == "queued"


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\n",
        b"{\n",
        b"{}",
        b"[]\n",
        b"1" * 20000 + b"\n",
        b"[" * 1200 + b"]" * 1200 + b"\n",
        b'{"kind":"state","client":"login","client":"ready","uid":"u_OneUser"}\n',
    ],
)
def test_malformed_duplicate_keys_truncated_and_oversized_frame(build, monkeypatch, raw):
    app = build()
    assert stream(app, monkeypatch, raw) == {"ok": False, "status": "rejected"}
    assert not read(app)["pinned"]


RECEIPT = b'{"id":2,"status":"pending","duplicate":false}'


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, RECEIPT, "accepted"),
        (200, RECEIPT.replace(b"false", b"true"), "duplicate"),
        (200, b"{}", "retry"),
        (200, b"x" * 5000, "retry"),
        (503, b"busy", "retry"),
        (429, b"rate", "retry"),
        (400, b"declined", "rejected"),
        (409, b"blocked", "rejected"),
        (302, b"moved", "rejected"),
    ],
)
def test_http_transport_fixed_private_socket_path_headers_and_bounded_reply(
    monkeypatch, status, body, expected
):
    wire = Mock()
    wire.makefile.return_value = io.BytesIO(
        f"HTTP/1.1 {status} result\r\nContent-Length: {len(body)}\r\n".encode()
        + b"X-Everything-Replica: pending\r\nConnection: close\r\n\r\n"
        + body
    )
    create = Mock(return_value=wire)
    monkeypatch.setattr(bridge.socket, "AF_UNIX", 987, raising=False)
    monkeypatch.setattr(bridge.socket, "socket", create)
    assert bridge.post({"text": EVENT["text"]}) == (expected, expected in {"accepted", "duplicate"})
    create.assert_called_once_with(987, bridge.socket.SOCK_STREAM)
    wire.connect.assert_called_once_with("/run/everything-ui/web.sock")
    packet = b"".join(c.args[0] for c in wire.sendall.call_args_list)
    assert packet.startswith(b"POST /api/longhun/ingest HTTP/1.1\r\nHost: 127.0.0.1:18428\r\n")
    assert b"Content-Type: application/json\r\n" in packet
    assert json.loads(packet.split(b"\r\n\r\n", 1)[1]) == {"text": EVENT["text"]}


@pytest.mark.parametrize(
    "ticket,verdict,expected",
    [
        (None, None, "测试回复"),  # Older app or unapproved candidate.
        ("d" * 64, True, "测试回复"),
        ("d" * 64, False, ""),
        ("d" * 64, 1, ""),
        ("malformed", None, ""),
    ],
)
def test_owner_answer_rechecked_before_handoff_without_replaying_chat(
    monkeypatch, ticket, verdict, expected
):
    data = {
        "mode": "candidate",
        "account": "a" * 64,
        "peer": "b" * 64,
        "event_id": "c" * 64,
        "text": "合成消息",
    }
    calls = []
    key = bytes(range(32))

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, payload, headers):
            calls.append(path)
            self.body = json.loads(payload)
            tag = hmac.digest(key, headers["X-Eqq-Time"].encode() + b"\n" + payload, "sha256").hex()
            assert headers["X-Eqq-Signature"] == tag and method == "POST"

        def getresponse(self):
            response = Mock(status=200)
            if calls[-1] == "/api/secondary/chat":
                assert self.body == data
                response.getheader.return_value = ticket
                response.read.return_value = json.dumps({"reply": "测试回复"}).encode()
            else:
                assert calls[-1] == "/api/secondary/delivery"
                assert self.body == {k: data[k] for k in ("account", "peer", "event_id")} | {
                    "delivery": ticket
                }
                response.read.return_value = json.dumps({"current": verdict}).encode()
            return response

        def close(self):
            pass

    monkeypatch.setattr(bridge, "_Everything", Connection)
    assert bridge.generate(data, key) == expected
    assert calls == ["/api/secondary/chat"] + (
        ["/api/secondary/delivery"] if verdict is not None else []
    )
