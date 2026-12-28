"""运行 python examples/mcp_client.py。用模拟私聊事件演示两个 Agent 共享一个临时库。"""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import Client, StdioServerParameters


def client(db: Path, *flags: str) -> Client:
    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-X", "utf8", "-m", "everything.mcp_server", "--db", str(db), *flags],
            cwd=Path(__file__).resolve().parents[1],
        ),
        read_timeout_seconds=45,
    )


async def call(agent: Client, name: str, **arguments) -> dict:
    result = await agent.call_tool(name, arguments)
    if result.is_error or result.structured_content is None:
        raise RuntimeError(str(result.content))
    return result.structured_content


async def demo() -> dict:
    with TemporaryDirectory(prefix="everything-mcp-demo-") as directory:
        db = Path(directory) / "demo.sqlite3"
        # 实际接入时由宿主确认收到的是本人获授权的私聊消息，再标记为 owner。
        async with client(db) as inbox:
            claim = await call(
                inbox,
                "memory_capture",
                text="我猜每晚多做一小时会提高项目完成率。",
                kind="hypothesis",
                actor="owner",
                source="模拟 QQ 私聊",
                external_id="msg-1",
            )
            feedback = await call(
                inbox,
                "memory_outcome",
                target_id=claim["id"],
                text="两次延长时间的任务都超时了，另两次同类任务按时完成。",
                relation="contradicts",
                actor="tool",
                source="模拟工时记录",
                external_id="log-1",
            )

        # 关闭第一个进程后，由另一个只读 Agent 独立定位并复核证据。
        async with client(db, "--read-only") as advisor:
            hits = await call(advisor, "memory_search", query="项目完成率")
            target = next(row for row in hits["results"] if row["kind"] == "hypothesis")
            review = await call(advisor, "memory_review", id=target["id"])
            if review["record"]["id"] != claim["id"] or review["contradicts"] != [feedback]:
                raise RuntimeError("读写两端的记录不一致")
            return review


if __name__ == "__main__":
    report = asyncio.run(demo())
    print("模拟 QQ 客户端已写入一条猜测和一条反馈。")
    print("第二个客户端检索到的猜测", report["record"]["text"])
    for key, label in (("supports", "支持"), ("contradicts", "反例"), ("uncertain", "待核实")):
        rows = report[key]
        print(f"{label} {len(rows)} 条")
        for row in rows:
            print(f"  [#{row['id']} · {row['source']}] {row['text']}")
