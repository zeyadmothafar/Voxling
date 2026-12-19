"""OpenAI adapter (Responses API over httpx) against a mock transport."""
from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from voxling.brain.providers import base
from voxling.brain.providers.openai_provider import OpenAIProvider, reasoning_levels, sort_openai_models
from voxling.core.types import ChatMessage, Provider, ProviderError

from .test_providers_helpers import (
    JPEG,
    KEY,
    MESSAGES,
    Recorder,
    all_sleeps_instant,
    collect,
    deltas,
    json_response,
    no_key_anywhere,
    ok_stream,
    run,
    split_bytes,
    sse,
)

BASE = "https://api.openai.test/v1"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    base._QUIRKS.clear()
    all_sleeps_instant(monkeypatch)


def completed(text_parts=("click #3\n", 'done "ok"\n'), usage=None):
    usage = usage or {
        "input_tokens": 1200,
        "input_tokens_details": {"cached_tokens": 1024},
        "output_tokens": 40,
        "output_tokens_details": {"reasoning_tokens": 16},
    }
    events = [{"type": "response.created", "response": {"id": "r1"}}]
    events += [{"type": "response.output_text.delta", "delta": t} for t in text_parts]
    events += [{"type": "response.output_text.done", "text": "".join(text_parts)}]
    events += [{"type": "response.completed", "response": {"status": "completed", "usage": usage}}]
    return sse(*events, named=True)


def provider(rec: Recorder, model="gpt-6.1-terra") -> OpenAIProvider:
    return OpenAIProvider(model, key=KEY, base_url=BASE, transport=rec.transport)


def test_is_a_provider():
    p = provider(Recorder())
    assert isinstance(p, Provider)
    assert p.name == "openai:gpt-6.1-terra" and p.coordinate_space == "pixels"


def test_request_shape():
    rec = Recorder(ok_stream(completed()))
    p = provider(rec)
    assert run(collect(p, max_tokens=1500, effort="low")) == 'click #3\ndone "ok"\n'

    req = rec.requests[0]
    assert str(req.url) == f"{BASE}/responses"
    assert KEY not in str(req.url)
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert req.headers["content-type"] == "application/json"

    body = rec.body()
    assert body["model"] == "gpt-6.1-terra"
    assert body["instructions"] == "SYSTEM PROMPT"
    assert body["stream"] is True and body["store"] is False
    assert body["reasoning"] == {"effort": "low"}
    assert body["max_output_tokens"] == 1500 + base.thinking_headroom("low")
    for forbidden in ("temperature", "top_p", "max_tokens", "max_completion_tokens", "messages"):
        assert forbidden not in body

    (msg,) = body["input"]
    assert msg["role"] == "user"
    image, text = msg["content"]  # the screenshot comes first, then the text
    assert image["type"] == "input_image" and image["detail"] == "original"
    assert image["image_url"] == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
    assert text == {"type": "input_text", "text": "Request: open notepad"}


def test_assistant_turns_and_non_reasoning_models():
    rec = Recorder(ok_stream(completed()))
    p = provider(rec, model="gpt-4.1")
    msgs = MESSAGES + [ChatMessage("assistant", "click #1"), ChatMessage("user", "now what")]
    run(collect(p, msgs, max_tokens=500, effort="high"))
    body = rec.body()
    assert "reasoning" not in body and body["max_output_tokens"] == 500
    assert [m["role"] for m in body["input"]] == ["user", "assistant", "user"]
    assert body["input"][1]["content"] == "click #1"
    assert body["input"][0]["content"][0]["detail"] == "high"


def test_reasoning_levels_per_family():
    assert "none" in reasoning_levels("gpt-6.1-terra") and "none" in reasoning_levels("gpt-6-luna")
    assert reasoning_levels("gpt-6.3-astra") == ("low", "medium", "high", "xhigh", "max")
    assert reasoning_levels("gpt-5.5") == ("low", "medium", "high")
    assert reasoning_levels("gpt-4o") is None


def test_effort_is_clamped_for_older_reasoning_models():
    rec = Recorder(ok_stream(completed()))
    run(collect(provider(rec, model="gpt-5.5"), effort="max"))
    assert rec.body()["reasoning"] == {"effort": "high"}


@pytest.mark.parametrize("size", [1, 3, 17, 50])
def test_deltas_survive_awkward_chunk_boundaries(size):
    payload = completed(("cli", "ck #3\nty", 'pe "héllo ✓"\n', 'done "ok"\n'))
    rec = Recorder(ok_stream(split_bytes(payload, size)))
    assert run(collect(provider(rec))) == 'click #3\ntype "héllo ✓"\ndone "ok"\n'


def test_usage_and_stop_reason():
    rec = Recorder(ok_stream(completed()))
    p = provider(rec)
    run(collect(p))
    assert (p.last_usage.input_tokens, p.last_usage.output_tokens, p.last_usage.cached_tokens) == (1200, 40, 1024)
    assert p.last_stop_reason == "end"


def test_usage_resets_between_calls():
    rec = Recorder(ok_stream(completed()), json_response(401, {"error": {"message": "bad"}}))
    p = provider(rec)
    run(collect(p))
    with pytest.raises(ProviderError):
        run(collect(p))
    assert p.last_usage.input_tokens == 0 and p.last_stop_reason == ""


def test_stopping_early_closes_the_http_stream():
    payload = sse({"type": "response.output_text.delta", "delta": "click #1\n"}, named=True)
    resp = ok_stream([payload], hang=True)
    rec = Recorder(resp)
    p = provider(rec)

    async def go():
        gen = p.stream(MESSAGES)
        first = await gen.__anext__()
        assert first == "click #1\n" and not resp.raw.closed
        await gen.aclose()
        return resp.raw.closed

    assert run(go()) is True


def test_cancelling_the_task_closes_the_http_stream():
    payload = sse({"type": "response.output_text.delta", "delta": "click #1\n"}, named=True)
    resp = ok_stream([payload], hang=True)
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


@pytest.mark.parametrize(
    "status, hint_part",
    [
        (401, "The key was rejected. Check it in Settings > Your key."),
        (403, "The key was rejected"),
        (404, 'The model "gpt-6.1-terra" is not available to this key'),
        (400, "did not accept"),
    ],
)
def test_error_mapping_without_retry(status, hint_part):
    rec = Recorder(json_response(status, {"error": {"message": f"Incorrect API key provided: {KEY}", "code": "x"}}))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    err = ei.value
    assert err.status == status and hint_part in err.hint
    assert no_key_anywhere(err)
    assert len(rec.requests) == 1  # client errors are not retried


@pytest.mark.parametrize("status", [429, 500, 503])
def test_one_retry_on_429_and_5xx_then_success(status):
    rec = Recorder(json_response(status, {"error": {"message": "slow down"}}), ok_stream(completed()))
    assert run(collect(provider(rec))) == 'click #3\ndone "ok"\n'
    assert len(rec.requests) == 2


def test_retry_gives_up_after_one_more_try():
    rec = Recorder(*(json_response(429, {"error": {"message": f"limit for {KEY}"}}) for _ in range(2)))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == 429 and ei.value.retryable and "Rate limited or out of credit" in ei.value.hint
    assert no_key_anywhere(ei.value)
    assert len(rec.requests) == 2


def test_connect_error_is_retried_once_then_reported():
    req = httpx.Request("POST", BASE)
    rec = Recorder(httpx.ConnectError("no route", request=req), httpx.ConnectError("no route", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert "No connection" in ei.value.hint and ei.value.status is None
    assert len(rec.requests) == 2


def test_timeout_is_reported_and_not_retried():
    rec = Recorder(httpx.ReadTimeout("slow", request=httpx.Request("POST", BASE)))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert "too long" in ei.value.hint
    assert len(rec.requests) == 1


def test_no_retry_after_text_was_yielded():
    # The stream dies after a command line was already handed to the caller.
    payload = sse({"type": "response.output_text.delta", "delta": "click #1\n"}, named=True)
    rec = Recorder(ok_stream(payload))  # ends without response.completed
    p = provider(rec)

    async def go():
        seen = []
        with pytest.raises(ProviderError) as ei:
            async for d in p.stream(MESSAGES):
                seen.append(d)
        return seen, ei.value

    seen, err = run(go())
    assert seen == ["click #1\n"] and err.retryable
    assert len(rec.requests) == 1


def test_stream_that_ends_before_any_text_is_retried():
    rec = Recorder(ok_stream(sse({"type": "response.created", "response": {}}, named=True)), ok_stream(completed()))
    assert run(collect(provider(rec))) == 'click #3\ndone "ok"\n'
    assert len(rec.requests) == 2


def test_failed_event_mid_stream():
    payload = sse(
        {"type": "response.failed", "response": {"error": {"code": "rate_limit_exceeded", "message": f"quota {KEY}"}}},
        named=True,
    )
    rec = Recorder(ok_stream(payload), ok_stream(payload))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == 429 and no_key_anywhere(ei.value)


def test_error_event():
    payload = sse({"type": "error", "code": "invalid_prompt", "message": "bad input"}, named=True)
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(Recorder(ok_stream(payload)))))
    assert ei.value.status == 400


def test_incomplete_before_any_text_says_how_to_fix_it():
    payload = sse(
        {
            "type": "response.incomplete",
            "response": {"incomplete_details": {"reason": "max_output_tokens"}, "usage": {"input_tokens": 5, "output_tokens": 9}},
        },
        named=True,
    )
    p = provider(Recorder(ok_stream(payload)))
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "ran out of room" in str(ei.value) and "How carefully it thinks" in ei.value.hint
    assert p.last_stop_reason == "length" and p.last_usage.output_tokens == 9


def test_incomplete_after_text_marks_the_reply_as_cut_short():
    payload = sse(
        {"type": "response.output_text.delta", "delta": "click #1\ntype \"hel"},
        {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}},
        named=True,
    )
    p = provider(Recorder(ok_stream(payload)))
    assert run(collect(p)) == 'click #1\ntype "hel'
    assert p.last_stop_reason == "length"  # the caller must not run the unfinished last line


def test_refusal_raises():
    payload = sse(
        {"type": "response.refusal.delta", "delta": "I can't help with that."},
        {"type": "response.completed", "response": {"status": "completed"}},
        named=True,
    )
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(Recorder(ok_stream(payload)))))
    assert "declined" in str(ei.value)


def test_model_that_rejects_reasoning_is_retried_without_it_and_remembered():
    bad = json_response(400, {"error": {"message": "Unsupported parameter: 'reasoning.effort' is not supported with this model."}})
    rec = Recorder(bad, ok_stream(completed()), ok_stream(completed()))
    p = provider(rec, model="gpt-9-mystery")
    assert run(collect(p, max_tokens=300)) == 'click #3\ndone "ok"\n'
    assert "reasoning" in rec.body(0) and "reasoning" not in rec.body(1)
    assert rec.body(1)["max_output_tokens"] == 300
    # A new provider for the same model does not pay for the lesson again.
    run(collect(provider(rec, model="gpt-9-mystery")))
    assert "reasoning" not in rec.body(2) and len(rec.requests) == 3


def test_model_that_rejects_original_detail_falls_back_to_high():
    bad = json_response(400, {"error": {"message": "Invalid value: 'original'. Supported values are: 'low', 'high', 'auto' (detail)."}})
    rec = Recorder(bad, ok_stream(completed()))
    run(collect(provider(rec)))
    assert rec.body(1)["input"][0]["content"][0]["detail"] == "high"


def test_check_ok_and_bad_key():
    rec = Recorder(json_response(200, {"id": "gpt-6.1-terra"}))
    p = provider(rec)
    ok, text = run(p.check())
    assert ok and "gpt-6.1-terra" in text
    assert str(rec.requests[0].url) == f"{BASE}/models/gpt-6.1-terra"

    rec = Recorder(json_response(401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}))
    ok, text = run(provider(rec).check())
    assert not ok and "Settings > Your key" in text and KEY not in text


def test_list_models_filters_and_sorts():
    rows = [
        {"id": "gpt-6-luna", "created": 300},
        {"id": "gpt-6.3-astra", "created": 400},
        {"id": "gpt-image-2.6-flare", "created": 500},
        {"id": "gpt-realtime-2.1", "created": 450},
        {"id": "text-embedding-3-large", "created": 100},
        {"id": "gpt-transcribe", "created": 100},
        {"id": "gpt-6.1-terra", "created": 350},
    ]
    assert sort_openai_models(rows) == ["gpt-6.3-astra", "gpt-6.1-terra", "gpt-6-luna"]
    rec = Recorder(json_response(200, {"object": "list", "data": rows}))
    assert run(provider(rec).list_models())[0] == "gpt-6.3-astra"


def test_aclose_closes_its_own_client():
    rec = Recorder(ok_stream(completed()))
    p = provider(rec)

    async def go():
        await collect(p)
        client = p._own
        await p.aclose()
        return client.is_closed

    assert run(go()) is True


def test_deltas_are_passed_through_one_by_one():
    rec = Recorder(ok_stream(completed(("a", "b", "c\n"))))
    assert run(deltas(provider(rec))) == ["a", "b", "c\n"]
