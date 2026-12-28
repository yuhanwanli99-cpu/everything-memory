"""离线导入本人私聊。例子使用虚构账号和测试消息，不会登录或连接 QQ。

python examples/qq_import.py --owner 10001 --demo examples/qq_sample.jsonl
"""

import argparse
import asyncio
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import TextIO

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]

# Best effort only. The caller remains responsible for choosing a trusted, redacted export.
SENSITIVE = re.compile(
    r"密码|口令|密钥|秘钥|私钥|令牌|助记词|验证码|校验码|动态码|授权码|恢复码"
    r"|pass(?:word|wd|phrase)|access[\s_-]*key|api[\s_-]*key|secret|token|authorization"
    r"|bearer\s|cookie|session[_-]?id|private key|(?:sk[-_]|gh[pousr]_)[\w-]{8,}"
    r"|[a-z][a-z0-9+.-]{0,24}://[^\s/:]+:[^\s/]+@|^\d{4,8}$",
    re.IGNORECASE,
)


def owner_id(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise argparse.ArgumentTypeError("请提供数字形式的本人 QQ 号")
    return value


def plain_text(message) -> str:
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, list):
        return ""
    parts = []
    for segment in message:
        if not isinstance(segment, dict) or segment.get("type") != "text":
            return ""
        data = segment.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            return ""
        parts.append(data["text"])
    return "".join(parts).strip()


def capture_args(event, owner: str) -> dict | None:
    """Accept only a text-only, owner-authored private message from a trusted export."""
    if not isinstance(event, dict) or event.get("post_type") != "message":
        return None
    if event.get("message_type") != "private" or "group_id" in event or event.get("sub_type") == "group":
        return None
    sender = event.get("sender", {})
    if not isinstance(sender, dict) or str(sender.get("user_id", owner)) != owner:
        return None
    if str(event.get("user_id")) != owner:
        return None
    bot = str(event.get("self_id", "0"))
    mid = str(event.get("message_id", ""))
    if not re.fullmatch(r"\d{1,20}", bot) or not re.fullmatch(r"-?\d{1,20}", mid):
        return None
    text = plain_text(event.get("message", event.get("raw_message")))
    if not text or len(text) > 100_000 or "\0" in text:
        return None
    normalized = unicodedata.normalize("NFKC", text)
    if re.search(r"\[CQ:", normalized, re.IGNORECASE) or SENSITIVE.search(normalized):
        return None
    return {
        "text": text,
        "kind": "note",
        "actor": "owner",
        "source": "QQ 私聊",
        "external_id": f"onebot:{bot}:{owner}:{mid}",
    }


async def collect(agent: Client, lines: TextIO, owner: str) -> int:
    ids = set()
    repeated = skipped = failures = 0
    while line := await asyncio.to_thread(lines.readline):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            skipped += 1
            continue
        capture = capture_args(event, owner)
        if capture is None:
            skipped += 1
            continue
        # The database resolves duplicates by source + external_id, even across runs.
        result = await agent.call_tool("memory_capture", capture)
        if result.is_error or not result.structured_content:
            failures += 1
            continue
        record_id = result.structured_content["id"]
        if record_id in ids:
            repeated += 1
        ids.add(record_id)
    print(
        f"本批确认 {len(ids)} 条（含已入库） · 批内重复 {repeated} 条 · 过滤 {skipped} 条 · 失败 {failures} 条"
    )
    return int(failures > 0)


async def run(args, lines: TextIO) -> int:
    command = ["-X", "utf8", "-m", "everything.mcp_server"]
    if args.db is not None:
        command.extend(["--db", str(args.db.expanduser().resolve())])
    if args.no_vector:
        command.append("--no-vector")
    server = StdioServerParameters(command=sys.executable, args=command, cwd=ROOT)
    async with Client(server, read_timeout_seconds=60) as agent:
        return await collect(agent, lines, args.owner)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "input", nargs="?", default="-", help="UTF-8 JSONL 文件，省略或用 - 时读取标准输入"
    )
    parser.add_argument("--owner", required=True, type=owner_id, help="仅接收此账号发来的私聊文本")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--demo", action="store_true", help="使用网页演示库")
    target.add_argument("--db", type=Path, help="写入指定库")
    parser.add_argument("--no-vector", action="store_true", help="仅建全文索引")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            sys.stdin.reconfigure(encoding="utf-8-sig")
            return asyncio.run(run(args, sys.stdin))
        with Path(args.input).open(encoding="utf-8-sig") as lines:
            return asyncio.run(run(args, lines))
    except (OSError, UnicodeError, ExceptionGroup):
        print("导入中断。请检查输入文件、UTF-8 编码和 MCP 进程。可安全重试同一份导出。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
