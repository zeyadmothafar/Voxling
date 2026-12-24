"""The real-calendar check's look at the guests field for a name (``scripts/real_checks/google_calendar.py --guest-field``),
run here on the stand-in page.

With ``--guest-field`` the check types a made-up name in the guests field of its own event and counts what the calendar
suggests under it: how many lines, how many of them with an address, of what kind. Never a line's text, nothing is picked,
Enter is not pressed, and nothing is saved. Stand-ins only (``google_page.py``); every address is made up, at example.com.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import date

import pytest

from tests.google_page import GooglePage, install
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
    assert check.GUEST_NAME in typed and page.pressed.count("keys:guests") == 2  # typed with keys, and taken out with them
    assert step["facts"]["page_closed"] and not step["facts"].get("save_tried")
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


def test_the_name_is_still_tried_when_the_guests_remove_does_not_work(check, monkeypatch, tmp_path):
    """24 Dec 2026, the first real run with the flag: the address was added, and its Remove did not take it out. The
    step fails as it must; what the calendar suggests for a name is read all the same, and the page is discarded."""
    page = calendar(contacts=NAMESAKES, remove_needs="never", asks_discard=True)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    step = step_of(data)
    facts = step["facts"]
    assert code == 1 and step["state"] == "failed" and facts["added"] and not facts["removed"], data
    got = facts["suggestions"]
    assert got["with_address"] == 2 and got["settled"] and got["cleared"], got
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []
    assert page.invited == [] and page.emails == [] and page.events == before
    assert not any(str(p).startswith("('pick'") for p in page.pressed)


def test_a_field_that_took_no_address_is_not_typed_in_again(check, monkeypatch, tmp_path):
    class Deaf(GooglePage):
        """A guests field that takes nothing, put there or typed."""

        def fill(self, item, text):
            if item.ref != "guests":
                super().fill(item, text)

        def write(self, hwnd, text, over=True, go_on=None):
            return True if self.focus == "guests" else super().write(hwnd, text, over, go_on)

    page = calendar(cls=Deaf, contacts=NAMESAKES)
    _code, data, _text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    facts = step_of(data)["facts"]
    assert not facts["added"] and "suggestions" not in facts
    assert check.GUEST_NAME not in [value for ref, value in filled if ref == "guests"]


# =========================================================================== --guest-lookup: the skill's own look-up


def lookup_of(data):
    return next((s for s in data["steps"] if s["step"] == "guest lookup"), None)


def blank_pages(page):
    return [u for u in page.opened if u.endswith("/r/eventedit")]


def test_the_look_up_is_done_only_with_its_own_flag(check, monkeypatch, tmp_path, capsys):
    page = calendar(contacts=PEOPLE)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    assert code == 0 and lookup_of(data) is None and not blank_pages(page)
    # It is a part of --guest-field: alone it touches nothing.
    page = calendar(contacts=PEOPLE)
    before = copy.deepcopy(page.events)
    install(monkeypatch, page)
    out = tmp_path / "alone.json"
    code = asyncio.run(check.run(real=True, out=out, browser="Chrome", guest_lookup=True))
    assert code == 1 and not out.exists() and page.events == before and not page.opened
    assert "--guest-lookup is a part of --guest-field" in capsys.readouterr().out


def test_the_look_up_opens_a_blank_page_counts_what_is_under_the_name_and_closes_it(check, monkeypatch, tmp_path):
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append((self.new, tuple(self.people)))
            super()._do()

    page = calendar(cls=Watched, contacts=PEOPLE)
    before = copy.deepcopy(page.events)
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    step = lookup_of(data)
    assert code == 0 and step["state"] == "done", data
    # Nobody is called that: no line, nobody taken, nobody to choose from; the field emptied and the page closed.
    assert step["facts"] == {"page": "closed", "why": "", "typed": ["keys"], "with_address": 0, "without_address": 0,
                             "still_changing": 0, "taken": 0, "to_choose_from": 0, "state": "unknown"}
    assert len(blank_pages(page)) == 1 and data["open_pages"] == [] and page.form is None
    assert not [s for s in saved if s[0] == "blank"], "the blank page is never saved"
    assert not any(people for _new, people in saved) and page.invited == [] and page.emails == [] and page.events == before
    assert not any(str(p).startswith("('pick'") for p in page.pressed)
    # After the deletion, which it has nothing to do with: it can never cost the deletion its time.
    assert [s["step"] for s in data["steps"]].index("guest lookup") > [s["step"] for s in data["steps"]].index("gone")


def test_who_the_name_fits_is_counted_and_never_told(check, monkeypatch, tmp_path):
    page = calendar(contacts=NAMESAKES)
    _code, data, text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    facts = lookup_of(data)["facts"]
    assert facts["with_address"] == 2 and facts["taken"] == 0 and facts["to_choose_from"] == 2 and facts["state"] == "which"
    assert facts["typed"] == ["fill"] and facts["page"] == "closed"
    (tmp_path / "one").mkdir()
    page = calendar(contacts={KIM: NAMESAKES[KIM]})
    _code, data, more, _filled = run(check, page, monkeypatch, tmp_path / "one", guest_field=True, guest_lookup=True)
    facts = lookup_of(data)["facts"]
    assert facts["with_address"] == 1 and facts["taken"] == 1 and facts["state"] == "ok"
    for private in (KIM, LEE, "Kim", "Lee", "example.com"):
        assert private not in text and private not in more, private


def test_a_blank_page_that_does_not_close_is_left_open_unsaved_and_named(check, monkeypatch, tmp_path, capsys):
    class Sticky(GooglePage):
        """A blank new-event page whose Close does nothing."""

        def press(self, item, *args, **kw):
            if getattr(item, "ref", "") == "leave" and self.blank:
                self.pressed.append("leave")
                return True
            return super().press(item, *args, **kw)

    page = calendar(cls=Sticky, contacts=PEOPLE)
    before = copy.deepcopy(page.events)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    step = lookup_of(data)
    assert step["state"] == "failed" and step["facts"]["page"] == "open", data
    assert data["open_pages"] == ["guest lookup"] and code == 1
    assert "discard" not in page.pressed, "no Discard is pressed on a page the skill would not press it on"
    assert "left open: a browser tab with a blank new-event page, unsaved (after: guest lookup)" in capsys.readouterr().out
    # Its own event is still taken away, and nothing of the user's is touched.
    assert data["left_behind"] == [] and page.events == before and page.invited == [] and page.emails == []


def test_a_calendar_that_shows_no_guests_field_on_its_blank_page_is_told_so(check, monkeypatch, tmp_path):
    class NoField(GooglePage):
        """A blank page without a guests field (another layout, or one that is still loading for good)."""

        def fields(self, hwnd):
            got = super().fields(hwnd)
            return [i for i in got if getattr(i, "ref", "") != "guests"] if self.blank else got

    page = calendar(cls=NoField, contacts=PEOPLE)
    _code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    step = lookup_of(data)
    assert step["state"] == "failed" and step["facts"]["typed"] == [] and step["facts"]["taken"] == 0, step
    # Its own blank page, with nothing typed on it, is closed again, and seen to close: no tab is left behind.
    assert step["facts"]["page"] == "closed" and step["facts"]["why"] == "the page did not show a guests field"
    assert data["open_pages"] == [] and page.form is None and "leave" in page.pressed


def test_it_says_before_a_run_that_it_would_open_a_blank_page(check):
    day = date(2027, 1, 7)
    with_it = "\n".join(check.would_do(day, True, True, True))
    assert "blank new-event page" in with_it and "no event is made" in with_it and "no Save" in with_it
    assert "blank new-event page" not in "\n".join(check.would_do(day, True, True))
    assert "blank new-event page" not in "\n".join(check.would_do(day, False, True, True))  # never without --guest-field


# =========================================================================== the review of 24 Dec 2026


def test_the_look_up_is_done_in_the_checks_own_browser_and_after_the_deletion(check, monkeypatch, tmp_path):
    """It passed no browser, so its blank page could open in another one, and it could use the time the deletion needed."""
    seen = []
    real = G.lookup

    async def lookup(guests, args, ctx, **kw):
        seen.append((dict(args), dict(kw)))
        return await real(guests, args, ctx, **kw)

    monkeypatch.setattr(G, "lookup", lookup)
    page = calendar(contacts=PEOPLE)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    assert code == 0 and len(seen) == 1, data
    args, kw = seen[0]
    assert args.get("browser") and kw.get("browser") == args["browser"]
    steps = [s["step"] for s in data["steps"]]
    assert steps.index("delete") < steps.index("gone") < steps.index("guest lookup")
    lines = check.would_do(date(2027, 1, 7), True, True, True)
    assert lines.index(next(x for x in lines if x.startswith("delete it"))) < lines.index(next(x for x in lines if "look that made-up name up" in x))


def test_a_guest_step_that_runs_out_of_time_names_its_page_as_one_that_may_be_open(check, monkeypatch, tmp_path, capsys):
    from voxling.skills import google_calendar as gc

    real, state = gc._with_hands, {"in": False}
    step = check.Check.guest_field

    async def guest_field(self):
        state["in"] = True
        try:
            return await step(self)
        finally:
            state["in"] = False

    async def with_hands(work):
        if state["in"] and work.__module__ == check.__name__:  # the step's own work on the event's page, and no other
            raise asyncio.TimeoutError
        return await real(work)

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(check.Check, "guest_field", guest_field)
    monkeypatch.setattr(gc, "_with_hands", with_hands)
    page = calendar(contacts=PEOPLE)
    _code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    assert step_of(data)["state"] == "timeout" and "guest field" in data["open_pages"], data
    assert "left open: a browser tab with the unsaved page of the check's own event (after: guest field)" in capsys.readouterr().out


def test_the_check_says_whether_the_page_names_its_account_and_never_which(check, monkeypatch, tmp_path):
    page = calendar(contacts=PEOPLE, account="me@example.com")
    _code, data, text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    assert step_of(data)["facts"]["account_named"] is True and "me@example.com" not in text
    (tmp_path / "none").mkdir()
    page = calendar(contacts=PEOPLE)
    _code, data, _text, _filled = run(check, page, monkeypatch, tmp_path / "none", guest_field=True)
    assert step_of(data)["facts"]["account_named"] is False


def test_a_blank_page_that_asks_whether_to_discard_is_left_open_and_named(check, monkeypatch, tmp_path, capsys):
    """Close on a blank page in whose guests box a name was typed may ask whether to discard: nothing is pressed there."""
    page = calendar(contacts=NAMESAKES, blank_asks=True)
    before = copy.deepcopy(page.events)
    _code, data, _text, _filled = run(check, page, monkeypatch, tmp_path, guest_field=True, guest_lookup=True)
    step = lookup_of(data)
    assert step["facts"]["page"] == "open" and data["open_pages"] == ["guest lookup"], data
    assert "discard" not in page.pressed and page.events == before and page.invited == [] and page.emails == []
    assert "left open: a browser tab with a blank new-event page, unsaved (after: guest lookup)" in capsys.readouterr().out
