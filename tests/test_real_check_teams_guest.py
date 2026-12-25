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


@pytest.fixture(autouse=True)
def quick_guests(monkeypatch):
    monkeypatch.setattr(tg, "PICK_S", 0.05)
    monkeypatch.setattr(tg, "GUEST_S", 0.05)


def tried(monkeypatch, tmp_path, window, **kw):
    mod = load()
    app = Both(window)
    for name in ("focused", "write_in", "enter_in"):
        setattr(app, name, getattr(window, name))
    wire(app, monkeypatch)
    monkeypatch.setattr(tg, "HANDS", lambda: app)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, **(kw or {"guest": True}))
    result = asyncio.run(mod.run(check))
    return mod, result, {s["step"]: s for s in result["steps"]}


@pytest.mark.parametrize("how", [{}, {"lists": False}, {"deaf": True}, {"asks": False}])
def test_a_made_up_guest_is_tried_and_taken_out_and_nothing_is_saved_with_it(monkeypatch, tmp_path, how):
    window = Page([THEIRS], hwnd=5, guests_of={"Budget": ["real@example.com"]}, **how)
    _mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert all(s["state"] == "ok" for s in result["steps"]), [(s["step"], s["state"], s["facts"]) for s in result["steps"] if s["state"] != "ok"]
    order = list(steps)
    assert order.index("app_look") < order.index("app_guest") < order.index("app_delete") < order.index("app_gone")
    facts = steps["app_guest"]["facts"]
    assert facts["added"] is True and facts["taken_out"] is True and facts["form"] == "shut, not saved"
    assert any("<guest>" in c["name"] for c in facts["shows"]["controls"]) and facts["button_with_a_guest"] == "send update"
    assert any(c["role"] == "combobox" and c["name"] == "add required attendees" for c in facts["page"]["controls"])
    # One Send at most, of the check's own new event, and it had no guest.
    assert all(not guests for _title, guests in window.sent) and len(window.sent) == 1
    assert window.entries == [THEIRS] and window.new is None and not window.chips and "left_open" not in result
    assert result["left_behind"] == [] and steps["app_guest"]["acts"].get("save", 0) == 0
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and "real@" not in text and "voxling-test-" not in json.dumps(result["steps"])


def test_no_save_and_no_send_gets_through_while_a_guest_is_tried(monkeypatch, tmp_path):
    """Whatever the skill would press: here it is made to press the form's Send in the middle of that step."""
    window = Page([THEIRS], hwnd=5)
    real = tg.Event.take_out

    def presses_send(self, address):
        for item in self.hands.page(self.hwnd).items:
            if item.role == "button" and item.name in ("Send update", "Save"):
                assert self.hands.press(item) is False
        entry = self.box()
        assert self.hands.write_in(entry, "someone@example.com", True) is False and self.hands.enter(5) is False
        assert self.hands.fill(entry, "someone@example.com") is None and window.text == ""
        return real(self, address)

    monkeypatch.setattr(tg.Event, "take_out", presses_send)
    mod, result, steps = tried(monkeypatch, tmp_path, window)
    assert steps["app_guest"]["state"] == "ok" and all(not guests for _t, guests in window.sent)
    assert result["refused"][mod.GUEST_SAVE] == 1 and result["refused"][mod.GUEST_KEYS] == 2 and result["refused"][mod.NOT_FORM] == 1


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
    assert steps["app_guest"]["state"] == "failed" and facts["attendees_field"] is False and facts["page"]["controls"]
    assert facts["form"] == "shut, not saved" and window.entries == [THEIRS] and result["left_behind"] == []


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
