"""Synthetic model proposals covering attribution, reported speech and corrections."""

import json

import pytest

from everything.topic_extract import extract


def propose(*texts, speakers="ab", sources=(1, 2), summary="待核对", kind="topic"):
    class Model:
        local = True

        def status(self):
            return {"local": True, "ready": True}

        def complete(self, messages, **settings):
            return json.dumps(
                {"items": [{"kind": kind, "sources": sources, "title": "读书会", "summary": summary}]}
            )

    # Reversed IDs model a historical page pulled newest-first.
    return extract(
        Model(),
        [
            {"id": 101 - i, "text": text, "speaker": author * 64}
            for i, (author, text) in enumerate(zip(speakers, texts, strict=True))
        ],
    )


def only_topic(notes):
    (topic,) = notes
    assert topic["kind"] == "topic"
    return topic


@pytest.mark.parametrize(
    "left,right",
    [
        ("小陆说：“我负责读书会的海报。”", "我负责读书会的场地。"),
        ("小陆说我负责读书会的海报。", "我负责读书会的场地。"),
        ("小陆问：“能不能帮我带读书会的绘本？”", "我帮你带读书会的绘本。"),
        ("阿晴说：“我和阿木是同学。”", "阿木说：“我们是同学。”"),
        ("我负责读书会的海报。", "转发原话：我负责读书会的场地。"),
        ("听说我负责读书会的海报。", "读书会海报已经打印。"),
    ],
)
def test_reported_words_stay_quoted_and_do_not_create_relationships(left, right):
    claim = "群友1负责读书会的海报，群友2" + right.removeprefix("我")
    topic = only_topic(propose(left, right, summary=claim))
    assert topic["sources"] == [101, 100]
    assert topic["summary"] == f"群友1「{left}」；群友2「{right}」"
    assert not propose(left, right, kind="relation")


def test_role_swap_rejected_even_when_wrong_role_is_a_literal_substring_of_each_turn():
    a = "我负责读书会的海报，小杜负责读书会的场地。"
    b = "我负责读书会的场地，小林负责读书会的海报。"
    swapped = "群友1负责读书会的场地，群友2负责读书会的海报。"
    topic, relation = propose(a, b, sources=(2, 1), summary=swapped)
    assert topic["summary"] == f"群友1「{a}」；群友2「{b}」"
    assert relation["title"] == "协作线索" and relation["sources"] == [101, 100]


@pytest.mark.parametrize(
    "left,right",
    [
        ("我和小何是中学同学。", "我和小丁也是中学同学，我们常见面。"),
        ("我和北区的小白是同学。", "我和南区的小白是同学，我们常见面。"),
        ("我和小张颖是大学同学。", "我就是小张，我们是大学同学。"),
        ("我和你哥哥是同学。", "我们是同学。"),
        ("我们认识一位同学。", "我们都是他的同学。"),
        ("我们是中学同学。", "我们并非中学同学。"),
        ("我们绝非中学同学。", "对，我们是中学同学。"),
    ],
)
def test_same_relationship_word_is_not_bilateral_evidence(left, right):
    topic = only_topic(propose(left, right))
    assert left in topic["summary"] and right in topic["summary"]


def test_named_confirmation_is_ambiguous_if_two_speakers_identify_as_the_same_person():
    a, b = "我和小张是大学同学。", "我就是小张，我们同班了四年。"
    assert propose(a, b)[-1]["title"] == "关系自述"
    # A competing introduction outside the proposal must still be considered.
    topic = only_topic(propose(a, b, "我也叫小张。", speakers="abc"))
    assert topic["sources"] == [101, 100]


@pytest.mark.parametrize(
    "correction",
    [
        "刚看清楚，你说的是另一个同名的阿青。",
        "刚才说错了，我们只是同名。",
        "刚才我说错了。",
        "更正，我们并非中学同学。",
    ],
)
def test_same_author_disavowal_is_included_even_when_omitted_by_model(correction):
    a, b = "我和阿青是中学同学。", "我就是阿青，我们是中学同学。"
    topic = only_topic(propose(a, b, correction, speakers="abb"))
    assert topic["sources"] == [101, 100, 99] and topic["summary"].endswith(f"群友2「{correction}」")
    assert not propose(a, b, correction, speakers="abb", kind="relation")


@pytest.mark.parametrize(
    "speaker,extra",
    [
        ("c", "刚才说错了，我们只是同名。"),
        ("b", "阿凡说：“我们并非中学同学。”"),
        ("b", "我最近喜欢一首同名歌曲。"),
    ],
)
def test_third_party_quote_or_unrelated_subject_does_not_revoke_prior_exchange(speaker, extra):
    topic, relation = propose("我们是中学同学。", "对，我们是中学同学。", extra, speakers="ab" + speaker)
    assert topic["sources"] == relation["sources"] == [101, 100]
    assert relation["title"] == "关系自述"


@pytest.mark.parametrize("selection", [(1, 2, 3), (1, 3), (2, 3)])
def test_one_answer_to_competing_requests_does_not_name_a_recipient(selection):
    topic = only_topic(
        propose(
            "读书会能不能帮我带绘本？",
            "绘本能不能帮我带到读书会？",
            "我帮你带读书会的绘本。",
            speakers="abc",
            sources=selection,
        )
    )
    assert topic["sources"] == [102 - i for i in selection]


def test_help_requires_evidence_of_the_same_task_even_if_event_matches():
    assert not propose("你能帮我拿绘本吗？", "我帮你修自行车。", kind="relation")
    assert not propose("读书会能不能帮我拿绘本？", "我帮你做读书会海报。", kind="relation")
    (response,) = propose("读书会能不能帮我拿绘本？", "我帮你带读书会的绘本。", kind="relation")
    assert response["title"] == "互助回应"


def test_omitted_turn_cannot_bridge_an_unrelated_proposal():
    notes = propose(
        "木棉花开了。", "我看到木棉花和风筝。", "风筝需要修理。", speakers="abc", sources=(1, 3)
    )
    assert not notes
