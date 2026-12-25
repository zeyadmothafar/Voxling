"""``--guest`` and ``--probe-event`` of the real-app check for Teams (``scripts/real_checks/teams_calendar.py``), on the
tests' Teams: a made-up guest is tried in the form of the check's own event, and nothing is ever saved or sent with it.

Stand-ins only, as in ``test_real_check_teams_calendar``: the user's own Teams is touched by a run with ``--real``, by hand.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.teams_guest_page import GuestWindow
from tests.test_calendar_check import at
from tests.test_real_check_teams_calendar import DAY, THEIRS, TODAY, Both, fast, load, states, wire  # noqa: F401
from tests.test_teams_calendar import Window
from voxling.skills import teams_guests as tg


class Page(GuestWindow, Window):
    """The check's window, whose events have guests."""


@pytest.fixture(autouse=True, params=["as the real page", "with fields"])
def shape(request, monkeypatch):
    monkeypatch.setattr(GuestWindow, "MADE", request.param == "as the real page")
    return request.param


@pytest.fixture(autouse=True)
def quick_guests(monkeypatch):
    monkeypatch.setattr(tg, "PICK_S", 0.05)
    monkeypatch.setattr(tg, "GUEST_S", 0.4)


def tried(monkeypatch, tmp_path, window, **kw):
    mod = load()
    app = Both(window)
    for name in ("focused", "write_in", "enter_in", "inside", "patterns"):
        setattr(app, name, getattr(window, name))
    wire(app, monkeypatch)
    monkeypatch.setattr(tg, "HANDS", lambda: app)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, **(kw or {"guest": True}))
    result = asyncio.run(mod.run(check))
    return mod, result, {s["step"]: s for s in result["steps"]}


@pytest.mark.parametrize("how", [{}, {"lists": False}, {"deaf": True}, {"asks": False}])
def test_a_made_up_guest_is_tried_and_taken_out_and_nothing_is_saved_with_it(monkeypatch, tmp_path, how, shape):
    window = Page([THEIRS], hwnd=5, guests_of={"Budget": ["real@example.com"]}, **how)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert all(s["state"] == "ok" for s in result["steps"]), [(s["step"], s["state"], s["facts"]) for s in result["steps"] if s["state"] != "ok"]
    order = list(steps)
    assert order.index("app_look") < order.index("app_guest") < order.index("app_delete") < order.index("app_gone")
    facts = steps["app_guest"]["facts"]
    assert facts["added"] is True and facts["taken_out"] is True and facts["form"] == "shut, not saved"
    assert any("<guest>" in c["name"] for c in facts["shows"]["controls"]) 
    assert facts["button_with_a_guest"] == ("send" if shape == "as the real page" else "send update")
    if shape == "as the real page":
        assert facts["attendees_field"] == "a group" and facts["button"] == "none"  # no Send before the change
        assert len(facts["sends_with_a_guest"]["send_like"]) == 2 and not facts["sends_with_a_guest"]["save_like"]
        box = facts["box"]
        assert [r["name"] for r in box["found"]] == ["invite required attendees"] * 2 and box["found"][0]["takes"] is True
        assert ("text", "<guest>") in [(r["role"], r["name"]) for r in box["typed"]]
        assert ("group", "<guest>") in [(r["role"], r["name"]) for r in box["after"]]
        assert "<guest>" not in [r["name"] for r in box["taken out"]]
    else:
        assert facts["attendees_field"] == "a field"
        assert any(c["role"] == "combobox" and c["name"] == "add required attendees" for c in facts["page"]["controls"])
    # One Send at most, of the check's own new event, and it had no guest.
    assert all(not guests for _title, guests in window.sent) and len(window.sent) == 1
    assert window.entries == [THEIRS] and window.new is None and not window.chips and "left_open" not in result
    assert result["left_behind"] == [] and steps["app_guest"]["acts"].get("save", 0) == 0
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and "real@" not in text and "voxling-test-" not in json.dumps(result["steps"])


def test_no_save_and_no_send_gets_through_while_a_guest_is_tried(monkeypatch, tmp_path, shape):
    """Whatever the skill would press: here it is made to press the form's Send in the middle of that step."""
    window = Page([THEIRS], hwnd=5)
    real = tg.Event.take_out

    def presses_send(self, address):
        for item in self.hands.page(self.hwnd).items:
            if item.role == "button" and item.name in ("Send", "Send update", "Save"):
                assert self.hands.press(item) is False
        entry = self.box()
        assert self.hands.write_in(entry, "someone@example.com", True) is False and self.hands.enter(5) is False
        assert self.hands.fill(entry, "someone@example.com") is None and window.text == ""
        title = next(e for e in self.hands.fields(5) if "title" in e.name.casefold())
        assert self.hands.write_in(title, "", True) is False and self.hands.write_in(title, address, True) is False
        return real(self, address)

    monkeypatch.setattr(tg.Event, "take_out", presses_send)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_guest"]["state"] == "ok" and all(not guests for _t, guests in window.sent)
    assert result["refused"][mod.GUEST_SAVE] == (2 if shape == "as the real page" else 1) and result["refused"][mod.GUEST_KEYS] == 4 and result["refused"][mod.NOT_FORM] == 1


def test_a_form_that_does_not_shut_is_named_and_the_guest_is_out(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, shuts=False)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_guest"]["facts"]["form"].startswith("left open") and mod.GUEST_LEFT in result["left_open"]
    assert not window.chips and all(not guests for _t, guests in window.sent)
    assert len(result["left_behind"]) == 1 and THEIRS in window.entries  # its own event could not be deleted: named


def test_a_form_without_the_field_is_listed_and_shut(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, field=False)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    facts = steps["app_guest"]["facts"]
    assert steps["app_guest"]["state"] == "failed" and facts["attendees_field"] == "none" and facts["page"]["controls"]
    assert facts["form"] == "shut, not saved" and window.entries == [THEIRS] and result["left_behind"] == []


def test_a_form_whose_time_can_not_be_read_is_listed_and_the_guest_is_tried_by_the_runs_code(monkeypatch, tmp_path):
    """25 Dec 2026, the first run on the real Teams: the form's day and time could not be read, the step stopped before
    anything was listed, and nobody knew why."""
    window = Page([THEIRS], hwnd=5, when_after=1e9)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    facts = steps["app_guest"]["facts"]
    assert steps["app_guest"]["state"] == "failed" and "start time could not be read" in facts["skill_said"]
    assert "this run's code" in facts["proof"] and facts["added"] is True and facts["taken_out"] is True
    rows = facts["page"]["controls"]
    assert [r["is"] for r in rows if "is" in r] == ["title"] and facts["census"]["controls"]["form"]["starts"] == 0
    assert [p["for"] for p in facts["opened"]] == ["the event", "Edit"] and facts["opened"][0]["pressed"] == "own event"
    assert facts["opened"][-1]["new"] > 5 and len(facts["opened"]) == 2  # what it led to, not what was left once it was shut
    assert "title (field)" in facts["opened"][-1]["first"] and not any("start" in k for k in facts["opened"][-1]["first"])
    assert facts["form"] == "shut, not saved" and window.entries == [THEIRS] and result["left_behind"] == []
    assert all(not guests for _t, guests in window.sent) and steps["app_guest"]["acts"].get("save", 0) == 0
    text = json.dumps(result["steps"])
    assert "Budget" not in text and "voxling-test-" not in text


def test_a_form_that_shows_another_time_gets_nothing_typed_and_is_listed(monkeypatch, tmp_path):
    """The run's code is no proof against what the form itself says."""
    window = Page([THEIRS], hwnd=5)
    put = window.put

    def other(*a, **kw):
        out = put(*a, **kw)
        window.new["a"], window.new["b"] = 600, 660
        return out

    window.put = other
    monkeypatch.setattr(tg.Event, "add_guest", lambda self, address: pytest.fail("a guest in a form that is not proven"))
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    facts = steps["app_guest"]["facts"]
    assert steps["app_guest"]["state"] == "failed" and "proof" not in facts and facts["added"] is False
    assert any(r.get("is") == "start time" and "time" in r["holds_reads"] or r.get("name_reads") == ["day", "time"]
               for r in facts["page"]["controls"])
    assert facts["form"] == "shut, not saved" and not window.keys


def test_the_runs_code_proves_only_its_own_title_with_nothing_that_speaks_against_it():
    from datetime import date, datetime

    from voxling.skills import event_form as ef

    mod, start = load(), datetime(2027, 1, 8, 19, 0)
    own, form = f"{mod.PREFIX} AB12CD", ef.Form
    day = [frozenset({date(2027, 1, 9)})]
    assert mod.by_run_code(form(titles=[own]), own, start)
    assert not mod.by_run_code(None, own, start) and not mod.by_run_code(form(titles=["Budget"]), "Budget", start)
    assert not mod.by_run_code(form(titles=[f"{mod.PREFIX} AB12CE"]), own, start)
    assert not mod.by_run_code(form(titles=[own], starts=["18:00"]), own, start)
    assert not mod.by_run_code(form(titles=[own], days=day), own, start)


def test_the_probe_of_an_open_event_page_only_reads(monkeypatch, tmp_path):
    window = Page([THEIRS], hwnd=5, guests_of={"Budget": ["real@example.com"]})
    window.put("Budget", DAY, 540, 600)
    _mod, result, steps = tried(monkeypatch, tmp_path, window, probe=True, probe_event=True)
    assert states(result) == {"app_start": "ok", "app_event_page": "ok"}, states(result)
    assert not window.done and not window.pressed and not window.keys and window.new is not None and window.entries == [THEIRS]
    rows = steps["app_event_page"]["facts"]["controls"]
    assert {"role": "combobox", "name": "add required attendees"}.items() <= next(r for r in rows if "attendees" in r["name"]).items()
    text = (tmp_path / "result.json").read_text(encoding="utf-8").casefold()
    assert "real@example.com" not in text and "budget" not in text and "<address>" in text


def test_the_flags_go_only_where_they_belong(capsys):
    mod = load()
    for args in (["--guest"], ["--guest", "--only", "web"], ["--guest", "--only", "app", "--probe"], ["--probe-event", "--only", "app"],
                 ["--probe", "--probe-event"]):
        with pytest.raises(SystemExit):
            mod.main(args)
    capsys.readouterr()
    assert mod.main(["--only", "app", "--guest"]) == 0
    assert "WITHOUT saving" in (said := capsys.readouterr().out) and "one made-up guest" in said
    assert mod.main(["--probe", "--only", "app", "--probe-event"]) == 0 and "only lists the controls" in capsys.readouterr().out
    with pytest.raises(ValueError):
        mod.Check(None, ("web",), guest=True)
