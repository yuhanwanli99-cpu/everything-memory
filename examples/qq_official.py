"""仅供受信后端管道使用的 QQ 官方单聊适配器，不接收公网请求或原始 webhook。

python examples/qq_official.py --app-id 123456789 --owner-openid OWNER_EXAMPLE --personal

上游完成验签和授权后，添加可信的 gateway_verified=true 和 app_id，再写入 UTF-8
JSONL 标准输入。标志本身不能验证身份，必须限制管道写入方。输出每行一个 JSON
收件状态。请先脱敏。只在本机提炼记忆，不生成回复、不登录 QQ、不发消息。
"""

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx

if __package__:
    from . import qq_chat
    from .qq_import import SENSITIVE
else:
    import qq_chat
    from qq_import import SENSITIVE

APP_ID = re.compile(r"[1-9][0-9]{0,19}")
OPEN_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")
GROUP_FIELDS = {"group_id", "group_openid", "guild_id", "channel_id", "member_openid"}
RICH_FIELDS = {
    "attachments",
    "embeds",
    "msg_elements",
    "ark",
    "ark_data",
    "markdown",
    "keyboard",
    "mentions",
    "media",
    "message_reference",
    "nudge",
}


def sensitive(text: str, owner_openid: str, app_id: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", normalized)
    return bool(
        SENSITIVE.search(normalized)
        or re.search(r"\[cq:|<@|<qqbot-|[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", normalized)
        or owner_openid.casefold() in normalized
        or app_id in normalized
    )


def _message_key(data, fallback_id):
    # A re-dispatch may change the envelope ID. A single d.id can span multiple indices.
    source_id = data.get("id", fallback_id)
    if not isinstance(source_id, str) or not re.fullmatch(r"[!-~]{1,262144}", source_id):
        return None
    scene = data.get("message_scene")
    if scene is None:
        scene = {}
    if not isinstance(scene, dict):
        return None
    ext = scene.get("ext")
    if ext is None:
        ext = {}
    if isinstance(ext, str):
        if len(ext) > 4096:
            return None
        try:
            ext = json.loads(ext or "{}")
        except (ValueError, RecursionError):
            return None
    elif isinstance(ext, list):
        # Official C2C payloads carry ["msg_idx=REFIDX_...==", ...].
        # Never forward, store or include other metadata (e.g. auth_token) in a digest.
        if len(ext) > 64 or any(not isinstance(x, str) or len(x) > 4096 for x in ext):
            return None
        indices = [x.partition("=")[2] for x in ext if x.startswith("msg_idx=")]
        if len(indices) > 1:
            return None
        ext = {"msg_idx": indices[0]} if indices else {}
    if not isinstance(ext, dict):
        return None
    index = None
    max_index = 4096 if isinstance(scene.get("ext"), list) else 128
    if "msg_idx" in ext:
        index = ext["msg_idx"]
        if type(index) in (int, float) and 0 <= index < float("inf"):
            index = str(int(index) if isinstance(index, float) and index.is_integer() else index)
        if (
            not isinstance(index, str)
            or not index.strip()
            or len(index) > max_index
            or not index.isprintable()
        ):
            return None
    return json.dumps([source_id, index], separators=(",", ":"))


def private_message(event, owner_openid: str, app_id: str) -> tuple[str, str, str] | None:
    """Parse trusted, verified private dispatches for one owner and application."""
    if not isinstance(event, dict) or event.get("gateway_verified") is not True:
        return None
    op = event.get("op", 0)
    if event.get("t") != "C2C_MESSAGE_CREATE" or type(op) is not int or op != 0:
        return None
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id) or str(event.get("app_id")) != app_id:
        return None
    data = event.get("d")
    if not isinstance(data, dict) or GROUP_FIELDS.intersection(event) or GROUP_FIELDS.intersection(data):
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot", False) is not False:
        return None
    if not isinstance(owner_openid, str) or not OPEN_ID.fullmatch(owner_openid):
        return None
    if author.get("user_openid") != owner_openid or GROUP_FIELDS.intersection(author):
        return None
    if type(data.get("message_type")) is not int or data["message_type"] != 0:
        return None
    if data.get("msg_type", 0) != 0:
        return None
    if any(part.get(key) not in (None, [], "") for part in (event, data) for key in RICH_FIELDS):
        return None
    text = data.get("content")
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 3000:
        return None
    text = text.strip()
    if sensitive(text, owner_openid, app_id):
        return None
    key = _message_key(data, event.get("id"))
    if key is None:
        return None
    bot = uuid5(NAMESPACE_URL, f"everything:qq:c2c:{app_id}:{owner_openid}")
    return bot.hex, text, str(uuid5(bot, key))


def relay(web, db, owner_openid, app_id, lines, output):
    threads = {}
    failed = False
    for line in lines:
        try:
            message = private_message(json.loads(line), owner_openid, app_id)
        except (ValueError, RecursionError):
            message = None
        try:
            result = qq_chat.ingest(web, db, threads, message) if message else {"status": "ignored"}
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            result = {"status": "error", "code": "request_failed"}
        print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
        failed |= result["status"] == "error"
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--owner-openid", required=True, help="仅接受本人的 user_openid")
    parser.add_argument("--app-id", required=True, help="仅接受指定机器人的 AppID")
    parser.add_argument("--url", type=qq_chat.local_url, help="本机 Everything 网页地址")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--personal", action="store_true", help="个人库，默认端口 18428")
    target.add_argument("--demo", action="store_true", help="演示库，默认端口 18427")
    target.add_argument("--db", type=Path, help="自定义库路径，默认端口 18427")
    args = parser.parse_args(argv)
    if not APP_ID.fullmatch(args.app_id) or not OPEN_ID.fullmatch(args.owner_openid):
        parser.error("请核对 AppID 和本人 user_openid 的格式。")
    db = args.db or (qq_chat.PERSONAL if args.personal else qq_chat.DEMO)
    if str(db).startswith(("\\\\", "//")):
        parser.error("请指定本地数据库路径。")
    port = 18428 if args.personal else 18427
    with httpx.Client(
        base_url=args.url or f"http://127.0.0.1:{port}",
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(180, connect=5),
    ) as web:
        return relay(
            web, db.expanduser().resolve(), args.owner_openid, args.app_id, sys.stdin, sys.stdout
        )


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
