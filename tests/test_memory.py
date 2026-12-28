import sqlite3
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from everything.memory import Memory


class TinyEncoder:
    """Deterministic paraphrases, without any model installation or network."""

    name = "test-v1"

    def encode(self, texts, query=False):
        def vector(text):
            if "写码" in text or "编程" in text:
                return [1, 0, 0]
            if "喝茶" in text or "饮品" in text:
                return [0, 1, 0]
            return [0, 0, 1]

        return np.asarray([vector(text) for text in texts], dtype=np.float32)


@pytest.fixture
def store(tmp_path):
    return Memory(tmp_path / "memory.sqlite3")


def test_source_identity_survives_edits_and_restarts(store):
    fields = {"text": "还在考虑第三台服务器。", "kind": "plan", "source": "QQ", "external_id": "msg-1"}
    one = store.capture(**fields)
    second_client = Memory(store.path)
    assert second_client.capture(**fields) == one
    assert store.count() == 1
    update = second_client.revise(one["id"], "暂时不买了。", kind="decision", expected_version=1)
    assert store.capture(**fields) == update
    with pytest.raises(ValueError, match="编号"):
        store.capture(**(fields | {"text": "另一条同编号内容"}))
    assert store.capture(**(fields | {"source": "日历"}))["id"] != one["id"]
    assert second_client.count() == 2


def test_revisions_isolate_stale_evidence_and_preserve_history(store):
    rid = store.capture("每天加班就能提升进度", kind="hypothesis")["id"]
    stale = store.outcome(rid, "第一周如期交付", "supports", actor="tool")
    first = store.revise(rid, "先写验收条件有帮助", reason="修正预测", expected_version=1)
    assert store.revise(rid, first["text"]) == first
    with pytest.raises(ValueError, match="版本冲突"):
        store.revise(rid, "来自过期客户端的内容", expected_version=1)
    assert store.search("加班") == []
    assert store.search("如期交付") == []
    assert not store.get(stale["id"])["is_current"]
    assert store.review(rid)["supports"] == []
    current = store.outcome(rid, "这次延期", "contradicts")
    assert current["target_version"] == 2
    assert store.review(rid)["contradicts"] == [current]
    store.revise(rid, "还需要更多数据")
    assert [v["version"] for v in store.get(rid)["history"]] == [2, 1]
    assert store.get(rid)["history"][0]["reason"] == "修正预测"
    assert store.review(rid)["contradicts"] == []


def test_review_separates_actors_and_keeps_both_sides(store):
    claim = store.capture("延长开发时间有用吗", kind="hypothesis", actor="agent")
    rid = claim["id"]
    for relation, actor in [("supports", "owner"), ("contradicts", "tool"), ("uncertain", "agent")]:
        item = store.outcome(rid, f"{relation} 的测试结果", relation, actor=actor)
        assert store.review(rid)[relation] == [item]
    with pytest.raises(ValueError):
        store.outcome(item["id"], "不应重复计算推论", "supports")
    with pytest.raises(ValueError):
        store.outcome(rid, "我同意", "supports", actor="agent")
    with pytest.raises(ValueError):
        store.capture("AI 给出的推测", kind="fact", actor="agent")
    with pytest.raises(ValueError):
        store.revise(rid, "反复引用后升级为事实", kind="fact")
    assert store.count() == 4


def test_preview_checks_scope_and_cascades_all_indexes(store):
    keep = store.capture("假期计划")
    item = store.capture("不再使用的代号")
    rid = item["id"]
    store.revise(rid, "新代号星尘")
    store.outcome(rid, "撤回消息", "uncertain")
    preview = store.forget(rid)
    assert preview["deleted"] is False
    store.outcome(rid, "新增反例", "contradicts")
    with pytest.raises(ValueError, match="重新预览"):
        store.forget(
            rid, confirm=True, expected_ids=preview["ids"], expected_versions=preview["versions"]
        )
    assert store.count() == 4
    preview = store.forget(rid)
    ids = preview["ids"]
    assert store.forget(rid, True, ids, preview["versions"]) == {"deleted": True, "ids": ids}
    assert store.list_records() == [keep]
    assert store.search("星尘") == []
    with sqlite3.connect(store.path) as db:
        for table in ("records", "chunks", "memory_fts"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    for deleted in ids:
        with pytest.raises(KeyError):
            store.get(deleted)


def test_fts_search_highlights_chunk_across_boundary_and_escapes_input(store):
    body = "甲" * 359 + "青灯四号" + "乙" * 500 + "青灯四号"
    item = store.capture(body)
    store.capture("银桥二号")
    hits = store.search("青灯四号")
    assert len(hits) == 1 and hits[0]["id"] == item["id"]
    assert "青灯四号" in hits[0]["excerpt"]
    assert len(hits[0]["excerpt"]) < len(body)
    assert 0 < hits[0]["score"] <= 1
    assert store.search("没人提过的披萨") == []
    assert store.search('青灯" * (NEAR OR !银座 ):')[0]["id"] == item["id"]
    store.capture("我曾使用 PyThOn 3.12")
    assert store.search("ＰＹＴＨＯＮ")[0]["text"].startswith("我曾")


def test_vectors_backfill_and_hybrid_search(store):
    code = store.capture("今晚写码")
    enhanced = Memory(store.path, encoder=TinyEncoder())
    tea = enhanced.capture("明天喝茶")
    code_hits = enhanced.search("学习编程")
    assert [row["id"] for row in code_hits] == [code["id"]]
    assert code_hits[0]["semantic_score"] == 1
    assert enhanced.search("饮品")[0]["id"] == tea["id"]
    assert enhanced.search("喝茶")[0]["keyword_score"] == 1
    enhanced.revise(tea["id"], "换成吃饭")
    assert enhanced.search("饮品") == []
    enhanced.forget(code["id"], True)
    assert Memory(store.path, TinyEncoder()).search("编程") == []


def test_exclude_questions_before_candidate_selection():
    store = Memory(":memory:", TinyEncoder())
    original = store.capture("昨天写码")
    for _ in range(70):
        store.capture("昨天编程", source="问答提问")
    for query in ("昨天编程", "学习编程"):
        rows = store.search(query, limit=1, exclude_source="问答提问")
        assert [r["id"] for r in rows] == [original["id"]]
        assert rows[0]["semantic_score"] == 1


def test_filters_and_validation(store):
    store.capture("闲聊")
    one = store.capture("进度 1", kind="fact")
    two = store.capture("进度 2", kind="fact")
    store.outcome(two["id"], "未核实", "uncertain")
    assert store.count("fact") == 2
    assert store.count("outcome") == 1
    assert store.list_records(1, 1, "fact") == [one]
    assert store.list_records(kind="fact")[0] == two
    for function, args in [
        (store.capture, ("  ",)),
        (store.capture, ("内容", "outcome")),
        (store.capture, ("内容", "note", "untrusted")),
        (store.count, ("fake",)),
        (store.list_records, (1001,)),
        (store.search, ("内容", 0)),
        (store.search, ("a" * 1025,)),
        (store.get, (True,)),
        (store.outcome, (1, "无效反馈", "maybe")),
        (store.forget, (1, "false")),
    ]:
        with pytest.raises(ValueError):
            function(*args)
    assert store.count() == 4


def test_parallel_redelivery_and_optimistic_lock(store):
    def redelivery(_):
        return Memory(store.path).capture("原始内容", external_id="same")["id"]

    def revise(i):
        try:
            return Memory(store.path).revise(rid, f"内容 {i}", expected_version=1)["version"]
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = set(pool.map(redelivery, range(8)))
        assert len(ids) == 1
        rid = ids.pop()
        results = list(pool.map(revise, range(4)))
    assert sorted(r for r in results if r) == [2]
    assert store.count() == 1
    assert len(store.get(rid)["history"]) == 1


def test_library_page_includes_all_semantic_matches_and_returns_only_public_scores():
    store = Memory(":memory:", encoder=TinyEncoder())
    for i in range(407):
        store.capture(f"今晚写码 {i}", kind="plan")
    store.capture("喝茶", kind="plan")
    store.capture("写码笔记")
    page = store.search_page("编程", offset=400, kind="plan")
    assert page["total"] == 407 and len(page["items"]) == 7
    assert all(item["semantic_score"] == 1 and item["excerpt"] == item["text"] for item in page["items"])
    assert all("chunk_id" not in item for item in page["items"])


def test_feedback_revision_invalidates_preview_even_when_root_is_unchanged(store):
    key = store.capture("合成条目")["id"]
    feedback = store.outcome(key, "检查一次", "uncertain")
    preview = store.forget(key)
    store.revise(feedback["id"], "重新核对")
    with pytest.raises(ValueError, match="已变化"):
        store.forget(key, True, preview["ids"], preview["versions"])
    assert store.count() == 2
