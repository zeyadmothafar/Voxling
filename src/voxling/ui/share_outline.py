"""The soft outline around the one window the user shares.

While Voxling sees only one window (``voxling.core.access``), a thin, glowing
orange outline follows that window and a small label above it says so
("Voxling sees only Excel"). It takes no clicks (click-through), never takes the
focus, and is left out of Voxling's own captures like every Voxling window, so it
never shows in what Voxling sees (the user's screenshots show it, unless "Let
screenshots show Voxling" is off). It hides while the window is minimised or closed, and
when the whole screen is shared again.

The outline is its own small top-most window sized to the shared window plus
a margin, placed in physical px (``overlay_win32``) and moved by a light timer
(four times a second) only while one window is shared.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import overlay_win32 as win32
from . import theme
from . import widgets as W
from .i18n import tr

log = logging.getLogger("voxling.ui.share_outline")

MARGIN = 6  # px between the shared window's edge and the outline (logical)
LABEL_ROOM = 30  # px above the window for the label (logical)
STROKE = 2.5
FOLLOW_MS = 250


def outline_geometry(rect: tuple[int, int, int, int], dpr: float = 1.0,
                     top_limit: int | None = None) -> tuple[tuple[int, int, int, int], bool]:
    """(the outline window's rect in physical px, label above?) for a shared window at ``rect``
    (left, top, right, bottom in physical px). The label goes inside the outline when there is no
    room above the window (``top_limit``: the top of its display)."""
    left, top, right, bottom = rect
    m = round(MARGIN * dpr)
    room = round(LABEL_ROOM * dpr)
    above = top_limit is None or top - m - room >= top_limit
    y = top - m - (room if above else 0)
    return (left - m, y, right - left + 2 * m, bottom - y + m), above


class ShareOutline(QWidget):
    """Shows what is shared; ``set_state`` with ``Bridge.shareChanged``'s payload."""

    def __init__(self, ctx) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.ctx = ctx
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName(tr("Shared window"))  # tr: read by screen readers for the outline around the one window Voxling sees
        self._state: dict = {"shared": False}
        self._label_above = True
        self._registered = False
        self._timer = QTimer(self)
        self._timer.setInterval(FOLLOW_MS)
        self._timer.timeout.connect(self.follow)

    # ------------------------------------------------------------------ state

    def label_text(self) -> str:
        return tr("Voxling sees only {app}", app=str(self._state.get("name") or ""))  # tr: label above the outline of the one window Voxling sees; {app} is an app such as Excel

    def set_state(self, state: dict) -> None:
        self._state = dict(state or {})
        if self._state.get("shared") and not self._state.get("gone"):
            self._timer.start()
            self.follow()
        else:
            self._timer.stop()
            self.hide()
        self.update()

    def follow(self) -> None:
        """Move over the shared window, or hide while it is not on the screen."""
        hwnd = int(self._state.get("hwnd") or 0)
        rect = win32.window_rect(hwnd) if hwnd else None
        if rect is None or rect[2] - rect[0] <= 0 or not self._visible(hwnd):
            self.hide()
            return
        dpr = self.devicePixelRatioF() or 1.0
        mon = win32.monitor_rect_of_window(hwnd)
        geo, self._label_above = outline_geometry(rect, dpr, mon[1] if mon else None)
        if not self.isVisible():
            self.show()
            self._register()
        win32.set_window_rect(int(self.winId()), *geo)

    @staticmethod
    def _visible(hwnd: int) -> bool:
        if not win32.is_windows():
            return False
        try:
            import ctypes

            u = ctypes.windll.user32
            return bool(u.IsWindow(hwnd)) and bool(u.IsWindowVisible(hwnd)) and not u.IsIconic(hwnd)
        except Exception:  # noqa: BLE001
            return False

    def _register(self) -> None:
        if self._registered:
            return
        self._registered = True
        W.register_window(self.ctx, self)  # Voxling's own: never a target, never in what Voxling sees
        try:
            hwnd = int(self.winId())
            win32.ensure_ex_style(hwnd, win32.WS_EX_TRANSPARENT | win32.WS_EX_LAYERED | win32.WS_EX_TOOLWINDOW
                                  | win32.WS_EX_NOACTIVATE)
        except Exception:  # noqa: BLE001
            log.debug("could not make the outline click-through", exc_info=True)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)

    # ------------------------------------------------------------------ painting

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.paint(p, QRectF(self.rect()))
        p.end()

    def paint(self, p: QPainter, area: QRectF) -> None:
        pal = theme.palette(getattr(self.ctx.settings, "theme", "system"))
        accent = QColor(pal.accent)
        top = LABEL_ROOM if self._label_above else 0
        frame = QRectF(area.left() + STROKE, area.top() + top + STROKE,
                       area.width() - 2 * STROKE, area.height() - top - 2 * STROKE)
        for width, alpha in ((10.0, 26), (6.0, 46), (STROKE, 235)):  # a soft glow under a crisp line
            glow = QColor(accent)
            glow.setAlpha(alpha)
            p.setPen(QPen(glow, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(frame, 10, 10)
        # the label: an orange pill with the app's name
        text = self.label_text()
        font = theme.font(9.5, 650)
        fm = QFontMetricsF(font)
        w, h = fm.horizontalAdvance(text) + 24, 24.0
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = area.right() - w - 12 if rtl else area.left() + 12
        y = area.top() + 2 if self._label_above else frame.top() + 8
        pill = QPainterPath()
        pill.addRoundedRect(QRectF(x, y, w, h), h / 2, h / 2)
        fill = QColor(accent).darker(115)
        fill.setAlpha(238)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPath(pill)
        p.setFont(font)
        p.setPen(QColor(pal.accent_text))
        p.drawText(QRectF(x, y, w, h), int(Qt.AlignmentFlag.AlignCenter), text)
