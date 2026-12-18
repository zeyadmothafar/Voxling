"""Liquid glass: the material every Vayke surface is made of.

A glass surface shows the desktop behind it: captured, blurred, made a little
more vivid, bent at a thick lens rim, lit along the top-left edge and shaded
along the bottom. Windows offers no such material to a Qt widget (acrylic is
square-cornered on Windows 10 and Mica is Windows 11 only), so Vayke makes its
own, from what is on screen around or behind each pane. Two ways, by whether
the user's screenshots may show Vayke (``vayke.win.capture.own_windows_shown``,
Settings > General > "Let screenshots show Vayke", on by default):

* **ambient** (screenshots show Vayke): the window stays capturable, so the
  screen under it is the window itself. Instead a thin ring of screen just
  outside the window is captured and the pane's area is filled in from it
  (``ambient_behind``): the colours and light of what is around, under the
  same blur and tint. Never excludes anything, so a screenshot or a screen
  recording always shows Vayke.
* **live** (the setting is off): the window is hidden from capture
  (``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``), so a capture of the
  screen under it returns what is *behind* it, even while it shows. It is
  also hidden from every screenshot and from screen sharing.

Before Windows 10 2004 hiding gives a black box (``WDA_MONITOR``), so the
glass is ambient there too.

Three pieces:

* ``render_glass`` turns "what is behind" into the finished material, as an
  image. Pure: no window, no screen, easy to test and to snapshot.
* ``Backdrop`` keeps a widget supplied with fresh material while it is visible
  (a small worker thread grabs and renders at a few frames a second and only
  reports when something changed).
* ``ambient_behind`` makes "what is behind" from the screen around a window.
* ``paint_glass`` / ``paint_shadow`` are what a widget calls from
  ``paintEvent``.

Without a backdrop (capture not possible, offscreen tests, ``VAYKE_NO_GPU``)
the same calls paint frosted glass with no see-through: same shape, same
light, opaque enough to read on.

Levels, by how much of the desktop shows through:

* ``thin``     the orb, captions, pills. The most see-through.
* ``regular``  the Ask panel, menus, cards that float.
* ``thick``    reading surfaces: settings content, history. Nearly opaque.
"""
from __future__ import annotations

import functools
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageEnhance, ImageFilter
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

log = logging.getLogger("vayke.glass")

__all__ = [
    "LEVELS",
    "GlassSpec",
    "Backdrop",
    "render_glass",
    "paint_glass",
    "paint_inner",
    "paint_shadow",
    "hidden_from_capture",
    "capture_mode",
    "ambient_behind",
    "squircle",
    "tint_alpha",
    "shadow_margin",
]


@dataclass(frozen=True)
class GlassSpec:
    """How one level of glass is made. Lengths are logical px (scaled by dpr)."""

    name: str
    blur: float  # blur radius of the body
    vivid: float  # colour boost of what shows through (1 = unchanged)
    min_tint: float  # the least tint, over a backdrop that already suits the theme
    max_tint: float  # the most tint, over a backdrop that fights the theme
    rim: float  # width of the lens rim
    rim_zoom: float  # how much the rim magnifies what is behind it
    frosted: float  # opacity of the fallback when there is no backdrop


LEVELS: dict[str, GlassSpec] = {
    "thin": GlassSpec("thin", blur=16, vivid=1.55, min_tint=0.26, max_tint=0.66, rim=7, rim_zoom=1.14, frosted=0.86),
    "regular": GlassSpec("regular", blur=26, vivid=1.45, min_tint=0.46, max_tint=0.80, rim=9, rim_zoom=1.10, frosted=0.94),
    "thick": GlassSpec("thick", blur=34, vivid=1.30, min_tint=0.80, max_tint=0.92, rim=10, rim_zoom=1.06, frosted=0.98),
}

# The tint is the theme's glass colour. Light glass is milk, dark glass is ink.
TINT_LIGHT = (250, 251, 255)
TINT_DARK = (14, 17, 24)
# What the finished surface must reach so body text holds 4.5:1 on it.
TARGET_LUMA_LIGHT = 0.80
TARGET_LUMA_DARK = 0.17

SHADOW_BLUR = 30  # logical px
SHADOW_DROP = 12


def shadow_margin() -> int:
    """Logical px a window must leave around a glass panel for its shadow."""
    return SHADOW_BLUR + SHADOW_DROP + 2


# --------------------------------------------------------------------------- shape


def squircle(rect: QRectF, radius: float) -> QPainterPath:
    """A rounded rectangle with continuous corners (no visible join where the curve meets the side).

    A plain arc corner changes curvature abruptly; on glass, where the rim
    highlight follows the outline, that join shows. Each corner here is a
    cubic that eases in and out, the way a superellipse does.
    """
    r = max(0.0, min(radius, rect.width() / 2, rect.height() / 2))
    path = QPainterPath()
    if r <= 0.5:
        path.addRect(rect)
        return path
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    e = min(r * 1.28, rect.width() / 2, rect.height() / 2)  # how far along the side the corner starts
    k = e * 0.36  # control distance from the corner: smaller is squarer
    path.moveTo(x0 + e, y0)
    path.lineTo(x1 - e, y0)
    path.cubicTo(x1 - k, y0, x1, y0 + k, x1, y0 + e)
    path.lineTo(x1, y1 - e)
    path.cubicTo(x1, y1 - k, x1 - k, y1, x1 - e, y1)
    path.lineTo(x0 + e, y1)
    path.cubicTo(x0 + k, y1, x0, y1 - k, x0, y1 - e)
    path.lineTo(x0, y0 + e)
    path.cubicTo(x0, y0 + k, x0 + k, y0, x0 + e, y0)
    path.closeSubpath()
    return path


# --------------------------------------------------------------------------- the material


def _luma_range(img: Image.Image) -> tuple[float, float]:
    """(darkest, lightest) region of an image, 0..1, ignoring specks."""
    small = img.convert("L").resize((8, 8), Image.Resampling.BOX)
    values = sorted(small.tobytes())  # one byte per pixel in mode L
    return values[6] / 255.0, values[-7] / 255.0  # about the 10th and 90th percentile


def tint_alpha(spec: GlassSpec, dark: bool, darkest: float, lightest: float) -> float:
    """How much tint the glass needs so text stays readable over this backdrop.

    Light glass must end up light even over a black window; dark glass must end
    up dark even over a white page. Over a friendly backdrop it stays clear.
    """
    if dark:
        tint, target, worst = 0.065, TARGET_LUMA_DARK, lightest
        need = 0.0 if worst <= target else (worst - target) / max(1e-3, worst - tint)
    else:
        tint, target, worst = 0.98, TARGET_LUMA_LIGHT, darkest
        need = 0.0 if worst >= target else (target - worst) / max(1e-3, tint - worst)
    return max(spec.min_tint, min(spec.max_tint, need))


def _to_qimage(img: Image.Image, dpr: float) -> QImage:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "BGRA")
    q = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_ARGB32).copy()
    q.setDevicePixelRatio(dpr)
    return q


def _soften(behind: Image.Image, blur_px: float, vivid: float) -> Image.Image:
    """Blur by shrinking, blurring and growing back: the cost stays flat as the blur grows."""
    factor = max(1, int(blur_px // 4))
    small = behind.reduce(factor) if factor > 1 else behind
    small = small.filter(ImageFilter.GaussianBlur(max(0.6, blur_px / factor)))
    if abs(vivid - 1.0) > 0.01:
        small = ImageEnhance.Color(small).enhance(vivid)
    return small.resize(behind.size, Image.Resampling.BICUBIC) if factor > 1 else small


def render_glass(
    behind: Image.Image | None,
    width: int,
    height: int,
    radius: float,
    *,
    level: str = "regular",
    dark: bool = False,
    dpr: float = 1.0,
    accent: QColor | None = None,
) -> QImage:
    """The finished glass for a ``width`` x ``height`` logical-px surface.

    ``behind`` is what is on screen under the surface, in physical px (any
    size; it is fitted). ``None`` gives frosted glass. ``accent`` lends the
    glass a faint colour of its own (the orb uses it).
    """
    spec = LEVELS.get(level, LEVELS["regular"])
    pw, ph = max(1, round(width * dpr)), max(1, round(height * dpr))
    out = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.GlobalColor.transparent)
    rect = QRectF(0, 0, width, height)
    shape = squircle(rect, radius)
    tint_rgb = TINT_DARK if dark else TINT_LIGHT

    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.setClipPath(shape)

    if behind is not None:
        if behind.size != (pw, ph):
            behind = behind.resize((pw, ph), Image.Resampling.BILINEAR)
        behind = behind.convert("RGB")
        body = _soften(behind, spec.blur * dpr, spec.vivid)
        alpha = tint_alpha(spec, dark, *_luma_range(body))
        p.drawImage(rect, _to_qimage(body, dpr))

        # The lens rim: glass is thick at its edge and bends what is behind it.
        # Inside a ring along the outline, show the backdrop sharper and
        # magnified about the centre, which reads as refraction.
        rim_w = min(spec.rim, width / 4, height / 4)
        if rim_w >= 2:
            ring = QPainterPath(shape)
            ring = ring.subtracted(squircle(rect.adjusted(rim_w, rim_w, -rim_w, -rim_w), max(0.0, radius - rim_w)))
            lens = _soften(behind, max(2.0, spec.blur * dpr * 0.22), spec.vivid * 1.08)
            zoom = spec.rim_zoom
            grown = QRectF(
                rect.center().x() - rect.width() * zoom / 2,
                rect.center().y() - rect.height() * zoom / 2,
                rect.width() * zoom,
                rect.height() * zoom,
            )
            p.save()
            p.setClipPath(ring)
            p.setOpacity(0.78)
            p.drawImage(grown, _to_qimage(lens, dpr))
            p.restore()
    else:
        alpha = spec.frosted
        p.fillRect(rect, QColor(118, 124, 138) if dark else QColor(206, 212, 224))

    p.fillRect(rect, QColor(*tint_rgb, round(alpha * 255)))

    if accent is not None:
        wash = QRadialGradient(QPointF(width * 0.5, height * 0.62), max(width, height) * 0.75)
        a = QColor(accent)
        a.setAlphaF(0.20 if dark else 0.14)
        wash.setColorAt(0.0, a)
        a.setAlphaF(0.0)
        wash.setColorAt(1.0, a)
        p.fillRect(rect, wash)

    # Light from the top left: a soft sheen over the upper part of the pane.
    sheen = QLinearGradient(0, 0, 0, min(height, 150.0))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 30 if dark else 96))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, sheen)
    # And its echo at the bottom, where light gathers inside thick glass.
    caustic = QRadialGradient(QPointF(width * 0.5, height + height * 0.10), max(40.0, width * 0.62))
    caustic.setColorAt(0.0, QColor(255, 255, 255, 22 if dark else 60))
    caustic.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, caustic)

    p.setClipping(False)
    _paint_edges(p, rect, radius, dark)
    p.end()
    return out


def _paint_edges(p: QPainter, rect: QRectF, radius: float, dark: bool) -> None:
    """The specular edge: bright where the light hits (top left), dim where it leaves."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Outer hairline: separates glass from a backdrop of the same brightness.
    p.setPen(QPen(QColor(0, 0, 0, 70 if dark else 34), 1.0))
    p.drawPath(squircle(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius))
    # Inner highlight, strongest at the top left.
    inner = rect.adjusted(1.5, 1.5, -1.5, -1.5)
    light = QLinearGradient(inner.topLeft(), inner.bottomRight())
    light.setColorAt(0.00, QColor(255, 255, 255, 150 if dark else 235))
    light.setColorAt(0.35, QColor(255, 255, 255, 40 if dark else 120))
    light.setColorAt(0.70, QColor(255, 255, 255, 14 if dark else 50))
    light.setColorAt(1.00, QColor(255, 255, 255, 60 if dark else 150))
    p.setPen(QPen(light, 1.2))
    p.drawPath(squircle(inner, max(0.0, radius - 1.5)))


# --------------------------------------------------------------------------- what is around

IntBox = tuple[int, int, int, int]  # x, y, w, h in physical px

AMBIENT_RING = 10  # logical px of screen sampled on each side of a window for ambient glass


def _covered(span: tuple[int, int], fixed: tuple[int, int], bounds: list[IntBox] | None, horizontal: bool) -> Any:
    """Which pixels along a strip lie on a display: a bool array over ``span``. A strip runs along
    x (``horizontal``) or y over ``span`` and covers ``fixed`` across."""
    import numpy as np

    lo, hi = span
    ok = np.zeros(max(0, hi - lo), dtype=bool)
    if bounds is None:
        ok[:] = True
        return ok
    f0, f1 = fixed
    for bx, by, bw, bh in bounds:
        a0, a1, c0, c1 = (bx, bx + bw, by, by + bh) if horizontal else (by, by + bh, bx, bx + bw)
        if c0 <= f0 and f1 <= c1:  # the strip's whole thickness is on this display
            s0, s1 = max(lo, a0), min(hi, a1)
            if s1 > s0:
                ok[s0 - lo:s1 - lo] = True
    return ok


def _profile(strip: Any, ok: Any, axis: int, smooth: int) -> Any:
    """A strip's mean colour along its length (``axis`` is the thickness), smoothed; None when no
    part of it is on a display. Parts off every display are filled from their neighbours."""
    import numpy as np

    if strip.size == 0 or not ok.any():
        return None
    line = strip.astype(np.float32).mean(axis=axis)  # (length, 3)
    if not ok.all():
        idx = np.arange(line.shape[0])
        for c in range(3):
            line[:, c] = np.interp(idx, idx[ok], line[ok, c])
    k = max(1, min(int(smooth), line.shape[0]))
    if k > 1:
        pad = np.pad(line, ((k // 2, k - 1 - k // 2), (0, 0)), mode="edge")
        csum = np.cumsum(np.pad(pad, ((1, 0), (0, 0))), axis=0)
        line = (csum[k:] - csum[:-k]) / k
    return line


def _stretch(line: Any, n: int) -> Any:
    import numpy as np

    if line.shape[0] == n:
        return line.astype(np.float32)
    src = np.linspace(0.0, 1.0, line.shape[0])
    dst = np.linspace(0.0, 1.0, n)
    return np.stack([np.interp(dst, src, line[:, c]) for c in range(3)], axis=1).astype(np.float32)


def ambient_behind(grab: Any, inner: IntBox, avoid: IntBox, bounds: list[IntBox] | None = None,
                   ring: int = AMBIENT_RING) -> Image.Image | None:
    """What is probably behind ``inner``, made only from the screen around it (physical px).

    ``avoid`` holds ``inner`` and everything of Vayke's drawn near it (the whole
    window, its shadow): the screen there may show Vayke itself, so it is never
    used. One grab takes ``avoid`` plus ``ring`` px around it; the four strips
    just outside ``avoid``, level with ``inner``, give a colour profile per side,
    and the area of ``inner`` is filled in between them (a Coons patch: each side
    exact at its edge, blended across). Strip parts that are off every display
    in ``bounds`` are left out; a missing side borrows the opposite one. None
    when no side is on a display. ``grab(x, y, w, h)`` returns a PIL image.
    """
    import numpy as np

    ix, iy, iw, ih = (int(v) for v in inner)
    ax, ay, aw, ah = (int(v) for v in avoid)
    # avoid must hold inner
    x0, y0 = min(ax, ix), min(ay, iy)
    x1, y1 = max(ax + aw, ix + iw), max(ay + ah, iy + ih)
    ax, ay, aw, ah = x0, y0, x1 - x0, y1 - y0
    ring = max(2, int(ring))
    if iw < 2 or ih < 2:
        return None
    gx, gy, gw, gh = ax - ring, ay - ring, aw + 2 * ring, ah + 2 * ring
    img = grab(gx, gy, gw, gh)
    if img is None:
        return None
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.size != (gw, gh):
        img = img.resize((gw, gh), Image.Resampling.BILINEAR)
    c0, c1 = ix - gx, ix - gx + iw
    r0, r1 = iy - gy, iy - gy + ih

    def strip(box: IntBox) -> Any:  # only the strips become arrays, never the whole grab
        return np.asarray(img.crop(box))

    sx, sy = max(3, iw // 6), max(3, ih // 6)
    top = _profile(strip((c0, 0, c1, ring)), _covered((ix, ix + iw), (ay - ring, ay), bounds, True), 0, sx)
    bottom = _profile(strip((c0, gh - ring, c1, gh)),
                      _covered((ix, ix + iw), (ay + ah, ay + ah + ring), bounds, True), 0, sx)
    left = _profile(strip((0, r0, ring, r1)), _covered((iy, iy + ih), (ax - ring, ax), bounds, False), 1, sy)
    right = _profile(strip((gw - ring, r0, gw, r1)),
                     _covered((iy, iy + ih), (ax + aw, ax + aw + ring), bounds, False), 1, sy)
    sides = [p for p in (top, bottom, left, right) if p is not None]
    if not sides:
        return None
    mean = np.mean([p.mean(axis=0) for p in sides], axis=0).astype(np.float32)
    top = top if top is not None else bottom
    bottom = bottom if bottom is not None else top
    left = left if left is not None else right
    right = right if right is not None else left
    # Worked out at a quarter of the size: the result is smooth, and it is blurred again anyway.
    sw, sh = max(2, iw // 4), max(2, ih // 4)
    top = _stretch(top, sw) if top is not None else np.tile(mean, (sw, 1))
    bottom = _stretch(bottom, sw) if bottom is not None else np.tile(mean, (sw, 1))
    left = _stretch(left, sh) if left is not None else np.tile(mean, (sh, 1))
    right = _stretch(right, sh) if right is not None else np.tile(mean, (sh, 1))
    u = np.linspace(0.0, 1.0, sw, dtype=np.float32)[None, :, None]
    v = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None, None]
    c00, c10 = (top[0] + left[0]) / 2, (top[-1] + right[0]) / 2
    c01, c11 = (bottom[0] + left[-1]) / 2, (bottom[-1] + right[-1]) / 2
    field = ((1 - v) * top[None] + v * bottom[None] + (1 - u) * left[:, None] + u * right[:, None]
             - ((1 - u) * (1 - v) * c00 + u * (1 - v) * c10 + (1 - u) * v * c01 + u * v * c11))
    small = Image.fromarray(np.clip(field, 0, 255).astype(np.uint8), "RGB")
    # Nearest is enough: the field is smooth (neighbouring cells differ by a level or so) and the
    # glass blurs it by 16 px or more; bilinear would cost as much as the whole render.
    return small.resize((iw, ih), Image.Resampling.NEAREST)


# --------------------------------------------------------------------------- shadow

_shadow_cache: dict[tuple[int, int, int, int, bool], QImage] = {}


def _shadow_image(width: int, height: int, radius: float, dpr: float, dark: bool) -> QImage:
    key = (width, height, round(radius), round(dpr * 100), dark)
    hit = _shadow_cache.get(key)
    if hit is not None:
        return hit
    m = shadow_margin()
    scale = 0.5 * dpr  # a shadow has no detail: build it at half size
    w, h = max(1, round((width + 2 * m) * scale)), max(1, round((height + 2 * m) * scale))
    mask = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    mask.fill(Qt.GlobalColor.transparent)
    p = QPainter(mask)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(scale, scale)
    p.fillPath(squircle(QRectF(m, m + SHADOW_DROP, width, height), radius), QColor(0, 0, 0, 255))
    p.end()
    ptr = mask.constBits()
    alpha = Image.frombuffer("RGBA", (w, h), bytes(ptr), "raw", "BGRA", mask.bytesPerLine(), 1).getchannel("A")
    alpha = alpha.filter(ImageFilter.GaussianBlur(SHADOW_BLUR * scale * 0.5))
    strength = 0.46 if dark else 0.26
    alpha = alpha.point(lambda v: int(v * strength))
    shadow = Image.merge("RGBA", (Image.new("L", (w, h), 6), Image.new("L", (w, h), 10), Image.new("L", (w, h), 22), alpha))
    q = _to_qimage(shadow, 1.0)
    if len(_shadow_cache) > 48:
        _shadow_cache.clear()
    _shadow_cache[key] = q
    return q


def paint_shadow(p: QPainter, rect: QRectF, radius: float, *, dark: bool = False, opacity: float = 1.0) -> None:
    """The soft shadow under a glass surface. Needs ``shadow_margin()`` of room around ``rect``."""
    dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
    img = _shadow_image(round(rect.width()), round(rect.height()), radius, dpr, dark)
    m = shadow_margin()
    p.save()
    p.setOpacity(p.opacity() * opacity)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.drawImage(rect.adjusted(-m, -m, m, m), img)
    p.restore()


# --------------------------------------------------------------------------- live backdrop


class Backdrop(QObject):
    """Keeps a glass surface supplied with what is behind it.

    ``Backdrop(widget, rect_fn, radius, level)`` watches the part of ``widget``
    that ``rect_fn()`` returns (widget coordinates). While the widget is
    visible a worker thread captures that part of the screen, renders the
    glass and emits ``changed`` when the result differs from the last one.
    ``image()`` is the newest render, or None before the first.

    ``mode`` is how (``capture_mode``): "live" captures under the widget (it is
    hidden from capture), "ambient" captures only the screen around its window
    and fills the pane in from that (``ambient_behind``), so the window stays in
    the user's screenshots. ``enabled`` is False when neither is possible, and
    the caller then paints frosted glass.
    """

    changed = Signal()

    def __init__(
        self,
        widget: QWidget,
        rect_fn: Any,
        radius: float,
        level: str = "regular",
        *,
        fps: float = 12.0,
        accent: QColor | None = None,
    ) -> None:
        super().__init__(widget)
        self._widget = widget
        self._rect_fn = rect_fn
        self.radius = radius
        self.level = level
        self.accent = accent
        self.dark = False
        self.enabled = True
        self.mode = "live"
        self._interval = 1.0 / max(1.0, fps)
        self._image: QImage | None = None
        self._lock = threading.Lock()
        # screen rect, logical size, dpr, then (ambient) the window's screen rect and the ring's width
        self._job: tuple | None = None
        # Each worker has its own stop and wake tokens: a worker that is still
        # finishing a frame when the window opens again must not see the new
        # worker's "go" and run on beside it (a thread and its GDI objects lost).
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._still = 0  # captures in a row that found nothing new (written by the worker)
        self._base_ms = max(40, int(self._interval * 1000))
        self._tick = QTimer(self)
        self._tick.setInterval(self._base_ms)
        self._tick.timeout.connect(self._post_job)
        # Destroyed with its widget: let the worker finish before the signal it emits goes.
        widget.destroyed.connect(self._teardown_for(self))

    def image(self) -> QImage | None:
        with self._lock:
            return self._image

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        # Capturing under a window that is not hidden from capture would capture
        # the glass itself, and the pane would fog over frame by frame: such a
        # window samples only the screen around it ("ambient").
        mode = capture_mode(self._widget)
        if mode == "frosted":
            self.enabled = False
            return
        self.mode = mode
        self._halt, self._wake = threading.Event(), threading.Event()
        self._still = 0
        self._tick.setInterval(self._base_ms)
        self._thread = threading.Thread(target=self._run, args=(self._halt, self._wake), name="vayke-glass", daemon=True)
        self._thread.start()
        self._tick.start()
        self._post_job()

    def recheck(self) -> None:
        """Start again if the way to capture changed (the screenshot setting was switched)."""
        if self._thread is None or not self.enabled:
            return
        if capture_mode(self._widget) != self.mode:
            self.stop()
            self.start()

    def stop(self) -> None:
        """Stop capturing. The worker ends on its own (it is not waited for: this runs as a window hides)."""
        self._tick.stop()
        self._halt.set()
        self._wake.set()
        self._thread = None

    def close(self, timeout: float = 1.0) -> None:
        """Stop and wait for the worker to finish (teardown)."""
        thread = self._thread
        self.stop()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    @staticmethod
    def _teardown_for(backdrop: "Backdrop"):
        # Holds the thread and its tokens, not the Backdrop: by the time the
        # widget's destroyed signal arrives the Backdrop's C++ half may be gone.
        def _teardown(*_args) -> None:
            thread, halt, wake = backdrop._thread, backdrop._halt, backdrop._wake
            halt.set()
            wake.set()
            if thread is not None and thread is not threading.current_thread():
                thread.join(1.0)

        return _teardown

    def refresh(self) -> None:
        """Ask for a fresh render now (after a move or a resize)."""
        self._still = 0
        if self._tick.interval() != self._base_ms:
            self._tick.setInterval(self._base_ms)
        self._post_job()

    def _pace(self) -> int:
        """The capture interval: the full rate while what is behind changes, slower
        and slower (to one a second) while it stays the same. A move, a resize or
        a change behind brings the full rate back."""
        return min(1000, self._base_ms << min(4, self._still // 12))

    def _post_job(self) -> None:
        w = self._widget
        if not w.isVisible() or w.window().isMinimized():
            return
        pace = self._pace()
        if self._tick.interval() != pace:
            self._tick.setInterval(pace)
        rect = self._rect_fn()
        if rect.width() < 2 or rect.height() < 2:
            return
        dpr = w.devicePixelRatioF()
        top_left = w.mapToGlobal(rect.topLeft().toPoint())
        origin = _physical_origin(w, top_left.x(), top_left.y(), dpr)
        if origin is None:
            return
        job = (
            origin[0], origin[1], round(rect.width() * dpr), round(rect.height() * dpr),
            round(rect.width()), round(rect.height()), dpr,
        )
        if self.mode == "ambient":
            win = w.window()
            frame = win.frameGeometry()
            corner = _physical_origin(win, frame.x(), frame.y(), dpr)
            if corner is None:
                return
            # Two px more: the window's own anti-aliased edge must not tint what is around it.
            avoid = (corner[0] - 2, corner[1] - 2, round(frame.width() * dpr) + 4, round(frame.height() * dpr) + 4)
            job += (avoid, max(4, round(AMBIENT_RING * dpr)))
        self._job = job
        self._wake.set()

    def _run(self, halt: threading.Event, wake: threading.Event) -> None:
        # The overlay's grabber, not mss: mss copies with CAPTUREBLT, which makes
        # Windows hide and re-show the mouse pointer around every copy, so the
        # pointer would flicker while a glass window is open.
        try:
            from .overlay_win32 import ScreenGrabber

            grabber = ScreenGrabber()
        except Exception:  # noqa: BLE001
            self.enabled = False
            return
        last_sig: bytes | None = None
        displays = _Displays()
        try:
            while not halt.is_set():
                wake.wait(1.0)
                wake.clear()
                job = self._job
                if job is None or halt.is_set():
                    continue
                started = time.monotonic()
                x, y, pw, ph, lw, lh, dpr = job[:7]
                try:
                    if len(job) > 7:
                        behind = ambient_behind(grabber.grab, (x, y, pw, ph), job[7], displays.boxes(), job[8])
                    else:
                        behind = grabber.grab(x, y, pw, ph)
                except Exception:  # noqa: BLE001 - a display change mid-grab; try again next tick
                    continue
                if behind is None:
                    continue
                if behind.mode != "RGB":
                    behind = behind.convert("RGB")
                sig = behind.resize((24, 24), Image.Resampling.BOX).tobytes() + bytes(str((lw, lh, self.dark, self.level)), "ascii")
                if sig == last_sig:
                    self._still += 1
                    continue
                last_sig = sig
                self._still = 0
                img = render_glass(behind, lw, lh, self.radius, level=self.level, dark=self.dark, dpr=dpr, accent=self.accent)
                if halt.is_set():
                    break  # stopped while rendering: the widget may be going
                with self._lock:
                    self._image = img
                self.changed.emit()
                spent = time.monotonic() - started
                if spent < self._interval:
                    halt.wait(self._interval - spent)
        except Exception:  # noqa: BLE001
            if not halt.is_set():
                log.warning("the glass backdrop stopped", exc_info=True)
                self.enabled = False
        finally:
            try:
                grabber.close()
            except Exception:  # noqa: BLE001
                pass


class _Displays:
    """Every display's physical rectangle, read again at most every two seconds (for ambient glass)."""

    def __init__(self) -> None:
        self._boxes: list[IntBox] | None = None
        self._read = 0.0

    def boxes(self) -> list[IntBox] | None:
        now = time.monotonic()
        if self._boxes is None or now - self._read > 2.0:
            self._read = now
            try:
                from .overlay_win32 import enum_monitors

                found = [(m.left, m.top, m.right - m.left, m.bottom - m.top) for m in enum_monitors()]
                self._boxes = found or None
            except Exception:  # noqa: BLE001
                self._boxes = None
        return self._boxes


def _physical_origin(widget: QWidget, gx: int, gy: int, dpr: float) -> tuple[int, int] | None:
    """Qt global (logical) point -> physical virtual-screen px, on a mixed-DPI desktop."""
    handle = widget.windowHandle()
    screen = handle.screen() if handle is not None else widget.screen()
    if screen is None:
        return None
    geo = screen.geometry()  # logical, origin in Qt's virtual desktop
    try:
        native = screen.nativeInterface()  # not on every platform
    except Exception:  # noqa: BLE001
        native = None
    ox, oy = _screen_physical_origin(screen, native)
    return ox + round((gx - geo.x()) * dpr), oy + round((gy - geo.y()) * dpr)


def _screen_physical_origin(screen: Any, native: Any) -> tuple[int, int]:
    """Top-left of a QScreen in physical virtual-screen px."""
    try:
        from .overlay_win32 import enum_monitors

        name = screen.name()
        monitors = enum_monitors()
        for m in monitors:
            if m.name and m.name == name:
                return m.left, m.top
        # Match by size when names do not line up (Qt 6.12 reports a model name).
        dpr = screen.devicePixelRatio()
        want = (round(screen.geometry().width() * dpr), round(screen.geometry().height() * dpr))
        same = [m for m in monitors if abs((m.right - m.left) - want[0]) <= 2 and abs((m.bottom - m.top) - want[1]) <= 2]
        if len(same) == 1:
            return same[0].left, same[0].top
    except Exception:  # noqa: BLE001
        pass
    geo = screen.geometry()
    dpr = screen.devicePixelRatio()
    return round(geo.x() * dpr), round(geo.y() * dpr)


def paint_glass(
    p: QPainter,
    rect: QRectF,
    radius: float,
    backdrop: Backdrop | None = None,
    *,
    level: str = "regular",
    dark: bool = False,
    accent: QColor | None = None,
    shadow: bool = True,
) -> None:
    """Paint a glass surface from a widget's ``paintEvent``.

    With a live ``backdrop`` whose render matches ``rect``'s size the desktop
    shows through; otherwise the glass is frosted.
    """
    if shadow:
        paint_shadow(p, rect, radius, dark=dark)
    img = backdrop.image() if backdrop is not None and backdrop.enabled else None
    if img is not None:
        size = img.deviceIndependentSize()
        if abs(size.width() - rect.width()) > 1.5 or abs(size.height() - rect.height()) > 1.5:
            img = None  # mid-resize: the frosted pane for a frame, never a stretched one
    if img is None:
        dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
        img = _frosted(round(rect.width()), round(rect.height()), radius, level, dark, dpr, accent)
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.drawImage(rect, img)
    p.restore()


_frosted_cache: dict[tuple, QImage] = {}


def _frosted(width: int, height: int, radius: float, level: str, dark: bool, dpr: float, accent: QColor | None) -> QImage:
    key = (width, height, round(radius), level, dark, round(dpr * 100), accent.rgba() if accent is not None else 0)
    hit = _frosted_cache.get(key)
    if hit is None:
        if len(_frosted_cache) > 32:
            _frosted_cache.clear()
        hit = _frosted_cache[key] = render_glass(None, width, height, radius, level=level, dark=dark, dpr=dpr, accent=accent)
    return hit


def paint_inner(
    p: QPainter,
    rect: QRectF,
    radius: float,
    *,
    dark: bool = False,
    strength: float = 1.0,
    accent: QColor | None = None,
) -> None:
    """Glass on glass: a control or card that sits inside a pane.

    A second live backdrop inside a pane would cost a capture for no visible
    gain, so inner glass is drawn as light: a faint fill that brightens the
    pane behind it, a top sheen and the same specular edge. ``strength`` runs
    from about 0.6 (resting) to 1.6 (hovered or pressed). ``accent`` fills it
    with colour instead (the primary button).
    """
    shape = squircle(rect, radius)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if accent is not None:
        body = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        top = QColor(accent).lighter(112)
        body.setColorAt(0.0, top)
        body.setColorAt(1.0, QColor(accent))
        p.fillPath(shape, body)
    else:
        base = 255 if not dark else 255
        fill = QColor(base, base, base, round(min(255, (22 if dark else 96) * strength)))
        p.fillPath(shape, fill)
    p.setClipPath(shape)
    sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.6))
    sheen.setColorAt(0.0, QColor(255, 255, 255, round(min(255, (26 if dark else 70) * strength))))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, sheen)
    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    inner = rect.adjusted(0.6, 0.6, -0.6, -0.6)
    edge = QLinearGradient(inner.topLeft(), inner.bottomRight())
    edge.setColorAt(0.0, QColor(255, 255, 255, round(min(255, (120 if dark else 220) * min(1.2, strength)))))
    edge.setColorAt(0.5, QColor(255, 255, 255, 26 if dark else 70))
    edge.setColorAt(1.0, QColor(255, 255, 255, 54 if dark else 130))
    p.setPen(QPen(edge, 1.0))
    p.drawPath(squircle(inner, max(0.0, radius - 0.6)))
    if not dark and accent is None:
        p.setPen(QPen(QColor(20, 30, 60, 22), 1.0))  # light glass needs a faint dark line to hold its edge
        p.drawPath(squircle(rect.adjusted(-0.4, -0.4, 0.4, 0.4), radius + 0.4))
    p.restore()


WDA_NONE = 0x00
WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11


@functools.lru_cache(maxsize=1)
def _affinity_api():
    """user32's display-affinity calls, prototyped once (HWNDs are pointer-sized)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    return user32


def capture_mode(widget: QWidget) -> str:
    """How this widget's window gets see-through glass. Gives the window the capture affinity
    the setting asks for first (``vayke.win.capture.own_windows_shown``).

    * ``"live"``: hidden from capture, so the screen under it shows what is behind it.
    * ``"ambient"``: in screenshots (the default), or a black box in them (before Windows 10
      2004): the glass is made from the screen around the window (``ambient_behind``).
    * ``"frosted"``: not a real window (offscreen, tests) or not on Windows: no capture.
    """
    import sys

    if sys.platform != "win32":
        return "frosted"
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.platformName() != "windows":
            return "frosted"
        from vayke.win import capture

        affinity = capture.apply_own_affinity(int(widget.window().winId()), api=_affinity_api())
    except Exception:  # noqa: BLE001
        log.debug("could not set the capture affinity", exc_info=True)
        return "frosted"
    if affinity is None:
        return "frosted"
    return "live" if affinity == WDA_EXCLUDEFROMCAPTURE else "ambient"


def hidden_from_capture(widget: QWidget) -> bool:
    """Is this widget's window hidden from screen capture (live glass possible)?

    Applies the setting first (``capture_mode``): with "Let screenshots show
    Vayke" on (the default) the window is left in screenshots and the answer is
    False. With it off the window is hidden; where Windows is older than 10 2004
    (no ``WDA_EXCLUDEFROMCAPTURE``) it is kept out of every screenshot as a black
    box (``WDA_MONITOR``) and the answer is also False: a capture under it would
    be black.
    """
    return capture_mode(widget) == "live"
