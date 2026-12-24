"""The real-calendar check's look at the guests field for a name (``scripts/real_checks/google_calendar.py --guest-field``),
run here on the stand-in page.

With ``--guest-field`` the check types a made-up name in the guests field of its own event and counts what the calendar
suggests under it: how many lines, how many of them with an address, of what kind. Never a line's text, nothing is picked,
Enter is not pressed, and nothing is saved. Stand-ins only (``google_page.py``); every address is made up, at example.com.
"""
from __future__ import annotations

import copy
from datetime import date

import pytest

from tests.google_page import GooglePage
from tests.test_real_check_google import calendar, check, fast, run  # noqa: F401 - the check's module and short waits
from voxling.skills import guests as G

KIM, LEE = "kim@example.com", "lee@example.com"
PEOPLE = {KIM: "Kim Park", LEE: "Lee Park"}
NAMESAKES = {KIM: "Zqxv Voxlingtest Kim", LEE: "Zqxv Voxlingtest Lee"}  # two people the made-up name happens to fit, here


@pytest.fixture(autouse=True)
def quick_lists(monkeypatch):
    for name, value in {"LIST_S": 0.04, "LIST_STEADY_S": 0.03, "LIST_MAX_S": 0.25}.items():
        monkeypatch.setattr(G, name, value)


def step_of(data):
    return next(s for s in data["steps"] if s["step"] == "guest field")


def test_a_made_up_name_is_typed_counted_and_taken_out_again(check, monkeypatch, tmp_path):
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append(tuple(self.people))
            super()._do()

    page = calendar(cls=Watched, contacts=PEOPLE)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    step = step_of(data)
    assert code == 0 and step["state"] == "done", data
    got = step["facts"]["suggestions"]
    # Nobody is called that: no line, the field was emptied again, and the page was left without saving.
    assert got == {"typed": "keys", "held": True, "settled": True, "with_address": 0, "without_address": 0, "new_roles": {},
                   "cleared": True}
    typed = [value for ref, value in filled if ref == "guests"]
    assert check.GUEST_NAME in typed and typed[-1] == ""
    assert step["facts"]["page_closed"] and not step["facts"]["saved"]
    assert saved and not any(saved) and page.emails == [] and page.invited == [] and page.events == before
    assert not any(str(p).startswith("('pick'") for p in page.pressed)  # no line of a list was ever picked


def test_the_lines_of_the_list_are_counted_and_never_told(check, monkeypatch, tmp_path):
    """The list offers two people for that name: the result has their number and their kind, not who they are."""
    assert all(name.startswith(check.GUEST_NAME) for name in NAMESAKES.values())
    page = calendar(contacts=NAMESAKES)
    before = copy.deepcopy(page.events)
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    got = step_of(data)["facts"]["suggestions"]
    assert code == 0 and got["with_address"] == 2 and got["without_address"] == 0 and got["settled"] and got["cleared"], got
    assert got["typed"] == "fill" and sum(got["new_roles"].values()) >= 2 and set(got["new_roles"]) <= {"row", "menuitem", "list", "listbox"}
    for private in (KIM, LEE, "Kim", "Lee", "example.com"):
        assert private not in text, private
    assert page.invited == [] and page.emails == [] and page.events == before


def test_lines_without_an_address_and_a_list_that_keeps_changing_are_told_as_such(check, monkeypatch, tmp_path):
    page = calendar(contacts=NAMESAKES, row_form="name")
    _code, data, text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    got = step_of(data)["facts"]["suggestions"]
    assert got["with_address"] == 0 and got["without_address"] == 2 and "Kim" not in text
    (tmp_path / "again").mkdir()
    page = calendar(contacts=NAMESAKES, list_restless=True)
    _code, data, _text, _filled = run(check, page, monkeypatch, tmp_path / "again", guest_field=True)
    got = step_of(data)["facts"]["suggestions"]
    assert got["settled"] is False and got["cleared"] and step_of(data)["facts"]["page_closed"]


def test_without_the_flag_no_name_is_typed(check, monkeypatch, tmp_path):
    page = calendar(contacts=NAMESAKES)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and not [s for s in data["steps"] if s["step"] == "guest field" and s["state"] == "done"]
    assert not [value for ref, value in filled if ref == "guests"] and "suggestions" not in text


def test_it_says_before_a_run_that_it_would_type_a_name(check):
    lines = "\n".join(check.would_do(date(2027, 1, 7), True, True))
    assert check.GUEST_NAME in lines and "counts and kinds only" in lines and "press no Enter" in lines
    assert check.GUEST_NAME not in "\n".join(check.would_do(date(2027, 1, 7), False, True))
