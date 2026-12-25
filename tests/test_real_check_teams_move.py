"""``--move`` of the real-app check for Teams (``scripts/real_checks/teams_calendar.py``), on the tests' Teams: the check's own
event is moved by the skill, saved, looked up and deleted, and nothing else can be pressed, typed in or saved meanwhile.

Stand-ins only: the user's own Teams is touched by a run with ``--real``, by hand.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.teams_guest_page import GuestWindow
from tests.test_calendar_check import at
from tests.test_real_check_teams_calendar import DAY, THEIRS, TODAY, Both, fast, load, wire  # noqa: F401
from tests.test_teams_calendar import Window
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import teams_guests as tg
from voxling.skills import teams_move as tm


class Page(GuestWindow, Window):
    """The check's window, with the event's page as the real Teams showed it."""

    MADE = True


@pytest.fixture(autouse=True)
def quick_moves(monkeypatch):
    monkeypatch.setattr(tg, "GUEST_S", 0.3)
    monkeypatch.setattr(ch, "OPEN_S", 0.2)


def tried(monkeypatch, tmp_path, window, **kw):
    mod = load()
    app = Both(window)
    for name in ("focused", "write_in", "enter_in", "inside", "patterns", "expand"):
        setattr(app, name, getattr(window, name))
    wire(app, monkeypatch)
    monkeypatch.setattr(tg, "HANDS", lambda: app)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, **(kw or {"move": True}))
    result = asyncio.run(mod.run(check))
    return mod, result, {s["step"]: s for s in result["steps"]}


def saved(window):
    """Where the check's own event was each time it was stored."""
    real, out = window._store, []

    def store():
        real()
        out.append(window.entries[-1][1:])

    window._store = store
    return out


def when_open(window, **how):
    """``how`` the page of an event that is there already is; the form it is made with stays as it was."""
    real = window.put

    def put(*a, **kw):
        out = real(*a, **kw)
        if window.new["editing"]:
            for name, value in how.items():
                setattr(window, name, value)
            window.was = (list(window.chips), dict(window.new))
        return out

    window.put = put
    return window


@pytest.mark.parametrize("how", [{}, {"unfolds": "instead"}, {"lags": True}, {"unfolds": "instead", "shown_only": "keys help"}])
def test_its_own_event_is_moved_twice_seen_and_deleted(monkeypatch, tmp_path, how):
    window = Page([THEIRS], hwnd=5, guests_of={"Budget": ["real@example.com"]}, **how)
    where = saved(window)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert all(s["state"] == "ok" for s in result["steps"]), [(s["step"], s["state"], s["facts"]) for s in result["steps"] if s["state"] != "ok"]
    assert list(steps)[-7:] == ["app_look", "app_move", "app_move_look", "app_move_day", "app_move_day_look", "app_delete", "app_gone"]
    assert where[1:] == [at(DAY, "20:00", "21:00")[1:], at(DAY + timedelta(days=1), "15:30", "16:15")[1:]], where
    assert window.entries == [THEIRS] and window.new is None and result["left_behind"] == [] and "left_open" not in result
    assert all(not guests for _t, guests in window.sent) and len(window.sent) == 3 and not result["refused"]
    facts = steps["app_move"]["facts"]
    assert steps["app_move"]["acts"]["save"] == 1 and facts["button"] == "save" and facts["others"]["seen"] is False
    assert [f["is"] for f in facts["fields"]] == ["start date", "start time", "end date", "end time"]
    assert facts["fields"][0]["holds"] in ("99/9/9999", "9/9/9999", "9/99/9999", "99/99/9999") and facts["fields"][1]["holds"] == "9:99 aa"
    assert any(r.get("name_reads") == ["day", "time"] for r in facts["page"]["controls"]) and facts["opened"]["controls"]
    assert [f["why"] for f in facts["filled"]][-1] == "", facts["filled"]
    assert [f["by"] for f in facts["filled"]] == (["their own value", "keys"] if "shown_only" in how else ["their own value"])
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and "real@" not in text


def test_an_event_that_teams_made_shorter_keeps_its_length(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, unfolds="instead")
    real, where = window._store, []

    def store():
        editing = window.new["editing"]
        real()
        if not editing:
            window.entries[-1] = (*window.entries[-1][:2], 1140, 1170)
        where.append(window.entries[-1][1:])

    window._store = store
    window._hears = (lambda hears: lambda ref, text: (lambda end: (hears(ref, text), window.new.update(b=end) if ref == "a" else None))(
        window.new["b"]))(window._hears)  # the end does not move with the start: the skill has to put it in
    _mod, result, _steps = tried(monkeypatch, tmp_path, window)
    assert where[1:] == [at(DAY, "20:00", "20:30")[1:], at(DAY + timedelta(days=1), "15:30", "16:15")[1:]], (where, result["steps"])
    assert not result["refused"] and result["left_behind"] == []


def test_a_button_that_opens_nothing_is_written_down_and_nothing_is_saved(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, unfolds="nothing")
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    facts = steps["app_move"]["facts"]
    assert steps["app_move"]["state"] == "failed" and "one button" in facts["skill_said"] and facts["form"] == "shut, not saved"
    assert facts["page"]["controls"] and "opened" in facts and steps["app_move"]["acts"].get("save", 0) == 0
    assert "app_move_day" not in steps and steps["app_gone"]["state"] == "ok" and window.entries == [THEIRS] and result["left_behind"] == []


def test_a_send_is_never_pressed_and_the_question_is_answered_with_no(monkeypatch, tmp_path):
    window = when_open(Page([THEIRS], hwnd=5), button="Send")
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["state"] == "failed" and steps["app_move"]["facts"]["button"] == "send"
    assert result["asked"][0]["answered"] == "no" and len(window.sent) == 1 and window.entries == [THEIRS]  # (its making)


@pytest.mark.parametrize("name", ["Send", "Save"])
def test_nobody_is_told_even_when_the_skill_would(monkeypatch, tmp_path, name):
    """The skill is made to take other people in the event for a yes: the check itself lets no Save and no Send through."""
    window = when_open(Page([THEIRS], hwnd=5), button=name, chips=["old@example.com"])

    async def yes(*_a):
        return True

    monkeypatch.setattr(tm, "_asked", yes)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["state"] == "failed" and result["refused"][mod.MOVE_SAVE] >= 1
    assert len(window.sent) == 1 and not window.sent[0][1]


def test_a_form_that_reads_otherwise_is_not_saved_whatever_the_skill_thinks(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, strays=600)
    monkeypatch.setattr(ch._Window, "_judged", lambda self, read, start, title: (True, ""))
    monkeypatch.setattr(ch._Window, "_holds", lambda self, key, text: True)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["state"] == "failed" and result["refused"][mod.MOVE_SAVE] == 1 and len(window.sent) == 1


def test_a_move_that_is_saved_and_not_kept_is_found_where_it_was_and_deleted(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5)
    real = window._store

    def store():
        if window.new["editing"]:
            window.new = window.selected = None
        else:
            real()

    window._store = store
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["state"] == "failed" and window.entries == [THEIRS] and result["left_behind"] == []


def test_a_form_that_does_not_shut_is_named(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, unfolds="nothing", shuts=False)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["facts"]["form"].startswith("left open") and mod.MOVE_LEFT in result["left_open"]
    assert len(result["left_behind"]) == 1 and THEIRS in window.entries


def test_what_a_move_may_press_and_type():
    mod = load()
    title, day = f"{mod.PREFIX} AB12CD", datetime(2027, 1, 8)
    check = SimpleNamespace(today=day.date() - timedelta(days=14), move_save=False, titles=lambda: [title], move_open={
        "title": title, "old": day.replace(hour=19), "start": day.replace(hour=20), "end": day.replace(hour=21)})

    def item(role, name, rect=(300, 400, 300, 60)):
        return Element(1, role, name, rect=rect, screen_rect=rect)

    for role, name in (("button", "Open"), ("button", "Edit"), ("button", "Close"), ("button", "Discard"), ("button", "Next week"),
                       ("button", "Fri 1/8/2027 7:00 PM - 8:00 PM"), ("cell", "Friday, January 8, 2027"), ("button", "Next month"),
                       ("button", f"{title}, 7:00 PM to 8:00 PM, Friday, January 8, 2027")):
        assert mod.move_press(item(role, name), check) == "", name
    for role, name in (("button", "Send"), ("button", "Send update"), ("button", "Save")):
        assert mod.move_press(item(role, name), check) == mod.MOVE_SAVE, name
    for role, name in (("button", "Delete"), ("button", "Join"), ("button", "Share"), ("button", "Forward"), ("radio", "Series"),
                       ("button", "Budget, 9:00 AM to 10:00 AM, Friday, January 8, 2027"), ("button", f"Delete {title}"),
                       ("button", "Sat 1/9/2027 7:00 PM - 8:00 PM"), ("cell", "Saturday, January 9, 2027"), ("menuitem", "Duplicate")):
        assert mod.move_press(item(role, name), check), name
    assert not mod.move_text(item("combobox", "End time"), "9:00 PM", SimpleNamespace(move_open={**check.move_open, "end": None}))
    check.move_save = True
    assert mod.move_press(item("button", "Save"), check) == "" and mod.move_press(item("button", "Send"), check) == mod.MOVE_SAVE
    for name, text, may in (("Start time", "8:00 PM", True), ("End time", "9:00 PM", True), ("Start date", "1/8/2027", True),
                            ("Start time", "7:00 PM", False), ("End time", "8:00 PM", False), ("Start date", "1/9/2027", False),
                            ("Add title", title, False), ("Add a location", "8:00 PM", False), ("Start time", "", False)):
        assert mod.move_text(item("combobox", name), text, check) is may, (name, text)
    assert not mod.move_text(item("button", "Start time"), "8:00 PM", check)
    assert mod.pattern_of("Fri 1/8/2027") == "aaa 9/9/9999"


def test_no_other_text_reaches_the_form(monkeypatch, tmp_path):
    """The skill is made to put other text in the form, by value and by keys: the check lets none of it through."""
    window, real, tries = Page([THEIRS], hwnd=5, unfolds="instead"), tm.Move.unfold, []

    def unfold(self):
        out = real(self)
        fields = ch._form_fields(out)
        for key, text in (("start time", "7:15 PM"), ("title", "Budget"), ("end time", "11:59 PM")):
            tries.append(self.hands.fill(fields[key], text))
            window.focus = fields[key].ref[1]
            tries.append(self.hands.write_in(fields[key], text, True))
        window.focus = "a"
        tries.append(self.hands.write_in(fields["start time"], "8:00 PM", False))  # not over what is there
        window.focus = ""
        return out

    monkeypatch.setattr(tm.Move, "unfold", unfold)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert len(tries) == 14 and not any(tries) and not window.keys and result["refused"][mod.MOVE_TEXT] == 14
    assert steps["app_move"]["state"] == "ok" and window.entries == [THEIRS]


def test_a_change_is_asked_for_only_by_the_checks_own_title(monkeypatch, tmp_path):
    window, mod = Page([THEIRS], hwnd=5), load()
    monkeypatch.setattr(mod.Check, "move_open", property(
        lambda self: self.__dict__.get("_open", {}), lambda self, v: self.__dict__.update(_open={**v, "title": "Budget"} if v else v)), raising=False)
    monkeypatch.setattr("tests.test_real_check_teams_move.load", lambda: mod)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_move"]["state"] == "failed" and not result["refused"] and window.entries == [THEIRS]


def test_the_flag_goes_only_where_it_belongs(capsys):
    mod = load()
    for args in (["--move"], ["--move", "--only", "web"], ["--move", "--only", "app", "--probe"], ["--move", "--only", "app", "--guest"],
                 ["--move", "--only", "app", "--watch"]):
        with pytest.raises(SystemExit):
            mod.main(args)
    capsys.readouterr()
    assert mod.main(["--only", "app", "--move"]) == 0 and "moves the event it made itself" in capsys.readouterr().out
    with pytest.raises(ValueError):
        mod.Check(None, ("app",), move=True, guest=True)


def test_nothing_of_a_move_is_let_through_in_another_run(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, guest=True)
    assert "app_move" not in steps and "move" not in result and json.dumps(result).count("open when") == 0
