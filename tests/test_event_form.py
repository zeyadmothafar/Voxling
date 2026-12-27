"""A new event in Teams lands on the day the user said, or they are told that it did not.

23 Dec 2026: "Create a new event for next Friday at 7:00 p.m. and name it dummy event." - "Friday 25th." The event was saved
on Wednesday the 23rd, the day it was made: the form's day was never read, and an unread day counted as right. Stand-ins
only (``teams_page.py``); nothing of the user's Teams is touched.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime

import pytest

from tests.teams_page import KINDS, LABELS, TeamsApp, TeamsWindow
from tests.test_calendar_check import at
from tests.test_calendar_events import zone
from voxling.core.config import Settings
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills import events, office, teams_guests
from voxling.skills.base import SkillResult, load_all
from voxling.skills.runner import DraftTracker, SkillRunner

NOW = datetime(2026, 12, 23, 10, 0)  # a Wednesday
TODAY, FRIDAY = NOW.date(), date(2026, 12, 25)
START = datetime(2026, 12, 25, 19, 0)
TITLE = "dummy event"
MADE = at(FRIDAY, "19:00", "20:00")
SAID = "Create a new event for Friday 25 December at 7 pm and name it dummy event"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ef, {"GAP_S": 0.001, "STEADY_S": 0.02, "SET_S": 2.0, "STRAY_S": 1.0}),
                           (ch, {"GAP_S": 0.001, "OPEN_S": 0.05, "FORM_S": 0.2, "FILL_S": 0.03, "ACT_S": 1.0, "GONE_S": 0.2}),
                           (cc, {"SETTLE_S": 0.02, "FRESH_S": 0.05, "MOVE_S": 0.1, "OPEN_S": 0.1, "READ_GAP_S": 0.001}),
                           (events, {"TEAMS_FORM_WAIT_S": 0.2, "TEAMS_SAVE_WAIT_S": 0.1, "NOW": lambda: NOW})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))


class Desk:
    """One conversation with the made-up Teams."""

    def __init__(self, app: TeamsApp, monkeypatch) -> None:
        self.app, self.asked = app, []
        monkeypatch.setattr(ch, "HANDS", lambda: app)
        monkeypatch.setattr(teams_guests, "HANDS", lambda: app)
        monkeypatch.setattr(cc, "READER", lambda: app)
        monkeypatch.setattr(events.browsers, "WINDOWS", app.list)
        monkeypatch.setattr(events, "FRONT", lambda: app.list()[0])
        monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
        monkeypatch.setattr(events, "OPEN_IN_TEAMS", app.open_link)
        load_all()
        self.runner = SkillRunner(Settings())

    def say(self, words=SAID, **args):
        async def confirm(request):
            from voxling.core import guest_card

            self.asked.append(request)
            card = guest_card.of(request)
            if card is not None:
                guest_card.press(card["token"])  # a yes to a guest card is the press of its own Yes button
            return True

        self.runner.drafts = DraftTracker(words)
        call = {"title": TITLE, "when": "Friday 25 December at 7 pm", "action": "make", **args}
        return asyncio.run(self.runner.call(events.NAME, call, mode="background", confirm=confirm))


def unsure(out) -> bool:
    """The runner tells the model that this was not seen done."""
    return "verified" not in out and bool(out["data"].get("unconfirmed"))


# =========================================================================== what a form reads


def el(role, name, value=None, rect=(0, 0, 0, 0)):
    return Element(1, role, name, value=value, screen_rect=rect)


def test_a_form_whose_day_was_not_read_is_never_right():
    """The form of 23 Dec: title and start time right, and the day a button that was not understood."""
    named = [el("field", "Add title", TITLE), el("combobox", "Start time", "7:00 PM")]
    assert events.read_form(named, TITLE, START)[0] is None
    ok, seen = events.read_form([*named, el("button", "Wed, Dec 23, 2026")], TITLE, START)
    assert ok is False and "its day Wednesday 23 December 2026" in seen
    assert events.read_form([*named, el("button", "Fri, Dec 25, 2026")], TITLE, START)[0] is True


@pytest.mark.parametrize("lang", list(LABELS))
@pytest.mark.parametrize("kind", KINDS)
def test_the_day_is_read_in_each_kind_of_form_and_language(lang, kind):
    for day, right in ((FRIDAY, True), (TODAY, False)):
        window = TeamsWindow(lang=lang).put(TITLE, day, 19 * 60, 20 * 60, kind)
        form = ef.read(window.fields(5), FRIDAY)
        assert (form.day, form.start, form.ends[:1]) == (day, "19:00", ["20:00"]), (form, right)
        assert form.judge(TITLE, START)[0] is right


@pytest.mark.parametrize("lang", list(LABELS))
def test_a_day_of_the_calendar_behind_the_form_is_not_the_forms_own(lang):
    """Friday the 25th stands in the row of the form's start time, in the calendar behind it."""
    window = TeamsWindow(lang=lang, unread=True).put(TITLE, TODAY, 19 * 60, 20 * 60, "button")
    ok, seen = events.read_form(window.fields(5), TITLE, START)
    assert ok is None and "its day could not be read" in seen


def test_an_event_of_the_calendar_is_no_quick_form():
    grid = [el("field", "Add title", TITLE, (300, 200, 500, 40)), el("button", "Wed 12/23/2026 7:00 PM - 8:00 PM", None, (300, 260, 400, 32)),
            el("button", "dummy event, 12/25/2026 7:00 PM - 8:00 PM", None, (310, 500, 140, 60)),
            el("button", "Fri 12/25/2026 7:00 PM - 8:00 PM", None, (900, 260, 300, 32))]
    form = ef.read(grid, FRIDAY)
    assert form.day == TODAY and form.judge(TITLE, START)[0] is False


def test_two_forms_at_once_are_never_right():
    both = [el("field", "Add title", TITLE), el("button", "Wed 12/23/2026 7:00 PM - 8:00 PM"),
            el("field", "Add title", TITLE), el("combobox", "Start date", "12/25/2026"), el("combobox", "Start time", "7:00 PM")]
    ok, seen = events.read_form(both, TITLE, START)
    assert ok is False and "two different days" in seen


@pytest.mark.parametrize("text,days", [
    ("Wed, Dec 23, 2026", ["2026-12-23"]), ("vr 25-12-2026", ["2026-12-25"]), ("12/25/2026", ["2026-12-25"]),
    ("1/2/2027", ["2027-01-02", "2027-02-01"]), ("Sat 1/2/2027", ["2027-01-02"]), ("ma 1-2-2027", ["2027-02-01"]),
    ("السبت 2/1/2027", ["2027-01-02"]), ("3/3/2027", ["2027-03-03"]), ("Dec 21 - 27, 2026", []), ("Today", [])])
def test_the_days_a_text_can_mean(text, days):
    assert sorted(d.isoformat() for d in ef.days_meant(text, date(2027, 1, 2))) == days


def test_a_day_that_can_be_today_as_well_is_not_read(monkeypatch):
    form = [el("field", "Add title", TITLE), el("combobox", "Start date", "1/2/2027"), el("combobox", "Start time", "7:00 PM")]
    start = datetime(2027, 1, 2, 19, 0)
    assert events.read_form(form, TITLE, start)[0] is True
    monkeypatch.setattr(events, "NOW", lambda: datetime(2027, 2, 1, 9, 0))  # the day a new form opens on
    ok, seen = events.read_form(form, TITLE, start)
    assert ok is None and "which one could not be told" in seen


# =========================================================================== the whole way


@pytest.mark.parametrize("kind", KINDS)
def test_a_right_form_is_saved_once_and_found_on_its_day(monkeypatch, kind):
    window = TeamsWindow(kind=kind)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["ok"] and out["verified"] is True and out["data"]["saved"] is True, out
    assert window.entries == [MADE] and window.pressed.count("Save") == 1 and "Friday 25 December 2026" in out["seen"]


@pytest.mark.parametrize("lang", list(LABELS))
@pytest.mark.parametrize("kind", KINDS)
def test_a_form_that_opens_on_today_is_put_right_before_it_is_saved(monkeypatch, lang, kind):
    """23 Dec: the link said Friday, and the form had Wednesday."""
    window = TeamsWindow(kind=kind, opens_on=TODAY, lang=lang)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is True and window.entries == [MADE] and window.pressed.count("Save") == 1, out


def test_a_day_in_another_month_is_found_in_the_small_month(monkeypatch):
    window = TeamsWindow(opens_on=TODAY)
    out = Desk(TeamsApp(window), monkeypatch).say("Create an event on 14 January 2027 at 7 pm called dummy event",
                                                  when="14 January 2027 at 7 pm")
    assert window.entries == [at(date(2027, 1, 14), "19:00", "20:00")] and "next month" in window.pressed and out["data"]["saved"], out


@pytest.mark.parametrize("how", [{"picks": False}, {"kind": "fields", "dead_fields": True, "picks": False}])
def test_a_wrong_day_that_can_not_be_set_is_never_saved(monkeypatch, how):
    window = TeamsWindow(opens_on=TODAY, **how)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is False and "Save" not in window.pressed and not window.entries and out["data"]["saved"] is False
    assert "its day Wednesday 23 December 2026" in out["summary"] and "NOT saved" in out["summary"]
    assert "Never tell the user that it is on that day" in out["summary"] and "Tell the user the exact day" not in out["summary"]


def test_a_day_that_can_not_be_read_is_never_saved(monkeypatch):
    window = TeamsWindow(unread=True)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert unsure(out) and "Save" not in window.pressed and not window.entries
    assert "its day could not be read" in out["summary"] and "NOT saved" in out["summary"]


def test_a_meeting_with_attendees_is_put_right_and_never_sent(monkeypatch):
    window = TeamsWindow(opens_on=TODAY)
    out = Desk(TeamsApp(window), monkeypatch).say(f"{SAID} and invite sam@example.com", attendees=["sam@example.com"])
    assert out["verified"] is True and "NOT sent" in out["summary"] and window.new["day"] == FRIDAY and "Save" not in window.pressed


# --------------------------------------------------------------------------- a form that was left open


@pytest.mark.parametrize("kind", KINDS)
def test_a_leftover_form_of_the_same_name_is_not_the_new_one(monkeypatch, kind):
    """Two minutes before, a quick form called "dummy event" had been left open on Wednesday, not saved."""
    window = TeamsWindow(kind=kind).put(TITLE, TODAY, 19 * 60, 20 * 60, "quick")  # the link takes its place
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is True and window.entries == [MADE], out


def test_a_link_that_teams_ignores_leaves_the_leftover_as_it_was(monkeypatch):
    window = TeamsWindow(replaces=False).put(TITLE, TODAY, 19 * 60, 20 * 60, "quick")
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is False and not window.entries and not window.pressed and window.new["day"] == TODAY
    assert "NOT made" in out["summary"] and "open before" in out["summary"] and "Wednesday 23 December 2026" in out["summary"]


def test_a_leftover_beside_the_new_forms_own_window_is_left_alone(monkeypatch):
    main = TeamsWindow().put(TITLE, TODAY, 19 * 60, 20 * 60, "quick")
    app = TeamsApp(main, new_window=TeamsWindow(hwnd=6, opens_on=TODAY))
    out = Desk(app, monkeypatch).say()
    assert [e for e in main.entries if e[0] == TITLE] == [MADE] and main.new["day"] == TODAY and not main.pressed
    assert unsure(out) and "form is open" in out["summary"] and out["data"]["saved"] is False  # it hides the calendar


def test_a_leftover_that_is_right_already_is_the_event_and_none_is_made_twice(monkeypatch):
    window = TeamsWindow(replaces=False).put(TITLE, FRIDAY, 19 * 60, 20 * 60, "quick")
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is True and window.entries == [MADE]


# --------------------------------------------------------------------------- the calendar decides


@pytest.mark.parametrize("kind", ["fields", "button"])
def test_an_event_that_landed_on_another_day_is_moved_and_said(monkeypatch, kind):
    other = at(TODAY, "20:30", "21:00", "Budget")
    window = TeamsWindow([other], kind=kind, lands=TODAY)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert out["verified"] is True and window.entries == [other, MADE], out
    assert "Teams had put it on Wednesday 23 December 2026 at 19:00" in out["summary"] and "moved it" in out["summary"]
    assert out["data"]["date"] == "2026-12-25" and out["data"]["moved_from"] == "2026-12-23 19:00"


def test_an_older_event_of_that_name_is_never_moved(monkeypatch):
    """Wednesday's was there before; the new one is nowhere to be seen."""
    old = at(TODAY, "19:00", "20:00")
    window = TeamsWindow([old, at(TODAY, "20:30", "21:00", "Budget")], lands=date(2027, 3, 1))
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert old in window.entries and window.pressed.count("Save") == 1 and "Edit" not in window.pressed
    assert unsure(out) and "not confirmed" in out["summary"] and out["data"]["saved"] is False


def test_an_event_that_may_be_older_is_told_and_not_moved(monkeypatch):
    """What Teams' calendar showed before could not be read: which of the two it is can't be known."""
    window = TeamsWindow(lands=TODAY, showing=False)
    monkeypatch.setattr(ef, "_calendar_first", lambda _h, _t, _s, _p, was: was)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert window.entries == [at(TODAY, "19:00", "20:00")] and unsure(out)
    assert "on Wednesday 23 December 2026 at 19:00, which may be the new one" in out["summary"], out


# --------------------------------------------------------------------------- 27 Dec 2026: 17:00 was asked for, and it stood at 20:00


def test_a_teams_that_has_just_started_shows_its_calendar_before_the_form_opens(monkeypatch):
    """Its form shows the time asked and is saved three hours late, until the calendar has shown."""
    window = TeamsWindow(kind="fields", showing=False, cold=180)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert window.entries == [MADE] and out["verified"] is True, (window.entries, out)
    assert window.pressed.count("Save") == 1 and "Edit" not in window.pressed  # right at once, nothing had to be moved


@pytest.mark.parametrize("showing", [True, False])
def test_an_event_that_landed_hours_late_is_put_right_and_said(monkeypatch, showing):
    """Whatever the reason: that day had no event of that name before, so the one at 22:00 is the new one."""
    other = at(FRIDAY, "01:00", "02:00", "Budget")  # out of view: a page that names it names every event
    window = TeamsWindow([other], kind="fields", showing=showing, shifts=180)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert window.entries == [other, MADE] and out["verified"] is True, (window.entries, out)
    assert "Friday 25 December 2026 at 22:00" in out["summary"] and "landed at another time first" in out["summary"]


def test_it_is_put_right_also_where_only_the_look_before_knows_that_day(monkeypatch):
    """No event is out of view: the calendar's page alone does not prove that it named every event."""
    window = TeamsWindow(kind="fields", showing=False, shifts=180)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert window.entries == [MADE] and out["verified"] is True, (window.entries, out)


@pytest.mark.parametrize("state, time, looked, entries", [("absent", "", {FRIDAY}, []), ("other_time", "22:00", set(), [(FRIDAY, "22:00")]),
                                                          ("found", "19:00", set(), [(FRIDAY, "19:00")]), ("unknown", "", set(), [])])
def test_what_the_look_before_the_form_leaves_known(monkeypatch, state, time, looked, entries):
    """A day with an event of that name on it is not one without: it is no proof that a later one is the new one."""
    match = cc.Match(kind=state, item=None, time=time) if time else None
    monkeypatch.setattr(cc, "look", lambda *_a, **_k: cc.Look(state, "", match=match, facts={"step": "done"}))
    monkeypatch.setattr(ef, "_before", lambda *_a: ef.Before())
    app = TeamsApp(TeamsWindow())
    Desk(app, monkeypatch)
    was = ef._calendar_first(app, TITLE, START, ef.APP, ef.Before())
    assert was.looked == looked and was.entries == entries
    assert was.settled is (state != "unknown")  # a look that came to no end proves nothing of what it did not name


def test_an_event_at_another_time_that_may_be_older_is_told_with_both_times(monkeypatch):
    window = TeamsWindow(kind="fields", showing=False, shifts=180)
    monkeypatch.setattr(ef, "_calendar_first", lambda _h, _t, _s, _p, was: was)
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert window.entries == [at(FRIDAY, "22:00", "23:00")] and "Edit" not in window.pressed  # never moved without a word
    assert not out["ok"] and out["verified"] is False and out["error"] == events.OTHER_DAY and "not confirmed" not in out["summary"]
    assert "asked for 19:00, and the calendar shows 22:00" in out["summary"] and 'new_when="2026-12-25 19:00"' in out["summary"]
    assert out["data"]["shown"] == "2026-12-25 22:00"


def test_an_older_event_at_another_time_that_day_is_not_moved(monkeypatch):
    """It was there before the form was opened, and the new one never shows."""
    old = at(FRIDAY, "22:00", "23:00")
    window = TeamsWindow([old], kind="fields", showing=False, lands=date(2027, 3, 1))
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert old in window.entries and "Edit" not in window.pressed and out.get("verified") is not True, out


def not_running(monkeypatch, app, starts_for):
    """No window of Teams until a link of the kind ``starts_for`` is opened. (the conversation, the links in order)."""
    desk, links, there = Desk(app, monkeypatch), [], []

    def link(uri, progid):
        links.append("calendar" if "/l/entity/" in uri else "event")
        if links[-1] == starts_for:
            there.append(True)
        return app.open_link(uri, progid) if there else (True, "")

    monkeypatch.setattr(events.browsers, "WINDOWS", lambda: app.list() if there else [])
    monkeypatch.setattr(events, "FRONT", lambda: None)
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", link)
    return desk, links


@pytest.mark.parametrize("takes", [True, False])
def test_a_teams_that_is_not_running_is_started_with_its_calendar_first(monkeypatch, takes):
    window = TeamsWindow(kind="fields", showing=False, cold=180, takes_calendar_link=takes)
    desk, links = not_running(monkeypatch, TeamsApp(window), "calendar")
    out = desk.say(app="teams")
    assert links[0] == "calendar" and links.count("event") == 1
    assert window.entries == [MADE] and out["verified"] is True, (window.entries, out)


def test_a_teams_that_does_not_start_is_given_the_events_link_as_before(monkeypatch):
    monkeypatch.setattr(ef, "START_S", 0.2)
    desk, links = not_running(monkeypatch, TeamsApp(TeamsWindow(kind="fields")), "event")
    out = desk.say(app="teams")
    assert links[:2] == ["calendar", "event"] and out["verified"] is True, (links, out)


class StillLoading(TeamsWindow):
    """Until the new event's form was opened, its calendar does not name an older event at 22:00 that is on that day; with ``folds``, it
    has a "+1 more" there instead. The new event itself is not seen afterwards (it lands far away)."""

    def __init__(self, entries, folds, **kw):
        super().__init__(entries, kind="fields", lands=date(2027, 3, 1), **kw)
        self.folds = folds

    def page(self, hwnd=0, page_only=False):
        out = super().page(hwnd, page_only)
        if not self.links:
            out.items = [i for i in out.items if TITLE not in i.name]
            if self.folds:
                out.items.append(Element(999, "button", "+1 more", rect=(0, 0, 0, 0), screen_rect=(0, 0, 0, 0), ref=(self, "more")))
        return out


@pytest.mark.parametrize("folds, runs", [(True, True), (False, False)])
def test_an_older_event_the_first_reading_could_not_show_is_never_taken_for_the_new_one(monkeypatch, folds, runs):
    """27 Dec 2026: the week was read before the form while Teams was loading, with "+N more" on the day. An event of that name at another
    hour was then called the new one, told as that, and opened to be moved. It may be the user's own from before."""
    old, other = at(FRIDAY, "22:00", "23:00"), at(FRIDAY, "01:00", "02:00", "Budget")
    window = StillLoading([other, old], folds)
    desk = Desk(TeamsApp(window), monkeypatch) if runs else not_running(monkeypatch, TeamsApp(window), "calendar")[0]
    out = desk.say(app="teams")
    assert old in window.entries and "Edit" not in window.pressed, (window.entries, window.pressed)
    assert not out["ok"] and out["verified"] is False and "either the new event" in out["summary"], out
    assert "asked for 19:00, and the calendar shows 22:00" in out["summary"] and "Only when they say yes" not in out["summary"]


def test_nor_is_an_older_event_on_another_day_of_that_week(monkeypatch):
    old, other = at(date(2026, 12, 24), "22:00", "23:00"), at(FRIDAY, "01:00", "02:00", "Budget")
    window = StillLoading([other, old], True)
    out = Desk(TeamsApp(window), monkeypatch).say(app="teams")
    assert old in window.entries and "Edit" not in window.pressed and out.get("verified") is not True, (window.entries, out)


def test_a_move_that_does_not_work_says_the_hour_and_moves_nothing_without_a_yes(monkeypatch):
    async def none(*_a):
        return None

    window = TeamsWindow([at(FRIDAY, "01:00", "02:00", "Budget")], kind="fields", shifts=180)
    desk = Desk(TeamsApp(window), monkeypatch)
    monkeypatch.setattr(ch, "move_new", none)
    out = desk.say()
    assert not out["ok"] and "the event is on Friday 25 December 2026 at 22:00, not at the time they asked for" in out["summary"], out
    assert "Only when they say yes" in out["summary"] and out["data"]["start"] == "22:00"


def test_a_move_that_does_not_work_tells_the_day_the_calendar_shows(monkeypatch):
    window = TeamsWindow([at(TODAY, "20:30", "21:00", "Budget")], lands=TODAY, guests="mine")
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert not out["ok"] and out["verified"] is False and out["data"]["date"] == "2026-12-23" and out["data"]["start"] == "19:00"
    assert "Teams has it on Wednesday 23 December 2026 at 19:00" in out["summary"] and "Tell the user the exact day" not in out["summary"]
    assert out["error"] == events.OTHER_DAY


@pytest.mark.parametrize("seen", [None, False])
def test_a_move_that_was_saved_and_not_seen_names_no_day_as_a_fact(monkeypatch, seen):
    async def moved(*_a):
        return SkillResult(seen is None, "Saved the change", {"saved": True}, verified=seen, seen="the calendar could not be read")

    window = TeamsWindow([at(TODAY, "20:30", "21:00", "Budget")], lands=TODAY)
    desk = Desk(TeamsApp(window), monkeypatch)
    monkeypatch.setattr(ch, "move_new", moved)
    out = desk.say()
    assert (unsure(out) if seen is None else out["verified"] is False) and out["ok"] is (seen is None)
    assert "Voxling moved it and saved it, but the calendar was not seen" in out["summary"] and "date" not in out["data"]
    assert "could not move it" not in out["summary"] and "Tell the user the exact day" not in out["summary"]


def test_a_move_that_breaks_still_tells_where_the_event_is(monkeypatch):
    async def broken(*_a):
        raise OSError("gone")

    window = TeamsWindow([at(TODAY, "20:30", "21:00", "Budget")], lands=TODAY)
    desk = Desk(TeamsApp(window), monkeypatch)
    monkeypatch.setattr(ch, "move_new", broken)
    out = desk.say()
    assert out["verified"] is False and "Teams has it on Wednesday 23 December 2026 at 19:00" in out["summary"]


def test_the_same_event_there_before_does_not_confirm_the_new_one(monkeypatch):
    window = TeamsWindow([MADE], lands=date(2027, 3, 1))
    out = Desk(TeamsApp(window), monkeypatch).say()
    assert unsure(out) and "that one was there before" in out["summary"]


def test_a_second_call_of_the_same_request_makes_no_second_event(monkeypatch):
    window = TeamsWindow()
    desk = Desk(TeamsApp(window), monkeypatch)
    assert desk.say()["verified"] is True
    out = asyncio.run(desk.runner.call(events.NAME, {"title": TITLE, "when": "Friday 25 December at 7 pm", "action": "make"},
                                       mode="background"))
    assert out["ok"] and out["verified"] is True and "Nothing was made again" in out["summary"]
    assert window.entries == [MADE] and len(window.links) == 1
    desk.say("Make it once more, on Friday 25 December at 7 pm")  # the user asks for another one
    assert len(window.links) == 2


# --------------------------------------------------------------------------- the log


def test_the_log_has_the_days_and_times_and_never_a_title(monkeypatch, caplog):
    window = TeamsWindow([at(FRIDAY, "09:00", "10:00", "Budget with Sam"), at(TODAY, "20:30", "21:00", "Secret plan")],
                         opens_on=TODAY, lands=TODAY)
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        Desk(TeamsApp(window), monkeypatch).say()
    text = caplog.text
    for part in ("the form reads: title right, day 2026-12-23, start 19:00, shown as button", "day 2026-12-25, start 19:00",
                 "asked 2026-12-25 19:00", "not on its day: 1 new one(s) 2026-12-23 19:00", "shown 2026-12-25 19:00"):
        assert part in text, part
    for private in ("dummy", "Budget", "Sam", "Secret"):
        assert private not in text


def test_the_button_for_the_day_and_the_times_stands_under_the_forms_title():
    def item(role, name, x):
        rect = (x, 200, 300, 40)
        return Element(1, role, name, rect=rect, screen_rect=rect)

    title, when = item("field", "Add title", 300), "Fri 1/8/2027 7:00 PM - 7:30 PM"
    mine = item("button", when, 300)
    assert ef.when_button([title, item("button", when, 900)], date(2027, 1, 8)) is None  # the calendar beside the form
    assert ef.when_button([title, item("button", when, 900), mine], date(2027, 1, 8)) is mine
