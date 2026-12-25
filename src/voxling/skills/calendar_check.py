"""office.calendar_check: is an event on the calendar? One read-only step that looks the way a person would.

On 22 Dec 2026 an event saved in Teams for 22:00 was "not confirmed", and "go to the calendar and verify" answered
"it isn't showing up there", while it was there: the calendar opens on the working day and the event sat below the
visible hours. A snapshot of a window (``UIAElements.snapshot``) lists only what is in view, so it could not tell
"not there" from "further down", and nothing went to the calendar, to the day or to the hour.

``look`` does, with the controls the window exposes (UI Automation), never the user's pointer or a key:

1. opens the Calendar view when another view is showing: in the Teams app by Teams' own link to its calendar, else
   by the Calendar button's own action. Where neither opens it (the real Teams' button took the press and did
   nothing, 24 Dec 2026), the answer is "not known", and says that the view could not be opened without clicking;
2. goes to the event's day with the calendar's "Go to next/previous day (week, month)" buttons, whose names say
   which day they lead to ("Go to next day December 22, 2026"): that is also how it knows which day is showing;
3. reads every entry of the page, in view or not (``UIAElements.page_items``), and looks for the title, the day and
   the start time; when it isn't among them, scrolls the day from top to bottom, for a page that only makes the
   entries it shows; and when the view folds events of that day away ("+2 more" among its hours), goes to the Day
   view, which lays them side by side, before it says "not there";
4. brings the entry it found into view (the entry's ScrollItem pattern).

It answers found, at another time, not there (only after the whole day was read) or unknown, with why. The only
controls it ever presses are the Calendar button, next / previous and the Day view, each matched on its whole name,
so an event called "Next week planning" is never one of them; an entry is only ever scrolled into view.

NO MOUSE CLICK IS SENT INTO A WINDOW (``SENT_CLICKS`` is False, a decision of 25 Dec 2026 after three independent
reviews of the sent click; the comment at the constant says what the third one found and what would have to be closed
first). A control is pressed by an action it offers itself through UI Automation (``WindowReader.press``: Invoke, its
default action, Select, Toggle, ExpandCollapse; for a button that opens the list of views also ExpandCollapse alone,
``WindowReader.expand``), and only when it is the calendar's own by its whole name AND by its place (``may_click``,
``click_place``: the app's own bar; the one pair of next and previous above the calendar's days). Every press goes
through one gate (``_Looker.hit``), which presses nothing while a dialog, a question, a form, a message or list that
lies over the calendar, or another window of the app is open (``modal``, ``box_found``): the look then ends "not
known" and says what is open. The code of the click is still here, unreached (``WindowReader.click``, ``_post``), with its tests. A view
the look changed, or a list of views it opened, is put back before the look ends.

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
# The turn away and back in a look after Save. Off only where it is to be measured whether an app shows a new event by
# itself (``scripts/real_checks/teams_calendar.py --watch``): the look then only reads, for all of its first wait.
FRESH_TURN = True
WATCH_MARKS = 48  # marks of one look's timeline (``_Looker.note``), at most
# Voxling sends NO mouse click into another program's window for a look at the calendar: not for the Calendar button,
# not for next or previous, not for a view; not in the Teams app and not in a browser. A decision (25 Dec 2026), after
# three independent reviews of the sent click. What must be closed before this may ever be True is the third review's
# first finding: a layer that is hidden from the accessibility tree (aria-hidden), whose nearest listed parent does
# not hold the point, got the whole click, 58 times of 58 in real browsers. Asked what is at the point, the page
# answers with that parent; its rectangle does not hold the point, so the browser falls back to its tree and says "the
# button", and no question that UI Automation has can tell that from a true yes. With it go: a click that was "let go"
# and stayed pressed in the page, "sent" said of a click that reached nothing, and a cap that counted only finished
# clicks. While it is False no mouse message is posted (``_post``), ``WindowReader.click`` answers False at once, and
# a look has one way to press a control: the action the control itself offers (``WindowReader.press``). The code of
# the click stays, unreached, with its tests.
SENT_CLICKS = False
POSTED: Counter = Counter()  # the mouse messages that were posted, by kind: none while ``SENT_CLICKS`` is False
# A key posted to a window (Space, for a button that has the keyboard focus) is not a click, and it is not sent either
# while this is False, which it is. What it can not rule out: between the reading that says "the focus is on this very
# button" and the app taking the key, the app may move its focus, and Space then goes to whatever has it (a space in a
# text box, a press of another button). Never Enter: in a chat's box Enter sends what is written there. Only the
# real-app check's own probe turns this on, for one trial, when it is run with --keys.
SENT_KEYS = False
KEYS_POSTED: Counter = Counter()  # the keys that were posted, by name: none while ``SENT_KEYS`` is False
GAP_KEY_S = 0.12  # between the focus put on a button and the reading that has to find it there
OWN_WAY_S = 1.5  # one more of a control's own actions (after the first): the window changes within this when it worked
OWN_TRIES = 12  # so many of them at most for one Calendar button, its wrappers included
LATE_S = 8.0  # after Teams was handed its Calendar link and nothing else opened the view: so long more for it to show
CLICKS_AT = 3  # clicks sent to one place in one look, at most
CLICKS_REQUEST = 4  # clicks sent in one request of the user's (a make and its looks, one check), whatever the places
POINT_S = 0.25  # after the pointer was moved to a control: so long before anything is believed about what is there
PROVE_S = 1.2  # the page proving what is on top at a point, at most (a busy page answers late: then nothing is sent)
HOLD_S = 0.8  # the same with the button down, at most: without the proof the button is not let go there
PRIME_S = 0.04  # between the question beside a control and the one at it
PLACE_S = 0.3  # finding the place in a control where the page says the control is on top: so long for its middle
LINK_S = 2.5  # a link handed to the app showing its calendar
# The Teams app's Calendar, opened without pressing or clicking anything: a link of the documented form for a tab of an
# app, with the id Teams gives its own Calendar (the one its Calendar button carries). Microsoft documents no link for
# the Calendar itself, so whether the app takes this one is only known from a reading that shows a calendar; where it
# does not, the link is not tried again while Voxling runs. "" turns it off.
CALENDAR_LINK = "msteams:/l/entity/ef56c0de-36fc-4ef8-b417-3d82ba9d073c/calendar"
LAG_S = 0.5  # an entry that was at that place before the calendar was moved has to be there this long after it
TIDY_S = 4.0  # shutting a list of views the look opened and putting its view back: so much of the look's time, at most
KEPT_S = 90.0  # how long a view that was kept for the event it shows is remembered as changed, for the looks after it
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


def _own_id(automation_id: Any) -> bool:
    """Teams' own id of its Calendar app, as the id of a control: that id itself, or with a prefix of letters and
    dashes ("app-bar-"). An id that merely has it somewhere inside is another control's."""
    text = str(automation_id or "").casefold()
    return text.endswith(_CALENDAR_ID) and re.fullmatch(r"[a-z-]*", text[:-len(_CALENDAR_ID)]) is not None


def _in_bar(page: Any, item: Any) -> bool:
    """Is ``item`` in the app's own bar, by its place: narrow, at the left or the right edge of what was read, and one
    of a column of such controls (the bar's other apps above or below it)? A tab of a channel called Calendar is in a
    row near the top, a row of a list of chats stands alone or is wide, and neither is the app's Calendar button."""
    seen = [i for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    x, y, w, h = item.screen_rect
    if not seen or not (0 < w <= 120 and h > 0):
        return False
    left, right = min(i.screen_rect[0] for i in seen), max(i.screen_rect[0] + i.screen_rect[2] for i in seen)
    if x - left > 24 and right - (x + w) > 24:
        return False
    return any(i is not item and i.role in ("button", "tab", "radio") and abs(i.screen_rect[0] - x) <= 8
               and abs(i.screen_rect[2] - w) <= 16 and (i.screen_rect[1] + i.screen_rect[3] <= y or i.screen_rect[1] >= y + h)
               for i in seen)


def _own_pair(page: Any, item: Any, near: date, top: int) -> bool:
    """Is ``item`` the next or the previous of the calendar's own toolbar? Above the calendar's days and within their
    width there is one pair, a next and a previous of one unit side by side, and it is one of the two. A "Next week"
    of a card above the days stands alone (one without its other half is never pressed), and a card that has both is
    a second pair: then neither pair is pressed."""
    area = _hours(page)
    span = None
    if area is not None and area.role != "document" and area.screen_rect[2] > 0:
        span = (area.screen_rect[0], area.screen_rect[0] + area.screen_rect[2])
    found = []
    for i in page.items:
        x, y, w, h = i.screen_rect
        if i.n in page.offscreen or w <= 0 or h <= 0 or y + h > top + 6 or _nav(i, near) is None:
            continue
        if span is None or span[0] - 8 <= x + w / 2 <= span[1] + 8:
            found.append(i)
    pairs = []
    for unit in {_nav(i, near)[1] for i in found}:
        both = [i for i in found if _nav(i, near)[1] == unit]
        if len(both) == 2 and {_nav(i, near)[0] for i in both} == {"next", "prev"}:
            pairs.append(both)
    if len(pairs) != 1:
        return False
    a, b = pairs[0]
    same = (a.role, a.name, tuple(a.screen_rect)), (b.role, b.name, tuple(b.screen_rect))
    if (item.role, item.name, tuple(item.screen_rect)) not in same:
        return False
    gap = max(a.screen_rect[0], b.screen_rect[0]) - min(a.screen_rect[0] + a.screen_rect[2], b.screen_rect[0] + b.screen_rect[2])
    return abs(a.screen_rect[1] - b.screen_rect[1]) <= 16 and gap <= 240


def calendar_buttons(page: Any) -> list[tuple[Any, str]]:
    """The app's own Calendar button, the likeliest first, with how it was known: ("id": Teams' app id, "name": its
    whole name, the leftmost one first). More than one: the first may be one that does nothing (24 Dec 2026). When one
    is known by its id (``_own_id``), nothing is taken by its name. Only a button, a tab or a radio button: a message
    in a chat can hold a link called "Calendar", a list of chats a row of that name, and a menu an item. Whether one
    of them is in the app's own bar is asked before it is pressed (``click_place``)."""
    by_id, by_name = [], []
    for i in page.items:
        # A button, a tab or a radio button. A menu item is never it, nor a link or a row (the third review: a menu
        # item "Uninstall" whose id had Teams' Calendar id in it was taken for the Calendar button).
        if i.role not in ("button", "tab", "radio") or not i.enabled:
            continue
        if _own_id(i.automation_id):
            by_id.append(i)
            continue
        name = re.sub(r"\s*\((?:ctrl|alt)[^)]*\)$", "", _flat(i.name))
        if name not in _CALENDAR or i.n in page.offscreen:
            continue
        by_name.append(i)
    by_id.sort(key=lambda i: i.n in page.offscreen)  # one that is in view before one that is not
    by_name.sort(key=lambda i: i.screen_rect[0])
    return [(i, "id") for i in by_id] or [(i, "name") for i in by_name]


def calendar_button(page: Any) -> Any:
    """The app's own Calendar button (Teams' by its app id, else by its whole name, the leftmost one), or None."""
    found = calendar_buttons(page)
    return found[0][0] if found else None


def _shape(page: Any) -> Counter:
    """What a page shows, to tell whether a press changed it. Kept in memory for one look."""
    return Counter((i.role, i.name) for i in page.items)


def _changed(was: Counter, now: Counter) -> bool:
    apart = sum((was - now).values()) + sum((now - was).values())
    # A few things come and go on any page (a clock, a badge), more of them on a large one; but a dozen new things
    # are a menu or another view on a page of any size.
    return apart > max(3, min(8, (sum(was.values()) + sum(now.values())) // 40))


def unit_controls(page: Any, unit: str) -> list[Any]:
    """The controls in view that are named for one view of the calendar and nothing else: "Day", "Week"."""
    words = dict(_UNITS).get(unit)

    def named(item: Any) -> bool:
        name = _flat(item.name)
        if unit == "day":  # by its own names alone: the words of that unit hold Arabic's "today", the Today button
            return name in _DAY_VIEW
        return bool(name and words and re.fullmatch(words, name))

    return [i for i in page.items if i.role in ("button", "tab", "radio", "menuitem", "combobox") and i.enabled
            and i.n not in page.offscreen and named(i)]


def day_view_button(page: Any) -> Any:
    """The calendar's own Day view control. None when there is none, or more than one: which of two is it?"""
    found = unit_controls(page, "day")
    return found[0] if len(found) == 1 else None


def view_switch(page: Any, unit: str) -> Any:
    """The calendar's own control that is named for the view that shows ("Week"), which opens its list of views. None
    when there is none, or more than one."""
    found = unit_controls(page, unit)
    return found[0] if len(found) == 1 else None


def view_control(item: Any) -> bool:
    """One of the calendar's own view controls, by its whole name: Day, or the one named for a view ("Week")."""
    one = _One(item)
    return any(unit_controls(one, unit) for unit, _words in _UNITS)


def may_click(item: Any, near: date) -> bool:
    """The only controls a look ever presses: the app's Calendar button, the calendar's next or previous, and one of
    its views. Each by its whole name (or Teams' own id), so nothing of the user's is ever one of them."""
    try:
        found = calendar_buttons(_One(item))  # by Teams' own id; by its name a button only, never a link or a row
        calendar = bool(found) and (found[0][1] == "id" or item.role in ("button", "tab", "radio"))
        return calendar or _nav(item, near) is not None or view_control(item)
    except Exception:  # noqa: BLE001 - a control that can't be judged is not one of them
        return False


def _grid_top(page: Any, near: date) -> int | None:
    """Where the calendar's days begin, from the top: what scrolls its hours, else its row of day headings, else its
    first event. None when the page shows none of these (no calendar that a control could stand above)."""
    area = _hours(page)
    if area is not None and area.role != "document" and area.screen_rect[3] > 0:
        return int(area.screen_rect[1])
    seen = [i for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0]
    heads = [i.screen_rect[1] for i in seen if i.role not in ("button", "link", "menuitem") and len(only_dates(i, near)) == 1]
    if len(heads) >= 2:
        return int(min(heads))
    entries = [i.screen_rect[1] for i in seen if is_entry(i)]
    return int(min(entries)) if entries else None


def click_place(page: Any, item: Any, near: date, *, listed: bool = False, first_only: bool = True) -> bool:
    """Is ``item`` where the calendar's own control of that name is? A name alone is not enough for a press: a page
    can have a second button called Calendar, a channel a tab of that name, and a card or a picker its own "Next".
    The Calendar button: the one with Teams' own id, else one of that name (``first_only``: the first of them alone),
    and either only in the app's own bar (``_in_bar``). Next and previous: the one pair above the calendar's days (``_own_pair``). A view: above
    the calendar's days; one in the list of views that the look itself opened (``listed``) is in its place wherever
    that list is."""
    def same(a: Any) -> bool:
        return a is item or (a.role, a.name, tuple(a.screen_rect)) == (item.role, item.name, tuple(item.screen_rect))

    seen = [i.screen_rect for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    x, y, w, h = item.screen_rect
    found = calendar_buttons(page)
    mine = next(((i, how) for i, how in found if same(i)), None)
    if mine is not None:
        if mine[1] != "id" and first_only and not same(found[0][0]):
            return False  # a second button of that name
        return _in_bar(page, item)  # with Teams' own id too: where it is says that it is the bar's
    if listed and item.role == "menuitem" and view_control(item):
        return True
    if _nav(item, near) is None and not view_control(item):
        return False
    top = _grid_top(page, near)
    if top is None or h <= 0 or y + h > top + 6:
        return False
    return _own_pair(page, item, near, top) if _nav(item, near) is not None else True


class _One:
    """A page of one control in view, for the selectors that read a page."""

    def __init__(self, item: Any) -> None:
        self.items, self.offscreen = [item], set()


# A question of the app: a button that says no beside one that says yes, in the five languages.
_ASK_NO = frozenset(normalize(w) for w in (
    "no|cancel|don't delete|do not delete|keep|keep event|keep meeting|don't cancel|go back|discard|"
    "لا|إلغاء|تجاهل|رجوع|cancelar|descartar|volver|annuler|non|ignorer|retour|nee|annuleren|negeren|terug").split("|"))
_ASK_YES = frozenset(normalize(w) for w in (
    "yes|ok|delete|remove|confirm|continue|save|send|leave|نعم|موافق|حذف|إزالة|تأكيد|متابعة|حفظ|إرسال|"
    "sí|aceptar|eliminar|borrar|confirmar|continuar|guardar|enviar|oui|supprimer|confirmer|continuer|enregistrer|"
    "envoyer|ja|verwijderen|bevestigen|doorgaan|opslaan|verzenden").split("|"))


# The same by how a name begins, for the answers that say what they do ("Delete event", "Don't send", "Keep editing").
_ASK_NO_STARTS = re.compile(r"(?:don'?t|do not|keep|stay|close|not now|dismiss|go back|later|no,?)\b")
_ASK_YES_STARTS = re.compile(r"(?:delete|remove|discard|send|save|leave|join|continue|confirm|update|sign out|end|"
                             r"cancel (?!$)|yes,?)\b")


def _asks(item: Any) -> tuple[bool, bool]:
    """(says no, says yes): what a button of a question says, by its whole name or by how its few words begin."""
    name = normalize(events.plain_name(item.name))
    words = name.split()
    if not words or len(words) > 4:
        return False, False
    no = name in _ASK_NO or bool(_ASK_NO_STARTS.match(name)) or (len(words) > 1 and words[0] in _ASK_NO and words[0] != "cancel")
    yes = name in _ASK_YES or bool(_ASK_YES_STARTS.match(name)) or (len(words) > 1 and words[0] in _ASK_YES)
    return no, yes and not (no and name in _ASK_NO)


def question_open(page: Any) -> bool:
    """Two buttons on the page have the names of a question's answers (which alone holds no look: ``question_found``).
    A question of the app is open on the page, or a form with its own Save and Cancel: a button that says no,
    cancel, keep or "don't" close to another one that says yes, delete, send, leave or save, both in view ("Cancel"
    and "Delete event", "Don't cancel" and "Cancel meeting", "Keep editing" and "Discard changes", "Stay" and
    "Leave", "Close" and "Join now"). What a dialog is is asked of the app itself first (``_Looker.modal``); this is
    for a question that does not say that it is one. While one is open the look presses and clicks nothing: a press
    of UI Automation goes to a control behind a question as if nothing were over it. An event of the calendar is
    never one of the two, whatever it is called ("Leave 7 PM")."""
    said = [(i, *_asks(i)) for i in page.items if i.role in ("button", "menuitem") and i.enabled
            and i.n not in page.offscreen and not is_entry(i)]
    no, yes = [i for i, n, _y in said if n], [i for i, _n, y in said if y]
    return any(a is not b and abs(a.screen_rect[0] - b.screen_rect[0]) <= 640 and abs(a.screen_rect[1] - b.screen_rect[1]) <= 220
               for a in no for b in yes)


# What a page's own list, tree or message is, among the parents of a control: what is inside one is part of the page.
_PAGE_PARTS = ("row", "list", "tree")
QUESTION_PAIRS = 60  # so many pairs of answers are weighed on one page
QUESTION_ASKED = 3   # of so many of them the app is asked what they are inside of


def question_found(page: Any, inside: Callable[..., Any] | None = None) -> dict[str, Any]:
    """The question that is open OVER the page, if one is: kinds, sizes and counts only, for the log and the check's
    probe; ``held`` says whether it holds a look. {} when no two buttons in view have the names of a question's
    answers (``question_open``).

    The names alone hold nothing. On 25 Dec 2026 they did: the real Teams, left on a chat (81 buttons, 76 rows), was
    held as "question" for every look, and its Calendar view was never opened. A chat is full of such pairs: a poll's
    "Yes" and "No", a meeting's "Join" beside "Close", "Send" beside "Discard". A pair holds a look only when

    * its two buttons stand beside each other: in one row, or one right above the other;
    * it lies over the page: the rectangle around its two buttons, with the text listed right before them and drawn
      above them, covers by 6 px or more each way something a person reads or presses that the page listed BEFORE
      it (a page lists what it draws over itself after its own content, and lays its own parts beside each other).
      What the pair lies wholly inside holds it and is not covered by it (a message's row, the compose box);
    * and the app does not say that it is inside a row, a list or a tree of the page (``inside``: the parents of a
      control, ``WindowReader.parents``; asked of ``QUESTION_ASKED`` pairs at most, the last listed first). Where
      the app tells nothing, the place alone decides.

    Not held, on purpose: a question that covers nothing the page listed before it (one over bare ground). A dialog
    that says it is one, a form and another window are told without this (``_Looker.modal``)."""
    seen = [i for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    said = [(n, i, *_asks(i)) for n, i in enumerate(seen) if i.role in ("button", "menuitem") and i.enabled and not is_entry(i)]
    def beside(a: Any, b: Any) -> bool:
        """The two answers of one question stand in one row, or one right above the other."""
        ax, ay, aw, ah = a.screen_rect
        bx, by, bw, bh = b.screen_rect
        if ay <= by + bh / 2 <= ay + ah or by <= ay + ah / 2 <= by + bh:
            return max(bx - (ax + aw), ax - (bx + bw), 0) <= 3 * (aw + bw)
        if ax <= bx + bw / 2 <= ax + aw or bx <= ax + aw / 2 <= bx + bw:
            return max(by - (ay + ah), ay - (by + bh), 0) <= 2 * max(ah, bh)
        return False

    pairs = [(max(na, nb), min(na, nb), a, b) for na, a, no, _y in said if no for nb, b, _n, yes in said if yes
             and a is not b and beside(a, b)]
    if not pairs:
        return {}
    out: dict[str, Any] = {"held": False, "pairs": len(pairs), "over": 0, "in_rows": 0, "asked": 0, "weighed": []}
    bounds = _around_all(seen)
    for _last, first, a, b in sorted(pairs, key=lambda p: (-p[0], -p[1]))[:QUESTION_PAIRS]:  # the last listed first
        top = min(a.screen_rect[1], b.screen_rect[1])
        left, right = min(a.screen_rect[0], b.screen_rect[0]), max(a.screen_rect[0] + a.screen_rect[2], b.screen_rect[0] + b.screen_rect[2])
        at, texts = first, []
        while at and len(texts) < 4:  # the text right before them and above them: what they answer
            t = seen[at - 1]
            x, y, w, h = t.screen_rect
            if not (t.role == "text" and y + h <= top + 6 and top - (y + h) <= 300 and x < right + 300 and left - 300 < x + w):
                break
            at -= 1
            texts.append(t)
        rect = _around_all([a, b, *texts])
        covers: Counter = Counter()
        for i in seen[:at]:
            if i.role not in _BOX_LEAVES and not is_entry(i):
                continue
            x, y, w, h = i.screen_rect
            if min(x + w, rect[0] + rect[2]) - max(x, rect[0]) < 6 or min(y + h, rect[1] + rect[3]) - max(y, rect[1]) < 6:
                continue
            if x <= rect[0] and y <= rect[1] and x + w >= rect[0] + rect[2] and y + h >= rect[1] + rect[3]:
                continue  # what it lies wholly inside holds it, and is not covered by it
            covers[i.role] += 1
        if not covers:
            continue
        out["over"] += 1
        # One that lies over something, for the log and the probe: its size, where in the page it is (in hundredths
        # of the page's width and height), what it covers, how far from the page's end it is listed. No names.
        one: dict[str, Any] = {
            "w": int(rect[2]), "h": int(rect[3]), "roles": f"{a.role}+{b.role}", "texts": len(texts),
            "at": [round(100 * (rect[0] - bounds[0]) / max(1, bounds[2])), round(100 * (rect[1] - bounds[1]) / max(1, bounds[3]))],
            "covers": sum(covers.values()), "covered": dict(covers), "listed_from_end": len(seen) - 1 - _last}
        if len(out["weighed"]) < 6:
            out["weighed"].append(one)
        if callable(inside) and out["asked"] < QUESTION_ASKED:
            out["asked"] += 1
            try:
                told = [[str(role) for role, *_rest in inside(item, 12)] for item in (a, b)]
            except Exception:  # noqa: BLE001 - "the app does not tell"
                told = [[], []]
            one["inside"] = told[0]  # the roles of what its first button is inside of, the nearest first
            if {role for roles in told for role in roles} & set(_PAGE_PARTS):
                one["part_of_page"] = True
                out["in_rows"] += 1
                continue
        elif callable(inside):
            continue  # more of them than the app is asked about: a page full of pairs, not a question over it
        one["held"] = True
        out.update(held=True, w=one["w"], h=one["h"], texts=one["texts"], covers=one["covers"])
        break
    return out


# What a box can lie over: the things of a page that a person reads or presses. Not a picture (a page's background is
# one), and not what only holds other things (a group, a document).
_BOX_LEAVES = ("button", "text", "link", "field", "combobox", "checkbox", "radio", "tab", "listitem", "row", "menuitem")


def box_open(page: Any, near: date) -> bool:
    """Is a box drawn OVER the page that says nothing of what it is: a message with one to three buttons under it, or
    an open list? ``box_found`` says what it is; this is its ``held``."""
    return bool(box_found(page, near).get("held"))


def box_found(page: Any, near: date) -> dict[str, Any]:
    """What the page ends with, where that has the shape of a box, and whether it holds a look: kinds, sizes and
    counts only, for the log and the check's probe. {} when the page does not end in such a shape.

    A page lists what it draws over itself last (a box is added at its end). The shapes: (a) "answers": one to three
    plain buttons of a few words each, none of them an event or a control of the calendar, with a text listed right
    before them and drawn above them ("Your changes will be lost. [OK]", "[Rester] [Quitter]", whatever the
    language); (b) "list": a list or a menu of modest size with its items.

    The shape alone holds nothing. On 25 Dec 2026 it did, whenever something listed before it was drawn below it, and
    the real Teams' Calendar view, with nothing open, was held for every look (its page has a menu of one item, a
    combo box and a link of its own; which of them it was, the probe says from now on). A box holds a look only when
    it lies OVER the page (``held``):

    * it covers something the page listed before it, by 6 px or more each way: on a calendar an event, a "+N more",
      next or previous, a view or another control in their row (the calendar's days and its toolbar); on another
      view anything a person reads or presses. What merely holds the box (it lies wholly inside it) is not covered by it. A page lays its own parts
      beside each other, so what covers another part is drawn over it;
    * and a list or a menu has two items or more: one with a single item is a menu bar or a menu button of the page
      (never the calendar's own list of its views either, which a look opens itself).

    Not held, on purpose: a box over an empty stretch of the days, a list of one item, and a box that the page does
    not list last (a page of several documents can list one of them after it). A dialog that says it is one, a
    question by the names of its answers, a form and another window are told without this (``_Looker.modal``)."""
    seen = [i for i in page.items if i.n not in page.offscreen and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
    if len(seen) < 3:
        return {}

    def plain(i: Any) -> bool:
        name = _flat(events.plain_name(i.name))
        return bool(name) and len(name.split()) <= 4 and not is_entry(i) and not _MORE.match(name) \
            and _nav(i, near) is None and not view_control(i)

    found = _answers(seen, plain) or _open_list(seen)
    if found is None:
        return {}
    shape, start, parts, rect = found
    counted = [i for i in parts if i.role != "text"]
    calendar = view_of(page, near) is not None
    bar = [i.screen_rect for i in seen if _nav(i, near) is not None]  # next and previous: the row of the calendar's toolbar
    row = (min(r[1] for r in bar), max(r[1] + r[3] for r in bar)) if bar else None
    covers = {"events": 0, "calendar_controls": 0, "other": 0}
    for i in seen[:start]:
        if i.role not in _BOX_LEAVES and not is_entry(i):
            continue
        x, y, w, h = i.screen_rect
        across = min(x + w, rect[0] + rect[2]) - max(x, rect[0])
        down = min(y + h, rect[1] + rect[3]) - max(y, rect[1])
        if across < 6 or down < 6:
            continue
        if x <= rect[0] and y <= rect[1] and x + w >= rect[0] + rect[2] and y + h >= rect[1] + rect[3]:
            continue  # what the box lies wholly inside holds it, and is not covered by it
        name = _flat(events.plain_name(i.name))
        in_row = row is not None and row[0] <= y + h / 2 <= row[1]  # "Today", "New event": the toolbar's other controls
        kind = "events" if is_entry(i) or _MORE.match(name) else \
            "calendar_controls" if _nav(i, near) is not None or view_control(i) or in_row else "other"
        covers[kind] += 1
    over = covers["events"] + covers["calendar_controls"] + (0 if calendar else covers["other"])
    why = ""
    if shape == "list" and all(view_control(i) for i in counted):
        why = "the calendar's own list of views"
    elif shape == "list" and len(counted) < 2:
        why = "one item"  # a menu bar, a menu button
    elif not over:
        why = "covers nothing of the calendar" if calendar else "covers nothing"
    low = max(i.screen_rect[1] + i.screen_rect[3] for i in parts)
    out: dict[str, Any] = {
        "held": not why, "shape": shape, "why_not": why, "w": int(rect[2]), "h": int(rect[3]),
        "children": dict(Counter(i.role for i in parts)), "covers": covers, "calendar": calendar,
        # what held a look on 25 Dec 2026: something listed before the shape is drawn below it
        "rule_of_25_dec": any(i.role in (*_BOX_LEAVES, "image") and i.screen_rect[1] >= low - 2 for i in seen[:start]),
    }
    area = _hours(page) if getattr(page, "scrollers", None) else None
    if area is not None and area.role != "document" and area.screen_rect[2] > 0:
        ax, ay, aw, ah = area.screen_rect
        out["against_the_days"] = ("over" if _overlap(rect, area.screen_rect) else "above" if rect[1] + rect[3] <= ay else
                                   "below" if rect[1] >= ay + ah else "left" if rect[0] + rect[2] <= ax else "right")
    if row is not None:
        top, bottom = row
        out["against_the_toolbar"] = ("over" if any(_overlap(rect, r) for r in bar) else
                                      "in its row" if rect[1] < bottom and top < rect[1] + rect[3] else
                                      "above" if rect[1] + rect[3] <= top else "below")
    return out


def _around_all(items: list[Any]) -> tuple[int, int, int, int]:
    left, top = min(i.screen_rect[0] for i in items), min(i.screen_rect[1] for i in items)
    right = max(i.screen_rect[0] + i.screen_rect[2] for i in items)
    bottom = max(i.screen_rect[1] + i.screen_rect[3] for i in items)
    return left, top, right - left, bottom - top


def _answers(seen: list[Any], plain: Any) -> tuple[str, int, list[Any], tuple] | None:
    """(a) of ``box_found``: the page ends with one to three plain buttons and, right before them, the text they answer
    (a fourth button before them is no text: a bar of buttons is no answer to something). ("answers", where it begins
    in ``seen``, its parts, the rectangle around them)."""
    at = len(seen)
    box: list[Any] = []
    while at and len(box) < 3 and seen[at - 1].role in ("button", "link") and plain(seen[at - 1]):
        at -= 1
        box.append(seen[at])
    if box:
        top = min(b.screen_rect[1] for b in box)
        left, right = min(b.screen_rect[0] for b in box), max(b.screen_rect[0] + b.screen_rect[2] for b in box)

        def says(t: Any) -> bool:  # a text right above the buttons: what they answer
            x, y, w, h = t.screen_rect
            return t.role == "text" and bool(_flat(t.name)) and y + h <= top + 6 and top - (y + h) <= 300 \
                and x < right + 300 and left - 300 < x + w

        said: list[Any] = []
        while at and len(said) < 4 and (seen[at - 1].role == "image" or says(seen[at - 1])):
            at -= 1
            said.append(seen[at])
        if any(t.role == "text" for t in said):
            parts = box + [t for t in said if t.role == "text"]
            return "answers", at, parts, _around_all(parts)
    return None


def _open_list(seen: list[Any]) -> tuple[str, int, list[Any], tuple] | None:
    """(b) of ``box_found``: the page ends with a list or a menu of modest size and its items."""
    at = len(seen)
    box: list[Any] = []
    while at and len(box) < 40 and seen[at - 1].role in ("listitem", "row", "menuitem", "text"):  # an option reads as a row
        at -= 1
        box.append(seen[at])
    if not at or not box or seen[at - 1].role not in ("list", "menu") or not any(i.role != "text" for i in box):
        return None
    x, y, w, h = seen[at - 1].screen_rect
    if w > 640 or h > 520:
        return None
    return "list", at - 1, box, (x, y, w, h)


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


def titled(page: Any, view: View, title: str) -> list[dict[str, Any]]:
    """Every event on the page with exactly that title, as where the page has it and how that was told: ``day`` (an ISO
    date, "" when it can't be told), ``at`` (HH:MM), ``by`` (how its day is known: "name" a date in its own name,
    "view" the view shows one day, "column" the date heading above it, "none"), ``heads`` (how many different days the
    headings above it name) and ``role``. Days, times and kinds only: for the log and for the checks against the real
    apps, which have to say why an event that is on the page was not taken for the one on the asked day."""
    out: list[dict[str, Any]] = []
    spots: list[tuple] = []
    for item in page.items:
        if item.role in ("field", "combobox", "document", "window") or title_in(item.name, title) != "exact":
            continue
        rest = _flat(item.name).replace(_flat(title), " ", 1)
        clocks = clocks_of(rest)
        if not clocks or view.first is None or any(_overlap(item.screen_rect, spot) for spot in spots):
            continue
        spots.append(item.screen_rect)
        days = dates_of(rest, view.first)[0]
        x, _y, w, _h = item.screen_rect
        above = {d[0] for i in page.items if i is not item and i.n not in page.offscreen
                 for d in [only_dates(i, view.first)] if len(d) == 1
                 and i.screen_rect[0] <= x + w / 2 < i.screen_rect[0] + i.screen_rect[2]}
        day, by = (days[0], "name") if days else (view.first, "view") if view.first == view.last else \
            (next(iter(above)), "column") if len(above) == 1 else (None, "none")
        out.append({"day": day.isoformat() if day else "", "at": clocks[0], "by": by, "heads": len(above),
                    "role": str(item.role)})
    return out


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


def hour_scale(page: Any) -> list[tuple[int, Any]]:
    """The hour scale a page shows: (minutes of the day, the line) of every line that is one whole hour and nothing else,
    the earliest first. [] unless there are three or more and each later hour is further down: one "3:45 PM" (the line
    of the time now) is no scale."""
    marks = sorted(((int(c[:2]) * 60, i) for i in page.items if _hour_mark(i) and i.screen_rect[2] > 0
                    for c in clocks_of(i.name)[:1] if c.endswith(":00")), key=lambda m: m[0])
    in_order = all(a[0] < b[0] and a[1].screen_rect[1] < b[1].screen_rect[1] for a, b in zip(marks, marks[1:]))
    return marks if len(marks) >= 3 and in_order else []


def above_hours(page: Any, rect: tuple) -> bool:
    """Is ``rect`` proven to be above the hours of the day, where an event that has a time can not be? It ends above
    the line of the day's first hour when that line is in view; or above the area that scrolls the hours, which is
    known as that area only when the hour scale that was read fits it: each of its lines in view has some of itself
    in the area (the area's top edge may cut the first one: in a real Brave it began 17 pixels above, and the proof
    was lost for nothing), and it has lines out of view that do not. Without an hour scale nothing is proven."""
    scale = hour_scale(page)
    if not scale:
        return False
    bottom = rect[1] + rect[3]
    minutes, first = scale[0]
    if minutes == 0 and first.n not in page.offscreen:
        return bottom <= first.screen_rect[1] + 2
    area = _hours(page)
    if area is None:
        return False
    top, low = area.screen_rect[1], area.screen_rect[1] + area.screen_rect[3]
    inside = [m for _t, m in scale if m.n not in page.offscreen]
    outside = [m for _t, m in scale if m.n in page.offscreen]
    if len(inside) < 3 or not outside \
            or not all(top - 2 < m.screen_rect[1] + m.screen_rect[3] and m.screen_rect[1] < low for m in inside) \
            or any(top <= m.screen_rect[1] + m.screen_rect[3] / 2 < low for m in outside):
        return False
    return bottom <= top + 2


def day_heads(page: Any, day: date) -> dict[date, tuple[float, float]]:
    """{a day: from where to where its heading goes, left to right} for the row of day headings that has ``day``'s own
    and at least one more, beside each other. {} when the page has no such row: one date somewhere on a page is no
    heading of a column."""
    heads = [(d[0], i.screen_rect) for i in page.items if i.n not in page.offscreen
             for d in [only_dates(i, day)] if len(d) == 1 and i.screen_rect[2] > 0]
    own = [r for d, r in heads if d == day]
    if len(own) != 1:
        return {}
    row = {d: (r[0], r[0] + r[2]) for d, r in heads if abs(r[1] - own[0][1]) <= 8}
    spans = sorted(row.values())
    apart = all(a[1] <= b[0] + 2 for a, b in zip(spans, spans[1:]))
    return row if len(row) >= 2 and apart and len(row) == sum(1 for d, r in heads if abs(r[1] - own[0][1]) <= 8) else {}


def folds(page: Any, day: date, timed: bool) -> dict[str, int]:
    """What on a page says that events are hidden ("+2 more"), in counts. ``all``: every such name. A fold is set aside
    only on proof: ``above``, for an event that has a time (``timed``): it is above the hours (``above_hours``);
    ``other_day``: it is under the heading of another day, in the row of headings that has the asked day's own
    (``day_heads``). Every other one is ``on_day``: it may hide an event of ``day``, and "not there" is not said while
    one is there. Where a fold is by its place alone never sets it aside: on 24 Dec 2026 one drawn under the event
    that showed lay in the box of the meeting after it, was taken for a part of that meeting, and an event folded
    behind the first was said not to be there. The rest only says where the ones on the day are, for the log:
    ``in_box`` in an event's box, ``beside`` left or right of what scrolls the hours, ``no_place`` without a place."""
    out = {"all": 0, "above": 0, "other_day": 0, "on_day": 0, "in_box": 0, "beside": 0, "no_place": 0}
    more = [i for i in page.items if _MORE.match(_flat(i.name))]
    out["all"] = len(more)
    if not more:
        return out
    heads = day_heads(page, day)
    boxes = [i.screen_rect for i in page.items if is_entry(i) and len(clocks_of(i.name)) > 1]
    area = _hours(page)
    for item in more:
        x, y, w, h = item.screen_rect
        if w <= 0 or h <= 0:
            out["on_day"] += 1  # where it is can't be told
            out["no_place"] += 1
            continue
        mid_x, mid_y = x + w / 2, y + h / 2
        under = [d for d, (left, right) in heads.items() if left <= mid_x < right]
        if timed and above_hours(page, item.screen_rect):
            out["above"] += 1
        elif len(under) == 1 and under[0] != day:
            out["other_day"] += 1
        else:
            out["on_day"] += 1
            if any(b[0] <= mid_x < b[0] + b[2] and b[1] <= mid_y < b[1] + b[3] for b in boxes):
                out["in_box"] += 1
            elif area is not None and not area.screen_rect[0] <= mid_x < area.screen_rect[0] + area.screen_rect[2]:
                out["beside"] += 1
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


def spot_on(reader: Any, page: Any, today: date, title: str, day: date, at: str = "") -> Spot | None:
    """The ``Spot`` of the one event of that title, day and start as ``page`` shows it with nothing open: what a look
    after Delete can be handed (``look``'s ``was``) by whoever looked at the calendar before Delete was asked for. None
    when the page has no such event, more than one, or can prove nothing later (``spot``)."""
    view = None if page.error else view_of(page, today)
    if view is None:
        return None
    found = find_entry(page, view, title, day, at)
    if found is None or found.kind != "found" or found.copies != 1:
        return None
    return spot(reader, page, today, title, day, found.item, [])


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
    # Every name the day's pages had, an event's or not (one that lasts all day has no time): in memory, for one job.
    names: frozenset[str] = field(default_factory=frozenset, repr=False)
    aside: str = ""  # how the calendar was left when not as it was found, in a few words for the answer
    # For "absent": (day, HH:MM) of the events of exactly that title that the pages of the asked days had on other
    # days (the day None where it could not be told). An event that was saved on another day of the week is one.
    elsewhere: tuple = ()


def _click_target(hwnd: int, x: int, y: int) -> tuple[int, int, str] | None:
    """Where a click at screen ``(x, y)`` in window ``hwnd`` is to be sent, as window messages: (the window that takes
    the mouse there, the point as that window's messages carry it, "inner" or "window"). The innermost Chromium window
    under the point (an app that shows a web view has one inside its own window), else ``hwnd`` itself. None when the
    point is no place of that window."""
    if sys.platform != "win32":
        return None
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

    def holds(h: int) -> bool:
        r = W.RECT()
        return bool(u.GetWindowRect(h, ctypes.byref(r))) and r.left <= x < r.right and r.top <= y < r.bottom

    def depth(h: int) -> int:
        n = 0
        while h and int(h) != int(hwnd) and n < 16:
            h, n = u.GetParent(h), n + 1
        return n

    if not u.IsWindow(hwnd) or u.IsIconic(hwnd) or not holds(hwnd):
        return None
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
        return None
    return target, (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF), "inner" if inner else "window"


# The mouse moves to a point of a window, its left button goes down there, comes up, or what it holds is let go
# without a click (WM_CANCELMODE): each a message to that one window. The pointer stays where it is.
_MOUSE = {"move": (0x0200, 0), "down": (0x0201, 0x0001), "up": (0x0202, 0), "cancel": (0x001F, 0)}


def _post(target: int, what: str, at: int) -> bool:
    """One message of ``_MOUSE`` to window ``target``: only while ``SENT_CLICKS`` allows it, which it does not."""
    if not SENT_CLICKS:
        return False
    return _post_message(target, what, at)


_KEYS = {"space": 0x20}
_OWN_PATTERNS = (("toggle", "Toggle"), ("select", "SelectionItem"), ("open", "ExpandCollapse"))  # a way, and its action


def _post_key(target: int, key: str) -> bool:
    """One key (down and up) to window ``target`` of another program: only while ``SENT_KEYS`` allows it, which it
    does not. The one function that can post a key. No modifier can be posted with it (a window reads Ctrl and Alt
    from the keyboard itself, not from a message), so no shortcut is ever sent this way. Counted in ``KEYS_POSTED``."""
    if not SENT_KEYS or sys.platform != "win32" or key not in _KEYS or not target:
        return False
    KEYS_POSTED[key] += 1
    import ctypes
    from ctypes import wintypes as W

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u.MapVirtualKeyW.argtypes, u.MapVirtualKeyW.restype = [W.UINT, W.UINT], W.UINT
    vk = _KEYS[key]
    scan = int(u.MapVirtualKeyW(vk, 0)) & 0xFF
    down = bool(u.PostMessageW(target, 0x0100, vk, 1 | (scan << 16)))
    return bool(u.PostMessageW(target, 0x0101, vk, 1 | (scan << 16) | (1 << 30) | (1 << 31))) and down


def _post_message(target: int, what: str, at: int) -> bool:
    """The one function that can post a mouse message to another program's window (``_MOUSE``). A web page makes real
    mouse events of these, as of a hand's. Counted in ``POSTED``."""
    if sys.platform != "win32":
        return False
    POSTED[what] += 1
    import ctypes
    from ctypes import wintypes as W

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    message, wparam = _MOUSE[what]
    return bool(u.PostMessageW(target, message, wparam, 0 if what == "cancel" else at))


def _app_windows(hwnd: int) -> frozenset[tuple[int, bool]]:
    """The other windows of the program that ``hwnd`` belongs to which can lie over it and take what is meant for it:
    in view, with a frame of their own or owned by ``hwnd`` (a dialog of the app), big enough to be one, over some of
    ``hwnd``. A toast or a tooltip is none (it takes no input). (handle, is it owned by ``hwnd``) of each."""
    if sys.platform != "win32":
        return frozenset()
    import ctypes
    from ctypes import wintypes as W

    u = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    u.IsWindowVisible.argtypes = u.IsIconic.argtypes = [W.HWND]
    u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u.GetWindow.argtypes, u.GetWindow.restype = [W.HWND, W.UINT], W.HWND
    u.GetWindowLongW.argtypes = [W.HWND, ctypes.c_int]
    u.EnumWindows.argtypes = [proc, W.LPARAM]
    pid, mine = W.DWORD(), W.RECT()
    if not u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value or not u.GetWindowRect(hwnd, ctypes.byref(mine)):
        return frozenset()
    out: set[tuple[int, bool]] = set()

    def visit(h: int, _lparam: int) -> bool:
        other, r = W.DWORD(), W.RECT()
        if int(h) == int(hwnd) or not u.IsWindowVisible(h) or u.IsIconic(h) or not u.GetWindowThreadProcessId(h, ctypes.byref(other)) \
                or other.value != pid.value or not u.GetWindowRect(h, ctypes.byref(r)):
            return True
        style, ex = u.GetWindowLongW(h, -16), u.GetWindowLongW(h, -20)
        owned = int(u.GetWindow(h, 4) or 0) == int(hwnd)
        if not (owned or style & 0x00C00000 == 0x00C00000) or ex & 0x00000080 or ex & 0x08000000 \
                or r.right - r.left < 200 or r.bottom - r.top < 120:
            return True  # no caption and not owned by it, a tool window, one that takes no input, or too small
        if r.left < mine.right and mine.left < r.right and r.top < mine.bottom and mine.top < r.bottom:
            out.add((int(h), owned))
        return True

    u.EnumWindows(proc(visit), 0)
    return frozenset(out)


APP_WINDOWS: Callable[[int], frozenset[tuple[int, bool]]] = _app_windows


def _pause(seconds: float) -> None:
    """A few milliseconds, kept to: Windows' own sleep can take 15 ms for 2, and what a click was proved against must
    not be that much older when the click is sent."""
    if seconds > 0.008:
        time.sleep(seconds)
        return
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass

# One request of the user's (a make and its looks, a deletion from finding the event to the look after it, one
# check): the clicks sent in it, whatever the places and however many looks it takes. Outside a request each look has
# the same number for itself.
_REQUEST: dict[str, Any] = {"key": None, "sent": 0, "at": 0.0, "open": 0, "asked": False, "link": False}


def request_began(key: Any = None, *, goes_on: bool = False) -> None:
    """A request starts. ``goes_on``: it is the doing of what was just found and asked about (the same words, within
    three minutes of its finding), so what was sent then counts on. A request whose words are not known is its own."""
    now = time.monotonic()
    same = goes_on and key is not None and key == _REQUEST["key"] and _REQUEST["asked"] and now - _REQUEST["at"] <= 180.0
    if not same and not _REQUEST["open"]:
        _REQUEST["sent"] = 0
        _REQUEST["link"] = False
    _REQUEST.update(key=key, at=now, asked=not goes_on)
    _REQUEST["open"] += 1


def request_ended() -> None:
    _REQUEST["open"] = max(0, _REQUEST["open"] - 1)


class request:  # noqa: N801 - used as ``with request(words):``
    """One request of the user's, for the number of clicks that may be sent in it (``CLICKS_REQUEST``). ``words``: what
    tells it from another one (only a hash of them is kept, in memory, and never logged); "" when not known."""

    def __init__(self, words: str = "", *, goes_on: bool = False) -> None:
        self.key, self.goes_on = (hash(words) if words else None), goes_on

    def __enter__(self) -> "request":
        request_began(self.key, goes_on=self.goes_on)
        return self

    def __exit__(self, *exc: Any) -> None:
        request_ended()


class WindowReader:
    """The window through UI Automation: read, press, scroll. Tests replace it."""

    read_as: dict[int, bool] | None = None  # how each window was read last: its web page alone, or all of it
    near: list[tuple[int, int]] | None = None  # bare ground beside the control that is being clicked

    def __init__(self) -> None:
        from voxling.win.uia import UIAElements

        self.uia = UIAElements()
        self.last_via = self.last_to = self.last_why = ""

    def page(self, hwnd: int, page_only: bool = False) -> Any:
        if self.read_as is None:
            self.read_as = {}
        self.read_as[int(hwnd)] = bool(page_only)
        return self.uia.page_items(hwnd, page_only=page_only)

    def press(self, item: Any) -> bool | None:
        """True: pressed. False: refused before anything happened. None: the app had the press and raised an error, so it
        may have worked (23 Dec 2026: an event was gone, and the press "failed"): only the page can tell."""
        got = self.uia.act(item, "invoke")
        self.last_via = str(getattr(got, "via", "") or "")  # which way it was pressed (a kind), for the log
        return True if got.ok else None if getattr(got, "sent", False) else False

    def expand(self, item: Any) -> bool | None:
        """The control's own "open" (UI Automation's ExpandCollapse), where it lists one: no pointer, no click. In a
        real Chromium page a button that opens a menu has no Invoke at all; its default action answers "done" and the
        page gets nothing, and this is the one own action the page takes (Chrome, 25 Dec 2026). Answers as ``press``
        does; False for a control that has no such action."""
        got = self.uia.act(item, "expand")
        self.last_via = str(getattr(got, "via", "") or "")
        return True if got.ok else None if getattr(got, "sent", False) else False

    def _own(self, item: Any, action: str) -> bool | None:
        got = self.uia.act(item, action)
        self.last_via = str(getattr(got, "via", "") or "")
        return True if got.ok else None if getattr(got, "sent", False) else False

    def toggle(self, item: Any) -> bool | None:
        """The control's own Toggle, where it lists one (a button that stays pressed lists no Invoke in a Chromium
        page). Answers as ``press`` does; False for a control that has no such action."""
        return self._own(item, "toggle")

    def select(self, item: Any) -> bool | None:
        """The control's own Select (SelectionItem), where it lists one. Answers as ``press`` does."""
        return self._own(item, "select")

    def state(self, item: Any) -> str:
        """"on" / "off" where the control says whether it is switched on or selected (``UIAElements.switched``), else
        "": reads only."""
        try:
            return str(self.uia.switched(item) or "")
        except Exception:  # noqa: BLE001
            return ""

    def kin(self, item: Any) -> list[Any]:
        """What wraps the control at its own place and what it wraps there (``UIAElements.kin``): reads only."""
        try:
            return list(self.uia.kin(item))
        except Exception:  # noqa: BLE001
            return []

    def patterns(self, item: Any) -> list[str]:
        try:
            return list(self.uia.patterns(item))
        except Exception:  # noqa: BLE001
            return []

    def key_names(self, item: Any) -> dict[str, str]:
        """The keys the control itself says it takes (``UIAElements.key_names``): reads only."""
        try:
            return dict(self.uia.key_names(item))
        except Exception:  # noqa: BLE001
            return {}

    def focus(self, item: Any) -> bool | None:
        """The keyboard focus put on the control by UI Automation (its own SetFocus): no click, no key."""
        return self._own(item, "focus")

    def focused(self, item: Any) -> bool | None:
        """Is the keyboard focus on this very control now? None when that can't be told."""
        try:
            return self.uia.has_focus(item)
        except Exception:  # noqa: BLE001
            return None

    def key(self, item: Any, key: str = "space") -> bool:
        """NOT SENT while ``SENT_KEYS`` is False, which it is. Else: one key to the control's own window, and only
        when a reading right before says that the keyboard focus is on this very control."""
        self.last_why = ""
        if not SENT_KEYS:
            self.last_why = "off"
            return False
        if self.focused(item) is not True:
            self.last_why = "focus"
            return False
        try:
            target = int(self.uia.key_window(item) or 0)
        except Exception:  # noqa: BLE001
            target = 0
        if not target:
            self.last_why = "window"
            return False
        if self.focused(item) is not True:  # once more, as near to the key as a reading can be
            self.last_why = "focus"
            return False
        return _post_key(target, key)

    def face(self, hwnd: int, page_only: bool | None = None) -> tuple[Counter, tuple] | None:
        """What a click must not find changed (``UIAElements.face``): the window's controls in view by kind and name,
        and where a dialog is open in it. None when the window can't be read. ``page_only``: as it was read last."""
        if page_only is None:
            page_only = (self.read_as or {}).get(int(hwnd), False)
        try:
            got = self.uia.face(hwnd, page_only=page_only)
        except Exception:  # noqa: BLE001
            got = None
        if got is None:
            return None
        return Counter(got[0]), tuple(got[1])

    def dialogs(self, hwnd: int, page_only: bool = False) -> list[tuple[int, int, int, int]] | None:
        """Where a dialog is open in the window; None when that can't be told."""
        got = self.face(hwnd, page_only)
        return None if got is None else list(got[1])

    def beside(self, item: Any) -> list[tuple[int, int]]:
        """Bare ground beside a control (``UIAElements.beside``); [] where the reader can't tell."""
        tell = getattr(self.uia, "beside", None)
        try:
            return list(tell(item)) if callable(tell) else []
        except Exception:  # noqa: BLE001
            return []

    def proved(self, item: Any, at: tuple[int, int], seconds: float, times: int = 2,
               beside: list[tuple[int, int]] | None = None, then: Callable[[], Any] | None = None) -> str:
        """Has the page itself said that ``item`` is what is on top at ``at``? "" when it has, ``times`` in a row; else
        why not: "unproven" (the page gave no answer of its own in time: it is busy, or it is no page that answers
        this way) or "covered" (its answer is something else).

        ``UIAElements.on_top`` alone can't tell: a Chromium page answers a point from the tree it has, which knows of
        no cover that is not in it (a plain layer, a backdrop), asks the page in the background, and gives the page's
        own answer from the next question on, for any point inside what the page found. On a busy page that answer
        comes late, and three questions in a row all got the guess (24 Dec 2026: three clicks of three on a cover).
        So the question is put beside the control first (``beside``: bare ground of what the control is in, where
        the app tells it). Once that answer has come from the page, the control's own point gets it too, and it is
        not the control: a "yes" after that can only be the page's own answer for the control's point, given after
        this began. ``then`` is called with the last "yes", at once and by the thread that got it: what a caller
        does with the proof (the button going down, or coming up) is done before the proof is a millisecond older."""
        x, y, w, h = item.screen_rect
        px, py = at
        if beside is None:
            beside = self.beside(item)
        middle = (int(x + w // 2), int(y + h // 2))
        # Bare ground beside the control, as its own place in the app tells it; then points just outside its edges;
        # then its own middle, for a point near its edge (over the text of some controls a page finds what they are in).
        points = [*beside, (px, y - 6), (px, y + h + 5), (x - 4, py), (x + w + 5, py), (x + w + 40, py), (x - 30, py),
                  *([middle] if tuple(at) != middle else [])]
        ask = self.uia.on_top
        end = time.monotonic() + seconds
        tries, other = 0, False
        while time.monotonic() < end:
            point = points[tries % len(points)]
            tries += 1
            ask(item, *point)  # the page is asked about that point; its answer comes a moment later
            time.sleep(PRIME_S)
            if ask(item, *at):
                continue  # not the page's own answer yet (a busy page), or one this point is outside of: once more
            # The page has answered since: what it found beside the control is given for the control's point too.
            # From here a "yes" is the page's own answer for that point, and no older than the pause before it.
            run, until = 0, min(end, time.monotonic() + 0.3)
            while time.monotonic() < until:
                _pause(0.002)
                if then is not None and run + 1 >= times:
                    run = run + 1 if ask(item, *at, then=then) else 0
                else:
                    run = run + 1 if ask(item, *at) else 0
                if run >= times:
                    return ""
            other = True
        return "covered" if other else "unproven"

    def place(self, item: Any) -> tuple[int, int] | None:
        """Where in ``item`` a click is to go: its middle; or, when the page says that something else is there, the
        first place near one of its edges where the page says it is the control. None when the page says so nowhere
        (something lies over all of it). A page that has not answered yet gets the middle, and the time of the
        click's own proof.

        Not every control is "at" its own middle for the page that draws it: asked what is under the text of a
        button that opens a menu, a Chromium page answers with what the button is in, and with the button only
        beside the text (25 Dec 2026, a real Chrome: the proof at the middle of the calendar's "Week" button never
        came, and the look could not get to the Day view). A click beside the text is as good as one on it."""
        x, y, w, h = item.screen_rect
        middle = int(x + w // 2), int(y + h // 2)
        beside = self.near = self.beside(item)
        why = self.proved(item, middle, PLACE_S, beside=beside)
        if why != "covered":
            return middle  # proved, or not answered yet
        dx, dy = max(3, min(w // 8, 12)), max(3, min(h // 7, 8))
        for at in ((x + dx, middle[1]), (x + w - 1 - dx, middle[1]), (middle[0], y + h - 1 - dy), (middle[0], y + dy)):
            if not self.proved(item, (int(at[0]), int(at[1])), PLACE_S * 2 / 3, beside=beside):
                return int(at[0]), int(at[1])
        # Nowhere. A page that is busy most of the time looks the same for a moment (it has answered for the ground
        # beside the control and not yet for the control): the middle once more, for longer than such a page is busy.
        return middle if not self.proved(item, middle, 2 * PLACE_S, beside=beside) else None

    def click(self, hwnd: int, item: Any) -> bool:
        """NOT SENT: while ``SENT_CLICKS`` is False, which it is, this answers False at once (``last_why`` "off") and
        asks the app nothing. What follows is what the code below would do were it let on again; the third review
        found a case it does not hold in (a layer hidden from the accessibility tree, in another element than the
        control, gets the click), so none of it is a promise.

        A left click on ``item`` (``place``: its middle, as a rule), sent to its window alone as window messages:
        for a control whose own action does nothing. Only for the calendar's own controls (``may_click``) and only
        while the control is where it was read (``UIAElements.is_current``), and never while the page says that
        something else is on top of all of it. The pointer is moved there first (in that window's eyes; the
        real one stays), and ``POINT_S`` later the window must read the same twice, with no control or dialog that
        was not there before the move, and with no dialog open that the point is not in. Then the page itself must
        say that the control is on top there (``proved``), the button goes down, the page must say so again, and
        only then the button comes up. What came over the control between the first proof and the button going down
        got that button: it is not let go there, so nothing of what came is clicked. What comes in the few
        milliseconds between the second proof and the button coming up gets that alone: the page then sees a click on
        what the control and the newcomer are both in (the page itself), never on a control of the newcomer (in a
        real Chrome with a dialog coming and going every 2.4 s: 1 of 164 clicks sent, none on the dialog). False: no
        click was made, and ``last_why`` says which it was ("other", "moved", "unread", "changing", "dialog",
        "unproven", "covered", "let go", "not sent", "off")."""
        self.last_to = self.last_why = ""
        x, y, w, h = item.screen_rect

        def held(why: str) -> bool:
            self.last_why = why
            return False

        if not SENT_CLICKS:
            return held("off")  # Voxling sends no clicks into a window: nothing is asked, moved or posted
        if not may_click(item, events.NOW().date()):
            return held("other")
        if w <= 0 or h <= 0 or not self.uia.is_current(item):
            return held("moved")
        at = self.place(item)
        if at is None:
            return held("covered")  # the page has answered, and nowhere in the control is the control on top
        target = _click_target(int(hwnd), *at)
        if target is None:
            return held("not sent")
        before = self.face(hwnd)
        if before is None:
            return held("unread")
        if not _post(target[0], "move", target[1]):
            return held("not sent")
        time.sleep(POINT_S)
        first, second = self.face(hwnd), self.face(hwnd)
        if first is None or second is None:
            return held("unread")
        if first != second or first[0] - before[0] or len(first[1]) > len(before[1]):
            return held("changing")  # something came, or the window is still drawing: nothing is sent into that
        if any(not (rx <= at[0] < rx + rw and ry <= at[1] < ry + rh) for rx, ry, rw, rh in first[1]):
            return held("dialog")  # a dialog is open, and the control is not in it
        if not self.uia.is_current(item):
            return held("moved")
        down: list[bool] = []
        why = self.proved(item, at, PROVE_S, beside=self.near, then=lambda: down.append(_post(target[0], "down", target[1])))
        if why:
            return held(why)
        if down != [True]:
            return held("not sent")
        time.sleep(0.03)  # the window takes the message before the page is asked again
        up: list[bool] = []
        # Once is enough here: the sooner the button comes up after the page said so, the less can come between.
        if self.proved(item, at, HOLD_S, times=1, beside=self.near, then=lambda: up.append(_post(target[0], "up", target[1]))) \
                or up != [True]:
            _post(target[0], "cancel", 0)
            return held("let go")
        self.last_to = target[2]
        return True

    def parents(self, item: Any, limit: int = 6) -> list[tuple[str, str]]:
        """(role, name) of what ``item`` is inside of, the nearest first; [] when the app does not tell. Reads only."""
        try:
            return list(self.uia.parents(item, limit))
        except Exception:  # noqa: BLE001
            return []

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
# The way that opened the Calendar view ("calendar"), moved it to another day ("move") or changed its view ("view")
# last, by whose calendar it is (``_app_key``: the program and the site, so that Teams and the new Outlook each have
# their own). It comes first the next time, while Voxling runs: a press that does nothing costs ``WAY_S`` each time.
_WORKED: dict[tuple[str, str], str] = {}
# A view a look changed and kept, because it shows the event that was asked for (the Day view, where a week folds
# events of one time): by the window and the program it belongs to, (the view it had, the view it was left in, when,
# the day that was asked). The next look there at that day that has no event to show (the one after Delete) puts the
# calendar back, unless the user chose another view meanwhile. By the window, not by who looked: every job step and every check has hands of its own
# (the second review: the view stayed changed after Delete, because the look after it was another object's).
# With no day: a view a look set and could not put back in its time. The next look there puts it back before it
# searches, whatever day it asks about.
_KEPT: dict[tuple[int, str], tuple[str, str, float, str]] = {}


def _kept(hwnd: int, new: tuple[str, str, float, str] | None = None, *, drop: bool = False) -> tuple | None:
    """The view that was kept in a window by a look; ``new`` sets it, ``drop`` forgets it."""
    try:
        key = (int(hwnd), str(APP_OF(hwnd) or ""))
    except Exception:  # noqa: BLE001 - a window that went away
        return None
    now = time.monotonic()
    for old in [k for k, v in _KEPT.items() if now - v[2] > KEPT_S]:
        del _KEPT[old]
    if new is not None:
        _KEPT[key] = new
    elif drop:
        _KEPT.pop(key, None)
    return _KEPT.get(key)


def _exe_of(hwnd: int) -> str:
    """The program a window belongs to ("ms-teams.exe"), "" when it can't be told."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes as W

    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    k.OpenProcess.argtypes, k.OpenProcess.restype = [W.DWORD, W.BOOL, W.DWORD], W.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
    k.CloseHandle.argtypes = [W.HANDLE]
    pid = W.DWORD(0)
    if not u.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid)) or not pid.value:
        return ""
    handle = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        name, size = ctypes.create_unicode_buffer(520), W.DWORD(520)
        if not k.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return ""
        return name.value.replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    finally:
        k.CloseHandle(handle)


APP_OF: Callable[[int], str] = _exe_of


def _app_key(hwnd: int, page: Any) -> str:
    """Whose calendar a window shows, for ``_WORKED``: its program and, for a page, its site. Kinds, never a title."""
    from urllib.parse import urlsplit

    try:
        exe = str(APP_OF(hwnd) or "")
    except Exception:  # noqa: BLE001 - a window that went away
        exe = ""
    try:
        host = urlsplit(str(getattr(page, "url", "") or "")).hostname or ""
    except ValueError:
        host = ""
    return f"{exe}|{host}"


class _Stopped(Exception):
    pass


class _Held(Exception):
    """Something is open over the calendar (``_Looker.modal``): the look presses nothing more."""

    def __init__(self, kind: str, after_click: bool = False, after_link: bool = False) -> None:
        super().__init__(kind)
        self.kind, self.after_click, self.after_link = kind, after_click, after_link

    def why(self) -> str:
        what = {"dialog": "a dialog is open in that window", "window": "another window of the app is open over it",
                "form": "a form is open there", "question": "a question is open there",
                "box": "a message or a list is open over the page there",
                "gone": "the calendar does not show any more"}.get(self.kind, "something is open there")
        if self.after_link:
            # Voxling's own doing: the user is told that, and not that "a dialog is open" as if it had been there.
            return ("Teams showed a message when Voxling asked for its calendar with Teams' own link, so nothing more "
                    "was pressed; the message is still open there")
        if self.after_click:
            return f"{what} since Voxling clicked a button of the calendar, so nothing more was pressed"
        return f"{what}, and Voxling presses nothing behind it"


class _Late(Exception):
    """The look's time is over: what is left of it is not enough for one more reading of the window."""


class _Looker:
    def __init__(self, reader: Any, hwnd: int, title: str, day: date, at: str, *, page_only: bool, seconds: float,
                 fresh: bool, today: date, stop: threading.Event | None, was: Spot | None = None,
                 show_only: bool = False) -> None:
        self.r, self.hwnd, self.title, self.day, self.at = reader, hwnd, title, day, at
        self.page_only, self.fresh, self.today, self.show_only = page_only, fresh, today, show_only
        self.stop, self.was = stop, was
        self.end = time.monotonic() + seconds  # until when the look searches
        # ... and when it has to be back. A limit is a limit (the second review: a look of 9 s took 14.5 s where a
        # reading takes 1.6 s, and a make of 25 s took 26): nothing is read that would not be read by then
        # (``read``), and what the look changes it changes only while there is time to put it back (``owe``).
        self.hard = self.end
        self.owed = 0.0  # seconds of the search kept back for putting back what the look changed
        self.read_long = 0.0  # how long one reading takes here: the longest of the last few
        self.step_long = 0.0  # how long a press takes to show here: the longest seen in this look
        self.first_was: date | None = None  # the first day the calendar showed when the look first read it
        self.unit_first = ""  # ... and its view then
        self.unit_tried = ""  # the view it had when another one was asked for that took the press and had not shown
        self.late_switch = False  # the last view that was asked for: the page changed, and the view did not show in time
        self.stuck = False  # two ways of moving it showed nothing: no more moves are sent in this look
        self.slow_s = 0.0  # a move that showed only after another one was sent: how long after its own press
        self.unseen = False  # a move was sent that had not shown, and the look could not wait for it to the end
        self.read_at = 0.0  # when the window was read last
        # Clicks are counted like time: none is sent into something that takes clicks to get out of again unless those
        # are left of the request's ``CLICKS_REQUEST`` (the second review's probes: a check went into the Day view on
        # its last click and stayed there; a make turned the calendar away on its last one).
        self.way_in = 0  # while the look is on a way that has to be gone back: the clicks it takes there and back
        self.way_in_ok = False  # ... and they were there when its first click was sent
        self.back_clicks = 0  # clicks kept for putting back the view the look set
        self.linked = False  # the Calendar's own link was handed to the app in this look
        self.before: set[tuple] = set()  # the entries on the page when the calendar was last moved: place and times
        self.others: set[tuple] = set()  # (day, HH:MM) of events of that title on other days of the pages of the asked day
        self.others_by: set[str] = set()  # how their days were told (``titled``)
        self.before_at = 0.0  # since when one of them is read as the event that was asked for
        self.facts: dict[str, Any] = {"step": "read", "reads": 0, "moves": 0}
        self.entries: set[tuple[str, str]] = set()
        self.names: set[str] = set()  # every name the day's pages had
        self.page: Any = None
        self.view: View | None = None
        self.app: str | None = None  # whose calendar this is (``_app_key``), once a page was read
        self.pressed_day_view = False
        self.reloaded = False
        self.fold: dict[str, int] = {}  # ``folds`` of the pages that were looked through, the most of each
        self.clicks: Counter = Counter()  # clicks sent, by place
        self.sent = 0  # clicks sent in this look
        try:
            self.windows_were = frozenset(h for h, _owned in APP_WINDOWS(hwnd))  # the app's other windows over this one
        except Exception:  # noqa: BLE001 - a window that went away
            self.windows_were = frozenset()
        self.lost_at = 0.0  # when the last move was sent that the calendar was not seen to make
        self.unit_was = ""  # the view the look changed away from ("week"); "" when it changed none
        self.list: tuple | None = None  # the list of views the look opened and has not seen shut again
        self.began = time.monotonic()
        self.marks: list[str] = []  # the look's timeline (``note``): times, counts and signs, never a name
        self.noted: tuple[float, bool | None] = (-9.0, None)  # the last reading that was noted: when, and what it showed

    # -- small steps

    def left(self) -> float:
        return self.end - time.monotonic()

    def wait(self, seconds: float) -> None:
        if self.stop is not None and self.stop.wait(seconds):
            raise _Stopped
        if self.stop is None:
            time.sleep(seconds)

    def owe(self, seconds: float) -> None:
        """Keep ``seconds`` of the search back for putting something back (a view, the day); negative gives them back."""
        self.owed += seconds
        self.end -= seconds

    def step_s(self) -> float:
        """What one press costs here until a reading shows what it did: the longest seen in this look, or a guess from
        how long a reading takes."""
        return min(MOVE_S + WAY_S, max(self.step_long, 2 * self.read_long + READ_GAP_S, min(0.3, MOVE_S)))

    def undo_s(self) -> float:
        """What putting a view back costs here, at most ``TIDY_S``: two presses (a list is opened, an item is chosen)
        and the readings around them; a second at least, since nothing is pressed in a look's last half second."""
        return min(TIDY_S, max(1.0, 2 * self.step_s() + 3 * self.read_long + READ_GAP_S))

    def read(self) -> bool:
        began = time.monotonic()
        if self.read_long and began + self.read_long > self.hard:
            raise _Late  # it would not be read by the time the look has to be back
        self.page = self.r.page(self.hwnd, self.page_only)
        self.view = view_of(self.page, self.today)
        f = self.facts
        f["reads"] += 1
        self.read_at = time.monotonic()
        took = self.read_at - began
        self.read_long = max(took, 0.7 * self.read_long)
        if self.first_was is None and self.view is not None and self.view.first is not None:
            self.first_was, self.unit_first = self.view.first, self.view.unit
        f["read_s"] = round(f.get("read_s", 0.0) + took, 1)  # a slow window shows here
        f["items"], f["out_of_view"] = len(self.page.items), len(self.page.offscreen)
        f["view"] = (self.view.unit or "?") if self.view else "none"
        f["dated"] = bool(self.view and self.view.first)
        f["cut"] = self.page.cut
        ok = not self.page.error and bool(self.page.items)  # a page that is redrawing can come back empty
        if not ok:
            f["unread"] = f.get("unread", 0) + 1
        elif self.app is None:
            self.app = _app_key(self.hwnd, self.page)
        return ok

    def until(self, ready: Callable[[], bool], seconds: float) -> bool:
        end = min(self.end, time.monotonic() + seconds)
        while True:
            try:
                if self.read() and ready():
                    return True
            except _Late:
                return False  # no time for one more reading: what was waited for did not come in time
            if time.monotonic() >= end:
                return False
            self.wait(READ_GAP_S)

    def match(self) -> Match | None:
        on_page = [i.name for i in self.page.items if is_entry(i)]
        self.entries.update((name, "") for name in on_page)
        if self.view is None:
            return None
        self.names.update(i.name for i in self.page.items if i.role not in ("field", "combobox", "document", "window"))
        for kind, count in folds(self.page, self.day, bool(self.at)).items():
            self.fold[kind] = max(self.fold.get(kind, 0), count)
        best = find_entry(self.page, self.view, self.title, self.day, self.at)
        if self.view.covers(self.day):
            for one in titled(self.page, self.view, self.title):
                if one["day"] != self.day.isoformat():
                    self.others.add((date.fromisoformat(one["day"]) if one["day"] else None, one["at"]))
                    self.others_by.add(one["by"])
        self.note(best is not None and best.kind == "found", len(on_page))
        return best

    def note(self, shown: bool | None, count: int = 0) -> None:
        """One mark of the look's timeline, for the log of a look after Save or Delete (``look``): a reading of the
        asked day's view as "2.4-6" (2.4 s into the look the event was not on the page, which had 6 events; "+" when
        it was), a press or a click the look sent as "5.8>" (``shown`` None). Readings about a second apart, the first
        one after every press, and every one that differs from the one before. On 24 Dec 2026 the real Teams showed a
        new event about ten seconds after Save, after the week had been left and come back to twice: these marks say
        whether an event comes with time or with the calendar being drawn anew."""
        at = time.monotonic() - self.began
        if shown is None:
            mark = f"{at:.1f}>"
            self.noted = (-9.0, None)
        else:
            if self.view is None or self.view.first is None or not self.view.covers(self.day):
                return  # other days: not a reading of the asked day
            if shown == self.noted[1] and at - self.noted[0] < 0.9:
                return
            mark = f"{at:.1f}{'+' if shown else '-'}{count}"
            self.noted = (at, shown)
        if len(self.marks) < WATCH_MARKS:
            self.marks.append(mark)
        elif len(self.marks) == WATCH_MARKS:
            self.marks.append("...")

    def hides(self) -> bool:
        """Can an event of the day be one that this view does not show? A month hides them; so does a "+2 more" that
        is not proven to be elsewhere (``folds``)."""
        f = self.facts
        if self.fold.get("all"):
            f["more"] = " ".join(f"{k} {v}" for k, v in self.fold.items() if v)
        return (self.view is not None and self.view.unit == "month") or self.fold.get("on_day", 0) > 0

    def out(self, state: str, why: str = "", match: Match | None = None, in_view: bool = False) -> Look:
        self.facts["entries"] = len(self.entries)
        others = tuple(sorted(self.others, key=lambda spot: (spot[0] or date.min, spot[1]))) if state == "absent" else ()
        if others:
            # Counts and kinds only. What the real Teams in a browser gave on 24 Dec 2026: "not there", and one event
            # of exactly that title on the page, which nothing said.
            self.facts["titled_elsewhere"] = len(others)
            self.facts["titled_by"] = ",".join(sorted(self.others_by))
        return Look(state, why, match, in_view, len(self.entries), self.facts, frozenset(self.names), elsewhere=others)

    def ways(self, what: str) -> list[str]:
        """How a control of the calendar can be pressed here: "press" (its own action), then "click" (a click sent to
        the window, where the reader can): the click is for a control whose own action was seen to do nothing. The
        way that was seen to work last in this app comes first. While ``SENT_CLICKS`` is False, which it is, there
        are the control's own actions alone: "press", and for a control of the calendar's views "open" too (its own
        ExpandCollapse, ``WindowReader.expand``: what a button that opens a list takes in a real browser)."""
        out = ["press"]
        if what == "view" and callable(getattr(self.r, "expand", None)):
            out.append("open")  # the control's own "open", for a button that opens the list of views
        if what == "calendar":
            # The Calendar button's other own actions, each one where the control lists it: a button that stays
            # pressed lists no Invoke in a Chromium page, and its default action answers "done" for nothing.
            out += [way for way, name in (("toggle", "toggle"), ("select", "select"), ("open", "expand"))
                    if callable(getattr(self.r, name, None))]
        if SENT_CLICKS and callable(getattr(self.r, "click", None)):
            out.append("click")
        first = _WORKED.get((self.app or "", what)) or ""
        if first in out:
            out.remove(first)
            out.insert(0, first)
        return out

    def worked(self, what: str, way: str) -> None:
        _WORKED[(self.app or "", what)] = way

    def in_the_way(self) -> str:
        """What the page that was read shows open over the calendar: "form", "question", or "" when nothing."""
        if self.page is None:
            return ""
        if form_open(self.page):
            return "form"
        found = question_found(self.page, getattr(self.r, "parents", None))
        if found:  # what was weighed, in counts: for the log, and for the check
            self.facts["question"] = "pairs {pairs} over {over} in_rows {in_rows} asked {asked}".format(**found) + (
                " held {w}x{h} covers {covers}".format(**found) if found["held"] else "")
        return "question" if found.get("held") else ""

    def modal(self) -> str:
        """What is open over the calendar, told by what it is and not by what its buttons are called: "dialog" (an
        element that says it is a dialog or an alert dialog, a window inside the window), "window" (another window of
        the app over this one: one it owns, or one that was not there when the look began), "form" (a new event's
        form), "question" (two buttons that answer one, for an app whose question says nothing of what it is), "box"
        (a message or a list that says nothing of what it is and lies over something of the page: ``box_found``).
        "" when nothing is. While something is, the look presses nothing: a press behind something open can answer a
        question the user has not read. What held is in the facts (``held``, and for a box ``box``: its shape, size
        and what it covers, in kinds and counts)."""
        page = self.page
        ask = getattr(self.r, "dialogs", None)
        told = ask(self.hwnd, self.page_only) if callable(ask) else None
        if told:
            return "dialog"
        # Where the app itself can't be asked: a window inside the window, as the page that was read names it. (Asked,
        # the app tells a dialog of the page from a bar of the browser's own frame; the names alone do not.)
        if told is None and page is not None and any(
                i.role == "window" and i.n not in page.offscreen and i.screen_rect[2] >= 40 and i.screen_rect[3] >= 30
                for i in page.items):
            return "dialog"
        try:
            others = APP_WINDOWS(self.hwnd)
        except Exception:  # noqa: BLE001 - a window that went away
            others = frozenset()
        if any(owned or h not in self.windows_were for h, owned in others):
            return "window"
        kind = self.in_the_way()
        if kind or page is None:
            return kind
        box = box_found(page, self.today)
        if not box.get("held"):
            return ""
        self.facts["box"] = "{shape} {w}x{h}, covers events {e} controls {c} other {o}".format(
            shape=box["shape"], w=box["w"], h=box["h"], e=box["covers"]["events"], c=box["covers"]["calendar_controls"],
            o=box["covers"]["other"])
        return "box"

    def clear(self, seconds: float = 1.0) -> str:
        """``modal``, after giving what is open ``seconds`` to go (a dialog that is just closing)."""
        end = min(self.end, time.monotonic() + seconds)
        while True:
            kind = self.modal()
            if not kind or time.monotonic() >= end:
                return kind
            self.wait(READ_GAP_S)
            self.read()

    def clicks_sent(self) -> int:
        """Clicks sent in this request of the user's; in this look when no request is known."""
        return int(_REQUEST["sent"]) if _REQUEST["open"] else self.sent

    def hit(self, item: Any, way: str, target: Any = None) -> bool | None:
        """One press of a control of the calendar, the way asked. As ``WindowReader.press`` answers. Nothing is
        pressed or clicked while something is open over the calendar (``modal``): the look ends there (``_Held``).
        Every press of a look comes through here. A control is only pressed when it is one of the calendar's own, by
        its name (``may_click``) and its place (``click_place``); ``press_held`` says which of the two kept a press
        back. No click is sent at all while ``SENT_CLICKS`` is False. Were it True: a click only to such a control, at most ``CLICKS_AT`` times at one place in a look and ``CLICKS_REQUEST`` times in one
        request; ``click_held`` says which of these kept one back (a kind). After a click the page is read before
        anything else: when something opened, or the calendar that showed is gone, the look ends there too."""
        f = self.facts
        kind = self.clear()
        if kind:
            f["held"] = kind
            raise _Held(kind)
        # Only the calendar's own controls, where the calendar has them: a press of UI Automation goes to whatever
        # carries the name, a tab of a channel called Calendar or the "Next week" of a card as well.
        refused = ("other" if not may_click(item, self.today) else
                   "place" if not click_place(self.page, item, self.today, listed=self.list is not None,
                                              first_only=way == "click") else "")
        if way != "click":
            if refused:
                f["press_held"] = refused
                return False
            # ``target``: something that wraps the control at its own place, or that it wraps there (``kin``): judged
            # as the control it belongs to, and acted on with one of its own actions.
            act = {"press": "press", "open": "expand", "toggle": "toggle", "select": "select"}.get(way.split()[-1])
            if way.split()[-1] == "key":
                got = self._by_key(item)
            elif act is None or not callable(getattr(self.r, act, None)):
                return False
            else:
                got = getattr(self.r, act)(target if target is not None else item)
            if got is not False:
                self.note(None)
            return got
        if not SENT_CLICKS:
            f["click_to"], f["click_held"] = "not sent", "off"
            return False
        x, y, w, h = item.screen_rect
        at = (int(x + w // 2) // 8, int(y + h // 2) // 8)
        need = self.way_in if self.way_in and not self.way_in_ok else 1 + self.back_clicks
        held = ("other" if not may_click(item, self.today) else
                "place" if not click_place(self.page, item, self.today, listed=self.list is not None) else
                "often" if self.clicks[at] >= CLICKS_AT else "many" if self.clicks_sent() >= CLICKS_REQUEST else
                "back" if self.clicks_sent() + need > CLICKS_REQUEST else "")
        if not held:
            had = self.view is not None
            if self.r.click(self.hwnd, item):
                self.way_in_ok = bool(self.way_in)
                self.clicks[at] += 1
                self.sent += 1
                if _REQUEST["open"]:
                    _REQUEST["sent"] += 1
                f["click_to"] = str(getattr(self.r, "last_to", "") or "?")
                f["clicks"] = self.sent
                self.note(None)
                self.wait(READ_GAP_S)  # what the click did, before anything else is pressed
                self.read()
                kind = self.modal()
                if not kind and had and self.view is None and not self.until(lambda: self.view is not None, 1.0):
                    kind = "gone"  # a calendar showed, and after the click none does: another view than was asked for
                if kind:
                    f["held"] = "after a click, " + kind
                    raise _Held(kind, after_click=True)
                return True
            held = str(getattr(self.r, "last_why", "") or "not sent")
        f["click_to"], f["click_held"] = "not sent", held
        return False

    def _by_key(self, item: Any) -> bool | None:
        """The keyboard for a button that takes none of its own actions: the focus put on it by UI Automation, and
        Space posted to its window when two readings in a row say that the focus is on this very button. Not sent
        while ``SENT_KEYS`` is False. False when it was not sent; ``key_held`` says why (a kind)."""
        f = self.facts
        if not SENT_KEYS or not all(callable(getattr(self.r, name, None)) for name in ("focus", "focused", "key")):
            f["key_held"] = "off"
            return False
        if self.r.focus(item) is False:
            f["key_held"] = "no focus"
            return False
        self.wait(GAP_KEY_S)
        self.read()  # a fresh reading: nothing may have opened with the focus
        kind = self.modal()
        if kind:
            f["held"] = kind
            raise _Held(kind)
        if self.r.focused(item) is not True:
            f["key_held"] = "focus elsewhere"
            return False
        if not self.r.key(item, "space"):
            f["key_held"] = str(getattr(self.r, "last_why", "") or "not sent")
            return False
        f["keys"] = f.get("keys", 0) + 1
        return True

    def held_why(self) -> str:
        """Why a click was held back, for the answer: the user can close what is in the way and ask again."""
        return {"covered": "; no click was sent to it, because something else is on top of it",
                "dialog": "; no click was sent to it, because a dialog is open there",
                "changing": "; no click was sent to it, because the window was changing",
                "unproven": "; no click was sent to it, because the app did not say in time what is on top of it",
                "let go": "; a click on it was broken off, because something came over it",
                "place": "; no click was sent to it, because it is not where the calendar's own button is",
                "often": "; no more clicks were sent to it",
                "back": "; no click was sent to it, because none would be left to put the calendar back as it was",
                "many": "; no more clicks were sent in this request"}.get(str(self.facts.get("click_held") or ""), "")

    def switch(self, item: Any, done: Callable[[], bool]) -> str:
        """A control of the calendar's views, pressed its own way and then, where that changed nothing, clicked (a
        button that opens a list takes the press of UI Automation in a real browser and opens nothing). Each way has
        ``WAY_S`` to change the page; a page that changed has ``MOVE_S`` in all to get where it was sent, and nothing
        more is pressed in it. The way that did it, "" when none did."""
        self.late_switch = False
        for way in self.ways("view"):
            if self.left() < 0.5:
                break
            was = _shape(self.page)
            began = time.monotonic()
            if self.hit(item, way) is False:
                continue
            if not self.until(lambda: done() or _shape(self.page) != was, WAY_S):
                continue  # this way did nothing at all
            if done() or self.until(done, max(0.2, MOVE_S - (time.monotonic() - began))):
                self.step_long = max(self.step_long, time.monotonic() - began)
                self.worked("view", way)
                return way
            self.late_switch = True  # it took the press, and may show what was asked for yet
            return ""
        return ""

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
        self.put_back_first()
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
            # may be behind the fold, and no waiting shows it. Never after Delete (``was``): there the wait is what
            # tells an event that is gone from one that the app took off the page and puts back when its server says
            # no, and a fold on the day must not cut it short.
            best = self.settled_match(self.first_wait(), unfolded=again or self.was is not None)
            found = best is not None and best.kind == "found"
            if not again and best is None and self.left_its_place():
                f["step"] = "place"
                return self.out("absent")
            if not found and not again and self.folded():
                # Some of that day's events may be folded away in this view: the Day view lays them side by side.
                # There first, before any more of the look's time goes into a view that cannot show the event; and
                # "not there" is never said of a view that may hide events of the day.
                moved = self.unfold()
                if moved:
                    return self.out("unknown", moved)
                if self.view is not None and self.view.unit == "day":
                    continue
            if self.fresh and not found:  # once in a look (``reload``), in whichever view
                lost, turned = self.reload()
                if lost:
                    return self.out("unknown", lost)
                if turned:  # its days were drawn anew: a moment for them; without a turn there is nothing to wait for
                    f["step"] = "entry"
                    best = self.settled_match(FRESH_S / 2, unfolded=again)
                    if not again and (best is None or best.kind != "found") and self.folded():
                        # The days that were drawn anew fold some of the day away (the new event behind another one
                        # of that time, say): the Day view now, not after a scroll through a week that can't show it.
                        moved = self.unfold()
                        if moved:
                            return self.out("unknown", moved)
                        if self.view is not None and self.view.unit == "day":
                            continue
            unread = ""
            if best is None or best.kind != "found":
                # Also in a view that may hide events of the day and has no Day view, where "not there" can not be
                # the answer: an event that the page only lists once its hours are in view is found by this scroll
                # and by nothing else.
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

    def put_back_first(self) -> None:
        """A view that an earlier look set and could not put back in its time (``tidy``) is put back before this one
        searches, while the calendar is still in it: in a Day view a day in another week is seven presses away, and
        the user's week would stay gone. Not for a day that is only to be shown."""
        kept = _kept(self.hwnd)
        if kept is None or kept[3] != "" or self.show_only:
            return
        _kept(self.hwnd, drop=True)
        if self.view is None or self.view.unit != kept[1]:
            return  # in another view than it was left in: the user chose that one
        if self.left() < self.undo_s() + self.step_s() or not self.back_to(kept[0]):
            _kept(self.hwnd, kept)  # still to do
            return
        self.facts["view_first"] = "put back"

    def first_wait(self) -> float:
        """How long the day's entries are waited for before anything else is tried. After Save half of ``FRESH_S``,
        and no longer than leaves the turn away and back its time (``2 * MOVE_S``): from the chat, where opening the
        calendar took the first seconds, the wait took what the turn needed, and an event that only shows once its
        week is drawn anew was found two looks later."""
        first = FRESH_S / 2 if self.fresh else SETTLE_S
        if self.fresh and not self.reloaded:
            # Without the turn (``FRESH_TURN``) only what comes after the wait keeps its time: a scroll through the day.
            first = max(SETTLE_S, min(first, self.left() - (2 * MOVE_S if FRESH_TURN else 2.0)))
        return first

    def folded(self) -> bool:
        """A view of several days that may fold some of the asked day's events away."""
        return self.view is not None and self.view.unit not in ("day", "month") and self.hides()

    def unfold(self) -> str:
        """To the Day view, on the day asked about. "" also when there is no way to that view (the view is as it was
        then); else why the day could not be reached in it."""
        unit = self.view.unit if self.view is not None else ""
        if self.pressed_day_view or not unit:
            return ""
        self.facts["folded"] = unit
        if not self.day_view():
            return ""
        self.fold = {}
        return self.go_to_day()

    def reload(self) -> tuple[str, bool]:
        """One step away from the days that show, and back. A calendar that drew them before the event was saved may
        not draw the event until it draws them again: on 24 Dec 2026 the real Teams did not show a new event on its
        day for the seven seconds of the look after Save, and showed it once the week had been left and come back to.
        Both ways are moves like any other (``go_to_day``): the other days are seen to show before it turns back, and
        the asked day is seen to show before anything is answered. It is only turned while the look has time for both
        ways, and the way back is kept back while it is away; not at all once a move showed nothing in this look.
        (why the calendar is not back on the day, "" when it is; whether it was turned and came back)."""
        view, f = self.view, self.facts
        if self.reloaded or view is None or view.first is None or view.unit not in ("day", "week", "work week", "month"):
            return "", False
        if not FRESH_TURN:
            f["reloads"] = "off"
            return "", False
        if (view.next if view.next is not None else view.prev) is None:
            return "", False
        if self.stuck or self.lost_at:
            f["reloads"] = "not moved again"  # a move showed nothing: the calendar is not turned on top of that
            return "", False
        if self.ways("move")[0] == "click" and self.clicks_sent() + 2 > CLICKS_REQUEST:
            f["reloads"] = "no clicks left"  # one to turn away and one to come back: not away without the way back
            return "", False
        home_s = self.step_s() + READ_GAP_S  # the way back, kept back while it is away
        if self.left() < max(MOVE_S, 2 * self.step_long) + home_s:  # both ways, inside the look's own time
            f["reloads"] = "no time"
            return "", False
        self.reloaded = True
        f["reloads"] = 1
        back = view.next is None
        other = _month_start(view.first, -1 if back else 1) if view.unit == "month" else \
            view.first + timedelta(days=(-1 if back else 1) * (1 if view.unit == "day" else 7))
        self.owe(home_s)
        self.way_in, self.way_in_ok = 2, False  # by clicks, should it take clicks: one away and one back
        try:
            away = self.go_to_day(other)
        finally:
            self.owe(-home_s)
            self.way_in = 0
        if away:
            f["reloads"] = "lost"
        home = self.go_to_day()
        return home, not away and not home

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

    def by_link(self) -> bool:
        """The Teams app's Calendar by its own link (``CALENDAR_LINK``), handed to the new Teams itself as the link of
        a new event's form is: nothing is pressed and nothing is clicked. True only when a reading then shows a
        calendar. A Teams that does not take the link is not handed it again while Voxling runs, and no Teams is handed
        it twice in one request. Not while something is open over the window, not while Teams has another window
        open (a meeting, a call), and never in a browser: there the link would load Teams anew in the user's tab, and
        end a meeting or lose a form that is open in it. When something is open after the link that was not open
        before it, that is Teams' answer to the link: the look ends and says so (``_Held``, ``after_link``)."""
        f = self.facts
        app = self.app or ""
        if not CALENDAR_LINK or self.page_only or app.split("|")[0] != "ms-teams.exe" or _WORKED.get((app, "link")) == "no" \
                or self.left() < LINK_S + 1.0 or self.modal():
            return False
        if self.linked or (_REQUEST["open"] and _REQUEST["link"]):
            f["calendar_link"] = "handed before"  # once in a request: a link that did not open it is not handed again
            return False
        try:
            others = APP_WINDOWS(self.hwnd)
        except Exception:  # noqa: BLE001 - not known: then the link is not handed
            others = frozenset({(0, False)})
        if others:
            # Another window of Teams is open: a meeting or a call. What Teams does with a link then is not known,
            # and a call is not what a look may disturb.
            f["calendar_link"] = "another window"
            return False
        self.linked = True
        if _REQUEST["open"]:
            _REQUEST["link"] = True
        try:
            progid = str(events.TEAMS_APPS().new_progid or "")
            sent = bool(progid) and bool(events.OPEN_IN_TEAMS(CALENDAR_LINK, progid)[0])
        except Exception:  # noqa: BLE001 - no Teams that takes links here
            sent = False
        if not sent:
            f["calendar_link"] = "not sent"
            _WORKED[(app, "link")] = "no"
            return False
        self.note(None)
        was = _shape(self.page)
        # A Teams that was seen to show its calendar late for the link gets that time at once, with nothing pressed.
        late = LATE_S if _WORKED.get((app, "link")) == "late" else 0.0
        shown = self.until(lambda: self.view is not None or bool(self.modal()), LINK_S + min(late, max(0.0, self.left() - LINK_S - 1.0)))
        kind = self.modal()
        if kind:
            # Nothing was open when the link was handed, and something is now: Teams' own answer to the link (an
            # error, a question). The look ends here and says whose doing it is.
            f.update(calendar_link="a message", held="after the link, " + kind)
            _WORKED[(app, "link")] = "no"
            raise _Held(kind, after_link=True)
        if shown and self.view is not None:
            f.update(calendar_link="view", calendar_way="link", calendar_ways="link:view")
            _WORKED[(app, "link")] = "yes"
            return True
        f["calendar_link"] = "changed" if _changed(was, _shape(self.page)) else "same"
        _WORKED[(app, "link")] = "no"
        return False

    def open_calendar(self) -> str:
        """The Calendar view from whatever view the app shows, with its own Calendar button: "" when a calendar shows,
        else why not, in one sentence. A way of pressing is only believed when the window changed: on 24 Dec 2026 the
        button was pressed five times, the window stayed as it was, and each time five seconds were waited for a
        calendar. The real Teams' button takes the press of UI Automation and does nothing, in its app and in a browser
        (the first two checks against it), as Gmail's attach button does. So the Teams app is first handed the
        Calendar's own link (``by_link``: nothing is pressed or clicked for it). Then each way gets ``WAY_S`` to change
        the window: the button's own action (whatever the control offers: Invoke, its default action, Select, Toggle,
        Expand, each asked for by itself too: a press that the control answers "done" for is not tried further by
        the hands), on a second button too when the window has two that can be it; then the same on what wraps the
        button at its own place and on what it wraps there (``WindowReader.kin``). A Teams that was handed its link
        and still shows no calendar is given ``LATE_S`` more at the end, with nothing pressed: its calendar's first
        drawing took about ten seconds on 24 Dec 2026. No key is sent (``SENT_KEYS``). No click is sent to the window
        (``SENT_CLICKS``); where neither the link nor the button's own action opens the view, the look ends "not
        known" and says that it could not be opened without clicking. In a browser there is the button's own action
        only: the Calendar's own address would load Teams anew in the user's tab. A window that
        changed is given ``OPEN_S`` to show its days, and nothing more is pressed in it. "Opened" is only ever said of
        a reading that shows a calendar."""
        f = self.facts
        found = calendar_buttons(self.page)
        f["calendar_button"] = bool(found)
        if not found:
            return "its Calendar view is not showing, and Voxling found no Calendar button to open it"
        if self.fresh:
            self.steady()
            if self.view is not None:
                return ""
        tried: list[str] = []
        done: list[str] = []  # the ways that went through to the app
        changed = False
        own = 0  # the control's other own actions that were tried, its wrappers' included
        on = ""  # the way after which the control said that it is on (taken, with no calendar showing yet)
        state = getattr(self.r, "state", None)

        def says(item: Any) -> str:
            """"on" / "off" where the control says whether it is switched on or selected, else ""."""
            try:
                return str(state(item) or "") if callable(state) else ""
            except Exception:  # noqa: BLE001 - "can not tell"
                return ""

        def one(button: Any, way: str, target: Any = None) -> bool:
            """One way on one button: True when a calendar shows after it."""
            nonlocal changed, own, on
            was = _shape(self.page)
            switch = way.split(" ")[-1] in ("toggle", "select")
            subject = button if target is None else target
            if switch and says(subject) == "on":
                # It is on already, and no calendar shows (it may still be drawing): a Toggle would switch it off.
                tried.append(f"{way}:is on")
                return False
            got = self.hit(button, way, target)
            if way == "press":
                f["calendar_press"] = {True: "ok", None: "raised", False: "refused"}[got]
                f["press_via"] = str(getattr(self.r, "last_via", "") or "?")
            if got is False:
                tried.append(f"{way}:{'held' if way == 'click' else 'refused'}")
                return False
            done.append(way)
            if way not in ("press", "click"):
                own += 1  # one that the control does not list costs nothing, and is not counted
            first = min(WAY_S, OPEN_S) if way in ("press", "click") else OWN_WAY_S
            if self.until(lambda: self.view is not None or _changed(was, _shape(self.page)), first) and self.view is None:
                self.until(lambda: self.view is not None, OPEN_S)
            if self.view is None and switch and not _changed(was, _shape(self.page)) and says(subject) == "on":
                # The control took it and says it is on now; its view has not shown yet (the real Teams' calendar
                # showed 1.2 s after Toggle). It is given its time, and nothing more is pressed: a second Toggle
                # would switch it off again, and a press somewhere else could take the view away.
                on = way
                tried.append(f"{way}:on")
                self.until(lambda: self.view is not None or bool(self.modal()), min(OPEN_S + LATE_S, max(0.0, self.left() - 1.0)))
            if self.view is not None:
                f.update(calendar_ways="+".join([*tried, f"{way}:view"]), calendar_way=way)
                self.worked("calendar", way)
                return True
            changed = bool(on) or _changed(was, _shape(self.page))
            if not on:
                tried.append(f"{way}:{'changed' if changed else 'same'}")
            return False

        remembered = _WORKED.get((self.app or "", "calendar")) or ""  # the way that opened it last in this app

        def wrappers() -> bool:
            """What wraps the button at its own place, and what it wraps there: a web page often draws one button as
            a box in a box, and only one of them takes an action (the real Teams' Calendar button took the press of
            UI Automation and did nothing, 24 and 25 Dec 2026). Each of them, by each of its own actions."""
            found = calendar_buttons(self.page)
            if not found or changed or not callable(getattr(self.r, "kin", None)) or self.left() < 1.0:
                return False
            button = found[0][0]
            # Another button or link that lies on the button is not the button ("Unpin" on a pinned app's button got
            # a press in a review's probe): one of them is asked only with the button's own name, or with none.
            kin = [k for k in list(self.r.kin(button))[:3]
                   if not (k.role in ("button", "link", "menuitem", "tab") and _flat(k.name) and _flat(k.name) != _flat(button.name))]
            f["calendar_kin"] = len(kin)
            plans = [(n, act) for n in range(len(kin)) for act in ("press", "toggle", "select", "open")]
            plans.sort(key=lambda plan: f"kin{plan[0]} {plan[1]}" != remembered)  # the one that worked last comes first
            for n, act in plans:
                if own >= OWN_TRIES or self.left() < 1.0 or changed:
                    break
                if one(button, f"kin{n} {act}", kin[n]):
                    return True
            return False

        if remembered.startswith("kin") and wrappers():
            return ""
        order = self.ways("calendar")
        # What the button itself lists comes before everything else, the link too. The real Teams app's Calendar
        # button lists Toggle and no Invoke: Toggle showed the calendar after about a second, the press was answered
        # "ok" and did nothing, and the link showed no calendar in 12 s in any of its forms (25 Dec 2026,
        # real-teams-14-ways.json). A press is among these only where the button lists Invoke: a button that lists
        # none answers "done" to it and the page gets nothing (Chrome, Edge and Brave, the same day).
        listed = set(self.r.patterns(found[0][0])) if callable(getattr(self.r, "patterns", None)) else set()
        if listed:
            f["calendar_lists"] = "+".join(sorted(listed))
        first = [way for way, name in (("press", "Invoke"), *_OWN_PATTERNS) if name in listed and way in order]
        first.sort(key=lambda way: way != remembered)  # the one that worked last in this app before the others
        order.sort(key=lambda way: (way != remembered, way not in first))
        asked: set[str] = set()  # the ways the first button was asked for before the link
        for way in first:
            found = calendar_buttons(self.page)
            if not found or self.left() < 1.0 or changed:
                break
            button, how = found[0]
            f.update(calendar_tries=len(tried) + 1, calendar_by=how, calendar_role=button.role,
                     calendar_in_view=button.n not in self.page.offscreen)
            asked.add(way)
            if one(button, way):
                return ""
        if not changed and self.by_link():
            return ""
        for way in order:
            for index in (0, 1):
                found = calendar_buttons(self.page)  # as the window has them now: what was read before may be gone
                if index >= len(found) or self.left() < 1.0 or changed:
                    break
                if index == 0 and way in asked:
                    continue  # asked for before the link, and it did nothing
                button, how = found[index]
                if way not in ("press", "click") and own >= OWN_TRIES:
                    break
                f.update(calendar_tries=len(tried) + 1, calendar_by=how, calendar_role=button.role,
                         calendar_in_view=button.n not in self.page.offscreen)
                if one(button, way):
                    return ""
        if not remembered.startswith("kin") and wrappers():
            return ""
        found = calendar_buttons(self.page)
        if found and not changed and SENT_KEYS and self.left() >= 1.5 and one(found[0][0], "key"):
            return ""
        if self.linked and f.get("calendar_link") in ("changed", "same") and self.left() >= 1.5:
            # Teams was handed its Calendar link and has not shown a calendar yet. An app that draws its calendar
            # for the first time takes its time: this much more, and nothing is pressed meanwhile.
            began = time.monotonic()
            self.until(lambda: self.view is not None or bool(self.modal()), min(LATE_S, self.left() - 1.0))
            f["calendar_late_wait"] = round(time.monotonic() - began, 1)
            kind = self.modal()
            if kind:
                f["held"] = kind
                raise _Held(kind)
            if self.view is not None:
                f.update(calendar_ways="+".join([*tried, "late:view"]), calendar_way="late",
                         calendar_late_s=round(time.monotonic() - began, 1))
                if not own:
                    _WORKED[(self.app or "", "link")] = "late"
                else:  # an own action was taken before it: which of the two showed it is not known, so neither
                    _WORKED.pop((self.app or "", "link"), None)  # "late" nor "it takes no link" is remembered
                return ""
        f.update(calendar_ways="+".join(tried), changed_after_press=changed)
        f.update(page_kinds(self.page, self.today))  # what the page has instead of a calendar Voxling knows
        held = self.held_why()
        # Voxling does not click in another program's window: where the button's own action opens nothing (the real
        # Teams' did not on 24 Dec 2026) and Teams' own link is not taken, the answer is "not known", and says why.
        no_click = "" if SENT_CLICKS else \
            " The Calendar view could not be opened without clicking, and Voxling does not click in another app's window"
        if f.get("press_held") and not done:
            return ("its Calendar view is not showing, and the button called Calendar there is not where the app's own "
                    "Calendar button is, so Voxling did not press it")
        if not done:
            return "its Calendar view could not be opened: the Calendar button could not be pressed" + held + (
                "." + no_click if no_click else "")
        how = " and ".join(dict.fromkeys("clicked" if way == "click" else "pressed" for way in done))
        if on:
            return ("its Calendar view did not show: its Calendar button took the press and says that it is on, but the "
                    "window shows no calendar that Voxling can read")
        if not changed:
            return (f"its Calendar view did not open: its Calendar button was {how}, and the window stayed as it was" + held
                    + ("." + no_click if no_click else ""))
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

    def go_to_day(self, target: date | None = None) -> str:
        """To the event's day (or to ``target``: the turn away and back) with the calendar's own buttons; "" when a
        reading shows it, else why not. A move that is lost is made once more the other way (a button that takes the
        press and does nothing gets the click; a click that could not be sent gets the press). A click is sent one at
        a time, and the calendar is seen to move before the next."""
        f = self.facts
        f["step"] = "day"
        day = target or self.day
        if self.stuck:
            return f"the calendar did not answer its buttons, so it was not moved to {long_day(day)}"
        self.await_lost()  # nothing more is sent on top of a move that may land yet
        order = self.ways("move")
        at = 0  # which of them is next
        held = False  # a click could not be sent, since the page was last read anew
        lost = refused = 0  # in this move
        lost_first = 0.0  # when the first press of it was sent that showed nothing
        sent_here = 0  # presses of this move that the calendar has not been seen to make
        while True:
            view = self.view
            if view is None:
                return "the calendar went away while Voxling was looking"
            if view.covers(day):
                if target is None and view.unit == "month" and self.day_view():
                    continue
                return ""
            if view.first is None:
                if target is not None:
                    return "the day the calendar shows could not be told"
                # Its day can't be told; an entry that names its own day still counts.
                best = self.settled_match()
                return "" if best is not None and best.kind == "found" else \
                    "the day the calendar shows could not be told"
            if view.unit == "work week" and view.first <= day < view.first + timedelta(days=7):
                if target is None and self.day_view():
                    continue
                return f"the calendar shows the work week, which leaves out {long_day(day).split()[0]}"
            steps = self.steps(view, day)
            button = view.next if steps > 0 else view.prev
            if button is None or abs(steps) + f["moves"] > MAX_STEPS:
                f["steps_away"] = steps
                return f"{long_day(day)} is too far from the day the calendar shows"
            pressed, no = 0, False
            way = order[at % len(order)]
            self.before, self.before_at = {self._entry_key(i) for i in self.page.items if is_entry(i)}, 0.0
            sent_at = time.monotonic()
            for _ in range(1 if way == "click" else min(abs(steps), 10)):
                if self.left() < 0.5:
                    break
                if self.hit(button, way) is False:
                    no = True
                    break  # the page drew its buttons anew: read it and go on
                pressed += 1
                f["moves"] += 1
                self.wait(0.05)
            if no and not pressed:
                if way == "click" and not held and len(order) > 1:
                    held = True  # a click that could not be sent (something is over the button, or it moved): its press
                    at += 1
                    continue
                # Nothing was pressed: the calendar was drawn anew since it was read (behind a form that just closed,
                # say), and the button read then is not there any more. Nothing can change by waiting: read the page
                # again and press the button it has now. Seen in a real browser right after Save, where the look
                # ended "did not go to that day" although the calendar was fine.
                refused += 1
                f["moves_refused"] = f.get("moves_refused", 0) + 1
                if refused > 3 or self.left() < 0.5:
                    return f"the calendar's button to another day took no press, so it did not go to {long_day(day)}" \
                        + self.held_why()
                self.wait(READ_GAP_S)
                self.until(lambda: self.view is not None, 1.0)
                held = False
                continue
            was, before = view.first, f["moves"] - pressed
            sent_here += pressed
            # A calendar that showed a move late once gets that long (``slow_s``), up to twice the usual: a second
            # press on top of one that is only slow lands as well, a week too far.
            if not self.until(lambda: self.view is not None and self.view.first not in (None, was),
                              min(2 * MOVE_S, max(MOVE_S, 1.3 * self.slow_s))):
                # A press on a button that was drawn anew can also raise an error and do nothing: the press counted, and
                # the calendar stayed. Once more, with the button the page has now, and the other way of pressing it
                # where there is one (a button that takes the press and does nothing); the day it shows then decides.
                lost += 1
                self.lost_at = sent_at
                lost_first = lost_first or sent_at
                f["moves_lost"] = f.get("moves_lost", 0) + 1
                if lost > 1 or self.left() < 0.5:
                    self.stuck = lost > 1  # neither way showed anything: no more is sent on top of them in this look
                    return f"the calendar did not go to {long_day(day)}" + self.held_why()
                at += 1
                continue
            held = False
            made = abs(steps) - abs(self.steps(self.view, day)) if self.view is not None and self.view.unit == view.unit else sent_here
            if lost and made < sent_here:
                # One of the two ways showed, and it is not known which: the press that showed nothing does nothing
                # here, or the calendar is slow and it lands yet (the second review: a week past the asked one, after
                # the look was back). It is watched for before anything else is sent, and when the look ends.
                self.lost_at = sent_at
                self.slow_s = max(self.slow_s, time.monotonic() - lost_first)
            else:
                self.lost_at = 0.0
                self.step_long = max(self.step_long, time.monotonic() - sent_at)
            lost, lost_first, sent_here = 0, 0.0, 0
            if way != "press" or (self.app or "", "move") in _WORKED:
                f["moves_way"] = way
            self.worked("move", way)
            if pressed > 1:  # the last presses may still be on their way
                self.until(lambda: self.view is not None and self.view.first is not None
                           and abs(self.steps(self.view, day)) <= abs(steps) - (f["moves"] - before), 0.6)
            if self.left() < 0.5:
                return f"the calendar did not get to {long_day(day)} in time"

    def await_lost(self) -> bool:
        """A move that was sent and not seen to land may land yet (a calendar that is slow): it has ``2 * MOVE_S``
        from when it was sent (or as long as the one move that did show late took, when one did), and what is left of
        that is waited here for the calendar to go to other days. After that it counts as a press that does nothing
        there. True when the calendar moved in that time."""
        if not self.lost_at:
            return False
        sent = self.lost_at
        wait = sent + (min(2 * MOVE_S, 1.15 * self.slow_s + READ_GAP_S) if self.slow_s else 2 * MOVE_S) - time.monotonic()
        self.lost_at = 0.0
        if wait <= 0 or self.view is None:
            self.unseen = False
            return False
        at = self.view.first
        seen = self.until(lambda: self.view is not None and self.view.first not in (None, at), wait)
        if seen:
            self.slow_s = max(self.slow_s, time.monotonic() - sent)
            self.facts["late_moves"] = self.facts.get("late_moves", 0) + 1
        self.unseen = not seen and time.monotonic() < sent + wait  # cut short by the look's own end: it may land yet
        return seen

    def where(self) -> str:
        """Where the calendar is, for an answer that has to say so: the first day it shows, as it was read last."""
        v = self.view
        if v is None or v.first is None:
            return "the calendar may show other days now"
        of = {"week": "the week of ", "work week": "the week of ", "month": "the month of "}.get(v.unit, "")
        return f"the calendar shows {of}{long_day(v.first)} now" + \
            (", and presses that had not shown yet may still move it" if self.stuck or self.unseen or self.lost_at else "")

    def steps(self, view: View, day: date | None = None) -> int:
        assert view.first is not None
        day = day or self.day
        if view.unit == "month":
            return (day.year - view.first.year) * 12 + day.month - view.first.month
        return (day - view.first).days // (1 if view.unit == "day" else 7)

    def holds(self) -> str:
        """Before anything is answered from the calendar after the look itself moved it: a new reading has to show the
        asked day. A move can land late (a turn that showed after its time was up): then the calendar is brought back,
        in the time that was kept back for putting things back, and the answer is "not known", with why. "" when the
        day shows, or when the look moved nothing: no answer is ever taken from a view that does not hold the day."""
        f = self.facts
        if not (f["moves"] or self.pressed_day_view):
            return ""
        if self.read() and self.view is not None and (self.view.first is None or self.view.covers(self.day)):
            return ""
        f["drifted"] = True
        end = self.end
        self.end = self.hard  # the day comes before the view: what was kept back is used for it
        try:
            back = self.go_to_day() if self.view is not None else "the calendar went away while Voxling was looking"
        finally:
            self.end = end
        return "the calendar went to other days while Voxling was looking, so what it read says nothing" + \
            (f"; {back}" if back else "")

    # -- the calendar's views

    def day_view(self) -> bool:
        """The Day view, once, when the view showing leaves out the day or may hide some of its entries. A month
        without a Day control may be the small month picker beside another view (Outlook's side panel): the Calendar
        button then."""
        if self.pressed_day_view:
            return False
        self.pressed_day_view = True
        was = self.view.unit if self.view is not None else ""
        undo = self.undo_s()
        if self.left() < undo + self.step_s():
            self.facts["day_view"] = "no time for it"  # for getting there, and for putting the view back after it
            return False
        if self.view is not None and self.ways("view")[0] == "click":
            # Where the views take only a click: one there and one back, two each through a list. Not into a view
            # without the clicks to get out of it (at most ``CLICKS_REQUEST`` are sent in one request).
            each = 1 if len(unit_controls(self.page, "day")) == 1 else 2
            if self.clicks_sent() + 2 * each > CLICKS_REQUEST:
                self.facts["day_view"] = "no clicks left for it"
                return False
        self.owe(undo)  # the search ends that much earlier: the view is put back inside the look's own time
        each = 1 if self.view is None or len(unit_controls(self.page, "day")) == 1 else 2
        clicks = self.sent
        self.way_in, self.way_in_ok = 2 * each, False  # by clicks, should it take clicks: there and back
        try:
            shown = self.to_view("day", "day_view")
        finally:
            self.way_in = 0
        if shown:
            self.unit_was = self.unit_was or was
            self.back_clicks = self.sent - clicks  # the way back takes what the way there took
            self.owe(self.undo_s() - undo)  # by what a press was seen to cost here
            return True
        if self.late_switch:
            self.unit_tried = was  # it took the press and has not shown: it may show yet (``tidy`` looks, and tells)
            self.back_clicks = self.sent - clicks
        elif self.list is None:
            self.owe(-undo)  # nothing changed: there is nothing to put back
        button = calendar_button(self.page) if was == "month" and self.facts.get("day_view") == "none" else None
        # Through the gate, as every press of a look (the third review: this one went straight to the app, behind a
        # dialog, a question and another window of the app, and the look answered "found").
        return button is not None and self.hit(button, "press") is not False and self.until(
            lambda: self.view is not None and self.view.unit != "month", 1.5)

    def to_view(self, unit: str, fact: str) -> bool:
        """The calendar's own view ``unit`` ("day", "week"): by the one control in view that is named for it; or, where
        the views are in a list that the control named for the view showing opens ("Week"), through that list. A list
        this opened is shut again whatever came of it. True when that view shows; ``fact`` gets how it went (kinds)."""
        f = self.facts
        if self.view is None:
            return False
        found = unit_controls(self.page, unit)
        target = found[0] if len(found) == 1 else None
        f[fact] = "button" if target is not None else "several" if found else "none"
        if not found:
            openers = unit_controls(self.page, self.view.unit)
            if len(openers) == 1 and self.left() < 2 * self.step_s():
                f[fact] = "list, no time for it"  # opening it and choosing from it would not both fit
            elif len(openers) == 1:
                target = self.open_list(openers[0], unit)
                f[fact] = "list" if target is not None else f"list without {unit.title()}" if self.list is not None else "none"
        shown = False
        if target is not None:
            shown = bool(self.switch(target, lambda: self.view is not None and self.view.unit == unit))
            if not shown:
                f[fact] += ", no change"
        self.shut_list()
        return shown

    @staticmethod
    def _key(item: Any) -> tuple:
        return item.role, item.name, tuple(item.screen_rect)

    def open_list(self, opener: Any, unit: str) -> Any:
        """Open the calendar's list of views with the control named for the view that shows. The one control in it for
        ``unit``; None when nothing opened, or what opened has none or two (``self.list`` is set once something
        opened: ``shut_list`` shuts it)."""
        before = {self._key(i) for i in self.page.items}

        def new() -> list[Any]:
            return [i for i in self.page.items if i.n not in self.page.offscreen and view_control(i) and self._key(i) not in before]

        for way in self.ways("view"):
            if self.left() < 0.5:
                break
            if self.hit(opener, way) is False:
                continue
            if self.until(lambda: bool(new()), WAY_S):
                self.list = (self._key(opener), way, frozenset(self._key(i) for i in new()))
                self.worked("view", way)
                got = [i for i in unit_controls(self.page, unit) if self._key(i) not in before]
                return got[0] if len(got) == 1 else None
        return None

    def list_open(self) -> bool:
        """Is the list of views this look opened still on the page? (What it showed when it opened is.)"""
        return self.list is not None and any(self._key(i) in self.list[2] for i in self.page.items
                                             if i.n not in self.page.offscreen)

    def shut_list(self) -> bool:
        """Shut the list of views this look opened, with the control that opened it, and see it shut. True when none is
        open (any more). No key is ever sent for it."""
        f = self.facts
        if self.list is None:
            return True
        opener, way, _shown = self.list
        for how in dict.fromkeys([way, *self.ways("view")]):
            if not self.read() or not self.list_open() or self.left() < 0.3:
                break
            # The control that opened it, where it was; its name may be the new view's by now.
            there = next((i for i in self.page.items if self._key(i) == opener), None) or next(
                (i for i in self.page.items if i.role == opener[0] and tuple(i.screen_rect) == opener[2] and view_control(i)), None)
            if there is None or self.hit(there, how) is False:
                continue
            self.until(lambda: not self.list_open(), 1.0)
        if self.page is not None and not self.page.error and not self.list_open():
            self.list = None
            return True
        f["list_left_open"] = True
        return False

    def landed(self, out: Look) -> None:
        """Where the calendar is when the look ends, after a look that moved it: on the asked day, or where it was
        when the look began; anywhere else it is brought to the asked day, and when that can't be done the answer says
        where it is (``where``). A move that was sent and not seen to land is waited for first (``await_lost``): on a
        slow calendar it lands after the look is back, a week past the asked one. What was answered was read before
        that, from the asked day."""
        f = self.facts
        if not (f["moves"] or self.pressed_day_view):
            return
        try:
            if self.await_lost():
                self.stuck = False  # it does answer, late: it is given the time it took (``slow_s``)
            if not self.read():
                return
            v = self.view
            if v is None or v.first is None or v.covers(self.day) or v.first == self.first_was:
                if self.unseen or self.stuck:
                    out.aside = "; ".join([*([out.aside] if out.aside else []), self.where()])
                return
            f["drifted"] = True
            lost = "no time" if self.stuck or self.left() < self.step_s() else self.go_to_day()
        except _Held:  # something is open over the calendar: nothing is pressed behind it
            lost = "held"
        except _Late:
            lost = "late"
        if lost:
            f["left_on"] = "other days"
            out.aside = "; ".join([*([out.aside] if out.aside else []), self.where()])

    def tidy(self, out: Look, show: bool) -> None:
        """Leave the calendar as the look found it, in what is left of the look's own time (it kept some back when it
        changed something, ``owe``): the calendar is on the asked day or where it was (``landed``), a list of views
        the look opened is shut, and the view it changed (the Day view, for a day that was folded) is put back;
        unless the event was found there and is to be shown (``show``), or the day was asked to be shown: the view that
        shows it stays then, and is remembered (``_KEPT``) for the look after it that has nothing to show. Only a
        view the look itself set is put back, and only while it still shows: another one is the user's own choice
        since. What could not be put back, a view that was kept, and a view that was asked for and may show yet, is
        said in ``out.aside``, a few words for the answer."""
        f = self.facts
        self.end = self.hard  # what was kept back is for this
        self.back_clicks = 0  # ... and so are the clicks
        left: list[str] = []
        shut = viewed = False
        try:
            self.landed(out)
            kept = _kept(self.hwnd)
            if kept is not None and kept[3] not in ("", self.day.isoformat()):
                kept = None  # kept for another day's event: not this look's to put back
            if self.list is None and not self.unit_was and not self.unit_tried and kept is None:
                return
            if time.monotonic() - self.read_at > READ_GAP_S:
                self.read()
            try:
                shut = self.shut_list()
            except _Held:  # something is open over the calendar: nothing is pressed behind it, and the answer says so
                shut = False
            if not shut:
                left.append("its list of views was left open")
            shut = True  # told, or done
            was, mine = self.unit_was or self.unit_tried, "day"  # the view it had, and the one the look set
            if not was and kept is not None:
                was, mine = kept[0], kept[1]
            if kept is not None:
                _kept(self.hwnd, drop=True)
            now = self.view.unit if self.view is not None else ""
            if self.unit_tried and not self.unit_was and now == was:
                # The Day view took the press and had not shown in its time. A moment more for it, while there is
                # time to put it back after; a view that shows after the look is back is told, not left untold.
                wait = min(MOVE_S, self.left() - self.undo_s())
                if wait > 0 and self.until(lambda: self.view is not None and self.view.unit == mine, wait):
                    now = mine
                else:
                    f["view_late"] = True
                    left.append("its Day view was asked for and had not shown when Voxling stopped looking, so the "
                                "calendar may still change to it")
            if was and now and now != was:
                if now != mine:
                    f["view_users"] = now  # neither the view it had nor the one the look set: the user chose it since
                elif show and out.state in ("found", "other_time", "shown"):
                    f["view_kept"] = now
                    if out.state != "shown":  # a day that was asked to be shown is the user's own view from now on
                        _kept(self.hwnd, (was, now, time.monotonic(), self.day.isoformat()))
                        left.append(f"the calendar is in its {now} view now, which shows it")
                elif self.back_to(was):
                    if out.state in ("found", "other_time"):
                        out.in_view = False
                        f["put_back"] = True
                else:
                    left.append(f"the calendar was left in its {now} view")
                    _kept(self.hwnd, (was, now, time.monotonic(), ""))  # for the next look there to put back
            viewed = True
        except _Late:  # no time for one more reading: what may be left as it is, is said
            f["tidy"] = "no time"
            if not shut and self.list is not None:
                left.append("its list of views may be left open")
            if not viewed and (self.unit_was or self.unit_tried):
                left.append("the calendar may be left in its Day view")
                _kept(self.hwnd, (self.unit_was or self.unit_tried, "day", time.monotonic(), ""))
        finally:
            if left:
                out.aside = "; ".join([*([out.aside] if out.aside else []), *left])
                if out.state == "unknown" and out.why:
                    out.why = f"{out.why} ({out.aside})"

    def back_to(self, unit: str) -> bool:
        """The view the calendar had, put back; False when it could not be (also: something is open over it)."""
        try:
            return self.to_view(unit, "view_back")
        except _Held:
            self.facts["view_back"] = "held, " + str(self.facts.get("held") or "")
            return False

    def settled_match(self, seconds: float = 0.0, unfolded: bool = True) -> Match | None:
        """The entry, waiting a moment for the day's entries to load. ``unfolded`` False: nor any longer than until
        the view may fold some of the day away."""
        found: list[Match | None] = [None]

        def ready() -> bool:
            found[0] = self.match()
            if found[0] is not None and found[0].kind == "found" and self.lags(found[0]):
                found[0] = None  # it was at that very place before the move: the page may not have drawn the day yet
                return False
            return (found[0] is not None and found[0].kind == "found") or (not unfolded and self.folded())

        self.until(ready, seconds or (FRESH_S if self.fresh else SETTLE_S))
        return found[0]

    @staticmethod
    def _entry_key(item: Any) -> tuple:
        return tuple(item.screen_rect), tuple(clocks_of(item.name))

    def lags(self, match: Match) -> bool:
        """Was the entry that matches on the page, at this place and with these times, before the look moved the
        calendar, and for less than ``LAG_S`` since? A page can name its new days at once and draw their entries a
        moment later: the event of the day before, under the heading of the asked day, is not the asked event. One
        that is there on both days is still there after that moment."""
        if self._entry_key(match.item) not in self.before:
            return False
        now = time.monotonic()
        self.before_at = self.before_at or now
        if now - self.before_at < LAG_S:
            self.facts["lag_wait"] = True
            return True
        self.before = set()
        return False

    def scan(self) -> tuple[str, Match | None]:
        """Scroll the day from top to bottom, reading at each stop. ("" when all of it was read, else why not; the
        entry when it turned up). A stop that shows other days than the asked one (a move that landed late) was not
        a reading of the day."""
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
            if self.view.first is not None and not self.view.covers(self.day):
                f["drifted"] = True
                return "the calendar went to other days while the day was read", best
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
        moved = self.holds()
        if moved:
            return self.out("unknown", moved)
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
            why = "the calendar hides some of that day's events in this view"
            # Why the view that shows them all was not opened, when it was this look's own limits that kept it shut.
            if "no time for it" in str(f.get("day_view") or ""):
                why += ", and there was no time left to open its Day view and put the calendar back after"
            elif f.get("day_view") == "no clicks left for it" or f.get("click_held") == "back":
                why += ", and opening its Day view and putting the calendar back takes more clicks than Voxling sends " \
                       "for one request"
            return self.out("unknown", why)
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
        if self.holds():  # it was read there, and the calendar went on to other days: it is back, the event not in view
            in_view = False
        f["step"] = "done"
        return self.out("found", match=latest[0], in_view=in_view)


def look(reader: Any, hwnd: int, title: str, day: date, at: str = "", *, page_only: bool = False,
         seconds: float = LOOK_S, fresh: bool = False, today: date | None = None,
         stop: threading.Event | None = None, was: Spot | None = None, show_only: bool = False,
         show: bool = True) -> Look:
    """Look for ``title`` on ``day`` (starting ``at`` HH:MM, "" = any time) in the calendar of window ``hwnd``.
    ``fresh``: it was saved a moment ago, so it may take a few seconds to show. ``was``: the event before Delete was pressed
    for it. ``show_only``: only bring the calendar to that day ("show me that day"). ``show``: the event is to be seen
    or acted on where it was found; False: the calendar's view is put back as it was even then (a look that only
    confirms a save). A view the look changed is put back whenever the event was not found. Never raises."""
    looker = _Looker(reader, hwnd, title, day, at, page_only=page_only, seconds=seconds, fresh=fresh,
                     today=today or events.NOW().date(), stop=stop, was=was, show_only=show_only)
    looker.facts["asked"] = f"{day} {at or 'any time'}"  # the user's own event: its day and time, never its title
    started = time.monotonic()
    stopped = late = False
    try:
        out = looker.run()
    except _Stopped:
        out, stopped = looker.out("unknown", "the look was stopped"), True
    except _Late:  # its time was over before the calendar could be read once more
        out, late = looker.out("unknown", "there was no time left to read the calendar"), True
    except _Held as held:  # something is open over the calendar: nothing was pressed behind it
        out = looker.out("unknown", held.why())
    except Exception as exc:  # noqa: BLE001 - a window that went away in the middle
        log.info("calendar look failed (%s)", type(exc).__name__)
        out = looker.out("unknown", "the calendar could not be read")
    # Asked before the view is put back, which has time of its own (the second review: asked after it, a look that had
    # run out was no longer "out of time", and the save it was to confirm was told as one that can't be looked at).
    late = out.state == "unknown" and (late or looker.left() < 0.5)
    if not stopped:  # after a stop nothing more is pressed
        try:
            looker.tidy(out, show)
        except _Stopped:
            pass
        except Exception as exc:  # noqa: BLE001 - as above
            log.info("calendar look: its view could not be put back (%s)", type(exc).__name__)
            out.aside = out.aside or "the calendar's view may not be as it was"
    if out.match is not None and out.match.time and out.match.kind in ("found", "other_time"):
        out.facts["shown"] = f"{day} {out.match.time}"
    if late and out.state == "unknown":
        out.facts["out_of_time"] = True  # it had ``seconds``, and they were over: a look with more time can still tell
    if (fresh or was is not None) and looker.marks:
        # When the event was on the page and when the look pressed something: times, counts and signs only.
        log.info("calendar watch: %s", " ".join(looker.marks))
    log.info("calendar look: %s in %.1f s (%s)", out.state, time.monotonic() - started,
             ", ".join(f"{k} {v}" for k, v in out.facts.items()))
    return out


def show_calendar(reader: Any, hwnd: int, *, page_only: bool = False, seconds: float = 0.0, today: date | None = None,
                  stop: threading.Event | None = None, facts: dict[str, Any] | None = None) -> tuple[Any, str]:
    """The Calendar view of window ``hwnd``, opened with its own Calendar button when another view is showing, every way
    ``look`` has (``_Looker.open_calendar``). It goes to no day. (the page that shows the calendar, "") or (None, why
    not). Never raises. ``facts``: filled with the look's own facts (counts, kinds and states; how the view came to
    show), for the real-app check."""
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
    except _Late:
        why = "there was no time left to read the calendar"
    except _Held as held:
        why = held.why()
    except Exception as exc:  # noqa: BLE001 - a window that went away in the middle
        log.info("calendar view failed (%s)", type(exc).__name__)
        why = "the calendar could not be read"
    log.info("calendar view: %s in %.1f s (%s)", "not showing" if why else "showing", time.monotonic() - started,
             ", ".join(f"{k} {v}" for k, v in looker.facts.items()))
    if facts is not None:
        facts.update(looker.facts)
    return (None if why else looker.page), why


def reached(found: Look) -> bool:
    """Did the look get to the event's day on the calendar? When not (no Calendar view, a form in the way, a day that did
    not come), another look right after it ends the same way, whatever it looks for."""
    return found.facts.get("step") not in ("read", "form", "open", "day")


def seen_text(found: Look, title: str, day: date) -> str:
    """What the look saw, for the model: the user's own event only, never another entry's name."""
    m = found.match
    aside = f"; {found.aside}" if found.aside else ""  # how the calendar was left, when not as it was
    if found.state == "shown":
        return f"the calendar shows {long_day(day)}"
    if found.state == "found" and m is not None:
        back = found.facts.get("put_back")  # read in another view (the Day view), which was put back after it
        return (f"the calendar shows {title[:60]!r} on {long_day(day)} at {m.time}"
                + (f", {m.copies} times" if m.copies > 1 else "")
                + (", read in another view of the calendar, which is back as it was" if back else
                   ", in view now" if found.in_view else ", further down than what is in view") + aside)
    if found.state == "other_time" and m is not None:
        return f"the calendar shows {title[:60]!r} on {long_day(day)} at {m.time}" + aside
    if found.state == "absent" and found.facts.get("step") == "place":
        return f"the calendar shows the same days as before with its other events, and it is not there on {long_day(day)} any more"
    if found.state == "absent":
        longer = ", only one with a longer title around those words" if m is not None else ""
        return (f"all of {long_day(day)} was read ({found.entries} "
                f"{'entry' if found.entries == 1 else 'entries'}) and it is not there{longer}" + aside)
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


async def _one_check(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    """One check is one request of the user's (``request``)."""
    with request(str(getattr(ctx, "request", "") or "")):
        return await _check(args, ctx)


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
                if last is not None and (last.state == "absent" or last.facts.get("collapsed")) \
                        and not any(title_in(n, name) for n in last.names):
                    # All of that day was read a moment ago (or all that its view shows of it), and nothing that was
                    # read has this name either, an event with a time or not (one that lasts all day has none): the
                    # same answer, without reading it all again (3 s in a real browser).
                    seen.append((name, last))
                    continue
                seen.append((name, look(reader, window.hwnd, name, day, at, page_only=page_only, stop=stop)))
                if seen[-1][1].state in ("found", "other_time") or stop.is_set():
                    return seen[-1]
                if not reached(seen[-1][1]):
                    break  # the calendar itself was not got to: another name would end the same way
            best = next((s for s in seen if s[0] == title), seen[0])
            if best[1].state == "absent":
                # Under another of its names the look could not tell (an event of that name whose time could not be
                # read, say): that is the answer then, never "not there".
                best = next((s for s in seen if s[1].state == "unknown" and reached(s[1])), best)
            return best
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
    # A view of the calendar that the look changed and did not put back (it shows the event, or it could not be).
    left = f" Tell the user as well, in a few words: {got.aside}." if got.aside else ""
    if got.state == "found":
        assert got.match is not None
        data.update(found=True, start=got.match.time)
        twice = (f" It is there {got.match.copies} times: tell the user." if got.match.copies > 1 else "")
        return SkillResult(True, f"Yes, it is on the calendar in {label}: {what}{'' if at else ' at ' + got.match.time}."
                           f" Voxling read it there{' and it is in view now' if got.in_view else ''}.{twice}{left}", data,
                           verified=True, seen=seen, read_only=True)
    if got.state == "other_time":
        assert got.match is not None
        data.update(found=False, other_start=got.match.time)
        return SkillResult(True, f'Not at that time: {label} shows "{title}" on {long_day(day)} at {got.match.time}, '
                           f"not {at}. Tell the user the time it shows.{left}", data, seen=seen, read_only=True)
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
    _one_check, _describe, lambda args, ctx: SAFE, read_only=True,
)).normalize = events.tidy_app  # type: ignore[attr-defined]
