"""The shell's glass vocabulary: windows, menus, tooltips, scroll bars and the
small pieces every control is painted from.

``glass.py`` makes the material. This module makes the windows out of it:

* ``GlassWindow``   a frameless, see-through top-level window with one live
                    backdrop for its pane, a soft shadow, caption buttons,
                    drag by the header, resize by the edges, and the arrival
                    and leaving motion (grow from 0.94 with opacity, settle).
* ``GlassMenu``     a QMenu painted as regular glass (tray menu, combo popups);
                    one too long for the screen scrolls.
* ``GlassTip``      tooltips as thin glass.
* ``GlassScrollBar`` a thin capsule that shows itself on hover and scroll.
* ``Fx``            hover, press and focus as eased values for a painted control.
* ``paint_control`` / ``paint_focus_ring`` / ``press_scale``: the one way a
                    control is drawn: glass on glass, a top sheen, a specular
                    edge, an orange ring that follows the squircle.

Ink colours (text on glass) are here too: the palette's accent and status
colours are tuned for opaque surfaces and fall under 4.5:1 on light glass, so
text uses ``ink()`` instead.
"""
from __future__ import annotations

import math
import time
import unicodedata
from typing import Any, Callable, Sequence

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetricsF,
    QGuiApplication,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QMenu,
    QProxyStyle,
    QScrollBar,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from . import glass, i18n, motion, theme

# --------------------------------------------------------------------------- palette state

_current: theme.Palette = theme.LIGHT


def use_theme(name: str) -> theme.Palette:
    """Make ``name`` (system | light | dark) the palette painted widgets use."""
    global _current
    _current = theme.palette(name)
    return _current


def pal() -> theme.Palette:
    return _current


def is_dark(p: theme.Palette | None = None) -> bool:
    return (p or _current).name == "dark"


# --------------------------------------------------------------------------- ink: text on glass
#
# Measured against the darkest light glass (luma 0.80, relative luminance
# about 0.6) and the lightest dark glass (luma 0.17, about 0.025):
# every body ink reaches 4.5:1, every secondary ink 3:1 or more.

_INK = {
    "light": {"text": "#15171A", "muted": "#4E545E", "accent": "#963210", "ok": "#0B5E30",
              "warn": "#7A4800", "danger": "#A61B1B", "on-accent": "#FFFFFF"},
    "dark": {"text": "#ECEEF2", "muted": "#A9AFBA", "accent": "#FF8A5C", "ok": "#3DD68A",
             "warn": "#F5B341", "danger": "#FF8A8A", "on-accent": "#0B0F1A"},
}
# Secondary text on glass comes from the shared token when theme has it (4.5:1 on thin glass).
for _name, _hex in getattr(theme, "TEXT_MUTED_ON_GLASS", {}).items():
    if _name in _INK:
        _INK[_name]["muted"] = _hex
_TONE_ALIASES = {"error": "danger", "info": "accent", "faint": "muted"}


def ink(tone: str = "text", p: theme.Palette | None = None) -> QColor:
    """The colour for text (or a line icon) of ``tone`` sitting on glass."""
    table = _INK["dark" if is_dark(p) else "light"]
    return QColor(table.get(_TONE_ALIASES.get(tone, tone), table["text"]))


def ink_hex(tone: str = "text", p: theme.Palette | None = None) -> str:
    return ink(tone, p).name()


def accent_fill(p: theme.Palette | None = None) -> tuple[QColor, QColor]:
    """Top and bottom of the orange fill of a primary control.

    Light: the logo's orange deepened to burnt orange, so white text holds
    4.5:1 at every point of the fill (5.2:1 at the top, 6.9:1 at the bottom;
    4.7:1 or more where the resting sheen lies over the words). Dark: the
    logo's own orange at the bottom, a lighter one at the top, under the
    near-black on-accent ink (5.8:1 or more, 6.1:1 or more under the sheen).
    """
    if is_dark(p):
        return QColor("#FF7038"), QColor(theme.BRAND)
    return QColor("#C23F0C"), QColor("#A3340A")


def danger_fill(p: theme.Palette | None = None) -> tuple[QColor, QColor]:
    """Top and bottom of the red fill of Stop. Its label is white in both
    themes, so the red is deep enough in both for 4.5:1 at every point
    (5.5:1 at the top, 7.4:1 at the bottom; 5.1:1 or more under the sheen)."""
    return QColor("#C43030"), QColor("#A52020")


def selection_color(p: theme.Palette | None = None) -> QColor:
    c = QColor(theme.palette("dark" if is_dark(p) else "light").accent)
    c.setAlphaF(0.42 if is_dark(p) else 0.28)
    return c


# --------------------------------------------------------------------------- geometry and motion constants

FOCUS_PAD = 3.0  # room every control keeps around its body for the focus ring
CONTROL_H = 40  # a control's widget height: a 34 px body and its ring room
PRESS_SCALE = 0.97


def body_rect(widget_rect: QRectF | QRect, pad: float = FOCUS_PAD) -> QRectF:
    r = QRectF(widget_rect)
    return r.adjusted(pad, pad, -pad, -pad)


# --------------------------------------------------------------------------- the caret: orange, drawn by us

class _NoCaretStyle(QProxyStyle):
    """Hides Qt's own text caret so fields can draw an orange one."""

    def pixelMetric(self, metric, option=None, widget=None):  # noqa: N802
        if metric == QStyle.PixelMetric.PM_TextCursorWidth:
            return 0
        return super().pixelMetric(metric, option, widget)


_no_caret: _NoCaretStyle | None = None


def no_caret_style() -> QProxyStyle:
    global _no_caret
    if _no_caret is None:
        _no_caret = _NoCaretStyle()
    return _no_caret


def paint_caret(p: QPainter, x: float, top: float, height: float) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink("accent"))
    p.drawRoundedRect(QRectF(x - 0.9, top, 1.8, height), 0.9, 0.9)
    p.restore()


# --------------------------------------------------------------------------- the one animator, made safe to reuse


class Animator(motion.Animator):
    """``motion.Animator`` that can run more than once.

    A finished QVariantAnimation sits at its end time; setting a new end value
    there makes it report that value at once, so every second run of
    ``motion.Animator.to`` jumps straight to its target. Rewinding first keeps
    the ease.
    """

    def to(self, target: float, ms: int = theme.DUR_STATE) -> None:
        anim = self._anim
        anim.stop()
        anim.blockSignals(True)
        anim.setCurrentTime(0)
        anim.setStartValue(self._value)
        anim.setEndValue(self._value)
        anim.blockSignals(False)
        super().to(target, ms)


# --------------------------------------------------------------------------- Fx: hover, press, focus as eased values


def etype(event) -> Any:
    """``event.type()``, or None for an event type this Qt binding has no name for
    (reading one raises inside an event filter)."""
    try:
        return event.type()
    except Exception:  # noqa: BLE001
        return None


_KEYBOARD_REASONS = (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                     Qt.FocusReason.ShortcutFocusReason, Qt.FocusReason.OtherFocusReason)


class Fx(QObject):
    """Watches a widget and keeps ``hover``, ``press`` and ``focus`` as values
    from 0 to 1 that ease with the one curve. The widget repaints on each step.

    ``ring``: "keyboard" shows the focus ring only when focus came from the
    keyboard (or from code moving it for the user); "always" shows it on any
    focus (text fields); "never" leaves focus to the widget.
    ``space``: Space (and Enter) press the control, like a button.
    """

    def __init__(self, widget: QWidget, *, ring: str = "keyboard", space: bool = True):
        super().__init__(widget)
        self._w = widget
        self.hover = 0.0
        self.press = 0.0
        self.focus = 0.0
        self._ring = ring
        self._space = space
        self._h = Animator(self, lambda v: self._set("hover", v))
        self._p = Animator(self, lambda v: self._set("press", v))
        self._f = Animator(self, lambda v: self._set("focus", v))
        widget.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        widget.installEventFilter(self)

    def _set(self, name: str, value: float) -> None:
        setattr(self, name, value)
        self._w.update()

    def states(self) -> dict[str, float]:
        return {"hover": self.hover, "press": self.press, "focus": self.focus}

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        t = etype(event)
        w = getattr(self, "_w", None)
        if t is None or w is None:
            return False
        if not shiboken6.isValid(w):
            # The widget is being deleted. Qt takes the focus off it from inside its destructor, so FocusOut still comes
            # here; touching ``w`` then raises inside that destructor: an error in the log at best, and an access violation
            # when it was Python code that made Qt delete the widget.
            return False
        if t in (QEvent.Type.HoverEnter, QEvent.Type.Enter):
            if w.isEnabled():
                self._h.to(1.0, theme.DUR_STATE)
        elif t in (QEvent.Type.HoverLeave, QEvent.Type.Leave):
            self._h.to(0.0, theme.DUR_STATE)
        elif t == QEvent.Type.MouseButtonPress:
            if w.isEnabled() and event.button() == Qt.MouseButton.LeftButton:
                self._p.to(1.0, theme.DUR_PRESS)
        elif t == QEvent.Type.MouseButtonRelease:
            self._p.to(0.0, theme.DUR_PRESS)
        elif t == QEvent.Type.KeyPress and self._space:
            assert isinstance(event, QKeyEvent)
            if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat() and w.isEnabled():
                self._p.to(1.0, theme.DUR_PRESS)
        elif t == QEvent.Type.KeyRelease and self._space:
            assert isinstance(event, QKeyEvent)
            if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
                self._p.to(0.0, theme.DUR_PRESS)
        elif t == QEvent.Type.FocusIn:
            if self._ring == "always" or (self._ring == "keyboard" and event.reason() in _KEYBOARD_REASONS):
                self._f.to(1.0, theme.DUR_STATE)
        elif t == QEvent.Type.FocusOut:
            self._f.to(0.0, theme.DUR_STATE)
            self._p.set(0.0)
        elif t == QEvent.Type.EnabledChange:
            if not w.isEnabled():
                self._h.set(0.0)
                self._p.set(0.0)
            w.update()
        return False

    def force_focus_ring(self, on: bool = True) -> None:
        """Show (or drop) the ring now, whatever moved the focus (tests, renders)."""
        self._f.set(1.0 if on else 0.0)


# --------------------------------------------------------------------------- painting a control


class press_scale:  # noqa: N801 - used as a context manager
    """Scale the painter about ``rect``'s centre by the press amount (0..1 -> 1..0.97)."""

    def __init__(self, p: QPainter, rect: QRectF, press: float):
        self.p, self.rect, self.press = p, rect, press

    def __enter__(self) -> QPainter:
        self.p.save()
        if self.press > 0.001:
            s = 1.0 - (1.0 - PRESS_SCALE) * self.press
            c = self.rect.center()
            self.p.translate(c)
            self.p.scale(s, s)
            self.p.translate(-c)
        return self.p

    def __exit__(self, *exc: Any) -> None:
        self.p.restore()


def paint_focus_ring(p: QPainter, body: QRectF, radius: float, amount: float, color: QColor | None = None) -> None:
    """A soft orange ring that follows the control's squircle, ``amount`` 0..1."""
    if amount <= 0.01:
        return
    c = QColor(color) if color is not None else QColor(theme.palette("dark" if is_dark() else "light").accent)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(Qt.BrushStyle.NoBrush)
    glow = QColor(c)
    glow.setAlphaF(0.20 * amount)
    p.setPen(QPen(glow, 4.0))
    p.drawPath(glass.squircle(body.adjusted(-1.6, -1.6, 1.6, 1.6), radius + 1.6))
    line = QColor(c)
    line.setAlphaF(0.95 * amount)
    p.setPen(QPen(line, 1.6))
    p.drawPath(glass.squircle(body.adjusted(-1.2, -1.2, 1.2, 1.2), radius + 1.2))
    p.restore()


def paint_sheen(p: QPainter, shape: QPainterPath, rect: QRectF, amount: float) -> None:
    """Extra light across the top of a control (hover and press brighten it)."""
    if amount <= 0.01:
        return
    p.save()
    p.setClipPath(shape)
    sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.55))
    sheen.setColorAt(0.0, QColor(255, 255, 255, round(min(255, 70 * amount))))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, sheen)
    p.restore()


def paint_filled(p: QPainter, body: QRectF, radius: float, top: QColor, bottom: QColor, *, lift: float = 0.0) -> None:
    """A coloured glass body: the colour, a sheen, the specular edge. ``lift`` 0..1 brightens it."""
    shape = glass.squircle(body, radius)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    fill = QLinearGradient(body.topLeft(), body.bottomLeft())
    t, b = QColor(top), QColor(bottom)
    if lift > 0:
        t, b = t.lighter(100 + round(10 * lift)), b.lighter(100 + round(10 * lift))
    fill.setColorAt(0.0, t)
    fill.setColorAt(1.0, b)
    p.fillPath(shape, fill)
    p.setClipPath(shape)
    sheen = QLinearGradient(body.topLeft(), QPointF(body.left(), body.top() + body.height() * 0.5))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 64 + round(40 * lift)))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(body, sheen)
    p.setClipping(False)
    edge = QLinearGradient(body.topLeft(), body.bottomRight())
    edge.setColorAt(0.0, QColor(255, 255, 255, 170))
    edge.setColorAt(0.5, QColor(255, 255, 255, 30))
    edge.setColorAt(1.0, QColor(255, 255, 255, 80))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(edge, 1.0))
    inner = body.adjusted(0.6, 0.6, -0.6, -0.6)
    p.drawPath(glass.squircle(inner, max(0.0, radius - 0.6)))
    p.restore()


def paint_control(
    p: QPainter,
    body: QRectF,
    radius: float,
    fx: Fx | None = None,
    *,
    kind: str = "secondary",
    enabled: bool = True,
    checked: bool = False,
    rest: float = 0.75,
) -> None:
    """The body of a control, in its state.

    kind: "secondary" (glass on glass), "primary" (orange), "danger" (red, for
    Stop), "ghost" (nothing until hovered), "field" (a text field's well).
    """
    hover = fx.hover if fx else 0.0
    press = fx.press if fx else 0.0
    dark = is_dark()
    if not enabled:
        hover = press = 0.0
    if kind in ("primary", "danger"):
        top, bottom = accent_fill() if kind == "primary" else danger_fill()
        if not enabled:
            p.save()
            p.setOpacity(p.opacity() * 0.45)
        paint_filled(p, body, radius, top, bottom, lift=0.6 * hover + 0.9 * press)
        if not enabled:
            p.restore()
        return
    if kind == "ghost":
        amount = 1.0 if checked else hover * 0.9 + press * 0.5
        if amount <= 0.01:
            return
        p.save()
        p.setOpacity(p.opacity() * min(1.0, amount))
        glass.paint_inner(p, body, radius, dark=dark, strength=1.0 + 0.5 * press)
        p.restore()
        return
    strength = rest + 0.45 * hover + 0.5 * press + (0.35 if checked else 0.0)
    if kind == "field":
        strength = 0.85 + 0.25 * hover
    if not enabled:
        strength *= 0.6
    glass.paint_inner(p, body, radius, dark=dark, strength=strength)
    if press > 0.01:
        paint_sheen(p, glass.squircle(body, radius), body, press * 0.8)


def text_color(enabled: bool = True, tone: str = "text") -> QColor:
    c = ink(tone)
    if not enabled:
        c.setAlphaF(0.45)
    return c


def hairline(p: QPainter, x0: float, x1: float, y: float) -> None:
    """A separator line inside glass: light, not grey."""
    p.save()
    c = QColor(255, 255, 255, 18) if is_dark() else QColor(20, 30, 60, 26)
    p.setPen(QPen(c, 1.0))
    p.drawLine(QPointF(x0, y + 0.5), QPointF(x1, y + 0.5))
    p.restore()


# --------------------------------------------------------------------------- the mark: the glass orb with its orange liquid


#
# The windows carry the same glass drop the user sees on the desktop: the
# overlay's own orb painter, fed an idle frame, so the brand is one object
# everywhere. A still is cached as a pixmap per size, device pixel ratio and
# theme; nothing here animates.

# The orb's look diameter at rest, and the share of a mark's box it fills
# (the rest is room for its soft shadow).
_MARK_FILL = 0.80
_MARK_ENERGY = 0.85
_orb_pixmaps: dict[tuple[int, int, bool, str], QPixmap] = {}


def orb_still_frame(state: str = "idle"):
    """One still OrbFrame of the orb in ``state`` ("idle" or any of the orb's states), centred on
    (0, 0): exactly the still the overlay shows with animations off."""
    from .overlay_model import still_frame

    return still_frame("idle" if state in ("", "off") else state, 0.0, 0.0)


def _identity_monitor():
    from .overlay_geometry import Monitor

    return Monitor("shell", 0, 0, 100000, 100000, 1.0)


def paint_orb_at(p: QPainter, center: QPointF, diameter: float, frame, *, dark: bool) -> None:
    """Paint an OrbFrame centred on ``center`` so its body is about ``diameter`` across.
    The frame keeps its own swell and ripple; only its scale is set here."""
    from .overlay_model import ORB_D
    from .overlay_paint import paint_orb

    base = max(1.0, ORB_D / 2.0)
    scale = (diameter / 2.0) / base
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.translate(center)
    p.scale(scale, scale)
    paint_orb(p, frame._replace(x=0.0, y=0.0), _identity_monitor(), dark=dark)
    p.restore()


def orb_pixmap(size: int, dpr: float = 1.0, dark: bool | None = None, state: str = "idle") -> QPixmap:
    """The mark as a cached still: the idle glass orb in a ``size`` x ``size`` box."""
    dark = is_dark() if dark is None else bool(dark)
    key = (int(size), int(round(dpr * 100)), dark, state)
    pm = _orb_pixmaps.get(key)
    if pm is None:
        pm = QPixmap(max(1, round(size * dpr)), max(1, round(size * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        # The idle bead is smaller than a busy orb; the mark always fills its box the same way.
        frame = orb_still_frame(state)
        # At rest the bead is dim; as a mark in a window it keeps the glow it has when awake.
        frame = frame._replace(radius=_mark_radius(), bloom=0.0, energy=max(frame.energy, _MARK_ENERGY))
        paint_orb_at(p, QPointF(size / 2.0, size / 2.0 - size * 0.03), size * _MARK_FILL, frame, dark=dark)
        p.end()
        if len(_orb_pixmaps) > 48:
            _orb_pixmaps.clear()
        _orb_pixmaps[key] = pm
    return pm


def _mark_radius() -> float:
    from .overlay_model import ORB_D

    return ORB_D / 2.0


def paint_drop(p: QPainter, rect: QRectF, *, alpha: float = 1.0) -> None:
    """Voxling's mark in the windows: the glass orb at rest, as the desktop shows it."""
    size = int(round(min(rect.width(), rect.height())))
    if size <= 0:
        return
    dpr = 1.0
    device = p.device()
    if device is not None:
        try:
            dpr = float(device.devicePixelRatioF())
        except Exception:
            dpr = 1.0
    pm = orb_pixmap(size, dpr)
    p.save()
    p.setOpacity(p.opacity() * alpha)
    c = rect.center()
    p.drawPixmap(QPointF(c.x() - size / 2.0, c.y() - size / 2.0), pm)
    p.restore()


class Drop(QWidget):
    """The mark as a small widget: the glass orb at rest."""

    def __init__(self, size: int = 20, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        paint_drop(p, QRectF(self.rect()))


# --------------------------------------------------------------------------- stylesheet for text on glass


def shell_stylesheet(p: theme.Palette) -> str:
    """Labels and the bare parts of Qt's own editors, on glass. Every control
    paints itself; this only sets type, ink and transparency."""
    fam = '", "'.join(theme.ui_families())  # the UI font, then fonts with Arabic letters
    mono = theme._first_available(theme.MONO_FAMILIES)
    sel = selection_color(p)
    sel_css = f"rgba({sel.red()}, {sel.green()}, {sel.blue()}, {sel.alphaF():.2f})"
    tones = {t: ink_hex(t, p) for t in ("text", "muted", "accent", "ok", "warn", "danger")}
    tones["faint"] = tones["muted"]
    names = ("", "caption", "muted", "lead", "section", "strong", "heading", "title", "display", "mono")
    tone_rules = "\n".join(
        (f'    QLabel#{n}[tone="{t}"] {{ color: {v}; }}' if n else f'    QLabel[tone="{t}"] {{ color: {v}; }}')
        for t, v in tones.items() for n in names
    )
    return f"""
    QWidget {{
        color: {tones['text']};
        font-family: "{fam}";
        font-size: 10.5pt;
        background: transparent;
        selection-background-color: {sel_css};
        selection-color: {tones['text']};
    }}
    QLabel {{ background: transparent; }}
    QLabel#display {{ font-size: 21pt; font-weight: 600; }}
    QLabel#title {{ font-size: 16pt; font-weight: 600; }}
    QLabel#heading {{ font-size: 12pt; font-weight: 600; }}
    QLabel#section {{ font-size: 11.5pt; font-weight: 600; }}
    QLabel#strong {{ font-weight: 600; }}
    QLabel#lead {{ font-size: 12pt; color: {tones['muted']}; }}
    QLabel#muted {{ color: {tones['muted']}; }}
    QLabel#caption {{ font-size: 9.5pt; color: {tones['muted']}; }}
    QLabel#mono {{ font-family: "{mono}"; font-size: 9.5pt; color: {tones['muted']}; }}
{tone_rules}
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QComboBox, QAbstractScrollArea {{
        background: transparent;
        border: none;
        padding: 0px;
    }}
    QAbstractScrollArea > QWidget {{ background: transparent; }}
    QStackedWidget, QFrame {{ background: transparent; border: none; }}
{theme.arabic_rule()}
    """


# --------------------------------------------------------------------------- scroll bars


class GlassScrollBar(QScrollBar):
    """A thin capsule. It shows itself while the area is hovered or scrolled and
    fades away a moment later."""

    WIDTH = 10

    def __init__(self, orientation: Qt.Orientation = Qt.Orientation.Vertical, parent: QWidget | None = None):
        super().__init__(orientation, parent)
        w = self.WIDTH
        self.setStyleSheet(
            f"QScrollBar:vertical {{ width: {w}px; background: transparent; border: none; margin: 4px 0px; }}"
            f"QScrollBar:horizontal {{ height: {w}px; background: transparent; border: none; margin: 0px 4px; }}"
            "QScrollBar::handle { background: transparent; min-height: 28px; min-width: 28px; border: none; }"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; border: none; background: none; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background: none; }"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.seen = 0.0  # 0 hidden .. 1 shown
        self.hot = 0.0
        self._seen = Animator(self, lambda v: self._set("seen", v))
        self._hot = Animator(self, lambda v: self._set("hot", v))
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(1100)
        self._idle.timeout.connect(lambda: None if self.underMouse() else self._seen.to(0.0, theme.DUR_PANE))
        self.valueChanged.connect(lambda _v: self.wake())

    def _set(self, name: str, v: float) -> None:
        setattr(self, name, v)
        self.update()

    def wake(self) -> None:
        if self.maximum() <= self.minimum():
            return
        self._seen.to(1.0, theme.DUR_STATE)
        self._idle.start()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hot.to(1.0, theme.DUR_STATE)
        self.wake()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hot.to(0.0, theme.DUR_STATE)
        self._idle.start()
        super().leaveEvent(event)

    def handle_rect(self) -> QRectF:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        return QRectF(self.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, opt,
                                                  QStyle.SubControl.SC_ScrollBarSlider, self))

    def paintEvent(self, _event) -> None:  # noqa: N802
        if self.maximum() <= self.minimum() or self.seen <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        h = self.handle_rect()
        thick = 4.0 + 2.5 * self.hot
        if self.orientation() == Qt.Orientation.Vertical:
            r = QRectF(h.center().x() - thick / 2, h.top() + 1, thick, max(12.0, h.height() - 2))
        else:
            r = QRectF(h.left() + 1, h.center().y() - thick / 2, max(12.0, h.width() - 2), thick)
        c = ink("text")
        c.setAlphaF((0.30 + 0.22 * self.hot) * self.seen)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(r, thick / 2, thick / 2)


def glass_scrollbars(area) -> None:
    """Give a scroll area (or list, or text edit) glass scroll bars that wake on hover."""
    v = GlassScrollBar(Qt.Orientation.Vertical)
    hz = GlassScrollBar(Qt.Orientation.Horizontal)
    area.setVerticalScrollBar(v)
    area.setHorizontalScrollBar(hz)
    area.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
    area.viewport().installEventFilter(_ScrollWaker(area, v))


class _ScrollWaker(QObject):
    def __init__(self, area, bar: GlassScrollBar):
        super().__init__(area)
        self._bar = bar

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if etype(event) in (QEvent.Type.Enter, QEvent.Type.HoverEnter, QEvent.Type.Wheel):
            self._bar.wake()
        return False


# --------------------------------------------------------------------------- tooltips as thin glass


class GlassTip(QWidget):
    """The tooltip: a small capsule of thin glass near the pointer."""

    MAX_W = 300

    def __init__(self) -> None:
        # WindowTransparentForInput: the window's shadow margin reaches under the
        # pointer; if Windows let it take the mouse, the widget under it would
        # get a Leave, the tip would hide, the pointer would be back over the
        # widget, and the tip would blink on and off for as long as you hover.
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.text = ""
        self.snap_behind = None  # a made-up backdrop for renders
        self._m = glass.shadow_margin()
        self.backdrop = glass.Backdrop(self, self._pane, 14, "thin")
        self.backdrop.changed.connect(self.update)
        self._hide = QTimer(self)
        self._hide.setSingleShot(True)
        self._hide.timeout.connect(self.hide)

    def _pane(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self._m, self._m, -self._m, -self._m)

    pane_rect = _pane

    def _font(self):
        return theme.font(9.5, text=getattr(self, "text", "") or "")

    def set_text(self, text: str) -> None:
        self.text = text
        fm = QFontMetricsF(self._font())
        r = fm.boundingRect(QRectF(0, 0, self.MAX_W - 24, 1000), int(Qt.TextFlag.TextWordWrap), text)
        # Rounded up (and a pixel spare): a pane a fraction narrower than the text would wrap its last word.
        w = max(40.0, min(self.MAX_W, r.width() + 27))
        h = r.height() + 14
        self.resize(math.ceil(w + 2 * self._m), math.ceil(h + 2 * self._m))
        self.update()

    def show_at(self, global_pos: QPoint, text: str) -> None:
        self.set_text(text)
        pane_w, pane_h = self.width() - 2 * self._m, self.height() - 2 * self._m
        if self.isRightToLeft():  # right to left the tip hangs to the left of the pointer
            x = global_pos.x() - 2 - pane_w - self._m
        else:
            x = global_pos.x() - self._m + 2
        y = global_pos.y() + 20 - self._m
        screen = QGuiApplication.screenAt(global_pos)
        if screen is not None:
            area = screen.availableGeometry()
            if x + self._m + pane_w > area.right():
                x = area.right() - pane_w - self._m - 4
            if x + self._m < area.left():
                x = area.left() - self._m + 4
            if y + self._m + pane_h > area.bottom():
                y = global_pos.y() - 12 - pane_h - self._m
        self.move(x, y)
        self.backdrop.dark = is_dark()
        self.show()
        self.backdrop.refresh()
        self._hide.start(max(3500, 60 * len(text)))

    def showEvent(self, event) -> None:  # noqa: N802
        # Here, not after show(): Qt sends the show event before Windows puts the
        # window on screen, so it has its capture setting before any screenshot can see it.
        super().showEvent(event)
        self.backdrop.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.backdrop.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        pane = self._pane()
        radius = min(14.0, pane.height() / 2)
        paint_pane(p, pane, radius, self.backdrop, "thin", self.snap_behind)
        p.setFont(self._font())
        p.setPen(ink("text"))
        # A tip reads in its own direction (an English tip left untranslated in an
        # Arabic UI still reads left to right); text with no letters follows the UI.
        p.setLayoutDirection(text_direction(self.text, self.layoutDirection()))
        p.drawText(pane.adjusted(13, 6, -13, -6), int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter), self.text)


_RESIZE_CURSORS = frozenset({Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeBDiagCursor,
                             Qt.CursorShape.SizeHorCursor, Qt.CursorShape.SizeVerCursor})


class _TipFilter(QObject):
    """Shows ``GlassTip`` instead of Qt's tooltip for widgets inside Voxling's glass windows.

    It also gives every window of Voxling's the capture setting as it shows,
    including ones no Voxling code creates directly (a text field's right-click
    menu, a combo's list, a message box): hidden from capture when "Let
    screenshots show Voxling" is off. Either way nothing of ours appears in a
    screenshot Voxling sends to a model (``voxling.win.capture.own_windows_hidden``).
    """

    def __init__(self) -> None:
        super().__init__()
        self.tip: GlassTip | None = None

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        t = etype(event)
        if t is None:
            return False
        if t == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            # Sent before the window reaches the screen: excluded before it is ever visible.
            exclude_from_capture(obj)
        elif t in (QEvent.Type.Enter, QEvent.Type.HoverEnter, QEvent.Type.MouseMove) and isinstance(obj, QWidget) \
                and not obj.isWindow():
            # The pointer moved from a window's edge onto a control inside it. The window never hears
            # about that, so its resize arrows would stay and every control would show them.
            win = obj.window()
            if win is not None and win.property("voxlingGlass") and win.cursor().shape() in _RESIZE_CURSORS:
                win.unsetCursor()
        elif t == QEvent.Type.ToolTip and isinstance(obj, QWidget):
            win = obj.window()
            if win is not None and win.property("voxlingGlass"):
                text = obj.toolTip()
                if self.tip is None:
                    self.tip = GlassTip()
                if text:
                    self.tip.show_at(event.globalPos(), text)
                else:
                    self.tip.hide()
                return True
        elif t in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress, QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
            if self.tip is not None and self.tip.isVisible() and isinstance(obj, QWidget) and obj is not self.tip:
                if t == QEvent.Type.Leave and self._still_over(obj):
                    return False  # a Leave while the pointer is still on the widget: keep the tip
                self.tip.hide()
        return False


    @staticmethod
    def _still_over(obj: QWidget) -> bool:
        try:
            from PySide6.QtGui import QCursor

            return obj.isVisible() and obj.rect().contains(obj.mapFromGlobal(QCursor.pos()))
        except Exception:  # noqa: BLE001
            return False


_tip_filter: _TipFilter | None = None


def exclude_from_capture(window: QWidget) -> None:
    """Give one of our windows the capture setting: out of screen capture when screenshots may not
    show Voxling, in it otherwise (no-op off Windows and offscreen)."""
    if QGuiApplication.platformName() != "windows":
        return
    glass.hidden_from_capture(window)


def install_glass_tooltips() -> None:
    global _tip_filter
    app = QApplication.instance()
    if app is None or _tip_filter is not None:
        return
    _tip_filter = _TipFilter()
    app.installEventFilter(_tip_filter)


# --------------------------------------------------------------------------- panes


def paint_pane(p: QPainter, rect: QRectF, radius: float, backdrop: glass.Backdrop | None, level: str,
               snap_behind: Any = None, *, shadow: bool = True) -> None:
    """A pane of glass: live when the backdrop has a render, frosted when not,
    or rendered over ``snap_behind`` (a PIL image of a made-up desktop) for reviews."""
    dark = is_dark()
    if snap_behind is not None:
        dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
        img = glass.render_glass(snap_behind, round(rect.width()), round(rect.height()), radius,
                                 level=level, dark=dark, dpr=dpr)
        if shadow:
            glass.paint_shadow(p, rect, radius, dark=dark)
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawImage(rect, img)
        p.restore()
        return
    live = backdrop if (backdrop is not None and backdrop.enabled) else None
    glass.paint_glass(p, rect, radius, live, level=level, dark=dark, shadow=shadow)


# --------------------------------------------------------------------------- menus


def _screen_rects(screen) -> tuple[QRect, QRect]:
    """A screen: all of it, and what the taskbar leaves free."""
    return screen.geometry(), screen.availableGeometry()


def _letters(text: str) -> str:
    """Text as typing finds it: no case, accents or direction marks."""
    plain = unicodedata.normalize("NFKD", text.replace("&", ""))
    return "".join(c for c in plain if unicodedata.category(c) not in ("Mn", "Cf")).casefold()


class GlassMenu(QMenu):
    """A menu of regular glass. Rows are capsules; the current one is glass on
    glass, a checked one carries an orange dot.

    A menu too tall for its place stays one column and scrolls: the wheel, the
    arrow keys, Page Up and Down, Home, End, typing the start of a row, and a
    glass scroll bar at the trailing edge. ``current`` is the row of the choice
    now in force: such a list opens with it in view.

    The rows stay Qt's own. The menu's top margin is how far they are scrolled,
    so what is drawn, the row under the pointer and the places a screen reader
    is told all come from the same numbers.
    """

    PAD = 6
    ROW_RADIUS = 12.0
    EDGE = 8  # px between the pane and the taskbar
    BAR_ROOM = 8  # px each row gives up at its trailing end for the scroll bar
    LEAST = 5  # rows; a list with less room than this beside its control covers the control
    TYPE_PAUSE_S = 1.0  # typing again after this long starts a new word
    # Qt starts a second column where the rows pass the bottom of the screen less the bottom margin. This
    # margin moves that far down, to some 850 rows (Qt keeps margins in 16 bits, so not further).
    ONE_COLUMN = -30000

    def __init__(self, title: str = "", parent: QWidget | None = None):
        super().__init__(title, parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setProperty("voxlingGlass", True)
        self.M = glass.shadow_margin()
        self.snap_behind = None
        self.min_pane_width = 0
        self.current: Any = None  # the QAction of the choice now in force
        self._most: int | None = None  # the tallest the pane may be (None: up to the screen)
        self._top: int | None = None  # where popup_at puts the window's top edge (None: Windows opened it)
        self._bar: GlassScrollBar | None = None  # made for the first menu that needs it
        self._typed, self._typed_at = "", 0.0
        self.setFont(theme.font(10.5))
        self.setContentsMargins(0, 0, 0, self.ONE_COLUMN)
        self._restyle()
        self.backdrop = glass.Backdrop(self, self.pane_rect, theme.R_CARD, "regular")
        self.backdrop.changed.connect(self.update)
        self._fade = Animator(self, lambda v: self.setWindowOpacity(max(0.0, min(1.0, v))), 1.0)

    def _restyle(self) -> None:
        pad = self.M + self.PAD
        # Room for the check dot at the leading end (36) and a submenu chevron at the trailing end (40).
        lead, trail = 36, 40
        right, left = (lead, trail) if self.isRightToLeft() else (trail, lead)
        self.setStyleSheet(
            f"QMenu {{ background: transparent; border: none; padding: {pad}px; "
            "font-family: " + ", ".join(f'"{f}"' for f in theme.ui_families()) + "; font-size: 10.5pt; }"
            f"QMenu::item {{ padding: 8px {right}px 8px {left}px; border: none; background: transparent; }}"
            "QMenu::separator { height: 9px; background: transparent; margin: 0px; }"
            "QMenu::indicator { width: 0px; height: 0px; }"
            "QMenu::right-arrow { width: 0px; height: 0px; image: none; }"
        )

    def add_submenu(self, title: str) -> "GlassMenu":
        sub = GlassMenu(title, self)
        self.addMenu(sub)
        return sub

    def pane_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self.M, self.M, -self.M, -self.M)

    def sizeHint(self) -> QSize:  # noqa: N802
        s = super().sizeHint()
        if self.min_pane_width:
            s.setWidth(max(s.width(), self.min_pane_width + 2 * self.M))
        pane = self._rows_height() + 2 * self.PAD
        if self._most is not None:
            pane = min(pane, self._most)
        elif pane > _screen_rects(self._screen())[0].height() - 2 * self.M:
            pane = self._whole_rows(self._area(self._screen()).height())
        s.setHeight(int(pane + 2 * self.M))
        return s

    def _screen(self):
        """The screen the menu is on, or opens on when Windows opens it."""
        # Not QWidget.screen(): PySide ties that object's life to this menu, and deleting the menu
        # would then invalidate the screen object for everyone.
        parent = self.parentWidget()
        if self.isVisible():
            at = self.geometry().center()
        elif isinstance(parent, GlassMenu) and parent.isVisible():
            at = parent.geometry().center()
        else:
            at = QCursor.pos()
        return QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()

    def _area(self, screen) -> QRect:
        """Where on ``screen`` the pane may be, from top to bottom: clear of the taskbar, with room for
        the shadow (Qt keeps the whole window on the screen, shadow and all)."""
        whole, free = _screen_rects(screen)
        m = int(self.M)
        return free.adjusted(0, self.EDGE, 0, -self.EDGE) & whole.adjusted(0, m, 0, -m)

    def popup_at(self, pane_top_left: QPoint, control: QRect | None = None) -> None:
        """Open with the visible pane's top-left at ``pane_top_left`` (global).

        ``control`` (global) is what the menu hangs under. Without room for the
        whole list there it opens above the control if that side has more room,
        and scrolls when it does not fit there either.

        Right to left the menu opens toward the leading side instead: the pane's
        top-right sits at ``pane_top_left.x() + min_pane_width`` (a combo popup,
        whose ``min_pane_width`` is the combo's width, lines up with the combo's
        right edge; with no minimum it hangs to the left of the point)."""
        at = QPoint(pane_top_left)
        if self.min_pane_width:
            # Qt lays its rows out to the menu's minimum width, not to sizeHint: without this a row
            # stops where its text does, and the pointer on the rest of the row highlights nothing.
            self.setMinimumWidth(int(self.min_pane_width + 2 * self.M))
        if self.isRightToLeft():
            pane_w = self.sizeHint().width() - 2 * self.M
            at.setX(at.x() + int(self.min_pane_width) - pane_w)
        screen = (QGuiApplication.screenAt(control.center() if control is not None else at)
                  or QGuiApplication.primaryScreen())
        area = self._area(screen)
        end = area.top() + area.height()
        pane_h = self._whole_rows(area.height())
        y = at.y()
        if y + pane_h > end:
            gap = y - (control.top() + control.height()) if control is not None else 0
            above_end = control.top() - gap if control is not None else area.top()
            under, above = end - y, above_end - area.top()
            if control is None or max(under, above) < min(pane_h, self.LEAST * self._row_height() + 2 * self.PAD):
                y = end - pane_h
            elif above > under:
                pane_h = self._whole_rows(above)
                y = above_end - pane_h
            else:
                pane_h = self._whole_rows(under)
        self._most = pane_h
        at.setY(y)
        corner = at - QPoint(self.M, self.M)
        self._top = corner.y()
        if len(QGuiApplication.screens()) > 1 and QGuiApplication.screenAt(corner) != screen:
            # Qt opens a menu on the screen its corner is on. By the edge of a second screen the corner,
            # with the shadow's room, lies on another screen or on none.
            whole = _screen_rects(screen)[0]
            corner = QPoint(max(whole.left(), min(corner.x(), whole.right())),
                            max(whole.top(), min(corner.y(), whole.bottom())))
        self.popup(corner)

    def changeEvent(self, event) -> None:  # noqa: N802
        if etype(event) == QEvent.Type.LayoutDirectionChange:
            self._restyle()
        super().changeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._top is not None:
            if self.y() != self._top or self.height() != self.sizeHint().height():
                self.setGeometry(self.x(), self._top, self.width(), self.sizeHint().height())
        else:
            # Opened by Windows at the pointer (the tray): put the pane, not the shadow, there.
            cur = QCursor.pos()
            g = self.geometry()
            dx = dy = 0
            if abs(g.bottom() - cur.y()) <= 6:
                dy = self.M
            elif abs(g.top() - cur.y()) <= 6:
                dy = -self.M
            if abs(g.right() - cur.x()) <= 6:
                dx = self.M
            elif abs(g.left() - cur.x()) <= 6:
                dx = -self.M
            if self._rows_height() > self._view().height():  # taller than the screen: up to the taskbar
                area, pane_h = self._area(self._screen()), g.height() - 2 * self.M
                top = area.top() if cur.y() < area.center().y() else area.top() + area.height() - pane_h
                dy = top - self.M - g.y()
            if dx or dy:
                self.move(self.x() + dx, self.y() + dy)
        self._typed = ""
        self._measure()
        if self._scrolls():
            self._bar.setValue(0)
            if self.current in self._rows():  # with as many rows above it as below it, where there are any
                row = self.actionGeometry(self.current).height()
                self._keep_in_view(self.current, (int(self._view().height()) // row - 1) // 2 * row)
            self._bar.wake()
        self.backdrop.dark = is_dark()
        self.backdrop.start()
        self.backdrop.refresh()
        if motion.enabled():
            self._fade.set(0.0)
            self._fade.to(1.0, theme.DUR_STATE)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.backdrop.stop()
        self._most = self._top = None
        super().hideEvent(event)

    # ------------------------------------------------------------------ a list too long for its place
    def _rows(self) -> list:
        """The rows that can be picked, top to bottom."""
        return [a for a in self.actions() if a.isVisible() and a.isEnabled() and not a.isSeparator()]

    def _rects(self) -> list[QRect]:
        """Where every row and separator lies, top to bottom, scrolled as they are now."""
        return [r for r in (self.actionGeometry(a) for a in self.actions()) if not r.isEmpty()]

    def _rows_height(self) -> int:
        rects = self._rects()
        return rects[-1].bottom() + 1 - rects[0].top() if rects else 0

    def _row_height(self) -> int:
        return max((self.actionGeometry(a).height() for a in self._rows()[:1]), default=0)

    def _whole_rows(self, most: int) -> int:
        """The pane's height with at most ``most`` px for it: as many whole rows as fit."""
        room = most - 2 * self.PAD
        rects = self._rects()
        ends = [r.bottom() + 1 - rects[0].top() for r in rects]
        return max((e for e in ends if e <= room), default=max(0, room if rects else 0)) + 2 * self.PAD

    def _view(self) -> QRectF:
        """The part of the pane the rows are seen in."""
        return self.pane_rect().adjusted(0, self.PAD, 0, -self.PAD)

    def _scrolls(self) -> bool:
        return self._bar is not None and self._bar.maximum() > 0

    def _measure(self) -> None:
        """How far there is to scroll, after the menu's size or its rows changed."""
        view = self._view()
        over = max(0, int(self._rows_height() - view.height()))
        if self._bar is None:
            if not over:
                return
            self._bar = GlassScrollBar(Qt.Orientation.Vertical, self)
            self._bar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
            self._bar.valueChanged.connect(self._scrolled)
        bar = self._bar
        bar.setPageStep(max(1, int(view.height())))
        bar.setSingleStep(max(1, self._row_height()))
        bar.setRange(0, over)
        x = i18n.mirror_rect(QRectF(view.right() - bar.WIDTH - 2, 0, bar.WIDTH, 0), self.width(), self.isRightToLeft())
        bar.setGeometry(int(x.left()), int(view.top()), bar.WIDTH, int(view.height()))
        bar.setVisible(over > 0)

    def _scrolled(self, px: int) -> None:
        self.setContentsMargins(0, -px, 0, self.ONE_COLUMN)
        self.update()

    def _keep_in_view(self, action, spare: int = 0) -> None:
        """Scroll as little as shows the whole row, with ``spare`` px more on either side."""
        if action is None or not self._scrolls():
            return
        view, r = self._view(), self.actionGeometry(action)
        up, down = view.top() + spare - r.top(), r.bottom() + 1 + spare - view.bottom()
        if up > 0:
            self._bar.setValue(self._bar.value() - math.ceil(up))
        elif down > 0:
            self._bar.setValue(self._bar.value() + math.ceil(down))

    def _light(self, action) -> None:
        """Make ``action`` the lit row, without opening its submenu (``setActiveAction`` opens it at once)."""
        rows = self._rows()
        i = rows.index(action)
        plain = next((n for n in range(len(rows)) if rows[i - n].menu() is None), 0)
        self.setActiveAction(rows[i - plain])
        for _ in range(plain):  # on to it with the arrow key, which only lights a row
            super().keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._measure()

    def actionEvent(self, event) -> None:  # noqa: N802
        super().actionEvent(event)
        if self.isVisible():
            self._measure()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        rows = self._rows()
        if not self._scrolls() or not rows:
            super().keyPressEvent(event)
            return
        key, lit = event.key(), self.activeAction()
        here = lit if lit in rows else self.current if self.current in rows else None
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and lit is None:  # the first press only shows where you are
            self._light(here or rows[0])
            self._keep_in_view(here or rows[0])
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if lit is None and here is not None:
                self._light(here)  # the keys start from the choice now in force
            super().keyPressEvent(event)
            self._keep_in_view(self.activeAction())
            return
        i = rows.index(here) if here is not None else 0
        if key == Qt.Key.Key_Home:
            to = rows[0]
        elif key == Qt.Key.Key_End:
            to = rows[-1]
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            r = self.actionGeometry(rows[i])
            page = int(self._view().height()) - r.height()
            if key == Qt.Key.Key_PageDown:
                to = [a for a in rows[i:] if self.actionGeometry(a).top() <= r.top() + page][-1]
            else:
                to = [a for a in rows[:i + 1] if self.actionGeometry(a).top() >= r.top() - page][0]
        else:
            to = self._typed_row(event, rows, i if here is not None else -1)
            if to is None:
                super().keyPressEvent(event)
                return
        self._light(to)
        self._keep_in_view(to)
        event.accept()

    def _typed_row(self, event: QKeyEvent, rows: list, here: int):
        """The row that begins with what is being typed: the next one for one letter (again and again
        for the same letter), the row lit now or the next one for more. None when it was not typing."""
        text = event.text()
        held = event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                                    | Qt.KeyboardModifier.MetaModifier)
        now = time.monotonic()
        if now - self._typed_at > self.TYPE_PAUSE_S:
            self._typed = ""
        if held or not text or not text.isprintable() or (text.isspace() and not self._typed):
            return None
        self._typed, self._typed_at = self._typed + _letters(text), now
        word = self._typed
        if word == word[:1] * len(word):
            word, start = word[:1], here + 1
        else:
            start = max(0, here)
        order = rows[start:] + rows[:start]
        return next((a for a in order if _letters(a.text()).startswith(word)), rows[max(0, here)])

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self._scrolls():
            super().wheelEvent(event)
            return
        event.accept()
        at = event.position()
        if not self.pane_rect().contains(at):
            return
        self._bar.wheelEvent(event)  # Qt's own sum of a touchpad's small steps
        event.accept()  # at either end the bar leaves it to others
        self._bar.wake()
        under = self.actionAt(at.toPoint()) if self._view().contains(at) else None
        if under in self._rows() and under is not self.activeAction():
            self._light(under)

    def _on_rows(self, event: QMouseEvent) -> QMouseEvent:
        """A row scrolled out of sight goes on under the pane's edge and shadow. There the pointer is on
        no row, so Qt is told of a place beside them."""
        at = event.position()
        view = self._view()
        if not self._scrolls() or view.top() <= at.y() < view.bottom() or not self.rect().contains(at.toPoint()):
            return event
        return QMouseEvent(event.type(), QPointF(0, at.y()), event.globalPosition(), event.button(), event.buttons(),
                           event.modifiers())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._scrolls():
            self._bar.wake()
        super().mouseMoveEvent(self._on_rows(event))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        super().mousePressEvent(self._on_rows(event))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        super().mouseReleaseEvent(self._on_rows(event))

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        pane = self.pane_rect()
        paint_pane(p, pane, theme.R_CARD, self.backdrop, "regular", self.snap_behind)
        active = self.activeAction()
        rtl = self.isRightToLeft()
        scrolls, view = self._scrolls(), self._view()
        if scrolls:
            for more, y in ((self._bar.value() > 0, view.top() - 1),
                            (self._bar.value() < self._bar.maximum(), view.bottom())):
                if more:  # a hairline where the list goes on
                    hairline(p, pane.left() + 16, pane.right() - 16, y)
            p.setClipRect(view)
        from .widgets import paint_glyph  # the line icons live with the other widgets

        for a in self.actions():
            if not a.isVisible():
                continue
            r = QRectF(self.actionGeometry(a))
            if r.isEmpty():
                continue
            if a.isSeparator():
                hairline(p, pane.left() + 16, pane.right() - 16, r.center().y())
                continue
            if scrolls and (r.bottom() < view.top() or r.top() > view.bottom()):
                continue
            # ``ahead`` is the row as it lies left to right; ``row`` is where it is drawn.
            ahead = QRectF(pane.left() + self.PAD, r.top() + 1,
                           pane.width() - 2 * self.PAD - (self.BAR_ROOM if scrolls else 0), r.height() - 2)
            row = i18n.mirror_rect(ahead, self.width(), rtl)
            enabled = a.isEnabled()
            if a is active and enabled:
                glass.paint_inner(p, row, min(self.ROW_RADIUS, row.height() / 2), dark=is_dark(), strength=1.25)
            if a.isCheckable() and a.isChecked():  # the dot sits at the leading end
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(ink("accent"))
                p.drawEllipse(QPointF(i18n.mirror_x(ahead.left() + 16, self.width(), rtl), row.center().y()), 3.6, 3.6)
            f = theme.font(10.5, 600 if a.font().bold() else 400, text=a.text())
            p.setFont(f)
            p.setPen(text_color(enabled))
            text_rect = QRectF(row.left() + 30, row.top(), row.width() - 30 - 30, row.height())
            shown = QFontMetricsF(f).elidedText(a.text().replace("&", ""), Qt.TextElideMode.ElideRight, text_rect.width())
            # AlignLeft is the leading side (the right while right to left); the rect is symmetric.
            p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), shown)
            if a.menu() is not None:  # a submenu chevron at the trailing end, pointing the way it opens
                g = 14.0
                chevron = i18n.mirror_rect(QRectF(ahead.right() - 22, row.center().y() - g / 2, g, g), self.width(), rtl)
                p.save()
                if rtl:
                    c = chevron.center()
                    p.translate(c)
                    p.scale(-1.0, 1.0)
                    p.translate(-c)
                paint_glyph(p, "chevron-right", chevron, text_color(enabled, "muted"))
                p.restore()


# --------------------------------------------------------------------------- cross-fading stacks


class FadeStack(QStackedWidget):
    """A stack whose page changes cross-fade with a small slide (12 px)."""

    SLIDE = 12.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._overlay = _FadeOverlay(self)
        self._overlay.hide()
        self._t = Animator(self, self._step, 1.0)
        self._effect: QGraphicsOpacityEffect | None = None
        self.direction = 1  # +1 forward (new page rises from below), -1 back

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if index == self.currentIndex() or not (0 <= index < self.count()):
            super().setCurrentIndex(index)
            return
        # A change while the last one is still fading: settle that one first, or
        # the page it was bringing in keeps its 0 opacity and stays blank.
        self._settle()
        old = self.currentWidget()
        if not motion.enabled() or not self.isVisible() or old is None:
            super().setCurrentIndex(index)
            return
        before = old.grab()
        super().setCurrentIndex(index)
        new = self.currentWidget()
        after = new.grab()
        self._overlay.set_pixmaps(before, after, self.direction)
        self._overlay.setGeometry(self.rect())
        self._overlay.show()
        self._overlay.raise_()
        self._effect = QGraphicsOpacityEffect(new)
        self._effect.setOpacity(0.0)
        new.setGraphicsEffect(self._effect)
        self._t.set(0.0)
        self._t.to(1.0, theme.DUR_PANE)

    def _step(self, t: float) -> None:
        self._overlay.t = t
        self._overlay.update()
        if t >= 1.0:
            self._settle()

    def _settle(self) -> None:
        """End a fade: the overlay goes and the page it brought in is fully shown."""
        self._overlay.hide()
        effect, self._effect = self._effect, None
        if effect is not None:
            for i in range(self.count()):
                w = self.widget(i)
                if w is not None and w.graphicsEffect() is effect:
                    w.setGraphicsEffect(None)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())


class _FadeOverlay(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.before: QPixmap | None = None
        self.after: QPixmap | None = None
        self.t = 1.0
        self.direction = 1

    def set_pixmaps(self, before: QPixmap, after: QPixmap, direction: int) -> None:
        self.before, self.after, self.direction, self.t = before, after, direction, 0.0

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        t = self.t
        slide = FadeStack.SLIDE * self.direction
        if self.before is not None:
            p.setOpacity(max(0.0, 1.0 - t * 1.6))
            p.drawPixmap(QPointF(0, -slide * t * 0.5), self.before)
        if self.after is not None:
            p.setOpacity(t)
            p.drawPixmap(QPointF(0, slide * (1.0 - t)), self.after)


# --------------------------------------------------------------------------- caption buttons


class CaptionButton(QWidget):
    """Close or minimise, drawn as a small glass disc that brightens on hover."""

    clicked = Signal()

    def __init__(self, glyph: str, tip: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.glyph = glyph
        self.setFixedSize(34, 34)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.fx = Fx(self)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        from .widgets import paint_glyph

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = body_rect(self.rect())
        r = body.height() / 2
        enabled = self.isEnabled()
        with press_scale(p, body, self.fx.press):
            paint_control(p, body, r, self.fx, kind="ghost", enabled=enabled)
            g = 15.0
            color = ink("danger") if (self.glyph == "close" and self.fx.hover > 0.5) else ink("text" if self.fx.hover > 0.3 else "muted")
            if not enabled:
                color = text_color(False, "muted")
            paint_glyph(p, self.glyph, QRectF(body.center().x() - g / 2, body.center().y() - g / 2, g, g), color, 1.6)
        paint_focus_ring(p, body, r, self.fx.focus)


# --------------------------------------------------------------------------- the window


_quitting = False


def set_quitting() -> None:
    """The app is quitting: windows close at once instead of playing their leaving motion."""
    global _quitting
    _quitting = True


class GlassWindow(QWidget):
    """A frameless, see-through window whose one pane is live glass.

    Content goes in ``self.body`` (a transparent widget inside the pane). The
    window keeps ``glass.shadow_margin()`` of empty room around the pane for
    the shadow. ``present()`` shows it with the arrival motion; ``dismiss()``
    plays the leaving motion and hides it; Esc dismisses; the top
    ``header_height`` px of the pane drag the window; with ``resizable`` the
    pane's edges resize it.
    """

    def __init__(self, *, level: str = "thick", radius: float = theme.R_WINDOW, tool: bool = False,
                 on_top: bool = False, resizable: bool = True, header_height: int = 56,
                 parent: QWidget | None = None):
        super().__init__(parent)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        flags |= Qt.WindowType.Tool if tool else (Qt.WindowType.Window | Qt.WindowType.WindowMinimizeButtonHint)
        if on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setProperty("voxlingGlass", True)
        self.level = level
        self.radius = float(radius)
        self.resizable = resizable
        self.header_height = header_height
        self.M = glass.shadow_margin()
        self.snap_behind = None  # a made-up desktop (PIL image of the pane's area) for review renders
        self.glass_on = True

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self.M, self.M, self.M, self.M)
        outer.setSpacing(0)
        self.body = QWidget()
        self.body.setObjectName("glassBody")
        outer.addWidget(self.body)

        self.backdrop = glass.Backdrop(self, self.pane_rect, self.radius, level)
        self.backdrop.changed.connect(self.update)

        self.appear = 1.0  # 0 gone .. 1 settled
        self._appear = Animator(self, self._on_appear, 1.0)
        self._leaving = False
        self._after_leave: Callable[[], None] | None = None
        self._snapshot: QPixmap | None = None
        self._effect: QGraphicsOpacityEffect | None = None
        self._really_close = False
        self._drag_from: QPoint | None = None
        self._resize_edges: Qt.Edge | None = None
        self.setMouseTracking(True)
        install_glass_tooltips()

    # ------------------------------------------------------------------ geometry
    def pane_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(self.M, self.M, -self.M, -self.M)

    def set_pane_size(self, w: int, h: int) -> None:
        self.resize(w + 2 * self.M, h + 2 * self.M)

    def set_pane_minimum(self, w: int, h: int) -> None:
        self.setMinimumSize(w + 2 * self.M, h + 2 * self.M)

    def anchor(self) -> QPointF:
        """Where the arrival grows from (window coordinates). The pane's centre by default."""
        return self.pane_rect().center()

    # ------------------------------------------------------------------ glass
    def set_glass(self, on: bool) -> None:
        """See-through glass (on) or frosted (off, for slow PCs)."""
        self.glass_on = bool(on)
        if not on:
            self.backdrop.stop()
            self.backdrop.enabled = False
        else:
            if not self.backdrop.enabled:
                self.backdrop.enabled = True
            if self.isVisible():
                self.backdrop.start()
                self.backdrop.recheck()  # "Let screenshots show Voxling" may have changed: live or ambient
        self.update()

    def set_dark(self, dark: bool) -> None:
        self.backdrop.dark = dark
        self.backdrop.refresh()
        self.update()

    # ------------------------------------------------------------------ arrival and leaving
    def _on_appear(self, v: float) -> None:
        self.appear = v
        if self.isWindow():
            self.setWindowOpacity(max(0.0, min(1.0, v)))
        if v >= 1.0 and not self._leaving:
            self._drop_snapshot()
        self.update()
        if self._leaving and v <= 0.0:
            self._finish_leave()

    def _take_snapshot(self) -> None:
        if self._snapshot is not None:
            return
        self._snapshot = self.body.grab()
        self._effect = QGraphicsOpacityEffect(self.body)
        self._effect.setOpacity(0.0)
        self.body.setGraphicsEffect(self._effect)

    def _drop_snapshot(self) -> None:
        if self._effect is not None and self.body.graphicsEffect() is self._effect:
            self.body.setGraphicsEffect(None)
        self._effect = None
        self._snapshot = None

    def is_animating(self) -> bool:
        return self._snapshot is not None

    def present(self) -> None:
        """Show (if hidden) and bring to the front, arriving with the pane motion."""
        was_visible = self.isVisible() and not self._leaving
        if self.isMinimized():
            self.showNormal()
        self._leaving = False
        self._after_leave = None
        if not was_visible:
            self.before_show()
            if motion.enabled():
                self.appear = 0.0
                self._appear.set(0.0)
                self.setWindowOpacity(0.0)
                self.show()
                self._take_snapshot()
                self._appear.to(1.0, theme.DUR_PANE)
            else:
                self._appear.set(1.0)
                self.setWindowOpacity(1.0)
                self.show()
        else:
            self._appear.to(1.0, theme.DUR_STATE)
        self.bring_to_front()

    def before_show(self) -> None:
        """Place the window before it appears. Subclasses override."""

    def bring_to_front(self) -> None:
        from .widgets import force_foreground

        force_foreground(self)

    def dismiss(self, then: Callable[[], None] | None = None) -> None:
        """Leave in two thirds of the arrival time, then hide."""
        if not self.isVisible():
            if then is not None:
                then()
            return
        if not motion.enabled():
            self._leaving = False
            self.hide()
            if then is not None:
                then()
            return
        self._leaving = True
        self._after_leave = then
        self._take_snapshot()
        self._appear.to(0.0, round(theme.DUR_PANE * 2 / 3))

    def _finish_leave(self) -> None:
        self._leaving = False
        then, self._after_leave = self._after_leave, None
        self.hide()
        self._drop_snapshot()
        self.setWindowOpacity(1.0)
        self.appear = 1.0
        self._appear.set(1.0)
        if then is not None:
            then()

    def closeEvent(self, event) -> None:  # noqa: N802
        # When the app quits, Qt first asks every window to close and cancels the
        # whole quit if one refuses; so while quitting, never refuse.
        if self._really_close or not self.isVisible() or not motion.enabled() or _quitting:
            self._really_close = False
            super().closeEvent(event)
            return
        event.ignore()
        if not self._leaving:
            self.dismiss(self._close_now)

    def _close_now(self) -> None:
        # Not from inside the close that started the leaving: Qt ignores a nested close().
        QTimer.singleShot(0, self._close_for_real)

    def _close_for_real(self) -> None:
        self._really_close = True
        self.close()
        self._really_close = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.glass_on:
            self.backdrop.start()
        self.backdrop.refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.backdrop.stop()
        super().hideEvent(event)

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self.backdrop.refresh()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.backdrop.refresh()

    # ------------------------------------------------------------------ keys
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        if event.key() == Qt.Key.Key_F4 and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ drag and resize
    _EDGE = 6

    def _edges_at(self, pos: QPointF) -> Qt.Edge | None:
        if not self.resizable or self.isMaximized():
            return None
        pane = self.pane_rect()
        e = self._EDGE
        if not pane.adjusted(-e, -e, e, e).contains(pos):
            return None
        edges = Qt.Edge(0)
        if pos.x() <= pane.left() + 3:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= pane.right() - 3:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= pane.top() + 3:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= pane.bottom() - 3:
            edges |= Qt.Edge.BottomEdge
        return edges if edges != Qt.Edge(0) else None

    def _in_header(self, pos: QPointF) -> bool:
        pane = self.pane_rect()
        return pane.contains(pos) and pos.y() <= pane.top() + self.header_height

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        edges = self._edges_at(pos)
        handle = self.windowHandle()
        if edges is not None:
            if handle is not None and handle.startSystemResize(edges):
                event.accept()
                return
        if self._in_header(pos):
            if handle is not None and handle.startSystemMove():
                self.moved_by_user()
                event.accept()
                return
            self._drag_from = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def moved_by_user(self) -> None:
        """The user dragged the window. Subclasses may remember that."""

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_from is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_from)
            self.moved_by_user()
            event.accept()
            return
        edges = self._edges_at(event.position())
        if edges is None:
            self.unsetCursor()
        else:
            diag_a = Qt.Edge.LeftEdge | Qt.Edge.TopEdge
            diag_b = Qt.Edge.RightEdge | Qt.Edge.BottomEdge
            if edges in (diag_a, diag_b):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            else:
                self.setCursor(Qt.CursorShape.SizeVerCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_from = None
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self.cursor().shape() in _RESIZE_CURSORS:
            self.unsetCursor()
        super().leaveEvent(event)

    # ------------------------------------------------------------------ paint
    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        pane = self.pane_rect()
        t = self.appear
        if t < 0.999:
            s = 0.94 + 0.06 * t
            a = self.anchor()
            p.translate(a)
            p.scale(s, s)
            p.translate(-a)
        paint_pane(p, pane, self.radius, self.backdrop if self.glass_on else None, self.level, self.snap_behind)
        self.paint_over_glass(p, pane)
        if self._snapshot is not None:
            p.drawPixmap(QPointF(self.body.geometry().topLeft()), self._snapshot)

    def paint_over_glass(self, p: QPainter, pane: QRectF) -> None:
        """Paint on the glass under the content (column wells, dividers). Subclasses override."""


def stagger_delay(index: int) -> int:
    """How long row ``index`` of a group waits before it appears: 30 ms each, 150 ms at most."""
    return min(150, 30 * max(0, index))


def now_ms() -> float:
    return time.monotonic() * 1000.0


def elide(text: str, font, width: float, mode=Qt.TextElideMode.ElideRight) -> str:
    return QFontMetricsF(font).elidedText(text, mode, max(0.0, width))


def text_direction(text: str, fallback: Qt.LayoutDirection = Qt.LayoutDirection.LeftToRight) -> Qt.LayoutDirection:
    """The direction ``text`` reads in, by its first letter with a direction;
    ``fallback`` (usually the UI's direction) when it has none."""
    import unicodedata

    for ch in text:
        kind = unicodedata.bidirectional(ch)
        if kind in ("R", "AL"):
            return Qt.LayoutDirection.RightToLeft
        if kind == "L":
            return Qt.LayoutDirection.LeftToRight
    return fallback


def text_is_rtl(text: str) -> bool:
    """Does the first letter with a direction read right to left?"""
    import unicodedata

    for ch in text:
        kind = unicodedata.bidirectional(ch)
        if kind in ("R", "AL"):
            return True
        if kind == "L":
            return False
    return False


__all__: Sequence[str] = (
    "use_theme", "pal", "is_dark", "ink", "ink_hex", "accent_fill", "danger_fill", "selection_color",
    "FOCUS_PAD", "CONTROL_H", "body_rect", "no_caret_style", "paint_caret", "Fx", "press_scale",
    "paint_focus_ring", "paint_control", "paint_filled", "text_color", "hairline", "paint_drop", "Drop",
    "orb_still_frame", "paint_orb_at", "orb_pixmap",
    "shell_stylesheet", "GlassScrollBar", "glass_scrollbars", "GlassTip", "install_glass_tooltips",
    "paint_pane", "GlassMenu", "FadeStack", "CaptionButton", "GlassWindow", "stagger_delay", "text_is_rtl",
    "text_direction",
)
