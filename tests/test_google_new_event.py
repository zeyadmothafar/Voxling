"""A new event in Google Calendar is saved by Voxling, and "the same event" needs no second telling.

23 Dec 2026: "Create the same event on my Gmail calendar, please." Voxling opened the filled form and told the user to save
it. Stand-ins only (``google_page.py``): no browser, no account and nothing of the user's is touched.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime

import pytest

from tests.google_page import LANGUAGES, GooglePage, event
from tests.test_calendar_events import zone
from tests.test_google_calendar import Desk
from voxling.core import allow_all, consent
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.skills.base import SkillContext

NOW = datetime(2026, 12, 23, 10, 0)  # a Wednesday
TODAY, FRIDAY = NOW.date(), date(2026, 12, 25)
TITLE = "dummy event"
SAID = "Create an event in my Google calendar for Friday 25 December at 7 pm called dummy event"
WHEN = "Friday 25 December at 7 pm"
GUESTS = ["sam@example.com", "kim@example.com"]
# The request as the user says it with guests: an address counts as theirs only when it stands in their own words
# (``guests.resolve``; one that only the call carries is offered on the card and never taken).
WITH_GUESTS = f"{SAID} and invite sam@example.com and kim@example.com"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ch, {"GAP_S": 0.001, "GONE_S": 0.3}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    consent.drop()
    yield
    consent.drop()


def page_of(there=(), **kw):
    return GooglePage([event("Budget", TODAY, "09:00", "10:00"), *there], at=TODAY, today=TODAY, **kw)


def make(page, monkeypatch, words=SAID, answer=True, settings=None, **args):
    desk = Desk(page, monkeypatch, settings=settings)
    return desk, desk.say(words, answer, **{"action": "make", "when": WHEN, **args})


def spots(page):
    return [(e.title, e.day, e.a, e.b) for e in page.events if e.title != "Budget"]


def unsure(out) -> bool:
    """The runner tells the model that this was not seen done."""
    return "verified" not in out and bool(out["data"].get("unconfirmed"))


MADE = [(TITLE, FRIDAY, 19 * 60, 20 * 60)]


# =========================================================================== saving


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("app", ["chrome", "msedge"])
def test_an_event_without_guests_is_saved_and_seen_on_the_calendar(monkeypatch, lang, app):
    page = page_of(lang=lang, app=app)
    desk, out = make(page, monkeypatch)
    assert out["ok"] and out["verified"] is True and out["data"]["saved"] is True and out["data"]["sent"] is False, out
    assert spots(page) == MADE and page.pressed.count("save") == 1 and not desk.asked and not page.emails
    assert "Google Calendar shows 'dummy event' on Friday 25 December 2026 at 19:00" in out["seen"]
    assert "nothing was sent" in out["summary"] and "NOT saved" not in out["summary"]


def test_a_day_in_another_week_is_looked_up_there(monkeypatch):
    page = page_of()
    _desk, out = make(page, monkeypatch, "Create dummy event in Google Calendar on 14 January 2027 at 9 am",
                      when="14 January 2027 at 9 am", duration=30)
    assert out["verified"] is True and spots(page) == [(TITLE, date(2027, 1, 14), 540, 570)], out


def test_a_page_that_loads_slowly_is_waited_for(monkeypatch):
    _desk, out = make(page_of(slow=5), monkeypatch)
    assert out["verified"] is True, out


def test_the_page_of_a_new_event_with_another_day_is_never_saved(monkeypatch):
    page = page_of(new_day=TODAY)
    _desk, out = make(page, monkeypatch)
    assert out["verified"] is False and not spots(page) and "save" not in page.pressed and out["data"]["saved"] is False
    assert "its day Wednesday 23 December 2026" in out["summary"] and "NOT saved" in out["summary"]
    assert "Never tell the user that it is on that day" in out["summary"] and "Tell the user the exact day" not in out["summary"]


@pytest.mark.parametrize("how", [{"new_shown": False}, {"signed_in": False}, {"names": {"title": "Zzz"}}])
def test_a_page_that_can_not_be_read_is_said_and_left_open(monkeypatch, how):
    page = page_of(**how)
    _desk, out = make(page, monkeypatch)
    assert out["ok"] and unsure(out) and not spots(page) and "save" not in page.pressed, out
    assert "could not read it" in out["summary"] and "open and NOT saved" in out["summary"] and out["data"]["saved"] is False


def test_a_browser_voxling_may_not_look_at_is_left_alone(monkeypatch):
    page = page_of()
    monkeypatch.setattr(gc, "_browser_windows", lambda: [])
    _desk, out = make(page, monkeypatch)
    assert unsure(out) and not spots(page) and page.reads == 0 and "do not let Voxling look at the browser" in out["summary"]


def test_an_old_page_of_the_same_name_is_not_the_new_one(monkeypatch):
    """A form left open on Wednesday stays in front: it is judged by its own day, and never saved."""
    page = page_of()
    page.launch(None, events.google_link(TITLE, events._Zoned(events.parse_when("today at 7 pm", NOW), events.ZONE())))
    old, page.opened = page.opened[0], []
    desk = Desk(page, monkeypatch)
    monkeypatch.setattr(events.browsers, "LAUNCH", lambda _b, url: page.opened.append(url) or (True, "Opened"))  # never shows
    out = desk.say(SAID, action="make", when=WHEN)
    assert out["verified"] is False and not spots(page) and "save" not in page.pressed and page.opened != [old]


def test_an_event_shown_at_another_time_is_told_and_not_touched(monkeypatch):
    page = page_of(lands="17:00")  # the account is in another time zone
    _desk, out = make(page, monkeypatch)
    assert not out["ok"] and out["verified"] is False and "at 17:00, not 19:00" in out["summary"] and "time zone" in out["summary"]
    assert spots(page) == [(TITLE, FRIDAY, 17 * 60, 18 * 60)] and page.pressed.count("save") == 1


def test_a_save_that_shows_nothing_is_not_called_saved(monkeypatch):
    page = page_of(works=False)
    _desk, out = make(page, monkeypatch)
    assert unsure(out) and "was not confirmed" in out["summary"] and page.pressed.count("save") == 1
    assert "would make a second event" in out["summary"] and out["data"]["saved"] is False


def test_the_same_request_twice_saves_one_event(monkeypatch):
    page = page_of()
    desk, _out = make(page, monkeypatch)
    out = asyncio.run(desk.runner.call(events.NAME, {"title": TITLE, "when": WHEN, "action": "make"}, mode="background"))
    assert out["verified"] is True and "Nothing was made again" in out["summary"] and spots(page) == MADE


# =========================================================================== guests


@pytest.mark.parametrize("lang", LANGUAGES)
def test_guests_are_invited_after_one_yes(monkeypatch, lang):
    page = page_of(lang=lang)
    desk, out = make(page, monkeypatch, words=WITH_GUESTS, attendees=GUESTS)
    assert desk.asked == [('Save "dummy event", Friday 25 December 2026, 19:00, and invite sam@example.com, kim@example.com',
                           "Google Calendar emails them the invitation when it is saved.", "send")]
    assert out["verified"] is True and page.emails == ["save"] and spots(page) == MADE, out
    assert out["data"]["sent"] is True and "The invitation went to its 2 guest(s), as the user agreed" in out["summary"]


def test_a_no_opens_saves_and_sends_nothing(monkeypatch):
    page = page_of()
    desk, out = make(page, monkeypatch, answer=False, words=WITH_GUESTS, attendees=GUESTS)
    assert len(desk.asked) == 1 and not out["ok"] and not page.opened and not spots(page) and not page.emails


def test_invitations_are_asked_about_even_when_everything_is_allowed(monkeypatch):
    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    page = page_of()
    desk, out = make(page, monkeypatch, answer=False, words=WITH_GUESTS, attendees=GUESTS)
    assert len(desk.asked) == 1 and not page.emails and not spots(page), out


def test_a_question_nobody_knows_sends_nothing(monkeypatch):
    page = page_of(names={"dont_send": "Rather not", "send": "Off they go"})
    _desk, out = make(page, monkeypatch, words=WITH_GUESTS, attendees=GUESTS)
    assert unsure(out) and not page.emails and not spots(page) and out["data"]["saved"] is False
    assert "could not save it" in out["summary"]


def test_a_wrong_page_with_guests_is_not_saved_either(monkeypatch):
    page = page_of(new_day=TODAY)
    _desk, out = make(page, monkeypatch, words=WITH_GUESTS, attendees=GUESTS)
    assert out["verified"] is False and not page.emails and not spots(page)


# =========================================================================== "the same event"


def same(monkeypatch, words, *, start=datetime(2026, 12, 25, 19, 0), minutes=60, settings=None, **args):
    """What comes of ``words`` after an event was made in Teams, with the call a model makes for them."""
    page = page_of()
    desk = Desk(page, monkeypatch, settings=settings)
    cc.remember(SkillContext(settings=None, opened_tabs=desk.runner.opened_tabs, request=SAID), "teams", TITLE, start,
                minutes=minutes, saved=True, seen="seen")
    return page, desk, desk.say(words, **{"action": "make", "when": "", **args})


@pytest.mark.parametrize("words", [
    "Create the same event on my Gmail calendar, please.",  # the user's own, 23 Dec
    "Put the same one in Google Calendar",
    "Copy it to my Google calendar",
    "أنشئ نفس الحدث في تقويم جوجل",
    "Crea el mismo evento en mi calendario de Google",
    "Crée le même événement dans mon agenda Google",
    "Zet dezelfde afspraak in mijn Google-agenda",
])
@pytest.mark.parametrize("title", [TITLE, "same event", "the same event"])
def test_the_same_event_takes_all_of_the_last_one(monkeypatch, words, title):
    page, desk, out = same(monkeypatch, words, title=title, minutes=45)
    assert out["ok"] and out["verified"] is True and not desk.asked, out
    assert spots(page) == [(TITLE, FRIDAY, 19 * 60, 19 * 60 + 45)]


def test_the_models_own_guess_of_the_day_does_not_win(monkeypatch):
    page, _desk, out = same(monkeypatch, "Create the same event on my Gmail calendar", when="next Friday at 7 pm")
    assert out["verified"] is True and spots(page) == MADE  # and no "25 December or 1 January?" again


@pytest.mark.parametrize("words,spot", [
    ("Make the same event in Google Calendar but at 9 pm", (TITLE, FRIDAY, 1260, 1320)),
    ("Make the same event in Google Calendar on Saturday", (TITLE, date(2026, 12, 26), 1140, 1200)),
    ("Make the same event in Google Calendar for tomorrow at 8 am", (TITLE, date(2026, 12, 24), 480, 540)),
])
def test_what_the_user_says_differently_wins(monkeypatch, words, spot):
    page, _desk, out = same(monkeypatch, words, when="tomorrow at 8 am" if "tomorrow" in words else "")
    assert out["verified"] is True and spots(page) == [spot], out


def test_the_same_event_with_another_name(monkeypatch):
    page, _desk, out = same(monkeypatch, "Make the same event in my Google calendar but call it Lunch", title="Lunch")
    assert spots(page) == [("Lunch", FRIDAY, 1140, 1200)], out


@pytest.mark.parametrize("words,args", [
    ("Create an event for the same time tomorrow called Lunch", {"title": "Lunch", "when": "tomorrow"}),
    ("Create an event called same day delivery tomorrow at 4 pm", {"title": "same day delivery", "when": "tomorrow at 4 pm"}),
    ("Put a dummy event on Monday at 3 pm in Google Calendar", {"title": "Budget review", "when": "Monday at 3 pm"}),
    ("Move the same event to 9 pm", {"title": TITLE, "action": "change", "when": "", "new_when": "9 pm"}),
    ("Delete the same event", {"title": TITLE, "action": "delete", "when": ""}),
])
def test_another_event_is_not_the_same_one(words, args):
    made = {cc.MADE_KEY: {"app": "teams", "title": TITLE, "start": datetime(2026, 12, 25, 19, 0), "minutes": 60}}
    assert cc.same_event(args, words, made) == (args, False)


def test_guests_of_the_last_event_are_never_invited_to_the_same_one(monkeypatch):
    page, desk, out = same(monkeypatch, "Create the same event on my Gmail calendar")
    assert out["verified"] is True and not desk.asked and not page.emails and "guest(s)" not in out["summary"]


def test_nothing_was_made_before_so_nothing_is_the_same(monkeypatch):
    page = page_of()
    out = Desk(page, monkeypatch).say("Create the same event on my Gmail calendar", action="make", when="")
    assert not out["ok"] and not page.opened


def test_next_friday_is_still_asked_about(monkeypatch):
    """25 December or 1 January? That question is right, and stays."""
    page = page_of()
    out = Desk(page, monkeypatch).say("Create an event in Google Calendar next Friday at 7 pm called dummy event", action="make",
                                      when="next Friday at 7 pm")
    assert not out["ok"] and not page.opened and "25 December" in str(out) and "1 January" in str(out), out


# =========================================================================== the log


def test_the_log_has_the_day_and_time_and_never_a_title_or_a_guest(monkeypatch, caplog):
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        make(page_of(), monkeypatch, words=WITH_GUESTS, attendees=GUESTS)
        same(monkeypatch, "Create the same event on my Gmail calendar")
    text = caplog.text
    for part in ("google calendar: the form reads: title right, day 2026-12-25, start 19:00",
                 "google calendar: after Save: found, asked 2026-12-25 19:00", "the same event as the one made last"):
        assert part in text, part
    for private in ("dummy", "Budget", "Sam Lee", "example.com", "eventedit"):
        assert private not in text, private
