"""The marker shown while Voxling holds the real mouse: "Voxling is using the mouse".

A small orange glass pill rides just below and to the side of the pointer, with a soft spinner, from the
first step of a burst until the pointer is handed back (``voxling.win.handback``; ``Bridge.mouseHeld``).
Like the outline around a shared window (``share_outline``) it takes no clicks (click-through), never takes
the focus, is registered as one of Voxling's own windows (never a target) and is kept out of every screen
capture (``WDA_EXCLUDEFROMCAPTURE``): it is there for the user's eyes only, never in what Voxling or a
screenshot sees, and the pointer it follows never lands on it.

It follows the pointer with a light timer (about 30 times a second) only while it is shown, and stays on
the pointer's display, flipping to the other side near an edge.
"""
from __future__ import annotations

import logging
import math

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import glass, theme
from . import overlay_win32 as win32
from . import widgets as W
from .i18n import tr

log = logging.getLogger("voxling.ui.mouse_marker")

OFFSET = 22.0  # logical px between the pointer's tip and the pill
PAD_X = 12.0
SPIN_D = 12.0
GAP = 8.0
HEIGHT = 30.0
FOLLOW_MS = 33
SPIN_MS = 1100  # one turn of the spinner


def marker_place(pointer: tuple[float, float], size: tuple[float, float],
                 screen: tuple[float, float, float, float], offset: float = OFFSET) -> tuple[float, float]:
    """The pill's top-left (logical px) for a pointer at ``pointer``: below and to the right of it, or
    flipped left and/or up where the display (``screen``: x, y, w, h) would cut it."""
    px, py = pointer
    w, h = size
    sx, sy, sw, sh = screen
    x = px + offset
    y = py + offset
    if x + w > sx + sw:
        x = px - offset - w
    if y + h > sy + sh:
        y = py - offset - h
    return max(sx, min(x, sx + sw - w)), max(sy, min(y, sy + sh - h))


class MouseMarker(QWidget):
    """Shown while Voxling holds the mouse; ``set_state`` with ``Bridge.mouseHeld``'s payload."""

    def __init__(self, ctx) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.ctx = ctx
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(self.label_text())
        self._held = False
        self._registered = False
        self._excluded = False
        self._angle = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(FOLLOW_MS)
        self._timer.timeout.connect(self._tick)
        self._fit()

    # ------------------------------------------------------------------ state

    @staticmethod
    def label_text() -> str:
        return tr("Voxling is using the mouse")  # tr: a small label by the pointer while Voxling moves the real mouse; it goes away when the pointer is handed back

    @property
    def held(self) -> bool:
        return self._held

    def set_state(self, state: dict) -> None:
        held = bool((state or {}).get("held"))
        if held == self._held:
            return
        self._held = held
        if held:
            self._fit()
            self.follow()
            self.show()
            self._register()
            self._timer.start()
        else:
            self._timer.stop()
            self.hide()

    def excluded_from_capture(self) -> bool:
        """True once Windows was told to leave the marker out of every capture."""
        return self._excluded

    # ------------------------------------------------------------------ placing

    def _fit(self) -> None:
        fm = QFontMetricsF(theme.font(9.5, 650, text=self.label_text()))
        width = PAD_X + SPIN_D + GAP + fm.horizontalAdvance(self.label_text()) + PAD_X
        m = glass.shadow_margin()
        self.resize(int(math.ceil(width + 2 * m)), int(math.ceil(HEIGHT + 2 * m)))

    def follow(self) -> None:
        pos = QCursor.pos()
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        g = screen.geometry()
        m = glass.shadow_margin()
        x, y = marker_place((pos.x(), pos.y()), (self.width() - 2 * m, self.height() - 2 * m),
                            (g.x(), g.y(), g.width(), g.height()))
        self.move(round(x - m), round(y - m))

    def _tick(self) -> None:
        self._angle = (self._angle + 360.0 * FOLLOW_MS / SPIN_MS) % 360.0
        self.follow()
        self.update()

    def _register(self) -> None:
        if self._registered:
            return
        self._registered = True
        W.register_window(self.ctx, self)  # Voxling's own: never a target
        try:
            hwnd = int(self.winId())
            win32.ensure_ex_style(hwnd, win32.WS_EX_TRANSPARENT | win32.WS_EX_LAYERED | win32.WS_EX_TOOLWINDOW
                                  | win32.WS_EX_NOACTIVATE)
        except Exception:  # noqa: BLE001
            log.debug("could not make the mouse marker click-through", exc_info=True)
        self._excluded = self._exclude()

    def _exclude(self) -> bool:
        """Keep the marker out of every screen capture (Voxling's own and screenshots alike)."""
        if not win32.is_windows():
            return False
        try:
            from ..win.shell import exclude_from_capture

            return bool(exclude_from_capture(int(self.winId())))
        except Exception:  # noqa: BLE001
            log.debug("could not keep the mouse marker out of captures", exc_info=True)
            return False

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)

    # ------------------------------------------------------------------ painting

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.paint(p)
        p.end()

    def paint(self, p: QPainter) -> None:
        pal = theme.palette(getattr(self.ctx.settings, "theme", "system"))
        dark = pal.name == "dark"
        accent = QColor(pal.accent)
        m = glass.shadow_margin()
        pill = QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)
        tint = QColor(accent)
        glass.paint_glass(p, pill, pill.height() / 2, None, level="regular", dark=dark, accent=tint)
        # the accent laid over the glass, deep enough that its words keep their contrast (theme.Palette.accent_text)
        wash = QColor(accent)
        wash.setAlpha(222)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(wash)
        p.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        cy = pill.center().y()
        spin_x = pill.right() - PAD_X - SPIN_D if rtl else pill.left() + PAD_X
        ring = QRectF(spin_x, cy - SPIN_D / 2, SPIN_D, SPIN_D)
        ink = QColor(pal.accent_text)
        faint = QColor(ink)
        faint.setAlpha(70)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(faint, 2.0))
        p.drawEllipse(ring)
        p.setPen(QPen(ink, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(ring, int(-self._angle * 16), int(100 * 16))
        text = self.label_text()
        p.setFont(theme.font(9.5, 650, text=text))
        p.setPen(ink)
        if rtl:
            box = QRectF(pill.left() + PAD_X, pill.top(), spin_x - GAP - pill.left() - PAD_X, pill.height())
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight
        else:
            left = spin_x + SPIN_D + GAP
            box = QRectF(left, pill.top(), pill.right() - PAD_X - left, pill.height())
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        p.drawText(box, int(align), text)
