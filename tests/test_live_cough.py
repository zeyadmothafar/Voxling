"""A cough, a sneeze or a door doesn't stop Voxling (23 Dec 2026: "when its talking if i sneeze or cough it stops
talking"), and a word still does. The conversation with stand-ins: no microphone, no speaker, no network."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from voxling.brain.live.base import LiveEvent
from voxling.core.config import Settings
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.voice.echo import make_echo_parts
from voxling.voice.judge import CHUNK, SpeechJudge, make_judge
from voxling.voice.stream import EchoGuard, SpeakerStream

from tests.test_live_session import make, run, until
from tests.test_live_voice_behaviour import QueueSpeaker, _finished_answer, _with_speaker
from tests.test_voice_judge import COUGH, KNOCK, ROOM, UNSURE, WORD, _dry_cough, _pcm, _syllables, judge, sound
from tests.test_voice_stream import FakeSD


class PausingSpeaker(QueueSpeaker):
    """A speaker with an answer in its queue that can wait, as the real one can."""

    def __init__(self) -> None:
        super().__init__()
        self.held = False
        self.calls: list[str] = []

    def hold(self) -> bool:
        self.calls.append("hold")
        self.held = self.queued_ms > 0
        return self.held

    def resume(self) -> None:
        self.calls.append("resume")
        self.held = False

    def flush(self) -> None:
        super().flush()
        self.calls.append("flush")
        self.held = False

    @property
    def playing(self) -> bool:
        return self.queued_ms > 0 and not self.held


class JudgedEcho:
    """Headphones: the guard lets everything through, and the judge hears it."""

    def __init__(self, judge_) -> None:
        self.judge = judge_
        self.shuts = 0
        self.heard_user = False

    def process(self, pcm, speaker_playing, speaker_level):
        return pcm

    def shut(self) -> None:
        self.shuts += 1


def _conversation(speaker=None, judge_=None, **kw):
    h = _with_speaker(speaker or PausingSpeaker(), **kw)
    h.deps.echo = h.echo = JudgedEcho(judge_ if judge_ is not None else judge())
    return h


async def hear(h, pieces: list[bytes]) -> None:
    """The microphone hears these, one after the other."""
    for p in pieces:
        n = len(h.backend.audio)
        h.mic.feed(p)
        await until(lambda n=n: len(h.backend.audio) > n)


def loud(h, since: int = 0) -> bytes:
    """The sound that went to the service since then (silence left out)."""
    out = b"".join(h.backend.audio[since:])
    return b"".join(c for c in (out[i : i + CHUNK] for i in range(0, len(out), CHUNK)) if any(c))


def test_a_cough_over_the_answer_only_makes_it_wait_and_the_service_never_hears_it():
    async def main():
        h = _conversation()
        await h.session.start()
        h.backend.push(LiveEvent("audio", audio=bytes(48_000)))  # an answer still being made
        await until(lambda: h.speaker.queued_ms > 0)
        await hear(h, sound(ROOM, 800))
        await hear(h, sound(COUGH, 320))
        assert h.speaker.held and h.session._compute_state()[0] == "speaking", "the orb doesn't flicker"
        h.backend.push(LiveEvent("audio", audio=bytes(48_000)))  # more of it arrives meanwhile, and is kept
        await until(lambda: h.speaker.queued_ms > 1500)
        await hear(h, sound(ROOM, 600))
        assert h.speaker.calls == ["hold", "resume"] and h.speaker.flushes == 0
        assert not h.session._drop_audio and h.speaker.queued_ms == pytest.approx(2000)
        assert loud(h) == b"" and h.echo.shuts, "silence went out in its place"
        assert "start" not in [c for c in h.deps.detector.next] and not h.deps.detector.speaking
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("finished", [True, False])
def test_a_word_over_the_answer_silences_it_at_once_and_the_service_hears_all_of_it(finished):
    async def main():
        h = _conversation()
        await h.session.start()
        if finished:
            await _finished_answer(h, seconds=5)
        else:
            h.backend.push(LiveEvent("audio", audio=bytes(48_000)))
            await until(lambda: h.speaker.queued_ms > 0)
        await hear(h, sound(ROOM, 800))
        word = sound(WORD, 320)
        await hear(h, word[:3])
        assert h.speaker.held, "within 120 ms of the word's start"
        await hear(h, word[3:])
        assert loud(h).endswith(b"".join(word))
        assert h.speaker.flushes == 0, "what is left of the answer is only dropped once there are words (test_live_carry_on)"
        h.backend.push(LiveEvent("transcript_in", text="Stop.", final=True))
        await until(lambda: h.speaker.flushes == 1)
        assert h.session._drop_audio is not finished  # the rest of an answer still being made is not played
        assert h.speaker.queued_ms == 0 and h.speaker.calls[-1] == "flush" and not h.session._voice_waits
        await h.session.stop()

    run(main())


def test_typing_and_a_door_do_not_even_make_it_wait():
    async def main():
        h = _conversation()
        await h.session.start()
        await _finished_answer(h, seconds=5)
        for _ in range(3):
            await hear(h, sound(ROOM, 200) + sound(KNOCK, 80))
        assert h.speaker.calls == [] and loud(h) == b""
        await h.session.stop()

    run(main())


def test_the_service_or_a_detector_alone_no_longer_stops_the_voice():
    async def main():
        h = _conversation()
        await h.session.start()
        await _finished_answer(h, seconds=5)
        h.backend.push(LiveEvent("activity", active=True))  # what it heard was judged not to be speech
        await until(lambda: h.session._activity)
        h.deps.detector.next = ["start"]
        h.echo.heard_user = True
        await hear(h, sound(ROOM, 80))
        assert h.speaker.flushes == 0
        await h.session.stop()

    run(main())


def test_a_judge_that_failed_leaves_things_as_they_were():
    async def main():
        h = _conversation()
        h.echo.judge.failed = True
        await h.session.start()
        await _finished_answer(h, seconds=5)
        h.echo.heard_user = True
        await hear(h, sound(ROOM, 40))
        assert h.speaker.flushes == 1
        await h.session.stop()

    run(main())


def test_a_speaker_that_cannot_wait_plays_on_until_it_is_judged():
    async def main():
        h = _conversation(QueueSpeaker())
        await h.session.start()
        await _finished_answer(h, seconds=5)
        await hear(h, sound(COUGH, 320) + sound(ROOM, 400))
        assert h.speaker.flushes == 0
        await hear(h, sound(WORD, 160))
        assert h.speaker.flushes == 1
        await h.session.stop()

    run(main())


def test_muting_while_the_voice_waits_lets_it_go_on():
    async def main():
        h = _conversation()
        await h.session.start()
        await _finished_answer(h, seconds=5)
        await hear(h, sound(COUGH, 160))
        assert h.speaker.held
        h.session.set_muted(True)
        assert not h.speaker.held and h.speaker.flushes == 0 and h.echo.judge.evidence == 0.0
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- Voxling is quiet


def test_a_cough_in_the_quiet_opens_no_turn_and_counts_as_nothing():
    async def main():
        h = _conversation()
        await h.session.start()
        await hear(h, sound(ROOM, 400) + sound(COUGH, 400) + sound(ROOM, 400))
        s = h.session
        assert COUGH > int(np.max(np.abs(np.frombuffer(loud(h), dtype="<i2")))), "only the room went out"
        assert not s._heard_speech and s._unheard_since is None and s._reply_since is None and not s._activity
        # Silence in place of the cough is no news about the room for the detector either.
        assert all(any(p) for p in h.deps.detector.fed)
        await s.stop()

    run(main())


def test_a_quiet_room_is_sent_as_it_is_and_costs_nothing_more():
    async def main():
        h = _conversation()
        await h.session.start()
        room = sound(ROOM, 1000)
        await hear(h, room)
        assert h.backend.audio == room and h.backend.texts == []
        await h.session.stop()

    run(main())


def test_a_soft_yes_to_a_question_is_not_dropped_while_voxling_waits_for_it():
    async def main():
        h = _conversation()
        await h.session.start()
        s = h.session
        s._reply_since = h.clock()
        assert s._at_work()
        s.tools.pending = SimpleNamespace(decision=None)
        assert not s._at_work()
        yes = sound(UNSURE, 120)
        await hear(h, sound(ROOM, 400) + yes + sound(ROOM, 400))
        assert b"".join(yes) in loud(h)
        s.tools.pending = None
        await s.stop()

    run(main())


# --------------------------------------------------------------------------- Voxling works without speaking


def test_a_cough_during_a_step_does_not_disturb_it():
    async def main():
        go, done = asyncio.Event(), []

        async def slow(args, ctx):
            await go.wait()
            done.append(True)
            return SkillResult(True, "Made the chart.")

        skill = FunctionSkill("test.slow", "Slow.", {"type": "object", "properties": {}}, slow, read_only=True)
        h = _conversation(skills={skill.name: skill})
        await h.session.start()
        h.backend.push(LiveEvent("tool_call", call_id="s", name="skill", args={"name": "test.slow", "args": {}}))
        await until(lambda: h.session._tool_tasks_running())
        assert h.session._at_work() and not h.session._speaker_has_audio()
        await hear(h, sound(ROOM, 200) + sound(COUGH, 400) + sound(UNSURE, 80) + sound(ROOM, 400))
        assert loud(h) == b"", "the service would have withdrawn the step"
        assert h.speaker.calls == [] and h.session._tool_tasks_running()
        since = len(h.backend.audio)
        word = sound(WORD, 240)
        await hear(h, word)
        assert loud(h, since).endswith(b"".join(word)), "a word goes through"
        go.set()
        await until(lambda: done and not h.session._tool_tasks_running())
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the real parts together


def test_the_conversations_audio_parts_come_with_a_judge():
    s = Settings()
    s.live_speaker = "headphones"
    _mic, _speaker, guard = make_echo_parts(s, sd=FakeSD())
    assert isinstance(guard.judge, SpeechJudge) and guard.judge.active


def test_with_the_real_speaker_and_weights_the_answer_goes_on_from_where_it_was():
    """The real judge and speaker: a cough over a spoken answer, then somebody speaking."""

    async def main():
        rng = np.random.default_rng(3)
        sd = FakeSD()
        speaker = SpeakerStream(sd=sd)
        h = _conversation(speaker, make_judge())
        h.deps.echo = guard = EchoGuard("headphones")
        guard.judge = make_judge()
        await h.session.start()
        out = sd.streams[-1]
        now = [100.0]
        speaker._clock = lambda: now[0]
        answer = (rng.uniform(-0.3, 0.3, 24000 * 8) * 32767).astype("<i2")
        h.backend.push(LiveEvent("audio", audio=answer.tobytes()))
        await until(lambda: speaker.pending_ms() > 0)
        heard: list[np.ndarray] = []
        paused = 0

        async def listen(pieces: list[bytes]) -> None:
            nonlocal paused
            for p in pieces:
                heard.extend((out.pull(), out.pull()))
                now[0] += 0.04
                await hear(h, [p])
                paused += speaker.held

        room = [(rng.standard_normal(CHUNK // 2) * 15).astype("<i2").tobytes() for _ in range(20)]
        voiced = np.concatenate([_dry_cough(rng), _syllables(rng)[: int(0.09 * 16000)] * 0.6])  # its voiced end
        await listen(room + _pcm(voiced) + room)
        assert speaker.pending_ms() > 0 and not speaker.held, "the answer goes on"
        said = np.concatenate(heard)
        # What was heard is the answer from its start, whole: the pause (silence, and the 20 ms that fade out before
        # it and are played again after it) is the only difference.
        spoken = said[np.convolve(said != 0, np.ones(240), "same") > 60]
        k = 24000 * SpeakerStream.HOLD_FADE_MS // 1000
        gone_on = len(answer) - int(speaker.pending_ms() * 24)
        assert abs(len(spoken) - gone_on) <= (2 * k if paused else 0) + 240
        assert np.array_equal(said[-4800:], answer[gone_on - 4800 : gone_on])
        await listen(_pcm(_syllables(rng)))
        assert speaker.held, "a voice silences it"
        h.backend.push(LiveEvent("transcript_in", text="Stop.", final=True))
        await until(lambda: speaker.pending_ms() < 10)
        assert not speaker.held
        await h.session.stop()

    run(main())
