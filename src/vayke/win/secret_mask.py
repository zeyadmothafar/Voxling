"""What every picture of the screen paints over before it goes anywhere: password fields, PIN and code
boxes, card numbers and the Windows credential dialogs.

``SecretMask.areas`` answers "what must be painted over right now" in screen px, and
``vayke.win.scoped.ScopedCapture`` (the one capture every path gets from the controller: Live frames,
screen summaries, look and find, check, the resolver's crops, the screen worker, the typed-request
planner and the screenshots saved with a run) paints it before the picture is encoded. A new caller
gets masked pictures without knowing about it.

The rule
--------
* A window of the Windows credential and sign-in prompts (Credential UI, the UAC prompt, the sign-in
  screen) is painted over whole, wherever it is on the screen. So is an elevated window in front:
  UI Automation cannot read a window that runs as administrator, so its fields cannot be found.
* The window in front (and the popups on top of it) is read for its secret fields: every UIA password
  box (a revealed password in Chrome or Edge is still one, and so is a field a password manager
  filled), and every text box whose name, help text or automation id says password, PIN, code, card
  number or key, in five languages (``vayke.win.uia.secret_field``).
* When that read fails, runs out of time, or finds a browser whose web content is not built yet,
  ``SecretsUnknown`` is raised and **no picture goes out** (the Live stream skips the frame and logs
  once per spell). A read that worked and found no text-entry control at all is a window with
  nothing to hide: its picture goes out as it is. The camera has no controls and is never asked.
* A read is used again for up to ``FRESH_S`` while the same window (same handle, place, size and
  title) is in front and the screen has hardly moved since: a picture painted with an earlier read is
  compared with the first one painted with it, and when it moved more than ``MOVED_DIFF`` (a scroll
  moves a password box without moving its window, a new page) the window is read again and the
  picture painted again before it goes out.

Cost per picture (measured, Windows 10, see the fix log): a reused read about 1 ms (the window list
for credential prompts); a fresh read of a classic Win32 window 1-4 ms (``uia._classic_secrets``
answers from the window manager), of a UI Automation toolkit 5-105 ms for 25-360 controls; painting
adds nothing measurable to the encode.

What it cannot see: secret fields of windows behind the one in front (only that window is read), a
secret drawn as an image or in a canvas, and text that does not say what it is. Vayke's own windows
never reach a picture (they are left out of every capture unless the user turns that off).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from vayke.core.types import Frame, Rect, WindowInfo, frame_diff
from vayke.win.capture import SecretsUnknown

log = logging.getLogger("vayke.secret_mask")

FRESH_S = 1.5  # a read of the window in front is used again for this long...
MOVED_DIFF = 2.5  # ...while the screen moved less than this (thumbnail mean-abs-diff, as "the screen changed")
WAIT_S = 0.6  # how long one picture waits for a read before it is skipped
CREDENTIAL_APPS = frozenset({
    "credentialuibroker",  # Windows Hello, "Windows Security" password and PIN prompts
    "consent",  # the UAC prompt, when it is shown on the normal desktop
    "logonui",  # the sign-in screen
    "lockapp",  # the lock screen
})
UNKNOWN = "The controls of the window in front could not be read, so its picture could not be checked for password fields."


class _Job:
    __slots__ = ("hwnd", "key", "t", "done", "result", "error")

    def __init__(self, hwnd: int, key: tuple, t: float) -> None:
        self.hwnd, self.key, self.t = hwnd, key, t
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class _Read:
    __slots__ = ("key", "t", "rects", "thumbs")

    def __init__(self, key: tuple, t: float, rects: list[Rect]) -> None:
        self.key, self.t, self.rects = key, t, rects
        self.thumbs: dict[tuple, Frame] = {}  # per display: the first picture painted with it


def _key(window: WindowInfo) -> tuple:
    return (int(window.hwnd), tuple(window.rect), window.title)


class SecretMask:
    """The secret areas of the screen right now. Thread-safe.

    ``shell``: the window in front (``foreground``) and, when it has them, the visible windows
    (``layers``). ``scan(hwnd)``: the blocking quick read (``UIAElements.secret_areas``), returning an
    object with ``rects`` (screen px), ``fields`` and ``ready``; ``None`` when nothing can read controls on
    this PC, which makes every picture unknown. It runs on this object's own thread, one at a time.
    """

    def __init__(self, shell: Any, scan: Callable[[int], Any] | None, *, clock: Callable[[], float] = time.monotonic,
                 fresh_s: float = FRESH_S, wait_s: float = WAIT_S) -> None:
        self.shell = shell
        self.scan = scan
        self.clock = clock
        self.fresh_s = fresh_s
        self.wait_s = wait_s
        self._cv = threading.Condition()
        self._read: _Read | None = None
        self._pending: _Job | None = None
        self._running: _Job | None = None
        self._thread: threading.Thread | None = None
        self._failing = False
        #: counts for the doctor and the benchmark (no content)
        self.stats = {"reads": 0, "reused": 0, "unknown": 0, "read_s": 0.0}

    # ------------------------------------------------------------------ the answer

    def areas(self, region: Rect | None = None) -> list[Rect]:
        """Screen px rects to paint over in a picture of ``region`` (None: wherever it is). Raises
        ``SecretsUnknown`` when the window in front could not be read: send no picture then."""
        return self.lookup(region)[0]

    def lookup(self, region: Rect | None = None) -> tuple[list[Rect], bool]:
        """(``areas``, whether they come from an earlier read): a picture painted with an earlier read
        goes through ``moved`` before it goes out."""
        out = self._credential_windows()
        window = self.shell.foreground()
        if window is None or getattr(window, "own", False):
            return out, False  # the desktop, or one of Vayke's windows (never in a picture)
        whole = window.elevated or (window.app or "").lower() in CREDENTIAL_APPS
        if whole:
            if window.rect[2] > 0 and window.rect[3] > 0:
                return out + [tuple(window.rect)], False
            if region is not None:
                return out + [tuple(region)], False
            raise self._unknown("a window that cannot be read has no known place")
        rects, reused = self._secrets_of(window)
        return out + rects, reused

    def moved(self, frame: Frame, reused: bool) -> bool:
        """Remember ``frame``, painted with the current read; True when it was painted with an earlier
        read and the screen has moved since that read was first used (a scroll moves a password box
        without moving its window, a page changed): the caller forgets the read and paints again."""
        if frame is None:
            return False
        region = tuple(getattr(frame, "region", ()) or ())
        with self._cv:
            read = self._read
            if read is None:
                return False
            first = read.thumbs.get(region)
            if first is None:
                read.thumbs[region] = frame
                return False
        return reused and frame_diff(first, frame) > MOVED_DIFF

    def forget(self) -> None:
        """The next picture reads the window again (something acted, the screen moved, a test says so)."""
        with self._cv:
            self._read = None

    # ------------------------------------------------------------------ the rules

    def _credential_windows(self) -> list[Rect]:
        layers = getattr(self.shell, "layers", None)
        if layers is None:
            return []
        try:
            found = layers()
        except Exception:  # noqa: BLE001 - the window in front is still checked on its own
            return []
        return [tuple(l.rect) for l in found or ()
                if (getattr(l, "app", "") or "").lower() in CREDENTIAL_APPS and l.rect[2] > 0 and l.rect[3] > 0]

    def _secrets_of(self, window: WindowInfo) -> tuple[list[Rect], bool]:
        key = _key(window)
        now = self.clock()
        with self._cv:
            read = self._read
            if read is not None and read.key == key and now - read.t <= self.fresh_s:
                self.stats["reused"] += 1
                return list(read.rects), True
        if self.scan is None:
            raise self._unknown("nothing on this PC can read the window's controls")
        job = self._submit(window.hwnd, key, now)
        if not job.done.wait(self.wait_s):
            raise self._unknown("the read ran out of time")
        if job.error is not None:
            raise self._unknown(type(job.error).__name__)
        result = job.result
        if result is None or not getattr(result, "ready", True):
            raise self._unknown("the page is not read yet")
        rects = self._store(job, result)
        if self._failing:
            self._failing = False
            log.info("the window in front can be read again: pictures go out, password fields painted over")
        return rects, False

    def _store(self, job: _Job, result: Any) -> list[Rect]:
        rects = [tuple(int(v) for v in r) for r in (getattr(result, "rects", None) or ()) if len(r) == 4]
        with self._cv:
            read = self._read
            if read is None or read.key != job.key or read.t < job.t:
                self._read = _Read(job.key, job.t, rects)  # the time it was asked for: conservative
        return rects

    def _unknown(self, why: str) -> SecretsUnknown:
        repeated, self._failing = self._failing, True
        self.stats["unknown"] += 1
        if not repeated:
            log.debug("secret areas unknown: %s", why)
        return SecretsUnknown(UNKNOWN, repeated=repeated)

    # ------------------------------------------------------------------ the read, on its own thread

    def _submit(self, hwnd: int, key: tuple, now: float) -> _Job:
        with self._cv:
            for job in (self._running, self._pending):
                if job is not None and job.key == key and now - job.t <= self.fresh_s:
                    return job  # the same window is being read already: wait for that read
            job = _Job(int(hwnd), key, now)
            old, self._pending = self._pending, job
            if old is not None:  # superseded before it started: its waiter skips its picture
                old.error = RuntimeError("superseded")
                old.done.set()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="vayke-secret-read", daemon=True)
                self._thread.start()
            self._cv.notify_all()
            return job

    def _work(self) -> None:
        while True:
            with self._cv:
                while self._pending is None:
                    if not self._cv.wait(60.0) and self._pending is None:
                        self._thread = None  # idle for a minute: the thread ends, the next read starts one
                        return
                job, self._pending = self._pending, None
                self._running = job
            started = time.perf_counter()
            try:
                job.result = self.scan(job.hwnd)  # type: ignore[misc]
                if job.result is not None and getattr(job.result, "ready", True):
                    self._store(job, job.result)  # a read that finished late still serves the next picture
            except BaseException as exc:  # noqa: BLE001 - handed to the picture waiting for it
                job.error = exc
            finally:
                self.stats["reads"] += 1
                self.stats["read_s"] += time.perf_counter() - started
                with self._cv:
                    self._running = None
                job.done.set()


_shared: SecretMask | None = None
_shared_lock = threading.Lock()


def for_this_pc() -> SecretMask:
    """A mask for pictures taken outside the controller's capture (the screenshot skill): the real window
    in front, read with UI Automation. One per process."""
    global _shared
    with _shared_lock:
        if _shared is None:
            from vayke.win.shell import WindowsShell

            try:
                from vayke.win.uia import UIAElements

                scan: Callable[[int], Any] | None = UIAElements().secret_areas
            except Exception:  # noqa: BLE001 - no UI Automation: no picture can be checked
                scan = None
            _shared = SecretMask(WindowsShell(warm_index=False), scan)
        return _shared
