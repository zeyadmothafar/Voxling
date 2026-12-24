"""The check of the calendar skill for the user's real Google Calendar (``scripts/real_checks/google_calendar.py``), run here
on the stand-in page.

The check itself is run by hand, with ``--real``, and only with the user's go-ahead. Their limits are what these tests pin:
nothing is sent, and no event that was there before is opened, changed, moved or deleted. Stand-ins only
(``google_page.py``): no browser, no account and nothing of the user's is touched.
"""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.google_page import GooglePage, event, install
from voxling.core import consent
from voxling.core.config import Settings
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.win.uia import PageItems

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "google_calendar.py"
NOW = datetime(2026, 12, 24, 9, 1)
TODAY = NOW.date()
DAY = TODAY + timedelta(days=14)
TITLE = "Voxling test QA7XK2"
THEIRS = ("Budget", "Lunch", "Dentist", "Room 1", "Bring the numbers", "kim@example.com")  # what is the user's, here


@pytest.fixture
def check(monkeypatch):
    spec = importlib.util.spec_from_file_location("real_check_google_calendar", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "new_title", lambda: TITLE)
    monkeypatch.setattr(mod, "BIN_GAP_S", 0.01)
    return mod


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ch, {"GAP_S": 0.001, "GONE_S": 0.3}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1, "PICK_S": 0.02,
                                 "GUEST_S": 0.1})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    consent.drop()
    yield
    consent.drop()


def calendar(*more, cls=GooglePage, **kw):
    """The user's calendar: two events of theirs, one of them on the check's own day, with a guest."""
    return cls([event("Budget", DAY, "09:00", "10:00", place="Room 1", notes="Bring the numbers", people=("kim@example.com",)),
                event("Lunch", TODAY, "12:00", "13:00"), *more], at=TODAY, today=TODAY, **kw)


def run(mod, page, monkeypatch, tmp_path, **kw):
    """The check on ``page``: (exit code, its result, the result as text, the fields it filled)."""
    install(monkeypatch, page)
    filled, fill = [], page.fill
    monkeypatch.setattr(page, "fill", lambda item, text: (filled.append((item.ref, text)), fill(item, text))[1])
    out = tmp_path / "result.json"
    code = asyncio.run(mod.run(real=True, out=out, settings=Settings(), **kw))
    text = out.read_text(encoding="utf-8")
    return code, json.loads(text), text, filled


def states(data):
    return {s["step"]: s["state"] for s in data["steps"]}


def own(page):
    return [e for e in page.events if e.title.startswith(TITLE)]


# =========================================================================== nothing without --real


def test_without_real_it_says_what_it_would_do_and_touches_nothing(check, monkeypatch, tmp_path, capsys):
    page = calendar()
    install(monkeypatch, page)
    before = copy.deepcopy(page.events)
    assert check.main(["--out", str(tmp_path / "r.json"), "--guest-field"]) == 0
    said = capsys.readouterr().out
    assert "NOT run: add --real" in said and "make one event" in said and "WITHOUT saving" in said
    assert page.events == before and page.reads == 0 and page.opened == [] and page.pressed == []
    assert not (tmp_path / "r.json").exists()


def test_it_never_runs_on_the_real_page_under_pytest(check, monkeypatch, tmp_path):
    monkeypatch.setattr(gc, "HANDS", gc.Hands)  # no stand-in is installed: this would be the user's own browser
    with pytest.raises(RuntimeError, match="never runs under pytest"):
        asyncio.run(check.run(real=True, out=tmp_path / "r.json", settings=Settings()))
    assert not (tmp_path / "r.json").exists()


def test_pytest_does_not_collect_the_check(check):
    assert not SCRIPT.name.startswith("test_") and not SCRIPT.name.endswith("_test.py")
    assert not [name for name in vars(check) if name.lower().startswith("test")]
    assert check.LIMIT_S < check.HARD_S < 180  # it stops within three minutes, whatever it is doing


# =========================================================================== the whole run


def test_it_makes_one_event_changes_only_that_one_and_takes_it_away(check, monkeypatch, tmp_path):
    page = calendar()
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and data["left_behind"] == [], data
    assert states(data) == {"make": "done", "look": "done", "open": "done", "rename": "done", "move": "done", "place": "done",
                            "description": "done", "delete": "done", "gone": "done", "bin": "not read"}
    assert page.events == before  # the user's own events are as they were, and the check's own one is gone
    assert page.emails == [] and page.invited == []  # nothing was sent to anyone
    assert not [ref for ref, _text in filled if ref == "guests"] and "keys:guests" not in page.pressed
    asked = [a for s in data["steps"] for a in s.get("asked", [])]
    assert asked == [{"kind": "delete", "answer": "yes"}]  # the one yes: to deleting the event of this run


def test_each_change_was_made_on_the_event_of_this_run(check, monkeypatch, tmp_path):
    """Just before it is deleted, the check's event carries every change: the changes went to it and to nothing else."""
    seen = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "delete":
                seen.append(copy.deepcopy(self.card or self.editing))
            super()._do()

    code, data, _text, _filled = run(check, calendar(cls=Watched), monkeypatch, tmp_path)
    assert code == 0 and len(seen) == 1, data
    last = seen[0]
    assert (last.title, last.day, last.a, last.place) == (TITLE + " B", DAY, 15 * 60 + 30, check.PLACE)
    assert last.notes.startswith("Made by Voxling's own check") and last.people == ()


def test_the_result_holds_nothing_of_the_users_calendar(check, monkeypatch, tmp_path):
    code, data, text, _filled = run(check, calendar(), monkeypatch, tmp_path)
    assert code == 0
    assert not [word for word in THEIRS if word.casefold() in text.casefold()]
    assert "calendar.google.com" not in text and "http" not in text
    quoted = set(re.findall(r'\\"([^"\\]*)\\"', "\n".join(data["log"] + [s.get("why", "") for s in data["steps"]])))
    assert quoted <= {"...", "<title>"}, quoted
    assert data["title"] == TITLE and data["day"] == DAY.isoformat() and data["browser"] == "chrome" and data["tabs_opened"] >= 1
    page_facts = next(s["page"] for s in data["steps"] if s["step"] == "rename")
    assert page_facts["known"].get("save") and page_facts["fields"]["title"]["role"] == "field"
    assert all(isinstance(role, str) and isinstance(n, int) for role, n in page_facts["roles"].items())
    assert any("change: saved" in line for line in data["log"])  # the skill's own timings are in it


# =========================================================================== when it must stop


@pytest.mark.parametrize("name", [TITLE, TITLE + " B"])
def test_it_stops_when_another_event_carries_its_title(check, monkeypatch, tmp_path, name):
    page = calendar(event(name, DAY, "16:00", "17:00", place="Room 1"))
    theirs = copy.deepcopy(page.events)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 2 and data["outcome"] == "stopped" and data["stopped"]["why"] == "2 events carry a title of this run", data
    assert page.events[:len(theirs)] == theirs and len(own(page)) == 2  # nothing was changed or deleted after it was made
    assert [s["step"] for s in data["steps"]] == ["make"]
    assert len(data["left_behind"]) == 1 and TITLE in data["left_behind"][0]
    assert page.card is None and page.form is None  # and nothing was opened


def test_it_stops_when_a_second_one_turns_up_later(check, monkeypatch, tmp_path):
    class Twin(GooglePage):
        def _do(self):
            job = self.job
            super()._do()
            mine = [e for e in self.events if e.title.startswith(TITLE)]
            if job == "save" and len(mine) == 1 and mine[0].title.endswith(" B"):
                self.events.append(replace(mine[0], a=mine[0].a + 120, b=mine[0].b + 120))  # after the rename

    page = calendar(cls=Twin)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 2 and data["outcome"] == "stopped", data
    assert got["rename"] == "done" and got["move"] == "skipped" and got["delete"] == "skipped", got
    assert "place" not in got and "description" not in got and "gone" not in got
    assert [(e.title, e.a) for e in own(page)] == [(TITLE + " B", 14 * 60), (TITLE + " B", 16 * 60)]  # both as they were
    assert len(data["left_behind"]) == 1 and "2 events carry a title of this run" in data["left_behind"][0]


def test_an_event_that_stays_after_delete_is_named(check, monkeypatch, tmp_path):
    class Sticky(GooglePage):
        def _do(self):
            self.works = self.job != "delete"  # Delete is pressed, and the event stays
            super()._do()
            self.works = True

    page = calendar(cls=Sticky)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 2 and data["outcome"] == "something is left behind", data
    assert got["delete"] != "done" and got["gone"] == "still there"
    assert data["left_behind"] == [f'"{TITLE} B" on {DAY.isoformat()} at 15:30'] and len(own(page)) == 1


@pytest.mark.parametrize("how, code, outcome, left", [
    ({"works": False}, 2, "the event is not on its day", "on another day than"),  # Save is pressed, and nothing comes of it
    ({"new_shown": False}, 1, "the event was not made", ""),  # its page can't be read: it is left open, not saved
    ({"signed_in": False}, 2, "the calendar could not be read", "the calendar could not be read"),
])
def test_an_event_that_was_not_made_leaves_nothing_to_delete(check, monkeypatch, tmp_path, how, code, outcome, left):
    page = calendar(**how)
    before = copy.deepcopy(page.events)
    got, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert got == code and data["outcome"] == outcome and [s["step"] for s in data["steps"]] == ["make"], data
    assert states(data)["make"] != "done"
    assert [left in line for line in data["left_behind"]] == ([True] if left else []) and (left or data["open_pages"] == ["make"])
    assert page.events == before and not [p for p in page.pressed if "delete" in p.lower()]


def test_without_a_browser_to_use_nothing_is_touched(check, monkeypatch, tmp_path):
    """Two browsers, Google Calendar open in neither: the skill asks which one, and the check ends there."""
    from voxling.skills import browsers

    page = calendar(showing="closed")
    before = copy.deepcopy(page.events)
    install(monkeypatch, page)
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [browsers.Browser(key, browsers.label_of(key), "C:/x.exe")
                                                        for key in ("chrome", "msedge")])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "")
    out = tmp_path / "deep" / "result.json"  # its folder is made
    code = asyncio.run(check.run(real=True, out=out, settings=Settings()))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1 and data["outcome"].startswith("no browser was chosen") and data["left_behind"] == [], data
    assert page.events == before and page.opened == [] and page.pressed == [] and data["tabs_opened"] == 0


def test_a_field_it_does_not_know_is_told_by_kind_never_by_name(check, monkeypatch, tmp_path):
    """Google may call the place "Add location or a video call": the result says that the name holds Voxling's word for a
    place, and how long it is. The name itself is the page's text and stays out."""
    page = calendar(names={"place_field": "Add location or a video call"})
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path)
    step = next(s for s in data["steps"] if s["step"] == "place")
    assert code == 1 and step["state"] != "done" and "no place field that Voxling knows" in step["why"], data
    assert ["field", len("Add location or a video call"), "latin", ["place"]] in step["page"]["other_fields"]
    assert "video call" not in text and states(data)["delete"] == "done" and data["left_behind"] == []
    assert data["open_pages"] == ["place"]  # the page it could not fill is still open, not saved: the result says so


def test_with_little_time_left_the_deletion_comes_first(check, monkeypatch, tmp_path):
    monkeypatch.setattr(check, "LIMIT_S", check.RESERVE_S + 6.0)  # under ten seconds for everything between
    page = calendar()
    before = copy.deepcopy(page.events)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 1 and data["outcome"].startswith("not all steps came out"), data
    assert got["make"] == "done" and got["rename"] == "skipped" and got["delete"] == "done" and got["gone"] == "done"
    assert page.events == before and data["left_behind"] == []


# =========================================================================== the guests field, only with its flag


def test_the_guests_field_is_tried_only_with_its_flag_and_nothing_is_saved(check, monkeypatch, tmp_path):
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append(tuple(self.people))
            super()._do()

    page = calendar(cls=Watched)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    step = next(s for s in data["steps"] if s["step"] == "guest field")
    assert code == 0 and step["state"] == "done", data
    assert step["facts"]["added"] and step["facts"]["removed"] and step["facts"]["page_closed"] and not step["facts"]["saved"]
    typed = [value for ref, value in filled if ref == "guests"]
    assert len(typed) == 1 and typed[0].endswith("@example.com") and typed[0] not in text  # a made-up address, never a real one
    assert saved and not any(saved)  # no page was ever saved with a guest on it
    assert page.emails == [] and page.invited == [] and page.events == before


# =========================================================================== Google's bin, read and never changed


def test_the_bin_is_read_for_its_own_title_and_nothing_else(check, monkeypatch, tmp_path):
    class WithBin(GooglePage):
        binned = False

        def launch(self, browser, url):
            self.binned = url.endswith("/r/trash")
            if not self.binned:
                return super().launch(browser, url)
            self.opened.append(url)
            return True, "Opened"

        def page(self, hwnd=7, page_only=True):
            if not self.binned:
                return super().page(hwnd, page_only)
            out = PageItems(url=f"{gc.HOME}/u/0/r/trash")
            out.items = [Element(n + 1, "row", name, rect=(10, 10 + 30 * n, 400, 24), screen_rect=(10, 10 + 30 * n, 400, 24), ref="x")
                         for n, name in enumerate((f"{TITLE} B, 7 January 2027", "Dentist, 3 December 2026"))]
            return out

    page = calendar(cls=WithBin)
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path)
    step = next(s for s in data["steps"] if s["step"] == "bin")
    assert step["state"] == "done" and step["facts"] == {"read": True, "items": 2, "with_this_code": 1}, step
    assert code == 0 and data["outcome"] == "ok"  # in the bin is where Google keeps a deleted event: not a failure
    assert data["left_behind"] == [f'"{TITLE} B" {check.IN_BIN}'] and "Dentist" not in text
    assert page.pressed.count("keys:description") == 1 and not [p for p in page.pressed if "trash" in p.lower()]
