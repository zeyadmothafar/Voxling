"""Guests by name, and Teams in a browser as the Teams events work made it (merged from main on 25 Dec 2026).

Until then Teams on the web was a link that Voxling opened and could not read back. Now the skill reads its form
(``events._teams_web``); with guests the form is left open for the user to send. What the guests work asks of it: the
one question carries the guest card, nothing opens before its Yes button is pressed, and the result names each guest
by the whole address. On main's own stand-in page; made-up names and addresses at example.com only.
"""
from __future__ import annotations

from tests.test_teams_calendar import App, Desk, Window, fast  # noqa: F401 - ``fast``: that file's own settings for every test
from voxling.core import guest_card
from voxling.core import people as P
from voxling.skills import guests as G

SARA, OMAR = "sara@example.com", "omar@example.com"


def _people(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))


def test_teams_on_the_web_with_guests_names_them_by_the_whole_address(tmp_path, monkeypatch):
    _people(tmp_path, monkeypatch)
    desk = Desk(App(Window(hwnd=9, kind="fields"), browser="chrome"), monkeypatch)
    out = desk.say(f"on my Teams calendar in the browser, and invite Sara and {OMAR}", app="teams_web", attendees=["Sara", OMAR])
    assert len(desk.app.launched) == 1 and "Save" not in desk.app.windows[0].pressed, "open, for the user to send"
    assert out["ok"] and "NOT sent" in out["summary"] and G.with_whom([SARA, OMAR]) in out["summary"], out["summary"]
    cards = [guest_card.of(r) for r in desk.asked]
    assert len(cards) == 1 and cards[0] is not None, "one question, with the guest card"
    assert [g["address"] for g in cards[0]["guests"]] == [SARA, OMAR] and cards[0]["emails"] is None


def test_teams_on_the_web_opens_nothing_with_guests_before_the_cards_button(tmp_path, monkeypatch):
    """A yes that is not the card's button: no form with a guest in it is opened."""
    _people(tmp_path, monkeypatch)
    desk = Desk(App(Window(hwnd=9, kind="fields"), browser="chrome"), monkeypatch)
    monkeypatch.setattr(guest_card, "press", lambda *a, **k: None)  # the answer comes, and no press with it
    out = desk.say(f"on my Teams calendar in the browser, and invite Sara and {OMAR}", app="teams_web", attendees=["Sara", OMAR])
    assert not desk.app.launched and not out["ok"], out
    assert "press Yes on the card" in out["summary"] or "Yes button" in out["summary"], out["summary"]
