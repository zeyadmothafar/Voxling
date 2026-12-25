"""The guest card: who is invited to a calendar event, shown before anything with a guest is saved.

A question that carries a card (``core.guest_card``, made by ``skills.guests.card``) is shown here in place of the small
question pill. It lists the event and every guest: the name that was said, where the address comes from, and the whole
address in a box. A box takes an address that is typed or pasted, for a guest whose address is unknown or wrong; a name
that fits several people has their names and addresses to choose from. Under them it says whether an invitation is
emailed. "Yes" can be pressed once every guest has an address; a yes that is spoken counts with what the card holds then,
which is why every change goes to ``core.guest_card.put`` at once.

The card comes up without taking the keyboard: Voxling is working in another app, and keys the user types must not go
astray. Its buttons work without that. Only a click into an address box gives the card the keyboard, because the user
then wants to type there.

It comes up at a fixed place, over whatever the user is doing: "Yes" can be pressed only a moment after that
(``ARM_MS``), so a click that was on its way to the app underneath approves nothing. Every question is placed anew, on
the screen the pointer is on, and sized so that its buttons are on that screen.

Voxling never acts on its own windows, so it cannot press "Yes" itself. An address is never logged here.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QEvent, QLocale, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QKeyEvent, QScreen
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..core import guest_card
from ..core.people import box_address, same_address
from . import overlay_win32 as win32
from . import widgets as W
from .bridge import AppContext
from .i18n import N_, current, tr

WIDTH = 480
MAX_LIST_H = 400  # more guests than fit scroll
AROUND_LIST_H = 330  # the rest of the card and the room it leaves on a small screen
EDGE = 24  # between the card and the side of the screen
ARM_MS = 600  # "Yes" can be pressed this long after the card came up, and not before
LRI, PDI = "\u2066", "\u2069"  # an address reads left to right, also inside a line that reads right to left
SOURCES = {
    "given": N_("The address you gave"),  # tr: on the guest card, under a guest's name: where the email address comes from
    "list": N_("From your people list"),  # tr: on the guest card, under a guest's name: where the email address comes from
    "suggestion": N_("Suggested by the calendar"),  # tr: on the guest card, under a guest's name: where the email address comes from
    "typed": N_("Typed here"),  # tr: on the guest card, under a guest's name: the address was typed on this card
    "passed": N_("Chosen on this card"),  # tr: on the guest card, under a guest's name: the user pressed the address offered on this card
    "before": N_("Typed on the card before"),  # tr: on the guest card, under a guest's name: the user typed this address on the guest card a moment ago, before that card was replaced by this one
}
NO_ADDRESS = N_("No address yet")  # tr: on the guest card, under a guest's name
WHICH = N_("More than one person fits. Choose one:")  # tr: on the guest card, above the people a name fits
NOT_SAID = N_("You did not say this address. Choose it if it is right, or type another:")  # tr: on the guest card, above an email address that came with the request although the user did not say or type it
TYPE_IT = N_("Type or paste the email address")  # tr: placeholder of an address box on the guest card
# The calendar an event is made in, by the app's key (``skills.events.LABELS`` has the same in the model's English).
CALENDARS = {
    "google": N_("Google Calendar"),  # tr: the name of Google's calendar, as Google writes it in your language
    "outlook": N_("Outlook on this PC"),  # tr: the Outlook program installed on the computer, not the website
    "outlook_web": N_("Outlook on the web"),  # tr: Outlook's website, not the installed program
    "teams": N_("Microsoft Teams"),
    "teams_web": N_("Microsoft Teams on the web"),  # tr: the Teams website, not the installed program
}


def when_text(start: str, written: str = "") -> str:
    """An event's day and time in the interface's language: "Friday 25 December 2026, 19:00". ``written``: what the
    question itself says (in the model's English), for a start that can't be read."""
    try:
        at = datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return written
    names = QLocale(current())
    return tr("{weekday} {day} {month} {year}, {time}",  # tr: an event's day and time on the guest card, such as "Friday 25 December 2026, 19:00": order it as your language does
              weekday=names.standaloneDayName(at.isoweekday(), QLocale.FormatType.LongFormat), day=at.day,
              month=names.monthName(at.month, QLocale.FormatType.LongFormat), year=at.year, time=f"{at:%H:%M}")


def side_place(area: tuple[int, int, int, int], size: tuple[int, int], margin: int, rtl: bool) -> tuple[int, int]:
    """Where the card's window goes in a screen's free area (x, y, w, h): its pane ``EDGE`` from the trailing side,
    in the middle of the height, and never off the screen. ``margin`` is the empty room around the pane."""
    ax, ay, aw, ah = area
    w, h = size
    x = ax + EDGE - margin if rtl else ax + aw - w - EDGE + margin
    x = max(ax - margin, min(x, ax + aw - w + margin))
    y = max(ay - margin, min(ay + (ah - h) // 2, ay + ah - h + margin))
    return x, y


def option_text(option: dict[str, Any]) -> str:
    """A person to choose: the name, and the address in its brackets, which stay around it in a right-to-left line."""
    address = f"{LRI}<{option['address']}>{PDI}"
    return f"{option['name']}  {address}" if option.get("name") else f"{LRI}{option['address']}{PDI}"


class _Row(QWidget):
    """One guest: the name that was said, where the address comes from, the address in a box, and who else it could be."""

    changed = Signal()

    def __init__(self, index: int, guest: dict[str, Any], rtl: bool):
        super().__init__()
        self.index, self.guest = index, guest
        self.first = str(guest.get("address") or "")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        said = str(guest.get("said") or "")
        name = str(guest.get("name") or "")
        shown = name if name and guest.get("source") in ("list", "suggestion") else said
        self.name = W.label(shown if shown != self.first else "", "strong")
        self.source = W.label("", "caption")
        head.addWidget(self.name)
        head.addWidget(self.source, 1)
        self.name.setVisible(bool(self.name.text()))  # a guest who was given by the address has it once, in the box
        lay.addLayout(head)
        self.choices: list[W.GlassButton] = []
        options = [o for o in guest.get("options") or () if isinstance(o, dict) and o.get("address")]
        if options and not self.first:
            unsaid = all(o.get("source") == "passed" for o in options)
            lay.addWidget(W.label(tr(NOT_SAID if unsaid else WHICH), "caption", wrap=True))
            for option in options:
                choice = W.button(option_text(option), "example")
                choice.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                choice.clicked.connect(lambda _=False, a=str(option["address"]): self.box.setText(a))
                self.choices.append(choice)
                lay.addWidget(choice)
        # The box starts with the address the question names, and with nothing else: what was typed on a card before
        # this one is that address already, or it is nowhere (``skills.guests.found``).
        start = self.first
        self.box = W.GlassLineEdit(start)
        self.box.setPlaceholderText(tr(TYPE_IT))
        self.box.setMaxLength(254)
        # An address reads left to right in every language; in a right-to-left window it stands at the leading (right) side.
        self.box.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.box.setAlignment((Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter)
        self.box.setAccessibleName(tr("Email address of {name}", name=shown or said))  # tr: the name of an address box for screen readers; {name} is a guest
        self.box.textChanged.connect(self._on_text)
        lay.addWidget(self.box)
        self._on_text(start, tell=False)

    def text(self) -> str:
        return " ".join(self.box.text().split())

    def address(self) -> str:
        """The one address the box holds, as the skill will read it too (``people.box_address``), or ""."""
        return box_address(self.text())

    def ok(self) -> bool:
        return bool(self.address())

    def touched(self) -> bool:
        return self.text() != self.first

    def _on_text(self, _text: str = "", tell: bool = True) -> None:
        text = self.text()
        if not text:
            self.source.setText(tr(NO_ADDRESS))
        elif text == self.first:
            self.source.setText(tr(SOURCES.get(str(self.guest.get("source") or ""), "")) if self.guest.get("source") else "")
        else:
            option = next((o for o in self.guest.get("options") or () if same_address(o.get("address"), self.address() or text)), None)
            self.source.setText(tr(SOURCES.get(str(option.get("source") or ""), SOURCES["list"])) if option else tr(SOURCES["typed"]))
        self.box.set_error(bool(text) and not self.ok())
        if tell:
            self.changed.emit()


class GuestCard(W.Window):
    """The card of one question. ``answered`` carries the question's id and the user's yes or no, like the pill's."""

    answered = Signal(str, bool)

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Guests"), (WIDTH, 300), (WIDTH, 200), resizable=False)  # tr: the title of the card that lists who is invited to an event
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint | Qt.WindowType.Tool
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.request_id = ""
        self.token = ""
        self.rows: list[_Row] = []
        # A guest's name sounds like a way to say yes: the words that count for this card in the interface's language
        # ("": none is left, only the button); None for every other card.
        self.emails: bool | None = None  # whether saying yes to this card emails an invitation
        self.has_keys = False  # the user clicked into a box: the card may have the keyboard
        self._answered = False
        self._armed = False  # "Yes" can be pressed: not in the first moment of a question (``ARM_MS``)
        self._arming = QTimer(self)  # one for the card, started again by each question, and gone with the card
        self._arming.setSingleShot(True)
        self._arming.setTimerType(Qt.TimerType.PreciseTimer)  # never early: a coarse one may be, by 5%
        self._arming.timeout.connect(self._arm)

        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        self.heading = W.label("", "strong")
        top.addWidget(self.heading, 1)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 52

        inner = QVBoxLayout()
        inner.setContentsMargins(24, 4, 24, 0)
        inner.setSpacing(8)
        self.about = W.label("", "muted", wrap=True)  # never "self.event": that name is QWidget's own method
        inner.addWidget(self.about)
        self.list = QWidget()
        self.list_lay = QVBoxLayout(self.list)
        self.list_lay.setContentsMargins(0, 4, 8, 4)
        self.list_lay.setSpacing(12)
        self.area = W.scroll_area(self.list)
        inner.addWidget(self.area, 1)
        self.notice = W.label("", "caption", wrap=True)
        inner.addWidget(self.notice)
        root.addLayout(inner, 1)

        foot = QHBoxLayout()
        foot.setContentsMargins(24, 10, 24, 18)
        foot.setSpacing(10)
        self.hint = W.label("", "caption", wrap=True)
        foot.addWidget(self.hint, 1)
        self.no = W.button(tr("No"), "secondary")  # tr: the button on the guest card that invites nobody
        self.yes = W.button(tr("Yes"), "primary")
        for b in (self.no, self.yes, self.close_button):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # a press never takes the keyboard from the app Voxling works in
        foot.addWidget(self.no)
        foot.addWidget(self.yes)
        root.addLayout(foot)

        self.no.clicked.connect(lambda: self._answer(False))
        self.yes.clicked.connect(lambda: self._answer(True))
        self.apply_theme()
        W.register_window(ctx, self)
        self._no_keys()

    # ------------------------------------------------------------------ one question

    def ask(self, request: dict[str, Any]) -> None:
        """Show the card of a question (``request["card"]``)."""
        card = guest_card.of(request) or {}
        self.request_id, self.token = str(request.get("id") or ""), str(card.get("token") or "")
        self._answered, self.has_keys = False, False
        self._no_keys()
        new, emails = bool(card.get("new", True)), card.get("emails")
        self.heading.setText(tr("Invite these guests?") if new and emails is not False else tr("Add these guests?"))  # tr: the question at the top of the guest card
        calendar = tr(CALENDARS[card["app"]]) if card.get("app") in CALENDARS else str(card.get("calendar") or "")
        parts = [f"\u201c{card.get('title')}\u201d" if card.get("title") else "",
                 when_text(str(card.get("start") or ""), str(card.get("when") or "")), calendar]
        self.about.setText(" \u00b7 ".join(p for p in parts if p))
        # At the leading side whatever script the title is in (a line of Latin letters would stand at the left).
        self.about.setAlignment((Qt.AlignmentFlag.AlignRight if self.isRightToLeft() else Qt.AlignmentFlag.AlignLeft)
                                | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)
        self._drop_rows()
        rtl = self.isRightToLeft()
        for i, guest in enumerate(g for g in card.get("guests") or () if isinstance(g, dict)):
            row = _Row(i, guest, rtl)
            row.changed.connect(self._changed)
            row.box.installEventFilter(self)
            self.rows.append(row)
            self.list_lay.addWidget(row)
        self.list_lay.addStretch(1)
        self.notice.setText(" ".join(tr(str(n)) for n in card.get("notice") or ()))
        self.notice.setVisible(bool(self.notice.text()))
        self.yes.setText(tr("Yes, invite") if emails is True else tr("Yes, add them") if emails is False else tr("Yes, go on"))  # tr: the confirming button of the guest card
        self.emails = emails
        # A click that was on its way to the app underneath when the card came up approves nothing: "Yes" is not to
        # press yet. A yes that is spoken, and "No", do not wait for it.
        self._arming.stop()
        self._armed = ARM_MS <= 0
        if not self._armed:
            self._arming.start(ARM_MS)
        self._update()
        self._fit()
        self._place()  # every question anew: this one may be longer, and the pointer may be on another screen now
        self.present()
        missing = next((row for row in self.rows if not row.ok()), None)
        if missing is not None:  # the guest who still needs an address is in sight, also in a long list
            self.area.ensureWidgetVisible(missing)

    def _drop_rows(self) -> None:
        """Take down the guests of the question before. A box the user was typing in gives up the focus first, and
        nothing of an old row reaches the card any more: the rows themselves go when Qt is back in its event loop."""
        for row in self.rows:
            row.box.clearFocus()
            row.box.removeEventFilter(self)
            row.changed.disconnect(self._changed)
        self.rows = []
        while self.list_lay.count():
            item = self.list_lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _arm(self) -> None:
        if not self._answered:
            self._armed = True
            self._update()

    def _screen(self) -> Any:
        """The screen this question is shown on: the one the pointer is on, else the main one."""
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()

    def _fit(self) -> None:
        """Size the card for its guests, no higher than the screen: a long list scrolls, and the buttons stay in sight."""
        W.settle_layouts(self)
        want = self.list.sizeHint().height()
        screen = self._screen()
        high = screen.availableGeometry().height() if screen is not None else 0
        room = high - AROUND_LIST_H if high else MAX_LIST_H
        list_h = min(max(160, min(MAX_LIST_H, room)), max(60, want + 4))
        pane = 200
        for _ in range(3):
            self.area.setFixedHeight(list_h)
            W.settle_layouts(self)
            pane = max(200, self.body.sizeHint().height())
            over = pane - (high - 2 * EDGE) if high else 0
            if over <= 0 or list_h <= 60:
                break
            list_h = max(60, list_h - over)  # a long notice, or people to choose from: the list gives the room
        self.set_pane_size(WIDTH, pane)

    def _place(self) -> None:
        """At the side of the screen the pointer is on, not over the middle of the app Voxling works in: the trailing
        side (the right; the left while the interface reads right to left), and wholly on that screen."""
        screen = self._screen()
        if screen is None:
            return
        handle = self.windowHandle()
        if handle is not None and isinstance(screen, QScreen) and handle.screen() is not screen:
            handle.setScreen(screen)
        area = screen.availableGeometry()
        x, y = side_place((area.x(), area.y(), area.width(), area.height()), (self.width(), self.height()), self.M,
                          self.isRightToLeft())
        self.move(x, y)
        self._placed = True

    def ready(self) -> bool:
        """Every guest has an email address: "Yes" can be pressed."""
        return bool(self.rows) and all(row.ok() for row in self.rows)

    def answers(self) -> dict[int, str]:
        """What the user typed or chose, by each guest's place in the list: only the boxes that were changed."""
        return {row.index: row.text() for row in self.rows if row.touched()}

    def _changed(self) -> None:
        guest_card.put(self.token, self.answers())  # at once: a yes that is spoken counts with what the card holds now
        self._update()

    def _update(self) -> None:
        self.yes.setEnabled(self.ready() and self._armed)
        for row in self.rows:
            for choice in row.choices:  # a person to choose is held as long as "Yes": a stray click picks nobody
                choice.setEnabled(self._armed)
        missing = sum(1 for row in self.rows if not row.ok())
        if missing:
            self.hint.setText(tr("Type the missing address, or say it."))  # tr: on the guest card, while a guest has no email address yet
        else:
            # Never that a yes can be said: only this card's Yes button invites anyone (fourth review, 25 Dec 2026).
            self.hint.setText(tr("To invite them, press Yes.") if self.emails is True else tr("To go on, press Yes."))  # tr: on the guest card, beside its buttons: only the Yes button counts, a spoken yes does not

    def _answer(self, approved: bool) -> None:
        if self._answered or (approved and not (self.ready() and self._armed)):
            return
        self._answered = True
        if approved:
            held = self.answers()
            guest_card.put(self.token, held)
            # The one thing that approves a guest card (``guest_card.press``): the skill invites nobody without it, and
            # it invites what the card holds at this moment (text that changes in a box afterwards is not taken).
            guest_card.press(self.token, held)
        self.answered.emit(self.request_id, bool(approved))
        self.dismiss()

    def resolved(self, confirm_id: str) -> None:
        """The question was answered some other way (by voice, or its time ran out): the card goes."""
        if str(confirm_id) == self.request_id and not self._answered:
            self._answered = True
            self.dismiss()

    # ------------------------------------------------------------------ the keyboard stays where it is

    def _native(self) -> bool:
        return win32.is_windows() and QGuiApplication.platformName() == "windows"

    def _no_keys(self) -> None:
        """The card does not take the keyboard when it comes up, and a press on its buttons does not give it to it."""
        self.has_keys = False
        if self._native():
            win32.ensure_ex_style(int(self.winId()), win32.WS_EX_NOACTIVATE | win32.WS_EX_TOOLWINDOW)

    def take_keys(self, box: QWidget) -> None:
        """The user clicked into an address box: now the card may have the keyboard, and the box the focus."""
        if not self.has_keys:
            self.has_keys = True
            if self._native():
                win32.ensure_ex_style(int(self.winId()), 0, win32.WS_EX_NOACTIVATE)
        self.activateWindow()
        box.setFocus(Qt.FocusReason.MouseFocusReason)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.MouseButtonPress and any(obj is row.box for row in self.rows):
            self.take_keys(obj)
        return super().eventFilter(obj, event)

    def bring_to_front(self) -> None:
        """Above the other windows, without becoming the active one."""
        if self._native():
            win32.raise_topmost(int(self.winId()))
        else:
            self.raise_()

    def before_show(self) -> None:
        """Placed by ``ask``, for every question: while one is open the user may move it."""
        if not self._placed:
            self._place()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - only while the user types in a box
        if event.key() == Qt.Key.Key_Escape:
            self._answer(False)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Enter in a box is no yes: only the Yes button approves a guest card (fifth review, 25 Dec 2026). Until then
            # Enter counted once every guest had an address, so the key that ends a typed address also sent invitations.
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - the caption's close button, or Esc: a no
        if not self._answered and self.request_id:
            self._answered = True
            self.answered.emit(self.request_id, False)
        super().closeEvent(event)


__all__ = ["ARM_MS", "CALENDARS", "GuestCard", "NOT_SAID", "NO_ADDRESS", "SOURCES", "TYPE_IT", "WHICH", "WIDTH", "option_text",
           "side_place", "when_text"]
