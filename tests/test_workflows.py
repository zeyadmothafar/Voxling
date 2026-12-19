"""Workflows (brain/workflows.py, workflow_control.py, live/workflow_tool.py): saved, run, checked.

Everything runs on fakes in a temporary VOXLING_HOME: no screen, no input, no model, no real files.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from voxling.brain import workflows as WF
from voxling.brain.history import list_runs, read_run
from voxling.skills.base import FunctionSkill, Risk, SkillResult

from .test_brain_loop import make


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def run(coro):
    return asyncio.run(coro)


def wf_of(name, *steps, **kw):
    return WF.make_workflow(name, WF.steps_from_text(list(steps)), **kw)


# --------------------------------------------------------------------------- storage


def test_storage_round_trip(tmp_path):
    store = WF.WorkflowStore()
    a = store.add(wf_of("Morning routine", "Open Outlook", 'do files.sort_desktop {"by": "type"}',
                        "Open {file}", variables={"file": "Documents\\budget.xlsx"}))
    b = store.add(wf_of("End of day", "Close my apps"))
    assert store.path == tmp_path / "data" / "workflows.json"
    again = WF.WorkflowStore().all()  # a fresh reader sees exactly what was kept
    assert [w.name for w in again] == ["Morning routine", "End of day"]
    first = again[0]
    assert [s.kind for s in first.steps] == ["request", "skill", "request"]
    assert first.steps[1].skill == "files.sort_desktop" and first.steps[1].args == {"by": "type"}
    assert first.variables == {"file": "Documents\\budget.xlsx"} and first.needed() == ["file"]
    assert first.to_dict() == a.to_dict()

    store.rename(a.id, "Mornings")
    assert store.get(a.id).name == "Mornings"
    twin = store.duplicate(a.id)
    assert twin.name == "Mornings (copy)" and twin.id != a.id and len(twin.steps) == 3
    store.move(b.id, -5)
    assert [w.name for w in store.all()][0] == "End of day"
    assert store.delete(twin.id) and not store.delete(twin.id)
    with pytest.raises(WF.WorkflowError):
        store.add(wf_of("mornings", "Open Excel"))  # names are compared without case


def test_never_keeps_keys_or_secrets():
    with pytest.raises(WF.WorkflowError):
        wf_of("Leaky", "Type my key sk-abcdefghijklmnopqrstuvwxyz0123456789 into the field")
    with pytest.raises(WF.WorkflowError):
        WF.step_from_dict({"kind": "skill", "skill": "web.login", "args": {"password": "hunter2"}}, 1)
    with pytest.raises(WF.WorkflowError):
        WF.step_from_dict({"kind": "request", "text": "x" * (WF.MAX_TEXT + 1)}, 1)  # not a page of screen text


def test_a_broken_entry_in_the_file_is_left_out(tmp_path):
    store = WF.WorkflowStore()
    store.add(wf_of("Good", "Open Excel"))
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    raw["workflows"].append({"name": "", "steps": []})
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    assert [w.name for w in store.all()] == ["Good"]


# --------------------------------------------------------------------------- export and import


def _skills():
    return {"files.sort_desktop": FunctionSkill(
        "files.sort_desktop", "Sort the desktop.",
        {"type": "object", "properties": {"by": {"type": "string", "enum": ["name", "type"]}},
         "additionalProperties": False}, None)}


def test_export_and_import(tmp_path):
    store = WF.WorkflowStore()
    store.add(wf_of("Tidy", 'do files.sort_desktop {"by": "type"}'))
    store.add(wf_of("Report", "Open {file}", variables={"file": "report.docx"}))
    path = tmp_path / "out.voxling-workflow.json"
    WF.export_file(path, store.all())
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == "voxling-workflow" and "id" not in data["workflows"][0]

    found = WF.parse_import(path.read_bytes(), registry=_skills())
    assert [w.name for w in found] == ["Tidy", "Report"] and all(w.source == "imported" for w in found)
    added = WF.import_into(store, found, lambda n: f"{n} (imported)")
    assert [w.name for w in added] == ["Tidy (imported)", "Report (imported)"]  # taken names are kept apart


def _tampered(data, change):
    data = json.loads(json.dumps(data))
    change(data)
    return json.dumps(data)


def _resealed(data, change):
    """A change with the checksum made again: only the field checks can catch it."""
    data = json.loads(json.dumps(data))
    change(data)
    data["check"] = WF._check_of(data["workflows"])
    return json.dumps(data)


def test_import_rejects_a_tampered_file():
    data = WF.export_data([wf_of("Tidy", 'do files.sort_desktop {"by": "type"}'), wf_of("Mail", "Open Outlook")])
    assert WF.parse_import(json.dumps(data), registry=_skills())

    def edit_text(d):
        d["workflows"][1]["steps"][0]["text"] = "Delete everything in Documents"

    with pytest.raises(WF.WorkflowError, match="changed after it was exported"):
        WF.parse_import(_tampered(data, edit_text))
    # Fields that would skip a question are not part of the format: refused even with a new checksum.
    for change in (
        lambda d: d["workflows"][0]["steps"][0].update(confirmed=True),
        lambda d: d["workflows"][0]["steps"][0].update(approved=True),
        lambda d: d["workflows"][0].update(trusted=True),
        lambda d: d["workflows"][0].update(mode="drive"),
        lambda d: d["workflows"][1]["steps"].append({"kind": "command", "text": "click 10 10"}),
        lambda d: d["workflows"][0]["steps"][0]["args"].update(by="everything"),  # does not fit the skill
        lambda d: d["workflows"][1]["steps"][0].update(text="Paste sk-abcdefghijklmnopqrstuvwxyz0123456789"),
        lambda d: d["workflows"][0].update(id="abcd1234"),
    ):
        with pytest.raises(WF.WorkflowError):
            WF.parse_import(_resealed(data, change), registry=_skills())
    with pytest.raises(WF.WorkflowError):
        WF.parse_import(_tampered(data, lambda d: d.update(skip_confirmations=True)))
    with pytest.raises(WF.WorkflowError):
        WF.parse_import(b"not json at all")
    with pytest.raises(WF.WorkflowError):
        WF.parse_import(json.dumps({"format": "something-else", "workflows": []}))


# --------------------------------------------------------------------------- names and phrases


def test_run_phrases_in_every_language():
    items = [wf_of("Morning routine", "Open Excel"), wf_of("روتين الصباح", "افتح إكسل"),
             wf_of("Rutina de la mañana", "Abre Excel"), wf_of("Routine du matin", "Ouvre Excel"),
             wf_of("Ochtendroutine", "Open Excel"), wf_of("Report", "Open {file}")]
    cases = {
        "start my morning routine": "Morning routine",
        "Please run the Morning Routine workflow.": "Morning routine",
        "شغّل روتين الصباح": "روتين الصباح",
        "ابدأ روتين الصباح": "روتين الصباح",
        "inicia mi rutina de la mañana": "Rutina de la mañana",
        "ejecuta la rutina de la manana": "Rutina de la mañana",
        "lance ma routine du matin": "Routine du matin",
        "démarre ma routine du matin": "Routine du matin",
        "voer mijn ochtendroutine uit": "Ochtendroutine",
        "start de ochtendroutine": "Ochtendroutine",
    }
    for said, name in cases.items():
        got = WF.match_run(said, items)
        assert got is not None and got.workflow.name == name and not got.practice, said
    practice = WF.match_run("practice my morning routine", items)
    assert practice is not None and practice.practice
    assert WF.match_run("تدرب على روتين الصباح", items).practice
    with_value = WF.match_run("run report with file Budget.xlsx", items)
    assert with_value is not None and with_value.values == {"file": "Budget.xlsx"}
    # Only a saved name counts: ordinary requests stay ordinary.
    for said in ("start Excel", "open my morning routine", "run", "start the timer"):
        assert WF.match_run(said, items) is None, said


def test_starter_names_match_in_every_language():
    from voxling.ui.i18n import load_catalogue

    items = [WF.make_template("workday", variables={"apps": "Outlook"}), WF.make_template("tidy")]
    assert WF.match_run("start my workday", items).workflow.template == "workday"
    assert WF.match_run("empieza mi jornada", items).workflow.template == "workday"  # "Empezar mi jornada"
    assert WF.match_run("ابدأ يوم عملي", items).workflow.template == "workday"
    for code in ("ar", "es", "fr", "nl"):
        name = load_catalogue(code).get("Tidy my desktop")
        assert name, code
        got = WF.match_run(f"run {name}", items)
        assert got is not None and got.workflow.template == "tidy", code


def test_save_phrases():
    assert WF.match_save("save that as my morning routine").name == "morning routine"
    assert WF.match_save("save that as a workflow called Weekly review").name == "Weekly review"
    assert WF.match_save("احفظ هذا باسم روتين الصباح").name == "روتين الصباح"
    assert WF.match_save("guarda eso como rutina de noche").name == "rutina de noche"
    assert WF.match_save("enregistre ça comme routine du soir").name == "routine du soir"
    assert WF.match_save("sla dat op als avondroutine").name == "avondroutine"
    # Saving a document stays a request for the planner.
    for said in ("save this as PDF", "save that as PDF", "save it as report.docx", "احفظ كل الملفات",
                 "save this as my resume"):
        assert WF.match_save(said) is None, said


def test_description_becomes_steps():
    got = WF.match_save("make a workflow called Monday that opens Excel, then opens budget.xlsx, then shows "
                        "my Todoist tasks")
    assert got.name == "Monday" and got.steps == ["Open Excel", "Open budget.xlsx", "Show my Todoist tasks"]
    assert WF.match_save("create a routine named Focus: mute the sound; open Notepad and Word").steps == [
        "Mute the sound", "Open Notepad and Word"]
    assert WF.match_save("اعمل روتين اسمه المساء: افتح إكسل ثم افتح وورد").steps == ["افتح إكسل", "افتح وورد"]
    assert WF.match_save("crea un flujo llamado Lunes que abre Excel, luego abre Word").steps == ["Abre Excel",
                                                                                                  "Abre Word"]
    assert WF.match_save("crée une routine appelée Lundi qui ouvre Excel, puis ouvre Word").name == "Lundi"
    assert WF.split_description("opens Excel, Word and Outlook, then budget.xlsx") == [
        "Open Excel, Word and Outlook", "Open budget.xlsx"]


def test_variables_are_filled():
    wf = wf_of("Notes", "Make a document called notes {date}", "Open {file}")
    assert WF.missing_values(wf) == ["file"]
    assert WF.missing_values(wf, {"file": "a.txt"}) == []
    values = WF.values_for(wf, {"file": "a.txt"}, now=time.mktime((2026, 12, 18, 9, 30, 0, 0, 0, -1)))
    assert WF.filled(wf.steps[0], values).text == "Make a document called notes 2026-12-18"
    assert WF.filled(wf.steps[1], values).text == "Open a.txt"


# --------------------------------------------------------------------------- from a finished job


def test_steps_from_a_finished_job():
    planned = [{"kind": "start", "title": "search for Jev", "provider": "openai:x"},
               {"kind": "step", "raw": 'type #2 "Jev"', "ok": True}, {"kind": "step", "raw": "click #1", "ok": True},
               {"kind": "end", "state": "done"}]
    assert [s.label() for s in WF.steps_from_run(planned)] == ["search for Jev"]  # clicks: the request again
    skills = [{"kind": "start", "title": "tidy up", "provider": "openai:x"},
              {"kind": "step", "raw": 'do files.sort_desktop {"by": "type"}', "ok": True},
              {"kind": "step", "raw": 'done "Sorted"', "ok": True}]
    got = WF.steps_from_run(skills)
    assert [(s.kind, s.skill, s.args) for s in got] == [("skill", "files.sort_desktop", {"by": "type"})]
    live = [{"kind": "start", "title": "open excel", "provider": "gemini-live"},
            {"kind": "heard", "text": "open Excel please"}, {"kind": "say", "text": "Opening it."},
            {"kind": "heard", "text": "yes"}, {"kind": "heard", "text": "then open my budget file"},
            {"kind": "heard", "text": "save that as my morning routine"}]
    assert [s.label() for s in WF.steps_from_run(live)] == ["open Excel please", "then open my budget file"]


class _Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args)


class _Bridge:
    def __init__(self):
        for name in ("notice", "workflowsChanged", "busyChanged", "historyChanged", "showOnboardingRequested",
                     "companionState"):
            setattr(self, name, _Signal())


class _Controller:
    """What WorkflowControl uses of the controller."""

    def __init__(self, brain, settings):
        self.brain = brain
        self.settings = settings
        self.bridge = _Bridge()
        self.events = brain.d.events
        self.started = []
        self.asked = []
        self.answer = False
        self.loop = None

    def live_running(self):
        return False

    def _paid(self, provider_spec=None):
        return False  # a fake model: costs nothing

    def _spending_blocked(self):
        return False

    def _idle_later(self, delay=4.0):
        pass

    async def _confirm(self, request):
        self.asked.append(request)
        return self.answer

    async def _start_task(self, request, mode, lines, provider_spec=None, gen=None, job=None):
        self.started.append((request, mode))
        await job(mode)


def _control(turns, **kw):
    from voxling.workflow_control import WorkflowControl

    brain, *_rest = make(turns, **kw)
    s = brain.d.settings
    s.provider = "fake:"
    c = _Controller(brain, s)
    return WorkflowControl(c), c, brain


def test_save_that_keeps_the_job_that_just_finished():
    from voxling.brain.loop import Outcome

    ctl, c, _brain = _control([['done "ok"']])
    assert not run(ctl.handle_typed("save that as my morning routine"))  # nothing finished yet: the planner's
    ctl.note_finished("open Outlook and my budget", Outcome("done", "Opened"))
    assert run(ctl.handle_typed("save that as my morning routine"))
    saved = WF.WorkflowStore().by_name("Morning routine")
    assert saved is not None and saved.name == "Morning routine" and saved.source == "job"
    assert [s.label() for s in saved.steps] == ["open Outlook and my budget"]
    assert c.bridge.workflowsChanged.calls and c.bridge.notice.calls[-1][0] == "info"
    ctl.note_finished("something", Outcome("failed", "no"))
    assert not run(ctl.handle_typed("save that as other"))  # a failed job is not offered for saving


def test_save_from_a_description():
    ctl, c, _brain = _control([['done "ok"']])
    assert run(ctl.handle_typed("make a workflow called Focus that mutes the sound, then opens Notepad"))
    saved = WF.WorkflowStore().by_name("Focus")
    assert [s.label() for s in saved.steps] == ["Mute the sound", "Open Notepad"] and saved.source == "description"


def test_practice_saves_nothing():
    ctl, c, _brain = _control([['done "ok"']])
    c.settings.mode = "dry-run"
    assert run(ctl.handle_typed("make a workflow called Focus that mutes the sound"))
    assert WF.WorkflowStore().all() == []
    assert "Practice" in c.bridge.notice.calls[-1][1]


# --------------------------------------------------------------------------- running


def _risky_skills(calls):
    async def remove(args, ctx):
        calls.append(("remove", dict(args)))
        return SkillResult(True, "Moved it to the Recycle Bin.")

    async def tidy(args, ctx):
        calls.append(("tidy", dict(args)))
        return SkillResult(True, "Sorted the desktop.")

    return {
        "files.remove": FunctionSkill(
            "files.remove", "Move a file to the Recycle Bin.",
            {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}, remove,
            describe_fn=lambda a: f"Move {a.get('path')} to the Recycle Bin",
            risk_fn=lambda a, ctx: Risk("confirm", "This deletes a file.", "delete")),
        "files.sort_desktop": FunctionSkill(
            "files.sort_desktop", "Sort the desktop.", {"type": "object", "properties": {"by": {"type": "string"}}},
            tidy, describe_fn=lambda a: "Sort the desktop"),
    }


def test_runs_steps_in_order_and_risky_steps_still_ask():
    calls = []
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["click #1"], ['done "Searched"'], ['done "Opened the report"']], skills=_risky_skills(calls))
    wf = wf_of("Clean up", "search for Jev", 'do files.remove {"path": "old.txt"}',
               'do files.sort_desktop {"by": "type"}', "open the report")
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background").run())
    assert out.state == "done" and out.failed_step is None
    assert [r.state for r in out.steps] == ["ok", "ok", "ok", "ok"]
    # the requests went to the planner in order, the skills ran in order, and the delete asked first
    assert [m[1].text.count("search for Jev") > 0 for m in planner.messages][:1] == [True]
    assert "open the report" in planner.messages[-1][1].text
    assert [k for k, _ in calls] == ["remove", "tidy"]
    assert len(ev.confirms) == 1 and ev.confirms[0]["kind"] == "delete"
    # The panel saw only the workflow's own view, step by step; the orb said which step.
    ids = {t["id"] for t in ev.tasks}
    assert len(ids) == 1 and ids.pop().startswith("wf-")
    assert ev.tasks[-1]["state"] == "done" and len(ev.tasks[-1]["steps"]) == 4


def test_a_declined_step_stops_and_says_which_and_why():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], approve=False, skills=_risky_skills(calls))
    wf = wf_of("Clean up", 'do files.sort_desktop {"by": "type"}', 'do files.remove {"path": "a.txt"}',
               'do files.sort_desktop {"by": "name"}')
    asked = []

    async def no(n, step, why):
        asked.append((n, step, why))
        return False

    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background",
                             ask_continue=no).run())
    assert out.state == "failed" and out.failed_step == 2
    assert [r.state for r in out.steps] == ["ok", "failed", "skipped"]
    assert asked and asked[0][0] == 2 and asked[0][1] == out.steps[1].text and asked[0][2]
    assert "step 2 of 3" in out.summary and [k for k, _ in calls] == ["tidy"]
    assert ev.tasks[-1]["state"] == "failed"


def test_a_failed_step_can_go_on_when_the_user_says_so():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], approve=False, skills=_risky_skills(calls))
    wf = wf_of("Clean up", 'do files.remove {"path": "a.txt"}', 'do files.sort_desktop {"by": "type"}')

    async def yes(n, step, why):
        return True

    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background",
                             ask_continue=yes).run())
    assert out.state == "done" and [r.state for r in out.steps] == ["failed", "ok"]
    assert [k for k, _ in calls] == ["tidy"]


def test_continue_from_a_later_step_and_stop_between_steps():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], skills=_risky_skills(calls))
    wf = wf_of("Two", 'do files.sort_desktop {"by": "name"}', 'do files.sort_desktop {"by": "type"}')
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background",
                             start_at=2).run())
    assert out.state == "done" and calls == [("tidy", {"by": "type"})]
    stops = iter([False, True])
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background",
                             should_stop=lambda: next(stops)).run())
    assert out.state == "interrupted" and len(calls) == 2


def test_practice_rehearses_and_changes_nothing():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "Would open the report"']], skills=_risky_skills(calls))
    wf = wf_of("Clean up", 'do files.remove {"path": "a.txt"}', "open the report")
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="dry-run").run())
    assert out.state == "done" and out.practice and "Practice" in out.summary
    assert calls == []  # nothing ran for real
    assert "(Practice)" in ev.tasks[-1]["title"]


def test_a_step_waits_for_its_app_connection():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], skills=_risky_skills(calls))
    wf = WF.make_template("workday", variables={"apps": "Outlook"})
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background",
                             connected=lambda app: False).run())
    assert out.state == "done" and [r.state for r in out.steps] == ["ok", "skipped"]
    assert "Todoist" in out.steps[1].detail
    assert "Open Outlook" in planner.messages[0][1].text


def test_one_history_entry_for_a_workflow():
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], skills=_risky_skills(calls))
    brain.d.settings.history_enabled = True
    wf = wf_of("Tidy twice", 'do files.sort_desktop {"by": "name"}', 'do files.sort_desktop {"by": "type"}')
    run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background").run())
    runs = list_runs()
    assert len(runs) == 1 and runs[0].title == "Tidy twice" and runs[0].state == "done" and runs[0].steps == 2
    rows = read_run(runs[0].path)
    texts = [WF.describe_step(s) for s in wf.steps]
    assert [r["raw"] for r in rows if r["kind"] == "step"] == [f"1. {texts[0]}", f"2. {texts[1]}"]
    # saving that run again gives its steps back
    assert [s.label() for s in WF.steps_from_run(rows)] == texts


def test_typed_run_and_continue_question():
    calls = []
    ctl, c, brain = _control([['done "x"']], approve=False, skills=_risky_skills(calls))
    WF.WorkflowStore().add(wf_of("Clean up", 'do files.remove {"path": "a.txt"}', 'do files.sort_desktop {}'))
    assert run(ctl.handle_typed("run clean up"))
    assert c.started == [("Clean up", c.settings.mode)]
    assert c.asked and c.asked[0]["kind"] == "workflow" and "Step 1" in c.asked[0]["title"]
    assert calls == []  # the user said no to the risky step and to going on
    assert run(ctl.handle_typed("practice clean up"))
    assert c.started[-1] == ("Clean up", "dry-run")


def test_typed_run_needs_its_values_first():
    ctl, c, _brain = _control([['done "x"']])
    WF.WorkflowStore().add(wf_of("Report", "Open {file}"))
    assert run(ctl.handle_typed("run report"))
    assert c.started == [] and "{file}" in c.bridge.notice.calls[-1][1]


# --------------------------------------------------------------------------- the live tool


class _Host:
    def __init__(self, brain, events):
        self.deps = type("D", (), {"brain": brain, "events": events})()
        self.halted = False
        self.notes = []
        self.ended = []
        self.now = 1000.0

    def clock(self):
        return self.now

    def note(self, text):
        self.notes.append(text)


class _Tools:
    def __init__(self, brain, events, settings):
        from voxling.skills.runner import DraftTracker

        self.h = _Host(brain, events)
        self.settings = settings
        self.job = None
        self.job_text = ""
        self.job_started = 0.0
        self.job_last = ""
        self.screen_running = False
        self.last_user_line = None
        self.skills = type("S", (), {"drafts": DraftTracker("x")})()

    @property
    def job_running(self):
        return self.job is not None and not self.job.done()

    async def drop_pending(self, why):
        pass

    def _ended(self, state):
        self.h.ended.append(state)


def test_live_tool_lists_saves_and_runs():
    from voxling.brain.live.workflow_tool import LiveWorkflows, workflow_spec

    assert workflow_spec().name == "workflow"
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], skills=_risky_skills(calls))
    tools = _Tools(brain, ev, brain.d.settings)
    lw = LiveWorkflows(tools)

    async def go():
        assert (await lw.call({"op": "list"}))["workflows"] == []
        refused = await lw.call({"op": "save", "name": "tidy", "steps": ["do files.sort_desktop {}"]})
        assert refused["ok"] is False  # the user has not asked for anything
        tools.last_user_line = ("save that as tidy", tools.h.now)
        saved = await lw.call({"op": "save", "name": "tidy", "steps": ['do files.sort_desktop {"by": "type"}']})
        assert saved["ok"] and saved["saved"] == "Tidy"
        listed = await lw.call({"op": "list"})
        assert listed["workflows"][0]["name"] == "Tidy"
        missing = await lw.call({"op": "run", "name": "nothing like it"})
        assert missing["started"] is False and "Tidy" in missing["workflows"]
        started = await lw.call({"op": "run", "name": "tidy"})
        assert started["started"]
        await tools.job
        assert calls == [("tidy", {"by": "type"})]
        assert tools.h.ended == ["done"] and "finished" in tools.h.notes[-1]
        tools.h.now += 1000  # long after the user's last line: never unattended
        assert (await lw.call({"op": "run", "name": "tidy"}))["started"] is False

    run(go())


def test_live_tool_reports_the_failed_step_and_can_go_on():
    from voxling.brain.live.workflow_tool import LiveWorkflows

    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], approve=False, skills=_risky_skills(calls))
    tools = _Tools(brain, ev, brain.d.settings)
    tools.last_user_line = ("run clean up", tools.h.now)
    lw = LiveWorkflows(tools)
    WF.WorkflowStore().add(wf_of("Clean up", 'do files.remove {"path": "a.txt"}', 'do files.sort_desktop {}'))

    async def go():
        await lw.call({"op": "run", "name": "clean up"})
        await tools.job
        assert "step 1 of 2" in tools.h.notes[-1] and "from_step 2" in tools.h.notes[-1]
        assert tools.h.ended == ["failed"]
        await lw.call({"op": "run", "name": "clean up", "from_step": 2})
        await tools.job
        assert calls == [("tidy", {})] and tools.h.ended[-1] == "done"

    run(go())


def test_live_conversation_offers_the_tool_and_the_rule():
    from voxling.brain.live import tools as T
    from voxling.brain.live.workflow_tool import INSTRUCTION

    assert "workflow" in T._TOOL_NAMES
    assert "at most once in a conversation" in INSTRUCTION and "never on a schedule" in INSTRUCTION


# --------------------------------------------------------------------------- v0.2.0: spending, apps, sharing


def _excel_skill(calls):
    async def save(args, ctx):
        calls.append(("excel_save", dict(args)))
        return SkillResult(True, "Saved the workbook.")

    return {"office.excel_save": FunctionSkill(
        "office.excel_save", "Save a workbook.", {"type": "object", "properties": {}}, save,
        describe_fn=lambda a: "Save the workbook")}


def _gate_with_apps(brain, permissions, layers=()):
    from voxling.core.safety import SafetyGate

    from .test_access import make_access

    s = brain.d.settings
    s.app_permissions = dict(permissions)
    access, _stack = make_access(list(layers), s)
    brain.d.gate = SafetyGate(confirmations=True, access=access)
    return access


@pytest.mark.parametrize("level", ["block", "ask"])
def test_settings_apps_permissions_apply_to_workflow_steps(level):
    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], approve=False, skills=_excel_skill(calls))
    _gate_with_apps(brain, {"excel": level})
    wf = wf_of("Save it", "do office.excel_save {}")
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background").run())
    assert out.state == "failed" and calls == []
    if level == "ask":
        assert ev.confirms and ev.confirms[0]["kind"] == "app"  # "Ask first" asks; the user said no
    else:
        assert ev.confirms == [] and "Settings > Apps" in out.reason


def test_one_window_sharing_applies_to_workflow_steps():
    from voxling.core.access import Layer

    calls = []
    brain, *_r, ev, planner, _ = make([['done "x"']], skills=_excel_skill(calls))
    shared = Layer(hwnd=7, pid=7, app="notepad", title="notes - Notepad", rect=(0, 0, 400, 300))
    access = _gate_with_apps(brain, {}, [shared])
    access.share(shared)
    assert access.shared is not None
    wf = wf_of("Save it", "do office.excel_save {}")
    out = run(WF.WorkflowRun(wf, brain=brain, events=ev, settings=brain.d.settings, mode="background").run())
    assert out.state == "failed" and calls == []


def test_a_used_up_spending_limit_does_not_start_a_paid_workflow():
    ctl, c, _brain = _control([['done "x"']])
    WF.WorkflowStore().add(wf_of("Morning", "Open Outlook"))
    c._paid = lambda spec=None: True
    c._spending_blocked = lambda: True
    assert run(ctl.handle_typed("run morning"))
    assert c.started == []
    # skill calls alone cost nothing: they still run
    WF.WorkflowStore().add(wf_of("Tidy", 'do files.sort_desktop {"by": "type"}'))
    assert run(ctl.handle_typed("run tidy")) and c.started == [("Tidy", c.settings.mode)]


def test_reaching_the_spending_limit_ends_the_workflow_clearly():
    from voxling.core.spending import Status

    ctl, c, brain = _control([['done "x"']])
    stopped = []
    brain.stop = lambda: stopped.append(True)

    class _Watch:
        def __init__(self):
            self.items = [Status("warn", "day", 1.0, 0.8), Status("over", "day", 1.0, 1.0)]

        def take(self):
            return self.items.pop(0) if self.items else None

    hit = []
    ctl._on_spending(_Watch(), hit)
    assert hit and stopped == [True] and len(c.bridge.notice.calls) == 2

    # The run that sees it: the step in flight was stopped, and the end says why.
    brain2, *_r, ev, planner, _ = make([['done "x"']])
    wf = wf_of("Morning", "Open Outlook", "Open Excel")
    reasons = iter([False, "your spending limit was reached"])
    out = run(WF.WorkflowRun(wf, brain=brain2, events=ev, settings=brain2.d.settings, mode="background",
                             should_stop=lambda: next(reasons, "your spending limit was reached")).run())
    assert out.state == "interrupted" and out.failed_step == 2
    assert "spending limit" in out.summary and "step 2 of 2" in out.summary
    assert ev.tasks[-1]["state"] == "stopped" and "spending limit" in ev.tasks[-1]["summary"]
