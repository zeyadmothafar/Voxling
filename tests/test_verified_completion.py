"""The completion contract (voxling.brain.evidence): Voxling never says a task is done unless it checked.

A job that changed something ends "done" only with evidence: a skill result that read the change back
(``verified: true``), or a check of the screen that confirms the request. Without it Voxling says what it
did and that it could not confirm it, and the run ends "unconfirmed" (or "gave_up" when a check found it
not done), never "done". All fakes: no window, no real file, no model.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from voxling.brain import evidence
from voxling.brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL, Proof, skill_verdict
from voxling.brain.live.base import LiveEvent
from voxling.skills.base import FunctionSkill, SkillContext, SkillResult
from voxling.skills.runner import SkillRunner

from tests import test_brain_loop as typed
from tests import test_live_session as live


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def _skill(name: str, result: SkillResult, calls: list | None = None, **kw) -> FunctionSkill:
    async def do(args, ctx):
        if calls is not None:
            calls.append(name)
        return result

    return FunctionSkill(name, f"Stand-in for {name}.", {"type": "object", "properties": {}}, do,
                         describe_fn=lambda a: f"Use {name}", **kw)


def _registry(*skills: FunctionSkill) -> dict:
    return {s.name: s for s in skills}


# Stand-ins: a skill that claims success and changed nothing (it does not look), one whose read-back saw
# nothing change, and one that read its change back.
CLAIMS = SkillResult(True, "Moved the chart down.")
NOTHING_CHANGED = SkillResult(True, "Moved the chart down.", verified=False, seen="Chart 1 top is still 40")
READ_BACK = SkillResult(True, "Moved the chart down.", verified=True, seen="Chart 1 top is now 240")


def _states(ev) -> list[tuple[str, str]]:
    return getattr(ev, "labelled", [])


def _record_states(ev) -> None:
    ev.labelled = []
    plain = ev.state

    def state(s, label=""):
        ev.labelled.append((s, label))
        plain(s, label)

    ev.state = state


def _typed(turns, skills, *, verify="yes: the chart is lower", **kw):
    brain, cap, shell, els, inp, ev, planner, checker = typed.make(turns, verify=verify, skills=skills, **kw)
    _record_states(ev)
    return brain, ev, planner, checker


# --------------------------------------------------------------------------- the runner applies the contract


def test_a_read_back_that_saw_no_change_turns_a_claimed_success_into_a_failure():
    runner = SkillRunner(typed.Settings(), registry=_registry(_skill("office.excel_chart_update", NOTHING_CHANGED)))
    out = asyncio.run(runner.call("office.excel_chart_update", {}, mode="background"))
    assert out["ok"] is False and out["status"] == "failed" and out["verified"] is False
    assert "change is not there" in out["summary"] and "still 40" in out["summary"]
    assert skill_verdict(out) is False  # the request's change is still to be proven


def test_a_change_that_was_not_read_back_says_so_to_the_model():
    runner = SkillRunner(typed.Settings(), registry=_registry(_skill("office.excel_chart_update", CLAIMS)))
    out = asyncio.run(runner.call("office.excel_chart_update", {}, mode="background"))
    assert out["ok"] is True and "verified" not in out
    assert "did not read this change back" in out["data"]["unconfirmed"]
    assert skill_verdict(out) is False


def test_a_change_read_back_is_evidence_and_a_read_needs_none():
    runner = SkillRunner(typed.Settings(), registry=_registry(
        _skill("office.excel_chart_update", READ_BACK), _skill("files.read", SkillResult(True, "Read 3 lines.")),
        _skill("files.peek", SkillResult(True, "Looked."), read_only=True)))
    out = asyncio.run(runner.call("office.excel_chart_update", {}, mode="background"))
    assert out["verified"] is True and out["seen"] == "Chart 1 top is now 240" and skill_verdict(out) is True
    for name in ("files.read", "files.peek"):
        read = asyncio.run(runner.call(name, {}, mode="background"))
        assert "unconfirmed" not in read.get("data", {}) and skill_verdict(read) is None


def test_practice_rehearsals_and_refusals_prove_nothing_and_need_nothing():
    assert skill_verdict({"ok": True, "status": "practice", "skill": "files.move"}) is None
    assert skill_verdict({"ok": False, "status": "declined", "skill": "files.move"}) is None
    # tried and not there, or out of time: the change is unproven
    assert skill_verdict({"ok": False, "status": "failed", "verified": False}) is False
    assert skill_verdict({"ok": False, "status": "timeout"}) is False


def test_proof_counts_changes_and_checks():
    p = Proof()
    assert p.complete and not p.checked and not p.changed  # nothing changed: nothing to prove
    p.change(True)
    assert p.checked
    p.change(False)
    assert not p.complete and evidence.end_state(p) == "unconfirmed"
    p.confirmed()
    assert p.complete and p.checked and evidence.end_state(p) == "done"


# --------------------------------------------------------------------------- typed jobs


def test_a_skill_that_claims_success_but_changed_nothing_is_not_done():
    """The screen check sees nothing changed: never "done"."""
    calls: list = []
    brain, ev, planner, checker = _typed(
        [["do office.excel_chart_update {}"], ['done "Moved the chart."']],
        _registry(_skill("office.excel_chart_update", CLAIMS, calls)), verify="no: the chart has not moved")
    out = typed.run(brain.run("move the chart down", "background"))
    assert calls and checker.calls >= 1, "a change nobody read back is checked on the screen"
    assert out.state != "done" and out.history_state() == "gave_up"
    assert ("done", CHECKED_LABEL) not in _states(ev)


def test_a_skill_whose_read_back_saw_no_change_fails_its_step_and_the_job_is_not_done():
    brain, ev, planner, checker = _typed(
        [["do office.excel_chart_update {}"], ['done "Moved the chart."']],
        _registry(_skill("office.excel_chart_update", NOTHING_CHANGED)), verify="no: the chart has not moved")
    out = typed.run(brain.run("move the chart down", "background"))
    steps = ev.tasks[-1]["steps"]
    assert steps[0]["state"] == "failed"
    assert "change is not there" in planner.messages[1][1].text  # the planner is told
    assert out.history_state() != "done"


def test_a_verified_skill_ends_done_and_checked_without_a_screen_check():
    brain, ev, planner, checker = _typed(
        [["do office.excel_chart_update {}"], ['done "Moved the chart."']],
        _registry(_skill("office.excel_chart_update", READ_BACK)), verify="no: should never be asked")
    out = typed.run(brain.run("move the chart down", "background"))
    assert out.state == "done" and out.checked and out.history_state() == "done"
    assert checker.calls == 0, "every change read itself back: no screenshot check"
    assert _states(ev)[-1] == ("done", CHECKED_LABEL)


def test_an_unsure_screen_check_ends_unconfirmed_and_says_so():
    brain, ev, planner, checker = _typed([["click #1"], ['done "Searched."']], {}, verify="maybe, hard to tell")
    out = typed.run(brain.run("search", "background"))
    assert out.unconfirmed and out.history_state() == "unconfirmed" and not out.checked
    assert out.summary == "Searched. I could not confirm that it worked."
    assert ev.said[-1] == out.summary
    assert _states(ev)[-1] == ("paused", UNCONFIRMED_LABEL)


def test_a_failing_screen_check_no_longer_counts_as_yes():
    brain, ev, planner, checker = _typed([["click #1"], ['done "Searched."']], {})

    async def broken(*a, **k):
        raise RuntimeError("the check model is down")
        yield ""  # pragma: no cover

    checker.stream = broken
    out = typed.run(brain.run("search", "background"))
    assert out.unconfirmed and out.history_state() == "unconfirmed"


def test_with_the_double_check_off_a_change_is_not_confirmed():
    brain, ev, planner, checker = _typed([["click #1"], ['done "Searched."']], {})
    brain.d.settings.verify_done = False
    out = typed.run(brain.run("search", "background"))
    assert checker.calls == 0 and out.unconfirmed


def test_a_confirmed_click_job_ends_done_and_checked():
    brain, ev, planner, checker = _typed([["click #1"], ['done "Searched."']], {})
    out = typed.run(brain.run("search", "background"))
    assert out.state == "done" and out.checked and checker.calls == 1
    assert _states(ev)[-1] == ("done", CHECKED_LABEL)


def test_a_job_that_changed_nothing_is_plain_done():
    brain, ev, planner, checker = _typed([['done "It is 3 pm."']], {})
    out = typed.run(brain.run("what time is it", "background"))
    assert out.state == "done" and not out.checked and not out.unconfirmed and checker.calls == 0


def test_the_run_history_records_checked_and_unconfirmed(tmp_path):
    from voxling.brain import history

    brain, ev, planner, checker = _typed(
        [["do office.excel_chart_update {}"], ['done "Moved the chart."']],
        _registry(_skill("office.excel_chart_update", READ_BACK)))
    brain.d.settings.history_enabled = True
    typed.run(brain.run("move the chart down", "background"))
    brain2, *_ = _typed([["click #1"], ['done "Searched."']], {}, verify="unsure")
    brain2.d.settings.history_enabled = True
    typed.run(brain2.run("search", "background"))
    runs = {r.title: r for r in history.list_runs()}
    assert runs["move the chart down"].state == "done" and runs["move the chart down"].checked
    assert runs["search"].state == "unconfirmed" and not runs["search"].checked


# --------------------------------------------------------------------------- history and the orb


def test_old_done_records_are_not_shown_as_checked(tmp_path):
    from voxling.brain import history

    log = history.RunLog("old", "background", "x")
    log.close("done", "Did it.")  # an old row: no "checked"
    new = history.RunLog("new", "background", "x")
    new.close("done", "Did it.", checked=True)
    odd = history.RunLog("odd", "background", "x")
    odd.close("failed", "No.", checked=True)  # only a done can be checked
    runs = {r.title: r for r in history.list_runs()}
    assert not runs["old"].checked and runs["new"].checked and not runs["odd"].checked
    assert "unconfirmed" in history.END_STATES


def test_the_history_window_names_checked_and_unconfirmed_runs():
    from types import SimpleNamespace

    from voxling.ui import history as H

    assert H.shown_state(SimpleNamespace(state="done", checked=True)) == "checked"
    assert H.shown_state(SimpleNamespace(state="done", checked=False)) == "done"
    assert H.shown_state(SimpleNamespace(state="unconfirmed", checked=False)) == "unconfirmed"
    assert H.state_word("checked") == "Done ✓ (checked)"
    assert H.state_word("unconfirmed") == "Finished, not confirmed"
    assert H._STATE_GLYPHS["unconfirmed"] == ("warn", "warn")


def test_the_orb_labels_a_checked_done_and_marks_an_unconfirmed_one():
    from voxling.ui.overlay_model import OrbModel

    m = OrbModel()
    m.set_task("done", CHECKED_LABEL, 0.0)
    assert m.label_text() == CHECKED_LABEL
    m.set_task("done", "Moved the chart.", 1.0)
    assert m.label_text() == ""  # a summary is not a state word: the orb speaks by shape
    m.set_task("paused", UNCONFIRMED_LABEL, 2.0)
    assert m.label_text() == UNCONFIRMED_LABEL
    assert m.frame(2.5).sign == "error"  # "!" in amber, never the green check
    m.set_task("paused", "Waiting for you", 3.0)
    assert m.frame(3.5).sign == "pause"


def test_the_labels_are_translated():
    from voxling.ui import i18n

    for lang in ("ar", "es", "fr", "nl"):
        cat = json.loads((i18n.LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
        for text in (CHECKED_LABEL, UNCONFIRMED_LABEL):
            assert cat.get(text), f"{text!r} is not translated into {lang}"


# --------------------------------------------------------------------------- Live


def _live(**kw):
    h = live.make(**kw)
    judge = live._DoneClaimDecider()
    h.deps.decider = lambda: judge
    _record_states(h.ev)
    return h, judge


def _unconfirmed_texts(h) -> list[str]:
    return [t for t in h.backend.texts if t.startswith("(Voxling: you said it is done, but nothing could confirm")]


async def _call_skill(h, call_id, skill, args):
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args={"name": skill, "args": args}))
    await live.until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


async def _claim_done(h, judge, text="All done, I've finished."):
    h.backend.push(LiveEvent("transcript_out", text=text, final=True))
    h.backend.push(LiveEvent("turn_complete"))
    await live.until(lambda: judge.asked, timeout=2.0)
    await asyncio.sleep(0.2)


@pytest.mark.parametrize("screen", ["yes", "unsure", "no"])
def test_live_i_have_finished_with_no_evidence_triggers_the_check(screen):
    async def main():
        h, judge = _live()
        checks = []

        async def call(name, args):
            return {"ok": True, "status": "done"}

        async def check(args):
            checks.append(args)
            return {"answer": screen, "why": "The chart is lower." if screen == "yes" else "Hard to see."}

        h.session.tools.call, h.session.tools.check = call, check
        await h.session.start()
        await live.say_line(h, "Move the chart down")
        await live.call_tool(h, "act", call_id="a1")
        assert h.session._history.outcome == "unconfirmed"  # a change nothing confirmed yet
        await _claim_done(h, judge)
        assert len(checks) == 1, "the model said it finished without evidence: one quick check"
        if screen == "yes":
            assert h.session._history.outcome == "done" and h.session._history.checked
            assert ("done", CHECKED_LABEL) in _states(h.ev)
            assert not _unconfirmed_texts(h)
        elif screen == "unsure":
            assert h.session._history.outcome == "unconfirmed"
            assert ("paused", UNCONFIRMED_LABEL) in _states(h.ev)
            assert len(_unconfirmed_texts(h)) == 1  # the user hears it is not confirmed
        else:
            assert h.session._history.outcome == "unconfirmed" and len(live._not_done(h)) == 1
            assert ("done", CHECKED_LABEL) not in _states(h.ev)
        await h.session.stop()

    live.run(main())


def test_live_a_verified_skill_ends_checked_without_a_screen_check():
    async def main():
        h, judge = _live(skills=_registry(_skill("office.excel_chart_update", READ_BACK)))
        checks = []

        async def check(args):
            checks.append(args)
            return {"answer": "no"}

        h.session.tools.check = check
        await h.session.start()
        await live.say_line(h, "Move the chart down")
        out = await _call_skill(h, "s1", "office.excel_chart_update", {})
        assert out["verified"] is True
        await _claim_done(h, judge)
        assert not checks and judge.asked[0] == ["unfinished", "claims_done"]
        assert h.session._history.outcome == "done" and h.session._history.checked
        assert ("done", CHECKED_LABEL) in _states(h.ev)
        await h.session.stop()

    live.run(main())


def test_live_a_skill_that_claims_success_without_reading_back_is_checked_and_not_done():
    async def main():
        h, judge = _live(skills=_registry(_skill("office.excel_chart_update", CLAIMS)))
        checks = []

        async def check(args):
            checks.append(args)
            return {"answer": "no", "why": "The chart has not moved."}

        h.session.tools.check = check
        await h.session.start()
        await live.say_line(h, "Move the chart down")
        out = await _call_skill(h, "s1", "office.excel_chart_update", {})
        assert out["ok"] and "unconfirmed" in out["data"]  # the model is told it was not read back
        await _claim_done(h, judge)
        assert len(checks) == 1 and len(live._not_done(h)) == 1
        assert h.session._history.outcome != "done"
        await h.session.stop()

    live.run(main())


def test_live_practice_acts_change_nothing_and_stay_done():
    async def main():
        h = live.make(mode="dry-run")

        async def call(name, args):
            return {"ok": True, "status": "practice"}

        h.session.tools.call = call
        await h.session.start()
        await live.say_line(h, "Sort my desktop")
        await live.call_tool(h, "act", call_id="a1")
        assert h.session._history.outcome == "done" and not h.session._history.checked
        await h.session.stop()

    live.run(main())


def test_live_with_no_judge_an_unchecked_change_is_recorded_unconfirmed():
    async def main():
        h = live.make()
        h.deps.decider = lambda: None
        h.session._chat_decider = lambda: None

        async def call(name, args):
            return {"ok": True, "status": "done"}

        h.session.tools.call = call
        await h.session.start()
        await live.say_line(h, "Sort my desktop")
        await live.call_tool(h, "act", call_id="a1")
        h.backend.push(LiveEvent("transcript_out", text="Done!", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.sleep(0.2)
        assert h.session._history.outcome == "unconfirmed"
        await h.session.stop()

    live.run(main())


def test_live_a_delegated_job_that_could_not_be_confirmed_is_told_so():
    from voxling.brain.loop import Outcome

    async def main():
        h = live.make()
        await h.session.start()
        h.brain.outcome = Outcome("done", "Sorted. I could not confirm that it worked.", ended="unconfirmed")
        notes = []
        h.session.note = notes.append
        tools = h.session.tools
        tools.h.deps.brain.run = _returns(h.brain.outcome)
        await tools._job("sort the desktop")
        assert h.session._history.outcome == "unconfirmed"
        assert "nothing could confirm" in notes[-1] and "never say it is done" in notes[-1]
        tools.h.deps.brain.run = _returns(Outcome("done", "Sorted.", checked=True))
        await tools._job("sort the desktop")
        assert h.session._history.outcome == "done" and h.session._history.checked
        await h.session.stop()

    live.run(main())


def _returns(outcome):
    async def run(*a, **k):
        return outcome

    return run


# --------------------------------------------------------------------------- the four reported cases


def test_probe_the_four_reported_cases_never_end_done():
    """Stand-ins for what users reported: Voxling said "done" while nothing changed.

    1. an Excel chart that didn't move: the chart skill's read-back sees the same position;
    2. a YouTube video that didn't seek: the act lines ran, the player still shows 0:00;
    3. a desktop that wasn't sorted: the icons did not move into order;
    4. a Paint drawing of two lines: two of the six shapes asked for were drawn.
    Each one, typed and in a conversation, must not end "done"; the time the contract adds is reported."""
    from voxling.skills import files as F

    timings: dict[str, float] = {}

    # 1. Excel chart: typed, through the runner and the loop.
    t0 = time.perf_counter()
    brain, ev, planner, checker = _typed(
        [["do office.excel_chart_update {}"], ['done "Moved the chart."']],
        _registry(_skill("office.excel_chart_update", NOTHING_CHANGED)), verify="no: the chart has not moved")
    out = typed.run(brain.run("move the chart down a bit", "background"))
    timings["excel chart"] = time.perf_counter() - t0
    assert out.history_state() != "done"

    # 3. Desktop: the real files.sort_desktop with a sorter whose icons did not move.
    old = F.DESKTOP_SORTER
    F.DESKTOP_SORTER = lambda by, descending: {"items": 12, "moved": 0, "arranged": False}
    try:
        runner = SkillRunner(typed.Settings())
        sort = asyncio.run(runner.call("files.sort_desktop", {"by": "name"}, mode="background"))
    finally:
        F.DESKTOP_SORTER = old
    assert sort["ok"] is False

    # 4. Paint: a drawing skill that drew two of six shapes and says so in its read-back.
    two_lines = SkillResult(True, "Drew the house in Paint.", {"path": "house.png"}, verified=False,
                            seen="drew 2 of 6 shapes (2 lines)")
    runner = SkillRunner(typed.Settings(), registry=_registry(_skill("draw.picture", two_lines)))
    drawn = asyncio.run(runner.call("draw.picture", {}, mode="background"))
    assert drawn["ok"] is False and "2 of 6" in drawn["summary"]

    # 2. YouTube, in a conversation: web.video_time gives act lines; the model runs them and says "done";
    # the quick check sees the player still at 0:00.
    async def youtube():
        h, judge = _live()
        checks = []

        async def call(name, args):
            if name == "skill":
                return {"ok": True, "status": "done", "skill": "web.video_time", "summary": "Not moved yet.",
                        "data": {"lines": ["press ctrl+l"]}}
            return {"ok": True, "status": "done"}

        async def check(args):
            checks.append(args)
            return {"answer": "no", "why": "The player shows 0:00."}

        h.session.tools.call, h.session.tools.check = call, check
        await h.session.start()
        await live.say_line(h, "Jump to minute 10")
        started = time.perf_counter()
        await _call_skill(h, "s1", "web.video_time", {"at": "10:00"})
        await live.call_tool(h, "act", call_id="a1")
        await _claim_done(h, judge, "Done, it's at minute ten.")
        timings["youtube (fake check)"] = time.perf_counter() - started
        assert len(checks) == 1 and len(live._not_done(h)) == 1
        assert h.session._history.outcome != "done"
        await h.session.stop()

    live.run(youtube())
    print("contract probe timings (fakes): " + ", ".join(f"{k} {v:.2f} s" for k, v in timings.items()))
