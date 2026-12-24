"""What the real Google Calendar showed in the check of 24 Dec 2026 (``scripts/real_checks/google_calendar.py``), and the
stand-in page did not have. Stand-ins only: no browser and nothing of the user's is touched.

* The guests and place boxes are combo boxes that open a list. The reader gives such a box as its state when it is empty
  ("collapsed") and as "its text, expanded" while its list is open: the check read them, empty, as a text that was not
  their name. To the skill an address with its list open was not that address, and no guest would have been added.
* After Save of a new event the page's address names no view and no day ("/r?...").
* The description, a box of rich text, reads as nothing when it is empty.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from tests.google_page import GooglePage, event
from tests.test_google_calendar import Desk
from tests.test_google_guests import ADD, DAY, KIM, SAM, TITLE, TODAY, WHEN, change, fast, page_of, the_event  # noqa: F401
from voxling.skills import events
from voxling.skills import google_calendar as gc

OTHER = "other@example.org"


@pytest.mark.parametrize("value, text", [
    ("collapsed", ""), ("expanded", ""), ("Collapsed", ""), ("", ""), (None, ""),
    ("sam@example.com, expanded", "sam@example.com"), ("sam@example.com", "sam@example.com"),
    ("Room 4", "Room 4"), ("Room 4, expanded", "Room 4"), ("2:00pm, expanded", "2:00pm"),
    ("  two   words ", "two words"), ("collapsed stairs", "collapsed stairs"), ("checked, collapsed", ""),
])
def test_the_text_of_a_box_is_read_without_the_readers_state(value, text):
    assert gc.text_in(SimpleNamespace(value=value)) == text


def values_of(page, monkeypatch, key="guests"):
    """What the box read as, each time the skill looked at the fields."""
    seen, fields = [], page.fields
    monkeypatch.setattr(page, "fields", lambda hwnd: (seen.extend(f.value for f in fields(hwnd) if f.ref == key), fields(hwnd))[1])
    return seen


@pytest.mark.parametrize("how", [{"contacts": {KIM: "Kim Park"}}, {"guest_way": "pick"}])
def test_a_guest_is_added_while_the_list_under_the_field_is_open(monkeypatch, how):
    """With its list open the box reads "kim@example.com, expanded". Until the real check this was not that address to
    the skill: it typed it a second time with keys and gave up ("the guests field did not take the address")."""
    address = KIM if "contacts" in how else SAM
    page = page_of(**how)
    seen = values_of(page, monkeypatch)
    _desk, out = change(page, monkeypatch, f"Add {address} to the dummy event", attendees=[address])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (address,) and page.invited == [address], out
    assert f"{address}, expanded" in seen and "collapsed" in seen  # the page read as the real one does
    assert not [p for p in page.pressed if p.startswith("keys")]  # and nothing was typed a second time


@pytest.mark.parametrize("states", [True, False])
def test_a_guest_is_added_whichever_way_the_empty_box_reads(monkeypatch, states):
    page = page_of(states=states)
    seen = values_of(page, monkeypatch)
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert out["ok"] and out["verified"] is True and the_event(page).people == (SAM,), out
    assert ("collapsed" in seen) is states and page.pressed.count("enter:guests") == 1


@pytest.mark.parametrize("states", [True, False])
def test_someone_else_in_an_emptied_box_is_known_whichever_way_it_reads(monkeypatch, states):
    """An emptied box that reads "collapsed" is empty: another person whom Enter took is still told as that, and
    nothing is saved."""
    page = page_of(contacts={OTHER: "Sam Other"}, enter_takes=OTHER, states=states)
    _desk, out = change(page, monkeypatch, attendees=[SAM])
    assert not out["ok"] and "what the page lists now is not this address" in out["summary"], out
    assert "save" not in page.pressed and the_event(page).people == () and not page.emails


@pytest.mark.parametrize("states", [True, False])
def test_the_place_and_the_description_are_set_whichever_way_their_boxes_read(monkeypatch, states):
    """The real place is a combo box (empty: "collapsed"), and the real description reads as nothing when it is empty.
    Nothing is selected in an empty description before it is typed (that would select the whole page)."""
    page = page_of(states=states)
    place, notes = values_of(page, monkeypatch, "location"), values_of(page, monkeypatch, "description")
    _desk, out = change(page, monkeypatch, "Set the place of the dummy event to Room 4 and its description to Bring the slides",
                        location="Room 4", details="Bring the slides")
    assert out["ok"] and out["verified"] is True, out
    assert (the_event(page).place, the_event(page).notes) == ("Room 4", "Bring the slides")
    assert (place[0], notes[0]) == (("collapsed", "") if states else (page.w("place_field"), page.w("notes_field")))


def test_a_place_that_is_there_already_is_not_typed_again(monkeypatch):
    page = page_of(place="Room 4")
    _desk, out = change(page, monkeypatch, "Set the place of the dummy event to Room 4", location="Room 4")
    assert the_event(page).place == "Room 4" and "save" not in page.pressed, out


@pytest.mark.parametrize("when, day, opened", [("1 January 2027 at 7 pm", DAY, 1), ("24 December 2026 at 7 pm", TODAY, 0)])
def test_a_new_event_is_found_when_the_address_after_save_names_no_view(monkeypatch, when, day, opened):
    """After Save of a new event the real page stands at ".../r?..." (no view, no day). The event is found all the same:
    on the page as it is when it shows that day, else on the day's own page or a week on, and never by waiting."""
    from tests.test_calendar_events import zone

    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    monkeypatch.setattr(gc, "SAVED_S", 3.0)
    page = GooglePage([event("Budget", TODAY, "09:00", "10:00")], at=TODAY, today=TODAY, after_save="bare")
    desk = Desk(page, monkeypatch)
    begun = time.perf_counter()
    out = desk.say(f"Create an event in my Google calendar on {when} called dummy event", action="make", when=when)
    assert out["verified"] is True and time.perf_counter() - begun < 2.0, out
    assert [e.day for e in page.events if e.title == TITLE] == [day] and len(page.opened) - 1 <= opened


def test_a_description_of_one_word_that_is_also_a_state_is_a_text(monkeypatch):
    """Only a combo box reads with a state. A description that says "Expanded" holds a text: it is selected and typed
    over, not added to."""
    page = page_of(notes="Expanded")
    _desk, out = change(page, monkeypatch, "Set the description of the dummy event to Bring the slides", details="Bring the slides")
    assert out["ok"] and the_event(page).notes == "Bring the slides", out
