"""Every way Voxling asks for permission, and every way the answer comes: by click, by voice, no, no answer, Esc
twice, and a window that moved while the question was open. Fakes only: no model, no real input."""
from __future__ import annotations

import asyncio

import pytest

import voxling.brain.screen_worker as sw
from voxling.brain.computer_use import Action
from voxling.brain.executor import forget_session_approvals
from voxling.brain.live import job_worker
from voxling.brain.live.base import LiveEvent
from voxling.core.types import WindowInfo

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
                await say_line(h, late)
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
