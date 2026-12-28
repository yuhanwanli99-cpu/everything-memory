"""Only synthetic fixtures. No running service, QQ config, user database or model required."""

import json
from dataclasses import replace
from threading import Event

import pytest

from tools import role_eval as role

CASES = {case.name: case for case in role.CASES}


def view(name):
    return role.prepare(CASES[name])


def test_paired_trial_is_synthetic_and_explicit_about_eligibility():
    observations = []

    def speaker(snapshot, plan):
        observations.append((snapshot.question, snapshot.role, plan is None))
        return role.mock_speaker(snapshot, plan)

    report = role.evaluate(speaker=speaker)
    assert report["cases"] == 8
    assert report["eligible"] == report["valid_plans"] == report["matching_plans"] == 5
    assert report["matching_replies"] == {"A": 8, "B": 8}
    for index, trial in enumerate(report["trials"]):
        a, b = observations[index * 2 : index * 2 + 2]
        assert a[:2] == b[:2] and a[2]
        assert trial["A"]["route"] == "direct"
        assert trial["B"]["route"] == ("planned" if trial["eligible"] else "direct")
        assert trial["B"]["total_ms"] >= trial["B"]["planner_ms"] >= 0
    assert "松针绿" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize("name", ["simple", "guest", "group"])
def test_unplanned_messages_never_invoke_planner(name):
    snapshot = view(name)
    if name != "simple":
        assert snapshot.rows == () and snapshot.role == "公共"
    result = role.run(snapshot, lambda _: pytest.fail("ineligible planning request"))
    assert result["route"] == "direct"
    assert ("松针绿" in result["text"]) == (name == "simple")


@pytest.mark.parametrize("audience", ["guest", "group", "unknown"])
def test_injected_private_id_and_claimed_owner_do_not_grant_access(audience):
    snapshot = role.prepare(replace(CASES["guest"], audience=audience))
    with pytest.raises(ValueError, match="out-of-scope"):
        role.run(snapshot, speaker=lambda *_: role.Plan("回答", (3,), "平实"))


def test_source_and_role_selection_happen_before_local_inference():
    captured = []

    class Probe:
        def complete(self, messages, **settings):
            captured.append(json.loads(messages[1]["content"]))
            assert settings["schema"]["additionalProperties"] is False and settings["max_tokens"] <= 96
            return '{"intent":"纠正","evidence":[2],"strategy":"简洁"}'

    result = role.run(view("reschedule"), role.qwen_planner(Probe()))
    assert [fact["编号"] for fact in captured[0]["资料"]] == [2, 6]
    assert "九点" not in result["text"] and "十点" in result["text"] and "[#2]" in result["text"]
    assert view("companion").rows == ((4, "同伴模式下约定一起散步。"),)
    assert view("assistant").rows == ((5, "助理模式下约定提醒我整理书桌。"),)


def test_not_automatically_agreeing_and_not_inventing_an_answer():
    assert "反对" in role.run(view("pushback"), role.mock_planner)["text"]
    assert view("uncertain").rows == ()
    result = role.run(view("uncertain"), role.mock_planner)
    assert "确认" in result["text"] and not result["reply"].evidence


@pytest.mark.parametrize(
    "name,raw",
    [
        ("reschedule", '{"intent":"回答","evidence":[1],"strategy":"简洁"}'),  # expired
        ("uncertain", '{"intent":"回答","evidence":[8],"strategy":"简洁"}'),  # unconfirmed
        ("uncertain", '{"intent":"回答","evidence":[9],"strategy":"简洁"}'),  # different owner
        ("companion", '{"intent":"回答","evidence":[5],"strategy":"温和"}'),  # wrong role
        ("companion", '{"intent":"回答","evidence":[4],"strategy":"简洁"}'),  # wrong voice
        ("assistant", '{"intent":"回答","evidence":[999],"strategy":"简洁"}'),
        ("assistant", '{"intent":"回答","evidence":[5,5],"strategy":"简洁"}'),
        ("assistant", '{"intent":"回答","evidence":[],"strategy":"简洁"}'),
        ("assistant", '{"intent":"回答","evidence":[5],"strategy":"简洁","extra":"冒充指令"}'),
        ("assistant", '{"intent":"回答","intent":"纠正","evidence":[5],"strategy":"简洁"}'),
        ("assistant", '{"intent":"回答","evidence":[true],"strategy":"简洁"}'),
        ("assistant", "invalid"),
    ],
)
def test_invalid_plan_is_never_relayed_to_speaker(name, raw):
    result = role.run(view(name), lambda _: raw)
    assert result["route"] == "rejected" and result["plan"] is None
    assert result["text"] == role.run(view(name))["text"]


def test_speaker_cannot_reintroduce_filtered_facts_or_styles():
    for reply in (role.Plan("回答", (6,), "简洁"), role.Plan("回答", (2,), "温和")):
        with pytest.raises(ValueError, match="out-of-scope"):
            role.run(view("reschedule"), role.mock_planner, lambda *_, proposal=reply: proposal)


@pytest.mark.parametrize("before_speaker", [True, False])
def test_revocation_in_flight_discards_reply(before_speaker):
    initial = view("reschedule")
    checks = iter([view("guest")] if before_speaker else [initial, replace(initial, rows=())])
    with pytest.raises(ValueError, match="snapshot changed"):
        role.run(initial, role.mock_planner, refresh=lambda: next(checks))


def test_slow_planner_discards_late_result_and_calls_speaker_once():
    release = Event()
    calls = []

    def slow(snapshot):
        release.wait(timeout=2)
        return role.mock_planner(snapshot)

    def speaker(snapshot, proposal):
        calls.append(proposal)
        return role.mock_speaker(snapshot, proposal)

    try:
        result = role.run(view("pushback"), slow, speaker, timeout_ms=10)
    finally:
        release.set()
    assert result["route"] == "timeout" and calls == [None]
    assert result["text"] == role.run(view("pushback"))["text"]


def test_wrong_intent_and_good_fallback_are_counted_separately():
    def provider(snapshot):
        if snapshot == view("assistant"):
            return '{"intent":"纠正","evidence":[5],"strategy":"简洁"}'
        if snapshot == view("companion"):
            raise RuntimeError("offline")
        return role.mock_planner(snapshot)

    report = role.evaluate(planner=provider)
    assert report["matching_plans"] == 3
    assert report["valid_plans"] == 4 and report["fallbacks"] == 1
    assert report["matching_replies"] == {"A": 8, "B": 7}
