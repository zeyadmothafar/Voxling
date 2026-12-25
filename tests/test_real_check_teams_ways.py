"""The real-app check's probe of every way to the Calendar view (``--calendar-ways``), against stand-ins.

25 Dec 2026: the real Teams app on its Calls view showed no calendar for its Calendar's own link within the look's
time, and its Calendar button took a press and did nothing. The probe tries each way once, from the other view, and
writes which opened the calendar and after how long. Nothing is clicked, typed or made in any of it, and no key is
sent unless it is asked to (``--keys``), and then Space alone, to the Calendar button that has the focus.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_real_check_teams_calendar import THEIRS, Told, load, states, wire
from tests.test_teams_calendar import TODAY, fast  # noqa: F401
from tests.test_teams_calendar_ways import Able, Bar
from voxling.core.types import Element
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills import web


class Hands(Able, Told):
    """The check's hands in these tests: a control's other own actions, what wraps it, the keyboard."""

    keys_on: list = []  # whether keys were on, each time a link was handed

    def open_link(self, uri, progid):
        type(self).keys_on.append(cc.SENT_KEYS)
        return super().open_link(uri, progid)


def bar(**kw):
    """The Teams app on its Calendar view, which shows its Calls view for that view's link."""
    return Bar([THEIRS], heads=True, showing=True, takes_view_links=("calls",), **kw)


def run(mod, window, monkeypatch, tmp_path, **how):
    monkeypatch.setattr(mod, "AWAY_S", 0.1)
    monkeypatch.setattr(mod, "LINK_MARKS", (0.05, 0.1, 0.3))
    monkeypatch.setattr(mod, "FORM_MARKS", (0.05, 0.1))
    monkeypatch.setattr(mod, "OWN_MARKS", (0.05, 0.1))
    del Hands.keys_on[:]
    wire(Hands(window), monkeypatch)
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY, probe=True, from_another_view=True, calendar_ways=True, **how)
    posted = dict(cc.POSTED), dict(cc.KEYS_POSTED)  # other tests of this run may have counted in them
    result = asyncio.run(mod.run(check))
    assert window.clicked == [] and window.new is None and window.entries == [THEIRS]  # nothing clicked, typed or made
    assert cc.SENT_KEYS is False and (dict(cc.POSTED), dict(cc.KEYS_POSTED)) == posted  # no message to a real window
    return result, {s["step"]: s for s in result["steps"]}


def ways(step):
    return [one["way"] for one in step["facts"]["trials"]]


def test_each_way_is_tried_once_from_the_other_view_and_the_one_that_opens_the_calendar_is_named(monkeypatch, tmp_path):
    mod = load()
    window = bar(takes="toggle")
    result, steps = run(mod, window, monkeypatch, tmp_path)
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_holds": "ok", "app_away": "ok", "app_ways": "ok"}, states(result)
    step, facts = steps["app_ways"], steps["app_ways"]["facts"]
    forms = [name for name, _uri in mod.calendar_forms()]
    assert ways(step) == ["link", "press", "toggle", "select", "open",
                          *[f"kin{n} {way}" for n in (0, 1) for way in ("press", "toggle", "select", "open")],
                          *["link: " + name for name in forms]], ways(step)
    assert facts["worked"] == ["toggle"] and facts["not_tried"] == [] and "stopped" not in facts
    by = {one["way"]: one for one in facts["trials"]}
    assert by["toggle"]["sent"] == "ok" and by["toggle"]["calendar_s"] <= 0.5 and by["toggle"]["readings"][-1]["view"] == "week"
    # the link: the page at each of the seconds asked, with no calendar, and what it has instead at the last
    link = by["link"]
    assert link["sent"] == "ok" and "calendar_s" not in link and [r["view"] for r in link["readings"]] == ["none"] * 3
    assert [r["s"] >= mark for r, mark in zip(link["readings"], (0.05, 0.1, 0.3))] == [True] * 3 and "nav" in link["readings"][-1]
    assert all("calendar_s" not in by[w] for w in by if w != "toggle")
    # what the button is made of: kinds and counts, no name
    assert facts["button"]["patterns"] == ["LegacyIAccessible", "Invoke", "Toggle", "SelectionItem", "ExpandCollapse"][1:] \
        or facts["button"]["patterns"][0] in ("Invoke", "LegacyIAccessible")
    assert facts["button"]["role"] == "button" and facts["button"]["bar_place"] >= 1 and len(facts["kin"]) == 2
    assert facts["kin"][0] == {"role": "group", "named": False, "patterns": ["Invoke", "Toggle", "SelectionItem", "ExpandCollapse"]}
    assert facts["shortcut_sent"] is False
    # each form of the link once, the look's own once; a view link before each way that followed the one that worked
    assert window.calendar_links == [cc.CALENDAR_LINK, *[uri for _name, uri in mod.calendar_forms()]]
    assert step["acts"]["calendar_link"] == 1 and step["acts"]["calendar_form_link"] == 3 and step["acts"]["view_link"] == 1
    assert window.pressed.count("Calendar") == 1 and window.did.count("toggle") == 1 and window.keys == [] and window.focused_n == 0
    assert not result["refused"], result["refused"]
    # the way that worked was followed by others, from the other view again: Teams is left there, and that is said
    assert facts["ends_on"] == "another view" and result["left_as"] == ["the Teams app shows another view than its Calendar"]
    assert "left_open" not in result and result["version"] == 16
    for private in ("Budget", "Calendar grid"):
        assert private not in str(step["facts"])


def test_with_calendar_back_the_calendar_is_opened_once_more_by_the_way_that_worked(monkeypatch, tmp_path):
    mod = load()
    window = bar(takes="kin1 select")
    result, steps = run(mod, window, monkeypatch, tmp_path, calendar_back=True)
    facts = steps["app_ways"]["facts"]
    assert facts["worked"] == ["kin1 select"] and facts["back"] == {"way": "kin1 select", "ok": True, "sent": "ok",
                                                                     "s": facts["back"]["s"]}, facts
    assert facts["ends_on"] == "calendar" and "left_as" not in result and window.showing is True
    assert window.did.count("kin1 select") == 2 and len(facts["trials"]) == len({one["way"] for one in facts["trials"]})


def test_where_nothing_opens_it_the_step_fails_and_says_where_teams_is_left(monkeypatch, tmp_path):
    mod = load()
    window = bar()
    result, steps = run(mod, window, monkeypatch, tmp_path, calendar_back=True)
    step = steps["app_ways"]
    assert step["state"] == "failed" and step["facts"]["worked"] == [] and "no way opened" in step["facts"]["why"]
    assert step["facts"]["back"] == {"way": "", "ok": False} and step["facts"]["ends_on"] == "another view"
    assert result["left_as"] == ["the Teams app shows another view than its Calendar"]
    assert all(one["sent"] == "ok" and "calendar_s" not in one for one in step["facts"]["trials"])


def test_a_calendar_that_comes_late_after_the_link_is_seen_at_its_second(monkeypatch, tmp_path):
    """The first question: does the link only need longer? The readings say when the calendar came."""
    mod = load()
    window = bar(link_after_s=0.2, lists=())
    result, steps = run(mod, window, monkeypatch, tmp_path, calendar_back=True)
    facts = steps["app_ways"]["facts"]
    link = facts["trials"][0]
    assert link["way"] == "link" and [r["view"] for r in link["readings"]] == ["none", "none", "week"], link
    assert 0.2 <= link["calendar_s"] <= 0.8 and facts["worked"] == ["link"] and facts["back"]["way"] == "link"
    assert facts["back"]["ok"] is True and facts["ends_on"] == "calendar" and "left_as" not in result


def test_a_calendar_in_one_reading_and_gone_in_the_next_is_not_believed(monkeypatch, tmp_path):
    mod = load()
    window = bar(blinks=True, lists=())
    result, steps = run(mod, window, monkeypatch, tmp_path)
    link = steps["app_ways"]["facts"]["trials"][0]
    assert link["way"] == "link" and "calendar_s" not in link and steps["app_ways"]["facts"]["worked"] == [], link
    assert link["readings"][0]["view"] == "none, a moment later" and steps["app_ways"]["state"] == "failed"


def test_another_form_of_the_link_is_tried_once_and_named_when_it_is_the_one(monkeypatch, tmp_path):
    mod = load()
    window = bar(forms=("host",), lists=())
    result, steps = run(mod, window, monkeypatch, tmp_path)
    facts = steps["app_ways"]["facts"]
    assert facts["worked"] == ["link: host"] and steps["app_ways"]["acts"]["calendar_form_link"] == 3
    forms = dict(mod.calendar_forms())
    assert forms == {"entity, no last part": "msteams:/l/entity/" + cc._CALENDAR_ID,
                     "host": "msteams://teams.microsoft.com/l/entity/" + cc._CALENDAR_ID + "/calendar",
                     "host, no last part": "msteams://teams.microsoft.com/l/entity/" + cc._CALENDAR_ID}
    assert not any("/l/app/" in uri or "/l/calendar" in uri or "?" in uri for uri in forms.values())


def test_no_key_without_keys_and_with_it_space_alone_to_the_button_that_has_the_focus(monkeypatch, tmp_path):
    mod = load()
    window = bar(takes="key")
    result, steps = run(mod, window, monkeypatch, tmp_path)
    assert "key" not in ways(steps["app_ways"]) and window.keys == [] and window.focused_n == 0
    assert steps["app_ways"]["state"] == "failed" and "focus" not in steps["app_ways"]["acts"]
    window = bar(takes="key")
    result, steps = run(mod, window, monkeypatch, tmp_path, keys=True, calendar_back=True)
    step = steps["app_ways"]
    assert step["facts"]["worked"] == ["key"] and window.keys == ["space", "space"] and step["acts"]["key"] == 2, step
    assert step["acts"]["focus"] == 2 and not result["refused"] and step["facts"]["ends_on"] == "calendar"
    assert len(Hands.keys_on) >= 5 and not any(Hands.keys_on)  # keys are on for the one trial, and off for all that follows
    held = bar(takes="key", focus_goes="box")  # the focus did not come to the button: no key
    result, steps = run(mod, held, monkeypatch, tmp_path, keys=True)
    key = next(one for one in steps["app_ways"]["facts"]["trials"] if one["way"] == "key")
    assert held.keys == [] and key["sent"] == "refused" and key["key_held"] == "focus elsewhere", key


def test_what_teams_opens_for_a_way_ends_the_trying_and_is_left_open_and_named(monkeypatch, tmp_path):
    mod = load()
    window = bar(opens="toggle", takes="select")
    result, steps = run(mod, window, monkeypatch, tmp_path, keys=True, calendar_back=True)
    facts = steps["app_ways"]["facts"]
    assert ways(steps["app_ways"]) == ["link", "press", "toggle"] and facts["trials"][-1]["held"] == "question", facts
    assert facts["stopped"] == "held: question" and "select" in facts["not_tried"] and "key" in facts["not_tried"]
    assert window.did == ["toggle"] and window.keys == [] and "back" not in facts
    assert len(result["left_open"]) == 1 and "nothing was pressed in it" in result["left_open"][0]


def test_the_guard_lets_the_new_actions_through_for_the_calendar_button_alone(monkeypatch, tmp_path):
    mod = load()
    window = bar(takes="")
    window.showing = False
    app = Hands(window)
    wire(app, monkeypatch)
    sent = []
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: (sent.append(uri), (True, ""))[1])
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY, probe=True, from_another_view=True, calendar_ways=True)
    back = mod._guard_and_time(check)
    forms = [uri for _name, uri in mod.calendar_forms()]
    try:
        reader = cc.READER()
        with check.open_step():
            items = reader.page(5).items
            button = next(i for i in items if i.name == "Calendar")
            other = next(i for i in items if i.name != "Calendar" and i.role == "button")
            # the keyboard: not outside the probe's own trial of it, whatever asks
            assert reader.focus(button) is False and reader.key(button) is False and window.focused_n == 0 and window.keys == []
            assert check.refused[mod.NO_KEYS] == 2
            check.keys_open = True  # even so: the run was not asked for keys
            assert reader.focus(button) is False and reader.key(button) is False and check.refused[mod.NO_KEYS] == 4
            check.keys = True
            assert reader.focus(other) is False and reader.key(other) is False and check.refused[mod.NOT_THE_BUTTON] == 2
            assert reader.key(button, "enter") is False and window.keys == [] and check.refused[mod.NO_KEYS] == 5
            assert reader.focus(button) is True and reader.key(button) is True and window.keys == ["space"]
            check.keys_open = False  # the run was asked for keys, and this is not its trial of them
            assert reader.focus(button) is False and reader.key(button) is False and window.keys == ["space"]
            assert check.refused[mod.NO_KEYS] == 7
            # what wraps a control: of the Calendar button alone, and pressed as that button may be
            assert reader.kin(other) == [] and check.refused[mod.NOT_THE_BUTTON] == 3
            kin = reader.kin(button)
            assert len(kin) == 2 and reader.toggle(kin[0]) is True and reader.select(button) is True
            stray = Element(7, "group", "", rect=(0, 0, 10, 10), screen_rect=(0, 0, 10, 10), ref=(window, ("kin", 0)))
            for act in (reader.press, reader.toggle, reader.select, reader.expand):
                assert act(stray) is False and act(other) is False
            assert check.refused[mod.PROBE_ONLY] == 8 and window.did == ["kin0 toggle", "select"]
            # the other forms of the link: only in the step of the ways, to the new Teams itself, each twice at most
            assert events.OPEN_IN_TEAMS(forms[0], "AppX")[0] is False and web.OPENER(forms[1])[0] is False
            assert events.browsers.LAUNCH(None, forms[2])[0] is False and sent == []
            check.ways_open = True
            assert [events.OPEN_IN_TEAMS(forms[0], "AppX")[0] for _ in range(3)] == [True, True, False] and sent == [forms[0]] * 2
            assert web.OPENER(forms[1])[0] is False and events.browsers.LAUNCH(None, forms[2])[0] is False
            assert events.OPEN_IN_TEAMS("msteams:/l/app/" + cc._CALENDAR_ID, "AppX")[0] is False
        assert reader.toggle(button) is False and reader.kin(button) is not None  # after its step nothing acts
        assert events.OPEN_IN_TEAMS(forms[1], "AppX")[0] is False
    finally:
        back()
    # every action the reader has is one the guard has in front of it: none goes past by its name alone
    acting = {"press", "expand", "toggle", "select", "focus", "key", "click", "scroll", "show", "front", "fill", "leave", "kin"}
    reader_has = {name for name in vars(cc.WindowReader) if not name.startswith("_") and callable(getattr(cc.WindowReader, name))}
    assert (acting & reader_has) <= set(vars(mod.Guard)), (acting & reader_has) - set(vars(mod.Guard))
    known = acting | {"page", "fields", "value", "place", "dialogs", "face", "parents", "patterns", "key_names", "focused", "state",
                      "close", "beside", "proved", "tab_front"}
    assert reader_has <= known, reader_has - known  # a new method of the reader is put on one of the two lists


def test_the_flags_of_the_ways_go_with_the_run_from_another_view(tmp_path, capsys):
    mod = load()
    for bad in ({"calendar_ways": True, "from_another_view": False}, {"keys": True}, {"calendar_back": True}):
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "x.json", ("app",), today=TODAY, probe=True, **{"from_another_view": True, **bad})
    for argv in (["--probe", "--only", "app", "--calendar-ways"], ["--probe", "--only", "app", "--from-another-view", "--keys"],
                 ["--probe", "--only", "app", "--from-another-view", "--calendar-back"],
                 ["--probe", "--only", "web", "--calendar-ways", "--from-another-view"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    capsys.readouterr()
    assert mod.main(["--probe", "--only", "app", "--from-another-view", "--calendar-ways", "--keys", "--calendar-back"]) == 0
    said = capsys.readouterr().out
    assert "every way to open the Calendar view with no click" in said and "Space" in said and "Add --real" in said
    assert mod.acts_of(["Toggle", "LegacyIAccessible"]) == ["press", "toggle"] and mod.acts_of([]) == []
    assert mod.acts_of(["SelectionItem", "ExpandCollapse"]) == ["select", "open"]


# =========================================================================== what holds a look (version 15)


def test_the_probe_says_what_holds_a_look_on_any_view_before_the_steps_a_hold_ends(monkeypatch, tmp_path):
    """The real Teams, left on a chat, was held as "question" and no step said what the question was."""
    from tests.test_teams_calendar_chat_view import QUESTION, chat

    mod = load()
    window = bar(takes="toggle")
    window.extra = tuple((i.role, i.name, i.screen_rect) for i in chat(*QUESTION).items[2:])
    result, steps = run(mod, window, monkeypatch, tmp_path)
    assert list(states(result))[:3] == ["app_start", "app_controls", "app_holds"], states(result)
    facts = steps["app_holds"]["facts"]
    assert facts["would_hold"] == "question" and facts["the_same_on_both"] is True and len(facts["readings"]) == 2, facts
    one = facts["readings"][0]
    assert set(one) >= {"dialog", "window", "form", "question", "box", "would_hold", "items", "in_view"}
    asked = one["question"]
    assert asked["by_names_alone"] is True and asked["held"] is True and asked["pairs"] >= 5 and asked["say_no"] >= 4
    held = [w for w in asked["weighed"] if w.get("held")]
    assert len(held) == 1 and held[0]["roles"] == "button+button" and held[0]["texts"] == 1 and held[0]["covers"] >= 1, asked
    assert held[0]["inside"] and "row" not in held[0]["inside"] and len(held[0]["at"]) == 2
    assert one["form"] == {"open": False, "fields": 2, "title_like": 0, "start_like": 0, "save_like": 1}, one["form"]  # "Send"
    assert one["dialog"]["count"] == 0 and one["window"]["others"] == 0
    assert window.did == [] and window.pressed == [] and window.keys == []  # it reads, and presses nothing
    for private in ("Lunch", "Team sync", "Leave this meeting", "Type a message", "Missed call"):
        assert private not in str(result), private


def test_on_a_chat_with_nothing_over_it_the_probe_says_that_nothing_holds_and_what_it_weighed(monkeypatch, tmp_path):
    from tests.test_teams_calendar_chat_view import chat

    mod = load()
    window = bar(takes="toggle")
    window.extra = tuple((i.role, i.name, i.screen_rect) for i in chat().items[2:])
    result, steps = run(mod, window, monkeypatch, tmp_path)
    facts = steps["app_holds"]["facts"]
    assert facts["would_hold"] == "" and facts["readings"][1]["question"]["by_names_alone"] is True, facts
    assert facts["readings"][1]["question"]["held"] is False and facts["readings"][1]["question"]["pairs"] >= 4
