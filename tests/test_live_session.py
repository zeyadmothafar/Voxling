"""The live session: lifecycle, pumps, captions, states, pacing and the cost guard. All fakes."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from voxling.brain.live.base import LiveEvent, LiveUsage
from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
from voxling.brain.live.session import LiveDeps, LiveSession
from voxling.brain.loop import Outcome
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ProviderError
from tests.test_brain_loop import FakeCapture, FakeElements, FakeInput, FakeMonitor, FakeShell, ScriptProvider


# --------------------------------------------------------------------------- the harness (test_live_tools uses it too)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class LiveEventsRecorder:
    """LiveEvents + BrainEvents, recording everything. The pill waits for ``click`` unless ``answer`` is set."""

    def __init__(self) -> None:
        self.states: list[tuple[str, str]] = []
        self.levels: list[tuple[float, float]] = []
        self.captions: list[tuple[str, str, bool]] = []
        self.usages: list[dict] = []
        self.notices: list[tuple[str, str, str]] = []
        self.said: list[str] = []
        self.confirms: list[dict] = []
        self.targets: list[tuple[int, int, str]] = []
        self.inks: list[tuple[str, list[int]]] = []
        self.answer: bool | None = None
        self.pill: asyncio.Future | None = None
        self.pill_cancelled = 0

    def live_state(self, state, label=""):
        self.states.append((state, label))

    def voice_level(self, mic, speaker):
        self.levels.append((mic, speaker))

    def caption(self, who, text, final):
        self.captions.append((who, text, final))

    def live_usage(self, info):
        self.usages.append(info)

    def state(self, state, label=""):
        pass

    def target(self, x, y, label):
        self.targets.append((x, y, label))

    def release(self):
        pass

    def ink(self, shape, params, ttl_ms):
        self.inks.append((shape, params))

    def ink_clear(self):
        self.inks.append(("clear", []))

    def say(self, text):
        self.said.append(text)

    def task(self, view):
        pass

    def notice(self, level, message, hint=""):
        self.notices.append((level, message, hint))

    @staticmethod
    def _button(request, approved):
        """The recorder stands for the pill and for the guest card: a yes to a card is the press of its Yes button,
        which leaves the card's own mark (``ui.guest_card``), and without which the skill invites nobody."""
        from voxling.core import guest_card

        card = guest_card.of(request)
        if approved and card is not None:
            guest_card.press(str(card.get("token") or ""))
        return approved

    async def confirm(self, request):
        self.confirms.append(request)
        if self.answer is not None:
            return self._button(request, self.answer)
        self.pill = asyncio.get_running_loop().create_future()
        try:
            return self._button(request, await self.pill)
        except asyncio.CancelledError:
            self.pill_cancelled += 1
            raise

    def click(self, approved: bool) -> None:
        assert self.pill is not None and not self.pill.done()
        self.pill.set_result(approved)

    @property
    def state_names(self) -> list[str]:
        return [s for s, _ in self.states]


class FakeEcho:
    def __init__(self) -> None:
        self.calls: list[tuple[bytes, bool, float]] = []

    def process(self, pcm, speaker_playing, speaker_level):
        self.calls.append((pcm, speaker_playing, speaker_level))
        return bytes(len(pcm)) if speaker_playing else pcm.upper()


class FakeDetector:
    def __init__(self) -> None:
        self.fed: list[bytes] = []
        self.speaking = False
        self.next: list[str | None] = []

    def feed(self, pcm):
        self.fed.append(pcm)
        change = self.next.pop(0) if self.next else None
        if change == "start":
            self.speaking = True
        elif change == "end":
            self.speaking = False
        return change


class FakeBrain:
    """Stands in for ``Brain``: a delegated job runs until ``finish`` or ``stop``."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, str]] = []
        self.stops = 0
        self.outcome = Outcome("done", "Sent the report")
        self.took_over = False
        self._finish: asyncio.Event | None = None
        self._stop: asyncio.Event | None = None

    async def run(self, request, mode, **kw):
        self.runs.append((request, mode))
        self._finish, self._stop = asyncio.Event(), asyncio.Event()
        a = asyncio.ensure_future(self._finish.wait())
        b = asyncio.ensure_future(self._stop.wait())
        try:
            await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            a.cancel()
            b.cancel()
        return Outcome("stopped", "Stopped.") if self._stop.is_set() else self.outcome

    def finish(self) -> None:
        assert self._finish is not None
        self._finish.set()

    def stop(self) -> None:
        self.stops += 1
        if self._stop is not None:
            self._stop.set()

    def user_took_over(self) -> bool:
        if self.took_over:
            self.stop()
        return self.took_over


async def _no_sleep(_s: float) -> None:
    await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


class QuietAppVoice:
    """The app's own voice for a guarded question (``app_voice.AppVoice``): it is said, in no time."""

    async def render(self, variants):
        _lang, facts, tail = variants[0]
        return b"", b"", f"{facts} {tail}"


def make(*, mode="background", checker_turns=None, coordinate_space="pixels", echo=True, detector=True,
         elements=None, skills=None, **settings):
    s = Settings()
    s.history_enabled = False
    s.mode = mode
    s.settle_timeout_ms = 300
    s.confirm_timeout_s = 30
    s.drive_fallback = "ask"
    for k, v in settings.items():
        setattr(s, k, v)
    clock = Clock()
    ev = LiveEventsRecorder()
    backend = FakeLiveBackend()
    mic, speaker = FakeMic(), FakeSpeaker()
    cap, shell, inp = FakeCapture(), FakeShell(), FakeInput()
    els = elements if elements is not None else FakeElements()
    checker = ScriptProvider(checker_turns or [["none"]])
    checker.coordinate_space = coordinate_space
    brain = FakeBrain()
    deps = LiveDeps(
        settings=s, backend=backend, mic=mic, speaker=speaker, capture=cap, shell=shell, elements=els,
        input_backend=inp, monitor=FakeMonitor(), gate=SafetyGate(confirmations=s.confirmations), events=ev,
        brain=brain, make_provider=lambda spec: checker, fast_spec=lambda spec: "fast",
        skills=skills if skills is not None else {},  # no real skill module is imported here
        echo=FakeEcho() if echo else None, detector=FakeDetector() if detector else None,
        clock=clock, sleep=_no_sleep, run_ticker=False, app_voice=QuietAppVoice(),
    )
    session = LiveSession(deps)
    session.tools.confirm_grace_s = 0.05
    return SimpleNamespace(session=session, s=s, clock=clock, ev=ev, backend=backend, mic=mic, speaker=speaker,
                           cap=cap, shell=shell, inp=inp, els=els, checker=checker, brain=brain, deps=deps)


def nobody_for_jobs(h) -> None:
    """Nobody can do the request without the voice (no job worker, no planner): the notes to a silent voice are all
    there is, as with "Show me how", a spending limit or the setting off. With somebody, see test_live_silent.py."""
    h.deps.brain = None


async def until(cond, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


async def call_tool(h, name, call_id="t1", **args):
    """Send a tool call through the backend and wait for its result."""
    h.backend.push(FakeLiveBackend.tool_call(call_id, name, **args))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


async def say_line(h, text, *, at_once=False):
    """The user says a whole line (a final input transcript), once they have heard what is asked of them (``at_once``:
    whenever). The speech detector hears them begin and stop, unless the test itself says when they spoke."""
    s = h.session
    if not at_once:
        def asked():
            pc = s.tools.pending
            return (not getattr(pc, "guarded", "") or pc.decision.done() or pc.click_only or pc.said_at is not None)

        await until(asked)
        if s._speech_at in (0.0, getattr(h, "began", None)):
            h.began = s._speech_at = s._quiet_at = h.clock()
    h.backend.push(LiveEvent("transcript_in", text=text, final=True))
    await until(lambda: any(c == ("you", text, True) for c in h.ev.captions))


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- lifecycle


def test_start_and_stop_lifecycle_is_idempotent():
    async def main():
        h = make()
        await h.session.start()
        assert h.session.running and h.backend.connected
        assert "Voxling" in h.backend.system and "Mode: In the background" in h.backend.system
        # No camera tool: the camera is off until the user turns it on in Settings.
        assert {t.name for t in h.backend.tools} == {"act", "look", "find", "check", "say", "draw", "confirm", "task",
                                                    "screen_job", "mode", "private", "remember", "undo", "workflow"}
        assert h.mic.running and h.speaker.started
        assert h.ev.state_names[:2] == ["connecting", "listening"]
        await h.session.start()  # a second start does nothing
        assert h.mic.starts == 1
        await h.session.stop("user")
        assert not h.session.running and h.backend.closed and h.speaker.stopped and not h.mic.running
        assert h.ev.state_names[-1] == "off"
        n = len(h.ev.states)
        await h.session.stop("user")
        assert len(h.ev.states) == n and h.mic.stops == 1

    run(main())


def test_start_failure_raises_provider_error_and_ends_off():
    async def main():
        h = make()
        h.backend.fail_connect = "Your Gemini key was refused."
        with pytest.raises(ProviderError):
            await h.session.start()
        assert not h.session.running and not h.mic.running
        assert h.ev.state_names[-1] == "off"

    run(main())


def test_microphone_failure_closes_the_connection():
    async def main():
        h = make()
        h.mic.fail = True
        with pytest.raises(ProviderError) as info:
            await h.session.start()
        assert "microphone" in str(info.value)
        assert h.backend.closed and not h.session.running

    run(main())


def test_the_service_closing_ends_the_session():
    async def main():
        h = make()
        await h.session.start()
        h.backend.push(LiveEvent("closed"))
        await until(lambda: not h.session.running and h.ev.state_names[-1] == "off")
        assert h.ev.notices[-1][0] == "error" and "cut off" in h.ev.notices[-1][1]

    run(main())


# --------------------------------------------------------------------------- audio


def test_mic_chunks_reach_the_backend_through_the_echo_guard_from_the_audio_thread():
    async def main():
        h = make()
        await h.session.start()
        t = threading.Thread(target=h.mic.feed, args=(b"ab\x01\x02",), kwargs={"level": 0.4})
        t.start()
        t.join()
        await until(lambda: h.backend.audio)
        assert h.backend.audio == [b"AB\x01\x02"]  # processed by the echo guard
        assert h.deps.echo.calls[0] == (b"ab\x01\x02", False, 0.0)
        assert h.deps.detector.fed == [b"AB\x01\x02"]
        h.speaker.is_playing, h.speaker.loudness = True, 0.7
        h.mic.feed(b"zz\x00\x00")
        await until(lambda: len(h.backend.audio) == 2)
        assert h.backend.audio[1] == bytes(4)  # silenced while Voxling speaks
        assert h.deps.echo.calls[1][1:] == (True, 0.7)
        await h.session.tick()
        assert h.ev.levels[-1] == (0.4, 0.7)
        await h.session.stop()
        h.mic.feed(b"late")  # after stop: dropped
        await asyncio.sleep(0.02)
        assert len(h.backend.audio) == 2

    run(main())


def test_audio_without_an_echo_guard_goes_straight_through():
    async def main():
        h = make(echo=False, detector=False)
        await h.session.start()
        h.mic.feed(b"\x00\x40" * 10)
        await until(lambda: h.backend.audio)
        assert h.backend.audio == [b"\x00\x40" * 10]
        await h.session.tick()
        assert h.ev.levels[-1][0] > 0  # level computed from the audio itself
        await h.session.stop()

    run(main())


def test_microphone_uses_recent_playback_even_after_the_speaker_meter_is_quiet():
    async def main():
        h = make()
        h.speaker.echo_reference = lambda: (True, 0.8)
        await h.session.start()
        try:
            assert not h.speaker.playing
            h.mic.feed(b"\x00\x40" * 640)
            await until(lambda: h.backend.audio)
            assert h.backend.audio == [bytes(1280)]
            assert h.deps.echo.calls[0][1:] == (True, 0.8)
        finally:
            await h.session.stop()

    run(main())


def test_context_waits_through_packet_gaps_and_queued_playback():
    async def main():
        h = make()
        contexts = []

        async def send_context(text):
            contexts.append(text)

        h.backend.send_context = send_context
        pending = [0]
        h.speaker.pending_ms = lambda: pending[0]
        await h.session.start()
        try:
            assert h.session.context_ok()
            send = asyncio.create_task(h.session.write_context("a queued screen update"))
            h.session._handle(LiveEvent("audio", audio=b"word one"))
            assert not await send
            assert contexts == []
            assert not h.session.context_ok()  # between audio packets, with the speaker quiet

            pending[0] = 40
            h.session._handle(LiveEvent("turn_complete"))
            assert not h.session.context_ok()  # the last audio is still queued
            pending[0] = 0
            assert h.session.context_ok()
            assert await h.session.write_context("a new screen update")
            assert contexts == ["a new screen update"]
            assert h.speaker.flushes == 0
        finally:
            await h.session.stop()

    run(main())


def test_audio_events_play_and_an_interruption_flushes_and_finishes_the_caption():
    async def main():
        h = make()
        await h.session.start()
        h.backend.push(LiveEvent("audio", audio=b"pcm1"))
        h.backend.push(LiveEvent("transcript_out", text="Opening "))
        h.backend.push(LiveEvent("transcript_out", text="it now"))
        h.backend.push(LiveEvent("interrupted"))
        await until(lambda: h.speaker.flushes == 1)
        assert h.speaker.played == [b"pcm1"]
        # No word-by-word caption: only the finished line.
        assert h.ev.captions == [("voxling", "Opening it now", True)]
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(LiveEvent("audio", audio=b"pcm2"))
        await until(lambda: len(h.speaker.played) == 2)
        assert h.speaker.played == [b"pcm1", b"pcm2"]
        assert h.speaker.flushes == 1
        await h.session.stop()

    run(main())


def test_captions_show_whole_sentences_and_each_step_on_its_own_line():
    async def main():
        h = make()
        await h.session.start()
        for piece in ("The ", "draft email", " is open.", " Anything ", "else"):
            h.backend.push(LiveEvent("transcript_out", text=piece))
        await until(lambda: any(c[1] == "The draft email is open." for c in h.ev.captions))
        mine = [c for c in h.ev.captions if c[0] == "voxling"]
        assert mine == [("voxling", "The draft email is open.", False)]  # never "The" or "The draft email"
        h.backend.push(LiveEvent("transcript_out", final=True))
        await until(lambda: h.ev.captions[-1][2])
        assert h.ev.captions[-1] == ("voxling", "The draft email is open. Anything else", True)
        await h.session.stop()

    run(main())


def test_step_sentences_get_a_space_and_a_tool_call_ends_the_caption_line():
    from voxling.brain.live.session import _whole_sentences

    assert _whole_sentences("Version 3.5 is") == ""
    assert _whole_sentences("Done. The draft") == "Done."

    async def main():
        h = make()
        await h.session.start()
        h.backend.push(LiveEvent("transcript_out", text="Reading the presentation."))
        h.backend.push(LiveEvent("transcript_out", text="Drafting the email."))
        await until(lambda: any("Drafting" in c[1] for c in h.ev.captions))
        assert ("voxling", "Reading the presentation. Drafting the email.", False) in h.ev.captions
        await h.session.stop()

    run(main())


def test_captions_accumulate_into_whole_lines_with_finals():
    async def main():
        h = make()
        await h.session.start()
        for piece in ("Open ", "Note", "pad"):
            h.backend.push(LiveEvent("transcript_in", text=piece))
        h.backend.push(LiveEvent("transcript_in", text="", final=True))
        h.backend.push(LiveEvent("transcript_out", text="Sure"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: ("voxling", "Sure", True) in h.ev.captions)
        you = [c for c in h.ev.captions if c[0] == "you"]
        assert you == [("you", "Open", False), ("you", "Open Note", False), ("you", "Open Notepad", False),
                       ("you", "Open Notepad", True)]
        await h.session.stop()

    run(main())


def test_user_line_is_finished_when_voxling_starts_answering():
    async def main():
        h = make()
        await h.session.start()
        h.backend.push(LiveEvent("transcript_in", text="what time is it"))
        h.backend.push(LiveEvent("transcript_out", text="Ten"))
        await until(lambda: ("you", "what time is it", True) in h.ev.captions)
        await h.session.stop()

    run(main())


def test_send_text_from_another_thread_reaches_the_model():
    async def main():
        h = make()
        await h.session.start()
        t = threading.Thread(target=h.session.send_text, args=("open notepad",))
        t.start()
        t.join()
        await until(lambda: h.backend.texts == ["open notepad"])
        assert ("you", "open notepad", True) in h.ev.captions
        h.session.send_text("   ")  # blank: ignored
        await asyncio.sleep(0.01)
        assert h.backend.texts == ["open notepad"]
        await h.session.stop()

    run(main())


def test_usage_events_add_up():
    async def main():
        h = make()
        await h.session.start()
        h.backend.push(FakeLiveBackend.usage(in_audio=1000, out_audio=500))
        h.backend.push(FakeLiveBackend.usage(in_audio=1000, in_image=258))
        await until(lambda: h.session.usage.in_audio == 2000)
        assert h.session.usage.out_audio == 500 and h.session.usage.in_image == 258
        await h.session.tick()
        assert h.ev.usages[-1]["cost_usd"] == round(h.session.usage.cost_usd(), 4) > 0
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- states


def test_live_states_follow_the_conversation_and_are_emitted_only_on_change():
    async def main():
        h = make()
        await h.session.start()
        det = h.deps.detector
        det.next = ["start"]
        h.mic.feed(b"\x00\x10" * 4)
        await until(lambda: h.ev.state_names[-1] == "hearing")
        det.next = ["end"]
        h.mic.feed(b"\x00\x10" * 4)
        await until(lambda: h.ev.state_names[-1] == "thinking")
        h.backend.push(LiveEvent("audio", audio=b"x"))
        h.speaker.is_playing = True
        await until(lambda: h.speaker.played)
        await h.session.tick()
        assert h.ev.state_names[-1] == "speaking"
        h.speaker.is_playing = False
        await h.session.tick()
        assert h.ev.state_names[-1] == "listening"
        h.backend.push(LiveEvent("activity", active=True))
        await until(lambda: h.ev.state_names[-1] == "hearing")
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: h.ev.state_names[-1] == "thinking")
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.ev.state_names[-1] == "listening")
        await call_tool(h, "act", lines=['click @"Search"'])
        assert ("acting", 'Clicking "Search"') in h.ev.states
        assert h.ev.state_names[-1] == "listening"
        h.backend.push(LiveEvent("reconnecting"))
        await until(lambda: h.ev.state_names[-1] == "reconnecting")
        h.backend.push(LiveEvent("ready"))
        await until(lambda: h.ev.state_names[-1] == "listening")
        h.backend.push(LiveEvent("error", text="The service stopped answering.", retryable=False))
        await until(lambda: h.ev.state_names[-1] == "error")
        assert h.ev.notices[-1][0] == "error"
        await h.session.stop()
        assert h.ev.state_names[-1] == "off"
        for a, b in zip(h.ev.states, h.ev.states[1:]):
            assert a != b

    run(main())


# --------------------------------------------------------------------------- frames


def test_frames_are_paced_and_change_gated():
    async def main():
        h = make()
        await h.session.start()

        async def tick():
            await h.session.tick()
            if h.session._frame_task is not None:
                await h.session._frame_task

        await tick()
        assert len(h.backend.frames) == 1  # the first frame goes at once
        grabs = h.cap.seq
        h.clock.advance(1.0)
        await tick()
        assert h.cap.seq == grabs  # idle: one frame every 3 s
        h.clock.advance(2.0)
        await tick()
        assert h.cap.seq == grabs + 1 and len(h.backend.frames) == 1  # captured, but nothing changed
        h.cap.level = 90
        h.clock.advance(3.0)
        await tick()
        assert len(h.backend.frames) == 2
        h.deps.detector.speaking = True  # the user talks: up to max_fps
        h.cap.level = 150
        h.clock.advance(1.0)
        await tick()
        assert len(h.backend.frames) == 3
        h.clock.advance(0.5)
        h.cap.level = 10
        await tick()
        assert len(h.backend.frames) == 3  # not faster than max_fps
        await h.session.stop()
        grabs = h.cap.seq
        h.clock.advance(10)
        await h.session.tick()
        assert h.cap.seq == grabs  # nothing is captured once stopped

    run(main())


def test_frames_stay_fast_after_a_tool_and_during_a_job():
    async def main():
        h = make()
        await h.session.start()
        await h.session.tick()
        await h.session._frame_task
        await call_tool(h, "say", text="hello")
        h.cap.level = 80
        h.clock.advance(1.0)
        await h.session.tick()
        await h.session._frame_task
        assert len(h.backend.frames) == 2  # a tool ran within 4 s
        h.clock.advance(5.0)
        await call_tool(h, "task", call_id="j", op="delegate", text="send the report")
        h.clock.advance(10.0)
        await h.session.tick()
        h.cap.level = 20
        h.clock.advance(1.0)
        await h.session.tick()
        await h.session._frame_task
        assert len(h.backend.frames) >= 3
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the cost guard


def test_silence_countdown_reports_then_ends_the_conversation():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        h.clock.advance(30)
        await h.session.tick()
        assert h.ev.usages[-1]["silence_left_s"] is None and h.ev.usages[-1]["seconds"] == 30
        h.clock.advance(11)
        await h.session.tick()
        assert h.ev.usages[-1]["silence_left_s"] == 19
        h.clock.advance(19)
        await h.session.tick()
        await until(lambda: h.ev.state_names[-1] == "off")
        assert not h.session.running
        assert h.ev.notices[-1][0] == "info" and "quiet" in h.ev.notices[-1][1]
        assert h.session._stop_reason == "silence"
        assert h.backend.closed

    run(main())


@pytest.mark.parametrize("kind", ["partial", "final", "empty_turn", "typed"])
def test_silent_first_request_gets_one_retry_then_a_fresh_idle_period(kind, caplog):
    from voxling.brain.live.session import REPLY_TEXT

    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        secret = "Private user request"
        if kind == "typed":
            h.session.send_text(secret)
        else:
            h.session._handle(LiveEvent("transcript_in", text=secret, final=kind != "partial"))
        if kind == "empty_turn":
            h.session._handle(LiveEvent("turn_complete"))
        h.clock.advance(6.1)
        await h.session.tick()
        await until(lambda: REPLY_TEXT in h.backend.texts)
        assert h.ev.usages[-1]["silence_left_s"] is None
        assert secret not in REPLY_TEXT
        h.clock.advance(14)
        await h.session.tick()  # no answer to the note: were the words a request? Not these, so nothing starts
        await until(h.session._taking_over.done)
        await h.session.tick()
        await asyncio.sleep(0)
        assert not h.brain.runs
        assert h.session.running and h.ev.state_names[-1] == "listening"
        assert h.ev.notices[-1][0] == "warn" and h.backend.texts.count(REPLY_TEXT) == 1
        h.clock.advance(20.1)
        await h.session.tick()
        await until(lambda: "off" in h.ev.state_names)
        assert "reason=silence" in caplog.text and secret not in caplog.text

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())


def test_late_answer_and_interruption_cancel_first_reply_retry():
    async def main():
        h = make(live_silence_end_s=10)
        await h.session.start()
        await say_line(h, "Hello")
        h.clock.advance(6.1)
        await h.session.tick()
        h.session._handle(LiveEvent("audio", audio=b"pcm"))
        h.session._handle(LiveEvent("turn_complete"))
        await asyncio.sleep(0.01)
        assert not h.backend.texts
        await say_line(h, "Open that folder")
        h.session._handle(LiveEvent("interrupted"))
        h.session._handle(LiveEvent("turn_complete"))
        h.clock.advance(8)
        await h.session.tick()
        await asyncio.sleep(0.01)
        assert not h.backend.texts and not h.ev.notices
        await h.session.stop()

    run(main())


def test_speech_without_transcription_asks_for_a_repeat_without_guessing_an_action():
    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        h.session._handle(LiveEvent("activity", active=True))
        h.session._handle(LiveEvent("activity", active=False))
        h.clock.advance(9)
        await h.session.tick()
        assert h.ev.notices[-1][0] == "warn" and not h.backend.texts and not h.inp.events
        assert h.session.running and h.ev.state_names[-1] == "listening"
        await h.session.stop()

    run(main())


def test_speech_and_tools_reset_the_silence_countdown():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        h.clock.advance(50)
        h.deps.detector.speaking = True
        await h.session.tick()
        h.deps.detector.speaking = False
        h.clock.advance(50)
        await h.session.tick()
        assert h.session.running and h.ev.usages[-1]["silence_left_s"] == 10
        await call_tool(h, "say", text="hi")
        h.clock.advance(59)
        await h.session.tick()
        assert h.session.running
        h.speaker.is_playing = True  # Voxling speaking counts as activity too
        h.clock.advance(100)
        await h.session.tick()
        assert h.session.running
        await h.session.stop()

    run(main())


def test_usage_is_reported_about_once_a_second():
    async def main():
        h = make()
        await h.session.start()
        await h.session.tick()
        n = len(h.ev.usages)
        h.clock.advance(0.3)
        await h.session.tick()
        assert len(h.ev.usages) == n
        h.clock.advance(0.8)
        await h.session.tick()
        assert len(h.ev.usages) == n + 1
        await h.session.stop()

    run(main())


def test_max_minutes_ends_even_a_busy_conversation():
    async def main():
        h = make(live_max_minutes=1, live_silence_end_s=600)
        await h.session.start()
        h.speaker.is_playing = True
        h.clock.advance(59)
        await h.session.tick()
        assert h.session.running
        h.clock.advance(2)
        await h.session.tick()
        await until(lambda: not h.session.running)
        assert h.session._stop_reason == "max_minutes" and "minute" in h.ev.notices[-1][1]

    run(main())


# --------------------------------------------------------------------------- stopping actions


class BlockingInput(FakeInput):
    """Real input that takes a while: lets a test act while an action is posting."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.posting = threading.Event()

    def post(self, events):
        self.posting.set()
        self.gate.wait(2.0)
        super().post(events)


def test_user_taking_over_cancels_an_action_that_uses_real_input():
    async def main():
        h = make(mode="drive")
        inp = BlockingInput()
        h.deps.input_backend = inp
        h.session.tools.executor.input = inp
        await h.session.start()
        assert h.session.user_took_over() is False  # nothing running
        h.backend.push(FakeLiveBackend.tool_call("a", "act", lines=['click @"Search"', 'click @"Name field"']))
        await until(lambda: inp.posting.is_set())
        assert h.session.user_took_over() is True
        inp.gate.set()
        await until(lambda: h.backend.result("a") is not None)
        assert h.backend.result("a")["ok"] is False and "stopped" in h.backend.result("a")["error"]
        assert h.speaker.flushes >= 1
        await until(lambda: inp.released >= 1)
        await h.session.stop()

    run(main())


def test_user_taking_over_is_forwarded_to_a_delegated_job():
    async def main():
        h = make()
        await h.session.start()
        await call_tool(h, "task", op="delegate", text="tidy my desktop")
        await until(lambda: h.brain.runs)
        h.brain.took_over = True
        assert h.session.user_took_over() is True
        await until(lambda: any("stopped" in t for t in h.backend.texts))
        await h.session.stop()

    run(main())


def test_stop_actions_cancels_running_tools_flushes_speech_and_keeps_talking():
    async def main():
        h = make()
        slow = threading.Event()
        original = h.els.snapshot

        def slow_snapshot(frame, hwnd=None, *, limit=160):
            slow.wait(2.0)
            return original(frame, hwnd, limit=limit)

        h.els.snapshot = slow_snapshot
        await h.session.start()
        h.backend.push(FakeLiveBackend.tool_call("l", "look"))
        await until(lambda: h.session._busy > 0)
        await asyncio.sleep(0.02)
        h.session.stop_actions()
        await until(lambda: h.backend.result("l") is not None)
        assert h.backend.result("l")["ok"] is False and "Esc twice" in h.backend.result("l")["error"]
        assert h.speaker.flushes == 1 and h.session.running
        slow.set()
        # the conversation goes on: the next tool works
        out = await call_tool(h, "say", call_id="s", text="still here")
        assert out == {"ok": True}
        await h.session.stop()

    run(main())


def test_tool_cancel_from_the_service_sends_no_result():
    async def main():
        h = make()
        slow = threading.Event()
        original = h.els.snapshot
        h.els.snapshot = lambda frame, hwnd=None, *, limit=160: (slow.wait(2.0), original(frame, hwnd, limit=limit))[1]
        await h.session.start()
        h.backend.push(FakeLiveBackend.tool_call("l", "look"))
        await until(lambda: h.session._busy > 0)
        h.backend.push(LiveEvent("tool_cancel", ids=("l",)))
        await until(lambda: h.session._busy == 0)
        slow.set()
        await asyncio.sleep(0.05)
        assert h.backend.result("l") is None
        await h.session.stop()

    run(main())


def test_inflight_replays_run_once_and_stop_reaches_even_calls_with_no_id():
    async def main():
        h = make()
        calls, stopped = [], []

        async def pending(name, args):
            calls.append(name)
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(name)

        h.session.tools.call = pending
        await h.session.start()
        for call_id, name in (("id", "look"), ("id", "look"), ("", "find"), ("", "check")):
            h.backend.push(FakeLiveBackend.tool_call(call_id, name))
        await until(lambda: "check" in calls)
        h.session.stop_actions()
        await until(lambda: len(stopped) == len(calls))
        assert sorted(stopped) == ["check", "find", "look"]
        await h.session.stop()

    run(main())


def test_a_tool_that_raises_becomes_an_error_result():
    async def main():
        h = make()
        await h.session.start()

        async def broken(args):
            raise RuntimeError("bug")

        h.session.tools.look = broken
        out = await call_tool(h, "look")
        assert out["ok"] is False and "problem inside Voxling" in out["error"]
        assert h.session.running
        await h.session.stop()

    run(main())


def test_unknown_tools_and_bad_arguments_return_plain_errors():
    async def main():
        h = make()
        await h.session.start()
        assert "no tool" in (await call_tool(h, "fly", call_id="u"))["error"]
        assert "lines" in (await call_tool(h, "act", call_id="b", lines="")).get("error", "")
        assert "approved" in (await call_tool(h, "confirm", call_id="c", id="c1", approved="yes"))["error"]
        assert "op" in (await call_tool(h, "task", call_id="t", op="dance"))["error"]
        await h.session.stop()

    run(main())


def test_usage_property_is_a_live_usage():
    h = make()
    assert isinstance(h.session.usage, LiveUsage) and not h.session.running


# --------------------------------------------------------------------------- muting and the noise filter


def test_muting_sends_silence_and_ends_the_users_turn():
    async def main():
        h = make()
        await h.session.start()
        try:
            loud = (b"\x10\x27" * 640)
            h.mic.feed(loud)
            await until(lambda: h.backend.audio and h.backend.audio[-1] != bytes(len(loud)))
            h.session.set_muted(True)
            assert h.session.muted
            await until(lambda: h.backend.audio_ends >= 1)
            n = len(h.backend.audio)
            h.mic.feed(loud)
            await until(lambda: len(h.backend.audio) > n)
            assert h.backend.audio[-1] == bytes(len(loud)), "muted: nothing the microphone hears goes out"
            h.session.set_muted(False)
            n = len(h.backend.audio)
            h.mic.feed(loud)
            await until(lambda: len(h.backend.audio) > n)
            assert h.backend.audio[-1] != bytes(len(loud))
        finally:
            await h.session.stop()

    run(main())


def test_unmuting_before_the_loop_runs_does_not_leak_muted_samples():
    async def main():
        h = make()
        await h.session.start()
        h.session.set_muted(True)
        h.mic.feed(b"\x10\x27" * 640)
        h.session.set_muted(False)
        await until(lambda: h.backend.audio)
        assert h.backend.audio == [bytes(1280)]
        await h.session.stop()

    run(main())


def test_the_strong_noise_filter_sends_only_speech_with_a_lead_in():
    async def main():
        h = make(live_noise_filter="strong")
        await h.session.start()
        try:
            noise = b"\x40\x01" * 640
            h.detector_speaking = False
            h.deps.detector.speaking = False
            h.mic.feed(noise)
            await until(lambda: h.backend.audio)
            assert h.backend.audio[-1] == bytes(len(noise)), "not speech: silence goes out"
            h.deps.detector.speaking = True
            speech = b"\x10\x27" * 640
            h.mic.feed(speech)
            await until(lambda: len(h.backend.audio) == 2)
            assert h.backend.audio[-1] == noise + speech, "the onset and lead-in are kept together"
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- a model that goes quiet after a tool result


def test_a_model_quiet_after_a_tool_result_is_reminded_once_to_carry_on():
    from voxling.brain.live.session import NUDGE_TEXT

    async def main():
        h = make()
        h.session.nudge_s = 0.05
        await h.session.start()
        await call_tool(h, "look")
        await until(lambda: NUDGE_TEXT in h.backend.texts, timeout=2.0)
        await asyncio.sleep(0.2)
        assert h.backend.texts.count(NUDGE_TEXT) == 1, "one reminder per result"
        h.clock.advance(13)
        await h.session.tick()
        assert h.ev.notices[-1][0] == "warn" and h.session.running
        await h.session.stop()

    run(main())


def test_no_reminder_when_the_model_answers_after_the_tool_result():
    from voxling.brain.live.session import NUDGE_TEXT

    async def main():
        h = make()
        h.session.nudge_s = 0.1
        await h.session.start()
        await call_tool(h, "look")
        h.backend.push(LiveEvent("transcript_out", text="Done.", final=True))
        await asyncio.sleep(0.3)
        assert NUDGE_TEXT not in h.backend.texts
        await h.session.stop()

    run(main())


class _AnnouncedDecider:
    def __init__(self, yes: float):
        self.yes, self.asked = yes, []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.asked.append(context)
        return {q.key: Answer("yes_no", yes=self.yes, confidence=max(self.yes, 1 - self.yes)) for q in questions}


def _reminders(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: the user's request is not finished yet")]


def test_slow_tools_get_one_reminder_even_after_the_stall_deadline():
    from voxling.brain.live.session import NUDGE_TEXT

    async def main():
        h = make()
        nobody_for_jobs(h)
        judge = _AnnouncedDecider(0.9)
        h.deps.decider = lambda: judge
        h.session.nudge_s = 0.04

        async def slow_call(name, args):
            h.clock.advance(10)
            return {"ok": True}

        h.session.tools.call = slow_call
        await h.session.start()
        await say_line(h, "Find the presentation")
        await call_tool(h, "look")
        await h.session.tick()
        await until(lambda: NUDGE_TEXT in h.backend.texts)
        h.clock.advance(10)
        await h.session.tick()
        await asyncio.sleep(0.05)
        assert h.backend.texts == [NUDGE_TEXT] and not judge.asked
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("change", ["typed", "spoken", "interrupted", "stop"])
def test_an_old_tool_result_never_prompts_after_the_user_takes_over(change):
    from voxling.brain.live.session import NUDGE_TEXT

    async def main():
        h = make()
        h.session.nudge_s = 0.08
        h.deps.decider = lambda: _AnnouncedDecider(0.9)
        await h.session.start()
        await say_line(h, "Find the presentation")
        await call_tool(h, "look")
        if change == "typed":
            h.session.send_text("Stop looking")
        elif change == "spoken":
            await say_line(h, "Stop looking")
        elif change == "interrupted":
            h.backend.push(LiveEvent("interrupted"))
            h.backend.push(LiveEvent("turn_complete"))
        else:
            h.session.stop_actions()
        await asyncio.sleep(0.15)
        assert NUDGE_TEXT not in h.backend.texts and not _reminders(h)
        await h.session.stop()

    run(main())


def test_turn_end_judge_waits_for_playback_and_does_not_recheck_after_quiet():
    async def main():
        h = make()
        nobody_for_jobs(h)
        judge = _AnnouncedDecider(0.9)
        h.deps.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Read the slides and write an email")
        h.speaker.is_playing = True
        h.backend.push(LiveEvent("transcript_out", text="Writing the email."))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: judge.asked)
        await asyncio.sleep(0.06)
        assert not _reminders(h)
        h.speaker.is_playing = False
        await until(lambda: _reminders(h))
        h.clock.advance(10)
        await h.session.tick()
        await asyncio.sleep(0.06)
        assert len(judge.asked) == len(_reminders(h)) == 1
        await h.session.stop()

    run(main())


def test_a_turn_that_only_announces_a_step_gets_a_reminder_to_do_it():
    async def main():
        h = make()
        judge = _AnnouncedDecider(0.9)
        h.session.d.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Summarise the deck and email it")
        h.backend.push(LiveEvent("transcript_out", text="Creating the email draft.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        assert "Creating the email draft." in judge.asked[0] and "Summarise the deck" in judge.asked[0]
        text = _reminders(h)[0]
        assert "Summarise the deck and email it" in text and "did not call the tool" in text
        await h.session.stop()

    run(main())


def test_a_job_that_stops_after_a_step_is_reminded_and_the_judge_sees_the_steps():
    """The user's case: the slides were read, the model said "Drafting the email." in the same turn
    as the reading, and stopped. A turn with a tool call is judged too."""
    async def main():
        h = make()
        judge = _AnnouncedDecider(0.9)
        h.session.d.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Open the deck, summarise it and email the summary")
        h.backend.push(LiveEvent("transcript_out", text="Reading it."))
        h.backend.push(FakeLiveBackend.tool_call("t9", "look"))
        await until(lambda: h.backend.tool_results)
        h.backend.push(LiveEvent("transcript_out", text="Drafting the email.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: _reminders(h), timeout=2.0)
        assert "Steps done so far" in judge.asked[0] and "- look: ok" in judge.asked[0]
        assert "did not call the tool" not in _reminders(h)[0]  # it did call one this turn
        await h.session.stop()

    run(main())


def test_no_reminder_when_the_job_is_done_or_nothing_was_asked_and_at_most_two_per_request():
    async def main():
        h = make()
        h.session.d.decider = lambda: _AnnouncedDecider(0.1)  # "the job is done"
        await h.session.start()
        h.backend.push(LiveEvent("transcript_out", text="Hello there.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.2)
        assert not _reminders(h), "no request from the user: nothing to finish"
        await say_line(h, "Email the summary")
        h.backend.push(LiveEvent("transcript_out", text="The draft is open.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.2)
        assert not _reminders(h)
        yes = _AnnouncedDecider(0.9)
        h.session.d.decider = lambda: yes
        for i in range(6):
            h.backend.push(LiveEvent("transcript_out", text=f"Working on it {i}.", final=True))
            h.backend.push(LiveEvent("turn_complete"))
            await asyncio.sleep(0.25)
        # Words alone move nothing: after two such reminders the user is told where it stands, once, and the
        # reminders stop (JOB_REMINDERS stays the limit for a request that does move on).
        assert len(_reminders(h)) == 2, "two reminders that moved nothing, then no more"
        stuck = [t for t in h.backend.texts if t.startswith("(Voxling: the user's request is stuck")]
        assert len(stuck) == 1 and "Email the summary" in stuck[0]
        await h.session.stop()

    run(main())


def test_a_model_that_goes_quiet_mid_sentence_is_checked_and_reminded():
    """The model said half a sentence ("Finding the") and then nothing: no tool call, no end of turn."""
    async def main():
        h = make()
        nobody_for_jobs(h)
        judge = _AnnouncedDecider(0.9)
        h.session.d.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Open Q3 Review and email a summary")
        h.backend.push(LiveEvent("transcript_out", text="Finding the"))
        await until(lambda: any(True for _ in [h.session._out_line] if "Finding" in h.session._out_line))
        h.clock.advance(3.0)
        await h.session.tick()
        await asyncio.sleep(0.05)
        assert not judge.asked, "not quiet long enough yet"
        h.clock.advance(6.0)
        await h.session.tick()
        await until(lambda: _reminders(h), timeout=2.0)
        assert "Finding the" in judge.asked[0] and "did not call the tool" in _reminders(h)[0]
        h.clock.advance(20.0)
        await h.session.tick()
        await asyncio.sleep(0.05)
        assert len(judge.asked) == 1, "one check per quiet spell"
        await h.session.stop()

    run(main())


def test_a_lost_end_of_speech_signal_does_not_keep_the_conversation_open():
    from voxling.brain.live.base import LiveEvent

    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        h.session._handle(LiveEvent("activity", active=True))  # ...and the "stopped" never comes
        for _ in range(12):
            h.clock.advance(10)
            await h.session.tick()
        await until(lambda: h.ev.state_names[-1] == "off")
        assert h.session._stop_reason == "silence"

    run(main())


def test_the_quiet_spell_starts_when_a_wait_ends():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        h.session._reconnecting = True  # a long wait: a reconnect, a confirmation, a reply
        h.clock.advance(120)
        await h.session.tick()
        h.session._reconnecting = False
        h.clock.advance(1)
        await h.session.tick()
        assert h.session.running, "ended the moment the wait was over"

    run(main())


def test_a_black_capture_is_reported_once_and_its_end_too():
    from types import SimpleNamespace

    from voxling.brain.live.session import frame_is_black

    assert frame_is_black(SimpleNamespace(thumb=bytes(64)))
    assert not frame_is_black(SimpleNamespace(thumb=bytes([8] * 60 + [200] * 4)))  # a dark scene with a light
    assert not frame_is_black(SimpleNamespace(thumb=None))


def test_the_camera_turns_on_only_when_asked_shows_instead_of_the_screen_and_always_closes(monkeypatch):
    from types import SimpleNamespace

    import voxling.win.camera as camera_mod

    made = []

    class FakeCamera:
        def __init__(self, index=0, **kw):
            self.open_calls, self.closed = 0, 0
            made.append(self)

        def open(self):
            self.open_calls += 1

        def grab(self):
            return SimpleNamespace(jpeg=b"camera", width=64, height=36, thumb=bytes([128] * 64), region=(0, 0, 64, 36))

        def close(self):
            self.closed += 1

    monkeypatch.setattr(camera_mod, "CameraSource", FakeCamera)

    async def main():
        h = make(camera_allowed=True)  # off by default: the user turned it on
        await h.session.start()
        assert "camera" in {t.name for t in h.backend.tools}
        refused = await call_tool(h, "camera", "c1", on=True)  # nobody asked
        assert not refused["ok"] and not made
        await say_line(h, "Can you look at this through my camera?")
        on = await call_tool(h, "camera", "c2", on=True)
        assert on["ok"] and h.session.camera_on() and made[0].open_calls == 1
        await h.session._send_frame_now()
        assert h.backend.frames and h.backend.frames[-1] == b"camera"
        off = await call_tool(h, "camera", "c3", on=False)
        assert off["ok"] and not h.session.camera_on() and made[0].closed == 1
        await say_line(h, "turn the camera on again")
        assert (await call_tool(h, "camera", "c4", on=True))["ok"]
        await h.session.stop()
        assert made[1].closed >= 1, "the camera stayed on after the conversation ended"

    run(main())


def test_the_camera_switch_in_settings_removes_the_tool():
    async def main():
        h = make(camera_allowed=False)
        await h.session.start()
        assert "camera" not in {t.name for t in h.backend.tools}
        await h.session.stop()

    run(main())


class _DoneClaimDecider:
    """The judge: the request looks finished, and the model said it is done."""

    def __init__(self):
        self.asked = []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.asked.append([q.key for q in questions])
        yes = {"unfinished": 0.1, "claims_done": 0.9}
        return {q.key: Answer("yes_no", yes=yes.get(q.key, 0.5), confidence=0.9) for q in questions}


def _not_done(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: you said it is done, but the screen does not show")]


@pytest.mark.parametrize("screen, last_step", [("no", "act"), ("yes", "act"), ("no", "skill"), ("no", "check"),
                                               ("no", "unread skill")])
def test_a_done_claim_after_unconfirmed_clicks_is_checked_on_screen(screen, last_step):
    """The user's case: the chart was "moved and recoloured" by dragging and ribbon clicks that did nothing,
    and the model said it was done. The screen is checked once; when it shows the job not done, the model is
    told to say so and do it another way. A skill after the clicks proves only its own change (the clicks
    stay unproven), read back or not; a check that answered no showed nothing done, so it does not count as
    one. (A job of skills that read themselves back needs no look: see the completion contract tests.)"""
    async def main():
        h = make()
        judge = _DoneClaimDecider()
        h.deps.decider = lambda: judge
        checks = []

        async def call(name, args):
            if name == "skill" and last_step == "unread skill":
                return {"ok": True, "status": "done", "skill": "office.excel_chart_update",
                        "summary": "Changed Chart 1.", "data": {"unconfirmed": "not read back"}}
            if name == "skill":
                return {"ok": True, "status": "done", "skill": "office.excel_chart_update",
                        "summary": "Changed Chart 1: colors #F57C00.", "verified": True, "seen": "fill #F57C00"}
            if name == "check":
                return {"answer": "no", "why": "still blue"}
            return {"ok": True, "status": "done"}

        async def check(args):
            checks.append(args)
            return {"answer": screen, "why": "The chart is still blue." if screen == "no" else "It is orange."}

        h.session.tools.call = call
        h.session.tools.check = check
        await h.session.start()
        await say_line(h, "Move the chart down and make it orange")
        await call_tool(h, "act", call_id="a1")
        if last_step != "act":
            await call_tool(h, last_step.split()[-1], call_id="a2")
        h.backend.push(LiveEvent("transcript_out", text="Done, the chart is orange now.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: judge.asked, timeout=2.0)
        await asyncio.sleep(0.2)
        assert judge.asked[0] == ["unfinished", "claims_done"]
        assert len(checks) == 1 and "make it orange" in checks[0]["question"]
        if screen == "no":
            assert len(_not_done(h)) == 1 and "The chart is still blue." in _not_done(h)[0]
            assert "office.excel_chart_update" in _not_done(h)[0]
            # one look per request: a second "done" is not checked again
            h.backend.push(LiveEvent("transcript_out", text="Done now.", final=True))
            h.backend.push(LiveEvent("turn_complete"))
            await asyncio.sleep(0.2)
            assert len(checks) == 1 and len(_not_done(h)) == 1
        else:
            assert not _not_done(h)
        assert not _reminders(h)
        await h.session.stop()

    run(main())


def test_unverified_change_reads_the_steps():
    from voxling.brain.live.session import unverified_change

    assert unverified_change(["act: ok. done"])
    assert not unverified_change(["look: ok.", "draw: ok. drawn"])  # the overlay changes nothing
    assert not unverified_change(["act: ok. done", "check: ok. answered yes: orange"])
    assert not unverified_change(["skill office.excel_chart_update: ok, verified. Changed Chart 1"])
    assert unverified_change(["act: ok. done", "skill office.excel_chart_update: ok, verified. Changed Chart 1"])
    assert unverified_change(["act: ok. done", "skill office.excel_chart_update: ok. Changed Chart 1"])  # a read
    assert unverified_change(["skill office.excel_chart: ok, unverified. Added"])  # a change it did not read back
    assert not unverified_change(["skill office.excel_chart: ok, unverified. Added", "check: ok. answered yes: there"])
    assert not unverified_change(["act: failed. not found"])
    assert not unverified_change(["skill files.read: ok. Read 3 lines"])
    assert unverified_change(["check: ok. answered no", "act: ok. clicked"])
    assert unverified_change(["confirm: ok. clicked Delete"])  # a risky act the user allowed
