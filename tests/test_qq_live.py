"""Integration of pairing, trusted QQ dispatch, shared web memory and HTTP replies. Offline."""

import asyncio
import json
import sys
import time
from dataclasses import replace

import httpx
import pytest
from starlette.testclient import TestClient

from everything.generator import ModelError
from everything.memory import Memory
from everything.qq_config import Bot, Settings, contact_card
from everything.qq_live import PAIRED, UNAVAILABLE, QQService, _parse, iso, short_reply
from everything.qq_reply import QQReplyClient
from everything.webapp import create_app
from examples.qq_official import private_message

BOT = Bot("123456789", "fake-credential-for-tests")
ME = "test-owner-open-id"
TEXT = "我把摄影项目起名为海燕画册。"


def event(text, mid="test-msg-1", owner=ME, **extra):
    return {
        "op": 0,
        "t": "C2C_MESSAGE_CREATE",
        "id": "unrelated-envelope-id",
        "d": {
            "id": mid,
            "timestamp": iso(time.time() - 1),
            "author": {"user_openid": owner, "bot": False},
            "message_type": 0,
            "content": text,
            "message_scene": {"ext": ["msg_idx=REFIDX_123==", "auth_token=unused-metadata"]},
            **extra,
        },
    }


class FakeSettings:
    def __init__(self, bot=BOT):
        self.saved = bot

    def save(self, bot):
        self.saved = bot

    def load(self):
        return self.saved


class ChatModel:
    name = "synthetic"
    local = False

    def __init__(self):
        self.prompts = []

    def status(self):
        return {"ready": True, "local": False, "model": self.name}

    def complete(self, messages, **opts):
        self.prompts.append(messages)
        if messages[-1]["content"] == "模拟故障":
            raise ModelError("Secret failure details")
        return "收到。"


class Local:
    name = "synthetic-local"
    local = True

    def __init__(self):
        self.seen = []

    def status(self):
        return {"ready": True, "local": True, "model": self.name}

    def complete(self, messages, **opts):
        self.seen.append(json.loads(messages[-1]["content"])["原文"])
        return json.dumps({"kind": "note", "summary": "用户的摄影项目是海燕画册。"})


async def connect(client, ready, receive, report):
    ready("测试机器人")
    await asyncio.Event().wait()


class Harness:
    def __init__(self, store=None):
        self.store = store or FakeSettings()
        self.outbox = []
        self.paths = []
        self.main = ChatModel()
        self.local = Local()
        self.bridge = QQService(settings=self.store, client_factory=self.client, connect=connect)

    def client(self, *args):
        def http(request):
            if request.url.path.endswith("/getAppAccessToken"):
                return httpx.Response(200, json={"access_token": "stub-token", "expires_in": 7200})
            self.paths.append(request.url.path)
            body = json.loads(request.content)
            self.outbox.append(body)
            return httpx.Response(200, json={"id": "fake-reply"})

        return QQReplyClient(*args, transport=httpx.MockTransport(http))

    def web(self, tmp_path):
        memory = Memory(tmp_path / "isolated.db")
        app = create_app(memory, self.main, summary_model=self.local, qq=self.bridge)
        return TestClient(app, base_url="http://127.0.0.1:18428")

    def submit(self, web, *events):
        async def run():
            for e in events:
                self.bridge.receive(e)
            await asyncio.wait_for(self.bridge.queue.join(), 8)

        web.portal.call(run)


def test_direct_private_chat_no_command_no_cross_delivery(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    harness = Harness(FakeSettings(replace(BOT, mode="open")))
    with harness.web(tmp_path) as web:
        s = web.get("/api/status").json()["qq"]
        assert s["state"] == "connected" and s["mode"] == "open" and not s["paired"]
        assert web.post("/api/qq/pairing", json={}).status_code == 400
        harness.submit(web, event("绑定 ABCDE-22222"), event(TEXT) | {"t": "GROUP_AT_MESSAGE_CREATE"})
        assert not harness.outbox and not harness.main.prompts
        harness.submit(web, event(TEXT), event(TEXT, owner="another"), event(TEXT))
        assert harness.paths == [f"/v2/users/{ME}/messages", "/v2/users/another/messages"]
        assert len(harness.outbox) == len(harness.main.prompts) == 2
        assert len(web.get("/api/chats").json()["items"]) == 2
        assert all(t["channel"] == "qq" for t in web.get("/api/chats").json()["items"])
        assert all(len(p) == 2 for p in harness.main.prompts)
        assert not harness.store.saved.owner
        s = web.get("/api/status").json()["qq"]
        assert s["last_private_at"] and s["last_replied_at"] and not s["pair_hint"]
        assert "another" not in str(s) and ME not in str(s)
        assert all(x["msg_id"] == "test-msg-1" and x["msg_seq"] == 1 for x in harness.outbox)


def test_only_official_verified_owner_can_use_memory(tmp_path, monkeypatch):
    from everything import identity

    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    harness = Harness(FakeSettings(replace(BOT, mode="open")))
    with harness.web(tmp_path) as web:
        memory = harness.bridge.chat.memory
        memory.capture("海燕画册的暗号是蓝湖。")
        harness.submit(web, event("海燕画册的暗号是什么？"))
        assert "蓝湖" not in str(harness.main.prompts)
        assert "海燕画册" not in web.get("/api/chats").text
        thread = harness.bridge.thread_id
        code = identity.begin(memory, thread, 0)["code"]
        harness.submit(web, event(code, "proof"), event("海燕画册的暗号是什么？", "after"))
        assert identity.status(memory)["thread_id"] == thread
        assert "蓝湖" in str(harness.main.prompts[-1])
        assert "待确认的官方" not in str(harness.main.prompts[-1])
        harness.submit(web, event("海燕画册的暗号是什么？", "other", "another"))
        assert "蓝湖" not in str(harness.main.prompts[-1])
        identity.revoke(memory, identity.status(memory)["revision"])
        harness.submit(web, event("海燕画册的暗号是什么？", "revoked"))
        assert "蓝湖" not in str(harness.main.prompts[-1])
        assert len(harness.main.prompts) == 4


def test_realistic_lifecycle_and_public_boundaries(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_DAILY_PROMPT_FILE", raising=False)
    harness = Harness()
    endpoint = "/api/qq/pairing"
    with harness.web(tmp_path) as web:
        assert web.get("/api/status").json()["qq"]["state"] == "pairing"
        assert web.get(endpoint).status_code in (404, 405)
        assert web.post(endpoint, json={"owner": ME}).status_code == 400
        assert web.post(endpoint, json={}, headers={"Origin": "https://example.com"}).status_code == 403
        assert web.post(endpoint, json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert web.post(endpoint, content="{}").status_code == 415
        harness.submit(web, event("绑定 AAAAA-BBBBB"), event(TEXT))
        assert not harness.outbox and not harness.main.prompts and not harness.store.saved.owner
        issued = web.post(endpoint, json={})
        assert issued.headers["cache-control"] == "no-store"
        command = issued.json()["command"]
        assert command.startswith("绑定 ") and web.post(endpoint, json={}).json() == issued.json()
        assert command not in web.get("/api/status").text

        wrong = command[:-1] + ("A" if command[-1] != "A" else "B")
        harness.submit(
            web,
            event(wrong),
            event(command, timestamp=iso(time.time() - 120)),
            event(command, attachments=[{}]),
            event(command) | {"t": "GROUP_AT_MESSAGE_CREATE"},
        )
        assert not harness.store.saved.owner and not harness.outbox
        assert not web.get("/api/chats").json()["items"]
        harness.submit(web, event(command), event(command), event(command, owner="other"))
        assert harness.store.saved.owner == ME
        assert web.post(endpoint, json={}).status_code == 400
        assert harness.outbox == [
            {"msg_type": 0, "content": PAIRED, "msg_id": "test-msg-1", "msg_seq": 1}
        ]
        assert not harness.main.prompts and not harness.local.seen
        assert not web.get("/api/chats").json()["items"]
        assert not harness.bridge.code
        harness.submit(web, event(TEXT, "id2", owner="other"), event(TEXT, "id2"), event(TEXT, "id2"))
        assert len(harness.outbox) == 2 and harness.outbox[1]["msg_id"] == "id2"
        assert len(harness.main.prompts) == 1
        qq = web.get("/api/status").json()["qq"]
        assert qq["paired"] and qq["state"] == "connected" and qq["last_replied_at"]
        thread_url = "/api/chats/" + qq["thread_id"]
        deadline = time.monotonic() + 5
        while web.get(thread_url).json()["turns"][0]["summary_status"] in ("pending", "processing"):
            assert time.monotonic() < deadline
            time.sleep(0.03)
        thread = web.get(thread_url).json()
        assert thread["channel"] == "qq" and thread["turns"][0]["quote"] == TEXT
        assert harness.local.seen == [TEXT]
        assert web.get("/api/memories").json()["items"][0]["conversation"]["channel"] == "qq"
        for private in (
            ME,
            BOT.secret,
            BOT.app_id,
            "unused-metadata",
            command,
            "test-msg-1",
            "REFIDX_123",
        ):
            assert private not in str([harness.main.prompts, harness.local.seen, thread, qq])
        assert web.post(
            "/api/chat",
            json={
                "message": "我的摄影项目叫什么？",
                "request_id": "web",
                "remember": False,
                "use_go": True,
            },
        ).is_success
        assert TEXT in harness.main.prompts[-1][0]["content"]

    # The protected owner and conversation survive restarts. No binding message is resent.
    restarted = Harness(harness.store)
    with restarted.web(tmp_path) as web:
        assert web.get("/api/status").json()["qq"]["state"] == "connected"
        restarted.submit(web, event(TEXT, "id2"), event(TEXT, "id3", owner="outsider"))
        assert not restarted.outbox and not restarted.main.prompts
        restarted.submit(web, event("模拟故障", "id4"), event("模拟故障", "id4"))
        assert restarted.outbox == [
            {"msg_type": 0, "content": UNAVAILABLE, "msg_id": "id4", "msg_seq": 1}
        ]
        assert "Secret failure" not in web.get("/api/status").text
        assert len(restarted.main.prompts) == 1


def test_expiry_pause_and_rebinding(tmp_path):
    harness = Harness()
    with harness.web(tmp_path) as web:
        endpoint = "/api/qq/pairing"
        command = web.post(endpoint, json={}).json()["command"]
        harness.bridge.deadline = time.monotonic() - 1
        harness.submit(web, event(command))
        assert not harness.outbox and harness.store.saved == BOT
        next_code = web.post(endpoint, json={}).json()["command"]
        assert next_code != command
        harness.store.save(replace(BOT, enabled=False))
        harness.submit(web, event(next_code))
        web.portal.call(harness.bridge._configure)
        assert not harness.outbox and web.get("/api/status").json()["qq"]["state"] == "offline"
        assert web.post(endpoint, json={}).status_code == 400
        harness.store.save(BOT)
        web.portal.call(harness.bridge._configure)
        assert web.get("/api/status").json()["qq"]["state"] == "pairing"
        harness.submit(web, event(next_code))
        assert not harness.outbox and not harness.store.saved.owner


@pytest.mark.parametrize(
    "extra",
    [
        {"author": {"user_openid": ".."}},
        {"author": {"user_openid": ME, "bot": True}},
        {"author": {"id": ME}},
        {"author": {"user_openid": "another"}},
        {"message_type": 104},
        {"message_type": False},
        {"message_type": 103},
        {"attachments": [{"url": "fake"}]},
        {"channel_id": "fake"},
        {"group_id": "fake"},
        {"message_scene": {"ext": ["msg_idx=X", "msg_idx=Y"]}},
        {"message_scene": {"ext": [3]}},
        {"timestamp": None},
        {"timestamp": iso(time.time() - 4000)},
        {"timestamp": iso(time.time() + 3600)},
        {"timestamp": "2026-01-01"},
        {"id": None},
        {"content": BOT.secret},
        {"content": "AppSecret=sample"},
        {"content": " "},
        {"content": "x" * 3001},
    ],
)
def test_rejects_untrusted_or_non_text_before_model(extra):
    assert _parse(event(TEXT, **extra), replace(BOT, owner=ME)) is None


def test_gateway_dispatch_preserves_base64_padding_and_ignores_extra_metadata():
    e = event(TEXT)
    paired = replace(BOT, owner=ME)
    incoming = _parse(e, paired)[1]
    trusted = e | {"app_id": BOT.app_id, "gateway_verified": True}
    trusted["d"]["message_scene"]["ext"] = {"msg_idx": "REFIDX_123=="}
    assert incoming.message == private_message(trusted, ME, BOT.app_id)
    assert _parse(e | {"app_id": "123"}, BOT) is None
    assert _parse(e | {"t": "DIRECT_MESSAGE_CREATE"}, BOT) is None
    assert _parse(e | {"op": 1}, BOT) is None
    del e["d"]["message_type"]
    assert _parse(e, paired)[1].message == incoming.message


def test_pairing_diagnostics_and_scene_compatibility(tmp_path):
    harness = Harness()
    with harness.web(tmp_path) as web:
        endpoint = "/api/qq/pairing"
        harness.submit(web, event("你好"))
        info = web.get("/api/status").json()["qq"]
        assert info["last_private_at"] and "生成" in info["pair_hint"]
        assert "你好" not in str(info) and ME not in str(info)
        first = web.post(endpoint, json={}).json()["command"]
        harness.submit(web, event("你好"))
        assert "完整命令" in web.get("/api/status").json()["qq"]["pair_hint"]
        harness.submit(web, event(first, attachments=[{"url": "private"}]))
        assert "附件" in web.get("/api/status").json()["qq"]["pair_hint"]
        assert not harness.outbox and not harness.main.prompts
        harness.bridge.report("offline", "test resume")
        harness.submit(
            web,
            event(
                first.replace("-", "—") + "\u200b", channel_id="", message_scene={"ext": "opaque data"}
            ),
        )
        assert harness.store.saved.owner == ME and len(harness.outbox) == 1
        harness.submit(
            web, event(TEXT, "mid2", message_scene={"ext": ["msg_idx=REFIDX_" + "A" * 240 + "=="]})
        )
        assert len(harness.outbox) == 2 and len(harness.main.prompts) == 1
        assert "REFIDX" not in str(harness.main.prompts)
        assert not web.get("/api/status").json()["qq"]["pair_hint"]


def test_long_response_splits_no_surrogate_or_secret():
    assert short_reply("你好") == "你好"
    text = short_reply("😀" * 3000)
    assert len(text.encode("utf-16-le")) <= 10000 and "全文" in text
    assert "example-key" not in short_reply("api_key=example-key")


def test_card_uses_official_public_bot_identity_only(tmp_path):
    target = tmp_path / "contact.png"
    allowed = (
        f"https://qun.qq.com/qunpro/robot/qunshare?robot_appid={BOT.app_id}&robot_uin=1234&biz_type=0"
    )
    link = allowed

    def platform(request):
        if request.url.path.endswith("/getAppAccessToken"):
            return httpx.Response(200, json={"access_token": "test-secret-token", "expires_in": 7200})
        assert request.method == "GET" and request.url.path == "/users/@me"
        return httpx.Response(200, json={"share_url": link})

    contact_card(BOT, target, transport=httpx.MockTransport(platform))
    assert target.read_bytes().startswith(b"\x89PNG")
    for link in (
        allowed.replace("qun.qq.com", "example.com"),
        allowed.replace(BOT.app_id, "22222"),
        allowed + "&password=9999",
        None,
    ):
        with pytest.raises(ValueError):
            contact_card(BOT, tmp_path / "wrong.png", transport=httpx.MockTransport(platform))
    assert not (tmp_path / "wrong.png").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_private_settings_roundtrip_and_corruption_fail_closed(tmp_path):
    settings = Settings(tmp_path / "synthetic.dpapi")
    assert settings.load() is None
    paired = replace(BOT, owner=ME)
    assert BOT.secret not in repr(paired) and ME not in repr(paired)
    settings.save(paired)
    assert settings.load() == paired
    content = settings.path.read_bytes()
    assert BOT.secret.encode() not in content and ME.encode() not in content
    settings.path.write_bytes(b"not a protected config")
    with pytest.raises(ValueError, match="解密"):
        settings.load()
