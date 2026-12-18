"""One Vayke at a time, and a second start that brings the running one forward.

The first Vayke takes a named mutex and makes a named event. Starting Vayke again (the Start menu,
the desktop shortcut, a double-click on Vayke.exe) finds the mutex taken, sets the event and quits;
the running Vayke waits on that event on a thread of its own and opens its panel.

Names are per user session (``Local\\``). With VAYKE_HOME set (tests, portable copies) they also
depend on that folder, so a test profile never reaches the Vayke the user is running.
Nothing here needs Qt, so it runs before any window exists.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
import threading
from typing import Callable

log = logging.getLogger("vayke.instance")

_BASE = "Local\\Vayke"
# What a normal Vayke (no VAYKE_HOME) holds; Setup's AppMutex names it to close Vayke before an update.
MUTEX_NAME = _BASE + "SingleInstance"
_ERROR_ALREADY_EXISTS = 183
_EVENT_MODIFY_STATE = 0x0002
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_ASFW_ANY = 0xFFFFFFFF  # (DWORD)-1: any process may take the foreground next


def _suffix() -> str:
    home = os.environ.get("VAYKE_HOME")
    if not home:
        return ""
    key = os.path.normcase(os.path.abspath(home)).encode("utf-8", "surrogatepass")
    return "-" + hashlib.sha256(key).hexdigest()[:16]


def mutex_name() -> str:
    return MUTEX_NAME + _suffix()


def event_name() -> str:
    return f"{_BASE}ShowPanel{_suffix()}"


def _kernel32():
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = wintypes.HANDLE
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.SetEvent.restype = wintypes.BOOL
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k


class SingleInstance:
    """The running Vayke's claim. ``acquire()`` is False when another Vayke already holds it."""

    def __init__(self) -> None:
        self._mutex = None
        self._event = None
        self._stop = None
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        import ctypes

        k = _kernel32()
        self._mutex = k.CreateMutexW(None, False, mutex_name())
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            if self._mutex:
                k.CloseHandle(self._mutex)  # not ours: the running Vayke holds it
            self._mutex = None
            return False
        # Auto-reset: one second start opens the panel once. Made now, before the windows exist,
        # so a second start during this one's start-up is not lost: the event stays set until
        # listen() picks it up, and the panel then opens as soon as Vayke is ready.
        self._event = k.CreateEventW(None, False, False, event_name())
        if not self._event:
            log.warning("could not make the show-panel event (error %s)", ctypes.get_last_error())
        return True

    def listen(self, on_summoned: Callable[[], None]) -> None:
        """Call ``on_summoned`` (on a background thread) each time Vayke is started again."""
        if sys.platform != "win32" or not self._event or self._thread is not None:
            return
        from ctypes import wintypes

        k = _kernel32()
        self._stop = k.CreateEventW(None, True, False, None)
        if not self._stop:
            return
        handles = (wintypes.HANDLE * 2)(self._event, self._stop)

        def run() -> None:
            while True:
                got = k.WaitForMultipleObjects(2, handles, False, _INFINITE)
                if got != _WAIT_OBJECT_0:  # the stop event, or the wait failed
                    return
                log.info("second start: showing the panel")
                try:
                    on_summoned()
                except Exception:
                    log.exception("could not show the panel for a second start")

        self._thread = threading.Thread(target=run, name="vayke-second-start", daemon=True)
        self._thread.start()

    def close(self) -> None:
        if sys.platform != "win32":
            return
        k = _kernel32()
        if self._stop:
            k.SetEvent(self._stop)
            if self._thread is not None:
                self._thread.join(timeout=2)
        for h in (self._stop, self._event):
            if h:
                k.CloseHandle(h)
        self._stop = self._event = None
        self._thread = None
        # The mutex stays held until the process ends: releasing it while windows are still
        # closing would let a new Vayke start next to this one.


def summon_running() -> bool:
    """Ask the Vayke that is running to show its panel. False when it could not be reached."""
    if sys.platform != "win32":
        return False
    import ctypes

    k = _kernel32()
    handle = k.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, event_name())
    if not handle:
        return False
    try:
        # This process was started by the user, so Windows lets it hand the foreground on:
        # without this the running Vayke's panel would open behind the active window.
        try:
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
            user32.AllowSetForegroundWindow.restype = wintypes.BOOL
            user32.AllowSetForegroundWindow(_ASFW_ANY)
        except Exception:
            pass
        return bool(k.SetEvent(handle))
    finally:
        k.CloseHandle(handle)
