"""Exercise the Mac floating voice controls without a microphone or desktop."""
import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from tests.mac_window import away
from voxling.mac import orb


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication(["test", "-platform", "offscreen"])


@pytest.fixture
def controls(qt, monkeypatch):
    monkeypatch.setattr(orb, "_reduce_motion", lambda: False)
    window = QWidget()
    controller = orb.VoiceOrbController(window)
    yield window, controller
    controller.shutdown()
    away(window)


def test_orb_and_menu_keep_start_and_stop_in_sync(qt, controls):
    window, controller = controls
    panel = controller._panel
    events = []
    controller.start_requested.connect(lambda: events.append("start"))
    controller.stop_requested.connect(lambda: events.append("stop"))

    assert not panel.isVisible()
    controller._start.trigger()
    controller._stop.trigger()
    assert events == ["start"]

    controller.set_enabled(True)
    qt.processEvents()
    assert panel.isVisible()
    assert not window.isVisible()
    assert panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert not panel._animation.isActive()
    QTest.mouseClick(panel.voice, Qt.MouseButton.LeftButton)
    assert events == ["start", "start"]

    controller.set_voice_state("listening")
    assert panel._animation.isActive()
    assert panel.voice.accessibleName() == "Stop voice"
    assert not controller._start.isEnabled()
    assert controller._stop.isEnabled()
    QTest.mouseClick(panel.voice, Qt.MouseButton.LeftButton)
    assert events == ["start", "start", "stop"]

    controller.set_voice_state("stopping")
    controller.set_actions_available(start=False, stop=False)
    assert not panel.voice.isEnabled()
    assert not controller._stop.isEnabled()
    controller.set_enabled(False)
    assert not panel.isVisible()
    assert not panel._animation.isActive()


def test_captions_expand_and_collapse_without_losing_position(qt, controls):
    _, controller = controls
    panel = controller._panel
    controller.set_enabled(True)
    original_size = panel.size()
    original_pos = panel.pos()

    caption = " ".join(["Find the correct window."] * 20) + " افتح القائمة"
    controller.set_voice_state("speaking", caption)
    assert not panel.caption.isVisible()
    assert not panel.caption.text()

    controller.set_captions_enabled(True)
    qt.processEvents()
    assert panel.caption.isVisible()
    assert panel.caption.text() == caption
    assert panel.width() > original_size.width()
    assert panel.screen().availableGeometry().contains(panel.geometry())
    assert not panel.grab().isNull()

    controller.set_voice_state("idle")
    assert not panel.caption.isVisible()
    assert not panel.caption.text()
    assert panel.size() == original_size
    assert panel.pos() == original_pos


def test_drag_moves_the_orb_without_opening_main_window(qt, controls):
    window, controller = controls
    panel = controller._panel
    controller.set_enabled(True)
    qt.processEvents()
    original_pos = panel.pos()
    orb_button = panel.orb
    local = QPointF(orb_button.rect().center())
    press = QPointF(orb_button.mapToGlobal(local.toPoint()))
    drag = press - QPointF(60, 60)
    left = Qt.MouseButton.LeftButton
    no_button = Qt.MouseButton.NoButton
    modifiers = Qt.KeyboardModifier.NoModifier

    QApplication.sendEvent(orb_button, QMouseEvent(QEvent.Type.MouseButtonPress, local, press, left, left, modifiers))
    QApplication.sendEvent(
        orb_button, QMouseEvent(QEvent.Type.MouseMove, local - QPointF(60, 60), drag, no_button, left, modifiers),
    )
    QApplication.sendEvent(
        orb_button, QMouseEvent(QEvent.Type.MouseButtonRelease, local, drag, left, no_button, modifiers),
    )
    assert panel.pos() == original_pos - QPoint(60, 60)
    assert not window.isVisible()

    QTest.mouseClick(orb_button, left)
    assert window.isVisible()


def test_shutdown_hides_floating_panel_and_tray(qt, controls):
    _, controller = controls
    panel = controller._panel
    controller.set_enabled(True)
    controller.set_voice_state("processing")
    controller.shutdown()
    controller.shutdown()

    assert not panel.isVisible()
    assert not panel._animation.isActive()
    assert not controller._tray.isVisible()
    assert controller._tray.contextMenu() is None
    controller.set_voice_state("error", "Late message")
    controller.set_enabled(True)
    assert not panel.isVisible()


def test_reduced_motion_stops_the_orb_and_keeps_state_cues(qt, controls, monkeypatch):
    _, controller = controls
    panel = controller._panel
    controller.set_enabled(True)
    controller.set_voice_state("listening")
    assert panel._animation.isActive()

    monkeypatch.setattr(orb, "_reduce_motion", lambda: True)
    panel._refresh_accessibility()
    assert not panel._animation.isActive()
    listening = panel._model.frame(panel._clock.elapsed())
    assert listening.band == 1

    controller.set_voice_state("thinking")
    frame = panel._model.frame(panel._clock.elapsed())
    assert frame.motes == 1
    assert frame.band == 0
    assert not panel._animation.isActive()

    controller.set_voice_state("error")
    assert panel.status.isVisible()
    assert panel.status.text() == "Voice unavailable"
    assert panel._model.frame(panel._clock.elapsed()).sign == "error"
    assert not panel._animation.isActive()
    assert not panel.grab().isNull()

    controller.set_voice_state("idle")
    assert not panel.status.isVisible()



def test_appkit_accessibility_notification_updates_and_detaches(qt, monkeypatch):
    observed = []
    removed = []

    def observe(name, _object, _queue, callback):
        observed.append((name, callback))
        return callback

    workspace = SimpleNamespace(
        accessibilityDisplayShouldReduceMotion=lambda: False,
        notificationCenter=lambda: SimpleNamespace(
            addObserverForName_object_queue_usingBlock_=observe,
            removeObserver_=removed.append,
        ),
    )
    notification = "NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification"
    monkeypatch.setattr(orb, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setitem(
        sys.modules, "AppKit", SimpleNamespace(
            NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
            NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification=notification,
        )
    )
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(
        NSOperationQueue=SimpleNamespace(mainQueue=lambda: object()),
    ))
    window = QWidget()
    controller = orb.VoiceOrbController(window)
    controller.set_enabled(True)
    controller.set_voice_state("listening")
    assert controller._panel._animation.isActive()

    name, callback = observed[0]
    assert name == notification
    workspace.accessibilityDisplayShouldReduceMotion = lambda: True
    callback(None)
    assert not controller._panel._animation.isActive()

    controller.shutdown()
    qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert removed == [callback]
