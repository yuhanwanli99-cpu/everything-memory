"""Exercise the console rotation without a network or real credentials."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from deploy import rotate


@pytest.mark.parametrize("kind", ["go", "qq"])
@pytest.mark.parametrize("stage", ["verify", "encrypt", "ok"])
def test_rotate_preserves_old_secret_on_failure(kind, stage, tmp_path, monkeypatch):
    secret = "synthetic-secret"
    dest = tmp_path / (kind + ".cred")
    dest.write_bytes(b"old")
    monkeypatch.setattr(rotate, "DIRECTORY", tmp_path)
    monkeypatch.setattr(rotate, "getpass", lambda _: secret)
    monkeypatch.setattr("builtins.input", lambda _: "12345")
    monkeypatch.setattr(rotate.httpx, "Client", lambda **_: nullcontext(None))
    verify = MagicMock(side_effect=ValueError if stage == "verify" else None)
    qq = MagicMock()
    qq.gateway = verify
    monkeypatch.setattr(rotate, "usage", verify)
    monkeypatch.setattr(rotate, "QQReplyClient", lambda *_: nullcontext(qq))

    def encrypt(args, **kwargs):
        verify.assert_called_once()
        assert secret not in " ".join(args) and secret.encode() in kwargs["input"]
        assert "--name=" + rotate.NAMES[kind] in args
        if stage == "encrypt":
            raise OSError
        Path(args[-1]).write_bytes(b"ciphertext")

    monkeypatch.setattr(rotate.subprocess, "run", encrypt)
    if stage == "ok":
        rotate.rotate(kind)
        assert dest.read_bytes() == b"ciphertext"
    else:
        with pytest.raises((OSError, ValueError)):
            rotate.rotate(kind)
        assert dest.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [dest]
