"""The macOS guide uses only fakes for all audio, screen and network I/O."""
from __future__ import annotations

import asyncio
from datetime import datetime
import threading

import pytest

from voxling.brain.live.base import LiveEvent, LivePrices, LiveUsage
from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
from voxling.core.types import Frame
from voxling.mac import live
from voxling.voice.stream import EchoGuard

KEY = "inert-test-key"
PCM = b"\x00\x00" * 640


class Speaker(FakeSpeaker):
    def pending_ms(self):
        return 0.0

    def echo_reference(self):
        return self.playing, self.level()


class Harness:
    def __init__(self, monkeypatch, backend=None, mic=None):
        self.backend = backend or FakeLiveBackend()
        self.mic = mic or FakeMic()
        self.speaker = Speaker()
        self.events = []
        self.config = {}
        self.mic_error = None
        self.charges = []

        def make_backend(**kwargs):
            self.config.update(kwargs)
            return self.backend

        def make_mic(*, on_error):
            self.mic_error = on_error
            return self.mic

        monkeypatch.setattr(live, "GeminiLiveBackend", make_backend)
        monkeypatch.setattr(
            live.spending, "record",
            lambda *args, **kwargs: self.charges.append((args, kwargs, live.spending.current_conversation())),
        )
        monkeypatch.setattr(live, "MicStream", make_mic)
        monkeypatch.setattr(live, "SpeakerStream", lambda: self.speaker)
        monkeypatch.setattr(live, "EchoGuard", lambda: EchoGuard(mode="headphones"))
        monkeypatch.setattr(live, "make_judge", lambda: None)  # tests/test_mac_sounds.py has them

    def guide(self, capture=None, key=KEY, language="French", dialect="match", provider="gemini"):
        return live.LiveGuide(
            key, lambda *event: self.events.append(event), capture, language=language, dialect=dialect,
            provider=provider,
        )

    async def listening(self):
        await until(lambda: ("status", "Listening…") in self.events)

    def assert_closed(self):
        assert self.backend.closed
        assert not self.mic.running
        assert self.speaker.stopped


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.005)


def test_read_only_voice_turn_and_interruption(monkeypatch):
    h = Harness(monkeypatch)

    async def main():
        guide = h.guide()
        assert not h.backend.connected
        assert not h.mic.running
        assert not h.speaker.started
        task = asyncio.create_task(guide.run())
        await h.listening()
        assert callable(h.config.pop("connect"))  # tests/test_mac_voice_route.py
        assert h.config == {"api_key": KEY, "language": "fr-FR", "web_search": False}
        assert h.backend.tools == []
        assert f"{datetime.now():%A %d %B %Y}" in h.backend.system  # "tomorrow" means nothing without it
        assert "Speak French for the whole conversation" in h.backend.system
        h.mic.feed(PCM)
        await until(lambda: h.backend.audio == [PCM])

        for event in (
            LiveEvent("transcript_in", text="Où"),
            LiveEvent("transcript_in", text=" cliquer ?", final=True),
            LiveEvent("audio", audio=b"voice"),
            LiveEvent("transcript_out", text="Dans le menu.", final=True),
            FakeLiveBackend.tool_call("forged", "act", command="click 1 1"),
            LiveEvent("interrupted"),
        ):
            h.backend.push(event)
        await until(lambda: h.speaker.flushes == 1)
        assert ("heard", "Où cliquer ?") in h.events
        assert ("final_input", "Où cliquer ?") in h.events
        assert ("reply", "Dans le menu.") in h.events
        assert h.speaker.played == [b"voice"]
        assert h.backend.frames == []
        # Nobody here can run a tool, so nothing ran, and the model hears that.
        await until(lambda: h.backend.tool_results)
        assert h.backend.result("forged")["ok"] is False
        thread = threading.Thread(target=guide.stop)
        thread.start()
        await asyncio.wait_for(task, timeout=1)
        thread.join()
        h.assert_closed()
        assert h.events[-1] == ("status", live.STOPPED)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("language", "dialect", "api_language", "instruction"),
    [
        ("Arabic", "egyptian", "ar-XA", "In Arabic, speak Egyptian Arabic every time"),
        ("ar", "match", "ar-XA", "speak the same Arabic dialect the user speaks"),
        ("fr", "egyptian", "fr-FR", "Speak French for the whole conversation"),
    ],
)
def test_voice_dialect_is_applied_only_to_arabic(monkeypatch, language, dialect, api_language, instruction):
    h = Harness(monkeypatch)

    async def main():
        guide = h.guide(language=language, dialect=dialect)
        task = asyncio.create_task(guide.run())
        await h.listening()
        guide.stop()
        await asyncio.wait_for(task, timeout=1)
        assert h.config["language"] == api_language
        assert instruction in h.backend.system
        if api_language == "fr-FR":
            assert "Egyptian" not in h.backend.system

    asyncio.run(main())


def test_stop_before_run_leaves_network_audio_and_screen_untouched(monkeypatch):
    h = Harness(monkeypatch)

    def no_capture():
        pytest.fail("A stopped guide tried to capture the screen")

    guide = h.guide(no_capture)
    guide.stop()
    asyncio.run(guide.run())
    assert not h.config
    assert not h.backend.connected
    assert not h.mic.starts
    assert not h.speaker.started
    assert h.events == [("status", live.STOPPED)]


def test_stop_while_connecting_cancels_connection_without_opening_audio(monkeypatch):
    class ConnectingBackend(FakeLiveBackend):
        async def connect(self, *_):
            self.waiting = True
            try:
                await asyncio.Future()
            finally:
                self.cancelled = True

    h = Harness(monkeypatch, backend=ConnectingBackend())

    async def main():
        guide = h.guide()
        task = asyncio.create_task(guide.run())
        await until(lambda: getattr(h.backend, "waiting", False))
        guide.stop()
        await asyncio.wait_for(task, timeout=1)
        assert h.backend.cancelled
        assert not h.mic.starts
        assert not h.speaker.started
        h.assert_closed()

    asyncio.run(main())


def test_slow_device_open_is_cleaned_up_even_after_stop_returns(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    class SlowMic(FakeMic):
        def start(self, on_chunk, on_level=None):
            entered.set()
            release.wait(2)
            super().start(on_chunk, on_level)

    h = Harness(monkeypatch, mic=SlowMic())

    async def main():
        guide = h.guide()
        task = asyncio.create_task(guide.run())
        try:
            await until(entered.is_set)
            guide.stop()
            await asyncio.wait_for(task, timeout=1)
            h.assert_closed()
        finally:
            release.set()
        await until(lambda: h.mic.starts and not h.mic.running)
        assert not h.backend.audio

    asyncio.run(main())


def test_screen_capture_only_for_opt_in_and_stops_with_voice_warning(monkeypatch):
    h = Harness(monkeypatch)
    captured_threads = []
    screen = Frame(b"fake-jpeg", 1, 1, (0, 0, 1, 1))

    def capture():
        captured_threads.append(threading.get_ident())
        if len(captured_threads) > 1:
            raise OSError("permission lost")
        return screen

    async def main():
        guide = h.guide(capture)
        task = asyncio.create_task(guide.run())
        await until(lambda: h.backend.frames == [screen.jpeg])
        assert captured_threads[0] != threading.get_ident()
        await until(lambda: ("status", "Screen sharing stopped. Voice can continue.") in h.events)
        assert h.mic.running
        guide.stop()
        await asyncio.wait_for(task, timeout=1)
        h.assert_closed()

    asyncio.run(main())


@pytest.mark.parametrize("reason", ["quiet", "time limit", "estimated cost limit"])
def test_limits_end_the_conversation(monkeypatch, reason):
    h = Harness(monkeypatch)
    if reason == "time limit":
        monkeypatch.setattr(live, "DURATION_S", 0.05)
    if reason == "quiet":
        monkeypatch.setattr(live, "SILENCE_S", 0.05)

    async def main():
        guide = h.guide()
        task = asyncio.create_task(guide.run())
        await h.listening()
        if reason == "estimated cost limit":
            h.backend.push(LiveEvent("usage", usage=LiveUsage(extra_usd=0.49)))
            h.backend.push(LiveEvent("usage", usage=LiveUsage(extra_usd=0.51)))
        await asyncio.wait_for(task, timeout=1)
        h.assert_closed()
        assert reason in h.events[-1][1]
        if reason == "estimated cost limit":
            assert ("usage", "Estimated cost $1.0000") in h.events

    asyncio.run(main())


def test_provider_connection_failure_scrubs_key_and_never_opens_mic(monkeypatch):
    h = Harness(monkeypatch, backend=FakeLiveBackend(fail_connect=f"Key {KEY} was rejected."))
    asyncio.run(h.guide().run())
    assert not h.mic.starts
    assert not h.speaker.started
    assert KEY not in str(h.events)
    assert any(kind == "error" and "rejected" in value for kind, value in h.events)
    h.assert_closed()


def test_device_loss_ends_with_macos_permission_guidance(monkeypatch):
    h = Harness(monkeypatch)

    async def main():
        task = asyncio.create_task(h.guide().run())
        await h.listening()
        await asyncio.to_thread(h.mic_error, "Windows error from shared mic")
        await asyncio.wait_for(task, timeout=1)
        assert ("error", live.MIC_ERROR) in h.events
        h.assert_closed()

    asyncio.run(main())


def test_arabic_has_a_provider_tag_and_spoken_language_instruction(monkeypatch):
    h = Harness(monkeypatch)

    async def main():
        guide = h.guide(language="Arabic")
        task = asyncio.create_task(guide.run())
        await h.listening()
        assert h.config["language"] == "ar-XA"
        assert "Speak Arabic for the whole conversation" in h.backend.system
        guide.stop()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(main())


def test_backend_with_no_frame_support_never_captures(monkeypatch):
    h = Harness(monkeypatch, backend=FakeLiveBackend(max_fps=0))

    def no_capture():
        pytest.fail("An audio-only backend should never trigger a screen capture")

    async def main():
        guide = h.guide(capture=no_capture)
        task = asyncio.create_task(guide.run())
        await until(lambda: ("status", "Screen sharing is unavailable. Voice can continue.") in h.events)
        assert h.mic.running
        guide.stop()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(main())


def test_stop_remains_bounded_if_provider_close_stalls(monkeypatch):
    class SlowClose(FakeLiveBackend):
        async def close(self):
            await asyncio.Future()

    h = Harness(monkeypatch, backend=SlowClose())
    monkeypatch.setattr(live, "CLEANUP_S", 0.05)

    async def main():
        guide = h.guide()
        task = asyncio.create_task(guide.run())
        await h.listening()
        guide.stop()
        await asyncio.wait_for(task, timeout=1)
        assert not h.mic.running
        assert h.speaker.stopped
        assert ("error", "Some conversation resources could not close promptly.") in h.events

    asyncio.run(main())


def test_openai_reconnect_restores_language_and_never_replays_disconnected_audio(monkeypatch):
    class ReconnectingBackend(FakeLiveBackend):
        restore_note = None

        def __init__(self):
            super().__init__()
            self.context = []

        async def send_context(self, text):
            self.context.append(text)

    h = Harness(monkeypatch, backend=ReconnectingBackend())
    monkeypatch.setattr(live, "GeminiLiveBackend", lambda **kwargs: pytest.fail("Sent voice to Gemini"))

    def openai(**kwargs):
        assert callable(kwargs.pop("connect"))
        assert kwargs == {"api_key": KEY, "language": "en"}
        return h.backend

    monkeypatch.setattr(live, "OpenAIRealtimeBackend", openai)

    async def main():
        guide = h.guide(language="English", provider="openai")
        task = asyncio.create_task(guide.run())
        await h.listening()
        listening = h.events[-1]
        h.backend.push(LiveEvent("transcript_in", text="Write a draft in Arabic", final=True))
        await until(lambda: any("keep speaking English" in note for note in h.backend.context))
        h.backend.push(LiveEvent("reconnecting"))
        await until(lambda: ("status", "Reconnecting to OpenAI Realtime.") in h.events)
        h.mic.feed(PCM)
        assert "Keep speaking English" in h.backend.restore_note()
        h.backend.push(LiveEvent("ready", fresh=True))
        await until(lambda: h.events.count(listening) == 2)
        assert h.backend.audio == []
        h.backend.push(LiveEvent("transcript_in", text="Talk to me in French", final=True))
        await until(lambda: any("spoken to in French" in note for note in h.backend.context))
        h.backend.push(LiveEvent(
            "transcript_out", text="I can tell you what to do with the window you see.", final=True,
        ))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: any("Speak French to the user" in note for note in h.backend.texts))
        h.mic.feed(PCM)
        await until(lambda: h.backend.audio == [PCM])
        guide.stop()
        await asyncio.wait_for(task, timeout=1)
        h.assert_closed()

    asyncio.run(main())


def test_conversation_charges_keep_provider_prices_and_skip_already_booked_calls(monkeypatch):
    h = Harness(monkeypatch)
    h.backend.name = "openai-realtime:test"
    prices = LivePrices(in_text=2, in_audio=4, in_image=6, out_text=8, out_audio=10)
    monkeypatch.setattr(live, "OpenAIRealtimeBackend", lambda **kwargs: h.backend)

    async def main():
        task = asyncio.create_task(h.guide(provider="openai").run())
        await h.listening()
        h.backend.push(LiveEvent("usage", usage=LiveUsage(in_text=10_000, out_audio=3_000, prices=prices)))
        h.backend.push(LiveEvent("usage", usage=LiveUsage(extra_usd=0.96, booked=True)))
        await asyncio.wait_for(task, timeout=1)
        assert ("usage", "Estimated cost $1.0100") in h.events
        assert "estimated cost limit" in h.events[-1][1]

    asyncio.run(main())
    (args, kwargs, conversation), = h.charges
    assert args == ("conversation", "openai-realtime:test", 0.05)
    assert kwargs == {"tokens_in": 10_000, "tokens_out": 3_000}
    assert conversation > 0
