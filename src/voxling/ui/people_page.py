"""Settings > People: the user's own people list (``core.people``).

Each person has a name, an email address and, if the user wants, other names for the same person (a nickname, the Arabic
and the Latin spelling). When the user says "invite Sara", Voxling takes the address from here, and it is shown on the
guest card before anything is saved. Add one person, change one, remove one, or paste several lines at once
("Name <address>", or the name and the address with a comma between them).

The list is kept on this PC only, in a file of its own in Voxling's data folder. It is never sent to a model as a whole,
and nothing of it is written to the log.
"""
from __future__ import annotations

from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ..core import people as P
from . import shell_glass as SG
from . import theme
from . import widgets as W
from .i18n import tr, tr_n

LRI, PDI = "\u2066", "\u2069"  # an address reads left to right, also inside a line that reads right to left
MAX_PASTE = 60_000
SHOWN_UNREAD = 3


def ltr(address: str) -> str:
    return f"{LRI}{address}{PDI}"


class PeoplePage(QObject):
    """Builds and runs the People page inside the settings window ``win``."""

    def __init__(self, win: Any, page: QVBoxLayout, store: P.PeopleStore | None = None) -> None:
        super().__init__(win)
        self.win = win
        self.store = store or P.PeopleStore()
        self.editing: P.Person | None = None
        self.list_rows: dict[str, dict[str, Any]] = {}

        self.message = W.InlineNotice("info", "", "", closable=True)
        self.message.dismissed.connect(self.message.hide)
        page.addWidget(self.message)
        self.message.hide()

        mine = win._card(page, tr("Your people"))  # tr: heading of the user's list of people and their email addresses
        self.empty = W.label(tr("Nobody yet. Add the people you invite often, and say only their name: "  # tr: shown while the people list is empty
                                "\"invite Sara to the meeting\"."), "muted", wrap=True)
        mine.addWidget(self.empty)
        self.list_box = QVBoxLayout()
        self.list_box.setContentsMargins(0, 0, 0, 0)
        self.list_box.setSpacing(0)
        mine.addLayout(self.list_box)
        new_line = QHBoxLayout()
        self.new_button = W.button(tr("Add a person"), "secondary")  # tr: button that adds one person to the people list
        new_line.addWidget(self.new_button)
        new_line.addStretch(1)
        mine.addLayout(new_line)

        # ---- one person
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
        self.name_field.setMaxLength(P.MAX_NAME)
        self.name_field.setPlaceholderText(tr("Name, such as Sara Ahmed"))  # tr: placeholder of a person's name field; use a common name in your language
        self.address_field = W.GlassLineEdit()
        self.address_field.setMaxLength(254)
        self.address_field.setPlaceholderText(tr("sara@example.com"))  # tr: placeholder of an email address field: keep an address at example.com
        self.address_field.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        if win.isRightToLeft():
            self.address_field.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.also_field = W.GlassLineEdit()
        self.also_field.setMaxLength((P.MAX_NAME + 2) * P.MAX_ALSO)
        self.also_field.setPlaceholderText(tr("Sarah, سارة"))  # tr: placeholder: other names for the same person, with commas between them; keep one name in another script
        W.add_rows(box,
                   W.setting_row(tr("Name"), tr("What you call this person when you talk to Voxling."),  # tr: label and help of a person's name
                                 self.name_field, below=True),
                   W.setting_row(tr("Email address"), tr("Invitations go to this address."), self.address_field, below=True),
                   W.setting_row(tr("Other names"),  # tr: label of the field for a person's other names
                                 tr("A nickname, or the name in another script. Put a comma between them."),
                                 self.also_field, below=True))
        self.error = W.label("", "caption", wrap=True)
        W.set_tone(self.error, "danger")
        self.error.hide()
        box.addWidget(self.error)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_button = W.button(tr("Save"), "primary")
        self.cancel_button = W.button(tr("Cancel"), "secondary")
        self.remove_button = W.InlineConfirm(tr("Remove"), tr("Remove this person from your list?"), tr("Remove"),  # tr: takes one person off the people list
                                             tr("Keep"), name="ghost")
        actions.addWidget(self.save_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch(1)
        actions.addWidget(self.remove_button)
        box.addLayout(actions)
        page.addWidget(self.editor_card)
        self.editor_card.hide()

        # ---- several at once
        many = win._card(page, tr("Add several at once"))  # tr: heading: paste many people into the people list
        many.addWidget(W.label(tr("Paste one person on each line: the name, then the address, like \"Sara Ahmed "  # tr: how to paste several people; keep the example's shape
                                  "<sara@example.com>\" or \"Sara Ahmed, sara@example.com\"."), "muted", wrap=True))
        self.paste_box = QPlainTextEdit()
        self.paste_box.setAccessibleName(tr("People to add, one on each line"))  # tr: the name of the paste box for screen readers
        self.paste_box.setTabChangesFocus(True)
        self.paste_box.setFixedHeight(112)
        self.paste_box.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        SG.glass_scrollbars(self.paste_box)
        many.addWidget(self.paste_box)
        line = QHBoxLayout()
        self.paste_button = W.button(tr("Add these people"), "secondary")  # tr: button that adds the pasted lines to the people list
        line.addWidget(self.paste_button)
        line.addStretch(1)
        many.addLayout(line)

        kept = win._card(page, tr("Where this list is kept"))  # tr: heading of the note about where the people list is stored
        kept.addWidget(W.label(tr("On this PC only, in Voxling's own folder. Voxling looks a name up here itself and "
                                  "never sends the list anywhere. Before anyone is invited, you see every guest with "
                                  "the whole address and say yes."), "muted", wrap=True))
        page.addStretch(1)

        self.new_button.clicked.connect(lambda: self.open_editor(None))
        self.save_button.clicked.connect(self.save_editor)
        self.cancel_button.clicked.connect(self.close_editor)
        self.remove_button.confirmed.connect(self.remove_current)
        self.paste_button.clicked.connect(self.add_pasted)
        for field in (self.name_field, self.address_field, self.also_field):
            field.returnPressed.connect(self.save_editor)
        self.apply_theme()
        self.refresh()

    def apply_theme(self) -> None:
        p = theme.palette(self.win.ctx.settings.theme)
        self.paste_box.setStyleSheet(
            f"QPlainTextEdit {{ background: {p.surface}; border: 2px solid {p.border}; "
            f"border-radius: {theme.R_CONTROL}px; padding: 8px; }}"
            f"QPlainTextEdit:focus {{ border-color: {p.accent}; }}"
        )

    # ------------------------------------------------------------------ the list

    def people(self) -> list[P.Person]:
        try:
            return self.store.all()
        except Exception:  # noqa: BLE001 - a list that can not be read shows as empty, and says so when it is changed
            return []

    def refresh(self) -> None:
        if not shiboken6.isValid(self.win):
            return
        while self.list_box.count():
            item = self.list_box.takeAt(0)
            if item.widget() is not None:
                item.widget().setParent(None)
        items = self.people()
        self.empty.setVisible(not items)
        self.list_rows = {}
        for i, person in enumerate(items):
            if i:
                self.list_box.addWidget(W.separator())
            edit = W.button(tr("Edit"), "secondary")
            edit.setAccessibleName(tr("Edit {name}", name=person.name))
            edit.clicked.connect(lambda _=False, pid=person.id: self.edit(pid))
            about = ltr(person.address)
            if person.also:
                about += "  ·  " + tr("also: {names}", names=", ".join(person.also))  # tr: after a person's address: their other names
            row = W.setting_row(person.name, about, edit)
            self.list_box.addWidget(row)
            self.list_rows[person.id] = {"row": row, "edit": edit, "about": about}

    def show_message(self, level: str, text: str, hint: str = "") -> None:
        self.message.level = level if level in ("info", "warn", "error", "ok") else "info"
        self.message._icon.set(W.InlineNotice._GLYPHS[self.message.level], W.InlineNotice._TONES[self.message.level])
        self.message.set_text(text, hint)
        self.message.show()

    # ------------------------------------------------------------------ one person

    def edit(self, pid: str) -> None:
        person = self.store.get(pid)
        if person is None:
            self.refresh()
            return
        self.open_editor(person)

    def open_editor(self, person: P.Person | None) -> None:
        self.editing = person
        new = person is None
        self.editor_heading.setText(tr("Add a person") if new else tr("Edit \"{name}\"", name=person.name))
        self.name_field.setText("" if new else person.name)
        self.address_field.setText("" if new else person.address)
        self.also_field.setText("" if new else ", ".join(person.also))
        self.error.hide()
        self.remove_button.setVisible(not new)
        self.remove_button.reset()
        self.editor_card.show()
        self.name_field.setFocus(Qt.FocusReason.OtherFocusReason)
        try:
            self.win.stack.currentWidget().ensureWidgetVisible(self.editor_card)
        except Exception:  # noqa: BLE001 - only a convenience
            pass

    def close_editor(self) -> None:
        self.editing = None
        self.editor_card.hide()

    def _fail(self, error: Exception) -> None:
        self.error.setText(tr(str(error)))
        self.error.show()

    def save_editor(self) -> None:
        also = tuple(part.strip() for part in self.also_field.text().replace("،", ",").replace(";", ",").split(",") if part.strip())
        person = P.Person(self.name_field.text(), self.address_field.text(), also, self.editing.id if self.editing else "")
        try:
            saved = self.store.add(person)
        except P.PeopleError as e:
            self._fail(e)
            (self.address_field if not P.is_address("".join(self.address_field.text().split())) else self.name_field).set_error(True)
            return
        self.close_editor()
        self.refresh()
        self.show_message("ok", tr("{name} is in your people list.", name=saved.name))

    def remove_current(self) -> None:
        if self.editing is None:
            return
        name = self.editing.name
        try:
            self.store.remove(self.editing.id)
        except P.PeopleError as e:
            self._fail(e)
            return
        self.close_editor()
        self.refresh()
        self.show_message("info", tr("{name} was removed from your people list.", name=name))

    # ------------------------------------------------------------------ several at once

    def add_pasted(self) -> None:
        text = self.paste_box.toPlainText()[:MAX_PASTE]
        found, unread = P.parse_lines(text)
        if not found and not unread:
            return
        try:
            added, there = self.store.add_many(found)
        except P.PeopleError as e:
            self.show_message("error", tr(str(e)))
            return
        parts = [tr_n("{n} person added.", "{n} people added.", added)]
        if there:
            parts.append(tr_n("{n} was in your list already.", "{n} were in your list already.", there))
        left = len(found) - added - there
        if left > 0:
            parts.append(tr(P.TOO_MANY))
        hint = ""
        if unread:
            shown = "; ".join(line[:60] for line in unread[:SHOWN_UNREAD]) + ("…" if len(unread) > SHOWN_UNREAD else "")
            hint = tr_n("{n} line was not read, and stays in the box: {lines}", "{n} lines were not read, and stay in the box: {lines}",
                        len(unread), lines=shown)
        self.paste_box.setPlainText("\n".join(unread))  # what was not read stays, to be put right
        self.refresh()
        self.show_message("warn" if unread or left > 0 else "ok", " ".join(parts), hint)


__all__ = ["PeoplePage", "ltr"]
