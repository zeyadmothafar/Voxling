"""Pure geometry and motion maths for the overlay. No Qt, no Win32.

Coordinate spaces
-----------------
physical  Windows virtual-screen pixels: what the Bridge speaks. May be
          negative. The whole overlay keeps its state in this space.
local     One display's device-independent pixels, origin at that display's
          top-left: what a per-display overlay window paints in.

``local = (physical - monitor_origin) / devicePixelRatio`` and nothing else:
Qt's own virtual layout of mixed-DPI screens is never used for placement.
"""
from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, NamedTuple, Sequence

Point = tuple[float, float]
Box = tuple[float, float, float, float]  # x, y, w, h


# --------------------------------------------------------------------------- monitors


@dataclass(frozen=True)
class Monitor:
    """One display: its physical rectangle and the ratio its window paints at."""

    name: str
    x: int  # physical px
    y: int
    w: int
    h: int
    dpr: float = 1.0
    work: Box | None = None  # work area (no taskbar) in local DIPs
    qt_x: int = 0  # the display's top-left in Qt's global coordinate space
    qt_y: int = 0
    primary: bool = False
    key: int = 0  # index of the QScreen this was built from

    @property
    def lw(self) -> float:
        return self.w / self.dpr

    @property
    def lh(self) -> float:
        return self.h / self.dpr

    @property
    def rect(self) -> Box:
        return (float(self.x), float(self.y), float(self.w), float(self.h))

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def distance2(self, px: float, py: float) -> float:
        """Squared distance from a physical point to this display (0 inside)."""
        dx = max(self.x - px, 0.0, px - (self.x + self.w - 1))
        dy = max(self.y - py, 0.0, py - (self.y + self.h - 1))
        return dx * dx + dy * dy

    def to_local(self, px: float, py: float) -> Point:
        return ((px - self.x) / self.dpr, (py - self.y) / self.dpr)

    def to_physical(self, lx: float, ly: float) -> Point:
        return (self.x + lx * self.dpr, self.y + ly * self.dpr)

    def box_to_local(self, box: Box) -> Box:
        x, y = self.to_local(box[0], box[1])
        return (x, y, box[2] / self.dpr, box[3] / self.dpr)

    def box_to_physical(self, box: Box) -> Box:
        x, y = self.to_physical(box[0], box[1])
        return (x, y, box[2] * self.dpr, box[3] * self.dpr)

    def bounds(self) -> Box:
        """The whole display in local DIPs."""
        return (0.0, 0.0, self.lw, self.lh)

    def work_bounds(self) -> Box:
        """The work area in local DIPs (the whole display when unknown)."""
        return self.work if self.work is not None else self.bounds()


class QtScreenInfo(NamedTuple):
    """What we read from one QScreen."""

    name: str
    x: int  # QScreen.geometry(): Qt keeps the native top-left, sizes are DIPs
    y: int
    w: int
    h: int
    dpr: float
    avail: Box | None = None  # QScreen.availableGeometry(), same space
    primary: bool = False
    handle: int = 0  # HMONITOR when Qt exposes it


def build_monitors(win32: Sequence, qt: Sequence[QtScreenInfo]) -> list[Monitor]:
    """Pair every QScreen with the physical rectangle Windows reports for it.

    ``win32`` holds ``overlay_win32.MonitorRect``-shaped tuples. A screen is
    matched by HMONITOR, then by device name (``\\\\.\\DISPLAYn``), then by
    physical origin and size. A screen with no match (offscreen platform,
    another OS) falls back to Qt's own numbers: Qt 6 keeps each screen's
    native top-left and divides only the size by the ratio.
    """
    left = list(win32)
    out: list[Monitor] = []
    for index, s in enumerate(qt):
        dpr = float(s.dpr) if s.dpr and s.dpr > 0 else 1.0
        guess = (s.x, s.y, int(round(s.w * dpr)), int(round(s.h * dpr)))
        match = None
        if s.handle:
            match = next((m for m in left if m.handle and m.handle == s.handle), None)
        if match is None and s.name:
            match = next((m for m in left if m.name and m.name.lower() == s.name.lower()), None)
        if match is None:
            match = next(
                (
                    m
                    for m in left
                    if (m.left, m.top) == (guess[0], guess[1])
                    and abs((m.right - m.left) - guess[2]) <= 2
                    and abs((m.bottom - m.top) - guess[3]) <= 2
                ),
                None,
            )
        if match is not None:
            left.remove(match)
            px, py = match.left, match.top
            pw, ph = match.right - match.left, match.bottom - match.top
            work: Box | None = (
                (match.work_left - px) / dpr,
                (match.work_top - py) / dpr,
                (match.work_right - match.work_left) / dpr,
                (match.work_bottom - match.work_top) / dpr,
            )
            primary = bool(match.primary)
            name = match.name or s.name
        else:
            px, py, pw, ph = guess
            work = None
            if s.avail is not None:
                ax, ay, aw, ah = s.avail
                work = (float(ax - s.x), float(ay - s.y), float(aw), float(ah))
            primary = bool(s.primary)
            name = s.name
        if pw <= 0 or ph <= 0:
            continue
        out.append(
            Monitor(name=name, x=px, y=py, w=pw, h=ph, dpr=dpr, work=work, qt_x=s.x, qt_y=s.y, primary=primary, key=index)
        )
    return out


class ScreenMap:
    """Maps physical points to displays."""

    def __init__(self, monitors: Iterable[Monitor] = ()):
        self.monitors: tuple[Monitor, ...] = tuple(monitors)

    def __bool__(self) -> bool:
        return bool(self.monitors)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ScreenMap) and self.monitors == other.monitors

    @property
    def primary(self) -> Monitor | None:
        if not self.monitors:
            return None
        return next((m for m in self.monitors if m.primary), self.monitors[0])

    def monitor_at(self, px: float, py: float) -> Monitor | None:
        """The display holding a physical point, or the nearest one."""
        best, best_d = None, math.inf
        for m in self.monitors:
            if m.contains(px, py):
                return m
            d = m.distance2(px, py)
            if d < best_d:
                best, best_d = m, d
        return best

    def locate(self, px: float, py: float) -> tuple[Monitor, float, float] | None:
        """Physical point -> (display, local x, local y)."""
        m = self.monitor_at(px, py)
        if m is None:
            return None
        lx, ly = m.to_local(px, py)
        return m, lx, ly

    def intersecting(self, box: Box, pad: float = 0.0) -> list[Monitor]:
        """Displays a physical box (grown by ``pad`` DIPs on each) touches."""
        x, y, w, h = box
        out = []
        for m in self.monitors:
            p = pad * m.dpr
            if x - p < m.x + m.w and x + w + p > m.x and y - p < m.y + m.h and y + h + p > m.y:
                out.append(m)
        return out


# --------------------------------------------------------------------------- easing


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def ease_out_cubic(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return 1.0 - (1.0 - t) ** 3


def ease_in_out_cubic(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def cubic_bezier(x1: float, y1: float, x2: float, y2: float) -> Callable[[float], float]:
    """A CSS-style timing function. Monotonic for 0 <= x1, x2 <= 1."""

    def _coord(a1: float, a2: float, s: float) -> float:
        return ((1.0 - 3.0 * a2 + 3.0 * a1) * s + (3.0 * a2 - 6.0 * a1)) * s * s + 3.0 * a1 * s

    def ease(t: float) -> float:
        if t <= 0.0:
            return 0.0
        if t >= 1.0:
            return 1.0
        lo, hi = 0.0, 1.0
        s = t
        for _ in range(24):  # bisection: always converges, 24 steps is plenty
            x = _coord(x1, x2, s)
            if abs(x - t) < 1e-6:
                break
            if x < t:
                lo = s
            else:
                hi = s
            s = (lo + hi) / 2.0
        return clamp(_coord(y1, y2, s), 0.0, 1.0)

    return ease


# A short push off, then a long glide in: quick and eased, never bouncy.
ease_flight = cubic_bezier(0.4, 0.0, 0.12, 1.0)
ease_ui = cubic_bezier(0.2, 0.0, 0.0, 1.0)


# Voxling's one curve (theme.EASE_OUT), repeated here so this module needs no Qt.
EASE_OUT = (0.16, 1.0, 0.3, 1.0)
ease_out = cubic_bezier(*EASE_OUT)


class Tween:
    """A value gliding to a target over a duration (ms), on Voxling's one curve."""

    __slots__ = ("a", "b", "t0", "dur", "ease")

    def __init__(self, value: float = 0.0, ease: Callable[[float], float] | None = None):
        self.a = self.b = float(value)
        self.t0 = 0.0
        self.dur = 0.0
        self.ease = ease or ease_out

    @property
    def target(self) -> float:
        return self.b

    def to(self, target: float, now: float, dur: float) -> None:
        self.a = self.value(now)
        self.b = float(target)
        self.t0 = now
        self.dur = max(0.0, dur)

    def set(self, value: float) -> None:
        self.a = self.b = float(value)
        self.dur = 0.0

    def value(self, now: float) -> float:
        if self.dur <= 0.0 or now >= self.t0 + self.dur:
            return self.b
        return lerp(self.a, self.b, self.ease((now - self.t0) / self.dur))

    def active(self, now: float) -> bool:
        return self.dur > 0.0 and now < self.t0 + self.dur and self.a != self.b


# --------------------------------------------------------------------------- flight

FLIGHT_REFERENCE_PX = 600.0  # a flight this long takes exactly the base duration
FLIGHT_BOW = 0.16  # how far the path bows, as a share of its length
FLIGHT_BOW_MAX_PX = 120.0


def flight_duration(distance_px: float, base_ms: float) -> float:
    """Longer hops take a little longer, within 0.5x .. 1.6x of the base."""
    if distance_px < 2.0:
        return 0.0
    return clamp(base_ms * (0.6 + 0.4 * distance_px / FLIGHT_REFERENCE_PX), base_ms * 0.5, base_ms * 1.6)


def flight_control(p0: Point, p1: Point, keep_inside: Box | None = None) -> Point:
    """The control point of the quadratic curve from p0 to p1.

    The path bows gently upward (to the right for vertical hops); if that
    would carry the control point outside ``keep_inside`` it bows the other way.
    """
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    mx, my = (p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0
    if dist < 1e-6:
        return (mx, my)
    nx, ny = -dy / dist, dx / dist  # unit normal
    if ny > 1e-9 or (abs(ny) <= 1e-9 and nx < 0):
        nx, ny = -nx, -ny  # prefer up, then right
    bow = min(dist * FLIGHT_BOW, FLIGHT_BOW_MAX_PX)
    cx, cy = mx + nx * bow, my + ny * bow
    if keep_inside is not None:
        x, y, w, h = keep_inside
        if not (x <= cx <= x + w and y <= cy <= y + h):
            ox, oy = mx - nx * bow, my - ny * bow
            if x <= ox <= x + w and y <= oy <= y + h:
                cx, cy = ox, oy
    return (cx, cy)


@dataclass
class Flight:
    """One eased hop along a quadratic curve, in physical px and ms."""

    x0: float
    y0: float
    x1: float
    y1: float
    cx: float
    cy: float
    t0: float
    dur: float

    @classmethod
    def plan(cls, p0: Point, p1: Point, now: float, base_ms: float, keep_inside: Box | None = None) -> "Flight":
        c = flight_control(p0, p1, keep_inside)
        dur = flight_duration(math.hypot(p1[0] - p0[0], p1[1] - p0[1]), base_ms)
        return cls(p0[0], p0[1], p1[0], p1[1], c[0], c[1], now, dur)

    def progress(self, now: float) -> float:
        if self.dur <= 0.0:
            return 1.0
        return clamp((now - self.t0) / self.dur, 0.0, 1.0)

    def point(self, u: float) -> Point:
        """The curve at parameter u (0..1), before easing."""
        v = 1.0 - u
        return (
            v * v * self.x0 + 2.0 * v * u * self.cx + u * u * self.x1,
            v * v * self.y0 + 2.0 * v * u * self.cy + u * u * self.y1,
        )

    def pos(self, now: float) -> Point:
        t = self.progress(now)
        if t >= 1.0:
            return (self.x1, self.y1)  # land exactly on the pixel
        return self.point(ease_flight(t))

    def done(self, now: float) -> bool:
        return self.progress(now) >= 1.0

    def retarget(self, x1: float, y1: float) -> None:
        """Move the landing point (used when homing in on a moving pointer)."""
        self.cx += (x1 - self.x1) / 2.0
        self.cy += (y1 - self.y1) / 2.0
        self.x1, self.y1 = x1, y1


# --------------------------------------------------------------------------- placement


def box_inside(box: Box, bounds: Box, eps: float = 1e-6) -> bool:
    return (
        box[0] >= bounds[0] - eps
        and box[1] >= bounds[1] - eps
        and box[0] + box[2] <= bounds[0] + bounds[2] + eps
        and box[1] + box[3] <= bounds[1] + bounds[3] + eps
    )


def boxes_overlap(a: Box, b: Box) -> bool:
    return a[0] < b[0] + b[2] and a[0] + a[2] > b[0] and a[1] < b[1] + b[3] and a[1] + a[3] > b[1]


def box_contains(box: Box, x: float, y: float, pad: float = 0.0) -> bool:
    return box[0] - pad <= x <= box[0] + box[2] + pad and box[1] - pad <= y <= box[1] + box[3] + pad


def inset(box: Box, d: float) -> Box:
    w, h = max(0.0, box[2] - 2 * d), max(0.0, box[3] - 2 * d)
    return (box[0] + d, box[1] + d, w, h)


def clamp_box(box: Box, bounds: Box) -> Box:
    """Slide a box inside bounds (pinned to the top-left when it cannot fit)."""
    x = clamp(box[0], bounds[0], max(bounds[0], bounds[0] + bounds[2] - box[2]))
    y = clamp(box[1], bounds[1], max(bounds[1], bounds[1] + bounds[3] - box[3]))
    return (x, y, box[2], box[3])


def place_box(
    anchor: Point,
    size: tuple[float, float],
    bounds: Box,
    *,
    gap: float,
    order: Sequence[str] = ("e", "w", "s", "n"),
    along: float = 0.5,
    avoid: Sequence[Box] = (),
    margin: float = 8.0,
) -> tuple[Box, str]:
    """Put a box beside an anchor point, inside bounds.

    ``order`` lists the sides to try: e(ast), w(est), s(outh), n(orth).
    ``gap`` is the clear distance kept from the anchor on that side. ``along``
    (0..1) is the share of the box that lies before the anchor on the other
    axis: 0.5 centres it. A candidate may slide along its side to stay inside
    the bounds, but never towards the anchor. The first side that fits and
    overlaps nothing in ``avoid`` wins; when none fits the box is clamped
    inside the bounds, so the result is always inside when it can be.
    Returns (box, side); side is "" for the clamped fallback.
    """
    ax, ay = anchor
    w, h = size
    area = inset(bounds, margin)
    first: Box | None = None
    for side in order:
        if side == "e":
            box = (ax + gap, ay - h * along, w, h)
        elif side == "w":
            box = (ax - gap - w, ay - h * along, w, h)
        elif side == "s":
            box = (ax - w * along, ay + gap, w, h)
        elif side == "n":
            box = (ax - w * along, ay - gap - h, w, h)
        else:
            continue
        if side in ("e", "w"):
            y = clamp(box[1], area[1], max(area[1], area[1] + area[3] - h))
            box = (box[0], y, w, h)
        else:
            x = clamp(box[0], area[0], max(area[0], area[0] + area[2] - w))
            box = (x, box[1], w, h)
        if first is None:
            first = box
        for a in avoid:  # something is in the way: step past it, away from the anchor
            if boxes_overlap(box, a):
                if side == "e":
                    box = (a[0] + a[2], box[1], w, h)
                elif side == "w":
                    box = (a[0] - w, box[1], w, h)
                elif side == "s":
                    box = (box[0], a[1] + a[3], w, h)
                else:
                    box = (box[0], a[1] - h, w, h)
        if box_inside(box, area) and not any(boxes_overlap(box, a) for a in avoid):
            return box, side
    fallback = first if first is not None else (ax + gap, ay + gap, w, h)
    return clamp_box(fallback, area), ""


def place_pill(
    target: Point | None,
    size: tuple[float, float],
    bounds: Box,
    *,
    gap: float = 30.0,
    clear: float = 14.0,
    margin: float = 12.0,
    bottom_offset: float = 44.0,
) -> Box:
    """Where the confirmation pill goes, in the display's local DIPs.

    With a target it sits just below it (else above, right, left) and never
    covers it: the target keeps at least ``clear`` DIPs of free space whenever
    the display has room for that. Without a target it sits bottom-centre.
    """
    w, h = size
    area = inset(bounds, margin)
    if target is None:
        box = (bounds[0] + (bounds[2] - w) / 2.0, bounds[1] + bounds[3] - h - bottom_offset, w, h)
        return clamp_box(box, area)
    tx, ty = target
    # A target outside the display (or on its very edge) is treated as on the edge.
    tx = clamp(tx, bounds[0], bounds[0] + bounds[2])
    ty = clamp(ty, bounds[1], bounds[1] + bounds[3])
    for g in (gap, clear):
        box, side = place_box((tx, ty), size, bounds, gap=g, order=("s", "n", "e", "w"), margin=margin)
        if side and not box_contains(box, tx, ty, clear - 0.01):
            return box
    # No side has room for the full clearance: take the clamped candidate that
    # leaves the target the most room, as long as it does not cover it.
    best: Box | None = None
    best_d = -1.0
    for cand in (
        (tx - w / 2.0, ty + clear, w, h),
        (tx - w / 2.0, ty - clear - h, w, h),
        (tx + clear, ty - h / 2.0, w, h),
        (tx - clear - w, ty - h / 2.0, w, h),
    ):
        box = clamp_box(cand, area)
        dx = max(box[0] - tx, 0.0, tx - (box[0] + box[2]))
        dy = max(box[1] - ty, 0.0, ty - (box[1] + box[3]))
        d = math.hypot(dx, dy)
        if d > best_d:
            best, best_d = box, d
    assert best is not None
    return best


HOME_GAP = 28.0  # from the bottom of the work area to the bottom of the full-size orb (DIPs)


def home_point(m: Monitor, diameter: float = 56.0, gap: float = HOME_GAP) -> Point:
    """Where the orb rests on a display: bottom centre of the work area, just
    above the taskbar wherever the taskbar is (physical px)."""
    x, y, w, h = m.work_bounds()
    if w <= diameter or h <= diameter + gap:  # a tiny or odd work area: use the display
        x, y, w, h = m.bounds()
    lx = x + w / 2.0
    ly = max(y + diameter / 2.0, y + h - gap - diameter / 2.0)
    return m.to_physical(lx, ly)


def box_union(a: Box, b: Box) -> Box:
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
    return (x0, y0, x1 - x0, y1 - y0)


def grow(box: Box, d: float) -> Box:
    return (box[0] - d, box[1] - d, box[2] + 2 * d, box[3] + 2 * d)


FOLLOW_DX = 20.0  # where the companion sits relative to the pointer's hot spot (DIPs)
FOLLOW_DY = 24.0
FOLLOW_EDGE = 26.0  # room the companion needs beyond its centre


def follow_anchor(pointer: Point, screens: ScreenMap) -> Point:
    """Where the companion rests while it follows the pointer (physical px).

    Below-right of the hot spot, so it never hides what the user points at;
    it swaps sides near the display's right or bottom edge.
    """
    m = screens.monitor_at(pointer[0], pointer[1])
    if m is None:
        return pointer
    lx, ly = m.to_local(pointer[0], pointer[1])
    dx = FOLLOW_DX if lx + FOLLOW_DX + FOLLOW_EDGE <= m.lw else -FOLLOW_DX
    dy = FOLLOW_DY if ly + FOLLOW_DY + FOLLOW_EDGE <= m.lh else -FOLLOW_DY
    x = clamp(lx + dx, 0.0, m.lw - 1.0 / m.dpr)
    y = clamp(ly + dy, 0.0, m.lh - 1.0 / m.dpr)
    return m.to_physical(x, y)


# --------------------------------------------------------------------------- text


def is_rtl(text: str) -> bool:
    """True when the first strong character is right-to-left (Arabic, Hebrew)."""
    for ch in text:
        d = unicodedata.bidirectional(ch)
        if d in ("R", "AL"):
            return True
        if d == "L":
            return False
    return False
