"""Run the local app, the private systemd service, or the Windows SSH client."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB_SOCKET = Path("/run/everything-ui/web.sock")


def _notify_systemd(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as peer:
            peer.settimeout(2)
            peer.sendto(message, address)


def _worker_failed(qq, summary_model):
    if summary_model.process.poll() is not None or not qq.chat.worker.is_alive():
        return True
    if any(task is not None and task.done() for task in (qq.task, qq.worker)):
        return True
    connection = qq.connection
    # Gateway returns normally after an explicit QQ refusal. Don't retry a
    # rejected credential indefinitely. Unexpected task failures need recovery.
    if connection is not None and connection.done():
        return connection.cancelled() or connection.exception() is not None
    return False


def existing_instance(url):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "api/status", timeout=2.0) as resp:
            return json.loads(resp.read(65536)).get("app") == "everything-memory"
    except (OSError, ValueError, AttributeError):
        return False


async def serve(args, listener, marker, url, model, summary_model):
    import uvicorn

    from everything import ha_guard
    from everything.deployment import hosted
    from everything.runtime import DEFAULT_DB, PERSONAL_DB, open_memory
    from everything.webapp import create_app

    path = args.db or (PERSONAL_DB if args.personal else DEFAULT_DB)
    qq = None
    if args.personal and args.port == 18428 and not args.no_chat:
        from everything.qq_live import QQService

        if hosted():
            from everything.qq_config import ServerSettings

            settings = ServerSettings()
            settings.load()
            qq = QQService(settings=settings)
        else:
            qq = QQService()
    memory = open_memory(path, vectors=not args.no_vector)
    if hosted() and memory.encoder is None:
        raise RuntimeError("服务器向量模型缺失。")
    app = create_app(memory, model=model, summary_model=summary_model, qq=qq)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=args.port,
            log_level="warning",
            access_log=False,
            proxy_headers=False,
            ws="none",
        )
    )
    process = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started and not process.done():
        await asyncio.sleep(0.05)
    if process.done():
        return await process
    # Stopping requires a write to the local filesystem. No endpoint can stop the app.
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(os.getpid()), encoding="ascii")
    print(f"Everything  {url}     Ctrl+C to stop", flush=True)
    if args.open or args.open_qq:
        webbrowser.open(url + ("#qq" if args.open_qq else ""))
    try:
        if hosted():
            _notify_systemd(b"READY=1\nWATCHDOG=1")
            loop = asyncio.get_running_loop()
            next_notify = loop.time() + 20
        while not process.done() and marker.is_file():
            if hosted() and not server.should_exit:
                if not ha_guard.permitted():
                    raise RuntimeError("主机运行许可已过期。")
                if _worker_failed(qq, summary_model):
                    raise RuntimeError("后台进程意外退出，交由 systemd 重新启动。")
                if loop.time() >= next_notify:
                    _notify_systemd(b"WATCHDOG=1")
                    next_notify = loop.time() + 20
            await asyncio.sleep(0.5)
    finally:
        server.should_exit = True
        await process
        marker.unlink(missing_ok=True)


def main():
    from everything.deployment import hosted, linked
    from everything.go_chat import DEFAULT_MODEL, MODELS
    from everything.runtime import PERSONAL_DB

    parser = argparse.ArgumentParser(description="Everything 个人记忆本地演示")
    data = parser.add_mutually_exclusive_group()
    data.add_argument("--personal", action="store_true", help="独立空白个人库")
    data.add_argument("--db", type=Path, help="指定其他本地库文件")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-vector", action="store_true", help="仅用关键词")
    parser.add_argument("--no-chat", action="store_true", help="关闭生成模型，仅使用记忆检索和整理功能")
    parser.add_argument(
        "--go-model", choices=MODELS, default=DEFAULT_MODEL, help="日常聊天使用的 Go 模型"
    )
    parser.add_argument(
        "--no-summary", action="store_true", help="本次不启动摘要模型，待提炼消息仍在本机排队"
    )
    parser.add_argument("--open", action="store_true", help="在浏览器打开")
    parser.add_argument("--open-qq", action="store_true", help="在浏览器打开 QQ 配对面板")
    parser.add_argument("--stop", action="store_true", help="停止这个端口上由本目录启动的实例")
    args = parser.parse_args()
    if args.port is None:
        args.port = 18428 if args.personal else 18427
    if not 1 <= args.port <= 65535:
        parser.error("请使用有效端口号。")
    if (args.personal or args.db) and linked(args.db or PERSONAL_DB):
        from deploy.windows_link import main as link

        if args.port != 18428 or args.no_chat or args.no_summary or args.no_vector or args.db:
            parser.error("个人库已迁至服务器，请直接运行 Personal.cmd。")
        if args.stop:
            raise SystemExit(link(["--stop"]))
        flags = ["--open-qq"] if args.open_qq else (["--open"] if args.open else [])
        raise SystemExit(link(flags))
    if hosted() and (
        not args.personal
        or args.port != 18428
        or args.no_vector
        or args.no_chat
        or args.no_summary
        or not PERSONAL_DB.is_file()
        or not PERSONAL_DB.stat().st_size
    ):
        parser.error("服务器需要完整的个人库、模型和默认配置。")
    url = f"http://127.0.0.1:{args.port}/"
    marker = ROOT / "data" / f".web-{args.port}.running"
    if args.stop:
        marker.unlink(missing_ok=True)
        return
    family = socket.AF_UNIX if hosted() else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as listener:
        if hosted():
            # The private runtime directory is created and cleared by systemd.
            listener.bind(str(WEB_SOCKET))
            os.chmod(WEB_SOCKET, 0o660)
            url = str(WEB_SOCKET)
        elif sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            if not hosted():
                listener.bind(("127.0.0.1", args.port))
        except OSError:
            if marker.is_file() and existing_instance(url):
                print(f"Everything  {url}")
                if args.open or args.open_qq:
                    webbrowser.open(url + ("#qq" if args.open_qq else ""))
                return
            parser.error("端口被占用，请用 --port 指定一个空闲端口。")
        try:
            from everything.generator import Model
            from everything.go_chat import GoChat
            from everything.local_model import local_chat

            model = (
                Model("", "", detail="本次启动已关闭聊天。") if args.no_chat else GoChat(args.go_model)
            )
            with local_chat(args.no_chat or args.no_summary) as summary_model:
                if hosted() and (
                    not model.status()["ready"]
                    or not summary_model.process
                    or not summary_model.status()["ready"]
                ):
                    raise RuntimeError("服务器聊天凭据或托管摘要模型未就绪。")
                asyncio.run(serve(args, listener, marker, url, model, summary_model))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
