"""Per-user, machine-local QQ setup. No credentials in the API or the memory DB."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, replace
from getpass import getpass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .runtime import PERSONAL_DB

CONFIG = PERSONAL_DB.with_name("qq.dpapi")


@dataclass(frozen=True, repr=False)
class Bot:
    app_id: str
    secret: str
    owner: str | None = None
    enabled: bool = True
    mode: str = "chat"

    def __post_init__(self):
        if not isinstance(self.app_id, str) or not re.fullmatch("[1-9][0-9]{0,19}", self.app_id):
            raise ValueError("请检查 QQ 机器人的 AppID。")
        if not isinstance(self.secret, str) or not re.fullmatch("[!-~]{8,256}", self.secret):
            raise ValueError("请检查 QQ 机器人的 AppSecret。")
        if self.owner is not None and (
            not isinstance(self.owner, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", self.owner)
            or self.owner in (".", "..")
        ):
            raise ValueError("QQ 本人绑定信息无效。")
        if type(self.enabled) is not bool or self.mode not in ("chat", "open"):
            raise ValueError("无效的 QQ 配置。")
        if self.mode == "open" and self.owner is not None:
            raise ValueError("直接私聊模式不使用固定收件人。")


class ServerSettings:
    """Systemd owns this immutable, direct-message-only configuration."""

    def load(self) -> Bot:
        from .deployment import credential

        try:
            bot = Bot(**json.loads(credential("qq.json")))
            if not bot.enabled or bot.mode != "open" or bot.owner is not None:
                raise ValueError
            return bot
        except (TypeError, ValueError, RecursionError):
            raise ValueError("请检查服务器上的 QQ 私聊凭据及模式。") from None

    def save(self, bot: Bot):
        raise ValueError("服务器配置只读。")


class Settings:
    def __init__(self, path: Path = CONFIG):
        self.path = path

    def load(self) -> Bot | None:
        if not self.path.is_file():
            return None
        try:
            import win32crypt

            data = win32crypt.CryptUnprotectData(self.path.read_bytes(), None, None, None, 1)[1]
            return Bot(**json.loads(data))
        except Exception:  # noqa: BLE001 - sanitize native DPAPI and JSON errors
            raise ValueError(
                "无法解密 QQ 配置，请用原 Windows 账户启动或运行 QQ.cmd 重新设置。"
            ) from None

    def save(self, bot: Bot):
        try:
            import win32crypt

            blob = win32crypt.CryptProtectData(
                json.dumps(asdict(bot)).encode(), "Everything QQ", None, None, None, 1
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                tmp = Path(stream.name)
                try:
                    stream.write(blob)
                except OSError:
                    stream.close()
                    tmp.unlink(missing_ok=True)
                    raise
            try:
                tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - never include native errors or secrets
            raise ValueError("无法保存 QQ 配置。请检查当前 Windows 账户和数据目录。") from None


def contact_card(config: Bot, target: Path, *, transport=None):
    """Render only the official bot profile URL. Never encode credentials or pairing codes."""
    import segno

    from .qq_reply import QQReplyClient, QQReplyError

    try:
        with QQReplyClient(config.app_id, config.secret, None, transport=transport) as client:
            url = client._authorized("/users/@me").get("share_url")
        if not isinstance(url, str) or len(url) > 512:
            raise ValueError
        parts = urlsplit(url)
        fields = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
        if (
            parts.scheme != "https"
            or parts.netloc != "qun.qq.com"
            or parts.path != "/qunpro/robot/qunshare"
            or parts.fragment
            or set(fields) - {"robot_appid", "robot_uin", "biz_type"}
            or fields.get("robot_appid") != [config.app_id]
            or not fields.get("robot_uin")
            or any(len(v) != 1 or not re.fullmatch(r"[0-9]{1,22}", v[0]) for v in fields.values())
        ):
            raise ValueError
        segno.make_qr(url, error="M").save(str(target), scale=6, border=4)
    except (ValueError, OSError, QQReplyError):
        raise ValueError("无法获取或保存官方机器人名片，请检查 QQ 连接和本机数据目录。") from None


def manage():
    if sys.platform != "win32":
        raise ValueError("QQ 直连使用当前 Windows 账户的凭据保护服务。")
    settings = Settings()
    try:
        config = settings.load()
    except ValueError as exc:
        print(exc)
        config = None
    if config:
        state = (
            "访客可聊 · 确认本人后共用个人库"
            if config.mode == "open"
            else ("已配对" if config.owner else "待配对")
        )
        print("QQ 私聊", state, "启用中" if config.enabled else "已停用")
        print(
            "1  打开个人库\n2  暂停或恢复 QQ\n3  改为仅本人配对或重置绑定\n4  更新机器人凭据\n5  直接回复所有平台允许的私聊\n6  显示机器人名片二维码\n0  退出"
        )
        choice = input("请选择 ").strip()
    else:
        print("运行个人库时会连接 QQ。默认回复平台允许的私聊，仅已确认的本人可读写个人记忆。")
        choice = "4"
    if choice == "4":
        app = input("AppID ").strip()
        secret = os.environ.pop("QQ_BOT_APP_SECRET", "") or getpass("AppSecret（不回显） ")
        owner = config.owner if config and config.app_id == app else None
        mode = config.mode if config and config.app_id == app else "open"
        config = Bot(app, secret, owner, mode=mode)
        from .qq_reply import QQReplyClient, QQReplyError

        try:
            with QQReplyClient(app, secret, owner) as client:
                client.gateway()
        except QQReplyError as exc:
            raise ValueError(f"未更改配置。{exc}") from None
        settings.save(config)
    elif config and choice == "2":
        config = replace(config, enabled=not config.enabled)
        settings.save(config)
        if not config.enabled:
            print("已暂停 QQ，网页仍可使用。")
            return
    elif config and choice == "3":
        if input("保留历史和记忆。输入 YES 切换为仅本人配对，重置绑定 ").strip() != "YES":
            return
        settings.save(replace(config, owner=None, enabled=True, mode="chat"))
    elif config and choice == "5":
        if input("访客可单轮聊天，仅确认的本人能使用个人记忆。输入 YES 启用 ").strip() != "YES":
            return
        settings.save(replace(config, owner=None, enabled=True, mode="open"))
    elif config and choice == "6":
        target = settings.path.with_name("qq-contact.png")
        contact_card(config, target)
        os.startfile(target)
        return
    elif choice != "1":
        return

    import subprocess
    import webbrowser

    from run import ROOT, existing_instance

    url = "http://127.0.0.1:18428/"
    if existing_instance(url):
        webbrowser.open(url + "#qq")
    else:
        subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "run.py"), "--personal", "--open-qq"], check=False
        )


if __name__ == "__main__":
    try:
        manage()
    except (KeyboardInterrupt, EOFError):
        pass
    except ValueError as exc:
        print(exc)
        sys.exit(1)
