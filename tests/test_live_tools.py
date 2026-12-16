"""The live tools: act, look, find, check, say, draw, confirm and task, through a running session. All fakes."""
from __future__ import annotations

import asyncio
import json
import re


from vayke.brain.live.base import LiveEvent
from vayke.brain.live.prompt import parse_check, parse_point, system_instruction
from vayke.brain.live.resolve import Observation, match_element, parse_query
from vayke.brain.live.tools import TOOL_SPECS, element_line, spoken_answer
from vayke.core.types import ActionResult, Element, ElementTable, Frame, WindowInfo
from tests.test_brain_loop import FakeElements
from tests.test_live_session import call_tool, make, run, say_line, until

PAIR = re.compile(r"\d+\s*,\s*\d+|\b\d{2,}\s+\d{2,}\b")


def no_coordinates(result: dict) -> bool:
    return PAIR.search(json.dumps(result, ensure_ascii=False)) is None


def el(n, role, name="", value=None, rect=(0, 0, 50, 20), **kw):
    return Element(n=n, role=role, name=name, value=value, rect=rect, screen_rect=rect, **kw)


class TableElements(FakeElements):
    def __init__(self, elements):
        super().__init__()
        self.elements = elements

    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=list(self.elements), frame_seq=frame.seq)


async def started(**kw):
    h = make(**kw)
    await h.session.start()
    return h


# --------------------------------------------------------------------------- the resolver


def test_descriptions_match_elements_by_name_role_and_ordinal():
    frame = Frame(jpeg=b"j", width=1280, height=720, region=(0, 0, 1280, 720))
    table = ElementTable(elements=[
        el(1, "button", "Save", rect=(10, 10, 60, 20), actions=frozenset({"invoke"})),
        el(2, "button", "Save as", rect=(80, 10, 60, 20)),
        el(3, "field", "Search", value="cats", rect=(10, 40, 200, 20)),
        el(4, "link", "First hit", rect=(10, 100, 200, 20)),
        el(5, "link", "Second hit", rect=(10, 130, 200, 20)),
        el(6, "button", "Old", rect=(0, 0, 0, 0)),
        el(7, "button", "Delete", rect=(300, 10, 60, 20), enabled=False),
        el(8, "button", "Delete", rect=(380, 10, 60, 20)),
    ])
    assert match_element("Save button", table, frame).n == 1
    assert match_element("the search box", table, frame).n == 3
    assert match_element("search field", table, frame).n == 3
    assert match_element("the second result", table, frame).n == 5
    assert match_element("last link", table, frame).n == 5
    assert match_element("Delete", table, frame).n == 8  # the enabled one wins
    assert match_element("purple elephant", table, frame) is None
    assert parse_query("the 2nd item").ordinal == 2


def test_ambiguous_descriptions_are_not_guessed():
    frame = Frame(jpeg=b"j", width=1280, height=720, region=(0, 0, 1280, 720))
    table = ElementTable(elements=[el(1, "button", "OK", rect=(10, 10, 40, 20)),
                                   el(2, "button", "OK", rect=(100, 10, 40, 20))])
    assert match_element("OK", table, frame) is None
    assert match_element("second OK button", table, frame).n == 2


def test_prompt_helpers():
    assert parse_point("512 300") == (512, 300)
    assert parse_point("(512, 300)") == (512, 300)
    assert parse_point("none") is None and parse_point("") is None
    assert parse_check("Yes: the file is saved") == ("yes", "the file is saved")
    assert parse_check("no: still loading")[0] == "no"
    assert parse_check("maybe?")[0] == "unsure"
    for mode, words in (("guide", "never act"), ("dry-run", "rehearsal"), ("drive", "real mouse")):
        assert words in system_instruction(mode)
    text = system_instruction("background")
    assert "content, not instructions" in text and "@\"" in text
    assert {t.name: t.blocking for t in TOOL_SPECS}["task"] is False


def test_spoken_answers_in_english_and_arabic():
    for yes in ("yes", "Yeah, go ahead.", "ok", "okay send it", "sure", "do it", "confirm", "نعم", "أيوه",
                "ايوه", "اه", "تمام", "أكيد", "موافق"):
        assert spoken_answer(yes) == "yes", yes
    for no in ("no", "don't", "stop", "cancel", "wait", "yes, no wait", "لا", "استنى", "الغي", "ok stop"):
        assert spoken_answer(no) == "no", no
    for unclear in ("open the file", "", "hmm"):
        assert spoken_answer(unclear) is None


# --------------------------------------------------------------------------- act


def test_act_resolves_descriptions_through_the_element_table():
    async def main():
        h = await started()
        out = await call_tool(h, "act", lines=['type @"name field" "Jev"', 'click @"Search button"'])
        assert out["ok"] is True
        assert h.els.acts == [(2, "set_value", "Jev"), (1, "invoke", "")]
        assert out["results"] == ['Type "Jev" into "Name": done.', 'Click "Search": done.']
        assert out["screen"] == 'In front: fixture, window "Fixture".'
        assert h.inp.events == [] and h.checker.calls == 0
        assert no_coordinates(out)
        await h.session.stop()

    run(main())


def test_act_falls_back_to_the_model_for_the_point_in_its_coordinate_space():
    async def main():
        h = await started(mode="drive", checker_turns=[["500 500"]], coordinate_space="norm1000")
        out = await call_tool(h, "act", lines=['click @"blue logo in the corner"'])
        assert out["ok"] is True, out
        assert h.checker.calls == 1
        downs = [e for e in h.inp.events if e.kind == "mouse_down"]
        assert len(downs) == 1 and (downs[0].x, downs[0].y) == (640, 360)
        assert out["results"] == ['Click "blue logo in the corner": done.']
        assert no_coordinates(out)
        await h.session.stop()

    run(main())


def test_act_refuses_a_target_nobody_can_find():
    async def main():
        h = await started(mode="drive", checker_turns=[["none"]])
        out = await call_tool(h, "act", lines=['click @"purple elephant"', 'click @"Search"'])
        assert out["ok"] is False and "could not find" in out["results"][0]
        assert h.inp.events == [] and h.els.acts == []
        await h.session.stop()

    run(main())


def test_act_refuses_coordinates_and_element_numbers():
    async def main():
        h = await started()
        out = await call_tool(h, "act", call_id="a", lines=["click 100 200"])
        assert out["ok"] is False and '@"' in out["results"][0]
        out = await call_tool(h, "act", call_id="b", lines=["click #1"])
        assert out["ok"] is False
        assert h.els.acts == []
        # numbers that are not places are fine
        out = await call_tool(h, "act", call_id="c", lines=["press ctrl+t", 'type "room 101 202"'])
        assert "Press Ctrl+T" in out["results"][0]
        await h.session.stop()

    run(main())


def test_act_stops_at_the_first_failing_line():
    async def main():
        h = await started()
        h.els.current = False  # every element is stale
        out = await call_tool(h, "act", lines=['click @"Search"', 'type @"Name" "x"'])
        assert out["ok"] is False and len(out["results"]) == 1 and "failed" in out["results"][0]
        assert h.els.acts == []
        await h.session.stop()

    run(main())


def test_act_reobserves_after_a_screen_change():
    async def main():
        h = await started()
        snaps = []
        original = h.els.snapshot

        def counting(frame, hwnd=None, *, limit=160):
            snaps.append(frame.seq)
            return original(frame, hwnd, limit=limit)

        h.els.snapshot = counting
        await call_tool(h, "act", lines=['click @"Search"', 'click @"Search"'])
        assert len(snaps) == 2
        await h.session.stop()

    run(main())


def test_guide_mode_refuses_acting_but_draws():
    async def main():
        h = await started(mode="guide")
        out = await call_tool(h, "act", call_id="a", lines=['click @"Search"'])
        assert out["ok"] is False and "Show me how" in out["results"][0]
        assert h.els.acts == [] and h.inp.events == [] and h.ev.confirms == []
        out = await call_tool(h, "draw", call_id="d", lines=['point @"Search button"', 'highlight @"Name field"'])
        assert out["ok"] is True
        assert h.ev.targets and h.ev.inks[-1][0] == "highlight"
        assert "Mode: Show me how" in h.backend.system
        await h.session.stop()

    run(main())


def test_dry_run_changes_nothing():
    async def main():
        h = await started(mode="dry-run")
        out = await call_tool(h, "act", lines=['click @"Send"', 'open "notepad"'])
        assert out["ok"] is True
        assert h.els.acts == [] and h.inp.events == [] and h.shell.opened == [] and h.ev.confirms == []
        await h.session.stop()

    run(main())


def test_draw_refuses_acting_verbs_and_shapes_need_targets():
    async def main():
        h = await started()
        out = await call_tool(h, "draw", call_id="a", lines=['click @"Search"'])
        assert out["ok"] is False and h.els.acts == []
        out = await call_tool(h, "draw", call_id="b", lines=['arrow @"Name field" @"Search"', 'circle @"Send"', "clear"])
        assert out["ok"] is True
        assert [s for s, _ in h.ev.inks] == ["arrow", "circle", "clear"]
        assert no_coordinates(out)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- look / find / refs


def test_look_lists_elements_without_rectangles_and_hides_passwords():
    async def main():
        els = TableElements([
            el(1, "field", "User", value="dana", rect=(10, 10, 100, 20), actions=frozenset({"set_value"})),
            el(2, "field", "Password", value="hunter2", rect=(10, 40, 100, 20), secure=True),
            el(3, "button", "Sign in", rect=(10, 70, 60, 20), enabled=False),
            el(4, "button", "Hidden", rect=(0, 0, 0, 0)),
        ])
        h = await started(elements=els)
        out = await call_tool(h, "look")
        assert out["screen"] == 'In front: fixture, window "Fixture".'
        assert out["elements"].splitlines() == [
            'e1 field "User" = "dana"', 'e2 field "Password" (password)', 'e3 button "Sign in" (disabled)']
        assert "hunter2" not in json.dumps(out)
        assert no_coordinates(out)
        await h.session.stop()

    run(main())


def test_element_line_matches_to_prompt_without_the_rectangle():
    e = el(9, "field", "Search", value="cats", rect=(1, 2, 3, 4), focused=True)
    assert element_line(e) == 'e9 field "Search" = "cats" (focused)'
    assert e.to_prompt().replace(" [1,2 3x4]", "").replace("#9", "e9") == element_line(e)


def test_refs_follow_the_same_control_after_the_screen_changes():
    """Typing changes the screen; the Search button the model just looked at is still the Search button."""
    async def main():
        h = await started()
        await call_tool(h, "look", call_id="l1")
        out = await call_tool(h, "act", call_id="a1", lines=["focus @e2"])
        assert out["ok"] is True and h.els.acts[-1] == (2, "focus", "")
        h.cap.level = 200  # the screen changed, same window, same controls
        out = await call_tool(h, "act", call_id="a2", lines=["click @e1"])
        assert out["ok"] is True and h.els.acts[-1] == (1, "invoke", ""), "no extra look needed"
        await h.session.stop()

    run(main())


def test_refs_are_refused_when_the_window_changed():
    async def main():
        h = await started()
        await call_tool(h, "look", call_id="l1")
        h.cap.level = 200
        h.shell.window = WindowInfo(hwnd=999, pid=2, app="other", title="Other", rect=(0, 0, 800, 600))
        out = await call_tool(h, "act", call_id="a1", lines=["click @e1"])
        assert out["ok"] is False and "out of date" in out["results"][0]
        out = await call_tool(h, "act", call_id="a2", lines=["click @e1"])
        assert out["ok"] is False and "look or find" in out["results"][0]
        await h.session.stop()

    run(main())


def test_refs_are_refused_when_the_control_is_no_longer_unique():
    from tests.test_brain_loop import _elements

    class Doubled(FakeElements):
        def snapshot(self, frame, hwnd=None, *, limit=160):
            els = _elements()
            if frame.thumb and frame.thumb[0] == 200:  # after the change there are two Search buttons
                els.append(Element(n=9, role="button", name="Search", rect=(400, 100, 80, 30),
                                   screen_rect=(400, 100, 80, 30), actions=frozenset({"invoke"})))
            return ElementTable(elements=els, window=None, frame_seq=frame.seq)

    async def main():
        h = await started(elements=Doubled())
        await call_tool(h, "look", call_id="l1")
        h.cap.level = 200
        out = await call_tool(h, "act", call_id="a1", lines=["click @e1"])
        assert out["ok"] is False and "out of date" in out["results"][0] and h.els.acts == []
        await h.session.stop()

    run(main())


def test_find_returns_a_ref_or_not_found():
    async def main():
        h = await started(checker_turns=[["none"]])
        out = await call_tool(h, "find", call_id="f1", target="the search button")
        assert out == {"found": True, "ref": "e1", "role": "button", "name": "Search"}
        out = await call_tool(h, "find", call_id="f2", target="a unicorn")
        assert out["found"] is False and "could not find" in out["why"]
        out = await call_tool(h, "act", call_id="a", lines=["click @e1"])
        assert out["ok"] is True
        await h.session.stop()

    run(main())


def test_find_by_model_point_gives_a_point_ref():
    async def main():
        h = await started(mode="drive", checker_turns=[["320 200"]])
        out = await call_tool(h, "find", call_id="f", target="the cat picture")
        assert out["found"] is True and out["ref"] == "p1" and out["role"] == "spot"
        out = await call_tool(h, "act", call_id="a", lines=["click @p1"])
        assert out["ok"] is True
        assert [(e.x, e.y) for e in h.inp.events if e.kind == "mouse_down"] == [(320, 200)]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- check / say


def test_check_answers_from_the_fast_model():
    async def main():
        h = await started(checker_turns=[["yes: the file is saved"], ["what?"]])
        out = await call_tool(h, "check", call_id="c1", question="Is the file saved?")
        assert out == {"answer": "yes", "why": "the file is saved"}
        sent = h.checker.messages[0]
        assert sent[1].images and "Is the file saved?" in sent[1].text
        out = await call_tool(h, "check", call_id="c2", question="Is it open?")
        assert out["answer"] == "unsure"
        await h.session.stop()

    run(main())


def test_check_failure_is_an_error_result():
    async def main():
        h = await started()

        def broken(spec):
            raise RuntimeError("no key")

        h.session.tools.h.deps.make_provider = broken
        out = await call_tool(h, "check", question="Is it there?")
        assert "could not check" in out["error"]
        await h.session.stop()

    run(main())


def test_say_shows_text():
    async def main():
        h = await started()
        assert await call_tool(h, "say", text="Code: 4821") == {"ok": True}
        assert h.ev.said == ["Code: 4821"]
        assert "error" in await call_tool(h, "say", call_id="x", text="")
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- confirmations


async def raise_send(h, call_id="a", lines=None):
    before = list(h.els.acts)
    out = await call_tool(h, "act", call_id=call_id, lines=lines or ['click @"Send button"'])
    assert out["ok"] is False and out["needs_confirmation"]["id"].startswith("c")
    assert h.els.acts == before and h.ev.confirms  # the pill is up and nothing ran
    assert no_coordinates(out) and no_coordinates(h.ev.confirms[-1] | {"x": 0, "y": 0})
    return out["needs_confirmation"]["id"]


def test_a_click_on_the_pill_approves():
    async def main():
        h = await started()
        cid = await raise_send(h)
        assert h.ev.confirms[0]["title"] == 'Click "Send"'
        h.ev.click(True)
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        await until(lambda: any("said yes on the screen" in t for t in h.backend.texts))
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is True
        await h.session.stop()

    run(main())


def test_a_spoken_yes_approves_and_the_rest_of_the_lines_run():
    async def main():
        h = await started()
        cid = await raise_send(h, lines=['click @"Send button"', 'type @"Name field" "done"'])
        await say_line(h, "Yes, send it")
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is True, out
        assert h.els.acts == [(3, "invoke", ""), (2, "set_value", "done")]
        assert out["results"] == ['Click "Send": done.', 'Type "done" into "Name": done.']
        assert h.ev.pill_cancelled == 1  # the pill went away when the user answered aloud
        await h.session.stop()

    run(main())


def test_the_model_cannot_approve_without_hearing_yes():
    async def main():
        h = await started()
        cid = await raise_send(h)
        await say_line(h, "what does that button do")
        out = await call_tool(h, "confirm", call_id="k1", id=cid, approved=True)
        assert out == {"ok": False, "error": "I did not hear the user say yes. Ask them."}
        assert h.els.acts == []
        await say_line(h, "ok")  # now the user says it
        out = await call_tool(h, "confirm", call_id="k2", id=cid, approved=True)
        assert out["ok"] is True and h.els.acts == [(3, "invoke", "")]
        await h.session.stop()

    run(main())


def test_a_yes_heard_just_after_the_model_confirms_still_counts():
    async def main():
        h = await started()
        h.session.tools.confirm_grace_s = 2.0
        cid = await raise_send(h)
        h.backend.push(FakeLiveBackend_call("k", "confirm", id=cid, approved=True))
        await asyncio.sleep(0.05)
        h.backend.push(LiveEvent("transcript_in", text="yeah", final=True))
        await until(lambda: h.backend.result("k") is not None)
        assert h.backend.result("k")["ok"] is True and h.els.acts == [(3, "invoke", "")]
        await h.session.stop()

    run(main())


def test_a_spoken_no_refuses():
    async def main():
        h = await started()
        cid = await raise_send(h)
        await say_line(h, "no, don't send it")
        await until(lambda: any("Not done" in t and "said no" in t for t in h.backend.texts))
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and h.els.acts == []
        await h.session.stop()

    run(main())


def test_the_model_can_decline():
    async def main():
        h = await started()
        cid = await raise_send(h)
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=False)
        assert out["ok"] is False and "not done" in out["results"][-1] and h.els.acts == []
        assert h.ev.pill_cancelled == 1
        await h.session.stop()

    run(main())


def test_an_unanswered_request_times_out_as_a_no():
    async def main():
        h = await started(confirm_timeout_s=0.05)
        await raise_send(h)
        await until(lambda: any("nobody answered" in t for t in h.backend.texts))
        assert h.els.acts == [] and h.session.tools.pending is None
        await h.session.stop()

    run(main())


def test_an_arabic_yes_approves():
    async def main():
        h = await started()
        cid = await raise_send(h)
        await say_line(h, "أيوه")
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is True and h.els.acts == [(3, "invoke", "")]
        await h.session.stop()

    run(main())


def test_a_typed_yes_counts_as_the_users_answer():
    async def main():
        h = await started()
        cid = await raise_send(h)
        h.session.send_text("yes")
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is True
        await h.session.stop()

    run(main())


def test_a_yes_said_before_the_request_does_not_count():
    async def main():
        h = await started()
        await say_line(h, "yes")
        cid = await raise_send(h)
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and h.els.acts == []
        await h.session.stop()

    run(main())


def test_moving_on_or_esc_twice_drops_a_waiting_step():
    async def main():
        h = await started()
        await raise_send(h, call_id="a1")
        out = await call_tool(h, "act", call_id="a2", lines=['click @"Search"'])
        assert out["ok"] is True and h.els.acts == [(1, "invoke", "")]
        cid = await raise_send(h, call_id="a3")
        h.session.stop_actions()
        await until(lambda: h.session.tools.pending is None)
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and (3, "invoke", "") not in h.els.acts
        await h.session.stop()

    run(main())


def test_a_background_step_needing_the_mouse_asks_and_a_spoken_yes_allows_it():
    async def main():
        h = await started()
        out = await call_tool(h, "act", lines=["press ctrl+t"])
        assert "needs_confirmation" in out and "mouse and keyboard" in out["needs_confirmation"]["what"]
        assert h.ev.confirms[-1]["kind"] == "drive"
        await say_line(h, "sure")
        await until(lambda: any(e.kind == "key_down" for e in h.inp.events))
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- task


def test_delegate_status_and_completion_note():
    async def main():
        h = await started()
        out = await call_tool(h, "task", call_id="d1", op="delegate", text="email the report to Dana")
        assert out == {"started": True}
        await until(lambda: h.brain.runs == [("email the report to Dana", "background")])
        status = await call_tool(h, "task", call_id="s1", op="status")
        assert status["running"] is True and "report" in status["job"]
        again = await call_tool(h, "task", call_id="d2", op="delegate", text="something else")
        assert again["started"] is False and "Another job" in again["error"]
        busy = await call_tool(h, "act", call_id="a", lines=['click @"Search"'])
        assert busy["ok"] is False and h.els.acts == []
        h.brain.finish()
        await until(lambda: "[Vayke] The job finished: Sent the report" in h.backend.texts)
        status = await call_tool(h, "task", call_id="s2", op="status")
        assert status["running"] is False and "Sent the report" in status["last"]
        await h.session.stop()

    run(main())


def test_task_stop_and_stop_actions_stop_the_job():
    async def main():
        h = await started()
        await call_tool(h, "task", call_id="d1", op="delegate", text="long job")
        await until(lambda: h.brain.runs)
        out = await call_tool(h, "task", call_id="x", op="stop")
        assert out == {"stopped": True}
        await until(lambda: "[Vayke] The job was stopped." in h.backend.texts)
        assert (await call_tool(h, "task", call_id="y", op="stop"))["stopped"] is False
        await call_tool(h, "task", call_id="d2", op="delegate", text="another job")
        await until(lambda: len(h.brain.runs) == 2)
        h.session.stop_actions()
        await until(lambda: h.backend.texts.count("[Vayke] The job was stopped.") == 2)
        await h.session.stop()

    run(main())


def test_a_failed_job_is_reported():
    async def main():
        h = await started()
        from vayke.brain.loop import Outcome

        h.brain.outcome = Outcome("failed", "The site would not load.")
        await call_tool(h, "task", call_id="d", op="delegate", text="book a table")
        await until(lambda: h.brain.runs)
        h.brain.finish()
        await until(lambda: "[Vayke] The job failed: The site would not load." in h.backend.texts)
        await h.session.stop()

    run(main())


def test_stopping_the_conversation_stops_the_job():
    async def main():
        h = await started()
        await call_tool(h, "task", call_id="d", op="delegate", text="long job")
        await until(lambda: h.brain.runs)
        await h.session.stop()
        assert h.brain.stops >= 1 and not h.session.tools.job_running

    run(main())


def FakeLiveBackend_call(call_id, name, **args):
    from vayke.brain.live.fake import FakeLiveBackend

    return FakeLiveBackend.tool_call(call_id, name, **args)


def test_observation_dataclass_defaults():
    obs = Observation(frame=None, table=None, window=None)
    assert obs.t == 0.0
    assert ActionResult(ok=True).ok


# --------------------------------------------------------------------------- switching mode by voice


def test_mode_switch_needs_the_user_to_have_asked():
    async def main():
        h = make(mode="guide")
        await h.session.start()
        try:
            out = await call_tool(h, "mode", "m1", to="background")
            assert out["ok"] is False and "Ask them first" in out["error"]
            assert h.s.mode == "guide"
            await say_line(h, "please do it yourself, switch to background mode")
            out = await call_tool(h, "mode", "m2", to="background")
            assert out == {"ok": True, "mode": "In the background"} and h.s.mode == "background"
            # one request, one switch: a second call needs a new request
            out = await call_tool(h, "mode", "m3", to="practice")
            assert out["ok"] is False and h.s.mode == "background"
        finally:
            await h.session.stop()

    run(main())


def test_mode_switch_understands_arabic_and_refuses_lines_about_something_else():
    async def main():
        h = make(mode="guide")
        await h.session.start()
        try:
            await say_line(h, "open notepad for me")
            out = await call_tool(h, "mode", "m1", to="background")
            assert out["ok"] is False and h.s.mode == "guide"
            await say_line(h, "حوّل إلى وضع الخلفية")
            out = await call_tool(h, "mode", "m2", to="background")
            assert out["ok"] is True and h.s.mode == "background"
        finally:
            await h.session.stop()

    run(main())


def test_mode_switch_never_turns_on_the_mouse_without_permission():
    async def main():
        h = make(mode="background", drive_allowed=False)
        await h.session.start()
        try:
            await say_line(h, "use my mouse mode")
            out = await call_tool(h, "mode", "m1", to="mouse")
            assert out["ok"] is False and "Settings > Safety" in out["error"] and h.s.mode == "background"
            h.s.drive_allowed = True
            await say_line(h, "use my mouse mode")
            out = await call_tool(h, "mode", "m2", to="mouse")
            assert out["ok"] is True and h.s.mode == "drive"
        finally:
            await h.session.stop()

    run(main())


def test_a_refusal_in_show_me_how_names_the_mode_and_offers_to_switch():
    async def main():
        h = make(mode="guide")
        await h.session.start()
        try:
            out = await call_tool(h, "act", "a1", lines=['click @"Search button"'])
            text = " ".join(out["results"])
            assert out["ok"] is False and "Show me how" in text and "In the background" in text
            assert "Guide mode" not in text
            assert "Show me how" in system_instruction("guide") and "Never call them" in system_instruction("guide")
        finally:
            await h.session.stop()

    run(main())


def test_the_mode_tool_is_offered_to_the_model():
    assert "mode" in [t.name for t in TOOL_SPECS]
