"""The orb's caption follows the voice: a word shows when it is heard, and no other word does.

No sound is played and nothing is sent: the voice is made here (a tone for every word, silence between sentences), and
the speaker is a stand-in that says how far it has got, as ``SpeakerStream.voice_position`` does.
"""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from voxling.brain.live import done_claim, spoken
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.session import _tidy_caption
from voxling.brain.live.spoken import RATE, SpokenWords, letters, split_words

from tests.test_live_session import make, run, say_line, until

LINE = ("I opened your mail and started a new message to Sara. The report from Monday is attached, and the numbers are "
        "final. Tell me when I should send it.")
ARABIC = "فتحت بريدك في Gmail وبدأت رسالة جديدة إلى سارة. أرفقت التقرير الساعة 10:30 والأرقام نهائية."


def voice(text: str, pace: float = 0.058) -> "tuple[bytes, list[tuple[str, float]]]":
    """Speech as far as the caption can tell: a tone as long as each word takes, and a pause after a sentence.
    Returns the sound and when each word starts."""
    out, starts, t = [], [], 0.0
    for word in text.split():
        n = int(letters(word) * pace * RATE)
        wave = 6000.0 * np.sin(np.arange(n) * 2 * np.pi * 180 / RATE)
        starts.append((word, t))
        out.append(wave)
        t += n / RATE
        gap = 0.4 if word[-1] in ".!?؟" else 0.18 if word[-1] in ",،" else 0.0
        out.append(np.zeros(int(gap * RATE)))
        t += int(gap * RATE) / RATE
    return np.concatenate(out).astype("<i2").tobytes(), starts


class VoiceSpeaker:
    """Holds the queue as the real speaker does; the test says how much of it has been heard."""

    def __init__(self) -> None:
        self.queued = self.heard = 0.0
        self.flushes = 0
        self.fail = False

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.flush()

    def play(self, pcm: bytes) -> None:
        self.queued += len(pcm) / 2 / RATE

    def flush(self) -> None:
        self.flushes += 1
        self.queued = self.heard

    @property
    def playing(self) -> bool:
        return self.heard < self.queued - 1e-6

    def level(self) -> float:
        return 0.5 if self.playing else 0.0

    def pending_ms(self) -> float:
        return (self.queued - self.heard) * 1000.0

    def voice_position(self) -> tuple[float, float]:
        return self.heard, self.queued


class Desk:
    """``SpokenWords`` with a voice that is heard as time goes by."""

    def __init__(self) -> None:
        self.t = 0.0
        self.speaker = VoiceSpeaker()
        self.shown: list[tuple[int, str, int, bool]] = []
        self.at: list[tuple[str, float]] = []  # (word, how much voice had been heard when it showed)
        self.words = SpokenWords(self.speaker.voice_position, self._show, lambda: self.t)

    def _show(self, line, text, count, final):
        before = self.text(line)
        self.shown.append((line, text, count, final))
        assert text[:count].startswith(before), "a word on the screen never changes"
        self.at += [(w, self.speaker.heard) for w in text[:count][len(before):].split()]

    def text(self, line: int = 0) -> str:
        return next((t[:n] for i, t, n, _ in reversed(self.shown) if i == line), "")

    def play(self, pcm: bytes) -> None:
        self.words.play(self.speaker, pcm)

    def say(self, text: str) -> None:
        self.words.say(text)
        self.words.allow()

    def run(self, seconds: float, talking: bool = True) -> None:
        for _ in range(round(seconds / 0.05)):
            self.t += 0.05
            if talking:
                self.speaker.heard = min(self.speaker.queued, self.speaker.heard + 0.05)
            self.words.tick()


def like_gemini(desk: Desk, text: str, sound: bytes, starts, seconds: float = 60.0) -> None:
    """Gemini Live's way: about a second of words, then the sound of that second, a second ahead of the voice."""
    n, sent, said = 0, 0, 0
    words = text.split()
    while n * 1.0 < len(sound) / 2 / RATE and n * 1.0 < seconds:
        upto = sum(1 for _, t in starts if t < n + 1.0)
        if upto > said:
            desk.say((" " if said else "") + " ".join(words[said:upto]))
            said = upto
        desk.play(sound[sent: sent + RATE * 2])
        sent += RATE * 2
        desk.run(0.3 if n == 0 else 1.0)
        n += 1


def off_by(desk: Desk, starts) -> list[float]:
    assert [w for w, _ in desk.at] == [w for w, _ in starts], "every word showed, once and in order"
    return [seen - start for (_, seen), (_, start) in zip(desk.at, starts)]


# --------------------------------------------------------------------------- in step with the voice


@pytest.mark.parametrize("text", [LINE, ARABIC], ids=["english", "arabic"])
def test_each_word_shows_when_it_is_heard(text):
    desk, (sound, starts) = Desk(), voice(text)
    like_gemini(desk, text, sound, starts)
    desk.words.finish()
    desk.run(3.0)
    off = off_by(desk, starts)
    assert max(abs(x) for x in off) <= 0.3 and sum(abs(x) <= 0.2 for x in off) >= 0.8 * len(off), off
    assert desk.shown[-1] == (0, text, len(text), True)


@pytest.mark.parametrize("pace", [0.045, 0.058, 0.075])
def test_words_that_come_long_before_their_sound_still_wait_for_it(pace):
    """OpenAI and the voices on this PC send the whole answer at once, in a fast or a slow voice."""
    desk, (sound, starts) = Desk(), voice(LINE, pace)
    desk.say(LINE)
    desk.run(0.5)
    assert desk.shown == [], "nothing was heard yet"
    for i in range(0, len(sound), RATE):
        desk.play(sound[i: i + RATE])
    desk.words.finish()
    desk.run(len(sound) / 2 / RATE + 1.0)
    off = off_by(desk, starts)
    assert max(abs(x) for x in off) <= 0.45 and sum(abs(x) <= 0.25 for x in off) >= 0.85 * len(off), off


def test_the_words_stop_while_the_voice_pauses_and_go_on_with_it():
    desk, (sound, _) = Desk(), voice(LINE)
    desk.say(LINE)
    desk.play(sound)
    desk.run(2.0)
    before = desk.text()
    assert before and before != LINE
    desk.run(8.0, talking=False)  # a cough: the voice waits
    assert desk.text() == before and not desk.shown[-1][3]
    desk.words.finish()
    desk.run(20.0)
    assert desk.text() == LINE and desk.shown[-1][3]


def test_a_stopped_voice_leaves_only_the_words_that_were_heard():
    desk, (sound, starts) = Desk(), voice(LINE)
    desk.say(LINE)
    desk.play(sound)
    desk.run(2.0)
    desk.speaker.flush()
    desk.run(10.0)
    heard = [w for w, t in starts if t < 2.0]
    said = desk.text().split()
    assert heard[: len(said)] == said and len(heard) - len(said) <= 1
    assert desk.shown[-1][1:] == (desk.text(), len(desk.text()), True), "the words nobody heard are not even laid out"


def test_a_line_that_the_service_ends_just_before_it_says_interrupted():
    """Gemini's order: the end of the words, then "interrupted". The rest is not hurried onto the screen in between."""
    desk, (sound, _) = Desk(), voice(LINE)
    desk.say(LINE)
    desk.play(sound[: 3 * RATE * 2])
    desk.run(1.5)
    before = desk.text()
    desk.words.finish()
    desk.speaker.flush()
    desk.words.finish(cut=True)
    desk.run(3.0)
    assert len(desk.text().split()) - len(before.split()) <= 1


def test_what_comes_after_a_stop_is_a_new_line_in_step_again():
    desk, (sound, _) = Desk(), voice(LINE)
    desk.say(LINE)
    desk.play(sound)
    desk.run(2.0)
    desk.speaker.flush()
    desk.words.finish(cut=True)
    desk.at.clear()
    from_here = desk.speaker.heard
    again, starts = voice("Of course. What should I change?")
    desk.say("Of course. What should I change?")
    desk.play(again)
    desk.words.finish()
    desk.run(6.0)
    assert desk.shown[-1][:2] == (1, "Of course. What should I change?") and desk.shown[-1][3]
    assert all(abs(seen - from_here - t) <= 0.35 for (_, seen), (_, t) in zip(desk.at, starts))


def test_a_word_in_two_pieces_shows_whole():
    desk, (sound, _) = Desk(), voice("Your presentation is open.")
    desk.say("Your presen")
    desk.play(sound)
    desk.run(0.5)
    assert desk.text() in ("", "Your")
    desk.say("tation is open.")
    desk.words.finish()
    desk.run(4.0)
    assert desk.text() == "Your presentation is open."


def test_a_step_ends_the_line_and_the_next_words_start_another():
    desk = Desk()
    first, _ = voice("Opening your mail.")
    desk.say("Opening your mail. The")
    desk.play(first)
    desk.words.end_sentences()
    desk.run(3.0)
    assert desk.text(0) == "Opening your mail." and desk.shown[-1][3]
    assert not desk.text(1), "its sound has not come"
    second, _ = voice("The draft is ready.")
    desk.say(" draft is ready.")
    desk.play(second)
    desk.words.finish()
    desk.run(4.0)
    assert desk.text(1) == "The draft is ready." and desk.shown[-1][3]


def test_words_with_no_voice_are_text_whole_sentences_as_they_come():
    """The practice conversation says nothing aloud."""
    desk = Desk()
    desk.words.has_voice = False
    for piece in ("Hi, ", "I'm ", "Voxling. ", "This is "):
        desk.say(piece)
        desk.run(0.1)
    assert {t[:n] for _, t, n, _ in desk.shown} == {"Hi, I'm Voxling."}
    desk.words.finish()
    desk.run(0.1)
    assert desk.text() == "Hi, I'm Voxling. This is"


def test_a_voice_that_never_comes_leaves_the_text():
    desk = Desk()
    desk.say("The voice is broken today.")
    desk.words.finish()
    desk.run(1.0)
    assert desk.shown == []
    desk.run(3.0)
    assert desk.text() == "The voice is broken today."


# --------------------------------------------------------------------------- the words themselves


@pytest.mark.parametrize("raw", [
    "Reading the email.Creating the draft.", "Opening it. Opening it. Now the draft.", "Done,name:files.open}",
    "Version 3.5 is out. It costs $12.50.", "تم فتح الملف. تم فتح الملف. ماذا الآن؟", "Say \"yes.\" Then wait."])
def test_a_finished_line_reads_like_the_whole_sentence_caption(raw):
    line = spoken.Line(0, raw=raw, words=split_words(raw, ended=True))
    assert line.text(len(line.words)) == _tidy_caption(raw)


def test_a_sentence_that_may_be_said_twice_or_a_leaked_call_waits():
    words = split_words("Opening it. Opening")
    assert [w.text for w in words if w.waits] == ["Opening"]
    assert not any(w.waits for w in split_words("Opening it. Opening the draft"))
    assert split_words("Done,name")[-1].waits
    assert [w.text for w in split_words("Done,name:fi")] == ["Done"]


def test_words_are_apart_in_a_language_without_spaces():
    line = spoken.Line(0, words=split_words("今天天气很好。明天 OK", ended=True))
    assert len(line.words) == 9 and line.text(8) == "今天天气很好。明天"


# --------------------------------------------------------------------------- through the session: what must stay hidden


def follow(**settings):
    h = make(**settings)
    h.deps.speaker = h.speaker = VoiceSpeaker()
    h.voice = []
    h.ev.voice_caption = lambda *a: h.voice.append(a)
    return h


def seen(h) -> str:
    """Everything the orb ever showed, line by line."""
    lines: dict[int, str] = {}
    for line, text, count, _ in h.voice:
        lines[line] = text[:count]
    return " | ".join(t for n, t in sorted(lines.items()) if n >= 0 and t)


async def hear(h, seconds: float) -> None:
    for _ in range(round(seconds / 0.05)):
        h.clock.advance(0.05)
        h.speaker.heard = min(h.speaker.queued, h.speaker.heard + 0.05)
        await h.session.tick()
    await asyncio.sleep(0)


async def answer(h, text: str, *, end: bool = True) -> None:
    """A spoken answer: words and sound together, a second at a time."""
    sound, starts = voice(text)
    words, said = text.split(), 0
    for n in range(0, len(sound) // (RATE * 2) + 1):
        upto = sum(1 for _, t in starts if t < n + 1.0)
        h.backend.push(LiveEvent("audio", audio=sound[n * RATE * 2: (n + 1) * RATE * 2]))
        if upto > said:
            h.backend.push(LiveEvent("transcript_out", text=(" " if said else "") + " ".join(words[said:upto])))
            said = upto
    if end:
        h.backend.push(LiveEvent("transcript_out", final=True))
        h.backend.push(LiveEvent("turn_complete"))
    await until(lambda: h.backend._events.empty() if hasattr(h.backend, "_events") else True)
    await asyncio.sleep(0.02)


def test_an_answer_shows_word_by_word_on_the_orb_and_whole_sentences_elsewhere():
    async def main():
        h = follow()
        await h.session.start()
        assert h.voice == [(-1, "", 0, False)], "the orb is told that the words come with the voice"
        await answer(h, "Your mail is open. Sara wrote twice today.")
        await hear(h, 6.0)
        assert seen(h) == "Your mail is open. Sara wrote twice today."
        counts = [c for n, _, c, _ in h.voice if n == 0]
        assert counts == sorted(counts) and len(set(counts)) >= 6, "word by word"
        assert h.voice[-1][3]
        # The panel, the screen reader and the history get sentences, each line finished once.
        mine = [c for c in h.ev.captions if c[0] == "voxling"]
        assert all(text.endswith(".") for _, text, _ in mine), mine
        assert [text for _, text, final in mine if final] == ["Your mail is open. Sara wrote twice today."]
        await h.session.stop()

    run(main())


def test_a_speaker_that_cannot_tell_keeps_the_captions_as_they_were():
    async def main():
        h = make()
        calls = []
        h.ev.voice_caption = lambda *a: calls.append(a)
        await h.session.start()
        h.backend.push(LiveEvent("audio", audio=b"pcm1"))
        h.backend.push(LiveEvent("transcript_out", text="Opening it now.", final=True))
        await until(lambda: ("voxling", "Opening it now.", True) in h.ev.captions)
        assert calls == [] and h.speaker.played == [b"pcm1"]
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("broken", ["voice_position", "words"])
def test_a_caption_that_fails_costs_neither_the_voice_nor_the_checks(broken, monkeypatch):
    async def main():
        h = follow()
        await h.session.start()

        def fail(*_a, **_k):
            raise RuntimeError("made up")

        if broken == "voice_position":
            h.session.spoken._position = fail
        else:
            monkeypatch.setattr(spoken, "split_words", fail)
        await answer(h, "Your mail is open. Sara wrote twice today.")
        await hear(h, 6.0)
        assert h.speaker.queued == pytest.approx(len(voice("Your mail is open. Sara wrote twice today.")[0]) / 2 / RATE, abs=0.1)
        assert h.voice[-1] == (-1, "", 0, True) and len(h.voice) == 2, "said once: whole sentences again"
        assert [c[1] for c in h.ev.captions if c[0] == "voxling" and c[2]] == ["Your mail is open. Sara wrote twice today."]
        assert h.session._running
        await h.session.stop()

    run(main())


def test_talking_over_voxling_stops_the_words_too():
    async def main():
        h = follow(echo=False)
        await h.session.start()
        await answer(h, LINE, end=False)
        await hear(h, 2.0)
        before = seen(h)
        assert before and before != LINE
        h.deps.detector.next = ["start"]
        h.mic.feed(bytes(1280))
        await until(lambda: h.speaker.flushes >= 1)
        h.backend.push(LiveEvent("transcript_out", text=" And one more thing."))  # the service has not stopped yet
        await asyncio.sleep(0.02)
        await hear(h, 5.0)
        assert LINE.startswith(seen(h)) and len(seen(h).split()) - len(before.split()) <= 1
        assert h.voice[-1][3], "the line is over, so the caption goes"
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("state", [done_claim.FAILED, done_claim.UNVERIFIED])
def test_a_done_that_was_not_checked_is_never_shown(state):
    async def main():
        h = follow()
        await h.session.start()
        h.session._claim_state = state
        await answer(h, "It's done, the workbook is saved on your desktop.")
        await hear(h, 6.0)
        assert seen(h) == ""
        h.session._claim_state = ""
        await answer(h, "I could not save it yet.")
        await hear(h, 4.0)
        assert seen(h) == "I could not save it yet."
        await h.session.stop()

    run(main())


def test_with_the_done_gate_up_words_show_once_their_sentence_claims_nothing():
    async def main():
        h = follow()
        await h.session.start()
        h.session._claim_state = done_claim.FAILED
        sound, _ = voice("I am still looking at the file.")
        h.backend.push(LiveEvent("audio", audio=sound))
        h.backend.push(LiveEvent("transcript_out", text="I am still looking"))
        await asyncio.sleep(0.02)
        await hear(h, 1.0)
        assert seen(h) == "" and h.speaker.queued == 0.0, "held: this may still become a claim"
        h.backend.push(LiveEvent("transcript_out", text=" at the file."))
        await asyncio.sleep(0.02)
        await hear(h, 4.0)
        assert seen(h) == "I am still looking at the file."
        await h.session.stop()

    run(main())


def test_an_answer_in_the_wrong_language_is_never_shown():
    async def main():
        h = follow(language="", ui_language="en")
        h.session._drift_grace_s = 0.02
        await h.session.start()
        await say_line(h, "Okay, what do you think about the Bitcoin future for 2027, and based on this?")
        await answer(h, "بناءً على تحليلات الخبراء، السعر قد يرتفع.")
        await hear(h, 4.0)
        assert seen(h) == ""
        await answer(h, "It peaks the year after each halving, so it could be a quieter year.")
        await hear(h, 8.0)
        assert seen(h) == "It peaks the year after each halving, so it could be a quieter year."
        await h.session.stop()

    run(main())


def test_a_step_line_and_the_answer_after_it():
    async def main():
        h = follow()
        await h.session.start()
        await answer(h, "Opening your mail.", end=False)
        h.backend.push(h.backend.tool_call("t1", "look"))
        await until(lambda: h.backend.result("t1") is not None)
        await hear(h, 3.0)
        assert seen(h) == "Opening your mail."
        await answer(h, "It is open now.")
        await hear(h, 4.0)
        assert seen(h) == "Opening your mail. | It is open now."
        await h.session.stop()

    run(main())


def test_ending_the_conversation_ends_the_line():
    async def main():
        h = follow()
        await h.session.start()
        await answer(h, LINE, end=False)
        await hear(h, 2.0)
        before = seen(h)
        await h.session.stop("user")
        assert len(seen(h).split()) - len(before.split()) <= 1 and h.voice[-1][3]

    run(main())


def test_an_answer_cut_off_by_a_cough_keeps_only_whole_words_and_the_line_goes_on():
    """The words come ahead of the sound: those there is no sound for are said later on, by the rest of the answer."""
    desk, (sound, starts) = Desk(), voice(LINE)
    desk.speaker.keep = lambda position: setattr(desk.speaker, "queued", min(desk.speaker.queued, max(desk.speaker.heard, position)))
    desk.say(LINE[: LINE.index("report")])
    desk.play(sound[: int(2.6 * RATE) * 2])
    desk.run(1.5)
    before = desk.text()
    kept = desk.words.cut_off(desk.speaker.keep)
    end = desk.speaker.queued
    assert kept and LINE.startswith(kept) and kept.startswith(before)
    following = starts[len(kept.split())][1]
    assert abs(end - following) <= 0.2 and end <= 2.6, "the voice ends where the next word would begin"
    desk.run(3.0)
    assert desk.text() == kept and not desk.shown[-1][3], "the line is not over"
    rest = LINE[len(kept):]
    more, _ = voice(rest)
    desk.play(more)
    desk.say(rest)
    desk.words.finish()
    desk.run(12.0)
    assert desk.text() == LINE and {i for i, *_ in desk.shown} == {0}


def test_sound_whose_words_have_not_come_is_not_kept_either():
    desk, (sound, starts) = Desk(), voice(LINE)
    desk.speaker.keep = lambda position: setattr(desk.speaker, "queued", min(desk.speaker.queued, max(desk.speaker.heard, position)))
    desk.say("I opened your mail")
    desk.play(sound[: int(2.6 * RATE) * 2])
    desk.run(0.6)
    kept = desk.words.cut_off(desk.speaker.keep)
    assert kept == "I opened your mail"
    assert abs(desk.speaker.queued - starts[4][1]) <= 0.2


def test_a_speaker_that_cannot_drop_its_end_tells_nothing():
    desk, (sound, _) = Desk(), voice(LINE)
    desk.say(LINE)
    desk.play(sound)
    assert desk.words.cut_off(None) is None and desk.speaker.queued > 5
