"""Claude adapter, exercised through the real SDK with a mock HTTP transport.

The SDK documents ``http_client=`` as the seam for a custom client, so these
tests run the genuine request-building and stream-parsing code and only replace
the network. No real call is made and no real key is used.
"""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import httpx2
import pytest
from anthropic import DefaultAsyncHttpxClient

from voxling.brain.providers import anthropic_provider as ap
from voxling.brain.providers import base, make_provider
from voxling.brain.providers.anthropic_provider import (
    FALLBACK_BETA,
    AnthropicProvider,
    effort_levels,
    fit_image_size,
    image_limits,
)
from voxling.core.config import Settings
from voxling.core.types import ChatMessage, Provider, ProviderError

from .test_providers_helpers import JPEG, KEY, MESSAGES, Secrets, collect, deltas, no_key_anywhere, run, split_bytes

BASE = "https://api.anthropic.test"
FAST_RETRY = {"retry-after-ms": "1"}


# --------------------------------------------------------------------------- a mock Anthropic API


def ev(kind: str, **fields) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **fields})}\n\n".encode()


def message_stream(
    texts=("click #3\n", 'done "ok"\n'),
    *,
    stop_reason="end_turn",
    model="claude-opus-5-5",
    usage=None,
    stop_details=None,
    thinking=True,
    output_tokens=42,
) -> bytes:
    usage = usage or {"input_tokens": 300, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50, "output_tokens": 1}
    out = [
        ev(
            "message_start",
            message={
                "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": usage,
            },
        )
    ]
    index = 0
    if thinking:  # current models always think; the text of the block is omitted by default
        out.append(ev("content_block_start", index=0, content_block={"type": "thinking", "thinking": "", "signature": ""}))
        out.append(ev("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "sig"}))
        out.append(ev("content_block_stop", index=0))
        index = 1
    if texts:
        out.append(ev("content_block_start", index=index, content_block={"type": "text", "text": ""}))
        out.append(ev("ping"))
        for t in texts:
            out.append(ev("content_block_delta", index=index, delta={"type": "text_delta", "text": t}))
        out.append(ev("content_block_stop", index=index))
    delta = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_details is not None:
        delta["stop_details"] = stop_details
    out.append(ev("message_delta", delta=delta, usage={"output_tokens": output_tokens}))
    out.append(ev("message_stop"))
    return b"".join(out)


class Body(httpx2.AsyncByteStream):
    def __init__(self, chunks, hang=False):
        self.chunks, self.hang, self.closed = chunks, hang, False

    async def __aiter__(self):
        for c in self.chunks:
            yield c
            await asyncio.sleep(0)
        if self.hang:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def sse_response(payload: bytes | list[bytes], hang=False) -> httpx2.Response:
    body = Body(payload if isinstance(payload, list) else [payload], hang=hang)
    resp = httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
    resp.raw = body
    return resp


def api_error(status: int, kind: str, message: str, headers=None) -> httpx2.Response:
    return httpx2.Response(
        status, json={"type": "error", "error": {"type": kind, "message": message}}, headers=headers or {}
    )


class Api:
    """Records requests; answers each with the next queued response (or raises it)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("unexpected extra request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def body(self, i=-1) -> dict:
        return json.loads(self.requests[i].content)

    def beta(self, i=-1) -> str:
        return self.requests[i].headers.get("anthropic-beta", "")


def provider(api: Api, model="claude-opus-5-5", **kwargs) -> AnthropicProvider:
    http = DefaultAsyncHttpxClient(transport=httpx2.MockTransport(api))
    return AnthropicProvider(model, key=KEY, base_url=BASE, http_client=http, **kwargs)


# --------------------------------------------------------------------------- request shape


def test_is_a_provider_in_pixels():
    p = provider(Api())
    assert isinstance(p, Provider)
    assert p.name == "anthropic:claude-opus-5-5" and p.coordinate_space == "pixels"


def test_request_shape_for_the_default_model():
    api = Api(sse_response(message_stream()))
    p = provider(api)
    assert run(collect(p, max_tokens=1500, effort="low")) == 'click #3\ndone "ok"\n'

    req = api.requests[0]
    assert req.method == "POST" and req.url.path == "/v1/messages"
    assert KEY not in str(req.url)
    assert KEY in (req.headers.get("x-api-key", "") + req.headers.get("authorization", ""))

    body = api.body()
    assert body["model"] == "claude-opus-5-5"  # the exact id, no date suffix
    assert body["stream"] is True
    assert body["output_config"] == {"effort": "low"}
    assert body["max_tokens"] == 1500 + base.thinking_headroom("low")

    # The system prompt is the cached stable prefix.
    assert body["system"] == [
        {"type": "text", "text": "SYSTEM PROMPT", "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    ]

    (msg,) = body["messages"]
    assert msg["role"] == "user"
    image, text = msg["content"]  # image block first, then the text
    assert image == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(JPEG).decode()},
    }
    assert text == {"type": "text", "text": "Request: open notepad"}
    assert "cache_control" not in image and "cache_control" not in text  # the per-turn part is not cached

    # Nothing current Claude models reject.
    for forbidden in ("temperature", "top_p", "top_k", "thinking", "budget_tokens", "tool_choice", "cache_control"):
        assert forbidden not in body
    assert "budget_tokens" not in json.dumps(body)


def test_server_side_refusal_fallback_is_on_by_default():
    api = Api(sse_response(message_stream()))
    p = provider(api)
    assert p.fallback is True
    run(collect(p))
    assert api.body()["fallbacks"] == "default"
    assert FALLBACK_BETA in api.beta() and FALLBACK_BETA == "server-side-fallback-2026-07-01"


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2"])
def test_fallback_models(model):
    assert provider(Api(), model=model).fallback is True


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-opus-4-8", "claude-sonnet-5", "claude-haiku-4-5"])
def test_models_without_a_server_side_fallback_do_not_get_the_parameter(model):
    api = Api(sse_response(message_stream(model=model)))
    p = provider(api, model=model)
    assert p.fallback is False
    run(collect(p))
    assert "fallbacks" not in api.body() and FALLBACK_BETA not in api.beta()


def test_fallback_can_be_declined():
    api = Api(sse_response(message_stream()))
    p = provider(api, fallback=False)
    run(collect(p))
    assert "fallbacks" not in api.body() and FALLBACK_BETA not in api.beta()


def test_effort_is_passed_through_and_clamped():
    for effort in ("low", "medium", "high", "xhigh", "max"):
        api = Api(sse_response(message_stream()))
        run(collect(provider(api), max_tokens=1000, effort=effort))
        assert api.body()["output_config"] == {"effort": effort}
        assert api.body()["max_tokens"] == 1000 + base.thinking_headroom(effort)

    api = Api(sse_response(message_stream(model="claude-sonnet-4-6")))
    run(collect(provider(api, model="claude-sonnet-4-6"), effort="xhigh"))
    assert api.body()["output_config"] == {"effort": "high"}  # no xhigh before Opus 4.7

    api = Api(sse_response(message_stream(model="claude-haiku-4-5")))
    run(collect(provider(api, model="claude-haiku-4-5"), max_tokens=700, effort="high"))
    assert "output_config" not in api.body() and api.body()["max_tokens"] == 700  # effort errors on Haiku 4.5


def test_effort_levels_table():
    five = ("low", "medium", "high", "xhigh", "max")
    for model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-4-7", "claude-fable-5-2"):
        assert effort_levels(model) == five
    assert effort_levels("claude-opus-4-6") == ("low", "medium", "high", "max")
    assert effort_levels("claude-opus-4-5") == ("low", "medium", "high")
    assert effort_levels("claude-sonnet-4-5") is None
    assert effort_levels("claude-sonnet-4-20250514") is None
    assert effort_levels("some-gateway-alias") == five


def test_history_is_sent_without_assistant_prefill():
    api = Api(sse_response(message_stream()))
    msgs = MESSAGES + [ChatMessage("assistant", "click #1"), ChatMessage("user", "next", images=[JPEG]), ChatMessage("assistant", "cl")]
    run(collect(provider(api), msgs))
    sent = api.body()["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user", "assistant", "user"]
    assert sent[1]["content"] == "click #1"
    assert sent[-1]["role"] == "user"  # a trailing assistant turn would be a prefill: rejected


# --------------------------------------------------------------------------- streaming


@pytest.mark.parametrize("size", [1, 7, 33, 200])
def test_deltas_survive_awkward_chunk_boundaries(size):
    payload = message_stream(("cli", "ck #3\nty", 'pe "héllo ✓ مرحبا"\n', 'done "ok"\n'))
    api = Api(sse_response(split_bytes(payload, size)))
    assert run(collect(provider(api))) == 'click #3\ntype "héllo ✓ مرحبا"\ndone "ok"\n'


def test_text_deltas_arrive_one_by_one():
    api = Api(sse_response(message_stream(("a", "b\n", "c"))))
    assert run(deltas(provider(api))) == ["a", "b\n", "c"]


def test_usage_counts_the_whole_prompt_and_the_cached_part():
    api = Api(sse_response(message_stream()))
    p = provider(api)
    run(collect(p))
    assert p.last_usage.input_tokens == 300 + 900 + 50
    assert p.last_usage.cached_tokens == 900
    assert p.last_usage.output_tokens == 42
    assert p.last_stop_reason == "end" and p.last_model == "claude-opus-5-5"


def test_usage_is_kept_when_the_caller_stops_early():
    resp = sse_response([_text_start()], hang=True)
    p = provider(Api(resp))

    async def go():
        gen = p.stream(MESSAGES)
        await gen.__anext__()
        await gen.aclose()

    run(go())
    assert p.last_usage.input_tokens == 1250 and p.last_usage.cached_tokens == 900


def _text_start() -> bytes:
    full = message_stream(("click #1\n",))
    return full[: full.index(b"event: content_block_stop\ndata: {\"type\": \"content_block_stop\", \"index\": 1")]


def test_stopping_early_closes_the_http_stream():
    resp = sse_response([_text_start()], hang=True)
    p = provider(Api(resp))

    async def go():
        gen = p.stream(MESSAGES)
        assert await gen.__anext__() == "click #1\n"
        assert not resp.raw.closed
        await gen.aclose()
        return resp.raw.closed

    assert run(go()) is True


def test_cancelling_the_task_closes_the_http_stream():
    resp = sse_response([_text_start()], hang=True)
    p = provider(Api(resp))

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


# --------------------------------------------------------------------------- stop reasons


def test_refusal_raises_a_clear_error():
    payload = message_stream((), stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": None})
    p = provider(Api(sse_response(payload)))
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "declined" in str(ei.value) and "cyber" in str(ei.value)
    assert ei.value.hint and not ei.value.retryable
    assert p.last_stop_reason == "refusal"


def test_refusal_without_details_still_raises():
    p = provider(Api(sse_response(message_stream((), stop_reason="refusal"))))
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "declined" in str(ei.value)


def test_refusal_after_partial_text_raises_after_the_text():
    p = provider(Api(sse_response(message_stream(("click #1\n",), stop_reason="refusal"))))

    async def go():
        seen = []
        with pytest.raises(ProviderError):
            async for d in p.stream(MESSAGES):
                seen.append(d)
        return seen

    assert run(go()) == ["click #1\n"]


def test_fallback_model_answer_is_streamed_and_reported():
    # The API re-ran a declined request on another model inside the same call.
    payload = message_stream(model="claude-opus-4-8")
    p = provider(Api(sse_response(payload)))
    assert run(collect(p)) == 'click #3\ndone "ok"\n'
    assert p.last_model == "claude-opus-4-8"


def test_max_tokens_before_any_text_says_how_to_fix_it():
    p = provider(Api(sse_response(message_stream((), stop_reason="max_tokens"))))
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "ran out of room" in str(ei.value) and "How carefully it thinks" in ei.value.hint


def test_max_tokens_after_text_marks_the_reply_as_cut_short():
    p = provider(Api(sse_response(message_stream(('click #1\ntype "hel',), stop_reason="max_tokens"))))
    assert run(collect(p)) == 'click #1\ntype "hel'
    assert p.last_stop_reason == "length"


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "status, kind, hint_part, requests",
    [
        (401, "authentication_error", "The key was rejected. Check it in Settings > Your key.", 1),
        (403, "permission_error", "The key was rejected. Check it in Settings > Your key.", 1),
        (404, "not_found_error", 'The model "claude-haiku-5-5" is not available to this key', 1),
        (429, "rate_limit_error", "Rate limited or out of credit", 2),
        (500, "api_error", "having trouble", 2),
        (529, "overloaded_error", "having trouble", 2),
        (413, "request_too_large", "too large", 1),
    ],
)
def test_error_mapping(status, kind, hint_part, requests):
    make = lambda: api_error(status, kind, f"bad things with {KEY}", FAST_RETRY)  # noqa: E731
    api = Api(make(), make())
    p = provider(api, model="claude-haiku-5-5")  # no fallback, so a single request shape
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    err = ei.value
    assert err.status == status and hint_part in err.hint
    assert err.retryable is (status in (429, 500, 529))
    assert no_key_anywhere(err)
    assert len(api.requests) == requests  # the SDK retries 429 and 5xx once, nothing else


def test_bad_request_is_reported():
    api = Api(api_error(400, "invalid_request_error", f"messages: bad image {KEY}"))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(api, model="claude-haiku-5-5")))
    assert ei.value.status == 400 and no_key_anywhere(ei.value) and len(api.requests) == 1


def test_fallback_rejected_by_the_server_is_dropped_and_the_request_retried():
    bad = api_error(400, "invalid_request_error", "Unexpected value(s) `server-side-fallback-2026-07-01` for the `anthropic-beta` header.")
    api = Api(bad, sse_response(message_stream()))
    p = provider(api)
    assert run(collect(p)) == 'click #3\ndone "ok"\n'
    assert "fallbacks" in api.body(0) and FALLBACK_BETA in api.beta(0)
    assert "fallbacks" not in api.body(1) and FALLBACK_BETA not in api.beta(1)
    assert api.body(1)["output_config"] == {"effort": "low"}  # everything else is unchanged


def test_a_real_bad_request_still_surfaces_after_the_fallback_retry():
    bad = lambda: api_error(400, "invalid_request_error", "image exceeds the size limit")  # noqa: E731
    api = Api(bad(), bad())
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(api)))
    assert ei.value.status == 400 and len(api.requests) == 2


def test_no_connection():
    req = httpx2.Request("POST", BASE)
    api = Api(httpx2.ConnectError("no route", request=req), httpx2.ConnectError("no route", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(api)))
    assert "No connection" in ei.value.hint and ei.value.retryable and ei.value.status is None


def test_timeout():
    req = httpx2.Request("POST", BASE)
    api = Api(httpx2.ReadTimeout("slow", request=req), httpx2.ReadTimeout("slow", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(api)))
    assert "too long" in ei.value.hint


def test_error_event_inside_the_stream_before_text_is_retried_once(monkeypatch):
    overloaded = ev("error", error={"type": "overloaded_error", "message": f"Overloaded {KEY}"})
    start = message_stream()[: message_stream().index(b"event: content_block_start")]
    api = Api(sse_response(start + overloaded), sse_response(message_stream()))
    assert run(collect(provider(api))) == 'click #3\ndone "ok"\n'
    assert len(api.requests) == 2


def test_error_event_after_text_is_not_replayed():
    overloaded = ev("error", error={"type": "overloaded_error", "message": f"Overloaded {KEY}"})
    api = Api(sse_response(_text_start() + overloaded))
    p = provider(api)

    async def go():
        seen = []
        with pytest.raises(ProviderError) as ei:
            async for d in p.stream(MESSAGES):
                seen.append(d)
        return seen, ei.value

    seen, err = run(go())
    assert seen == ["click #1\n"] and err.status == 529 and err.retryable
    assert no_key_anywhere(err) and len(api.requests) == 1


def test_no_credentials_at_all_gives_a_sign_in_hint():
    client = SimpleNamespace(api_key=None, auth_token=None, credentials=None)
    p = AnthropicProvider("claude-opus-5-5", client=client)
    with pytest.raises(ProviderError) as ei:
        run(collect(p))
    assert "Settings > Your key" in ei.value.hint and "ant auth login" in ei.value.hint
    ok, text = run(p.check())
    assert not ok and "ant auth login" in text


# --------------------------------------------------------------------------- credentials and construction


def test_saved_key_is_used_else_the_sdk_resolves_credentials(monkeypatch):
    built = []

    class FakeSdk:
        def __init__(self, **kwargs):
            built.append(kwargs)
            self.api_key = kwargs.get("api_key")
            self.auth_token = None
            self.credentials = object()  # as if an `ant auth login` profile was found

        def is_closed(self):
            return False

    monkeypatch.setattr(ap, "AsyncAnthropic", FakeSdk)

    async def go():
        with_key = make_provider("anthropic:claude-opus-5-5", Settings(), Secrets(anthropic=KEY))
        with_key._get_client()
        without = make_provider("anthropic:claude-opus-5-5", Settings(), Secrets())
        without._get_client()
        ap._CLIENTS.clear()

    run(go())
    assert built[0]["api_key"] == KEY
    # No saved key: no api_key argument at all, so the environment or a sign-in profile is used.
    assert "api_key" not in built[1] and "auth_token" not in built[1] and "base_url" not in built[1]
    for kwargs in built:
        assert kwargs["max_retries"] == 1


def test_make_provider_defaults():
    p = make_provider("anthropic:claude-opus-5-5", Settings(), Secrets(anthropic=KEY))
    assert isinstance(p, AnthropicProvider) and p.fallback is True and p.name == "anthropic:claude-opus-5-5"
    assert make_provider("anthropic", Settings(), Secrets()).model == "claude-opus-5-5"
    assert make_provider("anthropic:claude-haiku-5-5", Settings(), Secrets()).fallback is False


def test_base_url_override_obeys_the_cleartext_rule(monkeypatch):
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)
    s = Settings()
    s.base_urls["anthropic"] = "http://10.0.0.5:8080"
    with pytest.raises(ProviderError) as ei:
        make_provider("anthropic:claude-opus-5-5", s, Secrets(anthropic=KEY))
    assert "unencrypted" in str(ei.value) and no_key_anywhere(ei.value)


def test_clients_are_shared_between_providers_and_closed_at_shutdown():
    async def go():
        a = AnthropicProvider("claude-opus-5-5", key=KEY, base_url=BASE)
        b = AnthropicProvider("claude-haiku-5-5", key=KEY, base_url=BASE)
        ca, cb = a._get_client(), b._get_client()
        assert ca is cb
        await a.aclose()
        assert not ca.is_closed()  # still warm for the next task
        await base.close_shared_clients()
        return ca.is_closed()

    assert run(go()) is True


def test_aclose_closes_an_injected_client():
    api = Api(sse_response(message_stream()))
    p = provider(api)

    async def go():
        await collect(p)
        client = p._client
        await p.aclose()
        return client.is_closed()

    assert run(go()) is True


# --------------------------------------------------------------------------- probes


def test_check_asks_the_models_api():
    api = Api(httpx2.Response(200, json={"id": "claude-opus-5-5", "type": "model", "display_name": "Claude Opus 5.5", "created_at": "2026-09-22T00:00:00Z"}))
    ok, text = run(provider(api).check())
    assert ok and "claude-opus-5-5" in text
    assert api.requests[0].method == "GET" and api.requests[0].url.path == "/v1/models/claude-opus-5-5"

    api = Api(api_error(404, "not_found_error", "model: claude-nope"))
    ok, text = run(provider(api, model="claude-nope").check())
    assert not ok and '"claude-nope"' in text

    api = Api(api_error(401, "authentication_error", f"invalid x-api-key {KEY}"))
    ok, text = run(provider(api).check())
    assert not ok and "Settings > Your key" in text and KEY not in text


def test_list_models_newest_first():
    rows = [
        {"id": "claude-haiku-4-5", "type": "model", "display_name": "h45", "created_at": "2025-10-01T00:00:00Z"},
        {"id": "claude-opus-5-5", "type": "model", "display_name": "o55", "created_at": "2026-09-22T00:00:00Z"},
        {"id": "claude-haiku-5-5", "type": "model", "display_name": "h55", "created_at": "2026-10-07T00:00:00Z"},
    ]
    api = Api(httpx2.Response(200, json={"data": rows, "has_more": False, "first_id": "a", "last_id": "b"}))
    assert run(provider(api).list_models()) == ["claude-haiku-5-5", "claude-opus-5-5", "claude-haiku-4-5"]


# --------------------------------------------------------------------------- image sizes


def test_image_limits_by_model_generation():
    assert image_limits("claude-opus-5-5") == (2576, 4784)
    assert image_limits("claude-opus-4-7") == (2576, 4784)
    assert image_limits("claude-haiku-4-5") == (1568, 1568)
    assert image_limits("claude-sonnet-4-6") == (1568, 1568)


def test_fit_image_size_matches_the_documented_examples():
    assert fit_image_size(1920, 1080, 1568, 1568) == (1456, 819)
    assert fit_image_size(1075, 1520, 1568, 1568) == (924, 1307)
    # Voxling's default frames are sent as they are, so Claude's pixels are frame pixels.
    assert fit_image_size(1280, 720, *image_limits("claude-opus-5-5")) == (1280, 720)
    assert fit_image_size(1280, 1024, *image_limits("claude-opus-5-5")) == (1280, 1024)
    assert fit_image_size(1280, 720, *image_limits("claude-haiku-4-5")) == (1280, 720)
    assert fit_image_size(1280, 1024, *image_limits("claude-haiku-4-5")) != (1280, 1024)
