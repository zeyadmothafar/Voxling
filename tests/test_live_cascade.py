"""Conversations with any provider: hear, think with the provider's own model, speak (brain/live/cascade.py).

Everything is offline: scripted chat models, fake hearing and voices, httpx mock transports for Groq.
"""
from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import wave

import httpx
import pytest

from voxling.brain.live import engines, voice_parts
from voxling.brain.live.base import ToolSpec
from voxling.brain.live.cascade import CallParser, CascadeBackend, bare_call, parse_call, tool_protocol, whole_sentences
from voxling.brain.live.session import REPLY_TEXT, LiveSession
from voxling.core import private, spending
from voxling.core.config import Settings
from voxling.core.types import ProviderError, Usage
from voxling.voice.tts import Audio
from tests.test_live_session import make, run, until

GROQ_KEY = "gsk_test_0123456789abcdef"
CHUNK = b"\x10\x00" * 1600  # 100 ms at 16 kHz


class Keys(dict):
    def get(self, name):  # SecretStore.get
        return dict.get(self, name)

    def set(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: False)
    spending.use_ledger(None)
    private.reset_for_tests()
    yield
    private.reset_for_tests()
    spending.use_ledger(None)


# --------------------------------------------------------------------------- fakes


class ScriptChat:
    """A chat provider that plays one reply per call, in small pieces, and books each call like a real one."""

    coordinate_space = "pixels"

    def __init__(self, replies, *, vendor="anthropic", model="claude-opus-5-5", fail_pictures=False, gate=None,
                 pause_at=0):
        self.replies = list(replies)
        self.vendor, self.model = vendor, model
        self.name = f"{vendor}:{model}"
        self.calls: list[list] = []
        self.last_usage = Usage()
        self.fail_pictures = fail_pictures
        self.gate = gate  # an asyncio.Event the stream waits on (to keep an answer "being written")
        self.pause_at = pause_at  # ... once this many characters of the first reply are out
        self.closed = 0

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        from voxling.brain.prices import book_call

        self.calls.append(list(messages))
        self.last_usage = Usage()
        try:
            if self.fail_pictures and messages[-1].images:
                raise ProviderError("This model cannot see pictures.", status=400)
            reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
            self.last_usage = Usage(1000, 50)
            for i in range(0, len(reply), 7):
                if self.gate is not None and (i >= self.pause_at or len(self.calls) > 1):
                    await self.gate.wait()
                yield reply[i: i + 7]
                await asyncio.sleep(0)
        finally:
            self.closed += 1
            book_call(self)

    async def check(self):
        return True, "ok"

    async def aclose(self):
        pass


class FakeHearing:
    def __init__(self, lines):
        self.lines = list(lines)
        self.heard: list[int] = []
        self.on_pc = True

    async def transcribe(self, pcm, rate, language=None):
        self.heard.append(len(pcm))
        return self.lines.pop(0) if self.lines else ""


class FakeVoice:
    def __init__(self):
        self.said: list[str] = []

    def synth(self, text):
        self.said.append(text)
        return Audio(b"\x01\x00" * 1600, 16000)  # 0.1 s


class ScriptDetector:
    """Says "start" and "end" when told to; otherwise nothing."""

    def __init__(self):
        self.next: list[str | None] = []
        self.speaking = False

    def feed(self, pcm):
        change = self.next.pop(0) if self.next else None
        if change == "start":
            self.speaking = True
        elif change == "end":
            self.speaking = False
        return change

    def reset(self):
        self.speaking = False


def talk_harness(backend, **settings):
    """The live session harness of test_live_session, with this backend and no session-side detector."""
    h = make(echo=False, detector=False, **settings)
    deps = dataclasses.replace(h.deps, backend=backend)
    h.session = LiveSession(deps)
    h.session.tools.confirm_grace_s = 0.05
    h.deps, h.backend = deps, backend
    return h


async def speak_line(h, detector):
    """The user says one line: speech starts, goes on, ends."""
    detector.next = ["start", None, None, "end"]
    for _ in range(4):
        h.mic.feed(CHUNK)
    await asyncio.sleep(0)


def wav(seconds=0.1, rate=24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x10" * int(rate * seconds))  # loud enough not to be trimmed as silence
    return buf.getvalue()


# --------------------------------------------------------------------------- the text protocol


TOOLS = {t.name: t for t in (
    ToolSpec("look", "Read the screen.", {"type": "object", "properties": {}}),
    ToolSpec("act", "Click or type.", {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["click", "type"]}, "text": {"type": "string", "description": "What"}},
        "required": ["action"]}),
    ToolSpec("task", "A background job.", {"type": "object", "properties": {"op": {"type": "string"}}},
             blocking=False),
)}


def test_the_parser_splits_speech_from_the_first_call_even_across_pieces():
    p = CallParser()
    text = 'Opening Notepad. <ca' 'll>{"name": "act", "args": {"action": "click"}}</ca' 'll> and more'
    out = []
    for i in range(0, len(text), 3):
        out += p.feed(text[i: i + 3])
    said = "".join(t for k, t in out if k == "say")
    calls = [t for k, t in out if k == "call"]
    assert said == "Opening Notepad. " and len(calls) == 1 and p.done
    assert parse_call(calls[0], TOOLS) == ("act", {"action": "click"})
    assert p.feed("ignored") == [] and p.end() == []


def test_the_parser_reads_qwen_tool_calls_and_an_unclosed_call_at_the_end():
    p = CallParser()
    out = p.feed('<tool_call>{"name": "look", "arguments": "{}"}</tool_call>')
    assert out == [("call", '{"name": "look", "arguments": "{}"}')]
    assert parse_call(out[0][1], TOOLS) == ("look", {})
    p = CallParser()
    assert p.feed('Sure. <call>{"name": "look"') == [("say", "Sure. ")]
    assert p.end() == [("call", '{"name": "look"')]
    p = CallParser()
    assert p.feed("I am < 3 metres away <") == [("say", "I am < 3 metres away ")]
    assert p.end() == [("say", "<")]


def test_a_call_that_cannot_be_read_says_why():
    for raw, why in (("not json", "not JSON"), ('{"name": "fly"}', "no tool called"), ('{"args": {}}', "names no tool"),
                     ('{"name": "act", "args": [1]}', "not a JSON object")):
        with pytest.raises(ValueError, match=why):
            parse_call(raw, TOOLS)
    assert parse_call('```json\n{"tool": "look", "parameters": {}}\n```', TOOLS) == ("look", {})
    assert bare_call('{"name": "look", "args": {}}', TOOLS) == ("look", {})
    assert bare_call("Hello there.", TOOLS) is None


def test_sentences_are_spoken_as_soon_as_they_end():
    assert whole_sentences("Opening Notepad. Then I") == len("Opening Notepad.")
    assert whole_sentences("Still going") == 0
    assert whole_sentences("Version 3.5 is out") == 0
    assert whole_sentences("سأفتح المفكرة؟ ثم") > 0
    long = "word " * 60
    assert 40 < whole_sentences(long) <= 200


def test_the_protocol_lists_every_tool_and_its_arguments():
    text = tool_protocol(list(TOOLS.values()))
    assert '<call>{"name": "TOOL_NAME"' in text and "read aloud" in text
    assert "- act: Click or type." in text and 'action ("click" | "type")' in text and "text (string, optional): What" in text
    assert "runs in the background" in text  # task is not blocking


# --------------------------------------------------------------------------- which parts each provider gets


def plan(provider, keys=None, **settings):
    s = Settings(provider=provider, **settings)
    k = Keys(keys or {})
    return s, k, voice_parts.hear_part(s, k), voice_parts.speak_part(s, k)


def test_claude_has_no_speech_of_its_own_so_it_hears_with_whisper_on_this_pc_and_speaks_with_windows(monkeypatch):
    s, k, hear, speak = plan("anthropic:claude-opus-5-5")
    assert hear.problem and "Groq" in hear.hint  # nothing to hear with: the guide names the ways
    assert engines.conversation_engine(s, k) == "own"
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)
    s, k, hear, speak = plan("anthropic:claude-opus-5-5")
    assert (hear.engine, hear.on_pc, speak.engine) == ("local", True, "windows")
    assert not voice_parts.stays_on_pc(s, k), "Claude itself is online"


def test_claude_with_a_saved_groq_key_hears_through_groq():
    s, k, hear, speak = plan("anthropic:claude-opus-5-5", {"groq": GROQ_KEY})
    assert (hear.engine, hear.model, speak.engine) == ("groq", "whisper-large-v3-turbo", "windows")


def test_groq_hears_and_speaks_itself():
    s, k, hear, speak = plan("groq:qwen/qwen3.8-27b", {"groq": GROQ_KEY})
    assert (hear.engine, speak.engine) == ("groq", "groq") and hear.paid and speak.paid


def test_openrouter_hears_through_its_own_whisper():
    s, k, hear, speak = plan("openrouter:anthropic/claude-opus-5.5", {"openrouter": "sk-or-test-0123456789"})
    assert (hear.engine, hear.model, speak.engine) == ("openrouter", "openai/whisper-large-v3", "windows")


def test_a_model_on_this_pc_never_sends_the_voice_online_by_itself(monkeypatch):
    s, k, hear, speak = plan("ollama:qwen3-vl:8b", {"groq": GROQ_KEY, "gemini": "AIzaTestKey0123456789"})
    assert hear.problem, "a saved cloud key is not used for a model on this PC"
    assert "speech server" in hear.hint
    assert engines.conversation_engine(s, k) == "own"
    s.live_engine = "gemini"
    assert engines.conversation_engine(s, k) == "own", "not even when Gemini Live is chosen"
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)
    s, k, hear, speak = plan("ollama:qwen3-vl:8b", {"groq": GROQ_KEY})
    assert (hear.engine, speak.engine) == ("local", "windows") and voice_parts.stays_on_pc(s, k)
    lines = voice_parts.describe(s, k)
    assert any("Everything stays on this PC" in line for line in lines)
    assert any("slower" in line for line in lines)
    s.live_hear = "groq"  # the user's own choice: allowed, and said
    assert voice_parts.hear_part(s, k).engine == "groq" and not voice_parts.stays_on_pc(s, k)
    assert any("gets your voice or the answers online" in line for line in voice_parts.describe(s, k))


def test_a_speech_server_on_this_pc_hears_and_speaks_for_a_local_model():
    urls = {"speech": "http://localhost:8000/v1"}
    s, k, hear, speak = plan("lmstudio:qwen/qwen3-vl-8b", base_urls=urls, live_speak="server:af_heart@kokoro")
    assert (hear.engine, hear.on_pc, speak.engine, speak.model) == ("server", True, "server", "af_heart@kokoro")
    assert voice_parts.stays_on_pc(s, k)
    s, k, hear, _ = plan("ollama:qwen3-vl:8b", base_urls={"speech": "https://speech.example.com/v1"})
    assert hear.problem, "a speech server elsewhere is not picked by itself for a model on this PC"
    s, k, hear, _ = plan("ollama:qwen3-vl:8b", live_hear="server")
    assert hear.problem and "address" in hear.problem


def test_gemini_and_openai_keep_their_own_speech_to_speech_models():
    s, k, *_ = plan("gemini:gemini-4-hydrogen", {"gemini": "AIzaTestKey0123456789"})
    assert engines.conversation_engine(s, k) == "gemini" and engines.engine_choices(s, k) == ["auto", "own"]
    s.live_engine = "own"
    assert engines.conversation_engine(s, k) == "own" and engines.conversation_vendor(s, k) == ""
    s, k, *_ = plan("anthropic:claude-opus-5-5", {"openai": "sk-test-0123456789abc"}, live_engine="openai")
    assert engines.conversation_engine(s, k) == "openai"
    assert engines.engine_choices(s, k) == ["auto", "openai"]
    assert any("You have a saved OpenAI key" in line for line in voice_parts.describe(Settings(
        provider="anthropic:claude-opus-5-5"), k))
    s.live_engine = "gemini"  # chosen, but no Gemini key: the provider's own model
    assert engines.conversation_engine(s, k) == "own"
    assert engines.conversation_engine(Settings(provider="demo:"), k) == ""


def test_what_the_paid_parts_cost():
    assert voice_parts.hear_cost("groq")(2.0) == pytest.approx(10 / 3600 * 0.04)  # billed 10 s at least
    assert voice_parts.hear_cost("local") is None and voice_parts.speak_cost("windows") is None
    english = voice_parts.speak_cost("groq")("Hello there")
    arabic = voice_parts.speak_cost("groq")("مرحبا بكم")
    assert english == pytest.approx(11 * 22e-6) and arabic == pytest.approx(9 * 40e-6)
    assert voice_parts.chat_cost(Settings(provider="ollama:qwen3-vl:8b"))("x", Usage(10_000, 1000)) == 0.0
    assert voice_parts.chat_cost(Settings(provider="anthropic:claude-opus-5-5"))(
        "claude-opus-5-5", Usage(10_000, 1000)) > 0


def test_groq_voices_pick_english_or_arabic_and_send_200_characters_at_most():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        assert request.headers["authorization"] == f"Bearer {GROQ_KEY}"
        return httpx.Response(200, content=wav())

    transport = httpx.MockTransport(handler)
    windows = FakeVoice()
    voice = voice_parts.GroqVoice(GROQ_KEY, windows=windows, transport=transport)
    audio = voice.synth("Hello. " + "this is a long sentence " * 12)
    assert audio.rate == 24000 and audio.pcm
    assert {b["model"] for b in sent} == {"canopylabs/orpheus-v1-english"} and len(sent) >= 2
    assert all(len(b["input"]) <= 200 and b["voice"] == "autumn" for b in sent)
    sent.clear()
    voice.synth("سأفتح لك المفكرة الآن")
    assert sent[0]["model"] == "canopylabs/orpheus-arabic-saudi" and sent[0]["voice"] == "noura"
    sent.clear()
    voice.synth("Привет, как дела")  # no Groq voice for Russian: the Windows voice
    assert not sent and windows.said == ["Привет, как дела"]
    french = voice_parts.GroqVoice(GROQ_KEY, windows=windows, transport=transport, language="fr")
    french.synth("Bonjour à tous")
    assert not sent, "English Orpheus would read French badly"


def test_the_factory_builds_each_providers_parts_without_touching_the_network():
    from voxling.voice.stt import OpenAITranscription

    s = Settings(provider="groq:qwen/qwen3.8-27b")
    backend = voice_parts.make_cascade_backend(s, Keys({"groq": GROQ_KEY}), windows=FakeVoice())
    assert isinstance(backend.hear, OpenAITranscription) and backend.hear.base_url.endswith("groq.com/openai/v1")
    assert isinstance(backend.speak, voice_parts.GroqVoice) and backend.fallback_voice is not None
    assert backend.name == "groq-talk:qwen/qwen3.8-27b" and not backend.stays_on_pc
    with pytest.raises(ProviderError) as err:
        voice_parts.make_cascade_backend(Settings(provider="anthropic:claude-opus-5-5"), Keys())
    assert "nothing to hear you with" in str(err.value) and err.value.hint
    s = Settings(provider="anthropic:claude-opus-5-5")
    with pytest.raises(ProviderError):
        voice_parts.make_cascade_backend(s, Keys({"groq": GROQ_KEY}), windows=None, chat=ScriptChat([""]))


# --------------------------------------------------------------------------- whole conversations


def claude_backend(chat, hearing, voice, detector, keys=None, **settings):
    s = Settings(provider="anthropic:claude-opus-5-5", **settings)
    return voice_parts.make_cascade_backend(s, Keys(keys or {"groq": GROQ_KEY}), chat=chat, hearing=hearing,
                                            voice=voice, windows=None, detector=detector)


def test_a_conversation_with_claude_hears_calls_a_tool_and_answers_aloud():
    async def main():
        chat = ScriptChat(['Let me look. <call>{"name": "look", "args": {}}</call>',
                           "I can see your screen. Anything else?"])
        hearing, voice, detector = FakeHearing(["What is on my screen?"]), FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, hearing, voice, detector))
        await h.session.start()
        assert "<call>" in chat.replies[0] and h.backend.name == "anthropic-talk:claude-opus-5-5"
        await speak_line(h, detector)
        await until(lambda: len(chat.calls) >= 2 and voice.said[-1:] == ["Anything else?"])
        await until(lambda: any(c[0] == "voxling" and c[2] for c in h.ev.captions))
        assert ("you", "What is on my screen?", True) in h.ev.captions
        first = chat.calls[0]
        assert first[0].role == "system" and "<call>" in first[0].text and "- look:" in first[0].text
        assert first[-1].role == "user" and first[-1].text.endswith("What is on my screen?")
        second = chat.calls[1]
        assert second[-2].role == "assistant" and "<call>" in second[-2].text
        assert "[result of look]" in second[-1].text
        assert voice.said == ["Let me look.", "I can see your screen.", "Anything else?"]
        assert h.speaker.played and all(len(p) <= 24000 * 2 * 0.2 for p in h.speaker.played)
        # Claude's calls cost money: counted in the conversation and booked once each in the ledger.
        assert h.session.usage.cost_usd() > 0
        charges = [c for c in spending.ledger().charges() if c.kind == "conversation"]
        assert len([c for c in charges if c.model == "anthropic:claude-opus-5-5"]) == 2
        # ... and hearing through Groq (the saved key) is booked by the session as this conversation's
        assert [c.model for c in charges if c.model.startswith("anthropic-talk")] == ["anthropic-talk:claude-opus-5-5"]
        await h.session.stop("user")

    run(main())


def test_a_conversation_with_groq_hears_and_speaks_through_groq():
    async def main():
        posted = []

        def handler(request: httpx.Request) -> httpx.Response:
            posted.append(request.url.path)
            if request.url.path.endswith("/audio/transcriptions"):
                return httpx.Response(200, json={"text": "Open Notepad please."})
            return httpx.Response(200, content=wav())

        transport = httpx.MockTransport(handler)
        from voxling.voice.stt import OpenAITranscription

        hearing = OpenAITranscription("groq", "whisper-large-v3-turbo", GROQ_KEY, voice_parts.GROQ_BASE,
                                      client=httpx.AsyncClient(transport=transport))
        voice = voice_parts.GroqVoice(GROQ_KEY, transport=transport)
        chat = ScriptChat(["Sure, I can do that. Which one?"], vendor="groq", model="qwen/qwen3.8-27b")
        detector = ScriptDetector()
        s = Settings(provider="groq:qwen/qwen3.8-27b")
        backend = voice_parts.make_cascade_backend(s, Keys({"groq": GROQ_KEY}), chat=chat, hearing=hearing,
                                                   voice=voice, windows=None, detector=detector)
        h = talk_harness(backend)
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: posted.count("/openai/v1/audio/speech") >= 2)
        await until(lambda: h.speaker.played)
        assert [p for p in posted if not p.endswith("/models")][0] == "/openai/v1/audio/transcriptions"
        assert ("you", "Open Notepad please.", True) in h.ev.captions
        await until(lambda: h.session.usage.extra_usd > 0)  # Groq's hearing and voices are paid
        await h.session.stop("user")

    run(main())


def test_a_conversation_with_ollama_stays_on_this_pc_even_in_private_mode(monkeypatch):
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)

    async def main():
        chat = ScriptChat(["Hello! How can I help?"], vendor="ollama", model="qwen3-vl:8b")
        hearing, voice, detector = FakeHearing(["Hi there"]), FakeVoice(), ScriptDetector()
        s = Settings(provider="ollama:qwen3-vl:8b")
        backend = voice_parts.make_cascade_backend(s, Keys(), chat=chat, hearing=hearing, voice=None,
                                                   windows=voice, detector=detector)
        assert backend.stays_on_pc and backend.speak is voice
        private.start(local=True)  # private, on this PC only: this one may still start
        h = talk_harness(backend)
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said == ["Hello!", "How can I help?"])
        await until(lambda: any(c[0] == "voxling" and c[2] for c in h.ev.captions))
        assert h.session.usage.cost_usd() == 0
        assert not spending.ledger().charges()
        await h.session.stop("user")

    run(main())


def test_a_cloud_conversation_does_not_start_in_private_mode_on_this_pc():
    async def main():
        backend = claude_backend(ScriptChat(["Hi."]), FakeHearing([]), FakeVoice(), ScriptDetector())
        private.start(local=True)
        h = talk_harness(backend)
        with pytest.raises(private.CloudBlocked):
            await h.session.start()

    run(main())


def test_speaking_over_an_answer_stops_it_and_the_next_line_is_answered():
    async def main():
        gate = asyncio.Event()  # the first sentence comes, then the answer waits: it is still being written
        chat = ScriptChat(["This is a long answer. It goes on and on. And on.", "Okay, stopping."], gate=gate,
                          pause_at=28)
        hearing, voice, detector = FakeHearing(["Tell me a story", "Stop"]), FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, hearing, voice, detector))
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said == ["This is a long answer."])
        await speak_line(h, detector)
        await until(lambda: len(chat.calls) == 2)
        gate.set()
        await until(lambda: "Okay, stopping." in voice.said)
        second = chat.calls[1]
        assert any(m.role == "assistant" and "cut off" in m.text for m in second)
        assert second[-1].text.endswith("Stop")
        assert h.speaker.flushes >= 1
        await h.session.stop("user")

    run(main())


def test_esc_twice_stops_the_answer_being_written():
    async def main():
        gate = asyncio.Event()
        chat = ScriptChat(["First sentence. Second sentence that never comes."], gate=gate)
        hearing, voice, detector = FakeHearing(["Go"]), FakeVoice(), ScriptDetector()
        backend = claude_backend(chat, hearing, voice, detector)
        h = talk_harness(backend)
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: len(chat.calls) == 1)
        h.session.stop_actions()
        await until(lambda: chat.closed == 1)
        gate.set()
        await asyncio.sleep(0.05)
        assert voice.said == [] and not backend.busy
        await h.session.stop("user")

    run(main())


def test_a_reply_to_a_cough_is_cut_and_says_whether_there_was_one():
    """The session waits for the end of a reply it cut, and for nothing when there was none."""

    async def main():
        gate = asyncio.Event()
        chat = ScriptChat(["Bless you! Shall I go on?"], gate=gate)
        hearing, voice, detector = FakeHearing(["Achoo"]), FakeVoice(), ScriptDetector()
        backend = claude_backend(chat, hearing, voice, detector)
        h = talk_harness(backend)
        await h.session.start()
        assert backend.cut_reply() is False
        await speak_line(h, detector)
        await until(lambda: len(chat.calls) == 1)
        assert backend.cut_reply() is True
        await until(lambda: chat.closed == 1)
        gate.set()
        await asyncio.sleep(0.05)
        assert voice.said == [] and backend.cut_reply() is False
        await h.session.stop("user")

    run(main())


def test_a_reminder_that_arrives_while_the_answer_is_coming_is_not_passed_on():
    async def main():
        gate = asyncio.Event()
        chat = ScriptChat(["Done."], gate=gate)
        backend = claude_backend(chat, FakeHearing(["Do it"]), FakeVoice(), ScriptDetector())
        h = talk_harness(backend)
        await h.session.start()
        await speak_line(h, backend._vad)
        await until(lambda: len(chat.calls) == 1)
        await backend.send_text(REPLY_TEXT)
        gate.set()
        await until(lambda: not backend.busy)
        await asyncio.sleep(0.05)
        assert len(chat.calls) == 1
        await backend.send_text("Type hello")  # typed text is always answered
        await until(lambda: len(chat.calls) == 2)
        await h.session.stop("user")

    run(main())


def test_a_model_that_cannot_see_pictures_goes_on_without_them():
    async def main():
        chat = ScriptChat(["I hear you."], fail_pictures=True)
        hearing, voice, detector = FakeHearing(["Hello"]), FakeVoice(), ScriptDetector()
        backend = claude_backend(chat, hearing, voice, detector)
        h = talk_harness(backend)
        await h.session.start()
        await backend.send_frame(b"\xff\xd8jpeg")
        await speak_line(h, detector)
        await until(lambda: voice.said == ["I hear you."])
        assert len(chat.calls) == 2 and chat.calls[0][-1].images and not chat.calls[1][-1].images
        assert backend.vision is False
        await h.session.stop("user")

    run(main())


def test_an_unreadable_call_is_asked_for_again_and_a_short_sound_is_not_a_line():
    async def main():
        chat = ScriptChat(['<call>{"name": "fly"}</call>', '<call>{"name": "look", "args": {}}</call>', "All done."])
        hearing, voice, detector = FakeHearing(["Look please"]), FakeVoice(), ScriptDetector()
        backend = claude_backend(chat, hearing, voice, detector)
        h = talk_harness(backend)
        await h.session.start()
        detector.next = ["start", "end"]  # 200 ms: a cough, not a line
        h.mic.feed(CHUNK)
        h.mic.feed(CHUNK)
        await asyncio.sleep(0.05)
        assert hearing.heard == []
        await speak_line(h, detector)
        await until(lambda: voice.said == ["All done."])
        assert 'no tool called "fly"' in chat.calls[1][-1].text
        assert "[result of look]" in chat.calls[2][-1].text
        await h.session.stop("user")

    run(main())


def test_the_settings_note_says_what_a_conversation_uses(monkeypatch):
    monkeypatch.setattr("voxling.voice.stt.local_available", lambda: True)
    note = engines.note(Settings(provider="ollama:qwen3-vl:8b"), Keys())
    assert "Ollama" in note and "Whisper on this PC" in note and "Windows voices" in note
    assert "slower" in note and "Everything stays on this PC" in note
    note = engines.note(Settings(provider="gemini:gemini-4-hydrogen"), Keys({"gemini": "AIzaTestKey0123456789"}))
    assert note == "Conversations use Google Gemini, your chosen provider."


def test_a_very_long_line_is_heard_in_pieces_without_losing_the_rest(monkeypatch):
    monkeypatch.setattr("voxling.brain.live.cascade.MAX_LINE_S", 0.5)

    async def main():
        chat = ScriptChat(["Got it."])
        hearing, voice, detector = FakeHearing(["part one", "part two"]), FakeVoice(), ScriptDetector()
        backend = claude_backend(chat, hearing, voice, detector)
        h = talk_harness(backend)
        await h.session.start()
        detector.next = ["start"] + [None] * 8 + ["end"]
        for _ in range(10):
            h.mic.feed(CHUNK)
        await until(lambda: voice.said == ["Got it."])
        assert len(hearing.heard) == 2 and len(chat.calls) == 1, "one answer, after the whole line"
        assert chat.calls[0][-1].text.endswith("part one\n\npart two")
        await h.session.stop("user")

    run(main())


def test_whisper_on_this_pc_uses_a_model_that_is_already_downloaded(tmp_path):
    assert voice_parts.cached_whisper(str(tmp_path)) == ""
    for repo in ("Systran/faster-whisper-small", "Systran/faster-whisper-large-v3"):
        snap = tmp_path / ("models--" + repo.replace("/", "--")) / "snapshots" / "abc"
        snap.mkdir(parents=True)
        (snap / "model.bin").write_bytes(b"x")
    assert voice_parts.cached_whisper(str(tmp_path)) == "large-v3", "the most accurate one already here"
    (tmp_path / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo" / "snapshots" / "d").mkdir(parents=True)
    assert voice_parts.cached_whisper(str(tmp_path)) == "large-v3", "a download that never finished does not count"


# --------------------------------------------------------------------------- what a step with a tool costs


def sse(pieces, usage):
    rows = [{"choices": [{"delta": {"content": p}}]} for p in pieces]
    rows += [{"choices": [{"delta": {}, "finish_reason": "stop"}]}, {"choices": [], "usage": usage}]
    return "".join(f"data: {json.dumps(r)}\n\n" for r in rows).encode() + b"data: [DONE]\n\n"


@pytest.mark.parametrize("provider", ["groq:qwen/qwen3.6-27b", "openrouter:google/gemini-3.5-flash",
                                      "openai-compatible:big-model"])
def test_a_step_with_a_tool_is_booked_at_its_real_cost(provider):
    from voxling.brain.providers.compatible import CompatibleProvider

    vendor, model = provider.split(":", 1)
    asked = []

    def reply(request):
        asked.append(json.loads(request.content))
        pieces = ["Let me ", 'look. <call>{"name": "look", ', '"args": {}}</call>', "\n[result of look] nothing"] \
            if len(asked) == 1 else ["Done."]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse(pieces, {"prompt_tokens": 9000, "completion_tokens": 30}))

    async def main():
        chat = CompatibleProvider(vendor, model, base_url="https://api.example.com/v1", key="test-key",
                                  transport=httpx.MockTransport(reply))
        hearing, voice, detector = FakeHearing(["What is on my screen?"]), FakeVoice(), ScriptDetector()
        s = Settings(provider=provider, base_urls={"openai-compatible": "https://api.example.com/v1"})
        backend = voice_parts.make_cascade_backend(s, Keys({"groq": GROQ_KEY}), chat=chat, hearing=hearing, voice=voice,
                                                   windows=None, detector=detector)
        h = talk_harness(backend)
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said[-1:] == ["Done."])
        booked = [c for c in spending.ledger().charges() if c.model == provider]
        assert [(c.tokens_in, c.tokens_out) for c in booked] == [(9000, 30)] * 2
        assert voice.said == ["Let me look.", "Done."]  # what came after the call is read, never said
        await h.session.stop("user")

    run(main())


def test_a_model_that_goes_on_writing_after_its_call_is_cut_off(monkeypatch):
    monkeypatch.setattr("voxling.brain.live.cascade.USAGE_WAIT_S", 0.05)

    class Rambler(ScriptChat):
        async def stream(self, messages, *, max_tokens=1200, effort="low"):
            async for piece in super().stream(messages, max_tokens=max_tokens, effort=effort):
                yield piece
            while len(self.calls) == 1:
                yield "and "
                await asyncio.sleep(0.005)

    async def main():
        chat = Rambler(['<call>{"name": "look", "args": {}}</call>', "Done."])
        hearing, voice, detector = FakeHearing(["Look please"]), FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, hearing, voice, detector))
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said == ["Done."])
        assert chat.closed == 2
        await h.session.stop("user")

    run(main())


@pytest.mark.parametrize("reply, said", [
    ('{"name": "look", "args": {}}', []),
    ('```json\n{"name": "look", "args": {}}\n```', []),
    ('```\n<call>{"name": "look", "args": {}}</call>\n```', []),
    ("{Smiling} Hello there.", ["Smiling Hello there."]),  # held only until it is clear; the voice leaves braces out
])
def test_a_call_without_its_tags_is_run_and_never_read_aloud(reply, said):
    async def main():
        chat = ScriptChat([reply, "All done."])
        hearing, voice, detector = FakeHearing(["Look please"]), FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, hearing, voice, detector))
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said == (said or ["All done."]))
        assert not any('"name"' in c[1] or "```" in c[1] for c in h.ev.captions)
        if not said:
            assert "[result of look]" in chat.calls[1][-1].text
            assert "<call>" in chat.calls[1][-2].text  # it sees its own call written the way it should be
        await h.session.stop("user")

    run(main())


def test_a_call_without_tags_that_cannot_be_read_is_asked_for_again():
    async def main():
        chat = ScriptChat(['{"name": "fly", "args": {}}', "Sorry, I can't do that."])
        hearing, voice, detector = FakeHearing(["Fly please"]), FakeVoice(), ScriptDetector()
        h = talk_harness(claude_backend(chat, hearing, voice, detector))
        await h.session.start()
        await speak_line(h, detector)
        await until(lambda: voice.said == ["Sorry, I can't do that."])
        assert 'no tool called "fly"' in chat.calls[1][-1].text
        await h.session.stop("user")

    run(main())
