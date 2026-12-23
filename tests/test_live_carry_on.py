"""A cough, a sneeze or a laugh that got past the judge: the words decide (23 Dec 2026: "sometimes it continues fine and
sometimes it says bless you and asks if I want it to continue"). The voice pauses at once; what is left of the answer is
only dropped when words were said. With stand-ins: no microphone, no speaker, no network."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.overheard import stops_the_voice
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.voice.stream import SpeakerStream

from tests.test_live_cough import PausingSpeaker, _conversation, hear
from tests.test_live_session import run, say_line, until
from tests.test_voice_judge import ROOM, WORD, sound
from tests.test_voice_stream import FakeSD

SECOND = bytes(48_000)
SNEEZES = ["Achoo!", "هاتشو!", "¡Achís!", "Atchoum !", "Hatsjoe!"]
STOPS = ["Stop.", "استنى.", "Para.", "Arrête.", "Wacht."]


async def push(h, *events: LiveEvent) -> None:
    for ev in events:
        h.backend.push(ev)
    await until(h.backend._queue.empty)
    await asyncio.sleep(0)


async def wait(h, seconds: float) -> None:
    for _ in range(round(seconds / 0.05)):
        h.clock.advance(0.05)
        await h.session.tick()
        await asyncio.sleep(0)


def said(text: str, seconds: float = 1.0) -> list[LiveEvent]:
    return [LiveEvent("audio", audio=bytes(int(48_000 * seconds))), LiveEvent("transcript_out", text=text)]


CUT = [LiveEvent("activity", active=True), LiveEvent("transcript_out", final=True), LiveEvent("interrupted"),
       LiveEvent("turn_complete")]  # what gemini-4-live sends 0.2 to 0.8 s into a sound it takes for speech


def heard_as(text: str) -> list[LiveEvent]:
    """... and what it sends once the sound is over: all of it in the same moment."""
    return [LiveEvent("activity", active=False), LiveEvent("transcript_in", text=text), LiveEvent("transcript_in", final=True)]


async def answering(text: str = "A mortgage is a loan. You start", *, whole: bool = False, speaker=None,
                    ask: str = "How does a mortgage work?", **kw):
    """A conversation in the middle of a spoken answer; ``whole``: the service has sent all of it."""
    h = _conversation(speaker, **kw)
    await h.session.start()
    await push(h, LiveEvent("activity", active=True), LiveEvent("activity", active=False))
    await say_line(h, ask)
    await push(h, *said(text, 3.0))
    if whole:
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
    await hear(h, sound(ROOM, 800))
    return h


async def noise_like_a_voice(h, ms: int = 200) -> None:
    """A sound that the judge takes for speech, and the quiet after it."""
    await hear(h, sound(WORD, ms))


def captions(h, who: str = "voxling") -> list[str]:
    return [t for w, t, _ in h.ev.captions if w == who]


def whole_lines(h) -> list[str]:
    return [t for w, t, final in h.ev.captions if w == "voxling" and final]


# --------------------------------------------------------------------------- a sneeze that sounds like a voice


@pytest.mark.parametrize("sneeze", SNEEZES)
def test_a_sneeze_in_an_answer_still_being_made_and_the_answer_is_finished(sneeze):
    async def main():
        h = await answering()
        s = h.session
        await noise_like_a_voice(h)
        assert h.speaker.held and h.speaker.flushes == 0, "it pauses at once, and nothing is thrown away yet"
        await push(h, *CUT)
        assert h.speaker.held and h.speaker.flushes == 0 and h.speaker.queued_ms == pytest.approx(3000)
        await push(h, *heard_as(sneeze), *said("Bless you! Shall I go on?"))
        assert not h.speaker.held and h.speaker.flushes == 0
        assert h.speaker.queued_ms == pytest.approx(3000), "the rest goes on, and nothing of the reply to the sneeze"
        await until(lambda: h.backend.texts)
        [note] = h.backend.texts
        assert "You start" in note and "[Voxling]" in note
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("interrupted"), LiveEvent("turn_complete"))
        assert h.speaker.flushes == 0 and h.speaker.queued_ms == pytest.approx(3000)
        await push(h, *said("by paying a part", 2.0), *said(" of it yourself."))
        assert h.speaker.queued_ms == pytest.approx(6000)
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["A mortgage is a loan. You start by paying a part of it yourself."], "one line, as if nothing"
        assert not any("Bless" in t or "Shall" in t for t in captions(h))
        assert captions(h, "you") == ["How does a mortgage work?"], "a sneeze is no line of theirs"
        assert s._job_request == "How does a mortgage work?" and len(h.backend.texts) == 1
        await wait(h, 3)
        assert h.ev.notices == [] and len(h.backend.texts) == 1
        await s.stop()

    run(main())


@pytest.mark.parametrize("sneeze", SNEEZES)
def test_a_sneeze_over_an_answer_that_was_sent_completely(sneeze):
    async def main():
        h = await answering("A mortgage is a loan.", whole=True)
        await noise_like_a_voice(h)
        assert h.speaker.held
        await push(h, LiveEvent("activity", active=True), *heard_as(sneeze), *said("Bless you!"))
        assert not h.speaker.held and h.speaker.flushes == 0
        await push(h, *said(" Shall I go on?"), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == pytest.approx(3000)
        assert h.backend.texts == [], "there is nothing left to finish"
        assert whole_lines(h) == ["A mortgage is a loan."] and captions(h, "you") == ["How does a mortgage work?"]
        # The next question is answered as ever.
        h.speaker.queued_ms = 0.0
        await say_line(h, "And how long does it take?")
        await push(h, *said("Often thirty years."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == pytest.approx(1000) and whole_lines(h)[-1] == "Often thirty years."
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("whole", [False, True])
def test_a_sound_the_service_did_not_even_notice(whole):
    """18:55:13 on 23 Dec: judged speech after 80 ms, no words, and Voxling said nothing until "Can you continue?"."""

    async def main():
        h = await answering("A mortgage is a loan.", whole=whole)
        await noise_like_a_voice(h, 120)
        assert h.speaker.held
        if not whole:
            await push(h, *said(" You start by paying."))  # more of the answer comes meanwhile
        kept = h.speaker.queued_ms
        await wait(h, 0.8)
        assert h.speaker.held, "a word may still be noticed"
        await wait(h, 0.8)
        assert not h.speaker.held and h.speaker.flushes == 0 and h.speaker.queued_ms == kept
        if not whole:
            await push(h, *said(" Then the bank pays the rest."), LiveEvent("transcript_out", final=True),
                       LiveEvent("turn_complete"))
            assert h.speaker.queued_ms == kept + 1000
        assert h.backend.texts == []
        await wait(h, 8)
        assert h.ev.notices == [] and h.backend.texts == [], "nothing is asked, and nobody is told they were not heard"
        await h.session.stop()

    run(main())


def test_the_service_cut_its_answer_for_a_sound_without_words():
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, LiveEvent("activity", active=False), *said("Bless you!"))
        assert h.speaker.queued_ms == pytest.approx(3000), "not heard before it is known what it answers"
        await wait(h, 1)
        assert not h.speaker.held and h.speaker.queued_ms == pytest.approx(3000)
        [note] = h.backend.texts
        assert "You start" in note
        await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"), *said("by paying."))
        assert h.speaker.queued_ms == pytest.approx(4000) and not any("Bless" in t for t in captions(h))
        await h.session.stop()

    run(main())


def test_the_service_notices_the_sound_only_after_the_voice_went_on():
    async def main():
        h = await answering()
        await noise_like_a_voice(h, 120)
        await wait(h, 1.6)
        assert not h.speaker.held
        await push(h, *CUT)
        assert h.speaker.flushes == 0 and h.speaker.held
        await push(h, *heard_as("Achoo!"))
        assert not h.speaker.held and h.speaker.flushes == 0
        await until(lambda: len(h.backend.texts) == 1)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("stop", ["Stop.", "استنى."])
@pytest.mark.parametrize("delay, tells", [(1.4, True), (2.6, True), (4.0, True), (2.6, False)])
def test_words_that_come_after_the_voice_went_on_still_stop_it(whole, stop, delay, tells):
    """A slow connection. ``tells`` False: the service says nothing until it has written the words down."""

    async def main():
        arabic = stop != "Stop."
        h = await answering("الرهن العقاري قرض لشراء بيت. تبدأ" if arabic else "A mortgage is a loan. You start", whole=whole,
                            ask="كيف يعمل الرهن العقاري؟" if arabic else "How does a mortgage work?")
        await noise_like_a_voice(h)
        await wait(h, delay)
        assert not h.speaker.held and h.speaker.flushes == 0
        if tells:
            await push(h, *(CUT[:1] if whole else CUT))
            assert h.speaker.held, "it waits again"
            await wait(h, 0.2)
        await push(h, *(heard_as(stop) if tells else heard_as(stop)[1:]))
        assert h.speaker.flushes == 1 and h.speaker.queued_ms == 0
        assert captions(h, "you")[-1] == stop
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("ask, begun, heard, more, sound_", [
    ("How does a mortgage work?", "A mortgage is a loan. You start", "O que é isso?", "O que é isso?", True),
    ("How does a mortgage work?", "A mortgage is a loan. You start", "¿Dónde estuvo?", "¿Dónde estuvo?", True),
    ("How does a mortgage work?", "A mortgage is a loan. You start", "¡Para!", "", False),
    ("كيف يعمل الرهن العقاري؟", "الرهن العقاري قرض لشراء بيت. تبدأ", "¿Dónde estuvo?", "What is that?", True),
    ("¿Cómo funciona una hipoteca en este país?", "Una hipoteca es un préstamo. Se empieza", "¿Dónde está?", "", False)])
def test_a_sneeze_written_down_as_words_of_another_language(ask, begun, heard, more, sound_):
    """gemini-4-live wrote one and the same sneeze down as four different sentences. Said again, it counts."""

    async def main():
        h = await answering(begun, ask=ask)
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as(heard))
        assert h.speaker.flushes == (0 if sound_ else 1)
        if sound_:
            await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"))
            await wait(h, 0.6)
            await push(h, *said("..."))
            await hear(h, sound(ROOM, 600))
            await noise_like_a_voice(h)
            await push(h, *CUT, *heard_as(more))
            assert h.speaker.flushes == 1 and captions(h, "you")[-1] == more
        await h.session.stop()

    run(main())


def test_a_second_sneeze_while_the_answer_is_being_finished():
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"))
        await until(lambda: len(h.backend.texts) == 1)
        await noise_like_a_voice(h)
        assert h.speaker.held
        await push(h, LiveEvent("activity", active=True), *heard_as("Achoo!"), *said("Bless you!"))
        await until(lambda: len(h.backend.texts) == 2)
        assert "You start" in h.backend.texts[1] and h.speaker.flushes == 0
        await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"), *said("by paying."),
                   LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["A mortgage is a loan. You start by paying."]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("ask, begun, rest, sneeze", [
    ("How does a mortgage work?", "A mortgage is a loan. You start", ("by paying ", "a part of it."), "Achoo!"),
    ("كيف يعمل الرهن العقاري؟", "الرهن العقاري قرض لشراء بيت. تبدأ", ("بدفع جزء ", "من الثمن."), "هاتشو!")])
def test_the_reply_to_a_second_sneeze_is_the_rest_of_the_answer(ask, begun, rest, sneeze, first):
    """Asked to go on, gemini-4-live does so in its reply to the second sneeze. One more note cut that off, and it went on
    after words nobody had heard. ``first``: the reply begins before the sneeze is written down."""

    async def main():
        h = await answering(begun + " " + rest[0], ask=ask)
        h.session.spoken.cut_off = lambda keep: begun
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as(sneeze), *said("..."), LiveEvent("transcript_out", final=True), LiveEvent("interrupted"),
                   LiveEvent("turn_complete"))
        await until(lambda: len(h.backend.texts) == 1)
        await hear(h, sound(ROOM, 600))
        await noise_like_a_voice(h)
        reply = [LiveEvent("audio", audio=SECOND), LiveEvent("transcript_out", text=rest[0])]
        await push(h, LiveEvent("activity", active=True), LiveEvent("interrupted"), LiveEvent("turn_complete"),
                   *(reply + heard_as(sneeze) if first else heard_as(sneeze) + reply))
        await push(h, *said(rest[1]), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        await wait(h, 5)
        assert len(h.backend.texts) == 1, "it goes on by itself: nothing is asked of it again"
        assert h.speaker.flushes == 0 and h.speaker.queued_ms == pytest.approx(5000)
        assert whole_lines(h) == [f"{begun} {rest[0]}{rest[1]}"]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("reply", ["Bless you! ", "No worries, bless you! ", ""])
def test_the_reply_to_a_second_sneeze_is_about_the_sneeze(reply):
    async def main():
        h = await answering("A mortgage is a loan. You start by paying a part")
        h.session.spoken.cut_off = lambda keep: "A mortgage is a loan. You start"
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"), LiveEvent("interrupted"), LiveEvent("turn_complete"))
        await until(lambda: len(h.backend.texts) == 1)
        await hear(h, sound(ROOM, 600))
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), *heard_as("Achoo!"), *(said(reply) if reply else []))
        await wait(h, 0.5)
        await until(lambda: len(h.backend.texts) == 2)
        assert "by paying a part" in h.backend.texts[1]
        if reply:
            await push(h, LiveEvent("transcript_out", final=True), LiveEvent("interrupted"), LiveEvent("turn_complete"))
        await wait(h, 0.6)
        await push(h, *said("by paying a part of it."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        await wait(h, 1)
        assert whole_lines(h) == ["A mortgage is a loan. You start by paying a part of it."]
        assert not any("less you" in t for t in captions(h)) and h.speaker.queued_ms == pytest.approx(4000)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("sneeze", ["Achoo!", "هاتشو!"])
@pytest.mark.parametrize("late", [False, True])
def test_a_short_reply_to_the_sneeze_that_is_complete_before_the_note_arrives(sneeze, late):
    """ "Bless you!" is one second of voice, and all of it can be there before the service has read the note: it began
    too soon to be the rest of the answer. ``late``: the service still says that the note cut something off."""

    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as(sneeze), LiveEvent("audio", audio=SECOND), LiveEvent("transcript_out", text="Bless you!"))
        await wait(h, 0.5)
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        if late:
            await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"))
        assert h.speaker.flushes == 0 and h.speaker.queued_ms == pytest.approx(3000), "nobody hears it"
        await push(h, *said("by paying a part of it."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == pytest.approx(4000) and h.speaker.flushes == 0
        assert whole_lines(h) == ["A mortgage is a loan. You start by paying a part of it."]
        assert not any("Bless" in t for t in captions(h)) and len(h.backend.texts) == 1
        await h.session.stop()

    run(main())


def test_the_rest_of_the_answer_never_comes_it_is_asked_for_once_more_and_then_left():
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"))
        await until(lambda: len(h.backend.texts) == 1)
        h.speaker.queued_ms = 0.0
        await wait(h, 4)
        assert len(h.backend.texts) == 2
        await wait(h, 4)
        assert whole_lines(h) == ["A mortgage is a loan. You start"], "the line is over"
        assert not h.session.overheard.busy
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- words


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("cut", [True, False])
def test_a_word_stops_it_at_once_and_for_good(stop, cut):
    async def main():
        h = await answering()
        n = len(h.backend.audio)
        await hear(h, sound(WORD, 120))
        assert h.speaker.held, "silent within 120 ms of the word's start, before anything is decided"
        assert any(any(p) for p in h.backend.audio[n:]), "and the service hears the word"
        await push(h, *(CUT if cut else CUT[:1]), *heard_as(stop))
        assert h.speaker.flushes == 1 and h.speaker.queued_ms == 0 and not h.speaker.held
        if not cut:
            await push(h, *said("by paying a part"))  # what was still on its way is not played
            assert h.speaker.queued_ms == 0
            await push(h, LiveEvent("turn_complete"))
        await push(h, *said("Okay."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        # "Stop" ends in silence: not even an "Okay." is heard. "Wait" asks for a word back.
        silence = stops_the_voice(stop)
        assert h.speaker.queued_ms == pytest.approx(0 if silence else 1000) and (whole_lines(h)[-1] == "Okay.") != silence
        assert captions(h, "you")[-1] == stop and h.session._job_request == ("" if silence else stop)
        assert h.backend.texts == [], "nothing makes it go on"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("shh", ["Shh!", "ش", "Chut !"])
def test_shh_means_be_quiet(shh):
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as(shh))
        assert h.speaker.flushes == 1 and h.backend.texts == []
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("ask,question,mhm,answer", [
    ("Is the mail to Sara ready?", "It is a draft. Shall I send it?", "Mhm.", "I send it now."),
    ("الإيميل لسارة جاهز؟", "الإيميل جاهز. أبعته دلوقتي؟", "آه", "تمام، هبعته دلوقتي."),
    ("Is de mail aan Sara klaar en kan hij weg?", "Hij is klaar. Zal ik hem nu sturen?", "Uh-huh.", "Ik stuur hem nu.")])
def test_mhm_answers_an_open_question_and_is_nothing_without_one(ask, question, mhm, answer):
    async def main():
        h = await answering(question, whole=True, ask=ask)
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), *heard_as(mhm), *said(answer))
        assert h.speaker.flushes == 1 and captions(h, "you")[-1] == mhm
        assert h.speaker.queued_ms == pytest.approx(1000), "its answer is heard"
        await h.session.stop()
        h = await answering(question.partition(". ")[0] + ".", whole=True, ask=ask)
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), *heard_as(mhm), *said(answer))
        assert h.speaker.flushes == 0 and h.speaker.queued_ms == pytest.approx(3000)
        await h.session.stop()

    run(main())


def test_mhm_answers_a_step_that_waits_for_a_yes():
    async def main():
        h = await answering("I can delete it.", whole=True)
        h.session.tools.pending = SimpleNamespace(decision=None, what="Delete it")
        lines = []
        h.session.tools.on_user_line = lines.append
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), *heard_as("Mhm."))
        assert lines == ["Mhm."]
        h.session.tools.pending = None
        await h.session.stop()

    run(main())


def test_words_that_arrive_just_after_their_answer_began():
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, LiveEvent("activity", active=False), *said("Sure, "))
        assert h.speaker.held
        await wait(h, 0.2)
        await push(h, LiveEvent("transcript_in", text="Make it shorter."), LiveEvent("transcript_in", final=True))
        assert h.speaker.flushes == 1 and h.speaker.queued_ms == pytest.approx(1000), "the whole new answer, and only it"
        assert captions(h, "you")[-1] == "Make it shorter." and h.backend.texts == []
        await push(h, *said("in short."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h)[-1] == "Sure, in short."
        await h.session.stop()

    run(main())


def test_words_in_pieces_and_a_sneeze_before_the_words():
    async def main():
        h = await answering()
        await noise_like_a_voice(h)
        await push(h, *CUT, LiveEvent("transcript_in", text="Achoo!"))
        assert h.speaker.held, "the line is not over"
        await push(h, LiveEvent("transcript_in", text=" What does"), LiveEvent("transcript_in", text=" it cost?"),
                   LiveEvent("transcript_in", final=True))
        assert h.speaker.flushes == 1 and captions(h, "you")[-1] == "Achoo! What does it cost?"
        await h.session.stop()

    run(main())


def test_the_pause_lasts_as_long_as_the_user_speaks():
    async def main():
        sd = FakeSD()
        speaker = SpeakerStream(sd=sd)
        h = await answering(speaker=speaker)
        speaker._clock = h.clock
        await hear(h, sound(WORD, 200))
        await push(h, *CUT)
        for _ in range(12):  # 6 s of speech; the service writes nothing down before its end
            await hear(h, sound(WORD, 40))
            await wait(h, 0.5)
            sd.streams[-1].pull()
            assert speaker.held
        await push(h, *heard_as("I meant something else."))
        assert speaker.pending_ms() < 10 and not speaker.held
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- Voxling is quiet, or about to answer


@pytest.mark.parametrize("line", ["Achoo!", "هاتشو", "[coughs]", "Haha!"])
def test_a_sneeze_while_voxling_is_quiet_gets_no_answer(line):
    async def main():
        h = _conversation()
        s = h.session
        await s.start()
        await push(h, LiveEvent("activity", active=True), *heard_as(line), *said("Bless you!"),
                   LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == 0 and captions(h) == [] and captions(h, "you") == []
        assert s._job_request == "" and s._reply_since is None and s._compute_state()[0] == "listening"
        await wait(h, 9)
        assert h.ev.notices == [] and h.backend.texts == [], "and nobody asks for an answer to it"
        await say_line(h, "What time is it?")
        await push(h, *said("Ten past nine."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == pytest.approx(1000) and whole_lines(h) == ["Ten past nine."]
        await s.stop()

    run(main())


def test_a_sneeze_between_the_question_and_the_answer():
    async def main():
        h = _conversation()
        await h.session.start()
        await say_line(h, "How does a mortgage work?")
        assert h.session._at_work()
        await hear(h, sound(ROOM, 800))
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), *heard_as("Achoo!"), *said("Bless you!"))
        assert h.speaker.queued_ms == 0
        await until(lambda: h.backend.texts)
        assert "How does a mortgage work?" in h.backend.texts[0]
        await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"), *said("A mortgage is a loan."),
                   LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["A mortgage is a loan."] and h.speaker.queued_ms == pytest.approx(1000)
        await h.session.stop()

    run(main())


def test_an_answer_that_begins_during_a_cough_nobody_else_noticed_is_heard_from_its_start():
    async def main():
        h = _conversation()
        await h.session.start()
        await push(h, LiveEvent("activity", active=True), LiveEvent("activity", active=False))
        await say_line(h, "How does a mortgage work?")
        await hear(h, sound(ROOM, 800))
        await noise_like_a_voice(h, 120)
        await push(h, *said("A mortgage"), *said(" is a loan."))
        await wait(h, 1.6)
        assert h.speaker.queued_ms == pytest.approx(2000) and h.backend.texts == []
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["A mortgage is a loan."]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- while a job runs


@pytest.mark.parametrize("words", [False, True])
@pytest.mark.parametrize("sneeze,stop,okay", [("Achoo!", "Stop.", "I stopped it."), ("هاتشو", "وقف", "حاضر، وقفته.")])
def test_a_sneeze_during_a_step_cancels_nothing_and_its_result_still_arrives(words, sneeze, stop, okay):
    async def main():
        go, ended = asyncio.Event(), []

        async def slow(args, ctx):
            try:
                await go.wait()
            except asyncio.CancelledError:
                ended.append("cancelled")
                raise
            ended.append("done")
            return SkillResult(True, "Made the chart.")

        skill = FunctionSkill("test.slow", "Slow.", {"type": "object", "properties": {}}, slow, read_only=True)
        h = _conversation(skills={skill.name: skill})
        s = h.session
        await s.start()
        await say_line(h, "Make a chart")
        await push(h, LiveEvent("tool_call", call_id="s1", name="skill", args={"name": "test.slow", "args": {}}))
        await until(s._tool_tasks_running)
        await hear(h, sound(ROOM, 400))
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), LiveEvent("tool_cancel", ids=("s1",)), LiveEvent("interrupted"),
                   LiveEvent("turn_complete"))
        assert s._tool_tasks_running() and ended == [], "not before it is known that somebody said something"
        await push(h, *heard_as(stop if words else sneeze), *said(okay if words else "Bless you! Shall I go on with it?"))
        if words:
            await until(lambda: ended == ["cancelled"])
            assert h.speaker.queued_ms == pytest.approx(1000), "its answer to the words is heard"
        else:
            assert s._tool_tasks_running() and h.speaker.queued_ms == 0 and captions(h) == []
            await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
            go.set()
            await until(lambda: ended == ["done"])
            await until(lambda: any("Made the chart." in t for t in h.backend.texts))
            assert h.backend.result("s1") is None, "the service withdrew that call: the result goes as a note"
            assert s._job_request == "Make a chart"
            await push(h, *said("The chart is there."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
            assert whole_lines(h) == ["The chart is there."]
        await s.stop()

    run(main())


async def stepping(args: dict):
    """A conversation with a slow step under way, whose call the service took back for a sneeze. ``ran``: every run."""
    ran, go = [], asyncio.Event()

    async def slow(a, ctx):
        ran.append(a)
        try:
            await go.wait()
        except asyncio.CancelledError:
            ran.append("cancelled")
            raise
        return SkillResult(True, f"Wrote {len(ran)}.")

    props = {"type": "object", "properties": {"what": {"type": "string"}}}
    skills = {n: FunctionSkill(n, "Slow.", props, slow, read_only=True) for n in ("test.slow", "test.other")}
    h = _conversation(skills=skills)
    h.ran, h.go = ran, go
    await h.session.start()
    await say_line(h, "Add the lunch to my expenses")
    await push(h, step("s1", **args))
    await until(lambda: len(ran) == 1)
    await hear(h, sound(ROOM, 400))
    await sneeze_over_a_step(h, "s1")
    return h


def step(call_id: str, skill: str = "test.slow", **args) -> LiveEvent:
    return LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": skill, "args": args})


async def sneeze_over_a_step(h, *calls: str, line: str = "Achoo!") -> None:
    await noise_like_a_voice(h)
    await push(h, LiveEvent("activity", active=True), LiveEvent("tool_cancel", ids=calls), LiveEvent("interrupted"),
               LiveEvent("turn_complete"), *heard_as(line))


@pytest.mark.parametrize("again", ["lunch", "the lunch"])
def test_the_same_call_made_again_after_a_sneeze_does_not_run_twice(again):
    """The service took the call back, so gemini-4-live makes it again: the step under way answers that one."""

    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, *said("Bless you! I'll get started"), step("s2", what=again), *said(" on that right away."))
        await wait(h, 1)
        h.go.set()
        await until(lambda: h.backend.result("s2") is not None)
        assert h.ran == [{"what": "lunch"}] and "Wrote 1." in json.dumps(h.backend.result("s2"))
        assert h.backend.result("s1") is None and h.backend.texts == [], "it is told once, and nothing cuts the model off"
        await push(h, *said("The lunch is in."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["The lunch is in."] and h.speaker.queued_ms == pytest.approx(1000)
        await push(h, step("s3", what="dinner"))
        await until(lambda: h.backend.result("s3") is not None)
        assert h.ran == [{"what": "lunch"}, {"what": "dinner"}], "the next one is a step of its own"
        await h.session.stop()

    run(main())


def pieces(*texts: str) -> list[LiveEvent]:
    return [ev for t in texts for ev in said(t)]


@pytest.mark.parametrize("before, after", [
    (("Bless you! Let me", " get that"), (" started for you.",)),  # the sentence goes on behind the first result
    (("Bless you! I'll do that now.",), ()),
    (("يرحمك الله! سأكمل",), (" ذلك الآن.",))])
def test_a_quick_look_in_the_reply_to_a_sneeze_does_not_let_the_rest_of_it_through(before, after):
    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, *pieces(*before), LiveEvent("tool_call", call_id="r1", name="mode", args={"mode": "auto"}))
        await until(lambda: h.backend.result("r1") is not None)
        await push(h, *pieces(*after), step("s2", what="lunch"))
        await wait(h, 0.6)
        assert h.speaker.queued_ms == 0 and captions(h) == []
        h.go.set()
        await until(lambda: h.backend.result("s2") is not None)
        await push(h, *said("The lunch is in."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["The lunch is in."] and h.speaker.queued_ms == pytest.approx(1000)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("again", [("Bless you! ", "Putting that", " together for you now."), ("Bless you! ",), ("Bless", " you! ")])
def test_what_was_dropped_is_said_once_more_after_the_result(again):
    """gemini-4-live did that in one of eleven runs."""

    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, *pieces("Bless you! Putting that"), step("s2", what="lunch"), *pieces(" together for you now."))
        h.go.set()
        await until(lambda: h.backend.result("s2") is not None)
        await push(h, *pieces(*again, "The lunch", " is in."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["The lunch is in."] and h.speaker.queued_ms == pytest.approx(2000)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("end", ["turn_complete", "interrupted"])
def test_the_reply_with_the_repeated_call_is_over_before_the_step_is(end):
    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, *said("Bless you!"), step("s2", what="lunch"), *said(" I'm on it."), LiveEvent("transcript_out", final=True),
                   LiveEvent(end), *([LiveEvent("turn_complete")] if end == "interrupted" else []))
        assert not h.session._model_turn_open and h.speaker.queued_ms == 0 and captions(h) == []
        assert h.session._tool_tasks_running()
        h.go.set()
        await until(lambda: h.backend.result("s2") is not None)
        await push(h, *said("The lunch is in."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert whole_lines(h) == ["The lunch is in."] and h.ran == [{"what": "lunch"}]
        await h.session.stop()

    run(main())


def test_the_call_made_again_is_taken_back_again():
    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, step("s2", what="lunch"))
        await hear(h, sound(ROOM, 600))
        await sneeze_over_a_step(h, "s2")
        assert h.ran == [{"what": "lunch"}]
        h.go.set()
        await until(lambda: any("Wrote 1." in t for t in h.backend.texts))
        assert h.backend.result("s1") is None and h.backend.result("s2") is None
        await push(h, step("s3", what="lunch"))  # sent before the model had read that note
        await until(lambda: h.backend.result("s3") is not None)
        assert h.ran == [{"what": "lunch"}] and "Wrote 1." in json.dumps(h.backend.result("s3"))
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("stop", ["Stop.", "Wait, not that one."])
def test_words_stop_a_step_whose_call_was_made_again(stop):
    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, step("s2", what="lunch"))
        await hear(h, sound(ROOM, 600))
        await sneeze_over_a_step(h, "s2", line=stop)
        await until(lambda: h.ran == [{"what": "lunch"}, "cancelled"])
        await push(h, step("s3", what="dinner"))
        await until(lambda: h.ran[2:] == [{"what": "dinner"}])
        h.go.set()
        await h.session.stop()

    run(main())


def test_another_step_after_a_sneeze_is_no_repetition():
    async def main():
        h = await stepping({"what": "lunch"})
        await push(h, step("s2", "test.other", what="lunch"))
        h.go.set()
        await until(lambda: h.backend.result("s2") is not None)
        assert h.ran == [{"what": "lunch"}] * 2
        await push(h, *said("The other one is done."))
        await wait(h, 0.5)
        assert h.backend.texts == [], "a note would cut that off"
        await push(h, LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        await wait(h, 0.1)
        assert any("Wrote" in t for t in h.backend.texts), "the first one's result goes as a note"
        await h.session.stop()

    run(main())


def test_a_step_begun_before_the_model_read_the_note_waits():
    """The note cuts that reply off and the service takes its call back: begun at once, the step would run twice."""

    async def main():
        ran = []

        async def quick(args, ctx):
            ran.append(1)
            return SkillResult(True, "Made the chart.")

        skill = FunctionSkill("test.quick", "Quick.", {"type": "object", "properties": {}}, quick, read_only=True)
        h = await answering("Sure, I will", skills={skill.name: skill})
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"), step("q1", "test.quick"))
        await wait(h, 0.1)
        await push(h, LiveEvent("tool_cancel", ids=("q1",)), LiveEvent("interrupted"), LiveEvent("turn_complete"))
        await wait(h, 0.6)
        assert ran == []
        await push(h, step("q2", "test.quick"))
        await until(lambda: h.backend.result("q2") is not None)
        assert ran == [1] and h.backend.result("q1") is None
        await h.session.stop()

    run(main())


def test_a_job_asked_for_again_after_a_sneeze_is_not_started_twice():
    async def main():
        h = await answering("I'm on it now. You will")
        s, started = h.session, []

        async def call(name, args):
            started.append(name)
            return {"ok": True}

        s.tools.call = call
        await push(h)
        s.tools.job, s.tools.job_call = asyncio.ensure_future(asyncio.sleep(30)), "j1"
        s._start_tool = s._start_tool
        s.overheard.made(LiveEvent("tool_call", call_id="j1", name="task", args={"op": "delegate", "text": "Write the report"}))
        await noise_like_a_voice(h)
        await push(h, *CUT, LiveEvent("tool_cancel", ids=("j1",)), *heard_as("Achoo!"),
                   LiveEvent("tool_call", call_id="j2", name="task", args={"op": "delegate", "text": "Write the report, please"}))
        await wait(h, 0.6)
        assert started == []
        sent = []

        async def send(call_id, name, result, **how):
            sent.append((call_id, name, result["result"][:20], how["will_continue"]))

        h.backend.send_tool_result = send
        await s.job_update("j1", {"result": "The table is in the report."}, final=True, speak=True)
        assert sent == [("j2", "task", "The table is in the ", False)]
        s.tools.job.cancel()
        await s.stop()

    run(main())


def test_a_cough_during_a_job_does_not_stop_it():
    """18:50:45 on 23 Dec: a sound over "I'm handling that deletion for you now" while a screen job ran."""

    async def main():
        h = await answering("I'm on it now.", whole=True)
        s = h.session
        job = asyncio.ensure_future(asyncio.sleep(30))
        s.tools.screen = job
        assert s.tools.screen_running
        await noise_like_a_voice(h)
        await push(h, LiveEvent("activity", active=True), LiveEvent("activity", active=False), *said("Is everything okay?"),
                   LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        await wait(h, 1)
        assert not job.done() and not s.halted and h.speaker.flushes == 0
        assert h.speaker.queued_ms == pytest.approx(3000) and whole_lines(h) == ["I'm on it now."]
        job.cancel()
        await s.stop()

    run(main())


@pytest.mark.parametrize("sneeze", ["Achoo!", "هاتشو!"])
def test_a_job_whose_call_the_service_takes_back_for_a_sneeze_still_tells_its_end(sneeze):
    """The call of a job stays open until its end. Taken back, it can't be answered any more: the end goes as a note."""

    async def main():
        h = await answering("I'm on it now. You will")
        s = h.session
        s.tools.job = job = asyncio.ensure_future(asyncio.sleep(30))
        s.tools.job_call = "j1"
        assert s.tools.job_running
        await noise_like_a_voice(h)
        await push(h, *CUT, LiveEvent("tool_cancel", ids=["j1"]), *heard_as(sneeze), *said("Bless you!"))
        assert not job.done() and not s.halted
        await s.job_update("j1", {"result": "Opened the file."}, final=False, speak=True)
        await s.job_update("j1", {"result": "The table is in the report."}, final=True, speak=True)
        await until(lambda: any("The table is in the report." in t for t in h.backend.texts))
        assert h.backend.result("j1") is None and "j1" not in s.overheard.withdrawn
        job.cancel()
        await s.stop()

    run(main())


def test_a_step_in_the_answer_to_a_sound_runs_and_what_follows_is_heard():
    """Cut off by a sneeze before it called the tool, the model goes on with the request by itself."""

    async def main():
        ran = []

        async def quick(args, ctx):
            ran.append(1)
            return SkillResult(True, "Made the chart.")

        skill = FunctionSkill("test.quick", "Quick.", {"type": "object", "properties": {}}, quick, read_only=True)
        h = await answering("Sure, I will", skills={skill.name: skill})
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"), *said("Bless you!"),
                   LiveEvent("tool_call", call_id="q", name="skill", args={"name": "test.quick", "args": {}}))
        await wait(h, 0.6)  # no note cut it off
        await until(lambda: ran == [1] and h.backend.result("q") is not None)
        before = h.speaker.queued_ms
        await push(h, *said("The chart is there."), LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        assert h.speaker.queued_ms == before + 1000 and whole_lines(h)[-1] == "The chart is there."
        assert not any("Bless" in t for t in captions(h))
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- what else can happen meanwhile


@pytest.mark.parametrize("what", ["mute", "esc", "reconnecting", "stop", "typed"])
def test_nothing_is_left_waiting(what):
    async def main():
        h = await answering()
        s = h.session
        await noise_like_a_voice(h)
        assert h.speaker.held
        if what == "mute":
            s.set_muted(True)
            assert not h.speaker.held and h.speaker.flushes == 0
        elif what == "esc":
            s.stop_actions()
            assert h.speaker.queued_ms == 0 and not h.speaker.held
        elif what == "reconnecting":
            await push(h, LiveEvent("reconnecting"), LiveEvent("ready"))
            assert not h.speaker.held and h.speaker.flushes == 0
        elif what == "typed":
            s.send_text("Make it shorter")
            await until(lambda: "Make it shorter" in h.backend.texts)
            assert not h.speaker.held
        assert what == "stop" or not s.overheard.busy
        await s.stop()
        assert not s.overheard.busy

    run(main())


def test_a_judge_that_is_not_there_leaves_the_barge_in_as_it_was():
    async def main():
        h = await answering()
        h.echo.judge.failed = True
        h.echo.heard_user = True
        await hear(h, sound(WORD, 40))
        assert h.speaker.flushes == 1
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the caption on the orb


def test_the_caption_goes_on_where_it_was():
    from tests.test_live_spoken import VoiceSpeaker, voice

    class Speaker(VoiceSpeaker):
        held = False

        def hold(self):
            self.held = True
            return True

        def resume(self):
            self.held = False

        def keep(self, position):
            self.queued = min(self.queued, max(self.heard, position))

    async def main():
        text = "A mortgage is a loan for a house. You start"
        pcm, starts = voice(text)
        rest, _ = voice("by paying a part of the price.")
        shown: list[tuple[int, str, bool]] = []
        h = _conversation(Speaker())
        h.ev.voice_caption = lambda line, t, spoken, final: shown.append((line, t[:spoken], final))
        s = h.session
        await s.start()
        speaker = h.speaker
        await say_line(h, "How does a mortgage work?")
        await push(h, LiveEvent("audio", audio=pcm), LiveEvent("transcript_out", text=text + " by pay"))  # words ahead of the sound
        await hear(h, sound(ROOM, 800))

        async def play(seconds):
            for _ in range(round(seconds / 0.05)):
                if not speaker.held:
                    speaker.heard = min(speaker.queued, speaker.heard + 0.05)
                await wait(h, 0.05)

        await play(1.0)
        await noise_like_a_voice(h)
        before = [x for x in shown if x[0] >= 0][-1]
        await push(h, *CUT)
        await play(0.5)
        assert [x for x in shown if x[0] >= 0][-1] == before, "it stands still while the voice waits"
        await push(h, *heard_as("Achoo!"), *said("Bless you!"))
        await until(lambda: h.backend.texts)
        await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"), LiveEvent("audio", audio=rest),
                   LiveEvent("transcript_out", text="by paying a part of the price."),
                   LiveEvent("transcript_out", final=True), LiveEvent("turn_complete"))
        await play(6.0)
        lines = [x for x in shown if x[0] >= 0]
        assert {x[0] for x in lines} == {before[0]}, "the same line"
        assert lines[-1][1:] == ("A mortgage is a loan for a house. You start by paying a part of the price.", True)
        assert not any("Bless" in x[1] for x in lines)
        assert whole_lines(h) == ["A mortgage is a loan for a house. You start by paying a part of the price."]
        await s.stop()

    run(main())


def test_only_as_much_of_the_voice_is_kept_as_there_are_words_for():
    """The sound that came last has no words yet: played, it would be said a second time by the rest of the answer."""

    async def main():
        rng = np.random.default_rng(1)
        speaker = SpeakerStream(sd=FakeSD())
        speaker.start()
        x = (rng.uniform(-0.3, 0.3, 24000 * 2) * 32767).astype("<i2")
        speaker.play(x.tobytes())
        speaker.keep(0.5)
        assert speaker.pending_ms() == pytest.approx(500, abs=1)
        out = speaker._stream.pull() if hasattr(speaker._stream, "pull") else None
        assert out is not None and np.abs(out).max() > 1000
        speaker.stop()

    run(main())


def test_the_note_is_no_answer_and_no_approval():
    from voxling.brain.live.overheard import go_on_note

    note = go_on_note("You start", "")
    assert "You start" in note and "approv" in note.lower()
    assert "Make a chart" in go_on_note("", "Make a chart")
    json.dumps(note)


@pytest.mark.parametrize("written, told", [("A mortgage is a loan. You start by paying a part", "by paying a part"),
                                           ("A mortgage is a loan. You start", "")])
def test_the_note_names_the_words_the_user_did_not_hear(written, told):
    """The model writes ahead of its voice, and goes on after the last word it wrote: a sentence lost its first words."""

    async def main():
        h = await answering(written)
        h.session.spoken.cut_off = lambda keep: "A mortgage is a loan. You start"
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Achoo!"))
        await until(lambda: h.backend.texts)
        [note] = h.backend.texts
        assert 'up to here: "A mortgage is a loan. You start"' in note
        assert (f'your next words, "{told}", were not heard' in note) if told else ("the one that comes after" in note)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("reply, unheard, same", [
    ("You typically ", "You typically borrow a", True), ("you typical", "You typically borrow a", True),
    ("for the debt. You", "for the debt.", True), ("by", "by", True), ("بدفع جزء", "بدفع جزء من الثمن", True),
    ("You", "You typically borrow", None), ("", "You typically", None), (" ", "You typically", None),
    ("Bless you!", "You typically", False), ("You sneezed", "You typically borrow", False),
    ("يرحمك الله", "بدفع جزء", False), ("borrow a part", "You typically borrow a part", False), ("Anything", "", False)])
def test_the_first_words_tell_whether_a_reply_goes_on_with_the_answer(reply, unheard, same):
    from voxling.brain.live.overheard import goes_on_with

    assert goes_on_with(reply, unheard) is same


@pytest.mark.parametrize("reply, same", [("You borrow", True), ("You typically", True), ("You", None), ("You okay?", False),
                                         ("You sneezed", False), ("Bless you", False), ("Borrow a", False)])
def test_the_rest_of_the_answer_in_other_words_is_the_rest_too(reply, same):
    from voxling.brain.live.overheard import goes_on_with

    assert goes_on_with(reply, "You typically borrow a", loosely=True) is same
