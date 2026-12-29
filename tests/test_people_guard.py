"""Offline confirmation races for the people graph, using only synthetic data."""

from contextlib import closing, contextmanager

import pytest
from starlette.testclient import TestClient

from everything import people
from everything.generator import Model
from everything.memory import Memory
from everything.webapp import create_app


def add_edge(memory, person, role, replace_id=None):
    source = memory.capture(f"星子是我的{role}。")
    return people.save_relation(
        memory, 0, role, person, source["id"], expected_version=source["version"], replace_id=replace_id
    )["id"]


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    memory = Memory(":memory:")
    with closing(memory._anchor):
        person = people.save_person(memory, "星子")["id"]
        edge = add_edge(memory, person, "同学")
        app = create_app(memory, Model("", ""))
        with closing(TestClient(app, base_url="http://127.0.0.1")) as web:
            yield memory, web, person, edge


@pytest.mark.parametrize("kind", ["person", "relation"])
@pytest.mark.parametrize("change", ["append", "replace", "rename"])
def test_confirmation_is_bound_to_the_displayed_graph(graph, kind, change):
    memory, web, person, edge = graph
    shown = web.get("/api/companion").json()
    path = f"/api/companion/{kind}/remove"
    payload = {"id": person if kind == "person" else edge, "revision": shown["revision"]}
    if change == "rename":
        people.save_person(memory, "青叶", person_id=person)
    elif change == "replace":
        edge = add_edge(memory, person, "同事", replace_id=edge)
    else:
        add_edge(memory, person, "同事")
    fresh = people.snapshot(memory)
    assert len(fresh["relations"]) == (2 if change == "append" else 1)
    assert fresh["revision"] > shown["revision"]
    rejected = web.post(path, json=payload)
    assert rejected.status_code == 409 and "刷新" in rejected.json()["detail"]
    assert people.snapshot(memory) == fresh

    confirmed = {"id": person if kind == "person" else edge, "revision": fresh["revision"]}
    assert web.post(path, json=confirmed).json()["item"] == {"id": confirmed["id"], "deleted": True}
    after = people.snapshot(memory)
    assert after["revision"] > fresh["revision"]
    assert [p["id"] for p in after["people"]] == ([0] if kind == "person" else [0, person])
    assert after["relations"] == (
        [] if kind == "person" else [r for r in fresh["relations"] if r["id"] != edge]
    )
    assert memory.count() == (1 if change == "rename" else 2)
    assert web.post(path, json=confirmed).status_code == 409
    assert people.snapshot(memory) == after


def test_person_edit_checks_the_graph_version_shown_with_the_form(graph):
    memory, web, person, _ = graph
    path = "/api/companion/person"
    revision = web.get("/api/companion").json()["revision"]
    original = {"person_id": person, "name": "星子", "aliases": []}
    for extra in ({}, {"revision": None}):
        assert web.post(path, json={**original, **extra}).status_code == 409
    for invalid in (True, "1", -1, 2**63):
        assert web.post(path, json={**original, "revision": invalid}).status_code == 422
    saved = {**original, "aliases": ["星星"], "revision": revision}
    assert web.post(path, json=saved).status_code == 200
    fresh = people.snapshot(memory)
    stale = {**original, "name": "新名字", "revision": revision}
    assert web.post(path, json=stale).status_code == 409
    assert people.snapshot(memory) == fresh
    assert fresh["people"][-1]["aliases"] == ["星星"]
    latest = {**saved, "name": "新名字", "revision": fresh["revision"]}
    assert web.post(path, json=latest).json()["item"]["name"] == "新名字"
    assert web.post(path, json={"name": "新人物"}).status_code == 200


@pytest.mark.parametrize("kind", ["person", "relation"])
def test_no_http_fallback_for_unversioned_or_malformed_confirmations(graph, kind):
    memory, web, person, edge = graph
    before = people.snapshot(memory)
    path = f"/api/companion/{kind}/remove"
    target = person if kind == "person" else edge
    for extra in ({}, {"revision": None}):
        response = web.post(path, json={"id": target, **extra})
        assert response.status_code == 409 and "刷新" in response.json()["detail"]
    for value in (True, str(before["revision"]), -1, 2**63):
        assert web.post(path, json={"id": target, "revision": value}).status_code == 422
    assert web.post(path, json={"id": 0, "revision": before["revision"]}).status_code == 422
    assert people.snapshot(memory) == before


@pytest.mark.parametrize("kind", ["person", "relation", "edit"])
def test_revision_checked_after_writer_acquires_lock(graph, monkeypatch, kind):
    memory, _, person, edge = graph
    shown = people.snapshot(memory)
    original = memory._db

    @contextmanager
    def interleave(write=False):
        if write:
            monkeypatch.setattr(memory, "_db", original)
            people.save_person(memory, "青叶", person_id=person)
        with original(write=write) as db:
            yield db

    monkeypatch.setattr(memory, "_db", interleave)
    if kind == "edit":
        with pytest.raises(ValueError, match="已变化"):
            people.save_person(memory, "旧表单", person_id=person, expected_revision=shown["revision"])
        assert people.snapshot(memory)["people"][-1]["name"] == "青叶"
        return
    remove = people.remove_person if kind == "person" else people.remove_relation
    target = person if kind == "person" else edge
    with pytest.raises(ValueError, match="已变化"):
        remove(memory, target, expected_revision=shown["revision"])
    assert people.snapshot(memory)["relations"] == shown["relations"]
    assert remove(memory, target)["deleted"]  # Direct trusted callers retain ID-only semantics.
