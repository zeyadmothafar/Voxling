"""Several steps in an app no skill covers go to the screen worker, and "done" waits for a look at the screen.

22 Dec 2026, "in this ledger app, add a new expense of 42 dollars for Taxi and save it": in half the runs the live model
clicked through the form by itself in one ``act``, and said "I've added it" before anything had looked
(``voxling.brain.live.hand_over``, ``LiveTools._hand_over``, ``LiveSession._look_at_claim``).

All fakes: no model, no Google, no window, no microphone.
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest

from voxling.brain.live import done_claim, hand_over, job_worker
from voxling.brain.live.asked import Line
from voxling.brain.live.base import LiveEvent
from voxling.core.types import Element, ElementTable
from tests import test_live_session as live
from tests.test_live_job_worker import ScriptModel, call

ASK = "Add a new expense of 42 dollars for Taxi and save it."
FORM = ['click @"New expense"', 'type @"Amount" "42"', 'type @"Description" "Taxi"', 'click @"Save"']


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


# --------------------------------------------------------------------------- which lines


@pytest.mark.parametrize("lines", [
    FORM,
    "\n".join(FORM),
    ["click @e1", 'type @e2 "42"', 'type @e3 "Taxi"', "click @e4"],
    ['type @"Amount" "42"', "press tab", 'type "Taxi"', "press enter"],  # Enter after two boxes sends the form
    ['type "hello"', "press ctrl+s"],
    ['click @"Name"', "press ctrl+a", 'type "Sam"', 'click @"OK"'],
    ['paste @"Notes" "a long text"', 'press @"Save"'],
])
def test_typing_and_then_pressing_something_is_several_steps(lines):
    assert hand_over.several_steps(lines)


@pytest.mark.parametrize("lines", [
    ['click @"OK"'], ["press enter"], ["scroll down"], ['type "hello"'], ['press @"OK"'], [], None, [""],
    ['type @"Search" "cats"', "press enter"],  # a search box
    ['click @"Search"', 'type "cats"', "press enter"],
    ['type "milk"', "press enter", 'type "eggs"', "press enter"],  # lines of one text
    ['click @"First name"', 'type "Sam"', "press tab", 'type "Lee"'],  # typed, and nothing pressed
    ['click @"File"', 'click @"Save"'],
    ["press ctrl+home", 'paste "a\\tb"'],
    ['open "Notepad"', 'type "x"', "press ctrl+s"],  # it acts in a window that is not there yet
])
def test_one_plain_step_stays_with_act(lines):
    assert not hand_over.several_steps(lines)


def test_an_app_opened_on_the_way_does_not_hide_the_steps_that_ran_after_it():
    lines = ['open "Notepad"', 'type "x"', "press ctrl+s"]
    assert not hand_over.several_steps(lines) and hand_over.several_steps(lines, opened=True)


def test_only_lines_that_can_change_something_leave_something_to_be_seen():
    assert hand_over.changes(['click @"OK"']) and hand_over.changes(["press ctrl+s"]) and hand_over.changes(['type "x"'])
    assert hand_over.changes(['open "Notepad"'])
    for lines in (["scroll down"], ["press tab"], ["press ctrl+c"], ["wait 200"], ['move @"OK"']):
        assert not hand_over.changes(lines), lines


def test_apps_a_skill_covers_are_left_alone():
    for app in ("excel", "WINWORD", "powerpnt.exe", "olk", "ms-teams", "chrome", "msedge", "explorer", "notepad++"):
        assert hand_over.covered(app), app
    for app in ("contosoledger", "notepad", "spotify", ""):
        assert not hand_over.covered(app), app


@pytest.mark.parametrize("words,far", [
    (ASK, False), ("In this ledger app, add a new expense of $42 for taxi and save it.", False),
    ("Añade un gasto de 42 dólares por taxi y guárdalo.", False), ("اضف مصروف جديد 42 دولار تاكسي واحفظه", False),
    ("Add the expense, then email the report to Sam.", True), ("Type hello and save it on my desktop.", True),
])
def test_a_request_that_names_more_than_the_window_is_planned_first(words, far):
    assert hand_over.beyond(words) is far


def test_the_job_is_in_the_users_own_words():
    assert hand_over.job_text([Line(ASK, 0.0, "")]) == ASK
    text = hand_over.job_text([Line("What's in this window?", 0.0, ""),
                               Line("Yes.", 1.0, "Should I add the 42 dollar taxi expense?")], ['Click "New expense"'])
    assert text.startswith("Yes.") and "Should I add the 42 dollar taxi expense?" in text
    assert 'never repeat it: Click "New expense"' in text
    assert hand_over.job_text([]) == ""


# --------------------------------------------------------------------------- in a conversation


class Ledger:
    """A small app that works through its controls."""

    def __init__(self, *, deaf: bool = False) -> None:
        self.amount = self.what = ""
        self.rows: list[str] = []
        self.deaf = deaf  # its Save does nothing
        self.acts: list[str] = []

    def snapshot(self, frame, hwnd=None, *, limit=160):
        parts = [("button", "New expense", None), ("field", "Amount", self.amount), ("field", "Description", self.what),
                 ("button", "Save", None), ("table", "Expenses", "; ".join(self.rows)), ("button", "Send", None)]
        return ElementTable(elements=[
            Element(n=i + 1, role=r, name=n, value=v, rect=(40, 40 + i * 50, 200, 30), screen_rect=(40, 40 + i * 50, 200, 30),
                    actions=frozenset({"invoke"} if r == "button" else {"set_value", "focus"}))
            for i, (r, n, v) in enumerate(parts)], window=None, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        from voxling.core.types import ActionResult

        self.acts.append(f"{action} {element.name}")
        if action == "set_value":
            setattr(self, "amount" if element.name == "Amount" else "what", text)
        elif element.name == "Save" and not self.deaf:
            self.rows.append(f"{self.what} {self.amount}")
        return ActionResult(ok=True, via="uia-value" if action == "set_value" else "uia-invoke")

    def is_current(self, element):
        return True

    def focused_element(self, frame, hwnd):
        return None


class Judge:
    """The strict look at the screen: answers what the test says, when it says so."""

    def __init__(self, h, answer: str = "yes", *, wait: bool = False) -> None:
        self.asked: list[str] = []
        self.go = asyncio.Event()
        if not wait:
            self.go.set()

        async def check(args):
            self.asked.append(args["question"])
            assert args["strict"] is True
            await self.go.wait()
            return {"answer": answer, "why": "the table shows Taxi 42" if answer == "yes" else "the table is empty"}

        h.session.tools.check = check


def _talk(monkeypatch, *, app="contosoledger", elements=None, brain=True, model=None, **settings):
    """A conversation with an app in front; jobs on the screen are only noted (``h.jobs``)."""
    h = live.make(elements=elements or Ledger(), live_job_brain=brain, **settings)
    h.deps.secrets = {"gemini": "key"}
    h.shell.window = dataclasses.replace(h.shell.window, app=app, title="Contoso Ledger")
    monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name, **kw: model or ScriptModel([]))
    h.jobs, h.end = [], asyncio.Event()
    tools = h.session.tools
    tools._screen_client = lambda: object()

    async def screen(text, client, *, inline=False):
        h.jobs.append(text)
        await h.end.wait()
        tools.screen_last = "The screen job is done, and Voxling checked the screen: Taxi 42 is there."
        if not inline:
            h.session.screen_ended("done", tools.screen_last)
            tools._report("[Voxling] " + tools.screen_last)
        return {"ok": True, "status": "done", "result": tools.screen_last}

    tools._screen_work = screen
    return h


def _said(h, words: str, audio: bytes) -> None:
    h.backend.push(LiveEvent("audio", audio=audio))
    h.backend.push(LiveEvent("transcript_out", text=words))


def _turn_over(h) -> None:
    h.backend.push(LiveEvent("turn_complete"))


def _captions(h) -> str:
    return " ".join(c[1] for c in h.ev.captions if c[0] == "voxling")


def test_an_act_of_several_steps_goes_to_the_screen_worker_and_nothing_is_clicked(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        await live.say_line(h, ASK)
        out = await live.call_tool(h, "act", lines=FORM)
        assert out["started"] is True and out["handed_over"] == "screen_job" and "ok" not in out
        await live.until(lambda: h.jobs)
        assert "Do none of it yourself" in out["note"] and h.els.acts == [] and h.jobs == [ASK]
        assert h.session._claim_state == done_claim.RUNNING
        # It counts as that job, not as clicks nobody confirmed.
        assert not any(line.startswith("act:") for line in h.session._job_steps)
        busy = await live.call_tool(h, "act", call_id="t2", lines=['click @"Save"'])
        assert busy["status"] == "in_progress" and "do not stop it" in busy["note"] and "error" not in busy and h.els.acts == []
        _said(h, "I'm on it.", b"HANDOFF")
        await live.until(lambda: b"HANDOFF" in h.speaker.played)
        _said(h, " I've added the expense.", b"CLAIM")
        await live.until(lambda: h.session.claims_stopped == 1)
        _turn_over(h)
        assert b"CLAIM" not in h.speaker.played  # the job still runs
        h.end.set()
        await live.until(lambda: any("Taxi 42 is there" in t for t in h.backend.texts))
        assert h.session._claim_state == ""  # its own check saw it: the report plays at once
        assert any("ok, verified" in line for line in h.session._job_steps)
        _said(h, "Done, the taxi expense is saved.", b"REPORT")
        await live.until(lambda: b"REPORT" in h.speaker.played)
        await h.session.stop()

    live.run(main())


def test_the_job_worker_plans_it_when_the_words_name_more_than_the_window(monkeypatch):
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="Added and mailed.")]])

    async def main():
        h = _talk(monkeypatch, model=model)
        await h.session.start()
        await live.say_line(h, "Add 42 dollars for Taxi, save it, and email the report to Sam.")
        out = await live.call_tool(h, "act", lines=FORM)
        assert out["handed_over"] == "task" and h.jobs == [] and h.els.acts == []
        await live.until(lambda: h.session.task_outcomes)
        assert "email the report to Sam" in str(model.seen[0])
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("lines", [['click @"Save"'], ['press @"New expense"'], ['type @"Amount" "42"'],
                                   ['type @"Amount" "42"', 'type @"Description" "Taxi"']])
def test_a_plain_step_runs_at_once_with_no_question_to_any_model(monkeypatch, lines):
    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        judge = Judge(h, "no")
        await live.say_line(h, "Do that one step for me, press it.")
        out = await live.call_tool(h, "act", lines=lines)
        assert out["ok"] is True and "handed_over" not in out and h.jobs == [] and judge.asked == []
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("how", ["skill app", "browser", "no job worker", "practice", "show me", "own window", "administrator"])
def test_where_the_rule_does_not_hold_act_answers_as_before(monkeypatch, how):
    async def main():
        app = {"skill app": "excel", "browser": "chrome"}.get(how, "contosoledger")
        mode = {"practice": "dry-run", "show me": "guide"}.get(how, "background")
        h = _talk(monkeypatch, app=app, brain=how != "no job worker", mode=mode)
        if how in ("own window", "administrator"):
            h.shell.window = dataclasses.replace(h.shell.window, own=how == "own window", elevated=how == "administrator")
        await h.session.start()
        await live.say_line(h, ASK)
        out = await live.call_tool(h, "act", lines=FORM)
        assert "handed_over" not in out and h.jobs == [] and "results" in out
        await h.session.stop()

    live.run(main())


def test_on_this_pc_only_nothing_is_handed_over(monkeypatch):
    from voxling.core import private

    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        await live.say_line(h, ASK)
        monkeypatch.setattr(private, "local_only", lambda: True)
        out = await live.call_tool(h, "act", lines=FORM)
        assert "handed_over" not in out and h.jobs == []
        monkeypatch.setattr(private, "local_only", lambda: False)
        await h.session.stop()

    live.run(main())


def test_what_the_live_model_did_already_goes_along(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        await live.say_line(h, ASK)
        await live.call_tool(h, "act", lines=['click @"New expense"'])
        out = await live.call_tool(h, "act", call_id="t2", lines=FORM[1:])
        await live.until(lambda: h.jobs)
        assert out["handed_over"] == "screen_job" and h.els.acts == ["invoke New expense"]
        assert h.jobs[0].startswith(ASK) and "never repeat it" in h.jobs[0] and "New expense" in h.jobs[0]
        h.end.set()
        await live.until(lambda: not h.session.tools.screen_running)
        await live.say_line(h, "Now add 10 dollars for lunch and save it.")  # a new request: that is over
        await live.call_tool(h, "act", call_id="t3", lines=FORM)
        await live.until(lambda: len(h.jobs) == 2)
        assert "never repeat" not in h.jobs[1]
        await h.session.stop()

    live.run(main())


def test_an_open_question_is_answered_first(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        await live.say_line(h, "Press send.")
        h.clock.advance(1.0)
        out = await live.call_tool(h, "act", lines=['click @"Send"'])
        assert "needs_confirmation" in out  # the same question as before
        again = await live.call_tool(h, "act", call_id="t2", lines=FORM)
        assert again.get("waiting") is True and h.jobs == [] and h.els.acts == []
        await h.session.stop()

    live.run(main())


def test_a_screen_job_that_failed_is_never_called_done(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        await h.session.start()
        await live.say_line(h, ASK)
        h.session.screen_ended("failed", "The screen job did not work: the Save button is grey.")
        assert h.session._claim_state == done_claim.FAILED
        _said(h, "I've added the expense.", b"CLAIM")
        await live.until(lambda: h.session.claims_stopped == 1)
        assert b"CLAIM" not in h.speaker.played
        await live.until(lambda: any("the Save button is grey" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())


# --------------------------------------------------------------------------- "done" rests on something seen


async def _clicked_through(h) -> None:
    """The live model does all of it itself (no job worker): several steps nobody has looked at."""
    await h.session.start()
    await live.say_line(h, ASK)
    out = await live.call_tool(h, "act", lines=FORM)
    assert out["ok"] is True and h.session._claim_state == done_claim.UNSEEN


def test_done_after_several_steps_waits_for_the_screen_and_is_then_heard(monkeypatch):
    async def main():
        h = _talk(monkeypatch, brain=False)
        judge = Judge(h, "yes", wait=True)
        await _clicked_through(h)
        _said(h, "I've added the taxi expense.", b"CLAIM")
        await live.until(lambda: judge.asked)
        assert ASK in judge.asked[0]
        _turn_over(h)  # the service ends its turn while the screen is looked at
        await asyncio.sleep(0.05)
        assert b"CLAIM" not in h.speaker.played and "taxi expense" not in _captions(h)
        judge.go.set()
        await live.until(lambda: b"CLAIM" in h.speaker.played)
        await live.until(lambda: "taxi expense" in _captions(h))
        assert h.session.claims_stopped == 0 and h.session._claim_state == "" and not h.session._model_turn_open
        assert any(line.startswith("check: ok. answered yes") for line in h.session._job_steps)
        assert len(judge.asked) == 1 and not any("you said it is done" in t for t in h.backend.texts)
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("answer,told", [("no", "the screen does not show it"), ("unsure", "nothing could confirm it")])
def test_done_that_the_screen_does_not_show_is_never_heard(monkeypatch, answer, told):
    async def main():
        h = _talk(monkeypatch, brain=False, elements=Ledger(deaf=True))
        judge = Judge(h, answer, wait=True)
        await _clicked_through(h)
        _said(h, "I've added the taxi expense.", b"CLAIM")
        await live.until(lambda: judge.asked)
        _turn_over(h)
        judge.go.set()
        await live.until(lambda: any(told in t for t in h.backend.texts))
        assert b"CLAIM" not in h.speaker.played and "taxi expense" not in _captions(h)
        assert h.session.claims_stopped == 1 and h.session.claims_heard == 0
        assert len([t for t in h.backend.texts if "you said it is done" in t]) == 1  # told once
        _said(h, "It is saved now.", b"AGAIN")  # and once more without a new step
        await live.until(lambda: h.session.claims_stopped == 2)
        assert b"AGAIN" not in h.speaker.played
        await h.session.stop()

    live.run(main())


def test_words_that_claim_nothing_do_not_wait_for_a_look(monkeypatch):
    async def main():
        h = _talk(monkeypatch, brain=False)
        judge = Judge(h, "no", wait=True)
        await _clicked_through(h)
        _said(h, "Let me look at the table.", b"PLAIN")
        await live.until(lambda: b"PLAIN" in h.speaker.played)
        assert judge.asked == []
        await h.session.stop()

    live.run(main())


def test_the_next_step_or_a_new_request_ends_the_wait(monkeypatch):
    async def main():
        h = _talk(monkeypatch, brain=False)
        judge = Judge(h, "yes", wait=True)
        await _clicked_through(h)
        _said(h, "I've saved it.", b"CLAIM")
        await live.until(lambda: judge.asked)
        out = await live.call_tool(h, "act", call_id="t2", lines=['click @"New expense"'])  # the model goes on by itself
        assert out["ok"] is True and h.session._claim_look is None
        _turn_over(h)
        await live.call_tool(h, "act", call_id="t3", lines=['click @"Save"'])
        _said(h, "I've saved it.", b"CLAIM")
        await live.until(lambda: len(judge.asked) == 2)
        _turn_over(h)
        await live.until(lambda: h.session._late_turn is not None)
        await live.say_line(h, "What time is it?")
        await live.until(lambda: h.session._claim_look is None)
        assert h.session._late_turn is None and not h.session._model_turn_open
        _said(h, "It is noon.", b"NOON")
        await live.until(lambda: b"NOON" in h.speaker.played)
        assert b"CLAIM" not in h.speaker.played
        await h.session.stop()

    live.run(main())


def test_one_plain_step_whose_effect_the_window_shows_waits_for_nothing(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        judge = Judge(h, "no")
        await h.session.start()
        await live.say_line(h, "Type 42 in the amount.")
        await live.call_tool(h, "act", lines=['type @"Amount" "42"'])
        await live.until(lambda: h.session._claim_state == "")  # the box shows it: read here, with no model
        _said(h, "I've put 42 in the amount.", b"DONE")
        await live.until(lambda: b"DONE" in h.speaker.played)
        assert judge.asked == [] and h.session.claims_stopped == 0
        await h.session.stop()

    live.run(main())


@pytest.mark.parametrize("comes", [True, False])
def test_an_opened_app_is_called_open_once_its_window_is_there(monkeypatch, comes):
    async def main():
        h = _talk(monkeypatch)
        judge = Judge(h, "no")
        await h.session.start()
        await live.say_line(h, "Open the calculator.")
        opened, window = h.shell.open, dataclasses.replace(h.shell.window, hwnd=77, app="calc", title="Calculator")

        def launch(target, activate=True, **kw):
            if comes:
                h.shell.window = window
            return opened(target, activate=activate)

        h.shell.open = launch
        out = await live.call_tool(h, "act", lines=['open "Calculator"'])
        assert out["ok"] is True
        await asyncio.sleep(0.05)
        assert h.session._claim_state == ("" if comes else done_claim.UNSEEN)
        _said(h, "I've opened the calculator.", b"OPEN")
        await live.until(lambda: b"OPEN" in h.speaker.played if comes else h.session.claims_stopped == 1)
        assert bool(judge.asked) is not comes and (b"OPEN" in h.speaker.played) is comes
        await h.session.stop()

    live.run(main())


def test_one_plain_step_that_changed_nothing_is_looked_at_before_done(monkeypatch):
    async def main():
        h = _talk(monkeypatch, elements=Ledger(deaf=True))
        judge = Judge(h, "no")
        await h.session.start()
        await live.say_line(h, "Press save.")
        await live.call_tool(h, "act", lines=['click @"Save"'])
        await asyncio.sleep(0.05)
        assert h.session._claim_state == done_claim.UNSEEN
        _said(h, "I've saved it.", b"CLAIM")
        await live.until(lambda: h.session.claims_stopped == 1)
        assert judge.asked and b"CLAIM" not in h.speaker.played
        await h.session.stop()

    live.run(main())


def test_done_after_a_yes_is_about_the_request_not_about_the_yes(monkeypatch):
    async def main():
        h = _talk(monkeypatch)
        judge = Judge(h, "yes", wait=True)
        await h.session.start()
        await live.say_line(h, "Press send for the taxi expense.")
        out = await live.call_tool(h, "act", lines=['click @"Send"'])
        await live.say_line(h, "Yes.")
        out = await live.call_tool(h, "confirm", call_id="t2", id=out["needs_confirmation"]["id"], approved=True)
        assert out["ok"] is True and h.els.acts == ["invoke Send"]  # asked once, run once
        assert h.session._claim_state == done_claim.UNSEEN  # a step the user is asked about: seen, or not done
        _said(h, "I've sent it.", b"CLAIM")
        await live.until(lambda: judge.asked)
        assert "Press send for the taxi expense." in judge.asked[0] and b"CLAIM" not in h.speaker.played
        judge.go.set()
        await live.until(lambda: b"CLAIM" in h.speaker.played)
        await h.session.stop()

    live.run(main())


def test_with_the_gate_off_nothing_waits(monkeypatch):
    async def main():
        h = _talk(monkeypatch, brain=False, live_done_gate=False)
        judge = Judge(h, "no")
        await _clicked_through(h)
        _said(h, "I've added it.", b"CLAIM")
        await live.until(lambda: b"CLAIM" in h.speaker.played)
        assert judge.asked == [] and h.session.claims_stopped == 0
        await h.session.stop()

    live.run(main())


# --------------------------------------------------------------------------- finished work is not done twice
# 22 Dec 2026, a trial with real Gemini: the job was done and checked, but what was kept of it for "is the request
# finished?" was the bare word "screen_job". The answer was "unfinished", and the reminder added the expense again.


def _saw(text: str) -> dict:
    return {"ok": True, "status": "done", "result": f"The screen job is done, and Voxling checked the screen: {text}"}


def test_what_a_screen_job_did_and_saw_is_kept_in_words():
    from voxling.skills import end_state

    line, = end_state.made([end_state.Step("screen_job", {"op": "start", "text": ASK}, _saw("The list shows Taxi 42.00."))])
    assert "42 dollars for Taxi" in line and "The list shows Taxi 42.00" in line and "screen_job" not in line
    # The worker's plain "done as asked" is not said twice, and a job without its text still says what was seen.
    line, = end_state.made([end_state.Step("screen_job", {"text": ASK}, _saw(f'It is done as asked: "{ASK}".'))])
    assert line.count("42 dollars") == 1
    line, = end_state.made([end_state.Step("screen_job", {}, _saw("Dark mode is on."))])
    assert "Dark mode is on" in line and "screen_job" not in line
    failed = {"ok": False, "status": "failed", "result": "The screen job did not work: the Save button is grey."}
    assert end_state.made([end_state.Step("screen_job", {"text": ASK}, failed)]) == []


@pytest.mark.parametrize("by", ["worker", "voice"])
def test_a_finished_screen_job_gets_no_reminder_and_is_not_done_again(monkeypatch, by):
    from tests.test_end_state import Judge as Decisions
    from tests.test_end_state import _reminders

    judge = Decisions(unfinished=0.95, covers=0.97, claims_done=0.1, answered=0.9)
    model = ScriptModel([[call("screen_job", op="start", text=ASK)], [call(job_worker.FINISH, ok=True, summary="Added.")]])

    async def main():
        h = _talk(monkeypatch, model=model)
        h.deps.decider = lambda: judge
        h.end.set()
        await h.session.start()
        await live.say_line(h, ASK)
        if by == "worker":
            await live.call_tool(h, "task", op="delegate", text=ASK)
            await live.until(lambda: h.session.task_outcomes == ["verified"])
        else:
            await live.call_tool(h, "act", lines=FORM)
            await live.until(lambda: h.jobs and not h.session.tools.screen_running)
        assert len(h.jobs) == 1
        _said(h, "The taxi expense is saved.", b"REPORT")
        _turn_over(h)
        await live.until(lambda: any(k == "unfinished" for k, _c in judge.asked))
        await asyncio.sleep(0.1)
        shown = next(c for k, c in judge.asked if k == "covers")
        assert "Taxi 42 is there" in shown and "42 dollars for Taxi" in shown
        assert not _reminders(h)
        # The model goes on by itself, though the user said nothing new: told that it is there, and nothing runs.
        again = await live.call_tool(h, "act", call_id="t9", lines=FORM)
        assert again["started"] is False and again["status"] == "already_done"
        await asyncio.sleep(0.05)
        assert len(h.jobs) == 1 and h.els.acts == []
        # A new request of the user's runs, also in the same words.
        await live.say_line(h, ASK)
        out = await live.call_tool(h, "act", call_id="t10", lines=FORM)
        assert out["handed_over"] == "screen_job"
        await live.until(lambda: len(h.jobs) == 2)
        assert "never repeat" not in h.jobs[1]
        await h.session.stop()

    live.run(main())


def test_the_rest_of_a_request_is_handed_over_with_what_is_there(monkeypatch):
    from tests.test_end_state import Judge as Decisions

    async def main():
        h = _talk(monkeypatch)
        h.deps.decider = lambda: Decisions(unfinished=0.95, covers=0.03, claims_done=0.1, answered=0.9)
        h.end.set()
        await h.session.start()
        await live.say_line(h, "Add 42 dollars for Taxi and 10 dollars for lunch.")
        await live.call_tool(h, "act", lines=FORM)
        await live.until(lambda: h.jobs and not h.session.tools.screen_running)
        await live.call_tool(h, "act", call_id="t2", lines=['type @"Amount" "10"', 'click @"Save"'])
        await live.until(lambda: len(h.jobs) == 2)
        assert "never repeat it" in h.jobs[1] and "Taxi 42 is there" in h.jobs[1]
        await h.session.stop()

    live.run(main())


def test_words_written_down_wrong_do_not_lose_what_the_voice_heard():
    garbled = [Line("a diff mass roof for the", 0.0, "")]
    text = hand_over.job_text(garbled, planned=FORM)
    assert text.startswith("a diff mass roof for the") and '"42"; "Taxi"' in text and "garbled" in text
    assert hand_over.job_text([Line(ASK, 0.0, "")], planned=FORM) == ASK  # the words have it all
    part = hand_over.job_text([Line("Add a taxi ride and save it", 0.0, "")], planned=FORM)
    assert '"42"' in part and '"Taxi"' not in part
    assert hand_over.typed(['type @"Notes" "say \\"hi\\" to Sam"', "press enter", "type @e2 \"x\""]) == ['say \\"hi\\" to Sam', "x"]
