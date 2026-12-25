"""The fifth review of the guests-by-name work (25 Dec 2026), third commit: findings 8 to 10.

8. Taking a guest out is saved with no card and no question. That stays (no invitation goes), and the rule is written
   down: the result says exactly who was taken out, and where the calendar would email the guests about it, the page is
   left unsaved for the user.
9. A connected app's own tool that invites people: a session of its own (``docs/fix-log.md`` says what it needs).
10. A command line that invites: outside the card, noted in the fix log.

The tests of what the result SAYS fail on 44cd95b; the ones that pin what was so already say so. Made-up names and
addresses at example.com only; stand-in pages, no real app.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_google_guests import KIM, SAM, change, fast, page_of, the_event  # noqa: F401
from tests.test_guests import people
from tests.test_guests import change as change_by_name
from tests.test_guests import week_of
from voxling.core import allow_all
from voxling.core.config import Settings
from voxling.skills import calendar_change as ch
from voxling.skills.base import SAFE, SkillContext

SARA, OMAR = "sara@example.com", "omar@example.com"
WHO = "Tell the user exactly who was taken out"


# =========================================================================== 8: taking a guest out


def test_a_guest_taken_out_is_named_in_full_for_the_user(monkeypatch):
    page = page_of(SAM, KIM)
    desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["verified"] is True and the_event(page).people == (KIM,) and not desk.asked and not page.emails, out
    assert f"{WHO}, with the address in full: {SAM}." in out["summary"], out["summary"]
    assert out["data"]["removed"] == [SAM] and "No email was sent to anyone" in out["summary"]


def test_every_guest_taken_out_is_named(monkeypatch):
    page = page_of(SAM, KIM)
    _desk, out = change(page, monkeypatch, "Remove sam@example.com and kim@example.com from the dummy event",
                        remove_guests=[SAM, KIM])
    assert out["verified"] is True and the_event(page).people == (), out
    assert f"{WHO}, with each address in full: {SAM}, {KIM}." in out["summary"], out["summary"]


def test_a_guest_taken_out_by_a_name_is_named_by_the_address_that_went(monkeypatch):
    """ "Take Sara out": which Sara is in the result, by the whole address, since no card showed it before."""
    people("Sara Ahmed <sara@example.com>")
    page = week_of(SARA, OMAR)
    desk, out = change_by_name(page, monkeypatch, "Take Sara out of the dummy event", remove_guests=["Sara"])
    assert out["verified"] is True and page.events[1].people == (OMAR,) and not desk.asked and not page.emails, out
    assert f"{WHO}, with the address in full: {SARA}." in out["summary"], out["summary"]
    assert not desk.cards, "no card: no invitation goes"


def test_someone_who_was_no_guest_is_not_named_as_taken_out(monkeypatch):
    page = page_of(KIM)
    _desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert out["ok"] and WHO not in out["summary"] and "was not among its guests" in out["summary"], out["summary"]


def test_a_guest_the_card_still_lists_is_not_named_as_taken_out(monkeypatch):
    assert ch._taken_out([SAM, KIM], [KIM]) == f" {WHO}, with the address in full: {SAM}."
    assert ch._taken_out([SAM], [SAM]) == "" and ch._taken_out([], []) == ""
    # ... and through the skill, on a page whose Save does not keep the change of its guests:
    page = page_of(SAM, KIM, keeps=("people",))
    _desk, out = change(page, monkeypatch, "Remove sam@example.com from the dummy event", remove_guests=[SAM])
    assert the_event(page).people == (SAM, KIM) and not out["ok"], out
    assert WHO not in out["summary"] and "still listed" in out["summary"], out["summary"]


def test_where_the_others_would_be_emailed_the_page_is_left_unsaved_and_says_who_is_off_it(monkeypatch):
    """The user wants the guests told: saving would email them, so the page is filled and left for the user, as before.
    What is new: the result names who was taken out on that page, since the user is to check it and send it."""
    page = page_of(SAM, KIM)
    desk, out = change(page, monkeypatch, "Take sam@example.com out of the dummy event and tell the guests", remove_guests=[SAM])
    assert the_event(page).people == (SAM, KIM) and not page.emails and not desk.asked, "nothing saved, nothing sent"
    assert out.get("verified") is None and "it is NOT saved and nothing was sent" in out["summary"], out["summary"]
    assert f"On its page, {SAM} is taken out of its guests" in out["summary"], out["summary"]
    assert "Never press them for the user" in out["summary"]


@pytest.mark.parametrize("how", ["default", "allow everything", "questions off"])
def test_taking_a_guest_out_asks_nothing_and_shows_no_card_under_any_setting(monkeypatch, how):
    """The rule, pinned (so it was on 44cd95b): no invitation goes, so no card and no question; a new guest in the same
    change brings the card for that guest."""
    settings = Settings()
    if how == "allow everything":
        monkeypatch.setattr(allow_all, "active", lambda _s: True)
    if how == "questions off":
        settings.confirmations = False
    ctx = SkillContext(settings=settings)
    plan = {"action": "change", "app": "google", "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "",
            "remove": [SAM]}
    assert ch.risk({"action": "change", ch.PLAN: plan}, ctx) is SAFE
    with_new = ch.risk({"action": "change", ch.PLAN: {**plan, "add": [KIM], "email": True}}, ctx)
    assert with_new.level == "confirm"


@pytest.mark.parametrize("app, label", [("teams", "Teams"), ("outlook", "Outlook")])
def test_in_teams_and_outlook_the_job_takes_the_guest_out_and_never_sends(app, label):
    """There a screen job does it (so it was on 44cd95b), and Send would email the attendees: it stops with the form
    open."""
    plan = {"action": "change", "app": app, "title": "dummy event", "day": "2027-01-01", "at": "19:00", "which": "",
            "remove": [SAM]}
    text = ch._by_screen(plan, label)
    assert f"take {SAM} out of its attendees" in text and "Do NOT press Save, Send or Send update" in text
    assert "tell the user to check the attendees and to send it themselves" in text


# =========================================================================== 9 and 10: written down


def test_the_fix_log_says_what_stays_outside_the_card_and_what_a_connection_needs():
    text = (Path(__file__).parents[1] / "docs" / "fix-log.md").read_text(encoding="utf-8")
    for part in ("Taking a guest out: the rule", "A connected app's own tool that invites", "a session of its own",
                 "A command line that invites"):
        assert part in text, part
