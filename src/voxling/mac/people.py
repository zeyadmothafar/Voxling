"""Who a name means: the user's own people list (``core.people``), on this Mac only.

The rules are the ones Windows has (``skills.guests.resolve``): an address counts when the user wrote or said it, a name
when it fits exactly one person of the list. Nobody is guessed. Whoever is found is shown with the address in the
review, and only its Yes button goes on.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..core import people as P
from ..core.text import N_, fmt
from ..ui.i18n import tr, tr_n
from .actions import MacActionError

LRI, PDI = "\u2066", "\u2069"  # an address reads left to right, also inside a line that reads right to left


def shown(name: str, address: str) -> str:
    return f"{name} {LRI}<{address}>{PDI}" if name and name != address else f"{LRI}{address}{PDI}"


def _stands_in(name: str, said: str) -> bool:
    """The name was said just like this, its words one after the other. Arabic writes "and" onto the next word."""
    wanted, words = P.words(name), P.words(said)
    return any(all(w in (n, "و" + n) for w, n in zip(words[at:at + len(wanted)], wanted))
               for at in range(len(words) - len(wanted) + 1))


def find_people(names: str, said: str) -> tuple[tuple[str, str], ...]:
    """(name, address) of everyone in ``names``. ``said``: the user's own words, which every name and address must
    stand in. Raises what the user has to settle first."""
    from ..skills import guests

    found = guests.resolve(names, lines=(said,))
    for guest in found:
        if guest.state == guests.OK and (guest.source == guests.GIVEN or _stands_in(guest.said, said)):
            continue
        name = guest.said
        if guest.options and all(option["source"] != guests.PASSED for option in guest.options):
            raise MacActionError(fmt("Which person is “{name}”? Give the full name or the address: {people}.", name=name,
                                     people="; ".join(shown(o["name"], o["address"]) for o in guest.options)))
        if guest.state == guests.UNCLEAR:
            raise MacActionError(fmt("“{name}” is not a whole email address. Type it again.", name=name))
        raise MacActionError(fmt("Voxling has no email address for “{name}”. Add this person in Settings > Your people, or "
                                 "give the address.", name=name))
    if not found:
        raise MacActionError(N_("Say who it is for: a name from your people list, or an address."))
    return tuple((guest.name, guest.address) for guest in found)


class People(QDialog):
    """Settings > Your people: see the list, take someone off it, add people by pasting lines."""

    def __init__(self, parent=None, store: P.PeopleStore | None = None):
        super().__init__(parent)
        self.store = store or P.PeopleStore()
        self.setWindowTitle(tr("Your people"))
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)

        def note(text):
            item = QLabel(text)
            item.setWordWrap(True)
            item.setObjectName("note")
            item.setTextFormat(Qt.PlainText)
            layout.addWidget(item)
            return item

        def press(row, text, callback):
            item = QPushButton(text)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            row.addWidget(item)
            return item

        note(tr("Voxling takes the address from here when you say a name. The list stays on this Mac."))
        self.list = QListWidget()
        self.list.setAccessibleName(tr("Your people"))
        layout.addWidget(self.list)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.remove = press(row, tr("Remove"), self._remove)
        row.addStretch()
        note(tr("Paste one person on each line: the name, then the address, like \"Sara Ahmed "
                "<sara@example.com>\" or \"Sara Ahmed, sara@example.com\"."))
        self.box = QPlainTextEdit()
        self.box.setAccessibleName(tr("People to add, one on each line"))
        self.box.setTabChangesFocus(True)
        self.box.setFixedHeight(90)
        self.box.setLayoutDirection(Qt.LeftToRight)
        layout.addWidget(self.box)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.add = press(row, tr("Add"), self._add)
        row.addStretch()
        press(row, tr("Done"), self.accept)
        self.message = note("")
        self.list.currentRowChanged.connect(lambda at: self.remove.setEnabled(at >= 0))
        self._show()

    def _show(self):
        self.list.clear()
        for person in self.store.all():
            item = QListWidgetItem(shown(", ".join(person.names()), person.address))
            item.setData(Qt.UserRole, person.id)
            self.list.addItem(item)
        self.remove.setEnabled(self.list.currentRow() >= 0)

    def _remove(self):
        item = self.list.currentItem()
        if item is None:
            return
        try:
            self.store.remove(item.data(Qt.UserRole))
        except (P.PeopleError, OSError) as exc:
            self._failed(exc)
            return
        self._show()
        self.message.setText("")

    def _add(self):
        found, unread = P.parse_lines(self.box.toPlainText())
        if not found and not unread:
            return
        try:
            added, there = self.store.add_many(found)
        except (P.PeopleError, OSError) as exc:
            self._failed(exc)
            return
        parts = [tr_n("{n} person added.", "{n} people added.", added)]
        if there:
            parts.append(tr_n("{n} was in your list already.", "{n} were in your list already.", there))
        if added + there < len(found):
            parts.append(tr(P.TOO_MANY))
        if unread:
            parts.append(tr_n("{n} line was not read, and stays in the box: {lines}",
                              "{n} lines were not read, and stay in the box: {lines}", len(unread),
                              lines="; ".join(line[:60] for line in unread[:3])))
        self.box.setPlainText("\n".join(unread))
        self._show()
        self.message.setText(" ".join(parts))

    def _failed(self, exc):
        self.message.setText(tr(str(exc)) if isinstance(exc, P.PeopleError)
                             else tr("Voxling could not save your people list."))
