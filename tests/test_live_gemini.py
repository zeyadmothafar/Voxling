"""Gemini Live backend against a scripted local WebSocket server (no network, no key, no devices)."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

import pytest

websockets = pytest.importorskip("websockets")
from websockets.asyncio.client import connect as ws_connect  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402

from voxling.brain.live import gemini  # noqa: E402
from voxling.brain.live.base import LiveBackend, LiveEvent, LiveUsage, ToolSpec  # noqa: E402
from voxling.brain.live.gemini import (  # noqa: E402
    DEFAULT_URL,
    GeminiLiveBackend,
    convert_schema,
    language_code,
    live_url,
    make_live_backend,
    usage_from,
)
from voxling.core.types import ProviderError  # noqa: E402

KEY = "AIzaFAKE-live-key-7f3c9q-DO-NOT-LEAK"
PATH = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
PCM = bytes(range(256)) * 4
QUIET_LOG = logging.getLogger("tests.live.wire")
QUIET_LOG.disabled = True  # the server side of the fake would log the client's headers

TOOLS = [
    ToolSpec("act", "Do one thing on screen.", {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "the command line"},
            "targets": {"type": "array", "items": {"type": "integer"}},
            "options": {"type": "object", "properties": {"fast": {"type": "boolean"}, "zoom": {"type": "number"}},
                        "additionalProperties": False},
            "note": {"type": ["string", "null"]},
        },
        "required": ["command"],
        "additionalProperties": False,
    }, blocking=True),
    ToolSpec("look", "Look at the screen again.", {"type": "object", "properties": {}}, blocking=False),
]

ACT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "command": {"type": "STRING", "description": "the command line"},
        "targets": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        "options": {"type": "OBJECT", "properties": {"fast": {"type": "BOOLEAN"}, "zoom": {"type": "NUMBER"}}},
        "note": {"nullable": True, "type": "STRING"},
    },
    "required": ["command"],
}

REALTIME = {
    "automaticActivityDetection": {
        "disabled": False,
        "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
        "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
        "prefixPaddingMs": 300,
        "silenceDurationMs": 650,
    },
    "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
    "turnCoverage": "TURN_INCLUDES_AUDIO_ACTIVITY_AND_ALL_VIDEO",
}


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(GeminiLiveBackend, "BACKOFF", (0.01, 0.01, 0.01, 0.01))
    monkeypatch.setattr(GeminiLiveBackend, "CONNECT_TIMEOUT", 2.0)


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 8))


# --------------------------------------------------------------------------- the fake service


class Session:
    """One accepted connection, seen from the fake service."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.got: list[dict[str, Any]] = []

    async def recv(self, timeout: float = 2.0) -> dict[str, Any]:
        raw = await asyncio.wait_for(self.conn.recv(), timeout)
        msg = json.loads(raw)
        self.got.append(msg)
        return msg

    async def send(self, obj: Any, *, binary: bool = False) -> None:
        text = obj if isinstance(obj, str) else json.dumps(obj)
        await self.conn.send(text.encode("utf-8") if binary else text)

    async def accept(self) -> dict[str, Any]:
        setup = await self.recv()
        await self.send({"setupComplete": {}})
        return setup

    async def hold(self) -> None:
        await self.conn.wait_closed()


Handler = Callable[[Session], Awaitable[None]]


class FakeGemini:
    """A local WebSocket server that plays one handler per accepted connection."""

    def __init__(self, *handlers: Handler, refuse: dict[int, tuple[int, str]] | None = None) -> None:
        self.handlers = handlers
        self.refuse = refuse or {}
        self.attempts = 0  # handshakes, refused or not
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.sessions: list[Session] = []

    async def __aenter__(self) -> "FakeGemini":
        self._server = await serve(self._handle, "127.0.0.1", 0, process_request=self._process, logger=QUIET_LOG)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self._server.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def _process(self, connection: Any, request: Any) -> Any:
        i = self.attempts
        self.attempts += 1
        self.requests.append((request.path, {k.lower(): v for k, v in request.headers.raw_items()}))
        if i in self.refuse:
            status, body = self.refuse[i]
            return connection.respond(HTTPStatus(status), body)
        return None

    async def _handle(self, conn: Any) -> None:
        session = Session(conn)
        self.sessions.append(session)
        handler = self.handlers[min(len(self.sessions) - 1, len(self.handlers) - 1)]
        try:
            await handler(session)
        except (ConnectionClosed, asyncio.TimeoutError):
            pass


def real_connect(url: str, **kw: Any) -> Any:
    """The real websockets client, minus any system proxy."""
    return ws_connect(url, proxy=None, **kw)


def backend(server: FakeGemini, **kw: Any) -> GeminiLiveBackend:
    kw.setdefault("api_key", KEY)
    return GeminiLiveBackend(base_url=server.url, connect=real_connect, **kw)


async def collect(be: GeminiLiveBackend, until: str = "closed", timeout: float = 3.0) -> list[LiveEvent]:
    out: list[LiveEvent] = []

    async def pull() -> None:
        async for ev in be.events():
            out.append(ev)
            if ev.kind == until:
                return

    await asyncio.wait_for(pull(), timeout)
    return out


def kinds(events: list[LiveEvent]) -> list[str]:
    return [e.kind for e in events]


# --------------------------------------------------------------------------- setup message


def test_protocol_shape():
    be = GeminiLiveBackend(api_key=KEY)
    assert isinstance(be, LiveBackend)
    assert be.name == "gemini-live:gemini-4-live"
    assert be.max_fps == 1.0


def test_setup_default_configuration():
    be = GeminiLiveBackend(api_key=KEY)
    be._system = "You are Voxling."
    be._tools = TOOLS
    be._behaviour = {t.name: be._tool_behaviour(t) for t in TOOLS}
    assert be.setup_message() == {"setup": {
        "model": "models/gemini-4-live",
        "generationConfig": {"responseModalities": ["AUDIO"], "mediaResolution": "MEDIA_RESOLUTION_LOW"},
        "systemInstruction": {"parts": [{"text": "You are Voxling."}]},
        "tools": [{"functionDeclarations": [
            {"name": "act", "description": "Do one thing on screen.", "behavior": "BLOCKING", "parameters": ACT_SCHEMA},
            {"name": "look", "description": "Look at the screen again.", "behavior": "NON_BLOCKING",
             "parameters": {"type": "OBJECT", "properties": {}}},
        ]}],
        "realtimeInputConfig": REALTIME,
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "contextWindowCompression": {"triggerTokens": "24000", "slidingWindow": {"targetTokens": "14000"}},
        "sessionResumption": {},
    }}


def test_web_search_is_a_tool_when_turned_on():
    be = GeminiLiveBackend(api_key=KEY, web_search=True)
    be._tools = TOOLS
    be._behaviour = {t.name: be._tool_behaviour(t) for t in TOOLS}
    tools = be.setup_message()["setup"]["tools"]
    assert {"googleSearch": {}} in tools and "functionDeclarations" in tools[0]
    assert {"googleSearch": {}} not in GeminiLiveBackend(api_key=KEY).setup_message()["setup"].get("tools", [])


def test_setup_voice_language_thinking_and_resume():
    be = GeminiLiveBackend("models/gemini-4-live", api_key=KEY, voice="Puck", language="en", silence_ms=900,
                           thinking_level="low")
    be._tools = TOOLS
    be._behaviour = {t.name: be._tool_behaviour(t) for t in TOOLS}
    be._handle = "handle-1"
    setup = be.setup_message(resume=True)["setup"]
    assert setup["model"] == "models/gemini-4-live"
    assert setup["generationConfig"] == {
        "responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Puck"}}, "languageCode": "en-US"},
        "mediaResolution": "MEDIA_RESOLUTION_LOW",
        "thinkingConfig": {"thinkingLevel": "LOW"},
    }
    # LOW thinking forbids BLOCKING: every tool is declared NON_BLOCKING.
    assert [d["behavior"] for d in setup["tools"][0]["functionDeclarations"]] == ["NON_BLOCKING", "NON_BLOCKING"]
    assert setup["realtimeInputConfig"]["automaticActivityDetection"]["silenceDurationMs"] == 900
    assert setup["sessionResumption"] == {"handle": "handle-1"}
    assert "systemInstruction" not in setup  # no system prompt given
    # A new session never sends the handle.
    assert be.setup_message(resume=False)["setup"]["sessionResumption"] == {}


def test_setup_language_only_and_minimal_thinking_keeps_blocking():
    be = GeminiLiveBackend(api_key=KEY, language="ar", thinking_level="MINIMAL", media_resolution="")
    be._tools = TOOLS
    be._behaviour = {t.name: be._tool_behaviour(t) for t in TOOLS}
    gen = be.setup_message()["setup"]["generationConfig"]
    assert gen == {"responseModalities": ["AUDIO"], "speechConfig": {"languageCode": "ar-XA"},
                   "thinkingConfig": {"thinkingLevel": "MINIMAL"}}
    assert [d["behavior"] for d in be.setup_message()["setup"]["tools"][0]["functionDeclarations"]] == [
        "BLOCKING", "NON_BLOCKING"]


def test_each_message_says_one_thing_and_only_background_tools_answer_silently():
    """A message is a question to the model or it is not, and whoever reads it must be able to tell which: one thing in each,
    yes and no as such, and SILENT only for a tool that the model does not wait for."""
    whole: list[dict[str, Any]] = []

    async def handler(s: Session) -> None:
        await s.accept()
        while True:
            msg = await s.recv()
            whole.append(msg)
            if msg.get("realtimeInput", {}).get("text") == "last":
                await s.send({"serverContent": {"turnComplete": True}})

    async def main() -> None:
        async with FakeGemini(handler) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            await be.send_audio(b"\x00\x10" * 1600)
            await be.send_frame(b"\xff\xd8picture")
            await be.send_still(b"\xff\xd8picture")
            await be.send_audio_end()
            await be.send_context("The window in front changed.")
            await be.send_turn("Answer now.")
            for name in ("act", "look"):  # Google waits for the first and not for the second
                await be.send_tool_result("1", name, {"ok": True, "scheduling": "SILENT"})
                await be.send_tool_result("2", name, {"ok": True}, quiet=True)
                await be.send_tool_result("3", name, {"ok": True}, will_continue=True, scheduling="SILENT")
                await be.send_tool_result("4", name, {"ok": True, "scheduling": "every Monday"}, scheduling="WHEN_IDLE")
            await be.send_text("last")
            await collect(be, "turn_complete")
            await be.close()

    asyncio.run(main())
    assert len(whole) >= 13
    answers = {"act": [], "look": []}
    for msg in whole:
        assert len(msg) == 1, msg
        if "realtimeInput" in msg:
            (what, value), = msg["realtimeInput"].items()
            assert value is True if what == "audioStreamEnd" else what in ("audio", "video", "text"), msg
        elif "clientContent" in msg:
            assert type(msg["clientContent"]["turnComplete"]) is bool
        else:
            (answer,) = msg["toolResponse"]["functionResponses"]
            assert answer.get("scheduling") in (None, "SILENT", "WHEN_IDLE", "INTERRUPT") and type(answer.get("willContinue", False)) is bool
            answers[answer["name"]].append(answer)
    assert [a.get("scheduling") for a in answers["act"]] == [None] * 4 and not any("willContinue" in a for a in answers["act"])
    assert [a.get("scheduling") for a in answers["look"]] == ["SILENT", "SILENT", "SILENT", "WHEN_IDLE"]
    assert [a["response"].get("scheduling") for a in (*answers["act"], *answers["look"])].count("every Monday") == 2


def test_a_number_that_is_none_does_not_break_the_message():
    """Python writes NaN and Infinity, which no other reader of JSON takes: the conversation would end over one tool's answer."""
    from voxling.brain.live import openai_realtime

    def strict(text: str) -> Any:
        return json.loads(text, parse_constant=lambda name: pytest.fail(f"{name} is no JSON"))

    raw: list[str] = []

    async def handler(s: Session) -> None:
        await s.accept()
        while True:
            raw.append(await s.conn.recv())
            if "last" in raw[-1]:
                await s.send({"serverContent": {"turnComplete": True}})

    async def main() -> None:
        async with FakeGemini(handler) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            await be.send_tool_result("1", "act", {"ok": True, "mean": float("nan"), "rows": [1.5, (float("inf"), {"low": -float("inf")})]})
            await be.send_text("last")
            await collect(be, "turn_complete")
            await be.close()

    asyncio.run(main())
    found = strict(raw[0])["toolResponse"]["functionResponses"][0]["response"]
    assert found["ok"] is True and found["mean"] is None and found["rows"] == [1.5, [None, {"low": None}]]
    assert strict(openai_realtime._dumps({"a": float("nan"), float("nan"): "NaN stays a word", "at": HTTPStatus})) == {
        "a": None, "null": "NaN stays a word", "at": str(HTTPStatus)}
    loop: list[Any] = []
    loop.append(loop)
    with pytest.raises(ValueError):
        gemini._dumps(loop)


def test_schema_conversion_is_recursive():
    schema = {"type": "object", "$schema": "x", "properties": {
        "mode": {"const": "fast"},
        "rows": {"type": "array", "items": {"type": "object", "properties": {"type": {"type": "string"}}}},
        "either": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
    }}
    assert convert_schema(schema) == {"type": "OBJECT", "properties": {
        "mode": {"enum": ["fast"]},
        "rows": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"type": {"type": "STRING"}}}},
        "either": {"anyOf": [{"type": "STRING"}, {"type": "INTEGER"}]},
    }}


@pytest.mark.parametrize("given, want", [
    ("", ""), ("auto", ""), ("en", "en-US"), ("EN", "en-US"), ("zh", "cmn-CN"), ("fr-CA", "fr-CA"),
    ("en_GB", "en-GB"), ("fa", ""), ("ur", ""),
])
def test_language_codes(given, want):
    assert language_code(given) == want


def test_live_url():
    assert live_url("") == DEFAULT_URL
    assert DEFAULT_URL == "wss://generativelanguage.googleapis.com" + PATH
    assert live_url("https://proxy.example.com/v1beta/") == "wss://proxy.example.com" + PATH
    assert live_url("http://127.0.0.1:9000/gw/v1alpha") == (
        "ws://127.0.0.1:9000/gw/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent")
    assert live_url("ws://localhost:1" + PATH) == "ws://localhost:1" + PATH
    with pytest.raises(ProviderError) as err:
        live_url("ws://example.com")  # unencrypted to another machine
    assert "unencrypted" in str(err.value)
    with pytest.raises(ProviderError):
        live_url("ftp://example.com")


# --------------------------------------------------------------------------- connecting


def test_connect_sends_setup_first_and_waits_for_setup_complete():
    seen: dict[str, Any] = {}

    async def service(s: Session) -> None:
        seen["setup"] = await s.recv()
        try:  # nothing may arrive before setupComplete
            seen["early"] = await s.recv(timeout=0.3)
        except asyncio.TimeoutError:
            seen["early"] = None
        await s.send({"setupComplete": {}})
        seen["next"] = await s.recv()
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(service) as srv:
            be = backend(srv, voice="Kore")
            task = asyncio.create_task(be.connect("System words.", TOOLS))
            await asyncio.sleep(0.05)
            assert be.state == "connecting"
            await be.send_text("typed early")
            await be.send_audio(PCM)  # audio before ready is dropped
            await task
            events = await collect(be)
            path, headers = srv.requests[0]
            assert path == PATH
            assert KEY not in path and "key=" not in path
            assert headers["x-goog-api-key"] == KEY
            return events

    events = run(main())
    assert seen["early"] is None
    assert seen["setup"]["setup"]["model"] == "models/gemini-4-live"
    assert seen["setup"]["setup"]["systemInstruction"] == {"parts": [{"text": "System words."}]}
    assert seen["setup"]["setup"]["generationConfig"]["speechConfig"] == {
        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}}
    assert seen["next"] == {"realtimeInput": {"text": "typed early"}}
    assert kinds(events) == ["ready", "closed"]  # a 1000 close ends quietly


def test_client_messages_exact_json():
    got: list[dict[str, Any]] = []

    async def service(s: Session) -> None:
        await s.accept()
        for _ in range(7):
            got.append(await s.recv())
        await s.conn.close(1000)

    async def main() -> None:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            await be.send_audio(PCM)
            await be.send_frame(b"\xff\xd8jpeg")
            await be.send_text("hello there")
            await be.send_audio_end()
            await be.send_tool_result("c1", "act", {"ok": True, "scheduling": "WHEN_IDLE"})
            await be.send_tool_result("c2", "look", {"ok": True}, quiet=True)
            await be.send_tool_result("c3", "look", {"seen": "a window"})
            await collect(be)

    run(main())
    assert got == [
        {"realtimeInput": {"audio": {"data": b64(PCM), "mimeType": "audio/pcm;rate=16000"}}},
        {"realtimeInput": {"video": {"data": b64(b"\xff\xd8jpeg"), "mimeType": "image/jpeg"}}},
        {"realtimeInput": {"text": "hello there"}},
        {"realtimeInput": {"audioStreamEnd": True}},
        {"toolResponse": {"functionResponses": [{"id": "c1", "name": "act", "response": {"ok": True}}]}},
        {"toolResponse": {"functionResponses": [
            {"id": "c2", "name": "look", "response": {"ok": True}, "scheduling": "SILENT"}]}},
        {"toolResponse": {"functionResponses": [
            {"id": "c3", "name": "look", "response": {"seen": "a window"}, "scheduling": "WHEN_IDLE"}]}},
    ]
    assert not any("mediaChunks" in json.dumps(m) for m in got)


def test_extended_thinking_omits_unsupported_tool_response_scheduling():
    async def main():
        be = GeminiLiveBackend(api_key=KEY, thinking_level="HIGH")
        be._state = "open"
        be._behaviour = {t.name: be._tool_behaviour(t) for t in TOOLS}
        await be.send_tool_result("c1", "look", {"ok": True, "scheduling": "INTERRUPT"})
        sent = json.loads(be._out[0].text)["toolResponse"]["functionResponses"][0]
        assert sent["response"] == {"ok": True}

    run(main())


def test_frames_are_capped_at_one_per_second():
    got: list[dict[str, Any]] = []
    now = [100.0]

    async def service(s: Session) -> None:
        await s.accept()
        while True:
            msg = await s.recv()
            got.append(msg)
            if "text" in msg["realtimeInput"]:
                break
        await s.conn.close(1000)

    async def main() -> None:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", [])
            be._clock = lambda: now[0]
            for t, frame in ((100.0, b"f1"), (100.4, b"f2"), (100.99, b"f3"), (101.0, b"f4"), (101.5, b"f5")):
                now[0] = t
                assert await be.send_frame(frame) is None
                await asyncio.sleep(0.02)  # let the writer send it
            await be.send_text("end")
            await collect(be)

    run(main())
    frames = [base64.b64decode(m["realtimeInput"]["video"]["data"]) for m in got if "video" in m["realtimeInput"]]
    assert frames == [b"f1", b"f4"]


class StuckSocket:
    """A socket whose writes hang after setup, like a saturated uplink."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.release = asyncio.Event()
        self.answered = False
        self.closed = False

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))
        if len(self.sent) > 1:
            await self.release.wait()

    async def recv(self) -> str:
        if not self.answered:
            self.answered = True
            return '{"setupComplete": {}}'
        await asyncio.Event().wait()
        return ""

    async def close(self) -> None:
        self.closed = True


def test_words_said_while_the_program_is_held_up_all_reach_the_service():
    """A busy PC holds this program up for a moment: the words said meanwhile go out late, not never (22 Dec 2026: with
    50 ms kept, a third of the speech was dropped and "Teams" was heard as "TeamViewer")."""
    async def main() -> None:
        sock = StuckSocket()

        async def fake_connect(url: str, **kw: Any) -> StuckSocket:
            return sock

        be = GeminiLiveBackend(api_key=KEY, connect=fake_connect)
        await be.connect("", [])
        chunks = [bytes([i]) * 1280 for i in range(25)]  # 1 s of speech in one go
        for chunk in chunks:
            await be.send_audio(chunk)
        sock.release.set()
        await asyncio.sleep(0.05)
        audio = [base64.b64decode(m["realtimeInput"]["audio"]["data"]) for m in sock.sent[1:]]
        assert b"".join(audio) == b"".join(chunks)
        await be.close()

    run(main())


def test_audio_backlog_is_bounded_and_drops_the_oldest():
    async def main() -> None:
        sock = StuckSocket()

        async def fake_connect(url: str, **kw: Any) -> StuckSocket:
            return sock

        be = GeminiLiveBackend(api_key=KEY, connect=fake_connect)
        await be.connect("", [])
        loop = asyncio.get_running_loop()
        chunks = [bytes([i]) * 1280 for i in range(100)]  # 40 ms each: 4 s
        for chunk in chunks:
            started = loop.time()
            await be.send_audio(chunk)
            assert loop.time() - started < 0.05
            await asyncio.sleep(0)
        pending = sum(m.size for m in be._out if m.kind == "audio")
        assert pending <= be.AUDIO_BACKLOG_BYTES + 1280
        sock.release.set()
        await asyncio.sleep(0.05)
        audio = [base64.b64decode(m["realtimeInput"]["audio"]["data"]) for m in sock.sent[1:]]
        assert len(audio) <= 53  # what was in flight plus 2 s, not all 4
        assert audio[-1] == chunks[-1]  # the newest audio survives
        await be.close()
        assert sock.closed

    run(main())


# --------------------------------------------------------------------------- server messages


def test_every_server_message_becomes_the_right_event():
    usage_meta = {
        "promptTokenCount": 130, "responseTokenCount": 70, "thoughtsTokenCount": 5,
        "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 100}, {"modality": "IMAGE", "tokenCount": 20},
                                {"modality": "VIDEO", "tokenCount": 4}, {"modality": "TEXT", "tokenCount": 6}],
        "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 60}, {"modality": "TEXT", "tokenCount": 10}],
    }
    script: list[tuple[Any, bool]] = [
        ({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}}, False),
        ({"voiceActivity": {"type": "ACTIVITY_START"}}, False),
        ({"serverContent": {"inputTranscription": {"text": "open "}}}, False),
        ({"server_content": {"input_transcription": {"text": "notepad"}}}, True),
        ({"voiceActivity": {"type": "ACTIVITY_END"}}, True),
        ({"serverContent": {"modelTurn": {"parts": [
            {"text": "I should open it", "thought": True},
            {"inlineData": {"data": b64(PCM), "mimeType": "audio/pcm;rate=24000"}},
        ]}}}, False),
        ({"serverContent": {"outputTranscription": {"text": "Opening"}}}, False),
        ({"serverContent": {"generationComplete": True}}, False),
        ({"serverContent": {"turnComplete": True, "interactionStatus": "IN_PROGRESS"}}, False),
        ({"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"command": "open notepad"}},
                                         {"id": "c2", "name": "look"}]}}, False),
        ({"tool_call_cancellation": {"ids": ["c2"]}}, True),
        ({"serverContent": {"outputTranscription": {"text": "Done"}}}, False),
        ({"serverContent": {"interrupted": True}}, False),
        ({"serverContent": {"turnComplete": True, "interactionStatus": "IDLE", "waitingForInput": True}}, False),
        ({"usageMetadata": usage_meta}, False),
        ("this is not json", False),
        ({"usage_metadata": {"promptTokenCount": 10, "responseTokenCount": 20}}, True),
        ({"serverContent": {"modelTurn": {"parts": [{"text": "hello"}]}, "turnComplete": True}}, False),
        ({"someFutureMessage": {}}, False),
    ]

    async def service(s: Session) -> None:
        await s.accept()
        for msg, binary in script:
            await s.send(msg, binary=binary)
        await s.conn.close(1000)

    async def main() -> tuple[list[LiveEvent], GeminiLiveBackend]:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            return await collect(be), be

    events, be = run(main())
    compact = [(e.kind, e.text, e.final, e.active, e.call_id, e.name, e.args, e.ids) for e in events
               if e.kind not in ("audio", "usage")]
    assert compact == [
        ("ready", "", False, False, "", "", {}, ()),
        ("activity", "", False, True, "", "", {}, ()),
        ("transcript_in", "open ", False, False, "", "", {}, ()),
        ("transcript_in", "notepad", False, False, "", "", {}, ()),
        ("activity", "", False, False, "", "", {}, ()),
        ("transcript_in", "", True, False, "", "", {}, ()),
        ("transcript_out", "Opening", False, False, "", "", {}, ()),
        ("transcript_out", "", True, False, "", "", {}, ()),
        ("tool_call", "", False, False, "c1", "act", {"command": "open notepad"}, ()),
        ("tool_call", "", False, False, "c2", "look", {}, ()),
        ("tool_cancel", "", False, False, "", "", {}, ("c2",)),
        ("transcript_out", "Done", False, False, "", "", {}, ()),
        ("transcript_out", "", True, False, "", "", {}, ()),
        ("interrupted", "", False, False, "", "", {}, ()),
        ("turn_complete", "", False, False, "", "", {}, ()),
        # A plain text part after the service has transcribed Voxling's speech is the
        # same words again, so it is not shown a second time.
        ("turn_complete", "", False, False, "", "", {}, ()),
        ("closed", "", False, False, "", "", {}, ()),
    ]
    audio = [e for e in events if e.kind == "audio"]
    assert [a.audio for a in audio] == [PCM]
    assert kinds(events).index("audio") == kinds(events).index("transcript_out") - 1  # after the input line ended
    usages = [e.usage for e in events if e.kind == "usage"]
    assert usages == [LiveUsage(in_text=6, in_audio=100, in_image=24, out_text=15, out_audio=60),
                      LiveUsage(in_audio=10, out_audio=20)]
    assert be._handle == "h1"


def test_usage_accounting():
    assert usage_from(None) == LiveUsage()
    assert usage_from({"promptTokenCount": 7, "thoughtsTokenCount": 3}) == LiveUsage(in_audio=7, out_text=3)
    assert usage_from({
        "prompt_tokens_details": [{"modality": "TEXT", "token_count": 4}, {"modality": "MODALITY_UNSPECIFIED",
                                                                           "tokenCount": 1}],
        "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 9}],
    }) == LiveUsage(in_text=5, out_audio=9)
    total = LiveUsage()
    total.add(usage_from({"promptTokenCount": 1_000_000}))
    assert total.cost_usd() == pytest.approx(3.0)


def test_handle_is_only_kept_when_resumable():
    be = GeminiLiveBackend(api_key=KEY)
    be._on_handle({"newHandle": "a", "resumable": True})
    be._on_handle({"newHandle": "", "resumable": False})
    be._on_handle({"newHandle": "b", "resumable": False})
    assert be._handle == "a"
    be._on_handle({"new_handle": "c", "resumable": True})
    assert be._handle == "c"


# --------------------------------------------------------------------------- reconnecting


def test_go_away_reconnects_with_the_handle_and_flushes_queued_results():
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        seen["setup1"] = await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h-old", "resumable": True}})
        await s.send({"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}})
        await s.send({"serverContent": {"outputTranscription": {"text": "half a sent"}}})
        await s.send({"goAway": {"timeLeft": "10s"}})
        await s.hold()

    async def second(s: Session) -> None:
        seen["setup2"] = await s.recv()
        await asyncio.sleep(0.3)  # the client is "reconnecting" meanwhile
        await s.send({"setupComplete": {}})
        seen["after"] = [await s.recv(), await s.recv()]
        seen["kept"] = await s.recv(timeout=0.5)
        try:
            seen["extra"] = await s.recv(timeout=0.2)
        except asyncio.TimeoutError:
            seen["extra"] = None
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(first, second) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            events: list[LiveEvent] = []
            async for ev in be.events():
                events.append(ev)
                if ev.kind == "reconnecting":
                    assert be.state == "reconnecting"
                    await be.send_audio(PCM)  # kept: what the user says meanwhile goes out when it is back
                    await be.send_frame(b"jpeg")  # dropped
                    await be.send_tool_result("c9", "act", {"ok": True})  # waits
                    await be.send_text("still there?")  # waits
                if ev.kind == "closed":
                    break
            assert srv.attempts == 2
            return events

    events = run(main())
    assert seen["setup1"]["setup"]["sessionResumption"] == {}
    assert seen["setup2"]["setup"]["sessionResumption"] == {"handle": "h1"}
    assert seen["after"] == [
        {"toolResponse": {"functionResponses": [{"id": "c9", "name": "act", "response": {"ok": True}}]}},
        {"realtimeInput": {"text": "still there?"}},
    ]
    assert seen["kept"] == {"realtimeInput": {"audio": {"data": b64(PCM), "mimeType": "audio/pcm;rate=16000"}}}
    assert seen["extra"] is None  # the frame was not sent later
    assert kinds(events) == ["ready", "transcript_out", "transcript_out", "reconnecting", "ready", "closed"]
    assert events[2].final


@pytest.mark.parametrize("kill", ["abort", "1011"])
def test_unexpected_close_reconnects(kill):
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "h2", "resumable": True}})
        await asyncio.sleep(0.05)
        if kill == "abort":
            s.conn.transport.abort()
        else:
            await s.conn.close(1011, "Internal error encountered.")

    async def second(s: Session) -> None:
        seen["setup"] = await s.accept()
        await s.send({"serverContent": {"outputTranscription": {"text": "back"}}})
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(first, second) as srv:
            be = backend(srv)
            await be.connect("", [])
            return await collect(be)

    events = run(main())
    assert seen["setup"]["setup"]["sessionResumption"] == {"handle": "h2"}
    assert kinds(events) == ["ready", "reconnecting", "ready", "transcript_out", "closed"]


def test_gives_up_after_five_failed_reconnects():
    async def first(s: Session) -> None:
        await s.accept()
        s.conn.transport.abort()

    async def main() -> tuple[list[LiveEvent], int]:
        refuse = {i: (503, "busy") for i in range(1, 30)}
        async with FakeGemini(first, refuse=refuse) as srv:
            be = backend(srv)
            await be.connect("", [])
            events = await collect(be)
            return events, srv.attempts

    events, attempts = run(main())
    assert attempts == 1 + 5
    assert kinds(events) == ["ready", "reconnecting", "error", "closed"]
    err = events[2]
    assert err.text == "The connection to Google was lost."
    assert err.retryable and "internet" in err.hint


def test_gives_up_when_the_time_budget_runs_out(monkeypatch):
    monkeypatch.setattr(GeminiLiveBackend, "RECONNECT_BUDGET", 0.15)
    monkeypatch.setattr(GeminiLiveBackend, "BACKOFF", (0.1,))

    async def first(s: Session) -> None:
        await s.accept()
        s.conn.transport.abort()

    async def main() -> tuple[list[LiveEvent], int]:
        async with FakeGemini(first, refuse={i: (503, "busy") for i in range(1, 30)}) as srv:
            be = backend(srv)
            await be.connect("", [])
            return await collect(be), srv.attempts

    events, attempts = run(main())
    assert kinds(events)[-2:] == ["error", "closed"]
    assert attempts < 1 + 5


@pytest.mark.parametrize("code, reason, text, hint_word, retryable", [
    (1007, "Request contains an invalid argument: voice", "Google did not accept the voice or language setting.",
     "voice", False),
    (1011, "You exceeded your current quota", "You have used up your Google quota for now.", "billing", True),
    (1008, "Duplicate session resumption handle", "Google could not continue the conversation because it is "
     "already open elsewhere.", "again", False),
    (1008, "API key not valid. Please pass a valid API key.", "Google did not accept the Gemini key.",
     "Settings > Your key", False),
])
def test_unfixable_close_ends_with_error_then_closed(code, reason, text, hint_word, retryable):
    async def service(s: Session) -> None:
        await s.accept()
        await s.conn.close(code, reason)

    async def main() -> tuple[list[LiveEvent], int]:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", [])
            return await collect(be), srv.attempts

    events, attempts = run(main())
    assert attempts == 1  # no reconnect attempt
    assert kinds(events) == ["ready", "error", "closed"]
    assert events[1].text == text
    assert hint_word in events[1].hint
    assert events[1].retryable is retryable


# --------------------------------------------------------------------------- connect errors


API_KEY_BODY = json.dumps({"error": {"code": 400, "message": f"API key not valid: {KEY}",
                                     "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}})


@pytest.mark.parametrize("status, body, text, hint_word", [
    (400, API_KEY_BODY, "Google did not accept the Gemini key.", "Settings > Your key"),
    (401, "", "Google did not accept the Gemini key.", "Settings > Your key"),
    (403, "forbidden", "Google did not accept the Gemini key.", "Settings > Your key"),
    (404, "", 'Your Google key cannot be used for live conversations.', "Settings > Your key"),
    (429, "", "You have used up your Google quota for now.", "billing"),
    (400, "bad", "Google did not accept the conversation settings.", "Settings > Your key"),
    (503, "", "Google is having trouble right now.", "moment"),
])
def test_handshake_status_errors(status, body, text, hint_word):
    async def main() -> ProviderError:
        # 401 and 403 are tried a second time with the key in the address, so refuse both.
        async with FakeGemini(refuse={0: (status, body), 1: (status, body)}) as srv:
            be = backend(srv)
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            return err.value

    err = run(main())
    assert str(err) == text
    assert hint_word in err.hint
    assert err.status == status
    assert KEY not in str(err) and KEY not in err.hint and KEY not in getattr(err, "detail", "")


@pytest.mark.parametrize("code, reason, text", [
    (1007, "Invalid language code", "Google did not accept the voice or language setting."),
    (1008, "API key not valid", "Google did not accept the Gemini key."),
    (1008, "models/gemini-4-live is not found for API version v1beta, or is not supported for bidiGenerateContent",
     'Your Google key cannot be used for live conversations.'),
    (1011, "RESOURCE_EXHAUSTED: quota", "You have used up your Google quota for now."),
    (1011, "Internal error", "Google is having trouble right now."),
    (1008, "Session closed due to inactivity", "Google closed the conversation because nothing was sent for two "
     "minutes."),
])
def test_close_during_setup_errors(code, reason, text):
    async def service(s: Session) -> None:
        await s.recv()
        await s.conn.close(code, reason)

    async def main() -> ProviderError:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            assert be.state == "closed"
            return err.value

    err = run(main())
    assert str(err) == text
    assert err.hint


def test_setup_timeout(monkeypatch):
    monkeypatch.setattr(GeminiLiveBackend, "CONNECT_TIMEOUT", 0.3)

    async def service(s: Session) -> None:
        await s.recv()
        await s.hold()  # never says setupComplete

    async def main() -> ProviderError:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            return err.value

    err = run(main())
    assert str(err) == "Google did not answer in time."
    assert "internet" in err.hint and err.retryable


def test_no_internet():
    async def refused(url: str, **kw: Any) -> Any:
        raise ConnectionRefusedError(f"cannot reach {url}")

    async def main() -> ProviderError:
        be = GeminiLiveBackend(api_key=KEY, connect=refused)
        with pytest.raises(ProviderError) as err:
            await be.connect("", [])
        return err.value

    err = run(main())
    assert str(err) == "Voxling could not reach Google."
    assert "internet" in err.hint
    assert "googleapis" not in str(err)


def test_missing_key_on_connect():
    async def main() -> ProviderError:
        be = GeminiLiveBackend(api_key="", connect=real_connect)
        with pytest.raises(ProviderError) as err:
            await be.connect("", [])
        return err.value

    err = run(main())
    assert str(err) == "No Google (Gemini) key is saved."


# --------------------------------------------------------------------------- secrets


def test_key_never_appears_in_logs_errors_or_repr(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("websockets").setLevel(logging.DEBUG)
    texts: list[str] = []

    async def bad_key(s: Session) -> None:
        await s.recv()
        await s.conn.close(1008, f"API key not valid: {KEY}")

    async def drops(s: Session) -> None:
        await s.accept()
        await s.send({"serverContent": {"inputTranscription": {"text": f"my key is {KEY}"}}})
        await s.conn.close(1011, f"quota exceeded for key {KEY}")

    async def main() -> None:
        async with FakeGemini(refuse={0: (400, API_KEY_BODY)}) as srv:
            be = backend(srv)
            texts.append(repr(be))
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            texts.extend([str(err.value), err.value.hint, getattr(err.value, "detail", ""), repr(err.value)])
        async with FakeGemini(bad_key) as srv:
            be = backend(srv)
            with pytest.raises(ProviderError) as err:
                await be.connect("", [])
            texts.extend([str(err.value), err.value.hint, getattr(err.value, "detail", ""), repr(be)])
        async with FakeGemini(drops) as srv:
            be = backend(srv)
            await be.connect("", [])
            for ev in await collect(be):
                if ev.kind == "error":
                    texts.extend([ev.text, ev.hint])
            texts.append(repr(be))
            for path, _headers in srv.requests:
                texts.append(path)

    run(main())
    texts.extend(r.getMessage() for r in caplog.records)
    texts.extend(str(r.exc_info) for r in caplog.records if r.exc_info)
    assert texts
    assert not [t for t in texts if KEY in t]


# --------------------------------------------------------------------------- closing


def test_close_is_idempotent_and_events_end_once():
    seen: dict[str, Any] = {}

    async def service(s: Session) -> None:
        await s.accept()
        await s.hold()
        seen["code"] = s.conn.close_code

    async def main() -> list[LiveEvent]:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", [])
            await be.close()
            await be.close()
            events = await collect(be)
            again = [ev async for ev in be.events()]  # already finished: ends at once
            await be.send_audio(PCM)
            await be.send_audio_end()
            await be.send_frame(b"jpeg")
            await be.send_text("late")
            await be.send_tool_result("c1", "act", {"ok": True})
            await be.close()
            assert again == []
            assert be.state == "closed"
            await asyncio.sleep(0.05)
            return events

    events = run(main())
    assert kinds(events) == ["ready", "closed"]
    assert seen["code"] == 1000


def test_close_before_connect_and_while_reconnecting():
    async def main() -> None:
        be = GeminiLiveBackend(api_key=KEY)
        await be.close()
        assert kinds(await collect(be)) == ["closed"]

        async def first(s: Session) -> None:
            await s.accept()
            s.conn.transport.abort()

        async with FakeGemini(first, refuse={i: (503, "") for i in range(1, 30)}) as srv:
            be2 = backend(srv)
            be2.BACKOFF = (0.5,)
            await be2.connect("", [])
            got = []
            async for ev in be2.events():
                got.append(ev.kind)
                if ev.kind == "reconnecting":
                    await asyncio.sleep(0.05)
                    await be2.close()
            assert got == ["ready", "reconnecting", "closed"]

    run(main())


def test_idle_seconds():
    now = [10.0]
    be = GeminiLiveBackend(api_key=KEY)
    be._clock = lambda: now[0]
    be._last_sent = 10.0
    now[0] = 25.5
    assert be.idle_s == pytest.approx(15.5)


# --------------------------------------------------------------------------- factory


class Secrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)


def test_factory_reads_settings_and_key():
    settings = SimpleNamespace(live_model="gemini-4-live", live_voice="Puck", language="de",
                               base_urls={"gemini": "https://proxy.example.com/v1beta"})
    be = make_live_backend(settings, Secrets({"gemini": KEY}))
    assert isinstance(be, GeminiLiveBackend)
    assert be.name == "gemini-live:gemini-4-live"
    assert be.voice == "Puck" and be.language == "de-DE"
    assert be._url == "wss://proxy.example.com" + PATH
    assert KEY not in repr(be)

    plain = make_live_backend(SimpleNamespace(live_model="", live_voice="", language="", base_urls={}),
                              Secrets({"gemini": KEY}))
    assert plain.model == "gemini-4-live" and plain._url == DEFAULT_URL


def test_factory_without_key():
    settings = SimpleNamespace(live_model="gemini-4-live", live_voice="", language="", base_urls={})
    with pytest.raises(ProviderError) as err:
        make_live_backend(settings, Secrets({}))
    assert str(err.value) == "No Google (Gemini) key is saved."
    assert err.value.hint == "Open Settings > Your key and paste your Gemini key."


def test_module_logger_name():
    assert gemini.log.name == "voxling.live.gemini"


def test_text_parts_are_captions_until_speech_is_transcribed():
    """With no speech transcription, the model's text parts are the captions."""
    async def service(s: Session) -> None:
        await s.accept()
        await s.send({"serverContent": {"modelTurn": {"parts": [{"text": "hello"}]}, "turnComplete": True}})
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", [])
            return await collect(be)

    kinds = [(e.kind, e.text, e.final) for e in run(main())]
    assert ("transcript_out", "hello", False) in kinds and ("transcript_out", "", True) in kinds


def test_key_falls_back_to_the_address_when_the_header_is_refused():
    """Google documents ``?key=``; the header is tried first and the address form only if it is refused."""
    seen: list[tuple[bool, bool]] = []

    async def connect(url: str, **kw: Any) -> Any:
        headers = kw.get("additional_headers") or {}
        seen.append(("x-goog-api-key" in headers, "key=" in url))
        if len(seen) == 1:
            exc = Exception("refused")
            exc.response = type("R", (), {"status_code": 403, "body": b""})()  # type: ignore[attr-defined]
            raise exc
        raise OSError("stop here")

    async def main() -> ProviderError:
        be = GeminiLiveBackend(api_key=KEY, connect=connect)
        with pytest.raises(ProviderError) as err:
            await be.connect("", [])
        return err.value

    err = run(main())
    assert seen == [(True, False), (False, True)]
    assert KEY not in str(err) and KEY not in err.hint and KEY not in repr(err)


def test_an_expired_session_reconnects_with_a_fresh_one():
    """What happened on the owner's PC: Google dropped the connection (1011), then refused the
    saved handle with "session not found or expired". Start a fresh session instead of ending."""
    seen: dict[str, Any] = {}

    async def first(s: Session) -> None:
        await s.accept()
        await s.send({"sessionResumptionUpdate": {"newHandle": "old", "resumable": True}})
        await asyncio.sleep(0.05)
        await s.conn.close(1011, "Internal error encountered.")

    async def refuses_the_handle(s: Session) -> None:
        seen["resume"] = await s.recv()
        await s.conn.close(1008, "BidiGenerateContent session not found or expired")

    async def fresh(s: Session) -> None:
        seen["fresh"] = await s.accept()
        await s.send({"serverContent": {"outputTranscription": {"text": "back"}}})
        await s.conn.close(1000)

    async def main() -> list[LiveEvent]:
        async with FakeGemini(first, refuses_the_handle, fresh) as srv:
            be = backend(srv)
            await be.connect("", [])
            return await collect(be)

    events = run(main())
    assert seen["resume"]["setup"]["sessionResumption"] == {"handle": "old"}
    assert seen["fresh"]["setup"]["sessionResumption"] == {}, "the fresh session carries no handle"
    assert kinds(events) == ["ready", "reconnecting", "ready", "transcript_out", "closed"]
    assert not any(e.kind == "error" for e in events)


def test_session_not_found_is_not_mistaken_for_a_key_problem():
    from voxling.brain.live.gemini import error_for_close

    err = error_for_close(1008, "BidiGenerateContent session not found or expired")
    assert err.kind == "expired" and "key" not in str(err).lower()


# --------------------------------------------------------------------------- quiet context (the screen summary)


def test_context_goes_out_as_client_content_that_does_not_start_a_turn():
    got: list[dict[str, Any]] = []

    async def service(s: Session) -> None:
        await s.accept()
        for _ in range(2):
            got.append(await s.recv())
        await s.conn.close(1000)

    async def main() -> None:
        async with FakeGemini(service) as srv:
            be = backend(srv)
            await be.connect("", TOOLS)
            await be.send_context("[Voxling] In front: notepad. Controls: e1 field \"Text\".")
            await be.send_text("hello")
            await collect(be)

    run(main())
    assert got == [
        {"clientContent": {"turns": [{"role": "user", "parts": [
            {"text": "[Voxling] In front: notepad. Controls: e1 field \"Text\"."}]}], "turnComplete": False}},
        {"realtimeInput": {"text": "hello"}},
    ]


def test_only_the_newest_waiting_context_is_kept_and_it_survives_a_reconnect():
    be = GeminiLiveBackend(api_key="k")
    be._state = "open"
    asyncio.run(be.send_context("old screen"))
    asyncio.run(be.send_context("new screen"))
    asyncio.run(be.send_frame(b"\xff\xd8jpeg"))
    contexts = [m for m in be._out if m.kind == "context"]
    assert len(contexts) == 1 and "new screen" in contexts[0].text and "old screen" not in contexts[0].text
    be._drop_media()
    assert [m.kind for m in be._out] == ["context"]
    be._state = "closed"
    asyncio.run(be.send_context("after the end"))
    assert [m.kind for m in be._out] == ["context"]


def test_transcript_can_finish_before_gemini_replies():
    be = GeminiLiveBackend(api_key=KEY)
    be._on_content({"inputTranscription": {"text": "Open the presentation"}})
    be._on_content({"inputTranscription": {"finished": True}})
    assert be._events.get_nowait().text == "Open the presentation"
    assert be._events.get_nowait().final
    be._on_content({"turnComplete": True})
    assert be._events.get_nowait().kind == "turn_complete"
    assert be._events.empty()


def test_queued_context_does_not_interrupt_a_turn_that_started_during_a_slow_write():
    async def main() -> None:
        sock = StuckSocket()

        async def fake_connect(url: str, **kw: Any) -> StuckSocket:
            return sock

        be = GeminiLiveBackend(api_key=KEY, connect=fake_connect)
        await be.connect("", [])
        try:
            await be.send_audio(PCM)
            await asyncio.sleep(0)  # the first audio write stalls, so context waits in the queue
            writing = asyncio.create_task(be.write_context("new screen"))
            await asyncio.sleep(0)
            be._on_content({"outputTranscription": {"text": "The first word"}})
            await be.send_audio(PCM)
            sock.release.set()
            await asyncio.sleep(0)
            assert len(sock.sent) == 3  # setup and both audio chunks, no clientContent
            assert all("realtimeInput" in msg for msg in sock.sent[1:])
            assert not writing.done()

            be._on_content({"turnComplete": True, "interactionStatus": "IN_PROGRESS"})
            await asyncio.sleep(0)
            assert len(sock.sent) == 3

            be._handle_message({"voiceActivity": {"type": "ACTIVITY_START"}})
            be._on_content({"interrupted": True})
            be._on_content({"turnComplete": True, "interactionStatus": "IDLE"})
            await asyncio.sleep(0)
            assert not writing.done()  # the old turn completed mid-sentence for the user
            be._handle_message({"voiceActivity": {"type": "ACTIVITY_END"}})
            be._on_content({"outputTranscription": {"text": "The next reply"}})
            await asyncio.sleep(0)
            assert not writing.done()

            be._on_content({"turnComplete": True, "interactionStatus": "IDLE"})
            assert await asyncio.wait_for(writing, 0.5)
            assert sock.sent[-1]["clientContent"]["turns"][0]["parts"] == [{"text": "new screen"}]
        finally:
            await be.close()

    run(main())
