"""Every way Voxling asks for permission, and every way the answer comes: by click, by voice, no, no answer, Esc
twice, and a window that moved while the question was open. Fakes only: no model, no real input."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

import voxling.controller as controller_module
import voxling.brain.screen_worker as sw
from voxling.brain.computer_use import Action
from voxling.brain.executor import forget_session_approvals
from voxling.brain.live import job_worker
from voxling.brain.live.base import LiveEvent
from voxling.brain.loop import Outcome
from voxling.brain.prompt import system_prompt
from voxling.connections import skills as connected
from voxling.core.types import WindowInfo
from voxling.skills.base import FunctionSkill, Risk, SkillResult

from .test_audit2_controller import _real_brain, make_controller
from .test_brain_loop import make as make_loop
from .test_connections import CONNECTED, wait_for
from .test_connections import fake as _app  # noqa: F401 - a fixture: a stand-in for a connected app
from .test_live_job_reliability import _call_skill
from .test_live_job_worker import ScriptModel, _skill
from .test_live_job_worker import call as worker_call
from .test_live_session import call_tool, make as make_live, say_line, until
from .test_live_tools import raise_send, started
from .test_screen_worker import Screen, Script, Shell


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "home"))
    forget_session_approvals()
    yield
    forget_session_approvals()


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- a screen job in a conversation


async def screen_live(monkeypatch, *, risky=False, turns=None, **kw):
    """A live session whose screen job clicks once (it needs the real mouse, or its model wants the step allowed)."""
    kw = {"mode": "drive" if risky else "background", "drive_fallback": "session", "drive_allowed": True, **kw}
    h = make_live(**kw)
    screen, h.shell2 = Screen(), Shell()
    h.deps.capture = screen
    await h.session.start()
    t = h.session.tools
    t.executor.capture = screen
    t.executor.shell = h.deps.shell = h.session.deps.shell = h.shell2
    click = Action("click", {"x": 10, "y": 10})
    if risky:
        click.confirm = "This submits the form."
    script = Script(turns or [[click], [Action("finish", {"success": True, "summary": "Clicked it."})]])
    t._screen_client = lambda: script

    async def yes(*_a):
        return "yes", ""

    monkeypatch.setattr(sw, "model_checker", lambda *a, **k: yes)
    h.script = script
    return h


def clicks(h):
    return [(e.x, e.y) for e in h.inp.events if e.kind == "mouse_down"]


@pytest.mark.parametrize("risky", [False, True], ids=["real mouse", "risky step"])
@pytest.mark.parametrize("how", ["click", "voice"])
def test_a_screen_job_goes_on_after_a_yes(monkeypatch, risky, how):
    async def main():
        h = await screen_live(monkeypatch, risky=risky)
        t = h.session.tools
        assert (await call_tool(h, "screen_job", op="start", text="click it"))["started"]
        await until(lambda: h.ev.confirms)
        assert "Use your mouse and keyboard for: Use" not in t.pending.what
        assert any("waiting for the user's yes" in x for x in h.backend.texts)  # the model asks aloud
        assert not clicks(h)
        if how == "click":
            h.ev.click(True)
        else:
            await say_line(h, "yes")
        await until(lambda: not t.screen_running)
        assert len(clicks(h)) == 1 and len(h.ev.confirms) == 1
        assert t.pending is None and "is done" in t.screen_last
        await until(lambda: any("The screen job is done" in x for x in h.backend.texts))
        assert "error" not in await call_tool(h, "look", call_id="after")  # nothing is left holding the tools
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("risky", [False, True], ids=["real mouse", "risky step"])
@pytest.mark.parametrize("how, why", [("click", "said no on the screen"), ("voice", "the user said no"),
                                      ("nobody", "nobody answered in time"), ("esc", "")])
def test_a_screen_job_stops_without_a_yes(monkeypatch, risky, how, why):
    async def main():
        h = await screen_live(monkeypatch, risky=risky, confirm_timeout_s=0.05 if how == "nobody" else 30)
        t = h.session.tools
        await call_tool(h, "screen_job", op="start", text="click it")
        await until(lambda: h.ev.confirms)
        if how == "click":
            h.ev.click(False)
        elif how == "voice":
            await say_line(h, "no")
        elif how == "esc":
            h.session.stop_actions()
        await until(lambda: not t.screen_running)
        assert not h.inp.events and t.pending is None
        assert why in t.screen_last if why else "stopped" in t.screen_last
        out = await call_tool(h, "act", call_id="next", lines=['click @"Search"'])
        assert "longer job" not in str(out.get("error"))
        await h.session.stop()

    run(main())


def test_the_models_confirm_call_answers_for_a_screen_job(monkeypatch):
    async def main():
        h = await screen_live(monkeypatch)
        t = h.session.tools
        await call_tool(h, "screen_job", op="start", text="click it")
        await until(lambda: h.ev.confirms)
        cid = t.pending.id
        out = await call_tool(h, "confirm", call_id="k1", id=cid, approved=True)
        assert out["ok"] is False and out["waiting"] and not clicks(h)  # the model's word alone is no yes
        await say_line(h, "yes")
        out = await call_tool(h, "confirm", call_id="k2", id=cid, approved=True)
        assert out["ok"] is True and out["running"] and "not done yet" in out["note"]
        await until(lambda: not t.screen_running)
        assert len(clicks(h)) == 1
        await h.session.stop()

        forget_session_approvals()
        h = await screen_live(monkeypatch)
        t = h.session.tools
        await call_tool(h, "screen_job", op="start", text="click it")
        await until(lambda: h.ev.confirms)
        out = await call_tool(h, "confirm", call_id="k3", id=t.pending.id, approved=False)
        assert out["ok"] is False and "did not agree" in out["error"]
        await until(lambda: not t.screen_running)
        assert not clicks(h)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- a screen job run by the job worker


@pytest.mark.parametrize("how, ok", [("click", True), ("voice", True), ("no", False), ("nobody", False)])
def test_a_screen_job_of_the_job_worker_gets_its_answer(monkeypatch, how, ok):
    async def main():
        h = await screen_live(monkeypatch, confirm_timeout_s=0.05 if how == "nobody" else 30)

        async def step():
            job_worker.IN_WORKER.set(True)
            return await h.session.run_step("screen_job", {"op": "start", "text": "click it"})

        task = asyncio.ensure_future(step())
        await until(lambda: h.ev.confirms)
        if how == "click":
            h.ev.click(True)
        elif how != "nobody":
            await say_line(h, "yes" if ok else "no")
        out = await asyncio.wait_for(task, 5)
        assert out["ok"] is ok and bool(clicks(h)) is ok
        if not ok:
            assert ("nobody answered in time" if how == "nobody" else "the user said no") in out["result"]
        await h.session.stop()

    run(main())


def test_esc_twice_ends_a_worker_jobs_screen_question(monkeypatch):
    async def main():
        h = await screen_live(monkeypatch)

        async def step():
            job_worker.IN_WORKER.set(True)
            return await h.session.run_step("screen_job", {"op": "start", "text": "click it"})

        task = asyncio.ensure_future(step())
        await until(lambda: h.ev.confirms)
        h.session.stop_actions()
        await asyncio.wait({task}, timeout=5)
        assert task.done() and not h.inp.events and not h.session.tools.screen_running
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- "yes, but..." and words said too early


async def _speech(h, active: bool) -> None:
    h.backend.push(LiveEvent("activity", active=active))
    await until(lambda: (h.session._speech_at if active else h.session._quiet_at) == h.clock.t)


async def _answer(h, line: str, after: float = 1.0) -> None:
    """The user speaks ``line`` ``after`` seconds after the question went up."""
    h.clock.advance(after)
    await _speech(h, True)
    h.clock.advance(0.5)
    await _speech(h, False)
    await say_line(h, line)


@pytest.mark.parametrize("line", ["yes but change the subject first", "ok one second", "do it later",
                                  "send it to Bob instead", "oui attends", "sí pero cambia la fecha",
                                  "ja maar wacht even", "طيب لحظة"])
def test_a_change_or_a_wait_runs_nothing_and_the_model_hears_the_words(line):
    async def main():
        h = await started()
        cid = await raise_send(h)
        await _answer(h, line)
        await until(lambda: any(f'"{line}"' in t and "not a plain yes" in t for t in h.backend.texts))
        assert h.els.acts == [] and h.session.tools.pending is None and h.ev.pill_cancelled  # the pill is gone
        await _answer(h, "yes")  # the answer to something the model said since: never to the old question
        out = await call_tool(h, "confirm", call_id="k", id=cid, approved=True)
        assert out["ok"] is False and line in out["error"] and h.els.acts == []
        assert await raise_send(h, call_id="again")  # the changed step asks again, and a yes runs it
        await _answer(h, "yes")
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        await h.session.stop()

    run(main())


def test_the_request_itself_written_out_late_allows_nothing():
    async def main():
        for known in (True, False):
            h = await started()
            if known:
                await _speech(h, True)
                h.clock.advance(1)
                await _speech(h, False)
                h.clock.advance(0.2)
            cid = await raise_send(h)
            for late in ("Okay send the email to Sam",) + (("yes",) if known else ()):
                await say_line(h, late, at_once=True)  # nobody was heard to begin after the question
                await asyncio.sleep(0.02)
                assert h.els.acts == [] and h.session.tools.pending is not None, (known, late)
            if known:  # the model repeating the step now does not drop the question either
                out = await call_tool(h, "act", call_id="b", lines=['click @"Send button"'])
                assert out.get("waiting") and h.session.tools.pending.id == cid
            await _answer(h, "yes")
            await until(lambda: h.els.acts == [(3, "invoke", "")])
            await h.session.stop()

    run(main())


def test_only_the_words_after_the_question_count_in_a_line_it_cut_in_two():
    async def main():
        h = await started()
        await raise_send(h)
        pc = h.session.tools.pending
        pc.line_before = "send the email to Sam"
        h.clock.advance(1)
        await say_line(h, "send the email to Sam")
        assert not pc.decision.done()
        pc.line_before = "send the email to Sam"
        await say_line(h, "send the email to Sam yes")
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        await h.session.stop()

    run(main())


def test_a_typed_yes_counts_at_once():
    async def main():
        h = await started()
        await _speech(h, True)
        await _speech(h, False)
        h.clock.advance(0.5)
        await raise_send(h)
        h.session.send_text("yes")
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        await h.session.stop()

    run(main())


def test_a_change_ends_a_screen_job_with_the_users_words(monkeypatch):
    async def main():
        h = await screen_live(monkeypatch)
        t = h.session.tools
        await call_tool(h, "screen_job", op="start", text="click it")
        await until(lambda: h.ev.confirms)
        await _answer(h, "yes but click the blue one instead")
        await until(lambda: not t.screen_running)
        assert not h.inp.events and "yes but click the blue one instead" in t.screen_last
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- an old question and a new request


def _typed(monkeypatch, *, question="Which file should I delete?"):
    c, _rec = make_controller(drive_allowed=True)
    seen = []

    class Asks:
        d = SimpleNamespace(gate=None)

        async def run(self, request, mode, **kw):
            seen.append((request, kw.get("lines")))
            return Outcome("waiting", question=question) if len(seen) == 1 else Outcome("done", "ok")

        def stop(self):
            pass

        def user_took_over(self, kind=""):
            return False

    c.brain = Asks()
    c.workflows.handle_typed = lambda *a: asyncio.sleep(0, False)
    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(controller_module.time, "monotonic", lambda: clock.t)

    async def type_(text):
        await c._handle_request(text)
        await c._task

    return c, seen, clock, type_


@pytest.mark.parametrize("later, joined", [(60, True), (299, True), (301, False), (6 * 3600, False)])
def test_a_typed_question_waits_five_minutes_for_its_answer(monkeypatch, later, joined):
    async def main():
        _c, seen, clock, type_ = _typed(monkeypatch)
        await type_("delete the old report")
        clock.t += later
        await type_("the second one")
        assert seen[1][0] == ('delete the old report\n(You asked: "Which file should I delete?" The user answered: '
                              '"the second one")' if joined else "the second one")

    run(main())


def test_a_quick_command_after_a_question_is_only_that_command(monkeypatch):
    async def main():
        _c, seen, _clock, type_ = _typed(monkeypatch)
        await type_("delete the old report")
        await type_("volume up")
        assert seen[1][0] == "volume up" and seen[1][1]
        await type_("the second one")  # the question is behind them now
        assert seen[2][0] == "the second one"

    run(main())


def test_esc_twice_forgets_a_typed_question(monkeypatch):
    async def main():
        c, seen, _clock, type_ = _typed(monkeypatch)
        await type_("delete the old report")
        c._emergency_stop()
        await type_("translate this paragraph to French")
        assert seen[1][0] == "translate this paragraph to French"

    run(main())


def test_the_planner_is_told_that_the_answer_may_be_a_new_request():
    assert "is no answer but a new request, leave the earlier request alone" in system_prompt("background", "pixels", "")


async def _asking_job(monkeypatch):
    """A job on the worker that stopped at "Where should I save it?"."""
    model = ScriptModel([[worker_call("office.excel_save", path="B.xlsx")],
                         [worker_call(job_worker.FINISH, ok=True, summary="ok")],
                         [worker_call(job_worker.FINISH, ok=True, summary="ok")]])
    skill = _skill("office.excel_save", SkillResult(True, "x"))
    h = make_live(skills={"office.excel_save": skill}, live_job_brain=True)
    h.deps.secrets = {"gemini": "k"}
    monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name, **kw: model)
    await h.session.start()

    async def step(name, args):
        return {"ok": False, "status": "asking", "data": {"question": "Where should I save it?"}}

    h.session.run_step = step
    t = h.session.tools
    await call_tool(h, "task", call_id="a", op="delegate", text="save the workbook then mail it")
    await until(lambda: not t.job_running)
    assert t._paused is not None
    return h, model


@pytest.mark.parametrize("left", ["answered", "late", "esc", "stop"])
def test_a_job_that_asked_goes_on_only_for_an_answer_in_time(monkeypatch, left):
    async def main():
        h, model = await _asking_job(monkeypatch)
        t = h.session.tools
        if left == "late":
            h.clock.advance(301)
        elif left == "esc":
            t.halt()
        elif left == "stop":
            assert (await call_tool(h, "task", call_id="s", op="stop"))["stopped"]
        await call_tool(h, "task", call_id="b", op="delegate", text="what is on my calendar tomorrow")
        await until(lambda: len(model.seen) > 1 and not t.job_running)
        said = [p.get("text", "") for c in model.seen[1] for p in c["parts"]]
        if left == "answered":
            assert "save the workbook" in said[0]
            assert "You asked: Where should I save it? The user answered: what is on my calendar" in said[-1]
            assert "do only what they ask now" in said[-1]  # it may be a new request: the model can tell
        else:
            assert not any("The user answered" in s for s in said) and "what is on my calendar" in said[0]
        await h.session.stop()

    run(main())


def test_after_esc_twice_a_folder_name_is_no_answer_to_the_save_question():
    async def main():
        h = await started()
        t = h.session.tools
        t.on_user_line("save this as a workbook")
        t.skills.drafts.save.asked = True
        t.halt()
        t.on_user_line("open the Downloads folder")
        assert t.skills.drafts.save.heard is None and t.skills.drafts.save.request == "open the Downloads folder"
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- every other way of asking, every answer

ANSWERS = ["click yes", "voice yes", "click no", "voice no", "nobody", "esc"]


def _bin_skill(ran):
    async def do(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "Moved it to the Recycle Bin.")

    return FunctionSkill("files.bin", "Delete a file.",
                         {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}, do,
                         describe_fn=lambda a: f"Delete {a['path']}",
                         risk_fn=lambda a, ctx: Risk("confirm", "This deletes a file.", "delete"))


async def _give(h, how):
    if how.startswith("click"):
        h.ev.click(how == "click yes")
    elif how.startswith("voice"):
        await _answer(h, how.removeprefix("voice "))
    elif how == "esc":
        h.session.stop_actions()


@pytest.mark.parametrize("how", ANSWERS)
@pytest.mark.parametrize("way", ["step", "skill", "connected app", "job worker"])
def test_only_a_yes_runs_what_was_asked_and_it_runs_once(_app, way, how):  # noqa: F811
    server, mgr = _app
    assert wait_for(lambda: mgr.status("notion").state == CONNECTED)
    ran: list = []

    async def main():
        skill = _bin_skill(ran)
        skills = {skill.name: skill, **connected.make_skills(mgr)} if way != "step" else {}
        h = await started(skills=skills, confirm_timeout_s=0.05 if how == "nobody" else 30)
        done = {"step": lambda: len(h.els.acts), "connected app": lambda: len(server.calls)}.get(way, lambda: len(ran))
        job = None
        if way == "step":
            await raise_send(h)
        elif way == "job worker":
            async def step():
                job_worker.IN_WORKER.set(True)
                return await h.session.run_step("skill", {"name": "files.bin", "args": '{"path": "old.txt"}'})

            job = asyncio.ensure_future(step())
        elif way == "skill":
            await _call_skill(h, "a", name="files.bin", args='{"path": "old.txt"}')
        else:
            await _call_skill(h, "a", name="mcp.notion.delete_page", args='{"id": "p1"}')
        await until(lambda: h.ev.confirms)
        assert done() == 0
        await _give(h, how)
        if how.endswith("yes"):
            await until(lambda: done() == 1)
        else:
            await until(lambda: h.session.tools.pending is None)
        if job is not None:
            await asyncio.wait({job}, timeout=5)
            assert job.done()
        await _answer(h, "yes")  # a second yes never runs it again, nor a yes after a no
        await asyncio.sleep(0.05)
        assert done() == (1 if how.endswith("yes") else 0) and len(h.ev.confirms) == 1
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("how", ["click yes", "click no", "nobody", "esc"])  # a typed task's question has no voice
def test_a_typed_task_runs_the_step_only_after_a_yes(monkeypatch, how):
    async def main():
        c, rec = make_controller()
        brain, _inp = _real_brain(c, [["click #3"], ['done "Sent"']])
        if how == "nobody":
            real = asyncio.wait_for
            monkeypatch.setattr(controller_module.asyncio, "wait_for",
                                lambda aw, timeout: real(aw, 0.05 if timeout == c.settings.confirm_timeout_s else timeout))
        await c._start_task("send it", "background", None)
        await until(lambda: rec.confirms)
        assert brain.d.elements.acts == []
        if how.startswith("click"):
            c.on_confirm_answered(rec.confirms[0]["id"], how == "click yes")
        elif how == "esc":
            c._emergency_stop()
        await asyncio.wait({c._task}, timeout=5)
        assert c._task.done() and not c._confirms
        assert brain.d.elements.acts == ([(3, "invoke", "")] if how == "click yes" else [])

    run(main())


# --------------------------------------------------------------------------- the window moved while the question was open


def _moving(shell, ev, how):
    """The user says yes, but first the window moves, closes, or another one covers the spot."""
    async def confirm(req):
        ev.confirms.append(req)
        if len(ev.confirms) == 1:
            if how == "covered":
                shell.window_at = lambda x, y: WindowInfo(hwnd=5, pid=2, app="other", title="Other", rect=(0, 0, 900, 900))
            elif how == "closed":
                shell.window_info = lambda hwnd: None
            elif how != "still":
                shell.window = replace(shell.window, rect=(400, 0, 800, 600))
        return True

    ev.confirm = confirm


@pytest.mark.parametrize("line", ["click 700 500", "right click 700 500", "drag 700 500 710 520", "scroll 700 500 0 3"])
@pytest.mark.parametrize("how", ["still", "moved", "closed", "covered"])
def test_a_yes_for_a_spot_on_the_screen_ends_when_the_window_there_changed(line, how):
    async def main():
        brain, _cap, shell, _els, inp, ev, planner, _ = make_loop(
            [[line, "click 20 20"], ['done "ok"']], mode_settings={"drive_allowed": True, "drive_fallback": "session"})
        if how == "closed":
            shell.window_info = lambda hwnd: shell.window
        _moving(shell, ev, how)
        await brain.run("press the thing", "background")
        assert ev.confirms and bool(inp.events) is (how == "still")  # the line after it did not click blind either

    run(main())


def test_after_the_window_moved_the_planner_looks_again_and_can_go_on():
    async def main():
        brain, _cap, shell, _els, inp, ev, _planner, _ = make_loop(
            [["click 700 500"], ["click 900 500"], ['done "ok"']],
            mode_settings={"drive_allowed": True, "drive_fallback": "session"})
        _moving(shell, ev, "moved")
        out = await brain.run("press the thing", "background")
        assert out.state == "done" and len(ev.confirms) == 1  # the yes still stands: it is not asked twice
        assert [(e.x, e.y) for e in inp.events if e.kind == "mouse_down"] == [(900, 500)]

    run(main())


def test_a_step_that_names_no_place_does_not_care_where_the_window_is():
    async def main():
        brain, _cap, shell, _els, inp, ev, _planner, _ = make_loop(
            [["press f5"], ['done "ok"']], mode_settings={"drive_allowed": True, "drive_fallback": "session"})
        _moving(shell, ev, "moved")
        await brain.run("refresh it", "background")
        assert len(ev.confirms) == 1 and any(e.kind == "key_down" for e in inp.events)

    run(main())


def test_a_click_where_the_pointer_was_goes_back_there_after_the_click_on_allow():
    async def main():
        brain, cap, _shell, _els, inp, ev, _planner, _ = make_loop(
            [["click"], ['done "ok"']], mode_settings={"drive_allowed": True, "drive_fallback": "ask"})
        at = [(700, 500)]
        cap.cursor_pos = lambda: at[0]

        async def confirm(req):
            ev.confirms.append(req)
            at[0] = (60, 60)  # on Voxling's own question
            return True

        ev.confirm = confirm
        await brain.run("click here", "background")
        moves = [(e.kind, e.x, e.y) for e in inp.events if e.kind in ("mouse_move", "mouse_down")]
        assert moves[0] == ("mouse_move", 700, 500) and moves[-1] == ("mouse_down", 700, 500)

    run(main())


def test_a_scrolled_list_under_the_question_is_not_clicked():
    async def main():
        brain, _cap, _shell, els, inp, ev, _planner, _ = make_loop(
            [["right click 220 110"], ['done "ok"']], mode_settings={"drive_allowed": True, "drive_fallback": "ask"})

        async def confirm(req):
            ev.confirms.append(req)
            els.current = False
            return True

        ev.confirm = confirm
        await brain.run("press the thing", "background")
        assert ev.confirms and not inp.events

    run(main())


@pytest.mark.parametrize("way", ["step by its place", "step by its name"])
def test_in_a_conversation_the_model_is_told_that_the_window_moved(way):
    async def main():
        by_place = way == "step by its place"  # not in the list of controls: a model points at it in the picture
        h = await started(drive_allowed=True, drive_fallback="ask", checker_turns=[["700 500"]] if by_place else None)
        line = 'click @"the blue banner"' if by_place else 'right click @"Send button"'
        await call_tool(h, "act", call_id="a", lines=[line])
        await until(lambda: h.ev.confirms)
        h.shell.window = replace(h.shell.window, rect=(400, 0, 800, 600))
        h.els.current = False
        h.ev.click(True)
        await until(lambda: any("moved" in t for t in h.backend.texts))
        assert not h.inp.events
        await h.session.stop()

    run(main())


@pytest.mark.parametrize("risky", [False, True], ids=["real mouse", "risky step"])
def test_a_screen_job_takes_a_new_picture_when_the_window_moved(monkeypatch, risky):
    async def main():
        click = Action("click", {"x": 10, "y": 10})
        if risky:
            click.confirm = "This submits the form."
        h = await screen_live(monkeypatch, risky=risky, turns=[
            [click], [Action("click", {"x": 10, "y": 10})],
            [Action("finish", {"success": True, "summary": "Clicked it."})]])
        t = h.session.tools
        spot = [WindowInfo(hwnd=7, pid=1, app="app", title="Canvas", rect=(100, 50, 400, 300))]
        h.shell2.foreground = lambda: spot[0]
        h.shell2.window_at = lambda x, y: spot[0]
        await call_tool(h, "screen_job", op="start", text="click it")
        await until(lambda: h.ev.confirms)
        spot[0] = replace(spot[0], rect=(300, 50, 400, 300))
        h.ev.click(True)
        await until(lambda: not t.screen_running)
        assert clicks(h) == [(310, 60)] and len(h.ev.confirms) == 1  # the button's new place, not (110, 60)
        assert "moved" in h.script.seen[1][0]  # the model knows why, and saw the window where it is now
        await h.session.stop()

    run(main())


def test_a_control_that_could_never_be_read_does_not_stop_the_click():
    async def main():
        brain, _cap, _shell, els, inp, ev, _planner, _ = make_loop(
            [["right click 220 110"], ['done "ok"']], mode_settings={"drive_allowed": True, "drive_fallback": "ask"})
        els.current = False
        await brain.run("press the thing", "background")
        assert len(ev.confirms) == 1 and any(e.kind == "mouse_down" for e in inp.events)

    run(main())
