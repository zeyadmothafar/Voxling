"""The end of a step the user allowed (or refused) always reaches them, once; and "Stop" over an answer ends in silence.

23 Dec 2026: the user pressed Allow for a deletion, it ran, and Gemini said nothing to the note about it: no word and no
text for 12.5 s, until they gave up. The same evening "Stop." over an answer got "No task is currently running to stop."
Stand-ins only: a scripted silent model, no network, no window, no microphone.
"""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.live import job_worker, silent
from voxling.brain.live.asked import DONE, OPEN
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.overheard import stops_the_voice
from voxling.brain.live.session import REPLY_TEXT
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from tests.test_live_carry_on import CUT, answering, heard_as, noise_like_a_voice, push, said, wait, whole_lines
from tests.test_live_job_worker import ScriptModel, call
from tests.test_live_session import call_tool, run, say_line, until
from tests.test_live_silent import Decider, _home, empty_turn, job_over, silent_request, talk_to, tick  # noqa: F401

DELETE = "notes.delete"
WHAT = 'Delete the note "Dentist"'
WORDS = "Delete the note you just made"

RESULTS = {
    "confirmed": lambda: SkillResult(True, "Voxling looked again and it is gone.", verified=True),
    "unconfirmed": lambda: SkillResult(True, "Voxling pressed Delete and could not look again.", verified=None),
    "failed": lambda: SkillResult(False, "It is still there.", verified=False, error="The note is still there."),
}
SHOWN = {
    "confirmed": f"Done: {WHAT}",
    "unconfirmed": f"Voxling did this step, but could not check that it worked: {WHAT}",
    "failed": f"This step did not work: {WHAT}",
    "no": f"Not done: {WHAT}",
}


def delete_skill(ran: list, how: str = "confirmed", gate: asyncio.Event | None = None, name: str = DELETE,
                 what: str = WHAT) -> FunctionSkill:
    async def do(args, ctx):
        if gate is not None:
            await gate.wait()
        ran.append(dict(args))
        return RESULTS[how]()

    return FunctionSkill(name, "Delete a note.", {"type": "object", "properties": {"title": {"type": "string"}}}, do,
                         describe_fn=lambda a: what, risk_fn=lambda a, ctx: Risk("confirm", "It deletes a note.", "delete"))


def conversation(monkeypatch, *skills: FunctionSkill, model: ScriptModel | None = None, **kw):
    model = model or ScriptModel([[call(skills[0].name, title="Dentist")]])
    # The request is finished, as far as the decision model goes: what is tested is only whether the end is told.
    h = talk_to(monkeypatch, model, [], decider=kw.pop("decider", None) or Decider(unfinished=0.03),
                written="A text by a model that may be wrong: it was deleted.", **kw)
    for skill in skills:
        h.session.tools.skills.registry[skill.name] = skill
    h.session.nudge_s = 6.0
    return h


async def own_job_asks(h, *, voice_asks: bool = True) -> None:
    """1 to 2 of the log: Gemini answers the request with nothing, Voxling's own job stops at the question."""
    await silent_request(h, WORDS)
    await until(lambda: h.ev.confirms)
    await job_over(h)
    if voice_asks:
        await until(lambda: any("Outcome waiting" in t for t in h.backend.texts))
        await speaks(h, "Should I delete the note?")


async def speaks(h, words: str) -> None:
    h.backend.push(LiveEvent("transcript_out", text=words, final=True))
    h.backend.push(LiveEvent("turn_complete"))
    await until(h.backend._queue.empty)
    await tick(h)


async def skill_call(h, call_id: str, name: str, **args) -> dict:
    """The live model calls a skill itself."""
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": name, "args": args}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


def end_notes(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith(("[Voxling] The user said yes", "[Voxling] Not done"))]


def asks(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: the user has not heard how this ended")]


async def click(h, yes: bool = True, ends: int = 1) -> None:
    await until(lambda: h.ev.pill is not None and not h.ev.pill.done())
    h.ev.click(yes)
    await until(lambda: len(end_notes(h)) == ends)


async def nothing_more(h, seconds: float = 60.0) -> None:
    """Nobody says or shows anything else, whatever the model does not do."""
    said_, noted, notices = list(h.ev.said), list(h.backend.texts), list(h.ev.notices)
    for _ in range(int(seconds / 2)):
        await tick(h, 2.0)
    assert h.ev.said == said_ and asks(h) == [t for t in noted if t in asks(h)] and h.ev.notices == notices


# --------------------------------------------------------------------------- the logged case


@pytest.mark.parametrize("silence", ["an empty turn", "nothing at all"])
@pytest.mark.parametrize("how", ["confirmed", "unconfirmed", "failed", "no"])
def test_the_end_of_a_step_answered_on_the_card_is_asked_for_once_and_then_shown(monkeypatch, caplog, how, silence):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran, how if how != "no" else "confirmed"))
        await h.session.start()
        await own_job_asks(h)
        await click(h, how != "no")
        assert len(ran) == (how != "no")
        began = h.clock()
        if silence == "an empty turn":
            await tick(h, 2.3)
            await empty_turn(h)
            await tick(h, 0.1)
        else:
            while not asks(h) and h.clock() - began < 20:
                await tick(h, 0.25)
        assert len(asks(h)) == 1 and h.ev.said == [] and h.clock() - began < 4.0
        assert WHAT.replace('"', "'") in asks(h)[0]
        if silence == "an empty turn":
            await empty_turn(h)
            await tick(h, 0.1)
        else:
            while not h.ev.said and h.clock() - began < 20:
                await tick(h, 0.25)
        assert h.ev.said == [SHOWN[how]] and h.clock() - began < 8.0
        await nothing_more(h)
        assert len(ran) == (how != "no") and h.session.running
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling"):
        run(main())
    line = next(r.getMessage() for r in reversed(caplog.records) if "request timing:" in r.getMessage())
    assert " asks=1 answers=1 " in line and "end=waiting" not in line
    assert "the voice said nothing, so the result was shown as text" in caplog.text
    assert "Dentist" not in caplog.text


@pytest.mark.parametrize("how,true,false", [
    ("confirmed", ["It is done."], ["could confirm"]),
    ("unconfirmed", ["nothing could confirm", "never say"], ["It is done."]),
    ("failed", ["did not work"], ["It is done."]),
])
def test_the_model_is_told_the_truth_about_the_step(monkeypatch, how, true, false):
    async def main():
        h = conversation(monkeypatch, delete_skill([], how))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        await tick(h, 4.0)
        await until(lambda: asks(h))
        for note in (end_notes(h)[0],):
            assert all(x in note for x in true) and not any(x in note for x in false), note
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the voice tells it


@pytest.mark.parametrize("when", ["at once", "when asked again"])
def test_an_end_the_voice_tells_is_not_told_again(monkeypatch, when):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        if when == "when asked again":
            await tick(h, 4.0)
            await until(lambda: asks(h))
        await tick(h, 1.0)
        await speaks(h, "The note is deleted.")
        n = len(asks(h))
        await nothing_more(h)
        assert len(asks(h)) == n == (when == "when asked again") and h.ev.said == []
        await h.session.stop()

    run(main())


def test_an_answer_that_comes_after_the_text_is_not_heard_as_well(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        await tick(h, 4.0)
        await until(lambda: asks(h))
        await tick(h, 4.0)
        assert h.ev.said == [SHOWN["confirmed"]]
        played, lines = len(h.speaker.played), whole_lines(h)
        await push(h, *said("I have deleted the note."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played and whole_lines(h) == lines
        await say_line(h, "Thanks. What's the time?")  # what they say next is answered aloud as ever
        await push(h, *said("It's ten past ten."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1 and whole_lines(h)[-1] == "It's ten past ten."
        await h.session.stop()

    run(main())


def test_a_done_that_was_not_seen_is_cut_off_and_the_end_is_still_told(monkeypatch):
    """Nothing could check the deletion, and the voice says "I have deleted it": not heard, corrected, then silence."""
    async def main():
        h = conversation(monkeypatch, delete_skill([], "unconfirmed"))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        lines = whole_lines(h)
        await push(h, *said("I have deleted the note."), LiveEvent("turn_complete"))
        assert not h.speaker.played
        for _ in range(40):
            await tick(h, 0.25)
        assert h.ev.said == [SHOWN["unconfirmed"]] and [x for x in whole_lines(h) if x not in lines] == []
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the user is quicker


def test_a_click_before_the_voice_has_asked_leaves_no_question_behind(monkeypatch):
    """The question went to the model and it has not asked yet; the user answers on the card. From then on the request
    does not wait for them: nothing asks, aloud or in writing, for a yes they gave."""
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h, voice_asks=False)
        await click(h)
        assert h.session._history.outcome == "done"
        for _ in range(60):
            await tick(h, 0.25)
        assert h.ev.said == [SHOWN["confirmed"]]
        assert not any("a step is waiting for the user's answer" in t for t in h.backend.texts)
        await h.session.stop()

    run(main())


def test_words_that_come_before_the_end_was_told_bring_it_up_as_text_at_once(monkeypatch):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran))
        await h.session.start()
        await own_job_asks(h)
        work = h.session.tools.asked.works[-1]
        assert work.state == OPEN
        await click(h)
        assert work.state == DONE  # C: that work is over before they say anything else
        assert "waiting" not in h.session.tools.job_last.casefold()
        await tick(h, 1.0)
        n = len(h.backend.texts)
        await say_line(h, "Make a note for Friday called Barber")
        assert h.ev.said == [SHOWN["confirmed"]]  # while they speak: a text talks over nobody
        assert end_notes(h) and h.backend.texts.index(end_notes(h)[0]) < n  # the model knew before their words
        assert "Voxling shows it on the screen" in end_notes(h)[0]
        assert h.session.tools.asked.on is None  # a request of its own, not more of the deletion
        await speaks(h, "I'll make that note.")
        await nothing_more(h)
        assert not asks(h) and len(ran) == 1
        await h.session.stop()

    run(main())


def test_a_step_that_ends_while_the_user_is_speaking_is_shown_and_not_said(monkeypatch):
    gate_holder: dict = {}

    async def main():
        gate = gate_holder["gate"] = asyncio.Event()
        h = conversation(monkeypatch, delete_skill([], gate=gate))
        await h.session.start()
        await own_job_asks(h)
        h.ev.click(True)
        await until(lambda: h.session.tools.pending is not None and h.session.tools.pending.decision.done())
        h.backend.push(LiveEvent("transcript_in", text="And tomorrow I would like"))
        await until(lambda: h.session._in_line)
        gate.set()
        await until(lambda: end_notes(h))
        assert h.ev.said == [SHOWN["confirmed"]] and "on the user's screen now" in end_notes(h)[0]
        h.backend.push(LiveEvent("transcript_in", text=" to see my notes", final=True))
        await until(lambda: any(c[0] == "you" and c[2] and "see my notes" in c[1] for c in h.ev.captions))
        await speaks(h, "I'll show them tomorrow.")
        await nothing_more(h)
        assert not asks(h) and h.ev.said == [SHOWN["confirmed"]]
        await h.session.stop()

    run(main())


def test_the_user_talking_without_a_word_written_yet_is_not_talked_over(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        h.backend.push(LiveEvent("activity", active=True))
        await until(lambda: h.session._activity)
        for _ in range(20):
            await tick(h, 0.25)
        assert not asks(h) and h.ev.said == [SHOWN["confirmed"]]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- long steps, and more than one


def test_a_step_longer_than_its_start_note_is_told_at_its_end(monkeypatch):
    async def main():
        gate = asyncio.Event()
        what = "Install Grok Build"
        h = conversation(monkeypatch, delete_skill([], gate=gate, name="command.run", what=what))
        t = h.session.tools
        t.long_step_first_s = t.progress_tick_s = 0.01
        await h.session.start()
        await own_job_asks(h)
        h.ev.click(True)
        await until(lambda: any("It is running now and can take a while" in x for x in h.backend.texts))
        await speaks(h, "Installing it now, this can take a minute.")
        for _ in range(8):  # while it runs, nothing has ended: nothing is owed
            await tick(h, 2.0)
        assert not asks(h) and h.ev.said == []
        gate.set()
        await until(lambda: any(x.startswith("[Voxling] The user said yes on the screen to: Install Grok Build. It is done")
                                for x in h.backend.texts))
        for _ in range(40):
            await tick(h, 0.25)
        assert len(asks(h)) == 1 and h.ev.said == [f"Done: {what}"]
        await nothing_more(h)
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("told_first", [True, False])
def test_two_approvals_in_a_row_are_each_told_once(monkeypatch, told_first):
    ran: list = []

    async def main():
        other = delete_skill(ran, "failed", name="notes.remove", what='Delete the note "Barber"')
        h = conversation(monkeypatch, delete_skill(ran), other)
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        if told_first:
            await speaks(h, "The first note is deleted.")
        out = await skill_call(h, "s2", "notes.remove", title="Barber")
        assert "needs_confirmation" in out
        await click(h, ends=2)
        for _ in range(60):
            await tick(h, 0.25)
        second = 'This step did not work: Delete the note "Barber"'
        assert " ".join(h.ev.said) == (second if told_first else f"{SHOWN['confirmed']} {second}")
        await nothing_more(h)
        assert len(ran) == 2
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the model's own calls


def test_a_confirm_call_answered_with_silence_is_told_all_the_same(monkeypatch):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran))
        await h.session.start()
        await say_line(h, "Delete the Dentist note")
        out = await skill_call(h, "s1", DELETE, title="Dentist")
        await speaks(h, "Should I delete it?")
        await say_line(h, "Yes")
        done = await call_tool(h, "confirm", call_id="k1", id=out["needs_confirmation"]["id"], approved=True)
        assert done["ok"] is True and len(ran) == 1 and not end_notes(h)
        for _ in range(40):
            await tick(h, 0.25)
        assert len(asks(h)) == 1 and h.ev.said == [SHOWN["confirmed"]]
        await nothing_more(h)
        await h.session.stop()

    run(main())


def test_a_confirm_call_whose_answer_is_told_gets_no_text(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await say_line(h, "Delete the Dentist note")
        out = await skill_call(h, "s1", DELETE, title="Dentist")
        await speaks(h, "Should I delete it?")
        await say_line(h, "Yes")
        await call_tool(h, "confirm", call_id="k1", id=out["needs_confirmation"]["id"], approved=True)
        # Gemini goes on in the turn the call was in: no end of a turn between the result and its words.
        await speaks(h, "The note is deleted.")
        await nothing_more(h)
        assert not asks(h) and h.ev.said == []
        await h.session.stop()

    run(main())


def test_the_model_goes_on_with_the_next_step_and_tells_the_end_later(monkeypatch):
    """No word after the approved step, but the next call: that is the model at work. It tells the end with the rest."""
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        await tick(h, 1.0)
        await call_tool(h, "look", call_id="l1")
        await tick(h, 1.0)
        await speaks(h, "The note is deleted, and nothing else is left.")
        await nothing_more(h)
        assert not asks(h) and h.ev.said == []
        await h.session.stop()

    run(main())


def test_a_voice_that_wakes_up_after_the_yes_does_not_do_the_step_again(monkeypatch):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        again = await skill_call(h, "late", DELETE, title="Dentist")
        assert again["status"] == "already_done" and len(ran) == 1 and len(h.ev.confirms) == 1
        assert "call confirm" not in again["note"]
        await h.session.stop()

    run(main())


def test_a_request_with_more_to_do_stays_open_but_says_what_was_done(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await silent_request(h, "Delete the note you just made and then open my Reports folder")
        await until(lambda: h.ev.confirms)
        await job_over(h)
        await click(h)
        work = h.session.tools.asked.works[-1]
        assert work.state == OPEN and "Dentist" in work.why and "is done" in work.why
        await h.session.stop()

    run(main())


def test_the_record_of_the_job_no_longer_waits(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        record = h.session.tools.records[-1]
        assert record.outcome == "waiting" and record.failed and "-> waiting" in h.session.tools.record_brief()
        await click(h)
        assert record.outcome == "verified" and record.failed == [] and record.verified
        assert "waiting" not in h.session.tools.record_brief()
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- answered aloud, or not at all


@pytest.mark.parametrize("words,how", [("Yes", "confirmed"), ("Yes, delete it", "unconfirmed"), ("No", "no")])
def test_an_answer_said_aloud_to_a_silent_model(monkeypatch, caplog, words, how):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran, how if how != "no" else "confirmed"))
        await h.session.start()
        await own_job_asks(h)
        first = sum(t.startswith(REPLY_TEXT) for t in h.backend.texts)
        await say_line(h, words)
        await until(lambda: end_notes(h))
        for _ in range(40):
            await tick(h, 0.25)
        assert len(asks(h)) == 1 and h.ev.said == [SHOWN[how]] and len(ran) == (how != "no")
        assert sum(t.startswith(REPLY_TEXT) for t in h.backend.texts) == first  # one note asks, not two
        await nothing_more(h)
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling"):
        run(main())
    line = next(r.getMessage() for r in reversed(caplog.records) if "request timing:" in r.getMessage())
    assert " answers=1 " in line and "end=waiting" not in line


def test_a_question_nobody_answers_is_told_as_not_done(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]), confirm_timeout_s=1)
        await h.session.start()
        await own_job_asks(h)
        await until(lambda: end_notes(h))
        assert "nobody answered in time" in end_notes(h)[0]
        for _ in range(40):
            await tick(h, 0.25)
        assert h.ev.said == [SHOWN["no"]]
        await h.session.stop()

    run(main())


def test_yes_but_change_something_first_is_answered_and_nothing_is_owed(monkeypatch):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran))
        await h.session.start()
        await own_job_asks(h)
        await tick(h, 2.0)
        h.session.send_text("Yes but change the title first")
        await until(lambda: end_notes(h))
        assert h.session._ends == [] and ran == [] and h.session.tools.asked.works[-1].dropped is False
        await h.session.stop()

    run(main())


def test_after_a_no_the_work_is_not_taken_up_again_by_itself(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        work = h.session.tools.asked.works[-1]
        await click(h, False)
        assert work.state == OPEN and work.dropped and "the user said no" in work.why
        await h.session.stop()

    run(main())


def test_an_answer_quicker_than_the_end_of_the_job_leaves_no_question(monkeypatch):
    """The job is still being closed when the user presses Allow: nobody asks for the yes they gave."""
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        h.ev.answer = True  # pressed the moment the card is there
        await h.session.start()
        await silent_request(h, WORDS)
        await job_over(h)
        await until(lambda: end_notes(h))
        assert not any("Outcome waiting" in t for t in h.backend.texts)
        assert h.session.tools.asked.works[-1].state == DONE and h.session._history.outcome == "done"
        assert "call confirm" not in h.session.tools.job_last
        await speaks(h, "The note is deleted.")
        await nothing_more(h)
        assert h.ev.said == []
        await h.session.stop()

    run(main())


def test_a_fault_in_the_bookkeeping_does_not_keep_the_end_from_the_user(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)

        def broken(pc, out):
            raise RuntimeError("no record")

        h.session.tools._settle_step = broken
        await click(h)
        for _ in range(40):
            await tick(h, 0.25)
        assert len(asks(h)) == 1 and h.ev.said == [SHOWN["confirmed"]]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- what comes after it


def test_the_rest_of_the_request_is_done_after_the_text_and_the_step_is_not_repeated(monkeypatch):
    ran: list = []
    opened: list = []

    async def main():
        async def do(args, ctx):
            opened.append(dict(args))
            return SkillResult(True, "Reports is open.", verified=True)

        opens = FunctionSkill("folder.show", "Open a folder.", {"type": "object", "properties": {"path": {"type": "string"}}},
                              do, describe_fn=lambda a: "Open the folder Reports")
        judge = Decider(unfinished=0.95)
        model = ScriptModel([[call(DELETE, title="Dentist")], [call("folder.show", path="Reports")],
                             [call(job_worker.FINISH, ok=True, summary="Reports is open.")]])
        h = conversation(monkeypatch, delete_skill(ran), opens, model=model, decider=judge)
        await h.session.start()
        await silent_request(h, "Delete the note you just made and then open my Reports folder")
        await until(lambda: h.ev.confirms)
        await job_over(h)
        await click(h)
        for _ in range(200):
            await tick(h, 0.25)
            if opened and not h.session.tools.job_running:
                judge.unfinished = 0.03
        assert h.ev.said[0] == SHOWN["confirmed"] and ran == [{"title": "Dentist"}] and opened == [{"path": "Reports"}]
        assert sum(SHOWN["confirmed"] in t for t in h.ev.said) == 1
        await h.session.stop()

    run(main())


def test_a_step_in_the_late_answer_is_done_and_what_follows_is_heard(monkeypatch):
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        for _ in range(32):
            await tick(h, 0.25)
        assert h.ev.said == [SHOWN["confirmed"]]
        played = len(h.speaker.played)
        await push(h, *said("I have deleted the note."))
        await call_tool(h, "look", call_id="l1")
        assert len(h.speaker.played) == played
        await push(h, *said("Your notes are open."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1 and whole_lines(h)[-1] == "Your notes are open."
        await h.session.stop()

    run(main())


def test_a_confirm_that_comes_after_the_text_is_told_that_the_user_knows(monkeypatch):
    ran: list = []

    async def main():
        h = conversation(monkeypatch, delete_skill(ran))
        await h.session.start()
        await own_job_asks(h)
        cid = h.session.tools.pending.id
        await click(h)
        for _ in range(32):
            await tick(h, 0.25)
        played = len(h.speaker.played)
        out = await call_tool(h, "confirm", call_id="k1", id=cid, approved=True)
        assert out["ok"] is True and "on the user's screen" in out["told"] and len(ran) == 1
        await push(h, *said("I have deleted the note."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played and h.ev.said == [SHOWN["confirmed"]]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- Esc


def test_esc_while_the_step_runs_shows_what_became_of_it(monkeypatch):
    async def main():
        gate = asyncio.Event()
        h = conversation(monkeypatch, delete_skill([], gate=gate))
        await h.session.start()
        await own_job_asks(h)
        h.ev.click(True)
        await until(lambda: h.session.tools._resuming is not None)
        h.session.stop_actions()
        await until(lambda: h.session.halted)
        gate.set()
        await until(lambda: end_notes(h))
        assert h.ev.said == [SHOWN["confirmed"]] and "on the user's screen now" in end_notes(h)[0]
        await nothing_more(h)
        await h.session.stop()

    run(main())


def test_esc_after_the_step_ended_shows_it_and_says_nothing(monkeypatch):
    """They stopped everything before the voice told them: silence, but what was done stays readable."""
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await own_job_asks(h)
        await click(h)
        h.session.stop_actions()
        await until(lambda: h.session.halted)
        await nothing_more(h)
        assert not asks(h) and h.ev.said == [SHOWN["confirmed"]]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- "Stop" while only the voice runs

STOPS = ["Stop.", "Stop talking.", "خلاص", "Para.", "Arrête.", "Stop maar."]
NO_TASK = "No task is currently running to stop."


@pytest.mark.parametrize("line", [*STOPS, "stop it please", "Okay, stop.", "Voxling, stop talking now", "Para ya, por favor",
                                  "arrête de parler s'il te plaît", "Tais-toi", "بس خلاص", "اسكت", "stil maar", "Hou op.",
                                  "That's enough.", "Be quiet"])
def test_a_line_that_only_stops_the_voice_is_known(line):
    assert stops_the_voice(line)


@pytest.mark.parametrize("line", ["", "No", "Wait", "Stop the job", "Stop the music", "Stop, open Word instead", "para el correo",
                                  "Don't stop", "Never stop talking about it", "Okay", "Stop. What is Ethereum?", "خلاص ابعته",
                                  "When does the bus stop?", "Please", "arrête la tâche", "stop maar met de taak"])
def test_a_line_that_says_more_or_something_else_is_not(line):
    assert not stops_the_voice(line)


async def stopped_answer(line: str, **kw):
    """Voxling is in the middle of an answer, and the user says ``line`` over it."""
    h = await answering("Bitcoin is a digital currency. It", ask="Explain Bitcoin to me.", **kw)
    await noise_like_a_voice(h)
    await push(h, *CUT)
    return h


@pytest.mark.parametrize("line", STOPS)
def test_stop_over_an_answer_ends_in_silence(line):
    async def main():
        h = await stopped_answer(line)
        await push(h, *heard_as(line), LiveEvent("tool_call", call_id="t1", name="task", args={"op": "stop"}))
        await until(lambda: h.backend.result("t1") is not None)
        assert h.speaker.queued_ms == 0  # the voice stopped
        out = h.backend.result("t1")
        assert out["stopped"] is True and "error" not in out and "Say nothing" in out["note"]
        assert next(q for cid, _n, _r, q in h.backend.tool_results if cid == "t1") is True  # it asks for no reply
        played, lines, notes = len(h.speaker.played), whole_lines(h), len(h.backend.texts)
        await push(h, *said(NO_TASK), LiveEvent("turn_complete"))  # and if it says so all the same, nobody hears it
        assert len(h.speaker.played) == played and whole_lines(h) == lines
        await wait(h, 30)
        assert len(h.backend.texts) == notes and not h.ev.notices and h.ev.said == []
        assert h.session._compute_state()[0] == "listening"
        await h.session.stop()

    run(main())


def test_a_model_that_answers_stop_with_nothing_is_not_asked_to_speak():
    async def main():
        h = await stopped_answer("Stop.")
        await push(h, *heard_as("Stop."), LiveEvent("turn_complete"))
        notes = len(h.backend.texts)
        await wait(h, 30)
        assert len(h.backend.texts) == notes and not h.ev.notices
        await h.session.stop()

    run(main())


def test_what_they_ask_right_after_stop_is_answered_aloud():
    async def main():
        h = await stopped_answer("Stop.")
        await push(h, *heard_as("Stop."), *said("Okay, I've stopped."), LiveEvent("turn_complete"))
        played = len(h.speaker.played)
        await push(h, *heard_as("What is the capital of France?"), *said("Paris."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1 and whole_lines(h)[-1] == "Paris."
        await h.session.stop()

    run(main())


def test_stop_with_a_request_after_it_is_answered():
    async def main():
        h = await stopped_answer("Stop, tell me about gold instead.")
        await push(h, *heard_as("Stop, tell me about gold instead."))
        await push(h, LiveEvent("tool_call", call_id="t1", name="task", args={"op": "stop"}))
        await until(lambda: h.backend.result("t1") is not None)
        out = h.backend.result("t1")
        assert out["stopped"] is True and "error" not in out and "do that" in out["note"]
        played = len(h.speaker.played)
        await push(h, *said("Gold is a metal."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1
        await h.session.stop()

    run(main())


def test_a_job_that_ends_after_stop_is_still_told(monkeypatch):
    """The silence after "Stop" is only for what the model says to it: Voxling's next note lifts it."""
    async def main():
        h = await stopped_answer("Stop.")
        await push(h, *heard_as("Stop."))
        h.session.note("[Voxling] The connection to the calendar is back.")
        played = len(h.speaker.played)
        await push(h, *said("Your calendar is connected again."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1
        await h.session.stop()

    run(main())


def test_stop_that_is_written_ends_in_silence_too():
    async def main():
        h = await answering("Bitcoin is a digital currency. It", ask="Explain Bitcoin to me.")
        h.session.send_text("stop")
        await until(lambda: "stop" in h.backend.texts)
        assert h.speaker.queued_ms == 0
        await push(h, LiveEvent("interrupted"), LiveEvent("turn_complete"), *said("Okay, I've stopped."), LiveEvent("turn_complete"))
        assert whole_lines(h)[-1] != "Okay, I've stopped." and h.speaker.queued_ms == 0
        await h.session.stop()

    run(main())


def test_a_stop_the_service_has_not_written_down_yet_is_no_error_either(monkeypatch):
    """The call comes before the words do: the voice was just cut off, so that is what it was about."""
    async def main():
        h = conversation(monkeypatch, delete_skill([]))
        await h.session.start()
        await say_line(h, "Explain Bitcoin to me.")
        await tick(h, 1.0)
        await push(h, *said("Bitcoin is a digital currency. It"), LiveEvent("interrupted"), LiveEvent("turn_complete"),
                   LiveEvent("tool_call", call_id="t1", name="task", args={"op": "stop"}))
        await until(lambda: h.backend.result("t1") is not None)
        assert h.backend.result("t1")["stopped"] is True and "Say nothing" in h.backend.result("t1")["note"]
        await h.session.stop()

    run(main())


def test_stop_while_a_job_runs_stops_the_job_as_before():
    async def main():
        h = await answering("I'm on it. It", ask="Sort my downloads by month.")
        h.deps.decider = None
        await call_tool(h, "task", call_id="d1", op="delegate", text="Sort my downloads by month.")
        await until(lambda: h.brain.runs)
        await noise_like_a_voice(h)
        await push(h, *CUT, *heard_as("Stop."), LiveEvent("tool_call", call_id="x", name="task", args={"op": "stop"}))
        await until(lambda: h.backend.result("x") is not None)
        assert h.backend.result("x") == {"stopped": True} and h.brain.stops == 1
        played = len(h.speaker.played)
        await push(h, *said("I've stopped sorting."), LiveEvent("turn_complete"))
        assert len(h.speaker.played) == played + 1
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the words themselves


@pytest.mark.parametrize("state,text", [
    (silent.CONFIRMED, "Done: Save it"), (silent.DECLINED, "Not done: Save it"),
    (silent.FAILED, "This step did not work: Save it"),
    (silent.UNCONFIRMED, "Voxling did this step, but could not check that it worked: Save it"),
])
def test_what_is_shown_is_true_to_how_it_ended(state, text):
    assert silent.StepEnd("Save it", state).shown() == text


@pytest.mark.parametrize("code", ["ar", "es", "fr", "nl"])
def test_the_texts_are_in_every_language(code):
    from voxling.ui import i18n

    before = i18n.current()
    try:
        i18n.set_language(code)
        for state in (silent.CONFIRMED, silent.UNCONFIRMED, silent.FAILED, silent.DECLINED):
            shown = i18n.tr(str(silent.StepEnd("X1", state).shown()))
            assert "X1" in shown and not shown.startswith(("Done", "Voxling did", "This step", "Not done"))
    finally:
        i18n.set_language(before)
