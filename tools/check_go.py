"""只读检查 OpenCode Go 用量。只有显式 --test-vector 才会发送合成句子。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import httpx

if __name__ == "__main__" and not __package__:
    # CheckGo.cmd runs this file directly, with tools/ as sys.path[0].
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from everything.go_credentials import GoError, load_key, usage

VECTOR_URL = "https://opencode.ai/inference/go/openai/v1/embeddings"
WINDOWS = {"rolling": "5 小时", "weekly": "本周", "monthly": "本月"}
HELP = """用法  python tools/check_go.py [--test-vector]
默认仅查询 Go 用量。依次查找 OPENCODE_GO_API_KEY、DSH 中的同名引用、旧版 OpenCode 的 Go 密钥。
--test-vector 仅在三项均有余量时发送一句合成文本，消耗 Go 额度。
用量接口不返回 Use balance 开关。若其他请求同时用尽额度，启用此开关可能导致余额扣费。"""


def vector_probe(client: httpx.Client, key: str) -> int:
    response = client.post(
        VECTOR_URL,
        headers={"Authorization": f"Bearer {key}"},
        follow_redirects=False,
        json={"model": "text-embedding-3-small", "input": ["小猫在窗边晒太阳。"]},
    )
    if response.status_code != 200:
        raise GoError.http(response.status_code)
    payload = response.json()
    vector = payload["data"][0]["embedding"]
    if (
        not isinstance(vector, list)
        or not vector
        or not all(type(x) in (int, float) and math.isfinite(x) for x in vector)
    ):
        raise ValueError
    costs = payload.get("usage")
    meta = costs.get("opencode") if isinstance(costs, dict) else None
    source = meta.get("billing_source") if isinstance(meta, dict) else None
    if source in ("go", "go-plus"):
        billed = "是"
    elif source in ("balance", "byok", "free"):
        billed = "否（使用工作区余额）" if source == "balance" else "否"
    else:
        billed = "不确定"
    print(f"向量维度 {len(vector)}，计入 Go 额度 {billed}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args != ["--test-vector"]:
        print(HELP)
        return 0 if args in (["-h"], ["--help"]) else 2
    try:
        key, source = load_key()
        if not key:
            print(
                "缺少可用的 Go API 密钥。请在环境变量或 DSH 设置 OPENCODE_GO_API_KEY。", file=sys.stderr
            )
            return 1
        print(f"Go 凭据来源 {source}")
        with httpx.Client(
            headers={"User-Agent": "everything-go-check/1.0"},
            trust_env=False,
            follow_redirects=False,
            timeout=15.0,
        ) as client:
            windows = usage(client, key)
            for field, label in WINDOWS.items():
                meter = windows[field]
                print(f"{label}  {meter['status']}  已用 {meter['percent']}%")
            if args == ["--test-vector"]:
                if any(m["status"] != "ok" or m["percent"] >= 100 for m in windows.values()):
                    print("可用额度不足，已跳过向量测试。", file=sys.stderr)
                    return 1
                return vector_probe(client, key)
        return 0
    except GoError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, httpx.HTTPError):
        print("无法完成 OpenCode Go 请求，请检查网络。", file=sys.stderr)
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, RecursionError):
        print("未能验证 OpenCode Go 响应格式。", file=sys.stderr)
    except (httpx.InvalidURL, RuntimeError):
        # A library error can include a request header or server-provided text in its traceback.
        print("检查未完成，已隐藏错误详情以保护凭据。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
