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


def test_the_flash_lite_nudge_is_off_only_while_the_worker_plans(monkeypatch):
    gate = asyncio.Event()
    model = Gated([[call("files.find", path="x")], [call(job_worker.FINISH, ok=True, summary="ok")]], gate)

    async def main():
        h = _brain(monkeypatch, model, {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        assert h.session.tools.job_brain is True
        assert h.session._next_step_on() is True  # the live model's own steps keep it (a stalled "Continue")
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="count the PDFs and zip them")
        await live.until(lambda: model.waiting)
        assert h.session._next_step_on() is False  # the worker plans every step itself
        gate.set()
        await live.until(lambda: not h.session.tools.job_running)
        assert h.session._next_step_on() is True
        await h.session.stop()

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
    assert "Never call office.calendar_event without its action for a correction (it makes a second event)" in rules
    assert "in Teams, Outlook or Google Calendar: one office.calendar_event call" in rules and "and never web.calendar." in rules
    assert "one office.calendar_event call with action delete or change" in rules
    assert "Only when its result says so, go on with screen_job" in rules
    assert "For corrections use web.calendar" not in DOCUMENT_WORKFLOW


# --------------------------------------------------------------------------- 2. the task record

PATHS = [f"C:\\Users\\T\\Documents\\News\\story {i}.docx" for i in range(1, 6)]


def test_a_follow_up_works_from_the_record_not_from_a_search(monkeypatch):
    from voxling.brain.live.task_record import TaskRecord  # noqa: F401 - the record lives there
    from voxling.skills import end_state

    monkeypatch.setattr(end_state, "EXISTS", lambda p: p in PATHS)  # the five are on the disk at the end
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
        assert record.files == PATHS and record.outcome == "verified"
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


# --------------------------------------------------------------------------- 3. no "done" before the check


def _said(h, text: str, audio: bytes = b"A" * 32) -> None:
    from voxling.brain.live.base import LiveEvent

    h.backend.push(LiveEvent("audio", audio=audio))
    h.backend.push(LiveEvent("transcript_out", text=text))


def _turn_over(h) -> None:
    from voxling.brain.live.base import LiveEvent

    h.backend.push(LiveEvent("turn_complete"))


def test_a_done_said_while_the_job_runs_is_never_played_and_is_corrected(monkeypatch):
    from voxling.brain.live import done_claim
    from voxling.brain.live.base import LiveEvent

    gate = asyncio.Event()
    model = Gated([[call("office.calendar_event")], [call(job_worker.FINISH, ok=True, summary="Made the event.")]],
                  gate)

    async def main():
        h = _brain(monkeypatch, model, {"office.calendar_event": _skill("office.calendar_event",
                                                                        SkillResult(True, "x", verified=True))})
        await h.session.start()
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text="an event tomorrow at 4 pm")
        assert out["started"] is True and h.session._claim_state == done_claim.RUNNING
        _turn_over(h)  # Gemini ends the turn at the call and speaks the hand-off in the next one: not held
        _said(h, "Sure, I'm on it.", b"HANDOFF")
        await live.until(lambda: b"HANDOFF" in h.speaker.played)
        _turn_over(h)
        await live.until(lambda: h.session._handoff_turn is False)
        _said(h, "I have scheduled it", b"CLAIM")  # its audio comes before the words that say it
        h.backend.push(LiveEvent("transcript_out", text=" for 4 pm tomorrow."))
        await live.until(lambda: h.session.claims_stopped == 1)
        _turn_over(h)
        await live.until(lambda: any("still running" in t for t in h.backend.texts))
        assert b"CLAIM" not in h.speaker.played
        assert not any("scheduled it" in c[1] for c in h.ev.captions if c[0] == "voxling")
        _said(h, "It's still working on it.", b"PLAIN")  # a sentence with no claim is played at its end
        await live.until(lambda: b"PLAIN" in h.speaker.played)
        _turn_over(h)
        gate.set()
        await live.until(lambda: h.session.task_outcomes == ["verified"])
        await live.until(lambda: any("Made the event" in t for t in h.backend.texts))  # sent a moment after
        note = next(t for t in h.backend.texts if "Made the event" in t)
        assert note.startswith("[Voxling] Outcome verified.")
        assert h.session._claim_state == ""  # verified: the report plays at once
        _said(h, "Done, the event is in your calendar.", b"REPORT")
        await live.until(lambda: b"REPORT" in h.speaker.played)
        assert h.session.claims_stopped == 1 and h.session.claims_heard == 0
        await h.session.stop()

    live.run(main())


def test_a_second_sentence_that_claims_done_is_held_after_a_first_that_did_not(monkeypatch):
    from voxling.brain.live.base import LiveEvent

    gate = asyncio.Event()

    async def main():
        h = _brain(monkeypatch, Gated([[call("files.find", path="x")], [call(job_worker.FINISH, ok=True, summary="x")]], gate),
                   {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make the event")
        await live.until(lambda: h.made and h.session.tools.job_running)
        h.session._handoff_turn = False  # past the hand-off: every turn is held until it is read
        _said(h, "Still on it.", b"FIRST")
        await live.until(lambda: b"FIRST" in h.speaker.played)
        h.backend.push(LiveEvent("audio", audio=b"SECOND"))
        h.backend.push(LiveEvent("transcript_out", text=" Actually, I"))  # no sentence end yet: still held
        await asyncio.sleep(0.05)
        assert b"SECOND" not in h.speaker.played
        h.backend.push(LiveEvent("transcript_out", text=" have scheduled it."))
        await live.until(lambda: h.session.claims_stopped == 1)
        assert b"SECOND" not in h.speaker.played
        gate.set()
        await h.session.stop()

    live.run(main())


def test_an_unrelated_question_mid_job_keeps_the_gate_and_its_answer_is_heard(monkeypatch):
    from voxling.brain.live import done_claim

    gate = asyncio.Event()

    async def main():
        h = _brain(monkeypatch, Gated([[call("files.find", path="x")], [call(job_worker.FINISH, ok=True, summary="x")]], gate),
                   {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make five documents")
        await live.say_line(h, "By the way, what's the capital of Australia?")
        assert h.session._claim_state == done_claim.RUNNING  # a new line, but the job still runs
        h.session._handoff_turn = False
        _said(h, "Canberra is the capital of Australia.", b"ANSWER")
        await live.until(lambda: b"ANSWER" in h.speaker.played)
        gate.set()
        await h.session.stop()

    live.run(main())


def test_a_change_nothing_verified_makes_the_outcome_not_verified_and_its_done_is_dropped(monkeypatch):
    unproven = SkillResult(True, "Made the document.", data={"path": "C:\\Users\\T\\Desktop\\a.docx",
                                                              "unconfirmed": True})
    model = ScriptModel([[call("office.word_new", path="Desktop\\a.docx")],
                         [call(job_worker.FINISH, ok=True, summary="Made a.docx.")]])

    async def main():
        h = _brain(monkeypatch, model, {"office.word_new": _skill("office.word_new", unproven)})
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make a document a")
        await live.until(lambda: h.session.task_outcomes == ["not_verified"])
        await live.until(lambda: any("Outcome not_verified" in t for t in h.backend.texts))
        note = next(t for t in h.backend.texts if "Outcome not_verified" in t)
        assert "never say it is done" in note and "a.docx" in note
        _said(h, "All done, it's saved on your desktop.", b"CLAIM")
        await live.until(lambda: h.session.claims_stopped == 1)
        assert b"CLAIM" not in h.speaker.played
        await h.session.stop()

    live.run(main())


def test_with_the_switch_off_nothing_waits_and_a_done_is_corrected_as_before(monkeypatch):
    gate = asyncio.Event()

    async def main():
        h = _brain(monkeypatch, Gated([[call("files.find", path="x")], [call(job_worker.FINISH, ok=True, summary="x")]], gate),
                   {"files.find": _skill("files.find", SkillResult(True, "x"))}, live_done_gate=False)
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make the event")
        h.session._handoff_turn = False
        _said(h, "I have scheduled it.", b"CLAIM")
        await live.until(lambda: b"CLAIM" in h.speaker.played)  # played at once: no wait
        await live.until(lambda: any("still running" in t for t in h.backend.texts))  # corrected, as before
        assert h.session.claims_stopped == 0 and h.session.hold_waits == []
        gate.set()
        await h.session.stop()

    live.run(main())


def test_a_stopped_job_keeps_the_gate_up():
    from voxling.core.config import Settings

    assert Settings().live_done_gate is True


def test_the_claim_words_catch_a_scheduled_said_too_early():
    from voxling.brain.live import done_claim

    assert done_claim.claims_done("I have scheduled it for 4 pm tomorrow.")
    assert done_claim.claims_done("Your five documents are created.")
    assert done_claim.claims_done("حفظت الملف على سطح المكتب.")
    for plan in ("I'll let you know once it is saved.", "I'm on it.", "I have not scheduled it yet.",
                 "Canberra is the capital.", "Should I save it?"):
        assert not done_claim.claims_done(plan), plan


def test_a_check_that_says_yes_proves_the_act_lines_before_it():
    async def step(name, args):
        return {"ok": True, "answer": "yes"} if name == "check" else {"ok": True}

    model = ScriptModel([[call("act", lines=['click @"Save"'])], [call("check", question="saved?")],
                         [call(job_worker.FINISH, ok=True, summary="Saved.")]])
    w = job_worker.JobWorker(model, system="S", tools=[], step=step, brain=False)
    out = asyncio.run(w.run("save it"))
    assert out.outcome == "verified" and out.record.unverified == [] and out.record.verified
    lone = job_worker.JobWorker(ScriptModel([[call("act", lines=['click @"Save"'])],
                                             [call(job_worker.FINISH, ok=True, summary="Saved.")]]),
                                system="S", tools=[], step=step, brain=False)
    assert asyncio.run(lone.run("save it")).outcome == "not_verified"  # clicks sent, nothing checked


# --------------------------------------------------------------------------- 4. neon as an option


def test_the_planning_model_is_hydrogen_unless_neon_is_chosen(monkeypatch):
    from voxling.core.config import CHOICES, Settings

    assert Settings().job_model == "gemini-4-hydrogen"
    assert CHOICES["job_model"] == ("gemini-4-hydrogen", "gemini-4-neon")  # carbon is not offered

    async def main(**settings):
        h = _brain(monkeypatch, ScriptModel([[call(job_worker.FINISH, ok=True, summary="ok")]]),
                   {"files.find": _skill("files.find", SkillResult(True, "x"))}, **settings)
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="count the PDFs and zip them")
        await live.until(lambda: not h.session.tools.job_running and h.made)
        await h.session.stop()
        return h.made

    assert live.run(main()) == [("gemini-4-hydrogen", {"thinking": "low"})]
    assert live.run(main(job_model="gemini-4-neon")) == [("gemini-4-neon", {"thinking": "low"})]
    assert live.run(main(job_model="gemini-4-carbon")) == [("gemini-4-hydrogen", {"thinking": "low"})]


def test_a_saved_unknown_planning_model_falls_back(tmp_path):
    from voxling.core.config import load_settings

    p = tmp_path / "s.json"
    p.write_text(json.dumps({"job_model": "gemini-4-carbon"}))
    assert load_settings(p).job_model == "gemini-4-hydrogen"
    p.write_text(json.dumps({"job_model": "gemini-4-neon"}))
    assert load_settings(p).job_model == "gemini-4-neon"


def test_neon_is_booked_at_googles_price():
    from voxling.brain.prices import TEXT_PRICES, text_cost
    from voxling.core.types import Usage

    neon = TEXT_PRICES["gemini-4-neon"]
    assert (neon.input, neon.output, neon.cached) == (3.00, 15.00, 0.15)
    usd = text_cost("gemini-4-neon", Usage(input_tokens=1_000_000, output_tokens=100_000, cached_tokens=600_000))
    assert usd == pytest.approx(0.4 * 3.00 + 0.6 * 0.15 + 0.1 * 15.00)


def test_the_planning_model_is_in_settings():
    from voxling.ui import settings as page

    assert dict(page.PLANNING_MODELS) == {"gemini-4-hydrogen": "Gemini 4 Hydrogen (default)",
                                          "gemini-4-neon": "Gemini 4 Neon (more accurate, costs more)"}



# --------------------------------------------------------------------------- what the bench found


def test_the_worker_clicks_in_an_app_only_through_the_screen_worker():
    ran: list = []

    async def step(name, args):
        ran.append(name)
        return {"ok": True}

    model = ScriptModel([[call("act", lines=['click @"New expense"', 'type @"Amount" "42"'])],
                         [call("act", lines=["open \"Notepad\"", "press ctrl+s"])],
                         [call(job_worker.FINISH, ok=True, summary="ok")]])
    w = job_worker.JobWorker(model, system="S", tools=[], step=step, brain=True)
    asyncio.run(w.run("add an expense of 42 in the ledger"))
    assert ran == ["act"]  # the clicks were not run; opening an app and a key were
    assert "goes to screen_job" in json.dumps(model.seen[1][-1])
    plain = job_worker.JobWorker(ScriptModel([[call("act", lines=['click @"x"'])],
                                              [call(job_worker.FINISH, ok=True, summary="ok")]]),
                                 system="S", tools=[], step=step, brain=False)
    ran.clear()
    asyncio.run(plain.run("x"))
    assert ran == ["act"]  # the lean worker has no screen worker: as before


def test_an_act_the_user_approved_for_a_waiting_job_is_not_proof(monkeypatch):
    from voxling.brain.live import done_claim

    h = _brain(monkeypatch, ScriptModel([]), {})
    s = h.session
    s.task_outcome("waiting", "[Voxling] Outcome waiting. The job stopped before a step that needs the user's yes")
    s._note_step_state("confirm", {"ok": True})
    assert s._claim_state == done_claim.UNVERIFIED
    s._note_step_state("confirm", {"ok": True})  # only that one step
    assert s._claim_state == ""
    s._note_step_state("confirm", {"ok": True, "skill": "office.word_new", "verified": True})
    assert s._claim_state == ""


def test_the_record_tells_a_deleted_event_from_one_that_was_made():
    from voxling.brain.live.task_record import TaskRecord

    name, ok = "office.calendar_event", {"ok": True, "data": {"title": "Dummy"}}
    seen = lambda found: {"ok": True, "data": {"title": "Dummy", "found": found}}  # noqa: E731
    r = TaskRecord("events")
    r.add_step(name, {"title": "Dummy", "when": "today 10 pm"}, ok, "Make it", True)
    r.add_step(name, {"title": "Dummy", "action": "change", "when": "today 10 pm", "new_when": "today 11 pm"}, ok, "Move it", True)
    assert r.events == ["'Dummy' at today 11 pm"]
    r.add_step(name, {"title": "Dummy", "action": "delete"}, ok, "Delete it", False)
    r.add_step("office.calendar_check", {"title": "Dummy"}, seen(True), "Look", None)
    assert r.unverified == ["Delete it"] and not r.events, "found: it was not deleted"
    r.add_step("office.calendar_check", {"title": "Dummy"}, seen(False), "Look", None)
    assert not r.unverified and "Delete it" in r.verified
    r.add_step(name, {"title": "Dummy", "action": "delete"}, ok, "Delete it again", True)
    assert r.events == ["'Dummy' was deleted"]


def test_each_job_reads_the_rules_itself():
    from types import SimpleNamespace

    from voxling.brain.live.tools import LiveTools

    tools = SimpleNamespace(rules_sent={"email"})
    read = lambda: LiveTools._rules_read(tools)  # noqa: E731
    assert read() is tools.rules_sent
    token, rules = job_worker.IN_WORKER.set(True), job_worker.RULES_READ.set(set())
    try:
        assert read() == set(), "the voice has read them, this job has not"
        read().add("decks")
        assert read() == {"decks"} and tools.rules_sent == {"email"}
    finally:
        job_worker.RULES_READ.reset(rules)
        job_worker.IN_WORKER.reset(token)
