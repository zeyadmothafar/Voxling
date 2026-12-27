"""Real Office apps with visible windows, for a test, on a Windows desktop of their own that is never shown.

Windows keeps the list of running apps that ``GetActiveObject`` reads, and starts apps for COM, per desktop. A test
case that runs in a child process on a new desktop can therefore neither reach an Office app on the user's desktop
nor show a window there. (PowerPoint is the exception to watch: it runs once for everyone, so its cases are skipped
while it is open anywhere.)

``run_case("tests.some_module:function", *args)`` runs ``function(*args)`` in such a child and returns what it returns
(JSON). Nothing it starts can stay: the child is in a Job Object of the test process, ``start``/``tie`` put its Office
apps in one of the child, and what still has a window on that desktop at the end is ended.
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PREFIX = "voxling-test-"
OFFICE = ("EXCEL.EXE", "WINWORD.EXE", "POWERPNT.EXE")
ROOT = Path(__file__).resolve().parents[1]
_job: Any = None  # in the child: ends its Office apps with it


def _office_pids(windows: Any) -> set[int]:
    """The Office processes these windows belong to."""
    import win32process

    from voxling.skills import office

    owners = {win32process.GetWindowThreadProcessId(hwnd)[1] for hwnd in windows}
    return owners & {pid for image in OFFICE for pid in office.process_ids(image)}


# --------------------------------------------------------------------------- in the test process


class Child:
    """A case running on its own desktop. ``close`` ends it and every Office app left on that desktop."""

    def __init__(self, case: str, *args: str) -> None:
        import win32con
        import win32process
        import win32security
        import win32service

        from voxling.win.jobs import Job

        inherit = win32security.SECURITY_ATTRIBUTES()
        name = f"{PREFIX}{os.getpid()}-{os.urandom(4).hex()}"
        self.desktop = win32service.CreateDesktop(name, 0, win32con.GENERIC_ALL, inherit)
        start = win32process.STARTUPINFO()
        start.lpDesktop = "WinSta0\\" + name
        # The folder this ``voxling`` came from, so a check of older code (another PYTHONPATH) tests that code.
        src = str(Path(importlib.import_module("voxling").__file__).resolve().parents[1])
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((src, str(ROOT))), "QT_QPA_PLATFORM": "offscreen"}
        command = subprocess.list2cmdline([sys.executable, "-m", "tests.office_desktop", case, *args])
        self.handle, thread, self.pid, _tid = win32process.CreateProcess(
            None, command, None, None, False, win32con.CREATE_NO_WINDOW, env, str(ROOT), start)
        thread.Close()
        self.job = Job.create()
        assert self.job is not None and self.job.assign(SimpleNamespace(pid=self.pid))

    def wait(self, seconds: float) -> bool:
        import win32event

        return win32event.WaitForSingleObject(self.handle, int(seconds * 1000)) == win32event.WAIT_OBJECT_0

    def kill(self) -> None:
        """End it by force, as a stopped test run is: no ``finally`` and no fixture of it runs."""
        import win32process

        win32process.TerminateProcess(self.handle, 1)
        assert self.wait(10)

    def office_pids(self) -> set[int]:
        """The Office apps on that desktop (a hidden one has windows too)."""
        import pywintypes

        try:
            return _office_pids(self.desktop.EnumDesktopWindows())
        except pywintypes.error:
            return set()  # no window there

    def close(self) -> set[int]:
        """Returns the Office processes that were still there."""
        from voxling.skills import office

        self.job.close()
        self.wait(10)
        deadline = time.monotonic() + 30  # it ends when they are gone; a busy PC has taken more than 5 s
        while (left := self.office_pids()) and time.monotonic() < deadline:
            time.sleep(0.1)
        for pid in left:
            office._end_private_process(pid, 0.1)
        self.handle.Close()
        self.desktop.CloseDesktop()
        return left


def run_case(case: str, folder: Path, timeout: float = 90.0) -> dict[str, Any]:
    out = folder / "case.json"
    child = Child(case, str(out))
    try:
        ended = child.wait(timeout)
    finally:
        left = child.close()
    assert ended, f"{case} did not finish in {timeout:.0f} s"
    result = json.loads(out.read_text(encoding="utf-8"))
    assert "error" not in result, result["error"]
    assert not left, "an Office app was left running"
    return result


# --------------------------------------------------------------------------- in the child


def tie() -> set[int]:
    """Every Office app on this desktop ends with this process; returns their process ids."""
    global _job
    import win32gui

    from voxling.win.jobs import Job

    if _job is None:
        _job = Job.create()
    here: list[int] = []
    win32gui.EnumWindows(lambda hwnd, _: here.append(hwnd) or True, None)
    pids = _office_pids(here)
    for pid in pids - set(_job.pids()):
        assert _job.assign(SimpleNamespace(pid=pid))
    return pids


def start(progid: str) -> Any:
    """Another program's Office app: started through automation, hidden."""
    import comtypes.client

    app = comtypes.client.CreateObject(progid, clsctx=4, dynamic=True)
    tie()
    return app


def windows(progid: str) -> list[tuple[int, int, str]]:
    """``(window, process id, title)`` of the app's windows the user would see."""
    import win32gui

    from voxling.skills import office

    return [(hwnd, pid, win32gui.GetWindowText(hwnd)) for hwnd, pid in office._app_windows(progid)[0]]


def _on_a_test_desktop() -> None:
    """Stop before anything is started unless this really is a separate desktop with no Office app to join."""
    import pythoncom
    import win32api
    import win32service

    desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    name = win32service.GetUserObjectInformation(desktop, win32service.UOI_NAME)
    assert name.startswith(PREFIX), "not on a test desktop"
    pythoncom.CoInitialize()
    context = pythoncom.CreateBindCtx(0)
    running = [m.GetDisplayName(context, None) for m in pythoncom.GetRunningObjectTable().EnumRunning()]
    assert not running, "apps of another desktop can be reached from here"


def _main(case: str, out: str, *args: str) -> None:
    import traceback

    try:
        _on_a_test_desktop()
        module, _, function = case.partition(":")
        result = getattr(importlib.import_module(module), function)(*args)
    except BaseException:  # noqa: BLE001 - reported to the test
        result = {"error": traceback.format_exc()}
    Path(out).write_text(json.dumps(result), encoding="utf-8")
    os._exit(0)  # Windows ends the Office apps tied to this process


if __name__ == "__main__":
    from tests import office_desktop  # the module the cases import, not this ``__main__`` copy

    office_desktop._main(*sys.argv[1:])
