"""``scripts/real_checks/teams_calendar.py --hour``: one event at a given hour, which hour the calendar shows for it, and its
deletion. On the made-up Teams of ``test_teams_calendar``, one that has just started too; the real one is never touched."""
from __future__ import annotations

import asyncio

import pytest

from tests.test_calendar_check import at
from tests.test_real_check_teams_calendar import DAY, THEIRS, TODAY, Both, fast, load, wire  # noqa: F401
from tests.test_teams_calendar import Window, on_ticks
from voxling.skills import event_form as ef
from voxling.skills import teams_guests as tg


def run(monkeypatch, tmp_path, window, **kw):
    on_ticks(monkeypatch)  # the short limits of ``fast`` are for waits: a slow computer is not to run out of them by reading
    mod, app = load(), Both(window)
    wire(app, monkeypatch)
    monkeypatch.setattr(tg, "HANDS", lambda: app)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, **{"hour": "17:00", **kw})
    result = asyncio.run(mod.run(check))
    return result, {s["step"]: s for s in result["steps"]}


def test_a_teams_that_has_just_started_gets_the_event_at_its_hour(monkeypatch, tmp_path):
    window = Window([THEIRS], kind="fields", showing=False, cold=180)
    result, steps = run(monkeypatch, tmp_path, window)
    assert steps["app_hour"]["state"] == "ok" and steps["app_hour"]["facts"]["shown"] == "17:00", steps["app_hour"]
    assert steps["app_hour"]["facts"]["put_right_from"] == ""  # right at once
    assert "app_calendar" not in steps  # the check does not show the calendar itself: that is what is checked
    assert window.entries == [THEIRS] and result["left_behind"] == [] and not result["refused"]


def test_without_the_calendar_first_it_is_three_hours_late_and_still_deleted(monkeypatch, tmp_path):
    first = ef._calendar_first
    window = Window([THEIRS], kind="fields", showing=False, cold=180)
    result, steps = run(monkeypatch, tmp_path, window, calendar_first=False)
    facts = steps["app_hour"]["facts"]
    assert steps["app_hour"]["state"] == "failed" and (facts["asked"], facts["shown"], facts["minutes_off"]) == ("17:00", "20:00", 180)
    assert steps["app_make"]["facts"]["save"] == "other_time"
    assert window.entries == [THEIRS] and result["left_behind"] == [] and ef._calendar_first is first


def test_an_event_that_is_late_all_the_same_is_put_right_by_the_skill_and_that_is_written_down(monkeypatch, tmp_path):
    window = Window([THEIRS], kind="fields", showing=False, shifts=180)
    result, steps = run(monkeypatch, tmp_path, window)
    facts = steps["app_hour"]["facts"]
    assert (facts["shown"], facts["minutes_off"], facts["put_right_from"]) == ("17:00", 0, "20:00"), facts
    assert window.entries == [THEIRS] and result["left_behind"] == []


def test_nothing_is_made_where_no_way_to_the_calendar_shows(monkeypatch, tmp_path):
    window = Window([THEIRS], kind="fields", showing=False)
    page = window.page

    def bare(*a, **k):
        out = page(*a, **k)
        out.items = [i for i in out.items if i.name != "Calendar"]
        return out

    window.page = bare
    result, steps = run(monkeypatch, tmp_path, window)
    assert "app_make" not in steps and window.entries == [THEIRS] and result["left_behind"] == []


@pytest.mark.parametrize("kw", [{"hour": "25:00"}, {"hour": "5 pm"}, {"move": True}, {"guest": True}, {"watch": True}, {"hour": "", "calendar_first": False}])
def test_what_does_not_go_with_an_hour(tmp_path, kw):
    with pytest.raises(ValueError):
        load().Check(tmp_path / "r.json", ("app",), today=TODAY, **{"hour": "17:00", **kw})


@pytest.mark.parametrize("args", [["--hour", "17:00"], ["--hour", "5pm", "--only", "app"], ["--no-calendar-first", "--only", "app"],
                                  ["--hour", "17:00", "--only", "app", "--move"]])
def test_the_command_line_refuses_the_same(args):
    with pytest.raises(SystemExit):
        load().main(args)


def test_an_event_of_the_users_at_that_hour_stays(monkeypatch, tmp_path):
    theirs = at(DAY, "17:00", "18:00", "Budget")
    window = Window([theirs], kind="fields", showing=False)
    result, steps = run(monkeypatch, tmp_path, window)
    assert steps["app_hour"]["state"] == "ok" and window.entries == [theirs] and result["left_behind"] == []
