"""The shared OpenAI-compatible chat-completions client (OpenRouter, Groq, Ollama, LM Studio, generic)."""
from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from voxling.brain.providers import base, make_provider
from voxling.brain.providers.compatible import (
    CompatibleProvider,
    ThinkStripper,
    coordinate_space_for,
    sort_models,
)
from voxling.core.config import Settings
from voxling.core.types import ChatMessage, Provider, ProviderError

from .test_providers_helpers import (
    JPEG,
    KEY,
    MESSAGES,
    Recorder,
    Secrets,
    all_sleeps_instant,
    collect,
    json_response,
    no_key_anywhere,
    ok_stream,
    run,
    split_bytes,
    sse,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    base._QUIRKS.clear()
    all_sleeps_instant(monkeypatch)
    monkeypatch.delenv("VOXLING_ALLOW_CLEARTEXT", raising=False)


def chunk(text=None, finish=None, **extra):
    delta = {} if text is None else {"content": text}
    return {"id": "c1", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}


USAGE = {"prompt_tokens": 900, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 512}}


def reply(parts=("click #3\n", 'done "ok"\n'), usage=USAGE):
    events = [chunk(""), *[chunk(p) for p in parts], chunk(None, "stop")]
    events.append({"id": "c1", "choices": [], "usage": usage})
    return b": OPENROUTER PROCESSING\n\n" + sse(*events, done=True)


def provider(rec, vendor="openrouter", model="anthropic/claude-opus-5.5", base_url="", key=KEY):
    return CompatibleProvider(vendor, model, base_url=base_url, key=key, transport=rec.transport)


# --------------------------------------------------------------------------- request shape


def test_openrouter_request_shape():
    rec = Recorder(ok_stream(reply()))
    p = provider(rec)
    assert isinstance(p, Provider) and p.name == "openrouter:anthropic/claude-opus-5.5"
    assert run(collect(p, max_tokens=1500, effort="low")) == 'click #3\ndone "ok"\n'

    req = rec.requests[0]
    assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = rec.body()
    assert body["model"] == "anthropic/claude-opus-5.5" and body["stream"] is True
    assert body["reasoning"] == {"effort": "low", "exclude": True}
    assert body["max_completion_tokens"] == 1500 + base.thinking_headroom("low")
    assert "max_tokens" not in body and "temperature" not in body and "stream_options" not in body

    system, user = body["messages"]
    assert system == {"role": "system", "content": "SYSTEM PROMPT"}
    image, text = user["content"]  # image first, then text
    assert image == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()}}
    assert text == {"type": "text", "text": "Request: open notepad"}


def test_ollama_request_shape_needs_no_key():
    rec = Recorder(ok_stream(reply()))
    p = provider(rec, vendor="ollama", model="qwen3-vl:8b", key="")
    run(collect(p, max_tokens=800, effort="medium"))
    req = rec.requests[0]
    assert str(req.url) == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in req.headers
    body = rec.body()
    assert body["reasoning_effort"] == "medium" and body["temperature"] == 0.2
    assert body["max_tokens"] == 800 + base.thinking_headroom("medium")
    assert body["stream_options"] == {"include_usage": True}


def test_lmstudio_sends_no_reasoning_setting():
    rec = Recorder(ok_stream(reply()))
    p = provider(rec, vendor="lmstudio", model="some-vlm", key="")
    run(collect(p, max_tokens=800))
    body = rec.body()
    assert str(rec.requests[0].url) == "http://localhost:1234/v1/chat/completions"
    assert "reasoning" not in body and "reasoning_effort" not in body


def test_text_only_turns_use_plain_strings():
    rec = Recorder(ok_stream(reply()))
    msgs = MESSAGES + [ChatMessage("assistant", "click #1"), ChatMessage("user", "go on")]
    run(collect(provider(rec), msgs))
    assert rec.body()["messages"][2:] == [
        {"role": "assistant", "content": "click #1"},
        {"role": "user", "content": "go on"},
    ]


def test_groq_caps_images_and_sets_reasoning_only_for_known_families():
    rec = Recorder(ok_stream(reply()), ok_stream(reply()))
    msgs = [ChatMessage("user", f"turn {i}", images=[bytes([i]) * 8]) for i in range(5)]
    p = provider(rec, vendor="groq", model="qwen/qwen3.8-27b")
    run(collect(p, msgs, effort="low"))
    body = rec.body(0)
    images = [part for m in body["messages"] if isinstance(m["content"], list) for part in m["content"] if part["type"] == "image_url"]
    assert len(images) == 3  # Groq's limit; the newest three are kept
    assert images[-1]["image_url"]["url"].endswith(base64.b64encode(bytes([4]) * 8).decode())
    assert body["reasoning_effort"] == "low" and "max_completion_tokens" in body

    run(collect(provider(rec, vendor="groq", model="llama-3.3-70b-versatile")))
    assert "reasoning_effort" not in rec.body(1)


# --------------------------------------------------------------------------- coordinates


def test_coordinate_space():
    assert coordinate_space_for("openrouter", "google/gemini-4-hydrogen") == "norm1000"
    assert coordinate_space_for("openrouter", "anthropic/claude-opus-5.5") == "pixels"
    assert coordinate_space_for("openrouter", "openai/gpt-6.1-terra") == "pixels"
    assert coordinate_space_for("ollama", "qwen3-vl:8b") == "norm1000"
    assert coordinate_space_for("openrouter", "qwen/qwen3-vl-235b-a22b-instruct") == "norm1000"
    assert coordinate_space_for("ollama", "llama3.2-vision") == "pixels"
    assert coordinate_space_for("openai-compatible", "gemini-4-hydrogen") == "norm1000"
    assert provider(Recorder(), model="google/gemini-4-hydrogen").coordinate_space == "norm1000"
    assert provider(Recorder()).coordinate_space == "pixels"


# --------------------------------------------------------------------------- streaming


@pytest.mark.parametrize("size", [1, 2, 9, 40])
def test_deltas_survive_awkward_chunk_boundaries(size):
    payload = reply(("cli", "ck #3\nty", 'pe "héllo ✓"\n', 'done "ok"\n'))
    rec = Recorder(ok_stream(split_bytes(payload, size)))
    assert run(collect(provider(rec))) == 'click #3\ntype "héllo ✓"\ndone "ok"\n'


def test_usage_and_stop_reason():
    p = provider(Recorder(ok_stream(reply())))
    run(collect(p))
    assert (p.last_usage.input_tokens, p.last_usage.output_tokens, p.last_usage.cached_tokens) == (900, 30, 512)
    assert p.last_stop_reason == "end"


def test_groq_usage_location():
    payload = sse(chunk("ok\n"), chunk(None, "stop", x_groq={"usage": {"prompt_tokens": 7, "completion_tokens": 2}}), done=True)
    p = provider(Recorder(ok_stream(payload)), vendor="groq", model="qwen/qwen3.8-27b")
    run(collect(p))
    assert (p.last_usage.input_tokens, p.last_usage.output_tokens) == (7, 2)


def test_reasoning_fields_are_ignored_and_think_block_is_stripped():
    events = [
        {"choices": [{"delta": {"reasoning": "let me think"}}]},
        {"choices": [{"delta": {"reasoning_content": "more thinking"}}]},
        chunk("<thi"),
        chunk("nk>I should click the but"),
        chunk("ton.</th"),
        chunk("ink>\n\ncli"),
        chunk('ck #1\ntype "<think>"\n'),
        chunk(None, "stop"),
    ]
    p = provider(Recorder(ok_stream(sse(*events, done=True))), vendor="ollama", model="qwen3-vl:8b", key="")
    assert run(collect(p)) == 'click #1\ntype "<think>"\n'


def test_think_stripper_edges():
    s = ThinkStripper()
    assert s.feed("  click #1") == "  click #1" and s.feed("<think>") == "<think>"  # only a leading block is removed
    s = ThinkStripper()
    assert s.feed("<") == "" and s.feed("b>") == "<b>"  # looked like a tag, was not
    s = ThinkStripper()
    assert s.feed("<thi") == "" and s.flush() == "<thi"
    s = ThinkStripper()
    assert s.feed("<think>never closed") == "" and s.flush() == ""


@pytest.mark.parametrize("vendor, base_url", [("lmstudio", ""), ("openai-compatible", "https://api.example.com/v1")])
def test_a_model_that_may_think_first_always_has_room_for_it(vendor, base_url):
    rec = Recorder(ok_stream(reply()))
    run(collect(provider(rec, vendor=vendor, model="some-model", base_url=base_url), max_tokens=40))
    assert rec.body()["max_tokens"] == 40 + 2048


def answer(vendor, *replies, model="some-thinker"):
    """What each reply of the same model comes to (``replies``: its pieces, and how it finished)."""
    out = []
    for pieces, finish in replies:
        payload = sse(*[chunk(p) for p in pieces], chunk(None, finish), done=True)
        out.append(run(collect(provider(Recorder(ok_stream(payload)), vendor=vendor, model=model,
                                        base_url="https://api.example.com/v1"))))
    return out


@pytest.mark.parametrize("vendor", ["lmstudio", "openai-compatible", "ollama"])
@pytest.mark.parametrize("pieces", [["</think>click #1\n"], ["\n\n</th", "ink>\n\nclick", " #1\n"],
                                    ["The user wants a click.\n</think>\nclick #1\n"]])
def test_thoughts_without_their_opening_tag_are_dropped(vendor, pieces):
    assert answer(vendor, (pieces, "stop")) == ["click #1\n"]


def test_long_thoughts_without_an_opening_tag_are_held_back_from_the_next_reply_on():
    thoughts = ["The user wants the first button. " * 5, "So that is number one.\n", "</think>\n"]
    first, second, plain = answer("lmstudio", (thoughts + ["click #1\n"], "stop"), (thoughts + ["click #2\n"], "stop"),
                                  (["click #3\n"], "stop"))
    assert first.endswith("click #1\n") and second == "click #2\n" and plain == "click #3\n"
    with pytest.raises(ProviderError, match="ran out of room"):  # cut off in the middle of its thoughts
        answer("lmstudio", (thoughts + ["click #1\n"], "stop"), (thoughts[:1], "length"))


def test_the_closing_tag_as_text_the_user_wants_typed_is_kept():
    assert answer("lmstudio", (['type "</think>"\n'], "stop"), (["click #1\n", 'type "</think>"\n'], "stop")) == [
        'type "</think>"\n', 'click #1\ntype "</think>"\n']


def test_cut_short_reply_is_marked():
    payload = sse(chunk('click #1\ntype "hel'), chunk(None, "length"), done=True)
    p = provider(Recorder(ok_stream(payload)))
    assert run(collect(p)) == 'click #1\ntype "hel'
    assert p.last_stop_reason == "length"


def test_length_before_any_text_raises_with_a_fix():
    payload = sse(chunk(None, "length"), done=True)
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(Recorder(ok_stream(payload)))))
    assert "ran out of room" in str(ei.value) and "How carefully it thinks" in ei.value.hint


def test_stopping_early_closes_the_http_stream():
    resp = ok_stream([sse(chunk("click #1\n"))], hang=True)
    p = provider(Recorder(resp))

    async def go():
        gen = p.stream(MESSAGES)
        assert await gen.__anext__() == "click #1\n"
        assert not resp.raw.closed
        await gen.aclose()
        return resp.raw.closed

    assert run(go()) is True


def test_cancelling_the_task_closes_the_http_stream():
    resp = ok_stream([sse(chunk("click #1\n"))], hang=True)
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


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "status, hint_part, requests",
    [
        (401, "The key was rejected. Check it in Settings > Your key.", 1),
        (403, "The key was rejected", 1),
        (404, "is not available to this key", 1),
        (402, "out of credit", 1),
        (429, "Rate limited or out of credit", 2),
        (502, "having trouble", 2),
    ],
)
def test_error_mapping(status, hint_part, requests):
    bad = lambda: json_response(status, {"error": {"message": f"key {KEY} is no good", "code": status}})  # noqa: E731
    rec = Recorder(bad(), bad())
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == status and hint_part in ei.value.hint
    assert no_key_anywhere(ei.value)
    assert len(rec.requests) == requests


def test_mid_stream_error_chunk():
    payload = sse(
        {"error": {"code": 502, "message": f"upstream died using {KEY}"}, "choices": [{"delta": {}, "finish_reason": "error"}]}
    )
    rec = Recorder(ok_stream(payload), ok_stream(reply()))
    assert run(collect(provider(rec))) == 'click #3\ndone "ok"\n'  # before any text: retried once
    assert len(rec.requests) == 2

    payload = sse(chunk("click #1\n"), {"error": {"code": 502, "message": f"upstream died using {KEY}"}})
    rec = Recorder(ok_stream(payload))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec)))
    assert ei.value.status == 502 and no_key_anywhere(ei.value)
    assert len(rec.requests) == 1  # after text: never replayed


def test_local_server_not_running():
    req = httpx.Request("POST", "http://localhost:11434/v1/chat/completions")
    rec = Recorder(httpx.ConnectError("refused", request=req), httpx.ConnectError("refused", request=req))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec, vendor="ollama", model="qwen3-vl:8b", key="")))
    assert "Start Ollama" in ei.value.hint and "http://localhost:11434/v1" in ei.value.hint


def test_local_model_missing_says_how_to_get_it():
    rec = Recorder(json_response(404, {"error": {"message": "model 'qwen3-vl:8b' not found"}}))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec, vendor="ollama", model="qwen3-vl:8b", key="")))
    assert "ollama pull qwen3-vl:8b" in ei.value.hint


# --------------------------------------------------------------------------- adapting to picky servers


def test_swaps_token_field_when_the_server_wants_the_other_one():
    bad = json_response(400, {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}})
    rec = Recorder(bad, ok_stream(reply()), ok_stream(reply()))
    p = provider(rec, vendor="openai-compatible", model="o-something", base_url="https://gw.example.com/v1")
    assert run(collect(p, max_tokens=700)) == 'click #3\ndone "ok"\n'
    assert "max_tokens" in rec.body(0)
    assert rec.body(1)["max_completion_tokens"] == 700 + 2048 and "max_tokens" not in rec.body(1)
    run(collect(provider(rec, vendor="openai-compatible", model="o-something", base_url="https://gw.example.com/v1")))
    assert "max_completion_tokens" in rec.body(2)  # remembered for this model


def test_drops_temperature_then_reasoning_when_rejected():
    no_temp = json_response(400, {"error": {"message": "Unsupported value: 'temperature' does not support 0.2 with this model."}})
    no_think = json_response(400, {"error": {"message": '"llava:13b" does not support thinking'}})
    rec = Recorder(no_temp, no_think, ok_stream(reply()))
    p = provider(rec, vendor="ollama", model="llava:13b", key="")
    assert run(collect(p, max_tokens=600)) == 'click #3\ndone "ok"\n'
    final = rec.body(2)
    assert "temperature" not in final and "reasoning_effort" not in final and final["max_tokens"] == 600


def test_an_unrelated_400_is_not_retried():
    rec = Recorder(json_response(400, {"error": {"message": "image too blurry"}}))
    with pytest.raises(ProviderError):
        run(collect(provider(rec)))
    assert len(rec.requests) == 1


# --------------------------------------------------------------------------- local model resolution, probes, lists


def test_lmstudio_uses_the_loaded_model_when_none_is_named():
    rec = Recorder(json_response(200, {"data": [{"id": "qwen3-vl-8b"}, {"id": "text-embedding-nomic"}]}), ok_stream(reply()))
    p = provider(rec, vendor="lmstudio", model="", key="")
    run(collect(p))
    assert str(rec.requests[0].url) == "http://localhost:1234/v1/models"
    assert rec.body(1)["model"] == "qwen3-vl-8b" and p.name == "lmstudio:qwen3-vl-8b"


def test_lmstudio_with_nothing_loaded():
    rec = Recorder(json_response(200, {"data": []}))
    with pytest.raises(ProviderError) as ei:
        run(collect(provider(rec, vendor="lmstudio", model="", key="")))
    assert "no model loaded" in str(ei.value)


def test_check():
    rec = Recorder(json_response(200, {"data": [{"id": "qwen3-vl:8b"}]}))
    ok, text = run(provider(rec, vendor="ollama", model="qwen3-vl:8b", key="").check())
    assert ok and "Ollama is ready" in text

    rec = Recorder(json_response(200, {"data": [{"id": "llama3.2:latest"}]}))
    ok, text = run(provider(rec, vendor="ollama", model="qwen3-vl:8b", key="").check())
    assert not ok and "ollama pull" in text

    rec = Recorder(json_response(401, {"error": {"message": f"no auth {KEY}"}}))
    ok, text = run(provider(rec, vendor="openrouter").check())
    assert not ok and "Settings > Your key" in text and KEY not in text
    assert str(rec.requests[0].url) == "https://openrouter.ai/api/v1/key"


def test_sort_models():
    rows = [
        {"id": "text-only", "created": 9, "architecture": {"input_modalities": ["text"]}},
        {"id": "old-vision", "created": 1, "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "new-vision", "created": 5, "architecture": {"input_modalities": ["image", "text"]}},
    ]
    assert sort_models("openrouter", rows) == ["new-vision", "old-vision"]
    rows = [{"id": "whisper-large-v3"}, {"id": "qwen/qwen3.8-27b", "created": 2}, {"id": "llama-3.1-8b-instant", "created": 3},
            {"id": "meta-llama/llama-prompt-guard-2-22m"}]
    assert sort_models("groq", rows) == ["llama-3.1-8b-instant", "qwen/qwen3.8-27b"]


# --------------------------------------------------------------------------- make_provider and the cleartext rule


def test_make_provider_local_vendors_need_no_key():
    s = Settings()
    p = make_provider("ollama:qwen3-vl:8b", s, Secrets())
    assert isinstance(p, CompatibleProvider) and p.model == "qwen3-vl:8b" and p.base_url == "http://localhost:11434/v1"
    assert make_provider("lmstudio:", s, Secrets()).base_url == "http://localhost:1234/v1"
    assert make_provider("ollama", s, Secrets()).model == "qwen3-vl:8b"  # the catalogue default


def test_make_provider_missing_key_has_a_hint():
    for spec in ("openrouter:anthropic/claude-opus-5.5", "groq:qwen/qwen3.8-27b"):
        with pytest.raises(ProviderError) as ei:
            make_provider(spec, Settings(), Secrets())
        assert "Settings > Your key" in ei.value.hint and "http" in ei.value.hint


def test_generic_server_needs_an_address_and_takes_an_optional_key():
    s = Settings()
    with pytest.raises(ProviderError) as ei:
        make_provider("openai-compatible:my-model", s, Secrets())
    assert "address" in str(ei.value)
    s.base_urls["openai-compatible"] = "https://gateway.example.com/v1/"
    p = make_provider("openai-compatible:my-model", s, Secrets())
    assert p.base_url == "https://gateway.example.com/v1" and "authorization" not in p._headers()
    p = make_provider("openai-compatible:my-model", s, Secrets(**{"openai-compatible": KEY}))
    assert p._headers()["authorization"] == f"Bearer {KEY}"


def test_cleartext_to_another_machine_is_refused(monkeypatch):
    s = Settings()
    s.base_urls["openai-compatible"] = "http://192.168.1.50:8000/v1"
    with pytest.raises(ProviderError) as ei:
        make_provider("openai-compatible:my-model", s, Secrets(**{"openai-compatible": KEY}))
    assert "unencrypted" in str(ei.value) and no_key_anywhere(ei.value)

    s.base_urls["ollama"] = "http://192.168.1.50:11434/v1"
    with pytest.raises(ProviderError):
        make_provider("ollama:qwen3-vl:8b", s, Secrets())

    monkeypatch.setenv("VOXLING_ALLOW_CLEARTEXT", "1")
    assert make_provider("ollama:qwen3-vl:8b", s, Secrets()).base_url == "http://192.168.1.50:11434/v1"
