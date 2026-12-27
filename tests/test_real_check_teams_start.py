"""``scripts/real_checks/teams_calendar.py --start-ways``: one event for each way a new event can get its start. On a made-up Teams
that saves the time of some links in UTC, on a PC three hours ahead; the real one is never touched."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_calendar_check import clock
from tests.test_real_check_teams_calendar import THEIRS, TODAY, Both, fast, load, wire  # noqa: F401
from tests.test_real_check_teams_move import Page, quick_moves  # noqa: F401
from voxling.skills import teams_guests as tg


class Links(Page):
    """``utc_for``: what of a start is saved three hours late: a link with an "offset", in "utc", "plain", or an hour that was put in
    ("typed", "value"). The form shows the hour asked in any case, as the real one did on 27 Dec 2026."""

    utc_for: tuple[str, ...] = ("offset",)
    has_list, listing = True, False  # the field for the start opens a list of times

    def _form(self):
        rows = super()._form()
        if self.listing and self.new is not None:
            rows += [("row", clock(m), "", (300, 700 + n * 30, 160, 28), ("t", m)) for n, m in enumerate(range(960, 1200, 30))]
        return rows

    def expand(self, item):
        if not self._fresh(item):
            return super().expand(item)
        self.listing = self.has_list and item.ref[1] == "a"
        return self.listing

    def press(self, item):
        if self.listing and isinstance(item.ref[1], tuple):
            self.new["b"] += item.ref[1][1] - self.new["a"]
            self.new["a"], self.start_by, self.listing = item.ref[1][1], "list", False
            return True
        return super().press(item)

    def link(self, uri):
        if "/l/entity/" in uri:
            return super().link(uri)
        q = parse_qs(urlsplit(uri.replace("msteams:", "https://teams.microsoft.com", 1)).query)
        said = q.get("startTime", [""])[0]
        self.links.append(uri)
        if not said:
            self.start_by, day, a = "none", TODAY, 600
        else:
            self.start_by = "utc" if said.endswith("Z") else "offset" if "+" in said else "plain"
            when = datetime.fromisoformat(said.rstrip("Z")).replace(tzinfo=None) + timedelta(hours=3 if said.endswith("Z") else 0)
            day, a = when.date(), when.hour * 60 + when.minute
        self.put(q["subject"][0], day, a, a + 60, "fields")

    def _fresh(self, item):
        return self.new is not None and not self.new["editing"] and item.ref[1] in ("day", "a", "end", "b")

    def focused(self, item):
        return self.focus == item.ref[1] if self._fresh(item) else super().focused(item)

    def leave(self, item):
        if self._fresh(item):
            self.focus = item.ref[1]
        else:
            super().leave(item)

    def write_in(self, item, text, over):
        if not self._fresh(item):
            return super().write_in(item, text, over)
        self.fill(item, text)
        self.start_by = "typed"
        return True

    def fill(self, item, text):
        if self._fresh(item):
            self.start_by = "value"
        return super().fill(item, text)

    def tab_in(self, item):
        return True if self._fresh(item) else super().tab_in(item)

    def _store(self):
        if not self.new["editing"]:
            self.off = 180 if self.start_by in self.utc_for else 0
        super()._store()


class Quit(Both):
    """A Teams that is not running until a link is handed to it."""

    running = False

    def list(self):
        return super().list() if self.running else []

    def open_link(self, uri, progid):
        self.running = True
        return super().open_link(uri, progid)


def run(monkeypatch, tmp_path, window, app=Both, **kw):
    mod, app = load(), app(window)
    for name in ("focused", "write_in", "enter_in", "inside", "patterns", "expand", "escape_in", "tab_in", "select", "dialogs"):
        setattr(app, name, getattr(window, name))
    wire(app, monkeypatch)
    monkeypatch.setattr(tg, "HANDS", lambda: app)
    monkeypatch.setattr(mod, "WAIT_S", 0.1)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, **{"hour": "17:00", "start_ways": True, **kw})
    result = asyncio.run(mod.run(check))
    return result, {x["way"]: x for x in result.get("start_ways", [])}


def test_each_way_makes_one_event_that_is_looked_up_and_deleted(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5)
    result, ways = run(monkeypatch, tmp_path, window)
    assert list(ways) == list(load().START_WAYS)
    off = {way: x["minutes_off"] for way, x in ways.items()}
    assert off["now"] == off["wait"] == off["now_again"] == 180 and off["utc"] == off["no_offset"] == off["typed"] == off["list"] == off["write"] == 0, ways
    assert ways["now"]["form"] == "17:00" and ways["now"]["calendar"] == "20:00" and ways["typed"]["form_first"] == "18:00"
    assert ways["bare"]["minutes_off"] == 0 and ways["bare"]["form_first"] == "10:00", ways["bare"]
    assert all(x["deleted"] is True for x in ways.values() if x["calendar"]), ways
    assert window.entries == [THEIRS] and result["left_behind"] == [] and window.new is None, (window.entries, result["left_behind"])


def test_a_way_that_does_not_put_the_hour_in_saves_nothing(monkeypatch, tmp_path):
    """The made-up form opens no list of times: the form still reads an hour later, and is shut."""
    window = Links([THEIRS], hwnd=5)
    window.has_list = False
    result, ways = run(monkeypatch, tmp_path, window)
    assert ways["list"]["calendar"] == "" and "list" in ways["list"]["why"] and ways["wait"]["calendar"]  # ... and the run went on
    assert "left_open" not in result


def test_the_first_event_that_is_late_is_opened_once_and_listed(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5)
    result, _ways = run(monkeypatch, tmp_path, window)
    edits = [s for s in result["steps"] if s["step"].endswith("_edit")]
    assert [s["step"] for s in edits] == ["app_now_edit"] and edits[0]["state"] == "ok" and edits[0]["facts"]["page"], edits
    written = json.dumps(result)
    assert "Budget" not in written and THEIRS[0] not in written


def test_the_zones_of_the_form_are_written_as_offsets_alone(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5)
    form = window._form
    window._form = lambda: form() + [("button", "(UTC+03:00) Somewhere, Elsewhere", "", (300, 500, 200, 30), "zone")]
    result, ways = run(monkeypatch, tmp_path, window)
    assert ways["now"]["zones"] == ["+03:00"] and "Somewhere" not in json.dumps(result)


def test_a_form_that_can_not_be_shut_ends_the_run(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5, shuts=False)
    result, ways = run(monkeypatch, tmp_path, window)
    if window.new is not None:
        assert result["left_open"] and list(ways)[-1] != "now_again"


@pytest.mark.parametrize("kw", [{"hour": ""}, {"calendar_first": False}])
def test_what_does_not_go_with_it(tmp_path, kw):
    with pytest.raises(ValueError):
        load().Check(tmp_path / "r.json", ("app",), today=TODAY, **{"hour": "17:00", "start_ways": True, **kw})


TOMORROW = TODAY + timedelta(days=1)
OLD = ("Voxling test", TOMORROW, 1200, 1260)


def as_asked(monkeypatch, tmp_path, window, **kw):
    result, ways = run(monkeypatch, tmp_path, window, Quit, start_ways=False, as_asked=True, **kw)
    return result, ways, {s["step"]: s for s in result["steps"]}


def test_the_users_own_request_is_done_again_and_an_older_event_is_not_taken_for_the_new_one(monkeypatch, tmp_path):
    window = Links([THEIRS, OLD], hwnd=5, takes_calendar_link=True)
    window.utc_for = ()
    result, ways, by = as_asked(monkeypatch, tmp_path, window)
    assert by["app_hour"]["facts"]["shown"] == "17:00" and by["app_hour"]["state"] == "ok" and not ways, by["app_hour"]
    assert by["app_named"]["facts"]["at"] == {"Voxling test": ["20:00"], "Voxling": []}
    assert [x[0][:16] for x in result["links"]] == [f"{TOMORROW}T17:00"]
    assert window.entries == [THEIRS, OLD] and result["left_behind"] == [], window.entries


def test_when_it_is_late_every_way_is_tried_on_that_day(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5, takes_calendar_link=True)
    result, ways, by = as_asked(monkeypatch, tmp_path, window)
    assert by["app_hour"]["facts"].get("minutes_off") or by["app_hour"]["facts"].get("put_right_from"), by["app_hour"]
    assert ways["now"]["minutes_off"] == 180 and ways["utc"]["minutes_off"] == 0
    assert {x[0][:10] for x in result["links"] if x[0]} == {TOMORROW.isoformat()}
    assert window.entries == [THEIRS] and result["left_behind"] == [], window.entries


def test_a_teams_that_is_running_is_no_such_run(monkeypatch, tmp_path):
    window = Links([THEIRS], hwnd=5)
    result, _ways = run(monkeypatch, tmp_path, window, start_ways=False, as_asked=True)
    assert [s["step"] for s in result["steps"]] == ["app_closed"] and window.links == [] and window.entries == [THEIRS]
