"""What the fourth check against the real Teams showed about the look (24 Dec 2026). Stand-ins only.

The make was confirmed, in 13 s and three looks: the new event was not on its week for the first ten seconds, and it
is not known whether it came with time or with the calendar being drawn anew. No look that did not find the event
could say more than "not known", and each scrolled through the week to say so.

Here: the look notes, second by second, whether the event was on the page, so that the next run tells which it was;
it can be told to only read, for that run; and the look at its own day once more waits for the event. A view that
can not say "not there" is still scrolled through: the scroll may be what finds the event. What the deletion did for nothing: ``tests/test_teams_calendar_delete.py``.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from types import SimpleNamespace

from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.win import uia

from tests.test_calendar_check import LATE as LATE_TODAY
from tests.test_calendar_check import TODAY as CC_TODAY
from tests.test_calendar_check import Calendar
from tests.test_teams_calendar import DAY, MADE, OTHER, TITLE, TODAY, App, Desk, Window, fast, looks, on_ticks  # noqa: F401


def watches(caplog) -> list[str]:
    return [r.getMessage()[len("calendar watch: "):] for r in caplog.records if r.getMessage().startswith("calendar watch:")]


# =========================================================================== the look's own timeline


def test_a_look_after_save_notes_when_the_event_was_on_the_page(monkeypatch, caplog):
    """An event that shows once its week was drawn a second time: the marks say "not there", the presses of the turn,
    and "there". Times, counts and signs: never a name."""
    window = Window([OTHER], hwnd=5, kind="fields", shows_on_load=2)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).say(app="teams")
    assert out["verified"] is True, out["summary"]
    (line,) = watches(caplog)
    marks = line.split()
    assert all(re.fullmatch(r"\d+\.\d(?:>|[-+]\d+)", m) for m in marks), line
    signs = "".join(re.sub(r"[\d.]", "", m) for m in marks)
    assert re.fullmatch(r">+-[->]*>>\+", signs), line  # to its week; not there; the turn (two presses); there
    assert marks[-1].endswith("+2") and TITLE not in line  # the two events of the page, the new one among them


def test_marks_are_about_a_second_apart_and_every_change_and_every_press_is_one(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(cc.time, "monotonic", lambda: clock[0])
    looker = cc._Looker(App(Window([MADE], hwnd=5, kind="fields")), 5, TITLE, DAY, "19:00", page_only=False,
                        seconds=9.0, fresh=True, today=TODAY, stop=None)
    looker.view = cc.View("week", DAY - timedelta(days=DAY.weekday()), DAY - timedelta(days=DAY.weekday()) + timedelta(days=6))

    def at(seconds, shown, count=3):
        clock[0] = 100.0 + seconds
        looker.note(shown, count)

    at(0.2, False), at(0.5, False), at(0.8, False), at(1.2, False)  # one a second while nothing changes
    at(1.4, None)  # a press
    at(1.5, False), at(1.7, False)  # the first reading after it, whenever it comes
    at(1.9, True, 4), at(2.0, True, 4)  # and every change
    assert looker.marks == ["0.2-3", "1.2-3", "1.4>", "1.5-3", "1.9+4"]
    looker.view = cc.View("week", TODAY, TODAY + timedelta(days=6))  # other days than the asked one: no reading of it
    at(3.5, False)
    assert len(looker.marks) == 5
    looker.view = cc.View("day", DAY, DAY)
    for n in range(80):
        at(4.0 + n, bool(n % 2))
    assert len(looker.marks) == cc.WATCH_MARKS + 1 and looker.marks[-1] == "..."


def test_a_look_that_is_not_after_save_or_delete_writes_no_timeline(caplog):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", at=DAY)
    with caplog.at_level(logging.INFO, logger="voxling"):
        assert cc.look(App(window), 5, TITLE, DAY, "19:00", seconds=3.0, today=TODAY).state == "found"
    assert watches(caplog) == [] and len(looks(caplog)) == 1


def test_without_the_turn_a_look_after_save_only_reads(monkeypatch, caplog):
    """``FRESH_TURN`` off, as the check's --watch sets it: the look goes to the event's week and presses nothing more."""
    monkeypatch.setattr(cc, "FRESH_S", 0.6)

    def pressed(turn: bool) -> tuple[list[str], cc.Look]:
        monkeypatch.setattr(cc, "FRESH_TURN", turn)
        window = Window([OTHER], hwnd=5, kind="fields")
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", fresh=True, seconds=3.0, today=TODAY)
        return window.pressed, got

    with caplog.at_level(logging.INFO, logger="voxling"):
        quiet, got = pressed(False)
    assert len(quiet) == 1 and "next" in quiet[0].lower(), quiet  # to the week of the day, and that is all
    assert got.state == "absent" and got.facts["reloads"] == "off"
    assert watches(caplog)[0].count(">") == 1
    turned, got = pressed(True)
    assert len(turned) == 3 and got.facts["reloads"] == 1, turned


def test_the_first_wait_without_the_turn_keeps_time_for_the_scroll_only(monkeypatch):
    for name, value in {"MOVE_S": 2.5, "SETTLE_S": 1.2, "FRESH_S": 24.0}.items():
        monkeypatch.setattr(cc, name, value)

    def first(turn: bool) -> float:
        monkeypatch.setattr(cc, "FRESH_TURN", turn)
        return cc._Looker(App(Window([MADE], hwnd=5, kind="fields")), 5, TITLE, DAY, "19:00", page_only=False,
                          seconds=14.5, fresh=True, today=TODAY, stop=None).first_wait()

    assert 12.0 <= first(False) <= 12.5 and 9.0 <= first(True) <= 9.5


# =========================================================================== a view that cannot say "not there"


def test_a_view_that_hides_events_of_the_day_is_still_scrolled_through_for_an_event_that_only_shows_there():
    """A week with a "+2 more" on the day and no Day view: "not there" can not be said of it, but "it is there" can,
    and for an event that the page lists only once its hours are in view the scroll is what finds it. (Leaving the
    scroll out there looked like time saved after the fourth run; it would have turned this "found" into "not known".)"""
    more = ("button", "+2 more", (100 + 1 * 142 + 20, 300, 60, 16))  # on Tuesday's column, among the hours
    cal = Calendar([LATE_TODAY], view="week", virtual=True, extra=(more,))
    got = cc.look(cal, 0, TITLE, CC_TODAY, "22:00", seconds=3.0, today=CC_TODAY)
    assert got.state == "found" and got.facts["stops"] >= 2, got
    gone = Calendar([], view="week", virtual=True, extra=(more,))
    got = cc.look(gone, 0, TITLE, CC_TODAY, "22:00", seconds=3.0, today=CC_TODAY)
    assert got.state == "unknown" and "hides some of that day's events" in got.why and got.facts["stops"] >= 3, got


# =========================================================================== its own day once more


def test_its_own_day_once_more_waits_for_an_event_that_comes_with_time(monkeypatch, caplog):
    """The event shows a moment after the last look began: a look that reads once and ends said "not confirmed" of an
    event that was on the calendar a second later."""
    for module, values in ((cc, {"FRESH_S": 0.8, "SETTLE_S": 0.05, "MOVE_S": 0.2}), (ef, {"LOOK_S": 1.2, "AGAIN_S": 2.5})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    on_ticks(monkeypatch)
    window = Window([OTHER], hwnd=5, kind="fields", shows_after_s=1.6)  # the first look has 1.2 s, the last one 2.5 s
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).say(app="teams")
    seen = looks(caplog)
    assert out.get("verified") is True and out["data"]["saved"] is True, (out["summary"], seen)
    assert any(r.getMessage() == "its own day once more: found" for r in caplog.records), seen


# =========================================================================== what a control is inside of


def test_parents_are_the_kinds_and_names_of_what_an_element_is_inside_of():
    """``UIAElements._parents``: the nearest first, as many as asked; nothing of a password field; [] when the app
    does not tell."""
    class COMError(Exception):
        pass

    def node(kind, name, parent=None, secret=False):
        return SimpleNamespace(CurrentControlType=kind, CurrentName=name, CurrentIsPassword=secret, parent=parent)

    root = node(uia.CT_PANE, "the window")
    group = node(uia.CT_GROUP, "Thursday,  January 7", root)
    button = node(uia.CT_BUTTON, "an event", group)
    secret = node(uia.CT_EDIT, "hunter2", button, secret=True)
    leaf = node(uia.CT_BUTTON, "+2 more", secret)

    def ctx(raises=False):
        def parent(el):
            if raises:
                raise COMError
            return el.parent

        return SimpleNamespace(COMError=COMError, auto=SimpleNamespace(RawViewWalker=SimpleNamespace(GetParentElement=parent)))

    ref = SimpleNamespace(el=leaf)
    got = uia.UIAElements._parents(ctx(), ref, 6)
    assert [name for _role, name in got] == ["", "an event", "Thursday, January 7", "the window"]
    assert got[0][0] == "field" and got[1][0] == "button" and got[2][0] == "group"
    assert len(uia.UIAElements._parents(ctx(), ref, 2)) == 2
    assert uia.UIAElements._parents(ctx(raises=True), ref, 6) == []


def test_the_reader_gives_no_parents_for_what_is_not_its_own_element():
    reader = cc.WindowReader.__new__(cc.WindowReader)
    reader.uia = uia.UIAElements.__new__(uia.UIAElements)
    assert reader.parents(SimpleNamespace(ref="not one of its own"), 6) == []
    reader.uia = SimpleNamespace()  # hands that can't tell at all
    assert reader.parents(SimpleNamespace(ref=None)) == []
