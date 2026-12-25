"""The review of 24 Dec 2026 of guests, place and description in Google Calendar (office.calendar_event): each finding as
it was reproduced, and what is true now.

A guest is someone else's calendar. So every new guest is asked about with the address in the question, a guest is told
by the whole address, nothing counts as "added" but that address on the page, and no job is told to send anything.

Stand-ins only (``google_page.py``): no browser, no account and nothing of the user's is touched. Every address is made up
(example.com, example.org).
"""
from __future__ import annotations

import asyncio

import pytest

from tests.google_page import GooglePage, event
from tests.test_google_calendar import Desk
from tests.test_google_guests import ADD, DAY, KIM, SAM, TITLE, TODAY, WHEN, change, fast, page_of, the_event  # noqa: F401
from voxling.core import allow_all, consent
from voxling.core.config import Settings
from voxling.skills import calendar_change as ch
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.skills.base import SkillContext
from voxling.skills.event_words import says_no_email
from voxling.skills.spoken_address import ASK

ANN, JOANN, OTHER = "ann@example.com", "joann@example.com", "other@example.org"
QUIET = "Add sam@example.com to the dummy event without sending an invitation"
NO_MAIL = (ADD[0], "No invitation is emailed. The event may still show on their calendar.", "send")


# =========================================================================== 1. no guest without the question


def test_a_guest_without_an_email_is_asked_about_all_the_same_and_a_no_adds_nobody(monkeypatch):
    """Until the review "without sending an invitation" saved the guest with no question: the address made from speech was
    never shown, and Google Calendar puts the event on that person's calendar with or without an email."""
    page = page_of()
    desk, out = change(page, monkeypatch, QUIET, answer=False, attendees=[SAM])
    assert desk.asked == [NO_MAIL], desk.asked
    assert out["status"] == "declined" and the_event(page).people == () and "edit" not in page.pressed and not page.emails


def test_after_the_yes_the_guest_is_added_and_no_email_goes(monkeypatch):
    page = page_of()
    desk, out = change(page, monkeypatch, QUIET, attendees=["sam at example dot com"])
    assert desk.asked == [NO_MAIL] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert not page.emails and not page.invited and page.pressed.count("dont") == 1 and out["data"]["sent"] is False
    assert "No email was sent to anyone" in out["summary"]


@pytest.mark.parametrize("how", ["allow everything", "confirmations off"])
def test_the_question_comes_with_everything_allowed_and_with_questions_switched_off(monkeypatch, how):
    if how == "allow everything":
        monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    page = page_of()
    desk = Desk(page, monkeypatch, settings=Settings(confirmations=False) if how == "confirmations off" else None)
    out = desk.say(QUIET, False, action="change", when=WHEN, attendees=[SAM])
    assert len(desk.asked) == 1 and SAM in desk.asked[0][0] and "No invitation is emailed" in desk.asked[0][1], desk.asked
    assert out["status"] == "declined" and the_event(page).people == ()


def test_do_not_forget_to_send_the_invite_sends_it(monkeypatch):
    """"don't ... send" read as "no email", so the invitation the user asked for twice did not go."""
    words = "Add sam at example dot com to the dummy event and don't forget to send him the invite"
    page = page_of()
    desk, out = change(page, monkeypatch, words, attendees=["sam at example dot com"])
    assert desk.asked == [ADD] and page.invited == [SAM] and out["data"]["sent"] is True, (desk.asked, out)


@pytest.mark.parametrize("words, quiet", [
    ("add him without sending an invitation", True), ("add her but don't email her", True), ("no email please", True),
    ("añádelo sin enviar la invitación", True), ("ajoute-la sans envoyer d'invitation", True),
    ("voeg hem toe zonder uitnodiging", True), ("أضفه بدون إرسال دعوة", True),
    ("don't forget to send him the invite", False), ("never forget to email them", False),
    ("do not fail to send the invitation", False), ("no olvides enviar la invitación", False),
    ("n'oublie pas d'envoyer l'invitation", False), ("vergeet niet de uitnodiging te sturen", False),
    ("لا تنس إرسال الدعوة", False), ("add sam and send the invitation", False),
])
def test_the_words_for_no_email(words, quiet):
    assert says_no_email(words) is quiet


def test_the_question_names_every_address(monkeypatch):
    """Three were shown and the others were "+2": a yes to people who were not named."""
    people = [f"guest{n}@example.com" for n in range(1, 6)]
    page = page_of()
    desk, out = change(page, monkeypatch, "Add them all to the dummy event", answer=False, attendees=people)
    title = desk.asked[0][0]
    assert all(a in title for a in people) and "+" not in title, title
    assert out["status"] == "declined" and the_event(page).people == ()


def test_a_new_event_names_every_guest_too(monkeypatch):
    from tests.test_calendar_events import zone

    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    people = [f"guest{n}@example.com" for n in range(1, 6)]
    page = GooglePage([event("Budget", TODAY, "09:00", "10:00")], at=TODAY, today=TODAY)
    desk = Desk(page, monkeypatch)
    desk.say("Create the dummy event on 1 January 2027 at 7 pm and invite them", False, action="make", when=WHEN, attendees=people)
    assert all(a in desk.asked[0][0] for a in people) and "+" not in desk.asked[0][0], desk.asked


def test_the_question_says_that_the_guests_it_has_may_hear_of_it(monkeypatch):
    """With Send, Google's update goes to the guests the event has already."""
    page = page_of(KIM)
    desk, out = change(page, monkeypatch, "Add sam@example.com to the dummy event and move it to 5 pm", answer=False,
                       attendees=[SAM], new_when="1 January 2027 at 5 pm")
    assert desk.asked[0][1] == ("Google Calendar emails them the invitation when it is saved. The guests it already has may get "
                                "an email about the change too."), desk.asked
    assert out["status"] == "declined" and the_event(page).people == (KIM,)
    alone, _out = change(page_of(), monkeypatch, attendees=[SAM])
    assert alone.asked == [ADD]  # nobody else is in it: nothing more is said


# =========================================================================== 2. a guest by the whole address


def test_an_address_that_is_part_of_another_guests_takes_nobody_out(monkeypatch):
    """"ann@example.com" was found in the line of "joann@example.com": that person's Remove was pressed, with no question,
    saved, and told as checked."""
    page = page_of(JOANN)
    desk, out = change(page, monkeypatch, "Remove ann@example.com from the dummy event", remove_guests=[ANN])
    assert the_event(page).people == (JOANN,) and str(("unguest", JOANN)) not in page.pressed and "save" not in page.pressed, out
    assert "ann@example.com was not among its guests" in out["summary"] and out["data"]["removed"] == []


def test_an_address_that_is_part_of_another_guests_is_still_added(monkeypatch):
    """... and adding it was told as "was a guest already"."""
    page = page_of(JOANN)
    _desk, out = change(page, monkeypatch, "Add ann@example.com to the dummy event", attendees=[ANN])
    assert the_event(page).people == (JOANN, ANN) and out["data"]["added"] == [ANN] and out["verified"] is True, out
    assert "was a guest already" not in out["summary"]


@pytest.mark.parametrize("line, fits", [
    ("ann@example.com", True), ("ANN@Example.com, Organizer", True), ("Ann Lee <ann@example.com>", True),
    ("Ann Lee (ann@example.com)", True), ("ann@example.com.", True), ("\u200fann@example.com\u200f", True),
    ("joann@example.com", False), ("ann@example.com.example.net", False), ("ann@example.commons.example.org", False),
    ("mary.ann@example.com", False), ("ann@example.com-old.example.org", False), ("ann", False),
])
def test_a_line_names_a_guest_only_by_the_whole_address(line, fits):
    assert gc.names_guest(line, ANN) is fits


def test_the_list_under_the_field_is_picked_only_by_the_whole_address():
    from voxling.core.types import Element

    rows = [Element(1, "row", "Jo Ann joann@example.com", ref=1), Element(2, "row", "Ann Lee ann@example.com", ref=2)]
    assert gc.Page.offered(rows, ANN) is rows[1] and gc.Page.offered(rows[:1], ANN) is None


# =========================================================================== 6. what counts as a guest on the page


def test_enter_is_not_pressed_while_the_list_offers_other_people(monkeypatch):
    """Enter takes the entry the list has marked. With other people offered and not this address, it is not pressed."""
    page = page_of(contacts={OTHER: "Sam Other"}, suggests=(OTHER,))
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and the_event(page).people == () and "save" not in page.pressed and not page.emails, out
    assert not [p for p in page.pressed if p.startswith("enter")] and str(("pick", OTHER)) not in page.pressed
    assert "offers other entries than this address, so Enter was not pressed" in out["summary"]


def test_another_person_whom_enter_took_is_not_told_as_the_guest_and_nothing_is_saved(monkeypatch):
    """Any new line with an emptied field counted as the guest: the other person's name was kept, found again on the
    card, and the result said "added sam@example.com", checked, with the invitation sent to someone else."""
    page = page_of(contacts={OTHER: "Sam Other"}, enter_takes=OTHER)
    desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and out["error"] == ch.NOT_CHANGED and out.get("verified") is not True, out
    assert "save" not in page.pressed and not page.emails and not page.invited and the_event(page).people == ()
    assert page.pressed.count("enter:guests") == 1 and not [p for p in page.pressed if p.startswith("keys")]  # nothing after it
    text = out["summary"]
    assert "what the page lists now is not this address" in text and "Do NOT go on with a screen job" in text
    assert "screen_job, op start" not in text and out["data"]["added"] == [] and consent.take("the event dummy event") is None


def test_a_note_of_the_page_and_an_emptied_field_are_no_guest(monkeypatch):
    page = page_of(guest_way="note")
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and the_event(page).people == () and "save" not in page.pressed and not page.emails, out
    assert "the guests field did not take the address" in out["summary"]


def test_someone_picked_from_the_list_is_found_though_the_entry_says_more_than_the_name(monkeypatch):
    """The entry that holds exactly the address is pressed; the guest's line then begins like that entry."""
    page = page_of(contacts={KIM: "Kim Park"}, row_names=True)
    row = page.page

    def longer():  # the entry under the field says more than the guest's line will
        out = row()
        for i in out.items:
            if isinstance(i.ref, tuple) and i.ref[0] == "pick":
                i.name = f"Kim Park, {KIM}, press Tab to add"
        return out

    monkeypatch.setattr(page, "page", lambda hwnd=7, page_only=True: longer())
    _desk, out = change(page, monkeypatch, "Add kim@example.com to the dummy event", attendees=[KIM])
    assert out["ok"] and the_event(page).people == (KIM,) and page.invited == [KIM], out


# =========================================================================== 7. nothing is "checked" that was not seen


def test_a_guest_the_page_lists_by_name_is_not_told_as_no_guest(monkeypatch):
    """"kim@example.com was not among its guests", checked: she was, under her name."""
    page = page_of(KIM, contacts={KIM: "Kim Park"})
    _desk, out = change(page, monkeypatch, "Remove kim@example.com from the dummy event", remove_guests=[KIM])
    assert not out["ok"] and out.get("verified") is not True and the_event(page).people == (KIM,), out
    assert "save" not in page.pressed and "not among its guests" not in out["summary"]
    assert "by a name and not by an address" in out["summary"] and "Do NOT go on with a screen job" in out["summary"]


def test_who_is_no_guest_is_said_so_when_the_page_shows_addresses(monkeypatch):
    page = page_of(KIM)
    _desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["ok"] and out["verified"] is True and "sam@example.com was not among its guests" in out["summary"], out
    nobody, out = change(page_of(), monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["ok"] and "sam@example.com was not among its guests" in out["summary"], out  # an event with no guests at all


@pytest.mark.parametrize("keeps, args, missing", [
    ("place", {"location": "Room 4"}, "the place 'Room 4'"),
    ("notes", {"details": "Bring the slides"}, "the new description"),
    ("people", {"remove_guests": [SAM]}, "sam@example.com out of its guests"),
])
def test_what_the_card_does_not_show_after_save_is_not_told_as_changed(monkeypatch, keeps, args, missing):
    """The place was on the page before Save and not on the event afterwards: "Changed ... its place is now", ok."""
    page = page_of(SAM, keeps=(keeps,))
    _desk, out = change(page, monkeypatch, "Change the dummy event", **args)
    assert not out["ok"] and out["verified"] is False and out["error"] == ch.NOT_CHANGED, out
    assert f"does not show {missing}" in out["summary"] and "Never say that this part is done" in out["summary"]
    assert out["data"]["saved"] is True and "its place is now" not in out["summary"]


def test_a_place_that_the_card_shows_as_a_link_is_read(monkeypatch):
    page = page_of()
    card = page.page

    def linked(hwnd=7, page_only=True):
        out = card(hwnd, page_only)
        for i in out.items:
            if i.role == "text" and i.name == "Room 4":
                i.role = "button"  # a place that opens a map
        return out

    monkeypatch.setattr(page, "page", linked)
    _desk, out = change(page, monkeypatch, "Put the dummy event in Room 4", location="Room 4")
    assert out["ok"] and out["verified"] is True, out


# =========================================================================== 8. keys never go on after the focus has left


def test_typing_ends_when_the_focus_has_left_the_description(monkeypatch):
    """A description of several lines is typed line by line, each further one after Enter. After a change of tab those keys
    would land elsewhere, and Enter sends a line in a chat."""
    page = page_of(focus_leaves_after=1)
    _desk, out = change(page, monkeypatch, "Set its description", details="Line one\nLine two\nLine three")
    assert not out["ok"] and "save" not in page.pressed and the_event(page).notes == "", out
    assert not page.strayed and not [p for p in page.pressed if p.startswith("newline")]  # no Enter, no line after it
    assert page.form["description"] == "Line one" and page.form["title"] == TITLE
    assert "typing the description ended before its last line (the focus left its box)" in out["summary"]


def test_typing_ends_with_the_time_that_is_left(monkeypatch):
    page = page_of()
    desk = Desk(page, monkeypatch)
    put = gc.Page.put

    def late(self, what, names, text, keys=False):
        if keys:
            self.end = 0.0  # no time is left when the second line would begin
        return put(self, what, names, text, keys)

    monkeypatch.setattr(gc.Page, "focus_on", lambda self, names: self.named(names) and (page.leave(self.named(names)) or self.named(names)))
    monkeypatch.setattr(gc.Page, "put", late)
    out = desk.say("Set its description", action="change", when=WHEN, details="Line one\nLine two")
    assert not out["ok"] and "save" not in page.pressed and not [p for p in page.pressed if p.startswith("newline")], out


def test_the_keys_of_a_line_are_not_posted_when_the_caller_says_stop():
    from voxling.skills import webmail

    sent, hands = [], object.__new__(gc.Hands)
    asked = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(webmail, "_post_keys_windows", lambda hwnd, messages, held: sent.append(messages) or True)
        patch.setattr(webmail, "_post_ctrl_key_windows", lambda hwnd, letter: sent.append("ctrl") or True)
        patch.setattr(webmail, "_key_lparam", lambda vk, up, *a: int(up))
        patch.setattr(gc, "READING", lambda hwnd: True)
        patch.setattr(gc, "KEY_GAP_S", 0.0)
        assert hands.write(7, "a\nb\nc", over=False, go_on=lambda: asked.append(1) or len(asked) < 2) is False
    # The first line, one Enter and the second line; before the next Enter the caller said stop: no key after that.
    assert sent == [[(0x0102, 0x61, 1)], [(0x0100, 0x0D, 0), (0x0101, 0x0D, 1)], [(0x0102, 0x62, 1)]] and len(asked) == 2


# =========================================================================== 9. "open" by itself; the hand-over; spelling


def context(desk, words):
    return SkillContext(settings=Settings(), opened_tabs=desk.runner.opened_tabs, request=words.casefold(), lines=(words,))


@pytest.mark.parametrize("action", ["open", "show", "view"])
def test_open_shows_the_event_without_the_runners_tidying(monkeypatch, action):
    """Only the runner's ``normalize`` knew "open": a call without it made a second event of the same name."""
    page = page_of(SAM)
    desk = Desk(page, monkeypatch)
    out = asyncio.run(events._event({"action": action, "title": TITLE, "when": WHEN, "app": "google"},
                                    context(desk, "Open the dummy event")))
    assert out.ok and out.data["shown"] is True and page.card is the_event(page), out
    assert [e.title for e in page.events].count(TITLE) == 1 and not page.opened and "save" not in page.pressed


def test_an_action_the_skill_does_not_know_makes_no_event(monkeypatch):
    page = page_of()
    desk = Desk(page, monkeypatch)
    out = asyncio.run(events._event({"action": "duplicate", "title": TITLE, "when": WHEN, "app": "google"},
                                    context(desk, "Duplicate the dummy event")))
    assert not out.ok and "has no action" in out.summary and not page.opened and len(page.events) == 2 and page.reads == 0


def test_a_job_that_goes_on_is_never_told_to_send_and_takes_no_yes_with_it(monkeypatch):
    """The yes to "Add sam@example.com" went on with the screen job as a yes to "send", bound to the event and not to the
    address, and the job was told to click Send."""
    page = page_of(guest_way="none")
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    text = out["summary"]
    # Since the fifth review of 25 Dec 2026 no job goes on with a guest at all: it is said as not added.
    assert not out["ok"] and "screen_job, op start" not in text and f"NOT added: {SAM}" in text, text
    assert "click Send" not in text and "The user has said yes already" not in text
    assert consent.take("In Google Calendar, the event dummy event on Friday 1 January 2027 at 19:00") is None
    quiet = change(page_of(guest_way="none"), monkeypatch, QUIET, attendees=[SAM])[1]["summary"]
    assert "click Don't send" not in quiet and "click Send" not in quiet and "screen_job" not in quiet


@pytest.mark.parametrize("app", ["google", "teams", "outlook", "teams_web", "outlook_web"])
@pytest.mark.parametrize("more", [{"add": [SAM], "email": True}, {"add": [SAM], "email": False}, {"remove": [KIM]},
                                  {"new_place": "Room 4"}, {"new_details": "Bring the slides"},
                                  {"add": [SAM], "email": True, "remove": [KIM], "new_place": "Room 4", "tell": True}])
def test_no_job_is_ever_told_to_send(app, more):
    plan = {"action": "change", "app": app, "title": TITLE, "day": "2027-01-01", "at": "19:00", "new_title": TITLE,
            "new_start": "2027-01-01T19:00:00", **more}
    text = ch._by_screen(plan, events.LABELS[app])
    for never in ("click Send", "press Send", "Send it", "then Send"):
        assert never not in text.replace("do NOT press Save, Send", "").replace("Do NOT press Save, Send", ""), text
    assert "The user has said yes already" not in text and SAM.split("@")[1] not in text.replace(SAM, "").replace(KIM, "")
    if "add" in more:  # no job is told to add a guest: the gate refuses that typing (the fifth review of 25 Dec 2026)
        assert f"NOT added: {SAM}" in text and "add the guest" not in text and "type the address" not in text
    if app != "google" and "remove" in more:
        assert "Do NOT press Save, Send or Send update" in text and "click Save once" not in text
    if app != "google" and "add" not in more and "remove" not in more:
        assert "do NOT press it" in text


def test_an_address_that_can_not_be_read_is_asked_for_again_on_another_day(monkeypatch):
    """The user was asked to spell an address once in the whole session; the next unclear one was only told."""
    page = page_of(SAM)  # of a guest to take out: a name to add goes to the guest card (``test_guests``)
    desk = Desk(page, monkeypatch)
    first = desk.say("Take my brother out of the dummy event", action="change", when=WHEN, remove_guests=["my brother"])
    assert first["data"]["question"] == ASK
    done = desk.say("s a m at example dot com", action="change", when=WHEN, remove_guests=["s a m at example dot com"])
    assert done["verified"] is True and the_event(page).people == ()
    later = desk.say("Take my sister out of the dummy event too", action="change", when=WHEN, remove_guests=["my sister"])
    assert later["data"].get("ask_user") is True and later["data"]["question"] == ASK, later
    told = desk.say("Take my sister out of the dummy event too, sis at home", action="change", when=WHEN, remove_guests=["sis at home"])
    assert not told["data"].get("ask_user") and "Do not ask again" in told["summary"]
    again = desk.say("And take my cousin out", action="change", when=WHEN, remove_guests=["my cousin"])
    assert again["data"].get("ask_user") is True  # told once: the next one is asked for again
