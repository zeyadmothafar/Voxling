"""office.calendar_check: is an event on the calendar? One read-only step that looks the way a person would.

On 22 Dec 2026 an event saved in Teams for 22:00 was "not confirmed", and "go to the calendar and verify" answered
"it isn't showing up there", while it was there: the calendar opens on the working day and the event sat below the
visible hours. A snapshot of a window (``UIAElements.snapshot``) lists only what is in view, so it could not tell
"not there" from "further down", and nothing went to the calendar, to the day or to the hour.

``look`` does, with the controls the window exposes (UI Automation), never the user's pointer or a key:

1. opens the Calendar view with the app's own Calendar button when another view is showing: by the button's own action,
   and when the window stays as it was, by a click sent to that window alone (the real Teams' button took the press and
   did nothing, 24 Dec 2026);
2. goes to the event's day with the calendar's "Go to next/previous day (week, month)" buttons, whose names say
   which day they lead to ("Go to next day December 22, 2026"): that is also how it knows which day is showing;
3. reads every entry of the page, in view or not (``UIAElements.page_items``), and looks for the title, the day and
   the start time; when it isn't among them, scrolls the day from top to bottom, for a page that only makes the
   entries it shows; and when the view folds events of that day away ("+2 more" among its hours), goes to the Day
   view, which lays them side by side, before it says "not there";
4. brings the entry it found into view (the entry's ScrollItem pattern).

It answers found, at another time, not there (only after the whole day was read) or unknown, with why. The only
controls it ever presses are the Calendar button, next / previous and the Day view, each matched on its whole name,
so an event called "Next week planning" is never one of them; an entry is only ever scrolled into view. A click is
only ever sent to the Calendar button, to next / previous and to the calendar's own views (the button named for the
view that shows, and Day in its list). While a new event's form is open it presses nothing.

The same page is behind Teams, Teams on the web, the new Outlook and Outlook on the web. Google Calendar is left as it
was (the user is happy with it), and classic Outlook draws its calendar itself, without these controls.

The log gets structure only (the view, counts, the step that gave up): never a title or a name from the calendar.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from voxling.core.text import N_, fmt

from . import events
from .base import SAFE, FunctionSkill, SkillContext, SkillResult, register
from .when import _MONTHS, _WEEKDAYS, WhenError, long_day, normalize, parse_when

log = logging.getLogger("voxling.skills.calendar_check")

NAME = "office.calendar_check"
LOOK_S = 16.0  # the whole look, at most
OPEN_S = 4.0  # the Calendar view showing its days once the window has changed for its button
WAY_S = 1.5  # one way of pressing the Calendar button: the window changes within this when it worked
KEEP_S = 30.0  # a look that has just ended is not made again for so long: its answer is given
MOVE_S = 2.5  # the calendar showing the day after its buttons were pressed
SETTLE_S = 1.2  # entries load a moment after the day: how long to wait for one before scrolling through the day
FRESH_S = 5.0  # the same for an event saved a moment ago: half of it, a turn away and back, then the other half
RELOAD_S = 1.5  # that turn: the calendar showing other days after one press
MAX_STEPS = 62  # presses of next / previous (two months a day at a time)
READ_GAP_S = 0.25  # between two reads while something loads, and after a scroll

NO_EVENT = N_("Which event should Voxling look for, and on which day?")
NOT_SHOWN = N_("Voxling could not show that day on the calendar.")
NOT_READ = N_("Voxling could not read that calendar.")
NOT_ALLOWED = N_("Settings > Apps does not let Voxling look at that calendar.")

# --------------------------------------------------------------------------- dates, times and titles in names

_MONTH_WORDS = {**{k: v for k, v in _MONTHS.items()},
                "sept": 9, "ene": 1, "abr": 4, "ago": 8, "dic": 12, "janv": 1, "fevr": 2, "avr": 4, "juil": 7,
                "mrt": 3, "okt": 10}
_M = "|".join(sorted((re.escape(k) for k in _MONTH_WORDS), key=len, reverse=True))
_Y = r"(?:\s*,?\s*(?:de |del )?(\d{4})(?!\d))?"
_DATES = (
    (rf"(?<!\w)({_M})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*-\s*(\d{{1,2}})(?![\d:]))?(?![\d:]){_Y}", "mdey"),
    (rf"(?<![\w:])(\d{{1,2}})(?:er|\.)?(?:\s*-\s*(\d{{1,2}})\.?)?,?\s+(?:de |van )?({_M})(?!\w)\.?{_Y}", "demy"),
    (r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", "ymd"),
    (r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", "dmy"),
)


def dates_of(text: str, near: date) -> tuple[list[date], str]:
    """(the days a name gives, first to last, and the name without them), in the five languages. A day without a
    year is the one nearest to ``near``; 22/12/2026 and 12/22/2026 are both read, a doubtful 3/4/2026 as the nearer."""
    rest = normalize(text)
    out: list[date] = []

    def add(y: str | None, m: int, d: int) -> None:
        found = []
        for year in ([int(y)] if y else [near.year - 1, near.year, near.year + 1]):
            try:
                found.append(date(year, m, d))
            except ValueError:
                pass
        if found:
            out.append(min(found, key=lambda x: abs((x - near).days)))

    for pattern, order in _DATES:
        def one(m: re.Match, order: str = order) -> str:
            g = dict(zip(order, m.groups()))
            if order == "dmy":
                a, b = int(g["d"]), int(g["m"])
                ways = []
                for mm, dd in {(b, a), (a, b)}:
                    try:
                        ways.append(date(int(g["y"]), mm, dd))
                    except ValueError:
                        pass
                if ways:
                    out.append(min(ways, key=lambda x: abs((x - near).days)))
                return " "
            month = int(g["m"]) if g["m"].isdigit() else _MONTH_WORDS[g["m"]]
            add(g["y"], month, int(g["d"]))
            if g.get("e"):
                add(g["y"], month, int(g["e"]))
            return " "

        rest = re.sub(pattern, one, rest)
    return sorted(set(out)), " ".join(rest.split())


_PART = r"(?:am|pm|صباحا|مساءا|مساء|ص|م)"
_CLOCK = re.compile(rf"(?<![\w:/.-])(\d{{1,2}})(?::(\d{{2}})(?::\d{{2}})?|\s*h\s*(\d{{2}})?|(?=\s*{_PART}(?!\w)))"
                    rf"\s*({_PART})?(?![\w:])")


def clocks_of(text: str) -> list[str]:
    """Every clock time in a name (its dates removed first) as HH:MM; "10:00 - 11:30 PM" gives both the PM."""
    rest = dates_of(text, date(2000, 1, 1))[1]
    found = [(m, int(m[1]), int(m[2] or m[3] or 0), m[4] or "") for m in _CLOCK.finditer(rest)]
    out: list[str] = []
    for i, (m, h, mins, part) in enumerate(found):
        if h > 23 or mins > 59:
            continue
        if not part and 1 <= h <= 12 and i + 1 < len(found) and found[i + 1][3]:
            between = rest[m.end():found[i + 1][0].start()].strip()
            if between in ("-", "to", "a", "tot", "الي", "until"):
                part = found[i + 1][3]  # "10:00 - 11:30 pm": one part of the day for both
                if h % 12 > found[i + 1][1] % 12:  # "11:00 - 1:00 pm": the start is before noon
                    part = "am" if part in ("pm", "م", "مساء", "مساءا") else "pm"
        if part and 1 <= h <= 12:
            h = h % 12 + (12 if part in ("pm", "م", "مساء", "مساءا") else 0)
        out.append(f"{h:02}:{mins:02}")
    return out


def _flat(text: str) -> str:
    return normalize(text)


# What may stand right beside the title in an entry's name without being part of a longer title.
_JOINERS = r"(?:from|at|de|des|desde|a las|a|van|om|من|في|الساعه)"


def title_in(name: str, title: str) -> str:
    """"exact": the name holds the title as a whole ("Event icon, dummy event, 10:00 PM to ..."); "longer": inside
    a longer title ("dummy event planning"); "" when it is not there."""
    text, want = _flat(name), _flat(title)
    if not want:
        return ""
    best = ""
    for m in re.finditer(re.escape(want), text):
        before, after = text[:m.start()], text[m.end():]
        left = not before.strip() or before.rstrip()[-1] in ",;:|-–([\"'،" or bool(re.search(r"(?<!\w)icon $", before))
        right = not after.strip() or after.lstrip()[0] in ",;:|-–)]\"'،"
        if not right and after[0] == " ":  # "dummy event 10:00 PM to ...", but not "dummy event 2"
            told = re.sub(rf"^{_JOINERS}\s+", "", after.strip())
            right = bool(_CLOCK.match(told)) or any(re.match(p, told) for p, _order in _DATES)
        if left and right:
            return "exact"
        best = "longer"
    return best


# --------------------------------------------------------------------------- the calendar's own controls

_NEXT = r"next|siguiente|proxim[oa]|suivante?|prochaine?|volgende?|التالي|التاليه|القادم|القادمه|المقبل|المقبله"
_PREV = r"previous|anterior|precedente?|vorige?|السابق|السابقه|الماضي|الماضيه"
_UNITS = (  # the smallest first: a side panel's "next month" is not the day view's button
    ("day", r"day|dia|jour|journee|dag|يوم|اليوم"),
    ("work week", r"work ?week|semana laboral|semaine de travail|semaine ouvree|werkweek|اسبوع العمل|اسبوع عمل"),
    ("week", r"week|semana|semaine|اسبوع|الاسبوع"),
    ("month", r"month|mes|mois|maand|شهر|الشهر"))
_FILL = (r"go|to|the|navigate|move|show|ir|al|a|el|la|los|aller|acceder|passer|au|le|ga|naar|de|het|del|du|"
         r"الانتقال|انتقال|انتقل|اذهب|الي|starting|of")
_WEEKDAY = "|".join(sorted((re.escape(k) for k in _WEEKDAYS), key=len, reverse=True)) + \
    r"|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|lun|mar|mie|jue|vie|sab|dom|mer|jeu|ven|sam|dim|ma|di|wo|do|vr|za|zo"
# The app's Calendar button (Teams' and Outlook's left bar), by its whole name; Teams gives it its app id.
_CALENDAR = frozenset({"calendar", "calendario", "calendrier", "agenda", "kalender", "التقويم", "تقويم"})
_CALENDAR_ID = "ef56c0de-36fc-4ef8-b417-3d82ba9d073c"
_DAY_VIEW = frozenset({"day", "day view", "dia", "vista de dia", "jour", "vue jour", "dag", "dagweergave", "يوم",
                       "عرض اليوم"})
_FORM_TITLE = re.compile(r"title|subject|عنوان|titre|t[ií]tulo|titel|onderwerp|objet|asunto|الموضوع", re.I)
_FORM_START = re.compile(r"start|begin|البدء|البداية|début|debut|inicio", re.I)
_FORM_BUTTONS = frozenset({*events.SAVE_NAMES, "send", "ارسال", "enviar", "envoyer", "verzenden"})
# "+3 more": a month's day that hides some of its entries.
_MORE = re.compile(r"^\+?\s*\d+\s+(?:more|mas|autres?|meer|اخري|المزيد)\b|^(?:و|\+)\s*\d+\s*(?:المزيد|اخري)")


def _cut(pattern: str, text: str) -> tuple[str, bool]:
    out, n = re.subn(rf"(?<!\w)(?:{pattern})(?!\w)", " ", text)
    return out, bool(n)


@dataclass
class View:
    """Which days the calendar shows, and its buttons to other days. ``first`` None: it could not be told."""

    unit: str = ""  # day | work week | week | month | ""
    first: date | None = None
    last: date | None = None
    next: Any = None
    prev: Any = None

    def covers(self, day: date) -> bool:
        return self.first is not None and self.last is not None and self.first <= day <= self.last


def _nav(item: Any, near: date) -> tuple[str, str, list[date]] | None:
    """("next" / "prev", unit, dates) of a button whose whole name says that and nothing else, else None."""
    if item.role not in ("button", "link") or not item.enabled or len(item.name) > 120:
        return None
    days, rest = dates_of(item.name, near)
    rest, forward = _cut(_NEXT, rest)
    back = False
    if not forward:
        rest, back = _cut(_PREV, rest)
    if not forward and not back:
        return None
    unit = ""
    for name, words in _UNITS:
        rest, hit = _cut(words, rest)
        if hit:
            unit = name
            break
    rest = _cut(_FILL, _cut(_WEEKDAY, rest)[0])[0]
    if re.sub(r"[\W_]+", "", rest) or not (unit or days):
        return None
    return ("next" if forward else "prev"), unit, days


def _month_start(d: date, months: int) -> date:
    n = d.year * 12 + d.month - 1 + months
    return date(n // 12, n % 12 + 1, 1)


def only_dates(item: Any, near: date) -> list[date]:
    """The days of a name that is a date and nothing else ("Tuesday, December 22, 2026"), else []."""
    if item.role in ("field", "combobox") or len(item.name) > 80:
        return []
    days, rest = dates_of(item.name, near)
    return days if days and not re.sub(r"[\W_]+", "", _cut(_WEEKDAY, rest)[0]) else []


def view_of(page: Any, near: date) -> View | None:
    """The calendar view a page shows, or None when it shows no calendar (no next / previous day buttons)."""
    ranks = {name: i for i, (name, _w) in enumerate(_UNITS)}
    found: dict[str, dict[str, tuple[Any, list[date]]]] = {}
    for item in page.items:
        nav = _nav(item, near)
        if nav is not None:
            way, unit, days = nav
            known = found.setdefault(unit, {}).get(way)
            if known is None or (days and not known[1]):
                found[unit][way] = (item, days)
    if not found:
        return None
    unit = min(found, key=lambda u: ranks.get(u, 9))
    ways = found[unit]
    (nxt, n_days), (prv, p_days) = ways.get("next", (None, [])), ways.get("prev", (None, []))
    after, before = (n_days[0] if n_days else None), (p_days[0] if p_days else None)
    if not unit and after and before:
        gap = (after - before).days
        unit = "day" if gap == 2 else "week" if gap == 14 else "month" if gap > 27 else ""
    view = View(unit, next=nxt, prev=prv)
    if after or before:
        if unit == "month":
            view.first = _month_start(after, -1) if after else _month_start(before, 1)
            view.last = _month_start(view.first, 1) - timedelta(days=1)
        elif unit:
            length = 1 if unit == "day" else 7
            view.first = after - timedelta(days=length) if after else before + timedelta(days=length)
            days_shown = length if unit != "work week" else (n_days[-1] - n_days[0]).days + 1 if len(n_days) > 1 else 5
            view.last = view.first + timedelta(days=days_shown - 1)
        return view
    # Buttons without a date: the dates written on the calendar itself (its heading, its columns).
    shown = sorted({d for i in page.items if i.n not in page.offscreen for d in only_dates(i, near)})
    if shown and ((unit == "day" and len(shown) == 1)
                  or (unit in ("week", "work week") and 1 < len(shown) <= 7 and (shown[-1] - shown[0]).days < 7)):
        view.first, view.last = shown[0], shown[-1]
    return view


def calendar_buttons(page: Any) -> list[tuple[Any, str]]:
    """The app's own Calendar button, the likeliest first, with how it was known: ("id": Teams' app id, "name": its
    whole name, the leftmost one first). More than one: the first may be one that does nothing (24 Dec 2026)."""
    by_id, by_name = [], []
    for i in page.items:
        if i.role not in ("button", "tab", "link", "menuitem", "radio", "row") or not i.enabled:
            continue
        if _CALENDAR_ID in i.automation_id.casefold():
            by_id.append(i)
            continue
        name = re.sub(r"\s*\((?:ctrl|alt)[^)]*\)$", "", _flat(i.name))
        if name in _CALENDAR and i.n not in page.offscreen:
            by_name.append(i)
    by_id.sort(key=lambda i: i.n in page.offscreen)  # one that is in view before one that is not
    by_name.sort(key=lambda i: i.screen_rect[0])
    return [(i, "id") for i in by_id] + [(i, "name") for i in by_name]


def calendar_button(page: Any) -> Any:
    """The app's own Calendar button (Teams' by its app id, else by its whole name, the leftmost one), or None."""
    found = calendar_buttons(page)
    return found[0][0] if found else None


def _shape(page: Any) -> Counter:
    """What a page shows, to tell whether a press changed it. Kept in memory for one look."""
    return Counter((i.role, i.name) for i in page.items)


def _changed(was: Counter, now: Counter) -> bool:
    apart = sum((was - now).values()) + sum((now - was).values())
    return apart > max(3, (sum(was.values()) + sum(now.values())) // 40)


def day_view_button(page: Any) -> Any:
    found = [i for i in page.items if i.role in ("button", "tab", "radio", "menuitem") and i.enabled
             and i.n not in page.offscreen and _flat(i.name) in _DAY_VIEW]
    return found[0] if len(found) == 1 else None


def view_switch(page: Any, unit: str) -> Any:
    """The calendar's own control that is named for the view that shows ("Week"), which opens its list of views. None
    when there is none, or more than one."""
    words = dict(_UNITS).get(unit)
    if not words:
        return None
    found = [i for i in page.items if i.role in ("button", "combobox", "menuitem", "tab") and i.enabled
             and i.n not in page.offscreen and re.fullmatch(words, _flat(i.name))]
    return found[0] if len(found) == 1 else None


def form_open(page: Any) -> bool:
    """A new event's form is on the page: leaving it could lose what the user typed. Its title field with its start (a
    field, or the quick form's one button) and its Save or Send, or with a start day and a start time field. On 24 Dec
    2026 the real Teams' form, read right field by field, had no button a page calls Save: so a menu item counts, and
    the bare text of a control that has no name of its own."""
    fields = [i for i in page.items if i.role in ("field", "combobox")]
    if not any(_FORM_TITLE.search(i.name) for i in fields):
        return False
    starts = sum(1 for i in fields if _FORM_START.search(i.name))
    quick = any(i.role == "button" and dates_of(i.name, date(2000, 1, 1))[0] and len(clocks_of(i.name)) == 2
                and not is_entry(i) for i in page.items)
    named = any(i.role in ("button", "menuitem", "text") and events.plain_name(i.name) in _FORM_BUTTONS for i in page.items)
    return starts >= 2 or (named and (starts >= 1 or quick))


def page_kinds(page: Any, near: date) -> dict[str, int]:
    """Counts of what a page has that a calendar would have, for the log when none could be told: buttons that say next
    or previous, how many of those ``view_of`` takes, names that are a date and nothing else, fields."""
    like = [i for i in page.items if i.role in ("button", "link")
            and (_cut(_NEXT, dates_of(i.name, near)[1])[1] or _cut(_PREV, dates_of(i.name, near)[1])[1])]
    return {"nav_like": len(like), "nav": sum(1 for i in like if _nav(i, near) is not None),
            "date_names": sum(1 for i in page.items if only_dates(i, near)),
            "typed": sum(1 for i in page.items if i.role in ("field", "combobox"))}


# --------------------------------------------------------------------------- the entry


@dataclass
class Match:
    kind: str  # found | other_time | no_time | longer | day_unsure
    item: Any
    time: str = ""  # HH:MM the entry starts at
    copies: int = 1  # how many separate entries match


def is_entry(item: Any) -> bool:
    """An event of the calendar (its name gives a clock time and more), not an hour of the day's scale."""
    if item.role in ("field", "combobox"):
        return False
    if not clocks_of(item.name):
        return False
    rest = _cut(_WEEKDAY, dates_of(item.name, date(2000, 1, 1))[1])[0]
    return bool(re.sub(r"[\W\d_]", "", re.sub(rf"(?<![^\W\d_])(?:{_PART}|to|h)(?!\w)", "", rest)))


def _column_day(item: Any, page: Any, near: date) -> date | None:
    """The day of the column an entry is in: the date heading above it."""
    x, y, w, _h = item.screen_rect
    mid = x + w / 2
    days = {d[0] for i in page.items if i is not item and i.n not in page.offscreen
            for d in [only_dates(i, near)] if len(d) == 1
            and i.screen_rect[0] <= mid < i.screen_rect[0] + i.screen_rect[2]}
    return next(iter(days)) if len(days) == 1 else None


def find_entry(page: Any, view: View, title: str, day: date, at: str) -> Match | None:
    """The best match on the page for ``title`` on ``day`` starting ``at`` (HH:MM, "" = any time)."""
    rank = {"found": 0, "day_unsure": 1, "other_time": 2, "no_time": 3, "longer": 4}
    matches: list[Match] = []
    for item in page.items:
        if item.role in ("field", "combobox", "document", "window"):
            continue  # a form's field, or the page itself, holding the title is not the calendar's entry
        how = title_in(item.name, title)
        if not how:
            continue
        rest = _flat(item.name).replace(_flat(title), " ", 1)  # a time in the title ("4pm sync") is not the entry's
        clocks = clocks_of(rest)
        days = dates_of(rest, day)[0]
        if days:
            if not days[0] <= day <= days[-1]:
                continue
        elif not (view.first == view.last == day):
            column = _column_day(item, page, day)
            if column is not None and column != day:
                continue
            if column is None:
                if clocks and (not at or clocks[0] == at) and how == "exact":
                    matches.append(Match("day_unsure", item, clocks[0]))
                continue
        if not clocks:
            if item.role in ("button", "row", "link"):  # not the entry's own text inside it
                matches.append(Match("longer" if how == "longer" else "no_time", item))
        elif at and clocks[0] != at:
            if how == "exact":
                matches.append(Match("other_time", item, clocks[0]))
        else:
            matches.append(Match("found" if how == "exact" else "longer", item, clocks[0]))
    if not matches:
        return None
    best = min(matches, key=lambda m: rank[m.kind])
    spots: list[tuple] = []
    for m in matches:
        r = m.item.screen_rect
        if m.kind == best.kind and m.time == best.time and not any(_overlap(r, s) for s in spots):
            spots.append(r)
    best.copies = max(1, len(spots))
    return best


def entries_of(page: Any, view: View, title: str) -> list[tuple[date | None, str]]:
    """(day, HH:MM) of every event on the page with exactly that title, each once; the day None where it can't be told."""
    named = [i for i in page.items if i.role not in ("field", "combobox", "document", "window")
             and title_in(i.name, title) == "exact"]
    # The entries themselves, not a text that lists the day's events in one line.
    named = [i for i in named if i.role in ("button", "row", "link", "checkbox", "cell")] or named
    found: list[tuple[date | None, str, tuple]] = []
    for item in named:
        rest = _flat(item.name).replace(_flat(title), " ", 1)
        clocks = clocks_of(rest)
        if not clocks or view.first is None:
            continue
        days = dates_of(rest, view.first)[0]
        day = days[0] if days else view.first if view.first == view.last else _column_day(item, page, view.first)
        r = item.screen_rect
        if not any(d == day and at == clocks[0] and _overlap(r, spot) for d, at, spot in found):
            found.append((day, clocks[0], r))
    return [(d, at) for d, at, _r in found]


def _overlap(a: tuple, b: tuple) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


# --------------------------------------------------------------------------- an event at its place


@dataclass(frozen=True)
class Spot:
    """An event in view just before Delete was pressed for it, and the calendar around it: enough to tell afterwards that it
    is gone from its place while everything else is as it was. Names stay in memory, for one look."""

    title: str
    unit: str  # the view and the days it shows
    first: date
    last: date
    rect: tuple  # where the event was
    others: Counter  # the names of the other events
    hidden: int  # how many events the view says it does not show ("+2 more")
    at: tuple[float, float] | None  # how far the calendar is scrolled, None when it does not scroll


def _hours(page: Any) -> Any:
    """What scrolls the hours of a day: the largest area of the page that scrolls, None when nothing does."""
    areas = [a for a in page.scrollers if a.role != "document"] or list(page.scrollers)
    return max(areas, key=lambda a: a.screen_rect[2] * a.screen_rect[3]) if areas else None


def _hour_mark(item: Any) -> bool:
    """A line of the hour scale: one time and nothing else ("7 PM")."""
    if item.role in ("field", "combobox", "button") or len(item.name) > 12 or len(clocks_of(item.name)) != 1:
        return False
    return not re.sub(r"[\W\d_]", "", re.sub(rf"(?<![^\W\d_])(?:{_PART}|h)(?!\w)", "", _flat(item.name)))


def folds(page: Any, day: date, timed: bool) -> dict[str, int]:
    """What on a page says that events are hidden ("+2 more"), in counts. ``all``: every such name. ``in_events``: inside
    an event's own box (its people, say). ``off_grid``: left or right of what scrolls the hours (a side panel, the app's
    own bar). ``above``: over the hours, where the events that last all day are, or a toolbar. ``other_day``: under
    another day's heading. ``on_day``: the ones that can hide an event of ``day``; with ``timed``, an event that has a
    time of day, which is never behind one over the hours. Where the page does not tell where something is, it counts
    for the day: the real Teams had such a name in every week it showed (23 and 24 Dec 2026), and a look that found
    nothing could then never say "not there"."""
    out = {"all": 0, "in_events": 0, "off_grid": 0, "above": 0, "other_day": 0, "on_day": 0}
    more = [i for i in page.items if _MORE.match(_flat(i.name))]
    out["all"] = len(more)
    if not more:
        return out
    boxes = [i.screen_rect for i in page.items if is_entry(i) and len(clocks_of(i.name)) > 1]
    area = _hours(page)
    marks = [i.screen_rect[1] for i in page.items if i.n not in page.offscreen and _hour_mark(i)]
    top = area.screen_rect[1] if area is not None else None
    if marks:  # what scrolls can hold the all-day row too: the hour scale says where the hours begin
        top = max(top, min(marks) - 12) if top is not None else min(marks) - 12
    for item in more:
        x, y, w, h = item.screen_rect
        if w <= 0 or h <= 0:
            out["on_day"] += 1  # where it is can't be told
            continue
        mid_x, mid_y = x + w / 2, y + h / 2
        if any(b[0] <= mid_x < b[0] + b[2] and b[1] <= mid_y < b[1] + b[3] for b in boxes):
            out["in_events"] += 1
        elif area is not None and not area.screen_rect[0] <= mid_x < area.screen_rect[0] + area.screen_rect[2]:
            out["off_grid"] += 1
        elif timed and top is not None and mid_y < top:
            out["above"] += 1
        else:
            column = _column_day(item, page, day)
            out["other_day" if column is not None and column != day else "on_day"] += 1
    return out


def _around(page: Any, title: str, skip: frozenset[int] = frozenset()) -> tuple[Counter, int]:
    """(the other events of the page, how many it hides). An event has a start and an end in its name; a line with one time
    is the hour scale or "now"."""
    others = Counter(i.name for i in page.items if i.n not in skip and is_entry(i) and len(clocks_of(i.name)) > 1
                     and not title_in(i.name, title))
    hidden = sum(int(re.search(r"\d+", _flat(i.name))[0]) for i in page.items if _MORE.match(_flat(i.name)))
    return others, hidden


def spot(reader: Any, page: Any, today: date, title: str, day: date, entry: Any, card: list[Any]) -> Spot | None:
    """``entry`` at its place, or None when the page can't prove anything later: the event is out of view, the days are not
    known, a month hides events, there is no other event to tell a calendar that is loading from one that is empty, or how
    far it is scrolled can't be read. ``card``: what belongs to the event's own card and not to the calendar."""
    view = view_of(page, today)
    if page.error or page.cut or entry.n in page.offscreen or view is None or not view.covers(day) or view.unit in ("", "month"):
        return None
    others, hidden = _around(page, title, frozenset(i.n for i in card))
    area = _hours(page)
    at = reader.scroll(area) if area is not None else None
    if not others or area is not None and at is None:
        return None
    return Spot(title, view.unit, view.first, view.last, tuple(entry.screen_rect), others, hidden, at)


# --------------------------------------------------------------------------- looking


@dataclass
class Look:
    """The answer. ``state``: found, other_time, absent (the whole day was read), unknown (``why`` says), or shown (the
    day was only to be shown, and is)."""

    state: str
    why: str = ""  # for "unknown": what stopped it, for the model
    match: Match | None = None
    in_view: bool = False
    entries: int = 0  # events read on the way
    facts: dict[str, Any] = field(default_factory=dict)  # structure for the log
    names: frozenset[str] = field(default_factory=frozenset, repr=False)  # of those events: in memory, for one job


def _post_click(hwnd: int, x: int, y: int) -> str:
    """A left click at screen ``(x, y)`` sent to window ``hwnd`` alone, as window messages: the pointer stays where it
    is, and no other window gets it. A web page makes real mouse events of these, as of a click by hand. It goes to the
    window that takes the mouse there: the innermost Chromium window under the point (an app that shows a web view
    has one inside its own window), else ``hwnd`` itself. "inner" or "window": where it went; "": it was not sent."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes as W

    u = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    u.IsWindow.argtypes = u.IsIconic.argtypes = u.IsWindowVisible.argtypes = [W.HWND]
    u.GetWindowRect.argtypes = u.GetClientRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    u.GetParent.argtypes, u.GetParent.restype = [W.HWND], W.HWND
    u.EnumChildWindows.argtypes = [W.HWND, proc, W.LPARAM]
    u.ScreenToClient.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]

    def holds(h: int) -> bool:
        r = W.RECT()
        return bool(u.GetWindowRect(h, ctypes.byref(r))) and r.left <= x < r.right and r.top <= y < r.bottom

    def depth(h: int) -> int:
        n = 0
        while h and int(h) != int(hwnd) and n < 16:
            h, n = u.GetParent(h), n + 1
        return n

    if not u.IsWindow(hwnd) or u.IsIconic(hwnd) or not holds(hwnd):
        return ""
    inner: list[int] = []

    def visit(h: int, _lparam: int) -> bool:
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, name, 64)
        if name.value.startswith("Chrome_WidgetWin_") and u.IsWindowVisible(h) and holds(h):
            inner.append(int(h))
        return True

    u.EnumChildWindows(hwnd, proc(visit), 0)
    target = max(inner, key=depth) if inner else int(hwnd)
    point, area = W.POINT(int(x), int(y)), W.RECT()
    if not u.ScreenToClient(target, ctypes.byref(point)) or not u.GetClientRect(target, ctypes.byref(area)) \
            or not (0 <= point.x < area.right and 0 <= point.y < area.bottom):
        return ""
    at = (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)
    sent = [u.PostMessageW(target, 0x0200, 0, at)]  # the mouse moves there,
    time.sleep(0.03)
    sent.append(u.PostMessageW(target, 0x0201, 0x0001, at))  # its left button goes down,
    time.sleep(0.06)
    sent.append(u.PostMessageW(target, 0x0202, 0, at))  # and up
    return ("inner" if inner else "window") if all(sent) else ""


class WindowReader:
    """The window through UI Automation: read, press, scroll. Tests replace it."""

    def __init__(self) -> None:
        from voxling.win.uia import UIAElements

        self.uia = UIAElements()
        self.last_via = self.last_to = ""

    def page(self, hwnd: int, page_only: bool = False) -> Any:
        return self.uia.page_items(hwnd, page_only=page_only)

    def press(self, item: Any) -> bool | None:
        """True: pressed. False: refused before anything happened. None: the app had the press and raised an error, so it
        may have worked (23 Dec 2026: an event was gone, and the press "failed"): only the page can tell."""
        got = self.uia.act(item, "invoke")
        self.last_via = str(getattr(got, "via", "") or "")  # which way it was pressed (a kind), for the log
        return True if got.ok else None if getattr(got, "sent", False) else False

    def click(self, hwnd: int, item: Any) -> bool:
        """A left click in the middle of ``item``, sent to its window alone (``_post_click``): for a control whose own
        action does nothing. Only while the control is still where it was read (``UIAElements.is_current``), so the
        click can land on nothing else. False: it was not sent."""
        self.last_to = ""
        x, y, w, h = item.screen_rect
        if w <= 0 or h <= 0 or not self.uia.is_current(item):
            return False
        self.last_to = _post_click(int(hwnd), int(x + w // 2), int(y + h // 2))
        return bool(self.last_to)

    def fields(self, hwnd: int) -> list[Any]:
        """The window's controls as UI Automation numbers them, with what each field holds: only what is in view, and
        cut when the window is too big to read in time (``uia.last_stats``)."""
        return list(self.uia.snapshot(None, hwnd, limit=400).elements)

    def value(self, item: Any) -> str | None:
        """What one field holds, asked of that control alone (``page`` gives names only). None: it could not be read."""
        return self.uia.full_text(item, 400)

    def show(self, item: Any) -> bool:
        return bool(self.uia.act(item, "scroll").ok)

    def scroll(self, area: Any, percent: float | None = None) -> tuple[float, float] | None:
        return self.uia.scroll_percent(area, percent)

    def front(self, hwnd: int) -> bool:
        from voxling.win.shell import WindowsShell

        return bool(WindowsShell(warm_index=False).activate(hwnd))

    def close(self) -> None:
        self.uia.close()


READER: Callable[[], Any] = WindowReader
# The way that opened the Calendar view ("calendar") or moved it to another day ("move") last, when it was not the
# control's own action, by where the calendar is (True: a page in a browser). It comes first the next time, while
# Voxling runs: the press that does nothing costs ``WAY_S`` each time.
_WORKED: dict[tuple[bool, str], str] = {}


class _Stopped(Exception):
    pass


class _Looker:
    def __init__(self, reader: Any, hwnd: int, title: str, day: date, at: str, *, page_only: bool, seconds: float,
                 fresh: bool, today: date, stop: threading.Event | None, was: Spot | None = None,
                 show_only: bool = False) -> None:
        self.r, self.hwnd, self.title, self.day, self.at = reader, hwnd, title, day, at
        self.page_only, self.fresh, self.today, self.show_only = page_only, fresh, today, show_only
        self.stop, self.was = stop, was
        self.end = time.monotonic() + seconds
        self.facts: dict[str, Any] = {"step": "read", "reads": 0, "moves": 0}
        self.entries: set[tuple[str, str]] = set()
        self.page: Any = None
        self.view: View | None = None
        self.pressed_day_view = False
        self.reloaded = False
        self.fold: dict[str, int] = {}  # ``folds`` of the pages that were looked through, the most of each
        self.move_ways = self.ways("move")

    # -- small steps

    def left(self) -> float:
        return self.end - time.monotonic()

    def wait(self, seconds: float) -> None:
        if self.stop is not None and self.stop.wait(seconds):
            raise _Stopped
        if self.stop is None:
            time.sleep(seconds)

    def read(self) -> bool:
        began = time.monotonic()
        self.page = self.r.page(self.hwnd, self.page_only)
        self.view = view_of(self.page, self.today)
        f = self.facts
        f["reads"] += 1
        f["read_s"] = round(f.get("read_s", 0.0) + time.monotonic() - began, 1)  # a slow window shows here
        f["items"], f["out_of_view"] = len(self.page.items), len(self.page.offscreen)
        f["view"] = (self.view.unit or "?") if self.view else "none"
        f["dated"] = bool(self.view and self.view.first)
        f["cut"] = self.page.cut
        ok = not self.page.error and bool(self.page.items)  # a page that is redrawing can come back empty
        if not ok:
            f["unread"] = f.get("unread", 0) + 1
        return ok

    def until(self, ready: Callable[[], bool], seconds: float) -> bool:
        end = min(self.end, time.monotonic() + seconds)
        while True:
            if self.read() and ready():
                return True
            if time.monotonic() >= end:
                return False
            self.wait(READ_GAP_S)

    def match(self) -> Match | None:
        self.entries.update((i.name, "") for i in self.page.items if is_entry(i))
        if self.view is None:
            return None
        for kind, count in folds(self.page, self.day, bool(self.at)).items():
            self.fold[kind] = max(self.fold.get(kind, 0), count)
        return find_entry(self.page, self.view, self.title, self.day, self.at)

    def hides(self) -> bool:
        """Can an event of the day be one that this view does not show? A month hides them; so does a "+2 more" that
        is on that day (``folds``)."""
        f = self.facts
        if self.fold.get("all"):
            f["more"] = " ".join(f"{k} {v}" for k, v in self.fold.items() if v)
        return (self.view is not None and self.view.unit == "month") or self.fold.get("on_day", 0) > 0

    def out(self, state: str, why: str = "", match: Match | None = None, in_view: bool = False) -> Look:
        self.facts["entries"] = len(self.entries)
        return Look(state, why, match, in_view, len(self.entries), self.facts, frozenset(n for n, _ in self.entries))

    def ways(self, what: str) -> list[str]:
        """How a control of the calendar can be pressed here, the way that worked last first: "press" (its own action),
        "click" (a click sent to the window, where the reader can)."""
        out = ["press"] + (["click"] if callable(getattr(self.r, "click", None)) else [])
        first = _WORKED.get((self.page_only, what))
        if first in out:
            out.remove(first)
            out.insert(0, first)
        return out

    def hit(self, item: Any, way: str) -> bool | None:
        """One press of the Calendar button or of next / previous, the way asked. As ``WindowReader.press`` answers."""
        if way != "click":
            return self.r.press(item)
        sent = bool(self.r.click(self.hwnd, item))
        self.facts["click_to"] = str(getattr(self.r, "last_to", "") or "?") if sent else "not sent"
        return True if sent else False

    def either(self, item: Any, done: Callable[[], bool], seconds: float) -> str:
        """A control of the calendar's views, pressed its own way and then, where that changed nothing, clicked (a
        button that opens a list takes the press of UI Automation in a real browser and opens nothing). The way that
        did it, "" when neither did."""
        for way in self.ways("view"):
            if self.left() < 0.5:
                break
            if self.hit(item, way) is not False and self.until(done, seconds):
                self.worked("view", way)
                return way
        return ""

    def worked(self, what: str, way: str) -> None:
        if way == "press":
            _WORKED.pop((self.page_only, what), None)
        else:
            _WORKED[(self.page_only, what)] = way

    def steady(self) -> None:
        """Until two readings in a row show the same, ``WAY_S`` at most. Right after Save the window is still drawing: on
        24 Dec 2026 the real Teams' form was closing while its Calendar button was pressed, and that was taken for the
        button's doing ("its Calendar view opened"), with the window on its chat all along."""
        end = time.monotonic() + min(WAY_S, OPEN_S)
        while self.view is None and time.monotonic() < end and self.left() > 1.0:
            was = _shape(self.page)
            self.wait(READ_GAP_S)
            if not self.read() or not _changed(was, _shape(self.page)):
                return

    # -- the look

    def run(self) -> Look:
        f = self.facts
        if not self.until(lambda: not (self.fresh and form_open(self.page)), 3.0) and self.page.error:
            return self.out("unknown", "the calendar's window could not be read")
        if form_open(self.page):
            f["step"] = "form"
            return self.out("unknown", "a new event's form is open there, and leaving it could lose what is in it")
        if self.view is None:
            if self.form_in_controls():
                f["step"] = "form"
                return self.out("unknown", "a new event's form is open there, and leaving it could lose what is in it")
            f["step"] = "open"
            why = self.open_calendar()
            if why:
                return self.out("unknown", why)
        moved = self.go_to_day()
        if moved:
            return self.out("unknown", moved)
        if self.show_only:
            f["step"] = "done"
            return self.out("shown", in_view=True)
        best, unread = None, ""
        for again in (False, True):
            f["step"] = "entry"
            # In a view of several days the wait ends as soon as some of the day is folded away: what is waited for
            # may be behind the fold, and no waiting shows it. After Delete the wait stays: an app can take the event
            # off the page at once and put it back when its server says no.
            best = self.settled_match(FRESH_S / 2 if self.fresh else SETTLE_S, unfolded=again)
            found = best is not None and best.kind == "found"
            if not again and best is None and self.left_its_place():
                f["step"] = "place"
                return self.out("absent")
            if not found and not again and self.folded():
                # Some of that day's events are folded away in this view: the Day view lays them side by side. There
                # first, before any more of the look's time goes into a view that cannot show the event; and "not
                # there" is never said of a view that hides events of the day.
                moved = self.unfold()
                if moved:
                    return self.out("unknown", moved)
                if self.view is not None and self.view.unit == "day":
                    continue
            if self.fresh and not found:  # once in a look (``reload``), in whichever view
                lost = self.reload()
                if lost:
                    return self.out("unknown", lost)
                f["step"] = "entry"
                best = self.settled_match(FRESH_S / 2)
            unread = ""
            if best is None or best.kind != "found":
                unread, seen = self.scan()
                if seen is not None and (best is None or seen.kind == "found"):
                    best = seen
            if best is not None and best.kind == "found":
                return self.show(best)
            if again or best is not None or unread or not self.folded():
                break
            moved = self.unfold()  # a fold that only showed further down the day
            if moved:
                return self.out("unknown", moved)
            if self.view is None or self.view.unit != "day":
                break
        return self.not_found(best, unread)

    def folded(self) -> bool:
        """A view of several days that folds some of the asked day's events away."""
        return self.view is not None and self.view.unit not in ("day", "month") and self.hides()

    def unfold(self) -> str:
        """To the Day view, on the day asked about. "" also when there is no way to that view (the view is as it was
        then); else why the day could not be reached in it."""
        unit = self.view.unit if self.view is not None else ""
        if self.pressed_day_view:
            return ""
        self.facts["folded"] = unit
        if not self.day_view():
            return ""
        self.fold = {}
        return self.go_to_day()

    def reload(self) -> str:
        """One step away from the days that show, and back. A calendar that drew them before the event was saved may
        not draw the event until it draws them again: on 24 Dec 2026 the real Teams did not show a new event on its
        day for the seven seconds of the look after Save, and showed it once the week had been left and come back to.
        "" when it is back on the day (or was not turned at all), else why it is not."""
        view, f = self.view, self.facts
        if self.reloaded or view is None or view.first is None or self.left() < 2 * MOVE_S:
            return ""
        button = view.next if view.next is not None else view.prev
        if button is None:
            return ""
        self.reloaded = True
        was = view.first
        if self.hit(button, self.move_ways[0]) is False:
            return ""
        f["moves"] += 1
        f["reloads"] = 1
        self.until(lambda: self.view is not None and self.view.first not in (None, was), RELOAD_S)
        return self.go_to_day()

    def form_in_controls(self) -> bool:
        """A form that the page's names do not show (24 Dec 2026: the Calendar button was pressed with the form of a new
        event open, which the page did not name as one): before that button is pressed, the window's controls are
        asked as well, where the reader can read them."""
        fields = getattr(self.r, "fields", None)
        if fields is None:
            return False
        from . import event_form

        try:
            form = event_form.read(list(fields(self.hwnd)), self.today)
        except Exception:  # noqa: BLE001 - a window that went away: the page was read, and says what it shows
            return False
        found = form is not None and bool(form.titles) and bool(form.days or form.starts)
        self.facts["form_in_controls"] = found
        return found

    def open_calendar(self) -> str:
        """The Calendar view from whatever view the app shows, with its own Calendar button: "" when a calendar shows,
        else why not, in one sentence. A way of pressing is only believed when the window changed: on 24 Dec 2026 the
        button was pressed five times, the window stayed as it was, and each time five seconds were waited for a
        calendar. The real Teams' button takes the press of UI Automation and does nothing, in its app and in a browser
        (the first two checks against it), as Gmail's attach button does. So each way gets ``WAY_S`` to change the
        window: the button's own action, on a second button too when the window has two that can be it, then a click
        sent to the window. A window that changed is given ``OPEN_S`` to show its days, and nothing more is pressed
        in it. "Opened" is only ever said of a reading that shows a calendar."""
        f = self.facts
        f["calendar_button"] = bool(calendar_buttons(self.page))
        if not f["calendar_button"]:
            return "its Calendar view is not showing, and Voxling found no Calendar button to open it"
        if self.fresh:
            self.steady()
            if self.view is not None:
                return ""
        tried: list[str] = []
        done: list[str] = []  # the ways that went through to the app
        changed = False
        for way in self.ways("calendar"):
            for index in (0, 1):
                found = calendar_buttons(self.page)  # as the window has them now: what was read before may be gone
                if index >= len(found) or self.left() < 1.0 or changed:
                    break
                button, how = found[index]
                was = _shape(self.page)
                f.update(calendar_tries=len(tried) + 1, calendar_by=how, calendar_role=button.role,
                         calendar_in_view=button.n not in self.page.offscreen)
                got = self.hit(button, way)
                if way == "press":
                    f["calendar_press"] = {True: "ok", None: "raised", False: "refused"}[got]
                    f["press_via"] = str(getattr(self.r, "last_via", "") or "?")
                if got is False:
                    tried.append(f"{way}:refused")
                    continue
                done.append(way)
                if self.until(lambda: self.view is not None or _changed(was, _shape(self.page)), min(WAY_S, OPEN_S)) \
                        and self.view is None:
                    self.until(lambda: self.view is not None, OPEN_S)
                if self.view is not None:
                    f.update(calendar_ways="+".join([*tried, f"{way}:view"]), calendar_way=way)
                    self.worked("calendar", way)
                    return ""
                changed = _changed(was, _shape(self.page))
                tried.append(f"{way}:{'changed' if changed else 'same'}")
        f.update(calendar_ways="+".join(tried), changed_after_press=changed)
        f.update(page_kinds(self.page, self.today))  # what the page has instead of a calendar Voxling knows
        if not done:
            return "its Calendar view could not be opened: the Calendar button could not be pressed"
        how = " and ".join(dict.fromkeys("pressed" if way == "press" else "clicked" for way in done))
        if not changed:
            return f"its Calendar view did not open: its Calendar button was {how}, and the window stayed as it was"
        return (f"its Calendar view did not open: the window changed after its Calendar button was {how}, but it shows no "
                "calendar that Voxling can read")

    def left_its_place(self) -> bool:
        """The very view of the event before Delete was pressed (``Spot``) still shows, with every other event in it, and the
        event is not at its place or anywhere on its day, twice in a row: it is gone, and nothing has to be scrolled. A view
        that hides some events ("+1 more" on another day) could never prove it otherwise (23 Dec 2026). Whatever changed,
        is still loading or can't be read is no proof."""
        f = self.facts
        if self.was is None or f["moves"] or self.pressed_day_view or "calendar_button" in f:
            return False
        if not self._as_it_was():
            return False
        self.wait(READ_GAP_S)
        return self.read() and self.match() is None and self._as_it_was()

    def _as_it_was(self) -> bool:
        was, page, view = self.was, self.page, self.view
        if page.error or page.cut or view is None or (view.unit, view.first, view.last) != (was.unit, was.first, was.last) \
                or form_open(page):
            return False
        if any(title_in(i.name, was.title) and _overlap(i.screen_rect, was.rect) for i in page.items):
            return False
        others, hidden = _around(page, was.title)
        if was.others - others or sum(others.values()) + hidden != sum(was.others.values()) + was.hidden:
            return False  # not all of it is there (again), or there is one too many: the event may be a hidden one now
        area = _hours(page)
        now = self.r.scroll(area) if area is not None else None
        if now is None or was.at is None:
            return area is None and was.at is None
        return abs(now[0] - was.at[0]) <= 1.0 and abs(now[1] - was.at[1]) <= 1.0

    def go_to_day(self) -> str:
        """To the event's day with the calendar's own buttons; "" when it shows, else why not."""
        f = self.facts
        f["step"] = "day"
        while True:
            view = self.view
            if view is None:
                return "the calendar went away while Voxling was looking"
            if view.covers(self.day):
                if view.unit == "month" and self.day_view():
                    continue
                return ""
            if view.first is None:
                # Its day can't be told; an entry that names its own day still counts.
                best = self.settled_match()
                return "" if best is not None and best.kind == "found" else \
                    "the day the calendar shows could not be told"
            if view.unit == "work week" and view.first <= self.day < view.first + timedelta(days=7):
                if self.day_view():
                    continue
                return f"the calendar shows the work week, which leaves out {long_day(self.day).split()[0]}"
            steps = self.steps(view)
            button = view.next if steps > 0 else view.prev
            if button is None or abs(steps) + f["moves"] > MAX_STEPS:
                f["steps_away"] = steps
                return f"{long_day(self.day)} is too far from the day the calendar shows"
            pressed, refused = 0, False
            way = self.move_ways[min(f.get("moves_lost", 0), len(self.move_ways) - 1)]
            for _ in range(min(abs(steps), 10)):
                if self.left() < 0.5:
                    break
                if self.hit(button, way) is False:
                    refused = True
                    break  # the page drew its buttons anew: read it and go on
                pressed += 1
                f["moves"] += 1
                self.wait(0.05)
            if refused and not pressed:
                # Nothing was pressed: the calendar was drawn anew since it was read (behind a form that just closed,
                # say), and the button read then is not there any more. Nothing can change by waiting: read the page
                # again and press the button it has now. Seen in a real browser right after Save, where the look
                # ended "did not go to that day" although the calendar was fine.
                f["moves_refused"] = f.get("moves_refused", 0) + 1
                if f["moves_refused"] > 3 or self.left() < 0.5:
                    return f"the calendar's button to another day took no press, so it did not go to {long_day(self.day)}"
                self.wait(READ_GAP_S)
                self.until(lambda: self.view is not None, 1.0)
                continue
            was, before = view.first, f["moves"] - pressed
            if not self.until(lambda: self.view is not None and self.view.first not in (None, was), MOVE_S):
                # A press on a button that was drawn anew can also raise an error and do nothing: the press counted, and
                # the calendar stayed. Once more, with the button the page has now, and the other way of pressing it
                # where there is one (a button that takes the press and does nothing); the day it shows then decides.
                f["moves_lost"] = f.get("moves_lost", 0) + 1
                if f["moves_lost"] > 1 or self.left() < 0.5:
                    return f"the calendar did not go to {long_day(self.day)}"
                continue
            if way != "press" or (self.page_only, "move") in _WORKED:
                f["moves_way"] = way
                self.worked("move", way)
            if pressed > 1:  # the last presses may still be on their way
                self.until(lambda: self.view is not None and self.view.first is not None
                           and abs(self.steps(self.view)) <= abs(steps) - (f["moves"] - before), 0.6)
            if self.left() < 0.5:
                return f"the calendar did not get to {long_day(self.day)} in time"

    def steps(self, view: View) -> int:
        assert view.first is not None
        if view.unit == "month":
            return (self.day.year - view.first.year) * 12 + self.day.month - view.first.month
        return (self.day - view.first).days // (1 if view.unit == "day" else 7)

    def day_view(self) -> bool:
        """The Day view, once, when the view showing leaves out the day or some of its entries. A month without a Day
        button may be the small month picker beside another view (Outlook's side panel): the Calendar button then.
        Where the views are in a list that the control named for the view showing opens ("Week"), that is opened and
        Day is pressed in it; a list without Day is shut again."""
        if self.pressed_day_view:
            return False
        self.pressed_day_view = True
        f = self.facts
        month = self.view is not None and self.view.unit == "month"
        button = day_view_button(self.page)
        f["day_view"] = "button" if button is not None else "none"
        switch = view_switch(self.page, self.view.unit) if button is None and self.view is not None else None
        if switch is not None and self.left() < 1.0 + MOVE_S:
            f["day_view"] = "list, no time for it"  # never opened and left open
            switch = None
        if switch is not None:
            was = _shape(self.page)
            way = self.either(switch, lambda: day_view_button(self.page) is not None, 1.0)
            f["day_view"] = "list" if way else "list without Day"
            button = day_view_button(self.page) if way else None
            if not way and _changed(was, _shape(self.page)):  # something opened, and Day is not in it: shut again
                again = view_switch(self.page, self.view.unit) if self.view is not None else None
                if again is not None:
                    self.hit(again, self.ways("view")[-1])
                    self.until(lambda: not _changed(was, _shape(self.page)), 0.6)
        if button is not None:
            shown = bool(self.either(button, lambda: self.view is not None and self.view.unit == "day", MOVE_S))
            if not shown:
                f["day_view"] += ", no Day view"
            return shown
        button = calendar_button(self.page) if month else None
        return button is not None and self.r.press(button) is not False and self.until(
            lambda: self.view is not None and self.view.unit != "month", 1.5)

    def settled_match(self, seconds: float = 0.0, unfolded: bool = True) -> Match | None:
        """The entry, waiting a moment for the day's entries to load. ``unfolded`` False: nor any longer than until
        the view folds some of the day away."""
        found: list[Match | None] = [None]

        def ready() -> bool:
            found[0] = self.match()
            return (found[0] is not None and found[0].kind == "found") or (not unfolded and self.folded())

        self.until(ready, seconds or (FRESH_S if self.fresh else SETTLE_S))
        return found[0]

    def scan(self) -> tuple[str, Match | None]:
        """Scroll the day from top to bottom, reading at each stop. ("" when all of it was read, else why not; the
        entry when it turned up)."""
        f = self.facts
        f["step"] = "scroll"
        area = _hours(self.page)
        f["scrollers"] = len(self.page.scrollers)
        if self.page.cut:
            return "the calendar has more on it than could be read", None
        if area is None:
            return "", None  # nothing scrolls: what was read is all there is
        start = self.r.scroll(area)
        if start is None:
            return "the calendar could not be scrolled", None
        view_size = start[1]
        if view_size >= 99.5:
            return "", None
        best: Match | None = None
        top, stops = 0.0, 0
        while True:
            if self.left() < 0.4:
                return "there was no time to scroll through all of the day", best
            want = min(100.0, top / (100.0 - view_size) * 100.0)
            self.r.scroll(area, want)
            self.wait(READ_GAP_S)
            now = self.r.scroll(area)
            if now is not None and abs(now[0] - want) > 5.0:  # a smooth scroll, still on its way
                self.wait(READ_GAP_S)
                now = self.r.scroll(area)
            if now is None or abs(now[0] - want) > 5.0:
                return "the calendar could not be scrolled through all of the day", best
            if not self.until(lambda: self.view is not None, 2.0):  # an unread stop is never "nothing there"
                return "part of the day could not be read", best
            if self.page.cut:
                return "the calendar has more on it than could be read", best
            stops += 1
            f["stops"] = stops
            seen = self.match()
            if seen is not None and (best is None or seen.kind == "found"):
                best = seen
            if seen is not None and seen.kind == "found":
                return "", best
            if top >= 100.0 - view_size:
                break
            top = min(100.0 - view_size, top + view_size * 0.8)
        self.r.scroll(area, start[0])  # back where the user had it
        return "", best

    def not_found(self, best: Match | None, unread: str) -> Look:
        f = self.facts
        if best is not None:
            f["near"] = best.kind
            if best.kind == "other_time":
                self.r.show(best.item)
                return self.out("other_time", match=best)
            if best.kind == "day_unsure":
                return self.out("unknown", "an event with that title and time is in the days shown, but which day it "
                                "is on could not be told", best)
            if best.kind == "no_time":
                return self.out("unknown", "an event with that title is on that day, but its time could not be read",
                                best)
            return self.out("unknown" if unread else "absent", unread, best)
        if unread:
            return self.out("unknown", unread)
        if self.hides():
            f["collapsed"] = True
            return self.out("unknown", "the calendar hides some of that day's events in this view")
        return self.out("absent")

    def show(self, best: Match) -> Look:
        f = self.facts
        f["step"] = "show"
        in_view = best.item.n not in self.page.offscreen
        f["was_in_view"] = in_view
        latest = [best]

        def visible() -> bool:
            again = self.match()
            if again is not None and again.kind == "found":
                latest[0] = again
                return again.item.n not in self.page.offscreen
            return False

        for _ in range(4):  # a page that has just opened may draw its entries anew under the first tries
            if in_view or self.left() < 0.5:
                break
            shown = self.r.show(latest[0].item)
            self.wait(0.1)
            in_view = self.until(visible, 0.7 if shown else 0.2)
        f["step"] = "done"
        return self.out("found", match=latest[0], in_view=in_view)


def look(reader: Any, hwnd: int, title: str, day: date, at: str = "", *, page_only: bool = False,
         seconds: float = LOOK_S, fresh: bool = False, today: date | None = None,
         stop: threading.Event | None = None, was: Spot | None = None, show_only: bool = False) -> Look:
    """Look for ``title`` on ``day`` (starting ``at`` HH:MM, "" = any time) in the calendar of window ``hwnd``.
    ``fresh``: it was saved a moment ago, so it may take a few seconds to show. ``was``: the event before Delete was pressed
    for it. ``show_only``: only bring the calendar to that day ("show me that day"). Never raises."""
    looker = _Looker(reader, hwnd, title, day, at, page_only=page_only, seconds=seconds, fresh=fresh,
                     today=today or events.NOW().date(), stop=stop, was=was, show_only=show_only)
    looker.facts["asked"] = f"{day} {at or 'any time'}"  # the user's own event: its day and time, never its title
    started = time.monotonic()
    try:
        out = looker.run()
    except _Stopped:
        out = looker.out("unknown", "the look was stopped")
    except Exception as exc:  # noqa: BLE001 - a window that went away in the middle
        log.info("calendar look failed (%s)", type(exc).__name__)
        out = looker.out("unknown", "the calendar could not be read")
    if out.match is not None and out.match.time and out.match.kind in ("found", "other_time"):
        out.facts["shown"] = f"{day} {out.match.time}"
    if out.state == "unknown" and looker.left() < 0.5:
        out.facts["out_of_time"] = True  # it had ``seconds``, and they were over: a look with more time can still tell
    log.info("calendar look: %s in %.1f s (%s)", out.state, time.monotonic() - started,
             ", ".join(f"{k} {v}" for k, v in out.facts.items()))
    return out


def show_calendar(reader: Any, hwnd: int, *, page_only: bool = False, seconds: float = 0.0, today: date | None = None,
                  stop: threading.Event | None = None) -> tuple[Any, str]:
    """The Calendar view of window ``hwnd``, opened with its own Calendar button when another view is showing, every way
    ``look`` has (``_Looker.open_calendar``). It goes to no day. (the page that shows the calendar, "") or (None, why
    not). Never raises."""
    looker = _Looker(reader, hwnd, "", today or events.NOW().date(), "", page_only=page_only,
                     seconds=seconds or 2 * WAY_S + OPEN_S + 2.0, fresh=False, today=today or events.NOW().date(),
                     stop=stop, show_only=True)
    started = time.monotonic()
    try:
        if not looker.read():
            why = "the calendar's window could not be read"
        elif looker.view is not None:
            why = ""
        elif form_open(looker.page):
            why = "a new event's form is open there, and leaving it could lose what is in it"
        else:
            looker.facts["step"] = "open"
            why = looker.open_calendar()
    except _Stopped:
        why = "it was stopped"
    except Exception as exc:  # noqa: BLE001 - a window that went away in the middle
        log.info("calendar view failed (%s)", type(exc).__name__)
        why = "the calendar could not be read"
    log.info("calendar view: %s in %.1f s (%s)", "not showing" if why else "showing", time.monotonic() - started,
             ", ".join(f"{k} {v}" for k, v in looker.facts.items()))
    return (None if why else looker.page), why


def reached(found: Look) -> bool:
    """Did the look get to the event's day on the calendar? When not (no Calendar view, a form in the way, a day that did
    not come), another look right after it ends the same way, whatever it looks for."""
    return found.facts.get("step") not in ("read", "form", "open", "day")


def seen_text(found: Look, title: str, day: date) -> str:
    """What the look saw, for the model: the user's own event only, never another entry's name."""
    m = found.match
    if found.state == "shown":
        return f"the calendar shows {long_day(day)}"
    if found.state == "found" and m is not None:
        return (f"the calendar shows {title[:60]!r} on {long_day(day)} at {m.time}"
                + (f", {m.copies} times" if m.copies > 1 else "")
                + (", in view now" if found.in_view else ", further down than what is in view"))
    if found.state == "other_time" and m is not None:
        return f"the calendar shows {title[:60]!r} on {long_day(day)} at {m.time}"
    if found.state == "absent" and found.facts.get("step") == "place":
        return f"the calendar shows the same days as before with its other events, and it is not there on {long_day(day)} any more"
    if found.state == "absent":
        longer = ", only one with a longer title around those words" if m is not None else ""
        return (f"all of {long_day(day)} was read ({found.entries} "
                f"{'entry' if found.entries == 1 else 'entries'}) and it is not there{longer}")
    return found.why


# --------------------------------------------------------------------------- which event, which window

MADE_KEY = (NAME,)  # in SkillContext.opened_tabs: the event office.calendar_event made last in this conversation


def remember(ctx: SkillContext, app: str, title: str, start: datetime, *, minutes: int = 0, saved: bool = False,
             **more: Any) -> None:
    """The event made last, for "it" and "the same event": ``minutes`` 0 = not known; ``saved``: its Save was pressed."""
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs[MADE_KEY] = {"app": app, "title": title, "start": start, "minutes": minutes, "saved": saved,
                                     "request": getattr(ctx, "request", "") or "", **more}


def forget(ctx: SkillContext, title: str, app: str) -> None:
    """The event made last was deleted: "it" is no event any more. One of that name in another calendar is still "it"."""
    made = _made(ctx)
    if made and made["app"] == app and title_in(str(made["title"]), title):
        ctx.opened_tabs.pop(MADE_KEY, None)


def _made(ctx: SkillContext) -> dict[str, Any]:
    made = ctx.opened_tabs.get(MADE_KEY) if isinstance(ctx.opened_tabs, dict) else None
    return made if isinstance(made, dict) else {}


# "Create the same event on my Gmail calendar" (``normalize``d).
_NOUN = r"(?:event|meeting|appointment|reminder|evento|reunion|cita|evenement|rendez-vous|afspraak|vergadering|gebeurtenis)"
_SAME = re.compile(
    rf"\b(?:same|identical) (?:{_NOUN}|one|thing|entry)\b|\bthe same (?=(?:in|on|to|for|into)\b)|"
    rf"\bmism[oa] {_NOUN}\b|\b{_NOUN} mism[oa]\b|\blo mismo (?=(?:en|a|para)\b)|"
    rf"\bmeme (?:{_NOUN}|chose)\b|\bla meme chose\b|\b(?:de|het)?zelfde (?:{_NOUN}\b|(?=(?:in|op|voor)\b))|"
    rf"\b(?:copy|duplicate) (?:it|that|this|(?:the |that |this ){_NOUN})\b|"
    r"(?<!\w)نفس (?:ال)?(?:حدث|اجتماع|موعد|ايفنت|شي|شيء)(?!\w)")
_NO_NAME = frozenset("the that this same identical new my a an one it too copy event meeting appointment reminder el la mismo misma evento "
                     "reunion cita le meme evenement rendez-vous de het dezelfde hetzelfde afspraak vergadering نفس الحدث حدث الاجتماع "
                     "اجتماع الموعد موعد".split())  # a title of only these words names no event


def _own_time(words: str, start: datetime) -> tuple[datetime, int] | None:
    """When the event is that the words want to be like the one at ``start``: (start, minutes or 0). A day without a time
    keeps its time, a time without a day keeps its day, no day or time keeps both. None: the words say both, or more than
    could be read, and are to be read as they are."""
    from .calendar_change import _only_clock

    now = events.NOW()
    try:
        said = parse_when(words, now)
    except (WhenError, ValueError):
        said = None
    if said is not None:
        minutes = int((said.end - said.start).total_seconds() // 60) if said.said_length else 0
        return (datetime.combine(start.date(), said.start.time()), minutes) if _only_clock(words) else None
    noon = now.replace(hour=12, minute=0)
    late = _day_only(words, noon) if words.strip() else noon.date()
    if late is None:
        return None
    try:
        early = parse_when(f"{words} at 00:01", noon).start.date()  # the next day, unless the words name one
    except (WhenError, ValueError):
        early = late  # today, and that time has passed
    return (datetime.combine(late, start.time()) if early == late else start), 0


def same_event(args: dict[str, Any], request: str, opened: Any) -> tuple[dict[str, Any], bool]:
    """A new event like the one made last: "create the same event on my Gmail calendar", or that event by its name for
    another calendar and without a time. (the call with that event's title, day, time and length; True when its day and
    time are settled and need no other reading, so the user is not asked again)."""
    made = opened.get(MADE_KEY) if isinstance(opened, dict) else None
    if not isinstance(made, dict) or args.get("action") in ("delete", "change"):
        return args, False
    text, given = normalize(request), normalize(args.get("title") or "")
    same = list(_SAME.finditer(text))
    if same:  # the sentence it is said in, and what comes after it: a request can hold what was said before
        text = text[max(text.rfind(c, 0, same[-1].start()) for c in ".!?;") + 1:]
    named = events.named_in(text)
    mine = bool(given) and bool(title_in(made["title"], given) or title_in(given, made["title"]))
    if not same and not (mine and named and named.split("_")[0] != str(made["app"]).split("_")[0]):
        return args, False
    words = _SAME.sub(" ", text)
    for name in filter(None, (normalize(made["title"]), given)):
        words = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " , ", words)
    when = _own_time(" ".join(words.split()), made["start"])
    if when is None and not same:
        return args, False
    out = dict(args)
    if not given or mine or set(given.split()) <= _NO_NAME or given not in text:
        out["title"] = made["title"]  # "the same event, but call it Lunch" keeps Lunch
    if named and out.get("app") in (None, "", "auto"):
        out["app"] = named
    minutes = (when[1] if when else 0) or int(made.get("minutes") or 0)
    if minutes and (when is not None or not out.get("duration")):
        out["duration"] = minutes
    for key in ("location", "details"):
        if made.get(key) and not out.get(key):
            out[key] = made[key]
    if when is not None:
        out["when"] = f"{when[0]:%Y-%m-%d %H:%M}"
    log.info("the same event as the one made last: %s", "its day and time are taken" if when else "the words give the time")
    return out, when is not None


def _day_only(words: str, now: datetime) -> date | None:
    """The day of words without a time ("tomorrow", "on Friday"), or None."""
    try:
        return parse_when(f"{words} at 23:59", now).start.date() if words.strip() else None
    except (WhenError, ValueError):
        return None


def target(args: dict[str, Any], ctx: SkillContext) -> tuple[str, date, str] | None:
    """(title, day, "HH:MM" or "") to look for: the call's, else the event this conversation made last."""
    made = _made(ctx)
    title = " ".join(str(args.get("title") or "").split())[:events.MAX_TITLE] or str(made.get("title") or "")
    if not title:
        return None
    same = bool(made) and title_in(made["title"], title) != ""  # "dummy" for the "dummy event" just made
    if same:
        title = made["title"]
    words = str(args.get("when") or "").strip()
    now = events.NOW()
    if words:
        try:
            when = parse_when(words, now)
        except (WhenError, ValueError):
            when = None
        if when is not None:
            # "at 10 pm" said after 10 pm reads as tomorrow: the event just made says which day was meant.
            if same and f"{when.start:%H:%M}" == f"{made['start']:%H:%M}" and not when.sure:
                return title, made["start"].date(), f"{made['start']:%H:%M}"
            return title, when.start.date(), f"{when.start:%H:%M}"
        day = _day_only(words, now)
        if day is not None:
            return title, day, ""
    if same:
        return title, made["start"].date(), f"{made['start']:%H:%M}"
    return None


# "Delete the dummy event": the title that comes with the call is "dummy" as often as "dummy event".
_KINDS = ("event", "meeting", "appointment", "evento", "reunion", "cita", "evenement", "rendez-vous", "afspraak", "vergadering",
          "حدث", "الحدث", "اجتماع", "الاجتماع", "موعد", "الموعد")


def same_names(title: str, request: str) -> list[str]:
    """The names an event the user means by ``title`` can have, the likeliest first: as the user said it ("the budget
    meeting"), the title as given, then the same but for a word like "event" or "meeting"."""
    name, text = normalize(title), normalize(request)
    words = name.split()
    rest = " ".join(words[1:]) if words[:1] and words[0] in _KINDS else " ".join(words[:-1]) if words[-1:] and words[-1] in _KINDS else ""
    if rest:
        return [name, rest]
    out = [n for k in _KINDS for n in (f"{name} {k}", f"{k} {name}")]
    return [n for n in out if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text)] + [name] + out if name else []


def likely_names(title: str, request: str) -> list[str]:
    """``same_names`` that are worth a look each, for a calendar that is read once per name: as the user said it, as it
    was given, and without its "event" or "meeting"."""
    name, text, words = normalize(title), normalize(request), title.split()
    out = []
    for n in same_names(title, request):
        if n == name:
            out.append(title)
        elif name in n:
            if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text):
                out.append(n.replace(name, title, 1))
        else:
            out.append(next((w for w in (" ".join(words[1:]), " ".join(words[:-1])) if normalize(w) == n), n))
    return list(dict.fromkeys(out)) or [title]


def _allowed(window: Any) -> bool:
    from voxling.core import access

    a = access.current()
    return a is None or (a.sees(window) and a.level(getattr(window, "app", "")) not in (access.BLOCK, access.HIDE))


def _front() -> str:
    try:
        return events._front_calendar(events.FRONT())[0]
    except Exception:  # noqa: BLE001 - no window information
        return ""


def _app(args: dict[str, Any], ctx: SkillContext, title: str) -> str:
    asked = str(args.get("app") or "auto")
    if asked in events.APPS and asked != "auto":
        # "Is it on my Teams calendar?" with Teams open in the browser: that one (``events.in_front``).
        return events.in_front(asked, events.shown_in_front(), " ".join([*tuple(getattr(ctx, "lines", ()))[-1:], ctx.request]))
    # A calendar named in the newest line, before the one the event was made in: "and is it on my Outlook calendar?"
    made, newest = _made(ctx), events.named_last(tuple(getattr(ctx, "lines", ()))[-1:], "", title)
    if made and made["title"] == title and not newest:
        return str(made["app"])
    named = newest or events.named_last(getattr(ctx, "lines", ()), ctx.request, title)
    if named:
        return named
    return _front() or next(filter(None, (events._front_calendar(w)[0] for w in events.browsers.WINDOWS())), "")


def _windows(app: str) -> list[Any]:
    """The open windows of that calendar, front first."""
    if app == "teams":
        return events.new_teams_windows()
    return [w for w in events.browsers.WINDOWS() if events._front_calendar(w)[0] == app]


def day_to_show(args: dict[str, Any], ctx: SkillContext) -> date | None:
    """"Show me that day", "open the calendar on Friday": a day and no event. The day when the call names no event and its
    words give a day that is not the day of the event made last (that one is looked for, which shows it too). With an
    event made, words with a time of day are about that event and never a day to show: "at 10 pm", asked at 22:05 of
    the event made for 10 pm today, reads as tomorrow, and ``target`` knows which day is meant."""
    if " ".join(str(args.get("title") or "").split()):
        return None
    words, now, made = str(args.get("when") or "").strip(), events.NOW(), _made(ctx)
    if not words:
        return None
    try:
        day = parse_when(words, now).start.date()
        if made:
            return None  # a time of day: the event made last, looked for on its day
    except (WhenError, ValueError):
        day = _day_only(words, now)
    return None if day is None or (made and made["start"].date() == day) else day


def _looked(ctx: SkillContext, app: str, title: str, day: date, at: str) -> dict[str, Any]:
    """What the look right after this very event was saved came to, when that was a moment ago (``events`` keeps it): it
    is told once more instead of looking again. On 24 Dec 2026 a look that could not open the Calendar view was made
    five times in a row, two of them here, 17 seconds for the same answer."""
    made = _made(ctx)
    looked = made.get("looked") if made else None
    if not isinstance(looked, dict) or made["app"] != app or made["title"] != title or made["start"].date() != day \
            or (at and f"{made['start']:%H:%M}" != at) or time.monotonic() - float(looked.get("when") or 0.0) > KEEP_S:
        return {}
    made.pop("looked", None)  # once: the next time it is asked, the calendar is looked at again
    from .calendar_change import _pressed_before

    if _pressed_before(ctx, title, [day], at, app):
        return {}  # Delete was pressed for it since: what the calendar showed before that says nothing now
    return looked


async def _show(day: date, args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    """Bring the calendar to a day, for the user to see: the Teams or Outlook page with its own buttons, Google Calendar by
    the day's own address."""
    app = _app(args, ctx, "")
    label = events.LABELS.get(app, "the calendar")
    data: dict[str, Any] = {"app": app, "date": day.isoformat(), "shown": False}
    if app == "google":
        from . import google_calendar, web

        try:
            where, extra = await asyncio.to_thread(events._browser, google_calendar.day_address(day), args, ctx)
        except web.AskBrowser as exc:
            return exc.result()
        except web.Refused as exc:
            return SkillResult(False, f"{exc.message} The day was not opened.", data, error=NOT_SHOWN, read_only=True)
        return SkillResult(True, f"Opened {label} on {long_day(day)}{where}. Voxling did not read the page.",
                           {**data, **extra, "shown": True}, verified=None, read_only=True)
    windows = await asyncio.to_thread(_windows, app) if app and app != "outlook" else []
    window = next((w for w in windows if _allowed(w)), None)
    if window is None:
        why = ("this does not move classic Outlook's calendar" if app == "outlook" else
               f"the user's settings do not let Voxling look at {label}" if windows else
               f"{label} is not open" if app else "no calendar Voxling can read is open")
        return SkillResult(False, f"Not shown: {why}. Tell the user; do not click through a calendar for this.", data,
                           error=NOT_ALLOWED if windows else NOT_SHOWN, read_only=True)
    stop = threading.Event()

    def work() -> Look:
        reader = READER()
        try:
            reader.front(window.hwnd)
            page_only = app in ("teams_web", "outlook_web") and str(getattr(window, "app", "")).lower() in events.browsers.WINDOW_APPS
            return look(reader, window.hwnd, "", day, page_only=page_only, stop=stop, show_only=True, seconds=LOOK_S / 2)
        finally:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass

    try:
        got = await asyncio.to_thread(work)
    except asyncio.CancelledError:
        stop.set()
        raise
    if got.state == "shown":
        return SkillResult(True, f"{label} shows {long_day(day)} now. Tell the user it is open on that day.",
                           {**data, "shown": True}, verified=True, seen=seen_text(got, "", day), read_only=True)
    return SkillResult(False, f"Not shown: {got.why}. Tell the user what stopped it; do not click through the calendar "
                       "for this.", {**data, "why": got.why}, error=NOT_SHOWN, read_only=True)


async def _check(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    show = day_to_show(args, ctx)
    if show is not None:
        return await _show(show, args, ctx)
    want = target(args, ctx)
    if want is None:
        return SkillResult(False, "Which event? Give title and when (the user's own words for the day and time). "
                           "Nothing was looked at.", {"reason": "event"}, error=NO_EVENT, read_only=True)
    title, day, at = want
    app = _app(args, ctx, title)
    label = events.LABELS.get(app, "the calendar")
    what = f'"{title}" on {long_day(day)}' + (f" at {at}" if at else "")
    data: dict[str, Any] = {"app": app, "title": title, "date": day.isoformat(), "found": None}
    if at:
        data["start"] = at
    looked = _looked(ctx, app, title, day, at)
    if looked.get("state") == "unseen":
        log.info("calendar check: the look of a moment ago could not get to the calendar; its answer is given again")
        data["why"] = str(looked.get("why") or "")
        return SkillResult(True, f"Not known whether {what} is on the calendar in {label}: Voxling looked a moment ago, and "
                           f"{data['why']}. Looking again now would end the same way, so it was not done. Tell the user "
                           "that its Save was pressed and its form closed, and that the calendar could not be opened to "
                           "see it. Never say it is not there.", data, seen=data["why"], read_only=True)
    if looked.get("state") == "saved" and looked.get("seen"):
        log.info("calendar check: the event was seen on the calendar a moment ago; that answer is given again")
        data.update(found=True, start=f"{_made(ctx)['start']:%H:%M}")
        return SkillResult(True, f"Yes, it is on the calendar in {label}: {what}. Voxling read it there a moment ago, "
                           "right after saving it.", data, verified=True, seen=str(looked["seen"]), read_only=True)
    if app in ("google", "outlook"):
        return SkillResult(False, f"This does not read {label}. Look for {what} on the screen: open that day in "
                           f"{label}, scroll to its time, then check. Never say it is not there from the visible part "
                           "alone.", data, error=NOT_READ, read_only=True)
    windows = await asyncio.to_thread(_windows, app) if app else []
    if not windows:
        which = f"{label} is not open" if app else "no calendar Voxling can read is open"
        return SkillResult(False, f"Not looked: {which}. Open it, then call {NAME} again. Do not say whether {what} "
                           "is there.", data, error=NOT_READ, read_only=True)
    window = next((w for w in windows if _allowed(w)), None)
    if window is None:
        return SkillResult(False, f"Not looked: the user's settings do not let Voxling look at {label}.", data,
                           error=NOT_ALLOWED, read_only=True)
    stop = threading.Event()

    def work() -> tuple[str, Look]:
        reader = READER()
        page_only = app in ("teams_web", "outlook_web") and str(getattr(window, "app", "")).lower() in events.browsers.WINDOW_APPS
        seen: list[tuple[str, Look]] = []
        try:
            reader.front(window.hwnd)  # the user asked to see it; a covered page exposes nothing to read
            for name in likely_names(title, ctx.request):
                last = seen[-1][1] if seen else None
                if last is not None and last.state == "absent" and not any(title_in(n, name) for n in last.names):
                    # All of that day was read a moment ago, and no event that was read has this name either: the
                    # same answer, without reading it all again (3 s in a real browser).
                    seen.append((name, last))
                    continue
                seen.append((name, look(reader, window.hwnd, name, day, at, page_only=page_only, stop=stop)))
                if seen[-1][1].state in ("found", "other_time") or stop.is_set():
                    return seen[-1]
                if not reached(seen[-1][1]):
                    break  # the calendar itself was not got to: another name would end the same way
            return next((s for s in seen if s[0] == title), seen[0])
        finally:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass

    try:
        name, got = await asyncio.to_thread(work)
    except asyncio.CancelledError:
        stop.set()  # stopped by the user: nothing more is pressed or scrolled
        raise
    if name != title:
        what, data["title"] = f'"{name}"' + what[len(title) + 2:], name
        title = name
    seen = seen_text(got, title, day)
    if got.state == "found":
        assert got.match is not None
        data.update(found=True, start=got.match.time)
        twice = (f" It is there {got.match.copies} times: tell the user." if got.match.copies > 1 else "")
        return SkillResult(True, f"Yes, it is on the calendar in {label}: {what}{'' if at else ' at ' + got.match.time}."
                           f" Voxling read it there{' and it is in view now' if got.in_view else ''}.{twice}", data,
                           verified=True, seen=seen, read_only=True)
    if got.state == "other_time":
        assert got.match is not None
        data.update(found=False, other_start=got.match.time)
        return SkillResult(True, f'Not at that time: {label} shows "{title}" on {long_day(day)} at {got.match.time}, '
                           f"not {at}. Tell the user the time it shows.", data, seen=seen, read_only=True)
    if got.state == "absent":
        data["found"] = False
        from .calendar_change import _pressed_before

        if _pressed_before(ctx, title, [day], at, app):  # "is it gone?" after a deletion that could not be confirmed
            return SkillResult(True, f"It is deleted: Voxling had pressed Delete for {what} in {label} a moment ago, and {seen}. "
                               "Tell the user that it is deleted.", data, verified=True, seen=seen, read_only=True)
        return SkillResult(True, f"No, {what} is not on the calendar in {label}: {seen}. Tell the user that this day "
                           "was read from start to end. Do not make it again unless they ask.", data, seen=seen,
                           read_only=True)
    data["why"] = got.why
    return SkillResult(True, f"Not known whether {what} is on the calendar in {label}: {got.why}. Never say it is not "
                       "there: tell the user what could not be read, or open that day on the screen, scroll to its "
                       "time and look.", data, seen=seen, read_only=True)


def _describe(args: dict[str, Any]) -> str:
    title = " ".join(str(args.get("title") or "").split())
    return fmt("Look for \"{title}\" on the calendar.", title=title) if title else N_("Look for the event on the calendar.")


register(FunctionSkill(
    NAME,
    "Is an event on the calendar? Opens the Teams or Outlook calendar on its day, reads the whole day and brings the "
    "event into view; changes nothing. For \"go to the calendar and verify\", \"is it there?\", \"double check it\". "
    "With when alone it only shows that day (\"show me Friday\").",
    {"type": "object", "properties": {
        "title": {"type": "string", "maxLength": events.MAX_TITLE,
                  "description": "Left out: the event made last in this conversation."},
        "when": {"type": "string", "maxLength": 200,
                 "description": "The user's own words for its day and time; left out for the event just made."},
        "app": {"type": "string", "enum": list(events.APPS), "description": "Only a calendar the user named."}},
     "additionalProperties": False},
    _check, _describe, lambda args, ctx: SAFE, read_only=True,
)).normalize = events.tidy_app  # type: ignore[attr-defined]
