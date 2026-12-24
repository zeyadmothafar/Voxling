"""The benchmark's page-like forms: a box's text counts only once the page has taken it. No model, nothing on screen."""
from __future__ import annotations

import pytest

from voxling.bench.tasks import BY_ID, FORM_TASKS


@pytest.fixture
def qt(tmp_path):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    made = []

    def open_(cls):
        w = cls(str(tmp_path / f"{cls.task}.json"))
        w._timer.stop()  # the tests say when the keyboard moved on
        if getattr(cls, "OPEN", "") and w.form is None:
            w.open_form(next(e for e in w.events if e["title"] == cls.OPEN))
        made.append(w)
        return w

    yield open_
    for w in made:
        w.close()
        w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert app is not None


def keys(box, text="", *named, at_once=False):
    """Type into a box the way the benchmark's keyboard does: one key event at a time."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    for ch in text:
        QApplication.sendEvent(box, QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, ch))
    if text and not at_once and hasattr(box, "offer"):
        box.offer()  # the moment a page takes before it offers anything has passed
    for name in named:
        key = {"enter": Qt.Key.Key_Return, "down": Qt.Key.Key_Down, "escape": Qt.Key.Key_Escape}[name]
        QApplication.sendEvent(box, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier,
                                              "\r" if name == "enter" else ""))


def test_every_form_task_has_a_window_and_fails_untouched():
    from voxling.bench.form_apps import FORM_APPS, EventApp

    start = {"events": [dict(e) for e in EventApp.EVENTS], "form_open": False, "searched": None}
    for t in FORM_TASKS:
        assert t.app in FORM_APPS and BY_ID[t.id] is t
        assert t.check(start) is False, t.id
        assert t.on_the_way and not t.wrong("Save" if t.app != "trip" else "Search")


def test_a_typed_address_is_no_guest_until_the_page_takes_it(qt):
    from voxling.bench.form_apps import OpenEventApp

    w = qt(OpenEventApp)
    keys(w.guest_box, "sam@example.com")
    assert w.guest_box.text() == "sam@example.com" and w.guests == [] and w.guest_box.list.count() >= 1
    w.save()  # what the job of 24 Dec did: the text was in the box, and the event was saved without it
    state = w.state()
    assert not BY_ID["ev_guest"].check(state) and state["events"][1]["guests"] == []


def test_an_enter_that_comes_with_the_text_is_too_early(qt):
    """What typing with "press Enter" did on the real page: the page had not offered anything yet."""
    from voxling.bench.form_apps import OpenEventApp

    w = qt(OpenEventApp)
    keys(w.guest_box, "sam@example.com", "enter", at_once=True)
    assert w.guests == [] and w.guest_box.text() == "sam@example.com" and w.guest_box.list.isHidden()
    w.guest_box.offer()
    assert not w.guest_box.list.isHidden()
    keys(w.guest_box, "", "enter")
    assert w.guests == ["sam@example.com"]


def test_enter_or_a_pick_from_the_list_makes_the_guest_and_empties_the_box(qt):
    from voxling.bench.form_apps import OpenEventApp

    w = qt(OpenEventApp)
    keys(w.guest_box, "sam@example.com", "enter")
    assert w.guests == ["sam@example.com"] and w.guest_box.text() == "" and w.guest_box.list.isHidden()
    keys(w.guest_box, "pri")
    w.guest_box.list.setCurrentRow(0)  # as UI Automation selects a line of the list
    assert w.guests == ["sam@example.com", "priya@example.com"]
    w.remove_guest("priya@example.com")
    w.save()
    assert BY_ID["ev_guest"].check(w.state())


def test_a_value_put_in_without_the_keyboard_is_put_back(qt):
    from voxling.bench.form_apps import OpenEventApp, TripApp

    w = qt(OpenEventApp)
    w.guest_box.setText("sam@example.com")  # what UI Automation's Value pattern does
    assert w.guest_box.text() == "" and w.refused == 1 and w.guests == []
    w.title.setText("Lunch")  # a plain box takes it
    assert w.title.text() == "Lunch"
    t = qt(TripApp)
    t.origin.setText("Leeds, United Kingdom")
    assert t.origin.text() == "" and t.origin.taken == ""


def test_a_place_counts_only_when_it_was_picked(qt):
    from voxling.bench.form_apps import TripApp

    w = qt(TripApp)
    keys(w.origin, "Leeds")
    assert w.origin.taken == "" and [w.origin.list.item(i).text() for i in range(w.origin.list.count())] == [
        "Leeds, United Kingdom"]
    w.origin.left()  # the keyboard moved on without a pick
    assert w.origin.text() == "" and w.dropped == 1
    keys(w.origin, "Leeds", "enter")
    keys(w.to, "L", "down", "down", "escape")
    assert w.to.taken == "" and w.to.list.isHidden()
    w.to.put("")
    keys(w.to, "Lyon", "enter")
    w.search()
    assert BY_ID["trip"].check(w.state())


def test_a_new_event_needs_its_title_time_and_guest(qt):
    from voxling.bench.form_apps import EventApp

    w = qt(EventApp)
    assert w.form is None
    w.open_form(None)
    w.title.setText("Budget plan")
    w.start.selectAll()
    keys(w.start, "3:00", "enter")
    assert w.start.taken == "3:00 PM"
    keys(w.guest_box, "priya@example.com", "enter")
    w.save()
    assert BY_ID["ev_new"].check(w.state())
