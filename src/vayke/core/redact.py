"""Scrub secrets from text before it is shown, logged or stored.

Provider errors sometimes echo the request back: the key in a ``?key=``
query, an ``Authorization: Bearer ...`` header, or the raw key in a message.
``scrub`` replaces every value registered with ``remember_secret``, anything
shaped like a key or token, and payment card numbers with ``[redacted]``, and keeps the rest
(status codes, error types, plain messages) so errors stay useful.
"""
from __future__ import annotations

import re
import threading

MARK = "[redacted]"
MIN_SECRET_LEN = 8  # shorter values are not keys and would scrub ordinary words

_lock = threading.Lock()
_secrets: set[str] = set()
_ordered: tuple[str, ...] = ()  # longest first, so a secret that prefixes another cannot leave a tail

_HEADER_NAMES = r"(?:x-goog-api-key|x-api-key|api[_-]?key|access[_-]?token|client[_-]?secret|authorization)"
_VALUE = r"[^\s\"',;&}]"
# A value after a header name or an auth scheme is a secret when it holds a
# digit or is long; "Basic authentication" and "api_key: missing" are prose.
_LOOKS_SECRET = r"(?=" + _VALUE + r"{20,}|[^\s\"',;&}\d]*\d)"
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer <token>, Basic <token>
    (re.compile(r"\b(Bearer|Basic)\s+" + _LOOKS_SECRET + r"[\w.~+/=\-]{6,}", re.I), r"\1 " + MARK),
    # x-api-key: ..., api_key=..., "api_key": "...", Authorization: <raw token>
    (re.compile(r"(" + _HEADER_NAMES + r"[\"']?\s*[:=]\s*[\"']?)(?!(?:Bearer|Basic)\b)" + _LOOKS_SECRET
                + _VALUE + r"{6,}", re.I), r"\1" + MARK),
    # ?key=... &token=... in a URL
    (re.compile(r"([?&](?:key|token|secret|sig|signature|password)=)[^&\s\"'<>#]+", re.I), r"\1" + MARK),
    # OpenAI, Anthropic, OpenRouter style: sk-..., sk-ant-..., sk-proj-..., sk-or-v1-...
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), MARK),
    # Google
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), MARK),
    # Groq, xAI
    (re.compile(r"\b(?:gsk_|xai-)[A-Za-z0-9]{12,}"), MARK),
    # JSON Web Tokens: three base64url parts, the first starting with {"...
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}"), MARK),
)


# Payment card numbers: 13 to 19 digits, optionally grouped by single spaces or
# dashes, that pass the Luhn check (so ordinary long numbers are left alone).
_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _card(m: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return MARK if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)


def remember_secret(value: str) -> None:
    """Scrub ``value`` from every later ``scrub`` result. Values shorter than
    ``MIN_SECRET_LEN`` characters are ignored."""
    global _ordered
    if not isinstance(value, str):
        return
    value = value.strip()
    if len(value) < MIN_SECRET_LEN:
        return
    with _lock:
        if value not in _secrets:
            _secrets.add(value)
            _ordered = tuple(sorted(_secrets, key=len, reverse=True))


def forget_secrets() -> None:
    """Drop every remembered secret (tests, or after a key is removed)."""
    global _ordered
    with _lock:
        _secrets.clear()
        _ordered = ()


def scrub(text: str) -> str:
    """``text`` with remembered secrets and key-shaped strings replaced by ``[redacted]``."""
    if not text:
        return "" if text is None else text
    if not isinstance(text, str):
        text = str(text)
    with _lock:
        secrets = _ordered
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, MARK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return _CARD.sub(_card, text)
