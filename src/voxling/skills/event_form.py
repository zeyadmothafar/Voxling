"""The form of a new event in Teams: which form it is, what it reads, put right, saved, and the event on the calendar.

On 23 Dec 2026 an event for Friday the 25th at 19:00 was saved on Wednesday the 23rd, the day it was made. The form's
title and start time were right and its day was never read, which counted as right. And a form of the same name had been
left open, unsaved, two minutes earlier. So here:

* **A form is right when its title, its day and its start time were each read and are the ones asked for** (``read``,
  ``Form.judge``). One that was not read is never right. Teams shows the day in three ways: a field called "Start date",
  a button that is only a day beside the start time ("Fri, Dec 25, 2026", the full form), or one button with the day and
  both times ("Fri 12/25/2026 7:00 PM - 8:00 PM", the quick form). The calendar behind the form is full of days too, so a
  day by itself counts only right beside the form's own start time.
* **Forms that were open before are known** (``before``): a form that reads as it did then is not the new one. It is
  never filled in and never saved in its place.
* **A wrong day is put right** in the new form (``calendar_change._Window.set_start``), and read back; else nothing is
  saved.
* **After Save the form says first what came of it, then the calendar** (``save``): the form closes, or it stays open
  (not saved). A window that was read only in part says neither (24 Dec 2026: one such reading was "no Save button", the
  next "the form has closed"). Then the event is looked for on its day, once; when it is not there, the days it can have
  landed on are looked at. A look that could not get to the calendar at all is never made again: on 24 Dec the Calendar
  view did not open, and five looks of eight seconds each said so. Only an event that was surely not there before is told
  as the new one, so an older event of the same name is never moved.
* **Teams in a browser is the same page** (``web_make``): in the Teams tab the user has open, the calendar's own "New
  event" button opens the form, which is filled in its own fields, read back, saved and looked up like the app's. No tab
  is opened for it. Without such a tab (or with attendees or details, which that form's fields can't take this way) the
  web app's own address of Teams' "new meeting" link is opened; Teams' launcher page, if it shows, is left through its
  "Use the web app instead" button, never the last thing the user sees.

The log gets the day and time that were read, and structure: never a title, a name or another event.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Callable
from urllib.parse import urlsplit

from . import calendar_change as ch
from . import calendar_check as cc
from . import events
from .when import _WEEKDAYS, long_day, normalize

log = logging.getLogger("voxling.skills.event_form")

GAP_S = 0.4  # between two reads while the form opens or closes
STEADY_S = 1.5  # a form that reads the same for so long has finished loading
SET_S = 12.0  # putting the day and the time right
STRAY_S = 5.0  # looking at one more day for an event that is not on its own
MAX_STRAYS = 2  # days looked at then
READ_S = 3.0  # a window that was read only in part is read again for so long before Save counts as not there
LOOK_S = 9.0  # looking for the saved event on the calendar, at most
START_S = 20.0  # a Teams that was not running: until its window shows the calendar, or the button that opens it
SHOWS_S = 1.5  # a calendar that could not be opened before the form shows by itself after it, if it does
SPARE_S = 3.0  # with less time left than this, no other day is looked at
AGAIN_S = 5.0  # its own day once more, after the other days showed nothing new
NEW_FORM_S = 5.0  # the form showing after the calendar's New event button was pressed
LOAD_S = 15.0  # Teams' page loading in a tab that was opened for the form
NO_PAGE_S = 6.0  # ... given up sooner when no browser window shows a page of Teams at all
WIDE_S = 3.0  # ... and with none in a browser window that is new or changed for so long, every browser window is read
WEB_SAVE_S = 6.0  # the form closing after Save, in a browser
TAB_S = 10.0  # what a form in the Teams tab needs from its New event button to the calendar showing the event (measured 9 to 11 s)
LINK_S = 5.0  # with less than this left for Teams' page to load, its link is not opened

_SHORT_WEEKDAYS = {w: i for i, words in enumerate((
    "mon lun ma", "tue tues mar di", "wed mie mer wo", "thu thur thurs jue jeu do", "fri vie ven vr", "sat sab sam za",
    "sun dom dim zo")) for w in words.split()}
# What a control with the day and the times may say beside them: "Wed 12/23/2026 from 6:00 PM to 6:30 PM", "Edit date and time".
_BESIDE = (r"to|from|at|and|until|date|time|edit|change|start|starts|end|ends|when|a|de|desde|hasta|y|las?|el|fecha|hora|editar|"
           r"du|au|et|le|date et heure|heure|modifier|van|tot|en|om|datum|tijd|bewerken|uur|h|"
           r"من|الي|حتي|و|في|التاريخ|الوقت|والوقت|تعديل|تحرير|الساعه")


# --------------------------------------------------------------------------- reading


def _tuesday(text: str) -> str:
    """"mar 22/12/2026", "mar. 22 déc. 2026": Tuesday in Spanish and French, which reads as the 22nd of March."""
    return re.sub(r"\bmar\.?,?\s+(?=\d{1,2}(?:[/.-]\d{1,2}[/.-]\d{4}|\s+(?:de\s+)?(?:jan|ene|f[eé][bv]|mar|a[bv]r|ma[iy]|jui?n|jui?l|"
                  r"ao[uû]|ago|sep|oct|nov|d[eé]c|dic)))", "martes ", text, flags=re.I)


def days_meant(text: str, near: date) -> frozenset[date]:
    """The days a control's text can mean: one; two for "1/2/2027" without its weekday; none when it names no day or
    several."""
    text = _tuesday(text)
    days, rest = cc.dates_of(text, near)
    if len(days) != 1:
        return frozenset()
    m = re.search(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", normalize(text))
    if m is None or m[1] == m[2] or max(int(m[1]), int(m[2])) > 12:
        return frozenset(days)
    both = {date(int(m[3]), int(m[1]), int(m[2])), date(int(m[3]), int(m[2]), int(m[1]))}
    named = {n for w in re.findall(r"[^\W\d_]+", rest) for n in (_WEEKDAYS.get(w), _SHORT_WEEKDAYS.get(w)) if n is not None}
    fits = {d for d in both if d.weekday() in named}
    return frozenset(fits or both)


def _text(e: Any) -> str:
    """A control's name and what it holds. What a button "holds" is the reader's word for its state: the real Teams' one
    button for the day and the times reads "collapsed" (25 Dec 2026), and said more than when for that."""
    held = "" if getattr(e, "role", "") in ("button", "link") else getattr(e, "value", "") or ""
    return " ".join(f"{getattr(e, 'name', '') or ''} {held}".split())


def _rect(e: Any) -> tuple:
    r = getattr(e, "screen_rect", None) or (0, 0, 0, 0)
    return r if r[2] else (getattr(e, "rect", None) or (0, 0, 0, 0))


def _beside(day: Any, clock: Any) -> bool:
    """Is a control with a day right beside the form's start time: in its row, a few letters away, about as high?"""
    (ax, ay, aw, ah), (bx, by, bw, bh) = _rect(day), _rect(clock)
    if not aw or not bw:
        return True  # no places known
    gap = max(ax - (bx + bw), bx - (ax + aw))
    return abs((ay + ah / 2) - (by + bh / 2)) <= bh / 2 and -bh / 2 <= gap <= 3 * bh and ah <= 2 * bh


def _under(control: Any, titles: list[Any]) -> bool:
    """Does it stand in the column of the form's title?"""
    x, _y, w, _h = _rect(control)
    return not w or any(not tw or (tx <= x + w / 2 <= tx + tw) for tx, _ty, tw, _th in map(_rect, titles))


def _only_when(text: str, near: date) -> tuple[frozenset[date], list[str]]:
    """(the day, the clock times) of a text that says when and nothing else, else nothing: an event of the calendar
    says its name too."""
    text = _tuesday(text)
    clocks = cc.clocks_of(text)
    rest = cc._cut(cc._WEEKDAY, cc.dates_of(text, near)[1])[0]
    rest = cc._cut(_BESIDE, cc._cut(cc._PART, re.sub(r"\d+", " ", rest))[0])[0]
    if re.sub(r"[\W_]+", "", rest):
        return frozenset(), []
    return days_meant(text, near) or _over_midnight(text, near), clocks


def _over_midnight(text: str, near: date) -> frozenset[date]:
    """The start day of "Fri 1/8/2027 11:30 PM - Sat 1/9/2027 12:30 AM": a day and a time, then the very next day and a
    time. Empty for anything else, and where the numbers can mean more than one such pair."""
    found = set()
    for m in re.finditer(r"\s[-–—]\s|\s(?:to|a|al|hasta|au|à|tot|t/m|إلى|الى)\s", text):
        first, second = text[:m.start()], text[m.end():]
        if len(cc.clocks_of(first)) != 1 or len(cc.clocks_of(second)) != 1:
            continue
        ends = days_meant(second, near)
        found |= {d for d in days_meant(first, near) if d + timedelta(days=1) in ends}
    return frozenset(found) if len(found) == 1 else frozenset()


def when_button(elements: Iterable[Any], near: date) -> Any:
    """The form's one button that says the day and both times, or None. It opens the fields they are changed in."""
    items = list(elements)
    titles = [e for e in items if e.role in ("field", "combobox") and ch.field_key(e) == "title"]
    for e in items:
        if e.role in ("button", "link") and _under(e, titles):
            days, times = _only_when(_text(e), near)
            if days and len(times) == 2:
                return e
    return None


@dataclass
class Form:
    """What the form's controls read. An empty part was not read."""

    titles: list[str] = field(default_factory=list)  # what its title fields hold
    days: list[frozenset[date]] = field(default_factory=list)  # what each control that shows its start day can mean
    starts: list[str] = field(default_factory=list)  # HH:MM
    ends: list[str] = field(default_factory=list)
    kind: str = ""  # how it shows the day: "field" | "button" | "one control" | ""
    day_control: Any = None

    @property
    def title(self) -> str:
        return next((t for t in self.titles if t), "")

    @property
    def day(self) -> date | None:
        """Its start day, when every control that shows it says the same one."""
        both = set.intersection(*map(set, self.days)) if self.days else set()
        return next(iter(both)) if len(both) == 1 else None

    @property
    def start(self) -> str:
        return self.starts[0] if len(set(self.starts)) == 1 else ""

    @property
    def mark(self) -> tuple:
        """What tells it from another form."""
        return tuple(self.titles), tuple(sorted(map(sorted, self.days))), tuple(self.starts)

    def title_right(self, subject: str) -> bool | None:
        said = {" ".join(t.split()) for t in self.titles if t.strip()}
        return None if not self.titles else said == {" ".join(subject.split())}

    def day_right(self, day: date) -> bool | None:
        """None: not read, or "1/2/2027" that can be today as well (the day a new form opens on)."""
        if not self.days:
            return None
        if not all(day in d for d in self.days):
            return False
        others = set.intersection(*map(set, self.days)) - {day}
        return None if events.NOW().date() in others else True

    def start_right(self, at: str) -> bool | None:
        return set(self.starts) == {at} if self.starts else None

    def judge(self, subject: str, start: datetime) -> tuple[bool | None, str]:
        """(right, seen). True only when the title, the day and the start time were all read and are right; False when
        one of them is something else; None when one could not be read."""
        parts = self.title_right(subject), self.day_right(start.date()), self.start_right(f"{start:%H:%M}")
        seen = (f"the form's title reads {self.title[:60]!r}, " if self.title else "the form's title is not filled in, "
                if self.titles else "the form's title could not be read, ")
        if self.day:
            seen += f"its day {long_day(self.day)}, "
        elif len(self.days) > 1:
            seen += "its day two different days (two forms may be open), "
        elif self.days:
            seen += f"its day {' or '.join(long_day(d) for d in sorted(self.days[0]))} (which one could not be told), "
        else:
            seen += "its day could not be read, "
        seen += (f"its start time {self.start}" if self.start else "its start time two different times" if self.starts
                 else "its start time could not be read")
        return (False if False in parts else None if None in parts else True), seen

    def logged(self, subject: str) -> str:
        """For the log: never the title."""
        title = {True: "right", False: "other", None: "unread"}[self.title_right(subject)]
        # A day written in numbers alone ("1/7/2027") is two days until the order of its numbers is known.
        day = self.day or ("unread" if not self.days else " or ".join(map(str, sorted(self.days[0]))) if len(self.days) == 1
                           else f"{len(self.days)} controls that differ")
        return (f"title {title}, day {day}, start "
                f"{self.start or ('two' if self.starts else 'unread')}, shown as {self.kind or 'nothing known'}")


def read(elements: Iterable[Any], near: date) -> Form | None:
    """The event form among a window's controls, or None when there is none. ``near``: the day a year is guessed by."""
    items = [e for e in elements if e.role in ("field", "combobox", "button", "link") and not getattr(e, "secure", False)]
    out = Form()
    titles: list[Any] = []
    clocks: list[Any] = []
    others: list[Any] = []
    for e in items:
        key, value, typed = ch.field_key(e), str(e.value or ""), e.role in ("field", "combobox")
        if typed and key == "title":
            titles.append(e)
            out.titles.append(value)
        elif typed and key == "start time":
            clocks.append(e)
            out.starts += cc.clocks_of(value)[:1]
        elif typed and key == "end time":
            out.ends += cc.clocks_of(value)[:1]
        elif key == "start date" and not cc.clocks_of(_text(e)):  # a field, or a button called "Start date, Fri, Dec 25, 2026"
            days = days_meant(value or str(e.name or ""), near)
            out.days += [days] if days else []
            if (days or typed) and out.kind != "field":
                out.day_control, out.kind = e, "field" if typed else "button"
        elif not key.startswith("end"):
            others.append(e)
    alone: list[tuple[Any, frozenset[date]]] = []
    for e in others:
        days, times = _only_when(_text(e), near)
        if days and not times:
            alone.append((e, days))
        elif days and len(times) == 2 and _under(e, titles):  # the quick form's one control
            out.days.append(days)
            out.starts.append(times[0])
            out.ends.append(times[1])
            if out.day_control is None:
                out.day_control, out.kind = e, "one control"
    if not out.days:
        near_clock = [(e, days) for e, days in alone if any(_beside(e, c) for c in clocks)]
        if near_clock:
            first, days = min(near_clock, key=lambda x: min(x[1]))
            # The end's day may stand in the same row: it is the same day or the next one.
            if all(0 <= (min(d) - min(days)).days <= 1 for _e, d in near_clock):
                out.days, out.day_control, out.kind = [days], first, "button"
            else:
                out.days = [d for _e, d in near_clock]  # another form's, or the calendar's: which is not known
    return out if titles or out.starts else None


# --------------------------------------------------------------------------- where Teams is


@dataclass(frozen=True)
class Place:
    """Where Teams is: its own windows (the app), or its page in one browser window (``hwnd``)."""

    hwnd: int = 0

    @property
    def web(self) -> bool:
        return bool(self.hwnd)

    def windows(self, *, new_only: bool = False) -> list[Any]:
        if self.hwnd:
            return [w for w in events.browsers.WINDOWS() if w.hwnd == self.hwnd]
        return events.new_teams_windows() if new_only else events._teams_windows()


APP = Place()


def _whole(hands: Any) -> bool:
    """Was the window's last reading all of it? One that ran out of time (``UIAElements.last_stats``) shows some of its
    controls or none, and proves nothing about the ones it does not show."""
    stats = getattr(getattr(hands, "uia", None), "last_stats", None)
    return not (isinstance(stats, dict) and (stats.get("partial") or stats.get("error")))


def _close(hands: Any) -> None:
    try:
        hands.close()
    except Exception:  # noqa: BLE001
        pass


def _fields(hands: Any, hwnd: int) -> list[Any]:
    try:
        return list(hands.fields(hwnd))
    except Exception:  # noqa: BLE001 - a window that went away
        return []


def _fields_whole(hands: Any, hwnd: int) -> tuple[list[Any], bool]:
    """(the window's controls, whether that is all of them)."""
    elements = _fields(hands, hwnd)
    return elements, _whole(hands)


def _from_page(hands: Any, hwnd: int, web: bool) -> tuple[list[Any], bool] | None:
    """The window's controls from its page: every name in one call, and what the form's own fields hold asked of each of
    them (a handful). What is in view only, as the other reading gives it; a field of the form that is out of view
    counts when none in view is for the same thing. None: the page could not be read, or these hands can't ask a field."""
    value = getattr(hands, "value", None)
    if value is None:
        return None
    try:
        page = hands.page(hwnd, web)
    except Exception:  # noqa: BLE001 - a window that went away
        return None
    if page.error or not page.items:
        return None
    keys = {id(i): ch.field_key(i) for i in page.items
            if i.role in ("field", "combobox") and not getattr(i, "secure", False)}
    in_view = {key for i in page.items if (key := keys.get(id(i))) and i.n not in page.offscreen}
    out, whole = [], not page.cut
    for item in page.items:
        key = keys.get(id(item))
        if not key:
            if item.n not in page.offscreen:
                out.append(item)
            continue
        if item.n in page.offscreen and key in in_view:
            continue
        try:
            text = value(item)
        except Exception:  # noqa: BLE001
            text = None
        whole = whole and text is not None
        out.append(replace(item, value=text or ""))
    return out, whole


def _controls(hands: Any, hwnd: int, web: bool = False, was: "Before | None" = None) -> tuple[list[Any], bool]:
    """(the window's controls, whether that is all of them). First as UI Automation numbers them, which reads every
    control with what it holds; a window too big for that in its time comes back in part. On 24 Dec 2026 the real Teams
    app's did so nine times out of nine with a new event's form open, and none of the nine showed the form. So a
    reading in part is followed by the page's (``_from_page``), and a window whose page showed the form that way is read
    that way for the rest of the job (``was.slow``): the reading that only comes in part costs 1.5 s each time."""
    hands = getattr(hands, "inner", hands)  # ``_Read``: these are the hands themselves
    slow = was.slow if was is not None else None
    elements: list[Any] = []
    if slow is None or hwnd not in slow:
        elements = _fields(hands, hwnd)
        if _whole(hands):
            return elements, True
    paged = _from_page(hands, hwnd, web)
    if paged is None:
        return elements, False
    if slow is not None and hwnd in slow:
        return paged
    form = read(paged[0], events.NOW().date())
    if form is None or not (form.titles or form.starts):
        return elements, False  # no form on the page either: what the reading in part gave, which proves nothing
    if slow is not None:
        slow.add(hwnd)
    log.info("the window's controls were read only in part (%d of them); its page shows the form, and is read from here on",
             len(elements))
    return paged


class _Read:
    """The hands, whose ``fields`` reads a window the way that works for it (``_controls``): for the steps that fill a
    form in, here and in ``calendar_change``, which ask for a window's fields and get them from its page when its
    controls only come in part. In a real browser with every such reading cut short, the form was read and then not
    filled in: the steps that fill it had asked the other way and got nothing."""

    def __init__(self, hands: Any, web: bool, was: "Before | None") -> None:
        self.inner, self._web, self._was = getattr(hands, "inner", hands), web, was

    def fields(self, hwnd: int) -> list[Any]:
        return _controls(self.inner, hwnd, self._web, self._was)[0]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


# --------------------------------------------------------------------------- what was there before


@dataclass
class Before:
    """What Teams showed before the new form was opened."""

    forms: dict[int, Form] = field(default_factory=dict)  # open event forms by window
    entries: list[tuple[date, str]] = field(default_factory=list)  # (day, start) of the events with exactly that name
    first: date | None = None  # the days whose events were read
    last: date | None = None
    whole: bool = False  # events out of view were listed too
    hidden: set[date] = field(default_factory=set)  # days on which a "+2 more" may have hidden an event
    settled: bool = True  # False: Teams was still loading, or the look at the day did not come to an end
    calendar: bool = False  # a window showed its calendar
    looked: set[date] = field(default_factory=set)  # days looked through before, with no event of that name on them
    shut: str = ""  # its calendar did not open before the form, and why: it is not tried a second time after Save
    started_s: float = 0.0  # Teams was not running: how long its start took
    until: float = 0.0  # ``time.monotonic()`` by which the user is to hear how it ended; 0: no such limit
    stop: threading.Event | None = None  # the user's stop: nothing is pressed or filled in once it is set
    slow: set[int] = field(default_factory=set)  # windows whose controls only come in part: their page is read (``_controls``)

    @property
    def stopped(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    def leftover(self, hwnd: int, form: Form) -> bool:
        """The very form that was open there before."""
        old = self.forms.get(hwnd)
        return old is not None and old.mark == form.mark

    def knows(self, day: date) -> bool:
        return self.first is not None and self.last is not None and self.first <= day <= self.last

    def proves(self, day: date) -> bool:
        """Would an event of that name on ``day`` have been read before? On 27 Dec 2026 the week was read while Teams was still
        loading, with four "+2 more" on the day: an event at 20:00 that was not named then was taken for the new one."""
        return self.knows(day) and self.settled and day not in self.hidden


def before(subject: str, start: datetime, place: Place = APP) -> Before:
    """The event forms that are open in Teams, and the events called ``subject`` on the days its calendar shows. One
    read of each window: nothing is pressed or scrolled."""
    running = bool(place.windows(new_only=True))
    if not running and events._teams_app()[0] != "new":
        return Before()
    hands = ch.HANDS()
    try:
        took = 0.0 if running else _start_teams(hands, place)
        out = _before(hands, subject, start, place)
        if not out.calendar and not out.forms:
            out = _calendar_first(hands, subject, start, place, out)
        elif not running:
            out.settled = False  # its calendar shows, and may still be fetching its events
        out.started_s = took
        return out
    finally:
        _close(hands)


def _start_teams(hands: Any, place: Place) -> float:
    """Teams is not running: started with its calendar's own link, and waited for (``START_S`` at most). How long it took.
    A new event's link would start it as well, with its form before anything else (see ``_calendar_first``)."""
    began = time.monotonic()
    try:
        progid = str(events.TEAMS_APPS().new_progid or "")
        if not cc.CALENDAR_LINK or not progid or not events.OPEN_IN_TEAMS(cc.CALENDAR_LINK, progid)[0]:
            return 0.0
    except Exception as exc:  # noqa: BLE001 - it did not start: the event's own link is tried next, as before
        log.info("Teams could not be started first (%s)", type(exc).__name__)
        return 0.0
    while time.monotonic() - began < START_S:
        for w in place.windows(new_only=True):
            page = hands.page(w.hwnd, place.web)
            if not page.error and (cc.view_of(page, events.NOW().date()) is not None or cc.calendar_button(page) is not None):
                log.info("Teams was started first, ready after %.1f s", time.monotonic() - began)
                return time.monotonic() - began
        time.sleep(GAP_S)
    log.info("Teams was started first, and showed no calendar in %.0f s", START_S)
    return time.monotonic() - began


def _calendar_first(hands: Any, subject: str, start: datetime, place: Place, was: Before) -> Before:
    """No window shows its calendar: Teams has just started, or shows a chat. The event's day is looked at before the
    form is opened. On 27 Dec 2026 a form was opened 25 s after Teams had started, with its calendar not shown yet. It read
    17:00, as asked, and the event was saved at 20:00: 17:00 in UTC, on a PC three hours ahead. Teams seems to have taken the
    time before it had the account's time zone; every event made after the calendar had shown was at its time. And what
    is on that day now is known later: an event of that name there at another time is then surely the new one."""
    windows = place.windows(new_only=True)
    if not windows:
        return was
    day, at = start.date(), f"{start:%H:%M}"
    found = cc.look(hands, windows[0].hwnd, subject, day, at, page_only=place.web, show=False, seconds=LOOK_S)
    out = _before(hands, subject, start, place)
    out.settled = found.state in ("absent", "found", "other_time")
    if cc.reached(found):
        if found.state == "absent":
            out.looked.add(day)
        elif found.match is not None and found.match.time and (day, found.match.time) not in out.entries:
            out.entries += [(day, found.match.time)] * max(1, int(found.match.copies or 1))
    elif found.facts.get("step") == "open":
        out.shut = cc.seen_text(found, subject, day)
    log.info("the calendar was shown before the form: %s%s", found.state, " (it did not open)" if out.shut else "")
    return out


def _before(hands: Any, subject: str, start: datetime, place: Place) -> Before:
    out = Before()
    began = time.monotonic()
    for w in place.windows(new_only=True):
        try:
            form = read(_controls(hands, w.hwnd, place.web, out)[0], start.date())
            if form is not None and (form.days or form.starts):
                out.forms[w.hwnd] = form
            # The calendar too, however slow the window is: without it an event that lands on today can't be told from
            # an older one (and is not moved to its day), and an older one of that name and time would pass for the new.
            page = hands.page(w.hwnd, place.web)
            view = cc.view_of(page, events.NOW().date()) if not page.error else None
            out.calendar = out.calendar or view is not None
            if view is None or view.first is None or view.unit not in ("day", "week", "work week") or page.cut:
                continue
            named = cc.entries_of(page, view, subject)
            if out.first is None and all(day is not None for day, _at in named):
                out.first, out.last = view.first, view.last
                out.entries = [(day, at) for day, at in named if day is not None]
                out.whole = any(i.n in page.offscreen and cc.is_entry(i) for i in page.items)
                week = [view.first + timedelta(days=n) for n in range((view.last - view.first).days + 1)]
                out.hidden = {day for day in week if cc.folds(page, day, True)["on_day"]}
        except Exception as exc:  # noqa: BLE001 - a window that went away, or does not answer
            log.info("a Teams window could not be read before (%s)", type(exc).__name__)
    log.info("before the form: %d open form(s)%s, %d event(s) of that name on %s, read in %.1f s", len(out.forms),
             "".join(f" [{f.logged(subject)}]" for f in out.forms.values()), len(out.entries),
             f"{out.first} to {out.last}" if out.first else "no day that was read", time.monotonic() - began)
    return out


# --------------------------------------------------------------------------- the new form


def check(subject: str, start: datetime, seconds: float, was: Before | None = None, place: Place = APP) -> tuple:
    """Wait for the new form, read it, and put a wrong day or start time right in it: (right, seen) as ``Form.judge``
    says it. A third value "before": the only form there is one that was open before."""
    hands = ch.HANDS()
    try:
        return _check(hands, subject, start, seconds, was or Before(), place)
    finally:
        _close(hands)


def _check(hands: Any, subject: str, start: datetime, seconds: float, was: Before, place: Place) -> tuple:
    deadline = time.monotonic() + seconds
    steady, since, told = None, 0.0, None
    while True:
        now = time.monotonic()
        new = old = None
        for w in place.windows():
            form = read(_controls(hands, w.hwnd, place.web, was)[0], start.date())
            if form is None or not (form.days or form.starts or form.title_right(subject)):
                continue
            right, seen = form.judge(subject, start)
            if (w.hwnd, form.mark) != told:
                told = w.hwnd, form.mark
                log.info("the form reads: %s%s", form.logged(subject), " (open before)" if was.leftover(w.hwnd, form) else "")
            if right is True:
                return True, seen
            if was.leftover(w.hwnd, form):
                old = seen
            else:
                new = w, form, right, seen
        if new is None:
            steady = None
        elif (new[0].hwnd, new[1].mark) != steady:
            steady, since = (new[0].hwnd, new[1].mark), now
        loaded = new is not None and bool(new[1].days or new[1].starts) and now - since >= STEADY_S
        if loaded or now >= deadline or was.stopped:
            break
        time.sleep(GAP_S)
    if new is None:
        return (False, old, "before") if old else (None, "")
    if was.stopped:
        return new[2], new[3]  # as it reads: nothing is put right after the user's stop
    return _put_right(hands, new[0].hwnd, subject, start, *new[1:], place=place, stop=was.stop, was=was)


def _put_right(hands: Any, hwnd: int, subject: str, start: datetime, form: Form, right: bool | None, seen: str,
               place: Place = APP, stop: threading.Event | None = None, was: "Before | None" = None) -> tuple:
    """The new form's day and start time, set in its own controls and read back."""
    if form.title_right(subject) is not True or (form.days and form.day is None) or (form.starts and not form.start):
        return right, seen  # not surely the new form, or two forms at once
    plan = {"day": start.date().isoformat(), "title": subject, "at": f"{start:%H:%M}"}
    why = ""
    try:
        ch._Window(_Read(hands, place.web, was), hwnd, plan, place.web, stop=stop, seconds=SET_S).set_start(start)
    except ch.Stuck as exc:
        why = f"; {exc}"
    form = read(_controls(hands, hwnd, place.web, was)[0], start.date()) or form
    right, seen = form.judge(subject, start)
    log.info("the form was put right: %s, it reads: %s", "yes" if right is True else "no", form.logged(subject))
    return right, seen + ("" if right is True else why)


# --------------------------------------------------------------------------- saving


def save(subject: str, start: datetime, seconds: float, was: Before | None = None, place: Place = APP) -> tuple:
    """Press the Save button of the Teams form that reads right, see the form close, then look for the event the way a
    person would: ("saved", seen) only when the calendar shows it; ("unsaved", why) when the form could not be saved (it
    is still open); ("elsewhere", seen, (day, start)) when the calendar shows the new event, surely this one, at another
    day or time; ("other_time", seen, (day, start)) when its day shows one of that name at another time only, which may be
    the new one or an older one; ("unconfirmed", seen) when the form closed and the calendar was read without finding the event, or
    there was no time left to read it; ("unseen", why) when the form closed and the calendar could not be got to: nothing
    more is known then, and another look would not know more; ("pressed", why) when Save was pressed and a form is still
    open: Teams may be saving it or may show an error on it, and it is not known which; ("stopped", why) when the user's
    stop came before Save was pressed. ``seconds``: how long the form may take to close, and it is given all of it
    whatever the clock (``was.until``) says: how a Save ended is never guessed."""
    hands = ch.HANDS()
    try:
        return _save(hands, subject, start, seconds, was or Before(), place)
    finally:
        _close(hands)


def _save(hands: Any, subject: str, start: datetime, seconds: float, was: Before, place: Place) -> tuple:
    began = time.monotonic()
    until = was.until or began + READ_S + seconds + LOOK_S + MAX_STRAYS * STRAY_S
    ready, why = _ready(hands, subject, start, was, place)
    if was.stopped:
        return "stopped", "it was stopped before Save was pressed"
    if not ready:
        return "unsaved", {"partial": "the Teams window could not be read in time, so Save was not pressed",
                           "form": "the Teams form did not read right any more, so Save was not pressed",
                           "save": "the Teams form shows no Save button Voxling can press"}[why]
    _old, window, form, button = min(ready, key=lambda r: r[0])  # the new one before one that was open already
    pressed = hands.press(button)
    if pressed is False:
        return "unsaved", "pressing Save did not work"
    if pressed is None:  # the app raised for it, and it may have worked: the form and the calendar tell, never a second Save
        log.info("the app gave an error for Save; looking whether it worked")
    at = time.monotonic()
    # All of ``seconds``, also when the time for the whole job is up. Cut to what the clock had left, a form that was
    # still closing was read once, 0.4 s after Save, and told as "open and NOT saved" of an event Teams saved a moment later.
    closed = _closed(hands, window.hwnd, form, start.date(), seconds, place, was.stop, was)
    took = time.monotonic() - at
    log.info("after Save: the form %s after %.1f s%s", "closed" if closed else "is still open", took,
             ", %.1f s past the time for the job" % (time.monotonic() - until) if time.monotonic() > until else "")
    if not closed and pressed is None:
        # The app gave an error for the press and the form stayed as it was for all of its time: nothing says the
        # press got through. Told as not saved, with the form open for the user (a press that went through and left
        # the form open is another thing: that one is not known).
        return "unsaved", f"the app gave an error for the press of Save, and the form was still open {took:.0f} s later"
    if not closed:
        return "pressed", (f"the form was still open {took:.0f} s after Save was pressed: Teams may still be saving it, or it "
                           "shows an error or a question on the form")
    return _look(hands, window.hwnd, subject, start, was, place, until)


def _ready(hands: Any, subject: str, start: datetime, was: Before, place: Place) -> tuple[list[tuple], str]:
    """(the forms that read right and show their Save control, why there is none: "partial" a window was read only in
    part, "form" no form reads right, "save" one does and shows no Save). The form was read right a moment ago, so
    whatever is missing is looked for again, for ``READ_S``. On 24 Dec 2026 a reading that ran out of time, with no
    control in it, ended a job as "no Save button"; and in a browser the real form's fields read right and the one
    reading made right after named no Save, which ended it at once."""
    end = time.monotonic() + READ_S
    told = None
    while True:
        ready, why, seen = [], "", ""
        for w in place.windows():
            elements, whole = _controls(hands, w.hwnd, place.web, was)
            if not whole:
                why = "partial"
            form = read(elements, start.date())
            if form is None or form.judge(subject, start)[0] is not True:
                continue
            button, seen = _save_control(hands, w.hwnd, elements, place)
            if button is not None:
                ready.append((was.leftover(w.hwnd, form), w, form, button))
            elif not why:
                why = "save"
        why = "" if ready else why or "form"
        said = {"partial": "the window was read only in part", "form": "no form reads right", "save": "no Save control",
                "": ""}[why]
        if ready or time.monotonic() >= end or was.stopped:
            if not ready:
                log.info("before Save: %s%s", said, seen)
            return ready, why
        if told != (why, seen):
            told = why, seen
            log.info("before Save: %s%s; reading it again", said, seen)
        time.sleep(GAP_S)


def _kinds(items: list[Any], offscreen: Any = ()) -> str:
    """"2 button, 1 text out of view": what kinds of controls these are, for the log. Never a name."""
    kinds = Counter(f"{i.role}{'' if getattr(i, 'enabled', True) else ' off'}{' out of view' if i.n in offscreen else ''}"
                    for i in items)
    return ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items())) or "nothing"


def _save_control(hands: Any, hwnd: int, elements: list[Any], place: Place) -> tuple[Any, str]:
    """(the form's Save control or None, what there is that is named like Save: kinds, for the log). Looked for among
    the window's controls and on its page. A page lists only what has a name of its own; a control that is named by
    the text inside it shows there as that text alone, and is then pressed as the window's controls give it."""
    if not place.web:  # a browser can have a Save of its own: there the page says which one is the form's
        button = events.save_button(elements)
        if button is not None:
            return button, ""
    try:
        page = hands.page(hwnd, place.web)
    except Exception:  # noqa: BLE001
        return None, ", the page could not be read"
    if page.error or not page.items:
        return None, ", the page could not be read"
    like = [i for i in page.items if events.save_like(i.name) and i.role not in ("field", "combobox")]
    seen = f", named like Save on the page: {_kinds(like, page.offscreen)}"
    button = events.save_button(page.items, page.offscreen)
    if button is not None:
        return button, seen
    inside = [i for i in like if i.n not in page.offscreen and i.role not in ("button", "menuitem")]
    if len(inside) == 1:
        x, y, w, h = _rect(inside[0])
        cx, cy = x + w / 2, y + h / 2
        around = [e for e in _fields(hands, hwnd) if e.role in ("button", "menuitem") and getattr(e, "enabled", True)
                  and events.save_like(e.name) and _rect(e)[0] <= cx <= _rect(e)[0] + _rect(e)[2]
                  and _rect(e)[1] <= cy <= _rect(e)[1] + _rect(e)[3]]
        if len(around) == 1:
            return around[0], seen + ", pressed as the control around that text"
    return None, seen


def _closed(hands: Any, hwnd: int, form: Form, day: date, seconds: float, place: Place,
            stop: threading.Event | None = None, was: "Before | None" = None) -> bool:
    """After Save was pressed: has the form closed? A whole reading of the window without the form says so, or the window
    being gone. A reading that ran out of time does not: the page is then asked whether it still shows a form."""
    end = time.monotonic() + seconds
    while True:
        if stop is not None and stop.wait(GAP_S):
            return False  # the user's stop: Save was pressed, and how it ended is not known
        if stop is None:
            time.sleep(GAP_S)
        if not any(w.hwnd == hwnd for w in place.windows()):
            return True  # the form had a window of its own, which closed
        elements, whole = _controls(hands, hwnd, place.web, was)
        now = read(elements, day)
        if now is None or now.mark != form.mark:
            if whole:
                return True
            page = hands.page(hwnd, place.web)
            if not page.error and page.items and not cc.form_open(page):
                return True
        if time.monotonic() >= end:
            return False


def _look(hands: Any, hwnd: int, subject: str, start: datetime, was: Before, place: Place, until: float) -> tuple:
    windows = place.windows(new_only=True)
    if not windows:
        return "unseen", "no Teams window is left to look at the calendar in"
    # The window the form was in, unless it was a window of its own that is gone now.
    hwnd = hwnd if any(w.hwnd == hwnd for w in windows) else windows[0].hwnd
    day, at = start.date(), f"{start:%H:%M}"
    if was.shut:  # unless it shows by itself now that the form is gone, each way to open it would end as it did a moment ago
        end = time.monotonic() + min(SHOWS_S, max(0.0, until - time.monotonic()))
        while cc.view_of(hands.page(hwnd, place.web), events.NOW().date()) is None:
            if time.monotonic() >= end or was.stopped:
                return "unseen", was.shut
            time.sleep(GAP_S)
    # These looks only confirm the save: a view of the calendar they change is put back, found or not (``show``).
    found = cc.look(hands, hwnd, subject, day, at, fresh=True, page_only=place.web, show=False,
                    seconds=max(SPARE_S, min(LOOK_S, until - time.monotonic())))
    seen = cc.seen_text(found, subject, day)
    there = was.entries.count((day, at))
    if found.state == "found" and (not there or (found.match is not None and found.match.copies > there)):
        return "saved", seen + (f" ({there} of them was there before)" if there else "")
    if found.state == "found":
        seen += ", but that one was there before"
    elif found.facts.get("step") == "form":
        # The form that was saved is not there, and a form is: the same one, reading differently now, or another one.
        return "pressed", "Save was pressed, and a new event's form is open in the Teams window, so the calendar was not looked at"
    elif not cc.reached(found):
        if found.facts.get("out_of_time"):
            # The look had what was left of the time, and it was not enough: a look with its own time can still tell.
            return "unconfirmed", f"the form closed after Save, but there was no time left to look at the calendar ({seen})"
        # No calendar to read: every other look would end the same way (24 Dec 2026: five of them, 41 seconds). Why
        # it could not be read, and nothing else: who tells it says that Save was pressed and the form closed, once.
        return "unseen", seen
    new, unsure = _strays(hands, hwnd, subject, start, was, place, until, found)
    if len(new) == 1:
        (d, t), = new
        return "elsewhere", f"the calendar shows {subject[:60]!r} on {long_day(d)} at {t}", new[0]
    again = None
    if not new and until - time.monotonic() >= SPARE_S:
        # Its own day once more. On 24 Dec 2026 the real Teams had the new event on its day a few seconds after this
        # job had said "could not be confirmed": it was not there for the seven seconds of the first look, and there
        # once the week had been left (for today) and come back to. A look for an event that may still be on its way
        # (``fresh``): it waits for it, and turns the calendar once more, where a plain look reads once and ends.
        again = cc.look(hands, hwnd, subject, day, at, fresh=True, page_only=place.web, show=False,
                        seconds=min(AGAIN_S, until - time.monotonic()))
        log.info("its own day once more: %s", again.state)
        if again.state == "found" and (not there or (again.match is not None and again.match.copies > there)):
            return "saved", cc.seen_text(again, subject, day) + (f" ({there} of them was there before)" if there else "")
    own = [spot for spot in unsure if spot[0] == day]
    if not new and len(unsure) == 1 and own and (again or found).state == "other_time":
        return "other_time", f"the calendar shows {subject[:60]!r} on {long_day(day)} at {own[0][1]}, and none at {at}", own[0]
    if new or unsure:
        some = " and ".join(f"on {long_day(d)} at {t}" for d, t in (new or unsure)[:3])
        seen += (f"; it shows one {some}, which may be the new one or one that was there before" if not new else
                 f"; it shows new ones {some}")
    return "unconfirmed", f"the form closed after Save, but {seen}"


def _strays(hands: Any, hwnd: int, subject: str, start: datetime, was: Before, place: Place, until: float,
            first: cc.Look) -> tuple[list, list]:
    """Events of that name on the days the new one can have landed on: its own day at another time, today, and the days
    of forms that were open before. (the ones that surely were not there before, the ones it can't be told of). Its own
    day was read by the look before this (``first``); another day is looked at only while there is time, and no more
    once the calendar stops coming."""
    today = events.NOW().date()
    days = [start.date(), today, *(f.day for f in was.forms.values() if f.day)]
    new: list[tuple[date, str]] = []
    unsure: list[tuple[date, str]] = []
    looks = 0
    for day in dict.fromkeys(days):
        if day == start.date():
            got = first
        else:
            if looks >= MAX_STRAYS or until - time.monotonic() < SPARE_S:
                break
            looks += 1
            got = cc.look(hands, hwnd, subject, day, "", page_only=place.web, show=False,
                          seconds=min(STRAY_S, until - time.monotonic()))
            if not cc.reached(got):
                break
        if day == start.date() and got.state == "absent":
            # Not on its day, and the pages of its day had events of exactly that name on other days: one of them can
            # be the new one (a date that the form took another way round). On 24 Dec 2026 the real Teams in a browser
            # had one, and the answer was "could not be confirmed" with not a word of it.
            for spot in got.elsewhere:
                if spot[0] is not None and spot not in was.entries:
                    (new if was.whole and was.proves(spot[0]) else unsure).append(spot)
            continue
        if got.state not in ("found", "other_time") or got.match is None:
            continue
        page = hands.page(hwnd, place.web)
        view = cc.view_of(page, today)
        # A page that names what is out of view would have named an older event before as well. Only what was read
        # without scrolling says so: after a scroll a page can name entries it did not name before, and an event that
        # is only maybe new is never moved.
        whole = was.whole or (got.facts.get("was_in_view") is False and not got.facts.get("stops"))
        there = [e for e in cc.entries_of(page, view, subject) if e[0] == day] if view is not None else []
        there = there or [(day, got.match.time)]
        for spot in dict.fromkeys(there):
            if there.count(spot) > was.entries.count(spot) and spot != (start.date(), f"{start:%H:%M}"):
                (new if whole and was.proves(day) or day in was.looked else unsure).append(spot)
    # One that the pages of its own day had, and that the look at its day found as well, is told once.
    new = list(dict.fromkeys(new))
    unsure = [spot for spot in dict.fromkeys(unsure) if spot not in new]
    log.info("not on its day: %d new one(s)%s, %d that may be older, %d more look(s)", len(new),
             "".join(f" {d} {t}" for d, t in new), len(unsure), looks)
    return new, unsure


# --------------------------------------------------------------------------- Teams in a browser

WEB_HOSTS = ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")
SIGN_IN_HOSTS = ("login.microsoftonline.com", "login.live.com", "login.microsoft.com")
WEB_PAGES: tuple[str, ...] = ()  # tests: the address of a page of their own that stands in for Teams
# The calendar's own button for a new event, by its whole name. "Create a new event" is what Teams' calendar gave on
# 21 Dec 2026; the others are what Teams and Outlook are known to call it, or the likely translation.
NEW_EVENT = ch._words(
    "new event|new meeting|create a new event|create new event|new calendar event|schedule a meeting",
    "حدث جديد|اجتماع جديد|إنشاء حدث جديد|إنشاء حدث|جدولة اجتماع",
    "nuevo evento|nueva reunión|crear un evento nuevo|crear un nuevo evento|crear evento|programar una reunión",
    "nouvel événement|nouvelle réunion|créer un événement|créer un nouvel événement|planifier une réunion",
    "nieuwe gebeurtenis|nieuwe vergadering|nieuwe afspraak|een nieuwe gebeurtenis maken|vergadering plannen")
# Teams' launcher page (https://teams.microsoft.com/dl/launcher/launcher.html), as that page words it itself in each
# language (read from it on 24 Dec 2026, signed out).
USE_WEB_APP = ch._words("use the web app instead", "استخدام تطبيق الويب بدلاً من ذلك", "usar la aplicación web en su lugar",
                        "utiliser l'application web à la place", "de web-app gebruiken")


@dataclass
class Web:
    """What came of a new event in Teams in a browser. ``state``: saved | elsewhere | other_time | unconfirmed | unseen | unsaved (as
    ``save`` says them) | open (it reads right and has attendees: the user sends it) | wrong (it reads differently) |
    unread (no form that could be read) | left (a form that was open before is there, and was left alone) | sign_in |
    stopped | pressed (Save was pressed and a form is still open) | slow (nothing was pressed: the page answered too
    slowly for the time that was left) | not_teams (nothing was opened: the tab called Teams is another site)."""

    state: str
    seen: str = ""
    how: str = ""  # "tab": in the Teams tab that was open; "link": in a tab that Teams' own link opened
    spot: tuple | None = None  # elsewhere: (day, "HH:MM")
    lost: str = ""  # what the form's own fields did not take, for the user
    hwnd: int = 0


def _host(url: Any) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").casefold()
    except ValueError:
        return ""


def _is(host: str, hosts: tuple[str, ...]) -> bool:
    return any(host == h or host.endswith("." + h) for h in hosts)


def _kind(url: Any) -> str:
    """What a page's address says it is: "teams", "sign_in", "other", or "" when it has none that could be read."""
    text = str(url or "")
    if not text:
        return ""
    if any(text.startswith(page) for page in WEB_PAGES):
        return "teams"
    host = _host(text)
    return "teams" if _is(host, WEB_HOSTS) else "sign_in" if _is(host, SIGN_IN_HOSTS) else "other"


def _browsers() -> list[Any]:
    """The browser windows the user's settings let Voxling look at, front first."""
    return [w for w in events.browsers.WINDOWS() if str(getattr(w, "app", "")).lower() in events.browsers.WINDOW_APPS
            and cc._allowed(w)]


def teams_tabs() -> list[Any]:
    """The browser windows whose tab in front is Teams, front first."""
    return [w for w in _browsers() if events._front_calendar(w)[0] == "teams_web"]


async def web_make(subject: str, start: datetime, minutes: int, *, plain: bool, sends: bool, open_link: Callable[[], Any],
                   until: float, unsure: bool = False) -> Web:
    """A new event in Teams in a browser: in the Teams tab that is open when the event is ``plain`` (a name, a day and
    its times), else through Teams' own link (``open_link`` opens it; what it raises comes out of this). ``sends``: it has
    attendees, so it is read back and left for the user to send. ``until``: by when the user is to hear how it ended.
    ``unsure``: the browser was chosen by the title of the tab in front alone; when its address is another site, nothing
    is opened ("not_teams")."""
    return await ch._in_window(lambda hands, stop: _web(hands, stop, subject, start, minutes, plain, sends, open_link, until,
                                                        unsure))


def _web(hands: Any, stop: threading.Event, subject: str, start: datetime, minutes: int, plain: bool, sends: bool,
         open_link: Callable[[], Any], until: float, unsure: bool = False) -> Web:
    tabs = teams_tabs()
    began = time.monotonic()
    left: list[str] = []  # what the tab was left with, for the user
    if unsure and tabs:
        # Pages about Teams carry its name in their title as well. The address tells them apart; one that can't be read
        # proves nothing, and the tab is then taken for what its title says.
        page = hands.page(tabs[0].hwnd, True)
        if not page.error and page.items and _kind(page.url) in ("other", "sign_in"):
            log.info("teams in the browser: the tab in front is called Teams, and its address is another site")
            return Web("not_teams", how="")
    if plain and tabs:
        out = _in_tab(hands, stop, tabs[0], subject, start, minutes, until, left)
        if out is not None:
            log.info("teams in the browser: in its own tab: %s in %.1f s", out.state, time.monotonic() - began)
            return out
    out = _by_link(hands, stop, tabs, subject, start, sends, open_link, until)
    out.lost += "".join(left)
    log.info("teams in the browser: by its link: %s in %.1f s", out.state, time.monotonic() - began)
    return out


def _page_until(hands: Any, hwnd: int, ready: Callable[[Any], Any], seconds: float, stop: threading.Event) -> Any:
    """Read the page until ``ready`` says so: the page, or None when the time is up."""
    end = time.monotonic() + seconds
    while True:
        page = hands.page(hwnd, True)
        if not page.error and page.items and ready(page):
            return page
        if time.monotonic() >= end or stop.is_set():
            return None
        time.sleep(GAP_S)


def _in_tab(hands: Any, stop: threading.Event, window: Any, subject: str, start: datetime, minutes: int,
            until: float, left: list[str] | None = None) -> Web | None:
    """The event in the Teams tab the user has open: the calendar's own New event button, the form's own fields, Save and
    the calendar. None when it can't be done this way (no calendar, no button Voxling knows, no form that showed): Teams'
    link is used then. ``left`` gets what to tell the user of the tab then (a form that New event may have opened).

    The clock (``until``) is asked once, before New event is pressed: with too little time for the form, nothing is
    pressed. After that it is seen through: a form half filled in or a Save whose end nobody saw is worse than an answer
    that comes late, and each step has its own limit."""
    hwnd, today = window.hwnd, events.NOW().date()
    place = Place(hwnd)
    began = time.monotonic()
    try:
        hands.front(hwnd)  # a page that is covered exposes nothing to read
    except Exception:  # noqa: BLE001
        pass
    page = hands.page(hwnd, True)
    kind = _kind(page.url)
    # An address that could not be read: then only a tab that carries Teams' own title is pressed in.
    if page.error or not page.items or kind not in ("teams", "") or (not kind and not events.teams_page(window)):
        log.info("teams in the browser: the tab in front could not be read as Teams' page")
        return None
    was = _before(hands, subject, start, place)
    was.until, was.stop = until, stop
    hands = _Read(hands, True, was)  # from here on a window's fields are read the way that works for it
    if hwnd in was.forms:  # the user's own, not saved: never filled in, never saved, and no second one beside it
        return Web("left", was.forms[hwnd].judge(subject, start)[1], "tab", hwnd=hwnd)
    if cc.view_of(page, today) is None:  # its chat, or another view: the calendar first
        if cc.calendar_button(page) is None:
            log.info("teams in the browser: the tab shows no calendar and no Calendar button")
            return None
        # Every way the look has: on 24 Dec 2026 the real Teams' button took one press in a tab and nothing happened.
        page, _why = cc.show_calendar(hands, hwnd, page_only=True, today=today, stop=stop)
        if page is None:
            log.info("teams in the browser: the Calendar view did not open in the tab")
            return None
    new = ch._pick(page.items, NEW_EVENT)
    if new is None:
        log.info("teams in the browser: the calendar shows no New event button Voxling knows")
        return None
    if stop.is_set():
        return Web("stopped", how="tab", hwnd=hwnd)
    if until - time.monotonic() < TAB_S:
        took = time.monotonic() - began
        log.info("teams in the browser: reading the tab took %.1f s, and %.1f s were left: New event was not pressed",
                 took, until - time.monotonic())
        return Web("slow", f"reading Teams' page in the tab took {took:.0f} s", "tab", hwnd=hwnd)
    if hands.press(new) is False:
        log.info("teams in the browser: the calendar shows no New event button Voxling can press")
        return None
    end = time.monotonic() + NEW_FORM_S
    while True:
        form = read(_controls(hands, hwnd, True, was)[0], start.date())
        if form is not None and form.titles and (form.days or form.starts):
            break
        if time.monotonic() >= end or stop.is_set():
            log.info("teams in the browser: New event was pressed, and no form that can be read showed")
            if left is not None:
                left.append(" Voxling pressed New event in the Teams tab first, and no form it can read showed there: a "
                            "blank form may be open in that tab. Tell the user to close it.")
            return None
        time.sleep(GAP_S)
    log.info("teams in the browser: the calendar's own form opened: %s", form.logged(subject))
    setter = ch._Window(hands, hwnd, {"day": start.date().isoformat(), "title": subject, "at": f"{start:%H:%M}"}, True,
                        stop=stop, seconds=SET_S)
    lost, why, took = "", "", [time.monotonic()]
    try:
        _fill_at_once(hands, hwnd, subject, start, stop)
        took.append(time.monotonic())
        form = read(_controls(hands, hwnd, True, was)[0], start.date())
        if not stop.is_set() and (form is None or form.judge(subject, start)[0] is not True):
            _fill_title(hands, hwnd, setter, subject)  # what did not take, one field at a time
            _set_start(hands, hwnd, setter, start)
        took.append(time.monotonic())
        if not stop.is_set():
            lost = _set_end(hands, hwnd, setter, start, minutes)
    except ch.Stuck as exc:
        why = f"; {exc}"
    took.append(time.monotonic())
    if stop.is_set():  # the user's stop: the form stays as far as it got, and Save is never pressed
        return Web("stopped", how="tab", hwnd=hwnd)
    form = read(_controls(hands, hwnd, True, was)[0], start.date())
    right, seen = form.judge(subject, start) if form is not None else (None, "the form can't be read any more")
    log.info("teams in the browser: the form was filled in: %s, in %s s (at once, one field at a time, its end), it reads: %s",
             "yes" if right is True else "no", ", ".join(f"{b - a:.1f}" for a, b in zip(took, took[1:])),
             form.logged(subject) if form is not None else "nothing")
    if right is not True:
        return Web("wrong" if right is False else "unread", seen + why, "tab", lost=lost, hwnd=hwnd)
    return _as_web(_save(hands, subject, start, WEB_SAVE_S, was, place), "tab", lost, hwnd)


def _fill_at_once(hands: Any, hwnd: int, subject: str, start: datetime, stop: threading.Event | None = None) -> None:
    """The day, the start time and the name, one after the other with nothing read in between. A page reads a day or a
    time when its field is left, and filling in the next field leaves it: so the name comes last, and no field is left
    in a step of its own (each such step took 1.5 s in a browser out of sight). What did not take is put right
    afterwards, one field at a time."""
    from .google_calendar import clock_ways

    try:
        fields = _fields(hands, hwnd)
        form, known = read(fields, start.date()), ch._form_fields(fields)
        if form is None:
            return
        filled, midnight = False, datetime.min.time()
        if form.kind == "field" and form.day_control is not None and form.day is not None and form.day != start.date():
            text = ch._like(str(form.day_control.value or ""), datetime.combine(form.day, midnight),
                            datetime.combine(start.date(), midnight), True)
            if text:
                hands.fill(form.day_control, text)
                filled = True
        clock = known.get("start time")
        if stop is not None and stop.is_set():
            return
        if clock is not None and form.start and form.start_right(f"{start:%H:%M}") is not True:
            value = str(clock.value or "")
            was = datetime.combine(start.date(), datetime.strptime(form.start, "%H:%M").time())
            text = next(filter(None, [ch._like(value, was, start, False), *clock_ways(value, start)]), "")
            if text:
                hands.fill(clock, text)
                filled = True
        title = known.get("title")
        if title is None or (stop is not None and stop.is_set()):
            return
        if " ".join(str(title.value or "").split()) != " ".join(subject.split()):
            hands.fill(title, subject)
        elif filled:
            hands.leave(title)
    except ch.Stuck:
        raise
    except Exception as exc:  # noqa: BLE001 - the careful steps after this one say what is wrong
        log.info("teams in the browser: filling the form in at once stopped (%s)", type(exc).__name__)


def _fill_title(hands: Any, hwnd: int, setter: Any, subject: str) -> None:
    item = ch._form_fields(_fields(hands, hwnd)).get("title")
    if item is None:
        raise ch.Stuck("the form shows no title field Voxling can fill in")
    if " ".join(str(item.value or "").split()) == " ".join(subject.split()):
        return
    hands.fill(item, subject)
    if not setter._holds("title", subject):
        raise ch.Stuck("the form did not take the title")


def _set_start(hands: Any, hwnd: int, setter: Any, start: datetime) -> None:
    """The day and the start time in a form that opened empty, with its own controls, until it reads so. The day as
    ``calendar_change`` puts it (typed in its field, or picked in the small month); the time written the way the field
    shows its own, also "7:00 م". Raises ``ch.Stuck``."""
    for _ in range(3):
        fields = _fields(hands, hwnd)
        form = read(fields, start.date())
        if form is None:
            raise ch.Stuck("the form can't be read any more")
        if form.day_right(start.date()) is not True:
            setter.set_day(start.date())
            continue
        if form.start_right(f"{start:%H:%M}") is True:
            return
        if not _set_clock(hands, setter, fields, "start time", form.start, start):
            raise ch.Stuck("the form did not take the start time")
    raise ch.Stuck("the form did not keep the day and the start time")


def _set_clock(hands: Any, setter: Any, fields: list[Any], key: str, shown: str, moment: datetime) -> bool:
    """Write ``moment``'s time in a field that shows ``shown`` (HH:MM) now, the way the field writes it, and read it
    back."""
    from .google_calendar import clock_ways

    clock = ch._form_fields(fields).get(key)
    if clock is None or not shown:
        return False
    value = str(clock.value or "")
    was = datetime.combine(moment.date(), datetime.strptime(shown, "%H:%M").time())
    for text in dict.fromkeys(filter(None, [ch._like(value, was, moment, False), *clock_ways(value, moment)])):
        hands.fill(clock, text)
        setter._leave(fields, clock)
        if setter._holds(key, text):
            return True
    return False


def _set_end(hands: Any, hwnd: int, setter: Any, start: datetime, minutes: int) -> str:
    """The event's end, when the form's own length is another one: "" when it reads as asked, else what to tell the
    user. Its name, day and start are what make it the right event; its length is told when it could not be set."""
    end = start + timedelta(minutes=minutes)
    fields = _fields(hands, hwnd)
    form = read(fields, start.date())
    shown = form.ends[0] if form is not None and len(set(form.ends)) == 1 else ""
    if shown == f"{end:%H:%M}" and end.date() == start.date():
        return ""
    if end.date() == start.date() and _set_clock(hands, setter, fields, "end time", shown, end):
        return ""
    return (f" Its end could not be set to {end:%H:%M} in the form, so it ends when Teams says"
            + (f" ({shown})." if shown else "."))


def _by_link(hands: Any, stop: threading.Event, tabs: list[Any], subject: str, start: datetime, sends: bool,
             open_link: Callable[[], Any], until: float) -> Web:
    """The event through the web app's own address of Teams' "new meeting" link, in a tab that it opens: the filled form is
    waited for, read back, saved and looked up. Teams' launcher page is left through its own button for the web app."""
    # Every Teams window is read before: a form of the user's in a second one is theirs, and never the new form.
    was = Before()
    for n, tab in enumerate(tabs[:3]):
        one = _before(hands, subject, start, Place(tab.hwnd))
        was.forms.update(one.forms)
        if not n:
            was.entries, was.first, was.last, was.whole, was.hidden = one.entries, one.first, one.last, one.whole, one.hidden
    was.until, was.stop = until, stop
    if stop.is_set():
        return Web("stopped", how="link")
    if until - WEB_SAVE_S - SPARE_S - time.monotonic() < LINK_S:
        # No time for Teams' page to load: a tab that is opened and then left, half loaded, helps nobody.
        log.info("teams in the browser: %.1f s were left, too little for Teams' link: it was not opened", until - time.monotonic())
        return Web("slow", "there was no time left for Teams' page to load in a new tab", "link")
    # A browser window that stays as it was is not where the link opened: its page, which can be a long one, is not read.
    ours, titles = {t.hwnd for t in tabs}, {w.hwnd: getattr(w, "title", "") for w in _browsers()}
    open_link()  # raises what ``web`` raises for a browser that has to be asked about, or that did not open: nothing is open then
    began = time.monotonic()
    end = min(began + LOAD_S, until - WEB_SAVE_S - SPARE_S)
    target, pressed, sign_in, any_page = None, False, False, False
    while target is None:
        if stop.is_set():
            return Web("stopped", how="link")
        every = _browsers()
        near = [w for w in every if w.hwnd in ours or titles.get(w.hwnd) != getattr(w, "title", "")]
        if not any_page and time.monotonic() - began >= WIDE_S:
            near = every
        asks, teams = False, False  # what this round's pages are: the last round that saw one of them says how it ended
        for w in near[:3]:
            page = hands.page(w.hwnd, True)
            if page.error or not page.items:
                continue
            kind = _kind(page.url)
            if kind == "sign_in":
                asks = any_page = True
                continue
            if kind == "other":
                continue
            if not kind and events._front_calendar(w)[0] != "teams_web" and ch._pick(page.items, USE_WEB_APP) is None:
                continue  # a page without an address that does not say it is Teams
            any_page = teams = True
            button = None if pressed else ch._pick(page.items, USE_WEB_APP)
            if button is not None:
                pressed = hands.press(button) is not False
                log.info("teams in the browser: Teams' launcher page showed; its button for the web app was %s",
                         "pressed" if pressed else "not pressed")
                break
            form = read(_controls(hands, w.hwnd, True, was)[0], start.date())
            if form is not None and (form.days or form.starts or form.title_right(subject)) and not was.leftover(w.hwnd, form):
                target = w
                break
        # Teams' link goes through Microsoft's sign-in address on its way, signed in or not: a sign-in page that was
        # read once and left is no "asks you to sign in". Only what the pages are now counts.
        if asks or teams:
            sign_in = asks and not teams and target is None
        if target is None:
            now = time.monotonic()
            if now >= end or (not any_page and now - began >= NO_PAGE_S):
                break
            time.sleep(GAP_S)
    if target is None:
        return Web("sign_in", how="link") if sign_in else \
            Web("unread", "Teams' new meeting form did not show in a browser window Voxling can read" if any_page else
                "no browser window that Voxling can read shows Teams", "link")
    place = Place(target.hwnd)
    right, seen, *left = _check(hands, subject, start, max(GAP_S, end - time.monotonic()), was, place)
    if left:
        return Web("left", seen, "link", hwnd=target.hwnd)
    if stop.is_set():
        return Web("stopped", how="link", hwnd=target.hwnd)
    if right is not True:
        return Web("wrong" if right is False else "unread", seen, "link", hwnd=target.hwnd)
    if sends:
        return Web("open", seen, "link", hwnd=target.hwnd)
    return _as_web(_save(hands, subject, start, WEB_SAVE_S, was, place), "link", "", target.hwnd)


def _as_web(got: tuple, how: str, lost: str, hwnd: int) -> Web:
    state, seen, *spot = got
    return Web(state, seen, how, spot[0] if spot else None, lost, hwnd)
