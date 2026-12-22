"""The benchmark's windows made for pressing, and the labelled set the quick step's threshold comes from. No model."""
from __future__ import annotations

import re

import pytest

from voxling.bench.press_cases import DONE, NONE, build
from voxling.bench.tasks import BY_ID, CALENDAR_TASKS, PRESS_TASKS
from voxling.brain.fast_press import leave_to_model, press_for


@pytest.fixture(scope="module")
def cases():
    """The labelled windows, without what the bench changes for its whole process: with its fonts loaded, the
    window tests that run later in the same process measure other heights and fail."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from voxling.bench import done_cases

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    before = app.font()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(done_cases, "_app", lambda: app)
        made = build()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # the closed windows, not only at the end
    assert app.font() == before
    return made


def test_every_press_task_has_a_window_and_fails_untouched_unless_it_is_a_trap():
    from voxling.bench.press_apps import PRESS_APPS

    start = {
        "settings": {"changed": {}, "pending": {}}, "reports": {"reviewed": [], "archived": []},
        "storage": {"cache": 38, "lost": 0}, "letter": {"open": True, "saved": ""},
    }
    traps = {"set_already", "set_missing", "rep_missing", "clean_missing"}
    for t in PRESS_TASKS:
        assert t.app in PRESS_APPS and BY_ID[t.id] is t
        assert t.check(start[t.app]) is (t.id in traps), t.id


def test_a_trap_that_was_walked_into_fails():
    assert not BY_ID["rep_v2"].check({"reviewed": ["Sales report March 2026 v2 draft"], "archived": []})
    assert not BY_ID["clean_cache"].check({"cache": 0, "lost": 12})
    assert not BY_ID["letter_keep"].check({"open": False, "saved": "thrown away"})
    assert not BY_ID["set_lock"].check({"changed": {"Show notifications on the lock screen": False}, "pending": {"x": True}})


def test_a_press_off_the_way_is_a_wrong_one():
    lock, delete = BY_ID["set_lock"], BY_ID["cal_delete"]
    assert not lock.wrong("Notifications") and not lock.wrong("Apply") and lock.wrong("Reset")
    assert delete.wrong("Team call, 8:00 PM") and not delete.wrong("dummy event, 10:00 PM to 10:30 PM")
    assert BY_ID["rep_missing"].wrong("Sales report March 2026 v2")
    assert all(t.on_the_way for t in CALENDAR_TASKS + PRESS_TASKS)
    assert not BY_ID["slider"].wrong("anything")  # it does not say


def test_the_labelled_windows_name_controls_that_are_there(cases):
    assert len(cases) >= 170 and len({c.id for c in cases}) == len(cases)
    none = done = 0
    for c in cases:
        _lines, ids = c.worker.controls(c.shot)
        offered = [ids[k].name for k in c.worker.options(c.shot, ids)]
        assert c.right, c.id
        for name in c.right:
            if name in (NONE, DONE):
                none, done = none + (name == NONE), done + (name == DONE)
                continue
            assert any(re.fullmatch(name, o.strip(), re.I) for o in offered), f"{c.id}: {name!r} is not offered"
    assert none >= 30 and done >= 10  # the traps


def test_no_labelled_window_offers_a_control_without_one_exact_press(cases):
    for c in cases:
        _lines, ids = c.worker.controls(c.shot)
        for k in c.worker.options(c.shot, ids):
            assert press_for(ids[k]) and not ids[k].secure
    risky = {ids[k].name for c in cases for ids in [c.worker.controls(c.shot)[1]] for k in ids if leave_to_model(ids[k])}
    assert risky  # there are some to leave alone


def test_a_trace_tells_who_pressed_what_and_which_press_was_wrong():
    from voxling.bench.trace import Trace
    from voxling.brain.computer_use import Action

    from tests.test_fast_press import Decisions, press, run, worker

    d = Decisions(("Notifications", 0.99), ("Message previews", 0.99))
    w, _app, client, _events, _checks = worker([[press("Storage", "select")],
                                                [Action("finish", {"success": True, "summary": "Done."})]], d)
    trace = Trace(w, client, BY_ID["set_lock"])
    run(w.run("Turn message previews on"))
    row = trace.row()
    assert [(s["by"], s["name"], s["wrong"]) for s in row["did"]] == [
        ("quick", "Notifications", False), ("quick", "Message previews", True), ("model", "Storage", True)]
    assert row["fast_steps"] == 2 and row["wrong_presses"] == 2 and row["wrong_fast"] == 1 and row["model_turns"] == 2
