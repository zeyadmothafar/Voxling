"""A request heard to its end while room noise keeps the speech detectors "on" (2026-12-19).

"How many PDF files do I have in my Downloads folder?" was heard as a final line, then nothing happened for 43 s:
the noise kept Gemini's voice activity detection and Voxling's local detector saying "speaking", so the
service never ended the user's turn and never answered, and Voxling's own guards waited on the detectors. Now,
with no new word for LINE_GAP_S after a finished line and no reply begun, Voxling ends the turn itself, once,
and falls back to the usual reminder TURN_END_REPLY_S later.

All fakes and a fake clock: no window, no sound, no microphone, no network.
"""
from __future__ import annotations

import asyncio
import logging

from voxling.brain.live import session as session_mod
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.brain.live.session import FRAGMENT_S, LINE_GAP_S, LINE_NOISE_S, REPLY_TEXT, TURN_END_REPLY_S
from voxling.brain.live.timing import parse
from tests.test_live_session import make, run, say_line, until

REQUEST = "Find the number of my PDF files in the downloads folder"


def _reminded(h) -> bool:
    """The no-reply reminder went out (it may end with a note on which language to keep)."""
    return any(t.startswith(REPLY_TEXT) for t in h.backend.texts)

LOUD = b"\x10\x27" * 640


async def _ticks(h, seconds: float, step: float = 0.25) -> None:
    """Let ``seconds`` pass on the fake clock, ticking as the 20 Hz ticker would (coarser)."""
    n = int(round(seconds / step))
    for _ in range(n):
        h.clock.advance(step)
        await h.session.tick()
    await asyncio.sleep(0.01)


async def _noisy_request(h, text: str = REQUEST) -> None:
    await say_line(h, text)
    h.deps.detector.speaking = True  # a fan: the local detector hears sound, the service sends no words


def test_the_constants_leave_room_for_a_reply_before_the_quiet_guard():
    assert 1.5 <= LINE_GAP_S < FRAGMENT_S < LINE_NOISE_S
    assert LINE_GAP_S + TURN_END_REPLY_S <= LINE_NOISE_S + 1e-9 < session_mod.NOISE_S


def test_noise_after_a_finished_request_ends_the_turn_within_about_two_seconds_then_the_reply_comes(caplog):
    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, 1.75)
        assert h.backend.audio_ends == 0, "too soon: it may be a pause"
        await _ticks(h, 0.25)
        await until(lambda: h.backend.audio_ends == 1)
        # The service answers the closed turn: the reply begins, no reminder goes out.
        h.backend.push(LiveEvent("transcript_out", text="You have 52 PDF files there.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: any(c[0] == "voxling" for c in h.ev.captions))
        await _ticks(h, 10)
        assert h.backend.audio_ends == 1 and not _reminded(h)
        assert h.session.running
        await h.session.stop()

    with caplog.at_level(logging.INFO, logger="voxling.live"):
        run(main())
    assert "request heard, no reply in 2.0 s while the room is noisy: ended the turn" in caplog.text
    assert "PDF" not in caplog.text  # the log never holds what the user asked
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("request timing:"))
    f = parse(line)
    assert f["turn_ends"] == "1" and f["reminders"] == "0"


def test_with_no_reply_to_the_turns_end_the_reminder_follows_about_three_seconds_later():
    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        await _ticks(h, TURN_END_REPLY_S - 0.25)
        assert not _reminded(h)
        await _ticks(h, 0.25)
        await until(lambda: _reminded(h))
        assert h.backend.audio_ends == 1, "at most once per request"
        await _ticks(h, 15)
        assert h.backend.audio_ends == 1
        assert h.session.running
        await h.session.stop()

    run(main())


def test_the_services_own_detection_held_on_by_noise_is_ended_too():
    async def main():
        h = make(live_silence_end_s=20, detector=False)
        await h.session.start()
        h.backend.push(LiveEvent("activity", active=True))  # Gemini hears the user start...
        await say_line(h, REQUEST)  # ...the words arrive, and the noise keeps its activity on
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        await h.session.stop()

    run(main())


def test_the_reminder_still_goes_out_when_the_service_reports_speech_again_after_the_line():
    """Noise can make the service say "speaking" again after the line (a new start): once Voxling has ended the turn
    itself, that does not hold the reminder back."""
    async def main():
        h = make(live_silence_end_s=20)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, 1.0)
        h.backend.push(LiveEvent("activity", active=True))
        await until(lambda: h.session._activity)
        await _ticks(h, 1.0)
        await until(lambda: h.backend.audio_ends == 1)
        await _ticks(h, TURN_END_REPLY_S)
        await until(lambda: _reminded(h))
        await h.session.stop()

    run(main())


def test_the_hold_lasts_through_the_reminder_and_ends_after_turn_end_hold_s():
    async def main():
        h = make(live_silence_end_s=60, echo=False)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        await _ticks(h, TURN_END_REPLY_S)
        await until(lambda: _reminded(h))
        n = len(h.backend.audio)
        h.mic.feed(LOUD)
        await until(lambda: len(h.backend.audio) > n)
        assert h.backend.audio[-1] == bytes(len(LOUD)), "the reminder's answer is not cut short by the noise"
        await _ticks(h, session_mod.TURN_END_HOLD_S - TURN_END_REPLY_S)
        n = len(h.backend.audio)
        h.mic.feed(LOUD)
        await until(lambda: len(h.backend.audio) > n)
        assert h.backend.audio[-1] == LOUD, "never muted for long"
        await h.session.stop()

    run(main())


def test_a_user_still_talking_gets_nothing_sent():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h)
        for i in range(12):  # new words keep coming, one line after another and mid-line
            await _ticks(h, 1.0)
            h.backend.push(LiveEvent("transcript_in", text=f"and then {i}", final=i % 3 == 2))
            await asyncio.sleep(0.01)
        assert h.backend.audio_ends == 0 and not _reminded(h)
        await h.session.stop()

    run(main())


def test_a_slow_speakers_next_piece_gets_the_longer_wait():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h, "Find the number of my PDF files")
        await _ticks(h, 1.0)
        await say_line(h, "in the downloads folder")  # within FRAGMENT_S: maybe the same sentence
        await _ticks(h, FRAGMENT_S - 0.25)
        assert h.backend.audio_ends == 0
        await _ticks(h, 0.25)
        await until(lambda: h.backend.audio_ends == 1)
        await h.session.stop()

    run(main())


def test_nothing_is_sent_while_voxling_speaks():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h)
        h.speaker.is_playing = True  # an earlier answer still plays
        await _ticks(h, 6)
        assert h.backend.audio_ends == 0
        await h.session.stop()

    run(main())


def test_nothing_is_sent_once_the_reply_has_begun():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h)
        h.backend.push(LiveEvent("transcript_out", text="Counting them."))
        await until(lambda: h.session._reply_since is None)
        await _ticks(h, 6)
        assert h.backend.audio_ends == 0
        await h.session.stop()

    run(main())


def test_nothing_more_is_sent_when_muted():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h)
        h.session.set_muted(True)
        await until(lambda: h.backend.audio_ends == 1)  # muting ends the turn by itself
        h.deps.detector.speaking = True
        await _ticks(h, 6)
        assert h.backend.audio_ends == 1
        await h.session.stop()

    run(main())


def test_a_quiet_room_is_left_to_the_service():
    """No detector hears anything: the service ends the turn on silence itself; a slow answer still gets
    the reminder after nudge_s, as before."""
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await say_line(h, REQUEST)
        await _ticks(h, session_mod.NUDGE_S + 0.5)
        await until(lambda: _reminded(h))
        assert h.backend.audio_ends == 0
        await h.session.stop()

    run(main())


def test_each_new_request_may_end_its_turn_once():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        h.backend.push(LiveEvent("transcript_out", text="52 files.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: any(c[0] == "voxling" for c in h.ev.captions))
        await _ticks(h, 1)
        await _noisy_request(h, "And how many Word files")
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 2)
        await h.session.stop()

    run(main())


def test_the_rooms_noise_is_held_back_as_silence_until_the_reply_begins():
    async def main():
        h = make(live_silence_end_s=60, echo=False)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        n = len(h.backend.audio)
        h.mic.feed(LOUD)
        await until(lambda: len(h.backend.audio) > n)
        assert h.backend.audio[-1] == bytes(len(LOUD)), "noise would reopen the turn just closed"
        h.backend.push(LiveEvent("transcript_out", text="Counting them."))
        await until(lambda: h.session._reply_since is None)
        n = len(h.backend.audio)
        h.mic.feed(LOUD)
        await until(lambda: len(h.backend.audio) > n)
        assert h.backend.audio[-1] == LOUD, "the reply has begun: the microphone goes out again"
        await h.session.stop()

    run(main())


def test_a_new_start_of_speech_ends_the_hold():
    async def main():
        h = make(live_silence_end_s=60, echo=False)
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: h.backend.audio_ends == 1)
        h.deps.detector.speaking = False
        h.deps.detector.next = ["start"]  # the user speaks again
        n = len(h.backend.audio)
        h.mic.feed(LOUD)
        await until(lambda: len(h.backend.audio) > n)
        assert h.backend.audio[-1] == LOUD
        await h.session.stop()

    run(main())


def test_after_a_finished_line_a_new_start_of_speech_still_counts_as_the_user():
    """The shorter noise limit is only for "speaking" left over from the finished line: a user who starts a new
    sentence (the service hears them before their words arrive) still holds the reminders back."""
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        await say_line(h, REQUEST)
        h.backend.push(LiveEvent("transcript_out", text="52 files.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: any(c[0] == "voxling" for c in h.ev.captions))
        await _ticks(h, LINE_NOISE_S + 2)
        assert not h.session._talking()
        h.backend.push(LiveEvent("activity", active=True))
        await until(lambda: h.session._activity)
        await _ticks(h, LINE_NOISE_S + 2)
        assert h.session._talking()
        await h.session.stop()

    run(main())


def test_after_a_finished_line_leftover_noise_stops_counting_as_speech_after_line_noise_s():
    async def main():
        h = make(live_silence_end_s=60)
        await h.session.start()
        h.backend.push(LiveEvent("activity", active=True))
        await say_line(h, REQUEST)
        h.deps.detector.speaking = True
        await _ticks(h, LINE_NOISE_S - 0.25)
        assert h.session._talking()
        await _ticks(h, 0.25)
        assert not h.session._talking()
        await h.session.stop()

    run(main())


class _EndingBackend(FakeLiveBackend):
    """A backend with its own way of ending the turn (as OpenAI Realtime has)."""

    def __init__(self) -> None:
        super().__init__()
        self.turn_ends = 0

    async def end_turn(self) -> None:
        self.turn_ends += 1


def test_a_backend_with_its_own_turn_end_gets_that_instead_of_the_audio_end():
    async def main():
        h = make(live_silence_end_s=60)
        backend = _EndingBackend()
        h.deps.backend = h.session.d.backend = backend
        h.backend = backend
        await h.session.start()
        await _noisy_request(h)
        await _ticks(h, LINE_GAP_S)
        await until(lambda: backend.turn_ends == 1)
        assert backend.audio_ends == 0
        await h.session.stop()

    run(main())


def test_openai_commits_the_input_only_while_its_detection_still_hears_speech():
    """OpenAI Realtime's own turn end: commit the input buffer (Voxling then asks for the response as for any
    committed speech), only while the service still hears speech and no response runs or is asked for."""
    from tests.test_live_openai import FakeService, Recorder, backend

    async def main():
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", [])
        await be.end_turn()  # the service hears no speech: its detection ended the turn, nothing to commit
        await asyncio.sleep(0.02)
        assert "input_audio_buffer.commit" not in svc.ws.types()
        svc.ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u1"})
        await until(lambda: be._voice_active)
        await be.end_turn()  # noise holds its detection on: commit now
        await until(lambda: "input_audio_buffer.commit" in svc.ws.types())
        await rec.wait(lambda r: r.of("activity") and r.of("activity")[-1].active is False)
        svc.ws.push({"type": "input_audio_buffer.committed", "item_id": "u1"})
        await until(lambda: "response.create" in svc.ws.types())
        svc.ws.push({"type": "input_audio_buffer.speech_started", "item_id": "u2"})
        await until(lambda: be._voice_active)
        await be.end_turn()  # a response is asked for: nothing more to commit
        await asyncio.sleep(0.02)
        assert svc.ws.types().count("input_audio_buffer.commit") == 1
        await be.close()
        await rec.task

    run(main())
