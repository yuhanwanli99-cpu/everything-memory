from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from everything.answer import ask
from everything.encoder import LocalEncoder
from everything.memory import Memory
from everything.runtime import open_memory
from everything.samples import EXAMPLES, populate_once, seed
from everything.webapp import create_app


@pytest.fixture(autouse=True)
def no_host_model(monkeypatch):
    monkeypatch.delenv("EVERYTHING_CHAT_URL", raising=False)
    monkeypatch.delenv("EVERYTHING_PROMPT_FILE", raising=False)


@pytest.fixture(scope="module")
def knowledge():
    memory = Memory(":memory:", encoder=LocalEncoder())
    seed(memory)
    return memory


def test_demo_questions(knowledge):
    a, b, hosts, laptop, qq, digest = [ask(knowledge, q) for q in EXAMPLES]
    assert a["answer"] == b["answer"] and "不一致" in b["answer"]
    for k in ("supports", "contradicts", "uncertain"):
        assert len(a[k]) == 1 and a[k] == b[k]
    assert [h["kind"] for h in hosts["evidence"]] == ["fact", "plan"]
    assert "2 台" in hosts["answer"] and "备选" in hosts["answer"]
    assert "显存 8 GB" in laptop["answer"] and len(laptop["evidence"]) == 1
    assert "决定" in qq["answer"] and "手机" in qq["answer"]
    assert digest["mode"] == "近期摘要"
    assert knowledge.count() == 10


@pytest.mark.parametrize(
    "question",
    [
        "多加班一小时就能按时完成项目，对吧？",
        "每晚多做一小时，肯定有效吧？",
        "每晚多做一小时肯定会降低项目完成率吧？",
        "每天多干60分钟有帮助吗",
    ],
)
def test_opposing_prompts_keep_both_sides(knowledge, question):
    answer = ask(knowledge, question)
    assert answer["supports"] and answer["contradicts"] and answer["gaps"]


def test_source_and_intent(knowledge):
    assert not ask(knowledge, "我昨天晚上睡了几小时？")["evidence"]
    assert not ask(knowledge, "我的生日是哪一天？")["evidence"]
    assert "只找到助手建议" in ask(knowledge, "我最近换过显卡吗？")["answer"]
    assert "已失效" in ask(knowledge, "以前记录的显存是多少？")["answer"]
    assert ask(knowledge, "我打算添置什么配置的云主机？")["evidence"][0]["kind"] == "plan"


def test_demo_deletion_survives_startup(tmp_path):
    path = tmp_path / "empty.sqlite3"
    memory = open_memory(path, vectors=False)
    assert not memory.count()
    populate_once(memory, path)
    rid = memory.list_records(kind="hypothesis")[0]["id"]
    memory.forget(rid, confirm=True)
    restarted = open_memory(path, vectors=False)
    populate_once(restarted, path)
    assert restarted.count() == 6


def test_auto_capture_versus_question(tmp_path):
    memory = open_memory(tmp_path / "chat.sqlite3")
    assert not ask(memory, "记住，灯塔项目的代号是蒲公英。")["saved_id"]
    new = ask(memory, "记住，灯塔项目的代号是蒲公英。", save=True)
    assert new["saved_id"] and new["evidence"][0]["kind"] == "note"
    question = "灯塔项目的代号是什么？"
    response = ask(memory, question, save=True)
    assert response["saved_id"] and "蒲公英" in response["answer"]
    memory.forget(new["saved_id"], confirm=True)
    assert memory.count() == 1
    assert not ask(memory, question)["evidence"]


def test_http_lifecycle_permissions_and_concurrent_change(tmp_path):
    memory = open_memory(tmp_path / "example.sqlite3", vectors=False)
    with TestClient(create_app(memory), base_url="http://127.0.0.1:18427") as client:
        assert client.get("/").status_code == 200
        status = client.get("/api/status").json()
        assert not status["demo"] and status["count"] == 0
        assert status["mcp"]["mcpServers"]["everything"]["args"][-2] == str(memory.path)
        endpoint = "/api/memories"
        payload = {"text": "清晨写作能提高产量", "kind": "hypothesis"}
        assert (
            client.post(endpoint, json=payload, headers={"Origin": "http://localhost:3000"}).status_code
            == 403
        )
        assert client.get(endpoint, headers={"host": "example.org"}).status_code == 403
        assert client.post(endpoint, content="x").status_code == 415
        assert client.post(endpoint, json={"text": []}).status_code == 422
        assert client.post(endpoint, json={"text": " "}).status_code == 400
        item = client.post(endpoint, json=payload).json()
        path = endpoint + "/" + str(item["id"])
        assert client.get(endpoint + "?kind=hypothesis").json()["total"] == 1
        change = {"text": "晚间写作能提高产量", "expected_version": 1}
        assert client.patch(path, json=change).json()["version"] == 2
        assert client.patch(path, json=change).status_code == 409
        feedback = {"text": "没有明显变化", "relation": "contradicts", "expected_version": 1}
        assert client.post(path + "/outcomes", json=feedback).status_code == 409
        feedback["expected_version"] = 2
        client.post(path + "/outcomes", json=feedback).raise_for_status()
        assert client.get(path).json()["record"]["history"][0]["text"] == payload["text"]
        assert len(client.post("/api/ask", json={"query": "晚间写作"}).json()["contradicts"]) == 1
        assert client.post(path + "/forget", json={"confirm": True}).status_code == 400
        assert memory.count() == 2
        scope = client.post(path + "/forget", json={}).json()
        assert len(scope["ids"]) == 2
        cmd = {"confirm": True, "expected_ids": scope["ids"]}
        assert client.post(path + "/forget", json=cmd).status_code == 400
        cmd["expected_versions"] = scope["versions"]
        memory.revise(item["id"], "修订后的假设")
        assert client.post(path + "/forget", json=cmd).status_code == 409
        assert memory.count() == 2
        cmd["expected_versions"] = client.post(path + "/forget", json={}).json()["versions"]
        assert client.post(path + "/forget", json=cmd).json()["deleted"]
        assert client.get(path).status_code == 404 and not memory.count()


def test_optional_generator_uses_only_loopback(monkeypatch, knowledge):
    def model(url, **kwargs):
        prompt = kwargs["json"]["messages"][-1]["content"]
        data = json.loads(prompt)
        assert data["records"]["supports"] and data["records"]["contradicts"]
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "模拟生成结果"}}]},
        )

    monkeypatch.setattr(httpx, "post", model)
    monkeypatch.setenv("EVERYTHING_CHAT_URL", "https://example.org/v1/chat/completions")
    with pytest.raises(ValueError):
        ask(knowledge, EXAMPLES[0])
    monkeypatch.setenv("EVERYTHING_CHAT_URL", "http://127.0.0.1:9999/v1/chat/completions")
    assert ask(knowledge, EXAMPLES[0])["answer"] == "模拟生成结果"

    def disconnected(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "post", disconnected)
    fallback = ask(knowledge, EXAMPLES[0])
    assert fallback["mode"] == "本地摘录" and fallback["supports"]


def test_mcp_button_cannot_change_the_active_library(tmp_path):
    memory = open_memory(tmp_path / "clean.sqlite3", vectors=False)
    with TestClient(create_app(memory), base_url="http://127.0.0.1:18427") as client:
        assert client.post("/api/mcp-check", json={"db": "override"}).status_code == 400
        answer = client.post("/api/mcp-check", json={})
        assert answer.status_code == 200, answer.text
        assert "小时" in answer.json()["claim"] and "超时" in answer.json()["counter"]
        assert memory.count() == 0


def test_library_pages_count_distinct_records_beyond_the_retrieval_pool():
    memory = Memory(":memory:")
    with TestClient(create_app(memory), base_url="http://127.0.0.1:18427") as client:

        def page(offset, **filters):
            return client.get(
                "/api/memories", params={"q": "初雪", "limit": 100, "offset": offset, **filters}
            ).json()

        ids = set()
        for n in range(1, 406):
            text = ("初雪 " * (240 if n == 1 else 1)) + str(n)
            ids.add(memory.capture(text, kind="plan" if n <= 125 else "note")["id"])
            if n in (99, 100, 101, 125):
                tail = page(100)
                assert tail["total"] == n
                assert len(tail["items"]) == max(0, n - 100)
        hits = [r["id"] for offset in range(0, 405, 100) for r in page(offset)["items"]]
        assert len(hits) == len(ids) and set(hits) == ids
        assert page(405) == {"total": 405, "items": []}
        plans = page(100, kind="plan")
        assert plans["total"] == 125 and len(plans["items"]) == 25
        assert all(row["kind"] == "plan" for row in plans["items"])
        assert len(memory.search("初雪", limit=100)) == 100
