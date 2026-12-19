from __future__ import annotations

import threading

import pytest

from voxling.core import redact
from voxling.core.redact import MARK, forget_secrets, remember_secret, scrub


@pytest.fixture(autouse=True)
def clean_secrets():
    forget_secrets()
    yield
    forget_secrets()


def test_mark():
    assert MARK == "[redacted]"


def test_remembered_secret_is_scrubbed_everywhere():
    remember_secret("my-private-value-123")
    text = "failed: my-private-value-123 was rejected (my-private-value-123)"
    assert scrub(text) == "failed: [redacted] was rejected ([redacted])"


def test_short_values_are_ignored():
    remember_secret("abc")
    remember_secret("1234567")
    remember_secret("")
    assert scrub("abc 1234567 abc") == "abc 1234567 abc"
    remember_secret("12345678")
    assert scrub("abc 12345678 abc") == "abc [redacted] abc"


def test_surrounding_whitespace_is_not_part_of_the_secret():
    remember_secret("  padded-secret-value \n")
    assert scrub("x padded-secret-value y") == "x [redacted] y"
    remember_secret("   short ")
    assert scrub("short") == "short"


def test_non_text_secrets_are_ignored():
    remember_secret(None)  # type: ignore[arg-type]
    remember_secret(12345678)  # type: ignore[arg-type]
    assert scrub("12345678") == "12345678"


def test_longer_secrets_win_over_their_prefixes():
    remember_secret("prefix-secret")
    remember_secret("prefix-secret-and-a-longer-tail")
    assert scrub("key=prefix-secret-and-a-longer-tail!") == "key=[redacted]!"


def test_forget_secrets():
    remember_secret("temporary-secret")
    forget_secrets()
    assert scrub("temporary-secret") == "temporary-secret"


@pytest.mark.parametrize("text, hidden", [
    ("key sk-abcdefghijklmnopqrstuvwx rejected", "sk-abcdefghijklmnopqrstuvwx"),
    ("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz_0123456789-abc", "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz_0123456789-abc"),
    ("sk-proj-AbCdEfGhIjKlMnOp1234", "sk-proj-AbCdEfGhIjKlMnOp1234"),
    ("sk-or-v1-0123456789abcdef0123456789abcdef", "sk-or-v1-0123456789abcdef0123456789abcdef"),
    ("AIzaSyA1234567890abcdefghijklmnopqrstuvw", "AIzaSyA1234567890abcdefghijklmnopqrstuvw"),
    ("gsk_abcdefghijklmnopqrstuvwxyz0123456789", "gsk_abcdefghijklmnopqrstuvwxyz0123456789"),
    ("xai-abcdefghijklmnopqrstuvwxyz0123456789", "xai-abcdefghijklmnopqrstuvwxyz0123456789"),
    ("Authorization: Bearer abc.def-ghi_jkl123", "abc.def-ghi_jkl123"),
    ("authorization: bearer ABCDEF123456", "ABCDEF123456"),
    ("Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl", "eyJhbGciOiJIUzI1NiJ9"),
    ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl here", "eyJzdWIiOiIxIn0"),
    ("x-api-key: abcdef123456", "abcdef123456"),
    ("X-Api-Key: abcdef123456", "abcdef123456"),
    ("x-goog-api-key: abcdef123456", "abcdef123456"),
    ('{"x-api-key": "abcdef123456"}', "abcdef123456"),
    ('{"api_key": "abcdef123456", "model": "m"}', "abcdef123456"),
    ("api_key=abcdef123456", "abcdef123456"),
    ("api-key = abcdef123456", "abcdef123456"),
    ("apikey=abcdef123456&x=1", "abcdef123456"),
    ("access_token=abcdef123456", "abcdef123456"),
    ("Authorization: abcdef123456", "abcdef123456"),
    ("https://api.example.com/v1/models?key=abcdef123456", "abcdef123456"),
    ("https://api.example.com/v1?alt=sse&key=abc123", "abc123"),
    ("GET /v1?token=abc123&page=2", "abc123"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
])
def test_key_shaped_text_is_scrubbed(text, hidden):
    out = scrub(text)
    assert hidden not in out
    assert MARK in out


@pytest.mark.parametrize("text, expected", [
    ("Authorization: Bearer abc.def-ghi_jkl123", "Authorization: Bearer [redacted]"),
    ("x-api-key: abcdef123456", "x-api-key: [redacted]"),
    ("https://h.example/v1?key=abc123&alt=sse", "https://h.example/v1?key=[redacted]&alt=sse"),
    ("https://h.example/v1?alt=sse&key=abc123#frag", "https://h.example/v1?alt=sse&key=[redacted]#frag"),
    ('{"api_key": "abcdef123456", "model": "m"}', '{"api_key": "[redacted]", "model": "m"}'),
    ("error 401: invalid key sk-abcdefghijklmnop.", "error 401: invalid key [redacted]."),
])
def test_the_rest_of_the_message_survives(text, expected):
    assert scrub(text) == expected


@pytest.mark.parametrize("text", [
    "", "hello world", "HTTP 429: rate limit exceeded, retry in 20 s", "the key to success is practice",
    "press the key=value pair", "sk-1", "task-based skill", "risk-averse", "AIza is a prefix",
    "monkey=banana", "https://example.com/search?q=keyboard&page=2", "Bearer of bad news", "a bearer token is needed",
    "Bearer tokens are needed", "Basic authentication failed.", "use Basic authentication", "Authorization: required",
    "invalid api_key: missing", "the api_key is not set", "access_token: expired",
    "model: claude-opus-5-5, max_tokens: 1200", "C:\\Users\\me\\AppData\\Roaming\\Voxling\\settings.json",
    "Click \"Send\" at (120, 340)", "\u0645\u0631\u062d\u0628\u0627 \u0628\u0627\u0644\u0639\u0627\u0644\u0645",
])
def test_ordinary_text_is_untouched(text):
    assert scrub(text) == text


def test_scrub_is_idempotent():
    remember_secret("a-remembered-secret")
    text = ("Authorization: Bearer abc.def-ghi_jkl123; x-api-key: abcdef123456; "
            "https://h.example/?key=abc123 sk-abcdefghijklmnop a-remembered-secret")
    once = scrub(text)
    assert scrub(once) == once
    assert once.count(MARK) == 5


def test_scrub_handles_none_and_non_text():
    assert scrub(None) == ""  # type: ignore[arg-type]
    assert scrub(404) == "404"  # type: ignore[arg-type]
    assert "sk-abcdefghijklmnop" not in scrub(ValueError("bad key sk-abcdefghijklmnop"))  # type: ignore[arg-type]


def test_multiline_text():
    text = "line one\nx-api-key: abcdef123456\nline three sk-abcdefghijklmnop\n"
    assert scrub(text) == "line one\nx-api-key: [redacted]\nline three [redacted]\n"


def test_thread_safety():
    secrets = [f"thread-secret-{i:04d}" for i in range(200)]
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def remember(chunk: list[str]) -> None:
        try:
            start.wait()
            for value in chunk:
                remember_secret(value)
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    def read() -> None:
        try:
            start.wait()
            for _ in range(300):
                assert "sk-abcdefghijklmnop" not in scrub("x sk-abcdefghijklmnop y thread-secret-0000")
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=remember, args=(secrets[i::4],)) for i in range(4)]
    threads += [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert scrub(" ".join(secrets)) == " ".join([MARK] * len(secrets))
    assert len(redact._ordered) == len(secrets)
