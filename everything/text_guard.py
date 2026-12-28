"""Shared accidental credential-paste guard for chat and local plugin text."""

from __future__ import annotations

import re
import unicodedata

from .identity import is_proof

# Mobile clipboard direction marks and zero-width separators must not defeat
# matching. Strip them only for detection, never from the user's stored text.
FORMATTING = r"\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff"
_FORMATTING = re.compile(f"[{FORMATTING}]")

# A small guard for common accidental pastes, not a general-purpose credential detector.
CREDENTIAL = re.compile(
    r"(?:密码|口令|密钥|令牌|私钥|验证码|password|passwd|access[_ -]?key|api[_ -]?key|api[_ -]?token|secret|token)"
    r"\s*(?:是|为|[:=])\s*[^\s]{4,}"
    r"|(?:sk[-_]|gh[pousr]_)[\w-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|bearer\s+[\w.\-]{10,}"
    # Start at a scheme boundary so long ASCII text is scanned only once.
    r"|(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/]+@",
    re.IGNORECASE,
)


def sensitive(text):
    normalized = _FORMATTING.sub("", unicodedata.normalize("NFKC", text))
    return CREDENTIAL.search(normalized) is not None or is_proof(normalized)
