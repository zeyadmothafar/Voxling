"""Scrub secrets from text before it is shown, logged or stored.

Provider errors sometimes echo the request back: the key in a ``?key=``
query, an ``Authorization: Bearer ...`` header, or the raw key in a message.
``scrub`` replaces every value registered with ``remember_secret``, anything
shaped like a key or token, and payment card numbers with ``[redacted]``, and keeps the rest
(status codes, error types, plain messages) so errors stay useful.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import re
import threading
from collections.abc import Mapping
from typing import Any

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
    # Google: standard keys, and the authorization keys AI Studio makes since 28 May 2026
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), MARK),
    (re.compile(r"\bAQ\.[0-9A-Za-z_\-]{16,}(?:\.[0-9A-Za-z_\-]+)*"), MARK),
    # Groq, xAI
    (re.compile(r"\b(?:gsk_|xai-)[A-Za-z0-9]{12,}"), MARK),
    # api_key=value written as an assignment (no spaces): a value even when it is all letters
    (re.compile(r"(" + _HEADER_NAMES + r"=)" + _VALUE + r"{8,}", re.I), r"\1" + MARK),
    # GitHub, GitLab, Hugging Face, Slack, AWS access key IDs
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{20,}"
                r"|hf_[A-Za-z0-9]{20,}|xox[abposr]-[A-Za-z0-9\-]{10,}|(?:AKIA|ASIA)[0-9A-Z]{16})\b"), MARK),
    # PEM private keys, whole block (or up to the end when the block is cut off)
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S), MARK),
    # JSON Web Tokens: three base64url parts, the first starting with {"...
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}"), MARK),
)


# Voxling's own keys, also one with its last few characters cut off; a file called vox_transcription.wav is far shorter. No word
# edge before it: in JSON a new line is the letter n, right before the key.
_VOXLING_KEY = re.compile(r"vox_[0-9A-Za-z]{34,}")
_KEY_LENGTH = 40
# A key that a narrow window or an email broke over two or three lines (in JSON, at any depth, too).
_BREAK = r"[ \t]*=?(?:\r?\n|\r|(?:\\+r)?\\+n|\\+r)[ \t>]*"
_WRAPPED_KEY = re.compile(r"vox_([0-9A-Za-z]*)" + _BREAK + r"([0-9A-Za-z]+)(?:(" + _BREAK + r")([0-9A-Za-z]+))?")


def _wrapped(m: re.Match[str]) -> str:
    """Only what is a whole key once put together: its length, with small and capital letters and digits in it."""
    two, rest = m[1] + m[2], (m[3] or "") + (m[4] or "")
    for key, left in ((two, rest), (two + (m[4] or ""), "")):
        if (len(key) == _KEY_LENGTH and any(c.isdigit() for c in key) and any(c.isupper() for c in key)
                and any(c.islower() for c in key)):
            return MARK + left
    return m[0]


def has_voxling_key(text: str) -> bool:
    return hide_voxling_keys(text) != text


def hide_voxling_keys(text: str) -> str:
    """Text on its way to a model (JSON too), without any Voxling key in it: one that was in a window, a file or the clipboard
    must not be said aloud or typed somewhere. A key in a picture of the screen can't be found this way."""
    return _WRAPPED_KEY.sub(_wrapped, _VOXLING_KEY.sub(MARK, text)) if "vox_" in text else text


def _finite(node: Any) -> Any:
    if isinstance(node, float) and not math.isfinite(node):
        return None
    if isinstance(node, Mapping):
        return {("null" if isinstance(k, float) and not math.isfinite(k) else k): _finite(v) for k, v in node.items()}
    return [_finite(v) for v in node] if isinstance(node, (list, tuple)) else node


def json_for_model(obj: Any, **how: Any) -> str:
    """A request to a model, without any Voxling key in it, that every service can read: Python writes NaN and Infinity for a
    number that is none (an empty sum in a sheet), and that is no JSON. It becomes null, as it does in a browser."""
    try:
        text = json.dumps(obj, allow_nan=False, **how)
    except ValueError as exc:
        if "circular" in str(exc).lower():
            raise
        text = json.dumps(_finite(obj), allow_nan=False, **how)
    return hide_voxling_keys(text)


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


# "Basic <base64 of user:password>": short, all letters, no digit, so the
# Bearer/Basic rule above misses it. It is a secret when it decodes to "x:y".
_BASIC = re.compile(r"\b(Basic\s+)([A-Za-z0-9+/]{4,}={0,2})(?![\w+/=])", re.I)


def _basic(m: re.Match[str]) -> str:
    token = m.group(2)
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4), validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return m.group(0)
    user, sep, _ = raw.partition(":")
    return m.group(1) + MARK if sep and user and raw.isprintable() else m.group(0)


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
    text = hide_voxling_keys(text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    text = _BASIC.sub(_basic, text)
    return _CARD.sub(_card, text)


class ScrubbingFormatter(logging.Formatter):
    """A log formatter that scrubs the whole line, traceback included, so a key
    an exception or a third-party library put in a message never reaches the
    log file."""

    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))
