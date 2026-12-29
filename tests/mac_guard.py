"""Keeps the Mac tests from the machine they run on: no app of it is found, and nothing is opened on it."""
from __future__ import annotations

import importlib
import subprocess
import sys
from types import ModuleType

OPENERS = ("open", "launch", "activateFileViewer", "selectFile")  # what NSWorkspace's methods that open something begin with
PROGRAMS = ("/usr/bin/open", "/usr/bin/osascript", "open", "osascript")


class Refused(BaseException):
    """No ``except Exception`` of the app takes it for an ordinary failure."""


def shut(monkeypatch, nowhere, tried: list[str]) -> None:
    from PySide6.QtGui import QDesktopServices

    from voxling.mac import apps

    monkeypatch.setattr(apps, "_roots", lambda: tuple(nowhere / each for each in ("System", "Apps", "Home")))
    monkeypatch.setattr(apps, "_seen", None)

    def refuse(what: str):
        tried.append(what)
        raise Refused(what)

    begin = subprocess.Popen.__init__

    def popen(self, args, *rest, **options):
        program = args if isinstance(args, str) else str(next(iter(args), ""))
        if program.split(" ")[0] in PROGRAMS:
            self.returncode, self._child_created = None, False  # its __del__ looks at them
            refuse(program)
        begin(self, args, *rest, **options)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: refuse(url.toString())))
    if (kit := appkit()) is not None:
        monkeypatch.setitem(sys.modules, "AppKit", guarded(kit, refuse))


def appkit() -> ModuleType | None:
    """The real one of a Mac. None elsewhere, and there the app says itself that it can't open anything."""
    if sys.platform != "darwin":
        return None
    try:
        return importlib.import_module("AppKit")
    except ImportError:
        return None


def guarded(kit, refuse) -> ModuleType:
    """AppKit as it is, but for the methods of ``NSWorkspace`` that open something."""

    class Workspace:
        def __getattr__(self, name):
            if name.startswith(OPENERS):
                return lambda *args: refuse(f"NSWorkspace.{name}{args}")
            return getattr(kit.NSWorkspace.sharedWorkspace(), name)

    class Space:
        def __getattr__(self, name):
            return Workspace if name == "sharedWorkspace" else getattr(kit.NSWorkspace, name)

    class Kit(ModuleType):
        def __getattr__(self, name):
            return space if name == "NSWorkspace" else getattr(kit, name)

    space = Space()
    return Kit("AppKit")
