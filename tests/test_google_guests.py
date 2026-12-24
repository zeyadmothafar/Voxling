"""Guests, the place and the description of an event in Google Calendar, and "open the event" (office.calendar_event).

24 Dec 2026: "open that calendar, open the event and add one new participant", with the address spoken. The skill failed in
0.09 s ("could not change that event": a change knew only a new name and a new time), and the screen job typed the address
four times in a minute without making a guest of it.

Stand-ins only (``google_page.py``): no browser, no account and nothing of the user's is touched.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime

import pytest

from tests.google_page import LANGUAGES, GooglePage, event
from tests.test_google_calendar import Desk
from voxling.core import allow_all, consent
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.skills import guests
from voxling.skills.base import SkillContext
from voxling.skills.spoken_address import ASK

NOW = datetime(2026, 12, 24, 9, 1)  # a Thursday
TODAY, DAY = NOW.date(), date(2027, 1, 1)  # the event is in the week after this one, as on 24 Dec
TITLE = "dummy event"
WHEN = "1 January 2027 at 7 pm"
SAID = "Open my Google calendar, open the dummy event and add one new participant, sam at example dot com"
SAM, KIM = "sam@example.com", "kim@example.com"
ADD = ('Add sam@example.com to "dummy event", Friday 1 January 2027, 19:00',
       "Google Calendar emails them the invitation when it is saved.", "send")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ch, {"GAP_S": 0.001, "GONE_S": 0.3}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1, "PICK_S": 0.02,
                                 "GUEST_S": 0.1})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    for name, value in (("LIST_S", 0.03), ("LIST_STEADY_S", 0.02), ("LIST_MAX_S", 0.2)):
        monkeypatch.setattr(guests, name, value)
    consent.drop()
    yield
    consent.drop()


def page_of(*people, at=DAY, **kw):
    """The calendar on the event's week; ``people``: the guests it has."""
    event_kw = {k: kw.pop(k) for k in ("place", "notes", "series", "guests") if k in kw}
    return GooglePage([event("Budget", DAY, "09:00", "10:00"), event(TITLE, DAY, "19:00", "20:00", people=people, **event_kw)],
                      at=at, today=TODAY, **kw)


def the_event(page):
    return next(e for e in page.events if e.title != "Budget")


def change(page, monkeypatch, words=SAID, answer=True, **args):
    desk = Desk(page, monkeypatch)
    return desk, desk.say(words, answer, **{"action": "change", "when": WHEN, **args})


# =========================================================================== 24 Dec: a guest by a spoken address


def test_the_request_of_24_dec_is_done_by_the_skill_alone(monkeypatch):
    page = page_of()
    desk, out = change(page, monkeypatch, attendees=["sam at example dot com"])
    assert out["ok"] and out["verified"] is True, out
    assert desk.asked == [ADD]
    assert the_event(page).people == (SAM,) and page.invited == [SAM] and page.emails == ["save"]
    assert out["data"]["added"] == [SAM] and out["data"]["sent"] is True and out["data"]["saved"] is True
    assert "added the guest sam@example.com" in out["summary"] and "The invitation was emailed, as the user agreed" in out["summary"]
    assert "exactly as written here" in out["summary"] and "screen_job" not in out["summary"]
    # Enter went to the guests field once, and never anywhere else (in the title it would save the page).
    assert [p for p in page.pressed if p.startswith("enter")] == ["enter:guests"] and page.pressed.count("save") == 1
    assert page.card is the_event(page)  # and its details are open at the end


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("view", ["day", "week", "month"])
def test_a_guest_is_added_in_every_language_and_view(monkeypatch, lang, view):
    page = page_of(lang=lang, view=view)
    desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["verified"] is True and the_event(page).people == (SAM,) and len(desk.asked) == 1, out


def test_a_no_adds_nobody(monkeypatch):
    page = page_of()
    desk, out = change(page, monkeypatch, answer=False, attendees=[SAM])
    assert out["status"] == "declined" and the_event(page).people == () and not page.emails and "edit" not in page.pressed


def test_no_invitation_when_the_user_said_so(monkeypatch):
    """The guest is asked about all the same, with the address (``test_google_guests_review``): only the email is left out."""
    page = page_of()
    desk, out = change(page, monkeypatch, "Add sam@example.com to the dummy event without sending an invitation", attendees=[SAM])
    assert out["verified"] is True and the_event(page).people == (SAM,), out
    assert desk.asked == [(ADD[0], "No invitation is emailed. The event may still show on their calendar.", "send")]
    assert not page.emails and not page.invited and out["data"]["sent"] is False and "No email was sent to anyone" in out["summary"]
    assert page.pressed.count("dont") == 1


def test_the_invitation_is_asked_about_even_when_everything_is_allowed(monkeypatch):
    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    page = page_of()
    desk, out = change(page, monkeypatch, answer=False, attendees=[SAM])
    assert len(desk.asked) == 1 and the_event(page).people == () and not page.emails, out


def test_someone_the_account_knows_is_picked_from_the_list_and_read_back_by_name(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park"})
    desk, out = change(page, monkeypatch, "Add kim at example dot com to the dummy event", attendees=["kim at example dot com"])
    assert out["verified"] is True and the_event(page).people == (KIM,) and page.invited == [KIM], out
    assert str(("pick", KIM)) in page.pressed and not [p for p in page.pressed if p.startswith("enter")]
    assert "kim@example.com" in out["summary"]  # the address, though the page shows the name


def test_a_page_that_takes_a_guest_only_from_its_list(monkeypatch):
    page = page_of(guest_way="pick")
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["verified"] is True and the_event(page).people == (SAM,) and str(("pick", SAM)) in page.pressed, out


def test_two_guests_and_one_who_is_there_already(monkeypatch):
    page = page_of(KIM)
    desk, out = change(page, monkeypatch, "Add sam@example.com and kim@example.com and lee@example.org to the dummy event",
                       attendees=[SAM, KIM, "lee@example.org"])
    assert out["verified"] is True and the_event(page).people == (KIM, SAM, "lee@example.org"), out
    assert out["data"]["added"] == [SAM, "lee@example.org"] and "kim@example.com was a guest already" in out["summary"]
    assert page.invited == [SAM, "lee@example.org"] and len(desk.asked) == 1


def test_a_guest_who_is_there_already_saves_and_sends_nothing(monkeypatch):
    page = page_of(SAM)
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["ok"] and out["verified"] is True and "was a guest already" in out["summary"], out
    assert "save" not in page.pressed and not page.emails and page.form is None and out["data"]["saved"] is False


# =========================================================================== when the page does not do it


def test_an_address_that_stays_text_is_not_saved_and_the_job_goes_on_from_the_open_page(monkeypatch):
    page = page_of(guest_way="none")
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and out["error"] == ch.NOT_CHANGED and the_event(page).people == () and not page.emails, out
    assert "save" not in page.pressed and page.form is not None  # its page is open, not saved
    text = out["summary"]
    assert "did not become a guest" in text and "Nothing was saved, and no email was sent" in text
    # The fallback gets the event, where its page stands and each step. Google's question about the email is never its to
    # answer, and the user's yes does not go with it: that was a yes to this skill's own question.
    for part in ("screen_job", "the event dummy event on Friday 1 January 2027 at 19:00",
                 "its own page is open and NOT saved, with the address typed in the guests field and not added",
                 "do not open the event a second time", "add the guest sam@example.com", "type the address ONCE",
                 "press Enter once only when no list is open under the field", "click Save once", "do NOT answer it"):
        assert part in text, part
    assert "click Send" not in text and "The user has said yes already" not in text
    assert consent.take("In Google Calendar, the event dummy event on Friday") is None


def test_enter_is_never_pressed_when_the_focus_is_not_in_the_guests_field(monkeypatch):
    page = page_of()
    monkeypatch.setattr(page, "fill", lambda item, text, fill=page.fill: (fill(item, text), setattr(page, "focus", "title"))[0])
    monkeypatch.setattr(page, "leave", lambda item: None)  # the focus does not come when it is asked for
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and not [p for p in page.pressed if p.startswith("enter")] and "save" not in page.pressed
    assert the_event(page).people == () and "screen_job" in out["summary"]


def test_a_page_without_a_guests_field_is_left_as_it_is(monkeypatch):
    page = page_of(names={"guest_field": "Who is coming"})
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and "shows no guests field that Voxling knows" in out["summary"] and "save" not in page.pressed
    assert "its own page is open, with nothing changed on it" in out["summary"] and "Add guests" in out["summary"]


def test_googles_question_in_unknown_words_sends_nothing(monkeypatch):
    page = page_of(names={"dont_send": "Rather not", "send": "Off they go"})
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and not page.emails and the_event(page).people == () and "screen_job" in out["summary"]


def test_a_calendar_that_does_not_ask_about_an_email_is_said_so(monkeypatch):
    page = page_of()
    monkeypatch.setattr(page, "_next", lambda question: page._do())  # saved without any question
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["ok"] and the_event(page).people == (SAM,) and out["data"]["sent"] is False
    assert "did not ask about an email, so it is not known whether the guests got one" in out["summary"]


# =========================================================================== an address that can't be read


def test_an_address_that_can_not_be_read_is_asked_for_once(monkeypatch):
    """Of a guest to take out. A name to ADD is looked up and asked about on the guest card (``test_guests``)."""
    page = page_of(SAM)
    desk, out = change(page, monkeypatch, "Take my brother out of the dummy event", remove_guests=["my brother"])
    assert not out["ok"] and out["data"]["ask_user"] is True and out["data"]["question"] == ASK and out["error"] == ASK, out
    assert "spell or type" in out["summary"] and "Never guess" in out["summary"] and not desk.asked and page.reads == 0
    again = desk.say("Take my brother out of the dummy event bro at home", action="change", when=WHEN, remove_guests=["bro at home"])
    assert not again["ok"] and not again["data"].get("ask_user") and "Do not ask again" in again["summary"]
    assert "type it in Voxling's window" in again["summary"]
    spelled = desk.say("s a m at example dot com", action="change", when=WHEN, remove_guests=["s a m at example dot com"])
    assert spelled["verified"] is True and the_event(page).people == ()


def test_a_new_event_takes_its_guests_as_they_were_said(monkeypatch):
    page = GooglePage([event("Budget", TODAY, "09:00", "10:00")], at=TODAY, today=TODAY)
    desk = Desk(page, monkeypatch)
    monkeypatch.setattr(events, "ZONE", lambda: __import__("tests.test_calendar_events", fromlist=["zone"]).zone("Asia/Riyadh"))
    out = desk.say("Create an event in my Google calendar on 1 January 2027 at 7 pm called dummy event and invite sam at example dot "
                   "com", action="make", when=WHEN, attendees=["sam at example dot com"])
    assert desk.asked == [('Save "dummy event", Friday 1 January 2027, 19:00, and invite sam@example.com',
                           "Google Calendar emails them the invitation when it is saved.", "send")]
    assert out["verified"] is True and the_event(page).people == (SAM,) and page.invited == [SAM], out
    unclear = desk.say("Create an event on 2 January 2027 at 7 pm called Lunch and invite my brother", action="make", title="Lunch",
                       when="2 January 2027 at 7 pm", attendees=["my brother"])
    # A name nobody knows: asked for, and no event is opened for it (``test_guests`` has the card and the people list).
    assert not unclear["ok"] and unclear["data"]["reason"] == "guest_address" and unclear["data"]["ask_user"] is True
    assert sum("action=TEMPLATE" in url for url in page.opened) == 1 and [e.title for e in page.events].count("Lunch") == 0


def test_a_guest_for_the_event_made_a_moment_ago_makes_no_second_event(monkeypatch):
    """A call without its action, with attendees: the words say that a guest is added to the event that is there."""
    page = page_of()
    desk = Desk(page, monkeypatch)
    cc.remember(SkillContext(settings=None, opened_tabs=desk.runner.opened_tabs, request="x"), "google", TITLE,
                datetime(2027, 1, 1, 19, 0), minutes=60, saved=True, seen="seen")
    out = desk.say("Open that calendar, open the event and add one new participant, sam at example dot com", when="",
                   attendees=["sam at example dot com"])
    assert out["verified"] is True and [e.title for e in page.events].count(TITLE) == 1 and the_event(page).people == (SAM,), out


# =========================================================================== taking a guest out; place and description


def test_a_guest_is_removed_without_a_question_and_without_an_email(monkeypatch):
    page = page_of(SAM, KIM)
    desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["verified"] is True and the_event(page).people == (KIM,) and not desk.asked and not page.emails, out
    assert "removed the guest sam@example.com" in out["summary"] and "No email was sent to anyone" in out["summary"]
    assert out["data"]["removed"] == [SAM]


def test_someone_who_is_no_guest_is_not_removed(monkeypatch):
    page = page_of(KIM)
    _desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["ok"] and "sam@example.com was not among its guests" in out["summary"] and the_event(page).people == (KIM,)
    assert "save" not in page.pressed


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_place_and_the_description_are_set_and_read_back(monkeypatch, lang):
    page = page_of(lang=lang)
    desk, out = change(page, monkeypatch, "Put the dummy event in Room 4 and write in it: bring the slides", location="Room 4",
                       details="Bring the slides")
    e = the_event(page)
    assert out["verified"] is True and (e.place, e.notes) == ("Room 4", "Bring the slides") and not desk.asked, out
    assert "its place is now 'Room 4'" in out["summary"] and "its description is the new one" in out["summary"]
    assert "Nothing was sent" in out["summary"] and not page.emails


def test_name_time_place_and_guest_in_one_call(monkeypatch):
    page = page_of()
    desk, out = change(page, monkeypatch, "Move the dummy event to 5 pm, call it Lunch, put it in Room 4 and add sam@example.com",
                       new_when="1 January 2027 at 5 pm", new_title="Lunch", location="Room 4", attendees=[SAM])
    e = the_event(page)
    assert out["verified"] is True and (e.title, e.a, e.place, e.people) == ("Lunch", 17 * 60, "Room 4", (SAM,)), out
    assert desk.asked == [('Add sam@example.com to "dummy event", Friday 1 January 2027, 17:00', ADD[1], "send")]
    assert 'it is now "Lunch" on Friday 1 January 2027, 17:00' in out["summary"]


def test_a_change_that_says_nothing_names_what_it_can_do(monkeypatch):
    _desk, out = change(page_of(), monkeypatch, "Change the dummy event")
    assert not out["ok"] and "attendees (the guests to add)" in out["summary"] and "action open" in out["summary"]


# =========================================================================== open the event


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("action", ["open", "show"])
def test_open_shows_the_event_and_changes_nothing(monkeypatch, lang, action):
    page = page_of(SAM, lang=lang, place="Room 4")
    desk = Desk(page, monkeypatch)
    out = desk.say("Open the dummy event on 1 January", action=action, when=WHEN)
    assert out["ok"] and out["verified"] is True and out["data"]["shown"] is True and not desk.asked, out
    assert page.card is the_event(page) and "edit" not in page.pressed and "save" not in page.pressed and page.form is None
    assert SAM in out["data"]["details"] and "Room 4" in out["data"]["details"] and "nothing was changed" in out["summary"]
    assert "its details are open on the calendar" in out["summary"]


def test_open_that_calendar_and_open_the_event(monkeypatch):
    """Google Calendar is not open: it is opened on the event's day, and the event's card on it."""
    page = page_of(showing="closed", slow=3)
    out = Desk(page, monkeypatch).say("Open my Google calendar and open the dummy event", action="open", when=WHEN)
    assert out["verified"] is True and page.opened == ["https://calendar.google.com/calendar/r/day/2027/1/1"], out
    assert page.card is the_event(page) and "Voxling opened Google Calendar in Google Chrome on that day" in out["summary"]


def test_open_finds_the_event_in_another_week_than_the_one_shown(monkeypatch):
    page = page_of(at=TODAY)
    out = Desk(page, monkeypatch).say("Open the dummy event", action="open", when=WHEN)
    assert out["verified"] is True and page.card is the_event(page) and page.pressed[0] == "next", out


def test_the_event_made_last_is_opened_without_its_day(monkeypatch):
    page = page_of(at=TODAY)
    desk = Desk(page, monkeypatch)
    cc.remember(SkillContext(settings=None, opened_tabs=desk.runner.opened_tabs, request="x"), "google", TITLE,
                datetime(2027, 1, 1, 19, 0), minutes=60, saved=True, seen="seen")
    out = desk.say("Open that event", action="open", when="")
    assert out["verified"] is True and page.card is the_event(page), out


def test_an_event_that_is_not_there_is_not_opened(monkeypatch):
    page = page_of()
    out = Desk(page, monkeypatch).say("Open the lunch on 1 January", action="open", title="Lunch", when=WHEN)
    assert not out["ok"] and "is not in Google Calendar" in out["summary"] and page.card is None


def test_an_event_that_does_not_open_is_said_so(monkeypatch):
    page = page_of()
    desk = Desk(page, monkeypatch)
    monkeypatch.setattr(gc.Page, "open", lambda self: (_ for _ in ()).throw(ch.Stuck("pressing the event did not open it")))
    out = desk.say("Open the dummy event", action="open", when=WHEN)
    assert not out["ok"] and "pressing the event did not open it" in out["summary"]


# =========================================================================== other calendars; the log; the speed


def test_in_teams_the_job_goes_to_the_screen_worker_with_every_step():
    plan = {"action": "change", "app": "teams", "title": TITLE, "day": "2027-01-01", "at": "19:00", "new_title": TITLE,
            "new_start": "2027-01-01T19:00:00", "add": [SAM], "email": True, "remove": [KIM], "new_place": "Room 4"}
    text = ch._by_screen(plan, "Microsoft Teams")
    for part in ("screen_job", "In Microsoft Teams, the event dummy event on Friday 1 January 2027 at 19:00", "Open the event",
                 "set its location field to 'Room 4'", "take kim@example.com out of its attendees", "add the guest sam@example.com",
                 "click its attendees field", "Do NOT press Save, Send or Send update", "send it themselves"):
        assert part in text, part
    # Sending is the user's: no job is told to click Send, and none to click Save on a form whose Save sends.
    assert "click Send" not in text and "click Save" not in text and "Don't send" not in text


def test_the_log_has_counts_and_times_and_never_an_address_or_a_name(monkeypatch, caplog):
    with caplog.at_level(logging.DEBUG, logger="voxling"):
        change(page_of(contacts={KIM: "Kim Park"}), monkeypatch, f"{SAID} and kim@example.com", attendees=[SAM, KIM],
               location="Room 4")  # both addresses in the user's own words: only those count as given
        change(page_of(guest_way="none"), monkeypatch, attendees=[SAM])
        change(page_of(), monkeypatch, attendees=["my brother"])  # a name nobody knows: looked up, then asked for
        change(page_of(SAM), monkeypatch, remove_guests=["my brother"])
        Desk(page_of(SAM), monkeypatch).say("Open the dummy event", action="open", when=WHEN)
    text = caplog.text
    for part in ("google calendar: change: saved in", "guests +2 -0, email sent", "google calendar: change: stuck after",
                 "1 address(es) could not be read: asking", "google calendar: the event's card is open",
                 "guests: a change: 2 guest(s): 2 given", "guests: looked up 1 name(s) in the calendar: 0 taken",
                 "1 guest(s) without an address after the question"):
        assert part in text, part
    for private in ("example.com", "sam@", "Kim", "Room 4", "dummy", "brother", "Budget"):
        assert private not in text, private


def test_a_saved_event_is_not_waited_for_on_a_week_that_does_not_show_it(monkeypatch):
    """24 Dec 2026: after Save the calendar showed this week, the event was in the next one, and six seconds went by."""
    from tests.test_calendar_events import zone

    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    monkeypatch.setattr(gc, "SAVED_S", 3.0)
    page = GooglePage([event("Budget", TODAY, "09:00", "10:00")], at=TODAY, today=TODAY, after_save="today")
    desk = Desk(page, monkeypatch)
    begun = time.perf_counter()
    out = desk.say("Create an event in my Google calendar on 1 January 2027 at 7 pm called dummy event", action="make", when=WHEN)
    assert out["verified"] is True and time.perf_counter() - begun < 2.0, out
    assert "next" in page.pressed and not page.opened[1:]  # one press of next week, no second page


# =========================================================================== the page as public code describes it


def test_a_remove_that_shows_only_while_the_focus_is_on_the_guest(monkeypatch):
    """Google's help: a guest's Remove shows when the pointer or the focus is on that guest."""
    page = page_of(SAM, KIM, remove_shows="focus")
    _desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["verified"] is True and the_event(page).people == (KIM,) and str(("unguest", SAM)) in page.pressed, out


def test_a_guest_the_page_lists_and_drops_again_is_not_saved(monkeypatch):
    """The page can list a guest and drop it while it looks the address up: Save is not pressed then."""
    page = page_of(drops=1)
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and the_event(page).people == () and not page.emails and "save" not in page.pressed, out
    text = out["summary"]
    assert "dropped it again" in text and "the new guest is not listed on it" in text and "add the guest sam@example.com" in text


def test_a_guest_whose_row_reads_as_a_name_and_an_answer(monkeypatch):
    page = page_of(contacts={KIM: "Kim Park"}, row_names=True)
    _desk, out = change(page, monkeypatch, "Add kim@example.com to the dummy event", attendees=[KIM])
    assert out["verified"] is True and the_event(page).people == (KIM,) and "kim@example.com" in out["summary"], out


@pytest.mark.parametrize("line, also, fits", [
    ("sam@example.com", "", True), ("SAM@example.com, Organizer", "", True), ("Sam Lee", "Sam Lee", True),
    ("Sam Lee, Awaiting", "Sam Lee", True), ("Sam Lee (Optional)", "Sam Lee", True), ("Sam Leeson", "Sam Lee", False),
    ("Remove", "Sam Lee", False), ("lee@example.com", "", False), ("Sam Lee", "", False)])
def test_a_line_of_the_page_names_a_guest_by_the_address_or_by_the_name_it_listed(line, also, fits):
    assert gc.names_guest(line, SAM, also) is fits


def test_the_description_is_typed_with_keys_because_a_box_of_rich_text_hears_nothing_else(monkeypatch):
    page = page_of()
    _desk, out = change(page, monkeypatch, "Set the description of the dummy event to Bring the slides", details="Bring the slides")
    assert out["verified"] is True and the_event(page).notes == "Bring the slides", out
    assert page.pressed.count("keys:description") == 1 and not [p for p in page.pressed if p.startswith("enter")]


def test_a_description_that_is_there_is_typed_over_and_an_empty_one_is_not_selected_first(monkeypatch):
    """Chrome, 24 Dec 2026: "select all" in an empty box of rich text takes the whole page, and the keys after it go nowhere."""
    page = page_of(notes="Old words")
    _desk, out = change(page, monkeypatch, "Change the description of the dummy event to Bring the slides", details="Bring the slides")
    assert out["verified"] is True and the_event(page).notes == "Bring the slides" and page.pressed.count("keys:description") == 1, out
    page = page_of()  # an empty one: typed in at once (the stand-in loses keys that come after "select all" there)
    _desk, out = change(page, monkeypatch, "Set the description of the dummy event to Bring the slides", details="Bring the slides")
    assert out["verified"] is True and the_event(page).notes == "Bring the slides" and page.pressed.count("keys:description") == 1, out
    page = page_of(notes="Bring the slides")  # it says that already: nothing is typed and nothing is saved
    _desk, out = change(page, monkeypatch, "Set the description of the dummy event to Bring the slides", details="Bring the slides")
    assert out["ok"] and "save" not in page.pressed and not [p for p in page.pressed if p.startswith("keys")], out


def test_a_description_of_two_lines_is_read_back_though_the_box_gives_them_as_one(monkeypatch):
    """24 Dec 2026, Chrome: two lines typed in a box of rich text read back as "Two linesof text", and the skill took the
    right text for a wrong one, typed it again and gave up. The card shows each line by itself."""
    page = page_of()
    desk, out = change(page, monkeypatch, "Set its description to two lines", details="Two lines\nof text")
    assert out["ok"] and out["verified"] is True, out
    assert the_event(page).notes == "Two lines\nof text" and page.pressed.count("keys:description") == 1


def test_no_key_is_typed_when_the_description_does_not_take_the_focus(monkeypatch):
    page = page_of()
    monkeypatch.setattr(page, "leave", lambda item: None)
    _desk, out = change(page, monkeypatch, "Set the description of the dummy event to Bring the slides", details="Bring the slides")
    assert not out["ok"] and the_event(page).notes == "" and "save" not in page.pressed, out
    assert not [p for p in page.pressed if p.startswith("keys")] and "did not take the focus" in out["summary"]
    assert "set its description to 'Bring the slides'" in out["summary"]  # the job that goes on is told what is left


def test_a_guests_field_that_hears_only_keys_gets_the_address_typed(monkeypatch):
    """What accessibility puts in the field shows there, Enter makes no guest of it, and then it is typed key by key."""
    page = page_of(hears="keys only")
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["verified"] is True and the_event(page).people == (SAM,) and page.invited == [SAM], out
    assert page.pressed.count("keys:guests") == 1 and page.pressed.count("save") == 1


def test_a_guest_costs_few_snapshots_of_the_page(monkeypatch):
    """A snapshot of the controls takes most of a second on the real page: one that is still good is used again."""
    page, counted = page_of(), []
    fields = page.fields
    monkeypatch.setattr(page, "fields", lambda hwnd: counted.append(1) or fields(hwnd))
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["verified"] is True and len(counted) <= 5, (len(counted), out)


def test_keys_go_the_way_the_mail_skills_post_them():
    """``Hands.enter`` and ``Hands.write`` post keys with ``webmail``'s own helpers: when they change, this says so before the app does."""
    import inspect

    from voxling.skills import webmail

    assert list(inspect.signature(webmail._post_keys_windows).parameters) == ["hwnd", "messages", "held"]
    assert list(inspect.signature(webmail._key_lparam).parameters)[:2] == ["vk", "up"]
    assert list(inspect.signature(webmail._post_ctrl_key_windows).parameters) == ["hwnd", "letter"]
    assert list(inspect.signature(webmail._post_clear_windows).parameters) == ["hwnd"]
    assert (webmail.WM_KEYDOWN, webmail.WM_KEYUP) == (0x0100, 0x0101)
    sent, hands = [], object.__new__(gc.Hands)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(webmail, "_post_keys_windows", lambda hwnd, messages, held: sent.append((hwnd, messages, held)) or True)
        patch.setattr(webmail, "_post_ctrl_key_windows", lambda hwnd, letter: sent.append((hwnd, "ctrl", letter)) or True)
        patch.setattr(webmail, "_post_clear_windows", lambda hwnd: sent.append((hwnd, "clear")) or True)
        patch.setattr(webmail, "_key_lparam", lambda vk, up, *a: int(up))
        patch.setattr(gc, "READING", lambda hwnd: sent.append((hwnd, "reading?")) or True)
        patch.setattr(gc, "KEY_GAP_S", 0.0)
        assert hands.enter(7) is True
        assert sent == [(7, [(0x0100, 0x0D, 0), (0x0101, 0x0D, 1)], ())]  # Enter down and up, to that window, nothing held
        sent.clear()
        assert hands.write(7, "a\nب\U0001F600") is True and hands.write(7, "") is True and hands.write(7, "b", over=False) is True
    # All of it selected, then the characters (a line break as Enter, a character outside the first plane as two halves).
    # A key and the text after it never wait together: Chromium takes characters that wait behind a key as that key's own,
    # so the browser is asked whether it is reading before each key and after it.
    ask = (7, "reading?")
    assert sent == [ask, (7, "ctrl", "a"), ask, (7, [(0x0102, 0x61, 1)], ()),
                    ask, (7, [(0x0100, 0x0D, 0), (0x0101, 0x0D, 1)], ()), ask,
                    (7, [(0x0102, 0x0628, 1), (0x0102, 0xD83D, 1), (0x0102, 0xDE00, 1)], ()),
                    ask, (7, "ctrl", "a"), ask, (7, "clear"),
                    (7, [(0x0102, 0x62, 1)], ())]  # an empty box: nothing is selected first, and no key waits
