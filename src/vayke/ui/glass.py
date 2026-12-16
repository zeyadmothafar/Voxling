"""Liquid glass: the material every Vayke surface is made of.

A glass surface shows the desktop behind it: captured, blurred, made a little
more vivid, bent at a thick lens rim, lit along the top-left edge and shaded
along the bottom. Windows offers no such material to a Qt widget (acrylic is
square-cornered on Windows 10 and Mica is Windows 11 only), so Vayke makes its
own. That works because Vayke's windows are hidden from screen capture
(``SetWindowDisplayAffinity``): a capture of the screen under one of our
windows returns what is *behind* it, even while the window is showing.

Three pieces:

* ``render_glass`` turns "what is behind" into the finished material, as an
  image. Pure: no window, no screen, easy to test and to snapshot.
* ``Backdrop`` keeps a widget supplied with fresh material while it is visible
  (a small worker thread grabs and renders at a few frames a second and only
  reports when something changed).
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

    The widget must already be hidden from capture; ``enabled`` is False when
    it is not, and the caller then paints frosted glass.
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
        self._interval = 1.0 / max(1.0, fps)
        self._image: QImage | None = None
        self._lock = threading.Lock()
        self._job: tuple[int, int, int, int, int, int, float] | None = None  # screen rect, logical size, dpr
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
        # the glass itself, and the pane would fog over frame by frame.
        if not hidden_from_capture(self._widget):
            self.enabled = False
            return
        self._halt, self._wake = threading.Event(), threading.Event()
        self._still = 0
        self._tick.setInterval(self._base_ms)
        self._thread = threading.Thread(target=self._run, args=(self._halt, self._wake), name="vayke-glass", daemon=True)
        self._thread.start()
        self._tick.start()
        self._post_job()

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
        self._job = (
            origin[0], origin[1], round(rect.width() * dpr), round(rect.height() * dpr),
            round(rect.width()), round(rect.height()), dpr,
        )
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
        try:
            while not halt.is_set():
                wake.wait(1.0)
                wake.clear()
                job = self._job
                if job is None or halt.is_set():
                    continue
                started = time.monotonic()
                x, y, pw, ph, lw, lh, dpr = job
                try:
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


def hidden_from_capture(widget: QWidget) -> bool:
    """Is this widget's window hidden from screen capture? Hides it when it can.

    True means a capture of the screen under the window shows what is behind
    it, which is what live glass needs. Where Windows is older than 10 2004
    (no ``WDA_EXCLUDEFROMCAPTURE``) the window is still kept out of every
    screenshot as a black box (``WDA_MONITOR``), and the answer is False: a
    capture under it would be black, so its glass stays frosted.
    """
    import sys

    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.platformName() != "windows":
            return False
        import ctypes
        from ctypes import wintypes

        user32 = _affinity_api()
        hwnd = wintypes.HWND(int(widget.window().winId()))
        current = wintypes.DWORD(0)
        if user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(current)) and current.value == WDA_EXCLUDEFROMCAPTURE:
            return True
        if user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
            return True
        if current.value != WDA_MONITOR and not user32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR):
            log.warning("could not hide a window from capture (error %s)", ctypes.get_last_error())
        return False
    except Exception:  # noqa: BLE001
        log.debug("could not check capture exclusion", exc_info=True)
        return False
