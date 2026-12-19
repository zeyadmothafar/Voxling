"""Gemini adapter (streamGenerateContent over httpx) against a mock transport."""
from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from voxling.brain.providers import base
from voxling.brain.providers.gemini_provider import GeminiProvider, sort_gemini_models, thinking_levels
from voxling.core.types import ChatMessage, Provider, ProviderError

from .test_providers_helpers import (
    JPEG,
    KEY,
    MESSAGES,
    Recorder,
    all_sleeps_instant,
    collect,
    json_response,
    no_key_anywhere,
    ok_stream,
    run,
    split_bytes,
    sse,
)

BASE = "https://gemini.test/v1beta"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    base._QUIRKS.clear()
    all_sleeps_instant(monkeypatch)


def part(text, finish=None, thought=False, **extra):
    p = {"text": text}
    if thought:
        p["thought"] = True
    cand = {"content": {"role": "model", "parts": [p]}, "index": 0}
    if finish:
        cand["finishReason"] = finish
    return {"candidates": [cand], **extra}


USAGE = {"promptTokenCount": 800, "candidatesTokenCount": 25, "thoughtsTokenCount": 60, "cachedContentTokenCount": 300}


def reply(parts=("click 500 ", "480\n", 'done "ok"\n')):
    events = [part("planning the click", thought=True)]
    events += [part(p) for p in parts[:-1]]
    events.append(part(parts[-1], finish="STOP", usageMetadata=USAGE))
    return sse(*events)


def provider(rec, model="gemini-4-hydrogen") -> GeminiProvider:
    return GeminiProvider(model, key=KEY, base_url=BASE, transport=rec.transport)


def test_is_a_provider_in_norm1000():
    p = provider(Recorder())
    assert isinstance(p, Provider)
    assert p.name == "gemini:gemini-4-hydrogen" and p.coordinate_space == "norm1000"
    assert provider(Recorder(), model="models/gemini-4-carbon").model == "gemini-4-carbon"


def test_request_shape_and_key_only_in_header():
    rec = Recorder(ok_stream(reply()))
    p = provider(rec)
    assert run(collect(p, max_tokens=1500, effort="low")) == 'click 500 480\ndone "ok"\n'

    req = rec.requests[0]
    assert str(req.url) == f"{BASE}/models/gemini-4-hydrogen:streamGenerateContent?alt=sse"
    assert KEY not in str(req.url)  # never in the URL
    assert req.headers["x-goog-api-key"] == KEY
    assert "authorization" not in req.headers

    body = rec.body()
    assert body["systemInstruction"] == {"parts": [{"text": "SYSTEM PROMPT"}]}
    (turn,) = body["contents"]
    assert turn["role"] == "user"
    image, text = turn["parts"]  # image first, then text
    assert image == {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(JPEG).decode()}}
    assert text == {"text": "Request: open notepad"}
    config = body["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "low"}
    assert config["maxOutputTokens"] == 1500 + base.thinking_headroom("low")
    for forbidden in ("temperature", "topP", "topK"):
        assert forbidden not in config


def test_assistant_turns_become_model_role():
    rec = Recorder(ok_stream(reply()))
    msgs = MESSAGES + [ChatMessage("assistant", "click 1 2"), ChatMessage("user", "and now")]
    run(collect(provider(rec), msgs))
    contents = rec.body()["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert contents[1]["parts"] == [{"text": "click 1 2"}]


def test_thinking_levels_per_family():
    assert thinking_levels("gemini-4-hydrogen") == ("low", "medium", "high", "xhigh")
    assert thinking_levels("gemini-4-carbon") == ("low", "medium", "high")
    assert "minimal" in thinking_levels("gemini-3.5-flash-lite")
    assert thinking_levels("gemini-3.8-flash") == ("low", "medium", "high")
    assert thinking_levels("gemini-2.5-flash-lite") is None


@pytest.mark.parametrize(
    "model, effort, level",
    [
        ("gemini-4-carbon", "max", "high"),
        ("gemini-4-hydrogen", "xhigh", "xhigh"),
        ("gemini-3.5-flash-lite", "low", "low"),
        ("gemini-2.5-flash-lite", "low", None),
    ],
)
def test_effort_is_clamped_to_what_the_model_documents(model, effort, level):
    rec = Recorder(ok_stream(reply()))
    run(collect(provider(rec, model=model), effort=effort))
    config = rec.body()["generationConfig"]
    assert (config.get("thinkingConfig") or {}).get("thinkingLevel") == level
    assert "thinkingBudget" not in (config.get("thinkingConfig") or {})


@pytest.mark.parametrize("size", [1, 4, 23, 100])
def test_deltas_survive_awkward_chunk_boundaries(size):
    payload = reply(("cli", "ck 10 20\nty", 'pe "مرحبا ✓"\n', 'done "ok"\n'))
    rec = Recorder(ok_stream(split_bytes(payload, size)))
    assert run(collect(provider(rec))) == 'click 10 20\ntype "مرحبا ✓"\ndone "ok"\n'


def test_thought_parts_are_not_yielded_and_usage_is_captured():
    p = provider(Recorder(ok_stream(reply())))
    text = run(collect(p))
    assert "planning" not in text
    assert p.last_usage.input_tokens == 800
    assert p.last_usage.output_tokens == 25 + 60  # thinking is billed as output
    assert p.last_usage.cached_tokens == 300
    assert p.last_stop_reason == "end"


def test_crlf_stream():
    payload = reply().replace(b"\n\n", b"\r\n\r\n")
    assert run(collect(provider(Recorder(ok_stream(split_bytes(payload, 5)))))) == 'click 500 480\ndone "ok"\n'


def test_stopping_early_closes_the_http_stream():
    resp = ok_stream([sse(part("click 5 5\n"))], hang=True)
    p = provider(Recorder(resp))

    async def go():
        gen = p.stream(MESSAGES)
        assert await gen.__anext__() == "click 5 5\n"
        await gen.aclose()
        return resp.raw.closed

    assert run(go()) is True


def test_cancelling_the_task_closes_the_http_stream():
    resp = ok_stream([sse(part("click 5 5\n"))], hang=True)
    p = provider(Recorder(resp))

    async def go():
        got = asyncio.Event()

        async def consume():
            async for _ in p.stream(MESSAGES):
                got.set()

        task = asyncio.create_task(consume())
        await asyncio.wait_for(got.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return resp.raw.closed

    assert run(go()) is True


def google_error(status, text, name):
    return json_response(status, {"error": {"code": status, "message": text, "status": name}})


@pytest.mark.parametrize(
    "status, name, hint_part, requests",
    [
        (403, "PERMISSION_DENIED", "The key was rejected. Check it in Settings > Your key.", 1),
        (404, "NOT_FOUND", 'The model "gemini-4-hydrogen" is not available to this key', 1),
        (429, "RESOURCE_EXHAUSTED", "Rate limited or out of credit", 2),
        (503, "UNAVAILABLE", "having trouble", 2),
    ],
)
def test_error_mapping(status, name, hint_part, requests):
    rec = Recorder(*(google_error(status, f"problem with key {KEY}", name) for _ in range(2)))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == status and hint_part in ei.value.hint
    assert no_key_anywhere(ei.value)
    assert len(rec.requests) == requests


def test_bad_key_arrives_as_400_and_is_explained_as_a_key_problem():
    body = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [{"reason": "API_KEY_INVALID"}],
        }
    }
    rec = Recorder(json_response(400, body))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == 401 and ei.value.hint == "The key was rejected. Check it in Settings > Your key."
    assert len(rec.requests) == 1


def test_network_and_timeout():
    req = httpx.Request("POST", BASE)
    rec = Recorder(httpx.ConnectError("x", request=req), httpx.ConnectError("x", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert "No connection" in ei.value.hint and len(rec.requests) == 2

    rec = Recorder(httpx.ReadTimeout("x", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert "too long" in ei.value.hint and len(rec.requests) == 1


def test_blocked_prompt():
    payload = sse({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}, "usageMetadata": {"promptTokenCount": 10}})
    p = provider(Recorder(ok_stream(payload)))
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "blocked the request" in str(ei.value) and "prohibited content" in str(ei.value)
    assert p.last_stop_reason == "filter"


def test_safety_finish_without_text():
    payload = sse({"candidates": [{"finishReason": "SAFETY", "index": 0}]})
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(Recorder(ok_stream(payload)))))
    assert "blocked the reply" in str(ei.value)


def test_max_tokens_before_text_and_after_text():
    payload = sse({"candidates": [{"finishReason": "MAX_TOKENS", "index": 0}], "usageMetadata": {"thoughtsTokenCount": 99}})
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(Recorder(ok_stream(payload)))))
    assert "ran out of room" in str(ei.value) and "How carefully it thinks" in ei.value.hint

    p = provider(Recorder(ok_stream(sse(part('click 1 1\ntype "he', finish="MAX_TOKENS")))))
    assert run(collect(p)) == 'click 1 1\ntype "he'
    assert p.last_stop_reason == "length"


def test_error_inside_the_stream():
    payload = sse({"error": {"code": 503, "message": f"overloaded {KEY}", "status": "UNAVAILABLE"}})
    rec = Recorder(ok_stream(payload), ok_stream(reply()))
    assert run(collect(provider(rec))) == 'click 500 480\ndone "ok"\n'  # before any text: one retry
    assert len(rec.requests) == 2

    payload = sse(part("click 1 1\n"), {"error": {"code": 503, "message": f"overloaded {KEY}", "status": "UNAVAILABLE"}})
    rec = Recorder(ok_stream(payload))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == 503 and no_key_anywhere(ei.value) and len(rec.requests) == 1


def test_stream_cut_off_after_text_is_an_error_not_a_silent_end():
    rec = Recorder(ok_stream(sse(part("click 1 1\n"))))  # no finishReason ever arrives
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.retryable and len(rec.requests) == 1


def test_model_that_rejects_thinking_level_is_retried_without_it():
    bad = google_error(400, "Thinking level is not supported for this model.", "INVALID_ARGUMENT")
    rec = Recorder(bad, ok_stream(reply()))
    p = provider(rec, model="gemini-4-mystery")
    assert run(collect(p)) == 'click 500 480\ndone "ok"\n'
    assert "thinkingConfig" in rec.body(0)["generationConfig"]
    assert "thinkingConfig" not in rec.body(1)["generationConfig"]


def test_check():
    rec = Recorder(json_response(200, {"name": "models/gemini-4-hydrogen"}))
    ok, text = run(provider(rec).check())
    assert ok and "gemini-4-hydrogen" in text
    req = rec.requests[0]
    assert str(req.url) == f"{BASE}/models/gemini-4-hydrogen" and req.headers["x-goog-api-key"] == KEY

    rec = Recorder(google_error(404, "models/nope is not found", "NOT_FOUND"))
    ok, text = run(provider(rec, model="nope").check())
    assert not ok and '"nope"' in text and KEY not in text


def test_list_models_filters_and_sorts():
    gen = ["generateContent", "countTokens"]
    rows = [
        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": gen},
        {"name": "models/gemini-4-hydrogen", "supportedGenerationMethods": gen},
        {"name": "models/gemini-4-carbon", "supportedGenerationMethods": gen},
        {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": gen},
        {"name": "models/gemini-3.1-flash-image", "supportedGenerationMethods": gen},
        {"name": "models/gemini-4-live", "supportedGenerationMethods": ["bidiGenerateContent"]},
        {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]},
        {"name": "models/gemini-3.1-pro-preview", "supportedGenerationMethods": gen},
        {"name": "models/gemini-3.1-flash-lite", "supportedGenerationMethods": gen},
    ]
    assert sort_gemini_models(rows) == [
        "gemini-4-carbon",
        "gemini-4-hydrogen",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.1-pro-preview",
    ]
    rec = Recorder(json_response(200, {"models": rows}))
    assert run(provider(rec).list_models())[0] == "gemini-4-carbon"
    assert KEY not in str(rec.requests[0].url)
