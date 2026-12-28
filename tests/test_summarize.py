import pytest

from everything.memory import Memory
from everything.summarize import summarize


@pytest.mark.parametrize("size", [0, 10, 180])
def test_skip_short_notes(size):
    assert summarize("文" * size) == ""


def test_keep_progress_decision_counterexample_and_uncertainty():
    evidence = [
        "今天完成了 3 次检索测试。",
        "不过其中一次超时。",
        "还需要多几组独立样本。",
        "最终决定下周再评估。",
    ]
    text = ("日常聊天，没有特殊内容。" * 20).join(evidence)
    assert summarize(text).splitlines() == evidence


def test_unbroken_or_very_long_sentences_are_bounded():
    text = "甲" * 50_000 + "关键测试未通过" + "乙" * 49_990
    result = summarize(text)
    assert result.startswith("…") and result.endswith("…")
    assert "关键测试未通过" in result and len(result) <= 180
    assert result.strip("…") in text
    assert 0 < len(summarize("开头一段。" + "中间描述。" * 100 + "最后一段。")) <= 180


def test_summary_tracks_current_version_only(tmp_path):
    store = Memory(tmp_path / "memory.sqlite3")
    original = "日常记录。" * 50 + "决定先学习检索。"
    rid = store.capture(original)["id"]
    assert store.get(rid)["summary"] == "决定先学习检索。"
    store.revise(rid, "现在已经完成。")
    item = store.get(rid)
    assert item["summary"] == "" and item["history"][0]["text"] == original
    assert "summary" not in item["history"][0]
    store.forget(rid, True)
    with pytest.raises(KeyError):
        store.get(rid)
