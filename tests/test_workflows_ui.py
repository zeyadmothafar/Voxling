"""Settings > Workflows and History's "Save as workflow", on Qt's offscreen platform (nothing is shown)."""
from __future__ import annotations

import json

import pytest
from PySide6.QtWidgets import QApplication

from voxling.brain import workflows as WF
from voxling.core.config import Settings
from voxling.ui import motion
from voxling.ui.bridge import AppContext, Bridge
from voxling.win.credentials import MemorySecretStore


@pytest.fixture(scope="module")
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    from voxling.ui.settings import SettingsWindow

    win = SettingsWindow(AppContext(settings=Settings(), secrets=MemorySecretStore(), bridge=Bridge()))
    win.open_page("workflows")
    yield win
    win.close()
    win.deleteLater()
    app.processEvents()


def _store():
    return WF.WorkflowStore()


def test_the_page_lists_runs_and_rehearses(app, window):
    page = window.workflows
    assert window.page() == "workflows"
    assert page.empty.isVisibleTo(window)
    wf = _store().add(WF.make_workflow("Morning routine", WF.steps_from_text(["Open Outlook", "Open Excel"])))
    window.bridge.workflowsChanged.emit()
    app.processEvents()
    assert not page.empty.isVisibleTo(window) and wf.id in page.list_rows
    runs = []
    window.bridge.workflowRunRequested.connect(lambda wid, practice: runs.append((wid, practice)))
    page.list_rows[wf.id]["run"].click()
    page.list_rows[wf.id]["practice"].click()
    assert runs == [(wf.id, False), (wf.id, True)]


def test_edit_rename_reorder_remove_and_add_steps(app, window):
    page = window.workflows
    wf = _store().add(WF.make_workflow("Mornings", WF.steps_from_text(["Open Outlook", "Open Excel", "Open Teams"])))
    page.refresh()
    page.list_rows[wf.id]["edit"].click()
    assert page.editor_card.isVisibleTo(window) and page.step_texts() == ["Open Outlook", "Open Excel", "Open Teams"]
    page.name_field.setText("Morning routine")
    rows = page._step_rows
    page.move_step(rows[2], -1)  # Teams up one
    assert page.step_texts() == ["Open Outlook", "Open Teams", "Open Excel"]
    rows[0]["remove"].click()
    assert page.step_texts() == ["Open Teams", "Open Excel"]
    page.add_step.click()
    page._step_rows[-1]["field"].setText("Open {file}")
    page._refresh_values()
    assert list(page._value_fields) == ["file"]
    page._value_fields["file"].setText("Documents\\budget.xlsx")
    assert page.save_editor()
    saved = _store().get(wf.id)
    assert saved.name == "Morning routine"
    assert [s.label() for s in saved.steps] == ["Open Teams", "Open Excel", "Open {file}"]
    assert saved.variables == {"file": "Documents\\budget.xlsx"}
    assert not page.editor_card.isVisibleTo(window)


def test_bad_steps_are_explained_not_saved(app, window):
    page = window.workflows
    page.open_draft({"name": "Leaky", "steps": ["Type sk-abcdefghijklmnopqrstuvwxyz0123456789"]})
    assert not page.save_editor()
    assert page.error.isVisibleTo(window) and "key" in page.error.text()
    assert _store().all() == []


def test_duplicate_and_delete(app, window):
    page = window.workflows
    wf = _store().add(WF.make_workflow("Focus", WF.steps_from_text(["Mute the sound"])))
    page.refresh()
    page.edit(wf.id)
    page.duplicate_current()
    names = [w.name for w in _store().all()]
    assert names == ["Focus", "Focus (copy)"] and page.editing.name == "Focus (copy)"
    page.delete_button.trigger.click()
    page.delete_button.confirm.click()
    assert [w.name for w in _store().all()] == ["Focus"]


def test_starters_keep_their_conditions(app, window):
    page = window.workflows
    added = page.add_template("workday")
    assert added is not None and page.editing.id == added.id
    assert list(page._value_fields) == ["apps"]
    page._value_fields["apps"].setText("Outlook, Excel")
    assert page.save_editor()
    saved = _store().get(added.id)
    assert saved.variables == {"apps": "Outlook, Excel"} and saved.steps[1].only_if == "connected:todoist"
    assert page.add_template("workday").id == added.id  # not twice
    tidy = page.add_template("tidy")
    assert tidy.steps[0].skill == "files.sort_desktop"


def test_export_then_import_and_a_tampered_file(app, window, tmp_path):
    page = window.workflows
    _store().add(WF.make_workflow("Focus", WF.steps_from_text(["Mute the sound", "Open Notepad"])))
    path = tmp_path / "mine.voxling-workflow.json"
    assert page.export_to(path, None)
    added = page.import_from(path)
    assert [w.name for w in added] == ["Focus (imported)"] and added[0].source == "imported"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["workflows"][0]["steps"][0]["text"] = "Delete my Documents folder"
    bad = tmp_path / "bad.voxling-workflow.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    assert page.import_from(bad) == []
    assert page.message.isVisibleTo(window) and page.message.level == "error"
    assert len(_store().all()) == 2


def test_history_offers_save_as_workflow(app, tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    from voxling.brain.history import RunLog
    from voxling.ui.history import HistoryWindow

    log = RunLog("tidy my desktop", "background", "openai:x")
    log.event("step", raw='do files.sort_desktop {"by": "type"}', ok=True)
    log.close("done", "Sorted")
    failed = RunLog("send the report", "background", "openai:x")
    failed.close("failed", "No")
    win = HistoryWindow(AppContext(settings=Settings(), secrets=MemorySecretStore(), bridge=Bridge()))
    try:
        drafts = []
        win.saveAsWorkflow.connect(drafts.append)
        rows = {r.title: i for i, r in enumerate(win.runs())}
        win.list.setCurrentRow(rows["send the report"])
        assert not win.save_workflow.isVisibleTo(win)  # a failed run is not offered
        win.list.setCurrentRow(rows["tidy my desktop"])
        assert win.save_workflow.isVisibleTo(win)
        win.save_workflow.click()
        assert drafts and drafts[0]["name"] == "tidy my desktop"
        assert drafts[0]["steps"] == ['files.sort_desktop {"by": "type"}']
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_the_question_pill_says_go_on():
    from voxling.ui.overlay_pill import primary_text

    assert primary_text("workflow") == "Go on" and primary_text("risk") == "Allow"


def test_deleting_while_the_file_is_locked_says_so_and_keeps_the_workflow(app, window, monkeypatch):
    page = window.workflows
    added = page.add_template("workday")
    page.edit(added.id)
    told = []
    monkeypatch.setattr(page, "show_message", lambda level, text, hint="": told.append((level, text)))

    def locked(_wid):
        raise WF.WorkflowError("Another program is using the file.")

    monkeypatch.setattr(page.store, "delete", locked)
    page.delete_current()
    assert told == [("warn", "Another program is using the file.")]
    assert page.editing is not None and page.store.get(added.id) is not None
