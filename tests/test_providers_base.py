"""Shared provider plumbing: SSE, errors, scrubbing, the cleartext rule, messages."""
from __future__ import annotations

import httpx
import pytest

from voxling.brain.providers import base
from voxling.brain.providers.base import (
    SSEDecoder,
    check_base_url,
    error_detail,
    error_from_exception,
    error_from_status,
    is_loopback,
    is_transient,
    iter_sse,
    nearest_effort,
    prepare,
    remember_secret,
    scrub,
    thinking_headroom,
)
from voxling.core.config import Settings
from voxling.core.types import ChatMessage, ProviderError

from .test_providers_helpers import JPEG, KEY, no_key_anywhere, run, split_bytes

# --------------------------------------------------------------------------- SSE


def _events(chunks: list[bytes]) -> list[tuple[str, str]]:
    dec = SSEDecoder()
    out = []
    for c in chunks:
        out += [(e.event, e.data) for e in dec.feed(c)]
    out += [(e.event, e.data) for e in dec.flush()]
    return out


STREAM = (
    b": keep-alive comment\n\n"
    b"event: delta\ndata: {\"a\": 1}\n\n"
    b"data:no-space\n\n"
    b"data: line one\ndata: line two\n\n"
    b"id: 7\nretry: 100\ndata: caf\xc3\xa9 \xe2\x9c\x93\n\n"
    b": OPENROUTER PROCESSING\n"
    b"data: last"
)
EXPECTED = [
    ("delta", '{"a": 1}'),
    ("message", "no-space"),
    ("message", "line one\nline two"),
    ("message", "café ✓"),
    ("message", "last"),
]


def test_sse_whole():
    assert _events([STREAM]) == EXPECTED


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11, 64])
def test_sse_any_chunk_boundary(size):
    # Every split, including inside "data:" and inside a multi-byte character.
    assert _events(split_bytes(STREAM, size)) == EXPECTED


@pytest.mark.parametrize("newline", [b"\r\n", b"\r"])
@pytest.mark.parametrize("size", [1, 4, 1000])
def test_sse_other_line_endings(newline, size):
    data = STREAM.replace(b"\n", newline)
    assert _events(split_bytes(data, size)) == EXPECTED


def test_sse_comment_only_stream_yields_nothing():
    assert _events([b": ping\n\n: ping\n\n"]) == []


def test_iter_sse_stops_at_done():
    async def chunks():
        yield b"data: one\n\ndata: [DO"
        yield b"NE]\n\ndata: never\n\n"

    async def go():
        return [e.data async for e in iter_sse(chunks())]

    assert run(go()) == ["one"]


# --------------------------------------------------------------------------- errors and scrubbing


def test_scrub_removes_remembered_keys():
    remember_secret(KEY)
    assert KEY not in scrub(f"bad key {KEY} sent")
    assert "[key]" in scrub(f"bad key {KEY} sent") or KEY not in scrub(KEY)


def test_error_detail_shapes():
    assert error_detail(b'{"error": {"message": "nope", "code": "bad"}}') == ("nope", "bad")
    assert error_detail('{"error": "plain"}') == ("plain", "")
    assert error_detail('[{"error": {"message": "gem", "status": "NOT_FOUND"}}]') == ("gem", "NOT_FOUND")
    assert error_detail("<html>gateway</html>") == ("", "")
    assert error_detail(b"") == ("", "")
    assert error_detail(b'{"message": "top"}') == ("top", "")


@pytest.mark.parametrize(
    "status, retryable, hint_part",
    [
        (401, False, "The key was rejected. Check it in Settings > Your key."),
        (403, False, "The key was rejected. Check it in Settings > Your key."),
        (404, False, "is not available to this key"),
        (429, True, "Rate limited or out of credit"),
        (402, False, "out of credit"),
        (413, False, "too large"),
        (400, False, "did not accept"),
        (500, True, "having trouble"),
        (503, True, "having trouble"),
        (529, True, "having trouble"),
        (504, True, "took too long"),
    ],
)
def test_error_from_status(status, retryable, hint_part):
    remember_secret(KEY)
    body = f'{{"error": {{"message": "Incorrect API key provided: {KEY}"}}}}'
    err = error_from_status("Acme", status, body, model="model-x")
    assert isinstance(err, ProviderError)
    assert err.status == status
    assert err.retryable is retryable
    assert hint_part in err.hint
    assert no_key_anywhere(err)
    if status == 404:
        assert "model-x" in err.hint


def test_insufficient_quota_is_not_retried():
    err = error_from_status("Acme", 429, '{"error": {"message": "x", "code": "insufficient_quota"}}')
    assert not err.retryable and "credit" in err.hint


def test_retry_after_header_is_kept():
    err = error_from_status("Acme", 429, b"{}", headers={"retry-after": "2"})
    assert err.retry_after == 2.0
    assert base.retry_delay(err) == 2.0


def test_error_from_exception():
    req = httpx.Request("POST", f"https://api.example.com/v1?never={KEY}")
    remember_secret(KEY)
    net = error_from_exception("Acme", httpx.ConnectError(f"boom {KEY}", request=req))
    assert net.retryable and "No connection" in net.hint and is_transient(net)
    slow = error_from_exception("Acme", httpx.ReadTimeout("slow", request=req))
    assert slow.retryable and "too long" in slow.hint and not is_transient(slow)
    local = error_from_exception(
        "Ollama", httpx.ConnectError("refused", request=req), base_url="http://localhost:11434/v1", local=True
    )
    assert "http://localhost:11434/v1" in local.hint and "Start Ollama" in local.hint
    for err in (net, slow, local):
        assert no_key_anywhere(err)


# --------------------------------------------------------------------------- cleartext rule


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.8.9.1", "::1", "[::1]", "app.localhost"])
def test_loopback_hosts(host):
    assert is_loopback(host)


@pytest.mark.parametrize("host", ["192.168.1.10", "example.com", "10.0.0.1", "localhost.example.com", "", None])
def test_non_loopback_hosts(host):
    assert not is_loopback(host)


def test_cleartext_loopback_is_allowed(monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    assert check_base_url("Ollama", "http://localhost:11434/v1/", explicit=False) == "http://localhost:11434/v1"
    assert check_base_url("X", "https://example.com/v1", explicit=True) == "https://example.com/v1"


def test_cleartext_to_another_machine_is_refused(monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    with pytest.raises(ProviderError) as ei:
        check_base_url("My server", "http://192.168.1.20:8000/v1", explicit=True)
    assert "unencrypted" in str(ei.value)
    assert "https://" in ei.value.hint and "VOXLING_ALLOW_CLEARTEXT=1" in ei.value.hint


def test_cleartext_needs_both_the_setting_and_the_env_var(monkeypatch):
    monkeypatch.setenv("VOXLING_ALLOW_CLEARTEXT", "1")
    with pytest.raises(ProviderError):  # env var alone is not enough: the URL was not set by the user
        check_base_url("My server", "http://192.168.1.20:8000/v1", explicit=False)
    assert check_base_url("My server", "http://192.168.1.20:8000/v1", explicit=True) == "http://192.168.1.20:8000/v1"
    monkeypatch.setenv("VOXLING_ALLOW_CLEARTEXT", "yes")
    with pytest.raises(ProviderError):
        check_base_url("My server", "http://192.168.1.20:8000/v1", explicit=True)


def test_bad_addresses_are_refused_without_leaking_credentials():
    with pytest.raises(ProviderError):
        check_base_url("X", "ftp://example.com", explicit=True)
    with pytest.raises(ProviderError):
        check_base_url("X", "", explicit=True)
    with pytest.raises(ProviderError) as ei:
        check_base_url("X", "https://user:hunter2pass@example.com/v1", explicit=True)
    assert "hunter2pass" not in str(ei.value) + ei.value.hint


def test_base_url_for_uses_override_then_default(monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    s = Settings()
    assert base.base_url_for("ollama", "Ollama", s, "http://localhost:11434/v1") == "http://localhost:11434/v1"
    s.base_urls["ollama"] = "http://10.1.2.3:11434/v1"
    with pytest.raises(ProviderError):
        base.base_url_for("ollama", "Ollama", s, "http://localhost:11434/v1")
    s.base_urls["ollama"] = "https://ollama.example.com/v1/"
    assert base.base_url_for("ollama", "Ollama", s, "http://localhost:11434/v1") == "https://ollama.example.com/v1"


# --------------------------------------------------------------------------- messages and effort


def test_prepare_splits_system_and_keeps_order():
    p = prepare(
        [
            ChatMessage("system", "A"),
            ChatMessage("system", "B"),
            ChatMessage("user", "hi", images=[JPEG]),
            ChatMessage("assistant", "click #1"),
            ChatMessage("user", "next"),
        ]
    )
    assert p.system == "A\n\nB"
    assert [t.role for t in p.turns] == ["user", "assistant", "user"]
    assert p.turns[0].images == [JPEG]


def test_prepare_merges_and_pads():
    p = prepare(
        [
            ChatMessage("assistant", "earlier"),
            ChatMessage("user", "one"),
            ChatMessage("user", "two", images=[JPEG]),
            ChatMessage("system", "be brief"),
            ChatMessage("assistant", ""),
            ChatMessage("assistant", "done"),
        ]
    )
    roles = [t.role for t in p.turns]
    assert roles == ["user", "assistant", "user", "assistant", "user"]  # starts and ends with the user
    assert p.turns[0].text == "Continue."
    merged = p.turns[2]
    assert "one" in merged.text and "two" in merged.text and "<system-reminder>" in merged.text
    assert merged.images == [JPEG]
    assert p.system == ""


def test_prepare_rejects_an_empty_conversation():
    with pytest.raises(ProviderError):
        prepare([ChatMessage("system", "only a system prompt")])


def test_prepare_does_not_mutate_the_callers_messages():
    msgs = [ChatMessage("user", "a", images=[JPEG]), ChatMessage("user", "b", images=[JPEG])]
    prepare(msgs, max_images=1)
    assert msgs[0].text == "a" and msgs[0].images == [JPEG] and msgs[1].images == [JPEG]


def test_prepare_keeps_only_the_newest_images():
    a, b, c, d = (bytes([i]) * 4 for i in range(4))
    p = prepare(
        [
            ChatMessage("user", "1", images=[a, b]),
            ChatMessage("assistant", "x"),
            ChatMessage("user", "2", images=[c, d]),
        ],
        max_images=3,
    )
    assert p.turns[0].images == [b] and p.turns[2].images == [c, d]


def test_nearest_effort():
    assert nearest_effort("low", ("low", "medium", "high")) == "low"
    assert nearest_effort("max", ("low", "medium", "high")) == "high"
    assert nearest_effort("xhigh", ("low", "medium", "high", "max")) == "high"  # a tie goes to the lower level
    assert nearest_effort("low", ("minimal", "low")) == "low"
    assert nearest_effort("none", ("low", "medium")) == "low"
    assert nearest_effort("nonsense", ("low", "high")) == "low"
    assert nearest_effort("low", None) is None


def test_thinking_headroom_grows_with_effort():
    levels = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
    values = [thinking_headroom(e) for e in levels]
    assert values == sorted(values) and values[0] == 0 and values[2] >= 1024


# --------------------------------------------------------------------------- pooled clients


def test_one_pooled_client_per_base_url_and_shutdown_closes_them():
    async def go():
        a1 = base.shared_client("https://a.example/v1")
        a2 = base.shared_client("https://a.example/v1")
        b = base.shared_client("https://b.example/v1")
        assert a1 is a2 and a1 is not b
        assert a1.follow_redirects is False
        await base.close_shared_clients()
        assert a1.is_closed and b.is_closed
        assert base.shared_client("https://a.example/v1") is not a1
        await base.close_shared_clients()

    run(go())
