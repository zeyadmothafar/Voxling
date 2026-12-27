"""``--move`` of the real-app check for Teams (``scripts/real_checks/teams_calendar.py``), on the tests' Teams: the check's own
event is moved by the skill, saved, looked up and deleted, and nothing else can be pressed, typed in or saved meanwhile.

Stand-ins only: the user's own Teams is touched by a run with ``--real``, by hand.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.teams_guest_page import OTHER_QUESTION, REAL_QUESTION, GuestWindow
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


def tried(monkeypatch, tmp_path, window, *, ways=("enter+escape",), more=(), days=("tab",), **kw):
    """The check on ``window``. ``ways``, ``days``: the ones its step before the moves tries; None: all of them, as it is run."""
    mod = load()
    if ways is not None:
        mod.TIME_WAYS, mod.MORE_WAYS, mod.DAY_TRIES = ways, more, days
    app = Both(window)
    for name in ("focused", "write_in", "enter_in", "inside", "patterns", "expand", "escape_in", "tab_in", "select", "dialogs"):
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
    assert list(steps)[-8:] == ["app_look", "app_time_ways", "app_move", "app_move_look", "app_move_day", "app_move_day_look", "app_delete", "app_gone"]
    assert where[1:] == [at(DAY, "20:00", "21:00")[1:], at(DAY + timedelta(days=1), "15:30", "16:15")[1:]], where
    assert window.entries == [THEIRS] and window.new is None and result["left_behind"] == [] and "left_open" not in result
    assert all(not guests for _t, guests in window.sent) and len(window.sent) == 3 and not result["refused"]
    facts = steps["app_move"]["facts"]
    assert steps["app_move"]["acts"]["save"] == 1 and facts["button"] == "save" and facts["others"]["seen"] is False
    assert [f["is"] for f in facts["fields"]] == (["start date", "start time", "end time"] if how.get("unfolds", "dialog") == "dialog" else
                                                  ["start date", "start time", "end date", "end time"])
    assert facts["fields"][0]["holds"] in ("99/9/9999", "9/9/9999", "9/99/9999", "99/99/9999") and facts["fields"][1]["holds"] == "9:99 aa"
    assert any(r.get("name_reads") == ["day", "time"] for r in facts["page"]["controls"]) and facts["opened"]["controls"]
    assert [f["why"] for f in facts["filled"]][-1] == "", facts["filled"]
    assert [f["by"] for f in facts["filled"]] == (["their own value"] if how == {"unfolds": "instead"} else ["their own value", "keys"] if "shown_only" in how else ["keys"])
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
    facts = steps["app_time_ways"]["facts"]
    assert steps["app_time_ways"]["state"] == "failed" and "one button" in facts["why"] and facts["form"] == "shut, not saved"
    assert "app_move" not in steps and steps["app_gone"]["state"] == "ok" and window.entries == [THEIRS] and result["left_behind"] == []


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
    window = Page([THEIRS], hwnd=5, unfolds="instead")
    real = ch._Window.filled

    def filled(self, *a):  # (the step before the moves does not go through this)
        window.strays = 600
        return real(self, *a)

    monkeypatch.setattr(ch._Window, "filled", filled)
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
    assert steps["app_time_ways"]["facts"]["form"].startswith("left open") and mod.MOVE_LEFT in result["left_open"]
    assert "app_move" not in steps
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
    assert len(tries) == 21 and not any(tries) and not window.keys and result["refused"][mod.MOVE_TEXT] == 21
    assert steps["app_move"]["state"] == "ok" and window.entries == [THEIRS]


def test_a_change_is_asked_for_only_by_the_checks_own_title(monkeypatch, tmp_path):
    window, mod = Page([THEIRS], hwnd=5), load()
    monkeypatch.setattr(mod.Check, "move_open", property(
        lambda self: self.__dict__.get("_open", {}), lambda self, v: self.__dict__.update(_open={**v, "title": "Budget"} if v else v)), raising=False)
    monkeypatch.setattr("tests.test_real_check_teams_move.load", lambda: mod)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_time_ways"]["state"] == "failed" and steps["app_time_ways"]["facts"]["form"] == "not opened"
    assert result["refused"] == {mod.MOVE_PRESS: 1} and "app_move" not in steps and window.entries == [THEIRS]


# =========================================================================== a dialog that is open before anything was done

LEFT = "Voxling test B4D42F"


def open_already(title=LEFT, asks=False, **how):
    """What the run of 25 Dec 2026, 23:55 left: the event on the calendar, its form with another time, and the box with the times
    over it (``asks``: the question about the changes). The window's own title bar has a Close too."""
    mine = at(DAY, "19:00", "20:00", title) if title != "Budget" else THEIRS
    window = Page([THEIRS, mine] if mine is not THEIRS else [THEIRS], hwnd=5, dmy=True, **how)
    window.put(mine[0], *mine[1:], editing=mine)
    window.new.update(a=window.new["a"] + 60, b=window.new["b"] + 60)
    window.unfolded, window.throwing = not asks, asks
    form, press = window._form, window.press

    def rows():
        here = window.new is not None and window.new["title"] == title
        return form() + ([("button", "Close", "", (1200, 0, 40, 30), "caption")] if here else [])

    def pressed(item):
        assert item.ref[1] != "caption", "the window's own Close"
        return press(item)

    window._form, window.press = rows, pressed
    return window, mine


# =========================================================================== what makes that box keep a time


def rows_of(steps):
    return {(r["way"], r["what"]): r for r in steps["app_time_ways"]["facts"]["ways"]}


@pytest.mark.parametrize("keeps", ["enter", "tab", "list", "title", "away", "button"])
def test_each_way_is_tried_on_its_own_event_and_the_one_that_keeps_a_time_moves_it(monkeypatch, tmp_path, keeps):
    window = Page([THEIRS], hwnd=5, dmy=True, keeps=(keeps,), keeps_day=("list",))
    where = saved(window)
    mod, result, steps = tried(monkeypatch, tmp_path, window, ways=None)
    facts, rows = steps["app_time_ways"]["facts"], rows_of(steps)
    want = next(w for w in (*mod.TIME_WAYS, *mod.MORE_WAYS) if keeps in w)
    assert facts["keeps"] == [want] and [w for w, what in rows if what == "a half hour"] == [
        *mod.TIME_WAYS, *mod.MORE_WAYS[:mod.MORE_WAYS.index(want) + 1 if want in mod.MORE_WAYS else 0]], facts
    assert all((r["kept"], r["start"]) == ((True, "new") if w == want else (False, "old")) and r["shut"] and r["title"] is True and
               r["length_kept"] for (w, what), r in rows.items() if what != "the next day"), rows
    days = [(r["way"], r["kept"], r["day"], r["month_shut"]) for (_w, what), r in rows.items() if what == "the next day"]
    assert days == [("tab+escape", False, 0, ""), ("list+escape", True, 1, ""), ("enter+escape", False, 0, "escape")], days
    assert facts["keeps_days"] == ["list"] and facts.get("keeps_odd_times", None) is (None if keeps == "list" else True)
    assert facts["form"] == "shut, not saved" and steps["app_time_ways"]["acts"].get("save", 0) == 0 and facts["question"]["controls"]
    assert ch.WAYS == ("enter+escape", "tab+escape", "list+escape") and ch.DAY_WAYS == ("tab", "list", "enter")  # as the skill has it, again
    listed = rows["list+escape", "a half hour"]["list"]
    assert listed["entries"] == 48 and listed["roles"] == {"row": 48} and listed["minutes_between"] == [30]
    assert where[1:] == [at(DAY, "20:00", "21:00")[1:], at(DAY + timedelta(days=1), "15:30", "16:00" if keeps == "list" else "16:15")[1:]], where
    assert not result["refused"] and window.entries == [THEIRS] and not result.get("left_open") and result["left_behind"] == []


@pytest.mark.parametrize("hides", ["at once", "late", "never"])
@pytest.mark.parametrize("keeps", [(), ("list",)])
def test_every_way_is_tried_whenever_the_box_hides_the_form(monkeypatch, tmp_path, hides, keeps):
    """The three real runs: Escape throws the time away, and the form's title could be read beside the box's fields, for a moment or not at
    all. The third one ended here with no way tried, and Escape said to keep a time."""
    window = Page([THEIRS], hwnd=5, dmy=True, keeps=keeps, hides=hides)
    mod, result, steps = tried(monkeypatch, tmp_path, window, ways=None)
    facts = steps["app_time_ways"]["facts"]
    tries = [r["way"] for r in facts["ways"] if r["what"] == "a half hour"]
    assert tries == [*mod.TIME_WAYS, *(() if keeps else mod.MORE_WAYS)] and facts["box"]["over_the_form"] is True, facts
    assert facts["keeps"] == [r["way"] for r in facts["ways"] if r["kept"] and r["what"] == "a half hour"] == (["list+escape"] if keeps else [])
    assert facts["keeps_days"] == ["tab", "list"] and all(r["shut"] for r in facts["ways"])
    assert all(r["start"] == ("new" if r["kept"] else "old") for r in facts["ways"] if r["what"] != "the next day"), facts["ways"]
    assert ("app_move" in steps) is bool(keeps) and (not keeps or steps["app_move"]["state"] == steps["app_move_day"]["state"] == "ok")
    assert not result["refused"] and window.entries == [THEIRS] and result["left_behind"] == [] and "left_open" not in result


def test_a_time_that_only_the_open_box_shows_is_not_kept(monkeypatch, tmp_path):
    _mod, _result, steps = tried(monkeypatch, tmp_path, Page([THEIRS], hwnd=5, sticks=True, hides="never"))
    facts = steps["app_time_ways"]["facts"]
    assert facts["ways"][0]["shut"] is False and facts["keeps"] == [] and "app_move" not in steps, facts


def test_no_way_is_said_to_keep_a_time_when_none_was_tried(monkeypatch, tmp_path):
    _mod, _result, steps = tried(monkeypatch, tmp_path, Page([THEIRS], hwnd=5, unfolds="instead"), ways=None)
    facts = steps["app_time_ways"]["facts"]
    assert facts["ways"] == [] and facts["keeps"] == [] and "no way was tried" in facts["why"] and steps["app_move"]["state"] == "ok"


def test_when_no_way_keeps_a_time_more_are_tried_and_the_event_stays_where_it_was(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, dmy=True, keeps=())
    where = saved(window)
    mod, result, steps = tried(monkeypatch, tmp_path, window, ways=None)
    assert [w for w, what in rows_of(steps) if what == "a half hour"] == [*mod.TIME_WAYS, *mod.MORE_WAYS] and steps["app_time_ways"]["state"] == "failed"
    assert "app_move" not in steps and len(where) == 1 and steps["app_gone"]["state"] == "ok" and window.entries == [THEIRS]
    assert not result["refused"] and result["left_behind"] == []


def test_no_way_for_the_day_moves_the_time_alone(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, dmy=True, keeps_day=())
    where = saved(window)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, ways=None)
    assert steps["app_time_ways"]["facts"]["keeps_days"] == [] and steps["app_move"]["state"] == "ok" and "app_move_day" not in steps
    assert where[1:] == [at(DAY, "20:00", "21:00")[1:]] and window.entries == [THEIRS] and result["left_behind"] == []


def left_by_the_step(monkeypatch, window, then=lambda window: None):
    """The step before the moves leaves its form as it is, with the small month and the box open (the fourth real run)."""
    real = tm.Move.leave

    def leave(self):
        if not type(self).__name__ == "Trying":
            return real(self)
        window.unfolded, window.month, window.focus = True, DAY.replace(day=1), DAY
        then(window)
        window.kept = dict(window.new)
        return "its form is still open"

    monkeypatch.setattr(tm.Move, "leave", leave)


def test_what_a_step_leaves_open_is_shut_before_the_event_is_deleted(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, dmy=True)
    left_by_the_step(monkeypatch, window)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_time_ways"]["facts"]["form"].startswith("left open") and steps["app_shut"]["state"] == "ok", steps["app_shut"]
    assert steps["app_shut"]["facts"]["did"][:2] == ["escape", "close"] and steps["app_shut"]["facts"]["month_shut"] == "escape"
    assert steps["app_move"]["state"] == "ok" and "left_open" not in result and result["left_behind"] == [] and window.entries == [THEIRS]
    assert not result["refused"]


def test_the_form_of_another_event_is_not_shut_by_that_step(monkeypatch, tmp_path):
    """An earlier run's title is no more this run's than one of the user's."""
    window = Page([THEIRS], hwnd=5, dmy=True)
    left_by_the_step(monkeypatch, window, lambda w: w.new.update(title=LEFT))
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_shut"]["state"] == "blocked" and "close" not in window.done and window.new["title"] == LEFT
    assert result["left_open"] == [mod.MOVE_LEFT] and "app_move" not in steps


def test_a_list_of_something_else_is_written_down(monkeypatch, tmp_path):
    monkeypatch.setattr(ch, "time_entry", lambda item: "")
    _mod, result, steps = tried(monkeypatch, tmp_path, Page([THEIRS], hwnd=5), ways=("list+escape", "enter+escape"))
    facts = steps["app_time_ways"]["facts"]
    assert "opened no list" in facts["ways"][0]["why"] and facts["list_showing"]["controls"][0]["role"] == "row"
    assert facts["keeps"] == ["enter+escape"] and not result["refused"]


def test_what_was_written_down_is_told_when_the_clock_ends_the_step(monkeypatch, tmp_path):
    mod, fold, leave = load(), ch._Window.fold, tm.Move.leave
    mod.LIMITS["time_ways"] = 8.0
    step_over, thread_done = threading.Event(), threading.Event()
    real_step = mod.Check.step

    def held(self, way="+escape"):
        out = fold(self, way)
        step_over.wait(60)  # the step cannot end by itself: only its clock ends it
        return out

    def leaving(self):
        try:
            return leave(self)
        finally:
            if type(self).__name__ == "Trying":
                thread_done.set()  # by now the late thread has written its own reason, "it was stopped"

    async def step(self, name, *args, **kw):
        out = await real_step(self, name, *args, **kw)
        if name.endswith("_time_ways"):
            step_over.set()  # the worst order: the thread is through before the step's facts are put together
            await asyncio.to_thread(thread_done.wait, 30)
        return out

    monkeypatch.setattr(ch._Window, "fold", held)
    monkeypatch.setattr(tm.Move, "leave", leaving)
    monkeypatch.setattr(mod.Check, "step", step)
    monkeypatch.setattr("tests.test_real_check_teams_move.load", lambda: mod)
    window = Page([THEIRS], hwnd=5)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    step = steps["app_time_ways"]
    assert thread_done.is_set() and step["state"] == "stopped" and step["facts"]["why"].startswith("took longer"), step["facts"]
    assert steps["app_shut"]["state"] == "ok" and "left_open" not in result and result["left_behind"] == []
    assert "app_move" not in steps and step["acts"].get("save", 0) == 0 and step["facts"]["ways"][0]["way"] == "enter+escape"


def test_enter_and_tab_go_only_to_a_time_that_is_this_moves(monkeypatch):
    from collections import Counter

    mod, sent = load(), []
    check = SimpleNamespace(step_open="s", refused=Counter(), move_open={}, left_form={}, tabs_before={}, acts={}, spent={}, guest_open="")
    inner = SimpleNamespace(enter_in=lambda i: sent.append("enter") or True, tab_in=lambda i: sent.append("tab") or True, value=lambda i: i.value)
    guard = mod.Guard(check, inner)

    def field(name, value, role="combobox"):
        return SimpleNamespace(role=role, name=name, value=value, secure=False)

    token = mod.STEP.set("s")
    try:
        assert not guard.tab_in(field("Start time", "8:00 PM")) and not guard.enter_in(field("Start time", "8:00 PM"))  # no move is on
        check.move_open = {"title": "t", "old": datetime(2027, 1, 8, 19), "start": datetime(2027, 1, 8, 20), "end": None}
        for bad in (field("Start time", "7:00 PM"), field("End time", "8:00 PM"), field("Add title", "8:00 PM"), field("Start time", ""),
                    field("Enter name or email", "sam@example.com"), field("Start time", "8:00 PM", "button")):
            assert not guard.enter_in(bad) and not guard.tab_in(bad), bad
        assert not sent and guard.enter_in(field("Start time", "8:00 PM")) and guard.tab_in(field("Start time", "8:00 PM"))
        assert sent == ["enter", "tab"] and check.acts == {"enter": 1, "tab": 1}
    finally:
        mod.STEP.reset(token)


def test_what_of_that_box_may_be_pressed():
    mod, day = load(), datetime(2027, 1, 8)
    check = SimpleNamespace(today=day.date(), move_save=False, titles=lambda: ["t"], move_open={
        "title": "Voxling test AB", "old": day.replace(hour=19), "start": day.replace(hour=20), "end": None})

    def why(role, name):
        return mod.move_press(Element(1, role, name, rect=(300, 400, 300, 60), screen_rect=(300, 400, 300, 60)), check)

    for role, name in (("combobox", "Start time"), ("button", "Start time"), ("button", "End time"), ("button", "Start date"),
                       ("row", "8:00 PM"), ("menuitem", "8:00 PM (1 hr)")):
        assert why(role, name) == "", name
    for role, name in (("row", "7:30 PM"), ("row", "8:30 PM"), ("checkbox", "All day"), ("button", "Make recurring"), ("button", "Time zones"),
                       ("radio", "Friday 8:00 PM - 9:00 PM 1 hour"), ("button", "3 available"), ("row", "Budget 8:00 PM")):
        assert why(role, name), name


def test_the_form_an_earlier_run_left_is_shut_and_its_event_stays(monkeypatch, tmp_path):
    window, mine = open_already()
    _mod, result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert list(steps)[:5] == ["app_start", "app_controls", "app_dialog", "app_controls_again", "app_calendar"]
    assert steps["app_dialog"]["facts"]["did"] == ["escape", "close", "discard"] and steps["app_dialog"]["state"] == "ok"
    assert all(s["state"] == "ok" for n, s in steps.items() if n != "app_controls"), {n: s["state"] for n, s in steps.items()}
    assert window.entries == [THEIRS, mine] and result["left_behind"] == [] and not result["refused"]
    names = [c["name"] for c in steps["app_dialog"]["facts"]["found"]["controls"]]
    assert "start time" in names and "Budget" not in (tmp_path / "result.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("shuts", ["escape", "field", "button"])
def test_a_small_month_over_the_box_an_earlier_run_left_is_shut_first(monkeypatch, tmp_path, shuts):
    window, mine = open_already(month_shuts=(shuts,))
    window.month, window.focus = DAY.replace(day=1), DAY
    _mod, result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["state"] == "ok" and steps["app_dialog"]["facts"]["month_shut"] == shuts, steps["app_dialog"]["facts"]
    assert steps["app_gone"]["state"] == "ok" and window.entries == [THEIRS, mine] and not result["refused"]


@pytest.mark.parametrize("asks_by", [REAL_QUESTION, OTHER_QUESTION])
@pytest.mark.parametrize("how", [{"move": True}, {"move": True, "shut_left": True}])
def test_the_question_about_the_checks_own_form_is_answered_with_discard(monkeypatch, tmp_path, asks_by, how):
    window, mine = open_already(asks=True, asks_by=asks_by)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, **how)
    assert not result["refused"] and steps["app_move"]["state"] == "ok"
    assert steps["app_dialog"]["facts"]["did"] == ["keep editing", "close", "discard"] and steps["app_gone"]["state"] == "ok"
    assert window.entries == [THEIRS, mine] and result["left_behind"] == []


@pytest.mark.parametrize("asks, did", [(True, ["keep editing"]), (False, ["escape"])])
def test_a_form_of_the_users_is_left_open_with_what_is_in_it(monkeypatch, tmp_path, asks, did):
    window, _mine = open_already("Budget", asks=asks)
    was = dict(window.new)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["facts"]["did"] == did and steps["app_dialog"]["state"] == "blocked" and list(steps)[-1] == "app_dialog"
    assert window.new == was and window.entries == [THEIRS] and not window.sent and result["left_behind"] == []


def test_the_box_with_the_times_is_left_alone_without_the_flag(monkeypatch, tmp_path):
    window, mine = open_already()
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_dialog"]["state"] == "blocked" and "--shut-left-form" in steps["app_dialog"]["facts"]["why"]
    assert not window.done and window.covered() and list(steps)[-1] == "app_dialog" and "app" in result["blocked"]


def test_a_dialog_nobody_knows_is_left_alone(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5)
    window.dialogs = lambda hwnd=0, page_only=False: [(10, 10, 300, 200)]
    _mod, _result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["state"] == "blocked" and "does not know" in steps["app_dialog"]["facts"]["why"]
    assert not window.pressed and not window.done and list(steps)[-1] == "app_dialog"


@pytest.mark.parametrize("slides", [1, 3, 8, 30])
def test_the_question_is_answered_while_it_still_moves_to_its_place(monkeypatch, tmp_path, slides):
    """The sixth real run: Cancel, the title, Close, and then the check's own guard refused the OK, whose place had changed since it was read."""
    window, mine = open_already(asks=True, slides=slides)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["facts"]["did"] == ["keep editing", "close", "discard"] and steps["app_dialog"]["state"] == "ok", steps["app_dialog"]
    assert not result["refused"] and steps["app_move"]["state"] == "ok" and window.entries == [THEIRS, mine] and result["left_behind"] == []


@pytest.mark.parametrize("which", ["keep", "discard"])
def test_a_question_that_goes_a_moment_after_its_answer(monkeypatch, tmp_path, which):
    """Something on the page changes first; the question, or the form behind it, is still read for a moment."""
    import threading

    window, mine = open_already(asks=True)
    press, form, went = window.press, window._form, []

    def slowly(item):
        if item.ref[1] != which or went:
            return press(item)
        went.append(item.name)
        threading.Timer(0.4, lambda: press(item)).start()
        return True

    window.press = slowly
    window._form = lambda: form() + ([("text", "Working on it", "", (10, 900, 100, 20), "busy")] if went and window.throwing else [])
    _mod, result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["state"] == "ok" and steps["app_dialog"]["facts"]["did"] == ["keep editing", "close", "discard"], steps["app_dialog"]["facts"]
    assert steps["app_move"]["state"] == "ok" and window.entries == [THEIRS, mine] and not result["refused"]


def test_an_ok_beside_other_words_is_left_alone(monkeypatch, tmp_path):
    window, _mine = open_already(asks=True, asks_by=("Cancel this event?", "OK", "Cancel"))
    _mod, _result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    assert steps["app_dialog"]["state"] == "blocked" and steps["app_dialog"]["facts"]["did"] == [] and not window.done


def test_the_guard_presses_an_ok_only_for_that_question(monkeypatch):
    """Whatever asks for it: the check reads the question itself, and whose form it is over has to be known."""
    from collections import Counter

    mod, pressed = load(), []
    window = Page([THEIRS], hwnd=5, dmy=True)
    window.put("Voxling test AB12CD", DAY, 1140, 1200, editing=at(DAY, "19:00", "20:00", "Voxling test AB12CD"))
    window.throwing = True
    inner = SimpleNamespace(page=window.page, dialogs=window.dialogs, press=lambda i: pressed.append(i.name) or True)
    check = SimpleNamespace(step_open="s", refused=Counter(), move_open={}, left_form={"on": True, "hwnd": 5}, tabs_before={}, acts={}, spent={},
                            today=TODAY, probe=False, trail=[], move_save=False, guest_open="", titles=lambda: [])
    guard = mod.Guard(check, inner)
    monkeypatch.setattr(guard, "_trail", lambda *_a: None)
    token = mod.STEP.set("s")
    try:
        monkeypatch.setattr(mod, "QUESTION_S", 0.05)
        ok = next(i for i in guard.page(5).items if i.name == "OK")
        assert not guard.press(ok)  # it is not known whose form it is
        check.left_form["own"] = True
        assert guard.press(ok) and pressed == ["OK"]
        window.asks_by = ("Send it?", "OK", "Cancel")
        assert not guard.press(ok)
        assert "no such question" in check.ok_refused
        window.asks_by = REAL_QUESTION
        elsewhere = next(i for i in guard.page(6).items if i.name == "OK")  # of another window
        assert not guard.press(elsewhere)
        window.dialogs = inner.dialogs = lambda *_a: []
        assert not guard.press(ok)
        check.left_form, check.move_open = {}, {"title": "Voxling test AB12CD", "old": datetime(2027, 1, 7, 19), "start": datetime(2027, 1, 7, 20), "hwnd": 5}
        assert not guard.press(ok)
        inner.dialogs = lambda *_a: [(1, 1, 2, 2)]
        assert guard.press(ok) and pressed == ["OK", "OK"]
    finally:
        mod.STEP.reset(token)


def test_a_box_that_does_not_shut_ends_the_run(monkeypatch, tmp_path):
    window, mine = open_already(sticks=True)
    _mod, _result, steps = tried(monkeypatch, tmp_path, window, move=True, shut_left=True)
    facts = steps["app_dialog"]["facts"]
    assert steps["app_dialog"]["state"] == "failed" and facts["left_showing"]["controls"] and window.entries == [THEIRS, mine]
    assert "close" not in window.done and list(steps)[-1] == "app_dialog"


def test_what_that_step_may_press():
    mod = load()

    def why(name, role="button", **left):
        return mod.left_press(SimpleNamespace(role=role, name=name), SimpleNamespace(left_form={"on": True, **left}))

    assert not why("Keep editing", asks=True) and not why("Close", own=True) and not why("Discard", own=True)
    for name in ("Discard", "Close", "Save", "Send", "Delete", "Cancel event"):
        assert why(name, asks=True), name
    for name in ("Save", "Send", "Delete", "Back", "Cancel", "Keep editing"):
        assert why(name, own=True), name
    assert why("Keep editing") and why("Discard", role="link", own=True)
    assert not why("Start date", times=True) and not why("Start date", role="combobox", times=True)
    assert why("Start date") and why("Start date", own=True) and why("Start time", times=True) and why("Close", times=True)


def test_escape_goes_to_the_fields_of_that_box_only(monkeypatch, tmp_path):
    window, tries = Page([THEIRS], hwnd=5, dmy=True), []
    fold = tm.Move.fold

    def tries_more(self, way="+escape"):
        for i in self.hands.fields(self.hwnd):
            if i.name in ("Add title", "Calendar") or i.role == "button":
                tries.append(self.hands.escape_in(i))
        return fold(self, way)

    monkeypatch.setattr(tm.Move, "fold", tries_more)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert tries and not any(tries) and result["refused"][mod.LEFT_KEYS] == len(tries) and steps["app_move_day"]["state"] == "ok"


def test_no_escape_outside_a_move_and_that_step():
    from collections import Counter

    mod, sent = load(), []
    check = SimpleNamespace(step_open="s", refused=Counter(), move_open={}, left_form={}, tabs_before={}, acts={}, spent={}, today=TODAY)
    guard = mod.Guard(check, SimpleNamespace(escape_in=lambda item: sent.append(item) or True))
    field = SimpleNamespace(role="combobox", name="Start time", value="7:00 PM")
    token = mod.STEP.set("s")
    try:
        assert not guard.escape_in(field) and not sent
        check.left_form = {"own": True}
        assert not guard.escape_in(field) and not sent
        check.left_form = {"times": True}
        assert guard.escape_in(field) and len(sent) == 1
        assert guard.escape_in(SimpleNamespace(role="button", name="9, January, 2027")) and len(sent) == 2  # a day of the small month
        for name in ("Close", "Send", "Budget, 9:00 AM to 10:00 AM, Friday, January 8, 2027"):
            assert not guard.escape_in(SimpleNamespace(role="button", name=name)) and len(sent) == 2, name
    finally:
        mod.STEP.reset(token)


def test_the_box_that_was_shut_is_written_down(monkeypatch, tmp_path):
    _mod, _result, steps = tried(monkeypatch, tmp_path, Page([THEIRS], hwnd=5, dmy=True))
    (shut,) = steps["app_move_day"]["facts"]["shut"]
    assert shut["shut"] is True and shut["escapes"] == 1 and shut["button"] == "aaa 9/9/9999 9:99 aa - 9:99 aa"
    assert shut["reads"] == {"title": True, "start": True, "days": [1], "day": True}


def test_a_form_that_stays_open_is_said_so_with_what_stands_there(monkeypatch, tmp_path):
    _mod, result, steps = tried(monkeypatch, tmp_path, Page([THEIRS], hwnd=5, sticks=True))
    facts = steps["app_time_ways"]["facts"]
    assert "app_move" not in steps and facts["form"] == "left open, not saved" and facts["left_showing"]["controls"] and result["left_open"] and result["left_behind"]


def test_the_flag_goes_only_where_it_belongs(capsys):
    mod = load()
    for args in (["--move"], ["--move", "--only", "web"], ["--move", "--only", "app", "--probe"], ["--move", "--only", "app", "--guest"],
                 ["--move", "--only", "app", "--watch"], ["--shut-left-form"], ["--shut-left-form", "--only", "app", "--probe"]):
        with pytest.raises(SystemExit):
            mod.main(args)
    capsys.readouterr()
    assert mod.main(["--only", "app", "--move"]) == 0 and "it moves that event twice" in capsys.readouterr().out
    with pytest.raises(ValueError):
        mod.Check(None, ("app",), move=True, guest=True)


def test_nothing_of_a_move_is_let_through_in_another_run(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, guest=True)
    assert "app_move" not in steps and "move" not in result and json.dumps(result).count("open when") == 0
