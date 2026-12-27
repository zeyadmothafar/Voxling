"""Apps Voxling starts open maximised, and "maximise it", "put it back" work for the window that is meant.

On 22 Dec 2026 Voxling started Excel in a small window, and "maximise it" did not work: a minimised Word window that
had been maximised came back small, an app opened where it was last closed, and the live model pressed the maximise
button of the window in front, whichever that was.

Made-up windows for the rules; the "real" ones run Excel, Word and a small window of their own on a Windows desktop
that is never shown (``tests/office_desktop.py``), so no window of the user's can be reached.
"""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from voxling.core.instant import MAXIMIZE, MINIMIZE, WITHOUT_SKILLS
from voxling.core.types import WindowInfo
from voxling.skills import apps, new_window, office
from voxling.skills.new_window import Facts, Launch, for_work

from .test_brain_loop import make, run as run_loop
from .test_skills_apps import (ADMIN, CALC, CHROME1, CHROME2, LEFT, MAIN, NOTEPAD, OWN, WORD, FakeBackend, W, call,
                               never_the_real_backend)  # noqa: F401 - the safety net runs here too
from .test_skills_office import _installed

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
BOOK = W(71, "excel", "Book1 - Excel", rect=(500, 300, 1000, 640))
SALES = W(72, "excel", "Sales - Excel", rect=(600, 200, 1100, 700))
TEAMS = W(73, "ms-teams", "Chat | Microsoft Teams", rect=(-1700, 100, 1200, 800))


@pytest.fixture
def fake():
    new_window.forget()
    apps._was.clear()
    b = FakeBackend(windows=[OWN, CHROME1, BOOK, NOTEPAD, SALES, CHROME2, WORD, TEAMS, ADMIN, CALC], front=CHROME1)
    previous = apps.set_backend(b)
    yield b
    apps.set_backend(previous)
    new_window.forget()


def state(target, wanted):
    return call("apps.window_state", {"target": target, "state": wanted})


# =========================================================================== which windows are for work


@pytest.mark.parametrize("what, facts, wanted", [
    ("Excel in a small window", Facts(1000, 640), True),
    ("a browser", Facts(1200, 900), True),
    ("Calculator", Facts(322, 501), False),
    ("sticky notes", Facts(320, 320), False),
    ("a wide, low tool", Facts(900, 210), False),
    ("a big dialog of a fixed size", Facts(900, 700, can_fill=False), False),
])
def test_the_window_itself_says_whether_it_is_for_work(what, facts, wanted):
    assert for_work(facts) is wanted, what


# =========================================================================== the window of an app Voxling starts


class Pc:
    """A made-up PC for ``Launch``: what happens at each look (a list of functions), and who is in front."""

    screen = MAIN

    def __init__(self, *open_now: WindowInfo) -> None:
        self.wins, self.front, self.filled = list(open_now), None, []
        self.sizes: dict[int, Facts] = {}
        self.begun: dict[int, float] = {}
        self.families: dict[int, list] = {}
        self.stores: dict[int, str] = {}
        self.t, self.plan = 0.0, []

    def windows(self):
        return list(self.wins)

    def facts(self, w):
        return self.sizes.get(w.hwnd, Facts(w.rect[2], w.rect[3]))

    def in_front(self, w):
        return self.front in (None, w.hwnd)

    def fill(self, w, screen):
        self.filled.append((w.hwnd, screen.id if screen else None))
        return True

    def started(self, pid):
        return self.begun.get(pid, 0.0)

    def parents(self, pid):
        return self.families.get(pid, [])

    def store_id(self, pid):
        return self.stores.get(pid, "")

    def follow(self, launch, seconds=5.0):
        def sleep(s):
            self.t += s
            while self.plan and self.plan[0][0] <= self.t:
                self.plan.pop(0)[1]()

        return launch.follow(seconds, clock=lambda: self.t, sleep=sleep)


def launch(pc, *programs, kind="exe", store=""):
    return Launch(pc, kind, lambda: frozenset(programs), store)


@pytest.fixture(autouse=True)
def _nothing_opened():
    new_window.forget()
    yield
    new_window.forget()


def test_a_new_work_window_is_maximised_once_it_has_its_size():
    pc = Pc(NOTEPAD)
    x = launch(pc, "excel")
    growing = W(71, "excel", "Excel", rect=(500, 300, 300, 200))
    pc.plan = [(1.0, lambda: pc.wins.append(growing)), (1.1, lambda: pc.wins.__setitem__(1, BOOK))]
    pc.front = 71
    assert pc.follow(x) == "maximised" and pc.filled == [(71, None)]
    assert new_window.last_opened() == 71 and not x.waiting


def test_a_document_app_goes_to_the_users_screen_and_others_keep_their_own():
    pc = Pc()
    x = launch(pc, "excel")
    far = W(71, "excel", "Book1 - Excel", rect=(-1800, 100, 1000, 700))
    pc.sizes[71] = Facts(1000, 700, state="maximized", cls="XLMAIN")  # maximised, but on the other screen
    pc.wins.append(far)
    assert pc.follow(x) == "maximised" and pc.filled == [(71, MAIN.id)]
    pc = Pc()
    x = launch(pc, "spotify")
    pc.wins.append(W(80, "spotify", "Spotify", rect=(-1800, 100, 1000, 700)))
    assert pc.follow(x) == "maximised" and pc.filled == [(80, None)]


def test_a_small_tool_stays_small():
    pc = Pc()
    x = launch(pc, "calculatorapp")
    pc.wins.append(W(51, "calculatorapp", "Calculator", rect=(100, 100, 322, 501)))
    assert pc.follow(x) == "small" and pc.filled == [] and new_window.last_opened() == 51


def test_a_start_up_picture_is_not_the_window():
    pc = Pc()
    x = launch(pc, "photoshop")
    pc.sizes[90] = Facts(800, 500, can_fill=False)
    pc.plan = [(0.3, lambda: pc.wins.append(W(90, "photoshop", "Loading", rect=(1, 1, 800, 500)))),
               (3.0, lambda: pc.wins.append(W(91, "photoshop", "Photoshop", rect=(1, 1, 1400, 900))))]
    assert pc.follow(x) == "maximised" and pc.filled == [(91, None)]


def test_an_app_the_user_has_open_keeps_its_size():
    pc = Pc(CHROME1)
    x = launch(pc, "chrome")
    pc.wins.append(CHROME2)  # the page came in a window of its own
    assert pc.follow(x) == "open" and pc.filled == []
    x = launch(pc)  # and also when the program could not be told in advance
    pc.wins.append(W(13, "chrome", "New", rect=(0, 0, 1000, 900)))
    assert pc.follow(x) == "none" and pc.filled == []


def test_nothing_covers_the_window_the_user_types_in():
    pc = Pc(NOTEPAD)
    x = launch(pc, "excel")
    pc.wins.append(BOOK)
    pc.front = NOTEPAD.hwnd  # the user went on typing there; Windows left Excel behind it
    assert pc.follow(x) == "none" and pc.filled == []
    pc = Pc(NOTEPAD)
    x = launch(pc, "excel")
    pc.wins.append(BOOK)
    pc.front = NOTEPAD.hwnd
    pc.plan = [(2.0, lambda: setattr(pc, "front", BOOK.hwnd))]  # they turn to Excel
    assert pc.follow(x) == "maximised"


def test_a_window_placed_on_request_is_left_there():
    pc = Pc()
    x = launch(pc, "excel")
    pc.wins.append(BOOK)
    new_window.hands_off(BOOK.hwnd)  # "Excel on the left, Word on the right"
    assert pc.follow(x) == "placed" and pc.filled == []


def test_another_app_the_user_opens_meanwhile_is_not_touched():
    pc = Pc()
    x = launch(pc, "excel")
    theirs = W(95, "photoshop", "Photoshop", rect=(0, 0, 1400, 900))
    pc.wins.append(theirs)
    pc.begun[theirs.pid] = time.time() + 1
    pc.families[theirs.pid] = [(4, "explorer")]  # from the taskbar
    assert pc.follow(x) == "none" and pc.filled == []
    pc.wins.append(W(96, "notes", "Old", rect=(0, 0, 1400, 900)))  # running long before, only shown now
    pc.begun[960] = 5.0
    assert pc.follow(x) == "none" and pc.filled == []


def test_an_app_behind_a_launcher_or_from_the_store_is_recognised():
    import os

    pc = Pc()
    x = launch(pc, "update")
    pc.wins.append(W(97, "discord", "Discord", rect=(0, 0, 1200, 800)))
    pc.begun[970] = time.time() + 1
    pc.families[970] = [(5, "update"), (os.getpid(), "python"), (4, "explorer")]
    assert pc.follow(x) == "maximised"
    pc = Pc()
    x = launch(pc, kind="aumid", store="Spotify!Spotify")
    pc.wins.append(W(98, "spotify", "Spotify", rect=(0, 0, 1200, 800)))
    pc.stores[980] = "spotify!Spotify"
    assert pc.follow(x) == "maximised"


def test_elevated_and_own_windows_are_never_followed():
    pc = Pc()
    x = launch(pc, "regedit", "python")
    pc.wins += [ADMIN, OWN]
    assert pc.follow(x) == "none" and pc.filled == [] and new_window.last_opened() == 0


def test_folders_and_windows_own_pages_are_not_followed(monkeypatch, tmp_path):
    monkeypatch.setattr(new_window, "ENABLED", True)
    monkeypatch.setattr(new_window, "Pc", lambda shell: pytest.fail("looked at the windows"))
    for kind, value in (("folder", str(tmp_path)), ("uri", "ms-settings:"), ("path", str(tmp_path))):
        assert new_window.launching(None, kind, value) is None
    monkeypatch.setattr(new_window, "ENABLED", False)  # the tests' own setting (conftest)
    assert new_window.launching(None, "exe", "C:\\x\\excel.exe") is None


# =========================================================================== "maximise it": which window


@pytest.mark.parametrize("target, hwnd", [
    ("", 11), ("it", 11), ("this window", 11), ("that", 11), ("النافذة دي", 11), ("cette fenêtre", 11),
    ("excel", 71), ("Microsoft Excel", 71), ("the Excel window", 71), ("اكسل", 71), ("الإكسل", 71), ("وورد", 31),
    ("teams", 73), ("Microsoft Teams", 73), ("تيمز", 73),
    ("Sales", 72), ("Sales.xlsx", 72), (r"C:\Users\Test\Documents\Sales.xlsx", 72), ("the Sales spreadsheet", 72),
    ("Book1 workbook", 71), ("Report.docx", 31), ("the report document", 31), ("the document", 31),
    ("the browser", 11), ("#12", 12), ("weather report", 12),
])
def test_the_window_that_is_meant(fake, target, hwnd):
    res = state(target, "maximize")
    assert res.ok and res.verified is True and fake.calls == [("show", hwnd, "maximize")], res.summary


@pytest.mark.parametrize("target", ["the app you opened", "the Excel you opened", "the Excel window you just opened",
                                    "the one Voxling started", "what you opened", "الاكسل اللي فتحته",
                                    "البرنامج اللي فتحته"])
def test_the_app_you_opened_is_the_window_voxling_opened(fake, target):
    new_window.note_opened(SALES.hwnd, "excel")  # not the front-most Excel
    assert state(target, "maximize").ok and fake.calls == [("show", 72, "maximize")]


def test_the_app_you_opened_when_it_is_another_or_gone(fake):
    new_window.note_opened(SALES.hwnd, "excel")
    assert state("the Word you opened", "maximize").ok and fake.calls == [("show", 31, "maximize")]
    fake.wins.remove(SALES)
    res = state("the app you opened", "maximize")
    assert not res.ok and len(fake.calls) == 1  # never a guess


def test_maximise_waits_for_an_app_that_is_still_starting(fake):
    x = Launch(Pc(), "exe", lambda: frozenset({"paintdotnet"}))
    x.programs = frozenset({"paintdotnet"})
    new_window._launches.append(x)
    arriving = W(88, "paintdotnet", "Untitled - paint.net")

    def arrive():
        time.sleep(0.2)
        fake.wins.append(arriving)
        new_window.note_opened(88, "paintdotnet")
        x.waiting = False

    threading.Thread(target=arrive).start()
    assert state("it", "maximize").ok and fake.calls == [("show", 88, "maximize")]  # not Chrome, which is in front


def test_closing_goes_by_the_stricter_names(fake):
    assert not call("apps.close", {"target": "the browser"}).ok and fake.calls == []


# =========================================================================== "maximise it": what is done and said


@pytest.mark.parametrize("word, wanted", [
    ("maximized", "maximize"), ("Maximise", "maximize"), ("full screen", "maximize"), ("fullscreen", "maximize"),
    ("minimized", "minimize"), ("minimise", "minimize"), ("restored", "restore"), ("normal", "restore"),
    ("back", "restore"),
])
def test_the_words_models_use_for_a_state(fake, word, wanted):
    assert state("excel", word).ok and fake.calls == [("show", 71, wanted)]


def test_an_unknown_state_says_which_there_are(fake):
    res = state("excel", "sideways")
    assert not res.ok and "maximize, minimize or restore" in res.summary and fake.calls == []


def test_put_it_back_after_maximise_minimise_and_a_half(fake):
    assert state("excel", "maximize").ok and state("excel", "restore").ok
    assert fake.placement(71) == "normal"
    assert call("apps.arrange", {"target": "excel", "position": "left"}).ok
    assert fake.frames[71] == (0, 0, 1280, 1400)
    res = state("excel", "restore")
    assert res.ok and res.verified is True and fake.frames[71] == BOOK.rect
    fake.states[71] = "maximized"
    fake.frames[71] = MAIN.work
    assert call("apps.arrange", {"target": "excel", "position": "right"}).ok
    assert state("excel", "restore").ok and fake.placement(71) == "maximized"


def test_put_it_back_never_moves_a_window_the_user_moved_since(fake):
    call("apps.arrange", {"target": "excel", "position": "left"})
    fake.frames[71] = (40, 40, 900, 700)
    fake.calls.clear()
    assert state("excel", "restore").ok and fake.calls == [("show", 71, "restore")]
    assert fake.frames[71] == (40, 40, 900, 700)


def test_the_answer_is_what_the_window_reads(fake, monkeypatch):
    monkeypatch.setattr(fake, "show", lambda hwnd, wanted: True)  # the app ignores it
    res = state("excel", "maximize")
    assert res.verified is False and res.seen == "excel reads normal"
    fake.states[71] = "maximized"
    res = state("excel", "restore")
    assert res.verified is False and res.seen == "excel reads maximized"
    res = state("excel", "maximize")
    assert res.ok and "already" in res.summary and res.verified is True


def test_a_window_of_a_fixed_size_says_so_and_its_app_is_meant_when_it_is_a_dialog(fake):
    fake.can_fill = lambda hwnd: hwnd != 51
    res = state("calculator", "maximize")
    assert not res.ok and "fixed size" in res.error and fake.calls == []
    box = W(75, "excel", "Save As")
    fake.wins.insert(0, box)
    fake.front = box
    fake.can_fill, fake.owner = (lambda hwnd: hwnd != 75), (lambda hwnd: 71)
    assert state("it", "maximize").ok and fake.calls == [("show", 71, "maximize")]


def test_the_whole_of_a_display_is_a_maximised_window_there(fake):
    res = call("apps.arrange", {"target": "excel", "position": "full"})
    assert res.ok and res.verified is True and fake.calls == [("show", 71, "maximize")]

    def move(hwnd, rect, *, raise_window=False, plain=fake.move):
        return plain(hwnd, rect, raise_window=raise_window)

    fake.move = move
    fake.calls.clear()
    res = call("apps.arrange", {"target": "excel", "position": "full", "display": "left"})
    assert res.ok and res.verified is True and [c[0] for c in fake.calls] == ["move", "show"]
    assert apps.screen_of(fake.frames[71], [MAIN, LEFT]) is LEFT and fake.placement(71) == "maximized"


def test_the_live_model_is_told_the_three_states_and_to_name_the_window():
    from voxling.skills.base import load_all
    from voxling.skills.runner import catalogue

    from .test_live_topics import _instruction

    assert "apps.window_state(target?, state): Maximize, minimize, restore." in catalogue(load_all())
    assert "never title-bar buttons" in _instruction()


# =========================================================================== typed: "minimise", with no model


def test_typed_minimise_goes_through_the_skill(fake):
    fake.front = BOOK
    fake.states[71] = "maximized"  # Win+Down would only have made it smaller
    from voxling.skills.base import REGISTRY

    brain, *_rest, inp, _ev, planner, _ = make([['done "unused"']], skills=dict(REGISTRY))
    out = run_loop(brain.run("minimise", "background", lines=[MINIMIZE]))
    assert out.state == "done" and planner.calls == 0 and inp.events == []
    assert fake.calls == [("show", 71, "minimize")]


def test_typed_minimise_still_works_with_the_skills_turned_off(fake):
    brain, *_rest, inp, _ev, _planner, _ = make([['done "unused"']], mode_settings={"skills_enabled": False})
    assert run_loop(brain.run("maximise", "background", lines=[MAXIMIZE])).state == "done"
    assert WITHOUT_SKILLS[MAXIMIZE] == "press win+up" and any(e.kind == "key_down" for e in inp.events)
    assert fake.calls == []


# =========================================================================== Office: a new app, and one that was open


class Com(office.ComLayer):
    def __init__(self, app, *, running=False, private=False):
        self.app, self.running, self.private, self.done = app, running, private, []

    def active(self, progid):
        return self.app if self.running else None

    def create(self, progid):
        self.done.append("create")
        return self.app

    def work_screen(self):
        self.done.append("screen")
        return MAIN

    def fill(self, progid, screen):
        self.done.append(("fill", screen.id, self.app.Visible))


@pytest.mark.parametrize("progid, maximised", [(office.EXCEL, -4137), (office.WORD, 1), (office.POWERPOINT, 3)])
def test_an_office_app_voxling_starts_is_maximised_before_it_is_shown(progid, maximised):
    order = []

    class App:
        Name = "x"

        def __setattr__(self, name, value):
            order.append((name, value))
            object.__setattr__(self, name, value)

    com = Com(App())
    app, started = office._get_app(com, progid, start=True)
    assert started and order[0] == ("WindowState", maximised) and order[1][0] == "Visible" and app.Visible
    assert com.done == ["screen", "create", ("fill", MAIN.id, app.Visible)]  # the screen is asked before it opens


def test_an_office_app_the_user_has_open_or_a_test_runs_is_never_sized():
    app = SimpleNamespace(Name="x", WindowState=-4143, Visible=True)
    com = Com(app, running=True)
    assert office._get_app(com, office.EXCEL, start=True) == (app, False)
    assert app.WindowState == -4143 and com.done == []
    hidden = SimpleNamespace(Name="x", WindowState=-4143, Visible=False)
    com = Com(hidden, private=True)
    assert office._get_app(com, office.EXCEL, start=True) == (hidden, True)
    assert hidden.WindowState == -4143 and hidden.Visible is False and com.done == ["screen", "create"]


def test_an_app_that_refuses_to_be_sized_still_opens():
    class Stubborn:
        Name, Visible = "x", False

        @property
        def WindowState(self):
            return -4143

        @WindowState.setter
        def WindowState(self, value):
            raise OSError("not now")

    com = Com(Stubborn())
    com.fill = lambda progid, screen: 1 / 0
    app, started = office._get_app(com, office.EXCEL, start=True)
    assert started and app.Visible is True


# =========================================================================== real windows, on a desktop never shown


def _look(hwnd):
    b = apps.WindowsAppsBackend()
    return {"state": b.placement(hwnd), "screen": apps.screen_of(b.frame_rect(hwnd), b.screens()).id,
            "frame": list(b.frame_rect(hwnd))}


@pytest.mark.parametrize(("theirs", "hwnd", "filled"), [
    ({7: "maximized", 8: "normal"}, 9, [9]),  # a new window next to a maximised one, minimised or not
    ({7: "normal", 8: "maximized"}, 9, []),  # the one in front is what the user works in
    ({7: "maximized", 8: "normal"}, 8, []),  # the user's own window: never sized
    ({}, 9, []),  # nothing was open, or it is not known
])
def test_a_new_document_is_as_large_as_the_one_the_user_had(monkeypatch, theirs, hwnd, filled):
    com = object.__new__(office.RealCom)
    com._theirs, seen = theirs, []
    monkeypatch.setattr(apps, "backend", object)
    monkeypatch.setattr(new_window, "fill", lambda b, h, screen=None: seen.append(h) or True)
    com._like_theirs(hwnd)
    assert seen == filled


_WINDOW = """
import sys, win32gui
name, rect, style = sys.argv[1], [int(x) for x in sys.argv[2].split(",")], int(sys.argv[3])
wc = win32gui.WNDCLASS()
wc.lpszClassName, wc.lpfnWndProc = "v" + name, lambda h, m, w, l: win32gui.DefWindowProc(h, m, w, l)
win32gui.RegisterClass(wc)
h = win32gui.CreateWindow(wc.lpszClassName, name, style, *rect, 0, 0, 0, None)
win32gui.ShowWindow(h, 1)
win32gui.PumpMessages()
"""
NORMAL, FIXED = 0x00CF0000, 0x00C80000  # an ordinary window; one with neither a border to size it by nor a box


def _program(name, rect, style=NORMAL):
    """Another program with a window of its own, on this desktop."""
    import subprocess

    return subprocess.Popen([sys.executable, "-c", _WINDOW, name, rect, str(style)])


# The caps on a real run only end one that is stuck: a case takes 8 s here, and over 60 s with every processor busy.
CASE_S, WINDOW_S = 300, 60


def _window_of(name):
    import win32gui

    end = time.monotonic() + WINDOW_S
    while not (hwnd := win32gui.FindWindow("v" + name, name)) and time.monotonic() < end:
        time.sleep(0.05)
    assert hwnd, f"the window {name} did not appear"
    return hwnd


def _from_the_window(name):
    """A clock for ``follow`` that stands still until the program's window is there: its wait is for the window to be
    seen and sized, not for a busy PC to start the program."""
    import win32gui

    began, there = time.monotonic(), []

    def clock():
        now = time.monotonic()
        if not there and (win32gui.FindWindow("v" + name, name) or now - began > WINDOW_S):
            there.append(now)
        return now - there[0] if there else 0.0

    return clock


def _office_case(progid, skill, args):
    """In the child: another window, then the app Voxling starts, sized, minimised and brought back by its words."""
    import asyncio

    from voxling.skills.base import REGISTRY, SkillContext, load_all
    from voxling.win.dpi import ensure_dpi_aware

    from . import office_desktop

    ensure_dpi_aware()
    load_all()
    ctx = SkillContext(settings=SimpleNamespace(command_policy="ask"), home=None)

    def use(name, **a):
        r = asyncio.run(REGISTRY[name].run(a, ctx))
        return {"ok": r.ok, "verified": r.verified, "said": r.summary, "seen": r.seen, "data": r.data}

    def front():
        return office_desktop.windows(progid)[0][0]

    # The user works in this window. For Excel it is on the last screen, for the others on the main one.
    x, y, w, h = apps.WindowsAppsBackend().screens()[-1 if progid == office.EXCEL else 0].work
    theirs = _program("other", f"{x + w // 5},{y + h // 5},{w // 3},{h // 3}")
    other = _window_of("other")
    out = {"other_before": _look(other)}
    t = time.perf_counter()
    made = use(skill, **args)
    out["made"], out["seconds"] = made, round(time.perf_counter() - t, 2)
    office_desktop.tie()
    hwnd = front()
    out["count"] = len(office_desktop.windows(progid))
    out["opened"] = _look(hwnd)
    name = {office.EXCEL: "excel", office.WORD: "word", office.POWERPOINT: "powerpoint"}[progid]
    steps = [("back", name, "restore"), ("full", "the app you opened", "maximize"), ("down", name, "minimize")]
    for key, target, wanted in steps:
        out[key] = [use("apps.window_state", target=target, state=wanted), _look(hwnd)]
    # The user has it open now, minimised from maximised.
    out["again"] = [use(skill, **args), _look(front()), _look(hwnd)]
    if progid == office.WORD:  # the same document, worked on again
        out["same"] = [use(skill, **args, document=made["data"]["document"]), _look(hwnd)]
    out["resized"] = [use("apps.window_state", target=name, state="restore"), _look(front())]
    out["third"] = [use(skill, **args), _look(front())]
    out["other_after"] = _look(other)
    theirs.kill()
    return out


def excel_case():
    return _office_case(office.EXCEL, "office.excel_new", {"values": [["Name"], ["Ana"]]})


def word_case():
    return _office_case(office.WORD, "office.word_new", {"title": "Plan", "text": "One line."})


def powerpoint_case():
    return _office_case(office.POWERPOINT, "office.ppt_new", {"slides": [{"title": "One"}]})


excel = pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
word = pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
powerpoint = pytest.mark.skipif(not _installed("PowerPoint.Application") or office.process_running("POWERPNT.EXE"),
                                reason="real Office: PowerPoint is not installed, or open (it runs once for everyone)")


@pytest.mark.parametrize("case", [pytest.param("excel_case", marks=excel), pytest.param("word_case", marks=word),
                                  pytest.param("powerpoint_case", marks=powerpoint)])
@windows_only
def test_real_office_opens_maximised_on_the_users_screen_and_does_as_it_is_told(tmp_path, case):
    from .office_desktop import run_case

    r = run_case(f"tests.test_window_size:{case}", tmp_path, CASE_S)
    assert r["made"]["ok"] and r["count"] == 1, r
    screen = r["other_before"]["screen"]  # the screen of the window the user is in
    assert r["opened"]["state"] == "maximized" and r["opened"]["screen"] == screen, r
    for key, wanted in (("back", "normal"), ("full", "maximized"), ("down", "minimized")):
        said, seen = r[key]
        assert said["ok"] and said["verified"] is True and seen["state"] == wanted, (key, r)
    # A new document next to a minimised, maximised one is as large, and the one it had is not touched.
    assert r["again"][0]["ok"] and r["again"][1]["state"] == "maximized" and r["again"][2]["state"] == "minimized", r
    if "same" in r:
        assert r["same"][0]["ok"] and r["same"][1]["state"] == "maximized", r  # it came back small before
    # A user who works in a smaller window keeps one: a new document is never made larger than theirs.
    assert r["resized"][1]["state"] == "normal" and r["third"][0]["ok"] and r["third"][1]["state"] == "normal", r
    assert r["other_after"] == r["other_before"], r


def follow_case():
    """In the child: real windows of a program Voxling starts (this Python, with a big, a small and a fixed one)."""
    from voxling.win.shell import WindowsShell

    out = {}
    shell = WindowsShell(warm_index=False)
    theirs = _program("other", "300,200,700,500")
    other = _window_of("other")
    out["other_before"] = _look(other)
    # Every one is a Python: as far as ``Launch`` knows, "other" is another app's.
    windows = apps.WindowsAppsBackend.windows
    apps.WindowsAppsBackend.windows = lambda self: [w for w in windows(self) if w.hwnd != other]
    for name, rect, style in (("big", "200,100,1000,700", NORMAL), ("tool", "200,100,320,500", NORMAL),
                              ("fixed", "200,100,1000,700", FIXED)):
        x = new_window.launching(shell, "exe", sys.executable)
        p = _program(name, rect, style)
        try:
            how = x.follow(4.0, clock=_from_the_window(name))
            out[name] = [how, _look(new_window.last_opened())]
        finally:
            p.kill()
            p.wait()
    out["other_after"] = _look(other)
    theirs.kill()
    return out


@windows_only
def test_real_new_windows_are_told_apart(tmp_path):
    from .office_desktop import run_case

    r = run_case("tests.test_window_size:follow_case", tmp_path, CASE_S)
    assert r["big"][0] == "maximised" and r["big"][1]["state"] == "maximized", r
    assert r["tool"][0] == "small" and r["tool"][1]["state"] == "normal", r
    assert r["fixed"][0] == "small" and r["fixed"][1]["state"] == "normal", r
    assert r["other_after"] == r["other_before"], r
