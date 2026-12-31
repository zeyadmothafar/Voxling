"""Draw in classic Paint (mspaint.exe, Windows 7 to 10) stroke by stroke, so the user watches it happen.

Nothing here touches the real mouse or keyboard. Mouse messages (button down, moves with the button
flag, button up) are posted straight to Paint's canvas window, in its client coordinates; Paint's tools
take posted input like real input. Tools, brush sizes and colours are chosen on Paint's ribbon through
UI Automation (each control's default action, which returns at once even when it opens a dialog), and
an exact colour is typed into Paint's own "Edit colors" dialog (its Red, Green and Blue fields, then
OK), which is moved off the screen while that happens.

How a picture is drawn (``plan``): every part of it, in order, as Paint would draw it by hand:

* a filled rectangle or oval: Paint's Rectangle or Oval tool (solid fill, no outline), dragged;
* any other filled shape: the free-form selection traced along its outline, then Delete, which fills
  the selection with Color 2 (solid, over whatever was there, unlike the fill bucket);
* outlines and lines: the Brush, at Paint's nearest size (1, 3, 5 or 8 px), along the path; lines
  thicker than that are filled shapes;
* text: rows of pixels with the 1 px Pencil.

``schedule`` then reorders parts that do not overlap so that runs of the same colour and tool are
drawn together (a colour change opens a dialog); anything that overlaps keeps its order.

``run_live`` is the whole job (find or start Paint, fit the picture to its canvas, draw); it runs on a
thread of its own and stops at once when its ``stop`` event is set, always letting go of the button.

Sent is not drawn: at the end the canvas is read back and compared with what the operations should have made
(``expected``, ``compare``). 27 Dec 2026: every step had been sent, the job was called done, and the user saw lines
across the circles. A picture that is not as planned is painted over and drawn once more.
"""
from __future__ import annotations

import ctypes
import logging
import math
import re
import subprocess
import threading
import time
from ctypes import wintypes as wt
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol

log = logging.getLogger("voxling.paint")

RGB = tuple[int, int, int]
Point = tuple[float, float]

WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_COMMAND = 0x0111
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
VK_DELETE = 0x2E
BM_GETCHECK = 0x00F0
BM_CLICK = 0x00F5
IDOK = 1
IDCANCEL = 2
SMTO_ABORTIFHUNG = 0x0002
SEND_TIMEOUT_MS = 2000  # how long a message sent to Paint may wait for it (a hung Paint fails at once)

BRUSH_SIZES = (1, 3, 5, 8)
STROKE_MOVES = 6  # mouse moves in one press of the button along a line; the next piece is a press of its own
CANVAS_MARGIN = 5  # Paint draws the picture this far in from the canvas window's corner (at 100 %)

# Bounds on the work one picture can make, whatever its shapes ask for.
MAX_OPS = 3000  # Paint operations in one picture (a busy street is about 400)
MAX_PATH_POINTS = 1000  # points along one stroke or selection
MAX_THICK_SEGMENTS = 48  # pieces a line thicker than Paint's brush is cut into
SCHEDULE_CHUNK = 800  # ``schedule`` reorders this many operations at a time (its work grows as the square)

# Names of Paint's ribbon controls (English Windows; elsewhere the live route falls back).
_TOOL_BUTTONS = {"rect": "Rectangle", "oval": "Oval", "pencil": "Pencil"}
_SIZE_ITEMS = {1: "1px", 2: "2px", 3: "3px", 4: "4px", 5: "5px", 8: "8px"}


class PaintError(RuntimeError):
    """The live route cannot go on; the message says why (for the model)."""


class Stopped(Exception):
    """The drawing was cancelled."""


class TookOver(Stopped):
    """The user used the mouse or keyboard while Voxling was drawing: their input wins."""


# --------------------------------------------------------------------------- what is drawn

@dataclass
class Part:
    """One piece of a picture, in pixels of the picture: what ``draw.trace`` records.

    kind: rect | oval (``box``), poly (closed ``points``), line (open ``points``), runs (rows of
    pixels: (y, x1, x2)). ``fill`` and ``line`` are flat colours or None; ``width`` is the outline's
    or line's width. ``group`` is the shape of the picture it belongs to."""

    kind: str
    group: int = 0
    points: list[Point] = field(default_factory=list)
    box: tuple[float, float, float, float] | None = None
    fill: RGB | None = None
    line: RGB | None = None
    width: float = 0.0
    runs: list[tuple[int, int, int]] = field(default_factory=list)


@dataclass
class Op:
    """One thing done in Paint, in picture pixels of the canvas.

    tool: rect | oval (``path`` is two corners), area (free-form selection along the closed
    ``path``, then Delete), brush (along ``path``, ``size`` px), pencil (``runs``)."""

    tool: str
    colour: RGB
    path: list[tuple[int, int]] = field(default_factory=list)
    size: int = 0
    runs: list[tuple[int, int, int]] = field(default_factory=list)
    group: int = 0
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)


def brush_size(width: float) -> int:
    """Paint's brush size nearest ``width`` (its sizes are 1, 3, 5 and 8 px)."""
    if width < 2:
        return 1
    if width < 4:
        return 3
    if width < 6.5:
        return 5
    return 8


def _ellipse_pts(box: tuple[float, float, float, float], inset: float = 0.0, step: float = 6.0) -> list[Point]:
    x1, y1, x2, y2 = box
    rx, ry = max(0.0, (x2 - x1) / 2 - inset), max(0.0, (y2 - y1) / 2 - inset)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    n = max(12, min(120, int(math.pi * (rx + ry) / step)))
    return [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n + 1)]


def _capsule(pts: list[Point], width: float) -> list[list[Point]]:
    """A thick line as filled shapes: a quadrilateral per segment and a disc at each joint and end."""
    r = width / 2
    out: list[list[Point]] = []
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        length = math.hypot(bx - ax, by - ay)
        if length < 0.5:
            continue
        nx, ny = -(by - ay) / length * r, (bx - ax) / length * r
        out.append([(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)])
    for x, y in pts if len(pts) <= 6 else (pts[0], pts[-1]):
        out.append(_ellipse_pts((x - r, y - r, x + r, y + r), step=4)[:-1])
    return out


def _thin(points: list[Point], most: int) -> list[Point]:
    """``points`` with at most ``most`` of them, evenly picked, the first and the last kept."""
    if len(points) <= most:
        return points
    step = (len(points) - 1) / (most - 1)
    return [points[round(i * step)] for i in range(most)]


def plan(parts: Iterable[Part], area: tuple[int, int, int, int], max_ops: int = MAX_OPS) -> list[Op]:
    """Paint operations for ``parts`` drawn in ``area`` (x, y, width, height of the canvas, in picture
    pixels), in the parts' order. Every point is kept inside ``area``. At most ``max_ops`` operations
    (the parts past that are left out), each with at most ``MAX_PATH_POINTS`` points."""
    ax, ay, aw, ah = area
    x_max, y_max = ax + aw - 1, ay + ah - 1

    def pt(p: Point) -> tuple[int, int]:
        return (min(max(ax, round(ax + p[0])), x_max), min(max(ay, round(ay + p[1])), y_max))

    def path_of(points: Iterable[Point]) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for p in _thin(list(points), MAX_PATH_POINTS):
            q = pt(p)
            if not out or q != out[-1]:
                out.append(q)
        return out

    def bbox(path: list[tuple[int, int]], pad: int = 0) -> tuple[int, int, int, int]:
        xs, ys = [p[0] for p in path], [p[1] for p in path]
        return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)

    ops: list[Op] = []

    def add(tool: str, colour: RGB, path: list[tuple[int, int]], group: int, size: int = 0) -> None:
        if not path or len(ops) >= max_ops:
            return
        if tool == "area" and (len(path) < 3 or _area(path) < 2):
            tool, size = "brush", 1  # a sliver: a thin line
        if tool == "brush" and len(path) == 1:
            path = path * 2  # a dot
        ops.append(Op(tool, tuple(colour), path, size, group=group,  # type: ignore[arg-type]
                      bbox=bbox(path, (size + 1) // 2 + 1)))

    def stroke(points: list[Point], colour: RGB, width: float, group: int) -> None:
        if width > 9:  # thicker than Paint's brush: filled shapes
            for piece in _capsule(_thin(points, MAX_THICK_SEGMENTS + 1), width):
                add("area", colour, path_of(piece), group)
            return
        add("brush", colour, path_of(points), group, brush_size(width))

    for part in parts:
        if len(ops) >= max_ops:
            log.info("the picture has more parts than Paint is given; %d operations kept", len(ops))
            break
        g = part.group
        if part.kind in ("rect", "oval") and part.box is not None:
            x1, y1, x2, y2 = part.box
            if part.fill is not None:
                if x2 - x1 < 2.5 or y2 - y1 < 2.5:  # a hairline: a line along it
                    mid = [((x1 + x2) / 2, y1), ((x1 + x2) / 2, y2)] if x2 - x1 < y2 - y1 else \
                        [(x1, (y1 + y2) / 2), (x2, (y1 + y2) / 2)]
                    stroke(mid, part.fill, max(1.0, min(x2 - x1, y2 - y1)), g)
                else:
                    corners = path_of([(x1, y1), (x2, y2)])
                    if len(corners) == 2:
                        add(part.kind, part.fill, corners, g)
            if part.line is not None and part.width > 0:
                inset = part.width / 2
                if part.kind == "rect":
                    ring = [(x1 + inset, y1 + inset), (x2 - inset, y1 + inset), (x2 - inset, y2 - inset),
                            (x1 + inset, y2 - inset), (x1 + inset, y1 + inset)]
                else:
                    ring = _ellipse_pts(part.box, inset)
                stroke(ring, part.line, part.width, g)
        elif part.kind == "poly" and len(part.points) >= 2:
            if part.fill is not None:
                add("area", part.fill, path_of(part.points), g)
            if part.line is not None and part.width > 0:
                stroke(list(part.points) + [part.points[0]], part.line, part.width, g)
        elif part.kind == "line" and part.points and part.line is not None:
            stroke(list(part.points), part.line, max(1.0, part.width), g)
        elif part.kind == "runs" and part.runs and part.fill is not None:
            runs = []
            for y, x1, x2 in part.runs:
                (px1, py), (px2, _) = pt((x1, y)), pt((x2, y))
                if 0 <= y < ah and x2 >= 0 and x1 < aw:
                    runs.append((py, px1, px2))
            if runs:
                ops.append(Op("pencil", tuple(part.fill), runs=runs, size=1, group=g,  # type: ignore[arg-type]
                              bbox=(min(r[1] for r in runs) - 1, min(r[0] for r in runs) - 1,
                                    max(r[2] for r in runs) + 1, max(r[0] for r in runs) + 1)))
    return ops


def _area(path: list[tuple[int, int]]) -> float:
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(path, path[1:] + path[:1]))) / 2


def merge_colours(ops: list[Op], tolerance: int = 16) -> int:
    """Give colours that differ by at most ``tolerance`` in every channel the colour used most among
    them, in place (each new colour is a trip to the Edit colors dialog). Returns how many are left."""
    uses: dict[RGB, int] = {}
    for op in ops:
        uses[op.colour] = uses.get(op.colour, 0) + 1
    kept: list[RGB] = []
    to: dict[RGB, RGB] = {}
    for colour in sorted(uses, key=lambda c: (-uses[c], c)):
        for k in kept:
            if max(abs(a - b) for a, b in zip(colour, k)) <= tolerance:
                to[colour] = k
                break
        else:
            kept.append(colour)
            to[colour] = colour
    for op in ops:
        op.colour = to[op.colour]
    return len(kept)


# --------------------------------------------------------------------------- is it what was planned?

NEAR = 4  # pixels: this close to an edge a pixel may be either side's (Paint's brush is not exactly Pillow's)
OFF = 48  # per channel: more than this is another colour


def expected(ops: list[Op], size: tuple[int, int], background: RGB) -> tuple[Any, Any]:
    """What the canvas shows once ``ops`` are drawn, and which op each pixel is from (its place in the list + 1)."""
    from PIL import Image, ImageDraw

    picture, owner = Image.new("RGB", size, tuple(background)), Image.new("I", size, 0)
    pens = ImageDraw.Draw(picture), ImageDraw.Draw(owner)
    for i, op in enumerate(ops, 1):
        for pen, ink in zip(pens, (tuple(op.colour), i)):
            if op.tool in ("rect", "oval"):
                xs, ys = zip(op.path[0], op.path[-1])
                box = (min(xs), min(ys), max(xs), max(ys))
                (pen.rectangle if op.tool == "rect" else pen.ellipse)(box, fill=ink)
            elif op.tool == "area":
                pen.polygon(op.path, fill=ink)
            elif op.tool == "brush":
                r = op.size / 2
                pen.line(op.path, fill=ink, width=op.size, joint="curve")
                for x, y in (op.path[0], op.path[-1]):
                    pen.ellipse((x - r, y - r, x + r, y + r), fill=ink)
            elif op.tool == "pencil":
                for y, x1, x2 in op.runs:
                    pen.line((x1, y, x2, y), fill=ink)
    return picture, owner


def _spread(mask: Any, by: int = NEAR) -> Any:
    """``mask`` grown by ``by`` pixels each way."""
    out = mask.copy()
    for _ in range(by):  # one pixel at a time: a few passes over small arrays
        wide = out.copy()
        wide[:, 1:] |= out[:, :-1]
        wide[:, :-1] |= out[:, 1:]
        out = wide.copy()
        out[1:, :] |= wide[:-1, :]
        out[:-1, :] |= wide[1:, :]
    return out


def compare(shot: Any, ops: list[Op], size: tuple[int, int], area: tuple[int, int, int, int], background: RGB,
            zoom: float = 1.0) -> str:
    """What is wrong with the canvas (``shot``: a picture of its visible part, from its top left corner), in a few
    words for the model; "" when it shows what ``ops`` make. Only ``area`` is judged. Marks that belong to nothing,
    wrong colours and shapes that are not there count; how exactly an edge or a thin line runs does not."""
    import numpy as np

    picture, owner = expected(ops, size, background)
    whole = max(1, round(size[0] * zoom)), max(1, round(size[1] * zoom))
    if whole != size:
        picture, owner = picture.resize(whole, 0), owner.resize(whole, 0)  # 0: the nearest pixel, no mixed colours
    ax, ay, aw, ah = area
    box = (int(ax * zoom) + 3, int(ay * zoom) + 3, min(shot.width, int((ax + aw) * zoom)) - 3,
           min(shot.height, int((ay + ah) * zoom)) - 3)
    if box[2] - box[0] < 8 or box[3] - box[1] < 8:
        return "too little of the canvas could be seen"
    want = np.asarray(picture.crop(box), dtype=np.int16)
    have = np.asarray(shot.convert("RGB").crop(box), dtype=np.int16)
    whose = np.asarray(owner.crop(box))
    edge = np.zeros(want.shape[:2], dtype=bool)
    edge[:, 1:] |= (want[:, 1:] != want[:, :-1]).any(axis=2)
    edge[1:, :] |= (want[1:, :] != want[:-1, :]).any(axis=2)
    plain = ~_spread(edge)
    wrong = plain & (np.abs(want - have).max(axis=2) > OFF)
    n = int(wrong.sum())
    out: list[str] = []
    if n > max(60, int(plain.sum()) // 10_000):
        empty = int((wrong & (whose == 0)).sum())
        if empty > n // 2:
            out.append("there are marks where nothing should be")
        else:
            out.append("parts of the shapes have marks across them, the wrong colour, or are not there")
    gone = 0
    groups: dict[int, list[int]] = {}
    for i, op in enumerate(ops, 1):
        if op.group >= 0 and (zoom >= 0.99 or op.tool not in ("brush", "pencil")):
            groups.setdefault(op.group, []).append(i)
    for mine in list(groups.values())[:200]:
        pad = NEAR + 2
        x1 = max(0, int(min(ops[i - 1].bbox[0] for i in mine) * zoom) - box[0] - pad)
        y1 = max(0, int(min(ops[i - 1].bbox[1] for i in mine) * zoom) - box[1] - pad)
        x2 = max(0, int(max(ops[i - 1].bbox[2] for i in mine) * zoom) - box[0] + pad)
        y2 = max(0, int(max(ops[i - 1].bbox[3] for i in mine) * zoom) - box[1] + pad)
        here, asked, part = have[y1:y2, x1:x2], want[y1:y2, x1:x2], np.isin(whose[y1:y2, x1:x2], mine)
        if part.sum() < 20:
            continue  # behind something else, or a dot
        found = np.zeros(part.shape, dtype=bool)
        for colour in {tuple(int(v) for v in ops[i - 1].colour) for i in mine}:
            of_it = part & (asked == np.array(colour)).all(axis=2)
            if of_it.any():
                found |= of_it & _spread(np.abs(here - np.array(colour)).max(axis=2) <= OFF)
        gone += found.sum() < 0.6 * part.sum()
    if gone:
        out.append(f"{gone} of the {len(groups)} shapes {'is' if gone == 1 else 'are'} not there as drawn")
    return "; ".join(out)


# --------------------------------------------------------------------------- the order things are drawn in

@dataclass
class _State:
    tool: str = ""
    c1: RGB | None = None
    c2: RGB | None = None
    sizes: dict[str, int] = field(default_factory=dict)


def _needs(op: Op, s: _State) -> tuple[int, int]:
    """(colours to set, other ribbon changes) before ``op`` can be drawn in state ``s``."""
    if op.tool == "area":
        colour = 0 if s.c2 == op.colour else 1
    else:
        colour = 0 if op.colour in (s.c1, s.c2) else 1
    other = 0 if s.tool == op.tool else 1
    if op.tool in ("brush", "pencil") and s.sizes.get(op.tool) != op.size:
        other += 1
    return colour, other


def _apply(op: Op, s: _State) -> None:
    if op.tool == "area":
        s.c2 = op.colour
    elif op.colour not in (s.c1, s.c2):
        if op.tool in ("rect", "oval"):
            s.c2 = op.colour
        else:
            s.c1 = op.colour
    s.tool = op.tool
    if op.tool in ("brush", "pencil"):
        s.sizes[op.tool] = op.size


def schedule(ops: list[Op], window: int = 400, chunk: int = SCHEDULE_CHUNK) -> list[Op]:
    """``ops`` reordered to change colours and tools less often. An op is never drawn before an earlier
    op that it overlaps (their boxes touch), so the picture comes out the same. Long lists are reordered
    ``chunk`` ops at a time, one chunk after the other, so the work grows only as fast as the list."""
    if len(ops) > chunk:
        out: list[Op] = []
        for i in range(0, len(ops), chunk):
            out += _schedule(ops[i:i + chunk], window)
        return out
    return _schedule(ops, window)


def _schedule(ops: list[Op], window: int) -> list[Op]:
    import numpy as np

    n = len(ops)
    if n < 3:
        return list(ops)
    boxes = np.array([op.bbox for op in ops], dtype=np.int64)
    later: list[list[int]] = [[] for _ in range(n)]
    waiting = np.zeros(n, dtype=np.int64)
    for j in range(1, n):
        b = boxes[j]
        hit = np.flatnonzero((boxes[:j, 0] <= b[2]) & (boxes[:j, 2] >= b[0]) &
                             (boxes[:j, 1] <= b[3]) & (boxes[:j, 3] >= b[1]))
        waiting[j] = len(hit)
        for i in hit:
            later[i].append(j)
    ready = sorted(int(i) for i in np.flatnonzero(waiting == 0))
    out: list[Op] = []
    state = _State()
    last_group = -1
    while ready:
        best, best_cost = ready[0], None
        for i in ready[:window]:
            colour, other = _needs(ops[i], state)
            cost = (colour * 10 + other * 1.5 + (0 if ops[i].group == last_group else 0.5), i)
            if best_cost is None or cost < best_cost:
                best, best_cost = i, cost
        ready.remove(best)
        op = ops[best]
        out.append(op)
        _apply(op, state)
        last_group = op.group
        for j in later[best]:
            waiting[j] -= 1
            if waiting[j] == 0:
                # keep ``ready`` sorted by the original order
                lo, hi = 0, len(ready)
                while lo < hi:
                    mid = (lo + hi) // 2
                    if ready[mid] < j:
                        lo = mid + 1
                    else:
                        hi = mid
                ready.insert(lo, j)
    return out


# --------------------------------------------------------------------------- how Paint is driven

class Controls(Protocol):
    """Paint's ribbon and dialogs (``Ribbon`` on the real Paint; a fake in tests)."""

    def tool(self, name: str) -> None: ...  # rect | oval | area | brush | pencil

    def size(self, px: int) -> None: ...  # of the current tool

    def colour(self, slot: int, rgb: RGB) -> None: ...  # slot 1 or 2, through the Edit colors dialog


Poster = Callable[[int, int, int, int], Any]  # (hwnd, message, wParam, lParam), as PostMessageW


@dataclass
class Pace:
    move_s: float = 0.004  # for each mouse move along a brush stroke (waited with the button up)
    step_px: float = 10.0  # longest move (screen pixels) along a brush stroke
    area_s: float = 0.0004  # for each move along a free-form selection (its fill appears at once)
    area_step_px: float = 24.0
    run_s: float = 0.0008  # between two pencil rows


@dataclass
class Geometry:
    """Where picture pixel (x, y) of the canvas is in the canvas window: origin + (x, y) * zoom."""

    ox: float = CANVAS_MARGIN
    oy: float = CANVAS_MARGIN
    zoom: float = 1.0

    def client(self, p: tuple[float, float]) -> tuple[int, int]:
        middle = max(0.0, self.zoom - 1) / 2  # the middle of a magnified pixel
        return (round(self.ox + p[0] * self.zoom + middle), round(self.oy + p[1] * self.zoom + middle))


def lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


class Painter:
    """Draws ops in a Paint canvas window: ``controls`` picks tools and colours, ``post`` sends the
    mouse messages. Stops (letting go of the button) as soon as ``stop`` is set."""

    def __init__(self, canvas: int, controls: Controls, post: Poster, geometry: Geometry | None = None,
                 pace: Pace | None = None, stop: threading.Event | None = None,
                 sleep: Callable[[float], None] = time.sleep, bounds: tuple[int, int] | None = None,
                 interrupted: Callable[[], bool] | None = None):
        self.canvas = canvas
        self.controls = controls
        self.post = post
        self.geo = geometry or Geometry()
        self.pace = pace or Pace()
        self.stop = stop or threading.Event()
        self.interrupted = interrupted  # True once the user has used the mouse or keyboard (``InputWatch``)
        self.sleep = sleep
        self.state = _State()
        self.bounds = bounds  # the picture's size: where a click may settle a shape
        self._live: tuple[int, int, int, int] | None = None  # the shape still being edited (window coords)
        self.colour_changes = 0
        self.done = 0
        self._held: tuple[int, tuple[int, int]] | None = None  # (button-up message, where) while pressed

    # -- the mouse
    def _send(self, msg: int, wparam: int, at: tuple[int, int]) -> None:
        if self.post(self.canvas, msg, wparam, lparam(*at)) is False:
            raise PaintError("Paint stopped taking input (it may have been closed)")

    def _check(self) -> None:
        if self.stop.is_set():
            raise Stopped
        if self.interrupted is not None and self.interrupted():
            raise TookOver

    def release(self) -> None:
        """Let go of the button if it is held (always safe to call; never raises)."""
        if self._held is not None:
            up, at = self._held
            self._held = None
            try:
                self.post(self.canvas, up, 0, lparam(*at))
            except Exception:  # noqa: BLE001 - nothing more can be done for a window that is gone
                log.debug("could not let go of the button", exc_info=True)

    def _steps(self, path: list[tuple[int, int]], step: float) -> list[tuple[int, int]]:
        """``path`` in canvas window coordinates, with long moves cut into steps of at most ``step``."""
        pts = [self.geo.client(p) for p in path]
        out = [pts[0]]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            n = max(1, math.ceil(math.hypot(x2 - x1, y2 - y1) / step))
            for i in range(1, n + 1):
                q = (round(x1 + (x2 - x1) * i / n), round(y1 + (y2 - y1) * i / n))
                if q != out[-1]:
                    out.append(q)
        return out

    def drag(self, path: list[tuple[int, int]], right: bool = False, step: float | None = None,
             delay: float | None = None, whole: bool = False) -> None:
        """Press at the first point, move through the rest, let go at the last one. A long line is drawn in pieces of
        ``STROKE_MOVES`` moves, each with its own press and release, so that it can be watched as it grows; ``whole``:
        in one piece, whatever its length (a shape pulled open, a selection).

        The time a line takes is waited between the pieces, never while the button is down. 31 Dec 2026: long thin lines
        fanned out over the lawn from flower to flower. Windows gives a window a mouse move at the resting pointer's own
        place whenever something under the pointer changes (Paint's menus and its colour dialog, Voxling's orb), and
        Paint, waiting for the next move of a line, drew to the pointer and back. Such a move is only given to a window
        that has no posted messages left to handle, so the messages of one piece go out in one go."""
        pts = self._steps(path, step or self.pace.step_px)
        delay = self.pace.move_s if delay is None else delay
        most = max(1, len(pts) - 1) if whole else STROKE_MOVES
        for i in range(0, max(1, len(pts) - 1), most):
            piece = pts[i:i + most + 1]
            self._check()
            self._stroke(piece, right)
            if delay:
                self.sleep(delay * max(1, len(piece) - 1))

    def _stroke(self, pts: list[tuple[int, int]], right: bool = False) -> None:
        """One press, its moves and its release, sent without a pause and without looking at anything in between."""
        down, up, flag = (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON) if right else \
            (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON)
        messages = [(WM_MOUSEMOVE, 0, pts[0]), (down, flag, pts[0]), *((WM_MOUSEMOVE, flag, p) for p in pts[1:])]
        try:
            for msg, wparam, at in messages:
                self._send(msg, wparam, at)
                if wparam:
                    self._held = (up, at)
        finally:
            self.release()

    # -- the ribbon, only when something changes
    def _tool(self, name: str, again: bool = False) -> None:
        if self.state.tool != name or again:
            self.controls.tool(name)
            self.state.tool = name
            self._live = None  # choosing a tool settles the shape being edited

    def _settle(self) -> None:
        """A rectangle or oval stays editable after it is drawn: pressing inside it again would move it,
        and a new colour would recolour it. Settle it at once, with a click well away from it (which draws
        nothing), or, when it covers everything, by choosing another tool."""
        if self._live is None:
            return
        x1, y1, x2, y2 = self._live
        pad = 14  # its handles
        inside = lambda p: x1 - pad <= p[0] <= x2 + pad and y1 - pad <= p[1] <= y2 + pad  # noqa: E731
        spots = []
        if self.bounds is not None:
            w, h = self.bounds
            spots = [self.geo.client(c) for c in ((1, 1), (w - 2, 1), (1, h - 2), (w - 2, h - 2))]
        spots = [p for p in spots if not inside(p)]
        if spots:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            far = max(spots, key=lambda p: (p[0] - mx) ** 2 + (p[1] - my) ** 2)
            self._stroke([far])
            self._live = None
        else:
            self._tool("pencil")

    def _size(self, px: int) -> None:
        if self.state.sizes.get(self.state.tool) != px:
            self.controls.size(px)
            self.state.sizes[self.state.tool] = px

    def _colour(self, slot: int, rgb: RGB) -> None:
        self.controls.colour(slot, rgb)
        self.colour_changes += 1
        if slot == 1:
            self.state.c1 = rgb
        else:
            self.state.c2 = rgb
        self._check()

    def _button_for(self, op: Op) -> bool:
        """True: draw with the right button (Color 2 for brush and pencil, Color 1 for a shape's fill)."""
        s = self.state
        if op.tool == "area":
            if s.c2 != op.colour:
                self._colour(2, op.colour)
            return False
        if op.tool in ("rect", "oval"):  # left: filled with Color 2; right: with Color 1
            if s.c2 == op.colour:
                return False
            if s.c1 == op.colour:
                return True
            self._colour(2, op.colour)
            return False
        if s.c1 == op.colour:  # brush, pencil: left draws Color 1, right Color 2
            return False
        if s.c2 == op.colour:
            return True
        self._colour(1, op.colour)
        return False

    # -- one op
    def draw(self, op: Op) -> None:
        self._check()
        self._tool(op.tool)
        picked = self.colour_changes, dict(self.state.sizes)
        if op.tool in ("brush", "pencil"):
            self._size(op.size)
        right = self._button_for(op)
        if picked != (self.colour_changes, self.state.sizes):
            # Choices made on the ribbon take effect when Paint gets to them. On a busy PC one that was made before the
            # tool can arrive after it and win: a circle is then pulled open with the brush, which draws a line. The
            # menus and the dialog are closed by now, so the tool is chosen once more, last.
            self._tool(op.tool, again=True)
        if op.tool in ("rect", "oval"):
            (x1, y1), (x2, y2) = op.path[0], op.path[-1]
            if op.tool == "rect":  # Paint's rectangle stops short of the point it is dragged to
                x2, y2 = x2 + (1 if x2 >= x1 else -1), y2 + (1 if y2 >= y1 else -1)
            steps = [(round(x1 + (x2 - x1) * t / 6), round(y1 + (y2 - y1) * t / 6)) for t in range(7)]
            a, b = self.geo.client((x1, y1)), self.geo.client((x2, y2))
            self._live = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            self.drag(steps, right, step=1e9, whole=True)
            if not self.stop.is_set():  # (stopped, or the user took over: no more input from Voxling)
                self._settle()
        elif op.tool == "area":
            self.drag(op.path + [op.path[0]], step=self.pace.area_step_px, delay=self.pace.area_s, whole=True)
            self._check()
            self.post(self.canvas, WM_KEYDOWN, VK_DELETE, 0x01530001)
            self.post(self.canvas, WM_KEYUP, VK_DELETE, 0xC1530001)
        elif op.tool == "brush":
            self.drag(op.path, right)
        elif op.tool == "pencil":
            for y, x1, x2 in op.runs:
                self.drag([(x1, y), (x2, y)], right, step=1e9, delay=0, whole=True)
                if self.pace.run_s:
                    self.sleep(self.pace.run_s)
        self.done += 1

    def run(self, ops: list[Op], progress: Callable[[int], None] | None = None) -> None:
        try:
            for op in ops:
                self.draw(op)
                if progress is not None:
                    progress(self.done)
        finally:
            self.release()


# --------------------------------------------------------------------------- Win32

_user32: Any = None


def _u() -> Any:
    """user32 with the prototypes used here (loaded on first use; Windows only)."""
    global _user32
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        H, I, U, B, L = wt.HWND, ctypes.c_int, wt.UINT, wt.BOOL, wt.LPARAM
        proto = {
            "PostMessageW": ([H, U, wt.WPARAM, L], B),
            "SendMessageW": ([H, U, wt.WPARAM, L], ctypes.c_ssize_t),
            "SendMessageTimeoutW": ([H, U, wt.WPARAM, L, U, U, ctypes.POINTER(ctypes.c_size_t)], ctypes.c_ssize_t),
            "GetWindowThreadProcessId": ([H, ctypes.POINTER(wt.DWORD)], wt.DWORD),
            "GetClassNameW": ([H, wt.LPWSTR, I], I),
            "GetWindowTextW": ([H, wt.LPWSTR, I], I),
            "IsWindow": ([H], B), "IsWindowVisible": ([H], B), "IsIconic": ([H], B),
            "GetClientRect": ([H, ctypes.POINTER(wt.RECT)], B),
            "GetWindowRect": ([H, ctypes.POINTER(wt.RECT)], B),
            "ClientToScreen": ([H, ctypes.POINTER(wt.POINT)], B),
            "GetForegroundWindow": ([], H),
            "GetDlgItem": ([H, I], H),
            "GetDlgCtrlID": ([H], I),
            "EnumWindows": ([_ENUM, L], B),
            "EnumChildWindows": ([H, _ENUM, L], B),
            "SetWindowPos": ([H, H, I, I, I, I, U], B),
            "ShowWindow": ([H, I], B),
            "GetSystemMetrics": ([I], I),
            "AllowSetForegroundWindow": ([wt.DWORD], B),
            "PrintWindow": ([H, wt.HDC, U], B),
            "GetDC": ([H], wt.HDC), "ReleaseDC": ([H, wt.HDC], I),
            "GetLastInputInfo": ([ctypes.POINTER(_LASTINPUTINFO)], B),
            "GetCursorPos": ([ctypes.POINTER(wt.POINT)], B),
        }
        for name, (args, res) in proto.items():
            fn = getattr(u, name)
            fn.argtypes, fn.restype = args, res
        _user32 = u
    return _user32


_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM) if hasattr(ctypes, "WINFUNCTYPE") else None


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def _windows(parent: int | None = None) -> list[int]:
    """Top-level windows front to back, or ``parent``'s descendants."""
    u = _u()
    out: list[int] = []
    cb = _ENUM(lambda h, _l: out.append(int(h)) or True)
    if parent is None:
        u.EnumWindows(cb, 0)
    else:
        u.EnumChildWindows(wt.HWND(parent), cb, 0)
    return out


def _class(h: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u().GetClassNameW(h, buf, 256)
    return buf.value


def _text(h: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u().GetWindowTextW(h, buf, 256)
    return buf.value


def _pid(h: int) -> int:
    pid = wt.DWORD()
    _u().GetWindowThreadProcessId(h, ctypes.byref(pid))
    return pid.value


def _rect(h: int, client: bool = False) -> tuple[int, int, int, int]:
    r = wt.RECT()
    (_u().GetClientRect if client else _u().GetWindowRect)(h, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


_post_now: Any = None


def post_message(hwnd: int, msg: int, wparam: int, lp: int) -> bool:
    """PostMessageW, which returns at once. Voxling's other threads are not let in between two messages (``PyDLL``): the
    messages of one stroke must follow each other without a gap (``Painter.drag``)."""
    global _post_now
    if _post_now is None:
        fn = ctypes.PyDLL("user32").PostMessageW
        fn.argtypes, fn.restype = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL
        _post_now = fn
    return bool(_post_now(hwnd, msg, wparam, lp))


def send_message(hwnd: int, msg: int, wparam: int, lp: int, timeout_ms: int = SEND_TIMEOUT_MS) -> int:
    """SendMessage that never waits on a hung Paint for long (SendMessageTimeout, abort if hung)."""
    result = ctypes.c_size_t(0)
    if not _u().SendMessageTimeoutW(hwnd, msg, wparam, lp, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)):
        raise PaintError("Paint is not responding")
    return int(result.value)


# --------------------------------------------------------------------------- the user's own input

def _last_input() -> int:
    """When the user last used the mouse or keyboard (GetLastInputInfo's tick). Messages posted to
    Paint are not input; only real (or injected) input moves it."""
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    if not _u().GetLastInputInfo(ctypes.byref(info)):
        return 0
    return int(info.dwTime)


def _cursor() -> tuple[int, int] | None:
    pt = wt.POINT()
    if not _u().GetCursorPos(ctypes.byref(pt)):
        return None
    return (pt.x, pt.y)


class InputWatch:
    """"Your input wins" for the live drawing, without the keyboard and mouse hooks: True once the user
    has pressed a key, clicked, scrolled or moved the mouse more than ``tolerance_px`` since ``arm()``
    (Esc included, so a stop never depends on the hooks being healthy). Drawing only posts messages to
    Paint, which are not input, so this never sees Voxling's own strokes."""

    def __init__(self, tolerance_px: int = 6, last_input: Callable[[], int] | None = None,
                 cursor: Callable[[], tuple[int, int] | None] | None = None):
        self.tolerance = max(0, int(tolerance_px))
        self.last_input = last_input or _last_input
        self.cursor = cursor or _cursor
        self.tick: int | None = None
        self.pos: tuple[int, int] | None = None  # where the pointer was when armed
        self.seen: tuple[int, int] | None = None  # where it was at the last look

    def arm(self) -> None:
        """From now on (after anything Voxling itself does to bring Paint to the front)."""
        self.tick, self.pos = self.last_input(), self.cursor()
        self.seen = self.pos

    def __call__(self) -> bool:
        if self.tick is None:
            return False
        tick = self.last_input()
        if tick == self.tick:
            return False
        pos = self.cursor()
        if pos is None or self.pos is None:
            return True
        if max(abs(pos[0] - self.pos[0]), abs(pos[1] - self.pos[1])) > self.tolerance:
            return True  # the mouse moved away
        if pos == self.seen:
            return True  # input with the pointer still: a key, a click or the wheel
        self.tick, self.seen = tick, pos  # the mouse nudged: not taking over
        return False


@dataclass
class PaintWindow:
    hwnd: int  # the main window (class MSPaintApp)
    pid: int
    canvas: int  # the window the picture is drawn in (a child of MSPaintView)
    status: int  # the status bar


def classic(hwnd: int) -> PaintWindow | None:
    """``hwnd`` as classic Paint, or None (another window, or Windows 11's new Paint)."""
    u = _u()
    if not u.IsWindow(hwnd) or _class(hwnd) != "MSPaintApp":
        return None
    kids = _windows(hwnd)
    views = [k for k in kids if _class(k) == "MSPaintView"]
    status = [k for k in kids if _class(k) == "msctls_statusbar32"]
    if not views:
        return None
    vw = _rect(views[0], client=True)
    best, best_area = 0, 0
    for k in _windows(views[0]):
        if not _class(k).startswith("Afx:") or not u.IsWindowVisible(k):
            continue
        r = _rect(k, client=True)
        area = (r[2] - r[0]) * (r[3] - r[1])
        if area > best_area:
            best, best_area = k, area
    if not best or best_area < 0.5 * max(1, (vw[2] - vw[0]) * (vw[3] - vw[1])):
        return None
    return PaintWindow(hwnd, _pid(hwnd), best, status[0] if status else 0)


_shell_facts: Any = None


def _shell() -> Any:
    """voxling.win.shell's window facts (cloaked, Voxling's own, the process's name and elevation)."""
    global _shell_facts
    if _shell_facts is None:
        from voxling.win import shell

        _shell_facts = shell.WindowsShell(warm_index=False)
    return _shell_facts


def drivable(h: int, minimised_ok: bool = False) -> bool:
    """Can Voxling draw in this window: mspaint.exe's, not Voxling's own, not running as administrator
    when Voxling is not (Windows drops input sent up to it), not on another virtual desktop (cloaked)
    and, unless ``minimised_ok``, not minimised. Anything it cannot find out counts as no."""
    from voxling.win import shell

    try:
        if not minimised_ok and _u().IsIconic(h):
            return False
        L, facts = shell._api(), _shell()
        if facts._cloaked(L, h) or facts._is_own(L, h):
            return False
        app, elevated = facts._process_facts(L, _pid(h))
        return app == "mspaint" and not elevated
    except Exception:  # noqa: BLE001 - a window that cannot be looked at is not drawn in
        log.debug("could not check a Paint window", exc_info=True)
        return False


def find_paint() -> PaintWindow | None:
    """The classic Paint window the user is most likely looking at, among those Voxling can draw in
    (``drivable``): the one in front, else the frontmost visible one."""
    u = _u()
    front = u.GetForegroundWindow()
    if front:
        w = classic(int(front))
        if w is not None and drivable(w.hwnd):
            return w
    for h in _windows():
        if u.IsWindowVisible(h) and _class(h) == "MSPaintApp":
            w = classic(h)
            if w is not None and drivable(w.hwnd):
                return w
    return None


def start_paint(program: str, timeout: float = 12.0, stop: threading.Event | None = None) -> PaintWindow | None:
    """Start classic Paint (maximised, with a new picture) and wait for its window (None when it does
    not come, or as soon as ``stop`` is set)."""
    u = _u()
    u.AllowSetForegroundWindow(0xFFFFFFFF)
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 3  # SW_SHOWMAXIMIZED
    proc = subprocess.Popen([program], startupinfo=info, close_fds=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stop is not None and stop.is_set():
            return None
        if proc.poll() is not None and proc.returncode not in (0, None):
            return None
        for h in _windows():
            if _pid(h) == proc.pid and u.IsWindowVisible(h):
                w = classic(h)
                if w is not None:
                    return w
        time.sleep(0.1)
    return None


def capture(hwnd: int) -> Any:
    """The window as Paint draws it (PrintWindow), as a Pillow image; None if Windows would not."""
    from PIL import Image

    u = _u()
    g = ctypes.WinDLL("gdi32")
    g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [wt.HDC], wt.HDC
    g.CreateCompatibleBitmap.argtypes, g.CreateCompatibleBitmap.restype = [wt.HDC, ctypes.c_int, ctypes.c_int], \
        wt.HBITMAP
    g.SelectObject.argtypes, g.SelectObject.restype = [wt.HDC, wt.HGDIOBJ], wt.HGDIOBJ
    g.DeleteObject.argtypes, g.DeleteDC.argtypes = [wt.HGDIOBJ], [wt.HDC]
    g.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    left, top, right, bottom = _rect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None
    screen = u.GetDC(None)
    dc = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, w, h)
    old = g.SelectObject(dc, bmp)
    try:
        if not u.PrintWindow(hwnd, dc, 0):
            return None
        header = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        g.SelectObject(dc, old)
        old = None
        if not g.GetDIBits(dc, bmp, 0, h, buf, header, 0):
            return None
        return Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
    finally:
        if old is not None:
            g.SelectObject(dc, old)
        g.DeleteObject(bmp)
        g.DeleteDC(dc)
        u.ReleaseDC(None, screen)


# --------------------------------------------------------------------------- the ribbon, through UI Automation

class Ribbon:
    """Paint's ribbon and dialogs, for one Paint window, on the calling (COM) thread.

    Once ``stop`` is set no new action starts (``Stopped``); one under way finishes first (within
    ``wait`` seconds), so no drop-down or dialog is left open."""

    stop: threading.Event | None = None
    _homes: dict[int, tuple[int, int]] | None = None  # dialogs moved off the screen: where they were

    def __init__(self, win: PaintWindow, wait: float = 3.0):
        import comtypes
        import comtypes.client

        self.COMError = comtypes.COMError
        self.U = comtypes.client.GetModule("UIAutomationCore.dll")
        self.auto = comtypes.client.CreateObject(self.U.CUIAutomation, interface=self.U.IUIAutomation)
        self.win = win
        self.wait = wait
        self.root = self.auto.ElementFromHandle(win.hwnd)
        self._found: dict[tuple[str, int], Any] = {}
        self.area_mode = ""  # what the Select tool does now: "" (unknown), "rect", "free"

    def _go_on(self) -> None:
        if self.stop is not None and self.stop.is_set():
            raise Stopped

    # -- finding and pressing
    def _all(self, root: Any, name: str) -> list[Any]:
        cond = self.auto.CreatePropertyCondition(self.U.UIA_NamePropertyId, name)
        found = root.FindAll(self.U.TreeScope_Descendants, cond)
        return [found.GetElement(i) for i in range(found.Length)]

    def element(self, name: str, part: int = 0) -> Any:
        """The ``part``-th control called ``name`` (split buttons are a group, a button and an arrow)."""
        key = (name, part)
        if key not in self._found:
            items = self._all(self.root, name)
            if len(items) <= part:
                raise PaintError(f'Paint\'s "{name}" control could not be found')
            self._found[key] = items[part]
        return self._found[key]

    def press(self, element: Any) -> None:
        """The control's default action: it returns at once, even when it opens a dialog."""
        try:
            pattern = element.GetCurrentPattern(self.U.UIA_LegacyIAccessiblePatternId)
            pattern.QueryInterface(self.U.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()
        except (OSError, self.COMError) as exc:
            raise PaintError("Paint's ribbon did not respond") from exc

    def _popups(self) -> list[int]:
        u = _u()
        return [h for h in _windows() if _pid(h) == self.win.pid and h != self.win.hwnd and u.IsWindowVisible(h)]

    def choose(self, button: str, item: str, part: int = 0) -> None:
        """Open a ribbon drop-down and pick ``item`` in it."""
        self._go_on()
        settle = time.monotonic() + 0.6
        while self._popups() and time.monotonic() < settle:  # the last drop-down is still closing
            time.sleep(0.01)
        self.press(self.element(button, part))
        deadline = time.monotonic() + self.wait
        while time.monotonic() < deadline:
            for h in self._popups():
                try:
                    found = self._all(self.auto.ElementFromHandle(h), item)
                except (OSError, self.COMError):
                    continue
                if found:
                    self.press(found[0])
                    # the choice takes effect as the drop-down closes: wait for that, or a tool chosen
                    # straight after it would be overruled by it
                    settle = time.monotonic() + 1.0
                    while self._popups() and time.monotonic() < settle:
                        time.sleep(0.01)
                    time.sleep(0.03)
                    return
            time.sleep(0.01)
        raise PaintError(f'Paint\'s "{item}" choice could not be found')

    # -- Controls
    def tool(self, name: str) -> None:
        self._go_on()
        if name == "area":
            if self.area_mode != "free":
                self.choose("Select", "Free-form selection", 2)
                self.area_mode = "free"
            else:
                self.press(self.element("Select", 1))
        elif name == "brush":
            self.press(self.element("Brushes", 1))
        else:
            self.press(self.element(_TOOL_BUTTONS[name]))
        self._taken()
        time.sleep(0.01)

    def size(self, px: int) -> None:
        self.choose("Size", _SIZE_ITEMS[px])


    def _dialog(self, control: int) -> int:
        """Paint's dialog that has a control with this id, once it is open; moved off the screen (it is
        put back by ``_put_back`` whenever it does not close as it should)."""
        u = _u()
        deadline = time.monotonic() + self.wait
        while time.monotonic() < deadline:
            for h in _windows():
                if _class(h) == "#32770" and _pid(h) == self.win.pid and u.IsWindowVisible(h) and \
                        u.GetDlgItem(h, control):
                    if self._homes is None:
                        self._homes = {}
                    self._homes[h] = _rect(h)[:2]
                    right = u.GetSystemMetrics(76) + u.GetSystemMetrics(78)  # virtual screen's right edge
                    u.SetWindowPos(h, None, right + 200, u.GetSystemMetrics(77) + 100, 0, 0,
                                   0x0001 | 0x0004 | 0x0010)  # NOSIZE, NOZORDER, NOACTIVATE
                    return h
            time.sleep(0.003)
        raise PaintError("a Paint dialog did not open")

    def _put_back(self, dlg: int) -> None:
        """A dialog that is still open goes back where it was, so Paint never waits on one no one sees."""
        home = (self._homes or {}).pop(dlg, None)
        try:
            u = _u()
            if home is not None and u.IsWindow(dlg):
                u.SetWindowPos(dlg, None, home[0], home[1], 0, 0, 0x0001 | 0x0004)  # NOSIZE, NOZORDER
        except Exception:  # noqa: BLE001 - nothing more can be done for it
            log.debug("could not put a Paint dialog back", exc_info=True)

    def _gone(self, dlg: int, seconds: float) -> bool:
        u = _u()
        deadline = time.monotonic() + seconds
        while u.IsWindow(dlg) and time.monotonic() < deadline:
            time.sleep(0.003)
        return not u.IsWindow(dlg)

    def _closed(self, dlg: int) -> None:
        """Wait until the dialog is gone, and Paint has gone back to its own work: a dialog hides before
        Paint takes its answer, and mouse messages it handled in between would use the old colour. A
        dialog that does not close is cancelled, and put back on the screen if even that fails."""
        u = _u()
        if not self._gone(dlg, self.wait):
            self._cancel(dlg)
            raise PaintError("a Paint dialog did not close")
        (self._homes or {}).pop(dlg, None)
        self._taken()

    def _taken(self) -> None:
        """Wait until Paint answers again: it has then dealt with what it was doing."""
        result = ctypes.c_size_t()
        _u().SendMessageTimeoutW(self.win.hwnd, 0, 0, 0, SMTO_ABORTIFHUNG, SEND_TIMEOUT_MS,
                                 ctypes.byref(result))  # WM_NULL

    def _cancel(self, dlg: int) -> None:
        """Close the dialog without taking what was typed in it; if it stays open, put it back."""
        try:
            _u().PostMessageW(dlg, WM_COMMAND, IDCANCEL, 0)
            if self._gone(dlg, min(self.wait, 1.0)):
                (self._homes or {}).pop(dlg, None)
                return
        except Exception:  # noqa: BLE001
            log.debug("could not cancel a Paint dialog", exc_info=True)
        self._put_back(dlg)

    def _set_text(self, dlg: int, control: int, value: str) -> None:
        buf = ctypes.create_unicode_buffer(value)
        send_message(_u().GetDlgItem(dlg, control), WM_SETTEXT, 0, ctypes.addressof(buf))

    def _answer(self, dlg: int, fill: Callable[[], None]) -> None:
        """Fill in the dialog and press OK; on any failure (or a stop) cancel it instead."""
        try:
            fill()
        except BaseException:
            self._cancel(dlg)
            raise
        _u().PostMessageW(dlg, WM_COMMAND, IDOK, 0)
        self._closed(dlg)

    def colour(self, slot: int, rgb: RGB) -> None:
        """Make Color 1 or Color 2 exactly ``rgb``, through Edit colors (Red, Green, Blue, OK)."""
        self._go_on()
        self.press(self.element("Color 1" if slot == 1 else "Color 2"))
        self.press(self.element("Edit colors"))
        dlg = self._dialog(706)

        def fill() -> None:
            for control, value in zip((706, 707, 708), rgb):
                self._set_text(dlg, control, str(int(value)))

        self._answer(dlg, fill)

    # -- the canvas
    def status_parts(self) -> list[str]:
        bar = self.root.FindFirst(self.U.TreeScope_Descendants, self.auto.CreatePropertyCondition(
            self.U.UIA_AutomationIdPropertyId, "59393"))
        if bar is None:
            return []
        kids = bar.FindAll(self.U.TreeScope_Children, self.auto.CreateTrueCondition())
        return [str(kids.GetElement(i).CurrentName or "") for i in range(kids.Length)]

    def canvas_size(self) -> tuple[int, int]:
        """The picture's size from the status bar ("768 × 432px")."""
        for text in reversed(self.status_parts()[2:]):
            m = re.search(r"(\d+)\D{1,4}?(\d+)", text.replace("‏", ""))
            if m and "," not in text:
                return int(m.group(1)), int(m.group(2))
        raise PaintError("the size of Paint's picture could not be read")

    def zoom(self) -> float:
        for h in _windows(self.win.status):
            if _class(h) == "Static" and _text(h).strip().endswith("%"):
                try:
                    return float(_text(h).strip().rstrip("%").replace(",", ".")) / 100
                except ValueError:
                    break
        return 1.0

    def zoom_out(self) -> bool:
        self._go_on()
        for h in _windows(self.win.status):
            if _class(h) == "Button" and _u().GetDlgCtrlID(h) == 53252:  # "Zoom out"
                send_message(h, BM_CLICK, 0, 0)
                return True
        return False

    def probe(self, at: tuple[int, int]) -> tuple[int, int] | None:
        """The picture pixel under canvas window point ``at``, as Paint's status bar shows it while the
        (rectangular) selection tool is pressed there without moving (which selects nothing)."""
        self._go_on()
        if self.area_mode != "rect":
            self.choose("Select", "Rectangular selection", 2)
            self.area_mode = "rect"
        canvas = self.win.canvas
        post_message(canvas, WM_MOUSEMOVE, 0, lparam(*at))
        post_message(canvas, WM_LBUTTONDOWN, MK_LBUTTON, lparam(*at))
        post_message(canvas, WM_MOUSEMOVE, MK_LBUTTON, lparam(*at))
        try:
            deadline = time.monotonic() + 0.6
            while time.monotonic() < deadline:
                for text in self.status_parts()[:2]:
                    m = re.search(r"(-?\d+)\s*,\s*(-?\d+)", text)
                    if m:
                        return int(m.group(1)), int(m.group(2))
                time.sleep(0.01)
            return None
        finally:
            post_message(canvas, WM_LBUTTONUP, 0, lparam(*at))

    def resize(self, width: int, height: int) -> None:
        """Resize the picture through Paint's Resize dialog (in pixels, not keeping its proportions)."""
        self._go_on()
        u = _u()
        self.press(self.element("Resize"))
        dlg = self._dialog(1019)

        def fill() -> None:
            send_message(u.GetDlgItem(dlg, 1102), BM_CLICK, 0, 0)  # By: Pixels
            keep = u.GetDlgItem(dlg, 1100)
            if keep and send_message(keep, BM_GETCHECK, 0, 0) == 1:
                send_message(keep, BM_CLICK, 0, 0)  # Maintain aspect ratio: off
            self._set_text(dlg, 1019, str(int(width)))
            self._set_text(dlg, 1020, str(int(height)))

        self._answer(dlg, fill)


# --------------------------------------------------------------------------- the whole job

@dataclass
class LiveReport:
    ok: bool = False
    reason: str = ""  # why the live route stopped or could not start (for the model)
    started: bool = False  # Voxling started Paint
    stopped: bool = False  # cancelled part way, or the user took over
    took_over: bool = False  # stopped because the user used the mouse or keyboard
    resized: bool = False  # the canvas was resized to the picture
    canvas: tuple[int, int] = (0, 0)  # Paint's picture size
    area: tuple[int, int, int, int] = (0, 0, 0, 0)  # where the drawing went: x, y, width, height
    ops: int = 0
    done: int = 0
    colour_changes: int = 0
    seconds: float = 0.0
    hwnd: int = 0
    # The canvas, read back at the end: True, it shows what was planned; False, it does not (``wrong`` says what);
    # None, it was not or could not be read.
    as_planned: bool | None = None
    wrong: str = ""
    redrawn: bool = False  # it was not as planned the first time, so it was painted over and drawn again
    print: bytes = b""  # of the canvas as Voxling left it (``fingerprint``)


LOOK_S = 1.5  # how long Paint may take to show the last of a drawing, before what is there is taken for the end
REDRAW_S = 40.0  # a picture that took longer than this is not drawn a second time by itself


def fingerprint(win: PaintWindow) -> bytes:
    """Stands for exactly what the canvas window shows now; b"" when it cannot be read."""
    import hashlib

    try:
        shot = capture(win.canvas)
    except Exception:  # noqa: BLE001 - not read is not known
        return b""
    return b"" if shot is None else hashlib.sha256(repr(shot.size).encode() + shot.tobytes()).digest()


def _com_start() -> bool:
    """COM on this thread (multithreaded); True when this call started it (stop it afterwards)."""
    import comtypes

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        return True
    except OSError:  # RPC_E_CHANGED_MODE: already in an apartment, which UI Automation works in too
        return False


def _canvas_shot(win: PaintWindow, geo: Geometry, size: tuple[int, int]) -> Any:
    """The part of Paint's picture that shows, from its top left corner, as a Pillow image; None: it can't be read."""
    shot = capture(win.hwnd)
    if shot is None:
        return None
    u = _u()
    origin = wt.POINT(0, 0)
    u.ClientToScreen(win.canvas, ctypes.byref(origin))
    left, top, _r, _b = _rect(win.hwnd)
    cw, ch = _rect(win.canvas, client=True)[2:]
    x1, y1 = origin.x - left + int(geo.ox) + 1, origin.y - top + int(geo.oy) + 1
    x2 = origin.x - left + min(cw, int(geo.ox + size[0] * geo.zoom)) - 1
    y2 = origin.y - top + min(ch, int(geo.oy + size[1] * geo.zoom)) - 1
    return None if x2 - x1 < 4 or y2 - y1 < 4 else shot.crop((x1 - 1, y1 - 1, x2, y2))


def _blank(win: PaintWindow, geo: Geometry, size: tuple[int, int]) -> RGB | None:
    """The one colour Paint's picture is, if it is all one colour (a new picture); else None."""
    import numpy as np

    shot = _canvas_shot(win, geo, size)
    if shot is None:
        return None
    arr = np.asarray(shot)[1::2, 1::2]
    first = arr[0, 0]
    if (arr == first).all():
        return tuple(int(v) for v in first)  # type: ignore[return-value]
    return None


def _fit(picture: tuple[int, int], room: tuple[float, float]) -> tuple[int, int]:
    pw, ph = max(1, picture[0]), max(1, picture[1])
    k = min(room[0] / pw, room[1] / ph, 1.0)
    return max(16, int(pw * k)), max(16, int(ph * k))


def _geometry(ribbon: Ribbon, win: PaintWindow, size: tuple[int, int]) -> Geometry:
    """Where the picture is in the canvas window: zoomed out until it all shows, then found exactly
    by pressing the selection tool at two points and reading the status bar."""
    zoom = ribbon.zoom()
    cw, ch = _rect(win.canvas, client=True)[2:]
    for _ in range(6):
        if size[0] * zoom + 2 * CANVAS_MARGIN <= cw and size[1] * zoom + 2 * CANVAS_MARGIN <= ch:
            break
        if not ribbon.zoom_out():
            break
        time.sleep(0.15)
        zoom = ribbon.zoom()
    geo = Geometry(CANVAS_MARGIN, CANVAS_MARGIN, zoom)
    near = (CANVAS_MARGIN + 3, CANVAS_MARGIN + 3)
    far = (int(CANVAS_MARGIN + min(size[0] * zoom * 0.8, 400)), int(CANVAS_MARGIN + min(size[1] * zoom * 0.8, 300)))
    a, b = ribbon.probe(near), ribbon.probe(far)
    if a is not None:
        if b is not None and b[0] - a[0] > 20 and b[1] - a[1] > 20:
            zx, zy = (far[0] - near[0]) / (b[0] - a[0]), (far[1] - near[1]) / (b[1] - a[1])
            if abs(zx - zoom) > 0.05 * zoom and abs(zx - zy) < 0.05 * zx:
                zoom = zx
        geo = Geometry(near[0] - a[0] * zoom, near[1] - a[1] * zoom, zoom)
    return geo


def _paced(ops: list[Op], pace: Pace, zoom: float, budget_s: float) -> Pace:
    """``pace``, with brush strokes sped up when drawing them all at that pace would take longer than
    ``budget_s`` (at most four times faster)."""
    steps = 0.0
    for op in ops:
        if op.tool == "brush":
            steps += sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(op.path, op.path[1:])) * zoom \
                / pace.step_px + len(op.path)
    other = 0.04 * len(ops)  # ribbon, colours, selections
    if steps * pace.move_s + other <= budget_s or steps == 0:
        return pace
    k = max(0.25, (budget_s - other) / (steps * pace.move_s)) if budget_s > other else 0.25
    return Pace(pace.move_s * k, pace.step_px, pace.area_s, pace.area_step_px, pace.run_s * k)


def _setup(ribbon: Ribbon, ops: list[Op], check: Callable[[], None] = lambda: None) -> str:
    """Solid fill and no outline for the shape tools, the plain Brush; returns the tool left chosen.
    ``check`` runs before each step (it raises to stop)."""
    tool = ""
    if any(op.tool in ("rect", "oval") for op in ops):
        check()
        ribbon.tool("rect")
        check()
        ribbon.choose("Outline", "No outline")
        check()
        ribbon.choose("Fill", "Solid color")
        tool = "rect"
    if any(op.tool == "brush" for op in ops):
        check()
        ribbon.choose("Brushes", "Brush", 2)
        tool = "brush"
    return tool


def _ground(area: tuple[int, int, int, int], colour: RGB) -> Op:
    """The picture's own background, over all of its area."""
    x, y, w, h = area
    return Op("rect", tuple(colour), [(x, y), (x + w - 1, y + h - 1)], group=-1,  # type: ignore[arg-type]
              bbox=(x, y, x + w, y + h))


def _look_back(report: LiveReport, win: PaintWindow, geo: Geometry, ops: list[Op], background: RGB) -> None:
    """Does the canvas show what was drawn? Paint may still be drawing the last of it: it is looked at until it does,
    for a moment."""
    until = time.monotonic() + LOOK_S
    while True:
        try:
            shot = _canvas_shot(win, geo, report.canvas)
            wrong = None if shot is None else compare(shot, ops, report.canvas, report.area, background, geo.zoom)
        except Exception:  # noqa: BLE001 - a reading that fails proves nothing, and never fails the drawing
            log.warning("the drawing in Paint could not be read back", exc_info=True)
            wrong = None
        report.as_planned, report.wrong = (None, "") if wrong is None else (not wrong, wrong)
        if not wrong or time.monotonic() >= until:
            return
        time.sleep(min(0.25, LOOK_S))


def run_live(picture: tuple[int, int], make_parts: Callable[[int, int], tuple[list[Part], RGB]], *,
             program: str, stop: threading.Event, pace: Pace | None = None, new_picture: bool | None = None,
             activate: Callable[[int], Any] | None = None, on_window: Callable[[int], Any] | None = None,
             hwnd: int | None = None, budget_s: float = 45.0, watch: InputWatch | None = None) -> LiveReport:
    """Draw a picture in classic Paint: the Paint window in front (or a new one, started from
    ``program``); a new, blank picture is resized to the picture's proportions (unless ``new_picture``
    is False), a picture with something on it gets the drawing fitted inside it. ``make_parts(w, h)``
    gives the parts at that size and the picture's background colour. ``hwnd``: draw in that Paint
    window only. ``budget_s``: roughly how long the strokes may take (they speed up to fit).

    It stops (``report.stopped``) as soon as ``stop`` is set, at every step from finding Paint on, or
    when the user uses the mouse or keyboard after Paint is brought to the front (``watch``, by default
    an ``InputWatch``; ``report.took_over``). The mouse button is always let go of."""
    report = LiveReport()
    started = _com_start()
    painter: Painter | None = None
    ribbon: Ribbon | None = None
    watch = watch if watch is not None else InputWatch()

    def check() -> None:
        if stop.is_set():
            raise Stopped
        if watch():
            raise TookOver

    try:
        win = classic(hwnd) if hwnd else find_paint()
        if win is None and hwnd:
            raise PaintError("that window is not classic Paint")
        if win is not None and hwnd and not drivable(win.hwnd, minimised_ok=True):
            raise PaintError("that Paint window cannot be drawn in (it may be running as administrator, or "
                             "on another desktop)")
        check()
        if win is None:
            if not program:
                raise PaintError("classic Paint (mspaint.exe) is not on this PC")
            win = start_paint(program, stop=stop)
            check()
            if win is None:
                raise PaintError("classic Paint did not open (Windows 11's new Paint cannot be drawn in this way)")
            report.started = True
        report.hwnd = win.hwnd
        if on_window is not None:
            on_window(win.hwnd)
        u = _u()
        if u.IsIconic(win.hwnd):
            u.ShowWindow(win.hwnd, 9)  # SW_RESTORE
        if activate is not None:
            activate(win.hwnd)
        watch.arm()  # from here on, input is the user's (bringing Paint to the front may inject some)
        check()
        ribbon = Ribbon(win)
        ribbon.stop = stop
        deadline = time.monotonic() + (8.0 if report.started else 1.5)
        home = False
        while True:  # a new Paint builds its ribbon after its window shows
            check()
            try:
                ribbon.element("Pencil")
                ribbon.element("Edit colors")
                break
            except PaintError:
                if time.monotonic() > deadline:
                    raise PaintError("Paint's ribbon is not showing its Home tab (it may be minimised or "
                                     "Paint may be in another language)") from None
                ribbon._found.clear()
                if not home:  # the View tab may be showing
                    try:
                        ribbon.press(ribbon.element("Home"))
                        home = True
                    except PaintError:
                        pass
                    ribbon._found.clear()
                time.sleep(0.2)
        size = ribbon.canvas_size()
        check()
        geo = _geometry(ribbon, win, size)
        check()
        blank = _blank(win, geo, size)
        if blank is None and new_picture:  # asked for a new picture: clear this one (Select all, Delete)
            check()
            ribbon.choose("Select", "Select all", 2)
            ribbon.area_mode = ""
            post_message(win.canvas, WM_KEYDOWN, VK_DELETE, 0x01530001)
            post_message(win.canvas, WM_KEYUP, VK_DELETE, 0xC1530001)
            time.sleep(0.2)
            blank = _blank(win, geo, size)
        if blank is not None and new_picture is not False:
            cw, ch = _rect(win.canvas, client=True)[2:]
            room = ((cw - 2 * geo.ox - 12) / geo.zoom, (ch - 2 * geo.oy - 12) / geo.zoom)
            want = _fit(picture, room)
            if abs(want[0] - size[0]) > 2 or abs(want[1] - size[1]) > 2:
                for _ in range(4):  # Paint resizes by at most 500 % at a time
                    check()
                    step = (min(want[0], size[0] * 4.9), min(want[1], size[1] * 4.9))
                    ribbon.resize(int(step[0]), int(step[1]))
                    time.sleep(0.1)
                    size = ribbon.canvas_size()
                    if size == want or step == want:
                        break
                report.resized = True
                check()
                geo = _geometry(ribbon, win, size)
            area = (0, 0, size[0], size[1])
        else:  # something is on it: the drawing goes in the middle, as large as fits
            k = min(size[0] / max(1, picture[0]), size[1] / max(1, picture[1]))
            w, h = max(8, min(size[0], int(picture[0] * k))), max(8, min(size[1], int(picture[1] * k)))
            area = ((size[0] - w) // 2, (size[1] - h) // 2, w, h)
        report.canvas, report.area = size, area
        check()
        parts, background = make_parts(area[2], area[3])
        ops = plan(parts, area)
        if blank is None or tuple(blank) != tuple(background):  # the picture's own background first
            ops.insert(0, _ground(area, background))
        merge_colours(ops)
        ops = schedule(ops)
        report.ops = len(ops)
        check()
        pace = _paced(ops, pace or Pace(), geo.zoom, budget_s)
        begun = time.monotonic()
        while True:
            painter = Painter(win.canvas, ribbon, post_message, geo, pace, stop, bounds=size, interrupted=watch)
            painter.state.tool = _setup(ribbon, ops, check)
            try:
                painter.run(ops)
            finally:
                report.seconds = round(time.monotonic() - begun, 1)
                if painter.state.tool in ("rect", "oval", "area") and not stop.is_set() and not watch():
                    try:  # the last shape is still being edited (handles round it): another tool settles it
                        ribbon.tool("brush")
                    except Exception:  # noqa: BLE001
                        log.debug("could not settle the last shape", exc_info=True)
            _look_back(report, win, geo, ops, background)
            if report.as_planned is not False or report.redrawn or report.seconds > REDRAW_S:
                break
            # Only Voxling's own drawing is painted over: its area was blank, or has the picture's own background.
            log.info("the drawing in Paint is not as planned (%s); it is drawn once more", report.wrong)
            check()
            report.redrawn = True
            if not (ops and ops[0].group == -1):
                ops = [_ground(area, background), *ops]
                report.ops = len(ops)
        report.print = fingerprint(win)
        report.ok = True
    except TookOver:
        report.stopped = report.took_over = True
        report.reason = "the user took over the mouse or keyboard"
    except Stopped:
        report.stopped = True
        report.reason = "stopped"
    except PaintError as exc:
        report.reason = str(exc)
    except Exception as exc:  # noqa: BLE001 - COM and Win32 errors: the caller falls back
        log.warning("drawing in Paint failed", exc_info=True)
        report.reason = f"Paint could not be driven ({type(exc).__name__})"
    finally:
        if painter is not None:
            painter.release()
            report.done, report.colour_changes = painter.done, painter.colour_changes
        painter = ribbon = None  # its COM objects go before COM does
        if started:
            import comtypes

            try:
                comtypes.CoUninitialize()
            except OSError:
                pass
    return report
