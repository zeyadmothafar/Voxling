"""Settings > Workflows: the user's saved workflows (``brain.workflows``).

The list shows each workflow with Run and Practice. Edit opens it below the list: its name, its
steps (change the words, move a step up or down, remove one, add one), the values its {variables}
use, and Duplicate, Export and Delete. Starters add a ready-made workflow that works without new
connections. Export writes a file another PC can import; an import is checked field by field, and an
imported workflow asks before every risky step like any other.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ..brain import workflows as WF
from . import widgets as W
from .i18n import tr, tr_n

log = logging.getLogger("voxling.ui.workflows")


def _copy_name(name: str) -> str:
    return tr("{name} (copy)", name=name)  # tr: the name of a duplicated workflow


def _imported_name(name: str) -> str:
    return tr("{name} (imported)", name=name)  # tr: the name of an imported workflow whose name was taken


class WorkflowsPage(QObject):
    """Builds and runs the Workflows page inside the settings window ``win``."""

    def __init__(self, win: Any, page: QVBoxLayout, store: WF.WorkflowStore | None = None) -> None:
        super().__init__(win)
        self.win = win
        self.bridge = win.ctx.bridge
        self.store = store or WF.WorkflowStore()
        self.editing: WF.Workflow | None = None
        self._step_rows: list[dict[str, Any]] = []
        self._value_fields: dict[str, Any] = {}

        self.message = W.InlineNotice("info", "", "", closable=True)
        self.message.dismissed.connect(self.message.hide)
        page.addWidget(self.message)
        self.message.hide()

        mine = win._card(page, tr("Your workflows"))  # tr: heading of the list of the user's saved workflows
        self.empty = W.label(tr("No workflows yet. After Voxling does something for you, say \"save that as\" and a "  # tr: shown when the user has no workflows; keep the quoted words natural in your language
                                "name, or start from one of the starters below."), "muted", wrap=True)
        mine.addWidget(self.empty)
        self.list_box = QVBoxLayout()
        self.list_box.setContentsMargins(0, 0, 0, 0)
        self.list_box.setSpacing(0)
        mine.addLayout(self.list_box)
        new_line = QHBoxLayout()
        self.new_button = W.button(tr("New workflow"), "secondary")  # tr: button that starts an empty workflow
        new_line.addWidget(self.new_button)
        new_line.addStretch(1)
        mine.addLayout(new_line)

        # ---- the editor
        self.editor_card = QWidget()
        ed = QVBoxLayout(self.editor_card)
        ed.setContentsMargins(0, 0, 0, 0)
        ed.setSpacing(0)
        self.editor_heading = W.label("", "section", wrap=True)
        ed.addSpacing(12)
        ed.addWidget(self.editor_heading)
        frame, box = W.card(18, 12)
        ed.addWidget(frame)
        self.name_field = W.GlassLineEdit()
        self.name_field.setMaxLength(WF.MAX_NAME)
        self.name_field.setPlaceholderText(tr("Name, such as Morning routine"))  # tr: placeholder of a workflow's name field
        box.addWidget(W.setting_row(tr("Name"), tr("Say \"run\" and this name to start it."),  # tr: label and help of a workflow's name
                                    self.name_field, below=True))
        box.addWidget(W.separator())
        box.addWidget(W.label(tr("Steps"), "strong"))  # tr: label above a workflow's list of steps
        box.addWidget(W.label(tr("One request per step, in plain words. {date} and {time} become today's date and the "  # tr: help under a workflow's steps; keep {date}, {time} and {file} as they are
                                 "time; a word in braces such as {file} is a value you give when it runs."),
                              "muted", wrap=True))
        self.steps_box = QVBoxLayout()
        self.steps_box.setContentsMargins(0, 4, 0, 0)
        self.steps_box.setSpacing(6)
        box.addLayout(self.steps_box)
        add_line = QHBoxLayout()
        self.add_step = W.button(tr("Add step"), "ghost")  # tr: button that adds a step to a workflow
        add_line.addWidget(self.add_step)
        add_line.addStretch(1)
        box.addLayout(add_line)
        self.values_holder = QWidget()
        self.values_box = QVBoxLayout(self.values_holder)
        self.values_box.setContentsMargins(0, 0, 0, 0)
        self.values_box.setSpacing(6)
        box.addWidget(self.values_holder)
        self.error = W.label("", "caption", wrap=True)
        W.set_tone(self.error, "danger")
        self.error.hide()
        box.addWidget(self.error)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_button = W.button(tr("Save"), "primary")  # tr: saves a workflow
        self.cancel_button = W.button(tr("Cancel"), "secondary")
        self.duplicate_button = W.button(tr("Duplicate"), "ghost")  # tr: makes a copy of a workflow
        self.export_one = W.button(tr("Export"), "ghost")  # tr: saves a workflow to a file to share or keep
        self.delete_button = W.InlineConfirm(tr("Delete"), tr("Delete this workflow?"), tr("Delete"), tr("Keep"),
                                             name="ghost")
        for w in (self.save_button, self.cancel_button, self.duplicate_button, self.export_one):
            actions.addWidget(w)
        actions.addStretch(1)
        actions.addWidget(self.delete_button)
        box.addLayout(actions)
        page.addWidget(self.editor_card)
        self.editor_card.hide()

        # ---- starters
        starters = win._card(page, tr("Starters"))  # tr: heading of ready-made workflows the user can add
        rows = []
        self.starter_buttons: dict[str, Any] = {}
        for key, t in WF.TEMPLATES.items():
            add = W.button(tr("Add"), "secondary")  # tr: button that adds a ready-made workflow to the user's list
            add.setAccessibleName(tr("Add {name}", name=tr(t["name"])))  # tr: accessible name of the button that adds a starter workflow
            add.clicked.connect(lambda _=False, k=key: self.add_template(k))
            self.starter_buttons[key] = add
            rows.append(W.setting_row(tr(t["name"]), tr(t["about"]), add))
        W.add_rows(starters, *rows)

        # ---- sharing
        share = win._card(page, tr("Share and keep"))  # tr: heading: export workflows to a file and import them
        share.addWidget(W.label(tr("Export your workflows to a file to keep them or use them on another PC. An "  # tr: how export and import work
                                   "imported workflow is checked first, and it still asks before every risky step."),
                                "muted", wrap=True))
        line = QHBoxLayout()
        line.setSpacing(8)
        self.export_all = W.button(tr("Export all…"), "secondary")  # tr: button: save every workflow to one file
        self.import_button = W.button(tr("Import…"), "secondary")  # tr: button: load workflows from a file
        line.addWidget(self.export_all)
        line.addWidget(self.import_button)
        line.addStretch(1)
        share.addLayout(line)
        page.addStretch(1)

        self.new_button.clicked.connect(lambda: self.open_draft({}))
        self.add_step.clicked.connect(lambda: self._add_step_row("", focus=True))
        self.save_button.clicked.connect(self.save_editor)
        self.cancel_button.clicked.connect(self.close_editor)
        self.duplicate_button.clicked.connect(self.duplicate_current)
        self.export_one.clicked.connect(self._pick_export_one)
        self.delete_button.confirmed.connect(self.delete_current)
        self.export_all.clicked.connect(self._pick_export_all)
        self.import_button.clicked.connect(self._pick_import)
        self.bridge.workflowsChanged.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------------ the list

    def workflows(self) -> list[WF.Workflow]:
        return self.store.all()

    def refresh(self) -> None:
        if not shiboken6.isValid(self.win):
            return
        while self.list_box.count():
            item = self.list_box.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        items = self.workflows()
        self.empty.setVisible(not items)
        self.list_rows: dict[str, Any] = {}
        for i, wf in enumerate(items):
            if i:
                self.list_box.addWidget(W.separator())
            controls = QWidget()
            c = QHBoxLayout(controls)
            c.setContentsMargins(0, 0, 0, 0)
            c.setSpacing(6)
            run = W.button(tr("Run"), "primary")  # tr: button that runs a saved workflow now
            run.setAccessibleName(tr("Run {name}", name=wf.name))  # tr: accessible name of a workflow's Run button
            practice = W.button(tr("Practice"), "ghost")  # tr: button that rehearses a workflow: shows each step, changes nothing
            practice.setToolTip(tr("Shows each step without changing anything."))
            edit = W.button(tr("Edit"), "secondary")  # tr: button that opens a workflow to change it
            edit.setAccessibleName(tr("Edit {name}", name=wf.name))  # tr: accessible name of a workflow's Edit button
            for b in (run, practice, edit):
                c.addWidget(b)
            run.clicked.connect(lambda _=False, wid=wf.id: self.run(wid, False))
            practice.clicked.connect(lambda _=False, wid=wf.id: self.run(wid, True))
            edit.clicked.connect(lambda _=False, wid=wf.id: self.edit(wid))
            about = tr_n("{n} step", "{n} steps", len(wf.steps))
            first = tr(WF.describe_step(wf.steps[0])) if wf.steps else ""
            if first:
                about += "  ·  " + first[:70] + ("…" if len(first) > 70 or len(wf.steps) > 1 else "")
            row = W.setting_row(wf.name, about, controls)
            self.list_box.addWidget(row)
            self.list_rows[wf.id] = {"row": row, "run": run, "practice": practice, "edit": edit}

    def run(self, wid: str, practice: bool) -> None:
        self.bridge.workflowRunRequested.emit(wid, bool(practice))

    def show_message(self, level: str, text: str, hint: str = "") -> None:
        self.message.level = level if level in ("info", "warn", "error", "ok") else "info"
        self.message._icon.set(W.InlineNotice._GLYPHS[self.message.level], W.InlineNotice._TONES[self.message.level])
        self.message.set_text(text, hint)
        self.message.show()

    # ------------------------------------------------------------------ the editor

    def edit(self, wid: str) -> None:
        wf = self.store.get(wid)
        if wf is None:
            self.refresh()
            return
        self.editing = wf
        self._fill_editor(wf.name, list(wf.steps), dict(wf.variables), new=False)

    def open_draft(self, draft: dict) -> None:
        """A new workflow in the editor, not yet saved: ``{"name": ..., "steps": [texts]}``."""
        self.editing = None
        steps = [str(s) for s in (draft.get("steps") or []) if str(s).strip()] or [""]
        self._fill_editor(str(draft.get("name") or ""), steps, {}, new=True)

    def _fill_editor(self, name: str, steps: list, values: dict[str, str], *, new: bool) -> None:
        """``steps``: texts, or saved ``Step``s (a step keeps its condition while its words stay the same)."""
        self.editor_heading.setText(tr("New workflow") if new else tr("Edit \"{name}\"", name=name))  # tr: heading above the workflow editor
        self.name_field.setText(name)
        for row in list(self._step_rows):
            row["box"].setParent(None)
        self._step_rows = []
        for step in steps:
            if isinstance(step, WF.Step):
                self._add_step_row(step.label(), step=step)
            else:
                self._add_step_row(str(step))
        self._values = dict(values)
        self._refresh_values()
        self.error.hide()
        for w in (self.duplicate_button, self.export_one, self.delete_button):
            w.setVisible(not new)
        self.delete_button.reset()
        self.editor_card.show()
        (self.name_field if new and not name else self.save_button).setFocus(Qt.FocusReason.OtherFocusReason)
        try:
            self.win.stack.currentWidget().ensureWidgetVisible(self.editor_card)
        except Exception:
            pass

    def close_editor(self) -> None:
        self.editing = None
        self.editor_card.hide()

    def _add_step_row(self, text: str, focus: bool = False, step: WF.Step | None = None) -> None:
        if len(self._step_rows) >= WF.MAX_STEPS:
            return
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        number = W.label("", "caption")
        number.setFixedWidth(22)
        field = W.GlassLineEdit()
        field.setText(text)
        field.setMaxLength(WF.MAX_ARGS)
        field.setPlaceholderText(tr("For example: Open Excel"))  # tr: placeholder of a workflow step
        if step is not None and step.only_if.startswith("connected:"):
            field.setToolTip(tr("Only when {app} is connected", app=WF._app_name(step.only_if.split(":", 1)[1])))  # tr: a workflow step that runs only when an app connection is on
        up = W.button("↑", "ghost")
        up.setAccessibleName(tr("Move up"))  # tr: moves a workflow step up
        up.setToolTip(tr("Move up"))
        down = W.button("↓", "ghost")
        down.setAccessibleName(tr("Move down"))  # tr: moves a workflow step down
        down.setToolTip(tr("Move down"))
        remove = W.IconButton("close", tr("Remove this step"), 30)  # tr: removes a step from a workflow
        for w in (number, field, up, down, remove):
            lay.addWidget(w, 1 if w is field else 0)
        row = {"box": box, "field": field, "number": number, "up": up, "down": down, "remove": remove,
               "step": step, "text": text}
        up.clicked.connect(lambda _=False, r=row: self.move_step(r, -1))
        down.clicked.connect(lambda _=False, r=row: self.move_step(r, 1))
        remove.clicked.connect(lambda _=False, r=row: self.remove_step(r))
        field.editingFinished.connect(self._refresh_values)
        self._step_rows.append(row)
        self.steps_box.addWidget(box)
        self._renumber()
        if focus:
            field.setFocus(Qt.FocusReason.OtherFocusReason)

    def _renumber(self) -> None:
        for i, row in enumerate(self._step_rows):
            row["number"].setText(f"{i + 1}.")
            row["up"].setEnabled(i > 0)
            row["down"].setEnabled(i < len(self._step_rows) - 1)
            row["remove"].setEnabled(len(self._step_rows) > 1)

    def step_texts(self) -> list[str]:
        return [r["field"].text() for r in self._step_rows]

    def move_step(self, row: dict, offset: int) -> None:
        i = self._step_rows.index(row)
        j = max(0, min(len(self._step_rows) - 1, i + offset))
        if i == j:
            return
        self._step_rows.insert(j, self._step_rows.pop(i))
        for r in self._step_rows:
            self.steps_box.removeWidget(r["box"])
        for r in self._step_rows:
            self.steps_box.addWidget(r["box"])
        self._renumber()

    def remove_step(self, row: dict) -> None:
        if len(self._step_rows) <= 1:
            return
        self._step_rows.remove(row)
        row["box"].setParent(None)
        self._renumber()
        self._refresh_values()

    def _needed(self) -> list[str]:
        out: list[str] = []
        for text in self.step_texts():
            for v in WF._VAR.findall(text):
                if v not in WF.BUILT_IN_VARIABLES and v not in out:
                    out.append(v)
        return out

    def _refresh_values(self) -> None:
        for name, f in self._value_fields.items():
            self._values[name] = f.text()
        while self.values_box.count():
            item = self.values_box.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        self._value_fields = {}
        needed = self._needed()
        self.values_holder.setVisible(bool(needed))
        if not needed:
            return
        self.values_box.addWidget(W.separator())
        self.values_box.addWidget(W.label(tr("Values"), "strong"))  # tr: label above the values a workflow's {variables} use
        self.values_box.addWidget(W.label(tr("Used when you run it without saying them. Leave one empty to be asked "  # tr: help above a workflow's values
                                             "each time."), "muted", wrap=True))
        for name in needed:
            field = W.GlassLineEdit()
            field.setMaxLength(WF.MAX_VALUE)
            field.setText(self._values.get(name, ""))
            if name == "apps":
                field.setPlaceholderText(tr("For example: Outlook, Excel, budget.xlsx"))  # tr: placeholder: the apps and files a workflow opens
            self._value_fields[name] = field
            self.values_box.addWidget(W.setting_row("{" + name + "}", "", field, below=True))

    def _editor_steps(self) -> list[WF.Step]:
        texts = self.step_texts()
        parsed = WF.steps_from_text(texts)  # checks every step; blank ones are left out
        out, k = [], 0
        for row, text in zip(self._step_rows, texts):
            if not " ".join(text.split()):
                continue
            kept = row.get("step")
            out.append(kept if kept is not None and text == row.get("text") else parsed[k])
            k += 1
        return out

    def _editor_workflow(self) -> WF.Workflow:
        self._refresh_values()
        steps = self._editor_steps()
        values = {k: v.strip() for k, v in self._values.items() if k in self._needed()}
        base = self.editing
        wf = WF.make_workflow(self.name_field.text(), steps, source=base.source if base else "manual",
                              variables=values)
        if base is not None:
            wf.id, wf.created, wf.template = base.id, base.created, base.template
            wf.aliases = list(base.aliases)
        return wf

    def save_editor(self) -> bool:
        try:
            wf = self.store.add(self._editor_workflow())
        except WF.WorkflowError as exc:
            self.error.setText(tr(str(exc)))
            self.error.show()
            return False
        self.error.hide()
        self.close_editor()
        self.refresh()
        self.show_message("ok", tr("Saved \"{name}\".", name=wf.name),  # tr: after a workflow was saved in Settings
                          tr("Say \"run {name}\" to run it.", name=wf.name))  # tr: hint: how to run a workflow by voice
        return True

    def duplicate_current(self) -> None:
        if self.editing is None:
            return
        try:
            twin = self.store.duplicate(self.editing.id, _copy_name)
        except WF.WorkflowError as exc:
            self.show_message("warn", tr(str(exc)))
            return
        self.refresh()
        self.edit(twin.id)

    def delete_current(self) -> None:
        if self.editing is None:
            return
        name = self.editing.name
        try:
            self.store.delete(self.editing.id)
        except WF.WorkflowError as exc:  # another program holds the file: nothing was deleted
            self.show_message("warn", tr(str(exc)))
            return
        self.close_editor()
        self.refresh()
        self.show_message("info", tr("Deleted \"{name}\".", name=name))  # tr: after a workflow was deleted

    def add_template(self, key: str) -> WF.Workflow | None:
        try:
            wf = WF.make_template(key, tr)
            existing = self.store.by_name(wf.name)
            if existing is not None:
                self.edit(existing.id)
                return existing
            wf = self.store.add(wf)
        except WF.WorkflowError as exc:
            self.show_message("warn", tr(str(exc)))
            return None
        self.refresh()
        self.edit(wf.id)
        if WF.missing_values(wf):
            self.show_message("info", tr("Added \"{name}\". Fill in what it should open, then save.", name=wf.name))  # tr: after a starter that needs the user's apps was added
        else:
            self.show_message("ok", tr("Added \"{name}\".", name=wf.name))  # tr: after a starter workflow was added
        return wf

    # ------------------------------------------------------------------ export and import

    def _ask_path(self, save: bool, suggested: str = "") -> str:
        caption = tr("Export workflows") if save else tr("Import workflows")  # tr: title of the file dialog
        kinds = tr("Voxling workflows (*.voxling-workflow.json *.json)")  # tr: file type in the file dialog; keep the patterns
        start = str(Path.home() / "Documents" / suggested) if suggested else str(Path.home() / "Documents")
        if save:
            path, _ = QFileDialog.getSaveFileName(self.win, caption, start, kinds)
        else:
            path, _ = QFileDialog.getOpenFileName(self.win, caption, start, kinds)
        return path

    def _pick_export_all(self) -> None:
        path = self._ask_path(True, "workflows.voxling-workflow.json")
        if path:
            self.export_to(path, None)

    def _pick_export_one(self) -> None:
        if self.editing is None:
            return
        safe = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in self.editing.name).strip() or "workflow"
        path = self._ask_path(True, f"{safe}.voxling-workflow.json")
        if path:
            self.export_to(path, [self.editing.id])

    def _pick_import(self) -> None:
        path = self._ask_path(False)
        if path:
            self.import_from(path)

    def export_to(self, path: str | Path, ids: list[str] | None) -> bool:
        items = [w for w in self.store.all() if ids is None or w.id in ids]
        if not items:
            self.show_message("info", tr("There are no workflows to export yet."))
            return False
        try:
            WF.export_file(Path(path), items)
        except OSError as exc:
            log.warning("export failed: %s", type(exc).__name__)
            self.show_message("error", tr("Voxling could not write that file."), tr("Pick another folder."))
            return False
        self.show_message("ok", tr_n("Exported {n} workflow.", "Exported {n} workflows.", len(items)))  # tr: after exporting workflows to a file
        return True

    def import_from(self, path: str | Path) -> list[WF.Workflow]:
        try:
            raw = Path(path).read_bytes()[: WF.MAX_IMPORT_BYTES + 1]
        except OSError:
            self.show_message("error", tr("Voxling could not read that file."))
            return []
        try:
            from ..skills.base import load_all

            found = WF.parse_import(raw, registry=load_all())
            added = WF.import_into(self.store, found, _imported_name)
        except WF.WorkflowError as exc:
            self.show_message("error", tr("That file was not imported."), tr(str(exc)))  # tr: an import was refused; the reason follows
            return []
        self.refresh()
        self.bridge.workflowsChanged.emit()
        self.show_message("ok", tr_n("Imported {n} workflow.", "Imported {n} workflows.", len(added)),  # tr: after importing workflows
                          tr("Check its steps before you run it: it still asks before anything risky."))  # tr: hint after an import
        return added
