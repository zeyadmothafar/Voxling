"""Voxling works in the user's own Office apps and leaves the ones other programs run hidden alone; and no test
leaves an Office app behind, also when it is stopped by force.

On 22 Dec 2026 a test run was force-stopped with its hidden Excel open. Hours later "a new Excel sheet" was added to
that Excel, and showing it showed the test's workbook too.

The unit tests need no Office. The "real Office" ones run real, visible apps in a child process on a desktop of its
own that is never shown (``tests/office_desktop.py``): nothing appears on the user's screen, and no Office app of
theirs can be reached from there. PowerPoint's is skipped while PowerPoint is open: it runs once for everyone.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from voxling.skills import office
from voxling.skills.base import REGISTRY, SkillContext

from .test_skills_office import FakeComError, FakePowerPoint, _gone, _installed

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
VALUES = [["Name", "Sales"], ["Ana", 10], ["Omar", 14]]


# =========================================================================== which app is the user's (no Office)


class App:
    def __init__(self, visible: bool = True) -> None:
        self.visible, self.asked = visible, 0

    @property
    def Visible(self) -> bool:
        self.asked += 1
        return self.visible


@pytest.fixture
def pc(monkeypatch):
    """A PC described by what Windows says: ``shown`` windows, ``background`` processes, the app ``registered``
    first in Windows' list, and the one the user's window hands out (``behind``)."""
    state = SimpleNamespace(shown=[], background=set(), registered=None, behind=None, asked=[])

    def registered(progid):
        state.asked.append("list")
        return state.registered

    def from_windows(progid, shown):
        assert shown == state.shown
        state.asked.append("window")
        if isinstance(state.behind, Exception):
            raise state.behind
        return state.behind

    monkeypatch.setitem(sys.modules, "comtypes", SimpleNamespace(GUID=SimpleNamespace(from_progid=lambda p: p)))
    monkeypatch.setattr(office, "_app_windows", lambda progid: (state.shown, state.background))
    monkeypatch.setattr(office, "_registered", registered)
    monkeypatch.setattr(office, "_app_from_windows", from_windows)
    state.com = office.RealCom()
    return state


@pytest.mark.parametrize("progid", [office.EXCEL, office.WORD, office.POWERPOINT])
def test_an_app_that_only_runs_hidden_is_not_the_users_and_is_not_even_asked(pc, progid):
    pc.background, pc.registered = {15940}, App(visible=False)
    assert pc.com.active(progid) is None
    assert pc.asked == [] and pc.registered.asked == 0  # a hidden one busy for a minute would hold the call up


@pytest.mark.parametrize("progid", [office.EXCEL, office.WORD, office.POWERPOINT])
def test_the_users_own_app_is_found_as_before(pc, progid):
    pc.shown, pc.registered = [(1, 100)], App()
    assert pc.com.active(progid) is pc.registered and pc.asked == ["list"]
    pc.registered, pc.behind = None, App()  # open, but not in Windows' list yet
    assert pc.com.active(progid) is pc.behind


@pytest.mark.parametrize("progid", [office.EXCEL, office.WORD])
def test_the_users_app_is_found_through_its_window_when_a_hidden_one_runs_too(pc, progid):
    pc.shown, pc.background = [(1, 100)], {15940}
    pc.registered, pc.behind = App(visible=False), App()
    assert pc.com.active(progid) is pc.behind and pc.asked == ["window"]
    pc.behind = None  # the user's app has no file open: only Windows' list can hand it out
    assert pc.com.active(progid) is None  # that is the hidden one
    pc.registered = App()
    assert pc.com.active(progid) is pc.registered


def test_a_busy_app_of_the_users_is_waited_for_not_replaced(pc, monkeypatch):
    pc.shown, pc.background = [(1, 100)], {15940}
    pc.behind = FakeComError(0x80010001)  # a cell is being edited
    users = SimpleNamespace(Name="Microsoft Excel")
    naps = []

    def nap(seconds):
        naps.append(seconds)
        pc.behind = users

    monkeypatch.setattr(office.time, "sleep", nap)
    monkeypatch.setattr(pc.com, "create", lambda progid: pytest.fail("a second Excel was started"))
    assert office._get_app(pc.com, office.EXCEL, start=True) == (users, False) and naps


def test_outlook_without_a_window_is_still_the_users(pc):
    pc.registered = App()  # in the tray: no window at all
    assert pc.com.active(office.OUTLOOK) is pc.registered


@windows_only
def test_windows_are_told_apart_without_asking_the_app(monkeypatch):
    """Minimised is visible to Windows; a second hidden window of the user's own process is no background app."""
    tops = [(10, "OpusApp", 100, True), (11, "OpusApp", 100, False), (12, "XLMAIN", 5, True),
            (13, "OpusApp", 200, False), (14, "OpusApp", 300, True)]
    user32 = SimpleNamespace(
        EnumWindows=lambda visit, _: [visit(t[0], 0) for t in tops],
        IsWindowVisible=lambda hwnd: tops[hwnd - 10][3])

    def class_name(hwnd, buffer, size):
        buffer.value = tops[hwnd - 10][1]
        return len(buffer.value)

    user32.GetClassNameW = class_name
    monkeypatch.setattr(office, "_w32", lambda real=office._w32(): (user32, *real[1:]))
    monkeypatch.setattr(office, "_window_pid", lambda hwnd: tops[hwnd - 10][2])
    assert office._app_windows(office.WORD) == ([(10, 100), (14, 300)], {200})


@windows_only
def test_a_window_of_another_process_inside_the_users_is_passed_over(monkeypatch):
    """Protected View keeps a downloaded file in a sandbox process of its own, inside the user's window."""
    children = {1: [(21, "XLDESK", 100), (22, "EXCEL7", 666)], 2: [(23, "EXCEL7", 100)]}
    every = {child[0]: child for group in children.values() for child in group}

    def class_name(hwnd, buffer, size):
        buffer.value = every[hwnd][1]
        return len(buffer.value)

    user32 = SimpleNamespace(EnumChildWindows=lambda top, visit, _: [visit(c[0], 0) for c in children[top]],
                             GetClassNameW=class_name)
    monkeypatch.setattr(office, "_w32", lambda real=office._w32(): (user32, *real[1:]))
    monkeypatch.setattr(office, "_window_pid", lambda hwnd: every[hwnd][2])
    monkeypatch.setattr(office, "_native_window_app", lambda hwnd: f"app of {hwnd}")
    assert office._app_from_windows(office.EXCEL, [(1, 100), (2, 100)]) == "app of 23"
    assert office._app_from_windows(office.EXCEL, [(1, 100)]) is None


# --------------------------------------------------------------------------- PowerPoint runs once (no Office)


@pytest.fixture
def background_powerpoint(pc, monkeypatch):
    """PowerPoint runs hidden for another program: ``CreateObject`` hands out that one."""
    app = FakePowerPoint()
    pc.background = {77}
    monkeypatch.setattr(office, "process_running", lambda image: image == "POWERPNT.EXE")
    monkeypatch.setitem(sys.modules, "comtypes.client", SimpleNamespace(CreateObject=lambda *a, **kw: app))
    monkeypatch.setattr(sys.modules["comtypes"], "client", sys.modules["comtypes.client"], raising=False)
    monkeypatch.setattr(pc.com, "call", lambda fn, timeout: fn())
    monkeypatch.setattr(pc.com, "front", lambda hwnd: None)
    previous = office.use_com_layer(pc.com)
    yield app
    office.use_com_layer(previous)


def test_powerpoint_holding_another_programs_files_is_left_alone(background_powerpoint, tmp_path):
    app = background_powerpoint
    app.Presentations.Add(0)
    ctx = SkillContext(settings=None, home=tmp_path)
    result = asyncio.run(REGISTRY["office.ppt_new"].run({"slides": [{"title": "Mine"}]}, ctx))
    assert not result.ok and "Another program is using PowerPoint in the background" in result.summary
    assert len(app.decks) == 1 and not getattr(app, "Visible", False)


def test_an_empty_powerpoint_left_hidden_is_used_but_never_quit(background_powerpoint, tmp_path, monkeypatch):
    app = background_powerpoint
    ctx = SkillContext(settings=None, home=tmp_path)
    monkeypatch.setattr(office, "_ppt_save_copy", lambda app, path, copy: {"name": path.name})
    monkeypatch.setattr(office, "_quit_unused", lambda *a: pytest.fail("a PowerPoint Voxling did not start was quit"))
    assert office._ppt_copy_of_file(office.com_layer(), tmp_path / "old.ppt", tmp_path / "copy.pptx")
    result = asyncio.run(REGISTRY["office.ppt_new"].run({"slides": [{"title": "Mine"}]}, ctx))
    assert result.ok and len(app.decks) == 1 and app.Visible


# =========================================================================== nothing is left behind (no Office)

_TIES_AND_WAITS = """
import sys, time
from voxling.skills import office
layer = office.RealCom(private=True)
layer._tie(int(sys.argv[1]))
print("tied", flush=True)
time.sleep(60)
"""


@windows_only
def test_a_private_instance_ends_with_the_test_process_even_when_that_is_killed():
    """Without Office: a process this one did not start (as Windows starts Office for COM) is tied and ends."""
    stands_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        run = subprocess.Popen([sys.executable, "-c", _TIES_AND_WAITS, str(stands_in.pid)], stdout=subprocess.PIPE,
                               env={**os.environ, "PYTHONPATH": str(Path(office.__file__).parents[2])})
        assert run.stdout.readline().strip() == b"tied" and stands_in.poll() is None
        run.kill()
        run.communicate(timeout=10)
        stands_in.wait(timeout=10)
    finally:
        stands_in.kill()


def test_only_the_instance_the_test_starts_is_tied(monkeypatch):
    """Not one that ran before, and not one that somebody else starts in the same second."""
    environments = {15940: "MARK=other", 200: "", 300: "A=1\0MARK=mine\0"}
    monkeypatch.setattr(office, "process_ids", lambda image: [14, *environments])
    monkeypatch.setattr(office, "_environment", environments.__getitem__)  # 14 ran before: not even looked at
    layer, tied = office.RealCom(private=True), []
    monkeypatch.setattr(layer, "_tie", tied.append)
    layer._tie_while_it_starts(office.EXCEL, {14}, "mine", threading.Event())
    assert tied == layer.pids == [300]
    returned = threading.Event()
    returned.set()  # started, and no process has the mark: nothing is tied on a guess
    layer._tie_while_it_starts(office.EXCEL, {14}, "nobody", returned)
    assert tied == [300]


@windows_only
def test_the_environment_of_another_process_is_read():
    marked = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)"],
                              stdout=subprocess.PIPE, env={**os.environ, office._PRIVATE_MARK: "12-ab"})
    try:
        assert marked.stdout.readline().strip() == b"up"
        assert f"{office._PRIVATE_MARK}=12-ab\0" in office._environment(marked.pid)
    finally:
        marked.kill()
        marked.communicate()
    assert office._environment(4) == ""  # Windows' own process: not readable


# =========================================================================== real Office, on a desktop never shown
#
# The functions called ``case_...`` run in the child process.


def _office(name: str, **args: Any) -> Any:
    home = Path(tempfile.gettempdir())
    from . import office_desktop

    layer = office.com_layer()
    layer.front = lambda hwnd: None  # nothing of the child may ask for the keyboard
    result = asyncio.run(REGISTRY[name].run(args, SkillContext(settings=None, home=home)))
    office_desktop.tie()  # an app the skill started ends with the child too
    return result


def _close_as_the_user(progid: str, app: Any = None) -> None:
    """The X of every window of the app the user sees, with nothing left to save. Then a moment for the app to
    end; no test relies on it, because Office on a busy PC now and then hangs in its own shutdown."""
    import win32con
    import win32gui

    from . import office_desktop

    def saved(app):
        for doc in getattr(app, {office.EXCEL: "Workbooks", office.WORD: "Documents"}[progid]):
            doc.Saved = True

    pids = {pid for _hwnd, pid, _title in office_desktop.windows(progid)}
    if app is not None:
        saved(app)
    else:
        office.com_layer().call(lambda: saved(office.com_layer().active(progid)), 20)
    deadline = time.monotonic() + 25
    while (shown := office_desktop.windows(progid)) and time.monotonic() < deadline:
        win32gui.PostMessage(shown[0][0], win32con.WM_CLOSE, 0, 0)
        time.sleep(0.3)
    assert not shown, "a window did not close"
    deadline = time.monotonic() + 5
    while app is None and not all(_gone(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.1)


def _step(progid: str, theirs: Any, name: str, **args: Any) -> dict[str, Any]:
    """One skill call: what it said, the windows and processes the app shows afterwards, the ones it started, and
    what ``theirs()`` reads in the other program's hidden app."""
    from . import office_desktop

    before = office_desktop.tie()
    result = _office(name, **args)
    shown = office_desktop.windows(progid)
    return {"ok": result.ok, "said": result.summary, "titles": sorted(title for _h, _p, title in shown),
            "pids": sorted({pid for _h, pid, _t in shown}), "started": sorted(office_desktop.tie() - before),
            "data": result.data, "theirs": _read_theirs(theirs)}


def _read_theirs(read: Any) -> Any:
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 - the test shows it
        return f"lost ({type(exc).__name__})"


def case_excel() -> dict[str, Any]:
    from . import office_desktop

    out: dict[str, Any] = {}
    theirs = office_desktop.start(office.EXCEL)  # another program's: hidden, and first in Windows' list
    theirs.Workbooks.Add().Worksheets(1).Range("A1").Value2 = "theirs"

    def step(name: str, **args: Any) -> dict[str, Any]:
        return _step(office.EXCEL, lambda: [bool(theirs.Visible), int(theirs.Workbooks.Count), str(
            theirs.Workbooks(1).Worksheets(1).Range("A1").Value2)], name, **args)

    out["their_pid"] = office._window_pid(int(theirs.Hwnd))
    out["nothing_open"] = step("office.excel_read")
    out["listed_first"] = step("office.excel_list")
    out["alone"] = step("office.excel_new", values=VALUES, header=True)
    out["again"] = step("office.excel_new", values=VALUES)
    out["listed"] = step("office.excel_list")
    _close_as_the_user(office.EXCEL)

    users = office_desktop.start(office.EXCEL)  # the user's own, with a workbook of theirs, minimised
    users.Visible = True
    users.Workbooks.Add().Worksheets(1).Range("A1").Value2 = "mine"
    users.WindowState = office._XL_MINIMIZED
    out["users_pid"] = office._window_pid(int(users.Hwnd))
    out["users_read"] = step("office.excel_read", range="A1:A2")
    out["in_the_users"] = step("office.excel_new", values=VALUES)
    _close_as_the_user(office.EXCEL, users)  # a program still holds it: it stays behind, hidden (22 Dec)
    out["left_behind"] = out["users_pid"] in office_desktop.tie()
    out["after_that"] = step("office.excel_new", values=VALUES)
    return out


def case_word() -> dict[str, Any]:
    from . import office_desktop

    out: dict[str, Any] = {}
    theirs = office_desktop.start(office.WORD)
    theirs.Documents.Add().Content.Text = "theirs"

    def step(name: str, **args: Any) -> dict[str, Any]:
        return _step(office.WORD, lambda: [bool(theirs.Visible), int(theirs.Documents.Count),
                                           str(theirs.Documents(1).Content.Text).strip()], name, **args)

    out["nothing_open"] = step("office.word_append", text="Added")
    out["alone"] = step("office.word_new", text="A new document")
    _close_as_the_user(office.WORD)
    users = office_desktop.start(office.WORD)
    users.Visible = True
    users.Documents.Add().Content.Text = "mine"
    out["appended"] = step("office.word_append", text="Added")
    out["users_text"] = str(users.ActiveDocument.Content.Text).split()
    out["in_the_users"] = step("office.word_new", text="Another")
    out["users_count"] = int(users.Documents.Count)
    return out


def case_powerpoint() -> dict[str, Any]:
    from . import office_desktop

    out: dict[str, Any] = {}
    theirs = office_desktop.start(office.POWERPOINT)
    deck = theirs.Presentations.Add(office._MSO_FALSE)

    def step(name: str, **args: Any) -> dict[str, Any]:
        return _step(office.POWERPOINT, lambda: [bool(theirs.Visible), int(theirs.Presentations.Count)], name, **args)

    out["read"] = step("office.ppt_read")
    out["new"] = step("office.ppt_new", slides=[{"title": "Mine"}])
    deck.Close()
    out["empty"] = step("office.ppt_new", slides=[{"title": "Mine"}])
    for pres in list(theirs.Presentations):
        pres.Saved = office._MSO_TRUE
        pres.Close()
    pres = deck = None
    _quit_powerpoint(theirs)
    return out


def _quit_powerpoint(app: Any) -> None:
    """A clean exit. PowerPoint notes in the registry that it runs; one that is killed leaves the note there, and
    the user's own next start would take it for a crash. A clean exit clears it, also one left before."""
    app.Quit()
    office._forget_proxy(app)
    deadline = time.monotonic() + 10
    while office.process_running("POWERPNT.EXE") and time.monotonic() < deadline:
        time.sleep(0.1)


def case_powerpoint_clean_exit() -> dict[str, Any]:
    from . import office_desktop

    _quit_powerpoint(office_desktop.start(office.POWERPOINT))
    return {}


def case_private_until_killed(out: str, when: str, *progids: str) -> dict[str, Any]:
    """What the Office tests do, up to where a stopped run is cut off: with files open, or while an app starts."""
    layer = office.RealCom(private=True)

    def say() -> None:
        partly = Path(out).with_suffix(".part")
        partly.write_text(json.dumps(layer.pids), encoding="utf-8")
        partly.replace(out)

    def open_one(progid: str) -> None:
        app = layer.create(progid)
        if progid == office.EXCEL:
            app.Workbooks.Add()
        elif progid == office.WORD:
            app.Documents.Add()
        else:
            app.Presentations.Add(office._MSO_FALSE)

    if when == "starting":
        tie = layer._tie

        def tie_and_say(pid: int) -> None:
            tie(pid)
            say()
            time.sleep(60)  # the test stops this process here, before ``CreateObject`` has returned

        layer._tie = tie_and_say
    for progid in progids:
        layer.call(lambda p=progid: open_one(p), 60)
    say()
    time.sleep(60)
    return {}


CASES = "tests.test_skills_office_own_app:"
excel = pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
word = pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
powerpoint = pytest.mark.skipif(not _installed("PowerPoint.Application"),
                                reason="real Office: PowerPoint is not installed")


@excel
def test_real_excel_new_sheets_appear_alone_and_a_hidden_excel_is_left_as_it_is(tmp_path):
    from .office_desktop import run_case

    r = run_case(CASES + "case_excel", tmp_path)
    steps = {name: step for name, step in r.items() if isinstance(step, dict)}
    assert {name: step["theirs"] for name, step in steps.items()} == dict.fromkeys(steps, [False, 1, "theirs"])
    assert not r["nothing_open"]["ok"] and "Excel is not open" in r["nothing_open"]["said"]
    assert r["listed_first"]["data"]["workbooks"] == []

    alone = r["alone"]  # 22 Dec: the hidden Excel's Book1 appeared beside the new workbook
    assert alone["ok"], alone["said"]
    assert len(alone["pids"]) == 1 and alone["pids"] == alone["started"]  # an Excel of its own
    assert [title.split(" ")[0] for title in alone["titles"]] == [alone["data"]["workbook"]]

    again = r["again"]  # the Excel Voxling started is the user's: the next one opens there
    assert again["ok"] and again["pids"] == alone["pids"] and again["started"] == [] and len(again["titles"]) == 2
    assert sorted(b["name"] for b in r["listed"]["data"]["workbooks"]) == \
        sorted([alone["data"]["workbook"], again["data"]["workbook"]])

    users = r["in_the_users"]
    assert r["users_read"]["data"]["values"] == [["mine"], [None]]
    assert users["ok"] and users["pids"] == [r["users_pid"]] and users["started"] == [] and len(users["titles"]) == 2

    after = r["after_that"]  # the user closed that Excel, but it stayed behind, hidden and empty
    assert r["left_behind"] and after["ok"]
    assert len(after["pids"]) == 1 and after["pids"] == after["started"]
    assert [title.split(" ")[0] for title in after["titles"]] == [after["data"]["workbook"]]


@word
def test_real_word_documents_appear_alone_and_a_hidden_word_is_left_as_it_is(tmp_path):
    from .office_desktop import run_case

    r = run_case(CASES + "case_word", tmp_path)
    steps = {name: step for name, step in r.items() if isinstance(step, dict)}
    assert {name: step["theirs"] for name, step in steps.items()} == dict.fromkeys(steps, [False, 1, "theirs"])
    assert not r["nothing_open"]["ok"] and "Word is not open" in r["nothing_open"]["said"]
    alone = r["alone"]
    assert alone["ok"] and len(alone["titles"]) == 1 and alone["pids"] == alone["started"]
    assert r["appended"]["ok"] and r["users_text"] == ["mine", "Added"]
    assert r["in_the_users"]["ok"] and r["users_count"] == 2 and r["in_the_users"]["started"] == []


@powerpoint
def test_real_powerpoint_with_another_programs_deck_is_left_as_it_is(tmp_path):
    from .office_desktop import run_case

    if office.process_running("POWERPNT.EXE"):
        pytest.skip("PowerPoint is open, and it runs once for everyone")
    r = run_case(CASES + "case_powerpoint", tmp_path)
    assert not r["read"]["ok"] and "PowerPoint is not open" in r["read"]["said"]
    assert not r["new"]["ok"] and "Another program is using PowerPoint" in r["new"]["said"]
    assert r["read"]["theirs"] == r["new"]["theirs"] == [False, 1] and r["new"]["titles"] == []
    assert r["empty"]["ok"] and r["empty"]["theirs"] == [True, 1] and len(r["empty"]["titles"]) == 1


@excel
@pytest.mark.parametrize("when", ["starting", "open"])
def test_real_private_office_apps_end_when_the_test_run_is_stopped_by_force(tmp_path, when):
    from .office_desktop import Child, run_case

    progids = [office.EXCEL]
    for progid in (office.WORD, office.POWERPOINT):
        if when == "open" and _installed(progid) and not office.process_running(office._IMAGES[progid]):
            progids.append(progid)
    said, result = tmp_path / "pids.json", tmp_path / "case.json"
    child = Child(CASES + "case_private_until_killed", str(result), str(said), when, *progids)
    try:
        deadline = time.monotonic() + 60
        while not said.exists() and not child.wait(0.05) and time.monotonic() < deadline:
            pass
        assert said.exists(), result.read_text(encoding="utf-8") if result.exists() else "nothing was started"
        pids = json.loads(said.read_text(encoding="utf-8"))
        assert len(pids) == len(progids) and not any(_gone(pid) for pid in pids)
        if when == "open":
            assert child.office_pids() == set(pids)
        child.kill()
        deadline = time.monotonic() + 10
        while not all(_gone(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [pid for pid in pids if not _gone(pid)] == []
    finally:
        left = child.close()
        if office.POWERPOINT in progids:
            run_case(CASES + "case_powerpoint_clean_exit", tmp_path)
    assert left == set()
