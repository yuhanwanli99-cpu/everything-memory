"""Install the pinned Windows x64 CPU/Vulkan build in this project. No system changes."""

import hashlib
import io
import zipfile
from pathlib import Path

import httpx

BIN = Path(__file__).resolve().parents[1] / "models" / "llama"
ARCHIVE = (
    "https://github.com/ggml-org/llama.cpp/releases/download/b13721/llama-b13721-bin-win-vulkan-x64.zip"
)
LICENSE = "https://raw.githubusercontent.com/ggml-org/llama.cpp/b13721/LICENSE"
ALLOWED = {
    "llama-server.exe",
    "llama-server-impl.dll",
    "llama-common.dll",
    "llama.dll",
    "ggml.dll",
    "ggml-base.dll",
    "ggml-vulkan.dll",
    "libomp.dll",
    "mtmd.dll",
    "LICENSE-LLVM-OpenMP",
}


def fetch(url, digest):
    for use_proxy in (True, False):
        try:
            response = httpx.get(url, follow_redirects=True, timeout=90, trust_env=use_proxy)
            response.raise_for_status()
            break
        except httpx.HTTPError:
            if not use_proxy:
                raise RuntimeError("下载失败，请检查 GitHub 连接后重试。") from None
    if hashlib.sha256(response.content).hexdigest() != digest:
        raise ValueError("下载校验不通过，未安装。")
    return response.content


def install(archive, license_text):
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        names = set(z.namelist())
        if not ALLOWED.issubset(names):
            raise ValueError("运行时缺少必要文件。")
        BIN.mkdir(exist_ok=True, parents=True)
        for name in sorted(names):
            if name in ALLOWED or (
                name.startswith("ggml-cpu-") and name.endswith(".dll") and Path(name).name == name
            ):
                (BIN / name).write_bytes(z.read(name))
    (BIN / "LICENSE-llama.cpp.txt").write_bytes(license_text)


if __name__ == "__main__":
    install(
        fetch(ARCHIVE, "3f70ff3e095674ff18579206c09eaf1a19f662b59fdea535fca6d7a589bdc2f5"),
        fetch(LICENSE, "94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d"),
    )
    print(f"llama.cpp b13721 installed in {BIN}")
