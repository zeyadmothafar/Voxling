"""Follow-ups to the job worker (22 Dec 2026): small fixes, the task record, no "done" before the check, neon.

All fakes: no model, no Google, no window, no microphone. The worker's model replays scripted replies.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from voxling.brain.live import job_worker
from voxling.skills.base import SkillResult
from tests import test_live_session as live
from tests.test_live_job_worker import ScriptModel, _skill, call


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def _brain(monkeypatch, model, registry: dict, **settings):
    """A conversation that hands jobs to the worker, with ``model`` as the worker's model."""
    h = live.make(skills=registry, live_job_brain=True, **settings)
    h.deps.secrets = {"gemini": "key"}
    made: list = []

    def make(key, name, **kw):
        made.append((name, kw))
        return model

    monkeypatch.setattr(job_worker, "GeminiWorkerModel", make)
    h.made = made
    return h


class Gated(ScriptModel):
    """Replies at once the first time; later replies wait for ``gate``."""

    def __init__(self, replies, gate: asyncio.Event) -> None:
        super().__init__(replies)
        self.gate = gate
        self.waiting = False  # a later reply is waiting for the gate

    async def next(self, system, tools, contents):
        if self.seen:
            self.waiting = True
            await self.gate.wait()
        return await ScriptModel.next(self, system, tools, contents)


# --------------------------------------------------------------------------- 1. small fixes


def test_the_flash_lite_nudge_is_off_while_the_worker_plans(monkeypatch):
    async def main():
        h = _brain(monkeypatch, ScriptModel([]), {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        assert h.session.tools.job_brain is True and h.session._next_step_on() is False
        await h.session.stop()
        plain = live.make(skills={})  # no worker: the nudge as before
        await plain.session.start()
        assert plain.session._next_step_on() is True
        await plain.session.stop()

    live.run(main())


def test_a_second_request_while_a_job_runs_joins_it(monkeypatch):
    gate = asyncio.Event()
    calls: list = []
    registry = {"files.find": _skill("files.find", SkillResult(True, "3 PDFs."), calls),
                "files.zip": _skill("files.zip", SkillResult(True, "Zipped.", verified=True), calls)}
    model = Gated([[call("files.find", path="Downloads")],
                   [call(job_worker.FINISH, ok=True, summary="There are 3 PDFs.")],  # finishes before it sees more
                   [call("files.zip", path="Desktop\\pdfs.zip")],
                   [call(job_worker.FINISH, ok=True, summary="3 PDFs, zipped on the desktop.")]], gate)

    async def main():
        h = _brain(monkeypatch, model, registry)
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="how many PDFs are in Downloads")
        await live.until(lambda: model.waiting)  # the worker waits for its second reply
        out = await live.call_tool(h, "task", call_id="d2", op="delegate", text="and zip them onto the desktop")
        assert out["started"] is True and out["added"] is True
        gate.set()
        await live.until(lambda: not h.session.tools.job_running)
        assert [c[0] for c in calls] == ["files.find", "files.zip"]
        last = json.dumps(model.seen[2][-1])
        assert "the user also asked" in last and "zip them onto the desktop" in last
        assert "Not finished" in last  # the early finish got its own answer, as Gemini wants one per call
        await live.until(lambda: any("zipped on the desktop" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())


def test_a_job_that_has_ended_takes_nothing_more():
    w = job_worker.JobWorker(ScriptModel([[call(job_worker.FINISH, ok=True, summary="ok")]]), system="S", tools=[],
                             step=lambda name, args: None)
    asyncio.run(w.run("count them"))
    assert w.add("and zip them") is False


def test_the_worker_sends_apps_without_a_skill_to_the_screen_worker():
    assert "even when the screen note lists its controls" in job_worker.BRAIN_RULES
    assert "Use act only to open an app or press one key" in job_worker.BRAIN_RULES


def test_an_event_voxling_made_is_corrected_in_its_own_calendar_never_as_a_second_event():
    from voxling.brain.live import topics
    from voxling.brain.prompt import DOCUMENT_WORKFLOW

    rules = topics.RULES["calendar"]
    assert "Never call office.calendar_event again for it" in rules
    assert "never use web.calendar unless the event is in Google Calendar" in rules
    assert "Teams or Outlook: screen_job on that calendar" in rules
    assert "For corrections use web.calendar" not in DOCUMENT_WORKFLOW
