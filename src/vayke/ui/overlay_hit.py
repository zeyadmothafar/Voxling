"""The one spot of the overlay that takes clicks: the resting orb.

The overlay windows are click-through, so a click on the orb would land on
whatever is under it. This small window sits exactly over the orb while it
rests at home and turns a click into "start or end a conversation" (a right
click opens the Ask panel). It never takes focus and is hidden from screen
capture like every other Vayke window. It paints nothing you can see: the
orb is drawn by the overlay underneath; this only catches the click.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from .i18n import tr

HIT_DIAMETER = 60  # DIPs: a little larger than the 56 px orb, so it is easy to hit


class OrbHitSpot(QWidget):
    clicked = Signal()  # left button: start or end a conversation
    menu = Signal()  # right button: the Ask panel

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(HIT_DIAMETER, HIT_DIAMETER)
        self.setAccessibleName("Vayke")  # the brand on its own: not translated
        self.retranslate()
        self._pressed: Qt.MouseButton | None = None

    def retranslate(self) -> None:
        """Re-read the words screen readers hear (the Overlay calls this when the language changes)."""
        self.setAccessibleDescription(tr("Click to start or end a conversation. Right-click to type instead."))  # tr: Read by screen readers for Vayke's resting orb on the desktop.

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt name
        # Windows only delivers clicks to pixels that are not fully transparent,
        # so the disc is filled at the lowest visible alpha: it cannot be seen.
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addEllipse(QPointF(self.width() / 2, self.height() / 2), self.width() / 2, self.height() / 2)
        p.fillPath(path, QColor(0, 0, 0, 1))
        p.end()

    def _inside(self, event: QMouseEvent) -> bool:
        c = self.width() / 2
        d = event.position() - QPointF(c, c)
        return d.x() * d.x() + d.y() * d.y() <= c * c

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._pressed = event.button() if self._inside(event) else None
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pressed, self._pressed = self._pressed, None
        if pressed is None or pressed != event.button() or not self._inside(event):
            return  # a press that slid off the orb does nothing
        if pressed == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        elif pressed == Qt.MouseButton.RightButton:
            self.menu.emit()
        event.accept()
