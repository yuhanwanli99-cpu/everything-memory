"""Run the pinned local model for the lifetime of the web app only."""

import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from .generator import Model
from .runtime import ROOT


def _server_path():
    executable = "llama-server" if sys.platform == "linux" else "llama-server.exe"
    return ROOT / "models" / "llama" / executable


SERVER = _server_path()
WEIGHTS = ROOT / "models" / "Qwen3-1.7B-Q8_0.gguf"
NAME = "Qwen3-1.7B"


def _cpu_threads():
    cores = os.cpu_count() or 4
    if sys.platform != "linux":
        return min(6, cores)
    # Leave a core available for QQ, HTTP and vector search on the four-core host.
    setting = os.getenv("EVERYTHING_CPU_THREADS", "").strip()
    if setting in {"2", "3"}:
        return int(setting)
    return 2 if cores <= 2 else 3


def _use_gpu():
    if os.getenv("EVERYTHING_DEVICE", "auto").lower() == "cpu" or sys.platform != "win32":
        return False
    if not (SERVER.parent / "ggml-vulkan.dll").is_file():
        return False
    probe = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
    try:
        output = subprocess.check_output(
            [str(probe), "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            timeout=4,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return int(output.splitlines()[0]) >= 2700
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return False


def _lifetime_job(process):
    """Also stop the child when the user closes the Windows console abruptly."""
    if sys.platform != "win32":
        return None
    try:
        import win32api
        import win32con
        import win32job
    except ImportError:
        return None
    try:
        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        handle = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
        )
        win32job.AssignProcessToJobObject(job, handle)
        return job
    except win32api.error:
        # Some managed consoles do not allow nested job objects.
        return None


def _ready(process, address, token):
    with httpx.Client(
        trust_env=False, timeout=1.5, headers={"Authorization": "Bearer " + token}
    ) as client:
        deadline = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < deadline:
            try:
                response = client.get(address + "/v1/models")
                if response.is_success and any(x.get("id") == NAME for x in response.json()["data"]):
                    return True
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                pass
            time.sleep(0.25)
    return False


@contextmanager
def local_chat(disabled=False):
    if disabled:
        yield Model("", "", detail="本次启动未加载摘要模型。")
        return
    configured = Model.configured()
    if configured.url:
        yield configured
        return
    if not SERVER.is_file() or not WEIGHTS.is_file():
        if sys.platform == "linux":
            configured.detail = "未找到本机摘要模型，请检查 llama-server 和 GGUF 权重。"
        yield configured
        return
    for gpu in [True, False] if _use_gpu() else [False]:
        with _managed(gpu) as model:
            if model:
                yield model
                return
    yield Model("", NAME, detail="本机模型未能启动，请校验权重并重新启动。")


@contextmanager
def _managed(gpu):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    token = secrets.token_urlsafe(32)
    # Keep the ephemeral key out of command lines and files. Don't inherit cloud keys.
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "PATH",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
        }
    }
    env["LLAMA_API_KEY"] = token
    threads = str(_cpu_threads())
    compact = sys.platform == "linux" and os.getenv("EVERYTHING_COMPACT") == "1" and not gpu
    if sys.platform == "linux":
        # Only load bundled backends from this runtime, never an inherited search path.
        env["LD_LIBRARY_PATH"] = str(SERVER.parent)
        env["OMP_NUM_THREADS"] = threads
    args = [
        str(SERVER),
        "-m",
        str(WEIGHTS),
        "--alias",
        NAME,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--parallel",
        "1",
        "--ctx-size",
        "4096" if compact else "8192",
        "--threads",
        threads,
        "--reasoning",
        "off",
        "--offline",
        "--no-ui",
        "--no-slots",
        "--cache-ram",
        "0",
        "--no-cache-prompt",
        "--log-disable",
    ]
    if gpu or compact:
        args.extend(
            [
                "--cache-type-k",
                "q8_0",
                "--cache-type-v",
                "q8_0",
                "--flash-attn",
                "on",
                "--batch-size",
                "256" if compact else "512",
                "--ubatch-size",
                "64" if compact else "256",
            ]
        )
    if compact:
        args.append("--no-warmup")
    if not gpu:
        args.extend(["--device", "none", "--gpu-layers", "0"])
        if sys.platform == "linux":
            args.extend(["--poll", "0"])
    device = "Vulkan" if gpu else "CPU"
    print(f"Loading {NAME} locally ({device})...", flush=True)
    try:
        process = subprocess.Popen(
            args,
            env=env,
            cwd=SERVER.parent,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
    except OSError:
        yield None
        return
    job = None
    try:
        job = _lifetime_job(process)
        if _ready(process, address, token):
            yield Model(address + "/v1/chat/completions", NAME, token, process=process, device=device)
        else:
            yield None
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        if job:
            job.Close()
