"""Throwaway windows whose fields behave like a web page's: text that counts only once the page has taken it.

* ``event`` / ``event_open``: a calendar with an event form. "Add guests" is a chip field: what is typed there is a
  guest only after Enter or a click on the suggestion under it, and Save drops text that was left in the box (as
  Google Calendar's and Teams' forms do). The start time takes a value only from its list of times.
* ``trip``: a trip planner whose From and To take a place only from the list of suggestions; text typed and left
  there is gone when the keyboard moves on.

The suggestions come up a moment after the last key (``OFFER_MS``), as a page's do. An Enter that arrives with the
text, before the page has offered anything, does nothing: the text sits in the box and no guest is made.

These boxes also refuse a value that is put in without the keyboard (UI Automation's Value pattern), the way a page's
script keeps its own idea of what the box holds: the screen worker met exactly that on 24 Dec 2026 ("did not accept the
text; it has to be typed with the keyboard"), and then typed the same address four times without committing it once.

``voxling.bench.apps`` opens them (``--task event``); ``voxling.bench.tasks.FORM_TASKS`` says what the user asks.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .apps import BenchWindow

_STYLE = ("QWidget{background:#ffffff;font-size:13px} QPushButton{border:1px solid #d1d5db;padding:6px 14px} "
          "QLineEdit{border:1px solid #9ca3af;padding:5px} QListWidget{border:1px solid #6b7280;background:#f9fafb} "
          "QListWidget::item{padding:6px} QListWidget::item:selected{background:#c7d2fe;color:#111827}")
CONTACTS = ("sam@example.com", "samira@example.com", "priya@example.com", "dana@example.com", "lee@example.com")
PLACES = ("Leeds, United Kingdom", "Leicester, United Kingdom", "Lisbon, Portugal", "Liverpool, United Kingdom",
          "Lille, France", "London, United Kingdom", "Lyon, France", "Madrid, Spain", "Marseille, France",
          "Milan, Italy")
OFFER_MS = 400  # how long after the last key a box's suggestions come up
TIMES = tuple(f"{(h + 11) % 12 + 1}:{m:02} {'AM' if h < 12 else 'PM'}" for h in range(7, 22) for m in (0, 30))


class TypedEdit(QLineEdit):
    """A text box that holds only what the keyboard put there (or its own window): a value set from outside is put
    back, as a page's script does with a box it controls."""

    def __init__(self, name: str, owner: "PageWindow") -> None:
        super().__init__()
        self.setAccessibleName(name)
        self.setPlaceholderText(name)
        self.owner = owner
        self._kept = ""
        self._typing = False
        self.textChanged.connect(self._changed)

    def put(self, text: str) -> None:
        """The window's own change (a pick, a clear)."""
        self._kept = text
        self.setText(text)

    def _changed(self, text: str) -> None:
        if self._typing or text == self._kept:
            self._kept = text
            self.typed(text)
            return
        self.owner.refused += 1
        self.setText(self._kept)  # not typed: the box keeps what it had

    def typed(self, text: str) -> None:
        self.owner.write_state()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if self.key(e):
            return
        self._typing = True
        try:
            super().keyPressEvent(e)
        finally:
            self._typing = False

    def key(self, e) -> bool:
        return False


class SuggestEdit(TypedEdit):
    """A box with a list of suggestions under it. ``taken`` is the value the page really has."""

    def __init__(self, name: str, owner: "PageWindow", options: tuple[str, ...], *, free: Callable[[str], str] | None = None,
                 keeps: bool = True, on_pick: Callable[[str], None] | None = None) -> None:
        super().__init__(name, owner)
        self.options, self.free = options, free
        self.keeps = keeps  # a picked value stays in the box (a place, a time); a chip field empties itself
        self.on_pick = on_pick
        self.taken = ""
        self.list = QListWidget(owner)
        self.list.setAccessibleName(f"Suggestions for {name}")
        self.list.hide()
        self._moving = False
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.timeout.connect(self.offer)
        self.list.itemClicked.connect(lambda item: self.pick(item.text()))
        self.list.itemSelectionChanged.connect(self._selected)

    def _selected(self) -> None:
        items = self.list.selectedItems()
        if items and not self._moving:  # chosen through UI Automation (or the mouse): the arrow keys only move
            self.pick(items[0].text())

    def matches(self, text: str) -> list[str]:
        t = text.strip().casefold()
        if not t:
            return []
        found = [o for o in self.options if o.casefold().startswith(t)] + \
                [o for o in self.options if t in o.casefold() and not o.casefold().startswith(t)]
        own = self.free(text.strip()) if self.free is not None else ""
        if own and own not in found:
            found.insert(0, own)
        return found[:6]

    def typed(self, text: str) -> None:
        """The suggestions come a moment after the last key, as a page's do (it waits for the typing to pause, then
        asks its server). Until then there is nothing to pick, and Enter does nothing."""
        self.list.hide()
        self._soon.start(OFFER_MS)
        self.owner.write_state()

    def offer(self) -> None:
        self._soon.stop()
        text = self.text()
        found = self.matches(text) if text != self.taken or not self.keeps else []
        self._moving = True
        try:
            self.list.clear()
            self.list.addItems(found)
        finally:
            self._moving = False
        if found:
            at = self.mapTo(self.owner, QPoint(0, self.height() + 2))
            self.list.setGeometry(at.x(), at.y(), max(260, self.width()), 34 * len(found) + 8)
            self.list.show()
            self.list.raise_()
        else:
            self.list.hide()
        self.owner.write_state()

    def pick(self, value: str) -> None:
        self._soon.stop()
        self.list.hide()
        self.taken = value if self.keeps else ""
        self.put(value if self.keeps else "")
        self.owner.picks += 1
        if self.on_pick is not None:
            self.on_pick(value)
        self.owner.write_state()

    def left(self) -> None:
        """The keyboard went elsewhere: text that was never picked is not kept."""
        self._soon.stop()
        self.list.hide()
        if self.text() != self.taken:
            if self.text().strip():
                self.owner.dropped += 1
            self.put(self.taken)
        self.owner.write_state()

    def key(self, e) -> bool:
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not self.list.isHidden() and self.list.count():  # the line the arrows are on, else the first
                self.pick((self.list.currentItem() or self.list.item(0)).text())
            return True
        if k in (Qt.Key.Key_Down, Qt.Key.Key_Up) and not self.list.isHidden():
            self._moving = True
            try:
                step = 1 if k == Qt.Key.Key_Down else -1
                self.list.setCurrentRow(max(0, min(self.list.count() - 1, self.list.currentRow() + step)))
            finally:
                self._moving = False
            return True
        if k == Qt.Key.Key_Escape and not self.list.isHidden():
            self.list.hide()
            return True
        return False


class PageWindow(BenchWindow):
    """A window that says which text box has the keyboard (Windows cannot: a hidden window is never active), and
    tells a suggestion box when the keyboard has left it."""

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.setStyleSheet(_STYLE)
        self.refused = 0  # values put in without the keyboard
        self.picks = 0
        self.dropped = 0  # texts typed and left without a pick
        self._had: QWidget | None = None
        self._told: dict | None = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._watch)
        self._timer.start(40)

    def _watch(self) -> None:
        now = self.focusWidget()
        if now is not self._had:
            had, self._had = self._had, now
            if isinstance(had, SuggestEdit) and had.isVisible():
                had.left()
        if self.text_focus() != self._told:
            self.write_state()

    def text_focus(self) -> dict | None:
        box = self.focusWidget()
        if not isinstance(box, (QLineEdit, QTextEdit)) or not box.isVisible():
            return None
        at, ratio = box.mapToGlobal(QPoint(0, 0)), self.devicePixelRatioF() or 1.0
        origin, base = self.mapToGlobal(QPoint(0, 0)), self.screen().geometry().topLeft()
        x, y = (base.x() + (origin.x() - base.x()) * ratio + (at.x() - origin.x()) * ratio,
                base.y() + (origin.y() - base.y()) * ratio + (at.y() - origin.y()) * ratio)
        value = box.text() if isinstance(box, QLineEdit) else box.toPlainText()
        return {"name": box.accessibleName(), "value": value,
                "rect": [round(x), round(y), round(box.width() * ratio), round(box.height() * ratio)]}

    def fit(self, width: int, height: int) -> None:
        """A size in screen pixels: the benchmark's display is 1280 x 800 whatever this PC's scaling is."""
        ratio = self.devicePixelRatioF() or 1.0
        self.resize(int(width / ratio), int(height / ratio))
        self.move(int(16 / ratio), int(12 / ratio))

    def write_state(self, *_a) -> None:
        if self.isVisible():  # "ready" means the window is there to be looked at
            super().write_state()

    def page_state(self) -> dict:
        return {}

    def state(self) -> dict:
        self._told = self.text_focus()
        return {**self.page_state(), "focus": self._told, "refused": self.refused, "picks": self.picks,
                "dropped": self.dropped}


def _address(text: str) -> str:
    """What the guests box offers for a typed address that is no contact's."""
    name, _, host = text.partition("@")
    return text if name and "." in host and " " not in text and not host.endswith(".") else ""


class EventApp(PageWindow):
    """A calendar and its event form."""

    task = "event"
    OPEN = ""  # the event whose form is open from the start
    EVENTS = ({"title": "Budget review", "start": "6:00 PM", "guests": []},
              {"title": "dummy event", "start": "10:00 PM", "guests": []})

    def window_name(self) -> str:
        return "Calendar"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.fit(1240, 740)
        self.events = [dict(e, guests=list(e["guests"])) for e in self.EVENTS]
        self.saves = 0
        self.form: QWidget | None = None
        self.editing: dict | None = None
        self.guests: list[str] = []
        self.guest_box: SuggestEdit | None = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        rail = QVBoxLayout()
        for name in ("Mail", "Chat", "Calendar", "Tasks", "Contacts", "Help"):
            rail.addWidget(QPushButton(name))
        rail.addStretch(1)
        row.addLayout(rail)
        self.page = QWidget()  # the day's page: the event form takes its place, as a page does
        self.main = QVBoxLayout(self.page)
        bar = QHBoxLayout()
        for name, fn in (("Today", None), ("Day", None), ("Week", None), ("New event", lambda: self.open_form(None))):
            b = QPushButton(name)
            if fn is not None:
                b.clicked.connect(fn)
            bar.addWidget(b)
        head = QLabel("Thursday, December 24, 2026")
        head.setStyleSheet("font-size:17px;font-weight:600")
        bar.addWidget(head)
        bar.addStretch(1)
        self.main.addLayout(bar)
        self.day = QVBoxLayout()
        self.main.addLayout(self.day)
        self.main.addStretch(1)
        row.addWidget(self.page, 1)
        self.show_day()
        if self.OPEN:  # once the window is up: a panel made before that left it without a window of its own
            QTimer.singleShot(0, lambda: self.open_form(next(e for e in self.events if e["title"] == self.OPEN)))

    def show_day(self) -> None:
        while self.day.count():
            w = self.day.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for e in self.events:
            guests = f", {len(e['guests'])} guest" + ("s" if len(e["guests"]) != 1 else "") if e["guests"] else ""
            b = QPushButton(f"{e['title']}, {e['start']}{guests}")
            b.setStyleSheet("text-align:left;padding:10px")
            b.clicked.connect(lambda _=False, e=e: self.open_form(e))
            self.day.addWidget(b)

    def open_form(self, event: dict | None) -> None:
        if self.form is not None:
            return
        self.editing = event
        self.page.hide()
        self.form = f = QWidget(self)
        f.setAccessibleName("Event details")
        f.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        f.setStyleSheet("QWidget{background:#ffffff} QLabel{border:none}")
        f.setGeometry(self.page.x(), 6, self.width() - self.page.x() - 10, self.height() - 12)
        lay = QVBoxLayout(f)
        top = QHBoxLayout()
        self.title = QLineEdit(event["title"] if event else "")
        self.title.setAccessibleName("Add title")
        self.title.setPlaceholderText("Add title")
        self.title.setStyleSheet("font-size:18px")
        self.title.textChanged.connect(self.write_state)
        top.addWidget(self.title, 1)
        for name, fn in (("Save", self.save), ("Close", self.close_form)):
            b = QPushButton(name)
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)
        when = QHBoxLayout()
        when.addWidget(QLabel("Dec 24, 2026"))
        self.start = SuggestEdit("Start time", self, TIMES)
        self.start.taken = event["start"] if event else "9:00 AM"
        self.start.put(self.start.taken)
        self.start.setFixedWidth(150)
        when.addWidget(self.start)
        when.addWidget(QLabel("30 minutes"))
        when.addStretch(1)
        lay.addLayout(when)
        body = QHBoxLayout()
        left = QVBoxLayout()
        self.place = QLineEdit()
        self.place.setAccessibleName("Add location")
        self.place.setPlaceholderText("Add location")
        left.addWidget(self.place)
        self.notes = QTextEdit()
        self.notes.setAccessibleName("Add description")
        self.notes.setPlaceholderText("Add description")
        left.addWidget(self.notes, 1)
        body.addLayout(left, 3)
        right = QVBoxLayout()
        label = QLabel("Guests")
        label.setStyleSheet("font-weight:600")
        right.addWidget(label)
        self.guests = list(event["guests"]) if event else []
        self.guest_box = SuggestEdit("Add guests", self, CONTACTS, free=_address, keeps=False, on_pick=self.add_guest)
        right.addWidget(self.guest_box)
        self.chips = QVBoxLayout()
        right.addLayout(self.chips)
        right.addStretch(1)
        body.addLayout(right, 2)
        lay.addLayout(body, 1)
        self.show_chips()
        f.show()
        f.raise_()
        self.write_state()

    def show_chips(self) -> None:
        while self.chips.count():
            item = self.chips.takeAt(0)
            for w in ([item.widget()] if item.widget() is not None else
                      [item.layout().itemAt(i).widget() for i in range(item.layout().count())]):
                if w is not None:
                    w.hide()
                    w.deleteLater()
        for g in self.guests:
            line = QHBoxLayout()
            line.addWidget(QLabel(g), 1)
            x = QPushButton("x")
            x.setAccessibleName(f"Remove {g}")
            x.setFixedWidth(34)
            x.clicked.connect(lambda _=False, g=g: self.remove_guest(g))
            line.addWidget(x)
            self.chips.addLayout(line)

    def add_guest(self, value: str) -> None:
        if value not in self.guests:
            self.guests.append(value)
        self.show_chips()

    def remove_guest(self, value: str) -> None:
        self.guests.remove(value)
        self.show_chips()
        self.write_state()

    def close_form(self) -> None:
        if self.form is not None:
            for box in (self.start, self.guest_box):
                box.list.hide()
                box.list.deleteLater()
            self.form.hide()
            self.form.deleteLater()
            self.form = self.editing = self.guest_box = None
            self.page.show()
        self.write_state()

    def save(self) -> None:
        if self.form is None:
            return
        event = self.editing if self.editing is not None else {}
        # Only what the page has taken: a time from the list, guests that became chips. Text left in a box is not saved.
        event.update(title=self.title.text().strip(), start=self.start.taken, guests=list(self.guests))
        if self.editing is None:
            self.events.append(event)
        self.saves += 1
        self.close_form()
        self.show_day()
        self.write_state()

    def page_state(self) -> dict:
        open_ = self.form is not None and self.guest_box is not None
        return {"events": [dict(e) for e in self.events], "saves": self.saves, "form_open": open_,
                "guests_now": list(self.guests) if open_ else [],
                "guest_text": self.guest_box.text() if open_ else ""}


class OpenEventApp(EventApp):
    """The same, with the form of "dummy event" open, as when the user says "add a guest to this event"."""

    task = "event_open"
    OPEN = "dummy event"


class TripApp(PageWindow):
    task = "trip"

    def window_name(self) -> str:
        return "Trip planner"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.fit(1100, 700)
        self.searched: dict | None = None
        self.searches = 0
        lay = QVBoxLayout(self)
        head = QLabel("Where are you going?")
        head.setStyleSheet("font-size:20px;font-weight:600")
        lay.addWidget(head)
        row = QHBoxLayout()
        self.origin = SuggestEdit("From", self, PLACES)
        self.to = SuggestEdit("To", self, PLACES)
        row.addWidget(self.origin, 1)
        row.addWidget(self.to, 1)
        lay.addLayout(row)
        more = QHBoxLayout()
        for name in ("One way", "1 traveller", "Any time"):
            more.addWidget(QPushButton(name))
        more.addStretch(1)
        go = QPushButton("Search")
        go.clicked.connect(self.search)
        more.addWidget(go)
        lay.addLayout(more)
        self.said = QLabel("Choose where you leave from and where you go.")
        lay.addWidget(self.said)
        lay.addStretch(1)

    def search(self) -> None:
        self.searches += 1
        a, b = self.origin.taken, self.to.taken
        if not a or not b:
            self.said.setText("Choose a place from the list for " + ("From" if not a else "To") + " first.")
        else:
            self.searched = {"from": a, "to": b}
            self.said.setText(f"3 trips from {a} to {b}.")
        self.write_state()

    def page_state(self) -> dict:
        return {"searched": self.searched, "searches": self.searches,
                "from": self.origin.taken, "to": self.to.taken}


FORM_APPS: dict[str, type[BenchWindow]] = {cls.task: cls for cls in (EventApp, OpenEventApp, TripApp)}
