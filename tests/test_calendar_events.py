"""office.calendar_event: an event from the user's words through the calendar's own route, never its screen.

On 21 Dec, with the Teams calendar in front, "a new event for tomorrow Tuesday at 4 pm called dummy event" was clicked
and typed through Teams: the name went in twice, the event landed on Monday, the time was never set. These tests use
a fixed clock (Monday 21 Dec 2026, 18:43), fixed zones, fake windows, a fake Outlook and a recording URL opener: no
calendar, browser, Teams or Outlook of the user's is touched.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from voxling.core.types import Element
from voxling.skills import events, google_calendar, office, web
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, DraftTracker, SkillRunner, catalogue, check_args
from voxling.skills.when import WhenError, parse_when, spoken

from tests.test_browser_tasks import EDGE, launched, pc, settings, window  # noqa: F401 - the launched fixture

NOW = datetime(2026, 12, 21, 18, 43)  # a Monday
PROGID = "AppX" + "sz2w8kr3vqa5h0xgxy7bdt9816yyqntm"  # the shape of the new Teams' ProgId for msteams:
CLASSIC = r"C:\Users\Old\AppData\Local\Microsoft\Teams\current\Teams.exe"
NEW_EXE = r"C:\Program Files\WindowsApps\MSTeams_26334.1708.5530.6563_x64__8wekyb3d8bbwe\ms-teams.exe"
# 21 Dec on this PC: the new Teams installed and running, the user's choice for msteams: still the classic Teams
NEW_AND_STALE = events.TeamsApps(new_progid=PROGID, handler_progid="TeamsURL", handler_exe=CLASSIC,
                                 handler_exists=True, running=(NEW_EXE,))


def zone(name: str):
    from PySide6.QtCore import QTimeZone

    z = QTimeZone(name.encode())
    assert z.isValid(), name
    return z


# =========================================================================== the words


@pytest.mark.parametrize("words,expected", [
    ("tomorrow at 4pm", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("Okay, I want you to create a new event for tomorrow Tuesday. At 4:00 p.m. and name it dummy event.",
     "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("next Monday 10 to 11", "Monday 28 December 2026, 10:00 to 11:00"),
    ("in 2 hours", "Monday 21 December 2026, 20:43 to 21:43"),
    ("in half an hour", "Monday 21 December 2026, 19:13 to 20:13"),
    ("December 24 at 3pm for 30 minutes", "Thursday 24 December 2026, 15:00 to 15:30"),
    ("2026-12-22 16:00", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("22/12 at noon", "Tuesday 22 December 2026, 12:00 to 13:00"),
    ("tonight at 8", "Monday 21 December 2026, 20:00 to 21:00"),
    ("tomorrow afternoon at 4", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("11 to 1pm tomorrow", "Tuesday 22 December 2026, 11:00 to 13:00"),
    ("on the 28th at 10am", "Monday 28 December 2026, 10:00 to 11:00"),
    ("a 2 hour meeting tomorrow at 2pm", "Tuesday 22 December 2026, 14:00 to 16:00"),
    ("Sync 12 tomorrow at 9:15am", "Tuesday 22 December 2026, 09:15 to 10:15"),
    ("at 4pm", "Tuesday 22 December 2026, 16:00 to 17:00"),  # 16:00 has passed today
    ("January 5 at 9am", "Tuesday 5 January 2027, 09:00 to 10:00"),  # past this year: next year
    # Arabic, with Arabic-Indic digits and spelled-out hours
    ("غدا الساعة 4 العصر", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("بكرة الساعة اربعة العصر", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("بعد ساعتين", "Monday 21 December 2026, 20:43 to 21:43"),
    ("يوم الخميس من ١٠ إلى ١١ الصبح", "Thursday 24 December 2026, 10:00 to 11:00"),
    ("الثلاثاء الجاي الساعه 10 ونص الصبح", "Tuesday 22 December 2026, 10:30 to 11:30"),
    ("22 ديسمبر الساعة ٥ مساءً", "Tuesday 22 December 2026, 17:00 to 18:00"),
    ("بكره الساعة 3 لمدة ساعة ونص", "Tuesday 22 December 2026, 15:00 to 16:30"),
    # Spanish, French, Dutch
    ("mañana a las 4 de la tarde", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("mañana por la mañana a las 9", "Tuesday 22 December 2026, 09:00 to 10:00"),
    ("el lunes de 10 a 11", "Monday 28 December 2026, 10:00 to 11:00"),
    ("en 2 horas", "Monday 21 December 2026, 20:43 to 21:43"),
    ("demain à 16h", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("mardi 9h30", "Tuesday 22 December 2026, 09:30 to 10:30"),
    ("demain à 9 heures du matin", "Tuesday 22 December 2026, 09:00 to 10:00"),
    ("dans 2 heures", "Monday 21 December 2026, 20:43 to 21:43"),
    ("morgen om 16 uur", "Tuesday 22 December 2026, 16:00 to 17:00"),
    ("volgende maandag van 10 tot 11", "Monday 28 December 2026, 10:00 to 11:00"),
    ("over een half uur", "Monday 21 December 2026, 19:13 to 20:13"),
])
def test_the_users_words_give_the_exact_day_and_time(words, expected):
    assert spoken(parse_when(words, NOW)) == expected


def test_an_hour_without_am_or_pm_is_read_as_office_hours_and_said():
    w = parse_when("tomorrow at 4", NOW)
    assert spoken(w) == "Tuesday 22 December 2026, 16:00 to 17:00" and not w.sure
    assert "No am/pm was said: read as 16:00" in w.guessed
    assert parse_when("tomorrow at 4pm", NOW).sure and not parse_when("tomorrow at 4pm", NOW).guessed
    assert parse_when("tomorrow at 9", NOW).start.hour == 9


def test_the_default_length_is_an_hour_and_duration_and_ranges_change_it():
    assert parse_when("tomorrow at 4pm", NOW).end == datetime(2026, 12, 22, 17, 0)
    assert parse_when("tomorrow at 4pm", NOW, 30).end == datetime(2026, 12, 22, 16, 30)
    w = parse_when("tomorrow 10 to 11:30am", NOW)
    assert (w.start.hour, w.end.hour, w.end.minute, w.said_length) == (10, 11, 30, True)
    assert not parse_when("tomorrow at 4pm", NOW, 30).said_length


@pytest.mark.parametrize("words,why", [
    ("tomorrow", "No start time"),
    ("3/4 at 5pm", "day/month or month/day"),
    ("tomorrow but on Wednesday at 4pm", "two different days"),
    ("February 30 at 9am", "There is no 30 February"),
    ("tomorrow from 3pm to 1pm", "not after the start"),
    ("", "Say the day"),
])
def test_unclear_words_are_refused_with_what_to_ask(words, why):
    with pytest.raises(WhenError, match=why):
        parse_when(words, NOW)


# =========================================================================== links


def _zoned(words="tomorrow at 4pm", name="Asia/Riyadh", duration=None):
    return events._Zoned(parse_when(words, NOW, duration), zone(name))


def test_the_teams_link_is_its_documented_form_with_the_offset_and_spaces_as_percent_20():
    z = _zoned()
    link = events.teams_link("Design & review + خطة", z, "Agenda: one, two", ["sam@example.com", "kim@example.com"])
    assert link.startswith("msteams:/l/meeting/new?")
    assert "+" not in link.split("?", 1)[1] and "%20" in link  # Teams reads "+" as a plus sign
    q = parse_qs(urlsplit(link.replace("msteams:", "https://teams.microsoft.com", 1)).query)
    assert q["subject"] == ["Design & review + خطة"]
    assert q["startTime"] == ["2026-12-22T16:00:00+03:00"] and q["endTime"] == ["2026-12-22T17:00:00+03:00"]
    assert q["content"] == ["Agenda: one, two"] and q["attendees"] == ["sam@example.com,kim@example.com"]
    web_form = events.teams_link("X", z, app=False)
    # In a browser the documented link is Teams' launcher page; the web app itself takes it at /v2/#/ (24 Dec 2026).
    assert web_form.startswith("https://teams.microsoft.com/v2/#/l/meeting/new?subject=X&startTime=")


def test_offsets_follow_the_zone_and_its_clock_changes():
    ny = zone("America/New_York")
    winter = events._Zoned(parse_when("2027-01-12 09:00", NOW), ny)
    summer = events._Zoned(parse_when("2027-07-12 09:00", NOW), ny)
    assert winter.iso(0) == "2027-01-12T09:00:00-05:00" and summer.iso(0) == "2027-07-12T09:00:00-04:00"
    assert winter.utc(0) == "20270112T140000Z"
    with pytest.raises(WhenError, match="clock change"):  # 02:30 does not exist on 14 March 2027 in New York
        events._Zoned(parse_when("2027-03-14 02:30", NOW), ny)


def test_outlook_web_and_google_links():
    z = _zoned("tomorrow 10 to 11:30am", "Europe/Amsterdam")
    link = events.outlook_web_link("Plan", z, "Hi", "Room 1", ["a@example.com"])
    assert link.startswith("https://outlook.office.com/calendar/deeplink/compose?path=/calendar/action/compose"
                           "&rru=addevent&subject=Plan&startdt=2026-12-22T10%3A00%3A00%2B01%3A00"
                           "&enddt=2026-12-22T11%3A30%3A00%2B01%3A00&body=Hi&location=Room%201&to=a@example.com")
    assert events.outlook_web_link("Plan", z, personal=True).startswith("https://outlook.live.com/calendar/0/deeplink")
    g = parse_qs(urlsplit(events.google_link("Plan", z)).query)
    assert g["dates"] == ["20261222T090000Z/20261222T103000Z"] and g["ctz"] == ["Europe/Amsterdam"]
    assert g["action"] == ["TEMPLATE"] and g["text"] == ["Plan"]


# =========================================================================== the skill


@pytest.fixture
def clock(monkeypatch):
    """The fixed clock and zone, the 21 Dec Teams apps; its value: the links opened in the new Teams."""
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: NEW_AND_STALE)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
    monkeypatch.setattr(events, "TEAMS_BEFORE", lambda *a: "before")
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: pytest.fail("no Teams form to read"))
    monkeypatch.setattr(events, "TEAMS_SAVE", lambda *a: pytest.fail("nothing may be saved here"))
    monkeypatch.setattr(events, "FRONT", lambda: None)
    opened: list[tuple[str, str]] = []
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: opened.append((progid, uri)) or (True, ""))
    return opened


@pytest.fixture
def unread(monkeypatch):
    """Google Calendar opens and its page can't be read (what is read there: ``test_google_new_event.py``)."""
    async def pages():
        return frozenset()

    async def make(*_a):
        return google_calendar.Made("unread", "its page did not show")

    monkeypatch.setattr(google_calendar, "open_pages", pages)
    monkeypatch.setattr(google_calendar, "make", make)


def _run(args, ctx=None):
    checked, error = check_args(REGISTRY[events.NAME].params, args)
    assert not error, error
    return asyncio.run(REGISTRY[events.NAME].run(checked, ctx or SkillContext(settings=settings())))


def _run_with_card(args, ctx):
    """As the runner does it for an event with guests: they are looked up, their card comes up, and its own Yes button is
    pressed. A call with guests and no pressed card opens nothing (the fifth review of 25 Dec 2026)."""
    from voxling.core import guest_card
    from voxling.skills import guests

    checked, error = check_args(REGISTRY[events.NAME].params, args)
    assert not error, error
    prepared = asyncio.run(events._prepare(checked, ctx))
    guest_card.press(prepared[events.PLAN][guests.TOKEN])
    return asyncio.run(REGISTRY[events.NAME].run(prepared, ctx))


def test_with_the_teams_calendar_in_front_one_call_opens_the_filled_teams_form(monkeypatch, clock, launched):
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    read = []

    def form(subject, start, _seconds, was):
        read.append((subject, start, was))
        return True, "the form's title reads 'dummy event', its start time 16:00"

    monkeypatch.setattr(events, "TEAMS_FORM", form)
    saves = []
    monkeypatch.setattr(events, "TEAMS_SAVE", lambda *a: saves.append(a) or (
        "saved", "the calendar shows 'Event icon, dummy event, 4:00 PM to 5:00 PM, Tuesday, December 22, 2026'"))
    r = _run({"title": "dummy event", "when": "tomorrow Tuesday at 4:00 p.m."})
    assert r.ok and r.verified is True and not launched  # the stale classic msteams: handler was never used
    (progid, link), = clock
    assert progid == PROGID and link.startswith("msteams:/l/meeting/new?subject=dummy%20event&startTime=2026-12-22T16"
                                                "%3A00%3A00%2B03%3A00&endTime=2026-12-22T17%3A00%3A00%2B03%3A00")
    assert read == [("dummy event", datetime(2026, 12, 22, 16, 0), "before")]
    assert saves == [("dummy event", datetime(2026, 12, 22, 16, 0), events.TEAMS_SAVE_WAIT_S, "before")]
    assert r.data["date"] == "2026-12-22" and r.data["weekday"] == "Tuesday" and r.data["start"] == "16:00"
    assert r.data["end"] == "17:00" and r.data["app"] == "teams" and r.data["sent"] is False
    assert r.data["saved"] is True and r.data["teams"] == "new" and "Event icon, dummy event" in r.seen
    assert "Tuesday 22 December 2026, 16:00 to 17:00" in r.summary and "nothing was sent" in r.summary
    assert "old classic Teams, so it was not used" in r.summary


def test_a_teams_form_that_reads_differently_is_not_reported_as_right(monkeypatch, clock, launched):
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (False, "the form's title reads 'dummy eventdummy event'"))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm"})  # TEAMS_SAVE fails the test if pressed
    assert r.verified is False and "not right yet" in r.summary and r.data["saved"] is False


def test_an_unreadable_teams_form_is_unchecked_and_said_so(monkeypatch, clock, launched):
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (None, ""))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm"})  # never saved unread
    assert r.ok and r.verified is None and "could not read the form back" in r.summary
    assert "the form is open and NOT saved" in r.summary and r.data["saved"] is False


def test_teams_free_uses_its_outlook_com_calendar_in_the_browser(monkeypatch, clock, launched):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams (free)"))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm"})
    assert r.ok and r.data["app"] == "outlook_web" and r.verified is None
    assert launched[0][1].startswith("https://outlook.live.com/calendar/0/deeplink/compose?")
    assert "unchecked and NOT saved" in r.summary


@pytest.mark.parametrize("title,app,start", [
    ("Google Calendar - Week of December 21, 2026 - Google Chrome", "google", "https://calendar.google.com/"),
    ("Calendar - Outlook - Google Chrome", "outlook_web", "https://outlook.office.com/calendar/deeplink/compose?"),
])
def test_a_calendar_page_in_front_is_the_one_used(monkeypatch, clock, launched, unread, title, app, start):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(3, "chrome", title))
    r = _run({"title": "Plan", "when": "next Monday 10 to 11"})
    assert r.ok and r.data["app"] == app and launched[0][1].startswith(start)
    assert "No am/pm was said" in r.summary and "Monday 28 December 2026, 10:00 to 11:00" in r.summary


def test_a_named_calendar_wins_and_google_is_never_a_silent_last_resort(monkeypatch, clock, launched, unread):
    pc(monkeypatch, installed=(EDGE,))
    r = _run({"title": "Plan", "when": "tomorrow at 4pm", "app": "google"})
    assert r.data["app"] == "google" and "calendar.google.com" in launched[-1][1]
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (None, ""))
    r = _run({"title": "Plan", "when": "tomorrow at 4pm"})
    assert r.data["app"] == "teams" and clock[-1][1].startswith("msteams:")
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps())  # no Teams, no Outlook
    n = len(launched)
    r = _run({"title": "Plan", "when": "tomorrow at 4pm"})
    assert not r.ok and len(launched) == n and r.data["ask_user"] is True and r.data["instead"] == "google"
    assert r.error == events.ASK_GOOGLE and r.data["question"] == events.ASK_GOOGLE


def test_words_without_a_time_open_nothing(monkeypatch, clock, launched):
    r = _run({"title": "Plan", "when": "tomorrow"})
    assert not r.ok and not launched and "No start time" in r.summary and r.error == events.NO_WHEN


def test_a_guest_without_an_address_opens_nothing(monkeypatch, clock, launched):
    """A name that is in nobody's list: asked for, never guessed (``test_guests`` has the people list and the card)."""
    r = _run({"title": "Plan", "when": "tomorrow at 4pm", "attendees": ["Sam"]})
    assert not r.ok and not launched and "no email address for \"Sam\"" in r.summary and "Never guess" in r.summary
    assert r.data["reason"] == "guest_address" and r.data["ask_user"] is True


def test_the_skill_never_needs_a_yes_and_describes_itself():
    skill = REGISTRY[events.NAME]
    assert skill.risk({"title": "x", "when": "y"}, SkillContext(settings=None)).level == "safe"
    assert skill.describe({"title": "Plan", "when": "tomorrow at 4pm"}).endswith("without sending anything.")


def test_the_form_reader_checks_title_and_start_time_by_their_values():
    def el(n, role, name, value):
        return Element(n, role, name, value=value)

    start = datetime(2026, 12, 22, 16, 0)
    good = [el(1, "field", "Add title", "dummy event"), el(2, "combobox", "Start time", "4:00 PM"),
            el(3, "combobox", "End time", "5:00 PM"), el(4, "combobox", "Start date", "12/22/2026")]
    assert events.read_form(good, "dummy event", start)[0] is True
    assert events.read_form(good[:3], "dummy event", start)[0] is None  # 23 Dec: its day was not read
    twice = [el(1, "field", "Add title", "dummy eventdummy event"), el(2, "combobox", "Start time", "4:00 PM")]
    assert events.read_form(twice, "dummy event", start)[0] is False
    late = [el(1, "field", "Add title", "dummy event"), el(2, "combobox", "Start time", "7:00 AM")]
    assert events.read_form(late, "dummy event", start)[0] is False
    assert events.read_form([el(1, "button", "Save", "")], "dummy event", start) == (None, "")


# --------------------------------------------------------------------------- classic Outlook (a fake)


class _Appointment:
    def __init__(self):
        self.Subject = self.Location = self.Body = self.RequiredAttendees = ""
        self.Start = self.End = None
        self.MeetingStatus = 0
        self.saved = self.shown = self.sent = False

    def Save(self):
        self.saved = True

    def Display(self, modal):
        self.shown = True

    def Send(self):  # never called
        self.sent = True


class _Outlook:
    Name = "Outlook"

    def __init__(self):
        self.items: list[_Appointment] = []

    def CreateItem(self, kind):
        assert kind == 1  # olAppointmentItem
        item = _Appointment()
        self.items.append(item)
        return item


class _Com(office.ComLayer):
    def __init__(self):
        self.app = _Outlook()

    def call(self, fn, timeout):
        return fn()

    def active(self, progid):
        return self.app if progid == office.OUTLOOK else None

    def create(self, progid):
        return self.app


@pytest.fixture
def outlook(monkeypatch, clock):
    layer = _Com()
    previous = office.use_com_layer(layer)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: True)
    yield layer.app
    office.use_com_layer(previous)


def test_classic_outlook_saves_an_event_without_attendees_and_reads_it_back(outlook, launched):
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "location": "Room 1", "details": "a\nb"})
    item, = outlook.items
    assert item.Start == datetime(2026, 12, 22, 16, 0) and item.End == datetime(2026, 12, 22, 17, 0)
    assert item.Subject == "dummy event" and item.Location == "Room 1" and item.Body == "a\r\nb"
    assert item.saved and item.shown and not item.sent and not launched
    assert r.ok and r.verified is True and r.data["saved"] is True and r.data["app"] == "outlook"
    assert "2026-12-22 16:00 to 17:00" in r.seen and "nothing was sent" in r.summary


def test_classic_outlook_meeting_with_attendees_is_shown_unsent_for_the_user(outlook, launched):
    # The request says the address: one that only came with the call is not the user's (``skills.guests.resolve``).
    said = SkillContext(settings=settings(), request="Set up a review next Monday 10 to 11 with sam@example.com")
    args = {"title": "Review", "when": "next Monday 10 to 11", "attendees": ["sam@example.com"]}
    refused = _run(args, said)  # with no card pressed for the guest, nothing is opened
    assert not refused.ok and refused.data["reason"] == "card" and not outlook.items
    r = _run_with_card(args, said)
    item, = outlook.items
    assert item.MeetingStatus == 1 and item.RequiredAttendees == "sam@example.com"
    assert not item.saved and item.shown and not item.sent
    assert r.data["saved"] is False and "NOT sent" in r.summary and r.verified is True


def test_an_outlook_event_that_reads_back_wrong_is_not_verified(outlook, monkeypatch):
    class Shifted(_Appointment):  # a profile in another zone: Outlook moves the time
        def __setattr__(self, key, value):
            if key == "Start" and value is not None:
                value = value.replace(hour=value.hour - 3)
            super().__setattr__(key, value)

    monkeypatch.setattr(outlook, "CreateItem", lambda kind: outlook.items.append(Shifted()) or outlook.items[-1])
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm"})
    assert r.verified is False and "not right yet" in r.summary


def test_the_new_outlook_in_front_opens_its_web_calendar(monkeypatch, clock, launched):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(4, "olk", "Calendar - Outlook"))
    r = _run({"title": "Plan", "when": "tomorrow at 4pm"})
    assert r.data["app"] == "outlook_web" and "outlook.office.com" in launched[0][1]


# =========================================================================== the runner


def _runner(tmp_path):
    return SkillRunner(SimpleNamespace(**vars(settings()), confirmations=False, skills_enabled=True), home=tmp_path,
                       registry={n: REGISTRY[n] for n in (events.NAME, "web.calendar")})


def _call(r, request, name, args):
    r.drafts = DraftTracker(request)
    return asyncio.run(r.call(name, args, mode="background", confirm=None))


def test_the_users_one_clear_time_wins_over_a_wrong_day_from_the_model(monkeypatch, clock, launched, tmp_path):
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (None, ""))
    said = "I want you to create a new event for tomorrow Tuesday. At 4:00 p.m. and name it dummy event."
    out = _call(_runner(tmp_path), said, events.NAME, {"title": "dummy event", "when": "Monday 4pm"})
    assert out["ok"] and out["data"]["date"] == "2026-12-22" and out["data"]["start"] == "16:00"
    out = _call(_runner(tmp_path), said, events.NAME, {"title": "dummy event"})  # when left out
    assert out["ok"] and out["data"]["date"] == "2026-12-22"
    # Two times in the words: the model's reading stands.
    out = _call(_runner(tmp_path), "my call ends at 3pm, so add an event tomorrow at 5pm", events.NAME,
                {"title": "Gym", "when": "tomorrow at 5pm"})
    assert out["data"]["start"] == "17:00"


def test_web_calendar_without_its_date_takes_it_from_the_users_words(monkeypatch, clock, launched, tmp_path):
    pc(monkeypatch, installed=(EDGE,))
    out = _call(_runner(tmp_path), "Open my Gmail calendar and add an event at 4:00 p.m. tomorrow, name it dummy event",
                "web.calendar", {"action": "create", "start": "16:00", "title": "dummy event"})
    assert out["ok"] and out["data"]["date"] == "2026-12-22" and out["data"]["start"] == "16:00"
    assert "eventedit" in launched[0][1] and "dummy" in unquote(launched[0][1])


# =========================================================================== catalogue and rules


def test_the_catalogue_grew_by_exactly_the_new_line():
    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) <= CATALOGUE_BUDGET
    line, = [l for l in text.splitlines() if l.startswith(events.NAME + "(")]
    assert line.startswith("office.calendar_event(title, when")
    without = catalogue({k: v for k, v in registry.items() if k != events.NAME},
                        budget=CATALOGUE_BUDGET - len(line.encode()) - 1)
    assert [l for l in text.splitlines() if l != line] == without.splitlines()
    # + 4: office.excel_chart's series and separate; + 60: office.word_rewrite's line (tests/test_word_rewrite.py)
    # + the line of office.calendar_check, which only looks (22 Dec): 75
    check, = [l for l in text.splitlines() if l.startswith("office.calendar_check(")]
    assert check == "office.calendar_check(title?, when?, …): Is an event on the calendar?…"
    # + 11: images.generate's for_deck (tests/test_deck_pictures.py)
    # + 64: web.pick's line (tests/test_web_navigation.py)
    # + 190: the lines of web.scroll, web.press and web.type (tests/test_web_act.py)
    # (web.press and web.type have their room only while they are switched on: voxling/core/features.py)
    from voxling.skills.runner import CATALOGUE_BUDGET_ALL

    assert CATALOGUE_BUDGET_ALL == 7_589 + 4 + 60 + 64 + 190 + len(line.encode()) + 1 + len(check.encode()) + 1 + len(", for_deck?")


def test_the_rules_send_every_new_event_to_the_skill():
    from voxling.brain.live import topics
    from voxling.brain.prompt import DOCUMENT_WORKFLOW

    assert topics.topic_of(events.NAME) == "calendar" and topics.topic_of("web.calendar") == "calendar"
    assert topics.APP_TOPICS["ms-teams"] == "calendar"
    rules = topics.RULES["calendar"]
    assert "office.calendar_event" in rules and "Never click or type through a calendar's screen" in rules
    assert "Corrections to an event" in rules and "Never call office.calendar_event without its action for a correction" in rules
    assert "office.calendar_event" in DOCUMENT_WORKFLOW and "Teams" in topics.TOPICS["calendar"]


def test_the_calendar_the_user_names_is_used_even_with_another_in_front(monkeypatch, clock, launched, unread, tmp_path):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    out = _call(_runner(tmp_path), "Open my Gmail calendar and add an event at 4 p.m. tomorrow called dummy event",
                events.NAME, {"title": "dummy event", "when": "tomorrow at 4pm"})
    assert out["ok"] and out["data"]["app"] == "google" and "calendar.google.com" in launched[-1][1]
    assert events.named_in("put it in my outlook.com calendar") == "outlook_web"
    assert events.named_in("في تيمز") == "teams" and events.named_in("Teams or Gmail?") == ""
    monkeypatch.setattr(events, "FRONT", lambda: window(6, "chrome", "Inbox - Gmail - Google Chrome"))
    assert events.pick("auto")[0] == "google"


# =========================================================================== 21 Dec: the right Teams, saved, asked


@pytest.mark.parametrize("apps,route", [
    # the new Teams installed, the user's choice still the classic Teams.exe (21 Dec): the new Teams, by its ProgId
    (NEW_AND_STALE, "new"),
    # the new Teams is itself the choice for msteams:
    (events.TeamsApps(new_progid=PROGID, handler_progid=PROGID, running=(NEW_EXE,)), "new"),
    # both installed, classic chosen and even running: never the classic one while the new Teams is here
    (events.TeamsApps(new_progid=PROGID, handler_progid="TeamsURL", handler_exe=CLASSIC, handler_exists=True,
                      running=(CLASSIC,)), "new"),
    # only the classic Teams, the one running: its handler
    (events.TeamsApps(handler_progid="TeamsURL", handler_exe=CLASSIC, handler_exists=True, running=(CLASSIC,)),
     "classic"),
    (events.TeamsApps(handler_exe=CLASSIC, handler_exists=True), "classic"),
    # a handler whose program is gone, or that is not the Teams running: stale, and no new Teams to use
    (events.TeamsApps(handler_exe=CLASSIC, handler_exists=False), ""),
    (events.TeamsApps(handler_exe=CLASSIC, handler_exists=True, running=(NEW_EXE,)), ""),
    # neither
    (events.TeamsApps(), ""),
])
def test_the_teams_that_opens_the_link(apps, route):
    assert events.teams_route(apps)[0] == route
    assert apps.stale == (bool(apps.handler_exe) and not apps.handler_is_new and (
        not apps.handler_exists or bool(apps.new_progid) or (bool(apps.running) and CLASSIC not in apps.running)))


def test_only_the_classic_teams_opens_through_its_own_handler(monkeypatch, clock, launched):
    only = events.TeamsApps(handler_progid="TeamsURL", handler_exe=CLASSIC, handler_exists=True, running=(CLASSIC,))
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: only)
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "teams", "Calendar | Microsoft Teams"))
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (None, ""))
    r = _run({"title": "Plan", "when": "tomorrow at 4pm"})
    assert r.ok and not clock and launched[0][0] == "default" and launched[0][1].startswith("msteams:/l/meeting/new?")
    assert r.data["teams"] == "classic" and r.data["saved"] is False


def test_the_opener_refuses_anything_but_a_teams_link_and_an_appx_progid():
    assert events._open_in_teams_windows("https://example.com", PROGID) == (False, "not a Teams link")
    assert events._open_in_teams_windows("msteams:/l/meeting/new?subject=x", "TeamsURL") == (False, "not a Teams link")


def test_no_usable_teams_asks_before_another_calendar(monkeypatch, clock, launched):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(handler_exe=CLASSIC, handler_exists=False))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm"})
    assert not r.ok and not launched and not clock
    assert r.data["ask_user"] is True and r.data["instead"] == "teams_web" and r.error == events.ASK_TEAMS_WEB
    assert "Ask the user exactly this question" in r.summary and 'app="teams_web"' in r.summary
    # after the user's yes: Teams' own form, on the web, though the Teams app is the window in front. No browser window
    # can be read here, so the form is not read back and nothing is saved (tests/test_teams_calendar.py reads it).
    from types import SimpleNamespace

    from voxling.skills import calendar_change, event_form
    from voxling.win.uia import PageItems

    monkeypatch.setattr(calendar_change, "HANDS", lambda: SimpleNamespace(
        page=lambda *a, **k: PageItems(error="closed"), fields=lambda hwnd: [], front=lambda hwnd: True, close=lambda: None))
    monkeypatch.setattr(event_form, "LOAD_S", 0.05)
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "app": "teams_web"})
    assert r.ok and launched[-1][1].startswith("https://teams.microsoft.com/v2/#/l/meeting/new?subject=dummy%20event")
    assert r.data["saved"] is False and r.data["app"] == "teams_web" and "NOT saved" in r.summary
    # no browser, classic Outlook set up: Outlook is offered, never opened unasked
    pc(monkeypatch, installed=())
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: True)
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "app": "teams"})
    assert not r.ok and r.data["instead"] == "outlook" and r.error == events.ASK_TEAMS_OUTLOOK


def test_teams_that_does_not_open_the_link_asks_and_never_falls_back(monkeypatch, clock, launched):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: (False, "Windows error 1155"))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "app": "teams"})
    assert not r.ok and not launched and r.data["question"] == events.ASK_TEAMS_WEB
    assert "Windows error 1155" in r.summary


def test_a_meeting_with_attendees_is_checked_and_left_for_the_user_to_send(monkeypatch, clock, launched):
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (True, "the form's title reads 'Review', its start time 10:00"))
    said = SkillContext(settings=settings(), request="Schedule a review in Teams next Monday at 10 with sam@example.com")
    args = {"title": "Review", "when": "next Monday 10am", "app": "teams", "attendees": ["sam@example.com"]}
    refused = _run(args, said)  # with no card pressed for the guest, no form is opened
    assert not refused.ok and refused.data["reason"] == "card" and not clock and not launched
    r = _run_with_card(args, said)
    assert r.ok and r.verified is True and r.data["saved"] is False and "NOT sent" in r.summary  # TEAMS_SAVE untouched
    assert "attendees=sam@example.com" in clock[0][1]


@pytest.mark.parametrize("state,seen,verified,said", [
    ("unsaved", "the Teams form shows no Save button Voxling can press", None, "The form is open and NOT saved"),
    ("unconfirmed", "the form closed after Save, but the event was not found in the calendar view", None,
     "it should be saved but was not confirmed"),
])
def test_a_save_that_is_not_read_back_is_never_reported_saved(monkeypatch, clock, launched, state, seen, verified,
                                                               said):
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (True, "the form's title reads 'dummy event'"))
    monkeypatch.setattr(events, "TEAMS_SAVE", lambda *a: (state, seen))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "app": "teams"})
    assert r.ok and r.verified is verified and r.data["saved"] is False and said in r.summary
    assert "Never call this again" in r.summary and "Made the event" not in r.summary


def test_the_quick_form_is_read_by_day_and_time():
    start = datetime(2026, 12, 22, 16, 0)
    quick = [Element(1, "field", "Add title", value="dummy event"),
             Element(2, "button", "Tue 12/22/2026 4:00 PM - 5:00 PM")]
    assert events.read_form(quick, "dummy event", start)[0] is True
    monday = [Element(1, "field", "Add title", value="dummy event"),
              Element(2, "button", "Mon 12/21/2026 10:00 PM - 10:30 PM")]  # 21 Dec: the wrong day and time
    ok, seen = events.read_form(monday, "dummy event", start)
    assert ok is False and "start time 22:00" in seen
    wrong_day = [Element(1, "field", "Add title", value="dummy event"),
                 Element(2, "combobox", "Start date", value="12/21/2026"),
                 Element(3, "combobox", "Start time", value="4:00 PM")]
    assert events.read_form(wrong_day, "dummy event", start) == (
        False, "the form's title reads 'dummy event', its day Monday 21 December 2026, its start time 16:00")
    # Save: exactly one enabled button named Save, never Send
    save = Element(9, "button", "Save")
    assert events.save_button([Element(8, "button", "Send"), save]) is save
    assert events.save_button([Element(8, "button", "Send")]) is None
    assert events.save_button([save, Element(10, "button", "save")]) is None
    assert events.save_button([Element(9, "button", "حفظ")]) is not None


@pytest.mark.parametrize("words", [
    "I want you to create a new event on my team's calendar for tomorrow at 4:00 p.m.",  # en, 21 Dec
    "put it in my teams' calendar",
    "add it to my team calendar",
    "create it in Microsoft Teams",
    "أضف موعدا في تقويم تيمز غدا الساعة 4",  # ar
    "ضيفه على التيمز",
    "crea un evento en Teams mañana a las 4",  # es
    "ajoute un événement dans mon calendrier Teams",  # fr
    "zet het in mijn Teams-agenda",  # nl
])
def test_teams_in_the_users_words(words):
    assert events.named_in(words) == "teams"


def test_a_team_of_people_and_two_calendars_name_no_calendar():
    assert events.named_in("schedule a team meeting tomorrow at 4") == ""
    assert events.named_in("Teams or Gmail?") == ""
    assert events.named_in("open teams on the web") == "teams_web"


def test_outlook_named_but_failing_asks_before_teams(monkeypatch, outlook, launched):
    def broken(kind):
        raise RuntimeError("profile not set up")

    monkeypatch.setattr(outlook, "CreateItem", broken)
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda *a: pytest.fail("Teams may not open unasked"))
    r = _run({"title": "dummy event", "when": "tomorrow at 4pm", "app": "outlook"})
    assert not r.ok and r.data["instead"] == "teams" and r.error == events.ASK_OUTLOOK_TEAMS and not launched


def test_the_runner_marks_the_question_as_asking(monkeypatch, clock, launched, tmp_path):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps())
    out = _call(_runner(tmp_path), "make an event on my teams calendar tomorrow at 4pm called dummy event",
                events.NAME, {"title": "dummy event", "when": "tomorrow at 4pm"})
    assert out["status"] == "asking" and out["data"]["question"] == events.ASK_TEAMS_WEB and not launched


def test_web_calendar_opens_google_only_when_named_or_in_front(monkeypatch, clock, launched, tmp_path):
    pc(monkeypatch, installed=(EDGE,))
    monkeypatch.setattr(events, "FRONT", lambda: window(5, "ms-teams", "Calendar | Microsoft Teams"))
    args = {"action": "create", "date": "2026-12-22", "start": "16:00", "title": "dummy event"}
    out = _call(_runner(tmp_path), "I want you to create the event on this calendar you see in front of you",
                "web.calendar", dict(args))
    assert not out["ok"] and not launched and out["data"]["reason"] == "google_not_named"
    assert "The calendar in front is Microsoft Teams" in out["summary"] and "office.calendar_event" in out["summary"]
    out = _call(_runner(tmp_path), "put it in my google calendar", "web.calendar", dict(args))
    assert out["ok"] and "calendar.google.com" in launched[-1][1]
    monkeypatch.setattr(events, "FRONT", lambda: window(6, "chrome", "Google Calendar - Week of December 21, 2026"))
    out = _call(_runner(tmp_path), "add it there", "web.calendar", dict(args))
    assert out["ok"]
