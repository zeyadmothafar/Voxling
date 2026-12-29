"""Floating voice controls and the macOS menu bar entry."""
from __future__ import annotations

import sys
from pathlib import Path
from weakref import WeakMethod

from PySide6.QtCore import QElapsedTimer, QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPen
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QPushButton, QSystemTrayIcon, QWidget

from ..core.text import N_
from ..ui import theme
from ..ui.i18n import notifier, tr
from ..ui.overlay_geometry import Monitor
from ..ui.overlay_glass import capsule, paint_glass, paint_shadow
from ..ui.overlay_model import OrbModel
from ..ui.overlay_paint import layout_tail, muted_on_glass, paint_orb
from .theme import system_palette


_LOCAL = Monitor("macOS orb", 0, 0, 1, 1)
_MARK = Path(__file__).resolve().parents[1] / "ui" / "assets" / "voxling-mark.png"
_STATES = {
    "idle": (N_("Ready"), "off"),
    "connecting": (N_("Connecting"), "connecting"),
    "listening": (N_("Listening"), "listening"),
    "hearing": (N_("Hearing you"), "hearing"),
    "processing": (N_("Thinking"), "thinking"),
    "speaking": (N_("Speaking"), "speaking"),
    "acting": (N_("Working"), "acting"),
    "reconnecting": (N_("Reconnecting"), "reconnecting"),
    "stopping": (N_("Stopping"), "reconnecting"),
    "waiting": (N_("Waiting for your yes"), "paused"),  # a card with Yes and No is open in the window
    "error": (N_("Voice unavailable"), "error"),
}
_ALIASES = {
    "off": "idle",
    "ready": "idle",
    "active": "listening",
    "starting": "connecting",
    "thinking": "processing",
    "responding": "speaking",
    "working": "processing",
}
_ACTIVE = _STATES.keys() - {"idle", "error"}
_SHOW_STATUS = {"reconnecting", "stopping", "waiting", "error"}
_COMPACT_WIDTH = 128
_ORB_FROM_RIGHT = 46


def _reduce_motion() -> bool:
    if sys.platform == "darwin":
        from AppKit import NSWorkspace

        return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
    return False


def _watch_accessibility(panel: _VoicePanel) -> None:
    if sys.platform != "darwin":
        return
    from AppKit import NSWorkspace, NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification
    from Foundation import NSOperationQueue

    center = NSWorkspace.sharedWorkspace().notificationCenter()
    refresh = WeakMethod(panel._refresh_accessibility)

    def changed(_notification):
        callback = refresh()
        if callback is not None:
            callback()

    observer = center.addObserverForName_object_queue_usingBlock_(
        NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification, None, NSOperationQueue.mainQueue(), changed
    )
    panel.destroyed.connect(lambda: center.removeObserver_(observer))


def _show(model: OrbModel, visual: str, label: str, now: float) -> None:
    """Waiting for the user is a state of the task, every other one a state of the voice."""
    waiting = visual == "paused"
    model.set_task("paused" if waiting else "idle", label if waiting else "", now)
    model.set_live("off" if waiting else visual, label, now)


class OrbFace(QWidget):
    """The orb inside the window: the same drop, in the same state, as the floating one."""

    def __init__(self, side: int = 48, *, lit: bool = False):
        """``lit``: the resting drop keeps its colour, where it is large and nothing else says Voxling is there."""
        super().__init__()
        self._lit = lit
        self.state = "idle"
        self._model = OrbModel()
        self._clock = QElapsedTimer()
        self._clock.start()
        self._model.set_home((0, 0), 0)
        self._model.presence.set(1.0)
        self._animation = QTimer(self, singleShot=True)
        self._animation.timeout.connect(self._sync)
        self.set_side(side)

    def set_side(self, side: int) -> None:
        self.setFixedSize(side, side)

    def set_state(self, state: str) -> None:
        self.state = state
        label, visual = _STATES[state]
        _show(self._model, visual, label, self._clock.elapsed())
        self._sync()

    def _sync(self) -> None:
        self._model.animate = not _reduce_motion()
        wake = self._model.advance(self._clock.elapsed())
        self.update()
        if self.isVisible() and self._model.animate and wake is not None:
            self._animation.start(max(16, round(wake)))
        else:
            self._animation.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event):
        self._animation.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        with QPainter(self) as painter:
            painter.translate(QRectF(self.rect()).center())
            scale = self.width() / 78  # the room the drop and its shadow need at their own size
            painter.scale(scale, scale)
            frame = self._model.frame(self._clock.elapsed())
            if self._lit:
                frame = frame._replace(energy=max(frame.energy, 0.8))
            paint_orb(painter, frame, _LOCAL,
                      dark=system_palette().name == "dark")


class _OrbButton(QPushButton):
    """A click opens the window. A drag moves the floating controls."""

    def __init__(self, panel: _VoicePanel):
        super().__init__(panel)
        self.setAccessibleName(tr("Open Voxling"))
        self.setToolTip(tr("Open Voxling \u00b7 Drag to move"))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._press: QPoint | None = None
        self._origin = QPoint()
        self._dragging = False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._origin = self.parentWidget().pos()
            self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint() - self._press
            if self._dragging or delta.manhattanLength() >= QApplication.startDragDistance():
                self._dragging = True
                self.setDown(False)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.parentWidget().move(self._origin + delta)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            if self._dragging:
                self._dragging = False
                self.setDown(False)
                self.setCursor(Qt.CursorShape.OpenHandCursor)
                self.parentWidget().finish_drag(event.globalPosition().toPoint())
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event):
        panel = self.parentWidget()
        with QPainter(self) as painter:
            painter.translate(QRectF(self.rect()).center())
            scale = 0.92 if self.isDown() else 1.0
            painter.scale(scale, scale)
            paint_orb(
                painter, panel._model.frame(panel._clock.elapsed()), _LOCAL,
                dark=panel._palette.name == "dark",
            )


class _VoiceButton(QPushButton):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.stopping = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_mode(self, stopping: bool, available: bool):
        self.stopping = stopping
        action = tr("Stop voice") if stopping else tr("Start voice")
        self.setAccessibleName(action)
        self.setToolTip(action)
        self.setEnabled(available)
        self.update()

    def paintEvent(self, _event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            pal = self.parentWidget()._palette
            path = capsule(shape)
            paint_glass(painter, path, shape, dark=pal.name == "dark")
            if self.underMouse() and self.isEnabled():
                painter.fillPath(path, theme.color(pal.accent, 0.14))
            x, y = shape.center().x(), shape.center().y()
            ink = QColor(pal.danger if self.stopping else pal.text)
            if not self.isEnabled():
                ink = muted_on_glass(pal)
            if self.stopping:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ink)
                painter.drawRoundedRect(QRectF(x - 5, y - 5, 10, 10), 2, 2)
            else:
                painter.setPen(QPen(ink, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(x - 2.7, y - 8, 5.4, 10), 2.7, 2.7)
                painter.drawArc(QRectF(x - 5.6, y - 4, 11.2, 9), 180 * 16, 180 * 16)
                painter.drawLine(QPointF(x, y + 5), QPointF(x, y + 8))


class _CaptionLabel(QLabel):
    """Draw the newest two lines while keeping the full caption available."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAccessibleName(tr("Live captions"))
        self.setTextFormat(Qt.TextFormat.PlainText)
        font = self.font()
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.Medium)
        self.setFont(font)

    def paintEvent(self, _event):
        block = layout_tail(self.text(), self.font(), self.width(), max_lines=2)
        x = self.width() - block.width if block.rtl else 0
        y = (self.height() - block.height) / 2
        with QPainter(self) as painter:
            block.draw(painter, x, y, QColor(self.parentWidget()._palette.text))


class _VoicePanel(QWidget):
    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setAccessibleName(tr("Voxling floating voice controls"))
        self.setWindowTitle(tr("Voxling voice controls"))
        self.state = "idle"
        self._palette = system_palette()
        self.orb = _OrbButton(self)
        self.voice = _VoiceButton(self)
        self.heading = QLabel("Voxling", self)
        self.status = QLabel(self)
        self.caption = _CaptionLabel(self)
        self._has_caption = False
        self._anchor: QPoint | None = None
        self._model = OrbModel()
        self._clock = QElapsedTimer()
        self._clock.start()
        self._model.set_home((0, 0), 0)
        self._model.presence.set(1.0)
        self._animation = QTimer(self, singleShot=True)
        self._animation.timeout.connect(self._sync_animation)
        self._refresh_accessibility()
        _watch_accessibility(self)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._refresh_palette)
        self._refresh_palette()
        self._layout_panel(False)

    def _layout_panel(self, show_caption: bool):
        show_status = show_caption or self.state in _SHOW_STATUS
        width = 344 if show_caption else (280 if show_status else _COMPACT_WIDTH)
        self.setFixedSize(width, 138 if show_caption else 82)
        self.orb.setGeometry(width - 85, 0, 78, 74)
        self.voice.setGeometry(width - 117, 20, 34, 34)
        self.heading.setGeometry(20, 14, 135, 22)
        self.status.setGeometry(20, 38, 135, 20)
        self.caption.setGeometry(20, 78, width - 40, 44)
        self.heading.setVisible(show_status)
        self.status.setVisible(show_status)
        self.caption.setVisible(show_caption)
        self._move_to_anchor()

    def _refresh_palette(self):
        self._palette = system_palette()
        self.heading.setStyleSheet(f"color: {self._palette.text}; font-size: 15px; font-weight: 600;")
        muted = theme.TEXT_MUTED_ON_GLASS[self._palette.name]
        self.status.setStyleSheet(f"color: {muted}; font-size: 12.5px; font-weight: 500;")
        self.update()
        for widget in (self.orb, self.voice, self.caption):
            widget.update()

    def _refresh_accessibility(self):
        self._model.animate = not _reduce_motion()
        self._sync_animation()

    def set_status(self, state: str):
        status_visibility_changed = (self.state in _SHOW_STATUS) != (state in _SHOW_STATUS)
        self.state = state
        if status_visibility_changed and not self._has_caption:
            self._layout_panel(False)
        label, visual = _STATES[state]
        self.status.setText(tr(label))
        self.orb.setAccessibleDescription(tr(label))
        self.orb.setToolTip(f"{tr(label)} · {tr('Open Voxling · Drag to move')}")
        _show(self._model, visual, label, self._clock.elapsed())
        self._sync_animation()

    def show_caption(self, text: str):
        has_caption = bool(text)
        if has_caption != self._has_caption:
            self._has_caption = has_caption
            self._layout_panel(has_caption)
        self.caption.setText(text)
        self.caption.setToolTip(text)

    def show_on(self, screen):
        if self._anchor is None and screen is not None:
            area = screen.availableGeometry()
            self._anchor = QPoint(area.center().x() + _ORB_FROM_RIGHT, area.bottom() - self.height() - 20)
        self._move_to_anchor()
        self.show()

    def _move_to_anchor(self):
        if self._anchor is not None:
            self.move(self._anchor - QPoint(self.width() - 1, 0))
            self._keep_on_screen(self._anchor)

    def finish_drag(self, point: QPoint):
        self._keep_on_screen(point)
        self._anchor = self.geometry().topRight()

    def _keep_on_screen(self, point: QPoint):
        screen = QGuiApplication.screenAt(point) or self.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x = max(area.left(), min(self.x(), area.right() + 1 - self.width()))
        y = max(area.top(), min(self.y(), area.bottom() + 1 - self.height()))
        self.move(x, y)

    def _sync_animation(self):
        wake = self._model.advance(self._clock.elapsed())
        self.orb.update()
        if self.isVisible() and self._model.animate and wake is not None:
            self._animation.start(max(16, round(wake)))
        else:
            self._animation.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_accessibility()

    def hideEvent(self, event):
        self._animation.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            frame = QRectF(self.rect()).adjusted(8, 5, -8, -8)
            dark = self._palette.name == "dark"
            radius = theme.R_PANE if self._has_caption else frame.height() / 2
            paint_shadow(painter, frame, radius, dark=dark, blur=8, drop=3)
            paint_glass(painter, capsule(frame, radius), frame, level="regular", dark=dark, text=self._has_caption)
            if self._has_caption:
                painter.setPen(QPen(theme.color(self._palette.text, 0.16), 1))
                painter.drawLine(QPointF(20, 69), QPointF(self.width() - 20, 69))


class VoiceOrbController(QObject):
    """Synchronize the orb, caption and menu bar item with the main window."""

    start_requested = Signal()
    stop_requested = Signal()

    def __init__(self, window: QWidget):
        super().__init__(window)
        self._window = window
        self._captions_enabled = False
        self._closed = False
        self._caption = ""
        self._actions_override: tuple[bool, bool] | None = None
        self._panel = _VoicePanel()
        window.destroyed.connect(self._panel.deleteLater)
        self._panel.orb.clicked.connect(self.restore_window)
        self._panel.voice.clicked.connect(self._voice_clicked)

        self._menu = QMenu()
        window.destroyed.connect(self._menu.deleteLater)
        self._open = self._menu.addAction("", self.restore_window)
        self._menu.addSeparator()
        self._start = self._menu.addAction("", self.start_requested.emit)
        self._stop = self._menu.addAction("", self.stop_requested.emit)
        self._menu.addSeparator()
        self._quit = self._menu.addAction("", QApplication.quit)
        self._retranslate()
        notifier.languageChanged.connect(self._retranslate)
        self._tray = QSystemTrayIcon(QIcon(str(_MARK)), self)
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._tray_activated)
        self.set_voice_state("idle")
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def _retranslate(self, *_):
        if self._closed:
            return
        self._open.setText(tr("Open Voxling"))
        self._start.setText(tr("Start voice"))
        self._stop.setText(tr("Stop voice"))
        self._quit.setText(tr("Quit Voxling"))
        self._panel.orb.setAccessibleName(tr("Open Voxling"))
        self._panel.caption.setAccessibleName(tr("Live captions"))
        self._panel.setAccessibleName(tr("Voxling floating voice controls"))
        self._panel.setWindowTitle(tr("Voxling voice controls"))
        self._panel.set_status(self._panel.state)
        self._refresh_actions()

    def set_enabled(self, enabled: bool):
        if self._closed:
            return
        if enabled:
            self._panel.show_on(self._window.screen())
        else:
            self._panel.hide()

    def set_captions_enabled(self, enabled: bool):
        if self._closed:
            return
        self._captions_enabled = enabled
        self._refresh_caption()

    def set_voice_state(self, state: str, caption: str | None = None):
        if self._closed:
            return
        state = state.strip().lower()
        state = _ALIASES.get(state, state)
        self._panel.set_status(state if state in _STATES else "idle")
        self._tray.setToolTip(f"Voxling \u00b7 {self._panel.status.text()}")
        if caption is not None or self._panel.state == "idle":
            self.set_caption(caption or "")
        self._refresh_actions()

    def set_caption(self, caption: str):
        if self._closed:
            return
        self._caption = " ".join(caption.split())[-4000:]
        self._refresh_caption()

    def set_actions_available(self, *, start: bool, stop: bool):
        """Mirror the main window while a permission request or task is pending."""
        if self._closed:
            return
        self._actions_override = (start, stop)
        self._refresh_actions()

    def _refresh_caption(self):
        self._panel.show_caption(self._caption if self._captions_enabled else "")

    def _refresh_actions(self):
        state = self._panel.state
        start, stop = self._actions_override or (state not in _ACTIVE, state in _ACTIVE and state != "stopping")
        self._start.setEnabled(start)
        self._stop.setEnabled(stop)
        show_stop = stop or state in _ACTIVE
        self._panel.voice.set_mode(show_stop, stop if show_stop else start)

    def _voice_clicked(self):
        action = self._stop if self._panel.voice.stopping else self._start
        action.trigger()

    def _tray_activated(self, reason):
        # A native macOS status item uses its context menu on either mouse button.
        if sys.platform != "darwin" and reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.restore_window()

    def restore_window(self):
        if self._closed:
            return
        self._window.setWindowState(self._window.windowState() & ~Qt.WindowState.WindowMinimized)
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._tray.hide()
        self._tray.setContextMenu(None)
        self._menu.close()
        self._menu.deleteLater()
        self._panel.close()
        self._panel.deleteLater()
