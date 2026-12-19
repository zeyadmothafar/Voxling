"""What is behind each glass element of the overlay, kept fresh by one worker.

The overlay windows cover whole displays, so one backdrop per window would
capture the whole screen many times a second. Instead each glass element
(the orb, a caption, the label, the say card, the pill) registers a small
*region*: its own rectangle in physical px plus a margin, and how often it
may be refreshed. The glass worker every Voxling surface shares (``glass_hub``)
visits the regions that are due, in the same frames as the glass panes (a
region near a pane is cropped from the pane's grab), and only when what it
sees has changed does the hub build a new ``Material`` and report it
(``changed(name)``, delivered on the UI thread). A region whose picture has
not changed for a second is visited once a second, whatever its own
rate; a move or a change behind it brings its rate back. Nothing is captured
while the session is locked.

When the windows are hidden from capture (``WDA_EXCLUDEFROMCAPTURE``: "Let
screenshots show Voxling" is off) a capture shows what is behind them. When they
are not (the default, so the user's screenshots show the orb), the hub is
``ambient``: it captures only a ring of screen around each region and fills the
region in from it (``glass.ambient_behind``), never the screen under the orb.
When glass is switched off, or the windows are not real ones, the hub is
disabled: regions are still tracked (so the overlay's bookkeeping is the same)
but nothing is captured and every element paints frosted glass.

For review stills and tests a ``source(box) -> PIL.Image`` can stand in for
the screen, and ``pump()`` does the work on the calling thread.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, Signal

from .overlay_geometry import Box
from .overlay_glass import Material, make_material, signature

log = logging.getLogger("voxling.overlay")

IntBox = tuple[int, int, int, int]
Source = Callable[[IntBox], object]  # (x, y, w, h) physical px -> PIL image or None

KEEP_AREA_RATIO = 2.6  # a region this much larger than needed is shrunk to fit again
AMBIENT_GAP = 16.0  # DIPs between a region and the ring sampled around it (the element's shadow and glow)


@dataclass
class Region:
    name: str
    box: IntBox  # physical px
    dpr: float
    interval_ms: float
    level: str
    due: float = 0.0  # monotonic seconds
    sig: bytes = b""
    version: int = 0
    steady_since: float = 0.0  # since when what it shows has not changed (0: it just did)


def region_box(need: Box, margin_px: float) -> IntBox:
    x0 = int(need[0] - margin_px)
    y0 = int(need[1] - margin_px)
    x1 = int(need[0] + need[2] + margin_px + 0.999)
    y1 = int(need[1] + need[3] + margin_px + 0.999)
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _inside(inner: Box, outer: IntBox, slack: float = 1.0) -> bool:
    return (
        inner[0] >= outer[0] + slack and inner[1] >= outer[1] + slack
        and inner[0] + inner[2] <= outer[0] + outer[2] - slack and inner[1] + inner[3] <= outer[1] + outer[3] - slack
    )


class CaptureHub(QObject):
    """Regions of the screen under glass elements, and their materials."""

    changed = Signal(str)  # a region's material is new

    def __init__(self, parent: QObject | None = None, *, source: Source | None = None, threaded: bool = True) -> None:
        super().__init__(parent)
        self._source = source
        self._threaded = threaded and source is None
        self._regions: dict[str, Region] = {}
        self._materials: dict[str, Material] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._halt = threading.Event()  # this run's own stop token (a new run gets a new one)
        self._thread: threading.Thread | None = None  # the shared glass worker, while this hub takes part
        self._enabled = False
        self.ambient = False  # sample around each region, never under it (the windows are in screenshots)
        self._displays = None
        self._clock = time.monotonic
        # Measurements (read them for the review numbers).
        self.grabs = 0
        self.renders = 0
        self.busy_s = 0.0  # thread CPU time spent capturing and rendering
        self.compare_s = 0.0  # time spent deciding nothing changed
        self.render_s = 0.0  # time spent making new glass

    # ----- switches -----------------------------------------------------------

    def _poke(self) -> None:
        self._wake.set()
        if self._thread is not None:
            from . import glass_hub

            glass_hub.shared().wake()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_ambient(self, on: bool) -> None:
        """Sample around each region (True) or under it (False). Every region is captured again."""
        on = bool(on)
        if on == self.ambient:
            return
        self.ambient = on
        with self._lock:
            for r in self._regions.values():
                r.due = 0.0
                r.sig = b""
        self._poke()

    def set_enabled(self, on: bool) -> None:
        """Capture (True) or paint everything frosted (False)."""
        on = bool(on)
        if on == self._enabled:
            return
        self._enabled = on
        if on:
            if self._threaded:
                self._start_thread()
            with self._lock:
                for r in self._regions.values():
                    r.due = 0.0
                    r.sig = b""
            self._poke()
        else:
            self._stop_thread()
            with self._lock:
                names = list(self._materials)
                self._materials.clear()
            for name in names:
                self.changed.emit(name)

    def close(self) -> None:
        self._stop_thread()
        with self._lock:
            self._regions.clear()
            self._materials.clear()

    # ----- regions ------------------------------------------------------------

    @property
    def regions(self) -> dict[str, Region]:
        with self._lock:
            return dict(self._regions)

    def material(self, name: str) -> Material | None:
        with self._lock:
            return self._materials.get(name)

    def set_region(self, name: str, need: Box, dpr: float, interval_ms: float, level: str, margin: float = 16.0) -> None:
        """``need`` is the element's box in physical px; ``margin`` is in DIPs."""
        with self._lock:
            r = self._regions.get(name)
            if r is not None and r.dpr == dpr and r.level == level and _inside(need, r.box):
                want = region_box(need, margin * dpr)
                if r.box[2] * r.box[3] <= KEEP_AREA_RATIO * want[2] * want[3]:
                    if r.interval_ms != interval_ms:
                        # Faster now: be due no later than the new interval allows.
                        r.due = min(r.due, self._clock() + interval_ms / 1000.0)
                        r.interval_ms = interval_ms
                        r.steady_since = 0.0
                        self._poke()
                    return
            box = region_box(need, margin * dpr)
            if r is None:
                self._regions[name] = Region(name, box, dpr, interval_ms, level)
            else:
                # Moved or resized: new glass is needed, but no sooner than the
                # region's rate allows (a flying orb moves its region every frame).
                r.box, r.dpr, r.level, r.sig, r.steady_since = box, dpr, level, b"", 0.0
                if interval_ms < r.interval_ms:
                    r.due = min(r.due, self._clock() + interval_ms / 1000.0)
                r.interval_ms = interval_ms
        self._poke()

    def remove(self, name: str) -> None:
        with self._lock:
            self._regions.pop(name, None)
            had = self._materials.pop(name, None) is not None
        if had:
            self.changed.emit(name)

    # ----- the work -------------------------------------------------------------

    def _grab(self, grabber: object, box: IntBox, dpr: float = 1.0) -> object:
        if self._source is not None and not self.ambient:
            return self._source(box)
        if self._source is not None:
            grab = lambda x, y, w, h: self._source((x, y, w, h))  # noqa: E731
        else:
            grab = grabber.grab  # type: ignore[attr-defined]
        if not self.ambient:
            return grab(*box)
        from .glass import _Displays, ambient_behind

        if self._displays is None:
            self._displays = _Displays()
        avoid, ring = self._ambient_args(box, dpr)
        bounds = self._displays.boxes() if self._source is None else None
        return ambient_behind(grab, box, avoid, bounds, ring)

    def _ambient_args(self, box: IntBox, dpr: float) -> tuple[IntBox, int]:
        from .glass import AMBIENT_RING

        gap = round(AMBIENT_GAP * dpr)
        avoid = (box[0] - gap, box[1] - gap, box[2] + 2 * gap, box[3] + 2 * gap)
        return avoid, max(4, round(AMBIENT_RING * dpr))

    def _grab_box(self, r: Region) -> IntBox | None:
        """The screen a visit to ``r`` reads (the shared worker grabs it with its neighbours)."""
        if not self.ambient:
            return r.box
        from .glass import ambient_grab_box

        if r.box[2] < 2 or r.box[3] < 2:
            return None
        avoid, ring = self._ambient_args(r.box, r.dpr)
        return ambient_grab_box(r.box, avoid, ring)

    def _interval_s(self, r: Region, now: float) -> float:
        """How far apart ``r`` is visited: its own rate, or the idle rate once it has been still a second."""
        from .glass_hub import IDLE_AFTER_S, IDLE_MS

        iv = r.interval_ms / 1000.0
        if r.steady_since and now - r.steady_since >= IDLE_AFTER_S:
            iv = max(iv, IDLE_MS / 1000.0)
        return iv

    def _take_due(self, until: float) -> list[Region]:
        """The regions due by ``until`` (copies), each made due again a visit later (worker)."""
        from .glass_hub import next_slot

        now = self._clock()
        with self._lock:
            if not self._enabled or self._halt.is_set():
                return []
            due = []
            for r in self._regions.values():
                if until >= r.due:
                    due.append(Region(**vars(r)))
                    r.due = next_slot(now, self._interval_s(r, now))
            return due

    def _next_due(self) -> float | None:
        with self._lock:
            if not self._enabled:
                return None
            return min((r.due for r in self._regions.values()), default=None)

    def _visit(self, grabber: object, r: Region) -> bool:
        """Capture one region; True when its material changed."""
        try:
            behind = self._grab(grabber, r.box, r.dpr)
        except Exception:  # noqa: BLE001 - a display change mid-grab: try again next time
            log.debug("capture failed", exc_info=True)
            return False
        self.grabs += 1
        if behind is None:  # nothing around it is on a display: nothing new
            with self._lock:
                live = self._regions.get(r.name)
                if live is not None and live.box == r.box and not live.steady_since:
                    live.steady_since = self._clock()
            return False
        t0 = time.perf_counter()
        sig = signature(behind) + bytes(repr((r.box, r.dpr, r.level)), "ascii")  # type: ignore[arg-type]
        if sig == r.sig:
            self.compare_s += time.perf_counter() - t0
            with self._lock:
                live = self._regions.get(r.name)
                if live is not None and live.box == r.box and not live.steady_since:
                    live.steady_since = self._clock()
            return False
        mat = make_material(behind, r.box, r.dpr, r.level, r.version + 1)  # type: ignore[arg-type]
        self.render_s += time.perf_counter() - t0
        self.renders += 1
        with self._lock:
            live = self._regions.get(r.name)
            if live is None or live.box != r.box:
                return False  # moved or gone while we worked
            live.sig = sig
            live.version = mat.version
            live.steady_since = 0.0
            self._materials[r.name] = mat
        return True

    def pump(self, force: bool = True) -> list[str]:
        """Do the work now, on this thread (review stills, tests). Returns the names that changed."""
        if not self._enabled:
            return []
        now = self._clock()
        with self._lock:
            due = [Region(**vars(r)) for r in self._regions.values() if force or now >= r.due]
        changed = []
        for r in due:
            if self._visit(None, r):
                changed.append(r.name)
        with self._lock:
            for r in due:
                live = self._regions.get(r.name)
                if live is not None:
                    live.due = now + live.interval_ms / 1000.0
        for name in changed:
            self.changed.emit(name)
        return changed

    def _start_thread(self) -> None:
        if self._thread is not None:
            return
        from . import glass_hub

        # A fresh token: a visit still under way for the last run sees its own (set) one.
        self._halt = threading.Event()
        self._thread = glass_hub.shared().add_tenant(self)

    def _stop_thread(self) -> None:
        self._halt.set()
        self._wake.set()
        if self._thread is None:
            return
        self._thread = None
        from . import glass_hub

        glass_hub.shared().remove_tenant(self, wait=1.0)
