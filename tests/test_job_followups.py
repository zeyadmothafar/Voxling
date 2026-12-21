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


# --------------------------------------------------------------------------- 2. the task record

PATHS = [f"C:\\Users\\T\\Documents\\News\\story {i}.docx" for i in range(1, 6)]


def test_a_follow_up_works_from_the_record_not_from_a_search(monkeypatch):
    from voxling.brain.live.task_record import TaskRecord  # noqa: F401 - the record lives there

    made = SkillResult(True, "Made 5 Word documents.", data={"paths": PATHS}, verified=True)
    calls: list = []
    model = ScriptModel([[call("web.articles_to_docs")],
                         [call(job_worker.FINISH, ok=True, summary="Made 5 documents.")],
                         [call("files.find", path="Desktop")],  # a follow-up that searches first: held once
                         [call(job_worker.FINISH, ok=True, summary="Longer now.")]])

    async def main():
        h = _brain(monkeypatch, model, {"web.articles_to_docs": _skill("web.articles_to_docs", made),
                                        "files.find": _skill("files.find", SkillResult(True, "x"), calls)})
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="top five news into Word, one each")
        await live.until(lambda: any("Made 5 documents" in t for t in h.backend.texts))
        record = h.session.tools.records[-1]
        assert record.files == PATHS and record.outcome == "done"
        note = next(t for t in h.backend.texts if "Made 5 documents" in t)
        assert "story 1.docx" in note  # the live model hears what was made, and where
        await live.call_tool(h, "task", call_id="d2", op="delegate", text="make those five documents longer")
        await live.until(lambda: any("Longer now" in t for t in h.backend.texts))
        first = model.seen[2][0]["parts"][0]["text"]  # what the worker read before the follow-up
        assert all(p in first for p in PATHS) and "never search the user's folders" in first
        held = json.dumps(model.seen[3][-1])
        assert "Not run: this request follows up an earlier task" in held and "story 1.docx" in held
        assert calls == []  # the Desktop was never searched
        assert "story 1.docx" in h.session._restore_note()  # and a fresh session after a drop knows them
        await h.session.stop()

    live.run(main())


def test_a_search_held_in_a_follow_up_runs_when_asked_again():
    from voxling.brain.live.task_record import TaskRecord

    earlier = TaskRecord("five documents")
    earlier.files = list(PATHS)
    ran: list = []

    async def step(name, args):
        ran.append(args.get("name"))
        return {"ok": True, "skill": args.get("name")}

    model = ScriptModel([[call("files.find", path="cv")], [call("files.find", path="cv")],
                         [call(job_worker.FINISH, ok=True, summary="ok")]])
    w = job_worker.JobWorker(model, system="S", tools=[], step=step, skills={"files.find": object()},
                             records=[earlier])
    asyncio.run(w.run("email those documents and my cv"))
    assert ran == ["files.find"]  # held the first time, run the second (the user named another file)
    assert "Not run" in json.dumps(model.seen[1][-1])


def test_a_new_request_searches_at_once():
    from voxling.brain.live.task_record import TaskRecord, is_follow_up

    earlier = TaskRecord("five documents")
    earlier.files = list(PATHS)
    ran: list = []

    async def step(name, args):
        ran.append(args.get("name"))
        return {"ok": True}

    model = ScriptModel([[call("files.find", path="budget")], [call(job_worker.FINISH, ok=True, summary="ok")]])
    w = job_worker.JobWorker(model, system="S", tools=[], step=step, skills={"files.find": object()},
                             records=[earlier])
    asyncio.run(w.run("Find my budget file in Documents"))
    assert ran == ["files.find"] and not is_follow_up("Find my budget file in Documents")
    assert is_follow_up("make them longer") and is_follow_up("اجعل هذه المستندات أطول")


def test_the_record_keeps_files_links_events_and_drafts_apart():
    from voxling.brain.live.task_record import TaskRecord, background

    r = TaskRecord("event and email")
    r.add_step("office.calendar_event", {"title": "Dummy", "when": "tomorrow 4 pm", "app": "teams"},
               {"ok": True, "verified": True}, "Make the event", True)
    r.add_step("web.mail_with_files", {"service": "gmail", "to": ["sam@example.com"], "subject": "Report",
                                       "attachments": ["C:\\Users\\T\\Desktop\\Report.docx"]},
               {"ok": True, "data": {"url": "https://mail.google.com/mail/u/0/#drafts"}}, "Draft", None)
    r.add_step("files.read", {"path": "C:\\Users\\T\\Desktop\\notes.txt"},
               {"ok": True, "data": {"path": "C:\\Users\\T\\Desktop\\notes.txt"}}, "Read", None)
    r.add_step("web.open", {"urls": ["https://example.com/a"]}, {"ok": False, "error": "offline"}, "Open", None)
    assert r.events == ["'Dummy' at tomorrow 4 pm in teams"]
    assert r.drafts == ["gmail draft to sam@example.com 'Report'"]
    assert r.read == ["C:\\Users\\T\\Desktop\\notes.txt"] and "C:\\Users\\T\\Desktop\\Report.docx" in r.files
    assert r.links == ["https://mail.google.com/mail/u/0/#drafts"] and r.failed == ["Open: offline"]
    assert r.verified == ["Make the event"]
    text = background([r])
    assert "sam@example.com" in text and "never search" in text and len(r.brief(200)) <= 200


def test_the_worker_rewrites_documents_it_made_from_their_paths():
    assert "office.word_read (paths: the record's paths)" in job_worker.BRAIN_RULES
    assert "office.word_rewrite once with every document" in job_worker.BRAIN_RULES
    assert "never search the Desktop or the user's folders" in job_worker.BRAIN_RULES


def test_every_whole_job_skill_result_lists_its_paths():
    from voxling.skills.chains import _Steps

    steps = _Steps("test.chain")
    out = steps.finish("Made it.", {"path": "C:\\Users\\T\\Desktop\\Report.docx"})
    assert out.data["paths"] == ["C:\\Users\\T\\Desktop\\Report.docx"]
    out = steps.finish("Made two.", {"documents": [{"path": "C:\\a.docx"}, {"path": "C:\\b.docx"}, {"title": "x"}]})
    assert out.data["paths"] == ["C:\\a.docx", "C:\\b.docx"]
    out = steps.finish("Kept.", {"paths": ["C:\\c.docx"], "path": "C:\\d.docx"})
    assert out.data["paths"] == ["C:\\c.docx"]  # a skill's own list stays as it is
