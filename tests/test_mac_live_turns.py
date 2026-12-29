"""Turn taking in the macOS voice conversation: interruptions, missing answers, noise, drops and language."""
from __future__ import annotations

import asyncio
import threading

import pytest

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.mac import live

from .test_mac_live import KEY, PCM, Harness, until

ARABIC = "تمام، سأشرح لك كيف تفتح النافذة الآن"


class Backend(FakeLiveBackend):
    """A provider with the optional calls both real ones have between them."""

    restore_note = None

    def __init__(self):
        super().__init__()
        self.context = []
        self.cuts = self.ends = 0

    async def send_context(self, text):
        self.context.append(text)

    async def end_turn(self):
        self.ends += 1

    def cut_reply(self):
        self.cuts += 1


class Detector:
    """Says what the test tells it to, one change per microphone chunk."""

    def __init__(self):
        self.changes = []
        self.speaking = False

    def feed(self, _pcm):
        change = self.changes.pop(0) if self.changes else None
        if change:
            self.speaking = change == "start"
        return change

    def reset(self):
        self.speaking = False


@pytest.fixture
def talk(monkeypatch):
    """Run one conversation: ``await steps(h, guide)`` after it is listening."""
    detector = Detector()
    monkeypatch.setattr(live, "SmartDetector", lambda: detector)
    for name, value in (("TRANSCRIPT_GAP_S", .03), ("TURN_END_S", .06), ("REPLY_S", .15), ("REPLY_GRACE_S", .15), ("WORDS_WAIT_S", .03)):
        monkeypatch.setattr(live, name, value)

    def run(steps, language="English", backend=None):
        h = Harness(monkeypatch, backend=backend or Backend())
        h.detector = detector

        async def main():
            guide = h.guide(language=language)
            task = asyncio.create_task(guide.run())
            await h.listening()
            await steps(h, guide)
            if not task.done():
                guide.stop()
            await asyncio.wait_for(task, timeout=2)
            h.assert_closed()

        asyncio.run(main())
        return h

    return run


def said(*text, final=True):
    return LiveEvent("transcript_in", text=" ".join(text), final=final)


def reply(text):
    return LiveEvent("transcript_out", text=text)


async def settled(h):
    while not h.backend._queue.empty():
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)


def test_talking_over_the_reply_silences_it_and_the_rest_of_that_turn(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("audio", audio=b"one"))
        await until(lambda: h.speaker.played == [b"one"])
        h.speaker.is_playing = True
        h.detector.changes = ["start"]
        h.mic.feed(PCM)
        await until(lambda: h.speaker.flushes == 1)
        h.backend.push(LiveEvent("audio", audio=b"late"))
        h.backend.push(reply("late words"))
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(LiveEvent("audio", audio=b"next"))
        await until(lambda: h.speaker.played == [b"one", b"next"])
        assert ("reply", "late words") not in h.events

    talk(steps)


def test_no_reply_gets_one_reminder_with_the_question_and_then_plain_words(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?", final=False))  # the provider never ends the line
        await until(lambda: ("status", live.NO_ANSWER) in h.events)
        assert len(h.backend.texts) == 1
        assert "Where is the Dock?" in h.backend.texts[0]
        # The line is offered for review only when the provider ends it.
        assert not [e for e in h.events if e[0] == "final_input"]

    talk(steps)


def test_an_answer_in_time_gets_no_reminder(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?"))
        h.backend.push(reply("At the bottom of the screen."))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(.4)
        assert h.backend.texts == []
        assert ("status", live.NO_ANSWER) not in h.events

    talk(steps)


def test_an_empty_turn_is_not_an_answer(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.backend.texts)
        assert "Where is the Dock?" in h.backend.texts[0]

    talk(steps)


def test_a_noisy_room_does_not_hold_the_turn_open(talk):
    async def steps(h, guide):
        h.detector.changes = ["start"]
        h.mic.feed(b"\x01\x00" * 640)
        await until(lambda: h.backend.audio)
        h.backend.push(said("Where is the Dock?", final=False))
        await until(lambda: h.backend.ends == 1)
        h.mic.feed(b"\x01\x00" * 640)  # the noise goes on: it must not reopen the turn
        await until(lambda: len(h.backend.audio) == 2)
        assert h.backend.audio[1] == bytes(1280)
        h.backend.push(reply("At the bottom of the screen."))
        h.backend.push(LiveEvent("turn_complete"))
        await settled(h)
        h.mic.feed(b"\x01\x00" * 640)
        await until(lambda: len(h.backend.audio) == 3)
        assert h.backend.audio[2] != bytes(1280)
        assert h.backend.ends == 1

    talk(steps)


def test_the_user_going_on_after_a_line_is_not_cut_off(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?"))
        await settled(h)
        h.detector.changes = ["start"]
        h.mic.feed(PCM)
        await asyncio.sleep(.4)
        assert h.backend.ends == 0
        assert h.backend.texts == []

    talk(steps)


def test_speech_without_words_says_it_was_not_heard(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        await until(lambda: ("status", live.NOT_HEARD) in h.events)
        assert h.backend.texts == []

    talk(steps)


def test_a_reply_starting_in_the_wrong_language_is_never_heard_and_the_question_is_asked_again(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock on this screen?"))
        h.backend.push(reply("تمام"))
        h.backend.push(LiveEvent("audio", audio=b"wrong"))
        h.backend.push(reply(ARABIC))
        await until(lambda: h.backend.texts)
        note, = h.backend.texts
        assert "You are speaking Arabic. Speak English" in note
        assert "Where is the Dock on this screen?" in note
        assert h.backend.cuts == 1
        h.backend.push(LiveEvent("audio", audio=b"wrong tail"))
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(reply("The Dock is at the bottom of the screen, and you can move it."))
        h.backend.push(LiveEvent("audio", audio=b"right"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.speaker.played)
        await asyncio.sleep(.4)
        assert h.speaker.played == [b"right"]
        assert len(h.backend.texts) == 1

    talk(steps)


def test_a_correction_that_is_only_acknowledged_asks_for_the_answer_once(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock on this screen?"))
        h.backend.push(reply(ARABIC))
        await until(lambda: h.backend.texts)
        h.backend.push(LiveEvent("interrupted"))
        h.backend.push(reply("Of course."))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: len(h.backend.texts) == 2)
        assert "still waiting for the answer" in h.backend.texts[1]
        h.backend.push(reply("Sure."))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(.4)
        assert len(h.backend.texts) == 2

    talk(steps)


def test_you_did_not_answer_brings_back_the_question(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?"))
        h.backend.push(reply("Hello! How can I help you today?"))
        h.backend.push(LiveEvent("turn_complete"))
        h.backend.push(said("You didn't answer my question"))
        h.backend.push(reply("Sorry."))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.backend.texts)
        assert "Where is the Dock?" in h.backend.texts[0]

    talk(steps)


def test_a_name_in_another_script_inside_the_right_language_is_played(talk):
    async def steps(h, guide):
        h.backend.push(said("How is my friend called?"))
        h.backend.push(reply("Your friend is called محمد"))
        h.backend.push(LiveEvent("audio", audio=b"name"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.speaker.played == [b"name"])
        await settled(h)
        assert h.backend.texts == []

    talk(steps)


def test_a_whole_short_turn_in_another_language_is_never_played(talk):
    async def steps(h, guide):
        h.backend.push(said("Can you see it?"))
        h.backend.push(reply("نعم"))
        h.backend.push(LiveEvent("audio", audio=b"wrong"))
        await asyncio.sleep(.1)
        assert h.speaker.played == []  # no clock lets it go
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.backend.texts)
        assert "Can you see it?" in h.backend.texts[0]
        assert h.speaker.played == [] and ("reply", "نعم") not in h.events

    talk(steps)


def test_the_language_the_user_asked_to_hear_is_not_wrong(talk):
    async def steps(h, guide):
        h.backend.push(said("How do you say thank you very much in Arabic?"))
        h.backend.push(reply("شكرا جزيلا لك يا صديقي العزيز"))
        h.backend.push(LiveEvent("audio", audio=b"arabic"))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: h.speaker.played == [b"arabic"])
        await settled(h)
        assert h.backend.texts == []

    talk(steps)


def test_a_second_wrong_answer_starts_the_session_again_and_a_third_is_told(talk):
    class Renews(Backend):
        def __init__(self):
            super().__init__()
            self.renewed = []

        def renew(self, system, language=""):
            self.renewed.append((system, language))
            self.push(LiveEvent("reconnecting"))
            self.push(LiveEvent("ready", fresh=True))
            return True

    async def steps(h, guide):
        h.backend.push(said("Where is the Dock on this screen?"))
        for n in range(2):
            h.backend.push(reply(ARABIC))
            h.backend.push(LiveEvent("audio", audio=b"wrong"))
            h.backend.push(LiveEvent("turn_complete"))
            await until(lambda: len(h.backend.texts) == n + 1)
        (system, language), = h.backend.renewed
        assert language == "en" and "Speak English for the whole conversation" in system
        assert "still waiting for the answer" in h.backend.texts[1] and "Where is the Dock" in h.backend.texts[1]
        h.backend.push(reply(ARABIC))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: ("status", live.WRONG_LANGUAGE) in h.events)
        assert h.speaker.played == [] and len(h.backend.texts) == 2

    talk(steps, backend=Renews())


def test_a_drop_mid_question_restores_it_and_an_answer_is_still_due(talk):
    async def steps(h, guide):
        h.backend.push(said("Where is the Dock?"))
        await settled(h)
        h.backend.push(LiveEvent("reconnecting"))
        await until(lambda: ("status", "Reconnecting to Gemini Live.") in h.events)
        note = h.backend.restore_note()
        assert "Where is the Dock?" in note and "Keep speaking English" in note
        await asyncio.sleep(.3)
        assert h.backend.texts == []  # nothing is asked while there is no connection
        h.backend.push(LiveEvent("ready"))
        await until(lambda: h.backend.context and h.backend.texts)
        assert "Where is the Dock?" in h.backend.texts[0]

    talk(steps)


def test_a_connection_that_never_returns_ends_the_conversation(talk, monkeypatch):
    monkeypatch.setattr(live, "RECONNECT_S", .1)

    async def steps(h, guide):
        h.backend.push(LiveEvent("reconnecting"))
        await until(lambda: h.events[-1] == ("status", "Conversation ended."))
        assert any(kind == "error" and "did not reconnect" in text for kind, text in h.events)

    talk(steps)


def test_a_long_reply_and_a_reconnect_do_not_count_as_quiet(talk, monkeypatch):
    monkeypatch.setattr(live, "SILENCE_S", .15)

    async def steps(h, guide):
        h.speaker.is_playing = True
        await asyncio.sleep(.35)
        h.speaker.is_playing = False
        h.backend.push(LiveEvent("reconnecting"))
        await asyncio.sleep(.35)
        assert not guide._stop_requested.is_set()

    talk(steps)


def test_stop_from_several_threads_ends_once(talk):
    async def steps(h, guide):
        threads = [threading.Thread(target=guide.stop) for _ in range(5)]
        for thread in threads:
            thread.start()
        await until(lambda: h.events[-1] == ("status", live.STOPPED))
        for thread in threads:
            thread.join()

    h = talk(steps)
    assert h.events.count(("status", live.STOPPED)) == 1
    assert KEY not in str(h.events)


# --------------------------------------------------------------------------- Voxling's own voice, tools and quiet


@pytest.mark.parametrize("line, own", [
    ("Shall I open the calendar now?", True), ("shall I open the calender now", True), ("the calendar now", True),
    ("yes", False), ("open the calendar tomorrow and call it lunch", False), ("", False), ("نعم", False)])
def test_what_counts_as_voxlings_own_words(line, own):
    assert live.own_voice(line, "I can do that. Shall I open the calendar now?") is own


def test_the_speakers_in_the_microphone_are_not_the_user(talk):
    """The first Mac run: a question Voxling had just asked stood there as the user's words."""
    async def steps(h, guide):
        h.speaker.is_playing = True
        h.backend.push(reply("Shall I open the calendar now?"))
        h.backend.push(said("shall I open the calendar now"))
        await settled(h)
        h.speaker.is_playing = False
        assert not [event for event in h.events if event[0] in ("heard", "final_input", "final_unsure")]
        await asyncio.sleep(live.OWN_VOICE_S + .1)
        h.backend.push(said("shall I open the calendar now"))  # well after it: somebody repeats the question
        await until(lambda: ("final_input", "shall I open the calendar now") in h.events)

    talk(steps)


def test_other_words_over_the_voice_are_the_users(talk):
    async def steps(h, guide):
        h.speaker.is_playing = True
        h.backend.push(reply("Shall I open the calendar now?"))
        h.backend.push(said("no wait make it tomorrow"))
        await until(lambda: ("final_input", "no wait make it tomorrow") in h.events)
        h.speaker.is_playing = False

    talk(steps)


def test_each_spoken_line_begins_once(talk):
    async def steps(h, guide):
        for text in ("It is in the Dock.", "Anything else?"):
            h.backend.push(LiveEvent("audio", audio=b"voice"))
            h.backend.push(reply(text))
            h.backend.push(LiveEvent("turn_complete"))
            await until(lambda: any(event[0] == "reply" and event[1].endswith(text) for event in h.events))
        lines = [event for event in h.events if event[0] == "line"]
        assert len(lines) == len(set(lines)) == 2

    talk(steps)


def test_listening_is_said_once_the_voice_was_heard(talk):
    async def steps(h, guide):
        h.speaker.is_playing = True
        h.backend.push(LiveEvent("audio", audio=b"voice"))
        h.backend.push(reply("It is in the Dock."))
        h.backend.push(LiveEvent("turn_complete"))
        await settled(h)
        before = h.events.count(("status", "Listening…"))
        await asyncio.sleep(.1)
        assert h.events.count(("status", "Listening…")) == before == 1
        h.speaker.is_playing = False
        await until(lambda: h.events.count(("status", "Listening…")) == 2)

    talk(steps)


def with_tools(monkeypatch, guide_events):
    made = Harness.guide

    def build(self, **kwargs):
        guide = made(self, **kwargs)
        guide._on_call = lambda *call: guide_events.append(call)
        return guide

    monkeypatch.setattr(Harness, "guide", build)


def test_a_tool_that_runs_and_a_question_that_waits_are_not_quiet(talk, monkeypatch):
    monkeypatch.setattr(live, "SILENCE_S", .15)
    calls = []
    with_tools(monkeypatch, calls)

    async def steps(h, guide):
        h.backend.push(FakeLiveBackend.tool_call("c1", "open_app", app="Notes"))
        await until(lambda: calls)
        await asyncio.sleep(.3)
        assert not guide._stop_requested.is_set() and not h.backend.texts  # no nudge while it runs
        guide.wait_for_user(True)
        guide.answer_call("c1", "open_app", {"ok": True})
        h.backend.push(LiveEvent("transcript_out", text="Done."))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(.35)
        assert not guide._stop_requested.is_set()
        guide.wait_for_user(False)
        await until(lambda: h.events[-1][1].startswith("Conversation ended after a period of quiet"))

    talk(steps)


def test_a_result_nobody_speaks_about_is_asked_for_once(talk, monkeypatch):
    calls = []
    with_tools(monkeypatch, calls)

    async def steps(h, guide):
        h.backend.push(said("Open Notes"))
        h.backend.push(FakeLiveBackend.tool_call("c1", "open_app", app="Notes"))
        await until(lambda: calls)
        guide.answer_call("c1", "open_app", {"ok": True})
        await until(lambda: h.backend.texts)
        assert h.backend.texts == [live.TOOL_NUDGE]  # and not the request again, which would run it twice

    talk(steps)


def test_a_call_waits_for_the_words_it_answers(talk, monkeypatch):
    calls = []
    with_tools(monkeypatch, calls)
    order = []

    async def steps(h, guide):
        emit = guide._on_event
        guide._on_event = lambda *event: (order.append(event[0]), emit(*event))
        guide._on_call = lambda *call: order.append("call")
        h.backend.push(said("Open Notes", final=False))
        h.backend.push(FakeLiveBackend.tool_call("c1", "open_app", app="Notes"))
        await until(lambda: "call" in order)

    talk(steps)
    assert "heard" in order[:order.index("call")]


def test_the_quiet_limit_is_two_minutes():
    assert live.SILENCE_S == 120


def test_a_call_waits_for_words_that_have_not_begun_to_come(talk, monkeypatch):
    calls, order = [], []
    with_tools(monkeypatch, calls)

    async def steps(h, guide):
        emit = guide._on_event
        guide._on_event = lambda *event: (order.append(event[0]), emit(*event))
        guide._on_call = lambda *call: order.append("call")
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        h.backend.push(FakeLiveBackend.tool_call("c1", "open_app", app="Notes"))
        await settled(h)
        assert "call" not in order
        h.backend.push(said("Open Notes"))
        await until(lambda: "call" in order)

    talk(steps)
    assert "final_input" in order[:order.index("call")]


@pytest.mark.parametrize("after, counts", [(.0, False), (.12, True)])
def test_a_line_counts_as_an_answer_a_moment_after_the_question_was_heard(talk, monkeypatch, after, counts):
    """Until then a sound can be the end of Voxling's own voice: this Mac app has no echo cancellation yet."""
    monkeypatch.setattr(live, "OWN_VOICE_S", .08)

    async def steps(h, guide):
        guide.wait_for_user(True, 7)
        await asyncio.sleep(.01)
        guide._open_calls["c1"] = True
        guide._answer_call("c1", "new_note", {"ok": False, "status": "needs_yes"})
        h.speaker.is_playing = True
        for event in (reply("Shall I create a note?"), LiveEvent("audio", audio=b"one"), LiveEvent("turn_complete")):
            h.backend.push(event)
        await settled(h)
        await asyncio.sleep(.06)
        h.speaker.is_playing = False
        await asyncio.sleep(after)
        h.backend.push(LiveEvent("activity", active=True))
        h.backend.push(LiveEvent("activity", active=False))
        h.backend.push(said("okay"))
        await until(lambda: [e for e in h.events if e[0] == "answers"])
        assert ("answers", "7 asked" if counts else "7") in h.events

    talk(steps)


def test_a_failure_that_passes_ends_nothing_and_one_that_does_not_is_said(talk):
    async def steps(h, guide):
        h.backend.push(LiveEvent("error", text="It has trouble.", retryable=True))
        await until(lambda: ("trouble", "It has trouble.") in h.events)
        h.backend.push(reply("Here I am."))
        await settled(h)
        assert not [event for event in h.events if event[0] == "error"]
        h.backend.push(LiveEvent("error", text="It is gone.", retryable=True))
        h.backend.push(LiveEvent("closed"))
        await until(lambda: ("error", "It is gone.") in h.events)

    talk(steps)
