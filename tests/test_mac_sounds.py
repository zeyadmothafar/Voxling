"""A cough does not end Voxling's answer on the Mac, words do, and the caption follows the voice."""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.live.base import LiveEvent
from voxling.mac import live, sounds
from voxling.voice.judge import Heard

from .test_mac_live import PCM, Harness, until
from .test_mac_live_turns import Backend, Detector, reply, said


class Judge:
    """Says what the test tells it to about the next piece of sound."""

    active = True
    speaking = sounding = False

    def __init__(self):
        self.next = []
        self.forgot = 0

    def feed(self, pcm, *, voice=False, strict=False):
        what = self.next.pop(0) if self.next else ""
        return Heard(pcm, speech=what == "speech", other=what == "other", pause=what == "pause")

    def forget(self):
        self.forgot += 1

    def reset(self):
        pass


@pytest.fixture
def talk(monkeypatch):
    for name, value in (("UNNOTICED_S", .12), ("WORDS_S", .2), ("AFTER_S", .05), ("STILL_S", .03), ("GO_ON_S", .15),
                        ("REPLY_S", .15), ("LATE_S", .3)):
        monkeypatch.setattr(sounds, name, value)
    monkeypatch.setattr(live, "TRANSCRIPT_GAP_S", .03)

    def run(steps):
        h = Harness(monkeypatch, backend=Backend())
        h.judge = Judge()
        monkeypatch.setattr(live, "make_judge", lambda: h.judge)
        monkeypatch.setattr(live, "SmartDetector", Detector)
        h.speaker.log = []
        h.speaker.hold = lambda: h.speaker.log.append("hold") or True
        h.speaker.resume = lambda: h.speaker.log.append("resume")

        async def main():
            guide = h.guide(language="English")
            task = asyncio.create_task(guide.run())
            await h.listening()
            h.backend.push(LiveEvent("activity", active=False))  # this service says when it hears somebody
            h.backend.push(said("Where is the Dock?"))
            h.backend.push(reply("The Dock is at the bottom of the screen. "))
            h.backend.push(LiveEvent("audio", audio=b"one"))
            await until(lambda: h.speaker.played == [b"one"])
            h.speaker.is_playing = True
            h.judge.next = ["speech"]
            h.mic.feed(PCM)
            await until(lambda: "hold" in h.speaker.log)
            assert h.speaker.flushes == 0  # it waits, and nothing is dropped yet
            await steps(h, guide)
            guide.stop()
            await asyncio.wait_for(task, timeout=2)
            h.assert_closed()

        asyncio.run(main())
        return h

    return run


def test_a_cough_nobody_noticed_lets_the_voice_go_on(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("audio", audio=b"two"))  # the answer is still being made
        await until(lambda: "resume" in h.speaker.log)
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(.05)
        assert h.speaker.played == [b"one", b"two"] and h.speaker.flushes == 0
        assert h.backend.texts == [] and h.judge.forgot == 1

    talk(steps)


def test_words_end_the_answer_and_are_answered(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(said("No, open Notes"))
        h.backend.push(reply("You can review that in Voxling."))
        h.backend.push(LiveEvent("audio", audio=b"answer"))
        await until(lambda: h.speaker.played == [b"one", b"answer"])
        assert h.speaker.flushes >= 1
        assert ("final_input", "No, open Notes") in h.events

    talk(steps)


def test_a_sneeze_that_cut_the_answer_gets_the_rest_of_it_and_no_bless_you(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(said("Achoo!"))
        h.backend.push(reply("Bless you!"))
        h.backend.push(LiveEvent("audio", audio=b"bless"))
        await until(lambda: h.backend.texts)
        note, = h.backend.texts
        assert "only a sound" in note and "at the bottom of the screen" in note
        assert h.speaker.flushes == 0 and not [e for e in h.events if e == ("heard", "Achoo!")]
        h.speaker.is_playing = False
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(reply("You can move it to the left."))
        h.backend.push(LiveEvent("audio", audio=b"rest"))
        await until(lambda: b"rest" in h.speaker.played)
        assert b"bless" not in h.speaker.played
        assert not any("Bless" in text for _kind, text in h.events)
        assert not [e for e in h.events if e == ("final_input", "Achoo!")]

    talk(steps)


def test_a_sneeze_written_down_late_is_still_no_request(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: "resume" in h.speaker.log)
        h.backend.push(said("Achoo!"))
        await asyncio.sleep(.05)
        assert h.speaker.flushes == 0 and ("final_input", "Achoo!") not in h.events

    talk(steps)


def test_words_that_come_late_end_the_old_answer(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: h.backend.texts)  # taken for a sound: asked to go on
        h.backend.push(said("No, open Notes"))
        await until(lambda: ("final_input", "No, open Notes") in h.events)
        assert h.speaker.flushes >= 1 and not guide._turn_open and guide._reply_at is not None
        h.speaker.is_playing = False
        h.backend.push(reply("It is five."))
        h.backend.push(LiveEvent("audio", audio=b"new"))
        await until(lambda: b"new" in h.speaker.played)
        assert ("reply", "It is five.") in h.events

    talk(steps)


def test_a_service_that_notices_the_cough_late_does_not_end_the_answer(talk):
    async def steps(h, guide):
        await until(lambda: "resume" in h.speaker.log)
        h.backend.push(LiveEvent("interrupted"))  # OpenAI says this before that it hears somebody
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: h.backend.texts)
        assert h.speaker.flushes == 0 and "only a sound" in h.backend.texts[0]

    talk(steps)


def quiet(monkeypatch):
    """A conversation in which nothing is being said yet."""
    h = Harness(monkeypatch, backend=Backend())
    h.judge = Judge()
    monkeypatch.setattr(live, "make_judge", lambda: h.judge)
    monkeypatch.setattr(live, "SmartDetector", Detector)
    h.speaker.log = []
    h.speaker.hold = lambda: h.speaker.log.append("hold") or True
    h.speaker.resume = lambda: h.speaker.log.append("resume")
    return h


@pytest.mark.parametrize("final", [True, False])
def test_a_cough_while_the_answer_is_due_costs_neither_the_question_nor_the_answer(monkeypatch, final):
    for name, value in (("UNNOTICED_S", .12), ("WORDS_S", .2), ("AFTER_S", .05), ("STILL_S", .03)):
        monkeypatch.setattr(sounds, name, value)
    h = quiet(monkeypatch)

    async def main():
        guide = h.guide(language="English")
        task = asyncio.create_task(guide.run())
        await h.listening()
        h.backend.push(LiveEvent("activity", active=False))
        h.backend.push(LiveEvent("transcript_in", text="Open Notes", final=final))
        await until(lambda: ("heard", "Open Notes") in h.events)
        guide._reply_at = guide._reply_at or asyncio.get_running_loop().time()  # an answer is due
        h.judge.next = ["speech"]
        h.mic.feed(PCM)
        await until(lambda: guide._sounds.waits)
        if not final:
            h.backend.push(LiveEvent("transcript_in", text="", final=True))  # Gemini ends the line just before it answers
            await until(lambda: ("final_input", "Open Notes") in h.events)
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: not guide._sounds.waits)
        h.backend.push(reply("You can open it from the Dock."))
        h.backend.push(LiveEvent("audio", audio=b"answer"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.speaker.played == [b"answer"])
        guide.stop()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(main())


def test_a_sound_that_began_before_the_voice_is_waited_for_longer(monkeypatch):
    h = quiet(monkeypatch)
    guide = h.guide(language="English")
    guide._speaker, guide._remote_speech = h.speaker, True
    h.speaker.is_playing = True
    assert guide._sounds.begin(1.0) and guide._sounds._noticed


def test_a_sound_judged_not_to_be_speech_only_pauses(talk):
    async def steps(h, guide):
        await until(lambda: "resume" in h.speaker.log)
        h.speaker.log.clear()
        h.judge.next = ["pause"]
        h.mic.feed(PCM)
        await until(lambda: h.speaker.log == ["hold"])
        h.judge.next = ["other"]
        h.mic.feed(PCM)
        await until(lambda: h.speaker.log == ["hold", "resume"])
        assert h.speaker.flushes == 0 and h.backend.texts == []

    talk(steps)


def test_the_caption_shows_only_the_words_that_were_heard():
    shown = []
    guide = live.LiveGuide("k", lambda *event: shown.append(event))
    guide._show_words(0, "The Dock is here.", 8, False)
    guide._show_words(0, "The Dock is here.", 17, True)
    assert shown == [("line", "0"), ("reply", "The Dock"), ("reply", "The Dock is here.")]
    guide._show_words(-1, "", 0, True)  # it went wrong: whole sentences again
    assert not guide._words.follows


def test_the_real_speaker_can_pause_and_say_how_far_it_got():
    from voxling.voice.stream import SpeakerStream

    assert all(callable(getattr(SpeakerStream, name, None)) for name in ("hold", "resume", "keep", "voice_position"))


def test_a_question_makes_mhm_an_answer():
    assert sounds.asks("Shall I go on?") and not sounds.asks("It is at the bottom.")
