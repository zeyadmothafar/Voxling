"""A guest card, and any glass control, is taken down cleanly while the user is typing in it.

Found on 25 Dec 2026: Qt takes the focus off a widget from inside its destructor, the control's ``Fx`` still got that
FocusOut, and touching the half-deleted widget there raised inside the destructor. In the app's own event loop that was
seen as an error in the log; when Python code makes Qt delete (``sendPostedEvents``, as ``flush`` here and other tests'
teardowns do) it is an access violation. So without the fix some of these tests do not fail: they crash the test run,
and Python's fault handler names the test.

On Qt's offscreen platform; every name and address is made up.
"""
from __future__ import annotations

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from tests.test_allow_all import qapp  # noqa: F401 - the offscreen app
from tests.test_guest_card_ui import click_into, ctx, guest, question
from voxling.core import guest_card
from voxling.ui import guest_card as ui
from voxling.ui import motion
from voxling.ui import widgets as W


def flush() -> None:
    """Delete what was told to go, then deliver the rest. In this order: other events first would move the focus off a
    box before it is deleted, and it is the box that still has the focus that these tests are about."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def alive(kind: type) -> int:
    return sum(isinstance(w, kind) for w in QApplication.allWidgets())


@pytest.fixture(autouse=True)
def clean(qapp):  # noqa: F811
    flush()
    yield
    flush()
    motion.set_preference("system")
    guest_card.drop("t-1")


@pytest.fixture
def card(clean):
    c = ui.GuestCard(ctx())
    yield c
    if shiboken6.isValid(c):
        c._answered = True
        c.close()
        c.deleteLater()


def type_into(c: ui.GuestCard) -> QWidget:
    """The user clicked into the first address box, and it really has the focus."""
    box = c.rows[0].box
    click_into(box)
    QApplication.processEvents()
    assert QApplication.focusWidget() is box
    return box


def test_a_card_is_replaced_a_hundred_times_while_its_box_has_the_focus(card):
    rows, boxes = alive(ui._Row), alive(W.GlassLineEdit)
    card.ask(question(guest("Zed"), guest("Kim")))
    flush()
    timers = len(card.findChildren(QTimer))
    for i in range(100):
        old = type_into(card)
        card.ask(question(guest("Zed"), guest("Kim"), cid=f"c-{i}"))
        flush()
        assert not shiboken6.isValid(old), i
        assert (alive(ui._Row) - rows, alive(W.GlassLineEdit) - boxes) == (2, 2), i  # only the new question's
    assert len(card.findChildren(QTimer)) == timers


def test_a_card_answered_and_asked_again_while_its_box_has_the_focus(card):
    """The way it went in the tests that crashed: typed, answered (the card hides), and the next question comes."""
    for i in range(10):
        card.ask(question(guest("Zed"), cid=f"c-{i}"))
        QApplication.processEvents()  # the card comes up again, and the box of the question before has the focus again
        flush()
        type_into(card).setText("zed@example.com")
        card.no.click()
        assert not card.isVisible()


def test_an_old_row_tells_the_card_nothing_more(card):
    card.ask(question(guest("Zed")))
    old = type_into(card)
    card.ask(question(guest("Zed"), cid="c-2"))
    guest_card.drop("t-1")
    old.setText("late@example.com")  # still there until the event loop comes round
    assert guest_card.take("t-1") == {} and card.answers() == {} and not card.yes.isEnabled()


@pytest.mark.parametrize("closed", [False, True])
def test_a_card_goes_while_its_box_has_the_focus(card, closed):
    rows = alive(ui._Row)
    card.ask(question(guest("Zed")))
    type_into(card)
    if closed:
        card.close()  # as the overlay does when Voxling stops
    card.deleteLater()
    flush()
    assert not shiboken6.isValid(card) and alive(ui._Row) == rows


def test_the_wait_before_yes_is_one_timer_that_starts_again_and_goes_with_the_card(card, monkeypatch):
    monkeypatch.setattr(ui, "ARM_MS", 60_000)
    card.ask(question(guest("Zed", "zed@example.com", "given")))
    card.ask(question(guest("Zed", "zed@example.com", "given"), cid="c-2"))
    waiting = [t for t in card.findChildren(QTimer) if t.isActive() and t.interval() == 60_000]
    assert len(waiting) == 1 and not card.yes.isEnabled()
    waiting[0].timeout.emit()
    assert card.yes.isEnabled()
    card.ask(question(guest("Zed", "zed@example.com", "given"), cid="c-3"))
    assert not card.yes.isEnabled()  # the next question waits anew
    card.deleteLater()
    flush()
    assert not shiboken6.isValid(waiting[0])


@pytest.mark.parametrize("animate", ["on", "off"])
@pytest.mark.parametrize("make", [lambda: W.GlassLineEdit("x"), lambda: W.button("x", "primary"),
                                  lambda: W.Disclosure("x")], ids=["box", "button", "disclosure"])
def test_a_glass_control_is_deleted_while_it_has_the_focus(clean, make, animate):
    """The cause itself, without a guest card: a page anywhere in the app that is rebuilt under the user's caret."""
    motion.set_preference(animate)
    window, row = QWidget(), QWidget()
    control = make()
    QVBoxLayout(row).addWidget(control)
    QVBoxLayout(window).addWidget(row)
    window.show()
    window.activateWindow()
    control.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is control
    row.deleteLater()
    flush()
    assert not shiboken6.isValid(control)
    window.close()
    window.deleteLater()


def test_a_replaced_row_gives_up_the_focus_at_once_and_its_box_tells_the_card_nothing(card, monkeypatch):
    """The card's own part of the fix, each half by what it does: the old box has no focus as soon as the next
    question is up (not only once Qt has deleted it), and what is typed into it afterwards is put nowhere."""
    card.ask(question(guest("Zed")))
    old = type_into(card)
    card.ask(question(guest("Zed"), cid="c-2"))
    assert not old.hasFocus() and QApplication.focusWidget() is not old
    put: list = []
    monkeypatch.setattr(guest_card, "put", lambda *a: put.append(a))
    old.setText("late@example.com")  # still there until the event loop comes round
    assert put == [], "an old row is no part of this card any more"
    card.rows[0].box.setText("now@example.com")
    assert put, "the row of the question that is up still tells it"
