"""Liquid glass for the overlay: any shape, over a material anchored to the screen.

``voxling.ui.glass`` renders a whole rounded pane at once. The overlay needs
glass in shapes that change every frame (a drop whose rim ripples, a capsule
that grows word by word, a ring around a target), so it splits the material
in two:

* ``make_material`` (worker thread) turns a capture of the screen under an
  element into a ``Material``: the backdrop blurred and made vivid (the body),
  a sharper copy for the lens rim, and how light or dark it is. It is
  anchored to the *screen*, not to the element, which is physically right
  (the blur is of what is behind) and lets an element move or grow inside
  its captured region without a new capture.
* ``paint_glass`` (UI thread, every frame) clips that material to the
  element's current outline and adds the tint, the rim refraction, the light
  and the edges. Without a material it paints frosted glass of the same make.

Same levels, tints and light as ``voxling.ui.glass``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from PIL import Image, ImageEnhance, ImageFilter
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QTransform

from . import glass
from .overlay_geometry import Box, clamp, lerp

# Text-bearing glass may tint further than the shared levels allow, so body
# text keeps 4.5:1 over a white page under dark glass and a black app under light.
TEXT_MAX_TINT = 0.84
FROSTED_BASE_LIGHT = (206, 212, 224)
FROSTED_BASE_DARK = (118, 124, 138)


def spec(level: str, text: bool = False) -> glass.GlassSpec:
    s = glass.LEVELS.get(level, glass.LEVELS["thin"])
    return replace(s, max_tint=max(s.max_tint, TEXT_MAX_TINT)) if text else s


# --------------------------------------------------------------------------- material (worker side)


@dataclass(frozen=True)
class Material:
    """What is behind one element, ready to paint. ``box`` is physical px."""

    box: Box
    dpr: float
    body: QImage
    lens: QImage
    darkest: float
    lightest: float
    level: str
    version: int


def _soften(img: Image.Image, blur_px: float, vivid: float) -> Image.Image:
    factor = max(1, int(blur_px // 4))
    small = img.reduce(factor) if factor > 1 else img
    small = small.filter(ImageFilter.GaussianBlur(max(0.6, blur_px / factor)))
    if abs(vivid - 1.0) > 0.01:
        small = ImageEnhance.Color(small).enhance(vivid)
    return small.resize(img.size, Image.Resampling.BICUBIC) if factor > 1 else small


def _luma_range(img: Image.Image) -> tuple[float, float]:
    small = img.convert("L").resize((8, 8), Image.Resampling.BOX)
    flat = getattr(small, "get_flattened_data", None)  # Pillow 12+; getdata goes away in 14
    values = sorted(flat() if flat is not None else small.getdata())
    return values[6] / 255.0, values[-7] / 255.0


def _to_qimage(img: Image.Image, dpr: float) -> QImage:
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "BGRA")
    q = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_ARGB32).copy()
    q.setDevicePixelRatio(dpr)
    return q


def signature(img: Image.Image) -> bytes:
    """A cheap fingerprint: has what is behind changed enough to redo the glass?"""
    return img.resize((24, 24), Image.Resampling.BOX).tobytes()


def make_material(behind: Image.Image, box: Box, dpr: float, level: str, version: int) -> Material:
    s = spec(level)
    behind = behind.convert("RGB")
    body = _soften(behind, s.blur * dpr, s.vivid)
    lens = _soften(behind, max(2.0, s.blur * dpr * 0.22), s.vivid * 1.08)
    darkest, lightest = _luma_range(body)
    return Material(box, dpr, _to_qimage(body, dpr), _to_qimage(lens, dpr), darkest, lightest, level, version)


def covers(m: Material | None, box: Box, slack: float = 0.5) -> bool:
    """Does the material reach under all of ``box`` (physical px)?"""
    if m is None:
        return False
    return (
        box[0] >= m.box[0] - slack and box[1] >= m.box[1] - slack
        and box[0] + box[2] <= m.box[0] + m.box[2] + slack and box[1] + box[3] <= m.box[1] + m.box[3] + slack
    )


# --------------------------------------------------------------------------- painting (UI side)


@dataclass(frozen=True)
class Placed:
    """A material placed in the painter's coordinates (``rect`` is where its image goes)."""

    material: Material
    rect: QRectF


def frosted_color(level: str, dark: bool) -> QColor:
    s = spec(level)
    base = FROSTED_BASE_DARK if dark else FROSTED_BASE_LIGHT
    tint = glass.TINT_DARK if dark else glass.TINT_LIGHT
    a = s.frosted
    return QColor(*(round(lerp(b, t, a)) for b, t in zip(base, tint)))


def live_tint(m: Material, level: str, dark: bool, text: bool) -> float:
    return glass.tint_alpha(spec(level, text), dark, m.darkest, m.lightest)


def inner_path(path: QPainterPath, rect: QRectF, inset: float) -> QPainterPath:
    """The outline pulled in by ``inset`` on every side (scaled about the centre)."""
    w, h = rect.width(), rect.height()
    if w <= 2 * inset + 1 or h <= 2 * inset + 1:
        return QPainterPath()
    c = rect.center()
    t = QTransform()
    t.translate(c.x(), c.y())
    t.scale((w - 2 * inset) / w, (h - 2 * inset) / h)
    t.translate(-c.x(), -c.y())
    return t.map(path)


def paint_glass(
    p: QPainter,
    path: QPainterPath,
    rect: QRectF,
    *,
    level: str = "thin",
    dark: bool = False,
    placed: Placed | None = None,
    clarity: float = 0.0,
    text: bool = False,
    tint_scale: float = 1.0,
    sheen: bool = True,
    edges: bool = True,
    rim: float | None = None,
) -> None:
    """Glass in the shape of ``path`` (whose bounds are ``rect``).

    ``clarity`` (0..1) is how much of the live material shows; the rest is
    frosted. ``text`` lets the tint go as far as text needs. ``tint_scale``
    thins the tint (the orb is mostly light and colour, not milk).
    """
    s = spec(level, text)
    clarity = clamp(clarity, 0.0, 1.0) if placed is not None else 0.0
    rim_w = min(s.rim if rim is None else rim, rect.width() / 4.0, rect.height() / 4.0)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    base_opacity = p.opacity()

    # The body: frosted, with the live material over it as far as it is clear.
    frost = frosted_color(level, dark)
    if clarity < 1.0:
        p.fillPath(path, frost)
    if clarity > 0.0 and placed is not None:
        m = placed.material
        p.setClipPath(path)
        p.setOpacity(base_opacity * clarity)
        # The lens rim: the edge of thick glass magnifies what is behind it.
        zoom = s.rim_zoom
        c = rect.center()
        lr = placed.rect
        grown = QRectF(c.x() + (lr.x() - c.x()) * zoom, c.y() + (lr.y() - c.y()) * zoom, lr.width() * zoom, lr.height() * zoom)
        p.drawImage(grown, m.lens)
        inner = inner_path(path, rect, rim_w) if rim_w >= 1.5 else path
        if not inner.isEmpty():
            p.setClipPath(inner)
            p.drawImage(lr, m.body)
        p.setClipping(False)
        p.setOpacity(base_opacity)
        tint = lerp(s.frosted, live_tint(m, level, dark, text) * tint_scale, clarity)
    else:
        tint = s.frosted
    if clarity > 0.0:
        tint_rgb = glass.TINT_DARK if dark else glass.TINT_LIGHT
        p.fillPath(path, QColor(*tint_rgb, round(clamp(tint * clarity, 0.0, 1.0) * 255)))

    if sheen:
        p.setClipPath(path)
        h = rect.height()
        top = QLinearGradient(QPointF(0, rect.top()), QPointF(0, rect.top() + min(h, 120.0) * 0.75))
        top.setColorAt(0.0, QColor(255, 255, 255, 34 if dark else 92))
        top.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(rect, top)
        caustic = QRadialGradient(QPointF(rect.center().x(), rect.bottom() + h * 0.10), max(30.0, rect.width() * 0.6))
        caustic.setColorAt(0.0, QColor(255, 255, 255, 24 if dark else 58))
        caustic.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(rect, caustic)
        p.setClipping(False)
    if edges:
        paint_edges(p, path, rect, dark)
    p.restore()


def paint_edges(p: QPainter, path: QPainterPath, rect: QRectF, dark: bool, strength: float = 1.0) -> None:
    """The specular edge: bright where the light hits (top left), dim where it leaves; a hairline holds it."""
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(0, 0, 0, round((78 if dark else 40) * strength)), 1.0))
    p.drawPath(path)
    inner = inner_path(path, rect, 1.1)
    if not inner.isEmpty():
        light = QLinearGradient(rect.topLeft(), rect.bottomRight())
        light.setColorAt(0.00, QColor(255, 255, 255, round((165 if dark else 240) * strength)))
        light.setColorAt(0.38, QColor(255, 255, 255, round((38 if dark else 110) * strength)))
        light.setColorAt(0.72, QColor(255, 255, 255, round((12 if dark else 40) * strength)))
        light.setColorAt(1.00, QColor(255, 255, 255, round((70 if dark else 150) * strength)))
        p.setPen(QPen(light, 1.2))
        p.drawPath(inner)
    p.restore()


# --------------------------------------------------------------------------- shadows

_shadow_cache: dict[tuple, QImage] = {}
SHADOW_BLUR = 14.0  # DIPs
SHADOW_DROP = 5.0
SHADOW_PAD = SHADOW_BLUR + SHADOW_DROP + 2.0  # room a glass element needs around it for its shadow


def _shadow_image(w: int, h: int, radius: float, dpr: float, dark: bool, blur: float, drop: float) -> QImage:
    key = (w, h, round(radius), round(dpr * 100), dark, round(blur), round(drop))
    hit = _shadow_cache.get(key)
    if hit is not None:
        return hit
    m = blur + drop + 2.0
    scale = 0.5 * dpr
    iw, ih = max(1, round((w + 2 * m) * scale)), max(1, round((h + 2 * m) * scale))
    mask = QImage(iw, ih, QImage.Format.Format_ARGB32_Premultiplied)
    mask.fill(Qt.GlobalColor.transparent)
    q = QPainter(mask)
    q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    q.scale(scale, scale)
    q.fillPath(glass.squircle(QRectF(m, m + drop, w, h), radius), QColor(0, 0, 0, 255))
    q.end()
    alpha = Image.frombuffer("RGBA", (iw, ih), bytes(mask.constBits()), "raw", "BGRA", mask.bytesPerLine(), 1).getchannel("A")
    alpha = alpha.filter(ImageFilter.GaussianBlur(blur * scale * 0.5))
    strength = 0.42 if dark else 0.22
    alpha = alpha.point(lambda v: int(v * strength))
    img = Image.merge("RGBA", (Image.new("L", (iw, ih), 6), Image.new("L", (iw, ih), 10), Image.new("L", (iw, ih), 24), alpha))
    out = _to_qimage(img, 1.0)
    if len(_shadow_cache) > 64:
        _shadow_cache.clear()
    _shadow_cache[key] = out
    return out


def paint_shadow(
    p: QPainter, rect: QRectF, radius: float, *, dark: bool = False, opacity: float = 1.0,
    blur: float = SHADOW_BLUR, drop: float = SHADOW_DROP,
) -> None:
    """A soft shadow with offset under a squircle of ``rect``. Needs ``blur + drop + 2`` DIPs around it."""
    if opacity <= 0.0 or rect.width() < 1 or rect.height() < 1:
        return
    dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
    img = _shadow_image(round(rect.width()), round(rect.height()), radius, dpr, dark, blur, drop)
    m = blur + drop + 2.0
    p.save()
    p.setOpacity(p.opacity() * opacity)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.drawImage(rect.adjusted(-m, -m, m, m), img)
    p.restore()


def capsule(rect: QRectF, max_radius: float = 1e9) -> QPainterPath:
    """A capsule (or, past ``max_radius``, a squircle) with continuous corners."""
    return glass.squircle(rect, min(max_radius, rect.height() / 2.0, rect.width() / 2.0))


def contrast(fg: QColor, bg: QColor) -> float:
    """WCAG contrast ratio between two opaque colours."""

    def lum(c: QColor) -> float:
        def ch(v: float) -> float:
            v /= 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

        return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())

    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


__all__ = [
    "Material", "Placed", "make_material", "covers", "paint_glass", "paint_edges", "paint_shadow", "capsule",
    "frosted_color", "signature", "contrast", "SHADOW_PAD", "TEXT_MAX_TINT",
]
