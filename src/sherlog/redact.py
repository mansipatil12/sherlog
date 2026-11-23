"""Secret redaction. Applied to everything sent to an LLM or a notifier."""
from __future__ import annotations

import math
import re
from collections import Counter

REDACTED = "[REDACTED]"

# (name, pattern). Group "secret" (if present) marks the span to replace;
# otherwise the entire match is replaced.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("slack_webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]+")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("private_key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("bearer", re.compile(r"(?i)\b(?:authorization:\s*)?bearer\s+(?P<secret>[A-Za-z0-9._~+/=-]{16,})")),
    ("url_creds", re.compile(r"(?P<pre>[a-z][a-z0-9+.-]*://[^\s/:@]+:)(?P<secret>[^\s/@]+)(?=@)")),
    ("kv_secret", re.compile(
        r"(?i)\b(?P<key>[A-Z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|"
        r"private[_-]?key|credential)[A-Z0-9_.-]*)\s*[:=]\s*(?P<q>['\"]?)(?P<secret>[^\s'\"]{6,})(?P=q)")),
]

_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_SAFE_HINT = re.compile(r"^[0-9a-f]{40}$")  # git SHAs are not secrets


def _entropy(s: str) -> float:
    c = Counter(s)
    n = len(s)
    return -sum(v / n * math.log2(v / n) for v in c.values())


def _sub_group(m: re.Match[str]) -> str:
    if "secret" in m.groupdict() and m.group("secret") is not None:
        s, e = m.span("secret")
        base = m.start()
        full = m.group(0)
        return full[: s - base] + REDACTED + full[e - base:]
    return REDACTED


class Redactor:
    def __init__(self, extra_patterns: list[str] | None = None,
                 known_secrets: list[str] | None = None,
                 entropy_threshold: float = 4.2):
        self.extra = [re.compile(p) for p in (extra_patterns or [])]
        # Longest first so overlapping values redact cleanly. Ignore trivial values.
        self.known = sorted({s for s in (known_secrets or []) if len(s) >= 6}, key=len, reverse=True)
        self.entropy_threshold = entropy_threshold

    def redact(self, text: str) -> str:
        if not text:
            return text
        for s in self.known:
            text = text.replace(s, REDACTED)
        for _, pat in _PATTERNS:
            text = pat.sub(_sub_group, text)
        for pat in self.extra:
            text = pat.sub(REDACTED, text)
        return _TOKEN.sub(self._entropy_sub, text)

    def _entropy_sub(self, m: re.Match[str]) -> str:
        tok = m.group(0)
        if REDACTED in tok or _SAFE_HINT.match(tok):
            return tok
        # Skip things that look like paths/identifiers (low variety) and pure hex hashes.
        if "/" in tok and tok.count("/") > 2:
            return tok
        if _entropy(tok) >= self.entropy_threshold and re.search(r"\d", tok) and re.search(r"[A-Za-z]", tok):
            return REDACTED
        return tok


def default_redactor(extra_patterns: list[str] | None = None) -> Redactor:
    """Redactor that also masks values of well-known secret env vars if present."""
    import os
    known = [v for k, v in os.environ.items()
             if any(h in k.upper() for h in ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "WEBHOOK"))
             and len(v) >= 8]
    return Redactor(extra_patterns, known)
