"""A request that stops halfway gets a reminder that names its next step (Settings > Conversation,
``live_next_step``; ``brain/live/next_step.py``).

21 Dec 2026, 16:31-16:37: three of four multi-step requests did one step (a search, reading six articles, saving
the workbook), the request check said "unfinished", and the plain reminder moved nothing: Gemini Live answered
with words alone or not at all, and after two reminders the user was told it could not be finished.
"""
from __future__ import annotations

import asyncio
import json

from voxling.brain.live import next_step
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.gemini import GeminiLiveBackend
from voxling.core.types import Usage
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from tests.test_live_session import _AnnouncedDecider, make, nobody_for_jobs, run, say_line, until

MAIL_STEP = ["skill: web.mail_with_files",
             "next: Call skill web.mail_with_files with the file Desktop\\Book1.xlsx attached and a short summary "
             "of it in the body, in Gmail.",
             "left: the Gmail draft with the summary and the file"]


class Planner:
    """The fast text model, scripted: each stream() call plays the next reply (the last repeats)."""

    name = "script:planner"

    def __init__(self, *replies, delay: float = 0.0, fail: bool = False):
        self.replies = list(replies) or [MAIL_STEP]
        self.calls = 0
        self.messages = []
        self.delay, self.fail = delay, fail
        self.closed = 0
        self.last_usage = Usage()

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        self.messages.append(messages)
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("the service failed")
        for line in reply:
            yield line + "\n"

    async def aclose(self):
        self.closed += 1


def _registry() -> dict:
    async def save(args, ctx):
        return SkillResult(True, "Saved the active workbook to Desktop\\Book1.xlsx.")

    async def mail(args, ctx):
        return SkillResult(True, "Opened a Gmail draft with Book1.xlsx attached.")

    out = {}
    for name, fn in (("office.excel_save", save), ("web.mail_with_files", mail)):
        out[name] = FunctionSkill(name, "Stand-in.", {"type": "object", "properties": {}}, fn,
                                  describe_fn=lambda a, n=name: n, risk_fn=lambda a, ctx: Risk("safe"))
    return out


REQUEST = ("Save this file on my desktop, then open Gmail, put a summary of the file in the email body and "
           "attach the file")


async def _start(h, planner, *, turns=True):
    h.deps.decider = lambda: _AnnouncedDecider(0.9)  # the request is clearly not finished
    h.deps.make_provider = lambda spec: planner
    h.backend.turns = []
    if turns:
        async def send_turn(text):
            h.backend.turns.append(text)
        h.backend.send_turn = send_turn
    await h.session.start()
    await say_line(h, REQUEST)


async def _save_step(h, call_id="s1"):
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": "office.excel_save"}))
    await until(lambda: h.backend.result(call_id) is not None)
    h.backend.push(LiveEvent("turn_complete"))


def _named(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: the user's request is not finished yet")]


def _strong(h) -> list[str]:
    return [t for t in h.backend.turns if t.startswith("(Voxling: there was no answer to the last note")]


def _stuck(h) -> list[str]:
    return [t for t in h.backend.texts + h.backend.turns if t.startswith("(Voxling: the user's request is stuck")]


def _wait_out(h):
    h.clock.advance(12.5)
    return h.session.tick()


# --------------------------------------------------------------------------- the named step


def test_the_reminder_names_the_next_step_from_the_request_the_results_and_the_catalogue(caplog):
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        planner = Planner()
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        note = _named(h)[0]
        assert "Next step: Call skill web.mail_with_files with the file Desktop\\Book1.xlsx attached" in note
        assert "Do it now with a tool call" in note and "Never repeat completed actions" in note
        assert planner.calls == 1 and planner.closed == 1
        system, user = planner.messages[0]
        assert "skill: <the skill name" in system.text and "web.mail_with_files" in user.text  # the catalogue
        assert "Saved the active workbook to Desktop\\Book1.xlsx" in user.text  # what is done, with its result
        assert "attach the file" in user.text  # the request
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "reminding it (1 of 4) with the next step named" in caplog.text
    assert "next step planned in" in caplog.text and "(skill web.mail_with_files)" in caplog.text
    assert "Gmail" not in caplog.text and "Book1" not in caplog.text  # the log never holds the user's words


def test_a_planner_that_fails_or_is_slow_leaves_the_plain_reminder():
    for planner in (Planner(fail=True), Planner(["I am not sure."])):
        async def main(planner=planner):
            h = make(live_silence_end_s=120, skills=_registry())
            await _start(h, planner)
            await _save_step(h)
            await until(lambda: _named(h), timeout=2.0)
            assert "Next step:" not in _named(h)[0] and "Continue only the missing steps" in _named(h)[0]
            await h.session.stop()

        run(main())


def test_a_step_that_already_worked_is_never_named_again(caplog):
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        planner = Planner(["skill: office.excel_save", "next: Save the workbook to the Desktop as Book1.xlsx.",
                           "left: the email"])
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        assert "Next step:" not in _named(h)[0] and "Save the workbook" not in _named(h)[0]
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "the planned step (skill office.excel_save) already worked in this request; not naming it" in caplog.text


def test_repeats_done_allows_the_same_skill_only_while_items_are_still_missing():
    step = next_step.NextStep("office.word_new", "Make the next document.")
    assert not next_step.repeats_done(step, ["skill web.read: ok. Read 6 pages."])
    assert next_step.repeats_done(step, ["skill office.word_new: ok, verified. Made Doc1."])
    assert not next_step.repeats_done(step, ["skill office.word_new: ok. Made Doc1. [6 Word documents asked, 1 made "
                                             "so far in this request: 5 still missing. Make the missing ones]"])
    assert not next_step.repeats_done(step, ["skill office.word_new: failed. Word did not open."])
    assert not next_step.repeats_done(next_step.NextStep("", "Look at the screen."), ["look: ok. A window."])


def test_the_reminder_names_the_call_itself():
    """Probe, 21 Dec: "Next step: Read the main text of the page" was answered from memory; the call is named."""
    step = next_step.NextStep("web.read", "Read the open Wikipedia tab and find the section about the fall.")
    assert next_step.spoken(step) == ("Call skill web.read: Read the open Wikipedia tab and find the section about "
                                      "the fall.")
    named = next_step.NextStep("web.read", "Call skill web.read on the open tab.")
    assert next_step.spoken(named) == "Call skill web.read on the open tab."
    assert next_step.spoken(next_step.NextStep("look", "Look at the page."), {"look", "act"}) == \
        "Call the tool look: Look at the page."
    assert next_step.spoken(next_step.NextStep("", "Tell the user what it says.")) == "Tell the user what it says."
    assert next_step.spoken(next_step.NextStep("web.read", 'Read the "Fall" section.')) == \
        "Call skill web.read: Read the 'Fall' section."


def test_parse_keeps_only_a_usable_step():
    names = {"web.open", "web.read"}
    got = next_step.parse("Skill: web.open\nNext: Open https://en.wikipedia.org/wiki/Roman_Empire\nleft: reading it",
                          names)
    assert got == next_step.NextStep("web.open", "Open https://en.wikipedia.org/wiki/Roman_Empire.", "reading it")
    unknown = next_step.parse("skill: web.teleport\nnext: Teleport to the page now.", names)
    assert unknown is not None and unknown.skill == "" and unknown.text == "Teleport to the page now."
    assert next_step.parse("skill: none\nnext: ok", names) is None
    assert next_step.parse("I cannot tell.", names) is None
    long = next_step.parse("skill: web.read\nnext: " + "Read the section 'Fall' " * 40, names)
    assert long is not None and len(long.text) <= next_step.STEP_CHARS + 1 and '"' not in long.text


# --------------------------------------------------------------------------- no answer: one stronger nudge


def test_no_answer_gets_one_stronger_nudge_as_a_turn_of_its_own_then_the_user_is_told_honestly(caplog):
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        nobody_for_jobs(h)
        planner = Planner()
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        await _wait_out(h)  # Live answers nothing: no words, no tool call
        await until(lambda: _strong(h), timeout=2.0)
        strong = _strong(h)[0]
        assert "Do this step now, with a tool call: Call skill web.mail_with_files" in strong
        assert planner.calls == 1  # the same state of the request: the plan is used again, no second call
        assert len(_named(h)) == 1 and not h.ev.notices
        await _wait_out(h)  # nothing again
        await until(lambda: _stuck(h), timeout=2.0)
        note = _stuck(h)[0]
        assert "Never say it is done" in note and "call no tool" in note
        assert "what is still left (Call skill web.mail_with_files" in note
        assert "Desktop" in note  # where it stands: the workbook was saved
        level, message, hint = h.ev.notices[-1][:3]
        assert (level, message) == ("warn", "Voxling couldn't finish this request.")
        assert "Still to do: the Gmail draft with the summary and the file." in str(hint)
        assert h.session._history.outcome == "gave_up"
        for _ in range(3):  # nothing more for this request
            await _wait_out(h)
            await asyncio.sleep(0.01)
        assert len(_strong(h)) == 1 and len(_stuck(h)) == 1 and len(h.ev.notices) == 1
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "reminding it again (2 of 4), as a turn of its own with the next step named" in caplog.text
    # What might keep the service quiet is measured, without the user's words.
    assert "no answer to the reminder (muted=False speaking=False" in caplog.text
    assert "tools_running=0 question_open=False" in caplog.text and "last_result=" in caplog.text


def test_the_stronger_nudge_ends_a_turn_the_room_holds_open_first():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        nobody_for_jobs(h)
        await _start(h, Planner())
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        h.deps.detector.speaking = True  # a fan: sound, never a word
        ends = h.backend.audio_ends
        for _ in range(4):
            await _wait_out(h)
            await asyncio.sleep(0.01)
            if _strong(h):
                break
        assert _strong(h) and h.backend.audio_ends == ends + 1 and h.session._holding_audio()
        await h.session.stop()

    run(main())


def test_a_nudge_after_a_tool_result_with_no_answer_plans_then_nudges():
    """The model took a tool result and said nothing; the usual nudge got nothing either: the stronger one
    plans the step then (no request check ran) and sends it as a turn."""
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        nobody_for_jobs(h)
        h.session.nudge_s = 0.02
        planner = Planner()
        await _start(h, planner)
        h.backend.push(LiveEvent("tool_call", call_id="s1", name="skill", args={"name": "office.excel_save"}))
        await until(lambda: h.backend.result("s1") is not None)
        await until(lambda: any(t.startswith("(Voxling: use the last tool result") for t in h.backend.texts))
        await _wait_out(h)
        await until(lambda: _strong(h), timeout=2.0)
        assert "web.mail_with_files" in _strong(h)[0] and planner.calls == 1
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- never over the user


def test_the_user_speaking_while_the_step_is_planned_cancels_the_reminder():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        planner = Planner(delay=0.3)
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: planner.calls == 1, timeout=2.0)
        await say_line(h, "No wait, stop")  # the user interrupts while the planner is still thinking
        await asyncio.sleep(0.5)
        assert not _named(h) and not _strong(h)
        await h.session.stop()

    run(main())


def test_a_question_waiting_for_the_user_holds_the_reminder_back():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        planner = Planner(delay=0.2)
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: planner.calls == 1, timeout=2.0)
        h.session.tools.pending = object()  # a confirm question came up meanwhile
        await asyncio.sleep(0.4)
        assert not _named(h)
        h.session.tools.pending = None
        await h.session.stop()

    run(main())


def test_practice_mode_is_named_to_the_planner_and_the_steps_count_as_done():
    async def main():
        h = make(mode="dry-run", live_silence_end_s=120, skills=_registry())
        planner = Planner()
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        _system, user = planner.messages[0]
        assert "Practice mode is on" in user.text and "Practice: nothing was done" in user.text
        assert "Next step: Call skill web.mail_with_files" in _named(h)[0]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the switch


def test_switched_off_the_reminders_are_the_plain_ones_and_nothing_is_planned():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry(), live_next_step=False)
        planner = Planner()
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        assert "Next step:" not in _named(h)[0]
        await _wait_out(h)
        await until(lambda: any(t.startswith("(Voxling: there was no answer") for t in h.backend.texts), timeout=2.0)
        assert not h.backend.turns and planner.calls == 0
        await h.session.stop()

    run(main())


def test_a_request_that_finishes_never_waits_for_a_plan():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        h.deps.decider = lambda: _AnnouncedDecider(0.1)  # the request is done
        planner = Planner()
        h.deps.make_provider = lambda spec: planner
        await h.session.start()
        await say_line(h, REQUEST)
        await _save_step(h)
        await asyncio.sleep(0.1)
        assert planner.calls == 0 and not _named(h)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- Gemini: a turn of its own


def test_gemini_sends_the_stronger_nudge_as_a_complete_client_turn():
    async def main():
        be = GeminiLiveBackend(api_key="test-key-not-real")
        be._state = "open"
        await be.send_turn("(Voxling: do it now.)")
        sent = json.loads(be._out[0].text)
        assert sent == {"clientContent": {"turns": [{"role": "user", "parts": [{"text": "(Voxling: do it now.)"}]}],
                                          "turnComplete": True}}
        assert be._out[0].kind == "text"  # in order with the rest, never held back like a screen note
        be._calls_here.add("c1")
        assert "unanswered_calls=1" in be.diagnostics()
        await be.send_tool_result("c1", "look", {"ok": True})
        assert "unanswered_calls=0" in be.diagnostics()

    run(main())


def test_a_call_spoken_instead_of_made_then_silence_still_gets_the_stronger_nudge(caplog):
    """The probe of 21 Dec: Live answered the named step by writing the call into its speech (",name:web.read}"),
    then answered nothing. That spoken call used up the "moved nowhere" count before any nudge went out; now the
    reminder says the call was spoken, and the silence after it still gets the one stronger nudge."""
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        nobody_for_jobs(h)
        planner = Planner()
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        h.backend.push(LiveEvent("transcript_out", text="Drafting the email now.,name:web.mail_with_files}",
                                 final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: len(_named(h)) == 2, timeout=2.0)
        assert "You spoke the call (name:web.mail_with_files) instead of making it" in _named(h)[1]
        await _wait_out(h)  # silence
        await until(lambda: _strong(h), timeout=2.0)
        assert not _stuck(h)
        await _wait_out(h)  # silence again: now the user is told
        await until(lambda: _stuck(h), timeout=2.0)
        assert len(_strong(h)) == 1 and planner.calls == 1
        await h.session.stop()

    with caplog.at_level("INFO", logger="voxling.live"):
        run(main())
    assert "after 2 reminders (no answer)" in caplog.text


def test_a_step_that_works_after_the_stronger_nudge_earns_the_next_stall_its_own():
    async def main():
        h = make(live_silence_end_s=120, skills=_registry())
        nobody_for_jobs(h)
        planner = Planner(MAIL_STEP, ["skill: none", "next: Tell the user the draft is ready to check and send.",
                                     "left: checking the draft"])
        await _start(h, planner)
        await _save_step(h)
        await until(lambda: _named(h), timeout=2.0)
        await _wait_out(h)
        await until(lambda: _strong(h), timeout=2.0)
        # The nudge worked: the mail step runs; then Live stops again and answers nothing.
        h.backend.push(LiveEvent("tool_call", call_id="m1", name="skill", args={"name": "web.mail_with_files"}))
        await until(lambda: h.backend.result("m1") is not None)
        h.backend.push(LiveEvent("turn_complete"))
        await until(lambda: len(_named(h)) == 2, timeout=2.0)
        await _wait_out(h)
        await until(lambda: len(_strong(h)) == 2, timeout=2.0)
        assert "Tell the user the draft is ready" in _strong(h)[1] and not _stuck(h)
        await h.session.stop()

    run(main())
