"""An isolated browser, clock and action log. No personal calendars or accounts."""
import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QDateTime

from tests.test_live_session import call_tool, make, say_line
from tests.test_live_tools import TableElements, call_skill, el
from voxling.core.types import WindowInfo
from voxling.skills import web
from voxling.skills.base import REGISTRY
from voxling.skills.calendar_event import clock_time, event_link, requested_time


def test_riyadh_tomorrow_crosses_year_boundary_and_preserves_clock_time():
    now = QDateTime.fromSecsSinceEpoch(1798747200)  # 2026-12-31 20:00 UTC
    args = dict(action="create", start="10 AM", date="tomorrow", timezone="Asia/Riyadh",
                title="Design & feedback + خطة", duration=30)
    url, facts = event_link(args, now=now)
    q = parse_qs(urlsplit(url).query)
    assert q["dates"] == ["20270101T070000Z/20270101T073000Z"]
    assert q["stz"] == q["etz"] == ["Asia/Riyadh"] and q["text"] == [args["title"]]
    assert facts["start"] == "10:00" and facts["end"] == "10:30" and not facts["saved"]
    _, midnight = event_link(dict(args, start="23:45"), now=now)
    assert midnight["end_date"] == "2027-01-02" and midnight["end"] == "00:15"


@pytest.mark.parametrize("raw,expected", [("9:30am", "09:30"), ("12 am", "00:00"), ("12 PM", "12:00"),
                                          ("١٠:٠٠ ص", "10:00"), ("١ م", "13:00"), ("17:15", "17:15")])
def test_event_clock(raw, expected):
    assert clock_time(raw) == expected


@pytest.mark.parametrize("request_text,expected", [
    ("Move the appointment from 9 am to 10 am", "10:00"),
    ("It should be at 10 AM, you put it at 9 AM", "10:00"),
    ("10am not 9am", "10:00"), ("Not 9 AM, 10 AM", "10:00"),
    ("Set it for 10:00 instead of 9:00", "10:00"),
    ("Book a meeting from 9 AM to 10 AM", ""),
])
def test_corrections_do_not_use_the_old_time(request_text, expected):
    assert requested_time(request_text) == expected


@pytest.mark.parametrize("day,start", [("2027-02-29", "13:00"), ("2027-03-14", "02:30"),
                                      ("2027-11-07", "01:30"), ("today", "13 PM"), ("tomorrow", "24:00")])
def test_invalid_or_ambiguous_time_never_silently_shifts(day, start):
    with pytest.raises(ValueError):
        event_link(dict(action="create", date=day, start=start, timezone="America/New_York"))


def test_create_then_correct_event_without_duplicate_or_saving_wrong_hour(monkeypatch):
    opened = []
    monkeypatch.setattr(web, "OPENER", lambda url: (opened.append(url) is None, ""))
    fields = TableElements([el(1, "combobox", "Start time", "9:00am"),
                            el(2, "combobox", "End time", "10:00am"),
                            el(3, "button", "Save", actions=frozenset({"invoke"}))])

    async def main():
        h = make(skills=REGISTRY, elements=fields)
        h.shell.window = WindowInfo(hwnd=12, app="chrome", title="Google Calendar - Event details")
        await h.session.start()
        try:
            await say_line(h, "Open Gmail and create an event tomorrow at 10 am")
            args = dict(action="create", date="tomorrow", start="09:00", title="Team review")

            async def calendar(key):
                return await call_skill(h, key, name="web.calendar", args=dict(args))

            assert not (await calendar("wrong"))["ok"] and not opened
            args["start"] = "10:00"
            assert (await calendar("new"))["ok"] and (await calendar("retry"))["ok"]
            assert len(opened) == 1 and "eventedit" in opened[0]
            look = await call_tool(h, "look", "read")
            assert look["calendar"]["displayed"] == {"start": "09:00", "end": "10:00"}
            wrong = await call_tool(h, "act", "wrong-save", lines=["click @e3"])
            assert not wrong["ok"] and "09:00" in wrong["results"][0] and not fields.acts
            await say_line(h, "Fix that time")
            h.shell.window = WindowInfo(hwnd=12, app="chrome", title="Inbox - Gmail")
            again = await call_tool(h, "act", "inbox-save", lines=['click @"Save button"'])
            assert not again["ok"] and "expected 10:00" in again["results"][0]
            await say_line(h, "Fix that event. It should start at 10 AM")
            assert not (await calendar("duplicate"))["ok"] and len(opened) == 1
            args["action"] = "edit"
            assert (await calendar("edit"))["ok"] and "/day/" in opened[-1]
            assert len(opened) == 2 and "TEMPLATE" not in opened[-1]
            wrong = await call_tool(h, "act", "key-save", lines=["press ctrl+s"])
            assert not wrong["ok"] and not h.inp.events
            fields.elements[0] = el(1, "combobox", "Start time", "10:00am")
            fields.elements[1] = el(2, "combobox", "End time", "11:00am")
            saved = await call_tool(h, "act", "right-save", lines=['click @"Save button"'])
            assert saved["ok"] and fields.acts == [(3, "invoke", "")]
        finally:
            await h.session.stop()

    asyncio.run(main())
