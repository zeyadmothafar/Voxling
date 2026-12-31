"""Requests of several steps on a strong job worker, and the job's real steps (Settings > Conversation > "Hand
multi-step jobs to a worker", "Say the job's real steps").

All fakes: no model, no Google, no window. The worker's model replays scripted replies.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from voxling.brain.live import job_worker
from voxling.brain.live.base import ToolSpec
from voxling.brain.live.gemini import GeminiLiveBackend
from voxling.brain.live.prompt import BRAIN_ACT, BRAIN_TALK, system_instruction
from voxling.brain.live.tools import BRAIN_TASK, tool_specs
from voxling.skills import progress
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.skills.runner import SkillRunner
from tests import test_live_session as live
from tests.test_live_job_worker import ScriptModel, _skill, call

KEY = "test-key"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


# --------------------------------------------------------------------------- answering a call in parts (Gemini)


def _backend(thinking: str = "") -> GeminiLiveBackend:
    be = GeminiLiveBackend(api_key=KEY, thinking_level=thinking)
    be._state = "open"
    tools = [ToolSpec("task", "t", {"type": "object", "properties": {}}, blocking=False),
             ToolSpec("act", "a", {"type": "object", "properties": {}})]
    be._behaviour = {t.name: be._tool_behaviour(t) for t in tools}
    be._kick = lambda: None
    return be


def _sent(be: GeminiLiveBackend) -> list[dict]:
    return [json.loads(o.text)["toolResponse"]["functionResponses"][0] for o in be._out if o.kind == "tool"]


def test_parts_of_an_answer_carry_will_continue_and_scheduling_on_the_response_itself():
    be = _backend()
    assert be.interim_results("task") and not be.interim_results("act")

    async def main():
        await be.send_tool_result("c1", "task", {"started": True}, quiet=True, will_continue=True)
        await be.send_tool_result("c1", "task", {"step": "Write 5 summaries"}, will_continue=True,
                                  scheduling="WHEN_IDLE")
        await be.send_tool_result("c1", "task", {"result": "Made 5 documents."}, will_continue=False,
                                  scheduling="WHEN_IDLE")

    asyncio.run(main())
    first, step, last = _sent(be)
    assert first == {"id": "c1", "name": "task", "response": {"started": True}, "scheduling": "SILENT",
                     "willContinue": True}
    assert step["willContinue"] is True and step["scheduling"] == "WHEN_IDLE" and step["response"] == {
        "step": "Write 5 summaries"}
    assert last["willContinue"] is False and "c1" in be._answered_here


def test_a_blocking_tool_or_extended_thinking_gets_no_parts():
    async def main(be, name):
        await be.send_tool_result("c1", name, {"ok": True}, will_continue=True, scheduling="WHEN_IDLE")

    be = _backend()
    asyncio.run(main(be, "act"))
    assert _sent(be) == [{"id": "c1", "name": "act", "response": {"ok": True}}]
    be = _backend("HIGH")
    asyncio.run(main(be, "task"))
    assert _sent(be) == [{"id": "c1", "name": "task", "response": {"ok": True}}]


def test_a_step_of_a_call_from_before_a_fresh_session_is_dropped_and_its_end_becomes_a_note():
    be = _backend()
    be._old_calls.add("c1")

    async def main():
        await be.send_tool_result("c1", "task", {"step": "x"}, will_continue=True)
        await be.send_tool_result("c1", "task", {"result": "Made 5 documents."}, will_continue=False)

    asyncio.run(main())
    texts = [json.loads(o.text)["realtimeInput"]["text"] for o in be._out if o.kind == "text"]
    assert len(texts) == 1 and "Made 5 documents." in texts[0] and not _sent(be)


# --------------------------------------------------------------------------- a skill's own steps


def test_progress_goes_to_the_listener_from_the_loop_and_from_a_thread():
    seen: list[str] = []

    async def main():
        progress.step("nobody listens")  # nothing happens
        with progress.listening(seen.append):
            progress.step("  Open 5 pages   in new tabs. ")
            await asyncio.to_thread(progress.step, "Read 5 web pages.")
            await asyncio.sleep(0.05)
        progress.step("after")

    asyncio.run(main())
    assert seen == ["Open 5 pages in new tabs.", "Read 5 web pages."]


def test_a_whole_job_skill_reports_each_step_by_the_steps_own_sentence():
    from voxling.core.config import Settings
    from voxling.skills.runner import STEP

    async def chain(args, ctx):
        await STEP.get()("files.find", {"path": "Downloads"})
        return SkillResult(True, "Chain done.")

    registry = {"files.find": _skill("files.find", SkillResult(True, "Found 3.")),
                "files.chain": FunctionSkill("files.chain", "A chain.", {"type": "object", "properties": {}}, chain,
                                             describe_fn=lambda a: "Do the chain")}
    runner = SkillRunner(Settings(), registry=registry)
    seen: list[str] = []

    async def main():
        with progress.listening(seen.append):
            return await runner.call("files.chain", {}, mode="background")

    out = asyncio.run(main())
    assert out["ok"] is True and seen == ["Use files.find"]


# --------------------------------------------------------------------------- the strong worker


def test_the_strong_worker_offers_screen_jobs_and_names_real_steps():
    calls: list = []
    said: list[str] = []
    registry = {"files.find": _skill("files.find", SkillResult(True, "Found 3."), calls)}
    model = ScriptModel([[call("files.find", path="Downloads"), call("screen_job", op="start", text="tick Dark")],
                         [call(job_worker.FINISH, ok=True, summary="Done.")]])
    steps: list[tuple[str, dict]] = []

    async def step(name, args):
        steps.append((name, args))
        return {"ok": True}

    worker = job_worker.JobWorker(model, system="SYS", tools=[], step=step, progress=said.append,
                                  skills=registry, describe=lambda n, a: f"Find files in {a.get('path')}",
                                  brain=True)
    assert job_worker.SCREEN in {t.name for t in worker.tools} and worker.system.startswith(job_worker.PREAMBLE)
    assert job_worker.BRAIN_RULES in worker.system
    out = asyncio.run(worker.run("count and tick"))
    assert out.state == "done"
    assert said == ["Find files in Downloads", "Work on the screen: tick Dark"]
    assert steps[1] == ("screen_job", {"op": "start", "text": "tick Dark"})
    lean = job_worker.JobWorker(model, system="SYS", tools=[], step=step, skills=registry)
    assert job_worker.SCREEN not in {t.name for t in lean.tools}


def test_a_job_that_asks_the_user_goes_on_from_there_with_the_answer():
    asked = {"ok": False, "status": "asking", "data": {"question": "Where should I save it?"}}
    results = [asked, {"ok": True}]

    async def step(name, args):
        return results.pop(0)

    model = ScriptModel([[call("office.excel_save", path="Book1.xlsx")],
                         [call("office.excel_save", path="Desktop\\Book1.xlsx")],
                         [call(job_worker.FINISH, ok=True, summary="Saved.")]])
    worker = job_worker.JobWorker(model, system="S", tools=[], step=step,
                                  skills={"office.excel_save": _skill("office.excel_save", SkillResult(True, "x"))})

    async def main():
        first = await worker.run("save it then mail it")
        assert first.state == "asking" and first.summary == "Where should I save it?"
        assert "goes on from where it stopped" in job_worker.job_note(first)
        assert worker.paused is not None
        return await worker.resume("On the desktop.")

    out = asyncio.run(main())
    assert out.state == "done" and worker.paused is None
    resumed = model.seen[1]
    assert resumed[0]["parts"][0]["text"].endswith("save it then mail it")  # the job so far, not a new one
    last = resumed[-1]["parts"]
    assert last[0]["functionResponse"]["response"]["status"] == "asking"
    assert "The user answered: On the desktop." in last[-1]["text"]


# --------------------------------------------------------------------------- the live model's side


def test_the_hand_off_rules_replace_the_lines_that_keep_steps_on_the_live_model():
    normal = system_instruction("background", "en", "files.find: find files")
    brain = system_instruction("background", "en", "files.find: find files", job_brain=True)
    one = "One plain step on a control you can name (press OK, scroll, type a line) you do with act"
    assert one in normal and one not in brain
    # Nothing in either tells the live model to click its way through an app no skill covers.
    for text in (normal, brain):
        assert "even several steps" not in text and "Use act for everything" not in text and "For a form" not in text
    assert "typing and then pressing something in an app no skill covers" in brain
    assert "jobs of several steps inside one window" in normal and "jobs of several steps inside" not in brain
    assert "Only a job that really spans several apps" in normal
    assert "Only a job that really spans several apps" not in brain
    assert BRAIN_ACT in brain and BRAIN_TALK in brain and BRAIN_ACT not in normal
    specs = {t.name: t for t in tool_specs(["files.find"], job_brain=True)}
    assert specs["task"] is BRAIN_TASK and "one step" in specs["skill"].description
    assert "Only for one plain step" in specs["act"].description
    assert "Only for one plain step" not in {t.name: t for t in tool_specs(["files.find"])}["act"].description
    assert tool_specs(["files.find"])[0].name == tool_specs(["files.find"], job_brain=True)[0].name


def _brain(monkeypatch, model: ScriptModel, registry: dict, **settings):
    h = live.make(skills=registry, live_job_brain=True, **settings)
    h.deps.secrets = {"gemini": "key"}
    made: list[tuple] = []

    def make_model(key, name, **kw):
        made.append((name, kw))
        return model

    monkeypatch.setattr(job_worker, "GeminiWorkerModel", make_model)
    return h, made


def test_a_brain_conversation_keeps_every_tool_and_hands_jobs_to_the_typed_request_model(monkeypatch):
    calls: list = []
    registry = {"files.find": _skill("files.find", SkillResult(True, "Found 3 PDFs."), calls)}
    model = ScriptModel([[call("files.find", path="Downloads")],
                         [call(job_worker.FINISH, ok=True, summary="There are 3 PDFs.")]])

    async def main():
        h, made = _brain(monkeypatch, model, registry)
        await h.session.start()
        assert h.session.tools.job_brain is True and h.session.tools.lean is False
        assert "act" in {t.name for t in h.backend.tools}  # one step stays on the live model
        assert BRAIN_ACT in h.backend.system and BRAIN_ACT not in h.session.instruction  # the worker's is normal
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text="count the PDFs and zip them")
        assert out["started"] is True and "continues" not in out  # no parts without "Say the job's real steps"
        await live.until(lambda: any("There are 3 PDFs." in t for t in h.backend.texts))
        assert made == [("gemini-4-hydrogen", {"thinking": "low"})] and calls
        await h.session.stop()

    live.run(main())


def test_the_jobs_real_steps_answer_the_task_call_in_parts_and_show_above_the_orb(monkeypatch):
    registry = {"files.find": _skill("files.find", SkillResult(True, "Found 3 PDFs."))}
    model = ScriptModel([[call("files.find", path="Downloads")],
                         [call(job_worker.FINISH, ok=True, summary="There are 3 PDFs.")]])

    async def main():
        h, _made = _brain(monkeypatch, model, registry, live_job_progress=True)
        parts: list[tuple] = []
        h.backend.interim_results = lambda name: name == "task"

        async def send(call_id, name, result, *, quiet=False, will_continue=None, scheduling=""):
            parts.append((call_id, name, dict(result), will_continue, scheduling or ("SILENT" if quiet else "")))
            h.backend.tool_results.append((call_id, name, result, quiet))

        h.backend.send_tool_result = send
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="count the PDFs")
        await live.until(lambda: any(p[3] is False for p in parts))
        await h.session.stop()
        return h, parts

    h, parts = live.run(main())
    started = parts[0]
    assert started[0] == "d1" and started[2]["started"] is True and started[3] is True and "continues" not in started[2]
    steps = [p for p in parts if "step" in p[2]]
    assert steps and steps[0][2]["step"] == "Use files.find" and steps[0][3] is True
    assert "not finished" in steps[0][2]["state"]
    assert steps[0][4] == "SILENT"  # the first step comes before FIRST_SPOKEN_STEP_S: only context
    end = [p for p in parts if p[3] is False][0]
    assert end[0] == "d1" and "There are 3 PDFs." in end[2]["result"]
    labels = [label for state, label in h.ev.states if state == "acting"]
    assert "Use files.find" in labels


def test_without_the_switch_nothing_changes(monkeypatch):
    async def main():
        h = live.make(skills={"files.find": _skill("files.find", SkillResult(True, "x"))}, live_job_brain=False)
        h.deps.secrets = {"gemini": "key"}
        await h.session.start()
        assert h.session.tools.job_brain is False and BRAIN_ACT not in h.backend.system
        assert {t.name: t for t in h.backend.tools}["task"] is not BRAIN_TASK
        await h.session.stop()

    live.run(main())


def test_the_brain_worker_needs_the_gemini_key_and_going_online(monkeypatch):
    from voxling.core import private

    async def main():
        h = live.make(skills={"files.find": _skill("files.find", SkillResult(True, "x"))}, live_job_brain=True)
        h.deps.secrets = {}
        await h.session.start()
        assert h.session.tools.job_brain is False
        await h.session.stop()

    live.run(main())
    monkeypatch.setattr(private, "local_only", lambda: True)
    h = live.make(skills={}, live_job_brain=True)
    h.deps.secrets = {"gemini": "key"}
    assert h.session.tools.worker_ready("brain") is False


def test_the_defaults_are_the_measured_ones():
    from voxling.core.config import Settings

    s = Settings()
    assert s.live_job_brain is True and s.live_job_progress is False


def test_progress_is_safe_from_a_thread_without_a_loop():
    seen: list[str] = []
    done = threading.Event()

    def worker():
        with progress.listening(seen.append):
            progress.step("x")
        done.set()

    threading.Thread(target=worker).start()
    assert done.wait(2) and seen == ["x"]


def test_a_step_of_the_live_model_during_a_worker_job_is_refused_without_inviting_a_stop(monkeypatch):
    gate = asyncio.Event()

    class Slow(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    registry = {"files.find": _skill("files.find", SkillResult(True, "x"))}
    model = Slow([[call(job_worker.FINISH, ok=True, summary="x")]])

    async def main():
        h, _made = _brain(monkeypatch, model, registry)
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make the deck and mail it")
        await live.until(lambda: h.session.tools.job_running)
        out = await live.call_tool(h, "act", call_id="s1", lines=["press ctrl+s"])
        # Not run, and nothing the voice could report as a failure (31 Dec 2026: "the image system did not respond").
        assert out["status"] == "in_progress" and "job worker is doing this request" in out["note"]
        assert "ok" not in out and "error" not in out and "stop it first" not in out["note"]
        gate.set()
        await live.until(lambda: not h.session.tools.job_running)
        await h.session.stop()

    live.run(main())
