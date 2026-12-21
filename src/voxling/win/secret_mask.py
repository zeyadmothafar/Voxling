"""What every picture of the screen paints over before it goes anywhere: password fields, PIN and code
boxes, card numbers and the Windows credential dialogs.

``SecretMask.areas`` answers "what must be painted over right now" in screen px, and
``voxling.win.scoped.ScopedCapture`` (the one capture every path gets from the controller: Live frames,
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
  number or key, in five languages (``voxling.win.uia.secret_field``).
* When that read fails, runs out of time, or finds a browser whose web content is not built yet, the
  picture itself is read on this PC (``voxling.win.secret_ocr``, Windows OCR): masking dots and the
  fields next to a password, PIN, code or card label are painted over, and the rest goes out. Only when
  that cannot run either (no OCR, too slow, a sign-in page, a window with no known place) is
  ``SecretsUnknown`` raised and **no picture goes out** (the Live stream skips the frame; the reason
  is logged once per window, not once per picture). A read that worked and found no
  text-entry control at all is a window with nothing to hide: its picture goes out as it is. The
  camera has no controls and is never asked.
* A read is used again for up to ``FRESH_S`` after it finished, while the same window (same handle,
  place, size and title) is in front and the screen has hardly moved since: a picture painted with an
  earlier read is compared with the first one painted with it, and when it moved more than
  ``MOVED_DIFF`` (a scroll moves a password box without moving its window, a new page) the window is
  read again and the picture painted again before it goes out.

Slow windows (VS Code and other Electron apps take 0.4-0.9 s to read)
--------------------------------------------------------------------
* A picture waits ``WAIT_S`` for the read of a window it has never read. A window whose earlier read
  finished gets a wait sized from how long that read took (half as long again, plus 0.2 s), up to
  ``SLOW_WAIT_S``: a window known to be readable is waited for instead of skipped.
* A read that runs past the picture's wait is not thrown away: it goes on on this object's thread
  and, once it finishes (within ``LATE_MAX_S``), serves the next picture of the same window like any
  read. A second picture of the same window waits for the read already running instead of starting
  another one behind it.
* ``uia._scan_secrets`` switches on a Chromium window's web content tree when it finds none (as the
  element snapshot does), so a window that just opened is "not read yet" for one read, not forever.

Cost per picture (measured, Windows 10, see the fix log): a reused read about 1 ms (the window list
for credential prompts); a fresh read of a classic Win32 window 1-4 ms (``uia._classic_secrets``
answers from the window manager), of a UI Automation toolkit 5-105 ms for 25-360 controls; painting
adds nothing measurable to the encode.

Windows behind the one in front (a picture of the whole screen shows them too)
-------------------------------------------------------------------------------
* A password manager or a banking app (``core.access.PASSWORD_MANAGERS`` / ``BANKING_APPS``) is painted
  over whole, as far as it shows past the windows above it. It is not read: a vault list or an account
  page is secret as a whole, and nothing is waited for.
* Any other window behind is painted where an earlier read of it (when it was in front, with the same
  size and title, within ``BEHIND_KEEP_S``; moved along if the window moved) found secret fields: a browser's password box stays
  covered after the user clicks another window. A window behind that was never read is not read now
  (that would cost a UI Automation read per window per picture).
* Cost (measured, see the fix log): the window list is already taken for the credential prompts; the
  rest is rectangle arithmetic, well under a millisecond for a usual desktop.

What it cannot see: secret fields of a window behind that was never read in front (or changed since), a
secret drawn as an image or in a canvas, and text that does not say what it is. Voxling's own windows
never reach a picture (they are left out of every capture unless the user turns that off).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from voxling.core.types import Frame, Rect, WindowInfo, frame_diff
from voxling.win.capture import SecretsUnknown

log = logging.getLogger("voxling.secret_mask")

FRESH_S = 1.5  # a read of the window in front is used again for this long...
MOVED_DIFF = 2.5  # ...while the screen moved less than this (thumbnail mean-abs-diff, as "the screen changed")
WAIT_S = 0.6  # how long one picture waits for the read of a window never read before it is skipped
SLOW_WAIT_S = 2.5  # the longest wait, for a window whose earlier reads were slow but finished
LATE_MAX_S = 4.0  # a read that took longer than this is not kept for later pictures
BEHIND_KEEP_S = 600.0  # a window's last read still paints it while it is behind, for this long
_CUTS_MAX = 96  # rectangle pieces kept while cutting away the windows above one (past it: paint more, not less)
_REMEMBERED = 64  # windows whose read times and log state are kept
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
    __slots__ = ("key", "t", "done", "rects", "thumbs")

    def __init__(self, key: tuple, t: float, done: float, rects: list[Rect]) -> None:
        self.key, self.t, self.done, self.rects = key, t, done, rects  # asked at t, finished at done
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
                 fresh_s: float = FRESH_S, wait_s: float = WAIT_S, slow_wait_s: float = SLOW_WAIT_S,
                 fallback: Callable[[WindowInfo, str], list[Rect]] | None = None) -> None:
        self.shell = shell
        self.scan = scan
        #: the second way when the read fails: ``(window, why) -> rects`` or ``SecretsUnknown``
        #: (``voxling.win.secret_ocr.OcrSecrets``); None: the picture is withheld
        self.fallback = fallback
        self.clock = clock
        self.fresh_s = fresh_s
        self.wait_s = wait_s
        self.slow_wait_s = slow_wait_s
        self._cv = threading.Condition()
        self._read: _Read | None = None
        self._pending: _Job | None = None
        self._running: _Job | None = None
        self._thread: threading.Thread | None = None
        self._took: dict[int, float] = {}  # window handle -> seconds its last finished read took
        self._kept: dict[int, tuple[tuple, float, list[Rect]]] = {}  # handle -> (key, finished, rects) of its last read
        self._said: dict[int, bool] = {}  # window handle -> True while failing, False once it recovered
        #: counts for the doctor and the benchmark (no content)
        self.stats = {"reads": 0, "reused": 0, "unknown": 0, "read_s": 0.0, "slow": 0, "by_ocr": 0}

    # ------------------------------------------------------------------ the answer

    def areas(self, region: Rect | None = None) -> list[Rect]:
        """Screen px rects to paint over in a picture of ``region`` (None: wherever it is). Raises
        ``SecretsUnknown`` when the window in front could not be read: send no picture then."""
        return self.lookup(region)[0]

    def lookup(self, region: Rect | None = None) -> tuple[list[Rect], bool]:
        """(``areas``, whether they come from an earlier read): a picture painted with an earlier read
        goes through ``moved`` before it goes out."""
        layers = self._layers()
        out = self._credential_windows(layers)
        window = self.shell.foreground()
        out += self._behind(layers, window, region)
        if window is None or getattr(window, "own", False):
            return out, False  # the desktop, or one of Voxling's windows (never in a picture)
        whole = window.elevated or (window.app or "").lower() in CREDENTIAL_APPS
        if whole:
            if window.rect[2] > 0 and window.rect[3] > 0:
                return out + [tuple(window.rect)], False
            if region is not None:
                return out + [tuple(region)], False
            raise self._unknown("a window that cannot be read has no known place", window.hwnd)
        try:
            rects, reused = self._secrets_of(window)
        except SecretsUnknown as exc:
            if self.fallback is None:
                raise
            try:
                rects = list(self.fallback(window, str(exc)))
            except SecretsUnknown:
                raise exc from None  # the first reason, said once per window as before
            self.stats["by_ocr"] += 1
            hwnd = int(window.hwnd)
            with self._cv:
                first = not self._said.get(-hwnd)
                self._said[-hwnd] = True
                _trim(self._said)
            if first:
                log.info("the controls of the window in front could not be read; its picture was read on this PC "
                         "instead: %d password area(s) painted over", len(rects))
            return out + rects, False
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

    def _layers(self) -> list | None:
        """The visible windows, front first; None when the shell cannot list them."""
        layers = getattr(self.shell, "layers", None)
        if layers is None:
            return None
        try:
            return list(layers() or ())
        except Exception:  # noqa: BLE001 - the window in front is still checked on its own
            return None

    def _credential_windows(self, found: list | None = None) -> list[Rect]:
        if found is None:
            found = self._layers()
        return [tuple(l.rect) for l in found or ()
                if (getattr(l, "app", "") or "").lower() in CREDENTIAL_APPS and l.rect[2] > 0 and l.rect[3] > 0]

    def _behind(self, layers: list | None, front: WindowInfo | None, region: Rect | None) -> list[Rect]:
        """What to paint over in the windows other than the one in front: password managers and banking apps
        whole, other windows where their last read in front found secrets; each only where it shows."""
        if not layers:
            return []
        from voxling.core.access import BANKING_APPS, PASSWORD_MANAGERS, app_key

        front_hwnd = int(getattr(front, "hwnd", 0) or 0)
        now = self.clock()
        out: list[Rect] = []
        above: list[Rect] = []
        with self._cv:
            kept = dict(self._kept)
        for layer in layers:
            rect = tuple(int(v) for v in layer.rect)
            if getattr(layer, "own", False) or getattr(layer, "minimised", False) or rect[2] <= 0 or rect[3] <= 0:
                continue  # Voxling's windows are left out of the capture: what is under them shows
            hwnd = int(layer.hwnd)
            mine = hwnd == front_hwnd or (front_hwnd and int(getattr(layer, "owner", 0) or 0) == front_hwnd)
            if not mine and (region is None or _overlap(rect, region)):
                if app_key(getattr(layer, "app", "")) in PASSWORD_MANAGERS or \
                        app_key(getattr(layer, "app", "")) in BANKING_APPS:
                    out += _visible(rect, above)
                else:
                    last = kept.get(hwnd)
                    if last is not None and now - last[1] <= BEHIND_KEEP_S:
                        _, was, title = last[0]
                        if title == getattr(layer, "title", "") and abs(was[2] - rect[2]) <= 2 and \
                                abs(was[3] - rect[3]) <= 2:
                            dx, dy = rect[0] - was[0], rect[1] - was[1]  # the same window, moved: move its fields
                            for r in last[2]:
                                out += _visible((r[0] + dx, r[1] + dy, r[2], r[3]), above)
            above.append(rect)
        return out

    def _secrets_of(self, window: WindowInfo) -> tuple[list[Rect], bool]:
        key = _key(window)
        hwnd = int(window.hwnd)
        now = self.clock()
        with self._cv:
            read = self._read
            if read is not None and read.key == key and now - read.done <= self.fresh_s:
                self.stats["reused"] += 1
                return list(read.rects), True
        if self.scan is None:
            raise self._unknown("nothing on this PC can read the window's controls", hwnd)
        job = self._submit(hwnd, key, now)
        if not job.done.wait(self.budget(hwnd)):
            raise self._unknown("the read ran out of time (it goes on, for the next picture)", hwnd)
        if job.error is not None:
            raise self._unknown(type(job.error).__name__, hwnd)
        result = job.result
        if result is None or not getattr(result, "ready", True):
            raise self._unknown("the page is not read yet", hwnd)
        rects = self._store(job, result)
        with self._cv:
            failing = self._said.get(hwnd)
            if failing:
                self._said[hwnd] = False  # said once per window: a later spell stays quiet
        if failing:
            log.info("the window in front can be read again: pictures go out, password fields painted over")
        return rects, False

    def budget(self, hwnd: int) -> float:
        """How long a picture of ``hwnd`` waits for its read: ``wait_s`` for a window never read, more for
        one whose last read finished but took long (up to ``slow_wait_s``)."""
        with self._cv:
            took = self._took.get(int(hwnd))
        if took is None:
            return self.wait_s
        return min(self.slow_wait_s, max(self.wait_s, took * 1.5 + 0.2))

    def _store(self, job: _Job, result: Any) -> list[Rect]:
        rects = [tuple(int(v) for v in r) for r in (getattr(result, "rects", None) or ()) if len(r) == 4]
        done = self.clock()
        with self._cv:
            read = self._read
            if read is None or read.key != job.key or read.t < job.t:
                self._read = _Read(job.key, job.t, done, rects)
            self._kept[int(job.hwnd)] = (job.key, done, list(rects))  # paints this window once it is behind
            _trim(self._kept)
        return rects

    def _unknown(self, why: str, hwnd: int = 0) -> SecretsUnknown:
        with self._cv:
            repeated = int(hwnd) in self._said
            if not repeated:  # True until it is first read again; then False for good (said once)
                self._said[int(hwnd)] = True
                _trim(self._said)
        self.stats["unknown"] += 1
        if not repeated:
            log.debug("secret areas unknown: %s", why)
        return SecretsUnknown(UNKNOWN, repeated=repeated)

    # ------------------------------------------------------------------ the read, on its own thread

    def _submit(self, hwnd: int, key: tuple, now: float) -> _Job:
        with self._cv:
            for job in (self._running, self._pending):
                if job is not None and job.key == key and now - job.t <= LATE_MAX_S:
                    return job  # the same window is being read already: wait for that read
            job = _Job(int(hwnd), key, now)
            old, self._pending = self._pending, job
            if old is not None:  # superseded before it started: its waiter skips its picture
                old.error = RuntimeError("superseded")
                old.done.set()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="voxling-secret-read", daemon=True)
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
                took = time.perf_counter() - started
                if job.result is not None and getattr(job.result, "ready", True):
                    with self._cv:
                        self._took[job.hwnd] = took  # the next picture of this window waits long enough
                        _trim(self._took)
                    if took > self.wait_s:
                        self.stats["slow"] += 1
                    if took <= LATE_MAX_S:
                        self._store(job, job.result)  # a read that finished late still serves the next picture
            except BaseException as exc:  # noqa: BLE001 - handed to the picture waiting for it
                job.error = exc
            finally:
                self.stats["reads"] += 1
                self.stats["read_s"] += time.perf_counter() - started
                with self._cv:
                    self._running = None
                job.done.set()


def _overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _minus(r: Rect, c: Rect) -> list[Rect]:
    """``r`` without ``c``: up to four rectangles."""
    if not _overlap(r, c):
        return [r]
    x, y, w, h = r
    x2, y2 = x + w, y + h
    cx, cy, cx2, cy2 = max(x, c[0]), max(y, c[1]), min(x2, c[0] + c[2]), min(y2, c[1] + c[3])
    out = []
    if cy > y:
        out.append((x, y, w, cy - y))  # above the cut
    if cy2 < y2:
        out.append((x, cy2, w, y2 - cy2))  # below it
    if cx > x:
        out.append((x, cy, cx - x, cy2 - cy))  # left of it
    if cx2 < x2:
        out.append((cx2, cy, x2 - cx2, cy2 - cy))  # right of it
    return out


def _visible(rect: Rect, above: list[Rect]) -> list[Rect]:
    """The parts of ``rect`` that no window in ``above`` covers. Too many pieces: the rest is not cut (more is
    painted, never less)."""
    pieces = [tuple(int(v) for v in rect)]
    for cut in above:
        nxt: list[Rect] = []
        for p in pieces:
            nxt += _minus(p, cut)
        if len(nxt) > _CUTS_MAX:
            break
        pieces = nxt
        if not pieces:
            break
    return pieces


def _trim(table: dict) -> None:
    """Keep the last ``_REMEMBERED`` windows added (dicts keep insertion order)."""
    while len(table) > _REMEMBERED:
        table.pop(next(iter(table)))


_shared: SecretMask | None = None
_shared_lock = threading.Lock()


def for_this_pc() -> SecretMask:
    """A mask for pictures taken outside the controller's capture (the screenshot skill): the real window
    in front, read with UI Automation. One per process."""
    global _shared
    with _shared_lock:
        if _shared is None:
            from voxling.win.shell import WindowsShell

            try:
                from voxling.win.uia import UIAElements

                scan: Callable[[int], Any] | None = UIAElements().secret_areas
            except Exception:  # noqa: BLE001 - no UI Automation: no picture can be checked
                scan = None
            _shared = SecretMask(WindowsShell(warm_index=False), scan)
        return _shared
