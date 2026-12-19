"""The spots of the overlay that take clicks: the resting orb, and the mute
button beside it during a conversation.

The overlay windows are click-through, so a click on the orb would land on
whatever is under it. Small windows sit exactly over what can be clicked
while the orb rests at home:

* ``OrbHitSpot`` over the orb turns a click into "start or end a
  conversation" (a right click opens the Ask panel).
* ``MuteSpot`` over the mute button turns a click into "mute or unmute the
  microphone", and says when the pointer is over it or pressing it, so the
  overlay can paint the button's hover and press.
* ``BadgeSpot`` over each small badge on the orb's rim (Allow everything,
  private, camera) says what the badge means in a glass tooltip and to screen
  readers, and turns a click into "change it".

They never take focus and are hidden from screen capture like every other
Voxling window. They paint nothing you can see: the overlay underneath draws
the orb and the button; these only catch the click.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from .i18n import N_, tr

HIT_DIAMETER = 60  # DIPs: a little larger than the 56 px orb, so it is easy to hit
MUTE_HIT_DIAMETER = 36  # DIPs: the 32 px mute button and a little room around it
BADGE_HIT_DIAMETER = 24  # DIPs: a 20 px badge and a little room; it covers only a sliver of the orb's rim

# What each badge on the orb says: (name screen readers hear, what it means and what a click does).
# English here, shown through tr().
BADGE_WORDS: dict[str, tuple[str, str]] = {
    "allow_all": (
        N_("Allow everything is on"),  # tr: screen-reader name of the orange lightning badge on Voxling's orb
        N_("Allow everything is on: Voxling acts without asking. Money and passwords still ask. "
           "Click to change."),  # tr: the tooltip of the orange lightning badge on the orb; a click opens Settings > Safety
    ),
    "private": (
        N_("Private conversation"),  # tr: screen-reader name of the orange shield badge on Voxling's orb
        N_("Private conversation: nothing is saved. Click to turn it off."),  # tr: the tooltip of the shield badge on the orb
    ),
    "camera": (
        N_("Camera on"),  # tr: screen-reader name of the red camera badge on Voxling's orb
        N_("Voxling can see your camera. Click to turn it off."),  # tr: the tooltip of the red camera badge on the orb
    ),
}
BADGES = tuple(BADGE_WORDS)


class _ClickSpot(QWidget):
    """A round, invisible, never-focused window that catches clicks on its disc."""

    def __init__(self, diameter: int) -> None:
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
        self.setFixedSize(diameter, diameter)
        self._pressed: Qt.MouseButton | None = None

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
        self._press_changed(self._pressed == Qt.MouseButton.LeftButton)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pressed, self._pressed = self._pressed, None
        self._press_changed(False)
        if pressed is None or pressed != event.button() or not self._inside(event):
            return  # a press that slid off the spot does nothing
        self._released(pressed)
        event.accept()

    def _press_changed(self, down: bool) -> None:
        pass

    def _released(self, button: Qt.MouseButton) -> None:
        pass


class OrbHitSpot(_ClickSpot):
    clicked = Signal()  # left button: start or end a conversation
    menu = Signal()  # right button: the Ask panel

    def __init__(self) -> None:
        super().__init__(HIT_DIAMETER)
        self.setAccessibleName("Voxling")  # the brand on its own: not translated
        self.cost = ""  # during a conversation: what it has cost so far ("≈ $0.04 so far"), shown on hover
        self.retranslate()

    def retranslate(self) -> None:
        """Re-read the words screen readers hear (the Overlay calls this when the language changes)."""
        how = tr("Click to start or end a conversation. Right-click to type instead.")  # tr: Read by screen readers for Voxling's resting orb on the desktop.
        self.setAccessibleDescription(f"{how} {self.cost}".strip())
        self.setToolTip(self.cost)

    def set_cost(self, text: str) -> None:
        """The orb's quiet detail during a conversation: its cost so far ("" hides it)."""
        if text != self.cost:
            self.cost = text
            self.retranslate()

    def _released(self, button: Qt.MouseButton) -> None:
        if button == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        elif button == Qt.MouseButton.RightButton:
            self.menu.emit()


class MuteSpot(_ClickSpot):
    """Over the mute button beside the resting orb, during a conversation."""

    clicked = Signal()  # left button: mute or unmute the microphone
    hovered = Signal(bool)  # the pointer came onto the button (True) or left it
    pressed = Signal(bool)  # the left button went down on it (True) or came up

    def __init__(self) -> None:
        super().__init__(MUTE_HIT_DIAMETER)
        self.setMouseTracking(True)
        self.muted = False
        self.retranslate()

    def set_muted(self, muted: bool) -> None:
        if bool(muted) != self.muted:
            self.muted = bool(muted)
            self.retranslate()

    def retranslate(self) -> None:
        """The name screen readers hear says what a click does now."""
        if self.muted:
            self.setAccessibleName(tr("Unmute microphone"))  # tr: the small button beside the orb (and a menu item) while the microphone is muted in a conversation
        else:
            self.setAccessibleName(tr("Mute microphone"))  # tr: the small button beside the orb (and a menu item) during a conversation; Voxling stops hearing you until you unmute
        self.setAccessibleDescription(tr("Voxling does not hear you while the microphone is muted."))  # tr: Read by screen readers for the mute button beside the orb

    def enterEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(False)
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.hovered.emit(False)
        self.pressed.emit(False)
        super().hideEvent(event)

    def _press_changed(self, down: bool) -> None:
        self.pressed.emit(down)

    def _released(self, button: Qt.MouseButton) -> None:
        if button == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class BadgeSpot(_ClickSpot):
    """Over one badge on the orb's rim. The pointer on it shows what the badge means (a glass
    tooltip: the window is marked as Voxling's glass); a click asks the overlay to change it."""

    clicked = Signal(str)  # the badge's kind: "allow_all", "private" or "camera"

    def __init__(self, kind: str) -> None:
        super().__init__(BADGE_HIT_DIAMETER)
        self.kind = kind
        self.setProperty("voxlingGlass", True)  # its tooltip is thin glass, like every tooltip of Voxling's
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)  # the spot is never the active window
        self.retranslate()

    def retranslate(self) -> None:
        """The words follow the interface language (the Overlay calls this when it changes)."""
        name, means = BADGE_WORDS[self.kind]
        self.setAccessibleName(tr(name))
        self.setAccessibleDescription(tr(means))
        self.setToolTip(tr(means))

    def _released(self, button: Qt.MouseButton) -> None:
        if button == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.kind)
