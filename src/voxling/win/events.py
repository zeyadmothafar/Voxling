"""Windows' own "something changed" signals (WinEvents), for ending a settle early.

After Voxling acts, it waits for the screen to react and then to stop moving.
Comparing small frames works for every app but needs a few samples. Most apps
also tell Windows when their controls appear, disappear, are renamed, change
value or take the focus; ``ChangeWatcher`` listens for those signals from the
one process Voxling is acting in (and for any window coming to the front), so a
settle can end shortly after the last burst of them.

* One daemon thread installs the hooks (``SetWinEventHook``, out of context,
  so nothing runs inside the other app and its input is never slowed down)
  and pumps messages; the callback only bumps a counter and a time stamp.
  The thread never keeps Voxling alive at exit.
* ``watch(pid)`` moves the per-process hooks to another app. ``mark()`` and
  ``since(mark)`` tell whether anything happened after a given moment, and
  when the last thing did.
* Caret and pointer events are ignored: they fire all the time.

Nothing about the events (window names, values) is read or logged.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("voxling.events")

__all__ = ["ChangeWatcher", "Changes", "shared_watcher"]

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_CREATE = 0x8000
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_HIDE = 0x8003
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_STATECHANGE = 0x800A  # after REORDER, FOCUS and the four SELECTION events
EVENT_OBJECT_NAMECHANGE = 0x800C
EVENT_OBJECT_VALUECHANGE = 0x800E

# (min, max) ranges hooked for the watched process: create, destroy, show, hide, reorder, focus,
# selection and state changes, names and values. LOCATIONCHANGE (0x800B) fires for every caret and
# pointer move and DESCRIPTIONCHANGE (0x800D) says nothing visible, so both are left out.
_PROCESS_RANGES = (
    (EVENT_OBJECT_CREATE, EVENT_OBJECT_STATECHANGE),
    (EVENT_OBJECT_NAMECHANGE, EVENT_OBJECT_NAMECHANGE),
    (EVENT_OBJECT_VALUECHANGE, EVENT_OBJECT_VALUECHANGE),
)

OBJID_CARET = -8
OBJID_CURSOR = -9
_IGNORED_OBJECTS = frozenset({OBJID_CARET, OBJID_CURSOR})

WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002

WM_QUIT = 0x0012
WM_APP = 0x8000
WM_WATCH = WM_APP + 7  # wParam: the process id to watch (0 = none)

_WINEVENTPROC = None
_libs: tuple | None = None


def _api():
    """(user32, kernel32) with prototypes set. Windows only."""
    global _libs, _WINEVENTPROC
    if sys.platform != "win32":
        raise OSError("Window events need Windows.")
    if _libs is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        _WINEVENTPROC = ctypes.WINFUNCTYPE(
            None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
            wintypes.DWORD, wintypes.DWORD,
        )
        u.SetWinEventHook.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, _WINEVENTPROC, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD,
        ]
        u.SetWinEventHook.restype = wintypes.HANDLE
        u.UnhookWinEvent.argtypes = [wintypes.HANDLE]
        u.UnhookWinEvent.restype = wintypes.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        u.PeekMessageW.restype = wintypes.BOOL
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW.restype = wintypes.BOOL
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = wintypes.DWORD
        _libs = (u, k)
    return _libs


@dataclass(frozen=True)
class Changes:
    """What happened after a mark: how many events, and when the last one came (``time.monotonic``)."""

    count: int = 0
    last: float = 0.0
    foreground: int = 0  # how many of them were a window coming to the front


class ChangeWatcher:
    """Counts WinEvents from one process (and foreground changes from any). Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._proc = None  # the ctypes callback, kept alive while hooked
        self._fg_hook = None
        self._hooks: list = []
        self._pid = 0
        self._want_pid = 0
        self._count = 0
        self._fg = 0
        self._last = 0.0
        self._own_pid = os.getpid()
        #: "" or why the watcher is not running.
        self.error = ""

    # ---- lifecycle

    @property
    def running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and self._thread_id)

    def start(self) -> bool:
        """Start the hook thread (idempotent). False when it cannot run here."""
        with self._lock:
            if self.running:
                return True
            if sys.platform != "win32":
                self.error = "Window events need Windows."
                return False
            t = self._thread
            # A thread that is alive but has no id yet is still starting: wait for it. A second one
            # would hook the same events and replace the callback the first one's hooks still call.
            if t is None or not t.is_alive():
                self.error = ""
                self._ready.clear()
                self._thread = threading.Thread(target=self._run, name="voxling-winevents", daemon=True)
                self._thread.start()
        if not self._ready.wait(2.0):
            self.error = self.error or "The window event hooks did not start in time."
        return self.running

    def stop(self) -> None:
        """Remove the hooks and end the thread."""
        with self._lock:
            thread, tid = self._thread, self._thread_id
            self._thread = None
            self._want_pid = 0
        if thread is not None and thread.is_alive() and tid:
            try:
                _api()[0].PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except OSError:
                pass
            if thread is not threading.current_thread():
                thread.join(timeout=2.0)

    # ---- what callers use

    def watch(self, pid: int) -> None:
        """Hook this process's object events (a no-op when it is already watched)."""
        pid = int(pid or 0)
        if pid == self._own_pid:
            pid = 0
        if pid == self._want_pid or not self.running:
            return
        self._want_pid = pid
        try:
            _api()[0].PostThreadMessageW(self._thread_id, WM_WATCH, pid, 0)
        except OSError:
            pass

    @property
    def watching(self) -> int:
        """The process whose events are hooked right now (0 = none)."""
        return self._pid

    def mark(self) -> tuple[int, int]:
        """A point in time to compare ``since`` against."""
        return self._count, self._fg

    def since(self, mark: tuple[int, int]) -> Changes:
        count, fg = mark
        return Changes(count=max(0, self._count - count), last=self._last, foreground=max(0, self._fg - fg))

    # ---- the hook thread

    def _callback(self, _hook, event, _hwnd, id_object, _id_child, _thread, _time) -> None:
        try:
            if id_object in _IGNORED_OBJECTS:
                return
            self._last = self._clock()
            if event == EVENT_SYSTEM_FOREGROUND:
                self._fg += 1
            self._count += 1  # a lost increment under a race only delays a settle; no lock in a hook
        except Exception:  # noqa: BLE001 - never let an exception cross into Windows
            pass

    def _rehook(self, user32, pid: int, proc, hooks: list) -> None:
        """Move this thread's per-process hooks (``hooks``, changed in place) to ``pid``."""
        for h in hooks:
            try:
                user32.UnhookWinEvent(h)
            except Exception:  # noqa: BLE001
                pass
        hooks.clear()
        self._pid = 0
        if not pid:
            return
        for lo, hi in _PROCESS_RANGES:
            h = user32.SetWinEventHook(lo, hi, None, proc, pid, 0, WINEVENT_OUTOFCONTEXT)
            if h:
                hooks.append(h)
        if hooks:
            self._pid = pid
        else:
            log.debug("could not hook window events of a process (error %s)", ctypes.get_last_error())

    def _run(self) -> None:
        user32 = None
        me = threading.current_thread()
        # This thread's own callback and hooks: if stop() gave up waiting and a new thread started,
        # each one still removes exactly its own hooks before its callback can be freed.
        proc = None
        hooks: list = []
        fg_hook = None
        try:
            user32, kernel32 = _api()
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create this thread's message queue
            proc = self._proc = _WINEVENTPROC(self._callback)
            self._hooks = hooks
            fg_hook = self._fg_hook = user32.SetWinEventHook(
                EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, proc, 0, 0,
                WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
            )
            self._thread_id = int(kernel32.GetCurrentThreadId())
            if self._want_pid:
                self._rehook(user32, self._want_pid, proc, hooks)
            self._ready.set()
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_WATCH:
                    self._rehook(user32, int(msg.wParam), proc, hooks)
        except Exception as exc:  # pragma: no cover - defensive
            self.error = f"The window event hooks stopped: {type(exc).__name__}"
            log.warning("window event thread failed", exc_info=True)
        finally:
            current = self._thread in (None, me)  # False when a newer thread has taken over
            if user32 is not None:
                for h in hooks:
                    try:
                        user32.UnhookWinEvent(h)
                    except Exception:  # noqa: BLE001
                        pass
                hooks.clear()
                if fg_hook:
                    try:
                        user32.UnhookWinEvent(fg_hook)
                    except Exception:  # noqa: BLE001
                        pass
            if current:
                self._fg_hook = None
                self._thread_id = 0
                self._pid = 0
                self._ready.set()
            del proc  # only now, with every hook that calls it gone


_shared: ChangeWatcher | None = None
_shared_lock = threading.Lock()


def shared_watcher() -> ChangeWatcher | None:
    """The process-wide watcher, started; None off Windows or when it cannot start."""
    global _shared
    if sys.platform != "win32":
        return None
    with _shared_lock:
        if _shared is None:
            _shared = ChangeWatcher()
        watcher = _shared
    return watcher if watcher.start() else None
