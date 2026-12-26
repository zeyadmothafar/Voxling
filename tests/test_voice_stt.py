"""Speech-to-text tests. Every HTTP call goes to httpx.MockTransport: no network, no real model."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import struct
import sys
import types

import httpx
import pytest

from voxling.core.config import Settings
from voxling.core.types import STT, ProviderError
from voxling.voice import stt
from voxling.voice.stt import make_stt, stt_status

KEY = "sk-test-SECRET-0123456789abcdef"


class Secrets:
    def __init__(self, **values: str):
        self.values = {k.replace("_", "-"): v for k, v in values.items()}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


def tone(seconds: float = 1.0, rate: int = 16000) -> bytes:
    return b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(int(seconds * rate))
    )


PCM = tone()


class Recorder:
    """A mock transport that remembers requests and answers from a script."""

    def __init__(self, *responses):
        self.responses = list(responses) or [httpx.Response(200, json={"text": "hello world"})]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        answer = self.responses[min(len(self.requests), len(self.responses)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def form_fields(request: httpx.Request) -> dict[str, list[bytes]]:
    """Decode a multipart body into {field name: [values]}."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    fields: dict[str, list[bytes]] = {}
    for part in request.content.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue
        head, body = part.split(b"\r\n\r\n", 1)
        name = head.split(b'name="')[1].split(b'"')[0].decode()
        fields.setdefault(name, []).append(body.rsplit(b"\r\n", 1)[0])
    return fields


def transcribe(spec: str, rec: Recorder, *, settings: Settings | None = None, secrets=None, language=None, pcm=PCM):
    engine = make_stt(spec, settings or Settings(), secrets or Secrets(openai=KEY, groq=KEY, gemini=KEY, openrouter=KEY),
                      transport=rec.transport)
    assert engine is not None
    return asyncio.run(engine.transcribe(pcm, 16000, language)), engine


# --------------------------------------------------------------------------- OpenAI wire format


def test_openai_request_shape():
    rec = Recorder()
    text, engine = transcribe("openai:", rec)
    assert text == "hello world"
    assert engine.name == "openai:gpt-4o-mini-transcribe"
    assert isinstance(engine, STT)
    req = rec.requests[0]
    assert req.method == "POST"
    assert str(req.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    fields = form_fields(req)
    assert fields["model"] == [b"gpt-4o-mini-transcribe"]
    assert fields["response_format"] == [b"json"]
    assert "language" not in fields
    wav = fields["file"][0]
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert struct.unpack("<HHI", wav[20:28]) == (1, 1, 16000)  # PCM, mono, 16 kHz
    assert wav.endswith(PCM)
    assert b'filename="audio.wav"' in req.content


def test_language_hint_is_passed():
    rec = Recorder()
    transcribe("openai:whisper-1", rec, language="ar")
    assert form_fields(rec.requests[0])["language"] == [b"ar"]
    rec = Recorder()
    transcribe("openai:whisper-1", rec, language="en-US")  # region is dropped
    assert form_fields(rec.requests[0])["language"] == [b"en"]
    rec = Recorder()
    transcribe("openai:whisper-1", rec, language="")
    assert "language" not in form_fields(rec.requests[0])


def test_gpt_transcribe_takes_a_language_list():
    rec = Recorder()
    transcribe("openai:gpt-transcribe", rec, language="ar")
    fields = form_fields(rec.requests[0])
    assert fields["languages[]"] == [b"ar"]
    assert "language" not in fields and "response_format" not in fields


def test_groq_request_shape():
    rec = Recorder()
    text, engine = transcribe("groq:", rec, language="en")
    assert engine.name == "groq:whisper-large-v3-turbo"
    req = rec.requests[0]
    assert str(req.url) == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert form_fields(req)["model"] == [b"whisper-large-v3-turbo"]
    assert form_fields(req)["language"] == [b"en"]


def test_openrouter_request_shape():
    """OpenRouter takes OpenAI's upload form; its model names keep their maker in front."""
    rec = Recorder(httpx.Response(200, json={"text": "hello world", "usage": {"seconds": 1, "cost": 0.0000075}}))
    text, engine = transcribe("openrouter:", rec, language="ar-EG")
    assert text == "hello world"
    assert engine.name == "openrouter:openai/whisper-large-v3" and isinstance(engine, STT)
    req = rec.requests[0]
    assert str(req.url) == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert req.headers["authorization"] == f"Bearer {KEY}" and KEY not in str(req.url)
    fields = form_fields(req)
    assert fields["model"] == [b"openai/whisper-large-v3"] and fields["language"] == [b"ar"]
    assert fields["response_format"] == [b"json"]
    assert fields["file"][0][:4] == b"RIFF" and fields["file"][0].endswith(PCM)


def test_openrouter_model_and_address_can_be_changed():
    settings = Settings(base_urls={"openrouter": "https://proxy.example/v1/"})
    rec = Recorder()
    _, engine = transcribe("openrouter:openai/gpt-transcribe", rec, settings=settings)
    assert engine.name == "openrouter:openai/gpt-transcribe"
    assert str(rec.requests[0].url) == "https://proxy.example/v1/audio/transcriptions"
    assert form_fields(rec.requests[0])["model"] == [b"openai/gpt-transcribe"]


def test_openrouter_hears_the_same_way_in_a_conversation():
    """One default model and one address for hold-to-talk and for conversations."""
    from voxling.brain.live import voice_parts

    settings, secrets = Settings(provider="openrouter:anthropic/claude-opus-5.5"), Secrets(openrouter=KEY)
    talk = make_stt("auto", settings, secrets)
    live = voice_parts.make_hearing(voice_parts.hear_part(settings, secrets), settings, secrets)
    assert type(talk) is type(live)
    assert (talk.name, talk.base_url, talk.label) == (live.name, live.base_url, live.label)


def test_model_can_be_overridden():
    rec = Recorder()
    _, engine = transcribe("groq:whisper-large-v3", rec)
    assert form_fields(rec.requests[0])["model"] == [b"whisper-large-v3"]
    assert engine.name == "groq:whisper-large-v3"


def test_openai_compatible_uses_the_configured_server_and_needs_no_key():
    settings = Settings(base_urls={"openai-compatible": "http://localhost:8000/v1/"})
    rec = Recorder()
    text, engine = transcribe("openai-compatible:my-whisper", rec, settings=settings, secrets=Secrets())
    assert text == "hello world"
    req = rec.requests[0]
    assert str(req.url) == "http://localhost:8000/v1/audio/transcriptions"
    assert "authorization" not in req.headers
    assert form_fields(req)["model"] == [b"my-whisper"]


def test_openai_compatible_without_an_address_is_unusable():
    assert make_stt("openai-compatible:x", Settings(), Secrets()) is None
    ok, message = stt_status(Settings(stt="openai-compatible:x"), Secrets())
    assert not ok and "address" in message


def test_base_url_override_for_openai():
    settings = Settings(base_urls={"openai": "https://proxy.example/v1"})
    rec = Recorder()
    transcribe("openai:", rec, settings=settings)
    assert str(rec.requests[0].url) == "https://proxy.example/v1/audio/transcriptions"


def test_plain_text_answers_are_accepted():
    rec = Recorder(httpx.Response(200, text="  just words \n"))
    text, _ = transcribe("openai-compatible:x", rec, settings=Settings(base_urls={"openai-compatible": "http://127.0.0.1/v1"}))
    assert text == "just words"


def test_silence_markers_become_empty():
    for marker in ("[BLANK_AUDIO]", "(silence)", '""', " "):
        rec = Recorder(httpx.Response(200, json={"text": marker}))
        assert transcribe("groq:", rec)[0] == ""


def test_too_short_or_silent_audio_is_not_sent():
    rec = Recorder()
    assert transcribe("openai:", rec, pcm=b"")[0] == ""
    assert transcribe("openai:", rec, pcm=tone(0.05))[0] == ""
    assert transcribe("gemini:", rec, pcm=bytes(32000))[0] == ""
    assert rec.requests == []


def test_retired_openai_model_moves_to_its_successor():
    gone = httpx.Response(404, json={"error": {"message": "The model does not exist", "code": "model_not_found"}})
    rec = Recorder(gone, httpx.Response(200, json={"text": "still works"}))
    text, engine = transcribe("openai:", rec, language="en")
    assert text == "still works"
    assert engine.name == "openai:gpt-transcribe"
    assert form_fields(rec.requests[1])["model"] == [b"gpt-transcribe"]
    assert form_fields(rec.requests[1])["languages[]"] == [b"en"]


def test_a_404_that_is_not_a_retirement_keeps_the_model():
    gone = httpx.Response(404, json={"error": {"message": "Not found"}})
    rec = Recorder(gone, gone)
    engine = make_stt("openai:", Settings(), Secrets(openai=KEY), transport=rec.transport)
    with pytest.raises(ProviderError) as err:
        asyncio.run(engine.transcribe(PCM, 16000))
    assert engine.name == "openai:gpt-4o-mini-transcribe"
    assert "gpt-4o-mini-transcribe" in str(err.value) and err.value.status == 404


# --------------------------------------------------------------------------- Gemini


def gemini_answer(*texts, thought=None):
    parts = [{"text": thought, "thought": True}] if thought else []
    parts += [{"text": t} for t in texts]
    return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]})


def test_gemini_request_shape():
    rec = Recorder(gemini_answer("open ", "notepad", thought="thinking about it"))
    text, engine = transcribe("gemini:", rec, language="ar")
    assert text == "open notepad"
    assert engine.name == "gemini:gemini-3.5-flash-lite"
    assert isinstance(engine, STT)
    req = rec.requests[0]
    assert str(req.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    assert req.headers["x-goog-api-key"] == KEY
    assert KEY not in str(req.url)
    body = json.loads(req.content)
    audio, ask = body["contents"][0]["parts"]
    assert audio["inlineData"]["mimeType"] == "audio/wav"
    wav = base64.b64decode(audio["inlineData"]["data"])
    assert wav[:4] == b"RIFF" and wav.endswith(PCM)
    assert "ar" in ask["text"]
    rules = body["systemInstruction"]["parts"][0]["text"]
    assert "verbatim" in rules and "only the spoken words" in rules
    assert body["generationConfig"]["temperature"] == 0


def test_gemini_without_language_adds_no_hint():
    rec = Recorder(gemini_answer("hi"))
    transcribe("gemini:", rec)
    assert "language" not in json.loads(rec.requests[0].content)["contents"][0]["parts"][1]["text"]


def test_gemini_model_and_base_url_override():
    settings = Settings(base_urls={"gemini": "https://gw.example/google"})
    rec = Recorder(gemini_answer("hi"))
    transcribe("gemini:models/gemini-transcribe-1", rec, settings=settings)
    assert str(rec.requests[0].url) == "https://gw.example/google/v1beta/models/gemini-transcribe-1:generateContent"


def test_gemini_empty_answer_is_silence():
    rec = Recorder(httpx.Response(200, json={"candidates": [{"content": {"parts": []}}]}))
    assert transcribe("gemini:", rec)[0] == ""


def test_gemini_retries_without_thinking_level_when_refused():
    refused = httpx.Response(400, json={"error": {"message": "Unknown field thinkingLevel in thinkingConfig"}})
    rec = Recorder(refused, gemini_answer("ok then"))
    text, _ = transcribe("gemini:gemini-2.5-flash-lite", rec)
    assert text == "ok then"
    assert "thinkingConfig" in json.loads(rec.requests[0].content)["generationConfig"]
    assert "thinkingConfig" not in json.loads(rec.requests[1].content)["generationConfig"]


def test_gemini_bad_key_and_blocked_prompt():
    bad = httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}})
    with pytest.raises(ProviderError) as err:
        transcribe("gemini:", Recorder(bad))
    assert "did not accept the Gemini key" in str(err.value) and "Settings" in err.value.hint
    blocked = httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(ProviderError) as err:
        transcribe("gemini:", Recorder(blocked))
    assert "declined" in str(err.value)


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize("spec,label", [("openai:", "OpenAI"), ("groq:", "Groq"), ("gemini:", "Gemini"),
                                        ("openrouter:", "OpenRouter")])
def test_401_means_the_key_was_rejected(spec, label):
    body = {"error": {"message": f"Incorrect API key provided: {KEY}", "code": "invalid_api_key"}}
    with pytest.raises(ProviderError) as err:
        transcribe(spec, Recorder(httpx.Response(401, json=body)))
    assert str(err.value) == f"{label} rejected the key."
    assert err.value.status == 401 and not err.value.retryable
    assert label in err.value.hint and "Settings" in err.value.hint


def test_429_is_retryable_with_a_hint():
    with pytest.raises(ProviderError) as err:
        transcribe("openai:", Recorder(httpx.Response(429, json={"error": {"message": "Rate limit reached"}})))
    assert err.value.status == 429 and err.value.retryable
    assert "rate limiting" in str(err.value) and err.value.hint


def test_used_up_credit_says_so():
    body = {"error": {"message": "Insufficient credits", "code": 402}}
    with pytest.raises(ProviderError) as err:
        transcribe("openrouter:", Recorder(httpx.Response(402, json=body)))
    assert "out of credit" in str(err.value) and "OpenRouter" in str(err.value) and "billing" in err.value.hint
    assert err.value.status == 402 and not err.value.retryable


def test_server_errors_are_retryable():
    with pytest.raises(ProviderError) as err:
        transcribe("groq:", Recorder(httpx.Response(503, text="upstream down")))
    assert err.value.status == 503 and err.value.retryable


def test_network_down():
    rec = Recorder(httpx.ConnectError("getaddrinfo failed"))
    with pytest.raises(ProviderError) as err:
        transcribe("openai:", rec)
    assert str(err.value) == "Could not reach OpenAI."
    assert err.value.retryable and "internet" in err.value.hint
    assert len(rec.requests) == 2  # one quick retry before giving up


def test_one_dropped_connection_is_retried():
    rec = Recorder(httpx.RemoteProtocolError("server closed the connection"), httpx.Response(200, json={"text": "ok"}))
    assert transcribe("openai:", rec)[0] == "ok"


def test_timeout():
    rec = Recorder(httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError) as err:
        transcribe("gemini:", rec)
    assert "took too long" in str(err.value) and err.value.retryable
    assert len(rec.requests) == 1  # a timeout is not retried: the user is waiting


def test_unknown_model_error():
    body = {"error": {"message": "The model `nope` does not exist", "code": "model_not_found"}}
    with pytest.raises(ProviderError) as err:
        transcribe("groq:nope", Recorder(httpx.Response(404, json=body)))
    assert '"nope"' in str(err.value) and err.value.status == 404


@pytest.mark.parametrize("spec", ["openai:whisper-9", "groq:", "gemini:", "openrouter:"])
@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 413, 422, 429, 500])
def test_the_key_never_appears_in_an_error(spec, status):
    echo = {"error": {"message": f"Bad request made with key {KEY} (Bearer {KEY})", "code": "bad"}}
    with pytest.raises(ProviderError) as err:
        transcribe(spec, Recorder(httpx.Response(status, json=echo)))
    shown = f"{err.value} {err.value.hint} {err.value.args}"
    assert KEY not in shown and "SECRET" not in shown


@pytest.mark.parametrize("answer", [
    httpx.Response(200, json={"text": "ok"}),
    httpx.Response(401, json={"error": {"message": f"No such key: {KEY}", "code": 401}}),
    httpx.ConnectError(f"proxy refused Bearer {KEY}"),
])
def test_the_openrouter_key_is_never_logged(answer, caplog):
    caplog.set_level(logging.DEBUG)
    settings, secrets = Settings(stt="openrouter:"), Secrets(openrouter=KEY)
    try:
        transcribe("openrouter:", Recorder(answer), settings=settings, secrets=secrets)
    except ProviderError:
        pass
    assert KEY not in caplog.text and "SECRET" not in caplog.text
    assert KEY not in stt_status(settings, secrets)[1]


def test_the_key_is_not_in_the_exception_chain_text():
    with pytest.raises(ProviderError) as err:
        transcribe("openai:", Recorder(httpx.ConnectError(f"proxy refused Bearer {KEY}")))
    assert KEY not in str(err.value)
    assert err.value.__cause__ is None  # the raw transport error is not carried along


# --------------------------------------------------------------------------- auto and status


@pytest.fixture
def no_local(monkeypatch):
    monkeypatch.setattr(stt, "local_available", lambda: False)


@pytest.fixture
def with_local(monkeypatch):
    monkeypatch.setattr(stt, "local_available", lambda: True)


AUTO_TABLE = [
    # planner, saved keys, expected
    ("openai:gpt-5", {"openai"}, "openai:gpt-4o-mini-transcribe"),
    ("gemini:gemini-3", {"gemini", "openai"}, "gemini:gemini-3.5-flash-lite"),  # the planner's own key first
    ("groq:llama", {"groq", "openai"}, "groq:whisper-large-v3-turbo"),
    ("anthropic:claude-opus-5-5", {"anthropic", "openai"}, "openai:gpt-4o-mini-transcribe"),
    ("anthropic:claude-opus-5-5", {"anthropic", "groq", "gemini"}, "groq:whisper-large-v3-turbo"),
    ("anthropic:claude-opus-5-5", {"anthropic", "gemini"}, "gemini:gemini-3.5-flash-lite"),
    ("openai:gpt-5", {"gemini"}, "gemini:gemini-3.5-flash-lite"),  # planner key missing: any saved key
    ("openai:gpt-5", {"groq", "gemini"}, "groq:whisper-large-v3-turbo"),
    # OpenRouter: first when it is the planner's own service, else after every other saved key
    ("openrouter:anthropic/claude-opus-5.5", {"openrouter"}, "openrouter:openai/whisper-large-v3"),
    ("openrouter:anthropic/claude-opus-5.5", {"openrouter", "openai", "groq", "gemini"},
     "openrouter:openai/whisper-large-v3"),
    ("openrouter:anthropic/claude-opus-5.5", {"gemini"}, "gemini:gemini-3.5-flash-lite"),
    ("anthropic:claude-opus-5-5", {"anthropic", "openrouter"}, "openrouter:openai/whisper-large-v3"),
    ("anthropic:claude-opus-5-5", {"openrouter", "gemini"}, "gemini:gemini-3.5-flash-lite"),
    ("anthropic:claude-opus-5-5", {"openrouter", "groq", "gemini"}, "groq:whisper-large-v3-turbo"),
    ("anthropic:claude-opus-5-5", {"openrouter", "openai", "groq", "gemini"}, "openai:gpt-4o-mini-transcribe"),
    ("ollama:llava", {"openai-compatible"}, None),
    ("anthropic:claude-opus-5-5", {"anthropic"}, None),
    ("openai:gpt-5", set(), None),
]


@pytest.mark.parametrize("planner,keys,expected", AUTO_TABLE)
def test_auto_resolution(planner, keys, expected, no_local):
    settings = Settings(provider=planner)
    secrets = Secrets(**{k.replace("-", "_"): KEY for k in keys})
    engine = make_stt("auto", settings, secrets)
    assert (engine.name if engine else None) == expected
    assert stt.resolve_auto(settings, secrets) == expected


def test_auto_falls_back_to_the_local_model(with_local):
    engine = make_stt("auto", Settings(), Secrets())
    assert engine is not None and engine.name == "local:small"
    assert "faster_whisper" not in sys.modules  # nothing is loaded until it is used
    ok, message = stt_status(Settings(), Secrets())
    assert ok and "on this PC" in message


def test_auto_prefers_a_key_over_the_local_model(with_local):
    assert make_stt("auto", Settings(), Secrets(groq=KEY)).name == "groq:whisper-large-v3-turbo"
    assert make_stt("auto", Settings(), Secrets(openrouter=KEY)).name == "openrouter:openai/whisper-large-v3"


def test_empty_spec_means_auto(no_local):
    assert make_stt("", Settings(provider="openai:x"), Secrets(openai=KEY)).name == "openai:gpt-4o-mini-transcribe"


def test_off_and_unknown(no_local):
    assert make_stt("off", Settings(), Secrets(openai=KEY)) is None
    assert stt_status(Settings(stt="off"), Secrets(openai=KEY)) == (False, "Voice input is turned off.")
    assert make_stt("martian:x", Settings(), Secrets()) is None
    ok, message = stt_status(Settings(stt="martian:x"), Secrets())
    assert not ok and "martian:x" in message


def test_status_sentences(no_local):
    assert stt_status(Settings(provider="openai:gpt-5"), Secrets(openai=KEY)) == (True, "Voice uses your OpenAI key.")
    assert stt_status(Settings(), Secrets(gemini=KEY)) == (True, "Voice uses your Gemini key.")
    assert stt_status(Settings(stt="groq:whisper-large-v3"), Secrets(groq=KEY)) == (True, "Voice uses your Groq key.")
    ok, message = stt_status(Settings(), Secrets())
    assert not ok
    assert message == (
        "To talk to Voxling, add an OpenAI, Gemini, Groq or OpenRouter key in Settings > Your key. "
        "Typing works without one."
    )
    assert stt_status(Settings(), Secrets(openrouter=KEY)) == (True, "Voice uses your OpenRouter key.")
    ok, message = stt_status(Settings(stt="openrouter:"), Secrets(openai=KEY))
    assert not ok and message == "Voice is set to OpenRouter, but no OpenRouter key is saved."
    ok, message = stt_status(Settings(stt="groq:"), Secrets(openai=KEY))
    assert not ok and message == "Voice is set to Groq, but no Groq key is saved."
    ok, message = stt_status(Settings(stt="local:small"), Secrets())
    assert not ok and "pip install voxling[local-voice]" in message
    assert all(KEY not in stt_status(Settings(), Secrets(openai=KEY))[1] for _ in range(1))


def test_explicit_vendor_without_key_is_none(no_local):
    assert make_stt("openai:", Settings(), Secrets(groq=KEY)) is None


def test_a_broken_secret_store_is_not_fatal(no_local):
    class Broken:
        def get(self, name):
            raise OSError("credential manager is unavailable")

    assert make_stt("auto", Settings(), Broken()) is None
    assert stt_status(Settings(), Broken())[0] is False


# --------------------------------------------------------------------------- local model (faked)


def fake_faster_whisper(monkeypatch, *, cuda_devices=0, cuda_load_fails=False, cuda_decode_fails=False):
    created: list[dict] = []

    class Segment:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, size, device="cpu", compute_type="default"):
            if device == "cuda" and cuda_load_fails:
                raise RuntimeError("cublas64_12.dll not found")
            self.device = device
            self.calls: list[dict] = []
            created.append({"size": size, "device": device, "compute_type": compute_type, "model": self})

        def transcribe(self, audio, **kw):
            self.calls.append({"n": len(audio), **kw})
            if self.device == "cuda" and cuda_decode_fails:
                raise RuntimeError("cudnn_ops64_9.dll not found")
            return iter([Segment(" open the "), Segment("browser ")]), object()

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: cuda_devices
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setitem(sys.modules, "ctranslate2", ct2)
    monkeypatch.setattr(stt, "local_available", lambda: True)
    return created


def test_local_on_cpu(monkeypatch):
    created = fake_faster_whisper(monkeypatch)
    engine = make_stt("local:base", Settings(), Secrets())
    assert engine.name == "local:base" and created == []  # lazy
    text = asyncio.run(engine.transcribe(PCM, 16000, "ar"))
    assert text == "open the browser"
    assert [(c["size"], c["device"], c["compute_type"]) for c in created] == [("base", "cpu", "int8")]
    call = created[0]["model"].calls[0]
    assert call["language"] == "ar" and call["n"] == 16000
    asyncio.run(engine.transcribe(PCM, 16000))
    assert len(created) == 1  # the model is loaded once
    assert created[0]["model"].calls[1]["language"] is None


def test_local_uses_the_gpu_when_it_works(monkeypatch):
    created = fake_faster_whisper(monkeypatch, cuda_devices=1)
    engine = make_stt("local:", Settings(), Secrets())
    asyncio.run(engine.transcribe(PCM, 16000))
    assert [(c["size"], c["device"], c["compute_type"]) for c in created] == [("small", "cuda", "float16")]
    assert engine.device == "cuda"


def test_local_falls_back_to_cpu_when_the_gpu_will_not_load(monkeypatch):
    created = fake_faster_whisper(monkeypatch, cuda_devices=1, cuda_load_fails=True)
    engine = make_stt("local:small", Settings(), Secrets())
    assert asyncio.run(engine.transcribe(PCM, 16000)) == "open the browser"
    assert [(c["device"], c["compute_type"]) for c in created] == [("cpu", "int8")]


def test_local_falls_back_to_cpu_when_the_gpu_fails_mid_way(monkeypatch):
    created = fake_faster_whisper(monkeypatch, cuda_devices=1, cuda_decode_fails=True)
    engine = make_stt("local:small", Settings(), Secrets())
    assert asyncio.run(engine.transcribe(PCM, 16000)) == "open the browser"
    assert [c["device"] for c in created] == ["cuda", "cpu"]
    assert engine.device == "cpu"


def test_local_resamples_other_rates(monkeypatch):
    created = fake_faster_whisper(monkeypatch)
    engine = make_stt("local:small", Settings(), Secrets())
    asyncio.run(engine.transcribe(tone(1.0, rate=48000), 48000))
    assert abs(created[0]["model"].calls[0]["n"] - 16000) <= 2


def test_local_missing_addon_is_explained(monkeypatch):
    monkeypatch.setattr(stt, "local_available", lambda: False)
    assert make_stt("local:small", Settings(), Secrets()) is None
    # Installed when the engine was made, gone (or broken) when it is used:
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    engine = stt.LocalWhisper("small")
    with pytest.raises(ProviderError) as err:
        asyncio.run(engine.transcribe(PCM, 16000))
    assert "not installed" in str(err.value) and "pip install voxling[local-voice]" in err.value.hint


def test_faster_whisper_is_really_optional():
    import importlib.util

    if importlib.util.find_spec("faster_whisper") is None:
        assert stt.local_available() is False
        assert make_stt("local:small", Settings(), Secrets()) is None


# --------------------------------------------------------------------------- shared client


def test_one_shared_client_per_base_url():
    async def same_loop():
        a = stt._client("https://one.example/v1")
        b = stt._client("https://one.example/v1")
        c = stt._client("https://two.example/v1")
        await stt.aclose()
        return a, b, c

    a, b, c = asyncio.run(same_loop())
    assert a is b and a is not c
    assert a.is_closed and c.is_closed
    assert a.timeout.connect and a.timeout.read  # never waits forever

    async def other_loop():
        client = stt._client("https://one.example/v1")
        await stt.aclose()
        return client

    assert asyncio.run(other_loop()) is not a  # a client never outlives its event loop


def test_warm_never_raises():
    rec = Recorder(httpx.ConnectError("offline"))
    engine = make_stt("openai:", Settings(), Secrets(openai=KEY), transport=rec.transport)
    asyncio.run(engine.warm())
    engine = make_stt("gemini:", Settings(), Secrets(gemini=KEY), transport=Recorder().transport)
    asyncio.run(engine.warm())


def test_pcm_to_wav_roundtrip():
    import io
    import wave

    with wave.open(io.BytesIO(stt.pcm_to_wav(PCM, 16000))) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert w.readframes(w.getnframes()) == PCM
