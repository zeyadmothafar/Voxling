"""Prepare a Google Calendar editor or find the day of an existing event.

Times in requests are wall-clock times. Convert them on the requested day,
using the PC's zone unless the user named another one. Never send an invite.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlencode


def clock_time(text: str) -> str:
    """Normalize an explicit 12/24-hour time, including Arabic numerals."""
    text = unicodedata.normalize("NFKC", text).lower().replace(".", "").strip()
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|ص|م)?", text)
    if not match:
        raise ValueError("Give the start time as HH:MM or with AM/PM.")
    h, m, part = int(match[1]), int(match[2] or 0), match[3]
    if m > 59 or (part and not 1 <= h <= 12) or h > 23 or not (part or match[2]):
        raise ValueError("Give a valid clock time with minutes or AM/PM.")
    if part:
        h = h % 12 + (12 if part in ("pm", "م") else 0)
    return f"{h:02}:{m:02}"


def requested_time(request: str) -> str:
    """Only a single unambiguous clock time can overrule a mistaken argument."""
    pattern = r"(?<![\w:])\d{1,2}(?::\d{2}(?:\s*(?:[ap]\.?m\.?|[صم]))?|\s*(?:[ap]\.?m\.?|[صم]))(?!\w)"
    times = re.findall(pattern, request, re.I)
    if len(times) > 1:
        # Distinguish "move from nine to ten" from a meeting lasting 9 to 10.
        wanted = re.findall(r"\bshould (?:be|start)(?: at)?\s+(" + pattern + ")", request, re.I)
        if wanted:
            times = wanted
        elif re.search(r"\b(?:instead of|not)\s+" + pattern, request, re.I):
            positive = re.sub(r"\b(?:instead of|not)\s+" + pattern, "", request, flags=re.I)
            times = re.findall(pattern, positive, re.I)
        elif re.search(r"\b(?:reschedule|move|fix|correct|change|adjust|edit)\b", request, re.I):
            times = re.findall(r"\bto\s+(" + pattern + ")", request, re.I)
    if len(times) == 1:
        try:
            return clock_time(times[0])
        except ValueError:
            pass
    return ""


def editor_times(elements) -> dict[str, str]:
    """Only read labelled fields. A matching hour in the grid proves nothing."""
    values: dict[str, set[str]] = {}
    for e in elements:
        if e.secure or not e.enabled or e.role not in ("field", "combobox") or not e.value:
            continue
        label = " ".join(e.name.casefold().split())
        for key, labels in (
            ("start", ("start time", "event start time", "وقت البدء", "وقت البداية", "heure de début",
                       "hora de inicio", "begintijd")),
            ("end", ("end time", "event end time", "وقت الانتهاء", "وقت النهاية", "heure de fin",
                     "hora de fin", "eindtijd")),
        ):
            if label in labels:
                try:
                    values.setdefault(key, set()).add(clock_time(e.value))
                except ValueError:
                    pass
    return {key: next(iter(times)) for key, times in values.items() if len(times) == 1}


def event_link(args: dict, *, now=None) -> tuple[str, dict]:
    from PySide6.QtCore import QDate, QDateTime, QTime, QTimeZone

    name = (args.get("timezone") or "").strip()
    zone = QTimeZone(name.encode()) if name else QTimeZone.systemTimeZone()
    if not zone.isValid():
        raise ValueError("Use a valid IANA time zone such as Asia/Riyadh.")
    name = bytes(zone.id()).decode()
    today = (now or QDateTime.currentDateTimeUtc()).toTimeZone(zone).date()
    raw = args["date"].strip().lower()
    date = {"today": today, "tomorrow": today.addDays(1)}.get(raw, QDate.fromString(raw, "yyyy-MM-dd"))
    if not date.isValid():
        raise ValueError("Use today, tomorrow or a valid YYYY-MM-DD date.")
    start = clock_time(args["start"])
    at = QDateTime(date, QTime.fromString(start, "HH:mm"), zone, QDateTime.TransitionResolution.Reject)
    if not at.isValid():
        raise ValueError("This local time is skipped or repeated by a clock change. Ask for clarification.")
    action = args["action"]
    facts = {"action": action, "date": date.toString("yyyy-MM-dd"), "start": start, "timezone": name,
             "saved": False}
    base = "https://calendar.google.com/calendar/r/"
    if action == "edit":
        # A template ALWAYS makes a new event, even if the title matches.
        return base + "day/" + date.toString("yyyy/M/d"), facts
    if action != "create":
        raise ValueError("Choose create or edit.")
    minutes = args.get("duration", 60)
    if not isinstance(minutes, int) or not 1 <= minutes <= 1440:
        raise ValueError("Give a duration in minutes between 1 and 1440.")
    end = at.addSecs(minutes * 60)
    facts.update(end=end.toString("HH:mm"), end_date=end.toString("yyyy-MM-dd"))
    dates = "/".join(t.toUTC().toString("yyyyMMddTHHmmssZ") for t in (at, end))
    params = {"action": "TEMPLATE", "dates": dates, "stz": name, "etz": name,
              "text": " ".join(args.get("title", "").split())}
    return base + "eventedit?" + urlencode(params), facts
