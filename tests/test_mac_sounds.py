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
    assert shown == [("reply", "The Dock"), ("reply", "The Dock is here.")]
    guide._show_words(-1, "", 0, True)  # it went wrong: whole sentences again
    assert not guide._words.follows


def test_the_real_speaker_can_pause_and_say_how_far_it_got():
    from voxling.voice.stream import SpeakerStream

    assert all(callable(getattr(SpeakerStream, name, None)) for name in ("hold", "resume", "keep", "voice_position"))


def test_a_question_makes_mhm_an_answer():
    assert sounds.asks("Shall I go on?") and not sounds.asks("It is at the bottom.")
