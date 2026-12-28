"""OpenCode Go for the user's interactive chat only. No unattended model jobs."""

from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

import httpx

from .generator import ModelError
from .go_credentials import GoError, load_key, usage

URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
USER_AGENT = "Everything-Memory/0.4.0"
DEFAULT_MODEL = "hy4-flash"
MODELS = {
    "hy4-flash": ("Hy4.1 Flash", "none"),
    "deepseek-v4.1-flash": ("DeepSeek V4.1 Flash", "low"),
    "glm-5.3": ("GLM-5.3", "low"),
}


class GoChat:
    """Credentials never live in a conversation, command-line argument or public status."""

    local = False

    def __init__(self, model_id=DEFAULT_MODEL):
        if model_id not in MODELS:
            raise ValueError("此 OpenCode Go 模型尚未配置。")
        self.model_id = model_id
        self.name, self.effort = MODELS[model_id]
        self.last_billing = None
        self.blocked = ""

    def status(self):
        key, _ = load_key()
        detail = self.blocked
        if not key:
            detail = "未找到 Go 凭据。请检查 DSH 或 OPENCODE_GO_API_KEY，然后重新检查。"
        return {
            "ready": bool(key) and not detail,
            "model": self.name,
            "model_id": self.model_id,
            "local": False,
            "provider": "OpenCode Go",
            "detail": detail,
        }

    def complete(self, messages, *, session_id: str):
        if self.blocked:
            raise ModelError(self.blocked)
        key, _ = load_key()
        if not key:
            raise ModelError("未找到 OpenCode Go 凭据，请运行 CheckGo.cmd。")
        if not session_id:
            raise ModelError("缺少对话标识，请新建对话。")
        if any(key in item["content"] for item in messages):
            raise ModelError("内容包含凭据，未发送。")
        # Use a different ID from the local thread, stable across turns and restarts.
        session = "ses_" + uuid5(NAMESPACE_URL, "everything:go:" + session_id).hex
        headers = {"Authorization": "Bearer " + key, "x-opencode-session": session}
        try:
            with httpx.Client(
                headers={"User-Agent": USER_AGENT},
                timeout=httpx.Timeout(90.0, connect=10.0),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                # Don't send the prompt unless all three windows are available.
                meters = usage(client, key)
                if any(
                    meters[k]["status"] != "ok" or meters[k]["percent"] >= 100
                    for k in ("rolling", "weekly", "monthly")
                ):
                    raise ModelError(
                        "Go 额度暂不可用，本次未提交聊天内容。请运行 CheckGo.cmd 查看用量。"
                    )
                response = client.post(
                    URL,
                    headers=headers,
                    json={
                        "model": self.model_id,
                        "messages": messages,
                        "stream": False,
                        "max_tokens": 2048,
                        "reasoning_effort": self.effort,
                    },
                )
            if response.status_code != 200:
                message = {
                    401: "Go 凭据未通过验证，请运行 CheckGo.cmd 核对来源。",
                    403: "Go 暂不允许这次请求，请核对订阅和模型权限。",
                    429: "Go 当前限流或额度已用尽，请稍后再试。",
                }.get(response.status_code, "Go 模型暂不可用，请稍后再试。")
                raise ModelError(f"HTTP {response.status_code}  {message}")
            data = response.json()
            info = data.get("usage") if isinstance(data, dict) else None
            meta = info.get("opencode") if isinstance(info, dict) else None
            billing = meta.get("billing_source") if isinstance(meta, dict) else None
            cost = info.get("cost") if isinstance(info, dict) else None
            if billing not in ("go", "go-plus") or type(cost) not in (int, float) or cost != 0:
                self.blocked = (
                    "未能确认本次由 Go 订阅全额覆盖，已暂停云端请求，请核对平台账单和余额回退设置。"
                )
                raise ModelError(self.blocked)
            self.last_billing = billing
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ModelError("这次回复超过输出上限。请缩小问题范围后重试。")
            reply = choice["message"]["content"]
            if not isinstance(reply, str):
                raise TypeError
            reply = re.sub(r"(?is)<think>.*?(?:</think>|$)", "", reply).strip()
            if not reply or len(reply) > 100_000 or "\x00" in reply or key in reply:
                raise ValueError
            return reply
        except GoError as exc:
            raise ModelError(str(exc)) from None
        except httpx.TimeoutException:
            raise ModelError("OpenCode Go 响应超时，未自动重发。") from None
        except (httpx.HTTPError, OSError):
            raise ModelError("无法连接 OpenCode Go。请运行 CheckGo.cmd 核对连接。") from None
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, RecursionError):
            raise ModelError("Go 返回的内容或计费信息不完整，未保存这次回复。") from None
