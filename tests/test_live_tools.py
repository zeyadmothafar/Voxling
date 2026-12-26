"""The live tools: act, look, find, check, say, draw, confirm and task, through a running session. All fakes."""
from __future__ import annotations

import asyncio
import json
import re


from voxling.brain.live.base import LiveEvent
from voxling.brain.live.prompt import parse_check, parse_point, system_instruction
from voxling.brain.live.resolve import Observation, match_element, parse_query
from voxling.brain.live.tools import NOT_HEARD_YES, TOOL_SPECS, element_line, spoken_answer
from voxling.core.types import ActionResult, Element, ElementTable, Frame, WindowInfo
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
        assert out == {"answer": "yes", "why": "the file is saved", "seen": "controls, picture"}
        sent = h.checker.messages[0]
        assert sent[1].images and "Is the file saved?" in sent[1].text
        assert 'field "Name"' in sent[1].text, "the window's controls go with the question"
        out = await call_tool(h, "check", call_id="c2", question="Is it open?")
        assert out["answer"] == "unsure" and "Do not say it is done" in out["hint"]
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
        out.pop("answer_in", None)  # the user's language, named once their English is heard
        assert out == {"ok": False, "waiting": True, "error": NOT_HEARD_YES}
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
        h.session._speech_at = h.session._quiet_at = h.clock()  # heard to speak after the question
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
        await say_line(h, "never mind, search instead")  # the user moves on in their own words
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
        await until(lambda: "[Voxling] The job finished: Sent the report" in h.backend.texts)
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
        await until(lambda: "[Voxling] The job was stopped." in h.backend.texts)
        assert (await call_tool(h, "task", call_id="y", op="stop"))["stopped"] is False
        await call_tool(h, "task", call_id="d2", op="delegate", text="another job")
        await until(lambda: len(h.brain.runs) == 2)
        h.session.stop_actions()
        await until(lambda: h.backend.texts.count("[Voxling] The job was stopped.") == 2)
        await h.session.stop()

    run(main())


def test_a_failed_job_is_reported():
    async def main():
        h = await started()
        from voxling.brain.loop import Outcome

        h.brain.outcome = Outcome("failed", "The site would not load.")
        await call_tool(h, "task", call_id="d", op="delegate", text="book a table")
        await until(lambda: h.brain.runs)
        h.brain.finish()
        await until(lambda: "[Voxling] The job failed: The site would not load." in h.backend.texts)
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
    from voxling.brain.live.fake import FakeLiveBackend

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
            out.pop("answer_in", None)  # the user's language, named once their English is heard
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


# --------------------------------------------------------------------------- speed: paste, light observes, settle, logs


def test_a_table_goes_in_with_one_paste_line():
    async def main():
        h = await started(mode="drive")
        out = await call_tool(h, "act", lines=["press ctrl+home", r'paste "Name\tAge\nAda\t36"'])
        assert out["ok"] is True, out
        assert [e for e in h.inp.events if e.kind == "paste"] == [
            __import__("voxling.core.types", fromlist=["InputEvent"]).InputEvent("paste", text="Name\tAge\nAda\t36")]
        assert out["results"][1].startswith('Paste "Name Age Ada 36"')
        await h.session.stop()

    run(main())


def test_a_block_paste_in_the_background_asks_for_the_keyboard():
    async def main():
        h = await started()
        out = await call_tool(h, "act", lines=[r'paste "Name\tAge\nAda\t36"'])
        assert "needs_confirmation" in out and h.ev.confirms[-1]["kind"] == "drive"
        await say_line(h, "yes")
        await until(lambda: any(e.kind == "paste" for e in h.inp.events))
        await h.session.stop()

    run(main())


def test_paste_at_a_point_clicks_it_then_pastes():
    async def main():
        h = await started(mode="drive", checker_turns=[["500 300"]])
        out = await call_tool(h, "act", lines=[r'paste @"first empty cell of the sheet" "a\tb"'])
        assert out["ok"] is True, out
        assert [e.kind for e in h.inp.events if e.kind != "sleep"][-1] == "paste"
        assert out["results"] == ['Paste "a b" into "first empty cell of the sheet": done.']
        await h.session.stop()

    run(main())


def test_lines_without_targets_skip_reading_the_controls():
    async def main():
        h = await started(mode="drive")
        snaps = []
        original = h.els.snapshot

        def counting(frame, hwnd=None, *, limit=160):
            snaps.append(frame.seq)
            return original(frame, hwnd, limit=limit)

        h.els.snapshot = counting
        out = await call_tool(h, "act", lines=["press ctrl+home", 'type "Ada"', "press tab", 'click @"Search"'])
        assert out["ok"] is True, out
        assert len(snaps) == 1  # only the line with a target needed the element table
        await h.session.stop()

    run(main())


def _small_grabs(h):
    grabs = []
    original = h.cap.grab

    def counting(display=None, *, max_edge=1280, quality=70):
        if max_edge == 320:
            grabs.append(max_edge)
        return original(display, max_edge=max_edge, quality=quality)

    h.cap.grab = counting
    return grabs


def test_settle_ends_after_one_still_sample_for_a_background_ui_automation_action():
    async def main():
        h = await started()
        grabs = _small_grabs(h)
        out = await call_tool(h, "act", call_id="a", lines=['click @"Search"'])
        assert out["ok"] is True and h.els.acts == [(1, "invoke", "")]
        assert len(grabs) == 2  # the first sample, then one still one
        h.session.tools.settings.mode = "drive"
        grabs.clear()
        out = await call_tool(h, "act", call_id="b", lines=['click @"Search"'])
        # "Use my mouse" presses a button through UI Automation too (the pointer stays with the user)
        assert out["ok"] is True and h.els.acts[-1] == (1, "invoke", "") and len(grabs) == 2
        grabs.clear()
        out = await call_tool(h, "act", call_id="c", lines=['click @"Search" right'])
        assert out["ok"] is True and len(grabs) == 3  # real input: two still samples in a row
        await h.session.stop()

    run(main())


def test_settle_after_open_waits_for_the_window_to_appear():
    async def main():
        h = await started()
        tools = h.session.tools
        frame = h.cap.grab(None)
        grabs = _small_grabs(h)
        seen = {"n": 0}
        original = h.cap.grab

        def appears_later(display=None, *, max_edge=1280, quality=70):
            seen["n"] += 1
            if seen["n"] == 4:
                h.cap.level = 99  # the new window shows up on the fourth sample
            return original(display, max_edge=max_edge, quality=quality)

        h.cap.grab = appears_later
        await tools.settle(frame, quick=True, opens=True)
        assert seen["n"] == 6  # three unchanged, the change, then two still samples
        await h.session.stop()

    run(main())


def test_each_tool_call_logs_one_line_without_screen_text(caplog):
    import logging

    caplog.set_level(logging.INFO, logger="voxling.live.tools")

    async def main():
        h = await started()
        await call_tool(h, "act", call_id="a", lines=['type @"name field" "Secret Jev"', 'click @"Search button"'])
        await call_tool(h, "act", call_id="b", lines=['click @"purple elephant"'])
        await call_tool(h, "look", call_id="c")
        await h.session.stop()

    run(main())
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("live tool")]
    assert lines[0].startswith("live tool act: 2 lines, ") and lines[0].endswith(", ok"), lines
    assert lines[1].startswith("live tool act: 1 lines, ") and lines[1].endswith("failed (not_found)"), lines
    assert lines[2].startswith("live tool look: ") and lines[2].endswith(", ok")
    for record in caplog.records:
        text = record.getMessage()
        assert "Jev" not in text and "elephant" not in text and "Fixture" not in text and "Search" not in text


def test_a_slow_tool_call_logs_where_the_time_went(caplog, monkeypatch):
    import logging

    from voxling.brain.live import tools as tools_module

    caplog.set_level(logging.INFO, logger="voxling.live.tools")
    monkeypatch.setattr(tools_module, "SLOW_CALL_S", 0.0)

    async def main():
        h = await started(mode="drive")
        await call_tool(h, "act", lines=['click @"Search"', "press enter"])
        await h.session.stop()

    run(main())
    slow = [r for r in caplog.records if r.levelno == logging.WARNING and "slow live tool act" in r.getMessage()]
    assert len(slow) == 1
    msg = slow[0].getMessage()
    for part in ("observe", "x2", "resolve", "execute", "settle", "model 0.00 s x0"):
        assert part in msg, msg


def test_pasting_has_its_own_progress_word():
    from voxling.brain.live.tools import _ing

    assert _ing('Paste "Name Age"') == 'Pasting "Name Age"'
    assert _ing("Paste") == "Pasting"


def test_the_live_instruction_teaches_fast_spreadsheet_filling_and_doing_jobs_itself():
    text = system_instruction("background")
    assert "paste" in text and "never fill cells one call" in text and "ctrl+home" in text
    assert 'paste "Name\\tAge\\nAda' in text
    assert "One plain step on a control you can name" in text and "really spans several apps" in text
    assert "even several steps" not in text and "jobs of several steps inside one window" in text  # the screen worker's
    assert "screen_job" in text and "Never use act's drag for these" in text
    assert "do not call look or check just to confirm" in text


def test_tab_between_cells_does_not_wait_for_the_screen_but_ctrl_tab_does():
    from voxling.brain.live.tools import _changes_screen
    from voxling.core.commands import parse_line

    assert not _changes_screen(parse_line("press tab")) and not _changes_screen(parse_line("press shift+tab"))
    assert _changes_screen(parse_line("press ctrl+tab")) and _changes_screen(parse_line("press enter"))
    assert not _changes_screen(parse_line('paste "a\\tb"'))


# --------------------------------------------------------------------------- the decision model: check and the resolver


class ChoiceDecider:
    """Answers yes/no with ``yes`` and choices with ``pick`` at ``confidence``; or raises ``fail``."""

    name = "fake:decider"
    last_ms = 0.0

    def __init__(self, yes=0.9, pick=None, confidence=0.9, fail=None):
        self.yes, self.pick, self.confidence, self.fail = yes, pick, confidence, fail
        self.asked = []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.asked.append((jpeg, context, questions))
        if self.fail is not None:
            raise self.fail
        out = {}
        for q in questions:
            if q.kind == "yes_no":
                out[q.key] = Answer("yes_no", yes=self.yes, confidence=max(self.yes, 1 - self.yes))
            else:
                out[q.key] = Answer("choice", choice=self.pick, confidence=self.confidence,
                                    probabilities={self.pick: self.confidence})
        return out


def test_check_takes_the_decision_model_alone_when_the_vision_model_fails():
    """Not sure enough for the decision model's own yes (0.90) or no (0.90): the vision model is asked; when it
    fails, a check during the work takes the decision model's looser answer, as before."""
    from voxling.core.types import ProviderError

    async def main():
        h = await started()

        def broken(spec):
            raise ProviderError("Google did not answer.")

        h.session.tools.h.deps.make_provider = broken
        for yes, answer, why in ((0.87, "yes", "Decision model, 87% sure."),
                                 (0.2, "no", "Decision model, 80% sure it is not."),
                                 (0.55, "unsure", "Decision model, not sure enough (55% yes).")):
            dec = ChoiceDecider(yes=yes)
            h.deps.decider = lambda dec=dec: dec
            out = await call_tool(h, "check", call_id=f"c{yes}", question="Is the file saved?")
            assert {k: out[k] for k in ("answer", "why", "confidence")} == {
                "answer": answer, "why": why, "confidence": round(max(yes, 1 - yes), 2)}
            assert out["seen"].endswith("(decision model)")
            jpeg, context, qs = dec.asked[0]
            assert jpeg and qs[0].kind == "yes_no" and qs[0].text == "Is the file saved?"
            assert 'In front: fixture, window "Fixture".' in context
            assert 'field "Name"' in context, "what was read exactly goes with it"
        await h.session.stop()

    run(main())


def test_check_asks_the_decision_model_first_and_the_vision_model_only_when_it_is_not_sure():
    from voxling.core.types import ProviderError

    async def main():
        h = await started(checker_turns=[["no: a dialog is open"], ["no: a dialog is open"]])
        dec = ChoiceDecider(yes=0.95)
        h.deps.decider = lambda: dec
        out = await call_tool(h, "check", question="Is the file saved?")
        assert out["answer"] == "yes" and out["seen"] == "controls, picture (decision model)", out
        assert len(dec.asked) == 1 and h.checker.calls == 0, "sure enough: no second opinion"
        dec.yes = 0.7
        out = await call_tool(h, "check", call_id="c1b", question="Is the file saved?")
        assert out["answer"] == "no" and out["why"] == "a dialog is open", out
        assert out["seen"] == "controls, picture (decision model, then vision model)" and h.checker.calls == 1
        h.deps.decider = lambda: (_ for _ in ()).throw(ProviderError("no key"))  # cannot even be made
        out = await call_tool(h, "check", call_id="c2", question="Is it saved?")
        assert out["answer"] in ("yes", "no", "unsure") and h.checker.calls == 2
        await h.session.stop()

    run(main())


TWO_OKS = [el(1, "button", "OK", rect=(10, 10, 40, 20), actions=frozenset({"invoke"})),
           el(2, "button", "OK", rect=(900, 600, 40, 20), actions=frozenset({"invoke"}))]


def test_the_resolver_lets_the_decision_model_choose_between_close_matches():
    async def main():
        h = await started(elements=TableElements(TWO_OKS), checker_turns=[["none"]])
        dec = ChoiceDecider(pick="e2", confidence=0.91)
        h.deps.decider = lambda: dec
        out = await call_tool(h, "act", lines=['click @"OK button"'])
        assert out["ok"] is True, out
        assert h.els.acts == [(2, "invoke", "")] and h.checker.calls == 0
        q = dec.asked[0][2][0]
        assert q.kind == "choice" and set(q.options) == {"e1", "e2", "other"}
        assert q.options["e1"] == 'button "OK", at the top left (2% across, 3% down)'
        assert q.options["e2"].endswith("at the bottom right (72% across, 85% down)")
        assert '"OK button"' in q.text and dec.asked[0][0]
        assert no_coordinates(out)
        await h.session.stop()

    run(main())


def test_the_resolver_ignores_an_unsure_or_none_of_these_answer():
    from voxling.core.types import ProviderError

    for dec in (ChoiceDecider(pick="e1", confidence=0.45), ChoiceDecider(pick="other", confidence=0.99),
                ChoiceDecider(fail=ProviderError("Cloudflare could not answer (error 500)."))):
        async def main(dec=dec):
            h = await started(mode="drive", elements=TableElements(TWO_OKS), checker_turns=[["500 300"]])
            h.deps.decider = lambda: dec
            out = await call_tool(h, "act", lines=['click @"OK button"'])
            assert out["ok"] is True, out
            assert len(dec.asked) == 1 and h.checker.calls == 1, "the point model decides instead"
            assert [(e.x, e.y) for e in h.inp.events if e.kind == "mouse_down"] == [(500, 300)]
            await h.session.stop()

        run(main())


def test_the_decision_model_is_not_asked_for_a_clear_winner_or_no_candidates():
    async def main():
        h = await started(checker_turns=[["none"]])
        dec = ChoiceDecider(pick="e1")
        h.deps.decider = lambda: dec
        out = await call_tool(h, "act", lines=['click @"Search button"'])
        assert out["ok"] is True and dec.asked == []
        out = await call_tool(h, "act", call_id="t2", lines=['click @"purple elephant"'])
        assert out["ok"] is False and dec.asked == [] and h.checker.calls == 1
        await h.session.stop()

    run(main())


def test_choice_options_never_carry_a_password():
    from voxling.brain.live.resolve import option_text, rank_elements

    frame = Frame(jpeg=b"j", width=1280, height=720, region=(0, 0, 1280, 720))
    table = ElementTable(elements=[el(1, "field", "Password", value="hunter2", secure=True, rect=(10, 10, 100, 20)),
                                   el(2, "field", "Password", value="hunter2", secure=True, rect=(10, 40, 100, 20))])
    winner, near = rank_elements("password field", table, frame)
    assert winner is None and [e.n for e in near] == [1, 2]
    assert all("hunter2" not in option_text(e, frame) for e in near)
    assert "(password field)" in option_text(near[0], frame)


def test_contact_form_first_and_last_names_and_email_to_have_literal_labels():
    table = ElementTable(elements=[
        el(1, "field", "Last name"), el(2, "field", "First name"),
        el(3, "field", "To"), el(4, "button", "Save as"), el(5, "button", "Save"),
    ])
    for target, n in [("First name field", 2), ("Last name", 1), ("To field", 3), ("Save button", 5)]:
        assert match_element(target, table, None).n == n


def test_semantic_edit_icon_uses_decision_instead_of_slow_coordinate_model():
    async def main():
        table = TableElements([el(1, "button", "Edit", actions=frozenset({"invoke"})),
                               el(2, "button", "More actions", actions=frozenset({"invoke"}))])
        h = await started(elements=table)
        dec = ChoiceDecider(pick="e1", confidence=0.98)
        h.deps.decider = lambda: dec
        out = await call_tool(h, "act", lines=['click @"pencil icon for modifying this appointment"'])
        assert out["ok"] and table.acts == [(1, "invoke", "")]
        assert len(dec.asked) == 1 and h.checker.calls == 0
        await h.session.stop()

    run(main())


def test_wait_for_inbox_compose_control_stops_at_first_match_without_a_model():
    async def main():
        els = TableElements([el(1, "button", "Loading")])
        h = await started(elements=els)
        sleeps = []

        async def progress(seconds):
            sleeps.append(seconds)
            els.elements = [el(2, "button", "Compose", actions=frozenset({"invoke"}))]

        h.session.sleep = progress
        result = await call_tool(h, "look", "load", wait_for="Compose")
        assert result["target"].startswith("e2 ") and len(sleeps) == 1 and sum(sleeps) < 0.2
        again = await call_tool(h, "look", "loaded", wait_for="Compose")
        assert again["target"] == result["target"] and len(sleeps) == 1
        assert not h.checker.calls
        await h.session.stop()

    run(main())


def test_switching_tabs_with_identical_thumbnails_refreshes_controls():
    async def main():
        els = TableElements([el(1, "button", "Archive")])
        h = await started(elements=els)
        first = await call_tool(h, "look", "first")
        assert "Archive" in first["elements"]
        els.elements = [el(1, "button", "Download")]
        h.shell.window = WindowInfo(hwnd=100, pid=1, app="fixture", title="New tab", rect=(0, 0, 800, 600))
        second = await call_tool(h, "look", "second")
        assert "Download" in second["elements"] and "Archive" not in second["elements"]
        await h.session.stop()

    run(main())


def test_resolving_one_live_control_does_not_revive_old_point_on_changed_page():
    async def main():
        h = await started(mode="drive", checker_turns=[["320 200"]])
        await call_tool(h, "look", "before")
        found = await call_tool(h, "find", "logo", target="purple elephant")
        assert found["ref"] == "p1"
        h.cap.level = 180
        assert (await call_tool(h, "find", "today", target="e1"))["found"]
        out = await call_tool(h, "act", "stale", lines=["click @p1"])
        assert not out["ok"] and not h.inp.events
        await h.session.stop()

    run(main())


def test_stuck_coordinate_provider_releases_the_action_without_clicking(monkeypatch):
    from voxling.brain.live import resolve

    async def main():
        h = await started(mode="drive")

        async def hang(*args):
            await asyncio.Event().wait()

        monkeypatch.setattr(resolve, "LOCATE_TIMEOUT_S", 0.02)
        monkeypatch.setattr(h.session.tools.resolver, "locate_target", hang)
        out = await call_tool(h, "act", "slow", lines=['click @"purple elephant"'])
        assert not out["ok"] and "fresh ref" in out["results"][0] and not h.inp.events
        assert "elements" in await call_tool(h, "look", "next")
        await h.session.stop()

    run(main())


def test_a_new_act_does_not_throw_away_a_question_the_user_has_not_answered():
    """Gemini acted again 4 s after Voxling asked for the mouse; the user's Allow was lost as 'Cancelled'."""
    async def main():
        h = await started()
        out = await call_tool(h, "act", call_id="a1", lines=["press ctrl+t"])
        assert "needs_confirmation" in out
        out = await call_tool(h, "act", call_id="a2", lines=["press ctrl+w"])
        assert out.get("waiting") and "Still waiting" in out["error"]
        assert h.session.tools.pending is not None and not h.session.tools.pending.decision.done(), "still open"
        await say_line(h, "sure")  # the user answers: the waiting step runs
        await until(lambda: any(e.kind == "key_down" for e in h.inp.events))
        await h.session.stop()

    run(main())


def test_a_new_act_after_the_user_spoke_moves_on():
    async def main():
        h = await started()
        out = await call_tool(h, "act", call_id="a1", lines=["press ctrl+t"])
        assert "needs_confirmation" in out
        await say_line(h, "actually open notepad instead")
        out = await call_tool(h, "act", call_id="a2", lines=['open "notepad"'])
        assert not out.get("waiting")
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- background skills


async def call_skill(h, call_id="t1", **args):
    """A ``skill`` tool call (``call_tool`` takes the tool's name as ``name``, which the skill tool also uses)."""
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill", args=args))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


def skilled(**kw):
    from tests.test_skills_runner import Calls, make_registry

    calls = Calls()
    return calls, started(skills=make_registry(calls), **kw)


def test_the_skill_tool_and_its_catalogue_are_offered_only_when_there_are_skills():
    async def main():
        calls, h = skilled()
        h = await h
        spec = {t.name: t for t in h.backend.tools}["skill"]
        props = spec.parameters["properties"]
        assert "files.echo" in props["name"]["enum"] and props["args"]["type"] == "string"
        assert spec.blocking is True and spec.parameters["required"] == ["name", "args"]
        text = h.backend.system
        assert "Background skills" in text and "files.remove(path): Move a file to the Recycle Bin." in text
        assert "Never use the Run dialog, Command Prompt or PowerShell windows" in text and "command skill" in text
        assert text.index("Background skills") < text.index("Mode: In the background")
        await h.session.stop()
        for kw in ({}, {"skills_enabled": False}):
            h = await (skilled(**kw)[1] if kw else started())
            assert "skill" not in {t.name for t in h.backend.tools} and "Background skills" not in h.backend.system
            await h.session.stop()

    run(main())


def test_a_safe_skill_runs_at_once_with_args_as_text_or_object():
    async def main():
        calls, h = skilled()
        h = await h
        out = await call_skill(h, name="files.echo", args='{"text": "hi"}')
        assert out.pop("rules").startswith("Rules for files")  # the first files result brings them (topics.py)
        assert out == {"ok": True, "summary": "Echoed 2 characters.", "data": {"n": 0}, "skill": "files.echo",
                       "risk": "safe", "status": "done"}
        out = await call_skill(h, call_id="t2", name="files.echo", args={"text": "abc", "n": 2})
        assert out["ok"] is True and calls.ran == [{"text": "hi"}, {"text": "abc", "n": 2}]
        out = await call_skill(h, call_id="t3", name="files.echo", args='{"text": 1}')
        assert out["ok"] is False and out["status"] == "invalid" and len(calls.ran) == 2
        out = await call_skill(h, call_id="t4", args="{}")
        assert "name must be" in out["error"]
        assert h.ev.confirms == [] and h.inp.events == []
        await h.session.stop()

    run(main())


def test_a_skill_called_by_its_own_name_still_runs_and_a_made_up_tool_is_explained():
    """Gemini sometimes calls "files.echo" (or "files_echo") as if it were a tool of its own."""
    async def main():
        calls, h = skilled()
        h = await h
        for call_id, name, args in (("d1", "files.echo", {"text": "hi"}),
                                    ("d2", "default_api:files_echo", {"args": '{"text": "abc"}'})):
            h.backend.push(LiveEvent("tool_call", call_id=call_id, name=name, args=args))
            await until(lambda: h.backend.result(call_id) is not None)
            out = h.backend.result(call_id)
            assert out["ok"] is True and out["skill"] == "files.echo"
        assert calls.ran == [{"text": "hi"}, {"text": "abc"}]
        h.backend.push(LiveEvent("tool_call", call_id="d3", name="open_presentation", args={}))
        await until(lambda: h.backend.result("d3") is not None)
        err = h.backend.result("d3")["error"]
        assert 'There is no tool called "open_presentation"' in err and 'name="files.open"' in err
        await h.session.stop()

    run(main())


async def raise_remove(h, call_id="s1"):
    out = await call_skill(h, call_id, name="files.remove", args='{"path": "Desktop\\\\old.txt"}')
    nc = out["needs_confirmation"]
    assert out["ok"] is False and out["skill"] == "files.remove"
    assert nc["what"] == "Move a file to the Recycle Bin" and nc["why"] == "This deletes a file."
    assert h.ev.confirms[-1]["kind"] == "delete" and h.ev.confirms[-1]["title"] == "Move a file to the Recycle Bin"
    return nc["id"]


def test_a_skill_that_wants_a_yes_runs_after_a_spoken_yes_heard_after_asking():
    async def main():
        calls, h = skilled()
        h = await h
        await say_line(h, "yes")  # a yes before the question does not count
        cid = await raise_remove(h)
        assert calls.ran == []
        out = await call_tool(h, "confirm", call_id="k1", id=cid, approved=True)
        assert out == {"ok": False, "waiting": True, "error": NOT_HEARD_YES} and calls.ran == []
        await say_line(h, "yes, go ahead")
        out = await call_tool(h, "confirm", call_id="k2", id=cid, approved=True)
        assert out["ok"] is True and out["summary"] == "Moved it to the Recycle Bin."
        assert calls.ran == [{"path": "Desktop\\old.txt"}] and h.ev.pill_cancelled == 1
        await h.session.stop()

    run(main())


def test_a_click_on_the_pill_runs_a_waiting_skill_and_the_model_is_told():
    async def main():
        calls, h = skilled()
        h = await h
        await raise_remove(h)
        h.ev.click(True)
        await until(lambda: calls.ran == [{"path": "Desktop\\old.txt"}])
        await until(lambda: any("said yes on the screen" in t and "Moved it to the Recycle Bin" in t
                                for t in h.backend.texts))
        await h.session.stop()

    run(main())


def test_a_skill_the_user_refuses_never_runs():
    async def main():
        calls, h = skilled()
        h = await h
        cid = await raise_remove(h)
        await say_line(h, "no, keep it")
        await until(lambda: any("Not done" in t and "said no" in t for t in h.backend.texts))
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and calls.ran == []
        cid = await raise_remove(h, call_id="s2")
        out = await call_tool(h, "confirm", call_id="k2", id=cid, approved=False)  # the model passes on a no
        assert out == {"ok": False, "skill": "files.remove", "error": "Not done, because the user did not agree."}
        assert calls.ran == []
        await h.session.stop()

    run(main())


def test_a_denied_skill_is_refused_without_asking():
    async def main():
        calls, h = skilled()
        h = await h
        out = await call_skill(h, name="system.format")
        assert out["ok"] is False and out["status"] == "denied" and out["error"] == "Voxling never formats a drive."
        assert h.ev.confirms == [] and h.session.tools.pending is None and calls.ran == []
        await h.session.stop()

    run(main())


def test_a_new_call_while_a_skill_question_is_open_waits_until_the_user_speaks():
    async def main():
        calls, h = skilled()
        h = await h
        await raise_remove(h)
        out = await call_skill(h, call_id="s2", name="files.echo", args='{"text": "x"}')
        assert out.get("waiting") and "Still waiting" in out["error"] and out["skill"] == "files.echo"
        out = await call_tool(h, "act", call_id="a1", lines=['click @"Search"'])
        assert out.get("waiting") and h.els.acts == []
        assert not h.session.tools.pending.decision.done() and calls.ran == []
        await say_line(h, "sure")
        await until(lambda: calls.ran == [{"path": "Desktop\\old.txt"}])
        out = await call_skill(h, call_id="s3", name="files.echo", args='{"text": "x"}')
        assert out["ok"] is True
        await h.session.stop()

    run(main())


def test_moving_on_esc_twice_or_no_answer_drops_a_waiting_skill():
    async def main():
        calls, h = skilled(confirm_timeout_s=30)
        h = await h
        await raise_remove(h, call_id="s1")
        await say_line(h, "actually, echo something instead")
        out = await call_skill(h, call_id="s2", name="files.echo", args='{"text": "x"}')
        assert out["ok"] is True and calls.ran == [{"text": "x"}]
        cid = await raise_remove(h, call_id="s3")
        h.session.stop_actions()
        await until(lambda: h.session.tools.pending is None)
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and calls.ran == [{"text": "x"}]
        await h.session.stop()

        calls, h = skilled(confirm_timeout_s=0.05)
        h = await h
        await raise_remove(h)
        await until(lambda: any("nobody answered" in t for t in h.backend.texts))
        assert calls.ran == [] and h.session.tools.pending is None
        await h.session.stop()

    run(main())


def test_skills_follow_practice_and_show_me_how():
    async def main():
        calls, h = skilled(mode="dry-run")
        h = await h
        out = await call_skill(h, name="files.remove", args='{"path": "a"}')
        assert out["ok"] is True and out["status"] == "practice" and h.ev.confirms == []
        await h.session.stop()
        calls2, h = skilled(mode="guide")
        h = await h
        out = await call_skill(h, name="files.echo", args='{"text": "x"}')
        assert out["ok"] is False and "Show me how" in out["summary"]
        assert calls.ran == [] and calls2.ran == []
        await h.session.stop()

    run(main())


def test_a_do_line_in_act_runs_the_skill_through_the_same_runner():
    async def main():
        calls, h = skilled()
        h = await h
        out = await call_tool(h, "act", lines=['do files.echo {"text": "z"}'])
        assert out["ok"] is True and calls.ran == [{"text": "z"}]
        await h.session.stop()

    run(main())


def test_a_skill_call_logs_its_name_but_never_its_arguments(caplog):
    async def main():
        calls, h = skilled()
        h = await h
        await call_skill(h, name="files.echo", args='{"text": "private words"}')
        await h.session.stop()

    import logging

    with caplog.at_level(logging.INFO):
        run(main())
    tool_lines = [r.getMessage() for r in caplog.records if r.name == "voxling.live.tools"]
    assert any(line.startswith("live tool skill: files.echo, ") and line.endswith("ok") for line in tool_lines)
    assert "private words" not in caplog.text and "Echoed" not in caplog.text


def test_questions_and_refusals_are_never_taken_as_yes():
    for line in ("Are you sure?", "ok?", "هل أنت متأكد؟", "I didn't approve that", "I won't allow it",
                 "decline", "abort", "not yet", "بلاش", "non", "nee"):
        assert spoken_answer(line) != "yes", line
    for yes in ("sí", "oui", "ja", "طيب", "d'accord"):
        assert spoken_answer(yes) == "yes", yes


def test_only_the_named_mode_counts_as_a_mode_request():
    from voxling.brain.live.tools import asks_for_mode

    for line in ("Open Google Drive", "Show me my inbox", "Move the mouse pointer away", "what's the mode of this data"):
        assert not asks_for_mode(line), line
    assert asks_for_mode("switch to background mode", "background")
    assert not asks_for_mode("switch to background mode", "drive")
    assert asks_for_mode("use my mouse please", "drive")
    assert asks_for_mode("let's practice first", "dry-run")
    assert asks_for_mode("show me how to do it", "guide")
    assert asks_for_mode("اشتغل في الخلفية", "background")


def test_moving_the_mouse_after_an_action_finished_is_not_taking_over():
    import asyncio as _a
    from types import SimpleNamespace

    from voxling.brain.live.tools import LiveTools

    t = LiveTools.__new__(LiveTools)
    t.cur_ctx = SimpleNamespace(posted_input=True)  # the paste that already ran
    t.h = SimpleNamespace(deps=SimpleNamespace(input_backend=SimpleNamespace(held=lambda: ((), ()))))
    loop = _a.new_event_loop()
    try:
        running = loop.create_future()
        t._running_cmd = running
        assert t.posted_input()  # while it runs, real input is taking over
        running.set_result(None)
        assert not t.posted_input()  # a check afterwards is not
        t._running_cmd = None
        assert not t.posted_input()
        t.h.deps.input_backend.held = lambda: (("shift",), ())
        assert t.posted_input()  # a key an earlier step left held still counts
    finally:
        loop.close()


# --------------------------------------------------------------------------- drags on Excel charts


def _charts(monkeypatch, answer):
    from voxling.skills import office
    asked = []

    async def chart_at(sx, sy, timeout=1.5):
        asked.append((sx, sy))
        return answer

    monkeypatch.setattr(office, "chart_at_point", chart_at)
    return asked


def _in_excel(h):
    w = h.shell.window
    h.shell.window = WindowInfo(hwnd=w.hwnd, pid=w.pid, app="excel", title="Book1 - Excel", rect=w.rect)


def test_a_drag_that_would_grab_an_excel_chart_is_sent_to_the_chart_skill(monkeypatch):
    asked = _charts(monkeypatch, {"chart": "Chart 1", "cells": "E2:L16", "sheet": "Sheet1"})

    async def main():
        h = await started(mode="drive")
        _in_excel(h)
        out = await call_tool(h, "act", lines=['drag @"name field" @"Search button"'])
        assert out["ok"] is False, out
        text = json.dumps(out)
        assert "office.excel_chart_update" in text and '\\"Chart 1\\"' in text and "E2:L16" in text
        assert "nothing was dragged" in text
        assert [e for e in h.inp.events if e.kind == "mouse_down"] == [] and h.els.acts == []
        assert len(asked) == 1  # Excel's hit test was asked where the drag starts
        await h.session.stop()

    run(main())


def test_a_drag_naming_a_chart_is_sent_to_the_skill_when_excel_cannot_say(monkeypatch):
    _charts(monkeypatch, None)

    async def main():
        h = await started(mode="drive", checker_turns=[["500 500"], ["700 500"]], coordinate_space="norm1000")
        _in_excel(h)
        out = await call_tool(h, "act", lines=['drag @"the sales chart" @"cell H2"'])
        assert out["ok"] is False, out
        assert "office.excel_chart_update" in json.dumps(out)
        assert [e for e in h.inp.events if e.kind == "mouse_down"] == []
        await h.session.stop()

    run(main())


def test_a_drag_of_a_chart_title_is_sent_to_the_title_place(monkeypatch):
    """The user's case: "move the chart title to the center of the chart". The example names title_position."""
    _charts(monkeypatch, {"chart": "Chart 1", "cells": "E2:L16", "sheet": "Sheet1"})

    async def main():
        h = await started(mode="drive", checker_turns=[["500 500"], ["700 500"]], coordinate_space="norm1000")
        _in_excel(h)
        out = await call_tool(h, "act", lines=['drag @"the chart title" @"the top middle of the chart"'])
        assert out["ok"] is False, out
        text = json.dumps(out)
        assert '\\"title_position\\": \\"center\\"' in text and "shift_columns\\\": 3" not in text
        assert [e for e in h.inp.events if e.kind == "mouse_down"] == []
        await h.session.stop()

    run(main())


def test_other_drags_still_run(monkeypatch):
    asked = _charts(monkeypatch, None)

    async def main():
        # In Excel, a drag that is not on a chart and names none runs as before.
        h = await started(mode="drive")
        _in_excel(h)
        out = await call_tool(h, "act", lines=['drag @"name field" @"Search button"'])
        assert out["ok"] is True, out
        assert len([e for e in h.inp.events if e.kind == "mouse_down"]) == 1
        assert len(asked) == 1
        await h.session.stop()
        # Outside Excel, Excel is never asked.
        asked.clear()
        h = await started(mode="drive")
        out = await call_tool(h, "act", lines=['drag @"name field" @"Search button"'])
        assert out["ok"] is True, out
        assert asked == []
        await h.session.stop()

    run(main())
