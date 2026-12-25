"""Guests, a place and a description asked for in Teams or Outlook (office.calendar_event, action change).

The skill changed those only in Google Calendar (since 25 Dec 2026 it adds guests in Teams too: ``test_teams_add_guest``). The review of 24 Dec 2026 found that it then refused the whole
call, also the move or the new name it had always done there, and handed the screen worker steps that ended in "click
Send", which nobody had been asked about. Now it does its part, says what is left, and no job is told to send.

Stand-ins only (``test_calendar_change``): nothing of the user's Teams or Outlook is touched; the address is made up.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.test_calendar_change import LATE, TEN, TODAY, Desk, EventWindow, Item, at, outlook, quick  # noqa: F401
from voxling.core import allow_all

SAM = "sam@example.com"
CARD_SAYS = "Voxling sends nothing: the meeting's form stays open for you to check and send."  # under the guest card's question


FORBIDS = ("Do NOT press Save, Send or Send update",
           "When its button says Send or Send update instead (other people are in it), do NOT press it")


def never_told_to_send(text: str) -> None:
    """The button's name comes only where the job is told not to press it."""
    said = text
    for sentence in FORBIDS:
        said = said.replace(sentence, "")
    assert "Send" not in said and "The user has said yes already" not in text, text


def test_a_move_that_also_names_a_place_is_still_done_in_teams(monkeypatch):
    """On main the place was left out and the event moved; with the place known to the skill, nothing was done at all."""
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move the dummy event to 11 pm and put it in Room 4", when="today at 10 pm", action="change",
                   new_when="11 pm", location="Room 4")
    assert out["ok"] and out["verified"] is True and cal.entries == [at(TODAY, "23:00", "23:30")] and not desk.asked, out
    text = out["summary"]
    assert "NOT done: its place" in text and out["data"]["not_done"] == ["place"] and "this part is not done" in text
    # The job that goes on names the event where it is now, and is not told to move it again.
    assert "the event dummy event on Tuesday 22 December 2026 at 23:00" in text and "set its location field to 'Room 4'" in text
    assert "set its start" not in text
    never_told_to_send(text)


# Since 25 Dec 2026 a new guest is added in Teams by the skill itself (``skills.teams_guests``, ``test_teams_add_guest``). The
# form of this file's window has no attendees field: a Teams that Voxling does not know its way about in.


@pytest.mark.parametrize("everything", [False, True])
@pytest.mark.parametrize("new", [{}, {"new_title": "lunch"}])
def test_a_guest_in_a_form_without_an_attendees_field_changes_nothing_and_starts_no_job(monkeypatch, everything, new):
    if everything:
        monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Call the dummy event lunch and add sam at example dot com", when="today at 10 pm", action="change",
                   attendees=["sam at example dot com"], **new)
    assert not out["ok"] and out["data"]["reason"] == "stuck" and cal.entries == [LATE] and "Save" not in cal.pressed, out
    assert len(desk.asked) == 1 and SAM in desk.asked[0][0]  # the guest card; nothing got as far as the question to send
    text = out["summary"]
    assert "the guest is not on the event" in text and "Do NOT go on with a screen job" in text and "screen_job" not in text
    never_told_to_send(text)


def test_a_no_to_the_card_leaves_the_name_as_it_is_too(monkeypatch):
    """One question for one request: a no to it changes nothing."""
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Call the dummy event lunch and add sam at example dot com", False, when="today at 10 pm", action="change",
                   new_title="lunch", attendees=["sam at example dot com"])
    assert out["status"] == "declined" and cal.entries == [LATE] and len(desk.asked) == 1, out


def test_a_meeting_with_guests_that_also_gets_a_place_is_moved_after_a_yes_and_nothing_more_goes_on(monkeypatch):
    cal = EventWindow([LATE], guests="mine")
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move it to 11 pm and put it in Room 4", when="today at 10 pm", action="change", new_when="11 pm",
                   location="Room 4")
    assert out["verified"] is True and len(desk.asked) == 1 and cal.entries == [at(TODAY, "23:00", "23:30")], out
    assert "NOT done: its place" in out["summary"] and "Do NOT go on with a screen job" in out["summary"]
    assert "screen_job" not in out["summary"]


def test_a_meeting_with_guests_in_outlook_that_also_gets_a_place_stays_open_and_nothing_more_goes_on(monkeypatch):
    cal = EventWindow([LATE], guests="mine")
    desk = Desk(cal, monkeypatch, app="chrome", title="Calendar - Outlook - Google Chrome")
    out = desk.say("Move it to 11 pm and put it in Room 4", when="today at 10 pm", action="change", new_when="11 pm",
                   location="Room 4")
    assert out["ok"] and "NOT saved" in out["summary"] and "Save" not in cal.pressed and not cal.told, out
    assert "NOT done: its place" in out["summary"] and "screen_job" not in out["summary"]  # its form is open for the user


def test_a_place_and_a_description_alone_go_on_without_a_send(monkeypatch):
    cal = EventWindow([LATE])
    out = Desk(cal, monkeypatch).say("Put the dummy event in Room 4 and write in it: bring the slides", when="today at 10 pm",
                                    action="change", location="Room 4", details="Bring the slides")
    text = out["summary"]
    assert not out["ok"] and out["data"]["reason"] == "not_built" and cal.entries == [LATE], out
    assert "click Save once" in text and "do NOT press it" in text and "set its description to 'Bring the slides'" in text
    never_told_to_send(text)


def test_outlook_moves_it_and_says_what_is_left(outlook):
    box, desk = outlook
    item = Item(box, "dummy event", TEN)
    box.items.append(item)
    out = desk.say("Move it to 11 pm and write in it: bring the slides", when="today at 10 pm", action="change", new_when="11 pm",
                   details="Bring the slides")
    assert out["ok"] and out["verified"] is True and item.saved and item.Start == TEN + timedelta(hours=1), out
    assert "NOT done: its description" in out["summary"] and out["data"]["not_done"] == ["description"]
    never_told_to_send(out["summary"])
    alone = desk.say("Add sam@example.com to it", when="today at 11 pm", action="change", attendees=[SAM])
    assert not alone["ok"] and alone["data"]["reason"] == "not_built" and not item.sent
    never_told_to_send(alone["summary"])
