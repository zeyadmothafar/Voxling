"""OpenAI Realtime backend against a scripted fake service (no network, no key, no devices).

Most tests drive the backend through an in-memory socket (``FakeService``); a few use a real
local WebSocket server to prove the handshake (address, headers, refused statuses) and that the
key never leaks. The last test lets ``LiveSession`` drive the backend end to end.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import logging
import math
import time
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any, Awaitable

import numpy as np
import pytest

websockets = pytest.importorskip("websockets")
from websockets.asyncio.client import connect as ws_connect  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402
from websockets.exceptions import ConnectionClosed, ConnectionClosedError, ConnectionClosedOK  # noqa: E402
from websockets.frames import Close  # noqa: E402

from voxling.brain.live import openai_realtime as oai  # noqa: E402
from voxling.brain.live.base import GEMINI_LIVE_PRICES, LiveBackend, LiveEvent, LiveUsage, ToolSpec  # noqa: E402
from voxling.brain.live.openai_realtime import (  # noqa: E402
    DEFAULT_MODEL,
    DEFAULT_URL,
    MINI_MODEL,
    MODELS,
    PRICES,
    REALTIME_VOICES,
    OpenAIRealtimeBackend,
    Resampler,
    error_for_close,
    error_for_event,
    error_for_status,
    live_url,
    make_openai_live_backend,
    transcription_usage,
    usage_from,
)
from voxling.core.types import ProviderError  # noqa: E402

KEY = "sk-proj-FAKE-openai-live-key-9x8y7z-DO-NOT-LEAK"
QUIET_LOG = logging.getLogger("tests.live.openai.wire")
QUIET_LOG.disabled = True

TOOLS = [
    ToolSpec("act", "Do one thing on screen.", {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {"command": {"type": "string"}, "note": {"type": ["string", "null"]}},
        "required": ["command"],
        "additionalProperties": False,
    }),
    ToolSpec("look", "Look at the screen again.", {"type": "object"}, blocking=False),
]


def pcm16(n: int, value: int = 1000) -> bytes:
    return np.full(n, value, dtype="<i2").tobytes()


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 8))


@pytest.fixture(autouse=True)
def _fast(monkeypatch, tmp_path):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(OpenAIRealtimeBackend, "BACKOFF", (0.01,))
    monkeypatch.setattr(OpenAIRealtimeBackend, "CONNECT_TIMEOUT", 2.0)


async def until(cond, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


# --------------------------------------------------------------------------- the in-memory fake service


class _Closed:
    def __init__(self, code: int | None, reason: str = "") -> None:
        self.code, self.reason = code, reason


class Refused(Exception):
    """What websockets raises for a refused handshake: ``.response.status_code`` and ``.body``."""

    def __init__(self, status: int, body: bytes = b"") -> None:
        super().__init__(f"HTTP {status}")
        self.response = SimpleNamespace(status_code=status, body=body)


class FakeSocket:
    def __init__(self, service: "FakeService") -> None:
        self.service = service
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def recv(self) -> str:
        item = await self.inbox.get()
        if isinstance(item, _Closed):
            self.inbox.put_nowait(item)  # it stays closed
            rcvd = Close(item.code, item.reason) if item.code else None
            raise (ConnectionClosedOK if item.code == 1000 else ConnectionClosedError)(rcvd, None)
        return item if isinstance(item, str) else json.dumps(item)

    async def send(self, text: str) -> None:
        if self.closed:
            raise ConnectionClosedOK(None, None)
        msg = json.loads(text)
        self.sent.append(msg)
        self.service.reply(self, msg)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(_Closed(1000))

    def push(self, *msgs: Any) -> None:
        for m in msgs:
            self.inbox.put_nowait(m)

    def drop(self, code: int | None = 1011, reason: str = "") -> None:
        self.inbox.put_nowait(_Closed(code, reason))

    def types(self, *, audio: bool = False) -> list[str]:
        return [m["type"] for m in self.sent if audio or m["type"] != "input_audio_buffer.append"]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m["type"] == kind]

    def items(self) -> list[dict[str, Any]]:
        return [m["item"] for m in self.of("conversation.item.create")]


class FakeService:
    def __init__(self, *, refuse: dict[int, tuple[int, bytes]] | None = None,
                 setup_errors: list[dict] | None = None, expires_in: float | None = 3600.0) -> None:
        self.refuse = refuse or {}
        self.setup_errors = list(setup_errors or [])
        self.expires_in = expires_in
        self.attempts = 0
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.sockets: list[FakeSocket] = []
        self.gate: asyncio.Event | None = None  # a new connection waits for it

    async def connect(self, url: str, **kw: Any) -> FakeSocket:
        if self.gate is not None:
            await self.gate.wait()
        i = self.attempts
        self.attempts += 1
        self.urls.append(url)
        self.headers.append(dict(kw.get("additional_headers") or {}))
        if i in self.refuse:
            raise Refused(*self.refuse[i])
        ws = FakeSocket(self)
        self.sockets.append(ws)
        session: dict[str, Any] = {"id": f"sess_{i}", "type": "realtime"}
        if self.expires_in is not None:
            session["expires_at"] = int(time.time() + self.expires_in)
        ws.push({"type": "session.created", "session": session})
        return ws

    def reply(self, ws: FakeSocket, msg: dict[str, Any]) -> None:
        if msg["type"] == "session.update":
            if self.setup_errors:
                error = dict(self.setup_errors.pop(0))
                error.setdefault("event_id", msg.get("event_id"))
                ws.push({"type": "error", "error": error})
            else:
                ws.push({"type": "session.updated", "session": msg["session"]})

    @property
    def ws(self) -> FakeSocket:
        return self.sockets[-1]


def backend(service: FakeService, **kw: Any) -> OpenAIRealtimeBackend:
    kw.setdefault("api_key", KEY)
    return OpenAIRealtimeBackend(connect=service.connect, **kw)


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class Recorder:
    """Pulls events from the backend in the background."""

    def __init__(self, be: OpenAIRealtimeBackend) -> None:
        self.events: list[LiveEvent] = []
        self.task = asyncio.ensure_future(self._pull(be))

    async def _pull(self, be: OpenAIRealtimeBackend) -> None:
        async for ev in be.events():
            self.events.append(ev)

    def kinds(self, *, skip: tuple[str, ...] = ("usage",)) -> list[str]:
        return [e.kind for e in self.events if e.kind not in skip]

    def of(self, kind: str) -> list[LiveEvent]:
        return [e for e in self.events if e.kind == kind]

    async def wait(self, cond, timeout: float = 3.0) -> None:
        await until(lambda: cond(self), timeout)


def response(rid: str, *msgs: dict[str, Any], status: str = "completed", usage: dict | None = None,
             error: dict | None = None) -> list[dict[str, Any]]:
    done: dict[str, Any] = {"id": rid, "status": status, "output": []}
    if usage is not None:
        done["usage"] = usage
    if error is not None:
        done["status_details"] = {"type": "failed", "error": error}
    out: list[dict[str, Any]] = [{"type": "response.created", "response": {"id": rid, "status": "in_progress"}}]
    out.extend({**m, "response_id": rid} for m in msgs)
    out.append({"type": "response.done", "response": done})
    return out


def audio_delta(item: str, ms: int = 100) -> dict[str, Any]:
    pcm = pcm16(24 * ms, 500)
    return {"type": "response.output_audio.delta", "item_id": item, "content_index": 0,
            "delta": base64.b64encode(pcm).decode("ascii")}


def said(text: str, item: str = "it_a") -> dict[str, Any]:
    return {"type": "response.output_audio_transcript.delta", "item_id": item, "delta": text}


def call(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"type": "response.function_call_arguments.done", "call_id": call_id, "name": name,
            "item_id": f"fc_{call_id}", "arguments": json.dumps(args)}


# --------------------------------------------------------------------------- module surface


def test_protocol_shape_and_exports():
    be = OpenAIRealtimeBackend(api_key=KEY)
    assert isinstance(be, LiveBackend)
    assert be.name == "openai-realtime:gpt-realtime-2.1"
    assert be.max_fps == 1.0
    assert MODELS == (DEFAULT_MODEL, MINI_MODEL) == ("gpt-realtime-2.1", "gpt-realtime-2.1-mini")
    names = [n for n, _ in REALTIME_VOICES]
    assert names[:2] == ["marin", "cedar"]
    assert set(names) == {"marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"}
    assert all(isinstance(c, str) and c and " " not in c for _, c in REALTIME_VOICES)
    assert be.voice == "marin"
    assert callable(be.send_context) and callable(be.write_context)
    assert oai.log.name == "voxling.live.openai"


def test_live_url():
    assert live_url("") == DEFAULT_URL == "wss://api.openai.com/v1/realtime"
    assert live_url("https://api.openai.com/v1") == "wss://api.openai.com/v1/realtime"
    assert live_url("https://proxy.example.com/openai/v1/") == "wss://proxy.example.com/openai/v1/realtime"
    assert live_url("wss://proxy.example.com/v1/realtime") == "wss://proxy.example.com/v1/realtime"
    assert live_url("wss://proxy.example.com") == "wss://proxy.example.com/v1/realtime"
    assert live_url("http://localhost:8080/v1") == "ws://localhost:8080/v1/realtime"
    assert live_url("ws://127.0.0.1:9000") == "ws://127.0.0.1:9000/v1/realtime"
    for bad in ("http://192.0.2.10/v1", "ws://proxy.example.com/v1", "ftp://x", "not an address",
                "https://user:pw@proxy.example.com/v1"):
        with pytest.raises(ProviderError):
            live_url(bad)


def test_session_update_shape():
    async def main() -> tuple[FakeService, OpenAIRealtimeBackend]:
        svc = FakeService()
        be = backend(svc, voice="cedar", language="de-DE")
        await be.connect("You are Voxling.", TOOLS)
        await be.close()
        return svc, be

    svc, be = run(main())
    assert svc.urls == ["wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"]
    assert svc.headers == [{"Authorization": f"Bearer {KEY}"}]
    assert KEY not in svc.urls[0]
    update = svc.ws.of("session.update")[0]
    session = update["session"]
    assert session == {
        "type": "realtime",
        "instructions": "You are Voxling.",
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "transcription": {"model": "gpt-realtime-whisper", "language": "de"},
                "turn_detection": {"type": "semantic_vad", "eagerness": "auto",
                                   "create_response": False, "interrupt_response": True},
                "noise_reduction": {"type": "far_field"},
            },
            "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "cedar"},
        },
        "tools": [
            {"type": "function", "name": "act", "description": "Do one thing on screen.",
             "parameters": {"type": "object",
                            "properties": {"command": {"type": "string"}, "note": {"type": ["string", "null"]}},
                            "required": ["command"], "additionalProperties": False}},
            {"type": "function", "name": "look", "description": "Look at the screen again.",
             "parameters": {"type": "object", "properties": {}}},
        ],
        "tool_choice": "auto",
        "truncation": {"type": "retention_ratio", "retention_ratio": 0.5,
                       "token_limits": {"post_instructions": 40000}},
    }
    assert svc.ws.types()[0] == "session.update"  # nothing goes out before the session is set up


def test_server_vad_and_reasoning_options():
    be = OpenAIRealtimeBackend(api_key=KEY, turn_detection="server_vad", vad_threshold=0.75, silence_ms=800,
                               reasoning_effort="LOW", noise_reduction="none", voice="Puck")
    cfg = be.session_config()
    assert cfg["audio"]["input"]["turn_detection"] == {
        "type": "server_vad", "threshold": 0.75, "prefix_padding_ms": 300, "silence_duration_ms": 800,
        "create_response": False, "interrupt_response": True}
    assert "noise_reduction" not in cfg["audio"]["input"]
    assert "language" not in cfg["audio"]["input"]["transcription"]
    assert cfg["reasoning"] == {"effort": "low"}
    assert cfg["audio"]["output"]["voice"] == "marin"  # a Gemini voice name falls back to the default


def test_connect_twice_is_refused_and_setup_refusal_is_an_error():
    async def main() -> None:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        with pytest.raises(ProviderError):
            await be.connect("", [])
        await be.close()

        svc2 = FakeService(setup_errors=[{"type": "invalid_request_error", "code": "invalid_value",
                                          "message": "Invalid value for voice", "param": "session.audio.output.voice"}])
        with pytest.raises(ProviderError) as err:
            await backend(svc2).connect("", [])
        assert str(err.value) == "OpenAI did not accept the conversation settings."
        assert err.value.kind == "invalid"

    run(main())


def test_a_refused_transcription_model_falls_back_to_the_next():
    async def main() -> FakeService:
        svc = FakeService(setup_errors=[{"type": "invalid_request_error", "code": "invalid_value",
                                         "message": "Unsupported model",
                                         "param": "session.audio.input.transcription.model"}])
        be = backend(svc)
        await be.connect("", [])
        assert be.transcribe_model == "gpt-4o-mini-transcribe"
        await be.close()
        return svc

    svc = run(main())
    updates = svc.ws.of("session.update")
    assert [u["session"]["audio"]["input"]["transcription"]["model"] for u in updates] == [
        "gpt-realtime-whisper", "gpt-4o-mini-transcribe"]


# --------------------------------------------------------------------------- audio


def test_resampler_is_exact_over_any_chunking_and_click_free():
    t = np.arange(16000 * 2)
    signal = (8000 * np.sin(2 * math.pi * 440 * t / 16000)).astype("<i2").tobytes()
    whole = Resampler(16000, 24000).process(signal)
    r = Resampler(16000, 24000)
    pieces, i = [], 0
    for size in [1280, 1, 639, 2000, 7, 1280 * 3] * 40:
        pieces.append(r.process(signal[i:i + size]))
        i += size
        if i >= len(signal):
            break
    pieces.append(r.process(signal[i:]))
    chunked = b"".join(pieces)
    assert chunked == whole  # chunk edges change nothing: no clicks, no drift
    n_in = len(signal) // 2
    assert len(whole) // 2 == (n_in - 1) * 3 // 2 + 1  # three out for every two in (the last waits for a neighbour)
    y = np.frombuffer(whole, dtype="<i2").astype(float)
    expect = 8000 * np.sin(2 * math.pi * 440 * np.arange(len(y)) / 24000)
    assert np.max(np.abs(y - expect)) < 120  # the same tone at the new rate
    flat = np.frombuffer(Resampler().process(pcm16(640, -1234)), dtype="<i2")
    assert set(flat.tolist()) == {-1234}
    assert Resampler(24000, 24000).process(b"\x01\x02") == b"\x01\x02"


def test_audio_is_resampled_appended_and_bounded():
    async def main() -> tuple[FakeService, int]:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        chunk = pcm16(640)  # 40 ms at 16 kHz
        for _ in range(10):
            await be.send_audio(chunk)
            await asyncio.sleep(0)
        await until(lambda: len(svc.ws.of("input_audio_buffer.append")) == 10)
        await be.send_audio_end()  # nothing to send: the service's VAD ends the turn
        await be.send_audio(b"")
        await asyncio.sleep(0.02)
        n = len(svc.ws.of("input_audio_buffer.append"))
        await be.close()
        return svc, n

    svc, n = run(main())
    appends = svc.ws.of("input_audio_buffer.append")
    assert n == 10
    assert all(set(a) == {"type", "audio"} for a in appends)
    pcm = b"".join(base64.b64decode(a["audio"]) for a in appends)
    assert abs(len(pcm) // 2 - 6400 * 3 // 2) <= 1
    assert set(np.frombuffer(pcm, dtype="<i2").tolist()) == {1000}
    assert svc.ws.types() == ["session.update"]  # no commit, no response for plain audio


class StuckSocket(FakeSocket):
    """A socket whose sends never finish: the audio queue must stay bounded."""

    async def send(self, text: str) -> None:
        msg = json.loads(text)
        if msg["type"] == "session.update":
            await super().send(text)
            return
        await asyncio.Event().wait()


def test_audio_backlog_is_bounded_and_keeps_the_newest():
    async def main() -> None:
        svc = FakeService()

        async def connect(url, **kw):
            ws = StuckSocket(svc)
            svc.sockets.append(ws)
            ws.push({"type": "session.created", "session": {}})
            return ws

        be = OpenAIRealtimeBackend(api_key=KEY, connect=connect)
        await be.connect("", [])
        for i in range(100):  # 40 ms each: 4 s
            await be.send_audio(pcm16(640, i))
        queued = [m for m in be._out if m.kind == "audio"]
        assert be.AUDIO_BACKLOG_BYTES / 2 < sum(m.size for m in queued) <= be.AUDIO_BACKLOG_BYTES + 1920
        last = json.loads(queued[-1].text)["audio"]
        assert set(np.frombuffer(base64.b64decode(last), dtype="<i2").tolist()) <= {98, 99}
        await be.close()

    run(main())


# --------------------------------------------------------------------------- text, context, pictures


def test_typed_text_becomes_a_user_item_and_a_response():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        await be.send_text("open the report")
        await until(lambda: "response.create" in svc.ws.types())
        await be.close()
        return svc

    svc = run(main())
    assert svc.ws.types() == ["session.update", "conversation.item.create", "response.create"]
    assert svc.ws.items() == [{"type": "message", "role": "user",
                               "content": [{"type": "input_text", "text": "open the report"}]}]


def test_text_typed_while_a_response_runs_waits_for_it():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push(response("r1", said("Hello"))[0])  # response.created only
        await until(lambda: be._response_active)
        await be.send_text("and the slides")
        await asyncio.sleep(0.05)
        assert svc.ws.types().count("response.create") == 0
        svc.ws.push(*response("r1", said("Hello"))[1:])
        await until(lambda: "response.create" in svc.ws.types())
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await be.close()
        return svc

    svc = run(main())
    assert svc.ws.types() == ["session.update", "conversation.item.create", "response.create"]


def test_context_is_a_quiet_user_item_held_during_a_turn():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        assert await be.write_context("[screen] Notepad") is True
        assert svc.ws.items()[-1]["content"][0]["text"] == "[screen] Notepad"
        svc.ws.push(response("r1")[0])
        await until(lambda: be._response_active)
        await be.send_context("[screen] old")
        await be.send_context("[screen] Word")  # replaces the one still waiting
        await asyncio.sleep(0.05)
        assert len(svc.ws.items()) == 1
        svc.ws.push(response("r1")[-1])
        await until(lambda: len(svc.ws.items()) == 2)
        await be.close()
        return svc

    svc = run(main())
    assert [i["content"][0]["text"] for i in svc.ws.items()] == ["[screen] Notepad", "[screen] Word"]
    assert "response.create" not in svc.ws.types()  # context never starts a turn


def test_frames_are_throttled_flushed_before_a_response_and_old_ones_deleted():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        clock = Clock()
        be._clock = clock
        await be.connect("", [])

        def images() -> list[dict]:
            return [i for i in svc.ws.items() if i["content"][0]["type"] == "input_image"]

        await be.send_frame(b"jpeg-1")
        await until(lambda: len(images()) == 1)
        first = images()[0]
        assert first["role"] == "user" and first["id"].startswith("vkimg_")
        assert first["content"][0]["image_url"] == "data:image/jpeg;base64," + base64.b64encode(b"jpeg-1").decode()
        clock.t += 1.0
        await be.send_frame(b"jpeg-2")  # too soon: waits
        clock.t += 1.0
        await be.send_frame(b"jpeg-3")  # replaces jpeg-2
        await asyncio.sleep(0.03)
        assert len(images()) == 1
        await be.send_text("what is this?")  # a response: the newest picture goes first
        await until(lambda: "response.create" in svc.ws.types())
        tail = svc.ws.sent[-3:]
        assert [m["type"] for m in tail] == ["conversation.item.create"] * 2 + ["response.create"]
        assert tail[0]["item"]["content"][0]["type"] == "input_text"
        assert tail[1]["item"]["content"][0]["image_url"].endswith(base64.b64encode(b"jpeg-3").decode())
        svc.ws.push(*response("r1"))
        await until(lambda: not be._response_active and be._response_requested_at is None)
        # periodic pictures: at most one per interval
        for n in range(4, 12):
            clock.t += be.FRAME_INTERVAL_S
            await be.send_frame(f"jpeg-{n}".encode())
            await until(lambda: not [m for m in be._out if m.kind == "frame"])  # sent before the next
        await until(lambda: len(images()) == 10)
        await asyncio.sleep(0.03)
        await be.close()
        return svc

    svc = run(main())
    ids = [i["id"] for i in svc.ws.items() if i["content"][0]["type"] == "input_image"]
    deleted = [m["item_id"] for m in svc.ws.of("conversation.item.delete")]
    # six in the conversation -> the oldest three go; later six again -> three more
    assert deleted == ids[:3] + ids[3:6]
    assert len(set(ids) - set(deleted)) <= OpenAIRealtimeBackend.IMAGES_MAX


# --------------------------------------------------------------------------- turns, transcripts, tools


def test_a_spoken_turn_transcripts_audio_and_turn_complete():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push(
            {"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": 10},
            {"type": "conversation.item.input_audio_transcription.delta", "item_id": "u1", "delta": "Open "},
            {"type": "input_audio_buffer.speech_stopped", "item_id": "u1", "audio_end_ms": 900},
            {"type": "input_audio_buffer.committed", "item_id": "u1"},
            {"type": "conversation.item.input_audio_transcription.delta", "item_id": "u1", "delta": "the file"},
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
             "content_index": 0, "transcript": "Open the file.",
             "usage": {"type": "duration", "seconds": 60}},
        )
        await until(lambda: "response.create" in svc.ws.types())
        svc.ws.push(*response("r1", audio_delta("a1"), said("Opening ", "a1"), said("it.", "a1"),
                              usage={"total_tokens": 300, "input_tokens": 200, "output_tokens": 100,
                                     "input_token_details": {"text_tokens": 50, "audio_tokens": 150,
                                                             "image_tokens": 0, "cached_tokens": 40,
                                                             "cached_tokens_details": {"text_tokens": 40,
                                                                                       "audio_tokens": 0,
                                                                                       "image_tokens": 0}},
                                     "output_token_details": {"text_tokens": 20, "audio_tokens": 80}}))
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await be.close()
        await rec.task
        return svc, rec

    svc, rec = run(main())
    ev = [(e.kind, e.text, e.final, e.active) for e in rec.events if e.kind not in ("usage", "audio")]
    assert ev == [
        ("ready", "", False, False),
        ("activity", "", False, True),
        ("transcript_in", "Open ", False, False),
        ("activity", "", False, False),
        ("transcript_in", "the file", False, False),
        ("transcript_in", ".", False, False),
        ("transcript_in", "", True, False),
        ("transcript_out", "Opening ", False, False),
        ("transcript_out", "it.", False, False),
        ("transcript_out", "", True, False),
        ("turn_complete", "", False, False),
        ("closed", "", False, False),
    ]
    assert [e.audio for e in rec.of("audio")] == [pcm16(2400, 500)]
    usages = [e.usage for e in rec.of("usage")]
    assert usages[0] == LiveUsage(extra_usd=pytest.approx(0.017))  # a minute of speech recognition
    assert usages[1] == LiveUsage(in_text=10, in_audio=150, cached_text=40, out_text=20, out_audio=80)
    assert usages[1].prices == PRICES[DEFAULT_MODEL]


def test_the_answer_waits_for_the_users_words_then_goes_on_without_them():
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        be.TRANSCRIPT_WAIT_S = 0.15
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push({"type": "input_audio_buffer.committed", "item_id": "u1"})
        await until(lambda: "response.create" in svc.ws.types())
        svc.ws.push(response("r1")[0], audio_delta("a1"), said("Sure.", "a1"))
        await asyncio.sleep(0.05)
        assert "audio" not in rec.kinds()  # held: the user's words are on their way
        svc.ws.push({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                     "transcript": "Hi there"})
        await rec.wait(lambda r: "transcript_out" in r.kinds())
        # the next turn: no words come at all, the answer goes out after the wait
        svc.ws.push(response("r1")[-1], {"type": "input_audio_buffer.committed", "item_id": "u2"})
        await until(lambda: svc.ws.types().count("response.create") == 2)
        svc.ws.push(*response("r2", audio_delta("a2")))
        await rec.wait(lambda r: r.kinds().count("turn_complete") == 2)
        await be.close()
        return rec

    rec = run(main())
    assert rec.kinds() == ["ready", "transcript_in", "transcript_in", "audio", "transcript_out",
                           "transcript_out", "turn_complete", "audio", "turn_complete", "closed"]
    assert rec.events[1].text == "Hi there" and rec.events[2].final


def test_tool_call_result_and_follow_up_response():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        await be.send_text("open notepad")
        await until(lambda: "response.create" in svc.ws.types())
        created, *rest = response("r1", call("c1", "act", {"command": "open notepad"}),
                                  call("c2", "look", {}))
        svc.ws.push(created, *rest[:2])  # both calls, the response still running
        await rec.wait(lambda r: len(r.of("tool_call")) == 2)
        await be.send_tool_result("c1", "act", {"ok": True, "done": "opened"})
        await be.send_tool_result("c2", "look", {"ok": True})
        await asyncio.sleep(0.05)
        assert svc.ws.types().count("response.create") == 1  # not while r1 runs
        svc.ws.push(rest[-1])  # r1 done
        await until(lambda: svc.ws.types().count("response.create") == 2)
        svc.ws.push(*response("r2", said("Notepad is open.")))
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await be.close()
        return svc, rec

    svc, rec = run(main())
    calls = rec.of("tool_call")
    assert [(c.call_id, c.name, c.args) for c in calls] == [("c1", "act", {"command": "open notepad"}),
                                                           ("c2", "look", {})]
    outputs = [i for i in svc.ws.items() if i["type"] == "function_call_output"]
    assert outputs == [{"type": "function_call_output", "call_id": "c1", "output": '{"ok":true,"done":"opened"}'},
                       {"type": "function_call_output", "call_id": "c2", "output": '{"ok":true}'}]
    assert svc.ws.types()[-1] == "response.create"
    assert rec.kinds().count("turn_complete") == 1  # not after the response that only called tools


def test_the_model_waits_until_every_call_is_answered_and_quiet_results_start_nothing():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        svc.ws.push(*response("r1", call("c1", "act", {"command": "a"}), call("c2", "act", {"command": "b"})))
        await rec.wait(lambda r: len(r.of("tool_call")) == 2)
        await until(lambda: not be._response_active)
        await be.send_tool_result("c1", "act", {"ok": True})
        await asyncio.sleep(0.03)
        assert "response.create" not in svc.ws.types()  # c2 is still running
        await be.send_tool_result("c2", "act", {"ok": True}, quiet=True)
        await asyncio.sleep(0.03)
        assert svc.ws.types().count("response.create") == 1  # c1 was not quiet
        svc.ws.push(*response("r2", call("c3", "look", {})))
        await rec.wait(lambda r: len(r.of("tool_call")) == 3)
        await until(lambda: not be._response_active)
        await be.send_tool_result("c3", "look", {"ok": True}, quiet=True)
        await asyncio.sleep(0.03)
        assert svc.ws.types().count("response.create") == 1
        # the same call reported twice (arguments.done and output_item.done) runs once
        svc.ws.push({"type": "response.output_item.done", "response_id": "r2",
                     "item": {"type": "function_call", "call_id": "c3", "name": "look", "arguments": "{}"}})
        await asyncio.sleep(0.03)
        assert len(rec.of("tool_call")) == 3
        await be.close()
        return svc

    run(main())


def test_barge_in_stops_playback_and_cuts_the_answer_where_the_user_stopped_hearing():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        clock = Clock()
        be._clock = clock
        rec = Recorder(be)
        await be.connect("", [])
        await be.send_text("tell me a story")
        await until(lambda: "response.create" in svc.ws.types())
        created, *_ = response("r1")
        svc.ws.push(created, *({**m, "response_id": "r1"} for m in (
            audio_delta("a1", 1000), audio_delta("a1", 1000), said("Once upon ", "a1"))))
        await rec.wait(lambda r: len(r.of("audio")) == 2 and "transcript_out" in r.kinds())
        clock.t += 0.75  # the user has heard 750 ms of the 2 s queued
        svc.ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u2", "audio_start_ms": 5000})
        await rec.wait(lambda r: "interrupted" in r.kinds())
        # late pieces of the answer the user talked over are dropped
        svc.ws.push({**audio_delta("a1"), "response_id": "r1"}, {**said("a time", "a1"), "response_id": "r1"})
        svc.ws.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled",
                                                           "status_details": {"type": "cancelled",
                                                                              "reason": "turn_detected"}}})
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await until(lambda: svc.ws.of("conversation.item.truncate"))
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert svc.ws.of("conversation.item.truncate")[0] | {"event_id": ""} == {
        "type": "conversation.item.truncate", "event_id": "", "item_id": "a1", "content_index": 0,
        "audio_end_ms": 750}
    kinds = rec.kinds()
    assert kinds == ["ready", "audio", "audio", "transcript_out", "transcript_out", "interrupted", "activity",
                     "turn_complete", "closed"]
    assert rec.of("transcript_out")[-1].final
    assert len(rec.of("audio")) == 2


def test_speech_after_playback_ended_is_not_an_interruption():
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        clock = Clock()
        be._clock = clock
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push(*response("r1", audio_delta("a1", 500), said("Done.", "a1")))
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        clock.t += 2.0  # it finished playing
        svc.ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u2"})
        await rec.wait(lambda r: "activity" in r.kinds())
        await be.close()
        assert not svc.ws.of("conversation.item.truncate")
        return rec

    rec = run(main())
    assert "interrupted" not in rec.kinds()


def test_talking_over_an_answer_that_was_still_held_back_drops_it_and_cuts_it_to_nothing():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        be.TRANSCRIPT_WAIT_S = 1.0
        rec = Recorder(be)
        await be.connect("", TOOLS)
        svc.ws.push({"type": "input_audio_buffer.committed", "item_id": "u1"})
        await until(lambda: "response.create" in svc.ws.types())
        svc.ws.push(response("r1")[0], audio_delta("a1"), said("Sure", "a1"), call("c1", "look", {}))
        await asyncio.sleep(0.05)
        svc.ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u2"})
        await rec.wait(lambda r: "activity" in r.kinds())
        await until(lambda: svc.ws.of("conversation.item.truncate"))
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert rec.kinds() == ["ready", "tool_call", "activity", "closed"]  # the call stands; the words never play
    cut = svc.ws.of("conversation.item.truncate")
    assert [(c["item_id"], c["audio_end_ms"]) for c in cut] == [("a1", 0)]


# --------------------------------------------------------------------------- usage and cost


def test_usage_and_cost_per_engine():
    usage = usage_from({
        "total_tokens": 1_600_000, "input_tokens": 1_200_000, "output_tokens": 400_000,
        "input_token_details": {"text_tokens": 300_000, "audio_tokens": 800_000, "image_tokens": 100_000,
                                "cached_tokens": 600_000,
                                "cached_tokens_details": {"text_tokens": 100_000, "audio_tokens": 500_000,
                                                          "image_tokens": 0}},
        "output_token_details": {"text_tokens": 100_000, "audio_tokens": 300_000},
    }, PRICES[DEFAULT_MODEL])
    assert usage == LiveUsage(in_text=200_000, in_audio=300_000, in_image=100_000, cached_text=100_000,
                              cached_audio=500_000, out_text=100_000, out_audio=300_000)
    want = (0.2 * 4 + 0.3 * 32 + 0.1 * 5 + 0.1 * 0.40 + 0.5 * 0.40 + 0.1 * 24 + 0.3 * 64)
    assert usage.cost_usd() == pytest.approx(want)
    mini = usage_from({"input_tokens": 1_000_000, "output_tokens": 1_000_000}, PRICES[MINI_MODEL])
    assert mini == LiveUsage(in_audio=1_000_000, out_audio=1_000_000)  # no details: booked as audio
    assert mini.cost_usd() == pytest.approx(10 + 20)
    assert usage_from(None) == LiveUsage()
    assert oai.prices_for("gpt-realtime-2.1-mini-2026-12-01") == PRICES[MINI_MODEL]
    assert oai.prices_for("gpt-realtime-next") == PRICES[DEFAULT_MODEL]

    # The session's running total is a plain LiveUsage: it takes the engine's prices from the first report.
    total = LiveUsage()
    total.add(mini)
    total.add(LiveUsage(extra_usd=0.5))
    assert total.prices == PRICES[MINI_MODEL] and total.cost_usd() == pytest.approx(30.5)
    # Gemini's numbers are unchanged.
    gemini = LiveUsage()
    gemini.add(LiveUsage(in_audio=1_000_000, out_audio=1_000_000, in_text=1_000_000))
    assert gemini.prices is None and gemini.cost_usd() == pytest.approx(3.0 + 12.0 + 0.75)
    assert GEMINI_LIVE_PRICES.in_audio == 3.0

    assert transcription_usage({"type": "duration", "seconds": 30}, "gpt-realtime-whisper").extra_usd == \
        pytest.approx(0.0085)
    tok = transcription_usage({"type": "tokens", "input_tokens": 1000, "output_tokens": 100,
                               "input_token_details": {"audio_tokens": 1000, "text_tokens": 0}},
                              "gpt-4o-mini-transcribe")
    assert tok.extra_usd == pytest.approx((1000 * 3.0 + 100 * 5.0) / 1e6)
    assert transcription_usage(None, "whisper-1") is None


def test_backend_keeps_a_running_total():
    async def main() -> OpenAIRealtimeBackend:
        svc = FakeService()
        be = backend(svc, model=MINI_MODEL)
        rec = Recorder(be)
        await be.connect("", [])
        for rid in ("r1", "r2"):
            svc.ws.push(*response(rid, usage={"input_tokens": 100, "output_tokens": 50}))
        await rec.wait(lambda r: len(r.of("usage")) == 2)
        await be.close()
        return be

    be = run(main())
    assert be.usage == LiveUsage(in_audio=200, out_audio=100)
    assert be.usage.prices == PRICES[MINI_MODEL]
    assert be.name == "openai-realtime:gpt-realtime-2.1-mini"


# --------------------------------------------------------------------------- errors


API_KEY_BODY = json.dumps({"error": {"type": "invalid_request_error", "code": "invalid_api_key",
                                     "message": "Incorrect API key provided."}})
QUOTA_BODY = json.dumps({"error": {"type": "insufficient_quota", "code": "insufficient_quota",
                                   "message": "You exceeded your current quota."}})


@pytest.mark.parametrize("status, body, kind, retryable, text", [
    (401, API_KEY_BODY, "auth", False, "OpenAI did not accept the key."),
    (403, "", "auth", False, "OpenAI did not accept the key."),
    (429, "{}", "quota", True, "You have used up your OpenAI quota for now."),
    (429, QUOTA_BODY, "quota", False, "Your OpenAI account is out of credit."),
    (404, "", "model", False, "Your OpenAI key cannot use this conversation model."),
    (400, "", "invalid", False, "OpenAI did not accept the conversation settings."),
    (500, "", "server", True, "OpenAI is having trouble right now."),
    (503, "", "server", True, "OpenAI is having trouble right now."),
    (418, "", "server", True, "OpenAI refused the connection (418)."),
])
def test_handshake_status_errors(status, body, kind, retryable, text):
    err = error_for_status(status, body.encode())
    assert (err.kind, err.retryable, str(err)) == (kind, retryable, text)
    assert err.hint

    async def main() -> None:
        svc = FakeService(refuse={0: (status, body.encode())})
        with pytest.raises(ProviderError) as info:
            await backend(svc).connect("", [])
        assert info.value.kind == kind and str(info.value) == text

    run(main())


@pytest.mark.parametrize("error, kind", [
    ({"type": "invalid_request_error", "code": "invalid_api_key", "message": "Incorrect API key provided"}, "auth"),
    ({"type": "authentication_error", "message": "bad"}, "auth"),
    ({"type": "insufficient_quota", "code": "insufficient_quota", "message": "quota"}, "quota"),
    ({"type": "rate_limit_error", "code": "rate_limit_exceeded", "message": "slow down"}, "quota"),
    ({"type": "invalid_request_error", "code": "session_expired",
      "message": "Your session hit the maximum duration of 60 minutes."}, "expired"),
    ({"type": "server_error", "message": "oops"}, "server"),
    ({"type": "invalid_request_error", "code": "conversation_already_has_active_response", "message": "busy"},
     "invalid"),
])
def test_error_events_map_to_kinds(error, kind):
    assert error_for_event(error).kind == kind


def test_close_codes():
    assert error_for_close(1000, "") is None
    assert error_for_close(1011, "internal").kind == "server"
    assert error_for_close(None).kind == "network"
    assert error_for_close(1006).kind == "network"
    assert error_for_close(1008, "Invalid API key").kind == "auth"
    assert error_for_close(1008, "policy").kind == "policy"
    assert error_for_close(1000, "session expired").kind == "expired"


@pytest.mark.parametrize("error, text, retryable", [
    ({"type": "invalid_request_error", "code": "invalid_api_key", "message": "Incorrect API key"},
     "OpenAI did not accept the key.", False),
    ({"type": "rate_limit_error", "code": "rate_limit_exceeded", "message": "Rate limit reached"},
     "You have used up your OpenAI quota for now.", True),
    ({"type": "insufficient_quota", "code": "insufficient_quota", "message": "No credit"},
     "Your OpenAI account is out of credit.", False),
])
def test_fatal_error_events_end_the_conversation(error, text, retryable):
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push({"type": "error", "event_id": "evt_1", "error": error})
        await rec.task
        assert be.state == "closed" and svc.ws.closed
        return rec

    rec = run(main())
    assert rec.kinds() == ["ready", "error", "closed"]
    err = rec.of("error")[0]
    assert (err.text, err.retryable) == (text, retryable) and err.hint


def test_failed_response_with_quota_error_ends_and_server_errors_and_bad_requests_do_not():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push({"type": "error", "error": {"type": "invalid_request_error", "code": "item_not_found",
                                                "message": "no such item", "event_id": "vk_delete_9"}})
        svc.ws.push({"type": "error", "error": {"type": "server_error", "message": "try again"}})
        await rec.wait(lambda r: "error" in r.kinds())
        assert be.state == "open"
        svc.ws.push(*response("r1", status="failed",
                              error={"type": "insufficient_quota", "code": "insufficient_quota", "message": "x"}))
        await rec.task
        return svc, rec

    svc, rec = run(main())
    assert rec.kinds() == ["ready", "error", "turn_complete", "error", "closed"]
    assert rec.of("error")[0].text == "OpenAI is having trouble right now." and rec.of("error")[0].retryable
    assert rec.of("error")[1].text == "Your OpenAI account is out of credit."


def test_a_failed_response_without_a_known_cause_is_reported_and_the_conversation_goes_on():
    async def main() -> tuple[OpenAIRealtimeBackend, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push(*response("r1", status="failed"))
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        assert be.state == "open"
        await be.close()
        return be, rec

    be, rec = run(main())
    assert rec.kinds() == ["ready", "error", "turn_complete", "closed"]
    assert rec.of("error")[0].retryable


def test_a_refused_response_create_is_asked_again_after_the_running_one():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        await be.send_text("hi")
        await until(lambda: "response.create" in svc.ws.types())
        rid = svc.ws.of("response.create")[0]["event_id"]
        svc.ws.push(response("r0")[0],  # a response the client did not see coming
                    {"type": "error", "error": {"type": "invalid_request_error", "event_id": rid,
                                                "code": "conversation_already_has_active_response",
                                                "message": "busy"}})
        await asyncio.sleep(0.05)
        assert svc.ws.types().count("response.create") == 1
        svc.ws.push(response("r0")[-1])
        await until(lambda: svc.ws.types().count("response.create") == 2)
        await be.close()
        return svc

    run(main())


# --------------------------------------------------------------------------- reconnecting


def test_a_drop_reconnects_with_the_same_setup_and_a_note_of_the_conversation():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("You are Voxling.", TOOLS)
        first = svc.ws
        first.push({"type": "input_audio_buffer.committed", "item_id": "u1"},
                   {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                    "transcript": "Open the budget"})
        await until(lambda: "response.create" in first.types())
        first.push(*response("r1", said("Opening the budget."), call("c1", "act", {"command": "open budget"})))
        await rec.wait(lambda r: "tool_call" in r.kinds())
        svc.gate = asyncio.Event()
        first.drop(1011, "Internal server error")
        await rec.wait(lambda r: "reconnecting" in r.kinds())
        await be.send_audio(pcm16(640))  # dropped while away
        await be.send_frame(b"jpeg")  # dropped while away
        await be.send_text("still there?")  # waits
        svc.gate.set()
        await rec.wait(lambda r: r.kinds().count("ready") == 2)
        await be.send_tool_result("c1", "act", {"ok": True})  # a call of the old session: a note
        second = svc.ws
        await until(lambda: "response.create" in second.types())
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert svc.attempts == 2
    first, second = svc.sockets
    assert second.of("session.update")[0]["session"] == first.of("session.update")[0]["session"]
    assert second.types() == ["session.update", "conversation.item.create", "conversation.item.create",
                              "conversation.item.create", "response.create"]
    texts = [i["content"][0]["text"] for i in second.items()]
    assert texts[0].startswith("[Voxling] The connection was renewed")
    assert "User: Open the budget\nVoxling: Opening the budget." in texts[0]
    assert texts[1] == "still there?"
    assert texts[2].startswith("[Voxling] The result of the act tool") and '{"ok":true}' in texts[2]
    assert not second.of("input_audio_buffer.append")
    assert rec.kinds()[:8] == ["ready", "transcript_in", "transcript_in", "transcript_out", "tool_call",
                               "transcript_out", "reconnecting", "ready"]


def test_session_expiry_renews_the_session():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push({"type": "error", "error": {"type": "invalid_request_error", "code": "session_expired",
                                                "message": "Your session hit the maximum duration of 60 minutes."}})
        await rec.wait(lambda r: r.kinds().count("ready") == 2)
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert svc.attempts == 2
    assert rec.kinds() == ["ready", "reconnecting", "ready", "closed"]


def test_the_session_is_renewed_between_turns_before_it_expires():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService(expires_in=600)
        be = backend(svc)
        clock = Clock()
        be._clock = clock
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push(response("r1")[0])
        await until(lambda: be._response_active)
        clock.t += 600 - oai.ROLLOVER_S + 1  # due, but a response is running
        svc.ws.push({"type": "rate_limits.updated", "rate_limits": [{"name": "tokens", "limit": 10, "remaining": 9,
                                                                     "reset_seconds": 1.0}]})
        await asyncio.sleep(0.05)
        assert svc.attempts == 1
        svc.ws.push(response("r1")[-1])
        await rec.wait(lambda r: r.kinds().count("ready") == 2, timeout=4.0)
        assert be.rate_limits["tokens"]["remaining"] == 9
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert svc.attempts == 2
    assert rec.kinds() == ["ready", "turn_complete", "reconnecting", "ready", "closed"]


def test_gives_up_after_five_failed_reconnects():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService(refuse={i: (503, b"busy") for i in range(1, 30)})
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.drop(None)
        await rec.task
        return svc, rec

    svc, rec = run(main())
    assert svc.attempts == 1 + 5
    assert rec.kinds() == ["ready", "reconnecting", "error", "closed"]
    err = rec.of("error")[0]
    assert err.text == "The connection to OpenAI was lost." and err.retryable and "internet" in err.hint


def test_a_reconnect_refused_for_the_key_ends_at_once():
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService(refuse={1: (401, API_KEY_BODY.encode())})
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.drop(1006)
        await rec.task
        return svc, rec

    svc, rec = run(main())
    assert svc.attempts == 2
    assert rec.kinds() == ["ready", "reconnecting", "error", "closed"]
    assert rec.of("error")[0].text == "OpenAI did not accept the key."


def test_a_normal_close_from_the_service_ends_quietly():
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.drop(1000)
        await rec.task
        return rec

    assert run(main()).kinds() == ["ready", "closed"]


# --------------------------------------------------------------------------- closing


def test_close_is_idempotent_and_events_end_once():
    async def main() -> list[LiveEvent]:
        svc = FakeService()
        be = backend(svc)
        await be.connect("", [])
        await be.close()
        await be.close()
        events = [ev async for ev in be.events()]
        again = [ev async for ev in be.events()]
        await be.send_audio(pcm16(640))
        await be.send_audio_end()
        await be.send_frame(b"jpeg")
        await be.send_text("late")
        await be.send_context("late")
        assert await be.write_context("late") is False
        await be.send_tool_result("c1", "act", {"ok": True})
        await be.close()
        assert again == [] and be.state == "closed" and svc.ws.closed
        assert svc.ws.types() == ["session.update"]
        return events

    assert [e.kind for e in run(main())] == ["ready", "closed"]


def test_close_before_connect_and_while_reconnecting():
    async def main() -> None:
        be = OpenAIRealtimeBackend(api_key=KEY)
        await be.close()
        assert [e.kind async for e in be.events()] == ["closed"]

        svc = FakeService(refuse={i: (503, b"") for i in range(1, 30)})
        be2 = backend(svc)
        be2.BACKOFF = (0.5,)
        await be2.connect("", [])
        svc.ws.drop(None)
        got = []
        async for ev in be2.events():
            got.append(ev.kind)
            if ev.kind == "reconnecting":
                await asyncio.sleep(0.05)
                await be2.close()
        assert got == ["ready", "reconnecting", "closed"]

    run(main())


def test_missing_key_on_connect():
    async def main() -> None:
        be = OpenAIRealtimeBackend(api_key="")
        with pytest.raises(ProviderError) as err:
            await be.connect("", [])
        assert str(err.value) == "No OpenAI key is saved."
        assert be.state == "closed"

    run(main())


# --------------------------------------------------------------------------- factory


class Secrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)


def test_factory_reads_settings_and_key():
    settings = SimpleNamespace(live_models={"openai": MINI_MODEL}, live_voice="cedar", language="de",
                               base_urls={"openai": "https://proxy.example.com/v1"}, live_noise_filter="standard")
    be = make_openai_live_backend(settings, Secrets({"openai": KEY}))
    assert isinstance(be, OpenAIRealtimeBackend)
    assert be.name == "openai-realtime:gpt-realtime-2.1-mini" and be.prices == PRICES[MINI_MODEL]
    assert be.voice == "cedar" and be.language == "de"
    assert be._url == "wss://proxy.example.com/v1/realtime"
    assert be.session_config()["audio"]["input"]["turn_detection"]["type"] == "semantic_vad"
    assert KEY not in repr(be)

    plain = make_openai_live_backend(
        SimpleNamespace(live_voice="Puck", language="", base_urls={}, live_noise_filter="strong"),
        Secrets({"openai": KEY}))
    assert plain.model == DEFAULT_MODEL and plain._url == DEFAULT_URL and plain.voice == "marin"
    assert plain.session_config()["audio"]["input"]["turn_detection"] == {
        "type": "server_vad", "threshold": 0.75, "prefix_padding_ms": 300, "silence_duration_ms": 800,
        "create_response": False, "interrupt_response": True}

    with pytest.raises(ProviderError):
        make_openai_live_backend(SimpleNamespace(base_urls={"openai": "http://192.0.2.1/v1"}),
                                 Secrets({"openai": KEY}))


def test_factory_without_key():
    with pytest.raises(ProviderError) as err:
        make_openai_live_backend(SimpleNamespace(base_urls={}), Secrets({"gemini": "AIza-something-else"}))
    assert str(err.value) == "No OpenAI key is saved."
    assert err.value.hint == "Open Settings > Your key and paste your OpenAI key."


def test_an_unsafe_model_id_is_refused_before_connecting():
    async def main() -> FakeService:
        svc = FakeService()
        with pytest.raises(ProviderError):
            await backend(svc, model="../v1/other?x=1").connect("", [])
        return svc

    assert run(main()).attempts == 0


# --------------------------------------------------------------------------- a real local WebSocket server


class RealServer:
    """A local WebSocket server that answers like the Realtime API (or refuses the handshake)."""

    def __init__(self, *, refuse: tuple[int, str] | None = None, close: tuple[int, str] | None = None,
                 say: list[dict] | None = None) -> None:
        self.refuse, self.close, self.say = refuse, close, say or []
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.got: list[dict] = []

    async def __aenter__(self) -> "RealServer":
        self._server = await serve(self._handle, "127.0.0.1", 0, process_request=self._process, logger=QUIET_LOG)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self._server.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def _process(self, connection: Any, request: Any) -> Any:
        self.requests.append((request.path, {k.lower(): v for k, v in request.headers.raw_items()}))
        if self.refuse:
            return connection.respond(HTTPStatus(self.refuse[0]), self.refuse[1])
        return None

    async def _handle(self, conn: Any) -> None:
        try:
            await conn.send(json.dumps({"type": "session.created", "session": {"id": "s"}}))
            self.got.append(json.loads(await conn.recv()))
            if self.close:
                await conn.close(*self.close)
                return
            await conn.send(json.dumps({"type": "session.updated", "session": {}}))
            for msg in self.say:
                await conn.send(json.dumps(msg))
            await conn.wait_closed()
        except ConnectionClosed:
            pass


def real_connect(url: str, **kw: Any) -> Any:
    return ws_connect(url, proxy=None, **kw)


def test_real_handshake_sends_the_key_only_in_the_header():
    async def main() -> RealServer:
        async with RealServer() as srv:
            be = OpenAIRealtimeBackend(api_key=KEY, base_url=srv.url, connect=real_connect)
            await be.connect("hi", [])
            await be.close()
            return srv

    srv = run(main())
    path, headers = srv.requests[0]
    assert path == "/v1/realtime?model=gpt-realtime-2.1"
    assert headers["authorization"] == f"Bearer {KEY}"
    assert "openai-beta" not in headers
    assert srv.got[0]["type"] == "session.update"


def test_key_never_appears_in_logs_errors_or_repr(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("websockets").setLevel(logging.DEBUG)
    texts: list[str] = []

    async def main() -> None:
        async with RealServer(refuse=(401, f"Incorrect API key provided: {KEY}")) as srv:
            be = OpenAIRealtimeBackend(api_key=KEY, base_url=srv.url, connect=real_connect)
            texts.append(repr(be))
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            texts.extend([str(err.value), err.value.hint, getattr(err.value, "detail", ""), repr(err.value)])
            texts.extend(path for path, _ in srv.requests)
        async with RealServer(close=(1008, f"invalid api key {KEY}")) as srv:
            be = OpenAIRealtimeBackend(api_key=KEY, base_url=srv.url, connect=real_connect)
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            texts.extend([str(err.value), err.value.hint, getattr(err.value, "detail", "")])
        async with RealServer(say=[{"type": "error", "error": {"type": "invalid_request_error",
                                                               "code": "invalid_api_key",
                                                               "message": f"Incorrect API key {KEY}"}}]) as srv:
            be = OpenAIRealtimeBackend(api_key=KEY, base_url=srv.url, connect=real_connect)
            await be.connect("", [])
            async for ev in be.events():
                texts.extend([ev.text, ev.hint])
            texts.append(repr(be))

    run(main())
    texts.extend(r.getMessage() for r in caplog.records)
    texts.extend(str(r.exc_info) for r in caplog.records if r.exc_info)
    assert texts
    assert not [t for t in texts if KEY in t]


# --------------------------------------------------------------------------- LiveSession drives it end to end


def test_live_session_drives_the_backend_end_to_end():
    from tests.test_live_session import make
    from voxling.brain.live.session import LiveSession

    async def main() -> tuple[Any, FakeService, OpenAIRealtimeBackend]:
        h = make()
        svc = FakeService()
        be = backend(svc)
        deps = dataclasses.replace(h.deps, backend=be)
        session = LiveSession(deps)
        session.tools.confirm_grace_s = 0.05
        h.session, h.backend = session, be
        await session.start()
        ws = svc.ws
        assert session.running
        assert ws.of("session.update")[0]["session"]["instructions"] == be._system and "Voxling" in be._system
        tools = {t["name"] for t in ws.of("session.update")[0]["session"]["tools"]}
        assert {"act", "look", "say"} <= tools

        # one spoken turn: the user asks, Voxling answers and looks at the screen
        h.mic.feed(pcm16(640, 300))
        await until(lambda: ws.of("input_audio_buffer.append"))
        ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u1"},
                {"type": "input_audio_buffer.speech_stopped", "item_id": "u1"},
                {"type": "input_audio_buffer.committed", "item_id": "u1"},
                {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                 "transcript": "What's on my screen?"})
        await until(lambda: "response.create" in ws.types())
        ws.push(*response("r1", audio_delta("a1"), said("Let me look.", "a1"), call("c1", "look", {}),
                          usage={"input_tokens": 1000, "output_tokens": 500}))
        await until(lambda: any(i["type"] == "function_call_output" for i in ws.items()), timeout=5.0)
        await until(lambda: ws.types().count("response.create") == 2)
        ws.push(*response("r2", audio_delta("a2"), said("A text editor.", "a2"),
                          usage={"input_tokens": 1000, "output_tokens": 500}))
        await until(lambda: ("voxling", "A text editor.", True) in h.ev.captions)
        out = next(i for i in ws.items() if i["type"] == "function_call_output")
        assert out["call_id"] == "c1" and isinstance(json.loads(out["output"]), dict)
        assert ("you", "What's on my screen?", True) in h.ev.captions
        assert ("voxling", "Let me look.", True) in h.ev.captions
        assert len(h.speaker.played) == 2
        assert session.usage.prices == PRICES[DEFAULT_MODEL]
        assert session.usage.cost_usd() == pytest.approx((2000 * 32 + 1000 * 64) / 1e6)
        await session.stop("user")
        assert be.state == "closed" and ws.closed
        return h, svc, be

    run(main())


def test_a_reply_to_a_cough_is_cut_before_or_after_it_begins():
    """The reply is asked for when the sound ends, before anybody knows that there were no words in it."""

    async def main() -> tuple[FakeService, Recorder, list[bool]]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        svc.ws.push({"type": "input_audio_buffer.committed", "item_id": "u1"},
                    {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Achoo!"})
        await until(lambda: "response.create" in svc.ws.types())
        cut = [be.cut_reply()]  # asked for, not begun
        await be.send_text("[Voxling] go on")
        whole = response("r1", audio_delta("a1"), said("Bless you!", "a1"))
        svc.ws.push(whole[0])
        await until(lambda: "response.cancel" in svc.ws.types())
        svc.ws.push(*whole[1:-1], {"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
        await until(lambda: svc.ws.types().count("response.create") == 2)
        svc.ws.push(*response("r2", audio_delta("a2"), said("by paying.", "a2")))
        await until(lambda: rec.of("turn_complete") and len(rec.of("turn_complete")) == 2)
        cut.append(be.cut_reply())
        await be.close()
        return svc, rec, cut

    _svc, rec, cut = run(main())
    assert cut == [True, False]
    assert "".join(e.text for e in rec.of("transcript_out")) == "by paying." and len(rec.of("audio")) == 1
