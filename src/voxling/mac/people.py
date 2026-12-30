"""Who a name means: the user's own people list (``core.people``), on this Mac only.

The rules are the ones Windows has (``skills.guests.resolve``, ``core.names``): an address counts when the user wrote or
said it, a name when it clearly means one person of the list, in either script and any usual spelling. Two who fit are both
named and the user chooses; a name that is only alike is offered, never taken; nobody is guessed. Whoever is found is shown
with the address before anything opens, and nothing goes on without the user's yes.
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..core import people as P
from ..core.names import MAX_WORDS
from ..core.text import N_, fmt, join
from ..ui.i18n import tr, tr_n
from .actions import MacActionError, UserQuestion
from .labels import own

LRI, PDI = "\u2066", "\u2069"  # an address reads left to right, also inside a line that reads right to left


def shown(name: str, address: str) -> str:
    return f"{name} {LRI}<{address}>{PDI}" if name and name != address else f"{LRI}{address}{PDI}"


class WhichPerson(UserQuestion):
    """Who is meant is for the user to say. ``offered``: the people the question names, as it names them."""

    def __init__(self, text: str, offered: tuple[str, ...] = ()):
        super().__init__(text)
        self.offered = offered


def _was_said(name: str, said: str) -> bool:
    """Did the user say this name: the whole of it in one go, in any usual spelling and in either script? A comma or an
    "and" inside it makes two people, so "Sara and Omar" is not the one person called Sara Omar."""
    from ..skills import guests

    whole = P.fold(name)
    for piece in re.split(r"[,;،؛\n]+", said):
        if f" {whole} " in f" {P.fold(piece)} ":
            return True
        words = piece.split()[:200]
        for size in range(1, min(len(whole.split()) + 2, MAX_WORDS) + 1):
            for at in range(len(words) - size + 1):
                if any(P.fits(run, name) == P.FULL for run in guests._runs(words[at:at + size])):
                    return True
    return False


def _found(names: str, said: str) -> list:
    """The shared look-up of everyone in ``names``. Two people who came as one name are parted by the user's own words."""
    from ..skills import guests

    out = []
    for guest in guests.resolve(names, lines=(said,)):
        parts = None
        if guest.state == guests.OK and guest.source == guests.LIST and not _was_said(guest.said, said):
            parts = guests._said_apart(guest.said, said.splitlines())
        out += guests.resolve(parts, lines=(said,)) if parts else [guest]
    return out


def _question(guest) -> tuple[str, tuple[str, ...]]:
    """What to ask when several people fit, or one whose name is only alike. By name; an address is shown only where two
    people have the same name."""
    names = [option["name"] for option in guest.options]
    options = [option["name"] if names.count(option["name"]) == 1 else f"{option['name']} {option['address']}"
               for option in guest.options]
    text = (fmt("\"{name}\" is not in your people list. Did you mean {options}?", name=guest.said, options=options[0])
            if len(options) == 1 else
            fmt("Which {name} do you mean: {options}?", name=guest.said, options=", ".join(options)))
    return text, tuple(options)


def find_people(names: str, said: str) -> tuple[tuple[str, str], ...]:
    """(name, address) of everyone in ``names``. ``said``: the user's own words, which every name and address must
    stand in. Raises what the user has to settle first, for everyone at once."""
    from ..skills import guests

    found = _found(names, said)
    if not found:
        raise MacActionError(N_("Say who it is for: a name from your people list, or an address."))
    questions, offered, unknown = [], (), []
    for guest in found:
        if guest.state == guests.UNCLEAR:
            raise MacActionError(fmt("“{name}” is not a whole email address. Type it again.", name=guest.said))
        if guest.source != guests.GIVEN and (guests.passed_only(guest) or not _was_said(guest.said, said)):
            raise MacActionError(f"The user did not say “{guest.said}”. Pass people as the user named them, or ask who is meant.")
        if guest.state == guests.WHICH:
            text, options = _question(guest)
            questions.append(text)
            offered += options
        elif guest.state == guests.UNKNOWN:
            unknown.append(guest.said)
    if len(unknown) == 1:
        questions.append(fmt("Voxling has no email address for “{name}”. Add this person in Settings > Your people, or give the "
                             "address.", name=unknown[0]))
    elif unknown:
        questions.append(own("Voxling has no email address for these people: {names}. Add them in Settings > Your people, or give "
                             "the addresses.", names=", ".join(unknown)))
    if questions:
        raise WhichPerson(questions[0] if len(questions) == 1 else join(*questions), offered)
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
