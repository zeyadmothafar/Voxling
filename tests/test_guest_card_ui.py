"""The guest card (``ui.guest_card``): who is invited, shown before anything with a guest is saved.

On Qt's offscreen platform, with a made-up question: no real window of the user's, no calendar and no account. Every
address is made up, at example.com.
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from tests.test_allow_all import _ctx, qapp  # noqa: F401 - the offscreen app and a context with made-up settings
from voxling.core import guest_card
from voxling.ui import guest_card as ui
from voxling.ui import i18n, motion

SARA, OMAR = "sara@example.com", "omar@example.com"
INVITES = "Google Calendar emails them the invitation when it is saved."


@pytest.fixture(autouse=True)
def still(qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui, "ARM_MS", 0)  # "Yes" can be pressed at once: the wait before it has tests of its own
    yield
    # No event loop runs here, so what was told to go (``deleteLater``) would stay for some later test file to delete.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    motion.set_preference("system")
    i18n.set_language("en")
    qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def ctx():
    return _ctx(motion="off")  # every change lands in one step: a window is hidden the moment it is told to go


def guest(said, address="", source="", name="", options=(), state=None):
    return {"said": said, "address": address, "source": source, "name": name, "options": list(options),
            "state": state or ("ok" if address else "which" if options else "unknown")}


def question(*guests, cid="c-1", token="t-1", emails=True, new=True, notice=(INVITES,)):
    card = {"kind": "guests", "token": token, "title": "Budget review", "when": "Friday 25 December 2026, 19:00",
            "calendar": "Google Calendar", "new": new, "emails": emails, "notice": list(notice), "guests": list(guests)}
    return {"id": cid, "kind": "send", "title": "Save", "detail": "", "skill": "office.calendar_event", "card": card}


@pytest.fixture
def card(qapp):  # noqa: F811
    c = ui.GuestCard(ctx())
    c.said = []
    c.answered.connect(lambda cid, ok: c.said.append((cid, ok)))
    yield c
    c._answered = True
    c.close()
    c.deleteLater()
    guest_card.drop("t-1")


def click_into(box):
    press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5), Qt.MouseButton.LeftButton,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(box, press)


def test_the_card_lists_the_event_and_every_guest_by_the_whole_address(card):
    card.ask(question(guest("Sara", SARA, "list", "Sara Ahmed"), guest(OMAR, OMAR, "given")))
    assert card.isVisible() and card.heading.text() == "Invite these guests?"
    assert card.about.text() == "\u201cBudget review\u201d \u00b7 Friday 25 December 2026, 19:00 \u00b7 Google Calendar"
    sara, omar = card.rows
    assert (sara.name.text(), sara.box.text(), sara.source.text()) == ("Sara Ahmed", SARA, "From your people list")
    assert (omar.name.text(), omar.box.text(), omar.source.text()) == ("", OMAR, "The address you gave")  # the address once
    assert not omar.name.isVisibleTo(card) and sara.name.isVisibleTo(card)  # and no empty room where a name would be
    assert card.notice.text() == INVITES and card.yes.text() == "Yes, invite" and card.yes.isEnabled()
    assert card.answers() == {} and guest_card.take("t-1") == {}


def test_a_suggestion_says_that_the_calendar_suggested_it(card):
    card.ask(question(guest("Kim", "kim@example.com", "suggestion", "Kim Park")))
    assert card.rows[0].source.text() == "Suggested by the calendar" and card.rows[0].name.text() == "Kim Park"


def test_yes_waits_for_every_address_and_the_box_takes_one(card):
    card.ask(question(guest("Zed"), guest(OMAR, OMAR, "given")))
    zed = card.rows[0]
    assert zed.source.text() == "No address yet" and zed.box.placeholderText() == "Type or paste the email address"
    assert not card.yes.isEnabled() and card.hint.text() == "Type the missing address, or say it."
    card.yes.click()
    assert card.said == [] and card.isVisible()  # a yes that can not be pressed answers nothing
    zed.box.setText("zed@example")
    assert not card.yes.isEnabled() and zed.box.error  # not an address yet
    zed.box.setText("  zed@example.com ")
    assert card.yes.isEnabled() and not zed.box.error and zed.source.text() == "Typed here"
    card.yes.click()
    assert card.said == [("c-1", True)] and guest_card.take("t-1") == {0: "zed@example.com"} and not card.isVisible()


def test_what_is_typed_goes_out_at_once_for_a_yes_that_is_spoken(card):
    card.ask(question(guest("Zed")))
    card.rows[0].box.setText("zed@example.com")
    assert guest_card.take("t-1") == {0: "zed@example.com"}  # nothing was pressed
    card.resolved("c-1")
    assert not card.isVisible() and card.said == []  # answered by voice: the card goes and says nothing itself


def test_a_name_that_fits_two_people_is_chosen_on_the_card(card):
    options = [{"name": "Sara Ahmed", "address": SARA, "source": "list"},
               {"name": "Sara Khan", "address": "s.khan@example.com", "source": "suggestion"}]
    card.ask(question(guest("Sara", options=options)))
    row = card.rows[0]
    # The address stands in its brackets as one piece that reads left to right, whatever the line around it does.
    assert [c.text() for c in row.choices] == [f"Sara Ahmed  \u2066<{SARA}>\u2069", "Sara Khan  \u2066<s.khan@example.com>\u2069"]
    assert ui.option_text({"name": "", "address": SARA}) == f"\u2066{SARA}\u2069"
    assert not card.yes.isEnabled()
    row.choices[1].click()
    assert row.box.text() == "s.khan@example.com" and row.source.text() == "Suggested by the calendar" and card.yes.isEnabled()
    row.choices[0].click()
    assert row.source.text() == "From your people list"
    card.yes.click()
    assert guest_card.take("t-1") == {0: SARA}


def test_a_wrong_address_can_be_put_right_and_an_emptied_box_stops_the_yes(card):
    card.ask(question(guest("Sara", SARA, "list", "Sara Ahmed")))
    row = card.rows[0]
    row.box.setText("sara.ahmed@example.com")
    assert row.source.text() == "Typed here" and card.answers() == {0: "sara.ahmed@example.com"}
    row.box.setText("")
    assert not card.yes.isEnabled() and row.source.text() == "No address yet" and guest_card.take("t-1") == {0: ""}
    row.box.setText(SARA)
    assert card.answers() == {} and row.source.text() == "From your people list"


def test_no_and_the_close_button_answer_no_once(card):
    card.ask(question(guest(OMAR, OMAR, "given")))
    card.no.click()
    card.no.click()
    assert card.said == [("c-1", False)]
    card.ask(question(guest(OMAR, OMAR, "given"), cid="c-2"))
    card.close_button.clicked.emit()
    assert card.said == [("c-1", False), ("c-2", False)]
    card.ask(question(guest(OMAR, OMAR, "given"), cid="c-3"))
    card.resolved("c-9")  # some other question
    assert card.isVisible()
    card.resolved("c-3")
    assert not card.isVisible() and len(card.said) == 2


def test_the_wording_follows_what_happens_with_the_guests(card):
    card.ask(question(guest(OMAR, OMAR, "given"), emails=False, notice=("No invitation is emailed.",)))
    assert card.heading.text() == "Add these guests?" and card.yes.text() == "Yes, add them"
    card.ask(question(guest(OMAR, OMAR, "given"), emails=None, notice=("Voxling sends nothing.",), cid="c-2"))
    assert card.yes.text() == "Yes, go on" and card.notice.text() == "Voxling sends nothing."
    card.ask(question(guest(OMAR, OMAR, "given"), new=False, cid="c-3"))
    assert card.heading.text() == "Add these guests?" and card.yes.text() == "Yes, invite"
    assert len(card.rows) == 1  # the rows of the question before are gone


# --------------------------------------------------------------------------- the keyboard stays where it is


def test_the_card_does_not_take_the_keyboard_until_a_box_is_clicked(card):
    assert card.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    flags = card.windowFlags()
    assert flags & Qt.WindowType.WindowStaysOnTopHint and flags & Qt.WindowType.Tool == Qt.WindowType.Tool
    card.ask(question(guest("Zed"), guest(OMAR, OMAR, "given")))
    assert not card.has_keys
    for button in (card.yes, card.no, card.close_button):
        assert button.focusPolicy() == Qt.FocusPolicy.NoFocus, button
    click_into(card.rows[0].box)
    assert card.has_keys
    card.ask(question(guest("Zed"), cid="c-2"))  # the next question starts without it again
    assert not card.has_keys


def test_a_press_on_a_button_never_asks_for_the_keyboard(card, monkeypatch):
    taken = []
    monkeypatch.setattr(card, "take_keys", lambda box: taken.append(box))
    options = [{"name": "Sara Ahmed", "address": SARA, "source": "list"}]
    card.ask(question(guest("Sara", options=options)))
    card.rows[0].choices[0].click()
    card.yes.click()
    assert not taken and card.said == [("c-1", True)]


def test_enter_in_a_box_is_no_yes_and_esc_is_a_no(card):
    """Fifth review (25 Dec 2026): Enter in a box counted as Yes once every guest had an address, so the key that ends
    a typed address also sent the invitations. Only the Yes button approves."""
    card.ask(question(guest("Zed")))
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        card.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
    assert card.said == []  # no address yet: Enter says nothing
    card.rows[0].box.setText("zed@example.com")
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        enter = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        card.keyPressEvent(enter)
        assert enter.isAccepted()  # ... and it goes nowhere else
    assert card.said == [] and card.isVisible() and not guest_card.pressed("t-1")  # every address is there: still no yes
    card.yes.click()
    assert card.said == [("c-1", True)]
    card.ask(question(guest("Zed"), cid="c-2"))
    card.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    assert card.said == [("c-1", True), ("c-2", False)]


def test_a_guest_without_an_address_is_in_sight_in_a_long_list(card, qapp):  # noqa: F811
    card.ask(question(*[guest(f"g{i}@example.com", f"g{i}@example.com", "given") for i in range(12)], guest("Zed")))
    qapp.processEvents()
    last = card.rows[-1]
    assert card.area.height() <= ui.MAX_LIST_H < card.list.sizeHint().height()  # the list scrolls
    top = last.mapTo(card.area.viewport(), last.rect().topLeft()).y()
    assert 0 <= top < card.area.viewport().height()  # and the one who needs an address is shown


def test_the_card_stands_at_the_side_of_the_screen_and_stays_on_it():
    area, size, m = (0, 0, 1920, 1040), (480 + 60, 400 + 60), 30
    x, y = ui.side_place(area, size, m, rtl=False)
    assert x + size[0] - m == 1920 - ui.EDGE and y == (1040 - size[1]) // 2  # the pane, 24 px from the right
    x, _y = ui.side_place(area, size, m, rtl=True)
    assert x + m == ui.EDGE  # right to left: at the left
    x, y = ui.side_place((-1920, 0, 400, 300), size, m, rtl=False)  # a screen smaller than the card
    assert -1920 - m <= x and y >= -m


# --------------------------------------------------------------------------- right to left


def test_arabic_reads_right_to_left_and_an_address_stays_left_to_right(qapp):  # noqa: F811
    i18n.set_language("ar")
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    c = ui.GuestCard(ctx())
    try:
        c.ask(question(guest("سارة", SARA, "list", "سارة أحمد"), guest("Zed")))
        assert c.isRightToLeft()
        row = c.rows[0]
        assert row.name.text() == "سارة أحمد" and row.box.text() == SARA
        assert row.box.layoutDirection() == Qt.LayoutDirection.LeftToRight  # sara@example.com is never mirrored
        assert row.box.alignment() & Qt.AlignmentFlag.AlignRight  # and stands at the leading side, the right
        assert row.isRightToLeft() and row.name.isRightToLeft()
        assert c.about.alignment() & Qt.AlignmentFlag.AlignRight  # the event's line too, though its title is in Latin letters
        for text in (c.heading.text(), row.source.text(), c.rows[1].source.text(), c.yes.text(), c.no.text(), c.hint.text(),
                     c.rows[1].box.placeholderText()):
            assert text and not any("a" <= ch.lower() <= "z" for ch in text), text  # every word of it is in Arabic
    finally:
        c._answered = True
        c.close()
        c.deleteLater()
        guest_card.drop("t-1")


# --------------------------------------------------------------------------- the overlay sends a guest question here


def test_a_question_with_a_card_goes_to_the_card_and_any_other_to_the_pill(qapp):  # noqa: F811
    from tests.test_ui_overlay import Rig
    from voxling.core.config import Settings

    rig = Rig(settings=Settings(motion="off"))
    try:
        rig.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Click Send", "timeout_s": 30, "x": None, "y": None})
        assert rig.overlay.pill is not None and rig.overlay._guest_card is None
        rig.bridge.confirmResolved.emit("c-1")
        rig.bridge.confirmRequested.emit({**question(guest("Zed"), cid="c-2"), "timeout_s": 120})
        shown = rig.overlay._guest_card
        assert shown is not None and shown.isVisible() and shown.request_id == "c-2"
        assert rig.overlay.pill.request_id != "c-2"  # the pill does not ask it as well
        shown.rows[0].box.setText("zed@example.com")
        shown.yes.click()
        assert rig.answers == [("c-2", True)] and guest_card.take("t-1") == {0: "zed@example.com"}
        rig.bridge.confirmRequested.emit({**question(guest("Zed"), cid="c-3"), "timeout_s": 120})
        rig.bridge.confirmResolved.emit("c-3")  # answered by voice, or its time ran out
        assert not shown.isVisible() and rig.answers == [("c-2", True)]
    finally:
        rig.close()
        guest_card.drop("t-1")
