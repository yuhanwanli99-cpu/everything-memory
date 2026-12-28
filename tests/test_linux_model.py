"""Simulate the managed llama.cpp process without binding a port or loading weights."""

from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from everything import generator, local_model


class ModelPath(PurePosixPath):
    def is_file(self):
        return self.name in {"llama-server", "llama-server.exe", "Qwen3-1.7B-Q8_0.gguf"}


@pytest.fixture
def runtime(monkeypatch):
    env = {
        "OPENCODE_GO_API_KEY": "synthetic-cloud-key",
        "LD_LIBRARY_PATH": "/unrelated",
        "LD_PRELOAD": "/unrelated/injected.so",
        "LLAMA_API_KEY": "stale-token",
    }
    fake_os = SimpleNamespace(environ=env, getenv=env.get, cpu_count=lambda: 4)
    monkeypatch.setattr(local_model, "os", fake_os)
    monkeypatch.setattr(generator, "os", fake_os)
    monkeypatch.setattr(local_model, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(local_model, "ROOT", ModelPath("/srv/Everything"))
    weights = local_model.ROOT / "models" / "Qwen3-1.7B-Q8_0.gguf"
    monkeypatch.setattr(local_model, "SERVER", local_model._server_path())
    monkeypatch.setattr(local_model, "WEIGHTS", weights)

    sock = MagicMock()
    sock.socket.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 16543)
    monkeypatch.setattr(local_model, "socket", sock)
    popen = Mock()
    popen.return_value.poll.return_value = None
    monkeypatch.setattr(local_model, "subprocess", SimpleNamespace(Popen=popen, DEVNULL=-3))
    http = MagicMock()
    client = http.Client.return_value.__enter__.return_value
    client.get.return_value.json.return_value = {"data": [{"id": local_model.NAME}]}
    http.post.return_value.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
    monkeypatch.setattr(local_model, "httpx", http)
    monkeypatch.setattr(generator, "httpx", http)
    return SimpleNamespace(env=env, os=fake_os, popen=popen, http=http, client=client)


@pytest.mark.parametrize(
    ("cores", "setting", "expected"),
    [(4, "", 3), (2, "", 2), (4, "2", 2), (4, " 3 ", 3), (4, "99", 3), (2, "invalid", 2)],
)
def test_linux_threads(runtime, cores, setting, expected):
    runtime.os.cpu_count = lambda: cores
    runtime.env["EVERYTHING_CPU_THREADS"] = setting
    assert local_model._cpu_threads() == expected


def test_linux_managed_model_uses_local_libraries_token_and_schema(runtime, capsys):
    runtime.env["EVERYTHING_CPU_THREADS"] = "2"
    with local_model.local_chat() as model:
        args = runtime.popen.call_args.args[0]
        options = runtime.popen.call_args.kwargs
        env = options["env"]
        directory = local_model.ROOT / "models" / "llama"
        assert args[0] == str(directory / "llama-server")
        assert args[args.index("-m") + 1] == str(local_model.WEIGHTS)
        assert options["cwd"] == directory
        assert env["LD_LIBRARY_PATH"] == str(directory)
        assert "LD_PRELOAD" not in env and "OPENCODE_GO_API_KEY" not in env
        assert env["OMP_NUM_THREADS"] == args[args.index("--threads") + 1] == "2"
        assert args[args.index("--host") + 1] == "127.0.0.1"
        assert args[args.index("--parallel") + 1] == "1"
        assert args[args.index("--device") + 1] == "none"
        assert args[args.index("--gpu-layers") + 1] == "0"
        assert args[args.index("--poll") + 1] == "0"
        assert args[args.index("--ctx-size") + 1] == "8192"
        assert "--cache-type-k" not in args
        assert {"--offline", "--no-ui", "--no-cache-prompt", "--log-disable"} <= set(args)
        assert model.status()["ready"] and model.device == "CPU"
        assert model.process is runtime.popen.return_value
        token = env["LLAMA_API_KEY"]
        assert token and token == model.token and token != "stale-token"
        assert token not in str(args) and token not in repr(model)
        assert token not in capsys.readouterr().out
        headers = {"Authorization": "Bearer " + token}
        assert runtime.http.Client.call_args.kwargs["headers"] == headers
        assert runtime.http.Client.call_args.kwargs["trust_env"] is False
        runtime.client.get.assert_called_once_with("http://127.0.0.1:16543/v1/models")
        schema = {"type": "object"}
        assert model.complete([], schema=schema) == "{}"
        request = runtime.http.post.call_args
        assert request.args[0] == "http://127.0.0.1:16543/v1/chat/completions"
        assert request.kwargs["headers"] == headers
        assert request.kwargs["json"]["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "memory", "strict": True, "schema": schema},
        }
    model.process.terminate.assert_called_once()
    model.process.wait.assert_called_once_with(timeout=10)


def test_linux_compact_standby_has_small_cache_and_uses_same_model(runtime):
    runtime.env["EVERYTHING_COMPACT"] = "1"
    with local_model.local_chat() as model:
        args = runtime.popen.call_args.args[0]
        assert model.device == "CPU"
        assert args[args.index("-m") + 1] == str(local_model.WEIGHTS)
        assert args[args.index("--ctx-size") + 1] == "4096"
        assert args[args.index("--cache-type-k") + 1] == "q8_0"
        assert args[args.index("--cache-type-v") + 1] == "q8_0"
        assert args[args.index("--ubatch-size") + 1] == "64"
        assert "--no-warmup" in args


def test_linux_missing_server_and_external_override(runtime, monkeypatch):
    monkeypatch.setattr(local_model, "SERVER", local_model.SERVER.with_name("missing"))
    with local_model.local_chat() as model:
        assert not model.status()["ready"]
        assert "llama-server" in model.detail and ".cmd" not in model.detail
    runtime.env["EVERYTHING_CHAT_URL"] = "http://127.0.0.1:8080/v1/chat/completions"
    with local_model.local_chat() as model:
        assert model.url == runtime.env["EVERYTHING_CHAT_URL"]
        assert model.process is None
    runtime.popen.assert_not_called()


def test_linux_child_exit_before_ready(runtime):
    runtime.popen.return_value.poll.return_value = 127
    with local_model.local_chat() as model:
        assert not model.status()["ready"]
    runtime.client.get.assert_not_called()
    runtime.popen.return_value.terminate.assert_not_called()


def test_windows_keeps_executable_and_cpu_defaults(runtime, monkeypatch):
    local_model.sys.platform = "win32"
    executable = local_model._server_path()
    assert executable.name == "llama-server.exe"
    monkeypatch.setattr(local_model, "SERVER", executable)
    monkeypatch.setattr(local_model, "_lifetime_job", lambda process: None)
    runtime.os.cpu_count = lambda: 12
    runtime.env["EVERYTHING_CPU_THREADS"] = "2"
    with local_model.local_chat() as model:
        assert model.status()["ready"]
        args = runtime.popen.call_args.args[0]
        assert args[0] == str(executable) and "--poll" not in args
        assert args[args.index("--threads") + 1] == "6"
        assert "LD_LIBRARY_PATH" not in runtime.popen.call_args.kwargs["env"]
