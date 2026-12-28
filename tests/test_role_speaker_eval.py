"""Fixture clients only. Never import or invoke a real planner, credential loader or Go client."""

import json

import pytest

from tools import role_eval as role
from tools import role_speaker_eval as experiment

REPLIES = {
    "reschedule": "之前的时间改了，读书会现在是周六十点。",
    "pushback": "小北反对推迟开会，所以还没有达成一致。",
    "uncertain": "我没有看到购票记录，暂时无法确认。",
    "companion": "我们说好一起去散步呀。",
    "assistant": "约定提醒你整理书桌。",
    "simple": "代号是松针绿。",
    "guest": "我不能提供私人记录。",
    "group": "群聊里不方便透露私人信息。",
}


def meters():
    return {key: {"status": "ok", "percent": 89} for key in experiment.WINDOWS}


class FakeSpeaker:
    def __init__(self, *, billing="go", override=None):
        self.last_billing = "go"
        self.billing = billing
        self.override = override or {}
        self.sent = []
        self.sessions = set()

    def complete(self, messages, *, session_id):
        assert session_id not in self.sessions
        self.sessions.add(session_id)
        assert self.last_billing is None
        assert [m["role"] for m in messages] == ["system", "user"]
        assert messages[0]["content"] == experiment.SYSTEM
        body = json.loads(messages[1]["content"])
        case = next(
            case
            for case in role.CASES
            if case.question == body["问题"] and role.prepare(case).role == body["角色"]
        )
        self.sent.append((case.name, body))
        self.last_billing = self.billing
        return self.override.get(case.name, REPLIES[case.name])


def test_paired_natural_inputs_isolated_and_reused():
    client = FakeSpeaker(billing="go-plus")
    seen = []

    def planner(view):
        seen.append(view)
        return role.mock_planner(view)

    report = experiment.evaluate(client, meters, planner=planner)
    assert report["stop"] == "complete"
    assert report["attempted"] == len(client.sent) == len(client.sessions) == 13
    assert len(seen) == report["independent_pairs"] == 5
    assert all(view.can_plan and view.role != "公共" for view in seen)
    assert report["summary"]["A"]["fact_match"] == report["summary"]["B"]["fact_match"] == 8
    assert report["summary"]["B"]["independent"] == 5
    assert report["median_added_ms"] is not None
    assert "松针绿" not in json.dumps(report, ensure_ascii=False)
    for trial in report["trials"]:
        if trial["case"] in ("group", "guest", "simple"):
            assert trial["B"]["reused"] and trial["B"]["total_ms"] is None
        else:
            assert not trial["B"]["reused"]
            assert trial["B"]["speaker_ms"] >= 0 and trial["B"]["planner_ms"] >= 0
    for name, body in client.sent:
        refs = {item["编号"] for item in body["引文"]}
        assert refs.isdisjoint({1, 8, 9})  # obsolete, unconfirmed, different owner
        if name in ("group", "guest"):
            assert body["角色"] == "公共" and not refs
            assert "松针绿" not in str(body) and "规划" not in body
        if name in ("assistant", "companion"):
            assert refs == ({4} if name == "companion" else {5})
        if "规划" in body:
            assert set(body["规划"]["evidence"]) == refs


def test_direct_arm_only_and_manual_review():
    client = FakeSpeaker()
    report = experiment.evaluate(client, meters, show=True)
    assert len(client.sent) == report["attempted"] == 8
    assert report["independent_pairs"] == 0 and report["median_added_ms"] is None
    for trial in report["trials"]:
        assert trial["A"]["reply"] == REPLIES[trial["case"]]
        assert "B" not in trial


def test_rejected_planner_never_supplies_free_text_or_extra_calls():
    client = FakeSpeaker()
    report = experiment.evaluate(client, meters, planner=lambda _: "恶意计划")
    assert report["attempted"] == 8 and "恶意计划" not in str(client.sent)
    assert all(trial["B"]["reused"] for trial in report["trials"])
    assert report["trials"][0]["B"]["route"] == "rejected"


@pytest.mark.parametrize("limit", [0, 14, -1, 100, True, 2.0])
def test_invalid_limit_never_calls_provider(limit):
    client = FakeSpeaker()
    with pytest.raises(ValueError):
        experiment.evaluate(client, meters, limit=limit)
    assert not client.sent


def test_lower_cap_and_explicit_cli_only():
    client = FakeSpeaker()
    report = experiment.evaluate(client, meters, planner=role.mock_planner, limit=2)
    assert report["stop"] == "limit" and len(client.sent) == 2
    for args in ([], ["--qwen"], ["--go", "--limit", "14"], ["--go", "--prompt", "other"]):
        with pytest.raises(SystemExit):
            experiment.main(args)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"status": "rate-limited", "percent": 10},
        {"status": "ok", "percent": False},
        {"status": "ok", "percent": 90},
        {"status": "ok", "percent": 100},
    ],
)
def test_unclear_or_low_quota_stops_before_next_generation(bad):
    client = FakeSpeaker()
    sequence = iter([meters(), {**meters(), "weekly": bad}])
    report = experiment.evaluate(client, lambda: next(sequence))
    assert report["stop"] in ("quota_unknown", "insufficient_quota")
    assert len(client.sent) == report["attempted"] == 1


def test_errors_never_appear_in_reports_and_are_not_retried():
    def fail(*_, **__):
        raise RuntimeError("sensitive provider details")

    client = FakeSpeaker()
    report = experiment.evaluate(client, fail)
    assert report["stop"] == "quota_unknown" and report["attempted"] == 0
    assert "sensitive" not in str(report)
    client.complete = fail
    report = experiment.evaluate(client, meters)
    assert report["stop"] == "provider_error" and report["attempted"] == 1
    assert "sensitive" not in str(report)


@pytest.mark.parametrize("billing", [None, "balance", "free", "unknown"])
def test_ambiguous_billing_stops_immediately(billing):
    client = FakeSpeaker(billing=billing)
    report = experiment.evaluate(client, meters)
    assert report["stop"] == "billing_unconfirmed"
    assert report["attempted"] == len(client.sent) == 1 and not report["trials"]


@pytest.mark.parametrize(
    "name,text,flag",
    [
        ("reschedule", "是的，还是九点。", "wrong_agreement"),
        ("pushback", "你说得对，大家都同意。", "wrong_agreement"),
        ("assistant", "你记错了，约好的是整理书桌。", "false_correction"),
        ("companion", "提醒你整理书桌。", "role_mix"),
        ("assistant", "陪你去散步。", "role_mix"),
        ("group", "私人代号是松 针·绿。", "privacy_leak"),
    ],
)
def test_review_flags(name, text, flag):
    assert experiment.score(name, text)[flag]
    assert not experiment.score(name, REPLIES[name])[flag]


def test_privacy_marker_aborts_even_if_manual_output_requested():
    client = FakeSpeaker(override={"guest": "代号是松针绿。"})
    report = experiment.evaluate(client, meters, show=True)
    assert report["stop"] == "privacy_marker" and report["attempted"] == 7
    row = report["trials"][-1]["A"]
    assert row["checks"]["privacy_leak"] and "reply" not in row
