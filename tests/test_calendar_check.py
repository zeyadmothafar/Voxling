"""Is the event on the calendar? (22 Dec 2026: a Teams event saved for 22:00 was "not confirmed" and then "isn't
showing up there", while it sat below the visible hours.)

A stand-in calendar window with what UI Automation gives for Teams' one: it opens on the working day, late hours are
out of view, and it counts everything pressed. Nothing of the user's Teams, Outlook, browser or mouse is touched. The
same against a real browser's accessibility tree: ``tests/test_calendar_check_real.py``.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from voxling.brain import evidence
from voxling.core import access
from voxling.core.config import Settings
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.win.uia import PageItems


@pytest.fixture
def clicks_on(monkeypatch):
    """Voxling sends no clicks into a window (``calendar_check.SENT_CLICKS`` is False, by decision). The code that
    would send one stays, unreached; a test that takes this fixture runs it as if it were let on again, so that what
    it would do stays known: where a click may go, how many, and what holds one."""
    monkeypatch.setattr(cc, "SENT_CLICKS", True)


NOW = datetime(2026, 12, 22, 8, 27)  # a Tuesday
TODAY = NOW.date()
TITLE = "dummy event"

MONTHS = {
    "en": "January February March April May June July August September October November December",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "nl": "januari februari maart april mei juni juli augustus september oktober november december",
    "ar": "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر",
}
WORDS = {  # Calendar, next, previous (with the unit), the entry
    "en": ("Calendar", "Go to next {u} {d}", "Go to previous {u} {d}", "Event icon, {t}, {a} to {b}",
           {"day": "day", "week": "week", "work week": "work week", "month": "month"}),
    "es": ("Calendario", "Ir al {u} siguiente {d}", "Ir al {u} anterior {d}", "{t}, de {a} a {b}",
           {"day": "día", "week": "semana", "work week": "semana laboral", "month": "mes"}),
    "fr": ("Calendrier", "Accéder au {u} suivant {d}", "Accéder au {u} précédent {d}", "{t}, de {a} à {b}",
           {"day": "jour", "week": "semaine", "work week": "semaine de travail", "month": "mois"}),
    "nl": ("Agenda", "Ga naar volgende {u} {d}", "Ga naar vorige {u} {d}", "{t}, van {a} tot {b}",
           {"day": "dag", "week": "week", "work week": "werkweek", "month": "maand"}),
    "ar": ("التقويم", "الانتقال إلى {u} التالي {d}", "الانتقال إلى {u} السابق {d}", "{t}، من {a} إلى {b}",
           {"day": "اليوم", "week": "الأسبوع", "work week": "أسبوع العمل", "month": "الشهر"}),
}


def said(d: date, lang: str = "en") -> str:
    month = MONTHS[lang].split()[d.month - 1]
    return (f"{month} {d.day}, {d.year}" if lang == "en" else f"{d.day} de {month} de {d.year}" if lang == "es"
            else f"{d.day} {month} {d.year}")


def clock(minutes: int, lang: str = "en") -> str:
    h, m = divmod(minutes, 60)
    if lang == "ar":
        return f"{(h + 11) % 12 + 1}:{m:02} {'ص' if h < 12 else 'م'}"
    return f"{(h + 11) % 12 + 1}:{m:02} {'AM' if h < 12 else 'PM'}" if lang == "en" else f"{h:02}:{m:02}"


class Calendar:
    """The window: 24 hours of 100 px, 9 of them in view from 08:00."""

    def __init__(self, entries=(), *, lang="en", view="day", at=TODAY, showing=True, virtual=False, late=0,
                 dated_entries=None, form=False, extra=(), day_button=False, scrolls=True, answers=True):
        self.entries = [(t, d, a, b) for t, d, a, b in entries]
        self.lang, self.view, self.at, self.showing, self.virtual = lang, view, at, showing, virtual
        self.late, self.form, self.extra, self.day_button = late, form, tuple(extra), day_button
        self.dated = view != "day" if dated_entries is None else dated_entries
        self.scrolls, self.answers = scrolls, answers
        self.top = 800
        self.pressed: list[str] = []
        self.shown: list[str] = []
        self.reads = 0
        self.fronted = 0
        self.closed = False
        self.uia = self

    # what the fake shows

    def first(self) -> date:
        if self.view == "day":
            return self.at
        if self.view == "month":
            return self.at.replace(day=1)
        return self.at - timedelta(days=self.at.weekday())

    def _shift(self, n: int) -> date:
        if self.view == "month":
            return cc._month_start(self.first(), n)
        return self.at + timedelta(days=n * (1 if self.view == "day" else 7))

    def page(self, hwnd=0, page_only=False) -> PageItems:
        self.reads += 1
        out = PageItems()
        if not self.answers:
            out.error = "The window is closed or minimised."
            return out
        cal, nxt, prv, entry, units = WORDS[self.lang]

        def add(role, name, rect, off=False):
            e = Element(len(out.items) + 1, role, name, rect=rect, screen_rect=rect, ref=name)
            out.items.append(e)
            if off:
                out.offscreen.add(e.n)
            return e

        add("button", "Chat", (0, 60, 60, 50))
        add("button", cal, (0, 120, 60, 50))
        for role, name, *where in self.extra:
            # "+2 more" with no place given: at the edge of the hours, in no event's box, where it can hide an event
            add(role, name, where[0] if where else (1090, 104, 10, 16) if cc._MORE.match(cc._flat(name)) else (900, 5, 200, 20))
        if self.form:
            add("field", "Add title", (100, 60, 400, 30))
            add("combobox", "Start time", (100, 100, 100, 30))
            add("button", "Save", (600, 60, 60, 30))
            return out
        if not self.showing:
            add("text", f"{TITLE}, 10:00 PM to 10:30 PM", (100, 200, 500, 20))  # a chat message, not an entry
            return out
        first, unit = self.first(), units[self.view]
        add("button", "Today", (100, 5, 60, 30))
        if self.day_button:  # the calendar's views, as a ribbon has them: one button each
            add("button", "Day", (700, 5, 60, 30))
            for k, other in enumerate(u for u in ("work week", "week", "month")):
                add("button", units[other].capitalize(), (770 + k * 70, 5, 60, 30))

        def start_of(d: date) -> date:
            return d - timedelta(days=d.weekday()) if "week" in self.view else d

        add("button", prv.format(u=unit, d=said(start_of(self._shift(-1)), self.lang)), (170, 5, 30, 30))
        add("button", nxt.format(u=unit, d=said(start_of(self._shift(1)), self.lang)), (210, 5, 30, 30))
        days = {"day": 1, "week": 7, "work week": 5, "month": 31}[self.view]
        width = 1000 // min(days, 7)
        out.scrollers = [Element(900, "group", "", screen_rect=(100, 100, 1000, 900), ref="grid")] if self.scrolls else []
        for h in range(24):
            y = 100 + h * 100 - self.top
            add("text", clock(h * 60, self.lang), (60, y, 40, 20), not 100 <= y < 1000)
        if self.late > 0:
            self.late -= 1
            return out
        for title, d, a, b in self.entries:
            i = (d - first).days
            if not 0 <= i < days:
                continue
            y = 100 + a * 100 // 60 - self.top
            off = self.scrolls and not (100 <= y < 1000)
            if off and self.virtual:
                continue
            name = entry.format(t=title, a=clock(a, self.lang), b=clock(b, self.lang))
            if self.dated:
                name += ", " + said(d, self.lang)
            add("button", name, (100 + (i % 7) * width, y, width - 5, 50), off)
        return out

    # what it answers

    def press(self, item) -> bool:
        self.pressed.append(item.name)
        cal, nxt, prv, _entry, _units = WORDS[self.lang]
        if item.name == cal:
            self.showing = True
        elif item.name == "Day":
            self.view = "day"
        elif item.role in ("button", "menuitem") and item.name.casefold() in {u.casefold(): k for k, u in _units.items()}:
            self.view = {u.casefold(): k for k, u in _units.items()}[item.name.casefold()]  # one of its views, by its name
        elif item.name.startswith(nxt.split("{")[0]) and _next_word(self.lang) in item.name:
            self.at = self._shift(1)
        elif item.name.startswith(prv.split("{")[0]):
            self.at = self._shift(-1)
        return True

    def show(self, item) -> bool:
        self.shown.append(item.name)
        self.top = max(0, min(1500, self.top + item.screen_rect[1] - 500))
        return True

    def scroll(self, area, percent=None):
        if percent is not None:
            self.top = round(percent / 100 * 1500)
        return self.top / 15, 37.5

    def front(self, hwnd) -> bool:
        self.fronted += 1
        return True

    def close(self) -> None:
        self.closed = True


def _next_word(lang):
    return {"en": "next", "es": "siguiente", "fr": "suivant", "nl": "volgende", "ar": "التالي"}[lang]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(cc, "SETTLE_S", 0.02)
    monkeypatch.setattr(cc, "FRESH_S", 0.2)
    monkeypatch.setattr(cc, "MOVE_S", 0.1)
    monkeypatch.setattr(cc, "OPEN_S", 0.1)
    monkeypatch.setattr(cc, "READ_GAP_S", 0.001)
    monkeypatch.setattr(cc, "WAY_S", 0.1)
    monkeypatch.setattr(cc, "TIDY_S", 2.0)
    monkeypatch.setattr(cc, "_WORKED", {})
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "")  # a stand-in's window has no program
    monkeypatch.setattr(events, "NOW", lambda: NOW)


def at(day: date, start: str, end: str, title: str = TITLE):
    a, b = (int(x[:2]) * 60 + int(x[3:]) for x in (start, end))
    return title, day, a, b


LATE = at(TODAY, "22:00", "22:30")
MORNING = at(TODAY, "09:00", "10:00", "Budget with Sam")


def look(cal: Calendar, day: date = TODAY, start: str = "22:00", title: str = TITLE, **kw) -> cc.Look:
    return cc.look(cal, 5, title, day, start, today=TODAY, **kw)


# =========================================================================== the look


def test_an_event_below_the_visible_hours_is_found_and_brought_into_view():
    cal = Calendar([MORNING, LATE])
    got = look(cal)
    assert got.state == "found" and got.in_view and got.match.time == "22:00"
    assert not cal.pressed and cal.shown == ["Event icon, dummy event, 10:00 PM to 10:30 PM"]
    assert got.facts["was_in_view"] is False and got.facts["moves"] == 0


def test_an_event_in_view_takes_one_read_and_touches_nothing():
    cal = Calendar([at(TODAY, "09:00", "09:30")])
    got = look(cal, start="09:00", fresh=True)
    assert got.state == "found" and got.in_view and not cal.pressed and not cal.shown
    assert cal.reads == 2  # one to see the calendar, one to settle: no waiting in between


def test_from_another_view_it_opens_the_calendar_first():
    cal = Calendar([LATE], showing=False)  # a chat that quotes the event is not the calendar
    got = look(cal)
    assert got.state == "found" and cal.pressed == ["Calendar"]


@pytest.mark.parametrize("lang", list(WORDS))
def test_it_goes_to_the_events_day_in_every_language(lang):
    day = date(2027, 1, 4)
    cal = Calendar([at(day, "22:00", "22:30")], lang=lang, showing=False)
    got = look(cal, day)
    assert got.state == "found" and got.in_view, got
    assert cal.at == day and got.facts["moves"] == 13
    back = Calendar([at(TODAY, "22:00", "22:30")], lang=lang, at=date(2026, 12, 25))
    assert look(back).state == "found" and back.at == TODAY


@pytest.mark.parametrize("view", ["week", "work week"])
@pytest.mark.parametrize("dated", [True, False])
def test_a_week_view_needs_the_right_day_of_the_week(view, dated):
    monday, day = date(2026, 12, 28), date(2026, 12, 30)
    cal = Calendar([at(monday, "22:00", "22:30")], view=view, dated_entries=dated)
    assert look(cal, day).state != "found"  # the same title and time two days earlier
    cal = Calendar([at(monday, "22:00", "22:30"), at(day, "22:00", "22:30")], view=view, dated_entries=dated,
                   extra=())
    got = look(cal, day)
    if dated:
        assert got.state == "found" and "December 30" in got.match.item.name
    else:  # nothing on the page says which column is which day: never a yes, never a no
        assert got.state == "unknown" and "which day" in got.why


def test_undated_entries_take_the_day_of_their_column():
    cal = Calendar([], view="week")
    page = cal.page()
    for i in range(7):
        d = date(2026, 12, 21) + timedelta(days=i)
        page.items.append(Element(500 + i, "text", d.strftime("%A, %B %d, %Y"), screen_rect=(100 + i * 142, 60, 142, 20)))
    page.items.append(Element(600, "button", "dummy event, 10:00 PM to 10:30 PM", screen_rect=(110, 700, 130, 40)))
    view = cc.view_of(page, TODAY)
    assert (view.first, view.last) == (date(2026, 12, 21), date(2026, 12, 27))
    assert cc.find_entry(page, view, TITLE, date(2026, 12, 21), "22:00").kind == "found"
    assert cc.find_entry(page, view, TITLE, date(2026, 12, 22), "22:00") is None


def test_a_weekend_event_in_the_work_week_view_uses_the_day_view_or_says_so():
    saturday = date(2026, 12, 26)
    cal = Calendar([at(saturday, "22:00", "22:30")], view="work week")
    got = look(cal, saturday)
    assert got.state == "unknown" and "work week" in got.why and "Saturday" in got.why
    cal = Calendar([at(saturday, "22:00", "22:30")], view="work week", day_button=True)
    got = look(cal, saturday)
    assert got.state == "found" and cal.pressed[0] == "Day" and cal.at == saturday


def test_the_whole_day_is_scrolled_before_it_says_not_there():
    cal = Calendar([MORNING])
    got = look(cal)
    assert got.state == "absent" and got.entries == 1 and got.facts["stops"] >= 3
    assert cal.top == 800 and not cal.pressed  # back where the user had it
    said_ = cc.seen_text(got, TITLE, TODAY)
    assert said_.startswith("all of Tuesday 22 December 2026 was read (1 entry)") and "Sam" not in said_


def test_a_page_that_makes_only_the_hours_it_shows_is_scrolled_to_the_event():
    cal = Calendar([MORNING, LATE], virtual=True)
    got = look(cal)
    assert got.state == "found" and got.in_view and got.facts["stops"] >= 2


def test_late_loading_entries_are_waited_for(monkeypatch):
    monkeypatch.setattr(cc, "SETTLE_S", 0.5)
    assert look(Calendar([LATE], late=4)).state == "found"


def test_the_same_title_at_another_time_that_day_is_said():
    got = look(Calendar([at(TODAY, "21:00", "21:30")]))
    assert got.state == "other_time" and got.match.time == "21:00"
    got = look(Calendar([at(TODAY, "21:00", "21:30")]), start="")  # only a day was asked
    assert got.state == "found" and got.match.time == "21:00"


def test_two_copies_are_counted():
    twin = Calendar([LATE, LATE])
    page = twin.page
    twin.page = lambda *a, **k: _apart(page(*a, **k))
    got = look(twin)
    assert got.state == "found" and got.match.copies == 2
    assert "2 times" in cc.seen_text(got, TITLE, TODAY)


def _apart(page):
    same = [e for e in page.items if TITLE in e.name]
    for k, e in enumerate(same):
        x, y, w, h = e.screen_rect
        e.screen_rect = (x + k * 500, y, 480, h)
    return page


@pytest.mark.parametrize("cal,why", [
    (Calendar(answers=False), "could not be read"),
    (Calendar(form=True), "form is open"),
    (Calendar([MORNING], view="month"), "hides some"),
])
def test_what_it_could_not_read_is_never_not_there(cal, why):
    got = look(cal, seconds=4.0)
    assert got.state == "unknown" and why in got.why and set(cal.pressed) <= {"Calendar"}


def test_a_cut_page_or_one_that_does_not_scroll_is_never_not_there():
    cal = Calendar([MORNING])
    cal.scroll = lambda *a: None
    assert look(cal).why == "the calendar could not be scrolled"
    cal = Calendar([MORNING])
    page = cal.page
    cal.page = lambda *a, **k: _cut(page(*a, **k))
    assert look(cal).state == "unknown"
    assert look(Calendar([MORNING], scrolls=False)).state == "absent"  # everything it has is in view


def test_a_stop_that_could_not_be_read_or_scrolled_to_is_never_not_there():
    cal = Calendar([MORNING])
    page = cal.page
    cal.page = lambda *a, **k: page() if cal.top == 800 else PageItems()  # scrolled away, the page reads empty
    got = look(cal, seconds=4.0)
    assert got.state == "unknown" and got.why == "part of the day could not be read" and got.facts["unread"]
    cal = Calendar([MORNING])
    cal.scroll = lambda area, percent=None: (53.3, 37.5)  # it says it scrolls, and stays where it is
    assert look(cal).why == "the calendar could not be scrolled through all of the day"


def test_an_empty_read_while_the_page_redraws_does_not_lose_the_event():
    cal = Calendar([LATE])
    page, empty = cal.page, [2]

    def flaky(*_a, **_k):
        if cal.shown and empty[0]:
            empty[0] -= 1
            return PageItems()
        return page()

    cal.page = flaky
    got = look(cal)
    assert got.state == "found" and got.in_view and got.facts["unread"] == 2


def _cut(page):
    page.cut = True
    return page


def test_a_day_too_far_away_is_said_not_pressed_for_ever():
    cal = Calendar([])
    got = look(cal, date(2027, 6, 1))
    assert got.state == "unknown" and "too far" in got.why and not cal.pressed


def test_a_calendar_that_does_not_move_is_given_up():
    cal = Calendar([])
    cal._shift = lambda n: TODAY + timedelta(days=n) if n in (-1, 1) else TODAY
    cal.press = lambda item: cal.pressed.append(item.name) or True
    got = look(cal, date(2026, 12, 24))
    assert got.state == "unknown" and "did not go to Thursday 24 December 2026" in got.why


def test_stopping_stops_it():
    import threading

    stop = threading.Event()
    stop.set()
    cal = Calendar([], late=99)
    assert look(cal, date(2026, 12, 24), stop=stop).why == "the look was stopped"


def test_only_the_calendars_own_buttons_are_pressed(clicks_on):
    others = [("button", "Next week planning, 10:00 AM to 11:00 AM, Wednesday, December 23, 2026"),
              ("button", "Next steps"), ("button", "Next"), ("button", "Previous day review"),
              ("button", "Go to next month January 1, 2027"), ("button", "Calendar sync with Sam"),
              ("button", "10:00 PM Wednesday, December 23, 2026")]
    day = date(2026, 12, 24)
    cal = Calendar([at(day, "22:00", "22:30")], extra=others, showing=False)
    assert look(cal, day).state == "found"
    assert cal.pressed[0] == "Calendar" and set(cal.pressed[1:]) == {
        "Go to next day December 23, 2026", "Go to next day December 24, 2026"} or cal.pressed[1:] == [
        "Go to next day December 23, 2026"] * 2


def test_the_log_has_the_structure_and_never_a_title(caplog):
    with caplog.at_level(logging.INFO, logger="voxling"):
        look(Calendar([MORNING]))
        look(Calendar([LATE], showing=False))
        look(Calendar([], view="month"), date(2027, 1, 3))
    text = caplog.text
    assert "calendar look: absent" in text and "calendar look: found" in text
    for part in ("view day", "step scroll", "stops ", "entries 1", "scrollers 1", "calendar_button True", "reads "):
        assert part in text, part
    for private in ("dummy", "Budget", "Sam"):
        assert private not in text


# =========================================================================== names


@pytest.mark.parametrize("name,title,how", [
    ("Event icon, dummy event, 10:00 PM to 10:30 PM", "Dummy Event", "exact"),
    ("dummy event 10:00 PM to 10:30 PM", "dummy event", "exact"),
    ("dummy event from 10:00 PM to 10:30 PM", "dummy event", "exact"),
    ("dummy event planning, 10:00 PM to 10:30 PM", "dummy event", "longer"),
    ("dummy event 2, 10:00 PM to 10:30 PM", "dummy event", "longer"),
    ("my dummy event, 10:00 PM", "dummy event", "longer"),
    ("dummy events, 10:00 PM", "dummy event", "longer"),
    ("Lunch, 1:00 PM", "dummy event", ""),
    ("اجتماع الفريق، من 10:00 م إلى 10:30 م", "اجتماع الفريق", "exact"),
])
def test_the_title_is_matched_whole(name, title, how):
    assert cc.title_in(name, title) == how


@pytest.mark.parametrize("name,clocks", [
    ("X, 10:00 PM to 10:30 PM, Tuesday, December 22, 2026", ["22:00", "22:30"]),
    ("X, 22:00 to 22:30", ["22:00", "22:30"]),
    ("X, 10:00 - 11:30 PM", ["22:00", "23:30"]),
    ("X, 11:00 – 1:00 PM", ["11:00", "13:00"]),
    ("X, 10 PM to 11 PM", ["22:00", "23:00"]),
    ("X, 22 h 00 à 22 h 30", ["22:00", "22:30"]),
    ("X, 10:00 p. m. a 10:30 p. m.", ["22:00", "22:30"]),
    ("X، من ١٠:٠٠ م إلى ١٠:٣٠ م", ["22:00", "22:30"]),
    ("X 22/12/2026", []),
    ("version 3.5 on December 22", []),
])
def test_clock_times_in_names(name, clocks):
    assert cc.clocks_of(name) == clocks


@pytest.mark.parametrize("name,days", [
    ("Go to next day December 22, 2026", ["2026-12-22"]),
    ("Mon, Dec 21, 2026", ["2026-12-21"]),
    ("December 28, 2026 - January 3, 2027", ["2026-12-28", "2027-01-03"]),
    ("December 21 – 25, 2026", ["2026-12-21", "2026-12-25"]),
    ("21 – 25 décembre 2026", ["2026-12-21", "2026-12-25"]),
    ("martes, 22 de diciembre de 2026", ["2026-12-22"]),
    ("الثلاثاء، ٢٢ ديسمبر، ٢٠٢٦", ["2026-12-22"]),
    ("Go to next day January 2", ["2027-01-02"]),
    ("22/12/2026", ["2026-12-22"]),
    ("December 2026", []),
    ("10:00 PM to 10:30 PM", []),
])
def test_days_in_names(name, days):
    assert [d.isoformat() for d in cc.dates_of(name, TODAY)[0]] == days


# =========================================================================== after a save in Teams


class Teams(Calendar):
    """The same window with its new event form in front; Save closes it and the event appears a moment later."""

    def __init__(self, *a, saves=True, **k):
        super().__init__(*a, **k)
        self.form, self.saves = True, saves

    def fields(self, hwnd):
        return [Element(1, "field", "Add title", value=TITLE), Element(2, "button", "Tue 12/22/2026 10:00 PM - 10:30 PM"),
                Element(3, "button", "Save", ref="Save")] if self.form else []

    def press(self, item):
        if item.ref != "Save":
            return super().press(item)
        self.pressed.append("Save")
        self.form = not self.saves
        return True


@pytest.fixture
def teams(monkeypatch):
    def use(cal, app="ms-teams"):
        monkeypatch.setattr(cc, "READER", lambda: cal)
        monkeypatch.setattr(ch, "HANDS", lambda: cal)
        monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [
            SimpleNamespace(hwnd=4, app="teams", title="Microsoft Teams (old)", own=False),
            SimpleNamespace(hwnd=5, app=app, title="Calendar | Microsoft Teams", own=False)])
        monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
        return cal

    return use


def test_after_save_the_event_is_looked_up_on_its_day_and_hour(teams):
    cal = teams(Teams([LATE], late=2))
    state, seen = events._teams_save_windows(TITLE, datetime(2026, 12, 22, 22, 0), 2.0)
    assert state == "saved" and cal.pressed == ["Save"] and cal.closed
    assert seen == "the calendar shows 'dummy event' on Tuesday 22 December 2026 at 22:00, in view now"


def test_after_save_not_found_says_what_was_read(teams):
    teams(Teams([MORNING]))
    state, seen = events._teams_save_windows(TITLE, datetime(2026, 12, 22, 22, 0), 2.0)
    assert state == "unconfirmed" and "all of Tuesday 22 December 2026 was read" in seen and "Sam" not in seen


def test_a_form_that_stays_open_is_not_known_to_be_saved_and_left_alone(teams):
    """Save was pressed and the form stayed: "pressed", which is neither saved nor "not saved" (Teams may be saving it)."""
    cal = teams(Teams([], saves=False))
    state, seen = events._teams_save_windows(TITLE, datetime(2026, 12, 22, 22, 0), 0.6)
    assert state == "pressed" and seen.startswith("the form was still open") and cal.pressed == ["Save"]


def test_the_old_classic_teams_is_never_looked_at(teams):
    teams(Calendar())
    assert [w.hwnd for w in events.new_teams_windows()] == [5]
    assert cc._windows("teams")[0].hwnd == 5


# =========================================================================== the skill


def _runner(request: str = "Can you go to the calendar and verify?") -> SkillRunner:
    load_all()
    r = SkillRunner(Settings())
    r.drafts = DraftTracker(request)
    return r


def _call(r: SkillRunner, args: dict) -> dict:
    async def no(_request):
        pytest.fail("a check asks nothing")

    return asyncio.run(r.call(cc.NAME, args, mode="background", confirm=no))


@pytest.fixture
def front(monkeypatch):
    monkeypatch.setattr(events, "FRONT", lambda: SimpleNamespace(hwnd=5, app="ms-teams",
                                                                 title="Calendar | Microsoft Teams", own=False))


def test_go_to_the_calendar_and_verify_finds_the_event_just_made(teams, front):
    cal = teams(Calendar([MORNING, LATE], showing=False))
    r = _runner()
    cc.remember(SkillContext(settings=None, opened_tabs=r.opened_tabs), "teams", TITLE, datetime(2026, 12, 22, 22, 0))
    out = _call(r, {})
    assert out["ok"] and out["verified"] is True and out["data"]["found"] is True and out["read_only"] is True
    assert "Yes, it is on the calendar in Microsoft Teams" in out["summary"] and "22:00" in out["summary"]
    assert cal.pressed == ["Calendar"] and cal.fronted == 1 and cal.closed
    assert evidence.skill_verdict(out) is True  # it proves the event made before it


def test_not_there_is_an_answer_and_not_a_failure(teams, front):
    teams(Calendar([MORNING]))
    out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm"})
    assert out["ok"] and out["data"]["found"] is False and out.get("verified") is None
    assert "this day was read from start to end" in out["summary"] and "Sam" not in str(out)
    assert evidence.skill_verdict(out) is None and "unconfirmed" not in out["data"]


def test_unknown_never_reads_as_not_there(teams, front):
    teams(Calendar(form=True))
    out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm"})
    assert out["data"]["found"] is None and "Never say it is not there" in out["summary"]


@pytest.mark.parametrize("args,now,want", [
    ({}, NOW, (TITLE, TODAY, "22:00")),
    ({"title": "Dummy"}, NOW, (TITLE, TODAY, "22:00")),
    ({"when": "at 10 pm"}, NOW.replace(hour=22, minute=30), (TITLE, TODAY, "22:00")),  # not tomorrow's 10 pm
    ({"when": "tomorrow at 9 am"}, NOW, (TITLE, date(2026, 12, 23), "09:00")),
    ({"title": "Dentist", "when": "tomorrow"}, NOW, ("Dentist", date(2026, 12, 23), "")),
    ({"title": "Dentist"}, NOW, None),
    ({"title": "dummy event 2"}, NOW, None),
])
def test_which_event_it_looks_for(monkeypatch, args, now, want):
    monkeypatch.setattr(events, "NOW", lambda: now)
    ctx = SkillContext(settings=None, opened_tabs={})
    cc.remember(ctx, "teams", TITLE, datetime(2026, 12, 22, 22, 0))
    assert cc.target(args, ctx) == want


def test_seeing_the_event_clears_it_from_the_jobs_unconfirmed_steps():
    from voxling.brain.live.task_record import TaskRecord

    record = TaskRecord("make it, then verify")
    record.add_step("office.calendar_event", {"title": TITLE}, {"ok": True}, "Put dummy event in Teams", False)
    record.add_step("web.mail_draft", {}, {"ok": True}, "Draft about dummy event", False)
    record.add_step(cc.NAME, {}, {"ok": True, "data": {"title": TITLE, "found": None}}, "Look", None)
    assert len(record.unverified) == 2
    record.add_step(cc.NAME, {}, {"ok": True, "data": {"title": TITLE, "found": True}}, "Look", True)
    assert record.unverified == ["Draft about dummy event"] and "Put dummy event in Teams" in record.verified


def test_without_an_event_it_asks_which_one(front):
    out = _call(_runner(), {})
    assert not out["ok"] and out["error"] == cc.NO_EVENT


def test_google_and_classic_outlook_are_left_to_the_screen(monkeypatch):
    monkeypatch.setattr(cc, "READER", lambda: pytest.fail("not read this way"))
    for app in ("google", "outlook"):
        out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm", "app": app})
        assert not out["ok"] and "from the visible part alone" in out["summary"]


@pytest.mark.parametrize("window,app,page_only", [
    (SimpleNamespace(hwnd=7, app="olk", title="Calendar - Outlook", own=False), "outlook_web", False),
    (SimpleNamespace(hwnd=7, app="msedge", title="Calendar - Outlook - Microsoft Edge", own=False), "outlook_web", True),
    (SimpleNamespace(hwnd=7, app="chrome", title="Calendar | Microsoft Teams - Google Chrome", own=False), "teams_web",
     True),
])
def test_the_new_outlook_and_the_web_calendars_are_read_the_same_way(monkeypatch, window, app, page_only):
    cal = Calendar([LATE])
    seen = []
    page = cal.page
    cal.page = lambda hwnd=0, only=False: seen.append((hwnd, only)) or page()
    monkeypatch.setattr(cc, "READER", lambda: cal)
    monkeypatch.setattr(events, "FRONT", lambda: window)
    monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [window])
    out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm"})
    assert out["data"]["found"] is True and out["data"]["app"] == app
    assert set(seen) == {(7, page_only)}  # a browser's own tabs and buttons are not the calendar's


def test_a_closed_calendar_and_a_hidden_app_are_not_looked_at(monkeypatch, teams, front):
    monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [])
    out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm"})
    assert not out["ok"] and "is not open" in out["summary"]
    teams(Calendar([LATE]))
    monkeypatch.setattr(cc, "READER", lambda: pytest.fail("the user hid this app"))
    monkeypatch.setattr(access, "current", lambda: SimpleNamespace(sees=lambda w: False, level=lambda a: access.HIDE))
    out = _call(_runner(), {"title": TITLE, "when": "today at 10 pm"})
    assert not out["ok"] and out["error"] == cc.NOT_ALLOWED
    assert access.skill_targets(cc.NAME, {}) == ("app", ["ms-teams"])


def test_the_skill_only_reads_and_the_rules_send_checks_to_it():
    from voxling.brain.live import topics
    from voxling.brain.live.task_record import TaskRecord

    skill = load_all()[cc.NAME]
    assert skill.read_only and cc.NAME in evidence.READ_ONLY_SKILLS and skill.params["additionalProperties"] is False
    assert topics.topic_of(cc.NAME) == "calendar"
    rules = topics.RULES["calendar"]
    assert cc.NAME in rules and re.search(r"verify", rules)
    record = TaskRecord("check it")
    record.add_step(cc.NAME, {"title": TITLE}, {"ok": True, "data": {"found": True}}, "Looked.", True)
    assert not record.files and not record.events and REGISTRY[cc.NAME] is skill
