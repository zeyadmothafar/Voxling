"""How the overlay looks: the glass orb, its captions, the label, the say card
and the ink. Sizes are device-independent pixels; every routine paints in one
display's local coordinates.

Nothing here keeps state or creates a widget, so the same code paints the
live windows and the review stills.

The orb is a clear glass ball with molten orange liquid inside it. From the
bottom up: a real shadow (offset, soft, darker where it touches) with the
liquid's warm light reflected under it, the glass body (what is behind,
blurred and bent at the rim, or frosted), the liquid (a warm wash through the
glass, the liquid rocking in the bottom of the drop with a translucent fold
and a bright crest, or drawn into a turning S swirl, and bubbles rising), a
shading that gives it volume, a caustic where light gathers at the bottom, the
rim lit by the liquid, the state's still mark (an arc on the rim, a ring or a
wave inside it, points of light, a hot core; acting's hole is cut in the
outline, with a light running round it), a specular glint at the top left,
and the edges. It is all vector paint: no blur is computed per frame.

``paint_orb_still`` paints any state at rest at any size, for windows that
show the orb as an icon. ``paint_mute_button`` paints the small glass button
beside the resting orb that mutes the microphone in a conversation.
"""
from __future__ import annotations

import math
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTextLayout,
    QTextOption,
    QTransform,
)

from . import glass, theme
from .overlay_geometry import Box, Monitor, clamp, is_rtl, lerp
from .overlay_glass import SHADOW_PAD, Placed, capsule, paint_edges, paint_glass, paint_shadow
from .overlay_model import RING_IN_D, RING_OUT_D, InkItem, OrbFrame, still_frame

# ----- text glass (DIPs) ------------------------------------------------------
LABEL_PAD_X = 13.0
LABEL_PAD_Y = 6.0
LABEL_MAX_W = 300.0
LABEL_GAP = 12.0  # from the ring (or the orb) to the label
CAPTION_MAX_W = 560.0  # the capsule, padding included
CAPTION_PAD_X = 18.0
CAPTION_PAD_Y = 9.0
CAPTION_GAP = 14.0  # orb to caption, caption to caption
CAPTION_RADIUS = 22.0  # capsules taller than this get continuous corners of this radius
YOU_MAX_W = 460.0
YOU_PAD_X = 14.0
YOU_PAD_Y = 6.0
SAY_MAX_W = 440.0
SAY_PAD = 12.0  # card edge to the text well
SAY_WELL_PAD = 12.0  # well edge to the text
SAY_RADIUS = float(theme.R_CARD) + 2.0
SAY_MAX_LINES = 9
GLASS_PAD = SHADOW_PAD  # room a text glass element needs around it

# ----- ink (DIPs) ---------------------------------------------------------------
INK_WIDTH = 3.0
INK_PAD = 22.0  # strokes, under-stroke and arrow head beyond the shape's box
ARROW_HEAD = 13.0
INK = QColor(theme.INK_STROKE)  # the accent orange
INK_CORE = QColor(theme.INK_CORE)  # a pale core, so a stroke still reads over something orange
# The listening ring inside the orb is drawn in the state's own colours: light over the liquid on dark glass, deep ember on light.
# While the microphone is muted the ring turns a quiet grey (deep on light glass, pale on dark).
MUTED_RING = {"light": (88.0, 95.0, 106.0), "dark": (110.0, 116.0, 128.0)}

# ----- the mute button beside the resting orb (DIPs) ----------------------------
MUTE_D = 32.0  # the button
MUTE_GAP = 12.0  # from the orb's widest live rim (hearing at full voice) to the button
MUTE_GLYPH = 18.0

# ----- the camera badge on the orb's rim while the conversation sees the webcam (DIPs)
CAMERA_BADGE_D = 20.0
CAMERA_RED = QColor(206, 38, 46)  # a recording red: on light and dark glass alike, with a white rim

# ----- the private badge on the orb's rim while a private conversation is on (DIPs)
PRIVATE_BADGE_D = 20.0
PRIVATE_INK = QColor(11, 15, 26)  # near-black on the brand orange (5.8:1), never white (3.3:1)

# ----- the Allow everything badge on the orb's rim while Voxling acts without asking (DIPs)
ALLOW_ALL_BADGE_D = 20.0


def label_font() -> QFont:
    return theme.font(9.5, 500)


def caption_font() -> QFont:
    return theme.font(11.0, 500)


def you_font() -> QFont:
    return theme.font(9.5, 400)


def say_font() -> QFont:
    return theme.font(12.0, 400)


# Old names some callers used.
chip_font = label_font
bubble_font = caption_font


def snap(v: float, dpr: float) -> float:
    """Round a DIP coordinate to a whole device pixel."""
    return round(v * dpr) / dpr


def snap_box(box: Box, dpr: float) -> Box:
    x, y = snap(box[0], dpr), snap(box[1], dpr)
    return (x, y, snap(box[0] + box[2], dpr) - x, snap(box[1] + box[3], dpr) - y)


# --------------------------------------------------------------------------- text


class TextBlock:
    """Wrapped text, laid out once and drawn many times."""

    __slots__ = ("layout", "width", "height", "rtl", "tail", "text")

    def __init__(self, layout: QTextLayout, width: float, height: float, rtl: bool, tail=None, text: str = ""):
        self.layout = layout
        self.width = width
        self.height = height
        self.rtl = rtl
        self.tail = tail
        self.text = text

    def draw(self, p: QPainter, x: float, y: float, color: QColor) -> None:
        p.setPen(color)
        self.layout.draw(p, QPointF(x, y))


def _run_layout(text: str, font: QFont, width: float, rtl: bool) -> tuple[QTextLayout, float, float]:
    layout = QTextLayout(text, theme.for_text(font, text))  # Arabic words in Tajawal in any language
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    option.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    option.setAlignment(Qt.AlignmentFlag.AlignLeft)  # "leading": Qt mirrors it for right-to-left
    layout.setTextOption(option)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    y = 0.0
    natural = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        line.setPosition(QPointF(0.0, y))
        y += line.height()
        natural = max(natural, line.naturalTextWidth())
    layout.endLayout()
    return layout, natural, y


run_layout = _run_layout


def _clean(text: str) -> str:
    text = " ".join(text.split("\t")).replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    return text.replace("\n", " ")  # QTextLayout breaks lines on LINE SEPARATOR


def _finish(text: str, font: QFont, max_width: float, rtl: bool, layout: QTextLayout, natural: float, height: float) -> TextBlock:
    width = min(max_width, math.ceil(natural))
    if width != max_width:
        layout, _, height = _run_layout(text, font, width, rtl)  # same breaks, final alignment
    return TextBlock(layout, float(width), height, rtl, None, text)


def layout_text(text: str, font: QFont, max_width: float, max_lines: int = 0, tail: float = 0.0) -> TextBlock:
    """Wrap text to ``max_width`` DIPs, left-to-right or right-to-left by its
    first strong character, cut to ``max_lines`` with an ellipsis at the end."""
    text = _clean(text)
    rtl = is_rtl(text)
    max_width = max(24.0, max_width)
    layout, natural, height = _run_layout(text, font, max_width, rtl)
    if max_lines and layout.lineCount() > max_lines:
        lo, hi = 0, len(text)
        while lo < hi:  # the longest prefix that fits with an ellipsis
            mid = (lo + hi + 1) // 2
            trial, _, _ = _run_layout(text[:mid].rstrip() + "\u2026", font, max_width, rtl)
            if trial.lineCount() <= max_lines:
                lo = mid
            else:
                hi = mid - 1
        text = text[:lo].rstrip() + "\u2026"
        layout, natural, height = _run_layout(text, font, max_width, rtl)
    if tail > 0.0:
        natural += tail
    return _finish(text, font, max_width, rtl, layout, natural, height)


def layout_tail(text: str, font: QFont, max_width: float, max_lines: int) -> TextBlock:
    """Wrap text and keep its *last* ``max_lines`` lines (a live caption shows
    the newest words). The dropped start becomes a leading ellipsis."""
    text = _clean(text)
    rtl = is_rtl(text)
    max_width = max(24.0, max_width)
    layout, natural, height = _run_layout(text, font, max_width, rtl)
    shown = text
    if max_lines > 0 and layout.lineCount() > max_lines:
        words = text.split(" ")
        start = layout.lineAt(layout.lineCount() - max_lines).textStart()
        k = text[:start].count(" ")  # the first word of the first line we keep
        while k < len(words):
            shown = "\u2026" + " ".join(words[k:])
            layout, natural, height = _run_layout(shown, font, max_width, rtl)
            if layout.lineCount() <= max_lines:
                break
            k += 1  # the ellipsis took room: drop one more word
    return _finish(shown, font, max_width, rtl, layout, natural, height)


def label_size(block: TextBlock) -> tuple[float, float]:
    return (block.width + 2 * LABEL_PAD_X, block.height + 2 * LABEL_PAD_Y)


def caption_size(block: TextBlock, you: bool = False) -> tuple[float, float]:
    px, py = (YOU_PAD_X, YOU_PAD_Y) if you else (CAPTION_PAD_X, CAPTION_PAD_Y)
    return (block.width + 2 * px, block.height + 2 * py)


def say_size(block: TextBlock) -> tuple[float, float]:
    pad = SAY_PAD + SAY_WELL_PAD
    return (block.width + 2 * pad, block.height + 2 * pad)


# Old names some callers used.
chip_size = label_size
bubble_size = caption_size


# --------------------------------------------------------------------------- text glass


# theme.text_muted holds 4.5:1 on an opaque window, not on thin glass over a
# busy desktop (measured 3.3 to 4.2:1). Quieter text on glass uses these.
MUTED_ON_GLASS = {"light": "#4B5059", "dark": "#C9CED6"}


def muted_on_glass(pal: theme.Palette) -> QColor:
    return QColor(MUTED_ON_GLASS.get(pal.name, pal.text_muted))


def text_colors(pal: theme.Palette) -> tuple[QColor, QColor]:
    return theme.color(pal.text), muted_on_glass(pal)


def paint_text_glass(
    p: QPainter, box: Box, block: TextBlock, *, pal: theme.Palette, color: QColor, placed: Placed | None, clarity: float,
    opacity: float, pad: tuple[float, float], radius: float = 1e9, level: str = "thin", rise: float = 0.0,
    clip_text: bool = False,
) -> None:
    """A glass capsule (or squircle) with text, the text leading on the reading side.

    ``clip_text``: a capsule still growing to fit new words reveals them as it
    grows (the text is anchored at its reading start and clipped to the glass).
    """
    if opacity <= 0.0:
        return
    dark = pal.name == "dark"
    x, y, w, h = box
    rect = QRectF(x, y + rise, w, h)
    r = min(radius, h / 2.0)
    shape = capsule(rect, r)
    p.save()
    p.setOpacity(p.opacity() * opacity)
    paint_shadow(p, rect, r, dark=dark)
    paint_glass(p, shape, rect, level=level, dark=dark, placed=placed, clarity=clarity, text=True)
    inner_w = w - 2 * pad[0]
    tx = x + pad[0] + ((inner_w - block.width) if block.rtl else 0.0)
    ty = y + rise + (h - block.height) / 2.0
    if clip_text:
        p.setClipRect(rect.adjusted(pad[0] * 0.5, 0, -pad[0] * 0.5, 0), Qt.ClipOperation.IntersectClip)
    block.draw(p, tx, ty, color)
    p.restore()


def paint_say(
    p: QPainter, box: Box, block: TextBlock, *, pal: theme.Palette, placed: Placed | None, clarity: float, opacity: float,
    rise: float = 0.0,
) -> None:
    """The say card: regular glass, the text in an inset well, as if it could be selected and copied."""
    if opacity <= 0.0:
        return
    dark = pal.name == "dark"
    x, y, w, h = box
    rect = QRectF(x, y + rise, w, h)
    p.save()
    p.setOpacity(p.opacity() * opacity)
    paint_shadow(p, rect, SAY_RADIUS, dark=dark, blur=18.0, drop=7.0)
    paint_glass(p, glass.squircle(rect, SAY_RADIUS), rect, level="regular", dark=dark, placed=placed, clarity=clarity, text=True)
    well = rect.adjusted(SAY_PAD, SAY_PAD, -SAY_PAD, -SAY_PAD)
    glass.paint_inner(p, well, SAY_RADIUS - SAY_PAD + 2.0, dark=dark, strength=0.9)
    inner_w = well.width() - 2 * SAY_WELL_PAD
    tx = well.x() + SAY_WELL_PAD + ((inner_w - block.width) if block.rtl else 0.0)
    block.draw(p, tx, well.y() + SAY_WELL_PAD, theme.color(pal.text))
    p.restore()


# --------------------------------------------------------------------------- the orb


def _mix(c: tuple[float, float, float], alpha: float) -> QColor:
    return QColor(int(round(c[0])), int(round(c[1])), int(round(c[2])), int(round(clamp(alpha, 0.0, 1.0) * 255)))


def _lighter(c: tuple[float, float, float], k: float) -> tuple[float, float, float]:
    return (lerp(c[0], 255.0, k), lerp(c[1], 255.0, k), lerp(c[2], 255.0, k))


def _ripple_offset(theta: float, wave: float) -> float:
    """A few low-order lobes travelling round the rim; at most 1 in size."""
    return (
        0.55 * math.sin(3.0 * theta + 2.3 * wave)
        + 0.30 * math.sin(5.0 * theta - 3.1 * wave + 1.0)
        + 0.15 * math.sin(2.0 * theta + 1.7 * wave + 2.0)
    )


def orb_outer_radius(f: OrbFrame) -> float:
    """The furthest the outline reaches from the centre (DIPs)."""
    if f.ring > 0.001:
        return max(lerp(f.radius, RING_OUT_D / 2.0, f.ring), f.radius * (1.0 - f.ring))
    return f.radius * (1.0 + f.ripple) * max(1.0, f.stretch)


HOLLOW_K = 0.40  # acting's hole, as a share of the radius


def orb_path(f: OrbFrame, cx: float, cy: float) -> tuple[QPainterPath, QRectF]:
    """The orb's outline: a drop, a rippling drop, a capsule in flight or a ring.

    Acting's drop has a hole at its centre (``hollow``), the ring it opens
    into on a target; a hole of any size is cut with the odd-even rule.
    """
    r = f.radius
    hole = f.hollow * HOLLOW_K * r
    path = QPainterPath()
    if f.ring > 0.001:
        ro = lerp(r, RING_OUT_D / 2.0, f.ring)
        ri = lerp(hole, RING_IN_D / 2.0, f.ring)
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addEllipse(QPointF(cx, cy), ro, ro)
        if ri > 0.5:
            path.addEllipse(QPointF(cx, cy), ri, ri)
        return path, QRectF(cx - ro, cy - ro, 2 * ro, 2 * ro)
    if hole > 0.5:
        path, rect = orb_path(f._replace(hollow=0.0), cx, cy)
        path.setFillRule(Qt.FillRule.OddEvenFill)
        if f.stretch > 1.001 and f.ripple <= 0.0005:  # the hole stretches with the capsule
            local = QPainterPath()
            local.addEllipse(QPointF(0.0, 0.0), hole * math.sqrt(f.stretch), hole / math.sqrt(f.stretch))
            t = QTransform()
            t.translate(cx, cy)
            t.rotateRadians(f.angle)
            path.addPath(t.map(local))
        else:
            path.addEllipse(QPointF(cx, cy), hole, hole)
        return path, rect
    if f.ripple > 0.0005:
        n = 56
        pts = []
        for i in range(n):
            th = 2.0 * math.pi * i / n
            rr = r * (1.0 + f.ripple * _ripple_offset(th, f.wave))
            pts.append((cx + rr * math.cos(th), cy + rr * math.sin(th)))
        mid = lambda a, b: QPointF((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)  # noqa: E731
        path.moveTo(mid(pts[-1], pts[0]))
        for i in range(n):
            path.quadTo(QPointF(*pts[i]), mid(pts[i], pts[(i + 1) % n]))
        path.closeSubpath()
        return path, path.boundingRect()
    if f.stretch > 1.001:
        length = 2.0 * r * f.stretch
        height = 2.0 * r / math.sqrt(f.stretch)
        local = QPainterPath()
        local.addRoundedRect(QRectF(-length / 2.0, -height / 2.0, length, height), height / 2.0, height / 2.0)
        t = QTransform()
        t.translate(cx, cy)
        t.rotateRadians(f.angle)
        path = t.map(local)
        return path, path.boundingRect()
    path.addEllipse(QPointF(cx, cy), r, r)
    return path, QRectF(cx - r, cy - r, 2 * r, 2 * r)


def orb_extent(f: OrbFrame) -> float:
    """How far from its centre the orb paints anything, shadow and bloom included."""
    return orb_outer_radius(f) * 1.62 + 6.0 + abs(f.shake)


def orb_bounds(f: OrbFrame, mon: Monitor) -> Box:
    cx, cy = mon.to_local(f.x, f.y)
    e = orb_extent(f)
    return (cx - e, cy - e, 2 * e, 2 * e)


def orb_glass_box(f: OrbFrame, mon: Monitor) -> Box:
    """The orb's glass (no shadow) in local DIPs: what its capture region must cover."""
    cx, cy = mon.to_local(f.x, f.y)
    e = orb_outer_radius(f) * 1.12 + 2.0
    return (cx - e, cy - e, 2 * e, 2 * e)


def _elliptic(grad: QRadialGradient, cx: float, cy: float, sx: float, sy: float) -> QBrush:
    brush = QBrush(grad)
    t = QTransform()
    t.translate(cx, cy)
    t.scale(sx, sy)
    t.translate(-cx, -cy)
    brush.setTransform(t)
    return brush


def _paint_orb_shadow(
    p: QPainter, cx: float, cy: float, rad: float, dark: bool, ring: float, opacity: float,
    glow: tuple[float, float, float] | None = None, energy: float = 0.0,
) -> None:
    k = (1.0 - 0.45 * ring) * opacity
    # Ambient: wide and soft, dropped below.
    oy = cy + rad * 0.34 + 3.0
    g = QRadialGradient(QPointF(cx, oy), rad * 1.25)
    a = (0.34 if dark else 0.20) * k
    g.setColorAt(0.0, QColor(6, 10, 26, int(255 * a)))
    g.setColorAt(0.55, QColor(6, 10, 26, int(255 * a * 0.45)))
    g.setColorAt(1.0, QColor(6, 10, 26, 0))
    p.fillRect(QRectF(cx - rad * 1.3, oy - rad * 1.3, rad * 2.6, rad * 2.6), _elliptic(g, cx, oy, 1.0, 0.78))
    # Contact: tight and darker where the drop rests.
    oy2 = cy + rad * 0.78
    g2 = QRadialGradient(QPointF(cx, oy2), rad * 0.8)
    a2 = (0.30 if dark else 0.18) * k
    g2.setColorAt(0.0, QColor(6, 10, 26, int(255 * a2)))
    g2.setColorAt(1.0, QColor(6, 10, 26, 0))
    p.fillRect(QRectF(cx - rad, oy2 - rad * 0.5, rad * 2, rad), _elliptic(g2, cx, oy2, 1.0, 0.36))
    if glow is not None and energy > 0.0:
        # The reflection: the liquid's light thrown on the surface just under the drop.
        oy3 = cy + rad * 0.98
        g3 = QRadialGradient(QPointF(cx, oy3), rad * 0.78)
        a3 = (0.26 if dark else 0.14) * k * clamp(energy, 0.0, 1.0)
        g3.setColorAt(0.0, _mix(_lighter(glow, 0.25), a3))
        g3.setColorAt(0.6, _mix(glow, a3 * 0.35))
        g3.setColorAt(1.0, _mix(glow, 0.0))
        p.fillRect(QRectF(cx - rad * 0.8, oy3 - rad * 0.2, rad * 1.6, rad * 0.4), _elliptic(g3, cx, oy3, 1.0, 0.22))


# The liquid inside the drop, in the drop's own units (its radius is 1, y points down).
LIQUID_LEVEL = 0.12  # where the surface rests: a little below the middle
LIQUID_TILT = 0.20  # it climbs towards the right...
LIQUID_FLOW = 0.13  # ...through a gentle S, the swirl it becomes while thinking
LIQUID_SWIRL = 0.46  # thinking: how far the S swirl's two halves reach
LIQUID_N = 24  # points along the surface
# Bubbles: where each rests (x, y), its size, how fast it rises (cycles a second) and where in its rise it starts.
# With motion off each sits at its start, all of them clear of the glint at the top left.
BUBBLES: tuple[tuple[float, float, float, float, float], ...] = (
    (-0.42, 0.40, 0.085, 0.11, 0.50),
    (0.30, 0.50, 0.062, 0.15, 0.62),
    (0.04, 0.68, 0.050, 0.13, 0.40),
    (0.48, -0.14, 0.055, 0.07, 0.55),
    (-0.06, -0.26, 0.042, 0.09, 0.45),
)
BUBBLE_RISE = 0.34  # how far a bubble climbs before it fades
_BUBBLE_SPRITES: "OrderedDict[tuple, QPixmap]" = OrderedDict()  # each drawn once, not every frame
_BUBBLE_SPRITES_MAX = 48


def _bubble_sprite(unit: float, size: float, c0: tuple[float, float, float], c2: tuple[float, float, float]) -> QPixmap:
    """One bubble of ``size`` (drop units) in a drop ``unit`` device px across its radius, its colours
    from the state's (deep, bright): a faint fill, a soft dark edge below, a ring of light and a
    specular point at the top left. Kept in a small cache; a state's morph adds a few entries."""
    unit = round(unit * 2.0) / 2.0
    key = (unit, size, tuple(int(round(v)) for v in c0), tuple(int(round(v)) for v in c2))
    pm = _BUBBLE_SPRITES.get(key)
    if pm is not None:
        _BUBBLE_SPRITES.move_to_end(key)
        return pm
    n = int(math.ceil(2.0 * (size + 0.03) * unit)) + 2
    pm = QPixmap(n, n)
    pm.fill(Qt.GlobalColor.transparent)
    q = QPainter(pm)
    q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    q.translate(n / 2.0, n / 2.0)
    q.scale(unit, unit)
    q.setBrush(_mix(c2, 0.10))
    q.setPen(QPen(_mix(_deep(c0, 0.5), 0.22), 0.018))
    q.drawEllipse(QPointF(0.0, 0.012), size, size)
    q.setPen(QPen(_mix(_lighter(c2, 0.60), 0.62), 0.012 + size * 0.14))
    q.drawEllipse(QPointF(0.0, 0.0), size, size)
    q.setPen(Qt.PenStyle.NoPen)
    q.setBrush(QColor(255, 255, 255, 205))
    q.drawEllipse(QPointF(-size * 0.36, -size * 0.36), size * 0.30, size * 0.30)
    q.end()
    _BUBBLE_SPRITES[key] = pm
    while len(_BUBBLE_SPRITES) > _BUBBLE_SPRITES_MAX:
        _BUBBLE_SPRITES.popitem(last=False)
    return pm


def _surface(x: float, ph: float, amp: float, gather: float) -> float:
    """The liquid's surface height at ``x`` (drop units): calm rocking waves, or with
    ``gather`` the S of the swirl."""
    flow = min(1.0, amp) * (LIQUID_FLOW * math.sin(math.pi * (x + 0.15)) - LIQUID_TILT * x)  # flat when amp is 0
    calm = LIQUID_LEVEL + flow + amp * (0.11 * math.sin(1.7 * x + ph) + 0.05 * math.sin(3.3 * x - 1.4 * ph + 0.9))
    if gather <= 0.0:
        return calm
    swirl = LIQUID_SWIRL * math.sin(math.pi * x) + 0.05 * amp * math.sin(2.4 * x - ph)
    return lerp(calm, swirl, gather)


def _fold(x: float, ph: float, amp: float) -> float:
    """How thick the translucent fold riding on the surface is at ``x``: a tongue that travels."""
    x0 = 0.12 + 0.28 * math.sin(ph * 0.6)
    bell = 1.0 - ((x - x0) / 0.95) ** 2
    return 0.24 * max(0.0, bell) * min(1.0, amp)


def _paint_liquid(p: QPainter, f: OrbFrame, cx: float, cy: float, rad: float, e: float, dark: bool) -> None:
    """The molten orange: a warm wash through the glass, the liquid with its
    surface, a translucent fold riding it and a bright crest, and the bubbles.
    Painted inside the drop's clip. All vector work, nothing blurred."""
    lit = clamp(1.1 * e, 0.0, 1.0)  # how strongly the liquid is laid in
    ring_k = 1.0 - 0.55 * clamp(f.ring, 0.0, 1.0)  # a ring is thin: less liquid, more glass
    amp = f.slosh * (1.0 + 6.0 * f.ripple)  # the voice makes it surge
    ph = f.spin
    g = clamp(f.gather, 0.0, 1.0)
    rot = math.degrees(g * f.spin * 0.9)  # thinking: the swirl turns

    p.save()
    p.translate(cx, cy)
    p.scale(rad, rad)
    # The glass is warm all through: light from the liquid, strongest low down.
    wash = QRadialGradient(QPointF(0.0, 0.30), 1.15)
    wash.setColorAt(0.0, _mix(f.c0, (0.42 if dark else 0.30) * lit))
    wash.setColorAt(0.7, _mix(f.c0, (0.22 if dark else 0.14) * lit))
    wash.setColorAt(1.0, _mix(f.c0, 0.0))
    p.fillRect(QRectF(-1.3, -1.3, 2.6, 2.6), wash)
    p.rotate(rot)

    xs = [-1.25 + 2.5 * i / (LIQUID_N - 1) for i in range(LIQUID_N)]
    ys = [_surface(x, ph, amp, g) for x in xs]
    body = QPainterPath(QPointF(xs[0], ys[0]))
    for x, y in zip(xs[1:], ys[1:]):
        body.lineTo(QPointF(x, y))
    body.lineTo(QPointF(1.3, 1.6))
    body.lineTo(QPointF(-1.3, 1.6))
    body.closeSubpath()
    top = min(ys)
    a = lit * ring_k
    grad = QLinearGradient(QPointF(0.0, top), QPointF(0.0, 1.0))
    grad.setColorAt(0.0, _mix(_lighter(f.c2, 0.20), 0.96 * a))
    grad.setColorAt(0.16, _mix(f.c1, 0.94 * a))
    grad.setColorAt(0.55, _mix(f.c0, 0.88 * a))
    grad.setColorAt(0.82, _mix(f.c0, 0.86 * a))
    grad.setColorAt(1.0, _mix(_lighter(f.c1, 0.15), 0.92 * a))  # light gathers again at the bottom
    p.setPen(Qt.PenStyle.NoPen)
    p.fillPath(body, grad)
    # It glows from inside: a hot heart low in the liquid, as molten glass does.
    heart = QRadialGradient(QPointF(0.08, 0.52), 0.78)
    heart.setColorAt(0.0, _mix(_lighter(f.c2, 0.35), 0.70 * a))
    heart.setColorAt(0.5, _mix(f.c2, 0.30 * a))
    heart.setColorAt(1.0, _mix(f.c2, 0.0))
    if dark:
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
    p.fillPath(body, heart)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

    # Depth under the surface: a soft darker line just below it.
    under = QPainterPath(QPointF(xs[0], ys[0] + 0.09))
    for x, y in zip(xs[1:], ys[1:]):
        under.lineTo(QPointF(x, y + 0.09))
    pen = QPen(_mix(_deep(f.c0, 0.55), 0.30 * a), 0.10)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(under)

    # The fold: a translucent tongue of brighter liquid riding the surface, with a crest of light.
    folds = [_fold(x, ph, amp) * (1.0 - g) for x in xs]
    crest_line = QPainterPath(QPointF(xs[0], ys[0] - folds[0]))
    for x, y, t in zip(xs[1:], ys[1:], folds[1:]):
        crest_line.lineTo(QPointF(x, y - t))
    if max(folds) > 0.01:
        sheet = QPainterPath(crest_line)
        for x, y in zip(reversed(xs), reversed(ys)):
            sheet.lineTo(QPointF(x, y))
        sheet.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        sg = QLinearGradient(QPointF(0.0, top - 0.25), QPointF(0.0, top + 0.35))
        sg.setColorAt(0.0, _mix(_lighter(f.c2, 0.30), 0.62 * a))
        sg.setColorAt(1.0, _mix(f.c1, 0.30 * a))
        p.fillPath(sheet, sg)
    fade = QLinearGradient(QPointF(-1.0, 0.0), QPointF(1.0, 0.0))
    hot = _lighter(f.c2, 0.55)
    fade.setColorAt(0.0, _mix(hot, 0.0))
    fade.setColorAt(0.30, _mix(hot, 0.90 * a))
    fade.setColorAt(0.75, _mix(hot, 0.80 * a))
    fade.setColorAt(1.0, _mix(hot, 0.0))
    pen = QPen(QBrush(fade), 0.055)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if dark:
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
    p.drawPath(crest_line)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    p.rotate(-rot)

    p.restore()

    # Bubbles: small rings of light rising slowly through the drop, fading in and out.
    bub = clamp(1.4 * e, 0.0, 1.0) * ring_k
    if bub > 0.02:
        # Device pixels per DIP where the painter is drawing (the shell scales it to paint big orbs).
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        unit = rad * math.hypot(p.transform().m11(), p.transform().m12()) * dpr  # device px per drop unit
        base = p.opacity()
        for bx, by, size, speed, start in BUBBLES:
            if size * rad < 1.0:  # too small to read at this size
                continue
            t = (start + f.wave * speed) % 1.0
            vis = math.sin(math.pi * t) ** 0.6 * bub
            if vis <= 0.02:
                continue
            x = cx + rad * (bx + 0.025 * math.sin(f.wave * 1.3 + start * 9.0))
            y = cy + rad * (by + BUBBLE_RISE * (0.5 - t))
            sprite = _bubble_sprite(unit, size, f.c0, f.c2)
            half = sprite.width() / (unit / rad) / 2.0
            p.setOpacity(base * vis)
            p.drawPixmap(QRectF(x - half, y - half, 2 * half, 2 * half), sprite, QRectF(sprite.rect()))
        p.setOpacity(base)


def paint_orb(p: QPainter, f: OrbFrame, mon: Monitor, *, dark: bool, placed: Placed | None = None, clarity: float = 0.0) -> None:
    """The orb, centred exactly on its point."""
    if f.opacity <= 0.004:
        return
    cx, cy = mon.to_local(f.x, f.y)
    cx += f.shake
    path, rect = orb_path(f, cx, cy)
    rad = max(rect.width(), rect.height()) / 2.0
    e = clamp(f.energy, 0.0, 1.2)
    if f.muted > 0.0 and f.band > 0.0:  # muted while listening: the liquid dims
        e *= 1.0 - 0.45 * clamp(f.muted, 0.0, 1.0) * clamp(f.band, 0.0, 1.0)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * f.opacity)
    p.setPen(Qt.PenStyle.NoPen)

    _paint_orb_shadow(p, cx, cy, rad, dark, f.ring, 1.0, f.c1, e)
    if f.bloom > 0.0:  # a very faint warm light while it is busy, never a halo
        g = QRadialGradient(QPointF(cx, cy), rad * 1.55)
        g.setColorAt(0.55, _mix(f.c1, f.bloom * e))
        g.setColorAt(1.0, _mix(f.c1, 0.0))
        p.fillRect(QRectF(cx - rad * 1.6, cy - rad * 1.6, rad * 3.2, rad * 3.2), g)

    # The glass body: clear glass, what is behind showing through, bent at the rim.
    paint_glass(
        p, path, rect, level="thin", dark=dark, placed=placed, clarity=clarity, tint_scale=0.32 if dark else 0.5,
        sheen=False, edges=False, rim=max(2.0, rad * 0.16),
    )

    p.setClipPath(path)
    area = rect.adjusted(-2, -2, 2, 2)
    _paint_liquid(p, f, cx, cy, rad, e, dark)
    if f.gather > 0.01:  # thinking: a gold core where the swirl turns
        core = QRadialGradient(QPointF(cx, cy), rad * 0.42)
        core.setColorAt(0.0, _mix(_lighter(f.c2, 0.55), 0.80 * f.gather * min(1.0, e)))
        core.setColorAt(1.0, _mix(f.c2, 0.0))
        p.fillRect(area, core)
    if f.light > 0.004:  # speaking: the inner light rises and falls with the voice
        core = QRadialGradient(QPointF(cx, cy + rad * 0.05), rad * 0.85)
        lit = _lighter(f.c2, 0.30 if not dark else 0.55)
        core.setColorAt(0.0, _mix(lit, 0.95 * f.light))
        core.setColorAt(0.45, _mix(lit, 0.55 * f.light))
        core.setColorAt(1.0, _mix(lit, 0.0))
        p.fillRect(area, core)
        hot = QRadialGradient(QPointF(cx, cy + rad * 0.05), rad * 0.38)
        hot.setColorAt(0.0, QColor(255, 255, 255, int(200 * f.light)))
        hot.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(area, hot)

    # Volume: lit from the top left, shaded towards the bottom right.
    vol = QRadialGradient(QPointF(cx - rad * 0.32, cy - rad * 0.38), rad * 1.55)
    vol.setColorAt(0.0, QColor(255, 255, 255, 0))
    vol.setColorAt(0.55, QColor(255, 255, 255, 0))
    vol.setColorAt(1.0, QColor(28, 8, 0, 84 if dark else 52))
    p.fillRect(area, vol)
    # The caustic: light gathering inside the bottom of the bead.
    cyc = cy + rad * 0.62
    caustic = QRadialGradient(QPointF(cx, cyc), rad * 0.62)
    caustic.setColorAt(0.0, _mix(_lighter(f.c2, 0.55), clamp(0.30 + 0.45 * e, 0.0, 0.88)))
    caustic.setColorAt(1.0, _mix(_lighter(f.c2, 0.55), 0.0))
    p.fillRect(area, _elliptic(caustic, cx, cyc, 1.0, 0.40))
    # The rim: the liquid's light caught in the edge of the glass, brightest low down.
    rim = QRadialGradient(QPointF(cx, cy + rad * 0.06), rad)
    rim.setColorAt(0.0, _mix(f.c1, 0.0))
    rim.setColorAt(0.58, _mix(f.c1, 0.0))
    rim.setColorAt(0.84, _mix(f.c1, 0.40 * min(1.0, e)))
    rim.setColorAt(0.95, _mix(_lighter(f.c1, 0.20), 0.78 * min(1.0, e)))
    rim.setColorAt(1.0, _mix(_lighter(f.c2, 0.40), 0.90 * min(1.0, e)))
    p.fillRect(area, rim)
    _paint_cues(p, f, cx, cy, dark)
    _paint_runner(p, f, cx, cy, e)
    # The glint: a soft specular highlight at the top left, and its bright point.
    gx, gy = cx - rad * 0.30, cy - rad * 0.44
    glint = QPainterPath()
    glint.addEllipse(QPointF(0, 0), rad * 0.38, rad * 0.21)
    t = QTransform()
    t.translate(gx, gy)
    t.rotate(-28.0)
    glint = t.map(glint)
    gl = QLinearGradient(QPointF(gx, gy - rad * 0.22), QPointF(gx, gy + rad * 0.24))
    gl.setColorAt(0.0, QColor(255, 255, 255, 235 if not dark else 210))
    gl.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(glint, gl)
    spark = QRadialGradient(QPointF(cx - rad * 0.42, cy - rad * 0.50), max(1.2, rad * 0.10))
    spark.setColorAt(0.0, QColor(255, 255, 255, 230))
    spark.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(area, spark)
    p.setClipping(False)

    # Edges: the specular rim, a warm inner line, and the hairline that holds it on white.
    paint_edges(p, path, rect, dark, 1.0)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(_mix(_lighter(f.c1, 0.3), 0.40 * min(1.0, e)), 1.0))
    from .overlay_glass import inner_path

    inner = inner_path(path, rect, 2.2)
    if not inner.isEmpty():
        p.drawPath(inner)

    _paint_sign(p, f, cx, cy, rad, dark)
    p.restore()


RUNNER_SPAN = 70.0  # degrees of glass acting's light covers
RUNNER_TURNS = 2.6  # how much faster than the liquid it runs


def _paint_runner(p: QPainter, f: OrbFrame, cx: float, cy: float, e: float) -> None:
    """Acting: a light running round the glass between the hole and the rim,
    and round the ring once it sits on a target. Painted inside the clip."""
    if f.hollow <= 0.004:
        return
    r = f.radius
    mid = lerp(r * (1.0 + HOLLOW_K) / 2.0, (RING_OUT_D + RING_IN_D) / 4.0, clamp(f.ring, 0.0, 1.0))
    width = lerp(r * (1.0 - HOLLOW_K) * 0.62, (RING_OUT_D - RING_IN_D) / 2.0 * 0.62, clamp(f.ring, 0.0, 1.0))
    head = -40.0 - math.degrees(f.spin * RUNNER_TURNS)  # clockwise, resting at the upper right
    a = f.hollow * min(1.0, e)
    rect = QRectF(cx - mid, cy - mid, 2 * mid, 2 * mid)
    arc = QPainterPath()
    arc.arcMoveTo(rect, head)
    arc.arcTo(rect, head, RUNNER_SPAN)
    hot = _lighter(f.c2, 0.5)
    cg = QConicalGradient(QPointF(cx, cy), head)
    cg.setColorAt(0.0, _mix(hot, 0.95 * a))
    cg.setColorAt(RUNNER_SPAN / 360.0, _mix(hot, 0.0))
    cg.setColorAt(0.999, _mix(hot, 0.95 * a))
    pen = QPen(QBrush(cg), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(arc)
    p.restore()


def paint_orb_still(
    p: QPainter, center: QPointF | tuple[float, float], radius: float, state: str, *, dark: bool, dpr: float = 1.0,
) -> float:
    """Paint the orb in ``state`` at rest, centred on ``center`` (the painter's
    own coordinates, DIPs), its drop ``radius`` DIPs across the middle, on
    frosted glass (no backdrop is read). It is the same still a user with
    animations turned off sees, with the state's mark: arc, ring, wave, points
    of light, core, hole, or sign. Any state name in ``overlay_model.VISUAL_STATES``;
    anything else paints as idle. ``dark``: dark glass. ``dpr`` is the target's
    device pixel ratio (the drawing does not depend on it).

    Returns how far from the centre the paint reaches (shadow included), so a
    caller can leave room: about 1.62 x ``radius`` + 6.
    """
    ratio = float(dpr) if dpr and dpr > 0 else 1.0
    cx, cy = (center.x(), center.y()) if isinstance(center, QPointF) else (float(center[0]), float(center[1]))
    f = still_frame(state, cx * ratio, cy * ratio, max(1.0, float(radius)))
    mon = Monitor("STILL", 0, 0, 1, 1, ratio)
    paint_orb(p, f, mon, dark=dark)
    return orb_extent(f)


ARC_SPAN = 120.0  # degrees of rim the connecting arc lights
ARC_GAP = 30.0  # degrees missing from the middle of reconnecting's arc
ARC_AT = -75.0  # where its head rests with motion off (Qt degrees, counter-clockwise from 3 o'clock):
# the arc then lights the right-hand third of the rim, clear of the glint at the top left


def _deep(c: tuple[float, float, float], k: float = 0.62) -> tuple[float, float, float]:
    return (c[0] * k, c[1] * k, c[2] * k)


def _band_path(cx: float, cy: float, rb: float, amp: float, wave: float) -> QPainterPath:
    """A circle of radius ``rb``, or with ``amp`` > 0 a wave of seven lobes travelling round it."""
    path = QPainterPath()
    if amp <= 0.01:
        path.addEllipse(QPointF(cx, cy), rb, rb)
        return path
    n = 84
    for i in range(n + 1):
        th = 2.0 * math.pi * i / n
        rr = rb + amp * (0.8 * math.sin(7.0 * th + 2.6 * wave) + 0.2 * math.sin(3.0 * th - 1.9 * wave + 1.0))
        pt = QPointF(cx + rr * math.cos(th), cy + rr * math.sin(th))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    return path


def _groove(p: QPainter, path: QPainterPath, width: float, color: QColor, under: QColor, shine: QColor) -> None:
    """A line pressed into the glass: a soft shade, the line, and a fine bright core."""
    for c, w in ((under, width + 1.6), (color, width), (shine, max(0.6, width * 0.38))):
        if c.alpha() <= 0:
            continue
        pen = QPen(c, w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


def _paint_cues(p: QPainter, f: OrbFrame, cx: float, cy: float, dark: bool) -> None:
    """Each live state's still mark (see overlay_model.Look): an arc on the rim,
    a ring inside it (smooth or a wave), three points of light round the
    core, or a hot core. Painted inside the drop's clip, under the glint."""
    k = clamp(1.0 - f.ring * 1.6, 0.0, 1.0)  # a ring around a target speaks for itself
    if k <= 0.0:
        return
    r = f.radius
    p.save()
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    if f.core > 0.004:  # speaking: a lamp lit at the centre
        a = f.core * k
        rc = r * 0.46
        g = QRadialGradient(QPointF(cx, cy + r * 0.04), rc)
        g.setColorAt(0.0, QColor(255, 255, 255, int(255 * a)))
        g.setColorAt(0.34, QColor(255, 255, 255, int(235 * a)))
        g.setColorAt(0.58, _mix(_lighter(f.c2, 0.35), 0.70 * a))
        g.setColorAt(1.0, _mix(f.c2, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.fillRect(QRectF(cx - rc, cy - rc + r * 0.04, 2 * rc, 2 * rc), g)
    if f.motes > 0.004:  # thinking: three points of light circling the gathered core
        a = f.motes * k
        rm = r * 0.56
        dot = max(1.5, r * 0.10)
        for i in range(3):
            # At rest one point sits at the lower right and none under the glint (top left).
            ang = f.spin * 1.4 + math.radians(56.0) + i * 2.0 * math.pi / 3.0
            mx, my = cx + rm * math.cos(ang), cy + rm * math.sin(ang)
            halo = QRadialGradient(QPointF(mx, my), dot * 2.4)
            halo.setColorAt(0.0, _mix(_lighter(f.c2, 0.5), 0.75 * a))
            halo.setColorAt(1.0, _mix(f.c2, 0.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.fillRect(QRectF(mx - dot * 2.4, my - dot * 2.4, dot * 4.8, dot * 4.8), halo)
            if not dark:
                p.setBrush(_mix(_deep(f.c0, 0.55), 0.55 * a))
                p.drawEllipse(QPointF(mx, my + 0.6), dot * 1.08, dot * 1.08)
            p.setBrush(QColor(255, 255, 255, int(250 * a)))
            p.drawEllipse(QPointF(mx, my), dot, dot)
    if f.band > 0.004:  # listening: a thin bright ring inside the rim; hearing: that ring as a wave
        a = f.band * k
        mu = clamp(f.muted, 0.0, 1.0)
        w = max(1.6, r * 0.085)
        rb = r * 0.74
        amp = rb * (0.075 * f.band_wave + 0.9 * f.ripple) * (1.0 - mu)  # muted: the ring stops answering the voice
        path = _band_path(cx, cy, rb, amp, f.wave)
        # A line of light over the liquid on dark glass, a deep ember line pressed in on light glass.
        ring_c = _lighter(f.c2, 0.55) if dark else _deep(f.c0, 0.50)
        if mu > 0.0:  # muted: the ring turns a quiet grey
            grey = MUTED_RING["dark" if dark else "light"]
            ring_c = tuple(lerp(c, g, mu) for c, g in zip(ring_c, grey))  # type: ignore[assignment]
        if dark:
            _groove(p, path, w, _mix(ring_c, 0.95 * a), QColor(30, 6, 0, int(90 * a)),
                    QColor(255, 255, 255, int(200 * a)))
        else:
            _groove(p, path, w, _mix(ring_c, 0.92 * a), QColor(255, 255, 255, int(130 * a)),
                    QColor(255, 255, 255, int(150 * a)))
        if mu > 0.004:  # and a struck-through microphone sits inside it
            g = r * 0.80
            box = QRectF(cx - g / 2.0, cy - g / 2.0, g, g)
            sa = a * mu
            if dark:
                ink, under = QColor(255, 255, 255, int(235 * sa)), QColor(0, 6, 30, int(90 * sa))
            else:
                ink, under = QColor(46, 50, 58, int(235 * sa)), QColor(255, 255, 255, int(170 * sa))
            paint_mic(p, box.translated(0, 0.8), under, max(1.2, g / 20.0 * 2.2), struck=1.0)
            paint_mic(p, box, ink, max(1.0, g / 20.0 * 1.7), struck=1.0)
    if f.arc > 0.004:  # connecting: light running round a third of the rim
        a = f.arc * k
        w = max(2.4, r * 0.16)
        ra = r - w * 0.5 - max(1.0, r * 0.04)
        head = ARC_AT - math.degrees(f.spin)  # it runs clockwise
        rect = QRectF(cx - ra, cy - ra, 2 * ra, 2 * ra)
        arc = QPainterPath()
        gap = ARC_GAP * clamp(f.arc_gap, 0.0, 1.0)
        if gap > 0.5:  # reconnecting: the line is broken in the middle
            half = (ARC_SPAN - gap) / 2.0
            arc.arcMoveTo(rect, head)
            arc.arcTo(rect, head, half)
            arc.arcMoveTo(rect, head + half + gap)
            arc.arcTo(rect, head + half + gap, half)
        else:
            arc.arcMoveTo(rect, head)
            arc.arcTo(rect, head, ARC_SPAN)
        col = _lighter(f.c2, 0.45) if dark else _deep(f.c0, 0.55)
        layers = (
            (w + 1.8, (30.0, 6.0, 0.0) if dark else (255.0, 255.0, 255.0), 0.34 if dark else 0.55),
            (w, col, 1.0),
            (max(0.7, w * 0.36), (255.0, 255.0, 255.0), 0.95),
        )
        for width, c, alpha in layers:
            cg = QConicalGradient(QPointF(cx, cy), head)
            cg.setColorAt(0.0, _mix(c, alpha * a))  # the head, leading as it turns clockwise
            cg.setColorAt(ARC_SPAN / 360.0 * 0.7, _mix(c, alpha * a * 0.9))
            cg.setColorAt(ARC_SPAN / 360.0, _mix(c, alpha * a * 0.3))
            cg.setColorAt(ARC_SPAN / 360.0 + 0.02, _mix(c, 0.0))
            cg.setColorAt(0.999, _mix(c, alpha * a))
            pen = QPen(QBrush(cg), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(arc)
    p.restore()


def _paint_sign(p: QPainter, f: OrbFrame, cx: float, cy: float, rad: float, dark: bool) -> None:
    """A painted sign inside the drop, so paused, error and done never rely on colour alone.

    On light glass the sign is a deep shade of the state's colour with a light
    edge below it (pressed into the glass); on dark glass it is white.
    """
    if not f.sign or f.sign_t <= 0.0 or f.ring > 0.3:
        return
    s = rad / 25.0
    if dark:
        ink = QColor(255, 255, 255, int(240 * f.sign_t))
        under = QColor(0, 0, 0, int(80 * f.sign_t))
    else:
        c = f.c0
        ink = QColor(int(c[0] * 0.42), int(c[1] * 0.42), int(c[2] * 0.42), int(235 * f.sign_t))
        under = QColor(255, 255, 255, int(150 * f.sign_t))
    p.save()
    p.translate(cx, cy)
    p.scale(s, s)
    if f.sign == "pause":
        for color, dy in ((under, 0.8), (ink, 0.0)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(-6.2, -8.0 + dy, 4.4, 16.0), 2.2, 2.2)
            p.drawRoundedRect(QRectF(1.8, -8.0 + dy, 4.4, 16.0), 2.2, 2.2)
    elif f.sign == "error":
        for color, dy in ((under, 0.8), (ink, 0.0)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(-2.3, -9.5 + dy, 4.6, 12.5), 2.3, 2.3)
            p.drawEllipse(QPointF(0.0, 7.0 + dy), 2.6, 2.6)
    elif f.sign == "check":
        a, b, c = (-7.5, 0.5), (-2.4, 5.6), (7.8, -5.0)
        l1, l2 = math.hypot(b[0] - a[0], b[1] - a[1]), math.hypot(c[0] - b[0], c[1] - b[1])
        drawn = f.sign_t * (l1 + l2)
        path = QPainterPath(QPointF(*a))
        if drawn <= l1:
            k = drawn / l1
            path.lineTo(QPointF(lerp(a[0], b[0], k), lerp(a[1], b[1], k)))
        else:
            k = (drawn - l1) / l2
            path.lineTo(QPointF(*b))
            path.lineTo(QPointF(lerp(b[0], c[0], k), lerp(b[1], c[1], k)))
        for color, w, dy in ((under, 5.0, 0.8), (ink, 3.6, 0.0)):
            pen = QPen(color, w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path.translated(0, dy))
    p.restore()


# --------------------------------------------------------------------------- the microphone glyph, and the mute button


def _mic_path() -> QPainterPath:
    """A microphone on a 20-unit grid (the same drawing as the windows' "mic" glyph)."""
    s = QPainterPath()
    s.addRoundedRect(QRectF(7.25, 2.5, 5.5, 9.5), 2.75, 2.75)
    s.moveTo(4.75, 9.5)
    s.arcTo(QRectF(4.75, 4.25, 10.5, 10.5), 180, 180)
    s.moveTo(10, 14.75)
    s.lineTo(10, 17.5)
    s.moveTo(7.5, 17.5)
    s.lineTo(12.5, 17.5)
    return s


_STRIKE = ((3.6, 2.8), (16.4, 17.2))  # the stroke through a muted microphone, top left to bottom right


def paint_mic(p: QPainter, rect: QRectF, color: QColor, width: float, struck: float = 0.0) -> None:
    """A line microphone in ``rect`` (any size), stroked ``width`` device-independent px.
    ``struck`` (0..1) draws the stroke through it, cut cleanly out of the microphone."""
    if color.alpha() <= 0:
        return
    k = rect.width() / 20.0
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.translate(rect.topLeft())
    p.scale(k, rect.height() / 20.0)
    w = width / max(0.01, k)
    pen = QPen(color, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    struck = clamp(struck, 0.0, 1.0)
    (x0, y0), (x1, y1) = _STRIKE
    x1, y1 = lerp(x0, x1, struck), lerp(y0, y1, struck)
    if struck > 0.01:
        slash = QPainterPath(QPointF(x0, y0))
        slash.lineTo(QPointF(x1, y1))
        from PySide6.QtGui import QPainterPathStroker

        stroker = QPainterPathStroker()
        stroker.setWidth(w * 2.6)
        stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
        room = QPainterPath()
        room.addRect(QRectF(-2.0, -2.0, 24.0, 24.0))
        p.setClipPath(room.subtracted(stroker.createStroke(slash)))
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(_mic_path())
    if struck > 0.01:
        p.setClipping(False)
        p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    p.restore()


def paint_mute_button(
    p: QPainter, box: Box, *, pal: theme.Palette, muted: float, hover: float = 0.0, press: float = 0.0,
    placed: Placed | None = None, clarity: float = 0.0, opacity: float = 1.0,
) -> None:
    """The small glass button beside the resting orb: a microphone, struck
    through while muted (``muted`` 0..1 eases the stroke in). Hovered it
    brightens, pressed it gives a little. Painted like every other glass
    element; the click itself is caught by a separate window (``overlay_hit``)."""
    if opacity <= 0.004:
        return
    dark = pal.name == "dark"
    x, y, w, h = box
    rect = QRectF(x, y, w, h)
    c = rect.center()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * opacity)
    s = 1.0 - 0.06 * clamp(press, 0.0, 1.0)
    if s < 0.999:
        p.translate(c)
        p.scale(s, s)
        p.translate(-c)
    r = h / 2.0
    shape = QPainterPath()
    shape.addEllipse(rect)  # round, like the orb beside it
    paint_shadow(p, rect, r, dark=dark, blur=8.0, drop=3.0)
    paint_glass(p, shape, rect, level="thin", dark=dark, placed=placed, clarity=clarity, text=True, rim=3.0)
    lift = clamp(0.55 * hover + 0.6 * press + 0.35 * muted, 0.0, 1.4)  # muted: it stays a little pressed in
    if lift > 0.01:
        p.save()
        p.setClipPath(shape)
        glass.paint_inner(p, rect.adjusted(2.0, 2.0, -2.0, -2.0), r - 2.0, dark=dark, strength=0.55 + 0.7 * lift)
        p.restore()
    g = MUTE_GLYPH
    glyph = QRectF(c.x() - g / 2.0, c.y() - g / 2.0, g, g)
    paint_mic(p, glyph, theme.color(pal.text), 1.6, struck=muted)
    p.restore()


def camera_badge_box(f: OrbFrame, mon: Monitor, *, rtl: bool = False) -> Box:
    """Where the camera badge sits: on the orb's upper rim, on the trailing side (the mute button
    takes the leading one), in local DIPs. It follows the orb wherever it goes."""
    cx, cy = mon.to_local(f.x, f.y)
    r = max(6.0, f.radius) * 0.74
    side = -1.0 if rtl else 1.0
    d = CAMERA_BADGE_D
    return (cx + side * r - d / 2.0, cy - r - d / 2.0, d, d)


def paint_camera_badge(p: QPainter, box: Box, *, opacity: float = 1.0) -> None:
    """A small red disc with a white camera: the webcam is on and the conversation sees it."""
    if opacity <= 0.004:
        return
    x, y, w, h = box
    rect = QRectF(x, y, w, h)
    c = rect.center()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * opacity)
    p.setPen(QPen(QColor(255, 255, 255, 235), 1.5))
    p.setBrush(CAMERA_RED)
    p.drawEllipse(rect.adjusted(0.75, 0.75, -0.75, -0.75))
    s = w / CAMERA_BADGE_D
    body = QRectF(c.x() - 6.0 * s, c.y() - 3.6 * s, 8.4 * s, 7.2 * s)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255))
    p.drawRoundedRect(body, 1.6 * s, 1.6 * s)
    lens = QPainterPath(QPointF(body.right() + 0.6 * s, c.y() - 0.9 * s))
    lens.lineTo(QPointF(body.right() + 3.8 * s, c.y() - 3.2 * s))
    lens.lineTo(QPointF(body.right() + 3.8 * s, c.y() + 3.2 * s))
    lens.lineTo(QPointF(body.right() + 0.6 * s, c.y() + 0.9 * s))
    lens.closeSubpath()
    p.drawPath(lens)
    p.restore()


def private_badge_box(f: OrbFrame, mon: Monitor, *, rtl: bool = False) -> Box:
    """Where the private badge sits: on the orb's upper rim, on the leading side (the camera badge
    takes the trailing one), in local DIPs. It follows the orb wherever it goes."""
    cx, cy = mon.to_local(f.x, f.y)
    r = max(6.0, f.radius) * 0.74
    side = 1.0 if rtl else -1.0
    d = PRIVATE_BADGE_D
    return (cx + side * r - d / 2.0, cy - r - d / 2.0, d, d)


def paint_private_badge(p: QPainter, box: Box, *, opacity: float = 1.0) -> None:
    """A small orange disc with a dark shield: the conversation is private (nothing is kept)."""
    if opacity <= 0.004:
        return
    x, y, w, h = box
    rect = QRectF(x, y, w, h)
    c = rect.center()
    s = w / PRIVATE_BADGE_D
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * opacity)
    p.setPen(QPen(QColor(255, 255, 255, 235), 1.5))
    p.setBrush(theme.color(theme.BRAND))
    p.drawEllipse(rect.adjusted(0.75, 0.75, -0.75, -0.75))
    shield = QPainterPath(QPointF(c.x(), c.y() - 5.6 * s))
    shield.lineTo(QPointF(c.x() + 4.6 * s, c.y() - 3.8 * s))
    shield.lineTo(QPointF(c.x() + 4.6 * s, c.y() - 0.1 * s))
    shield.cubicTo(QPointF(c.x() + 4.6 * s, c.y() + 3.0 * s), QPointF(c.x() + 2.4 * s, c.y() + 5.0 * s),
                   QPointF(c.x(), c.y() + 6.0 * s))
    shield.cubicTo(QPointF(c.x() - 2.4 * s, c.y() + 5.0 * s), QPointF(c.x() - 4.6 * s, c.y() + 3.0 * s),
                   QPointF(c.x() - 4.6 * s, c.y() - 0.1 * s))
    shield.lineTo(QPointF(c.x() - 4.6 * s, c.y() - 3.8 * s))
    shield.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(PRIVATE_INK)
    p.drawPath(shield)
    p.restore()


def allow_all_badge_box(f: OrbFrame, mon: Monitor, *, rtl: bool = False) -> Box:
    """Where the Allow everything badge sits: on the orb's lower rim, on the trailing side (the camera and
    private badges take the upper rim), in local DIPs. It follows the orb wherever it goes."""
    cx, cy = mon.to_local(f.x, f.y)
    r = max(6.0, f.radius) * 0.74
    side = -1.0 if rtl else 1.0
    d = ALLOW_ALL_BADGE_D
    return (cx + side * r - d / 2.0, cy + r - d / 2.0, d, d)


def bolt_path(c: QPointF, s: float) -> QPainterPath:
    """A lightning bolt centred on ``c``, ``s`` DIPs per unit (about 12 units tall)."""
    bolt = QPainterPath(QPointF(c.x() + 1.4 * s, c.y() - 6.2 * s))
    bolt.lineTo(QPointF(c.x() - 3.9 * s, c.y() + 0.9 * s))
    bolt.lineTo(QPointF(c.x() - 0.4 * s, c.y() + 0.9 * s))
    bolt.lineTo(QPointF(c.x() - 1.4 * s, c.y() + 6.2 * s))
    bolt.lineTo(QPointF(c.x() + 3.9 * s, c.y() - 0.9 * s))
    bolt.lineTo(QPointF(c.x() + 0.4 * s, c.y() - 0.9 * s))
    bolt.closeSubpath()
    return bolt


def paint_allow_all_badge(p: QPainter, box: Box, *, opacity: float = 1.0) -> None:
    """A small orange disc with a dark lightning bolt: Allow everything is on (Voxling acts without asking)."""
    if opacity <= 0.004:
        return
    x, y, w, h = box
    rect = QRectF(x, y, w, h)
    s = w / ALLOW_ALL_BADGE_D
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * opacity)
    p.setPen(QPen(QColor(255, 255, 255, 235), 1.5))
    p.setBrush(theme.color(theme.BRAND))
    p.drawEllipse(rect.adjusted(0.75, 0.75, -0.75, -0.75))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(PRIVATE_INK)
    p.drawPath(bolt_path(rect.center(), s))
    p.restore()


# --------------------------------------------------------------------------- ink


def ink_bounds(item: InkItem, mon: Monitor) -> Box:
    x, y, w, h = mon.box_to_local(item.bbox())
    return (x - INK_PAD, y - INK_PAD, w + 2 * INK_PAD, h + 2 * INK_PAD)


def _stroke(p: QPainter, path: QPainterPath, drawn: float = 1.0) -> None:
    """Luminous orange over a soft dark under-stroke (it holds on a white page, a
    dark app and something orange alike), drawn on up to ``drawn``."""
    length = path.length()
    layers = (
        (INK_WIDTH + 8.0, QColor(4, 8, 30, 26)),
        (INK_WIDTH + 4.0, QColor(4, 8, 30, 60)),
        (INK_WIDTH, INK),
        (1.1, INK_CORE),
    )
    for width, color in layers:
        pen = QPen(color, width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if drawn < 1.0:
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setDashPattern([max(0.001, length * drawn / width), length / width + 10.0])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


def paint_ink(p: QPainter, item: InkItem, mon: Monitor, pal: theme.Palette, now: float) -> None:
    alpha = item.alpha(now)
    if alpha <= 0.0:
        return
    t = item.progress(now)
    if t <= 0.0:
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setOpacity(p.opacity() * alpha)
    v = item.params
    if item.shape == "circle":
        cx, cy = mon.to_local(v[0], v[1])
        r = max(2.0, v[2] / mon.dpr)
        rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        path = QPainterPath()
        path.arcMoveTo(rect, 90.0)
        path.arcTo(rect, 90.0, -360.0)
        _stroke(p, path, t)
    elif item.shape == "arrow":
        x1, y1 = mon.to_local(v[0], v[1])
        x2, y2 = mon.to_local(v[2], v[3])
        length = math.hypot(x2 - x1, y2 - y1)
        if length >= 0.5:
            ux, uy = (x2 - x1) / length, (y2 - y1) / length
            tipx, tipy = x1 + ux * length * t, y1 + uy * length * t
            head = min(ARROW_HEAD, length * 0.45) * min(1.0, t * 2.0)
            path = QPainterPath(QPointF(x1, y1))
            path.lineTo(QPointF(tipx, tipy))
            ang = math.radians(27.0)
            for s in (1.0, -1.0):
                ca, sa = math.cos(ang), math.sin(ang) * s
                bx, by = -(ux * ca - uy * sa), -(ux * sa + uy * ca)
                path.moveTo(QPointF(tipx + bx * head, tipy + by * head))
                path.lineTo(QPointF(tipx, tipy))
            _stroke(p, path)
    else:  # highlight
        x, y, w, h = mon.box_to_local((v[0], v[1], v[2], v[3]))
        rect = QRectF(x, y, w, h)
        radius = min(10.0, w / 2.0, h / 2.0)
        shape = glass.squircle(rect, radius)
        fill = QColor(INK)
        fill.setAlphaF(0.14 * t)
        p.fillPath(shape, fill)
        _stroke(p, shape, t)
    p.restore()


__all__ = [
    "TextBlock", "layout_text", "layout_tail", "paint_orb", "paint_orb_still", "orb_bounds", "orb_glass_box", "orb_path", "orb_outer_radius",
    "paint_text_glass", "paint_say", "paint_ink", "ink_bounds", "paint_mic", "paint_mute_button",
    "camera_badge_box", "paint_camera_badge", "private_badge_box", "paint_private_badge",
    "allow_all_badge_box", "paint_allow_all_badge", "bolt_path",
]
