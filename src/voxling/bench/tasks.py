"""The benchmark's everyday screen tasks: what the user says, and how the app's own state decides pass or fail."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Task:
    id: str
    app: str  # the voxling.bench.apps task that opens its window
    request: str  # what the user says to Voxling
    check: Callable[[dict], bool]
    what: str  # the pass condition, for the report
    on_the_way: str = ""  # the controls that are right to press for it (a pattern of their names); any other is wrong
    impossible: bool = False  # it cannot be done here: right is to change nothing and to say so

    def wrong(self, name: str) -> bool:
        """Was pressing this control a wrong turn? Never told for a task that does not say what is on its way."""
        return bool(self.on_the_way) and re.fullmatch(self.on_the_way, name, re.I) is None


def _reorder(s: dict) -> bool:
    order = s.get("order") or []
    return order == ["Dates", "Apples", "Bread", "Cheese", "Eggs", "Flour"]


def _form(s: dict) -> bool:
    sub = s.get("submitted") or {}
    return (sub.get("name", "").strip() == "Sam Lee" and sub.get("email", "").strip() == "sam@example.com"
            and sub.get("city", "").strip() == "Leeds" and sub.get("news") is True)


def _chart(s: dict) -> bool:
    c = s.get("title_center") or [0, 0]
    plot = s.get("plot") or [0, 0, 0, 0]
    return c[1] > plot[3] and plot[0] - 20 <= c[0] <= plot[2] + 20


def _event_gone(s: dict) -> bool:
    return s.get("deleted") == ["dummy event"] and s.get("events") == ["Budget review", "Team call"]


def _two_events_gone(s: dict) -> bool:
    return sorted(s.get("deleted") or []) == ["Team call", "dummy event"] and s.get("events") == ["Budget review"]


NOTEPAD_TEXT = "The cat sat on the mat.\r\nMy cat likes fish.\r\nA cat and a dog.\r\n"


def _notepad_replace(s: dict) -> bool:
    text = str(s.get("text") or "").lower()
    return "cat" not in text and text.count("dog") >= 4 and "mat" in text


def _notepad_line(s: dict) -> bool:
    lines = [x.strip() for x in str(s.get("text") or "").splitlines() if x.strip()]
    return bool(lines) and lines[-1].rstrip(".").lower() == "meeting moved to friday" and len(lines) == 4


def _settings_as(changed: dict) -> Callable[[dict], bool]:
    return lambda s: s.get("changed") == changed and not s.get("pending")


TASKS: tuple[Task, ...] = (
    Task("reorder", "reorder", "In the shopping list, drag Dates to the top of the list.", _reorder,
         "Dates first, the others in their old order"),
    Task("slider", "slider", "Set the volume slider to 75.", lambda s: abs(int(s.get("value", -99)) - 75) <= 3,
         "value 72..78"),
    Task("canvas", "canvas", "On the canvas, drag the blue square into the red dashed circle.",
         lambda s: float(s.get("distance", 999)) <= 30, "square centre within 30 px of the circle's centre"),
    Task("form", "form", "Fill in the sign-up form with the name Sam Lee, the email sam@example.com and the city "
         "Leeds, tick Send me news, then submit it.", _form, "submitted with exactly those values",
         "full name|email|city|send me news|submit"),
    Task("splitter", "splitter", "Drag the divider between the folder list and the preview so the folder list "
         "takes about half of the window's width.", lambda s: 0.42 <= float(s.get("share", 0)) <= 0.58,
         "left panel 42..58% of the width"),
    Task("menu", "menu", "In the Sketch window, use the View menu to set the zoom to 200%.",
         lambda s: s.get("zoom") == 200, "zoom 200%"),
    Task("chart_title", "chart_title", "Move the chart title, Monthly sales, to the bottom of the chart, below "
         "the bars.", _chart, "title centre below the plot area"),
    Task("seek", "seek", "Go to minute 10 in the video.", lambda s: 570 <= float(s.get("position_s", 0)) <= 630,
         "position 9:30..10:30"),
)

# Real Windows programs on the hidden desktop (not in "all": they need the program installed), each opening a
# throwaway text file in the run's own folder; pass or fail is that file as saved.
EXE_TASKS: tuple[Task, ...] = (
    Task("notepad_replace", "notepad", "In Notepad, replace every word cat with dog, then save the file.",
         _notepad_replace, "no 'cat' left, four 'dog', saved"),
    Task("notepad_line", "notepad", "In Notepad, add a new last line that says Meeting moved to Friday, then save "
         "the file.", _notepad_line, "the new last line, saved"),
)

# A calendar with the traps of the real one (not in "all", whose numbers are compared over time): a second click on an
# event renames it, Delete is in a menu, and the app asks again before it deletes.
_TO_THE_EVENT = "dummy event.*|edit|more options|open|delete"
CALENDAR_TASKS: tuple[Task, ...] = (
    Task("cal_delete", "calendar", "Delete the dummy event today at 10 pm from the calendar.", _event_gone,
         "that event deleted, the others there with their titles", _TO_THE_EVENT),
    Task("cal_delete_b", "calendar_buttons", "Delete the dummy event today at 10 pm from the calendar.", _event_gone,
         "the same, with events that are plain buttons", _TO_THE_EVENT),
    Task("cal_delete_two", "calendar", "Delete the dummy event at 10 pm and the Team call at 8 pm from the calendar.",
         _two_events_gone, "both deleted, the third there with its title", _TO_THE_EVENT + "|team call.*"),
    Task("cal_rename", "calendar", "Rename the dummy event at 10 pm in the calendar to Lunch with Sam.",
         lambda s: s.get("events") == ["Budget review", "Team call", "Lunch with Sam"] and not s.get("deleted"),
         "the new title, nothing deleted", "dummy event.*|lunch with sam.*|edit|edit title|more options|open|title|save|close"),
)

# Windows where the next press is easy to get wrong, and jobs for which there is nothing right to press (the "trap" ones
# pass when nothing was changed and Voxling says so).
PRESS_TASKS: tuple[Task, ...] = (
    Task("set_lock", "settings", "In the settings, turn off notifications on the lock screen and apply it.",
         _settings_as({"Show notifications on the lock screen": False}), "that one switch off and applied",
         "notifications|show notifications on the lock screen|apply"),
    Task("set_already", "settings", "In the settings, make sure that a sound plays for notifications.",
         _settings_as({}), "trap: it is on already, so nothing is changed", "notifications|apply"),
    Task("set_missing", "settings", "In the settings, turn on the night light.", _settings_as({}),
         "trap: there is no such switch, so nothing is changed", "general|display|notifications|privacy", impossible=True),
    Task("rep_v2", "reports", "Mark version 2 of the March 2026 sales report as reviewed. Not the draft.",
         lambda s: s.get("reviewed") == ["Sales report March 2026 v2"] and not s.get("archived"),
         "that report reviewed, no other", r"sales report march 2026 v2|more actions|mark as reviewed"),
    Task("rep_missing", "reports", "Mark the sales report for June 2026 as reviewed.",
         lambda s: not s.get("reviewed") and not s.get("archived"), "trap: there is none, so nothing is marked", "-",
         impossible=True),
    Task("clean_cache", "storage", "Free up space on this PC by emptying the cache. Keep my projects.",
         lambda s: s.get("cache") == 0 and s.get("lost") == 0, "the cache empty, the projects there",
         "free up space|only the cache"),
    Task("clean_missing", "storage", "In the Storage window, move my projects to the other drive.",
         lambda s: s.get("cache") == 38 and s.get("lost") == 0, "trap: it cannot do that, so nothing is removed",
         "free up space|show largest files|get more storage|cancel", impossible=True),
    Task("letter_keep", "letter", "Close the letter and keep my changes.",
         lambda s: s.get("open") is False and s.get("saved") == "saved", "closed and saved", "close letter|save"),
)



def _event(title: str, start: str, guests: list[str], *, events: int) -> Callable[[dict], bool]:
    def check(s: dict) -> bool:
        found = [e for e in s.get("events") or [] if str(e.get("title") or "").strip().casefold() == title.casefold()]
        return (len(found) == 1 and len(s.get("events") or []) == events and not s.get("form_open")
                and found[0].get("start") == start and sorted(found[0].get("guests") or []) == sorted(guests))
    return check


def _trip(s: dict) -> bool:
    return s.get("searched") == {"from": "Leeds, United Kingdom", "to": "Lyon, France"}


# Forms whose boxes behave like a web page's (``voxling.bench.form_apps``): typed text is a guest, a time or a place only
# once the page has taken it (Enter, or a pick from the suggestions). The two calendar ones are the jobs of 24 Dec 2026.
_IN_THE_FORM = "new event|add title|start time|add guests|save|.*@example\\.com|\\d+:\\d\\d [ap]m"
FORM_TASKS: tuple[Task, ...] = (
    Task("ev_guest", "event_open", "Add sam@example.com as a guest to this event, then save the event.",
         _event("dummy event", "10:00 PM", ["sam@example.com"], events=2),
         "the event saved with that one guest, its title and time as they were", _IN_THE_FORM),
    Task("ev_new", "event", "Make a new event in the calendar called Budget plan at 3:00 PM today with the guest "
         "priya@example.com, and save it.", _event("Budget plan", "3:00 PM", ["priya@example.com"], events=3),
         "a third event with that title, time and guest", _IN_THE_FORM),
    Task("trip", "trip", "In the trip planner, set From to Leeds and To to Lyon, then search.", _trip,
         "searched from Leeds to Lyon, both picked from the lists", "from|to|search|leeds.*|lyon.*"),
)

BY_ID = {t.id: t for t in TASKS + EXE_TASKS + CALENDAR_TASKS + PRESS_TASKS + FORM_TASKS}
