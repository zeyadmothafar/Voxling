"""The guards of ``scripts/real_checks/screen_steps.py``, on made-up windows.

That check runs in everyday apps on the user's own PC while they are away. These tests never run it for real (``--real``
refuses under pytest): they try what its guards let through and what they stop, and what it leaves behind."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_screen_steps import App as Window
from tests.test_screen_steps import button
from voxling.core.types import ElementTable, WindowInfo

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "screen_steps.py"
OURS, DIALOG, THEIRS = 50, 51, 99
PRIVATE = "Dana's salary review"


@pytest.fixture(scope="module")
def sc():
    spec = importlib.util.spec_from_file_location("real_check_screen_steps", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


class FakeWin:
    """Windows, made up: nobody has touched the PC for ten minutes."""

    def __init__(self, tmp: Path | None = None):
        self.idle, self.touch, self.lock, self.full = 600.0, 1000, False, False
        self.infront, self.wins = THEIRS, {THEIRS: ("Chrome_WidgetWin_1", PRIVATE)}
        self.started, self.closed, self.tmp, self.small = [], [], tmp, False
        self.opens = ("ApplicationFrameWindow", "Calculator")
        self.clock, self.at = 700_000, (400, 300)  # Windows' ms count, and the pointer

    def now(self):
        return self.clock

    def pointer(self):
        return self.at

    def touched(self, after=0):
        """The mouse or the keyboard, by whomever, so many ms from now."""
        self.clock = (self.clock + after) & 0xFFFFFFFF
        self.touch = self.clock

    def last_input(self):
        return self.touch

    def idle_s(self):
        return self.idle

    def locked(self):
        return self.lock

    def busy_screen(self):
        return self.full

    def front(self):
        return self.infront

    def main_of(self, hwnd):
        return OURS if hwnd == DIALOG else hwnd

    def owned(self, main):
        return [DIALOG] if main == OURS else []

    def windows(self):
        return dict(self.wins)

    def there(self, hwnd):
        return hwnd in self.wins

    def minimised(self, hwnd):
        return self.small

    def close(self, hwnd):
        self.closed.append(hwnd)
        self.wins.pop(hwnd, None)

    def start(self, command):
        self.started.append(command)
        if self.opens:
            self.wins[OURS] = self.opens

    def documents(self):
        return self.tmp


def ours(e, hwnd=OURS):
    return replace(e, ref=SimpleNamespace(hwnd=hwnd))


def guard(sc, win=None, steps=()):
    win = win or FakeWin()
    win.infront = OURS
    presence = sc.Presence(win)
    assert presence.why_not() == ""
    g = sc.Guard(win, presence)
    g.main, g.steps = OURS, tuple(steps)
    return g


# --------------------------------------------------------------------------- when it may run at all


def test_without_real_it_prints_the_plan_and_touches_nothing(sc, monkeypatch, capsys):
    monkeypatch.setattr(sc, "Win", lambda: pytest.fail("Windows was asked"))
    assert sc.main([]) == 0
    said = capsys.readouterr().out
    assert "no mouse, no keyboard and no paid call" in " ".join(said.split()) and all(n in said for n in sc.NAMES)


def test_it_refuses_under_pytest(sc, monkeypatch):
    monkeypatch.setattr(sc, "Win", lambda: pytest.fail("Windows was asked"))
    assert sc.main(["--real"]) == 2


@pytest.mark.parametrize("case, words", [("used", "was used 5 s ago"), ("locked", "locked"), ("film", "full-screen")])
def test_it_does_not_start_while_the_pc_is_in_use(sc, tmp_path, case, words):
    win = FakeWin(tmp_path)
    win.idle, win.lock, win.full = 5.0 if case == "used" else 600.0, case == "locked", case == "film"
    check = sc.Check(win, tmp_path / "out.json", sc.NAMES)
    assert asyncio.run(check.run(lambda: pytest.fail("the screen was asked"))) == 3
    assert words in json.loads((tmp_path / "out.json").read_text())["stopped"] and win.started == []


# --------------------------------------------------------------------------- what is let through


def test_only_the_controls_of_the_steps_can_be_pressed_and_only_in_its_own_window(sc):
    app = Window()
    g = guard(sc, steps=(sc.Press(("Help",), (), "press"), sc.Press(("Text",), (), "set_value", "mine")))
    hands = sc.Hands(app, g)
    assert hands.act(ours(button(1, "Help")), "invoke").ok and app.pressed == ["Help"]
    assert hands.act(ours(button(1, "Help"), DIALOG), "select").ok  # a menu or a dialog of that window
    box = ours(button(2, "Text", role="field"))
    assert hands.act(box, "set_value", "mine").ok
    before = list(app.pressed)
    for e, action, text in ((ours(button(3, "Delete")), "invoke", ""), (ours(button(3, "Send")), "invoke", ""),
                            (ours(button(1, "Help"), THEIRS), "invoke", ""), (button(1, "Help"), "invoke", ""),
                            (box, "set_value", "something else"), (box, "invoke", ""),
                            (ours(button(1, "Help", secure=True)), "invoke", ""), (ours(button(1, "Help")), "close", "")):
        got = hands.act(e, action, text)
        assert not got.ok and got.error == "refused", (e.name, action)
    assert app.pressed == before and sum(g.refused.values()) == 8


def test_nothing_in_a_step_is_called_like_something_that_sends_saves_or_deletes(sc, tmp_path):
    from voxling.core.safety import label_risk

    for name, app in sc.apps(tmp_path / "Voxling test 1A2B3C", "Voxling row 45").items():
        for step in app.steps:
            assert not any(label_risk(n, "button") for n in step.names), name


def test_a_touch_ends_it_and_it_stays_ended(sc):
    win, app = FakeWin(), Window(ours(button(1, "Help")))
    g = guard(sc, win, (sc.Press(("Help",)),))
    hands, eyes = sc.Hands(app, g), sc.Eyes(app, g)
    win.touch += 1
    for ask in (lambda: hands.act(app.els[0], "invoke"), eyes.grab_image, lambda: hands.snapshot(None, OURS)):
        with pytest.raises(sc.Stop):
            ask()
    g.presence.last = win.touch  # whatever comes after it, this app is over
    with pytest.raises(sc.Stop):
        hands.act(app.els[0], "invoke")
    assert app.pressed == [] and app.seq == 0


def test_no_picture_and_no_reading_of_another_window(sc):
    win, app = FakeWin(), Window(button(1, "Help"))
    g = guard(sc, win)
    win.infront = THEIRS
    with pytest.raises(sc.Stop):
        sc.Eyes(app, g).grab_image()
    with pytest.raises(sc.Stop):
        sc.Hands(app, guard(sc)).snapshot(None, THEIRS)
    assert app.seq == app.looks == 0


def test_the_guard_has_no_other_way_to_the_apps(sc):
    hands, eyes = sc.Hands(Window(), guard(sc)), sc.Eyes(Window(), guard(sc))
    for thing, name in ((hands, "real_act"), (hands, "focus_terminal"), (hands, "full_text"), (eyes, "close")):
        assert not hasattr(thing, name)
    none = sc.NoHands()
    with pytest.raises(sc.Stop):
        none.post([])
    assert none.refused == 1 and not sc.NoMonitor().healthy()


# --------------------------------------------------------------------------- one app from start to end


def calculator(win):
    keys = {"num5Button": "Five", "plusButton": "Plus", "num7Button": "Seven", "equalButton": "Equals"}
    app = Window(*(ours(button(i, name, 40 + 90 * i, 300, 80, 40, automation_id=aid))
                   for i, (aid, name) in enumerate(keys.items(), start=1)))
    app.els.append(ours(button(9, "Display is 0", 40, 100, 300, 40, role="text", actions=frozenset())))  # no id: as a look has it
    app.wait_change = lambda *_a: None
    typed = []

    def show():
        typed.append(app.pressed[-1])
        app.ink = len(typed)
        now = {4: "Display is 12"}.get(len(typed), f"Display is {5 if len(typed) < 3 else 7}")
        app.els = [replace(e, name=now) if e.role == "text" else e for e in app.els]

    app.on = {name: show for name in keys.values()}
    info = WindowInfo(hwnd=OURS, pid=1, app="calc", title="Calculator", rect=(0, 0, 800, 600))

    def snapshot(frame, hwnd=None, *, limit=160):
        app.tick()
        return ElementTable(elements=list(app.els), window=info, frame_seq=frame.seq if frame else 0)

    app.snapshot = snapshot

    def activate(hwnd):
        win.infront = hwnd
        win.touched()  # Voxling's own empty input event
        return True

    shell = SimpleNamespace(foreground=lambda: info, activate=activate, window_info=lambda h: info, window_at=lambda x, y: info)
    return app, SimpleNamespace(elements=app, capture=app, shell=shell)


def test_the_calculator_part_works_it_out_closes_it_and_puts_the_old_window_back(sc, tmp_path):
    win = FakeWin(tmp_path)
    app, real = calculator(win)
    check = sc.Check(win, tmp_path / "out.json", ("calculator",))
    code = asyncio.run(check.run(lambda: real))
    text = (tmp_path / "out.json").read_text()
    got = json.loads(text)["apps"]["calculator"]
    assert code == 0 and got["as_asked"] and app.pressed == ["Five", "Plus", "Seven", "Equals"], got
    assert [s["step"] for s in got["steps"]] == ["5", "+", "7", "="] and got["questions"] == got["wanted_the_mouse"] == 0
    assert win.closed == [OURS] and win.infront == THEIRS and PRIVATE not in text
    assert (got["ended"], got["checked"]) == ("", "yes") and got["end_checks"][-1]["signs"]["display"] is True
    assert set(got["changes"]) == {"cannot tell"}


def test_a_sum_in_digits_needs_no_reply_of_the_model(sc, tmp_path):
    win = FakeWin(tmp_path)
    app, real = calculator(win)
    check = sc.Check(win, tmp_path / "out.json", ("sum",))
    assert asyncio.run(check.run(lambda: real)) == 0
    got = check.result["apps"]["sum"]
    assert app.pressed == ["Five", "Plus", "Seven", "Equals"] and got["as_asked"] and got["replies"] == 0, got
    assert [s["step"] for s in got["steps"]] == ["5", "+", "7", "="] and not got["refused"]


def test_the_display_page_is_opened_from_out_of_view(sc, tmp_path):
    win = FakeWin(tmp_path)
    win.opens = ("ApplicationFrameWindow", "Settings")
    app, real = calculator(win)
    link = ours(button(9, "Advanced display settings", 40, 300, 200, 30, role="link"))
    app.els, app.beyond = [ours(button(1, "Night light", 40, 100))], [link]
    app.on = {"scroll": lambda: setattr(app, "els", [link]),
              link.name: lambda: (setattr(app, "ink", 1), setattr(app, "els", [ours(button(2, "Refresh rate", 40, 100, role="text"))]))}
    check = sc.Check(win, tmp_path / "out.json", ("display",))
    assert asyncio.run(check.run(lambda: real)) == 0, check.result
    got = check.result["apps"]["display"]
    assert got["as_asked"] and got["scrolls"] == 0 and got["steps"][0]["found"] == "out of view" and win.started


def test_a_result_that_never_shows_says_what_the_end_check_saw(sc, tmp_path):
    win = FakeWin(tmp_path)
    app, real = calculator(win)
    app.on["Equals"] = lambda: setattr(app, "ink", 9)  # the display stays at 7
    check = sc.Check(win, tmp_path / "out.json", ("calculator",))
    assert asyncio.run(check.run(lambda: real)) == 1
    got = check.result["apps"]["calculator"]
    assert got["state"] == "failed" and got["checked"] == "no" and len(got["end_checks"]) == 3
    assert not any(any(e["signs"].values()) for e in got["end_checks"])


@pytest.mark.parametrize("els, title, want", [
    ([button(1, "Voxling row 45", role="listitem")], "Voxling test", {"title": False, "place": False}),  # not open yet
    ([button(1, "Address: C:\\d\\Voxling row 45", role="tab")], "Voxling test", {"title": False, "place": True}),
    ([], "Voxling row 45", {"title": True, "place": False}),
])
def test_an_open_folder_is_told_by_the_title_or_the_address(sc, els, title, want):
    table = ElementTable(elements=els, window=WindowInfo(hwnd=OURS, title=title))
    assert sc.apps(None, "Voxling row 45")["explorer"].shows(table) == want


def test_an_input_that_windows_makes_for_its_own_press_does_not_end_it(sc, tmp_path):
    win = FakeWin(tmp_path)
    app, real = calculator(win)
    for name, show in list(app.on.items()):  # as the Help menu of Notepad did in the first real run
        app.on[name] = lambda show=show: (show(), win.touched(40))
    check = sc.Check(win, tmp_path / "out.json", ("calculator",))
    assert asyncio.run(check.run(lambda: real)) == 0
    got = check.result["apps"]["calculator"]
    assert got["as_asked"] and len(app.pressed) == 4 and got["own_inputs"] >= 4 and not check.result["stopped"]


def presence(sc):
    win = FakeWin()
    p = sc.Presence(win)
    assert p.why_not() == ""
    return win, p


@pytest.mark.parametrize("start", [700_000, 0xFFFFFFFF - 50])  # also when Windows' count starts again at 0
def test_the_click_of_a_press_may_come_a_moment_after_it(sc, start):
    win, p = presence(sc)
    win.clock = start
    p.own(lambda: None)
    win.touched(120)
    p.look()
    p.look()
    assert p.own_inputs == 1


@pytest.mark.parametrize("case", ["between two presses", "after its own click", "before any press", "before the press began"])
def test_a_real_touch_still_ends_it(sc, case):
    win, p = presence(sc)
    if case == "before the press began":
        win.touched(1000)
        with pytest.raises(sc.Stop):
            p.own(lambda: pytest.fail("it was pressed"))
        return
    if case != "before any press":
        p.own(lambda: win.touched(20) if case == "after its own click" else None)
        p.look()
    win.touched(sc.OWN_MS + 1)
    with pytest.raises(sc.Stop, match="the user is back"):
        p.look()


def test_a_mouse_that_moves_during_a_press_ends_it(sc):
    win, p = presence(sc)
    p.own(lambda: (win.touched(20), setattr(win, "at", (410, 300))))
    with pytest.raises(sc.Stop, match="pointer moved"):
        p.look()


def test_a_pointer_that_windows_puts_back_a_moment_later_does_not(sc, monkeypatch):
    win, p = presence(sc)
    p.own(lambda: (win.touched(20), setattr(win, "at", (410, 300))))
    monkeypatch.setattr(sc.time, "sleep", lambda _s: setattr(win, "at", (400, 300)))
    p.look()
    assert p.own_inputs == 1


def test_a_touch_in_the_middle_stops_it_and_its_window_is_still_closed(sc, tmp_path):
    win = FakeWin(tmp_path)
    app, real = calculator(win)
    show = app.on["Plus"]
    app.on["Plus"] = lambda: (show(), win.touched(20), setattr(win, "at", (1, 1)))
    check = sc.Check(win, tmp_path / "out.json", ("calculator", "paint"))
    asyncio.run(check.run(lambda: real))
    got = check.result
    assert app.pressed == ["Five", "Plus"] and got["stopped"] == sc.MOVED
    assert win.closed == [OURS] and len(win.started) == 1 and "paint" not in got["apps"]


@pytest.mark.parametrize("name, wins, small, why", [
    ("settings", {OURS: ("ApplicationFrameWindow", "Settings")}, False, "it is the user's"),
    ("teams", {}, False, "not open"),
    ("teams", {OURS: ("TeamsWebView", "a"), DIALOG: ("TeamsWebView", "b")}, False, "more than one"),
    ("teams", {OURS: ("TeamsWebView", "a")}, True, "minimised"),
])
def test_a_window_of_the_users_is_left_alone(sc, tmp_path, name, wins, small, why):
    win = FakeWin(tmp_path)
    win.wins.update(wins)
    win.small = small
    app, real = calculator(win)
    check = sc.Check(win, tmp_path / "out.json", (name,))
    asyncio.run(check.run(lambda: real))
    assert why in check.result["apps"][name]["why"] and win.started == win.closed == [] and app.pressed == []


def test_teams_with_a_form_open_is_left_alone(sc):
    form = [button(1, "Add title", role="field"), button(2, "Start date", role="field"),
            button(3, "Start time", role="field"), button(4, "Save")]
    assert "form" in sc._teams_busy(ElementTable(elements=form))
    assert sc._teams_busy(ElementTable(elements=[button(1, "Calendar"), button(2, "Chat")])) == ""
    assert sc._teams_busy(ElementTable()) != ""


def test_only_a_button_called_calendar_is_pressed_in_teams(sc):
    step = sc.apps(None, "x")["teams"].steps[0]
    assert step.fits(button(1, "Calendar (Ctrl+Shift+3)")) and step.fits(button(1, "Calendar", role="tab"))
    assert not step.fits(button(1, "Calendar", role="listitem")) and not step.fits(button(1, "Calendar sync, 3 pm"))


# --------------------------------------------------------------------------- opening a folder in File Explorer


def explorer(sc, tmp_path, monkeypatch, *, look=True, late=0.0):
    """The Explorer part with the real gate and the real lookup of what a row opens, on a real folder in a temp folder. Only
    the question "which folder does this window show?" is answered here."""
    from voxling.win import desktop_view, what_opens

    win = FakeWin(tmp_path)
    check = sc.Check(win, tmp_path / "out.json", ("explorer",))
    make = check.make_folder

    def made():
        folder = make()
        win.opens = ("CabinetWClass", folder.name)
        monkeypatch.setattr(what_opens, "_look", lambda hwnd, how: ([folder], [], []))
        return folder

    check.make_folder = made
    monkeypatch.setattr(desktop_view, "_on_sta_thread", lambda work, _limit: work())
    app, real = calculator(win)
    app.els = [ours(button(1, check.row, 40, 100, 300, 30, role="listitem", actions=frozenset({"invoke", "select"})))]
    title = [""]

    def info(*_a):
        return WindowInfo(hwnd=OURS, pid=1, app="explorer", title=title[0] or win.opens[1], rect=(0, 0, 800, 600))

    def open_it():  # the rows go at once; the title comes when the folder has been read
        app.ink, app.els = 1, [ours(button(2, "Up", 40, 40, 30, 30))]
        app.later(late, lambda: title.__setitem__(0, check.row))

    app.on = {check.row: open_it}
    def snapshot(frame, hwnd=None, *, limit=160):
        app.tick()
        return ElementTable(elements=list(app.els), window=info(), frame_seq=frame.seq if frame else 0)

    app.snapshot = snapshot
    real.shell.foreground = real.shell.window_info = real.shell.window_at = info
    if look:
        real.shell.what_opens = lambda window, how, texts: what_opens.what_opens(window, how, texts)
    else:
        real.shell.what_opens = lambda *_a: None
    asyncio.run(check.run(lambda: real))
    return app, check


def test_opening_a_folder_that_was_named_asks_nothing(sc, tmp_path, monkeypatch):
    app, check = explorer(sc, tmp_path, monkeypatch)
    got = check.result["apps"]["explorer"]
    assert got["as_asked"] and got["questions"] == 0 and app.pressed == [check.row], got
    assert not list(tmp_path.glob("Voxling test*"))


def test_a_folder_whose_title_comes_late_is_seen_to_be_open(sc, tmp_path, monkeypatch):
    _app, check = explorer(sc, tmp_path, monkeypatch, late=0.45)  # after the look that follows the press
    got = check.result["apps"]["explorer"]
    assert got["as_asked"] and got["end_checks"][-1]["signs"]["title"], got


def test_a_row_that_cannot_be_looked_up_is_still_asked_about(sc, tmp_path, monkeypatch):
    app, check = explorer(sc, tmp_path, monkeypatch, look=False)
    got = check.result["apps"]["explorer"]
    assert got["state"] == "declined" and got["asked_about"] == ["risk: system"] and app.pressed == []


def test_only_the_rows_of_its_own_window_are_looked_up(sc):
    front = sc.Front(SimpleNamespace(what_opens=lambda *_a: pytest.fail("another window was read")), guard(sc))
    assert front.what_opens(WindowInfo(hwnd=THEIRS, app="explorer"), "row", ("x",)) is None


# --------------------------------------------------------------------------- the made-up folder


def test_the_folder_is_removed_and_nothing_that_is_not_empty(sc, tmp_path):
    win = FakeWin(tmp_path)
    (tmp_path / "Mine").mkdir()
    check = sc.Check(win, tmp_path / "out.json", ("explorer",))
    folder = check.make_folder()
    assert len(list(folder.iterdir())) == sc.ROWS and (folder / check.row).is_dir()
    check.remove_folder()
    assert not folder.exists() and check.result["left_open"] == [] and (tmp_path / "Mine").is_dir()
    check = sc.Check(win, tmp_path / "out.json", ("explorer",))
    folder = check.make_folder()
    (folder / "Voxling row 07" / "somebody's.txt").write_text("kept")
    check.remove_folder()
    assert (folder / "Voxling row 07" / "somebody's.txt").read_text() == "kept"
    assert [p.name for p in folder.iterdir()] == ["Voxling row 07"] and len(check.result["left_open"]) == 1


def test_a_folder_of_that_name_that_was_there_is_not_touched(sc, tmp_path):
    check = sc.Check(FakeWin(tmp_path), tmp_path / "out.json", ("explorer",))
    there = tmp_path / f"Voxling test {check.code}"
    there.mkdir()
    with pytest.raises(FileExistsError):
        check.make_folder()
    check.remove_folder()
    assert there.is_dir()
