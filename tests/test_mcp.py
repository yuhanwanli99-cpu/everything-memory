"""Real stdio and independent processes, including the compatibility handshake."""

import asyncio
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters


def client(db: Path, *flags: str, mode: str = "auto") -> Client:
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=[
                "-X",
                "utf8",
                "-m",
                "everything.mcp_server",
                "--db",
                str(db),
                "--no-vector",
                *flags,
            ],
            cwd=Path(__file__).resolve().parents[1],
        ),
        mode=mode,
        read_timeout_seconds=45,
    )


async def call(agent: Client, tool: str, **kwargs) -> dict:
    result = await agent.call_tool(tool, kwargs)
    assert not result.is_error, result.content
    assert result.structured_content is not None, result.content
    return result.structured_content


def test_readonly_layer_search(tmp_path):
    from everything import longterm
    from everything.memory import Memory

    db = tmp_path / "layer.sqlite3"
    memory = Memory(db)
    quote = "周六在青禾图书馆北门集合。"
    with memory._db(write=True) as conn:
        longterm.add_group(
            conn,
            account="a" * 64,
            group="b" * 64,
            speaker="c" * 64,
            event_id="e" * 64,
            summary=quote,
            quote=quote,
            created_at="2026-01-01T00:00:00+00:00",
        )
    longterm.change(memory, {"action": "add", "scope": "personal", "text": "称呼我小渔。"})

    async def scenario():
        async with client(db, "--read-only") as agent:

            async def search(layer, q):
                result = await call(agent, "memory_search", query=q, layer=layer)
                assert result["layer"] == layer
                return result["results"]

            social = await search("social", "青禾图书馆")
            assert len(social) == 1 and social[0]["quote"] == quote
            assert not {"account", "speaker", "group", "event_id"}.intersection(social[0])
            assert not await search("personal", "青禾图书馆")
            assert (await search("persona", "小渔"))[0]["kind"] == "style"

    asyncio.run(scenario())


def test_independent_clients_share_evidence_and_permissions(tmp_path):
    db = tmp_path / "临时 测试.sqlite3"
    read_tools = {"memory_get", "memory_search", "memory_review", "memory_answer"}

    async def scenario():
        async with client(db) as writer:
            tools = {t.name: t for t in (await writer.list_tools()).tools}
            assert tools.keys() == read_tools | {"memory_capture", "memory_revise", "memory_outcome"}
            assert all(tools[name].annotations.read_only_hint for name in read_tools)
            assert not tools["memory_capture"].annotations.read_only_hint
            assert (await writer.call_tool("memory_forget", {"id": 1, "confirm": True})).is_error
            idea = await call(writer, "memory_capture", text="或许要买新显卡。")
            assert idea["actor"] == "agent" and idea["kind"] == "note"
            as_fact = await writer.call_tool("memory_capture", {"text": "我买了显卡", "kind": "fact"})
            assert as_fact.is_error
            item = {
                "text": "开发效率能随加班提高吗？",
                "actor": "owner",
                "kind": "hypothesis",
                "source": "模拟私聊",
                "external_id": "m-20",
            }
            claim = await call(writer, "memory_capture", **item)
            retry = await call(writer, "memory_capture", **item)
            assert claim["id"] == retry["id"]
            revised = await call(
                writer,
                "memory_revise",
                id=claim["id"],
                text="增加一个小时就能提高项目完成率？",
                expected_version=claim["version"],
            )
            stale = await writer.call_tool(
                "memory_revise",
                {"id": claim["id"], "text": "过时覆盖", "expected_version": claim["version"]},
            )
            assert stale.is_error
            assert revised["version"] == claim["version"] + 1
            evidence = {"target_id": claim["id"], "text": "本周两次都超时。", "relation": "contradicts"}
            invalid = await writer.call_tool("memory_outcome", {**evidence, "actor": "agent"})
            assert invalid.is_error
            logged = await call(writer, "memory_outcome", actor="tool", **evidence)

        async with client(db, "--read-only", mode="legacy") as reader:
            assert {t.name for t in (await reader.list_tools()).tools} == read_tools
            assert (await reader.call_tool("memory_capture", {"text": "只读客户端"})).is_error
            assert (await reader.call_tool("memory_get", {"id": 999999})).is_error
            retrieved = await call(reader, "memory_get", id=claim["id"])
            assert retrieved["text"] == revised["text"]
            assert any(r["text"] == claim["text"] for r in retrieved["history"])
            hits = await call(reader, "memory_search", query="项目完成率")
            assert any(hit["id"] == claim["id"] for hit in hits["results"])
            review = await call(reader, "memory_review", id=claim["id"])
            assert review["contradicts"][0]["id"] == logged["id"]
            assert not review["supports"]
            answer = await call(reader, "memory_answer", query="项目完成率怎样？")
            assert answer["saved_id"] is None and answer["answer"]
            assert answer["contradicts"][0]["id"] == logged["id"]

    asyncio.run(scenario())


def test_delete_requires_matching_preview_and_cascades(tmp_path):
    async def scenario():
        async with client(tmp_path / "delete.sqlite3", "--allow-delete") as admin:
            tools = {t.name: t for t in (await admin.list_tools()).tools}
            assert tools["memory_forget"].annotations.destructive_hint
            row = await call(admin, "memory_capture", text="待遗忘测试")
            key = row["id"]
            direct = await admin.call_tool(
                "memory_forget", {"id": key, "confirm": True, "expected_ids": [key]}
            )
            assert direct.is_error
            first = await call(admin, "memory_forget", id=key)
            assert not first["deleted"] and first["ids"] == [key]
            denied = await admin.call_tool("memory_forget", {"id": key, "confirm": True})
            assert denied.is_error
            await call(admin, "memory_revise", id=key, text="新版本", expected_version=1)
            changed = await admin.call_tool(
                "memory_forget",
                {
                    "id": key,
                    "confirm": True,
                    "expected_ids": first["ids"],
                    "expected_versions": first["versions"],
                },
            )
            assert changed.is_error
            second = await call(admin, "memory_forget", id=key)
            assert second["versions"] == [2]
            for late in ({"expected_versions": first["versions"]}, {}):
                delayed = await admin.call_tool(
                    "memory_forget", {"id": key, "confirm": True, "expected_ids": first["ids"], **late}
                )
                assert delayed.is_error
            first = second
            feedback = await call(
                admin,
                "memory_outcome",
                target_id=key,
                text="后续反馈",
                relation="uncertain",
                actor="owner",
            )
            stale = await admin.call_tool(
                "memory_forget",
                {
                    "id": key,
                    "confirm": True,
                    "expected_ids": first["ids"],
                    "expected_versions": first["versions"],
                },
            )
            assert stale.is_error
            preview = await call(admin, "memory_forget", id=key)
            assert set(preview["ids"]) == {key, feedback["id"]}
            removed = await call(
                admin,
                "memory_forget",
                id=key,
                confirm=True,
                expected_ids=preview["ids"],
                expected_versions=preview["versions"],
            )
            assert removed["deleted"]
            for deleted_id in removed["ids"]:
                assert (await admin.call_tool("memory_get", {"id": deleted_id})).is_error

    asyncio.run(scenario())
