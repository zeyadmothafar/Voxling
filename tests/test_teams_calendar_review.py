"""The independent review of the calendar look after the third check against the real Teams (commits 8d9b691..2d63725).

Four of its findings could give a wrong answer or a click in the wrong place: a click that was not checked against what
is on top of the control; "not there" for an event folded behind another when a meeting follows back to back; "is gone"
after Delete without the wait when the day has a "+N more"; and an answer read from the next week after the turn away
and back. Six more are here too, and the parts of the look that no test noticed when they were taken out.

Stand-ins only: the Teams stand-in of ``tests/test_teams_calendar.py``, made-up UI Automation, and (for the posted
click alone) two small windows of this test's own, far outside every screen, never activated. Nothing of the user's
calendar, browser, mouse or screen is touched.
"""
from __future__ import annotations

import logging
import sys
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.win import uia
from voxling.win.uia import PageItems

from tests.test_calendar_check import Calendar, at
from tests.test_teams_calendar import DAY, MADE, NOW, OTHER, TITLE, TODAY, WHEN, App, Desk, Window, fast, looks  # noqa: F401

TEAMS_ID = "app-bar-ef56c0de-36fc-4ef8-b417-3d82ba9d073c"
ASK = "is the dummy event on my Teams calendar?"
QUESTION = [("button", "Delete", (400, 300, 80, 30)), ("button", "Cancel", (500, 300, 80, 30))]


def el(n, role, name, rect=(10, 100, 80, 50), aid=""):
    return Element(n, role, name, rect=rect, screen_rect=rect, automation_id=aid, ref=name)


def reader_with(monkeypatch, *, current=True, on_top=True):
    """``WindowReader`` over a made-up UI Automation; ``on_top``: its answers in order (the last one again after that)."""
    sent, asked = [], []
    answers = list(on_top) if isinstance(on_top, (list, tuple)) else [on_top]

    def top(item, x, y):
        asked.append((x, y))
        return answers[min(len(asked), len(answers)) - 1]

    reader = cc.WindowReader.__new__(cc.WindowReader)
    reader.uia = SimpleNamespace(is_current=lambda item: current, on_top=top)
    reader.last_via = reader.last_to = reader.last_why = ""
    monkeypatch.setattr(cc, "_post_click", lambda hwnd, x, y: sent.append((hwnd, x, y)) or "inner")
    return reader, sent, asked


# =========================================================================== 1. a click only where it is meant


def test_a_click_is_sent_only_while_the_control_itself_is_what_is_on_top(monkeypatch):
    """Alive, enabled and where it was read does not say that it is the topmost thing at its middle: a card, a menu or
    a dialog over it would get the click. UI Automation is asked what is at the point, right before, three times."""
    button = el(1, "button", "Calendar")
    reader, sent, asked = reader_with(monkeypatch, on_top=False)
    assert reader.click(5, button) is False and sent == [] and reader.last_why == "covered"
    reader, sent, asked = reader_with(monkeypatch, on_top=[True, False])  # a page that answered from what it knew first
    assert reader.click(5, button) is False and sent == [] and reader.last_why == "covered"
    reader, sent, asked = reader_with(monkeypatch, on_top=True)
    assert reader.click(5, button) is True and sent == [(5, 50, 125)] and asked == [(50, 125)] * 3 and reader.last_why == ""


@pytest.mark.parametrize("role,name,aid,may", [
    ("button", "Calendar", "", True), ("button", "x", TEAMS_ID, True), ("button", "Go to next week January 4, 2027", "", True),
    ("button", "Go to previous week", "", True), ("button", "Day", "", True), ("menuitem", "Week", "", True),
    ("button", "Work week", "", True), ("combobox", "Month", "", True),
    ("button", "Delete", "", False), ("button", "Save", "", False), ("button", "Send", "", False),
    ("button", "Yes", "", False), ("button", "Join", "", False), ("link", "Calendar", "", False),
    ("button", "dummy event, 7:00 PM to 8:00 PM", "", False), ("button", "Next week planning", "", False),
    ("button", "Today", "", False), ("button", "اليوم", "", False), ("button", "Week 1 review", "", False)])
def test_the_click_itself_refuses_every_control_but_the_calendars_own(monkeypatch, role, name, aid, may):
    """The rule was only in the call sites; ``calendar_change.Hands`` inherits ``click``. Now the click knows it."""
    reader, sent, asked = reader_with(monkeypatch)
    monkeypatch.setattr(cc.events, "NOW", lambda: NOW)
    assert reader.click(5, el(1, role, name, aid=aid)) is may and bool(sent) is may
    assert reader.last_why == ("" if may else "other") and (may or not asked)  # nothing is even asked for another


def test_a_click_is_not_sent_for_a_control_that_moved_or_has_no_place(monkeypatch):
    reader, sent, _ = reader_with(monkeypatch, current=False)
    assert reader.click(5, el(1, "button", "Calendar")) is False and reader.last_why == "moved" and not sent
    reader, sent, _ = reader_with(monkeypatch)
    assert reader.click(5, el(1, "button", "Calendar", rect=(0, 0, 0, 0))) is False and not sent


def test_on_top_is_the_element_at_the_point_or_one_inside_it():
    """``UIAElements._on_top``: what UI Automation finds at the point is the control, or has it as a parent."""
    control, inside, other, far = object(), object(), object(), object()
    parents = {inside: control, control: other, other: None, far: None}
    at_point = {"is": control}

    def ctx(raises=False):
        def from_point(point):
            if raises:
                raise OSError("gone")
            return at_point["is"]

        return SimpleNamespace(U=SimpleNamespace(tagPOINT=lambda x, y: (x, y)), COMError=RuntimeError,
                               auto=SimpleNamespace(ElementFromPoint=from_point, CompareElements=lambda a, b: a is b,
                                                    RawViewWalker=SimpleNamespace(GetParentElement=lambda e: parents[e])))

    ref = SimpleNamespace(el=control)
    assert uia.UIAElements._on_top(ctx(), ref, 5, 5) is True  # the control itself
    at_point["is"] = inside
    assert uia.UIAElements._on_top(ctx(), ref, 5, 5) is True  # its own text or icon
    at_point["is"] = other
    assert uia.UIAElements._on_top(ctx(), ref, 5, 5) is False  # what the control is in: something else is on top of it
    at_point["is"] = far
    assert uia.UIAElements._on_top(ctx(), ref, 5, 5) is False  # a dialog over it
    at_point["is"] = None
    assert uia.UIAElements._on_top(ctx(), ref, 5, 5) is False
    assert uia.UIAElements._on_top(ctx(raises=True), ref, 5, 5) is False  # what can't be told is not "on top"
    assert uia.UIAElements.on_top(SimpleNamespace(), el(1, "button", "Calendar"), 5, 5) is False  # not one it read


@pytest.mark.parametrize("what", ["a view", "a click"])
def test_nothing_is_clicked_and_no_view_is_changed_while_a_question_of_the_app_is_open(what):
    """The look after Delete can run with Teams' own "Delete this event?" open. A press of UI Automation goes to a
    control behind it; a click would go to whatever is on top."""
    if what == "a view":  # the day is folded, and the Day view would show it: not now
        window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True, extra=QUESTION)
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
        assert got.state == "unknown" and got.facts["day_view"] == "held, question", got
        assert "Day" not in window.pressed and window.clicked == [] and window.view == "week"
    else:  # next takes the press and does nothing: its click is not sent now
        window = Window([MADE], hwnd=5, kind="fields", dead_moves=True, extra=QUESTION)
        got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
        assert got.state == "unknown" and got.facts["click_held"] == "question" and window.clicked == [], got


def test_a_form_or_a_question_is_told_by_its_two_buttons():
    def page(*items):
        return SimpleNamespace(items=[el(n, r, name, rect) for n, (r, name, rect) in enumerate(items, 1)], offscreen=set())

    assert cc.question_open(page(*QUESTION)) is True
    assert cc.question_open(page(("button", "Discard", (400, 300, 80, 30)), ("button", "Save", (500, 300, 80, 30)))) is True
    assert cc.question_open(page(("button", "حذف", (400, 300, 80, 30)), ("button", "إلغاء", (500, 300, 80, 30)))) is True
    assert cc.question_open(page(("button", "Delete", (400, 300, 80, 30)))) is False  # an event's card: no question yet
    assert cc.question_open(page(("button", "Delete", (10, 10, 80, 30)), ("button", "Cancel", (900, 800, 80, 30)))) is False
    assert cc.question_open(page(("text", "Delete", (400, 300, 80, 30)), ("text", "Cancel", (500, 300, 80, 30)))) is False


def test_a_late_question_is_answered_before_the_calendar_is_looked_at():
    """``calendar_change._through``: ``answer_late`` comes before the look after Delete, not after it."""
    order = []

    def window(late):
        return SimpleNamespace(delete=lambda: order.append("delete") or "", sent=True, left=False,
                               answer_late=lambda: order.append("late") or late, again=lambda got: False)

    def look():
        order.append("look")
        return SimpleNamespace(state="absent", why="")

    state, got = ch._through(window(None), look)
    assert order[:3] == ["delete", "late", "look"] and got.state == "absent", order
    order.clear()
    state, got = ch._through(window("told"), look)  # the app said no: nothing is looked at
    assert (state, got) == ("told", "") and order == ["delete", "late"], order


def test_at_most_three_clicks_go_to_one_place_in_one_look():
    window = Window([MADE], hwnd=5, kind="fields")
    looker = cc._Looker(App(window), 5, TITLE, DAY, "19:00", page_only=False, seconds=5.0, fresh=False, today=TODAY, stop=None)
    assert looker.read() and looker.view is not None
    sent = [looker.hit(looker.view.next, "click") for _ in range(5)]
    assert sent == [True, True, True, False, False] and len(window.clicked) == 3 and looker.facts["click_held"] == "often"
    assert looker.hit(looker.view.prev, "click") is True  # another place has its own count


def test_a_day_that_is_far_is_gone_to_one_click_at_a_time_and_three_at_most():
    """Ten clicks used to go to one place in a row, 90 ms apart. Now each is sent when the one before has moved the
    calendar, and the fourth is not sent."""
    far = TODAY + timedelta(days=28)
    window = Window([at(far, "19:00", "20:00")], hwnd=5, kind="fields", dead_moves=True)
    seen, due = [], []
    click, page = window.click, window.page

    def one(hwnd, item):  # the calendar shows the move a moment after the click
        seen.append(window.at)
        due.append(time.monotonic() + 0.06)
        window.clicked.append(item.name)
        return True

    def later(hwnd=0, page_only=False):
        while due and time.monotonic() >= due[0]:
            window.at = window._shift(1)
            due.pop(0)
        return page(hwnd, page_only)

    window.click, window.page = one, later
    got = cc.look(App(window), 5, TITLE, far, "19:00", today=TODAY, seconds=8.0)
    assert len(seen) == 3 and len(set(seen)) == 3, seen  # three clicks, each on a calendar that had moved
    assert got.state == "unknown" and got.facts["click_held"] == "often", got


# --------------------------------------------------------------------------- the posted click, on windows of its own

pytestmark_win = pytest.mark.skipif(sys.platform != "win32", reason="window messages")


@pytest.fixture
def windows():
    """A window far outside every screen, never activated, with a Chromium-named window inside it. Yields
    (the window, the inner one, the mouse messages each got, a pump for the posted ones)."""
    import ctypes
    from ctypes import wintypes as W

    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", W.HINSTANCE), ("hIcon", W.HANDLE), ("hCursor", W.HANDLE), ("hbrBackground", W.HANDLE),
                    ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]

    u.DefWindowProcW.argtypes, u.DefWindowProcW.restype = [W.HWND, W.UINT, W.WPARAM, W.LPARAM], LRESULT
    u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, W.HWND, W.HANDLE, W.HINSTANCE, W.LPVOID]
    u.CreateWindowExW.restype = W.HWND
    u.RegisterClassW.argtypes, u.UnregisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)], [W.LPCWSTR, W.HINSTANCE]
    u.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
    u.DispatchMessageW.argtypes, u.DestroyWindow.argtypes = [ctypes.POINTER(W.MSG)], [W.HWND]
    u.ShowWindow.argtypes, u.GetClientRect.argtypes = [W.HWND, ctypes.c_int], [W.HWND, ctypes.POINTER(W.RECT)]
    u.ClientToScreen.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    k.GetModuleHandleW.argtypes, k.GetModuleHandleW.restype = [W.LPCWSTR], W.HMODULE
    got: list[tuple[int, int, int, int]] = []

    @WNDPROC
    def proc(hwnd, msg, wparam, lparam):
        if msg in (0x0200, 0x0201, 0x0202):
            got.append((int(hwnd), msg, int(wparam), int(lparam)))
            return 0
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    inst = k.GetModuleHandleW(None)
    names = (f"VoxlingReviewTop{id(got)}", f"Chrome_WidgetWin_VoxlingReview{id(got)}")
    for name in names:
        assert u.RegisterClassW(ctypes.byref(WNDCLASS(0, proc, 0, 0, inst, None, None, None, None, name)))
    # WS_POPUP | WS_CAPTION, shown without being activated; WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE: no taskbar button
    top = u.CreateWindowExW(0x00000080 | 0x08000000, names[0], "review", 0x80000000 | 0x00C00000, -30000, -30000, 400, 300,
                            None, None, inst, None)
    assert top
    u.ShowWindow(top, 4)  # SW_SHOWNOACTIVATE
    inner = u.CreateWindowExW(0, names[1], "", 0x40000000 | 0x10000000, 50, 40, 200, 100, top, None, inst, None)
    assert inner

    def pump():
        msg = W.MSG()
        while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u.DispatchMessageW(ctypes.byref(msg))
        out = list(got)
        got.clear()
        return out

    def screen(hwnd, x, y):
        p = W.POINT(x, y)
        u.ClientToScreen(hwnd, ctypes.byref(p))
        return p.x, p.y

    pump()
    try:
        yield SimpleNamespace(top=int(top), inner=int(inner), pump=pump, screen=screen, show=lambda how: u.ShowWindow(top, how))
    finally:
        u.DestroyWindow(top)
        pump()
        for name in names:
            u.UnregisterClassW(name, inst)


@pytestmark_win
def test_the_posted_click_goes_to_the_innermost_chromium_window_at_its_own_place(windows):
    """The body of ``_post_click`` never ran in the suite: the window that gets it, and where in it."""
    x, y = windows.screen(windows.inner, 10, 20)
    assert cc._post_click(windows.top, x, y) == "inner"
    at_ = 20 << 16 | 10
    assert windows.pump() == [(windows.inner, 0x0200, 0, at_), (windows.inner, 0x0201, 1, at_), (windows.inner, 0x0202, 0, at_)]
    # outside the inner window, in the window's own area: the window itself gets it, at its own coordinates
    x, y = windows.screen(windows.top, 300, 200)
    assert cc._post_click(windows.top, x, y) == "window"
    at_ = 200 << 16 | 300
    assert windows.pump() == [(windows.top, 0x0200, 0, at_), (windows.top, 0x0201, 1, at_), (windows.top, 0x0202, 0, at_)]


@pytestmark_win
def test_the_posted_click_is_not_sent_to_a_title_bar_a_minimised_window_or_another_place(windows):
    x, y = windows.screen(windows.top, 5, 5)
    assert cc._post_click(windows.top, x, y - 20) == "" and windows.pump() == []  # its title bar: no place of the page
    assert cc._post_click(windows.top, x + 5000, y) == "" and windows.pump() == []  # outside the window
    inside = windows.screen(windows.inner, 10, 20)
    windows.show(7)  # SW_SHOWMINNOACTIVE
    assert cc._post_click(windows.top, *inside) == "" and windows.pump() == []
    assert cc._post_click(0x7FFF0001, *inside) == ""  # no window at all


# =========================================================================== 2. a fold is set aside only on proof


@pytest.mark.parametrize("meeting_after", [False, True])
def test_an_event_folded_behind_one_that_a_meeting_follows_is_looked_for_in_the_day_view(monkeypatch, caplog, meeting_after):
    """The stand-in draws "+1 more" right under the event that shows: where the next meeting's box begins when that
    one follows back to back. It was taken for a part of that meeting, and the answer was "not on the calendar"."""
    review, mine = at(DAY, "19:00", "19:30", "Review"), at(DAY, "19:00", "19:30")
    after = [at(DAY, "19:30", "20:00", "Standup")] if meeting_after else []
    window = Window([review, mine, *after], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).check(ASK, title=TITLE, when=WHEN, app="teams")
    assert out["data"]["found"] is True and out["verified"] is True, (out["summary"], looks(caplog))
    assert "folded week" in looks(caplog)[0] and window.view == "day"  # the view that shows it stays, and that is told
    assert "day view" in out["summary"]


def page_of(items, scrollers=(), offscreen=()):
    out = PageItems()
    for n, (role, name, rect) in enumerate(items, 1):
        out.items.append(Element(n, role, name, rect=rect, screen_rect=rect, ref=name))
    out.scrollers = [Element(900 + n, "group", "", screen_rect=rect, ref="s") for n, rect in enumerate(scrollers)]
    out.offscreen = set(offscreen)
    return out


FRIDAY = date(2027, 1, 1)
HEAD = ("text", "Friday, January 1, 2027", (500, 62, 140, 16))
NEXT_HEAD = ("text", "Saturday, January 2, 2027", (645, 62, 140, 16))
GRID = (100, 100, 1000, 900)
CHIP = ("button", "+2 more", (560, 310, 60, 16))


def hours(first=0, top=100, n=24):
    """The hour scale: one line an hour, 100 px apart, hour ``first`` at ``top``."""
    def name(h):
        return f"{(h + 11) % 12 + 1} {'AM' if h < 12 else 'PM'}"

    return [("text", name(h), (60, top + (h - first) * 100, 40, 20)) for h in range(n)]


def scrolled(first=8):
    """All 24 lines of the scale, hour ``first`` at the top of the grid: (the lines, the numbers of those out of view)."""
    lines = hours(first)
    return lines, {n for n, (_r, _name, rect) in enumerate(lines, 2) if not 100 <= rect[1] < 1000}


def test_a_fold_is_never_set_aside_for_where_it_is_drawn_alone():
    lines, off = scrolled()
    long_event = ("button", "Workshop, 9:00 AM to 5:00 PM, January 1, 2027", (500, 200, 135, 800))
    got = cc.folds(page_of([HEAD, *lines, long_event, CHIP], [GRID], off), FRIDAY, True)
    assert (got["on_day"], got["in_box"], got["above"]) == (1, 1, 0), got  # over a long event of that very day
    panel = (0, 100, 90, 900)  # the hours do not scroll here (a tall window), and a side panel does
    got = cc.folds(page_of([HEAD, *hours(8, n=4), CHIP], [panel]), FRIDAY, True)
    assert (got["on_day"], got["beside"]) == (1, 1), got
    got = cc.folds(page_of([HEAD, ("text", "3:45 PM", (60, 880, 40, 14)), CHIP], [GRID]), FRIDAY, True)
    assert (got["on_day"], got["above"]) == (1, 0), got  # the line of the time now is no hour scale
    got = cc.folds(page_of([HEAD, *lines, ("button", "+2 more", (0, 0, 0, 0))], [GRID], off), FRIDAY, True)
    assert (got["on_day"], got["no_place"]) == (1, 1), got  # no place at all: it may be anywhere


def test_a_fold_above_the_hours_is_set_aside_for_an_event_that_has_a_time_and_only_with_a_scale():
    lines, off = scrolled()
    top_chip = ("button", "+2 more", (560, 82, 60, 14))  # the row of events that last all day
    assert cc.folds(page_of([HEAD, *lines, top_chip], [GRID], off), FRIDAY, True)["above"] == 1
    assert cc.folds(page_of([HEAD, *lines, top_chip], [GRID], off), FRIDAY, False)["on_day"] == 1  # asked without a time
    assert cc.folds(page_of([HEAD, top_chip], [GRID]), FRIDAY, True)["on_day"] == 1  # no scale was read
    # scrolled, with only two lines of the scale read in view: the chip of 8:30 is above the first of them
    few = [("text", "8 AM", (60, 60, 40, 20)), ("text", "9 AM", (60, 160, 40, 20)), ("text", "10 AM", (60, 260, 40, 20))]
    got = cc.folds(page_of([HEAD, *few, ("button", "+2 more", (560, 120, 60, 16))], [GRID], {2}), FRIDAY, True)
    assert (got["on_day"], got["above"]) == (1, 0), got
    # ... or above the area that scrolls, with too few lines read in it to know it as the hours' own
    got = cc.folds(page_of([HEAD, *few, ("button", "+2 more", (560, 80, 60, 16))], [GRID], {2}), FRIDAY, True)
    assert (got["on_day"], got["above"]) == (1, 0), got
    # every line that was read is in view: nothing says that this area is where the hours scroll
    got = cc.folds(page_of([HEAD, *hours(8, n=4), top_chip], [GRID]), FRIDAY, True)
    assert (got["on_day"], got["above"]) == (1, 0), got
    # nothing scrolls and midnight is in view: above its line is above the hours, below it is among them
    tall = hours(0, top=100)
    assert cc.folds(page_of([HEAD, *tall, ("button", "+2 more", (560, 80, 60, 16))]), FRIDAY, True)["above"] == 1
    assert cc.folds(page_of([HEAD, *tall, ("button", "+2 more", (560, 130, 60, 16))]), FRIDAY, True)["on_day"] == 1
    # one line that reads "12 AM" is no scale: a time in a message, the label of a field
    got = cc.folds(page_of([HEAD, ("text", "12 AM", (60, 300, 40, 20)), ("button", "+2 more", (560, 120, 60, 16))]), FRIDAY, True)
    assert (got["on_day"], got["above"]) == (1, 0), got


def test_a_fold_under_another_days_heading_is_set_aside_only_in_a_row_of_headings():
    lines, off = scrolled()
    off = {n + 1 for n in off}  # one more item before the lines
    under_saturday = ("button", "+2 more", (660, 310, 60, 16))
    got = cc.folds(page_of([HEAD, NEXT_HEAD, *lines, under_saturday], [GRID], off), FRIDAY, True)
    assert (got["other_day"], got["on_day"]) == (1, 0), got
    got = cc.folds(page_of([HEAD, NEXT_HEAD, *lines, ("button", "+2 more", (560, 310, 60, 16))], [GRID], off), FRIDAY, True)
    assert (got["other_day"], got["on_day"]) == (0, 1), got  # under the asked day's own heading
    stray = ("text", "Saturday, January 2, 2027", (645, 700, 140, 16))  # a date somewhere on the page is no heading
    got = cc.folds(page_of([HEAD, stray, *lines, under_saturday], [GRID], off), FRIDAY, True)
    assert (got["other_day"], got["on_day"]) == (0, 1), got


# =========================================================================== 3. the wait after Delete


def test_after_delete_a_fold_on_the_day_does_not_cut_the_wait_short(monkeypatch):
    """The app takes the event off the page at once and puts it back when its server says no. With a "+1 more" on the
    day the first wait ended at once, and "is gone" was said from the place it had left."""
    monkeypatch.setattr(cc, "SETTLE_S", 1.5)
    mine, morning = at(TODAY, "10:00", "10:30"), at(TODAY, "09:00", "10:00", "Budget with Sam")
    cal = Calendar([morning, mine], view="week", extra=[("button", "+1 more")])
    page = cal.page()
    entry = next(i for i in page.items if cc.title_in(i.name, TITLE))
    spot = cc.spot(cal, page, TODAY, TITLE, TODAY, entry, [])
    assert spot is not None
    cal.entries.remove(mine)
    gone_at, real = time.monotonic(), cal.page

    def page_now(hwnd=0, page_only=False):
        if time.monotonic() - gone_at >= 0.4 and mine not in cal.entries:
            cal.entries.append(mine)
        return real(hwnd, page_only)

    cal.page = page_now
    got = cc.look(cal, 5, TITLE, TODAY, "10:00", today=TODAY, was=spot)
    assert got.state == "found" and time.monotonic() - gone_at >= 0.4, got


def test_after_delete_an_event_that_stays_gone_is_gone_by_its_place_once_the_wait_is_over(monkeypatch):
    monkeypatch.setattr(cc, "SETTLE_S", 0.4)
    mine, morning = at(TODAY, "10:00", "10:30"), at(TODAY, "09:00", "10:00", "Budget with Sam")
    cal = Calendar([morning, mine], view="week", extra=[("button", "+1 more")])
    page = cal.page()
    spot = cc.spot(cal, page, TODAY, TITLE, TODAY, next(i for i in page.items if cc.title_in(i.name, TITLE)), [])
    cal.entries.remove(mine)
    began = time.monotonic()
    got = cc.look(cal, 5, TITLE, TODAY, "10:00", today=TODAY, was=spot)
    assert got.state == "absent" and got.facts["step"] == "place" and time.monotonic() - began >= 0.4, got
    assert "Day" not in cal.pressed  # and nothing was pressed for it


# =========================================================================== 4. no answer from other days


class Slow(Calendar):
    """A calendar whose next takes ``delay`` seconds to show, and whose event shows ``shows_at`` seconds in (None:
    never), on its own week."""

    def __init__(self, *a, delay, shows_at=None, **k):
        super().__init__(*a, **k)
        self.delay, self.due, self.t0, self.shows_at = delay, None, time.monotonic(), shows_at

    def page(self, hwnd=0, page_only=False):
        now = time.monotonic()
        if self.due is not None and now >= self.due[0]:
            self.at, self.due = self.due[1], None
        every = self.entries
        if self.shows_at is None or now - self.t0 < self.shows_at:
            self.entries = [e for e in every if e[0] != TITLE]
        try:
            return super().page(hwnd, page_only)
        finally:
            self.entries = every

    def press(self, item):
        if "next" in item.name:
            self.pressed.append(item.name)
            self.due = (time.monotonic() + self.delay, self._shift(1))
            return True
        return super().press(item)


def slow_times(monkeypatch, move=0.6, fresh=1.0):
    for name, value in {"MOVE_S": move, "FRESH_S": fresh, "RELOAD_S": 0.1, "SETTLE_S": 0.05}.items():
        monkeypatch.setattr(cc, name, value, raising=False)


WEEK = TODAY - timedelta(days=TODAY.weekday())


def settled(cal, seconds=1.2):
    """Where the calendar is once everything that was pressed has landed."""
    time.sleep(seconds)
    cal.page()
    return cal.first()


def test_the_turn_away_is_seen_before_the_turn_back_and_the_answer_is_read_from_the_asked_week(monkeypatch):
    """The turn had 1.5 s and a move 2.5 s: when the other week showed later, the look saw the old week, answered
    "not there" from it, and the calendar went on to the next week behind its back."""
    slow_times(monkeypatch)
    cal = Slow([at(TODAY, "09:00", "09:30")], view="week", delay=0.3)
    got = cc.look(cal, 5, TITLE, TODAY, "09:00", today=TODAY, fresh=True, seconds=6.0)
    assert got.state == "absent" and got.facts["reloads"] == 1, got
    assert cal.due is None and settled(cal) == WEEK, "the calendar is on the week that was asked about, and stays"


def test_an_event_that_shows_after_the_turn_is_found_on_its_own_week(monkeypatch):
    slow_times(monkeypatch)
    cal = Slow([at(TODAY, "09:00", "09:30")], view="week", delay=0.3, shows_at=0.9)
    got = cc.look(cal, 5, TITLE, TODAY, "09:00", today=TODAY, fresh=True, seconds=6.0)
    assert got.state == "found" and settled(cal) == WEEK, got


def test_a_turn_that_lands_after_its_time_is_undone_and_never_answered_from(monkeypatch):
    """A next that shows later than a move may take: nothing is answered from the other week, and the calendar is
    brought back to the asked one when the late move lands."""
    slow_times(monkeypatch, move=0.4)
    cal = Slow([at(TODAY, "09:00", "09:30")], view="week", delay=0.7)
    got = cc.look(cal, 5, TITLE, TODAY, "09:00", today=TODAY, fresh=True, seconds=6.0)
    assert got.state in ("absent", "unknown") and got.facts["reloads"] == "lost", got
    assert settled(cal, 1.5) == WEEK, got.facts


def test_a_calendar_that_shows_other_days_when_the_answer_is_due_gives_none(monkeypatch):
    """``holds``: the look moved the calendar, and a new reading does not show the asked day: not known, and back."""
    window = Window([OTHER], hwnd=5, kind="fields")
    app = App(window)
    looker = cc._Looker(app, 5, TITLE, DAY, "19:00", page_only=False, seconds=5.0, fresh=False, today=TODAY, stop=None)
    assert looker.read() and looker.go_to_day() == "" and looker.facts["moves"] == 1
    window.at = DAY + timedelta(days=7)  # a move that landed late
    out = looker.not_found(None, "")
    assert out.state == "unknown" and "other days" in out.why and looker.facts["drifted"] is True, out
    assert window.first() <= DAY < window.first() + timedelta(days=7)  # and it is back on the asked week


def test_a_day_read_while_the_calendar_went_elsewhere_was_not_read(monkeypatch):
    """The scroll through the day: a stop that shows other days is no reading of the day."""
    window = Window([OTHER], hwnd=5, kind="fields")
    app = App(window)
    scroll, stops = app.scroll, []

    def drifting(area, percent=None):
        if percent is not None:
            stops.append(percent)
            if len(stops) == 2:
                window.at = DAY + timedelta(days=7)
        return scroll(area, percent)

    app.scroll = drifting
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts.get("drifted") is True, got
    assert got.facts.get("stops", 0) == 1 and "other days" in got.why, got  # and it reads no further there


# =========================================================================== 5. a second name


def all_day(window, name="standup"):
    real = window.page

    def page(hwnd=0, page_only=False):
        out = real(hwnd, page_only)
        if window.showing and window.new is None:
            out.items.append(Element(5000, "button", f"{name}, all day event, January 1, 2027", rect=(700, 82, 120, 14),
                                     screen_rect=(700, 82, 120, 14), ref=(window, "all day")))
        return out

    window.page = page


@pytest.mark.parametrize("title", ["standup", "standup meeting"])
def test_a_second_name_is_looked_for_when_an_event_without_a_time_has_it(monkeypatch, caplog, title):
    """"is the standup meeting on my calendar": "standup meeting" is not there, and an event that lasts all day is
    called "standup". Only events with a time were remembered from the first look, so "standup" got "not there"."""
    window = Window([at(DAY, "09:00", "10:00", "Budget")], hwnd=5, kind="fields", at=DAY, heads=True)
    all_day(window)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).check("is the standup meeting on my Teams calendar on Friday the 1st of January?",
                                                   title=title, when="Friday 1 January", app="teams")
    assert out["data"].get("found") is not False and not out["summary"].startswith("No,"), out["summary"]
    assert len(looks(caplog)) == 2 and out["summary"].startswith("Not known"), looks(caplog)


def test_a_second_name_that_nothing_on_the_day_has_gets_the_first_looks_answer(monkeypatch, caplog):
    """All of the day was read a moment ago: no second reading for a name that nothing on it has."""
    window = Window([at(DAY, "09:00", "10:00", "Budget")], hwnd=5, kind="fields", at=DAY, heads=True)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).check("is the standup meeting on my Teams calendar on Friday the 1st of January?",
                                                   title="standup meeting", when="Friday 1 January", app="teams")
    assert out["data"]["found"] is False and len(looks(caplog)) == 1, looks(caplog)
    assert len(cc.likely_names("standup meeting", "is the standup meeting on my Teams calendar")) == 2


# =========================================================================== 6. which button is the Calendar's


@pytest.mark.parametrize("click_opens", [True, False])
def test_a_link_called_calendar_in_a_message_is_never_pressed_or_clicked(click_opens):
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=click_opens)
    real, hit = window.page, []

    def page(hwnd=0, page_only=False):
        out = real(hwnd, page_only)
        if not window.showing:
            for n, role in ((6000, "link"), (6001, "row")):
                out.items.append(Element(n, role, "Calendar", rect=(400, 300 + n % 2 * 40, 60, 18),
                                         screen_rect=(400, 300 + n % 2 * 40, 60, 18), ref=(window, "in a message")))
        return out

    window.page = page
    app = App(window)
    press, click = app.press, app.click
    app.press = lambda item: hit.append(("press", item.role)) or True if item.role in ("link", "row") else press(item)
    app.click = lambda hwnd, item: hit.append(("click", item.role)) or True if item.role in ("link", "row") else click(hwnd, item)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert hit == [] and got.state == ("found" if click_opens else "unknown"), (hit, got)


def test_with_a_button_known_by_teams_own_id_none_is_taken_by_its_name():
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True)
    real, hit = window.page, []

    def page(hwnd=0, page_only=False):
        out = real(hwnd, page_only)
        if not window.showing:
            out.items.insert(0, Element(900, "button", "Calendar", automation_id=TEAMS_ID, screen_rect=(0, 300, 60, 50),
                                        ref=(window, "by id")))
        return out

    window.page = page
    app = App(window)
    press, click = app.press, app.click
    app.press = lambda item: hit.append(("press", item.ref[1])) or True if item.name == "Calendar" else press(item)
    app.click = lambda hwnd, item: hit.append(("click", item.ref[1])) or True if item.name == "Calendar" else click(hwnd, item)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and hit and {ref for _way, ref in hit} == {"by id"}, hit


def test_what_can_be_the_calendar_button():
    def found(role, name, aid="", rect=(400, 300, 60, 18)):
        bar = el(1, "button", "Chat", rect=(0, 60, 60, 50))  # the app's own bar, at the window's left edge
        return bool(cc.calendar_buttons(SimpleNamespace(items=[bar, el(2, role, name, rect=rect, aid=aid)], offscreen=set())))

    assert found("button", "Calendar") and found("tab", "Calendar (Ctrl+3)") and found("radio", "Agenda")
    # in a message, in a list of chats, in a menu: never
    assert not found("link", "Calendar") and not found("row", "Calendar", rect=(70, 300, 250, 40)) and not found("menuitem", "Calendar")
    assert found("link", "Calendar", rect=(4, 120, 56, 50))  # as an app's bar has it: narrow, at the edge
    assert found("link", "x", TEAMS_ID) and found("row", "x", TEAMS_ID)  # Teams' own id is Teams' own button
    both = SimpleNamespace(items=[el(1, "button", "Calendar"), el(2, "button", "x", aid=TEAMS_ID)], offscreen=set())
    assert [(i.n, how) for i, how in cc.calendar_buttons(both)] == [(2, "id")]


# =========================================================================== 7. the calendar is left as it was


def no_day(window):
    real = window._more

    def more(out):
        real(out)
        out.items = [i for i in out.items if i.name != "Day"]

    window._more = more


@pytest.mark.parametrize("dead_views", [False, True])
def test_a_list_of_views_that_has_no_day_is_shut_again_however_it_opened(dead_views):
    """It stayed open when it had opened for a click only: the code that shut it looked for one control named for the
    view, and with the list open there are two ("Week" the button, "Week" in the list)."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=dead_views)
    no_day(window)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["day_view"] == "list without Day", got
    assert window.list_open is False and window.view == "week" and not got.aside
    assert window.clicked == (["views", "views"] if dead_views else [])  # opened and shut the way that opened it


def test_a_list_whose_day_does_nothing_is_shut_again():
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    press = window.press
    window.press = lambda item: (window.pressed.append("Day (nothing)") or True) if item.name == "Day" else press(item)
    app = App(window)
    click = window.click
    window.click = lambda hwnd, item: (window.clicked.append("Day (nothing)") or True) if item.name == "Day" else click(hwnd, item)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["day_view"] == "list, no change", got
    assert window.list_open is False and window.view == "week" and not got.aside


def test_a_list_that_can_not_be_shut_is_told_in_the_answer(monkeypatch):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    no_day(window)
    press, opened = window.press, []

    def once(item):  # the control opens its list, and takes nothing after that
        if isinstance(item.ref, tuple) and item.ref[1] == "views":
            if opened:
                return True
            opened.append(1)
        return press(item)

    window.press = once
    window.click = lambda hwnd, item: True
    out = Desk(App(window), monkeypatch).check(ASK, title=TITLE, when=WHEN, app="teams")
    assert window.list_open is True and "its list of views was left open" in out["summary"], out["summary"]


def test_a_view_that_can_not_be_put_back_is_told_in_the_answer(monkeypatch):
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    press = window.press
    window.press = lambda item: True if item.name in ("Week", "Work week", "Month") else press(item)
    window.click = lambda hwnd, item: True
    out = Desk(App(window), monkeypatch).check(ASK, title=TITLE, when=WHEN, app="teams")
    assert out["data"]["found"] is False and window.view == "day", out
    assert "the calendar was left in its day view" in out["summary"], out["summary"]


def test_a_view_kept_for_the_event_it_shows_is_put_back_by_the_next_look_that_shows_none():
    """As after Delete: the look that found the event leaves the Day view for it, the look after it puts the week back."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and window.view == "day" and "day view now" in got.aside, got
    assert "day view now" in cc.seen_text(got, TITLE, DAY)
    window.entries.remove(MADE)  # it is deleted
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "absent" and window.view == "week" and not got.aside, got


def test_a_view_the_user_chose_meanwhile_is_left_alone():
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and window.view == "day"
    window.view = "work week"  # the user's own choice since
    window.entries.remove(MADE)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY, seconds=3.0)
    assert got.state == "absent" and window.view == "work week", got
    assert "Week" not in window.pressed and "Week" not in window.clicked


def test_a_look_that_only_confirms_puts_the_view_back_also_when_it_found_the_event():
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, show=False)
    assert got.state == "found" and window.view == "week" and got.in_view is False and not got.aside, got
    assert "which is back as it was" in cc.seen_text(got, TITLE, DAY)


def test_a_day_that_was_asked_to_be_shown_keeps_the_view_that_shows_it():
    window = Window([MADE], hwnd=5, kind="fields", view="month", day_button=True)
    app = App(window)
    got = cc.look(app, 5, "", DAY, today=TODAY, show_only=True)
    assert got.state == "shown" and window.view == "day" and not got.aside, got
    cc.look(app, 5, "nothing of that name", DAY, "", today=TODAY)  # and it is the user's own view from then on
    assert window.view == "day"


# =========================================================================== 8. the way that worked, by app


def test_the_way_that_worked_in_one_app_is_not_taken_for_another(monkeypatch):
    """Its key was (a page or not, what): the Teams app and the new Outlook shared it."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    app = App(window)
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and window.clicked == ["Calendar"]
    window.showing = False
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "olk.exe", raising=False)
    window.url = "https://outlook.office.com/calendar/"
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"
    assert window.pressed.count("Calendar") == 2, (window.pressed, window.clicked)  # its own action first, there
    window.showing = False
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "ms-teams.exe", raising=False)
    window.url = "https://teams.microsoft.com/v2/"
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"
    assert window.pressed.count("Calendar") == 2 and window.clicked.count("Calendar") == 3  # and the click first, here


def test_a_click_that_can_not_be_sent_falls_back_to_the_press():
    """It counted as "refused" and was tried again the same way three times; the press was never tried."""
    window = Window([MADE], hwnd=5, kind="fields", dead_moves=True)
    app = App(window)
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and len(window.clicked) == 1
    window.at, window.dead_moves = TODAY, False
    window.click = lambda hwnd, item: False  # something is over the button now: no click can be sent
    presses = len(window.pressed)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and len(window.pressed) == presses + 1 and "moves_refused" not in got.facts, got


# =========================================================================== 9. no wait without something to wait for


def with_teams_id(window):
    real = window.page

    def page(hwnd=0, page_only=False):
        out = real(hwnd, page_only)
        for i in out.items:
            if i.name == "Calendar" and i.role == "button":
                i.automation_id = TEAMS_ID
        return out

    window.page = page


def test_teams_own_calendar_button_is_clicked_first(caplog):
    """In each check against the real Teams it took the press and did nothing: ``WAY_S`` of waiting, in every run's
    first look. Known by Teams' own id, it gets the click first."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    with_teams_id(window)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and window.pressed.count("Calendar") == 0 and window.clicked == ["Calendar"], got
    assert got.facts["calendar_ways"] == "click:view" and got.facts["calendar_by"] == "id"


def test_its_press_comes_first_again_once_it_was_seen_to_work():
    window = Window([MADE], hwnd=5, kind="fields", showing=False)
    with_teams_id(window)
    app = App(window)
    window.click = lambda hwnd, item: False  # no click can be sent: its own action opens it
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and window.pressed.count("Calendar") == 1
    window.showing, sent = False, []
    window.click = lambda hwnd, item: sent.append(item.name) or False
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and sent == []


def test_without_a_turn_there_is_no_second_wait(monkeypatch):
    """A look with too little time for the turn: it waited the second half of ``FRESH_S`` all the same."""
    for name, value in {"FRESH_S": 1.6, "MOVE_S": 1.2, "SETTLE_S": 0.05}.items():  # a move may take longer than is left
        monkeypatch.setattr(cc, name, value)
    window = Window([OTHER], hwnd=5, kind="fields", at=DAY)
    began = time.monotonic()
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, fresh=True, seconds=1.0)
    assert time.monotonic() - began < 0.6 and got.facts["reloads"] == "no time", got
    assert not any("next" in name or "previous" in name for name in window.pressed)  # and no turn without time for it


def test_a_day_button_that_does_nothing_costs_a_short_wait_for_each_way(monkeypatch):
    """``MOVE_S`` for each way was waited for a view that never changed: now ``WAY_S`` for a page that stays as it is."""
    monkeypatch.setattr(cc, "MOVE_S", 1.0)
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    press = window.press
    window.press = lambda item: True if item.name == "Day" else press(item)
    window.click = lambda hwnd, item: True
    began = time.monotonic()
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["day_view"] == "button, no change" and time.monotonic() - began < 0.9, got


def test_the_first_wait_after_save_leaves_the_turn_its_time(monkeypatch):
    for name, value in {"MOVE_S": 2.5, "SETTLE_S": 1.2, "FRESH_S": 5.0}.items():
        monkeypatch.setattr(cc, name, value)

    def first(seconds, fresh=True, reloaded=False):
        looker = cc._Looker(App(Window([MADE], hwnd=5, kind="fields")), 5, TITLE, DAY, "19:00", page_only=False,
                            seconds=seconds, fresh=fresh, today=TODAY, stop=None)
        looker.reloaded = reloaded
        return looker.first_wait()

    assert first(9.0) == 2.5  # all of its half when there is time for the turn after it
    assert 1.9 < first(7.0) <= 2.0  # 5 s are kept for the turn and what comes after it
    assert first(6.0) == 1.2 and first(2.0) == 1.2  # never less than a look waits for a day's entries anyway
    assert first(6.0, reloaded=True) == 2.5 and first(9.0, fresh=False) == 1.2


class Leaves(Window):
    """Teams goes back to its chat when the form closes; its Calendar button takes the press and does nothing."""

    def _store(self):
        super()._store()
        self.showing, self.dead_calendar = False, True


def test_from_the_chat_the_turn_fits_into_the_first_look(monkeypatch, caplog):
    """The first wait took what the turn needed: an event that only shows once its week is drawn anew was found by
    the third look. Times as in the app, a fifth of them."""
    for name, value in {"MOVE_S": 0.5, "SETTLE_S": 0.24, "FRESH_S": 1.0, "WAY_S": 0.3, "OPEN_S": 0.8}.items():
        monkeypatch.setattr(cc, name, value)
    monkeypatch.setattr(ef, "LOOK_S", 1.8)
    window = Leaves(hwnd=5, kind="fields", shows_on_load=2, click_opens=True)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).say(app="teams")
    assert out["verified"] is True and out["data"]["saved"] is True, (out["summary"], looks(caplog))
    assert len(looks(caplog)) == 1 and "reloads 1" in looks(caplog)[0], looks(caplog)


# =========================================================================== parts that no test noticed


def test_a_fold_on_the_day_ends_the_first_wait_of_a_look_after_save(monkeypatch):
    """No waiting shows an event that is behind a fold: the Day view at once."""
    monkeypatch.setattr(cc, "FRESH_S", 3.0)
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    began = time.monotonic()
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, fresh=True)
    assert got.state == "found" and time.monotonic() - began < 1.0 and "reloads" not in got.facts, got


def test_a_new_event_that_shows_behind_another_one_after_the_turn_is_found_in_the_first_look(monkeypatch, caplog):
    """The whole check on the stand-in page, with an earlier run's event at that very time: the new event showed once
    its week was drawn anew, folded behind the other one. The look scrolled through the week all the same, had no
    time left for the Day view, and the make took 23 s and three looks."""
    window = Window([OTHER], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, shows_on_load=2)
    folded = window._folded
    window._folded = lambda: {} if window.held is not None else folded()  # no "+1 more" for an event that does not show yet
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(App(window), monkeypatch).say(app="teams")
    seen = looks(caplog)
    assert out["verified"] is True and out["data"]["saved"] is True, (out["summary"], seen)
    assert len(seen) == 1 and "reloads 1" in seen[0] and "folded week" in seen[0] and "stops" not in seen[0], seen
    assert window.view == "week" and window.list_open is False


def test_a_fold_that_only_shows_further_down_the_day_is_unfolded_after_the_scroll_and_the_turn_is_made_once():
    """Events at 03:00, out of view, and a page that names only what is in view: the fold shows while the day is
    scrolled through. The Day view then; and the turn away and back is not made a second time there."""
    early, mine = at(DAY, "03:00", "04:00", "Review"), at(DAY, "03:00", "04:00")
    window = Window([early, mine], hwnd=5, kind="fields", folds=True, heads=True, day_button=True, at=DAY)
    real = window.page

    def in_view_only(hwnd=0, page_only=False):
        out = real(hwnd, page_only)
        out.items = [i for i in out.items if not (i.n in out.offscreen and (cc._MORE.match(i.name) or cc.is_entry(i)))]
        return out

    window.page = in_view_only
    got = cc.look(App(window), 5, TITLE, DAY, "03:00", today=TODAY, fresh=True)
    assert got.state == "found" and got.facts["folded"] == "week" and got.facts["reloads"] == 1, got
    assert sum("next" in name.lower() for name in window.pressed) == 1, window.pressed


def test_a_list_of_views_is_not_opened_without_time_to_choose_from_it():
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, at=DAY)
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY, seconds=1.0)
    assert got.facts["day_view"] == "list, no time for it" and "views" not in window.pressed and window.clicked == [], got
    assert got.state == "unknown" and window.list_open is False


def test_two_controls_that_can_be_the_view_are_none():
    def page(*names):
        return SimpleNamespace(items=[el(n, "button", name, rect=(100 * n, 5, 60, 30)) for n, name in enumerate(names, 1)],
                               offscreen=set())

    assert cc.day_view_button(page("Day")) is not None and cc.day_view_button(page("Day", "Day view")) is None
    assert cc.view_switch(page("Week"), "week") is not None and cc.view_switch(page("Week", "Week"), "week") is None
    assert cc.view_switch(page("Work week"), "week") is None and cc.view_switch(page("Work week"), "work week") is not None
    assert cc.day_view_button(page("اليوم")) is None  # Arabic's "today": the Today button, never the Day view


def test_with_two_day_controls_neither_is_pressed():
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    real = window._more

    def two(out):
        real(out)
        out.items.append(Element(4999, "tab", "Day", rect=(300, 40, 60, 30), screen_rect=(300, 40, 60, 30), ref=(window, "Day")))

    window._more = two
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["day_view"] == "several" and "Day" not in window.pressed, got


def test_show_calendar_presses_nothing_with_a_new_events_form_open():
    window = Window([MADE], hwnd=5, kind="fields", showing=False, form=True)
    app = App(window)
    page, why = cc.show_calendar(app, 5, today=TODAY)
    assert page is None and "form is open" in why and window.pressed == [] and window.clicked == [], (why, window.pressed)
