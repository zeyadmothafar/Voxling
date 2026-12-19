"""One capture of the screen for every glass surface at once.

Each glass pane (Settings, History, the Ask panel, menus, tips: ``glass.Backdrop``)
and the overlay's glass (the orb, captions, the pill: ``overlay_backdrop.CaptureHub``)
needs a picture of the screen behind it, a few times a second. Instead of a worker
and a grab each, they share one worker with one grabber here:

* every frame, the surfaces that are due say what they need (a box in physical
  px: the pane, or in ambient mode its window plus the ring around it);
* boxes on the same display that overlap or lie close are grabbed together, once
  (``plan_grabs``), and every surface crops its own part of that grab;
* a surface whose picture has not changed for a second is asked again only
  ``IDLE_MS`` apart (once a second); a move, a resize or a change behind it
  brings its full rate back;
* nothing is grabbed for a pane that is hidden or minimised (it posts nothing),
  for a pane fully covered by other windows (``window_covered``), or at all while
  the session is locked (``screen_locked``).

What each surface sees is exactly what its own grab used to see: the same pixels,
from the same instant, cropped out of a larger grab. The ambient ring (``glass.
ambient_behind``) still never reads the screen under a Voxling window.

Backdrops are scheduled on the UI thread (their geometry is Qt's), by one timer;
overlay regions are scheduled by the worker itself (the hub keeps its own clock).
The worker runs only while some surface needs it and gives back its GDI objects
when the last one goes.
"""
from __future__ import annotations

import ctypes
import functools
import logging
import math
import os
import sys
import threading
import time
from typing import Any

log = logging.getLogger("voxling.glass")

IntBox = tuple[int, int, int, int]  # x, y, w, h in physical px

MIN_GAP_S = 0.03  # frames at most ~30 a second, whatever asks (a window dragged, refreshing every move)
GATHER_S = 0.08  # a surface due this soon rides along with the frame being taken (one grab, not two)
IDLE_AFTER_S = 1.0  # nothing new behind a surface for this long: it is asked less often...
IDLE_MS = 1000  # ...once a second (it was 12 a second, reaching 1 only after ~15 s)
COVERED_MS = 500  # how often a covered, hidden or minimised pane looks again (no grab)
COVER_CHECK_S = 0.25  # a pane's "is it covered?" answer is reused this long
LOCK_CHECK_S = 1.0  # how often the session's lock state is read
# Two grabs become one when the one is no more than this many px larger than the two together.
# A grab costs a frame's wait (~17 ms) and little CPU up to about a megapixel, then much more
# (a whole 2560x1440 display: ~20 ms CPU). Panes close together share; far apart they do not.
MERGE_FREE_PX = 300_000


TENANT_LAG_S = 0.012  # overlay regions are visited this long after they are due, so panes due then join them


def next_slot(now: float, interval: float) -> float:
    """When a surface asked every ``interval`` s is next due: a whole multiple of ``interval``
    on the clock every surface shares, at least half an interval away. Surfaces with the same
    rate (all of them, once idle) so fall due together, in one frame, and share its grabs."""
    if interval <= 0:
        return now
    slot = (math.floor(now / interval) + 1) * interval
    if slot - now < interval * 0.5:
        slot += interval
    return slot


# --------------------------------------------------------------------------- planning


def _area(b: IntBox) -> int:
    return max(0, b[2]) * max(0, b[3])


def _union(a: IntBox, b: IntBox) -> IntBox:
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
    return (x0, y0, x1 - x0, y1 - y0)


def _overlap(a: IntBox, b: IntBox) -> int:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def contains(outer: IntBox, inner: IntBox) -> bool:
    return (inner[0] >= outer[0] and inner[1] >= outer[1]
            and inner[0] + inner[2] <= outer[0] + outer[2] and inner[1] + inner[3] <= outer[1] + outer[3])


def _display_of(box: IntBox, displays: list[IntBox] | None) -> int:
    """The display a box is mostly on (-1: none, or the displays are not known)."""
    if not displays:
        return -1
    best, index = 0, -1
    for i, d in enumerate(displays):
        a = _overlap(box, d)
        if a > best:
            best, index = a, i
    return index


def plan_grabs(boxes: list[IntBox], displays: list[IntBox] | None = None,
               free: int = MERGE_FREE_PX) -> list[tuple[IntBox, list[int]]]:
    """Which grabs give every box: ``[(grab box, indexes of the boxes it serves)]``.

    Boxes on the same display share a grab when that grab is at most ``free`` px larger than
    their separate grabs together (overlapping or nested boxes always share). Boxes on
    different displays never do: a grab across displays is mostly screen nobody needs."""
    groups: dict[int, list[list[Any]]] = {}
    for i, b in enumerate(boxes):
        groups.setdefault(_display_of(b, displays), []).append([b, [i]])
    out: list[tuple[IntBox, list[int]]] = []
    for clusters in groups.values():
        while len(clusters) > 1:
            best = None
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    u = _union(clusters[i][0], clusters[j][0])
                    extra = _area(u) - _area(clusters[i][0]) - _area(clusters[j][0])
                    if extra <= free and (best is None or extra < best[0]):
                        best = (extra, i, j, u)
            if best is None:
                break
            _, i, j, u = best
            clusters[i] = [u, clusters[i][1] + clusters[j][1]]
            del clusters[j]
        out.extend((c[0], sorted(c[1])) for c in clusters)
    return out


class Shot:
    """One frame's grabs: ``grab(x, y, w, h)`` crops from whichever holds the box (a grab of its
    own only when none does). Every surface of the frame reads the screen through this."""

    def __init__(self, frames: list[tuple[IntBox, Any]], grabber: Any) -> None:
        self.frames = frames
        self._grabber = grabber
        self.extra = 0  # grabs that no shared frame could serve

    def grab(self, x: int, y: int, w: int, h: int) -> Any:
        want = (int(x), int(y), int(w), int(h))
        for box, img in self.frames:
            if img is not None and contains(box, want):
                ox, oy = want[0] - box[0], want[1] - box[1]
                return img.crop((ox, oy, ox + want[2], oy + want[3]))
        self.extra += 1
        return self._grabber.grab(*want)


# --------------------------------------------------------------------------- Windows: lock and cover

_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOREDIRECTIONBITMAP = 0x00200000
_SEE_THROUGH = _WS_EX_TRANSPARENT | _WS_EX_LAYERED | _WS_EX_NOREDIRECTIONBITMAP
_GW_HWNDPREV = 3
_GA_ROOT = 2
_GWL_EXSTYLE = -20
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_WTS_SESSION_INFO_EX = 25
_WTS_CURRENT_SESSION = 0xFFFFFFFF
_WTS_SESSIONSTATE_LOCK = 0


@functools.lru_cache(maxsize=1)
def _api() -> Any:
    """user32, dwmapi and wtsapi32 calls, prototyped once (the worker calls them from its thread)."""
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetWindow.restype = wintypes.HWND
    u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetAncestor.restype = wintypes.HWND
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsWindow.restype = wintypes.BOOL
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsWindowVisible.restype = wintypes.BOOL
    u.IsIconic.argtypes = [wintypes.HWND]
    u.IsIconic.restype = wintypes.BOOL
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype = wintypes.BOOL
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    get_long = u.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else u.GetWindowLongW
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    u.voxling_get_long = get_long
    u.GetWindowRgnBox.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRgnBox.restype = ctypes.c_int
    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    wts = ctypes.WinDLL("wtsapi32")
    wts.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
    ]
    wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    wts.WTSFreeMemory.restype = None
    return u, dwm, wts


class _WtsInfoExLevel1(ctypes.Structure):  # the start of WTSINFOEX_LEVEL1_W: all that is read
    _fields_ = [("SessionId", ctypes.c_ulong), ("SessionState", ctypes.c_int), ("SessionFlags", ctypes.c_long)]


class _WtsInfoEx(ctypes.Structure):
    # WTSINFOEXW: a DWORD level, then the level-1 data (which holds LARGE_INTEGERs, so it starts at 8).
    _fields_ = [("Level", ctypes.c_ulong), ("_pad", ctypes.c_ulong), ("Data", _WtsInfoExLevel1)]


def screen_locked() -> bool:
    """Is this session locked (the lock screen is up)? False when it cannot be told."""
    return _session_locked()


def _session_locked() -> bool:
    if sys.platform != "win32":
        return False
    try:
        _u, _dwm, wts = _api()
        buf = ctypes.c_void_p()
        size = ctypes.c_ulong()
        if not wts.WTSQuerySessionInformationW(None, _WTS_CURRENT_SESSION, _WTS_SESSION_INFO_EX,
                                               ctypes.byref(buf), ctypes.byref(size)):
            return False
        try:
            if not buf.value or size.value < ctypes.sizeof(_WtsInfoEx):
                return False
            info = _WtsInfoEx.from_address(buf.value)
            # SessionFlags is WTS_SESSIONSTATE_LOCK (0), _UNLOCK (1) or _UNKNOWN (-1).
            return info.Level == 1 and info.Data.SessionFlags == _WTS_SESSIONSTATE_LOCK
        finally:
            wts.WTSFreeMemory(buf)
    except Exception:  # noqa: BLE001
        log.debug("could not read the session's lock state", exc_info=True)
        return False


def subtract(rects: list[IntBox], cut: IntBox) -> list[IntBox]:
    """What is left of ``rects`` once ``cut`` is taken out of them (at most four pieces each)."""
    cx0, cy0, cx1, cy1 = cut[0], cut[1], cut[0] + cut[2], cut[1] + cut[3]
    out: list[IntBox] = []
    for x, y, w, h in rects:
        x1, y1 = x + w, y + h
        if cx1 <= x or cx0 >= x1 or cy1 <= y or cy0 >= y1:
            out.append((x, y, w, h))
            continue
        if cy0 > y:  # the band above the cut
            out.append((x, y, w, cy0 - y))
        if cy1 < y1:  # the band below it
            out.append((x, cy1, w, y1 - cy1))
        my0, my1 = max(y, cy0), min(y1, cy1)
        if cx0 > x:  # left of it, between the bands
            out.append((x, my0, cx0 - x, my1 - my0))
        if cx1 < x1:  # right of it
            out.append((cx1, my0, x1 - cx1, my1 - my0))
    return out


def window_covered(hwnd: int, box: IntBox) -> bool:
    """Is ``box`` (physical px) entirely behind other windows above ``hwnd``'s window?

    Only windows that surely hide what is under them count: visible, not minimised, not
    cloaked, plain rectangles (no window region), neither layered nor click-through nor
    drawn by DirectComposition (any of which may be see-through), and not Voxling's own.
    When in doubt the answer is False: the glass keeps capturing.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        from ctypes import wintypes

        u, dwm, _wts = _api()
        top = u.GetAncestor(hwnd, _GA_ROOT) or hwnd
        if not u.IsWindow(top):
            return False
        left = [box]
        me = os.getpid()
        pid = wintypes.DWORD()
        rect = wintypes.RECT()
        cloaked = wintypes.DWORD()
        h = top
        for _ in range(512):
            h = u.GetWindow(h, _GW_HWNDPREV)
            if not h:
                break
            if not u.IsWindowVisible(h) or u.IsIconic(h):
                continue
            if u.voxling_get_long(h, _GWL_EXSTYLE) & _SEE_THROUGH:
                continue
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == me:
                continue
            cloaked.value = 0
            if dwm.DwmGetWindowAttribute(h, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 \
                    and cloaked.value:
                continue
            if u.GetWindowRgnBox(h, ctypes.byref(rect)) != 0:  # has a region: maybe not a rectangle
                continue
            # The visible frame: GetWindowRect also counts the invisible resize borders.
            if dwm.DwmGetWindowAttribute(h, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)) != 0 \
                    and not u.GetWindowRect(h, ctypes.byref(rect)):
                continue
            if rect.right <= rect.left or rect.bottom <= rect.top:
                continue
            left = subtract(left, (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
            if not left:
                return True
            if len(left) > 64:
                return False  # cut to ribbons: not worth working out
        return not left
    except Exception:  # noqa: BLE001
        log.debug("could not tell whether a glass pane is covered", exc_info=True)
        return False


# --------------------------------------------------------------------------- the shared worker


class SharedCapture:
    """The worker every glass surface shares. ``shared()`` is the one in use."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._settled = threading.Condition(self._lock)
        self._backdrops: list[Any] = []  # started glass.Backdrops
        self._tenants: list[Any] = []  # enabled, threaded overlay CaptureHubs
        self._pending: dict[int, tuple] = {}  # id(backdrop) -> (backdrop, generation, job, hwnd)
        self._busy: dict[int, int] = {}  # id(surface) -> frames working for it right now
        self._thread: threading.Thread | None = None
        self._halt = threading.Event()
        self._wake = threading.Event()
        self._ticker: Any = None  # a QTimer on the UI thread, made with the first backdrop
        self._locked = False
        self._lock_read = -1e9
        # Measurements.
        self.frames = 0
        self.grabs = 0
        self.grab_px = 0
        self.skipped_covered = 0
        self.skipped_locked = 0

    # ----- who takes part ---------------------------------------------------------

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    def add(self, backdrop: Any) -> None:
        """A backdrop starts (UI thread); its ``_due`` says when it is next asked."""
        with self._lock:
            if backdrop not in self._backdrops:
                self._backdrops.append(backdrop)
            self._ensure_thread()
            backdrops = list(self._backdrops)
        self._schedule(backdrops, time.monotonic())

    def remove(self, backdrop: Any, wait: float | None = None) -> None:
        """A backdrop stops. With ``wait``, until the worker is done with it (and, when it was the
        last surface, until the worker has ended)."""
        with self._lock:
            if backdrop in self._backdrops:
                self._backdrops.remove(backdrop)
            self._pending.pop(id(backdrop), None)
        self._after_leaving(backdrop, wait)

    def add_tenant(self, hub: Any) -> threading.Thread:
        with self._lock:
            if hub not in self._tenants:
                self._tenants.append(hub)
            self._ensure_thread()
            thread = self._thread
        self._wake.set()
        return thread  # type: ignore[return-value]

    def remove_tenant(self, hub: Any, wait: float | None = 1.0) -> None:
        with self._lock:
            if hub in self._tenants:
                self._tenants.remove(hub)
        self._after_leaving(hub, wait)

    def _after_leaving(self, who: Any, wait: float | None) -> None:
        with self._lock:
            last = not self._backdrops and not self._tenants
            thread = self._thread
            if last and thread is not None:
                self._halt.set()
                self._wake.set()
                self._thread = None
            if wait and threading.current_thread() is not thread:
                end = time.monotonic() + wait
                while self._busy.get(id(who)) and time.monotonic() < end:
                    self._settled.wait(max(0.0, end - time.monotonic()))
        if last and wait and thread is not None and thread is not threading.current_thread():
            thread.join(wait)

    def _ensure_thread(self) -> None:  # under the lock
        if self._thread is not None:
            return
        # Fresh tokens: a worker still finishing a frame keeps its own (set) halt and ends.
        self._halt, self._wake = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._halt, self._wake), name="voxling-glass", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    # ----- backdrops: scheduled on the UI thread ------------------------------------

    def post(self, backdrop: Any, job: tuple) -> None:
        """A backdrop's newest job (UI thread). The worker takes it with its next frame."""
        with self._lock:
            if backdrop not in self._backdrops:
                return
            self._pending[id(backdrop)] = (backdrop, backdrop._gen, job, backdrop._hwnd)
        self._wake.set()

    def poke(self) -> None:
        """Visit the backdrops that are due soon (UI thread)."""
        timer = self._timer()
        if timer is not None:
            timer.start(0)

    def _timer(self) -> Any:
        t = self._ticker
        if t is not None:
            try:
                t.isActive()  # raises once Qt has deleted it (the application went)
                return t
            except RuntimeError:
                self._ticker = None
        from PySide6.QtCore import QCoreApplication, Qt, QTimer

        app = QCoreApplication.instance()
        if app is None:
            return None
        t = QTimer(app)
        t.setSingleShot(True)
        t.setTimerType(Qt.TimerType.PreciseTimer)  # on the shared slots, not 5% either side
        t.timeout.connect(self._tick)
        self._ticker = t
        return t

    def _tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            backdrops = list(self._backdrops)
        if not backdrops:
            return
        if self._locked:  # the worker keeps this fresh; nothing is posted while the lock screen is up
            self._schedule(backdrops, now, LOCK_CHECK_S)
            return
        for b in backdrops:
            if now + GATHER_S >= b._due:
                b._due = next_slot(now, b._pace() / 1000.0)
                try:
                    b._post_job()
                except RuntimeError:  # its widget went without a stop
                    self.remove(b)
        self._schedule(backdrops, now)

    def _schedule(self, backdrops: list[Any], now: float, at_least: float = 0.0) -> None:
        timer = self._timer()
        if timer is None:
            return
        nxt = max(at_least, min(b._due for b in backdrops) - now)
        timer.start(int(max(0.0, min(1.0, nxt)) * 1000))

    # ----- the worker ------------------------------------------------------------------

    def _wait_s(self) -> float | None:
        """How long the worker may sleep: until an overlay region is due; None (until woken) when
        only backdrops take part (they post their jobs)."""
        with self._lock:
            tenants = list(self._tenants)
            lag = TENANT_LAG_S if self._backdrops else 0.0
        dues = [d for d in (t._next_due() for t in tenants) if d is not None]
        if not dues:
            return None
        return max(0.0, min(1.0, min(dues) + lag - time.monotonic()))

    def _screen_locked(self) -> bool:
        now = time.monotonic()
        if now - self._lock_read >= LOCK_CHECK_S:
            self._lock_read = now
            was, self._locked = self._locked, bool(screen_locked())
            if was and not self._locked:
                with self._lock:
                    for b in self._backdrops:
                        b._due = 0.0  # look again at once
        return self._locked

    def _run(self, halt: threading.Event, wake: threading.Event) -> None:
        # The overlay's grabber, not mss: mss copies with CAPTUREBLT, which makes
        # Windows hide and re-show the mouse pointer around every copy, so the
        # pointer would flicker while a glass window is open.
        try:
            from .overlay_win32 import ScreenGrabber

            grabber = ScreenGrabber()
        except Exception:  # noqa: BLE001
            log.warning("no screen grabber: glass is frosted", exc_info=True)
            with self._lock:
                for b in self._backdrops:
                    b.enabled = False
                if self._thread is threading.current_thread():
                    self._thread = None  # a later start tries again
            return
        from .glass import _Displays

        displays = _Displays()
        last = -1e9
        try:
            while not halt.is_set():
                # Locked: nothing posts or is due, so look at the lock again on a clock of its own.
                wake.wait(LOCK_CHECK_S if self._locked else self._wait_s())
                wake.clear()
                if halt.is_set():
                    break
                gap = MIN_GAP_S - (time.monotonic() - last)
                if gap > 0 and halt.wait(gap):
                    break
                if self._screen_locked():
                    with self._lock:
                        dropped = len(self._pending)
                        self._pending.clear()
                    self.skipped_locked += dropped
                    continue
                last = time.monotonic()
                with self._lock:
                    jobs = list(self._pending.values())
                    self._pending.clear()
                    tenants = list(self._tenants)
                regions = [(hub, r) for hub in tenants for r in hub._take_due(last + GATHER_S)]
                if jobs or regions:
                    self._frame(grabber, displays, jobs, regions, halt)
        except Exception:  # noqa: BLE001
            if not halt.is_set():
                log.warning("the glass capture stopped", exc_info=True)
        finally:
            try:
                grabber.close()
            except Exception:  # noqa: BLE001
                pass

    def _covered(self, b: Any, hwnd: int, box: IntBox) -> bool:
        now = time.monotonic()
        if now - b._cover_read >= COVER_CHECK_S:
            b._cover_read = now
            b._covered = bool(window_covered(hwnd, box))
        return b._covered

    def _frame(self, grabber: Any, displays: Any, jobs: list[tuple], regions: list[tuple], halt: threading.Event) -> None:
        from .glass import backdrop_grab_box

        wants: list[tuple[IntBox, str, tuple]] = []
        for b, gen, job, hwnd in jobs:
            if gen != b._gen:
                continue  # stopped (and maybe started again) since it posted this
            if hwnd and self._covered(b, hwnd, job[:4]):
                self.skipped_covered += 1
                continue
            wants.append((backdrop_grab_box(job), "pane", (b, gen, job)))
        for hub, r in regions:
            box = hub._grab_box(r)
            if box is not None:
                wants.append((box, "region", (hub, r)))
        if not wants:
            return
        self.frames += 1
        frames: list[tuple[IntBox, Any]] = []
        for box, _members in plan_grabs([w[0] for w in wants], displays.boxes()):
            try:
                img = grabber.grab(*box)
            except Exception:  # noqa: BLE001 - a display change mid-grab: try again next frame
                log.debug("glass grab failed", exc_info=True)
                img = None
            self.grabs += 1
            self.grab_px += _area(box)
            frames.append((box, img))
        shot = Shot(frames, grabber)
        for _box, kind, payload in wants:
            if halt.is_set():
                break
            who = payload[0]
            with self._lock:
                self._busy[id(who)] = self._busy.get(id(who), 0) + 1
            try:
                if kind == "pane":
                    self._pane(shot, displays, *payload)
                else:
                    hub, r = payload
                    t0 = time.thread_time()
                    changed = hub._visit(shot, r)
                    hub.busy_s += time.thread_time() - t0
                    if changed:
                        hub.changed.emit(r.name)
            except Exception:  # noqa: BLE001
                log.warning("a glass surface stopped", exc_info=True)
                if kind == "pane":
                    who.enabled = False
                    with self._lock:
                        if who in self._backdrops:
                            self._backdrops.remove(who)
            finally:
                with self._lock:
                    n = self._busy.get(id(who), 1) - 1
                    if n > 0:
                        self._busy[id(who)] = n
                    else:
                        self._busy.pop(id(who), None)
                    self._settled.notify_all()
        self.grabs += shot.extra

    def _pane(self, shot: Shot, displays: Any, b: Any, gen: int, job: tuple) -> None:
        from PIL import Image

        from .glass import ambient_behind, render_glass

        x, y, pw, ph, lw, lh, dpr = job[:7]
        try:
            if len(job) > 7:
                behind = ambient_behind(shot.grab, (x, y, pw, ph), job[7], displays.boxes(), job[8])
            else:
                behind = shot.grab(x, y, pw, ph)
        except Exception:  # noqa: BLE001 - a display change mid-grab; try again next time
            return
        if behind is None:  # nothing around it is on a display: nothing new, and asked less often
            if not b._still:
                b._steady_since = time.monotonic()
            b._still += 1
            return
        if behind.mode != "RGB":
            behind = behind.convert("RGB")
        sig = behind.resize((24, 24), Image.Resampling.BOX).tobytes() + bytes(str((lw, lh, b.dark, b.level)), "ascii")
        if sig == b._last_sig:
            if not b._still:
                b._steady_since = time.monotonic()
            b._still += 1
            return
        b._last_sig = sig
        b._still = 0
        img = render_glass(behind, lw, lh, b.radius, level=b.level, dark=b.dark, dpr=dpr, accent=b.accent)
        if gen != b._gen:
            return  # stopped while rendering: the widget may be going
        with b._lock:
            b._image = img
        b.changed.emit()


_shared: SharedCapture | None = None
_shared_lock = threading.Lock()


def shared() -> SharedCapture:
    """The worker in use (made on first use)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = SharedCapture()
        return _shared
