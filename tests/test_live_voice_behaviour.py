"""Three things the user found in real conversations with 0.4.0, each checked with stand-ins (no microphone,
no camera, no speaker, no network, no window on screen):

- the language: Arabic in means Arabic out, through tool results, Voxling's notes and the video summary, even
  when Voxling itself is in English;
- barge-in: talking over Voxling stops its voice at once, also when the whole answer already sits in the
  speaker's queue (after a search or a tool, with the camera on), and Voxling's own echo still doesn't;
- the spending limit: at a conversation's limit Voxling asks whether to raise it; yes goes on, no or silence
  ends it, and a day's or a month's limit can't be raised by voice.
"""
from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import language_note, language_rule, spoken_language, system_instruction
from voxling.brain.live.session import conversation_language
from voxling.core import spending
from voxling.core.config import Settings
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.voice.mic import level_from_db, rms_dbfs
from voxling.voice.stream import EchoGuard

from tests.test_live_session import call_tool, make, run, say_line, until
from tests.test_live_tools import call_skill
from tests.test_voice_stream import chunks, conversation, mix, speechy

ARABIC = "عايز ملخص للفيديو ده لو سمحت"  # Egyptian Arabic: "I want a summary of this video, please"
ARABIC_YES = "ايوه زوده وكمل"  # "yes, raise it and go on"


# --------------------------------------------------------------------------- the language


@pytest.mark.parametrize("line,code", [
    (ARABIC, "ar"),
    ("شو هاد؟ قديش سعره بالمحلات", "ar"),
    ("Can you show me the prices for this one?", "en"),
    ("Est-ce que tu peux me montrer le prix de cette boîte ?", "fr"),
    ("Kun je mij de prijs van dit pak laten zien?", "nl"),
    ("¿Puedes mostrarme el precio de esta caja, por favor?", "es"),
    ("ok", ""),
    ("Excel", ""),
])
def test_the_language_of_a_line_is_told_by_its_script_and_common_words(line, code):
    assert spoken_language(line) == code


def test_auto_follows_the_user_not_the_display_language():
    s = Settings()
    s.language, s.ui_language = "", "en"
    assert conversation_language(s) == ""  # Auto: the user's own language, not Voxling's English
    s.language = "ar"
    assert conversation_language(s) == "ar"
    rule = language_rule("", "match")
    assert "Speak the language the user speaks to you" in rule and "Speak English for the whole" not in rule
    # It names no language to fall back on and nothing about Arabic: after a search the model answered in whatever
    # language the instruction named (22 Dec, scripts/language_probe.py). A note tells it once Arabic is heard.
    assert "Arabic" not in rule and "if you can't tell yet" not in rule and "dialect you hear from them" in rule
    assert "same Arabic dialect the user speaks" in language_note("ar", "match")
    assert "summary" in rule and "never read them out as they are" in rule
    assert "In Arabic, speak Egyptian Arabic every time" in language_note("ar", "egyptian")
    text = system_instruction("background", "")
    assert "Arabic" not in text
    assert "in the user's language" in text and "Speak English for the whole" not in text


def _summary_registry(seen: list[dict]) -> dict:
    async def summary(args, ctx):
        seen.append(dict(args))
        return SkillResult(True, "Gemini watched the video. Its summary: The video shows how to bake bread.",
                           data={"summary": "The video shows how to bake bread."})

    skill = FunctionSkill(
        "web.video_summary", "Summarize the YouTube video in front.",
        {"type": "object", "properties": {"language": {"type": "string"}, "focus": {"type": "string"}},
         "additionalProperties": False},
        summary, read_only=True)
    return {skill.name: skill}


def test_arabic_in_means_arabic_out_through_results_notes_and_the_summary():
    async def main():
        seen: list[dict] = []
        h = make(language="", ui_language="en", skills=_summary_registry(seen))
        await h.session.start()
        assert "Speak English for the whole conversation" not in h.backend.system
        await say_line(h, ARABIC)
        assert h.session.reply_language() == "Arabic"
        out = await call_skill(h, call_id="v", name="web.video_summary", args="{}")
        assert seen == [{"language": "Arabic"}], "the summary is written in the user's language"
        assert out["ok"] is True and out["answer_in"].startswith("Arabic: tell the user about this in Egyptian Arabic")
        out = await call_skill(h, call_id="v2", name="web.video_summary", args={"language": "French"})
        assert seen[-1] == {"language": "French"}, "a language the model passed on is kept"
        h.session.note("[Voxling] The job finished: Sent the report.")
        await until(lambda: any(t.startswith("[Voxling] The job finished") for t in h.backend.texts))
        note = next(t for t in h.backend.texts if t.startswith("[Voxling] The job finished"))
        assert note.endswith("(Keep speaking Egyptian Arabic, or the language the user switched to.)")  # the user's dialect
        await h.session.stop()

    run(main())


def test_english_lines_do_not_pin_english_and_a_chosen_language_stays_pinned():
    async def main():
        seen: list[dict] = []
        h = make(language="", ui_language="ar", skills=_summary_registry(seen))
        await h.session.start()
        # With an Arabic display, a line heard as English may be the service's English transcript of
        # Arabic speech: it names nothing. (With an English display it names English: test_live_keep_english.)
        await say_line(h, "Can you give me a summary of this video please?")
        assert h.session.reply_language() == ""
        out = await call_skill(h, call_id="v", name="web.video_summary", args="{}")
        assert "answer_in" not in out and seen == [{}]
        await h.session.stop()

        h = make(language="ar")
        await h.session.start()
        assert "Speak Arabic for the whole conversation" in h.backend.system
        await say_line(h, "Can you show me the prices?")
        assert h.session.reply_language() == "Arabic"
        out = await call_tool(h, "say", call_id="s", text="12 EGP")
        assert out["answer_in"].startswith("Arabic")
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- barge-in


class QueueSpeaker:
    """A speaker holding a whole answer in its queue, as the real one does after a fast reply."""

    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.flushes = 0
        self.flushed_at: float | None = None
        self.queued_ms = 0.0
        self.loudness = 0.0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.queued_ms = 0.0

    def play(self, pcm: bytes) -> None:
        self.played.append(pcm)
        self.queued_ms += len(pcm) / 2 / 24.0  # 24 kHz PCM16

    def flush(self) -> None:
        self.flushes += 1
        self.flushed_at = time.perf_counter()
        self.queued_ms = 0.0

    @property
    def playing(self) -> bool:
        return self.queued_ms > 0

    def level(self) -> float:
        return self.loudness if self.playing else 0.0

    def pending_ms(self) -> float:
        return self.queued_ms


class CountingGuard(EchoGuard):
    def __init__(self, mode: str) -> None:
        super().__init__(mode)
        self.n = 0

    def process(self, pcm, speaker_playing, speaker_level):
        self.n += 1
        return super().process(pcm, speaker_playing, speaker_level)


class FakeCamera:
    def stop(self) -> None:
        pass

    close = stop


def _with_speaker(speaker, **kw):
    h = make(**kw)
    h.deps.speaker = h.speaker = speaker
    return h


async def _finished_answer(h, seconds: float = 20.0) -> None:
    """A long answer (after a search) arrives whole and the service ends the turn: it is all in the queue."""
    for _ in range(int(seconds)):
        h.backend.push(LiveEvent("audio", audio=bytes(48_000)))  # one second each
    h.backend.push(LiveEvent("transcript_out", text="Prices vary from shop to shop.", final=True))
    h.backend.push(LiveEvent("turn_complete"))
    await until(lambda: not h.session._model_turn_open and h.speaker.queued_ms >= seconds * 1000 - 1)


def test_talking_over_a_finished_answer_stops_it_at_once_with_the_camera_on():
    async def main():
        h = _with_speaker(QueueSpeaker(), echo=False)  # headphones: no echo guard in the way
        await h.session.start()
        await h.session.set_camera(FakeCamera())
        await _finished_answer(h)
        assert h.speaker.flushes == 0
        h.deps.detector.next = ["start"]
        spoke = time.perf_counter()
        h.mic.feed(bytes(1280))  # 40 ms in which the detector hears speech start
        await until(lambda: h.speaker.flushes == 1, timeout=1.0)
        assert h.speaker.flushed_at - spoke < 0.2
        assert not h.session._drop_audio, "the answer was finished: what comes next is the new one"
        h.backend.push(LiveEvent("audio", audio=bytes(4800)))
        await until(lambda: h.speaker.queued_ms > 0)  # the reply to what the user said plays
        await h.session.stop()

    run(main())


def test_talking_over_an_answer_still_arriving_drops_the_rest_of_it():
    async def main():
        h = _with_speaker(QueueSpeaker(), echo=False)
        await h.session.start()
        h.backend.push(LiveEvent("audio", audio=bytes(48_000)))
        await until(lambda: h.speaker.queued_ms > 0)
        h.deps.detector.next = ["start"]
        h.mic.feed(bytes(1280))
        await until(lambda: h.speaker.flushes == 1, timeout=1.0)
        played = len(h.speaker.played)
        h.backend.push(LiveEvent("audio", audio=bytes(48_000)))  # the service has not stopped it yet
        h.backend.push(LiveEvent("transcript_out", text="and then", final=False))
        await until(lambda: any(c[0] == "voxling" for c in h.ev.captions) or h.session._out_line)
        await asyncio.sleep(0.02)
        assert len(h.speaker.played) == played and h.speaker.queued_ms == 0
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(LiveEvent("audio", audio=bytes(4800)))  # the new answer
        await until(lambda: len(h.speaker.played) == played + 1)
        await h.session.stop()

    run(main())


def test_the_service_hearing_the_user_also_stops_a_queued_answer():
    async def main():
        h = _with_speaker(QueueSpeaker(), echo=False, detector=False)
        await h.session.start()
        await _finished_answer(h, seconds=5)
        h.backend.push(LiveEvent("activity", active=True))
        await until(lambda: h.speaker.flushes == 1, timeout=1.0)
        await h.session.stop()

    run(main())


def test_with_speakers_the_user_stops_voxling_within_200_ms_and_its_own_echo_never_does():
    async def main():
        guard = CountingGuard("speakers")
        h = _with_speaker(QueueSpeaker(), detector=False)
        h.deps.echo = guard
        await h.session.start()
        await h.session.set_camera(FakeCamera())
        await _finished_answer(h, seconds=30)
        _, echo, levels = conversation(6.0, coupling_db=-18.0)
        user = chunks(speechy(1.0, amp=0.3, freq=330.0, floor_db=-90, seed=40))

        async def feed(pcm: bytes, level: float) -> None:
            n = guard.n
            h.speaker.loudness = level
            h.mic.feed(pcm)
            await until(lambda: guard.n == n + 1, timeout=1.0)

        learn = 100  # 4 s of Voxling's echo alone: it never stops itself
        for m, lv in zip(echo[:learn], levels[:learn]):
            await feed(m, lv)
        assert h.speaker.flushes == 0
        for k, u in enumerate(user):
            await feed(mix(echo[learn + k], u), levels[learn + k])
            if h.speaker.flushes:
                break
        assert h.speaker.flushes == 1 and k + 1 <= 5, f"stopped after {(k + 1) * 40} ms of the user's voice"
        await h.session.stop()

    run(main())


def test_a_user_talking_softly_over_voxling_does_not_teach_the_guard_that_they_are_echo():
    guard = EchoGuard("speakers")
    _, echo, levels = conversation(12.0, coupling_db=-18.0)
    for m, lv in zip(echo[:75], levels[:75]):
        assert guard.process(m, True, lv) == bytes(len(m))
    learned = guard.coupling_db
    soft = chunks(speechy(4.0, amp=0.1, freq=330.0, floor_db=-90, seed=41))  # under the line: not let through
    for k, u in enumerate(soft):
        assert guard.process(mix(echo[75 + k], u), True, levels[75 + k]) == bytes(len(u))
    assert guard.coupling_db <= learned + EchoGuard.RISE_PER_STRETCH_DB + 1e-6
    loud = chunks(speechy(1.0, amp=0.3, freq=330.0, floor_db=-90, seed=42))
    base = 75 + len(soft)
    opened = [guard.process(mix(echo[base + k], u), True, levels[base + k]) != bytes(len(u))
              for k, u in enumerate(loud)]
    assert any(opened[:5]), "speaking up still gets through at once"


def test_echo_louder_after_a_volume_change_never_opens_the_gate_and_is_learned_over_a_few_answers():
    guard = EchoGuard("speakers")
    _, quiet, levels = conversation(4.0, coupling_db=-24.0)
    for m, lv in zip(quiet, levels):
        guard.process(m, True, lv)
    assert guard.coupling_db < -22.0
    _, loud, levels = conversation(4.0, coupling_db=-15.0, seed=12)  # the volume went up 9 dB
    for _ in range(4):  # four answers, with a pause between them
        for m, lv in zip(loud, levels):
            assert guard.process(m, True, lv) == bytes(len(m)), "its own voice never opens the gate"
        for _ in range(10):
            guard.process(bytes(1280), False, 0.0)
    assert guard.coupling_db > -21.0


# --------------------------------------------------------------------------- the spending limit


@pytest.fixture
def book(tmp_path):
    led = spending.Ledger(tmp_path / "spending")
    old = spending.use_ledger(led)
    yield led
    spending.use_ledger(old)


def _usage(dollars: float) -> LiveEvent:
    from voxling.brain.live.fake import FakeLiveBackend

    return FakeLiveBackend.usage(in_audio=int(round(dollars / 3.0 * 1e6)))


async def _at_the_limit(h, dollars: float = 0.12) -> None:
    await h.session.start()
    h.backend.push(_usage(dollars))
    await until(lambda: h.session.usage.in_audio > 0)
    await h.session.tick()
    await until(lambda: any("limit for this conversation" in t for t in h.backend.texts))


def test_the_limit_question_is_asked_aloud_and_on_the_orb(book):
    async def main():
        h = make(spend_limit_conversation=0.10)
        await _at_the_limit(h)
        assert h.session.running and h.session._limit_end_at is None
        said = next(t for t in h.backend.texts if "limit for this conversation" in t)
        assert "You've reached your $0.10 limit for this conversation. Raise it by $0.10 and keep going?" in said
        await until(lambda: h.ev.confirms)
        pill = h.ev.confirms[-1]
        assert pill["kind"] == "limit" and "$0.10 limit for this conversation" in pill["title"]
        assert pill["detail"] == "Raise it by $0.10 and keep going?"
        refused = await call_tool(h, "look", call_id="late")
        assert refused["ok"] is False and "until they agree to raise it" in refused["error"]
        h.clock.advance(120)  # waiting for the answer is not silence
        await h.session.tick()
        await h.session.stop()

    run(main())


def test_a_spoken_yes_raises_the_limit_for_this_conversation_and_goes_on(book):
    async def main():
        h = make(spend_limit_conversation=0.10)
        await _at_the_limit(h)
        await until(lambda: h.ev.pill is not None)
        await say_line(h, ARABIC_YES)
        assert h.session._limit_ask is None and h.ev.pill_cancelled == 1, "the pill goes away"
        assert h.session._spend.raised == pytest.approx(0.20) and h.s.spend_limit_conversation == 0.10
        await until(lambda: any("The user said yes" in t for t in h.backend.texts))
        assert any("This conversation's limit is now $0.20." in n[1] for n in h.ev.notices)
        out = await call_tool(h, "say", call_id="ok", text="go on")
        assert out["ok"] is True, "tools run again"
        from voxling.brain.live.session import LIMIT_GOODBYE_S

        h.clock.advance(LIMIT_GOODBYE_S + 1)
        await h.session.tick()
        assert h.session.running
        h.backend.push(_usage(0.09))  # past the raised limit: it asks again
        await until(lambda: h.session.usage.cost_usd() > 0.2)
        h.clock.advance(1.1)
        await h.session.tick()
        await until(lambda: any("$0.20 limit for this conversation" in t for t in h.backend.texts))
        assert h.session._limit_ask is not None
        await h.session.stop()

    run(main())


def test_yes_on_the_pill_raises_it_too(book):
    async def main():
        h = make(spend_limit_conversation=1.0)
        await _at_the_limit(h, 1.05)
        await until(lambda: h.ev.pill is not None)
        h.ev.click(True)
        await until(lambda: h.session._limit_ask is None)
        assert h.session._spend.raised == pytest.approx(2.0) and h.session.running
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("how", ["no", "silence", "not now"])
def test_no_or_no_answer_ends_the_conversation_politely(book, how):
    async def main():
        h = make(spend_limit_conversation=0.10)
        await _at_the_limit(h)
        await until(lambda: h.ev.pill is not None)
        if how == "no":
            await say_line(h, "لا خلاص")  # "no, that's enough"
        elif how == "not now":
            h.ev.click(False)
        else:
            h.clock.advance(h.s.confirm_timeout_s + 11)
            await h.session.tick()
        await until(lambda: any("Say goodbye" in t for t in h.backend.texts))
        goodbye = next(t for t in h.backend.texts if "Say goodbye" in t)
        assert "change the limit in Settings > Spending" in goodbye
        h.backend.push(LiveEvent("transcript_out", text="Bye for now.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.session._limit_said)
        await h.session.tick()
        await until(lambda: not h.session.running)
        assert h.session._stop_reason == "spending_limit"
        assert "reached your spending limit of $0.10 for a conversation" in h.ev.notices[-1][1]

    run(main())


@pytest.mark.parametrize("period", ["day", "month"])
def test_a_day_or_month_limit_is_not_raised_by_voice(book, period):
    async def main():
        h = make(spend_limit_conversation=0, **{f"spend_limit_{period}": 0.5})
        book.record("task", "m", 0.45)
        await h.session.start()
        h.backend.push(_usage(0.06))
        await until(lambda: h.session.usage.in_audio > 0)
        await h.session.tick()
        await until(lambda: any("Say goodbye" in t for t in h.backend.texts))
        goodbye = next(t for t in h.backend.texts if "Say goodbye" in t)
        assert "can't be raised in a conversation" in goodbye and "Settings > Spending" in goodbye
        assert not h.ev.confirms and h.session._limit_ask is None
        await say_line(h, "yes, raise it")  # a yes changes nothing
        assert h.s.spend_limit_day == (0.5 if period == "day" else 0) and h.session._spend.raised == 0
        await h.session.stop()

    run(main())


def test_the_raise_doubles_up_to_a_cap():
    assert spending.raise_step(1.0) == 1.0
    assert spending.raise_step(0.25) == 0.25
    assert spending.raise_step(20.0) == spending.RAISE_STEP_MAX_USD
    assert spending.raise_step(0) == 0.0
    assert spending.raise_step(spending.MAX_LIMIT_USD) == 0.0
