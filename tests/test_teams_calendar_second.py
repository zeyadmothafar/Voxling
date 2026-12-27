"""The second independent review (of a2f92d6), its points 2 to 10, and the first run on the real Teams in a browser.

Point 1 (the click that is sent) is in ``tests/test_teams_calendar_click.py``. Here: the proof that a "+N more" is
above the hours (2); a view kept for a found event is put back by a look of another job step (3); "out of time" stays
"out of time" (5); a view is put back only when the look set it and it still shows (6); a look ends inside its limit
(7); after a look the calendar is where it was, or on the asked day, or the answer says where (8); and the tests the
review found missing (10). Stand-ins only.
"""
from __future__ import annotations

import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events

from tests.test_calendar_check import TITLE as CAL_TITLE
from tests.test_calendar_check import TODAY as CAL_TODAY
from tests.test_calendar_check import Calendar, at
from tests.test_teams_calendar import clicks_on, DAY, MADE, NOW, OTHER, TITLE, TODAY, WHEN, App, Desk, Window, fast, looks, on_ticks  # noqa: F401


@pytest.fixture(autouse=True)
def no_request(monkeypatch):
    monkeypatch.setattr(cc, "_REQUEST", {"key": None, "sent": 0, "at": 0.0, "open": 0, "asked": False})


class Proxy:
    """Another object for every job step, as the hands are in the app, over one stand-in."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)


# =========================================================================== 2. "+N more" above the hours

def hours_page(first_y: int, *, top: int = 208, step: int = 100, height: int = 20, stray: bool = False):
    """A week whose hours scroll in an area that begins at ``top``: 24 hour lines ``step`` apart, the first at
    ``first_y``; the ones the area does not show are out of view. ``stray``: the lines between the top of the page
    and the area are in view as well (a page whose largest scrolling area is not the one the hours are in)."""
    low = top + 780
    items, hidden = [], set()
    for hour in range(24):
        y = first_y + hour * step
        n = len(items) + 1
        name = f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"
        items.append(Element(n, "text", name, rect=(100, y, 60, height), screen_rect=(100, y, 60, height)))
        if (y + height <= top and not (stray and y >= 0)) or y >= low:
            hidden.add(n)
    area = Element(900, "group", "", rect=(94, top, 1398, 780), screen_rect=(94, top, 1398, 780))
    return SimpleNamespace(items=items, offscreen=hidden, scrollers=[area])


MORE = (919, 183, 81, 24)  # a "+1 more" in the row above the hours: it ends where what scrolls begins


def test_more_above_the_hours_is_proven_with_an_hour_line_cut_by_the_top_edge_of_what_scrolls():
    """25 Dec 2026, a real Brave (4 runs of 4): scrolled so that an hour line began 17 pixels above the area that
    scrolls the hours, the line still counted as in view, "not inside the area" voided the proof, and a look that
    could have said "not there" said "not known"."""
    assert cc.above_hours(hours_page(208 - 600), MORE) is True  # a line right at the top edge: as in Chrome
    assert cc.above_hours(hours_page(191 - 600), MORE) is True  # a line that the top edge cuts
    assert cc.above_hours(hours_page(189 - 600), MORE) is True  # all but a pixel of it is cut off


def test_more_is_not_proven_above_the_hours_when_an_hour_line_in_view_is_outside_what_scrolls():
    """Then the area is not the one the hours are in, and what is above it proves nothing."""
    assert cc.above_hours(hours_page(208 - 600), MORE) is True
    assert cc.above_hours(hours_page(208 - 600, stray=True), MORE) is False  # two hour lines in view, wholly above the area
    assert cc.above_hours(hours_page(208 - 600), (919, 300, 81, 24)) is False  # a "+1 more" among the hours


# =========================================================================== 3. a kept view, and a new reader per step


def test_a_view_kept_for_a_found_event_is_put_back_by_a_look_with_hands_of_its_own():
    """The app makes new hands for every job step and a new reader for every check: what a look kept was remembered
    by the object that looked, so the look after Delete knew nothing of it and left the Day view."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    got = cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and window.view == "day", got
    window.entries.remove(MADE)  # it is deleted
    got = cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "absent" and window.view == "week" and not got.aside, got


def test_a_kept_view_is_not_taken_for_another_window_or_another_program(monkeypatch):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    assert cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and window.view == "day"
    assert cc._kept(5) is not None and cc._kept(6) is None
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "olk.exe", raising=False)  # the handle went to another program's window
    assert cc._kept(5) is None


def test_a_view_kept_for_one_days_event_is_not_put_back_by_a_look_at_another_day():
    """The Day view shows the event the user asked about. A question about another day is not the look after its
    deletion, and does not take the view away."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    assert cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and window.view == "day"
    got = cc.look(Proxy(app), 5, "nothing of that name", TODAY, "10:00", today=TODAY)
    assert got.state == "absent" and window.view == "day" and "Week" not in window.pressed, (got, window.pressed)


def test_a_kept_view_is_forgotten_after_a_while(monkeypatch):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    assert cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and cc._kept(5) is not None
    monkeypatch.setattr(cc, "KEPT_S", -1.0)  # its time is over
    assert cc._kept(5) is None and not cc._KEPT


def test_deleting_a_folded_event_leaves_the_week_with_new_hands_for_every_step(monkeypatch):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    desk = Desk(app, monkeypatch)
    monkeypatch.setattr(ch, "HANDS", lambda: Proxy(app))
    monkeypatch.setattr(cc, "READER", lambda: Proxy(app))
    out = desk.call(events.NAME, "Delete the dummy event on Friday the 1st of January at 7 pm from my Teams calendar",
                    title=TITLE, when=WHEN, action="delete", app="teams")
    assert out["data"].get("deleted") is True and MADE not in window.entries, out
    assert window.view == "week", (window.view, out["summary"])


# =========================================================================== 5. out of time stays out of time


def slow_in_the_day_view(window, app, seconds):
    """Scrolling the hours of the Day view takes ``seconds``, once: the look's time is over while it is there."""
    scroll, done = app.scroll, []

    def slow(area, percent=None):
        if percent is not None and window.view == "day" and not done:
            done.append(1)
            time.sleep(seconds)
        return scroll(area, percent)

    app.scroll = slow


def test_a_look_that_ran_out_of_time_says_so_also_when_it_put_the_view_back(monkeypatch):
    """Putting the view back has time of its own, and "is the time over?" was asked after it: the look had 4 seconds
    again, was no longer "out of time", and who had asked took "not known" for "the calendar can't be read"."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    monkeypatch.setitem(globals(), "time", on_ticks(monkeypatch))
    slow_in_the_day_view(window, app, 2.3)  # past the end of the search, with some of the time kept back still there
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY, seconds=3.0)
    assert got.state == "unknown" and got.facts.get("view_back") == "button" and window.view == "week", got  # it was put back
    assert got.facts.get("out_of_time") is True, got.facts


def test_a_look_that_ended_in_time_is_not_out_of_time():
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True, extra=[
        ("button", "Stay", (10, 125, 80, 30)), ("button", "Leave", (100, 125, 80, 30))])  # over the bar
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=5.0)
    assert got.state == "unknown" and got.facts["held"] == "question" and not got.facts.get("out_of_time"), got


# =========================================================================== 6. only the look's own view is put back


def test_a_view_the_user_chose_during_the_look_is_not_put_back_over():
    """The look was in the Day view it had set, the user chose Month, and the look "put back" the week over it."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    scroll, done = app.scroll, []

    def user(area, percent=None):
        if percent is not None and window.view == "day" and not done:
            done.append(1)
            window.view = "month"  # the user's own choice, while the day is scrolled through
        return scroll(area, percent)

    app.scroll = user
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert done and window.view == "month" and got.facts.get("view_users") == "month", (window.view, got)
    assert "Week" not in window.pressed and "Week" not in window.clicked and "view_back" not in got.facts


def late_day(window, after: float):
    """Day takes the press, something on the page changes at once, and the Day view shows ``after`` seconds later."""
    press, page, due = window.press, window.page, []

    def slow(item):
        if item.name == "Day" and not due:
            window.pressed.append("Day (late)")
            due.append(time.monotonic() + after)
            return True
        return press(item)

    def later(hwnd=0, page_only=False):
        if due and due[0] and time.monotonic() >= due[0]:
            window.view, due[0] = "day", 0
        out = page(hwnd, page_only)
        if due and due[0]:
            out.items += [Element(7000 + i, "text", f"loading {i}", screen_rect=(100, 300 + i, 200, 1), ref=(window, "x"))
                          for i in range(8)]
        return out

    window.press, window.page = slow, later
    window.click = lambda hwnd, item: True


def test_a_day_view_that_shows_after_the_look_is_back_is_told(monkeypatch):
    """It took the press, the page changed, and the view showed after the time a view has: the look answered "not
    known" and the calendar went to its Day view behind its back, untold."""
    monkeypatch.setattr(cc, "MOVE_S", 0.2)
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    late_day(window, 5.0)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=3.0)
    assert got.state == "unknown" and got.facts["day_view"] == "button, no change" and got.facts.get("view_late") is True, got
    assert "its Day view was asked for and had not shown" in got.aside and "may still change to it" in got.why, got
    assert "Week" not in window.pressed  # nothing is "put back" from a view that does not show


def test_a_day_view_that_shows_late_and_before_the_look_ends_is_put_back(monkeypatch):
    monkeypatch.setattr(cc, "MOVE_S", 0.2)
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    late_day(window, 0.35)  # after the 0.2 s a view has, and within the moment more it is given at the end
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=4.0)
    assert got.facts["day_view"] == "button, no change" and got.facts.get("view_back") == "button", got.facts
    assert window.view == "week" and "Day view" not in got.aside, (window.view, got)


# =========================================================================== 7. a limit is a limit


@pytest.mark.parametrize("read_s", [0.05, 0.2, 0.45])
@pytest.mark.parametrize("fresh", [False, True])
def test_a_look_is_back_inside_its_limit_however_long_a_reading_takes(monkeypatch, read_s, fresh):
    """The review, with its waits and readings counted on ``Ticks``: the first look after Save (9 s) took 10.3 / 10.8 / 14.5 s where a reading took
    0.3 / 0.5 / 1.6 s. Nothing is read now that would not be read by the time the look has to be back."""
    for name, value in {"MOVE_S": 0.5, "WAY_S": 0.3, "FRESH_S": 0.6, "SETTLE_S": 0.2, "READ_GAP_S": 0.03, "TIDY_S": 1.5}.items():
        monkeypatch.setattr(cc, name, value)
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=True,
                    read_s=read_s)
    ticks = on_ticks(monkeypatch)
    began = ticks.monotonic()
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=2.5, fresh=fresh)
    took = ticks.monotonic() - began
    assert took <= 2.5 + 0.1, (took, got.facts)
    # ... and the calendar is as it was, or the answer says how it was left
    assert (window.view == "week" and not window.list_open) or "view" in got.aside, (window.view, window.list_open, got)


def test_a_look_whose_time_is_over_reads_nothing_more_and_says_so(monkeypatch):
    ticks = on_ticks(monkeypatch)
    window = Window([MADE], hwnd=5, kind="fields", read_s=0.3)
    began = ticks.monotonic()
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=0.5)
    assert ticks.monotonic() - began <= 0.6 and got.facts["reads"] == 1, got.facts
    assert got.state == "unknown" and got.facts.get("out_of_time") is True, got


def test_a_view_is_not_changed_without_the_time_to_put_it_back(monkeypatch):
    third = at(DAY, "19:00", "20:00", "Standup")
    on_ticks(monkeypatch)
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=0.9)  # putting back has a second at least
    assert got.facts["day_view"] == "no time for it" and "Day" not in window.pressed and window.view == "week", got
    assert got.state == "unknown" and "no time left to open its Day view" in got.why, got.why


def test_a_view_a_look_could_not_put_back_is_put_back_by_the_next_look_before_it_searches():
    """A look that ran out of time in the Day view says so; the next one there does not go seven days back and forth
    in it: the week comes first."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    press = window.press
    window.press = lambda item: True if item.name == "Week" else press(item)  # the way back does nothing, this time
    click = window.click
    window.click = lambda hwnd, item: True if item.name == "Week" else click(hwnd, item)
    got = cc.look(Proxy(app), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.view == "day" and "the calendar was left in its day view" in got.aside, got
    window.press, window.click = press, click
    del window.pressed[:]
    got = cc.look(Proxy(app), 5, "nothing of that name", TODAY, "10:00", today=TODAY)
    assert got.facts.get("view_first") == "put back" and window.pressed[0] == "Week" and window.view == "week", (got, window.pressed)
    assert not [name for name in window.pressed if "day" in name.lower()]  # no steps of a day each


# =========================================================================== 8. a calendar that is slow to move


class Slow(Window):
    """Every press of next / previous shows ``delay`` seconds later (they add up, as a page's own state does)."""

    def __init__(self, *a, delay=0.5, **k):
        super().__init__(*a, **k)
        self.delay, self.due = delay, []

    def page(self, hwnd=0, page_only=False):
        now = time.monotonic()
        while self.due and now >= self.due[0][0]:
            _when, n = self.due.pop(0)
            self.at = self._shift(n)
        return super().page(hwnd, page_only)

    def press(self, item, by=None):
        name = item.name.lower()
        if "next" in name or "previous" in name:
            (self.pressed if by is None else by).append(item.name)
            self.due.append((time.monotonic() + self.delay, 1 if "next" in name else -1))
            return True
        return super().press(item)

    def click(self, hwnd, item):
        name = item.name.lower()
        return self.press(item, self.clicked) if "next" in name or "previous" in name else super().click(hwnd, item)

    def settled(self):
        """Where the calendar is once everything that was pressed has landed."""
        time.sleep(self.delay + 0.3)
        self.page()
        return self.first()


@pytest.mark.parametrize("there", [False, True])
def test_on_a_calendar_slower_than_a_move_may_take_the_look_ends_on_the_asked_week(monkeypatch, there):
    """The review (3 s a move, 2.5 s allowed): the second press landed after the look was back, one week past the
    asked one. The look waits for a press it has not seen, and brings the calendar back."""
    for name, value in {"MOVE_S": 0.4, "SETTLE_S": 0.05, "READ_GAP_S": 0.02}.items():
        monkeypatch.setattr(cc, name, value)
    monkeypatch.setitem(globals(), "time", on_ticks(monkeypatch))
    window = Slow([MADE] if there else [OTHER], hwnd=5, kind="fields", delay=0.5)
    week = DAY - timedelta(days=DAY.weekday())
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=8.0)
    assert got.state == ("found" if there else "absent"), got
    assert window.first() == week and window.settled() == week, (window.first(), got.facts)
    assert got.facts["moves"] <= 4 and got.facts.get("late_moves") == 1, got.facts


def test_a_calendar_that_answers_no_move_gets_two_and_the_answer_says_where_it_may_go(monkeypatch):
    """The review: one look sent 10 moves on top of each other, and left the calendar two weeks away, untold."""
    for name, value in {"MOVE_S": 0.2, "SETTLE_S": 0.05, "FRESH_S": 0.2, "READ_GAP_S": 0.02}.items():
        monkeypatch.setattr(cc, name, value)
    window = Slow([OTHER], hwnd=5, kind="fields", delay=3.0)  # nothing shows while the look lasts
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=2.0, fresh=True)
    assert got.state == "unknown" and got.facts["moves"] == 2, got.facts
    assert len(window.pressed) + len(window.clicked) == 2, (window.pressed, window.clicked)  # each way once, and no more
    assert "presses that had not shown yet may still move it" in got.aside, got


# =========================================================================== 9. clicks that are needed to come back


def test_the_calendar_is_not_turned_away_by_a_click_without_a_click_left_to_come_back(clicks_on, monkeypatch):
    """One make sent its four clicks, the last of them to turn the calendar away, and it stayed a week off."""
    window = Window([OTHER], hwnd=5, kind="fields", dead_moves=True)
    app = App(window)
    monkeypatch.setattr(cc, "_WORKED", {(cc._app_key(5, app.page(5)), "move"): "click"})
    with cc.request("make it"):
        cc._REQUEST["sent"] = 2  # two clicks went before; getting to the day takes the third
        got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY, fresh=True, seconds=3.0)
    assert got.facts.get("reloads") == "no clicks left", got.facts
    assert window.first() <= DAY < window._shift(1) and len(window.clicked) == 1, (window.first(), window.clicked)


def test_the_view_is_not_changed_by_clicks_without_the_clicks_to_put_it_back(clicks_on, monkeypatch):
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=True)
    app = App(window)
    monkeypatch.setattr(cc, "_WORKED", {(cc._app_key(5, app.page(5)), "view"): "click"})
    with cc.request("is it there?"):
        cc._REQUEST["sent"] = 1  # through a list it is two clicks there and two back
        got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.facts["day_view"] == "no clicks left for it" and window.clicked == [] and window.view == "week", got
    assert got.state == "unknown"  # it may be folded away: never "not there"


def test_a_view_that_turns_out_to_take_only_clicks_is_not_gone_into_without_the_clicks_to_come_back(clicks_on):
    """The review's probe of a check: the week by a click, the list of views and Day by two more, the day by the
    fourth, and the Day view stayed, because putting it back takes two that the request did not have."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=True,
                    dead_moves=True)
    with cc.request("is it there?"):
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.view == "week" and not window.list_open, (window.view, window.clicked)
    assert [c for c in window.clicked if "week" not in c.lower()] == [], window.clicked  # the move, and no view
    assert got.state == "unknown" and got.facts["click_held"] == "back", got
    assert "hides some of that day's events" in got.why and "takes more clicks than Voxling sends" in got.why, got.why


def test_with_the_clicks_for_both_ways_the_view_is_changed_and_put_back(clicks_on):
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=True)
    with cc.request("is it there?"):
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "absent" and window.view == "week" and not window.list_open, got
    assert window.clicked == ["views", "Day", "views", "Week"] and cc._REQUEST["sent"] == 4


class ClickViews(Window):
    """The Day and Week buttons take the press of UI Automation and do nothing; a click works."""

    def press(self, item):
        if item.name in ("Day", "Week") and self.dead_views:
            self.pressed.append(item.name)
            return True
        return super().press(item)


def test_a_move_in_the_day_view_does_not_take_the_click_that_puts_the_view_back(clicks_on):
    """The Day button by one click, and the day in that view by clicks too: the last click is the one back."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = ClickViews([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True, dead_moves=True,
                        dead_views=True)  # the views take only a click, and so do next and previous
    with cc.request("is it there?"):
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.view == "week" and window.clicked[-1] == "Week" and len(window.clicked) <= 4, (window.view, window.clicked, got)


# =========================================================================== entries that lag behind the buttons


class Lagging(Calendar):
    """A view whose buttons name the new days at once, and whose entries are the old days' for ``lag`` seconds more."""

    def __init__(self, *a, lag=0.3, **k):
        super().__init__(*a, **k)
        self.lag, self.stale = lag, None

    def press(self, item):
        was = self.at
        out = super().press(item)
        if self.at != was:
            self.stale = (time.monotonic() + self.lag, was)
        return out

    def page(self, hwnd=0, page_only=False):
        every = self.entries
        if self.stale is not None and time.monotonic() < self.stale[0]:
            self.entries = [(t, self.at, a, b) for t, d, a, b in every if d == self.stale[1]]  # drawn as they were
        try:
            return super().page(hwnd, page_only)
        finally:
            self.entries = every


@pytest.mark.parametrize("view", ["day", "week"])
def test_an_entry_that_was_there_before_the_move_is_not_taken_for_the_new_days_at_once(monkeypatch, view):
    """Not from the second review's commit, and found by it: a standup every day at nine, but not tomorrow. Asked
    about tomorrow from today's view, the look read today's entry under tomorrow's heading and said "it is there"."""
    for name, value in {"SETTLE_S": 0.8, "MOVE_S": 1.0, "READ_GAP_S": 0.05}.items():
        monkeypatch.setattr(cc, name, value)
    step = timedelta(days=1 if view == "day" else 7)
    cal = Lagging([at(CAL_TODAY, "09:00", "09:30")], view=view, at=CAL_TODAY, lag=0.3)
    got = cc.look(cal, 5, CAL_TITLE, CAL_TODAY + step, "09:00", today=CAL_TODAY)
    assert got.state == "absent" and got.facts.get("lag_wait") is True, got


def test_an_event_that_is_there_on_both_days_is_found_after_a_moment(monkeypatch):
    for name, value in {"SETTLE_S": 0.8, "MOVE_S": 1.0, "READ_GAP_S": 0.05}.items():
        monkeypatch.setattr(cc, name, value)
    tomorrow = CAL_TODAY + timedelta(days=1)
    cal = Lagging([at(CAL_TODAY, "09:00", "09:30"), at(tomorrow, "09:00", "09:30")], view="day", at=CAL_TODAY, lag=0.3)
    began = time.monotonic()
    got = cc.look(cal, 5, CAL_TITLE, tomorrow, "09:00", today=CAL_TODAY)
    assert got.state == "found" and time.monotonic() - began >= cc.LAG_S, got


def test_an_event_on_a_day_the_look_moved_to_is_found_at_once_when_it_was_not_on_the_page_before(monkeypatch):
    for name, value in {"SETTLE_S": 0.8, "MOVE_S": 1.0, "READ_GAP_S": 0.05}.items():
        monkeypatch.setattr(cc, name, value)
    tomorrow = CAL_TODAY + timedelta(days=1)
    cal = Lagging([at(CAL_TODAY, "11:00", "11:30", "Budget"), at(tomorrow, "09:00", "09:30")], view="day", at=CAL_TODAY, lag=0.0)
    began = time.monotonic()
    got = cc.look(cal, 5, CAL_TITLE, tomorrow, "09:00", today=CAL_TODAY)
    assert got.state == "found" and "lag_wait" not in got.facts and time.monotonic() - began < cc.LAG_S, got


# =========================================================================== 10. parts no test noticed being taken out


def looker_on(app, hwnd=5, **more):
    kw = dict(page_only=False, seconds=5.0, fresh=False, today=TODAY, stop=None)
    kw.update(more)
    looker = cc._Looker(app, hwnd, TITLE, DAY, "19:00", **kw)
    assert looker.read()
    return looker


def test_a_look_clicks_nothing_that_is_not_the_calendars_own_whatever_the_hands_would_take(clicks_on):
    window = Window([MADE], hwnd=5, kind="fields", new_button="New event")
    app = App(window)
    clicked = []
    app.click = lambda hwnd, item: clicked.append(item.name) or True
    looker = looker_on(app)
    other = next(i for i in looker.page.items if i.role == "button" and not cc.may_click(i, TODAY))
    assert looker.hit(other, "click") is False and clicked == [] and looker.facts["click_held"] == "other"
    own = looker.view.next
    assert looker.hit(own, "click") is True and clicked == [own.name]


def test_a_form_that_opens_while_the_look_runs_holds_the_next_press(monkeypatch):
    """Not only a question: a new event's form over the calendar (the user began one meanwhile) is not pressed behind."""
    window = Window([MADE], hwnd=5, kind="fields")
    looker = looker_on(App(window))
    monkeypatch.setattr(cc, "form_open", lambda page: True)
    assert looker.in_the_way() == "form" and looker.modal() == "form"
    with pytest.raises(cc._Held) as held:
        looker.hit(looker.view.next, "press")
    assert held.value.kind == "form" and window.pressed == [] and "a form is open there" in held.value.why()


def test_an_event_that_was_found_is_not_said_to_be_in_view_when_the_calendar_went_elsewhere_since():
    """``show``: the entry was read on the asked week, and a move that landed late took the calendar on. It is brought
    back, and the answer does not say that the event is in front of the user."""
    window = Window([MADE], hwnd=5, kind="fields")
    looker = looker_on(App(window))
    assert looker.go_to_day() == "" and looker.facts["moves"] == 1
    best = looker.settled_match()
    assert best is not None and best.kind == "found"
    window.at = DAY + timedelta(days=7)  # a move that landed late
    out = looker.show(best)
    assert out.state == "found" and out.in_view is False and looker.facts["drifted"] is True, out
    assert window.first() <= DAY < window._shift(1)  # and it is back on the asked week


def test_the_way_back_is_kept_back_while_the_calendar_is_turned_away():
    """The turn away and back after Save: the way back has its seconds, and they are not the search's while it is away."""
    window = Window([OTHER], hwnd=5, kind="fields")
    looker = looker_on(App(window), fresh=True)
    assert looker.go_to_day() == ""
    go, seen = looker.go_to_day, []

    def watched(target=None):
        seen.append((target is not None, round(looker.hard - looker.end, 3)))
        return go(target)

    looker.go_to_day = watched
    home, turned = looker.reload()
    assert (home, turned) == ("", True) and [away for away, _kept in seen] == [True, False], seen
    assert seen[0][1] > 0 and seen[1][1] == 0  # kept back while away, and given back for the way home
    assert looker.owed == 0 and window.first() <= DAY < window._shift(1)


class StaysOpen(Window):
    """Its list of views stays open after a view was chosen from it."""

    def press(self, item):
        opener = isinstance(item.ref, tuple) and item.ref[1] == "views"
        was = self.view
        out = super().press(item)
        if not opener and was != "day" and self.view == "day":
            self.list_open = True  # chosen from the list, which stays
        return out


def test_a_list_of_views_is_shut_as_soon_as_the_view_was_chosen_from_it():
    """Not only when the look ends: what is read of the day in between is read without a list open over it."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = StaysOpen([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    looker = looker_on(App(window))
    assert looker.go_to_day() == ""
    assert looker.to_view("day", "day_view") is True and window.view == "day"
    assert window.list_open is False and looker.list is None


def test_a_calendar_whose_move_did_not_show_is_not_turned_away_on_top_of_it(monkeypatch):
    """The turn away and back after Save is two more presses: not on a calendar that has one press still on its way."""
    for name, value in {"MOVE_S": 0.2, "SETTLE_S": 0.05, "FRESH_S": 0.2, "READ_GAP_S": 0.02}.items():
        monkeypatch.setattr(cc, name, value)
    window = Slow([OTHER], hwnd=5, kind="fields", delay=3.0)
    looker = looker_on(App(window), fresh=True, seconds=3.0)
    looker.lost_at = time.monotonic()  # a move was sent, and had not shown
    assert looker.reload() == ("", False) and looker.facts["reloads"] == "not moved again"
    assert window.pressed == [] and window.clicked == []


def test_nothing_is_pressed_on_top_of_a_move_that_may_land_yet(monkeypatch):
    """``go_to_day`` waits for a press it has not seen before it reads where the calendar is and presses again: else
    the late one lands on top (the review: one week past the asked one)."""
    for name, value in {"MOVE_S": 0.3, "SETTLE_S": 0.05, "READ_GAP_S": 0.02}.items():
        monkeypatch.setattr(cc, name, value)
    window = Slow([OTHER], hwnd=5, kind="fields", delay=0.45)
    looker = looker_on(App(window), seconds=6.0)
    window.press(looker.view.next)  # sent, and not shown yet
    looker.lost_at, looker.sent_moves = time.monotonic(), 1
    del window.pressed[:]
    assert looker.go_to_day() == ""
    assert window.pressed == [] and window.first() <= DAY < window._shift(1), (window.pressed, window.first())


def test_the_click_back_is_kept_while_the_look_is_in_the_view_it_set(clicks_on):
    window = ClickViews([OTHER], hwnd=5, kind="fields", day_button=True, dead_views=True, dead_moves=True)
    looker = looker_on(App(window))
    with cc.request("is it there?"):
        cc._REQUEST["sent"] = 2
        looker.back_clicks = 1  # the Day view took a click, so the way back takes one
        assert looker.hit(looker.view.next, "click") is True and cc._REQUEST["sent"] == 3
        assert looker.hit(looker.view.next, "click") is False and looker.facts["click_held"] == "back"
        looker.back_clicks = 0  # ... which the putting back then has
        assert looker.hit(looker.view.next, "click") is True and cc._REQUEST["sent"] == 4


def test_a_wait_that_runs_out_of_the_looks_time_ends_as_not_seen(monkeypatch):
    """``until`` is asked "did it show?": with no time for one more reading the answer is no, not an error that
    ends the look before it could say what it had seen (a form that is open after Save, for one)."""
    ticks = on_ticks(monkeypatch)
    window = Window([MADE], hwnd=5, kind="fields", read_s=0.2)
    looker = looker_on(App(window), seconds=0.5)
    began = ticks.monotonic()
    assert looker.until(lambda: False, 5.0) is False and ticks.monotonic() - began < 0.6


def test_a_turn_away_whose_press_does_nothing_is_not_made_by_the_last_click(clicks_on):
    """Where next and previous were not known to take only a click: the press does nothing, the click would turn the
    calendar away, and there is none left for the way back."""
    window = Window([at(TODAY, "19:00", "20:00", "Standup")], hwnd=5, kind="fields", dead_moves=True)
    app = App(window)
    home = window.first()
    with cc.request("make it"):
        cc._REQUEST["sent"] = 3
        got = cc.look(app, 5, TITLE, TODAY, "19:00", today=TODAY, fresh=True, seconds=3.0)
    assert window.clicked == [] and window.first() == home, (window.clicked, window.first())
    assert got.facts.get("click_held") == "back", got.facts


def test_a_second_move_in_the_day_view_does_not_take_the_click_that_puts_the_view_back(clicks_on):
    """One click went before: the week (2), the Day view (3), and the next day would be the fourth, which is the one
    back. The day is not moved to, and the answer is "not known"."""
    third = at(DAY, "19:00", "20:00", "Standup")
    window = ClickViews([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True, dead_moves=True,
                        dead_views=True)
    with cc.request("is it there?"):
        cc._REQUEST["sent"] = 1
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.view == "week" and window.clicked[-1] == "Week" and cc._REQUEST["sent"] == 4, (window.view, window.clicked, got)
    assert got.state == "unknown" and got.facts["click_held"] == "back", got


# =========================================================================== the first real run in a browser


def test_an_event_of_that_title_on_another_day_of_the_week_is_told_by_the_look():
    """24 Dec 2026, Teams in a real browser: the look said "not there", and the page had one event of exactly that
    title, which nothing said. Where it is (a day and a time) comes with the answer."""
    other_day = DAY + timedelta(days=1)
    window = Window([at(other_day, "19:00", "20:00")], hwnd=5, kind="fields")
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "absent" and got.elsewhere == ((other_day, "19:00"),), got
    assert got.facts["titled_elsewhere"] == 1 and got.facts["titled_by"] in ("name", "column"), got.facts
    # ... and one that is there is not "elsewhere", nor is another title
    window = Window([MADE, OTHER], hwnd=5, kind="fields")
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and got.elsewhere == () and "titled_elsewhere" not in got.facts


def test_titled_says_where_and_how_without_a_word_of_the_page():
    window = Window([at(DAY, "19:00", "20:00"), at(DAY + timedelta(days=1), "08:00", "09:00"), OTHER], hwnd=5, kind="fields")
    window.at = DAY
    page = App(window).page(5)
    seen = cc.titled(page, cc.view_of(page, TODAY), TITLE)
    assert sorted((one["day"], one["at"]) for one in seen) == [("2027-01-01", "19:00"), ("2027-01-02", "08:00")], seen
    assert {key for one in seen for key in one} == {"day", "at", "by", "heads", "role"}
    assert all(set(str(v)) <= set("0123456789-:abcdefghijklmnopqrstuvwxyz") for one in seen for v in one.values())


def test_a_new_event_that_shows_on_another_day_of_its_week_is_told_after_save(monkeypatch):
    """The make, the same day: Save was pressed, the form closed, the day did not show the event, and the answer was
    "could not be confirmed". The calendar showing it a day later was not said."""
    lands = DAY + timedelta(days=1)
    window = Window([OTHER], kind="fields", lands=lands)
    out = Desk(App(window), monkeypatch).say()
    assert out.get("verified") is not True and window.pressed.count("Save") == 1, out
    assert "Saturday" in out["summary"] and "19:00" in out["summary"], out["summary"]
