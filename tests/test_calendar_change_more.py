"""Guests, a place and a description asked for in Teams or Outlook (office.calendar_event, action change).

The skill changes those only in Google Calendar so far. The review of 24 Dec 2026 found that it then refused the whole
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


def test_a_new_name_with_a_guest_is_done_and_the_guest_is_left_to_the_user(monkeypatch):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Call the dummy event lunch and add sam at example dot com", when="today at 10 pm", action="change",
                   new_title="lunch", attendees=["sam at example dot com"])
    assert out["ok"] and cal.entries == [("lunch", *LATE[1:])], out
    # The skill adds nobody there, and since the fifth review of 25 Dec 2026 no screen job types a guest in either (the
    # gate refuses it): so no guest card asks for a yes to nothing, and the guest is said as not added.
    assert desk.asked == []
    text = out["summary"]
    assert "NOT done: its guests" in text and out["data"]["not_done"] == ["guests"]
    assert f"NOT added: {SAM}" in text and "add the guest" not in text and "screen_job" not in text
    never_told_to_send(text)


@pytest.mark.parametrize("everything", [False, True])
def test_only_a_guest_changes_nothing_and_no_job_is_told_to_send(monkeypatch, everything):
    """Under Allow everything the screen worker's Send is not asked about: so it is never told to press one."""
    if everything:
        monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Add sam at example dot com to the dummy event", when="today at 10 pm", action="change",
                   attendees=["sam at example dot com"])
    assert not out["ok"] and out["data"]["reason"] == "not_built" and cal.entries == [LATE], out
    assert desk.asked == []  # no card for a guest nobody will add (the fifth review of 25 Dec 2026)
    assert "Save" not in cal.pressed and f"NOT added: {SAM}" in out["summary"] and "screen_job" not in out["summary"]
    assert "add the guest" not in out["summary"] and "never adds a guest" in out["summary"]
    never_told_to_send(out["summary"])


def test_a_new_guest_in_teams_is_no_question_at_all(monkeypatch):
    """There was a guest card here, and a no to it changed nothing. Now there is nothing to say no to: the name is
    changed, which was asked for, and the guest is said as not added."""
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Call the dummy event lunch and add sam at example dot com", False, when="today at 10 pm", action="change",
                   new_title="lunch", attendees=["sam at example dot com"])
    assert out["ok"] and cal.entries == [("lunch", *LATE[1:])] and desk.asked == [] and "screen_job" not in out["summary"]
    assert f"NOT added: {SAM}" in out["summary"]


def test_a_meeting_with_guests_stays_open_and_nothing_more_goes_on(monkeypatch):
    cal = EventWindow([LATE], guests="mine")
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move it to 11 pm and add sam@example.com", when="today at 10 pm", action="change", new_when="11 pm",
                   attendees=[SAM])
    assert out["ok"] and "NOT saved" in out["summary"] and "Save" not in cal.pressed and not cal.told, out
    assert "NOT done: its guests" in out["summary"] and "screen_job" not in out["summary"]  # its form is open for the user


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
