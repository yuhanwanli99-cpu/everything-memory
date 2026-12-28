"""Public web and private MCP contracts with isolated group data only."""

import asyncio
import json

import pytest
from starlette.testclient import TestClient

from everything import group_summary, longterm, topics
from everything.chat import Chat
from everything.memory import Memory
from everything.webapp import create_app


class Local:
    name = "local-fixture"
    local = True

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, messages, **kwargs):
        if "items" not in kwargs["schema"]["properties"]:
            return '{"index":1}'
        return json.dumps(
            {
                "items": [
                    {
                        "kind": "topic",
                        "title": "读书会",
                        "summary": "群友1负责读书会的场地，群友2负责读书会的海报。",
                        "sources": [1, 2],
                    }
                ]
            }
        )


def event(index, text, speaker="c", group="b"):
    return {
        "account": "a" * 64,
        "group": group * 64,
        "speaker": speaker * 64,
        "event_id": f"{index:064x}",
        "text": text,
    }


@pytest.fixture
def example(tmp_path):
    m = Memory(tmp_path / "topics.db")
    model = Local()
    c = TestClient(create_app(m, model), base_url="http://127.0.0.1")
    chat = Chat(m, model)
    assert group_summary.ingest(m, event(0, "大家好。"))["status"] == "skipped"
    messages = [event(1, "我来负责读书会的场地。"), event(2, "我负责读书会的海报。", "d")]
    for e in messages:
        assert c.post("/api/longhun/ingest", json=e).json()["status"] == "pending"
    assert c.post("/api/topics", json={"action": "flush"}).json() == {"ok": True, "count": 1}
    for _ in range(3):
        assert chat.work_once()
    assert not chat.work_once()
    return m, c, messages


def test_evidence_is_local_deletable_and_scoped(example):
    m, c, messages = example
    listing = c.get("/api/topics", params={"q": "海报"}).json()
    assert listing["ready"] and listing["stats"]["done"] == listing["stats"]["originals"] == 2
    assert {r["kind"] for r in listing["items"]} == {"topic", "relation"}
    assert len(c.get("/api/topics?kind=relation").json()["items"]) == 1
    assert not c.get("/api/topics?before=1").json()["items"]
    row = listing["items"][0]
    path = f"/api/topics/{row['id']}"
    result = c.get(path).json()
    assert result["item"] == row and [s["text"] for s in result["sources"]] == [
        e["text"] for e in messages
    ]
    assert [s["member"] for s in result["sources"]] == [1, 2]
    first = c.get("/api/topics/source/1").json()["source"]
    assert first["id"] == 2 and first["text"] == messages[0]["text"] and first["full"]
    assert "互动线索" in longterm.context(m, "群里最近聊了什么")
    assert "群友2" in longterm.context(m, "读书会")
    assert not longterm.context(m, "我喜欢读书会吗")
    assert not longterm.context(m, "读书会", account="a" * 64, group="b" * 64, speaker="e" * 64)
    assert not m.search("读书会")
    with m._db() as db:
        revision = longterm.revision(db)
    remove = {"action": "delete", "id": row["id"]}
    assert c.post("/api/topics", json=remove).status_code == 400
    assert c.post("/api/topics", json={**remove, "confirm": True}).json()["ok"]
    assert c.get(path).status_code == 404
    assert (
        len(topics.search(m, "场地")) == 1 and len(c.get("/api/topics/originals").json()["items"]) == 2
    )
    assert c.post(
        "/api/topics", json={"action": "forget_source", "id": first["id"], "confirm": True}
    ).json()["ok"]
    assert not topics.search(m, "海报")
    assert c.get("/api/topics/source/1").status_code == 404
    assert c.post("/api/longhun/ingest", json=messages[0]).status_code == 400
    with m._db() as db:
        assert longterm.revision(db) > revision
        assert not db.execute("SELECT * FROM group_topic_fts").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_paginate_and_filter(example):
    m, c, _ = example
    for i in range(3, 65):
        group_summary.ingest(m, event(i, f"手作课程第{i}期。"))
    a = c.get("/api/topics/originals").json()
    b = c.get("/api/topics/originals", params={"before": a["items"][-1]["id"]}).json()
    assert a["has_more"] and len(a["items"]) == 50 and not b["has_more"]
    assert len({s["id"] for page in (a, b) for s in page["items"]}) == 64
    assert len(c.get("/api/topics/originals", params={"q": "读书会"}).json()["items"]) == 2
    for q in ["kind=typo", "before=-1", "before=0", "before=no", "before=99999999999999999999"]:
        assert c.get("/api/topics?" + q).status_code == 400


def test_by_source_uses_the_original_not_the_page_member_or_social_id(example):
    m, c, messages = example
    detail = c.get("/api/topics/1").json()
    anchor = detail["sources"][0]
    assert anchor["member"] == 1 and anchor["id"] != 1
    assert c.get("/api/topics/originals").json()["items"][-1]["member"] == 2
    path = f"/api/topics/originals/by-source/{anchor['id']}"
    for item in [
        event(42, "手作活动的场地我来安排。", speaker="d"),
        event(43, "手作活动的场地我来安排。", group="f"),
        {**event(44, "手作活动的场地我来安排。"), "account": "e" * 64},
    ]:
        assert group_summary.ingest(m, item)["status"] == "pending"
    for i in range(50, 107):
        assert group_summary.ingest(m, event(i, f"手作活动第{i}期的场地已确定。"))["status"] == "pending"

    result = c.get(path)
    assert result.headers["cache-control"] == "no-store"
    first = result.json()
    assert set(first) == {"items", "source_id", "has_more"}
    assert first["source_id"] == anchor["id"] and first["has_more"] and len(first["items"]) == 50
    cursor = first["items"][-1]["id"]
    second = c.get(path, params={"before": cursor}).json()
    assert not second["has_more"] and second["source_id"] == anchor["id"]
    all_rows = first["items"] + second["items"]
    assert len({row["id"] for row in all_rows}) == len(all_rows) == 58
    assert all(set(row) == set(anchor) and row["member"] == 1 and row["full"] for row in all_rows)
    assert [row["text"] for row in all_rows] == [
        *(f"手作活动第{i}期的场地已确定。" for i in reversed(range(50, 107))),
        messages[0]["text"],
    ]
    assert c.get(path, params={"q": "读书会", "before": cursor}).json()["items"] == [anchor]
    assert c.get(path, params={"q": "安排"}).json()["items"] == []
    remove = {"action": "forget_source", "id": anchor["id"], "confirm": True}
    assert c.post("/api/topics", json=remove).is_success
    assert c.get(path, params={"before": cursor}).status_code == 404
    assert c.get(path).status_code == 404
    assert c.get("/api/topics/originals").json()["items"]


def test_by_source_fails_closed(example):
    _, c, _ = example
    base = "/api/topics/originals"
    path = base + "/by-source/2"
    assert c.get(path).status_code == 200
    assert c.get(path, headers={"origin": "https://example.org"}).status_code == 403
    assert c.get(path, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.post(path, json={}).status_code == 405
    for rid in ["no", "-2", "0", "02", "2.0", str(2**63), "9" * 5000]:
        assert c.get(base + "/by-source/" + rid).status_code == 400
    assert c.get(base + "/by-source/1").status_code == 404
    for suffix in ["source_id=1", "speaker=a", "member=1", "q=a&q=b", "before=-1", "before=1&before=2"]:
        for url in (path, base):
            assert c.get(url + "?" + suffix).status_code == 400


def test_readonly_mcp_never_exposes_routes(example):
    from test_mcp import call, client

    m, _, messages = example

    async def run():
        async with client(m.path, "--read-only") as agent:
            assert not (await call(agent, "memory_search", query="读书会"))["results"]
            results = await call(agent, "memory_search", query="读书会", layer="topics")
            assert {x["kind"] for x in results["results"]} == {"relation", "topic"}
            result = await call(agent, "memory_get", id=results["results"][0]["id"], layer="topics")
            assert not result["verified"] and [s["text"] for s in result["sources"]] == [
                m["text"] for m in messages
            ]
            assert not any(
                key in str([result, results])
                for key in ("a" * 64, "b" * 64, "c" * 64, "event_id", "speaker")
            )

    asyncio.run(run())
