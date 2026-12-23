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
* **After Save the calendar decides** (``save``): the event is looked for on its day. When it is not there, the days it
  can have landed on are looked at. Only an event that was surely not there before is told as the new one, so an older
  event of the same name is never moved.

The log gets the day and time that were read, and structure: never a title, a name or another event.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from . import calendar_change as ch
from . import calendar_check as cc
from . import events
from .when import _WEEKDAYS, long_day, normalize

log = logging.getLogger("voxling.skills.event_form")

GAP_S = 0.4  # between two reads while the form opens or closes
STEADY_S = 1.5  # a form that reads the same for so long has finished loading
SET_S = 12.0  # putting the day and the time right
STRAY_S = 7.0  # looking at one more day for an event that is not on its own
MAX_STRAYS = 3  # days looked at then

_SHORT_WEEKDAYS = {w: i for i, words in enumerate((
    "mon lun ma", "tue tues mar di", "wed mie mer wo", "thu thur thurs jue jeu do", "fri vie ven vr", "sat sab sam za",
    "sun dom dim zo")) for w in words.split()}
# What a control with the day and the times may say beside them: "Wed 12/23/2026 from 6:00 PM to 6:30 PM", "Edit date and time".
_BESIDE = (r"to|from|at|and|until|date|time|edit|change|start|starts|end|ends|when|a|de|desde|hasta|y|las?|el|fecha|hora|editar|"
           r"du|au|et|le|date et heure|heure|modifier|van|tot|en|om|datum|tijd|bewerken|uur|h|"
           r"من|الي|حتي|و|في|التاريخ|الوقت|والوقت|تعديل|تحرير|الساعه")


# --------------------------------------------------------------------------- reading


def days_meant(text: str, near: date) -> frozenset[date]:
    """The days a control's text can mean: one; two for "1/2/2027" without its weekday; none when it names no day or
    several."""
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
    return " ".join(f"{getattr(e, 'name', '') or ''} {getattr(e, 'value', '') or ''}".split())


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
    clocks = cc.clocks_of(text)
    rest = cc._cut(cc._WEEKDAY, cc.dates_of(text, near)[1])[0]
    rest = cc._cut(_BESIDE, cc._cut(cc._PART, re.sub(r"\d+", " ", rest))[0])[0]
    if re.sub(r"[\W_]+", "", rest):
        return frozenset(), []
    return days_meant(text, near), clocks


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
        return (f"title {title}, day {self.day or ('two' if self.days else 'unread')}, start "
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


# --------------------------------------------------------------------------- what was there before


@dataclass
class Before:
    """What Teams showed before the new form was opened."""

    forms: dict[int, Form] = field(default_factory=dict)  # open event forms by window
    entries: list[tuple[date, str]] = field(default_factory=list)  # (day, start) of the events with exactly that name
    first: date | None = None  # the days whose events were read
    last: date | None = None
    whole: bool = False  # events out of view were listed too

    def leftover(self, hwnd: int, form: Form) -> bool:
        """The very form that was open there before."""
        old = self.forms.get(hwnd)
        return old is not None and old.mark == form.mark

    def knows(self, day: date) -> bool:
        return self.first is not None and self.last is not None and self.first <= day <= self.last


def before(subject: str, start: datetime) -> Before:
    """The event forms that are open in Teams, and the events called ``subject`` on the days its calendar shows. One
    read of each window: nothing is pressed or scrolled."""
    out = Before()
    windows = events.new_teams_windows()
    if not windows:
        return out
    hands = ch.HANDS()
    try:
        for w in windows:
            try:
                form = read(hands.fields(w.hwnd), start.date())
                if form is not None and (form.days or form.starts):
                    out.forms[w.hwnd] = form
                page = hands.page(w.hwnd)
                view = cc.view_of(page, events.NOW().date()) if not page.error else None
                if view is None or view.first is None or view.unit not in ("day", "week", "work week") or page.cut:
                    continue
                named = cc.entries_of(page, view, subject)
                if out.first is None and all(day is not None for day, _at in named):
                    out.first, out.last = view.first, view.last
                    out.entries = [(day, at) for day, at in named if day is not None]
                    out.whole = any(i.n in page.offscreen and cc.is_entry(i) for i in page.items)
            except Exception as exc:  # noqa: BLE001 - a window that went away, or does not answer
                log.info("a Teams window could not be read before (%s)", type(exc).__name__)
    finally:
        _close(hands)
    log.info("before the form: %d open form(s)%s, %d event(s) of that name on %s", len(out.forms),
             "".join(f" [{f.logged(subject)}]" for f in out.forms.values()), len(out.entries),
             f"{out.first} to {out.last}" if out.first else "no day that was read")
    return out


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


# --------------------------------------------------------------------------- the new form


def check(subject: str, start: datetime, seconds: float, was: Before | None = None) -> tuple:
    """Wait for the new form, read it, and put a wrong day or start time right in it: (right, seen) as ``Form.judge``
    says it. A third value "before": the only form there is one that was open before."""
    was = was or Before()
    deadline = time.monotonic() + seconds
    hands = ch.HANDS()
    steady, since, told = None, 0.0, None
    try:
        while True:
            now = time.monotonic()
            new = old = None
            for w in events._teams_windows():
                form = read(_fields(hands, w.hwnd), start.date())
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
            if loaded or now >= deadline:
                break
            time.sleep(GAP_S)
        if new is None:
            return (False, old, "before") if old else (None, "")
        return _put_right(hands, new[0].hwnd, subject, start, *new[1:])
    finally:
        _close(hands)


def _put_right(hands: Any, hwnd: int, subject: str, start: datetime, form: Form, right: bool | None, seen: str) -> tuple:
    """The new form's day and start time, set in its own controls and read back."""
    if form.title_right(subject) is not True or (form.days and form.day is None) or (form.starts and not form.start):
        return right, seen  # not surely the new form, or two forms at once
    plan = {"day": start.date().isoformat(), "title": subject, "at": f"{start:%H:%M}"}
    why = ""
    try:
        ch._Window(hands, hwnd, plan, seconds=SET_S).set_start(start)
    except ch.Stuck as exc:
        why = f"; {exc}"
    form = read(_fields(hands, hwnd), start.date()) or form
    right, seen = form.judge(subject, start)
    log.info("the form was put right: %s, it reads: %s", "yes" if right is True else "no", form.logged(subject))
    return right, seen + ("" if right is True else why)


# --------------------------------------------------------------------------- saving


def save(subject: str, start: datetime, seconds: float, was: Before | None = None) -> tuple:
    """Press the Save button of the Teams form that reads right, then look for the event the way a person would:
    ("saved", seen) only when the calendar shows it; ("unsaved", why) when the form could not be saved (it is still
    open); ("elsewhere", seen, (day, start)) when the calendar shows the new event, surely this one, at another day or
    time; ("unconfirmed", seen) when the form closed but the event was not found, with what was looked at."""
    was = was or Before()
    hands = ch.HANDS()
    try:
        ready = []
        for w in events._teams_windows():
            elements = _fields(hands, w.hwnd)
            form = read(elements, start.date())
            if form is None or form.judge(subject, start)[0] is not True:
                continue
            button = events.save_button(elements)
            if button is not None:
                ready.append((was.leftover(w.hwnd, form), w, form, button))
        if not ready:
            return "unsaved", "the Teams form shows no Save button Voxling can press"
        _old, window, form, button = min(ready, key=lambda r: r[0])  # the new one before one that was open already
        pressed = hands.press(button)
        if pressed is False:
            return "unsaved", "pressing Save did not work"
        if pressed is None:  # the app raised for it, and it may have worked: the form and the calendar tell, never a second Save
            log.info("the app gave an error for Save; looking whether it worked")
        deadline = time.monotonic() + seconds
        while True:
            time.sleep(GAP_S)
            now = read(_fields(hands, window.hwnd), start.date())  # another window can keep a form of its own
            if now is None or now.mark != form.mark:
                break
            if time.monotonic() >= deadline:
                return "unsaved", "the form is still open after pressing Save"
        return _look(hands, window.hwnd, subject, start, was)
    finally:
        _close(hands)


def _look(hands: Any, hwnd: int, subject: str, start: datetime, was: Before) -> tuple:
    windows = events.new_teams_windows()
    if not windows:
        return "unconfirmed", "the form closed after Save, but no Teams window is left to look at the calendar in"
    # The window the form was in, unless it was a window of its own that is gone now.
    hwnd = hwnd if any(w.hwnd == hwnd for w in windows) else windows[0].hwnd
    day, at = start.date(), f"{start:%H:%M}"
    found = cc.look(hands, hwnd, subject, day, at, fresh=True)
    seen = cc.seen_text(found, subject, day)
    there = was.entries.count((day, at))
    if found.state == "found" and (not there or (found.match is not None and found.match.copies > there)):
        return "saved", seen + (f" ({there} of them was there before)" if there else "")
    if found.state == "found":
        seen += ", but that one was there before"
    elif found.why and "form is open" in found.why:
        return "unconfirmed", f"the form closed after Save, but {seen}"
    new, unsure = _strays(hands, hwnd, subject, start, was)
    if len(new) == 1:
        (d, t), = new
        return "elsewhere", f"the calendar shows {subject[:60]!r} on {long_day(d)} at {t}", new[0]
    if new or unsure:
        some = " and ".join(f"on {long_day(d)} at {t}" for d, t in (new or unsure)[:3])
        seen += (f"; it shows one {some}, which may be the new one or one that was there before" if not new else
                 f"; it shows new ones {some}")
    return "unconfirmed", f"the form closed after Save, but {seen}"


def _strays(hands: Any, hwnd: int, subject: str, start: datetime, was: Before) -> tuple[list, list]:
    """Events of that name on the days the new one can have landed on: its own day at another time, today, and the days
    of forms that were open before. (the ones that surely were not there before, the ones it can't be told of)."""
    today = events.NOW().date()
    days = [start.date(), today, *(f.day for f in was.forms.values() if f.day)]
    new: list[tuple[date, str]] = []
    unsure: list[tuple[date, str]] = []
    for day in list(dict.fromkeys(days))[:MAX_STRAYS]:
        got = cc.look(hands, hwnd, subject, day, "", seconds=STRAY_S)
        if got.state != "found" or got.match is None:
            continue
        # A page that names what is out of view would have named an older event before as well.
        whole = was.whole or (got.facts.get("was_in_view") is False and not got.facts.get("stops"))
        page = hands.page(hwnd)
        view = cc.view_of(page, today)
        there = [e for e in cc.entries_of(page, view, subject) if e[0] == day] if view is not None else []
        there = there or [(day, got.match.time)]
        for spot in dict.fromkeys(there):
            if there.count(spot) > was.entries.count(spot) and spot != (start.date(), f"{start:%H:%M}"):
                (new if whole and was.knows(day) else unsure).append(spot)
    log.info("not on its day: %d new one(s)%s, %d that may be older", len(new),
             "".join(f" {d} {t}" for d, t in new), len(unsure))
    return new, unsure
