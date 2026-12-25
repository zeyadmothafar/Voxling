"""The real-app check for Teams events (``scripts/real_checks/teams_calendar.py``), run here on the tests' Teams.

The check itself only ever runs with ``--real``, by hand, against the user's own Teams. What can be known before that
is known here: that every step runs, that what it made is gone afterwards and nothing else is, that it does not delete
when its title matches more than one event, that it names what it could not see gone, and that its result carries no
text of the calendar. Nothing of the user's is touched: the windows are ``tests/teams_page.py``'s.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_calendar_check import at
from tests.test_teams_calendar import clicks_on, CHROME, TODAY, App, Window, fast  # noqa: F401
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills import events

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "teams_calendar.py"
DAY = TODAY + timedelta(days=14)
THEIRS = at(DAY, "09:00", "10:00", "Budget")  # an event of the user's own on the day the check uses


def load():
    spec = importlib.util.spec_from_file_location("real_check_teams_calendar", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Both(App):
    """The Teams app (window 5) and a browser that shows Teams' page (any other window), a calendar each."""

    def __init__(self, *windows, **kw):
        super().__init__(*windows, **kw)
        self.in_front = windows[0].hwnd if windows else 0

    def list(self):
        return [SimpleNamespace(hwnd=w.hwnd, app="ms-teams" if w.hwnd == 5 else "chrome", own=False,
                                title="Calendar | Microsoft Teams" + ("" if w.hwnd == 5 else " - Google Chrome"))
                for w in self.windows]

    def front(self, hwnd):
        self.in_front = hwnd
        return super().front(hwnd)


def wire(app: Both, monkeypatch) -> None:
    monkeypatch.setattr(ch, "HANDS", lambda: app)
    monkeypatch.setattr(cc, "READER", lambda: app)
    monkeypatch.setattr(events.browsers, "WINDOWS", lambda: app.list())
    monkeypatch.setattr(events, "FRONT", lambda: next((w for w in app.list() if w.hwnd == app.in_front), None))
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", app.open_link)
    monkeypatch.setattr(events.browsers, "INSTALLED", lambda: [CHROME])
    monkeypatch.setattr(events.browsers, "DEFAULT", lambda: "chrome")
    monkeypatch.setattr(events.browsers, "LAUNCH", app.launch)


def states(result: dict) -> dict[str, str]:
    return {s["step"]: s["state"] for s in result["steps"]}


def test_the_whole_check_makes_shows_and_deletes_only_its_own_events(monkeypatch, tmp_path):
    mod = load()
    desktop, tab = Window([THEIRS], hwnd=5, kind="fields"), Window([THEIRS], hwnd=9, kind="fields")
    wire(Both(desktop, tab), monkeypatch)
    check = mod.Check(tmp_path / "result.json", mod.PARTS, today=TODAY, use_open_tab=True)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert all(v == "ok" for v in got.values()), (got, [s for s in result["steps"] if s["state"] != "ok"])
    assert list(got) == ["pick_web_in_front", "pick_app_in_front",
                         "app_start", "app_controls", "app_calendar", "app_make", "app_check_again", "app_show_today",
                         "app_show_day", "app_look", "app_delete", "app_gone",
                         "web_start", "web_controls", "web_calendar", "web_make", "web_check_again", "web_show_today",
                         "web_show_day", "web_look", "web_delete", "web_gone"]
    assert result["left_behind"] == [] and result["verdict"]["left_behind"] == 0 and not result["verdict"]["not_ok"]
    assert desktop.entries == [THEIRS] and tab.entries == [THEIRS]  # what was there is there, and nothing else
    assert desktop.new is None and tab.new is None  # no form left open
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_check_again"]["facts"]["looked_again"] == 0 and by["app_gone"]["facts"]["others_changed"] is False
    assert by["web_make"]["facts"]["app"] == "teams_web" and by["web_controls"]["facts"]["new_event_known"] is True
    assert [a["answered"] for a in result["asked"]] == ["yes", "yes"]  # the two deletions, and no other question
    # The file: no text of the calendar or the screen, not even the check's own titles when nothing is left.
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert json.loads(text)["steps"] and "Budget" not in text and "Microsoft Teams" not in text and "Chrome" not in text
    assert mod.PREFIX not in text


def test_a_title_that_matches_two_events_is_not_deleted_and_is_named(monkeypatch, tmp_path):
    """The user's limit: the check stops without deleting when its title matches more than one event."""
    mod = load()
    monkeypatch.setattr(mod.secrets, "token_hex", lambda n: "ab12cd")
    twin = at(DAY, "10:00", "11:00", f"{mod.PREFIX} AB12CD")  # there before the check ran
    desktop = Window([THEIRS, twin], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert "app_delete" not in got and "app_gone" not in got, got
    assert THEIRS in desktop.entries and twin in desktop.entries  # neither was touched
    assert not result["asked"]  # Delete was never asked for
    left = result["left_behind"]
    assert len(left) <= 1 and all(e["title"] == f"{mod.PREFIX} AB12CD" for e in left)
    if at(DAY, "19:00", "20:00", f"{mod.PREFIX} AB12CD") in desktop.entries:  # it was made: then it is named
        assert left and "not deleted" in left[0]["what"]


def test_nothing_is_made_when_the_calendar_view_can_not_be_shown(monkeypatch, tmp_path):
    """24 Dec 2026 on the real Teams, twice: the event was saved, the Calendar view would not open, and the check's own
    event stayed on the user's calendar. Whether the view can be shown is found out first; when it can't, nothing is
    made."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", showing=False, dead_calendar=True)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_calendar": "failed"}, states(result)
    assert desktop.entries == [THEIRS] and desktop.new is None and "Save" not in desktop.pressed  # nothing was made
    assert result["left_behind"] == [] and result["blocked"] == {"app": [mod.NO_CALENDAR]}
    step = result["steps"][2]
    # the facts the real run is for: the way the button was pressed, and what the window did
    assert step["facts"]["calendar_ways"] == "press:same+toggle:refused+select:refused+open:refused" and step["facts"]["changed_after_press"] is False
    # the Calendar's own link first (this stand-in does nothing for it), then the button's own action; no click
    assert step["acts"] == {"calendar_link": 1, "press": 1} and step["facts"]["calendar_link"] == "same"
    assert "click_sent" not in step["hands"] and "could not be opened without clicking" in step["facts"]["why"]
    assert desktop.pressed == ["Calendar"] and desktop.clicked == [] and not result["refused"]


def test_the_check_lets_no_click_through_even_where_the_skills_would_send_one(clicks_on, monkeypatch, tmp_path):
    """Were the skills' switch ever on again, the check would still refuse every click, and count it."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    assert states(result)["app_calendar"] == "failed" and desktop.clicked == [] and desktop.new is None, states(result)
    assert result["refused"] == {mod.NO_CLICK: 1} and mod.NO_CLICKS_AT_ALL is True, result["refused"]


def test_a_calendar_button_that_only_a_click_would_work_on_stops_the_part_with_nothing_made(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert got == {"app_start": "ok", "app_controls": "ok", "app_calendar": "failed"}, got
    facts = result["steps"][2]["facts"]
    assert facts["calendar_ways"] == "press:same+toggle:refused+select:refused+open:refused" and "could not be opened without clicking" in facts["why"]
    assert desktop.entries == [THEIRS] and desktop.clicked == [] and result["left_behind"] == [] and not result["refused"]


class Leaves(Window):
    """Teams that goes back to its chat when the form closes, with a Calendar button that nothing works on from then."""

    def _store(self):
        super()._store()
        self.showing, self.dead_calendar = False, True


def test_a_calendar_that_can_not_be_looked_at_after_the_event_was_made_leaves_it_named(monkeypatch, tmp_path):
    """Nothing is deleted unseen. Before the event is given up, the window is brought to the front and the calendar is
    looked at once more."""
    mod = load()
    desktop = Leaves([THEIRS], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    real = asyncio.sleep

    async def no_wait(seconds, *a):  # the moment the check gives the window before it looks again
        await real(0)

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert got["app_calendar"] == "ok" and got["app_make"] == "unconfirmed" and got["app_check_again"] == "ok", got
    assert got["app_show_day"] == "failed" and got["app_look"] == "unknown" and got["app_look_again"] == "unknown", got
    assert "app_delete" not in got and len(desktop.entries) == 2  # it is saved, and still there
    left = result["left_behind"]
    assert len(left) == 1 and left[0]["title"].startswith(mod.PREFIX) and left[0]["day"] == DAY.isoformat()
    assert left[0]["what"] == "an event that may be on the calendar" and result["verdict"]["left_behind"] == 1
    by = {s["step"]: s for s in result["steps"]}
    assert any("calendar_ways press:same" in line for line in by["app_make"]["log"]) and desktop.clicked == []
    assert by["app_check_again"]["facts"]["why"].startswith("its Calendar view did not open")


def test_presses_on_other_events_and_on_send_are_refused():
    mod = load()
    own = [f"{mod.PREFIX} AB12CD"]

    def button(name: str) -> Element:
        return Element(1, "button", name)

    assert mod.allowed_press(button("Budget, 9:00 AM to 10:00 AM, Thursday, January 7"), own, cc.is_entry) == "another event"
    assert mod.allowed_press(button(f"{own[0]}, 7:00 PM to 8:00 PM, Thursday, January 7"), own, cc.is_entry) == ""
    assert mod.allowed_press(button("Send"), own, cc.is_entry) == "would send"
    assert mod.allowed_press(button("Cancel meeting"), own, cc.is_entry) == "would send"
    for name in ("Save", "Delete", "Calendar", "New event", "Go to next week", "Use the web app instead", "More options"):
        assert mod.allowed_press(button(name), own, cc.is_entry) == "", name


def test_the_hands_are_guarded_and_timed_whichever_they_are(monkeypatch, tmp_path):
    """The check stands between the skills and their hands (``calendar_change.HANDS``, ``calendar_check.READER``). Here
    the real classes act on nothing: no window is read or pressed."""
    mod = load()
    acts: list[tuple] = []

    class Uia:
        last_stats = {"partial": "time"}

        def act(self, item, action, text=""):
            acts.append((item.name, action, text))
            return SimpleNamespace(ok=True, sent=True)

        def snapshot(self, frame, hwnd, limit=400):
            return SimpleNamespace(elements=[])

        def page_items(self, hwnd, page_only=False):
            return SimpleNamespace(items=[], error="", cut=True, offscreen=set())

        def close(self):
            pass

    def real_hands():
        hands = object.__new__(ch.Hands)
        hands.uia = Uia()
        return hands

    monkeypatch.setattr(cc, "READER", real_hands)
    monkeypatch.setattr(ch, "HANDS", real_hands)
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY)
    title = f"{mod.PREFIX} AB12CD"
    check.events["app"] = {"title": title, "day": DAY.isoformat(), "at": "19:00", "where": "teams", "status": "not made"}
    back = mod._guard_and_time(check)
    try:
        hands = ch.HANDS()
        ours = Element(2, "button", f"{title}, 7:00 PM to 8:00 PM")
        assert hands.press(ours) is False and not acts  # no step of the check is open: nothing is pressed at all
        with check.open_step():
            assert hands.press(Element(1, "button", "Budget, 9:00 AM to 10:00 AM")) is False and not acts
            assert hands.press(Element(3, "button", "Send")) is False and not acts
            assert hands.press(ours) is True and acts == [(ours.name, "invoke", "")]
            hands.fill(Element(4, "field", "Add title"), "anything")  # not while its own event is being made
            assert len(acts) == 1
            check.may_fill = True
            hands.fill(Element(4, "field", "Add title"), title)
            assert [a[1] for a in acts[1:]] == ["set_value", "focus"]
            assert hands.press(Element(5, "button", "Save")) is True
            hands.fields(5)
            hands.page(5)
            assert ef._whole(hands) is False  # what the skills ask of their hands still gets through
        assert dict(check.refused) == {"after its step ended": 1, "another event": 1, "would send": 1,
                                       "a fill outside making the event": 1}
        assert check.spent["press"][0] == 2 and check.spent["press_ok"][0] == 2 and check.spent["fill"][0] == 1
        assert check.spent["fields_in_part"][0] == 1 and check.spent["pages_cut"][0] == 1
        assert check.acts == {"press": 2, "save": 1, "fill": 1}
    finally:
        back()
    assert ch.HANDS is real_hands and cc.READER is real_hands


def test_nothing_is_pressed_after_a_step_was_ended(monkeypatch, tmp_path):
    """A step that takes too long is ended, and its thread goes on. Whatever it wants to press after that, Save too,
    is refused: nothing happens behind the back of the steps that follow."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields").put("anything", DAY, 600, 660)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY)
    back = mod._guard_and_time(check)

    async def go():
        async def work():
            def late():
                hands = ch.HANDS()
                time.sleep(0.2)
                return hands.press(next(e for e in hands.fields(5) if e.name == "Save"))

            return "ok", {"pressed": await asyncio.to_thread(late)}

        entry = await check.step("late", 0.05, work)
        await asyncio.sleep(0.4)
        return entry

    try:
        entry = asyncio.run(go())
    finally:
        back()
    assert entry["state"] == "stopped" and "Save" not in desktop.pressed and desktop.new is not None
    assert check.refused["after its step ended"] == 1


def test_a_skill_that_raises_after_save_does_not_hide_the_event(monkeypatch, tmp_path):
    """The skill pressed Save and then raised: its answer has no data. That was "not made", and the event stayed on the
    calendar, not looked for and not named."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    save = events.TEAMS_SAVE

    def raises_after(*given):
        save(*given)
        raise RuntimeError("after Save")

    monkeypatch.setattr(events, "TEAMS_SAVE", raises_after)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    by = {s["step"]: s for s in result["steps"]}
    assert got["app_make"] == "failed" and by["app_make"]["facts"]["acts"]["save_presses"] == 1, by["app_make"]
    assert got["app_look"] == "ok" and got["app_delete"] == "ok" and got["app_gone"] == "ok", got
    assert desktop.entries == [THEIRS] and result["left_behind"] == []


def test_a_form_of_the_users_that_is_open_stops_the_part_before_anything_is_pressed(monkeypatch, tmp_path):
    """The user's limit: nothing that exists is edited or deleted. An event form of theirs, open and not saved, that
    the skill's own reader can not read would be lost to a press on Calendar or to a new form: the check reads the
    window first and does not touch it."""
    mod = load()
    tab = Window([THEIRS], hwnd=9, kind="fields", showing=False).put("Their own", TODAY, 600, 630)
    tab.fields = lambda hwnd: []  # no control of it is given to the skills' form reader
    app = Both(tab)
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("web",), today=TODAY, use_open_tab=True)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"web_start": "ok", "web_controls": "blocked"}, states(result)
    assert not tab.pressed and not app.launched and tab.new["title"] == "Their own" and tab.entries == [THEIRS]
    facts = result["steps"][1]["facts"]
    assert facts["draft_open"] is True and facts["signs"] and result["left_behind"] == []
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Their own" not in text and "Budget" not in text and "10:00" not in text and "10:30" not in text


def test_a_form_the_skill_can_read_stops_it_too(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="button").put("Their own", TODAY, 600, 630)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"app_start": "ok", "app_controls": "blocked"}, states(result)
    assert not desktop.pressed and desktop.new["title"] == "Their own"


class Pc(Both):
    """The PC as it was for the first real run: Teams not running, one browser window whose tab in front is not
    Teams. ``opens``: what Teams' own address shows in the tab the check opens ("teams" or "sign_in")."""

    OLD = "Inbox - Mail - Google Chrome"

    def __init__(self, desktop, tab, opens="teams"):
        super().__init__(tab)
        self.desktop, self.tab, self.opens = desktop, tab, opens
        self.teams_tab = False  # the tab in front is still the user's own
        self.started: list[str] = []
        self.homes: list[str] = []
        self.read_old = 0

    def list(self):
        out = []
        for w in self.windows:
            title = "Calendar | Microsoft Teams" if w.hwnd == 5 else (
                self.OLD if not self.teams_tab else "Sign in to your account - Google Chrome" if self.opens == "sign_in"
                else "Calendar | Microsoft Teams - Google Chrome")
            out.append(SimpleNamespace(hwnd=w.hwnd, app="ms-teams" if w.hwnd == 5 else "chrome", own=False, title=title))
        return out

    def page(self, hwnd=0, page_only=False):
        if hwnd == 9 and not self.teams_tab:  # the user's own tab: a page with a button of its own
            from voxling.win.uia import PageItems

            self.read_old += 1
            out = PageItems()
            out.items = [Element(1, "button", "Compose", screen_rect=(10, 10, 80, 30), ref=(self.tab, "theirs"))]
            out.url = "https://mail.example.com/inbox"
            return out
        return super().page(hwnd, page_only)

    def start_teams(self, uri, progid):
        if uri == "msteams:":  # Teams' own address and nothing after it: Teams starts, and opens no form
            self.started.append(uri)
            self.windows.insert(0, self.desktop)
            return True, ""
        return self.open_link(uri, progid)

    def launch(self, browser, url):
        if url == events.TEAMS_WEB.split("#")[0]:  # Teams' own address: a new tab, in front
            self.homes.append(url)
            self.teams_tab = True
            self.tab.sign_in = self.opens == "sign_in"
            return True, "Opened"
        return super().launch(browser, url)


def pc(monkeypatch, opens="teams"):
    desktop, tab = Window([THEIRS], hwnd=5, kind="fields"), Window([THEIRS], hwnd=9, kind="fields")
    app = Pc(desktop, tab, opens)
    wire(app, monkeypatch)
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", app.start_teams)
    return app, desktop, tab


def test_the_app_part_starts_teams_itself_when_it_is_not_running(monkeypatch, tmp_path):
    mod = load()
    app, desktop, tab = pc(monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert app.started == ["msteams:"] and all(v == "ok" for v in got.values()), got
    assert list(got)[:4] == ["app_start", "app_controls", "app_calendar", "app_make"] and got["app_gone"] == "ok"
    assert result["steps"][0]["facts"]["started"] is True and desktop.entries == [THEIRS] and result["left_behind"] == []
    assert not tab.pressed and not app.launched and not app.homes  # the browser was not touched


def test_no_start_starts_nothing(monkeypatch, tmp_path):
    mod = load()
    app, desktop, tab = pc(monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("pick", "app", "web"), today=TODAY, no_start=True)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"pick_web_in_front": "skipped", "pick_app_in_front": "skipped", "app_start": "skipped",
                              "web_start": "skipped"}, states(result)
    assert not app.started and not app.homes and not app.launched and not desktop.pressed and not tab.pressed


def test_the_web_part_opens_a_teams_tab_of_its_own_and_works_only_there(monkeypatch, tmp_path):
    """No Teams tab is open: the check opens Teams' own address in a tab of its own, makes its event there, and
    presses nothing while the user's tab is the one in front."""
    mod = load()
    app, desktop, tab = pc(monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("web",), "chrome", today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert all(v == "ok" for v in got.values()), (got, [s for s in result["steps"] if s["state"] != "ok"])
    assert len(app.homes) == 1 and not app.launched and not app.started  # one tab, Teams' own address, no link
    assert tab.entries == [THEIRS] and result["left_behind"] == [] and not result["refused"]
    assert result["left_open"] == ["1 browser tab(s) that the check opened with Teams' own address (it closes none)"]
    assert result["steps"][0]["facts"]["opened"] is True
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Inbox" not in text and "Compose" not in text and "example.com" not in text and "Budget" not in text


def test_a_sign_in_ends_the_part_and_nothing_is_typed_or_pressed(monkeypatch, tmp_path):
    mod = load()
    app, desktop, tab = pc(monkeypatch, opens="sign_in")
    filled: list = []
    monkeypatch.setattr(tab, "fill", lambda item, text: filled.append(text))
    check = mod.Check(tmp_path / "result.json", ("web",), "chrome", today=TODAY)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"web_start": "sign_in"}, states(result)
    assert not tab.pressed and not filled and not app.launched and tab.entries == [THEIRS]
    assert result["blocked"]["web"] and result["left_behind"] == [] and result["left_open"]


def test_a_teams_tab_that_was_open_before_is_not_used_unless_it_is_said_to_be_the_checks_own(monkeypatch, tmp_path):
    mod = load()
    tab = Window([THEIRS], hwnd=9, kind="fields")
    app = Both(tab)
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("web",), today=TODAY)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"web_start": "blocked"} and not tab.pressed and not app.launched and tab.entries == [THEIRS]


def test_through_teams_link_when_asked(monkeypatch, tmp_path):
    mod = load()
    tab = Window([THEIRS], hwnd=9, kind="fields")
    app = Both(tab)
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("web",), today=TODAY, use_open_tab=True, via_link=True)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert len(app.launched) == 1 and "new event" not in tab.pressed and got["web_make"] == "ok", got
    assert got["web_gone"] == "ok" and result["left_behind"] == [] and result["left_open"]


def test_nothing_is_done_in_a_tab_that_was_in_front_before_and_only_teams_addresses_are_opened(monkeypatch, tmp_path):
    mod = load()
    app, desktop, tab = pc(monkeypatch)
    check = mod.Check(tmp_path / "r.json", ("web",), today=TODAY)
    check.tabs_before = {9: Pc.OLD}
    back = mod._guard_and_time(check)
    try:
        with check.open_step():
            hands = ch.HANDS()
            theirs = hands.page(9, True).items[0]
            assert hands.press(theirs) is False and hands.show(theirs) is False and not tab.pressed
            # nor a click: none is let through anywhere, a button called Calendar read in that tab included
            calendar = Element(77, "button", "Calendar", screen_rect=(0, 120, 60, 50), ref=(tab, "Calendar"))
            hands._from(9, [calendar])
            assert mod.calendar_control(calendar, TODAY) and hands.click(9, calendar) is False and tab.clicked == []
            check.may_fill = True
            hands.fill(theirs, "anything")
            assert events.browsers.LAUNCH(CHROME, "https://example.com/") == (False, "refused by the check")
            assert events.browsers.LAUNCH(CHROME, events.TEAMS_WEB.split("#")[0])[0] is True and app.teams_tab
            ours = next(i for i in hands.page(9, True).items if i.name == "New event")  # the tab in front is the check's now
            assert hands.press(ours) is True and tab.pressed == ["new event"]
            search = Element(7, "field", "Search", ref=(tab, "search"))
            secret = Element(8, "field", "Add title", ref=(tab, "title"))
            secret.secure = True
            hands.fill(search, "anything")
            hands.fill(secret, "anything")
            assert tab.new["title"] == ""  # neither went through: not a field of the event's form, and a password field
        assert dict(check.refused) == {mod.OLD_TAB: 3, mod.NO_CLICK: 1, mod.NOT_TEAMS: 1, mod.NOT_FORM: 2}, dict(check.refused)
        assert check.opened == 1
    finally:
        back()


def test_what_a_form_that_was_open_before_reads_is_never_written(tmp_path):
    """The skills' log names the day and the start time of a form that was open before. That is the user's, and the
    result holds nothing of what exists: those lines are kept as counts."""
    mod = load()
    tap = mod.Tap()
    log = logging.getLogger("voxling.skills.event_form")
    for text in ("before the form: 1 open form(s) [title other, day 2026-12-28, start 10:30, shown as field], 0 event(s) "
                 "of that name on 2026-12-21 to 2026-12-27, read in 0.4 s",
                 "the form reads: title other, day 2026-12-28, start 10:30, shown as field (open before)",
                 "the form reads: title right, day 2027-01-07, start 19:00, shown as field"):
        tap.emit(log.makeRecord(log.name, logging.INFO, "x", 1, text, (), None))
    kept = [text for _at, text in tap.lines]
    assert len(kept) == 3 and not any("2026-12-28" in k or "10:30" in k for k in kept), kept
    assert "1 open form(s)" in kept[0] and "0 event(s)" in kept[0] and "open before" in kept[1]
    assert kept[2].endswith("day 2027-01-07, start 19:00, shown as field")  # the check's own form is its own


def test_a_yes_is_given_only_for_the_plain_deletion_of_its_own_event(tmp_path):
    mod = load()
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY)
    title = f"{mod.PREFIX} AB12CD"
    plain = {"skill": events.NAME, "kind": "delete", "title": f'Delete "{title}", Thursday 7 January at 19:00',
             "detail": ch.OFF_CALENDAR}

    def answer(request: dict) -> bool:
        return asyncio.run(check.confirm(request))

    assert answer(plain) is False  # not while no deletion of the check's own runs
    check.may_delete = title
    assert answer(plain) is True
    assert answer({**plain, "title": 'Delete "Budget", Thursday 7 January at 09:00'}) is False
    assert answer({**plain, "detail": ch.GUESTS_TOLD}) is False  # other people would be told
    assert answer({**plain, "detail": ch.WHOLE_SERIES}) is False
    assert answer({**plain, "kind": "send"}) is False and answer({**plain, "skill": "mail.send"}) is False


def test_without_real_it_only_prints_and_under_pytest_it_refuses(capsys, monkeypatch):
    mod = load()
    monkeypatch.setattr(mod, "run", lambda check: (_ for _ in ()).throw(AssertionError("it must not run")))
    assert mod.main([]) == 0
    assert "Without --real nothing is touched" in capsys.readouterr().out
    assert mod.main(["--real", "--only", "pick"]) == 2  # never from a test run
    assert "does not run under pytest" in capsys.readouterr().out


# =========================================================================== after the first run against the real Teams


def test_a_form_that_teams_link_left_open_in_the_app_is_named(monkeypatch, tmp_path):
    """The first real run: the form was opened in the Teams app, could not be read, and stayed open, not saved. Nothing
    had been pressed or filled in, so the result named nothing as left."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", cut_form=True)
    app = Both(desktop)
    app.value = lambda item: None  # and its fields can't be asked what they hold
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert got["app_make"] == "failed" and got["app_form_facts"] == "ok" and "app_delete" not in got, got
    assert desktop.new is not None and "Save" not in desktop.pressed and "Calendar" not in desktop.pressed
    (left,) = result["left_behind"]
    assert left["what"] == mod.FORM and left["where"] == "teams" and left["title"].startswith(mod.PREFIX)
    assert any("in the Teams app" in what for what in result["left_open"]), result["left_open"]
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_make"]["facts"]["acts"] == {"presses": 0, "fills": 0, "save_presses": 0, "form_links": 1}
    facts = by["app_form_facts"]["facts"]
    assert facts["controls"]["whole"] is False and facts["controls"]["form"] is None
    assert facts["page"]["fields"]["title"] == {"n": 1, "in_view": 1} and facts["page"]["form_open"] is True
    assert facts["page"]["save_like"] == [{"role": "button", "enabled": True, "in_view": True, "name": "exact"}]
    assert by["app_look"]["facts"]["state"] == "unknown"  # a form is open: the calendar's button is not pressed
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and text.count(mod.PREFIX) == 1  # its own title once, in what is left


def test_the_facts_of_a_form_whose_save_is_not_known_say_what_kind_it_is(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", save_name="Save and close", save_role="menuitem")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_make"]["state"] == "failed" and "Save" not in desktop.pressed
    facts = by["app_form_facts"]["facts"]
    assert facts["controls"]["form"]["title_filled"] is True and facts["controls"]["form"]["shown_as"] == "field"
    assert facts["page"]["save_like"] == [{"role": "menuitem", "enabled": True, "in_view": True, "name": "3 words"}]
    assert facts["save_control"] == {"found": False, "role": "", "seen": "named like Save on the page: nothing"}
    assert any(line.split("s  ", 1)[-1].startswith("before Save: no Save control") for line in by["app_make"]["log"])


def test_a_save_that_is_a_menu_item_counts_as_a_press_on_save(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", save_role="menuitem", save_name="Save (Ctrl+S)")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert all(v == "ok" for v in got.values()), (got, [s for s in result["steps"] if s["state"] != "ok"])
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_make"]["facts"]["acts"]["save_presses"] == 1 and "app_form_facts" not in got
    assert desktop.entries == [THEIRS] and result["left_behind"] == []


def test_a_teams_that_has_just_started_is_given_time_to_settle(monkeypatch, tmp_path):
    """The first real run made its event ten seconds after it had started Teams, which was still loading."""
    mod = load()
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    app, desktop, tab = pc(monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    facts = result["steps"][0]["facts"]
    assert states(result)["app_start"] == "ok" and facts["started"] is True and facts["settled"] is True, facts
    assert "settled_s" in facts and "page_s" in facts and result["version"] == 23


# =========================================================================== after the second run against the real Teams
#
# 24 Dec 2026, 18:06: the event was made, the Calendar view never opened, and the check's own event stayed on the user's
# calendar. A click is allowed for the Calendar button, next and previous only; and an event that a run left behind can be
# deleted by its exact title, that one and nothing else.


def own(code: str = "7A9B3C", start: str = "19:00", end: str = "20:00"):
    return at(DAY, start, end, f"Voxling test {code}")


def clean(mod, tmp_path, monkeypatch, *entries, code="7A9B3C", **kw):
    desktop = Window([*entries], hwnd=5, kind="fields", **kw)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY,
                      clean={"title": f"Voxling test {code}", "day": DAY.isoformat(), "at": ""})
    return desktop, asyncio.run(mod.run(check))


def test_an_event_that_an_earlier_run_left_is_not_looked_for_and_not_touched(monkeypatch, tmp_path):
    """The user's limit: a check touches only the event it made in that same run. What the second real run left is on
    the day and at the time the next run uses; the user deletes it by hand. Without ``--clean-title`` no title but the
    run's own is looked for, opened, deleted or written down."""
    mod = load()
    earlier = own("0F0F0F")  # another run's event: the same day, the same time
    desktop = Window([THEIRS, earlier], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    assert check.clean is None
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert all(v == "ok" for v in got.values()) and got["app_gone"] == "ok", (got, result["steps"])
    assert desktop.entries == [THEIRS, earlier] and result["left_behind"] == [] and "clean" not in result
    assert [a["answered"] for a in result["asked"]] == ["yes"] and not result["refused"]  # its own event, once
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_look"]["facts"]["own_title"] == 1 and by["app_gone"]["facts"]["others_changed"] is False
    assert not any("0F0F0F" in name for name in desktop.pressed), desktop.pressed  # never pressed, never opened
    assert "0F0F0F" not in (tmp_path / "result.json").read_text(encoding="utf-8")


def test_clean_deletes_the_one_event_of_that_title_and_nothing_else(monkeypatch, tmp_path):
    mod = load()
    other = own("0F0F0F", "11:00", "12:00")  # another run's event, on the same day: not this title
    desktop, result = clean(mod, tmp_path, monkeypatch, THEIRS, own(), other, showing=False)
    got = states(result)
    assert got == {"app_start": "ok", "app_controls": "ok", "app_calendar": "ok", "app_look": "ok", "app_delete": "ok",
                   "app_gone": "ok"}, (got, result["steps"])
    assert desktop.entries == [THEIRS, other] and desktop.new is None and "Save" not in desktop.pressed
    assert result["clean"]["state"] == "deleted" and result["left_behind"] == [] and result["day"] == DAY.isoformat()
    assert [a["answered"] for a in result["asked"]] == ["yes"] and not result["refused"]
    assert result["steps"][-1]["facts"]["others_changed"] is False
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and "0F0F0F" not in text  # no other title, the other run's included


def test_clean_changes_nothing_when_no_event_has_that_title(monkeypatch, tmp_path):
    mod = load()
    other = own("0F0F0F")
    desktop, result = clean(mod, tmp_path, monkeypatch, THEIRS, other)
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_calendar": "ok", "app_look": "absent"}
    assert desktop.entries == [THEIRS, other] and not result["asked"] and result["left_behind"] == []
    assert result["clean"]["state"].startswith("none of that title") and "nothing was changed" in result["clean"]["state"]
    assert not any(name.startswith(("Budget", "Voxling", "Event icon")) for name in desktop.pressed), desktop.pressed


def test_clean_changes_nothing_when_two_events_have_that_title(monkeypatch, tmp_path):
    mod = load()
    twin = own(start="10:00", end="11:00")
    desktop, result = clean(mod, tmp_path, monkeypatch, THEIRS, own(), twin)
    got = states(result)
    assert "app_delete" not in got and "app_gone" not in got and not result["asked"], got
    assert desktop.entries == [THEIRS, own(), twin]
    assert result["clean"]["state"].startswith("more than one") and len(result["left_behind"]) == 1
    assert "not deleted" in result["left_behind"][0]["what"]


def test_clean_changes_nothing_when_the_day_can_not_be_read(monkeypatch, tmp_path):
    """Some of that day is folded away and there is no Day view: whether the event is there is not known."""
    mod = load()
    twin = ("Review", *THEIRS[1:])  # two of the user's own at one time: the week shows one and "+1 more"
    desktop, result = clean(mod, tmp_path, monkeypatch, THEIRS, twin, folds=True, heads=True)
    got = states(result)
    assert "app_delete" not in got and "app_gone" not in got and not result["asked"], got
    assert desktop.entries == [THEIRS, twin] and result["clean"]["state"] == "that day could not be read: nothing was changed"


def test_clean_never_runs_the_part_that_asks_which_teams(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS, own()], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY,
                      clean={"title": "Voxling test 7A9B3C", "day": DAY.isoformat(), "at": ""})
    check.parts = ("app", "pick")  # however it got there
    result = asyncio.run(mod.run(check))
    assert not any(step.startswith("pick") for step in states(result)) and result["clean"]["state"] == "deleted"


def test_clean_changes_nothing_when_the_calendar_can_not_be_shown(monkeypatch, tmp_path):
    mod = load()
    desktop, result = clean(mod, tmp_path, monkeypatch, THEIRS, own(), showing=False, dead_calendar=True)
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_calendar": "failed"}
    assert desktop.entries == [THEIRS, own()] and not result["asked"]
    assert "could not be shown" in result["clean"]["state"] and len(result["left_behind"]) == 1  # it is still named


def test_clean_takes_only_a_title_the_check_made(monkeypatch, tmp_path, capsys):
    """Whatever is typed: an event of the user's can never be the one to delete."""
    mod = load()
    monkeypatch.setattr(mod, "run", lambda check: (_ for _ in ()).throw(AssertionError("it must not run")))
    for title in ("Budget", "Voxling test", "Voxling test 12345", "voxling test 7a9b3c", "Voxling test 7A9B3C and more",
                  "Voxling test 7A9B3G"):
        with pytest.raises(SystemExit):
            mod.main(["--clean-title", title, "--day", DAY.isoformat()])
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "r.json", ("app",), today=TODAY, clean={"title": title, "day": DAY.isoformat(), "at": ""})
    for more in (["--day", "next week"], [], ["--day", DAY.isoformat(), "--only", "pick"], ["--day", DAY.isoformat(), "--at", "7pm"]):
        with pytest.raises(SystemExit):
            mod.main(["--clean-title", "Voxling test 7A9B3C", *more])
    with pytest.raises(ValueError):  # one Teams at a time
        mod.Check(tmp_path / "r.json", ("app", "web"), today=TODAY, clean={"title": "Voxling test 7A9B3C", "day": DAY.isoformat()})
    capsys.readouterr()
    assert mod.main(["--clean-title", "Voxling test 7A9B3C", "--day", DAY.isoformat()]) == 0  # without --real: words only
    said = capsys.readouterr().out
    assert "Voxling test 7A9B3C" in said and "make nothing" in said and "Add --real" in said


def test_a_controls_own_open_is_let_through_for_what_a_press_is_and_no_more(monkeypatch, tmp_path):
    mod = load()
    sent: list[tuple] = []

    class Hands:
        uia = None

        def press(self, item):
            sent.append(("press", item.name))
            return True

        def expand(self, item):
            sent.append(("expand", item.name))
            return True

    monkeypatch.setattr(cc, "READER", Hands)
    monkeypatch.setattr(ch, "HANDS", Hands)
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY)
    title = f"{mod.PREFIX} AB12CD"
    check.events["app"] = {"title": title, "day": DAY.isoformat(), "at": "19:00", "where": "teams", "status": "not made"}
    back = mod._guard_and_time(check)
    try:
        hands = cc.READER()
        week = Element(1, "button", "Week", screen_rect=(700, 5, 60, 30))
        assert hands.expand(week) is False and not sent  # no step is open
        with check.open_step():
            theirs = Element(2, "button", "Budget, 9:00 AM to 10:00 AM", screen_rect=(0, 0, 80, 30))
            assert hands.expand(theirs) is False and hands.press(theirs) is False and not sent  # another event: neither
            for name in ("Chat", "Join", "Send", "Delete", "More options", f"{title}, 7:00 PM to 8:00 PM"):
                item = Element(3, "button", name, screen_rect=(0, 0, 80, 30))
                del sent[:]
                assert hands.expand(item) is hands.press(item), name  # one gate for both
                assert len(sent) in (0, 2), (name, sent)
            del sent[:]
            assert hands.expand(week) is True and hands.press(week) is True
        assert sent == [("expand", "Week"), ("press", "Week")] and check.acts["press_by_open"] >= 1
        assert check.refused[mod.AFTER] == 1 and mod.NO_CLICK not in check.refused
    finally:
        back()


def test_no_click_is_let_through_not_for_the_calendar_button_either(monkeypatch, tmp_path):
    mod = load()
    sent: list[str] = []

    class Hands:
        uia = None

        def click(self, hwnd, item):
            sent.append(item.name)
            return True

    monkeypatch.setattr(cc, "READER", Hands)
    monkeypatch.setattr(ch, "HANDS", Hands)
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY)
    title = f"{mod.PREFIX} AB12CD"
    check.events["app"] = {"title": title, "day": DAY.isoformat(), "at": "19:00", "where": "teams", "status": "not made"}
    back = mod._guard_and_time(check)
    try:
        hands = cc.READER()
        calendar = Element(1, "button", "Calendar", screen_rect=(0, 100, 80, 50))
        assert hands.click(5, calendar) is False and not sent  # no step is open
        with check.open_step():
            for name in ("Save", "Send", "Delete", "New event", "Join", f"{title}, 7:00 PM to 8:00 PM", "Budget, 9:00 AM to 10:00 AM",
                         "Chat", "Next week planning, 9:00 AM to 10:00 AM"):
                assert hands.click(5, Element(2, "button", name, screen_rect=(0, 0, 80, 30))) is False, name
            # the calendar's own controls, which a click was let through for until the third review: none of them now
            assert hands.click(5, calendar) is False
            assert hands.click(5, Element(3, "button", "", automation_id="ef56c0de-36fc-4ef8-b417-3d82ba9d073c")) is False
            assert hands.click(5, Element(4, "button", "Go to next week January 4, 2027")) is False
            assert hands.click(5, Element(5, "button", "Go to previous week December 21, 2026")) is False
            assert hands.click(5, Element(6, "button", "Week")) is False and hands.click(5, Element(7, "menuitem", "Day")) is False
        assert sent == [] and check.acts == {} and "click_sent" not in check.spent and check.trail == []
        assert dict(check.refused) == {mod.NO_CLICK: 16}
    finally:
        back()


# =========================================================================== after the third run against the real Teams
#
# 24 Dec 2026, 18:57: made, found and deleted, and the check ended as if something were left. Its own sentences ("is the
# event X on ...") made the skills look for "event X" first, a whole look for nothing each time; it called a look after
# a make that could not be confirmed a fault; and its look after Delete said "the calendar hides some of that day's
# events" of a "+N more" that the real Teams has in every week.


def test_each_question_of_the_check_is_one_look_and_the_presses_are_told_with_their_seconds(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields")
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    by = {s["step"]: s for s in result["steps"]}
    assert all(s["state"] == "ok" for s in result["steps"]), states(result)
    assert by["app_check_again"]["looks"] == 0 and by["app_check_again"]["facts"]["after"] == "saved"
    assert by["app_look"]["looks"] == 1 and by["app_gone"]["looks"] == 1
    assert by["app_delete"]["looks"] == 2, by["app_delete"]["log"]  # the event before Delete, its place after: no other name
    trail = by["app_delete"]["presses"]
    assert [row[3] for row in trail] == ["own event", "delete", "delete"] and all(row[2] == "press" and row[4] == "ok" for row in trail), trail
    assert all(isinstance(row[0], float) and isinstance(row[1], float) for row in trail) and trail == sorted(trail, key=lambda r: r[0])
    assert [row[3] for row in by["app_make"]["presses"]] == ["save", "next", "next"], by["app_make"]["presses"]  # two weeks on
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and mod.PREFIX not in text  # kinds and seconds, never a name


def test_a_look_right_after_a_make_that_could_not_be_confirmed_is_right_and_its_answer_counts(monkeypatch, tmp_path):
    """The third real run: "unconfirmed" after 12.7 s, and the event on its day three seconds later. Then the check
    right after has to look, and what it finds is the answer."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", shows_on_load=99)  # not while the make looks
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    real = check.step

    async def step(name, *a, **k):
        out = await real(name, *a, **k)
        if name == "app_make":
            desktop.held = None  # and it is there a moment later
        return out

    check.step = step
    result = asyncio.run(mod.run(check))
    got = states(result)
    by = {s["step"]: s for s in result["steps"]}
    assert got["app_make"] == "unconfirmed" and by["app_make"]["facts"]["save"] == "unconfirmed", by["app_make"]
    again = by["app_check_again"]
    assert again["state"] == "ok" and again["facts"]["looked_again"] == 1 and again["facts"]["after"] == "unconfirmed", again
    assert again["facts"]["verified"] is True
    assert got["app_look"] == "ok" and got["app_delete"] == "ok" and got["app_gone"] == "ok", got
    assert desktop.entries == [THEIRS] and result["left_behind"] == []
    assert result["verdict"]["not_ok"] == {"app_make": "unconfirmed"}


def test_a_look_after_an_unconfirmed_make_that_finds_nothing_is_not_ok(monkeypatch, tmp_path):
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", shows_on_load=99)
    wire(Both(desktop), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    by = {s["step"]: s for s in result["steps"]}
    assert by["app_check_again"]["state"] == "unconfirmed" and by["app_check_again"]["facts"]["looked_again"] >= 1
    assert "app_delete" not in by and len(result["left_behind"]) == 1  # never seen: nothing is deleted unseen, and it is named


def test_a_more_that_hides_nothing_of_the_day_does_not_keep_the_check_from_seeing_it_gone(monkeypatch, tmp_path):
    """The real Teams has a "+N more" in every week: over the hours, here. The event has a time of day."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", more_at="above", heads=True)
    desktop_day = DAY

    def more(out, real=desktop._more):  # on the check's own day, which is not the tests' usual one
        import tests.test_teams_calendar as t

        was, t.DAY = t.DAY, desktop_day
        try:
            real(out)
        finally:
            t.DAY = was

    desktop._more = more
    wire(Both(desktop), monkeypatch)
    # with no page from before Delete to go by (as for a question that is asked later): the fold is over the hours
    monkeypatch.setattr(cc, "spot_on", lambda *a, **k: None)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert all(v == "ok" for v in got.values()) and got["app_gone"] == "ok", (got, result["steps"][-1])
    assert result["left_behind"] == [] and desktop.entries == [THEIRS]
    assert any("more all 1 above 1" in line for line in result["steps"][-1]["log"]), result["steps"][-1]["log"]
    assert result["steps"][-1]["facts"]["place_from_before"] is False and result["steps"][-1]["facts"]["by"] != "place"


# =========================================================================== after the fourth run against the real Teams
#
# 24 Dec 2026, 22:54: nine of ten steps ok. In the real Teams' week four names read as "+N more" and none could be
# placed, so no look there could say "not there"; and a new event was not on its week for ten seconds. Before any more
# is guessed, the check tells what is there (--probe: it makes nothing and presses nothing but the Calendar button), and
# whether an event comes with time or with the calendar drawn anew (--watch: the first look after Save only reads).


class Told(Both):
    """Hands that also say what a control is inside of, as the real reader does."""

    def parents(self, item, limit=6):
        if any(cc._asks(item)):  # an answer of a question is in the page, not in the calendar's grid
            return [("group", ""), ("pane", "Private words here")][:limit]
        return [("group", ""), ("button", "Standup with Sam, 9:00 AM to 10:00 AM"), ("group", "Thursday, January 7, 2027"),
                ("list", "Calendar grid"), ("pane", "Private words here")][:limit]


def test_the_probe_reads_the_calendar_makes_nothing_and_presses_nothing(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS, at(TODAY, "09:00", "10:00", "Standup with Sam"), at(TODAY, "09:00", "10:00", "Private words here")],
                    hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    app = Told(window)
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, probe=True)
    result = asyncio.run(mod.run(check))
    got = states(result)
    assert got == {"app_start": "ok", "app_controls": "ok", "app_holds": "ok",
                              "app_calendar": "ok", "app_probe": "ok"}, result["steps"]
    assert window.pressed == [] and window.clicked == [] and window.new is None and len(window.entries) == 3
    assert result["probe"] is True and result["left_behind"] == [] and not result["refused"] and result["asked"] == []
    facts = {s["step"]: s for s in result["steps"]}["app_probe"]["facts"]
    assert facts["view"] == {"unit": "week", "dated": True, "shows_today": True, "next": True, "previous": True}
    assert facts["day_headings"]["n"] == 7 and facts["day_headings"]["in_one_row"] == 7
    assert facts["scrolled"] == "put back" and window.top == 800 and 2 <= len(facts["stops"]) <= mod.STOPS
    found = facts["as_found"]
    # Of the two events at one time only the first shows in a week; the other is behind the "+1 more".
    assert found["events"]["n"] == 1 and found["hours"]["scale"] == 24 and found["hours"]["out_of_view"] > 0
    (more,) = found["more"]
    assert more["role"] == "button" and more["form"] == "+N word" and more["n"] == 1 and more["text"] == "<n> more"
    assert more["goes_on"] == "" and more["column"] == 3 and more["where"] == "in the days" and more["in_view"] is True
    assert more["in_what_scrolls"] is True and more["above_hours_proven"] is False
    assert more["inside_of"] == ["group: unnamed", "button: event", "group: date", "list: words: calendar grid", "pane: 3 word(s)"]
    assert facts["views_the_skill_takes"] == {"day": 0, "work week": 0, "week": 1, "month": 0}
    assert {"role": "button", "name": "week", "words": 1, "in_view": True, "enabled": True, "w": 60, "h": 30,
            "where": "above the days", "taken_as_a_view": True} in facts["toolbar"]
    assert any(t["name"] == "today" and not t["taken_as_a_view"] for t in facts["toolbar"])
    # what would hold a look or one of its clicks: the stand-in's hands tell of no dialog and of no place
    assert facts["dialogs"] is None and facts["windows_named"] == 0 and facts["question_open"] is False
    assert facts["click_place"] == {}
    assert all(len(stop["more"]) <= 1 and "events" in stop for stop in facts["stops"])
    # The tests' Teams lists its events wherever it is scrolled: no stop lists one that was not listed before it.
    assert all(stop["events_not_listed_before"] == 0 and stop["events_no_longer_listed"] == 0 for stop in facts["stops"])
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    for private in ("Budget", "Standup", "Sam", "Private", "words here", "Microsoft Teams", "January", mod.PREFIX):
        assert private not in text, private


def test_the_probe_says_what_would_hold_a_look_and_where_a_click_would_go(monkeypatch, tmp_path):
    """The second review of the click: is a dialog open in the real Teams all the time, is a question, and does its
    page say that the Calendar button is on top at its middle? Asked only; nothing is moved or pressed."""
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, extra=[("window", "Words of a dialog", (300, 200, 500, 300))])
    app = Told(window)
    asked = []
    app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)]
    app.place = lambda item: asked.append(item.name) or (None if item.name == "Calendar" else (item.screen_rect[0] + 3, 5))
    wire(app, monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, probe=True)
    result = asyncio.run(mod.run(check))
    facts = {s["step"]: s for s in result["steps"]}["app_probe"]["facts"]
    assert facts["dialogs"] == 1 and facts["windows_named"] == 1 and facts["question_open"] is False
    assert facts["click_place"]["calendar"].startswith("nowhere") and facts["click_place"]["next"].startswith("edge")
    assert len(asked) == 3 and window.pressed == [] and window.clicked == [] and not result["refused"]
    assert "Words of a dialog" not in (tmp_path / "result.json").read_text(encoding="utf-8")


def test_the_probe_says_what_has_the_shape_of_a_box_and_what_the_page_ends_with(monkeypatch, tmp_path):
    """25 Dec 2026: the real Teams' Calendar view, with nothing open, held every look as "a message or a list over the
    page", and the result could not say what on the page it was. Now the probe does, in kinds, sizes and counts."""
    mod = load()

    def facts_of(tail, name):
        window = Window([THEIRS], hwnd=5, kind="fields", heads=True)
        page = window.page

        def with_tail(hwnd=0, page_only=False):
            out = page(hwnd, page_only)
            out.items += [Element(9000 + n, role, text, rect=rect, screen_rect=rect, ref=(window, f"tail {n}"))
                          for n, (role, text, rect) in enumerate(tail)]
            return out

        window.page = with_tail
        wire(Told(window), monkeypatch)
        check = mod.Check(tmp_path / name, ("app",), today=TODAY, probe=True)
        result = asyncio.run(mod.run(check))
        assert window.pressed == [] and window.clicked == [] and not result["refused"]
        return {s["step"]: s for s in result["steps"]}["app_probe"]["facts"], (tmp_path / name).read_text(encoding="utf-8")

    # what the real page may end with: a menu of one item, in its title bar. The shape of a list, and it holds nothing
    facts, text = facts_of([("menu", "", (1040, 0, 60, 32)), ("menuitem", "Private words of a menu", (1040, 0, 60, 32))], "a.json")
    box = facts["box"]
    assert facts["box_open"] is False and box["held"] is False and box["shape"] == "list" and box["why_not"] == "one item", box
    assert (box["w"], box["h"]) == (60, 32) and box["children"] == {"menuitem": 1} and box["rule_of_25_dec"] is True, box
    assert box["covers"] == {"events": 0, "calendar_controls": 0, "other": 0} and box["same_on_a_second_reading"] is True
    assert box["against_the_days"] == "above" and box["against_the_toolbar"] == "in its row", box
    ends = facts["page_ends_with"]
    assert [e["role"] for e in ends[-2:]] == ["menu", "menuitem"] and ends[-1]["words"] == 5 and ends[-1]["w"] == 60, ends[-2:]
    assert set(ends[-1]) == {"role", "words", "w", "h", "where", "taken_as", "enabled"} and "Private words" not in text
    # a message with its button across next and previous: it holds, and the probe says what it covers
    facts, text = facts_of([("text", "Private words of a message", (150, 6, 300, 12)), ("button", "OK", (150, 20, 120, 30))], "b.json")
    box = facts["box"]
    assert facts["box_open"] is True and box["shape"] == "answers" and box["covers"]["calendar_controls"] >= 2, box
    assert box["children"] == {"button": 1, "text": 1} and box["against_the_toolbar"] == "over" and "Private words" not in text
    # nothing of that shape: an empty answer, and still what the page ends with
    facts, _text = facts_of([], "c.json")
    assert facts["box_open"] is False and facts["box"] == {} and len(facts["page_ends_with"]) == 10


def test_the_probe_says_when_a_scroll_lists_events_that_were_not_listed_before(monkeypatch, tmp_path):
    """A page that makes only the hours it shows: the look's scroll is what finds an event there. Whether the real
    Teams is such a page is what these two counts say."""
    mod = load()
    window = Window([THEIRS, at(TODAY, "22:00", "22:30", "Late one")], hwnd=5, kind="fields", heads=True, virtual=True)
    wire(Both(window), monkeypatch)
    result = asyncio.run(mod.run(mod.Check(tmp_path / "result.json", ("app",), today=TODAY, probe=True)))
    facts = {s["step"]: s for s in result["steps"]}["app_probe"]["facts"]
    assert facts["scrolled"] == "put back" and window.pressed == []
    found, stops = facts["as_found"]["events"]["n"], facts["stops"]
    assert found == len([e for e in window.entries if e[1] == TODAY and 8 * 60 <= e[2] < 17 * 60])  # what 08:00 to 17:00 shows
    assert max(stop["events_not_listed_before"] for stop in stops) == 1  # the one at 22:00, once its hour is in view
    assert max(stop["events_no_longer_listed"] for stop in stops) == found
    assert "Late one" not in (tmp_path / "result.json").read_text(encoding="utf-8")


def test_the_probe_opens_the_calendar_view_with_its_button_and_goes_to_no_other_day(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, at=TODAY + timedelta(days=21))
    window.showing = False  # Teams shows its chat
    wire(Both(window), monkeypatch)
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, probe=True)
    result = asyncio.run(mod.run(check))
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_holds": "ok",
                              "app_calendar": "ok", "app_probe": "ok"}
    assert window.pressed == ["Calendar"] and window.clicked == [] and window.at == TODAY + timedelta(days=21)
    facts = {s["step"]: s for s in result["steps"]}["app_probe"]["facts"]
    assert facts["view"]["shows_today"] is False and facts["view"]["unit"] == "week"


def test_in_a_run_that_only_reads_the_guard_lets_nothing_through_but_the_calendar_button(monkeypatch, tmp_path):
    from voxling.skills import web

    mod = load()
    sent: list[tuple] = []

    class Hands:
        uia = None

        def press(self, item):
            sent.append(("press", item.name))
            return True

        def click(self, hwnd, item):
            sent.append(("click", item.name))
            return True

        def leave(self, item):
            sent.append(("leave", item.name))

        def fill(self, item, text):
            sent.append(("fill", item.name))

    monkeypatch.setattr(cc, "READER", Hands)
    monkeypatch.setattr(ch, "HANDS", Hands)
    for name in ("LAUNCH",):
        monkeypatch.setattr(events.browsers, name, lambda *a: (sent.append(("launch", a[-1])), (True, "Opened"))[1])
    monkeypatch.setattr(web, "OPENER", lambda uri: (sent.append(("open", uri)), (True, "Opened"))[1])
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: (sent.append(("in teams", uri)), (True, ""))[1])
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY, probe=True)
    back = mod._guard_and_time(check)
    try:
        hands = cc.READER()
        calendar = Element(1, "button", "Calendar", screen_rect=(0, 100, 80, 50))
        with check.open_step():
            for n, name in enumerate(("Go to next week January 4, 2027", "Go to previous week", "Week", "Day", "Today",
                                      "New event", "Save", "Delete", "Budget, 9:00 AM to 10:00 AM", "More options")):
                item = Element(10 + n, "button", name, screen_rect=(0, 0, 80, 30))
                assert hands.press(item) is False and hands.click(5, item) is False, name
            hands.leave(calendar)
            assert sent == []
            assert hands.press(calendar) is True and hands.click(5, calendar) is False
            assert hands.press(Element(3, "link", "Calendar", screen_rect=(300, 400, 80, 20))) is False  # one in a message
            assert hands.parents(calendar) == []  # hands that do not tell
            # No form is opened, by a link either, and nothing is typed, whatever the step allows.
            check.may_fill, check.step_open = True, mod.STEP.get()
            form = "https://teams.microsoft.com/v2/#/l/meeting/new?subject=x"
            assert events.browsers.LAUNCH(None, form)[0] is False and web.OPENER("msteams:/l/meeting/new?subject=x")[0] is False
            assert events.OPEN_IN_TEAMS("msteams:/l/meeting/new?subject=x", "AppX")[0] is False
            assert hands.fill(Element(30, "field", "Add title"), "anything") is None
        assert sent == [("press", "Calendar")]
        assert check.refused[mod.PROBE_ONLY] == 14 and check.refused[mod.NO_CLICK] == 11 and "form_link" not in check.acts
        assert mod.NOT_CALENDAR not in check.refused  # a click is refused as a click, before what it is for is asked
    finally:
        back()


def test_of_a_name_only_the_words_of_the_fixed_list_are_ever_written():
    mod = load()
    assert mod._spelled(mod._tokens("+2 more events below")) == "<n> more events below"
    assert mod._spelled(mod._tokens("3 more on Thursday with Zed")) == "<n> more on <weekday> with ?"
    assert mod._spelled(mod._tokens("+12 más")) == "<n> mas"
    assert mod.name_kind("button", "Budget with Sam, 9:00 AM to 10:00 AM", TODAY) == "event"
    assert mod.name_kind("text", "Thursday, January 7, 2027", TODAY) == "date"
    assert mod.name_kind("text", "7 PM", TODAY) == "hour"
    assert mod.name_kind("button", "+2 more", TODAY) == "more"
    assert mod.name_kind("group", "", TODAY) == "unnamed"
    assert mod.name_kind("list", "Calendar grid, week view", TODAY) == "words: calendar grid week view"
    assert mod.name_kind("group", "Lunch with Sam on January 7", TODAY) == "6 word(s), with a date"
    assert mod.name_kind("group", "Secret project", TODAY) == "2 word(s)"

    def page(*items):
        return SimpleNamespace(items=[Element(n, role, name, screen_rect=rect) for n, (role, name, rect) in enumerate(items, 1)],
                               offscreen=set(), scrollers=[])

    tools = mod.tool_facts(page(("button", "Switch your calendar view", (700, 5, 60, 30)),
                                ("combobox", "Week", (800, 5, 60, 30)),
                                ("button", "Week of the secret launch", (100, 300, 200, 30)),
                                ("button", "Weekly sync, 9:00 AM to 10:00 AM", (100, 400, 200, 30)),
                                ("text", "Week", (800, 12, 40, 16)), ("text", "Day shift notes", (100, 500, 200, 16)),
                                ("row", "Week view filter", (0, 600, 200, 30)),
                                ("button", "Go to next week January 4, 2027", (300, 5, 30, 30)),
                                ("text", "Thursday, January 7, 2027", (500, 62, 100, 16)),
                                ("text", "Friday, January 8, 2027", (640, 62, 100, 16))), TODAY)
    assert [(t["role"], t["name"], t["where"]) for t in tools] == [
        ("button", "switch your calendar view", "above the days"), ("combobox", "week", "above the days"),
        ("button", "has: week", "left of the days"), ("text", "week", "above the days")]
    assert tools[2]["words"] == 5 and tools[1]["taken_as_a_view"] is True and tools[0]["taken_as_a_view"] is False

    folded = page(("button", "2 more events below", (510, 880, 80, 16)), ("text", "Thursday, January 7, 2027", (500, 62, 100, 16)),
                  ("text", "Friday, January 8, 2027", (640, 62, 100, 16)), ("button", "وَ 3 المزيد", (20, 300, 50, 16)),
                  ("button", "+1 more with Zed", (650, 0, 0, 0)))
    folded.scrollers = [Element(90, "group", "", screen_rect=(100, 100, 1000, 800))]
    first, second, third = mod.fold_facts(folded, SimpleNamespace(), TODAY)
    assert (first["form"], first["n"], first["text"], first["goes_on"], first["column"]) == ("N word", 2, "<n> more", "events below", 0)
    assert first["where"] == "in the days" and first["edge"] == "bottom" and first["in_what_scrolls"] is True
    assert "inside_of" not in first and "against_scale" not in first  # hands that do not tell; no hour scale was read
    assert (second["form"], second["n"], second["where"], second["column"]) == ("word N", 3, "left of the days", -1)
    assert (third["form"], third["goes_on"], third["where"], third["w"]) == ("+N word", "with ?", "no place", 0)
    assert "zed" not in str([first, second, third]).casefold() and "secret" not in str(tools).casefold()


def test_with_watch_the_first_look_after_save_only_reads_and_the_waits_are_put_back(monkeypatch, tmp_path):
    mod = load()
    monkeypatch.setattr(mod, "WATCH_S", 0.3)
    window = Window([THEIRS], hwnd=5, kind="fields", shows_on_load=2)
    wire(Both(window), monkeypatch)
    was = cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S
    seen: list[tuple] = []
    look = cc.look
    monkeypatch.setattr(cc, "look", lambda *a, **k: (seen.append((cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S)),
                                                     look(*a, **k))[1])
    check = mod.Check(tmp_path / "result.json", ("app",), today=TODAY, watch=True)
    result = asyncio.run(mod.run(check))
    assert (cc.FRESH_TURN, cc.FRESH_S, ef.LOOK_S, events.TOTAL_S) == was and cc.FRESH_TURN is True
    assert set(seen) == {(False, 0.6, 2.8, was[3] + 0.3)}  # while it ran: no turn, and the job had the watch's time more
    got = states(result)
    assert all(v == "ok" for v in got.values()), (got, [s for s in result["steps"] if s["state"] != "ok"])
    assert result["watch"] == {"seconds": 0.3} and result["left_behind"] == [] and window.entries == [THEIRS]
    made = {s["step"]: s for s in result["steps"]}["app_make"]
    watch = [line.split("calendar watch: ")[1] for line in made["log"] if "calendar watch:" in line]
    first_look = next(line for line in made["log"] if "calendar look:" in line)
    # The first look went to the event's week (two presses) and then only read: the event did not show there.
    assert "reloads off" in first_look and "unknown" not in first_look and watch[0].count(">") == 2 and "+" not in watch[0]
    assert made["looks"] == 3 and watch[-1].rstrip().endswith("+2")  # found once the week was left and come back to


def test_probe_goes_with_neither_clean_nor_watch_and_without_real_it_only_prints(monkeypatch, tmp_path, capsys):
    mod = load()
    monkeypatch.setattr(mod, "run", lambda check: (_ for _ in ()).throw(AssertionError("it must not run")))
    for bad in (["--probe", "--watch"], ["--probe", "--clean-title", f"{mod.PREFIX} AB12CD", "--day", "2027-01-07"],
                ["--watch", "--clean-title", f"{mod.PREFIX} AB12CD", "--day", "2027-01-07"], ["--probe", "--only", "pick"]):
        with pytest.raises(SystemExit):
            mod.main(bad)
    capsys.readouterr()
    assert mod.main(["--probe", "--only", "app"]) == 0
    said = capsys.readouterr().out
    assert "read the Calendar view (app), make nothing, press nothing but the Calendar button" in said and "--watch" in said
    for clash in ({"probe": True, "watch": True}, {"probe": True, "clean": {"title": f"{mod.PREFIX} AB12CD", "day": "2027-01-07"}},
                  {"watch": True, "clean": {"title": f"{mod.PREFIX} AB12CD", "day": "2027-01-07"}}):
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "r.json", ("app",), today=TODAY, **clash)


# --------------------------------------------------------------------------- the first real run in a browser (24 Dec 2026)
#
# It pressed New event in the tab, read no form there, and left what had opened; it said "not there" with one event of
# its own title on the page; and nothing said which tab a look had read. The check now writes where its own title was
# seen and which tab was in front after every step, and ``--probe-new`` presses New event once in a tab the check
# opened itself, writes what showed, and shuts it with its one button for that.


class Shuts(Window):
    """Its new-event form has a Close button. ``asks``: Close asks whether to discard, and the form stays."""

    asks = False
    asked = False

    def _form(self):
        rows = super()._form()
        rows.append(("button", "Close", "", (900, 60, 60, 30), "close form"))
        if self.asked:
            rows += [("text", "Discard changes?", "", (500, 300, 200, 30), "question"),
                     ("button", "Discard", "", (500, 350, 80, 30), "discard"),
                     ("button", "Keep editing", "", (600, 350, 100, 30), "keep")]
        return rows

    def press(self, item):
        ref = item.ref[1] if isinstance(item.ref, tuple) else ""
        if ref == "close form":
            self.pressed.append("Close")
            if self.asks:
                self.asked = True
            else:
                self.new = None
            return True
        assert ref not in ("discard", "keep"), "a question the form asks is not answered"
        return super().press(item)


def probe_pc(monkeypatch, tab):
    desktop = Window([THEIRS], hwnd=5, kind="fields")
    app = Pc(desktop, tab)
    wire(app, monkeypatch)
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", app.start_teams)
    return app


def probe_new(mod, tmp_path, **more):
    check = mod.Check(tmp_path / "result.json", ("web",), "chrome", today=TODAY, probe=True, probe_new=True, **more)
    result = asyncio.run(mod.run(check))
    return result, {s["step"]: s for s in result["steps"]}


def test_probe_new_presses_new_event_once_in_its_own_tab_says_what_showed_and_shuts_it(monkeypatch, tmp_path):
    mod = load()
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = probe_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    assert states(result)["web_probe_new"] == "ok", steps["web_probe_new"]
    facts = steps["web_probe_new"]["facts"]
    assert tab.pressed == ["new event", "Close"] and tab.new is None and tab.entries == [THEIRS], tab.pressed
    assert facts["pressed"] is True and facts["shut"] == "shut" and "left" not in facts, facts
    after = facts["after"]
    assert after["fields"] >= 2 and after["shut_like"] == 1 and after["save_like"] == 1 and after["new"] >= 4, after
    assert after["read_as_form"] and after["where"] in ("pane", "new page", "dialog") and after["form_open"] is True, after
    assert not any("new-event form" in what for what in result.get("left_open", [])) and not result["refused"]
    assert result["left_behind"] == [] and result["probe_new"] is True and not app.launched
    text = (tmp_path / "result.json").read_text(encoding="utf-8")
    assert "Budget" not in text and "Compose" not in text and "Close" not in text  # kinds and counts, no names


class Home(Pc):
    """Teams in a browser as the real one opens: its own address shows another view than the calendar, and its
    Calendar button takes a press and does nothing (25 Dec 2026: the view opened by the one click that was sent
    then). ``takes``: this Teams shows its calendar for the Calendar's own address."""

    def __init__(self, desktop, tab, takes=True):
        super().__init__(desktop, tab)
        self.takes = takes
        tab.showing, tab.dead_calendar = False, True

    def launch(self, browser, url):
        if url == load().calendar_address():
            self.homes.append(url)
            self.teams_tab, self.tab.showing = True, self.takes
            return True, "Opened"
        return super().launch(browser, url)


def home_pc(monkeypatch, tab, **kw):
    app = Home(Window([THEIRS], hwnd=5, kind="fields"), tab, **kw)
    wire(app, monkeypatch)
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", app.start_teams)
    return app


def test_with_no_click_a_teams_tab_that_opens_on_another_view_never_gets_to_new_event(monkeypatch, tmp_path):
    """What --probe-new meets now: the tab opens on Teams' home, the Calendar button does nothing for a press, no
    click is sent, so the Calendar view is not shown and New event is never pressed."""
    mod = load()
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = home_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    assert states(result)["web_calendar"] == "failed" and "web_probe_new" not in steps, states(result)
    assert "without clicking" in steps["web_calendar"]["facts"]["why"] and tab.pressed == ["Calendar"] and tab.clicked == []
    assert app.homes == [events.TEAMS_WEB.split("#")[0]] and steps["web_start"]["facts"]["address"] == "home"


def test_the_probe_opens_its_own_tab_at_the_calendars_address_and_says_whether_that_showed_it(monkeypatch, tmp_path):
    mod = load()
    address = mod.calendar_address()
    assert address == "https://teams.microsoft.com/v2/#/l/entity/ef56c0de-36fc-4ef8-b417-3d82ba9d073c/calendar"
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = home_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path, calendar_address=True)
    assert states(result) == {"web_start": "ok", "web_controls": "ok", "web_holds": "ok", "web_calendar": "ok", "web_probe": "ok",
                              "web_probe_new": "ok"}, states(result)
    assert app.homes == [address] and steps["web_start"]["facts"]["address"] == "calendar"
    shown = steps["web_calendar"]
    assert shown["facts"]["by_address"] is True and shown["facts"]["state"] == "shown" and not shown.get("acts"), shown
    assert tab.pressed == ["new event", "Close"] and tab.clicked == [] and not result["refused"], tab.pressed
    assert result["version"] == 23 and result["left_behind"] == []
    # a Teams that shows its home for that address too: said, and nothing more than the Calendar button is pressed
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = home_pc(monkeypatch, tab, takes=False)
    result, steps = probe_new(mod, tmp_path, calendar_address=True)
    shown = steps["web_calendar"]
    assert shown["state"] == "failed" and shown["facts"]["by_address"] is False and "web_probe_new" not in steps, shown
    assert tab.pressed == ["Calendar"] and tab.clicked == []
    # ... and one whose Calendar button does open the view for a press: shown, and not by the address
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = home_pc(monkeypatch, tab, takes=False)
    tab.dead_calendar = False
    result, steps = probe_new(mod, tmp_path, calendar_address=True)
    shown = steps["web_calendar"]
    assert shown["state"] == "ok" and shown["facts"]["by_address"] is False and shown["acts"] == {"press": 1}, shown


def test_the_calendars_address_is_opened_only_by_a_probe_in_a_tab_of_its_own(monkeypatch, tmp_path, capsys):
    mod = load()
    opened: list = []
    monkeypatch.setattr(ch, "HANDS", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cc, "READER", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(events.browsers, "LAUNCH", lambda b, url: (opened.append(url), (True, ""))[1])
    address = mod.calendar_address()
    for how, parts, lets in (({}, ("web",), False), ({"probe": True}, ("web",), False), ({"watch": True}, ("web",), False),
                             ({"probe": True, "calendar_address": True}, ("web",), True)):
        check = mod.Check(tmp_path / "r.json", parts, "chrome", today=TODAY, **how)
        back = mod._guard_and_time(check)
        try:
            with check.open_step():
                assert events.browsers.LAUNCH(None, address)[0] is lets, how
                assert events.browsers.LAUNCH(None, address.replace("/calendar", "/chat"))[0] is False
            assert events.browsers.LAUNCH(None, address)[0] is False  # after its step
        finally:
            back()
    assert opened == [address]
    for bad in ({"probe": False}, {"probe": True, "parts": ("app",)}, {"probe": True, "use_open_tab": True}):
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "x.json", bad.get("parts", ("web",)), today=TODAY, probe=bad["probe"], calendar_address=True,
                      use_open_tab=bad.get("use_open_tab", False))
    for argv in (["--calendar-address"], ["--probe", "--calendar-address", "--only", "app"],
                 ["--probe", "--calendar-address", "--only", "web", "--use-open-tab"], ["--calendar-address", "--only", "web"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    capsys.readouterr()
    assert mod.main(["--probe", "--calendar-address", "--probe-new", "--only", "web"]) == 0  # without --real it only prints
    assert "Its own tab is opened at the Calendar's address" in capsys.readouterr().out and opened == [address]


def test_probe_new_answers_no_question_of_the_form_and_names_what_it_left(monkeypatch, tmp_path):
    mod = load()
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    tab.asks = True
    probe_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    facts = steps["web_probe_new"]["facts"]
    assert steps["web_probe_new"]["state"] == "left_open" and facts["shut"] == "asked something", facts
    assert tab.pressed == ["new event", "Close"] and tab.new is not None  # one press each, and nothing after
    assert any("it asked something, which was not answered" in what for what in result["left_open"]), result["left_open"]


def test_probe_new_leaves_a_form_with_no_one_button_that_shuts_it_and_names_it(monkeypatch, tmp_path):
    mod = load()
    tab = Window([THEIRS], hwnd=9, kind="fields")  # its form has Save, and nothing that shuts it
    probe_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    facts = steps["web_probe_new"]["facts"]
    assert steps["web_probe_new"]["state"] == "left_open" and facts["shut"].startswith("not tried: 0 buttons"), facts
    assert tab.pressed == ["new event"] and tab.new is not None  # no Save, and nothing typed: it is as Teams opened it
    assert any("no one button that shuts it" in what for what in result["left_open"]), result["left_open"]


def test_probe_new_presses_nothing_in_a_tab_that_was_open_before(monkeypatch, tmp_path):
    mod = load()
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    app = probe_pc(monkeypatch, tab)
    app.teams_tab = True  # Teams is in front in the browser before the run: the user's own tab
    result, steps = probe_new(mod, tmp_path, use_open_tab=True)
    assert steps["web_probe_new"]["state"] == "skipped" and steps["web_probe_new"]["facts"]["pressed"] is False, steps["web_probe_new"]
    assert "new event" not in tab.pressed and tab.new is None


def test_without_probe_new_the_probe_presses_no_new_event_and_the_guard_lets_no_other_press_through(monkeypatch, tmp_path):
    mod = load()
    tab = Shuts([THEIRS], hwnd=9, kind="fields")
    probe_pc(monkeypatch, tab)
    check = mod.Check(tmp_path / "result.json", ("web",), "chrome", today=TODAY, probe=True)
    result = asyncio.run(mod.run(check))
    assert "web_probe_new" not in states(result) and "new event" not in tab.pressed
    # the two controls of --probe-new go through once each, and Save never
    check = mod.Check(tmp_path / "r2.json", ("web",), "chrome", today=TODAY, probe=True, probe_new=True)
    guard = mod.Guard(check, SimpleNamespace(press=lambda item: True))
    new, save = Element(1, "button", "New event"), Element(2, "button", "Save")
    check.probe_pass[:] = [new, save]
    with check.open_step():
        assert guard.press(new) is True and guard.press(new) is False  # once
        assert guard.press(save) is False and guard.press(Element(3, "button", "New event")) is False


def test_probe_new_goes_only_with_probe_and_in_the_browser(monkeypatch, tmp_path, capsys):
    mod = load()
    for bad in ({"probe": False}, {"probe": True, "parts": ("app",)}, {"probe": True, "parts": ("app", "web")}):
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "r.json", bad.get("parts", ("web",)), today=TODAY, probe=bad["probe"], probe_new=True)
    for argv in (["--probe-new"], ["--probe", "--probe-new", "--only", "app"], ["--probe-new", "--only", "web"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    capsys.readouterr()
    assert mod.main(["--probe", "--probe-new", "--only", "web"]) == 0  # without --real it only prints
    assert "New event once in the tab it opened itself" in capsys.readouterr().out


# -- the check's own look after Delete, on a week that folds events away (the real Teams, every run of 24 and 25 Dec)


FOLD = ("button", "+2 more", (100 + 1 * 142 + 20, 300, 60, 16))  # among the hours; this week has no Day view to go to


def test_the_checks_own_look_after_delete_says_gone_on_a_week_that_folds_events_away(monkeypatch, tmp_path):
    """25 Dec 2026, the real Teams, four runs: the delete's own look said "absent (step place)" and the check's own look
    right after it "unknown" (more on_day 4, folded week, day_view none): it had no page from before Delete to compare
    with. Now it has the one of its own look before Delete."""
    mod = load()
    desktop = Window([THEIRS], hwnd=5, kind="fields", extra=(FOLD,))
    wire(Both(desktop), monkeypatch)
    result = asyncio.run(mod.run(mod.Check(tmp_path / "result.json", ("app",), today=TODAY)))
    got, by = states(result), {s["step"]: s for s in result["steps"]}
    assert got["app_look"] == "ok" and got["app_delete"] == "ok", (got, by["app_delete"])
    assert by["app_look"]["facts"]["place_kept"] is True
    assert got["app_gone"] == "ok" and by["app_gone"]["facts"]["by"] == "place", by["app_gone"]
    assert by["app_gone"]["facts"]["place_from_before"] is True and result["left_behind"] == []
    assert desktop.entries == [THEIRS] and THEIRS[0] not in (tmp_path / "result.json").read_text(encoding="utf-8")


def test_the_checks_look_after_delete_stays_not_known_when_the_page_from_before_proves_nothing(monkeypatch, tmp_path):
    """No guess that a fold does not hold it: when one more event is folded away after Delete than before (the check's
    own event may be the one), or another event left the page, the look says "not known" as before."""
    mod = load()
    for what in ("one more is folded", "another event left"):
        desktop = Window([THEIRS], hwnd=5, kind="fields", extra=(FOLD,))
        wire(Both(desktop), monkeypatch)
        check = mod.Check(tmp_path / f"{what[:3]}.json", ("app",), today=TODAY)
        step = check.step

        async def stepped(name, *a, _step=step, _what=what, _desktop=desktop, **kw):
            if name == "app_gone":  # between the delete and the check's own look
                if _what == "one more is folded":
                    _desktop.extra = (("button", "+3 more", FOLD[2]),)
                else:
                    _desktop.entries[:] = []
            return await _step(name, *a, **kw)

        check.step = stepped
        result = asyncio.run(mod.run(check))
        by = {s["step"]: s for s in result["steps"]}
        assert by["app_look"]["facts"]["place_kept"] is True and by["app_gone"]["state"] == "unknown", (what, by["app_gone"])
        assert by["app_gone"]["facts"]["place_from_before"] is True and by["app_gone"]["facts"]["by"] != "place"
        assert len(result["left_behind"]) == 1, result["left_behind"]  # named: it may still be there


def test_the_page_from_before_is_only_kept_for_one_event_in_view_on_a_page_that_can_prove_something():
    title = "Voxling test 7A9B3C"

    def kept(*entries, twice=False, **kw):
        window = Window([*entries], hwnd=5, kind="fields", at=DAY, **kw)
        window.top = top[0]
        app = App(window)
        page = app.page(5)
        if twice:  # one more of that title and start, drawn beside the first as a calendar draws two at one time
            first = next(i for i in page.items if title in i.name)
            x, y, w, h = first.screen_rect
            page.items.append(Element(9000, first.role, first.name, rect=(x + w + 4, y, w, h), screen_rect=(x + w + 4, y, w, h)))
        return cc.spot_on(app, page, TODAY, title, DAY, "19:00")

    top = [1500]  # the evening is in view
    spot = kept(THEIRS, own(), extra=(FOLD,))
    assert spot is not None and spot.title == title and sum(spot.others.values()) == 1 and spot.hidden == 2
    top[0] = 800
    assert kept(THEIRS, own(), extra=(FOLD,)) is None  # the event is not in view: its place is not known
    top[0] = 1500
    assert kept(THEIRS) is None  # not on the page
    assert kept(THEIRS, own(), twice=True) is None  # two of that title and start: which one would be gone?
    assert kept(own()) is None  # no other event: an empty calendar and one that is loading look the same
    assert kept(THEIRS, own(), showing=False) is None  # no calendar
    assert kept(THEIRS, own(start="18:00", end="19:00")) is None  # another start than the one that was made


# -- --from-another-view: the Calendar's own link, tried from a view that is not the calendar (25 Dec 2026: the real
#    Teams came up on its Calendar view again after its window was shut, so the link had nothing to show)


def away_run(mod, window, monkeypatch, tmp_path, name="r.json"):
    monkeypatch.setattr(mod, "AWAY_S", 0.1)
    wire(Told(window), monkeypatch)
    check = mod.Check(tmp_path / name, ("app",), today=TODAY, probe=True, from_another_view=True)
    result = asyncio.run(mod.run(check))
    assert window.pressed == [] or window.pressed == ["Calendar"], window.pressed  # at most the Calendar button's own action
    assert window.clicked == [] and window.new is None and window.entries == [THEIRS] and not result["refused"]
    return result, {s["step"]: s for s in result["steps"]}


def test_from_another_view_the_app_is_taken_off_its_calendar_by_a_link_and_the_calendar_link_is_tried_from_there(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_view_links=("calls",), takes_calendar_link=True)
    result, steps = away_run(mod, window, monkeypatch, tmp_path)
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_holds": "ok", "app_away": "ok", "app_calendar": "ok",
                              "app_probe": "ok"}, states(result)
    left, shown = steps["app_away"], steps["app_calendar"]
    assert left["acts"] == {"view_link": 1} and left["facts"]["was"] == "calendar" and left["facts"]["by"] == "calls"
    assert left["facts"]["left_the_calendar"] is True and left["facts"]["calendar_button"] is True
    assert [(one["view"], one["sent"], one["calendar_gone"]) for one in left["facts"]["links"]] == [("calls", True, True)]
    # ... and then what --calendar-link does: the Calendar's own link, and how the view came to show, after how long
    assert shown["acts"] == {"calendar_link": 1} and shown["facts"]["calendar_link"] == "view"
    assert shown["facts"]["calendar_way"] == "link" and shown["facts"]["state"] == "shown" and shown["facts"]["show_s"] >= 0
    assert window.view_links == [dict(mod.OTHER_VIEWS)["calls"]] and window.calendar_links == [cc.CALENDAR_LINK]
    assert window.pressed == [] and "left_open" not in result and "left_as" not in result and result["version"] == 23


def test_from_another_view_takes_the_second_link_when_teams_does_nothing_for_the_first(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_view_links=("files",), takes_calendar_link=True)
    result, steps = away_run(mod, window, monkeypatch, tmp_path)
    left = steps["app_away"]["facts"]
    assert [(one["view"], one["calendar_gone"]) for one in left["links"]] == [("calls", False), ("files", True)], left
    assert left["by"] == "files" and steps["app_away"]["acts"] == {"view_link": 2} and steps["app_calendar"]["state"] == "ok"


def test_from_another_view_ends_when_teams_stays_on_its_calendar_and_hands_no_calendar_link(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_calendar_link=True)
    result, steps = away_run(mod, window, monkeypatch, tmp_path)
    assert states(result) == {"app_start": "ok", "app_controls": "ok", "app_holds": "ok", "app_away": "failed"}, states(result)
    left = steps["app_away"]["facts"]
    assert left["left_the_calendar"] is False and "stayed on its Calendar view" in left["why"], left
    assert len(window.view_links) == 2 and window.calendar_links == [] and window.pressed == []


def test_from_another_view_one_reading_without_a_calendar_is_not_believed(monkeypatch, tmp_path):
    """A page that is drawn anew has no calendar for a moment: Teams did nothing for the link, and the Calendar's own
    link would be "tried" on a calendar that never left."""
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_calendar_link=True)
    link, page = window.link, window.page
    blank = {"reads": 0}

    def blinks(uri):
        link(uri)
        window.showing, blank["reads"] = False, 1

    def read(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        if blank["reads"]:
            blank["reads"] -= 1
            if not blank["reads"]:
                window.showing = True
        return out

    window.link, window.page = blinks, read
    result, steps = away_run(mod, window, monkeypatch, tmp_path)
    left = steps["app_away"]["facts"]
    assert steps["app_away"]["state"] == "failed" and [one["calendar_gone"] for one in left["links"]] == [False, False], left
    assert "app_calendar" not in steps and window.calendar_links == []


def test_from_another_view_a_message_of_teams_for_the_link_is_told_and_nothing_more_is_handed(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True)
    link = window.link

    def with_a_message(uri):
        link(uri)
        window.extra = [("window", "Private words of an error", (300, 200, 500, 300))]

    window.link = with_a_message
    monkeypatch.setattr(mod, "AWAY_S", 0.1)
    app = Told(window)
    app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)] if window.extra else []
    wire(app, monkeypatch)
    result = asyncio.run(mod.run(mod.Check(tmp_path / "r.json", ("app",), today=TODAY, probe=True, from_another_view=True)))
    assert states(result)["app_away"] == "failed" and "app_calendar" not in states(result)
    left = {s["step"]: s for s in result["steps"]}["app_away"]["facts"]
    assert left["links"] == [{"view": "calls", "sent": True, "s": left["links"][0]["s"], "message": "dialog"}], left
    assert len(window.view_links) == 1 and window.calendar_links == [] and window.pressed == [] and window.clicked == []
    assert result["left_open"] == ["a message of Teams, shown after its link for the calls view: it is still open, and "
                                   "nothing was pressed in it"]
    assert "Private words" not in (tmp_path / "r.json").read_text(encoding="utf-8")


def test_from_another_view_says_so_when_the_calendar_does_not_come_back(monkeypatch, tmp_path):
    """Teams takes the link for its Calls and does nothing for the Calendar's, and its button does nothing either."""
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_view_links=("calls",), dead_calendar=True)
    result, steps = away_run(mod, window, monkeypatch, tmp_path)
    shown = steps["app_calendar"]
    assert shown["state"] == "failed" and shown["facts"]["calendar_link"] == "same" and shown["facts"]["state"] == "not shown"
    assert shown["facts"]["calendar_ways"] == "press:same+toggle:refused+select:refused+open:refused" and "without clicking" in shown["facts"]["why"], shown["facts"]
    assert result["left_as"] == ["the Teams app shows another view than the Calendar it showed before"]
    assert "app_probe" not in steps and window.pressed == ["Calendar"]


def test_from_another_view_hands_no_link_when_another_view_shows_already_or_something_is_open(monkeypatch, tmp_path):
    mod = load()
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, showing=False, takes_calendar_link=True)
    result, steps = away_run(mod, window, monkeypatch, tmp_path, "a.json")
    assert steps["app_away"]["facts"]["was"] == "another view already" and window.view_links == []
    assert steps["app_calendar"]["facts"]["calendar_link"] == "view" and not steps["app_away"].get("acts")
    # another window of Teams (a meeting, a call): no link at all
    window = Window([THEIRS], hwnd=5, kind="fields", heads=True, takes_view_links=("calls",))
    monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(7, True)}))
    result, steps = away_run(mod, window, monkeypatch, tmp_path, "b.json")
    assert steps["app_away"]["state"] == "failed" and steps["app_away"]["facts"]["held"] == "window"
    assert window.view_links == [] and window.calendar_links == []


def test_a_link_for_another_view_is_refused_in_every_other_run_and_outside_its_own_step(monkeypatch, tmp_path, capsys):
    mod = load()
    from voxling.skills import web
    sent: list = []
    monkeypatch.setattr(ch, "HANDS", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cc, "READER", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(events.browsers, "LAUNCH", lambda b, url: (sent.append(url), (True, ""))[1])
    monkeypatch.setattr(web, "OPENER", lambda uri: (sent.append(uri), (True, ""))[1])
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: (sent.append(uri), (True, ""))[1])
    calls, files = (uri for _name, uri in mod.OTHER_VIEWS)
    runs = ({}, {"probe": True}, {"probe": True, "calendar_link": True}, {"watch": True},
            {"clean": {"title": "Voxling test 0A1B2C", "day": "2027-01-08", "at": ""}})
    for n, how in enumerate(runs):
        check = mod.Check(tmp_path / f"r{n}.json", ("app",), today=TODAY, **how)
        back = mod._guard_and_time(check)
        try:
            with check.open_step():
                check.away_open = True  # even so: the run was not asked to
                assert events.OPEN_IN_TEAMS(calls, "AppX")[0] is False and web.OPENER(files)[0] is False
                assert events.browsers.LAUNCH(None, calls)[0] is False
            assert check.refused[mod.OTHER_VIEW] == 3 and "view_link" not in check.acts, (how, check.refused)
        finally:
            back()
    # the run that was asked to: only in its own step, only to the new Teams itself, and each link once
    check = mod.Check(tmp_path / "r.json", ("app",), today=TODAY, probe=True, from_another_view=True)
    back = mod._guard_and_time(check)
    try:
        with check.open_step():
            assert events.OPEN_IN_TEAMS(calls, "AppX")[0] is False  # not the step for it
            check.away_open = True
            assert events.OPEN_IN_TEAMS(calls, "AppX")[0] is True and events.OPEN_IN_TEAMS(calls, "AppX")[0] is False
            assert web.OPENER(files)[0] is False and events.browsers.LAUNCH(None, files)[0] is False
            # no other link of Teams' own, to the app or to Windows: a chat, a call, another app's view
            for other in (calls.replace("calls", "chat"), "msteams:/l/chat/0/0", "msteams:/l/call/0/0"):
                assert events.OPEN_IN_TEAMS(other, "AppX")[0] is False and web.OPENER(other)[0] is False, other
        assert events.OPEN_IN_TEAMS(files, "AppX")[0] is False  # after its step
        assert sent == [calls] and check.acts == {"view_link": 1} and check.refused[mod.OTHER_VIEW] == 11, (sent, check.refused)
    finally:
        back()
    # no link of a conversation's view is among them: a chat that is opened can tell its sender that it was read
    assert [name for name, _uri in mod.OTHER_VIEWS] == ["calls", "files"]
    assert all(uri.startswith("msteams:/l/entity/") and "chat" not in uri and "?" not in uri for uri in mod.VIEW_LINKS)
    # the flag: with --probe and the app only; without --real it only prints
    for bad in ({"probe": False}, {"probe": True, "parts": ("web",)}, {"probe": True, "parts": ("app", "web")}):
        with pytest.raises(ValueError):
            mod.Check(tmp_path / "x.json", bad.get("parts", ("app",)), today=TODAY, probe=bad["probe"], from_another_view=True)
    for argv in (["--from-another-view"], ["--probe", "--from-another-view", "--only", "web"], ["--probe", "--from-another-view"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    capsys.readouterr()
    assert mod.main(["--probe", "--from-another-view", "--only", "app"]) == 0
    assert "its own link for another view (Calls, then Files)" in capsys.readouterr().out and sent == [calls]


def test_every_step_in_a_browser_says_which_tab_was_in_front_and_the_look_where_its_own_title_is(monkeypatch, tmp_path):
    mod = load()
    app, desktop, tab = pc(monkeypatch)
    app.uia = SimpleNamespace(browser_tab_front=lambda hwnd: (1, 2))
    check = mod.Check(tmp_path / "result.json", ("web",), "chrome", today=TODAY)
    result = asyncio.run(mod.run(check))
    steps = {s["step"]: s for s in result["steps"]}
    assert all(s["tab"] == {"front": 1, "count": 2} for s in result["steps"] if s["step"] != "web_start"), result["steps"]
    seen = steps["web_look"]["facts"]
    assert seen["own_title"] == 1 and len(seen["own_at"]) == 1, seen
    assert seen["own_at"][0][:2] == [DAY.isoformat(), mod.AT["web"]] and seen["own_at"][0][2] in ("name", "column"), seen
    # ... and the app has no tabs: nothing is asked there
    app, desktop, tab = pc(monkeypatch)
    result = asyncio.run(mod.run(mod.Check(tmp_path / "r2.json", ("app",), today=TODAY)))
    assert all("tab" not in s for s in result["steps"])


class TwoShut(Shuts):
    """Its form has a Close and a Cancel: which one shuts it without a question is not known, so neither is pressed."""

    def _form(self):
        return super()._form() + [("button", "Cancel", "", (820, 60, 60, 30), "close form")]


def test_probe_new_presses_neither_of_two_buttons_that_would_shut_the_form(monkeypatch, tmp_path):
    mod = load()
    tab = TwoShut([THEIRS], hwnd=9, kind="fields")
    probe_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    facts = steps["web_probe_new"]["facts"]
    assert steps["web_probe_new"]["state"] == "left_open" and facts["after"]["shut_like"] == 2, facts
    assert tab.pressed == ["new event"] and facts["shut"].startswith("not tried: 2 buttons"), (tab.pressed, facts)


class SendsToShut(Shuts):
    """What opened has a "Cancel meeting" (it would send a cancellation) and no button that only shuts it."""

    def _form(self):
        rows = [r for r in Window._form(self)]
        return rows + [("button", "Cancel meeting", "", (900, 60, 120, 30), "close form")]


def test_probe_new_takes_no_button_that_sends_for_one_that_shuts(monkeypatch, tmp_path):
    mod = load()
    tab = SendsToShut([THEIRS], hwnd=9, kind="fields")
    probe_pc(monkeypatch, tab)
    result, steps = probe_new(mod, tmp_path)
    facts = steps["web_probe_new"]["facts"]
    assert tab.pressed == ["new event"] and facts["after"]["shut_like"] == 0 and steps["web_probe_new"]["state"] == "left_open", facts
