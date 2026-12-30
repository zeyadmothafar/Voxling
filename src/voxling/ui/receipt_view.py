"""The receipt of a job (``voxling.brain.receipt``), shown as a compact list.

In the panel it sits under the last message: inside the task card for a typed job, in its own card for a
Live request. The History window shows the same list for a run, without the Undo button (only the last job
can be undone, from the panel or by saying "Undo that").

Rows: what changed (a check mark when a read-back or a check confirmed it, else "not confirmed"; "can't be
undone" where nothing can put it back; "done without asking (Allow everything)" where Allow everything skipped
its question; "done without asking: you allowed this for good" where it ran on a permission of the user's own,
``core.standing``), steps that changed nothing and ran on such a permission, what was not done and why, and where
the result is. In Practice it
says what Voxling would have done, and lists nothing as changed. Texts written by the brain in English are shown
in the interface language where a catalogue entry exists (the skills' own sentences usually have none).
"""
from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..core import allow_all, standing
from . import widgets as W
from .i18n import tr, tr_n

MAX_ROWS = 6  # rows of each kind shown; the rest are counted


def _own_direction(label, text: str) -> None:
    """A path or a sentence in another script keeps its own direction."""
    try:
        from .panel import _own_direction as own

        own(label, text)
    except Exception:  # noqa: BLE001 - only the direction
        pass


def _count(item: dict[str, Any], key: str) -> int:
    value = item.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _running_notes(item: dict[str, Any]) -> list[str]:
    """What a command left running (``voxling.skills.command``): programs left open, and ones Voxling could not end."""
    notes = []
    n = _count(item, "left_open")
    if n:
        notes.append(tr_n("Left open: {n} program it started (it closes when Voxling quits)",  # tr: in a receipt: a command opened a program (a window) and Voxling left it running
                          "Left open: {n} programs it started (they close when Voxling quits)", n))
    n = _count(item, "still_running")
    if n:
        notes.append(tr_n("{n} program it started is still running",  # tr: in a receipt: Voxling stopped a command but could not end a program it had started
                          "{n} programs it started are still running", n))
    return notes


def _standing_note(item: dict[str, Any], *, done: bool = True) -> str:
    """Why a step ran without its question, when it ran on the user's own permission (``core.standing``). ``done``
    False: the step failed after it was started that way, which is said all the same (it may still be billed)."""
    how = item.get("standing")
    if how == "always":
        return tr(standing.RAN_STANDING if done else standing.STARTED_STANDING)
    if how == "request":
        return tr(standing.RAN_REQUEST if done else standing.STARTED_REQUEST)
    return ""


def _folder_of(where: str) -> Path | None:
    """The folder to open for a receipt's "where" line: a file's folder, or the folder itself (only full paths)."""
    try:
        path = Path(where)
        if not PureWindowsPath(where).is_absolute() or where.startswith("\\\\"):
            return None
        return path if path.is_dir() else path.parent if path.parent.is_dir() else None
    except (OSError, ValueError):
        return None


class _Row(QWidget):
    def __init__(self, glyph: str, tone: str, text: str, note: str = "", note_tone: str = "muted",
                 selectable: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.icon = W.GlyphLabel(glyph, tone, 14)
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self.text = W.label(text, wrap=True, selectable=selectable)
        _own_direction(self.text, text)
        col.addWidget(self.text)
        self.note = W.label(note, "caption", wrap=True)
        W.set_tone(self.note, note_tone)
        self.note.setVisible(bool(note))
        col.addWidget(self.note)
        lay.addLayout(col, 1)


class ReceiptView(QWidget):
    """One job's receipt. ``undo``: show the Undo button when the job can be undone."""

    undoClicked = Signal()
    changed = Signal()

    def __init__(self, parent: QWidget | None = None, *, undo: bool = True):
        super().__init__(parent)
        self.receipt: dict[str, Any] = {}
        self._with_undo = undo
        self.open_folder = W.open_folder  # tests replace this
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 4, 0, 0)
        self._lay.setSpacing(6)
        self._rows: list[QWidget] = []
        self.heading = W.label("", "strong", wrap=True)
        self._lay.addWidget(self.heading)
        self._body = QVBoxLayout()
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(7)
        self._lay.addLayout(self._body)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 4, 0, 0)
        foot.setSpacing(10)
        self.undo = W.button(tr("Undo"),  # tr: a button under a job's receipt: puts back what the job changed
                             "", tr("Put back what this job changed"))  # tr: the Undo button's tooltip
        self.undo.clicked.connect(self.undoClicked)
        self.undo_note = W.label("", "caption", wrap=True)
        foot.addWidget(self.undo, 0, Qt.AlignmentFlag.AlignVCenter)
        foot.addWidget(self.undo_note, 1)
        self._foot = QWidget()
        self._foot.setLayout(foot)
        self._foot.setVisible(False)
        self._lay.addWidget(self._foot)
        self.setVisible(False)

    @property
    def footer(self) -> QWidget:
        """The Undo row: a card may place it outside a scrolling area, so it is always in sight."""
        return self._foot

    # ------------------------------------------------------------------ data
    def rows(self) -> list[QWidget]:
        return list(self._rows)

    def texts(self) -> list[str]:
        """Every row's text and note, as shown (for tests and accessibility)."""
        out = []
        for row in self._rows:
            if isinstance(row, _Row):
                out.append(row.text.text())
                if row.note.text():
                    out.append(row.note.text())
            elif hasattr(row, "text") and callable(getattr(row, "text")):
                out.append(row.text())
        return out

    def set_receipt(self, receipt: Any) -> None:
        self.receipt = dict(receipt) if isinstance(receipt, dict) else {}
        for row in self._rows:
            row.setParent(None)
            row.deleteLater()
        self._rows = []
        r = self.receipt
        changed = [c for c in r.get("changed") or [] if isinstance(c, dict)]
        not_done = [c for c in r.get("not_done") or [] if isinstance(c, dict)]
        would = [c for c in r.get("would") or [] if isinstance(c, dict)]
        allowed = [c for c in r.get("allowed") or [] if isinstance(c, dict)]
        where = [str(w) for w in r.get("where") or [] if w]
        if not (changed or not_done or would or allowed):
            self.setVisible(False)
            self._foot.setVisible(False)
            self.changed.emit()
            return
        if r.get("practice"):
            self.heading.setText(tr("Practice: nothing was changed. Voxling would have:"))  # tr: heading of a receipt in Practice mode
            for item in would[:MAX_ROWS]:
                self._add(_Row("minus", "muted", self._shown(item)))
            self._more(len(would))
        else:
            undoing = bool(r.get("undo_run"))
            if undoing:
                self.heading.setText(tr("What was put back") if changed else tr("Nothing was put back"))  # tr: heading of the receipt of an undo
            else:
                self.heading.setText(tr("What changed") if changed else tr("Nothing was changed"))  # tr: heading of a job's receipt
            for item in changed[:MAX_ROWS]:
                # Compact: a checked change that can be undone needs no words beyond its green check.
                checked = bool(item.get("checked"))
                notes = [] if checked else [tr("Not confirmed")]  # tr: a change in a receipt that nothing read back
                if not item.get("undo") and not undoing:
                    notes.append(tr("Can't be undone"))  # tr: a change in a receipt that Voxling cannot reverse
                if item.get("unasked"):
                    notes.append(tr(allow_all.UNASKED))  # done without its usual question (Allow everything)
                if _standing_note(item):
                    notes.append(_standing_note(item))  # ... or on the user's own "Always allow" for this kind
                notes += _running_notes(item)
                row = _Row("ok" if checked else "info", "ok" if checked else "warn", self._shown(item),
                           "  ·  ".join(notes), "muted")
                row.setToolTip(tr("Checked") if checked else tr("Not confirmed"))  # tr: a change in a receipt was read back
                row.setAccessibleDescription(row.toolTip())
                self._add(row)
            self._more(len(changed))
        if allowed and not r.get("practice"):
            # Steps that changed nothing (a video summary) and ran on the user's own permission: said all the same.
            self._add(W.label(tr("Also done, without asking first"), "caption", wrap=True))  # tr: in a receipt, above steps that changed nothing and ran without the usual question because the user chose "Always allow"
            for item in allowed[:MAX_ROWS]:
                self._add(_Row("info", "muted", self._shown(item), _standing_note(item), "muted"))
            self._more(len(allowed))
        if not_done:
            title = W.label(tr("Not done, or still needs you"), "caption", wrap=True)  # tr: in a receipt, above what failed or was refused
            self._add(title)
            for item in not_done[:MAX_ROWS]:
                why = "  ·  ".join(t for t in [tr(str(item.get("why") or "")), *_running_notes(item),
                                               _standing_note(item, done=False)] if t)
                self._add(_Row("minus" if item.get("refused") else "error", "warn" if item.get("refused") else "danger",
                               self._shown(item), why, "muted"))
            self._more(len(not_done))
        if where:
            self._add(W.label(tr("Where to find it"), "caption", wrap=True))  # tr: in a receipt, above the file or app with the result
            for w in where:
                row = _Row("arrow-right", "accent", w, selectable=True)
                folder = _folder_of(w)
                if folder is not None:
                    row.open_folder = W.button(tr("Open folder"), "ghost",  # tr: beside a file in a receipt: opens the folder it is in
                                               tr("Show it in File Explorer"))  # tr: the Open folder button's tooltip
                    row.open_folder.clicked.connect(lambda _c=False, f=folder: self.open_folder(f))
                    row.layout().addWidget(row.open_folder, 0, Qt.AlignmentFlag.AlignTop)
                self._add(row)
        can_undo = self._with_undo and r.get("undo") == "ready" and not r.get("practice")
        self._foot.setVisible(can_undo)
        self.undo.setEnabled(can_undo)
        self.undo_note.setText(tr("Only what can be undone goes back."))  # tr: beside the Undo button of a receipt
        self.undo_note.setVisible(can_undo and any(not c.get("undo") for c in changed))
        self.setVisible(True)
        self.changed.emit()

    def mark_undoing(self) -> None:
        """The Undo button was used: it is not offered twice."""
        self.undo.setEnabled(False)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _shown(item: dict[str, Any]) -> str:
        text = tr(str(item.get("text") or ""))
        count = int(item.get("count") or 1)
        if count > 1:
            text = tr("{step} ({n} times)", step=text, n=count)  # tr: a receipt row for the same step done several times
        return text

    def _more(self, total: int) -> None:
        if total > MAX_ROWS:
            self._add(W.label(tr("and {n} more", n=total - MAX_ROWS), "caption", wrap=True))  # tr: under a receipt's rows that are not all shown

    def _add(self, row: QWidget) -> None:
        self._rows.append(row)
        self._body.addWidget(row)


class ReceiptCard(W.GlassCard):
    """A receipt in its own card: the panel's, for a request in a Live conversation."""

    undoClicked = Signal()
    changed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, strength=0.75)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 12, 14, 14)
        lay.setSpacing(4)
        self.view = ReceiptView(self)
        self.view.undoClicked.connect(self.undoClicked)
        self.view.changed.connect(self.changed)
        lay.addWidget(self.view)
        self.setVisible(False)

    def set_receipt(self, receipt: Any) -> None:
        self.view.set_receipt(receipt)
        self.setVisible(not self.view.isHidden())
