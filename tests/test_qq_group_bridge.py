"""Offline QQNT and OneBot v11 receive-only checks. All account and message data are synthetic."""

import json
import re
from copy import deepcopy

import pytest

from everything import group_policy, group_summary, longterm
from everything.memory import Memory
from everything.qq_group_bridge import normalize, normalize_native

CLOCK = 1_830_000_001.25
ACCOUNT = "12345678901"
USER = "23456789012"
GROUP = "34567890123"
KEY = bytes(range(32))
TEXT = "青禾读书会周六九点在图书馆北门集合。"


def part(text):
    return {"type": "text", "data": {"text": text}}


def example(**changes):
    return {
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "time": int(CLOCK),
        "self_id": int(ACCOUNT),
        "user_id": int(USER),
        "group_id": int(GROUP),
        "message_id": -436576566,
        "anonymous": None,
        "sender": {"user_id": int(USER), "role": "member", "nickname": "合成群友", "card": "群昵称"},
        "message_format": "array",
        "message": [part(TEXT[:2]), part(TEXT[2:])],
        "raw_message": TEXT,
        "group_name": "合成群聊",
        **changes,
    }


def read(event, **override):
    options = {"account_id": ACCOUNT, "key": KEY, "now": CLOCK, "allowed_groups": {GROUP}}
    return normalize(event, **{**options, **override})


def test_native_event_does_not_expose_identity_or_modify_input():
    event = example()
    previous = deepcopy(event)
    item = read(event)
    assert event == previous
    assert set(item) == {"account", "group", "speaker", "event_id", "text"}
    assert item["text"] == TEXT
    for k in ("account", "group", "speaker", "event_id"):
        assert re.fullmatch("[a-f0-9]{64}", item[k])
    assert len(set(item.values())) == 5
    for value in [ACCOUNT, USER, GROUP, "合成群友", "群昵称", "合成群聊", str(event["message_id"])]:
        assert value not in str(item)
    assert item == read(
        example(
            self_id=ACCOUNT,
            user_id=USER,
            group_id=GROUP,
            sender={"role": "admin"},
            message_id=str(event["message_id"]),
        )
    )
    assert item == read(example(sender={"user_id": USER, "role": "owner"}), allowed_groups=None)
    assert item == read(example(message_format="string", message=TEXT), now=CLOCK + 12)


def test_dedup_and_scope_use_stable_separate_keys():
    source = example()
    original = read(source)
    other = "9876543210"
    cases = [
        (read(example(message_id=44)), ["event_id"]),
        (read(example(user_id=other, sender={"user_id": other})), ["speaker", "event_id"]),
        (read(example(group_id=other), allowed_groups={other}), ["group", "speaker", "event_id"]),
        (read(example(self_id=other), account_id=other), ["account", "group", "speaker", "event_id"]),
        (read(source, key=KEY[::-1]), ["account", "group", "speaker", "event_id"]),
        (read(example(message=[part("不同内容")], raw_message="不同内容")), ["text"]),
    ]
    for result, changed in cases:
        assert {k for k in result if result[k] != original[k]} == set(changed)


@pytest.mark.parametrize(
    "opts",
    [
        {"allowed_groups": set()},
        {"allowed_groups": {int(GROUP)}},
        {"allowed_groups": GROUP},
        {"allowed_groups": [GROUP]},
        {"allowed_groups": {"98765"}},
        {"account_id": "12345"},
        {"account_id": int(ACCOUNT)},
        {"account_id": None},
        {"key": None},
        {"key": "x" * 32},
        {"key": b"\0" * 31},
        {"now": float("nan")},
        {"now": float("inf")},
        {"now": "123"},
    ],
)
def test_incorrect_configuration_never_enables_intake(opts):
    assert read(example(), **opts) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"post_type": "message_sent"},
        {"post_type": "notice"},
        {"message_type": "private", "sub_type": "group"},
        {"message_type": "guild"},
        {"sub_type": "notice"},
        {"sub_type": "anonymous"},
        {"sub_type": None},
        {"anonymous": {"name": "匿名"}},
        {"temp_source": 0},
        {"notice_type": "group_recall"},
        {"attachments": [{"name": "photo"}]},
        {"reply": {"id": 9}},
        {"file": "media"},
        {"self_id": True},
        {"self_id": int(ACCOUNT) + 1},
        {"self_id": float(ACCOUNT)},
        {"group_id": False},
        {"group_id": "0"},
        {"group_id": "09"},
        {"group_id": "+123"},
        {"user_id": ACCOUNT, "sender": {"user_id": ACCOUNT}},
        {"sender": {"user_id": ACCOUNT}},
        {"user_id": "１２３４", "sender": {}},
        {"user_id": "1.2", "sender": {}},
        {"user_id": -1, "sender": {}},
        {"user_id": 3.5, "sender": {}},
        {"sender": None},
        {"sender": {"user_id": False}},
        {"message_id": 1.1},
        {"message_id": 0},
        {"message_id": True},
        {"message_id": "-0"},
        {"message_id": "1\n"},
        {"message_id": 10**100},
        {"message_id": []},
        {"message_id": {}},
        {"sender": {"is_bot": True}},
        {"sender": {"is_robot": True}},
        {"sender": {"role": "bot"}},
        {"sender": {"isBot": True}},
        {"sender_is_robot": True},
        {"is_history": True},
        {"is_system": True},
        {"is_mock": True},
        {"is_recalled": True},
        {"is_self": True},
        {"is_forward": True},
        {"time": int(CLOCK) - 61},
        {"time": int(CLOCK) + 6},
        {"time": str(int(CLOCK))},
        {"time": CLOCK},
        {"time": True},
        {"time": int(CLOCK * 1000)},
        {"time": None},
    ],
)
def test_ignore_non_group_invalid_and_nonhuman_events(changes):
    assert read(example(**changes), allowed_groups=None) is None


@pytest.mark.parametrize(
    "field",
    [
        "post_type",
        "message_type",
        "sub_type",
        "time",
        "self_id",
        "user_id",
        "group_id",
        "message_id",
        "sender",
        "message",
    ],
)
def test_no_partial_or_raw_only_event(field):
    event = example()
    del event[field]
    assert read(event) is None


@pytest.mark.parametrize(
    "segment",
    [
        {"type": kind, "data": {"text": TEXT}}
        for kind in (
            "at",
            "image",
            "record",
            "file",
            "reply",
            "face",
            "share",
            "video",
            "json",
            "xml",
            "node",
            "forward",
            "markdown",
        )
    ]
    + [{}, None, {"type": "text", "data": []}, {"type": "text", "data": {"text": 1}}],
)
def test_mixed_message_cannot_be_downgraded_to_plain_text(segment):
    assert read(example(message=[part(TEXT), segment])) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        " \t\n ",
        "foo\0bar",
        "abc\u202ex",
        "\ud800",
        "😀" * 751,
        "中" * 1501,
        "[CQ:at,qq=10001]",
        "［ＣＱ：ｉｍａｇｅ］",
        "[图片]",
        "龙魂校准-abcdef012345",
        "龙魂测试-abcdef",
        "龙魂续句-abcdef",
        "绑定 ABCDE-ABCDE",
        "绑\u200b定 ABCDE-ABCDE",
        "ＥＶＱ１-ＡＢＣＤＥＦ",
        "令牌是 foo",
        "密\u200b码:abc123",
        "ａｐｉ＿ｋｅｙ：abc123",
        "Bearer madeuptoken",
        "HTTP://example.org/",
        "[系统消息]变更",
        "不要记录这条",
        "please do not share this",
        "357913",
    ],
)
def test_filter_sensitive_test_credentials_and_unsupported_content(text):
    assert read(example(message=[part(text)], raw_message=text)) is None


def test_cq_escaping_and_raw_crosscheck():
    text = "[排练] A&B"
    escaped = "&#91;排练&#93; A&amp;B"
    assert read(example(message=[part(text)], raw_message=escaped))["text"] == text
    assert read(example(message=escaped, raw_message=escaped, message_format="string"))["text"] == text
    literal = "&amp;#91;活动"
    assert (
        read(example(message=literal, raw_message=literal, message_format="string"))["text"]
        == "&#91;活动"
    )
    assert read(example(raw_message=TEXT + "[CQ:image,file=a.png]")) is None
    assert read(example(message_format="string")) is None
    assert read(example(message=TEXT)) is None
    assert (
        read(
            example(
                message_format="string",
                message="&#91;CQ:reply,id=123&#93;",
                raw_message="[CQ:reply,id=123]",
            )
        )
        is None
    )
    assert read(example(message=[part("😀" * 750)], raw_message="😀" * 750))["text"] == "😀" * 750


NATIVE = {
    "account": "u_Synthetic_owner1",
    "group": GROUP,
    "speaker": "u_Synthetic_member2",
    "event_id": "1234567890123456789012",
    "text": TEXT,
    "time": int(CLOCK),
}


def native(event, **override):
    options = {"account_id": NATIVE["account"], "key": KEY, "allowed_groups": None, "now": CLOCK}
    return normalize_native(event, **{**options, **override})


def test_native_qqnt_projection_is_stable_and_isolated():
    before = deepcopy(NATIVE)
    item = native(NATIVE)
    assert NATIVE == before
    assert set(item) == {"account", "group", "speaker", "event_id", "text"}
    assert item["text"] == TEXT
    assert all(re.fullmatch("[a-f0-9]{64}", v) for k, v in item.items() if k != "text")
    assert all(NATIVE[k] not in str(item) for k in ("account", "group", "speaker", "event_id"))
    assert item == native(NATIVE, allowed_groups={GROUP}, now=CLOCK + 15)
    assert item["account"] != read(example())["account"]
    assert item["event_id"] == native({**NATIVE, "text": "另一段内容"})["event_id"]
    assert native({**NATIVE, "text": "[读书会] A&amp;B"})["text"] == "[读书会] A&amp;B"
    for k, change in (
        ("account", "u_Another_account"),
        ("group", "30123"),
        ("speaker", "u_Another_member"),
        ("event_id", "9"),
    ):
        event = {**NATIVE, k: change}
        other = native(event, account_id=event["account"])
        scope = ["account", "group", "speaker", "event_id"]
        assert all((item[f] == other[f]) == (scope.index(f) < scope.index(k)) for f in scope)
    assert native(NATIVE, key=KEY[::-1])["account"] != item["account"]


@pytest.mark.parametrize("key", list(NATIVE))
def test_native_rejects_missing_fields(key):
    assert native({k: v for k, v in NATIVE.items() if k != key}) is None


@pytest.mark.parametrize(
    "updates",
    [
        {"account": "u_wrong"},
        {"account": 12345},
        {"group": 12345},
        {"group": "01234"},
        {"group": "1234"},
        {"group": "123456789012345"},
        {"group": "１２３４５"},
        {"group": {}},
        {"group": "12345\n"},
        {"speaker": NATIVE["account"]},
        {"speaker": "10000"},
        {"speaker": "u_abc"},
        {"speaker": "u_" + "a" * 101},
        {"speaker": "u_foo.bar"},
        {"speaker": None},
        {"event_id": "0"},
        {"event_id": "01"},
        {"event_id": "-1"},
        {"event_id": 123},
        {"event_id": "9" * 23},
        {"event_id": []},
        {"text": ["文字"]},
        {"text": " "},
        {"text": None},
        {"time": float(NATIVE["time"])},
        {"time": str(NATIVE["time"])},
        {"time": True},
        {"time": NATIVE["time"] - 60},
        {"time": NATIVE["time"] + 4},
        {"nickname": "示例"},
        {"raw_message": TEXT},
        {"sender": {}},
        {"isSelf": False},
        {"type": "text"},
        {"text": "龙魂校准-123456789abc"},
        {"text": "（发言者只 @ 了我）"},
        {"text": "我不想让你记录这段内容"},
        {"text": "绑定 ABCDE-ABCDE"},
        {"text": "[CQ:image,file=abc]"},
        {"text": "https://example.org"},
        {"text": "密\u200b码：123456"},
        {"text": "张三回复 u_qqMember1234"},
        {"text": "😀" * 751},
        {"text": "\ud800"},
        {"text": "\u200d"},
    ],
)
def test_native_rejects_unsupported_envelopes_and_sensitive_content(updates):
    assert native({**NATIVE, **updates}) is None


@pytest.mark.parametrize(
    "config",
    [
        {"allowed_groups": set()},
        {"allowed_groups": {"99999"}},
        {"allowed_groups": GROUP},
        {"allowed_groups": [GROUP]},
        {"key": b"tiny"},
        {"key": "0" * 64},
        {"account_id": "u_Other"},
        {"account_id": None},
        {"now": float("nan")},
    ],
)
def test_native_authorization_cannot_be_widened_by_input(config):
    assert native(NATIVE, **config) is None


@pytest.mark.parametrize("source", ["qqnt", "onebot"])
def test_local_queue_summary_group_pause_and_forget_are_shared(tmp_path, source):
    db = Memory(tmp_path / "synthetic.sqlite")

    def event(mid):
        if source == "qqnt":
            return native({**NATIVE, "event_id": str(mid)})
        return read(example(message_id=mid))

    payload = event(76)
    assert group_summary.ingest(db, payload)["status"] == "pending"
    assert group_summary.ingest(db, event(76))["duplicate"]

    class Selection:
        local = True

        def status(self):
            return {"ready": True, "local": True}

        def complete(self, messages, **options):
            assert json.loads(messages[-1]["content"]) == {"1": TEXT}
            assert USER not in str(messages)
            return '{"index":1}'

    assert group_summary.work_once(db, Selection())
    assert not db.search("读书会")
    assert longterm.overview(db)["social"][0]["quote"] == TEXT
    scope = {k: payload[k] for k in ("account", "group")}
    group_policy.change(db, None, {"action": "switch", "enabled": False, **scope})
    with pytest.raises(ValueError, match="暂停"):
        group_summary.ingest(db, event(77))
    group_policy.change(db, None, {"action": "forget_scope", "confirm": True, **scope})
    group_policy.change(db, None, {"action": "switch", "enabled": True, **scope})
    with pytest.raises(ValueError, match="已被清除"):
        group_summary.ingest(db, payload)
    assert not longterm.overview(db)["social"]
