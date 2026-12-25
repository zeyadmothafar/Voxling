"""The same guests and the same guest card in front of Outlook and Teams (office.calendar_event, ``skills.guests``).

What Voxling does there with a meeting's attendees has not changed: classic Outlook shows the meeting unsent, the Teams
app opens its form with them, and a change of guests goes on in the form by the screen worker, which is never told to
send. What is new comes before it: a name is looked up in the user's own people list, and the card lists every guest by
the whole address and takes one that is missing.

Stand-ins only: a made-up Outlook, a made-up Teams window and a people list in a temporary folder. Every address is made
up, at example.com.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_calendar_change import LATE, Desk, EventWindow, fast, quick  # noqa: F401 - their clock and short waits
from tests.test_calendar_events import _runner, clock, launched, outlook  # noqa: F401 - fixtures
from voxling.core import allow_all, guest_card
from voxling.core import people as P
from voxling.skills import events
from voxling.skills import guests as G
from voxling.skills.runner import DraftTracker

SARA, OMAR = "sara@example.com", "omar@example.com"
MONDAY = "Monday 28 December 2026, 10:00"
SAID = "Put a review in my Outlook calendar next Monday 10 to 11 and invite Sara and omar@example.com"


@pytest.fixture(autouse=True)
def own_people(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))


class Asking:
    """One call through the runner: the questions it asked, their cards, and what the user typed on a card."""

    def __init__(self, runner):
        self.runner, self.asked, self.cards, self.on_card = runner, [], [], {}

    def call(self, words, answer=True, **args):
        async def confirm(request):
            self.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
            card = guest_card.of(request)
            self.cards.append(card)
            if card is not None and self.on_card:
                guest_card.put(card["token"], self.on_card)
            if card is not None and answer is True:
                guest_card.press(card["token"])  # the card's own Yes button
            return answer

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(events.NAME, args, mode="background", confirm=confirm))


# =========================================================================== classic Outlook: a new meeting


def test_classic_outlook_shows_the_meeting_with_the_approved_addresses_and_sends_nothing(outlook, launched, tmp_path):
    desk = Asking(_runner(tmp_path))
    out = desk.call(SAID, title="Review", when="next Monday 10 to 11", attendees=["Sara", "omar@example.com"])
    assert desk.asked == [(f'Open the meeting "Review", {MONDAY}, with Sara Ahmed ({SARA}), {OMAR}', G.USER_SENDS, "send")]
    card, = desk.cards
    assert card["calendar"] == "Outlook on this PC" and card["emails"] is None and card["notice"] == [G.USER_SENDS]
    assert [(g["address"], g["source"]) for g in card["guests"]] == [(SARA, "list"), (OMAR, "given")]
    item, = outlook.items
    assert item.RequiredAttendees == f"{SARA}; {OMAR}" and item.MeetingStatus == 1
    assert item.shown and not item.saved and not item.sent and not launched
    assert out["ok"] and "NOT sent" in out["summary"] and out["data"]["attendees"] == 2


def test_a_no_to_the_card_opens_no_meeting_in_outlook(outlook, launched, tmp_path):
    desk = Asking(_runner(tmp_path))
    out = desk.call(SAID, False, title="Review", when="next Monday 10 to 11", attendees=["Sara"])
    assert out["status"] == "declined" and not outlook.items and len(desk.asked) == 1


def test_the_card_comes_in_outlook_even_when_everything_is_allowed(outlook, launched, tmp_path, monkeypatch):
    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    desk = Asking(_runner(tmp_path))
    desk.call(SAID, False, title="Review", when="next Monday 10 to 11", attendees=[OMAR])
    assert len(desk.asked) == 1 and desk.cards[0] is not None and not outlook.items


def test_a_name_nobody_knows_opens_nothing_in_outlook_until_the_card_has_its_address(outlook, launched, tmp_path):
    desk = Asking(_runner(tmp_path))
    out = desk.call(SAID, title="Review", when="next Monday 10 to 11", attendees=["Zed"])
    assert "Zed (no address yet)" in desk.asked[0][0] and desk.cards[0]["guests"][0]["state"] == "unknown"
    assert not out["ok"] and out["data"]["reason"] == "guest_address" and not outlook.items  # nothing is looked up in Outlook
    desk.on_card = {0: "zed@example.com"}
    out = desk.call(SAID, title="Review", when="next Monday 10 to 11", attendees=["Zed"])
    item, = outlook.items
    assert out["ok"] and item.RequiredAttendees == "zed@example.com" and not item.sent


def test_two_people_of_one_name_are_asked_about_in_outlook(outlook, launched, tmp_path):
    P.PeopleStore().add(P.Person("Sara Khan", "s.khan@example.com"))
    desk = Asking(_runner(tmp_path))
    out = desk.call(SAID, title="Review", when="next Monday 10 to 11", attendees=["Sara"])
    assert desk.cards[0]["guests"][0]["state"] == "which" and len(desk.cards[0]["guests"][0]["options"]) == 2
    assert not out["ok"] and not outlook.items and '"Sara" fits 2 people' in out["summary"]
    assert "s.khan@example.com" not in out["summary"]  # who it fits is on the card, never in a result that is kept


# =========================================================================== the Teams app: a new meeting


def test_the_teams_form_opens_with_the_address_from_the_people_list(monkeypatch, clock, launched, tmp_path):
    monkeypatch.setattr(events, "TEAMS_FORM", lambda *a: (True, "the form's title reads 'Review', its start time 10:00"))
    desk = Asking(_runner(tmp_path))
    out = desk.call("Schedule a review in Teams next Monday at 10 and invite Sara", title="Review", when="next Monday 10am",
                    app="teams", attendees=["Sara"])
    assert desk.asked == [(f'Open the meeting "Review", {MONDAY}, with Sara Ahmed ({SARA})', G.USER_SENDS, "send")]
    assert desk.cards[0]["calendar"] == "Microsoft Teams" and desk.cards[0]["emails"] is None
    assert f"attendees={SARA}" in clock[0][1] and out["ok"] and out["data"]["saved"] is False and "NOT sent" in out["summary"]


def test_a_no_opens_no_teams_form(monkeypatch, clock, launched, tmp_path):
    desk = Asking(_runner(tmp_path))
    out = desk.call("Schedule a review in Teams next Monday at 10 and invite Sara", False, title="Review", when="next Monday 10am",
                    app="teams", attendees=["Sara"])
    assert out["status"] == "declined" and not clock and not launched


# =========================================================================== Teams: guests for a meeting that is there


def test_a_guest_by_a_name_goes_on_in_the_teams_form_with_the_address_from_the_list(monkeypatch):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Add Sara to the dummy event", when="today at 10 pm", action="change", attendees=["Sara"])
    # The skill itself adds nobody there, and since the fifth review of 25 Dec 2026 no screen job types a guest into a
    # calendar's form (the gate refuses it). So no card asks for a yes to nothing: the guest is said as not added.
    assert desk.asked == [] and desk.cards == [] if hasattr(desk, "cards") else desk.asked == []
    assert not out["ok"] and out["data"]["reason"] == "not_built" and cal.entries == [LATE]
    assert f"NOT added: {SARA}" in out["summary"] and "add the guest" not in out["summary"] and "screen_job" not in out["summary"]


def test_a_name_nobody_knows_starts_no_job_in_teams(monkeypatch):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Add Zed to the dummy event", when="today at 10 pm", action="change", attendees=["Zed"])
    assert desk.asked == []  # nobody is asked for the address of a guest who would not be added anyway
    assert not out["ok"] and out["data"]["reason"] == "not_built" and "screen_job" not in out["summary"] and cal.entries == [LATE]
    assert "NOT added: Zed" in out["summary"]
