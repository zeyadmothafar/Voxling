"""The Mac preview end-to-end with offscreen Qt, synthetic frames and fake providers."""
import asyncio
import os
import sys
import threading
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from tests.mac_window import away
from voxling import __main__ as entry
from voxling.core.types import Display, Frame, ProviderError
from voxling.mac import app, features, guide, jobs, window, work
from voxling.ui import i18n


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication(["test", "-platform", "offscreen"])


@pytest.fixture
def panel(qt, monkeypatch):
    monkeypatch.setattr(window, "KeychainStore", lambda: SimpleNamespace(get=lambda _: "pretend-key"))
    monkeypatch.setattr(jobs, "perform_action", lambda _: pytest.fail("Unexpected local action"))
    monkeypatch.setattr(window, "microphone_status", lambda: "denied")
    monkeypatch.setattr(window, "request_screen_access", lambda: False)
    monkeypatch.setattr(window, "screen_allowed", lambda: False)
    w = window.Window()
    w.show()
    qt.processEvents()
    yield w
    i18n.set_language("en")
    away(w)


def wait_for(qt, predicate):
    end = time.monotonic() + 4
    while not predicate() and time.monotonic() < end:
        qt.processEvents()
        time.sleep(.005)
    assert predicate()


def test_darwin_dispatch_avoids_windows(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "argv", ["voxling", "--doctor"])
    monkeypatch.setattr(app, "main", lambda args: seen.append(args) or 5)
    assert entry.main() == 5
    assert seen == [["--doctor"]]


def test_mac_dependencies_are_conditional():
    config = Path(__file__).resolve().parents[1] / "pyproject.toml"
    requirements = tomllib.loads(config.read_text())["project"]["dependencies"]
    for req in requirements:
        if req.startswith(("winrt", "comtypes", "opencv-python")):
            assert "sys_platform == 'win32'" in req
        if req.startswith("pyobjc"):
            assert "sys_platform == 'darwin'" in req


@pytest.mark.parametrize("lost", ["", "NOTICE"])
def test_doctor_tells_whether_the_licence_files_are_there(monkeypatch, capsys, lost):
    from voxling.core import frozen

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(app.platform, "mac_ver", lambda: ("14.0", ("", "", ""), "arm64"))
    monkeypatch.setattr(app.importlib, "import_module", lambda name: SimpleNamespace(**dict.fromkeys(app._REQUIRED.get(name, ()))))
    if lost:
        monkeypatch.setattr(frozen, "licence_text", lambda name: "" if name == lost else "MIT")
    assert app.doctor() == int(bool(lost))
    said = capsys.readouterr().out
    assert ("Missing        licence files    NOTICE" if lost else "Available      licence files") in said


def test_the_licences_can_be_read_in_settings(panel, monkeypatch):
    from PySide6.QtWidgets import QDialog, QPlainTextEdit, QPushButton
    from voxling.core import frozen
    from voxling.mac import options

    shown = []
    monkeypatch.setattr(QDialog, "exec", lambda self: shown.append(self.findChild(QPlainTextEdit).toPlainText()))
    texts = {**frozen.others_licences(), "PACKAGES.txt": "What this copy of Voxling contains"}
    monkeypatch.setattr(frozen, "others_licences", lambda: dict(texts))
    next(b for b in panel.options.findChildren(QPushButton) if b.text() == "Open-source notices").click()
    text = shown[0]
    assert text.index("What this copy of Voxling contains") < text.index("Freefall") < text.index("GNU LESSER GENERAL PUBLIC LICENSE")
    monkeypatch.setattr(frozen, "licence_text", lambda name: "")
    assert options.notices_text() == ""


def test_smoke_does_not_require_a_key_or_hardware(qt, monkeypatch):
    monkeypatch.setattr(window, "KeychainStore", lambda: object())
    monkeypatch.setattr(window, "microphone_status", lambda: pytest.fail("Unexpected mic query"))
    assert app.main(["--smoke-test"]) == 0


def test_local_only_with_approval(panel, qt, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "is_open", lambda action: True)
    panel.store = object()
    panel.examples[-1].click()
    assert panel.asks.isVisible() and "asks for your Yes" in panel.asks.text() and panel.submit.accessibleName() == "Send"
    panel.share.setChecked(True)
    monkeypatch.setattr(jobs, "perform_action", lambda action: calls.append(action.title) or "Opened.")
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.No)
    panel.submit.click()
    assert not calls and panel.job is None and not panel.share.isChecked()
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.Yes)
    panel.submit.click()
    wait_for(qt, lambda: panel.job is None)
    assert calls == ["Open Calculator"] and panel.response.toPlainText() == "Calculator is open."
    assert panel.status.text() == "Done"


def test_cancelled_microphone_request_does_not_start_voice(panel, monkeypatch):
    callbacks = []
    monkeypatch.setattr(window, "microphone_status", lambda: "unknown")
    monkeypatch.setattr(window, "request_microphone", callbacks.append)
    monkeypatch.setattr(panel, "_begin", lambda _: pytest.fail("Stale permission started voice"))
    panel.talk.click()
    panel.stop_button.click()
    panel.talk.click()
    callbacks[0](True)
    assert panel._pending and not panel.talk.isEnabled()
    callbacks[1](False)
    assert not panel._pending and panel.talk.isEnabled() and panel.job is None


def test_ask_without_sharing_is_text_only(panel, qt, monkeypatch):
    received = []
    async def ask(key, question, frame, **kwargs):
        received.append((question, frame))
        return guide.Answer("Open Notes")
    monkeypatch.setattr(work, "ask", ask)
    monkeypatch.setattr(work, "MacCapture", lambda: pytest.fail("Unexpected image"))
    panel.input.setText("What should I do?")
    panel.submit.click()
    wait_for(qt, lambda: panel.job is None)
    assert received == [("What should I do?", None)]
    assert panel.response.toPlainText() == "Open Notes"  # never executed


def test_screen_is_explicit_and_pinned_to_main_display(panel, qt, monkeypatch):
    primary = Display(2, 0, 0, 1440, 900, primary=True)
    other = Display(1, -800, 0, 800, 600)
    shared = []
    frame = Frame(b"jpeg", 720, 450, primary.rect)
    class FakeCapture:
        def displays(self):
            return [other, primary]
        def grab(self, display, *, max_edge):
            assert display == primary
            return frame
    async def ask(key, question, image, **kwargs):
        shared.append(image)
        return guide.read_answer("Here.\nPOINT 500 500", image)
    monkeypatch.setattr(window, "MacCapture", FakeCapture)
    monkeypatch.setattr(work, "MacCapture", FakeCapture)
    monkeypatch.setattr(work, "ask", ask)
    panel.input.setText("Where is this?")
    panel.share.setChecked(True)
    panel.submit.click()
    assert not shared and panel.job is None  # no fallback on permission denial
    monkeypatch.setattr(window, "screen_allowed", lambda: True)
    asked = []
    monkeypatch.setattr(features, "accessibility_ready", lambda: False)
    monkeypatch.setattr(features, "request_accessibility", lambda: asked.append(1))
    panel.submit.click()  # nobody could say where a password field is: nothing is shared, and it says why
    assert asked and not shared and panel.job is None and panel.share.isChecked()
    assert panel.response.toPlainText() == features.PERMISSION
    monkeypatch.setattr(features, "accessibility_ready", lambda: True)
    panel.submit.click()
    wait_for(qt, lambda: panel.job is None)
    assert shared == [frame] and not panel.share.isChecked()
    assert panel.response.toPlainText() == "Here."
    assert panel.marker.isVisible()
    panel.stop()
    assert not panel.marker.isVisible()


def test_cancellation_releases_worker(panel, qt, monkeypatch):
    opened, closed = threading.Event(), threading.Event()
    async def ask(*args, **kwargs):
        opened.set()
        try:
            await asyncio.sleep(10)
        finally:
            closed.set()
    monkeypatch.setattr(work, "ask", ask)
    panel.input.setText("Explain this")
    panel.submit.click()
    wait_for(qt, opened.is_set)
    panel.stop_button.click()
    wait_for(qt, lambda: panel.job is None)
    assert closed.is_set() and panel.status.text() == "Stopped"


def test_live_conversation_stops_on_close(panel, qt, monkeypatch):
    from voxling.mac import live
    started = threading.Event()
    stopped = threading.Event()
    class FakeGuide:
        def __init__(self, key, on_event, capture, language, **kwargs):
            assert capture is None and language == "Arabic"
            self.emit = on_event
        async def run(self):
            self.emit("heard", "مرحبا")
            self.emit("reply", "أهلا")
            started.set()
            for _ in range(200):
                if stopped.is_set():
                    return
                await asyncio.sleep(.01)
        def stop(self):
            stopped.set()
    monkeypatch.setattr(live, "LiveGuide", FakeGuide)
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")
    panel.language.setCurrentIndex(panel.language.findData("Arabic"))
    panel.talk.click()
    wait_for(qt, lambda: started.is_set() and "أهلا" in panel.response.toPlainText())
    panel.close()
    wait_for(qt, lambda: panel.job is None)
    assert stopped.is_set() and not panel.isVisible()


def test_pointer_is_bounded_and_needs_a_screenshot():
    frame = Frame(b"image", 800, 600, (-800, 10, 800, 600))
    assert guide.read_answer("Here\nPOINT 1000 0", frame).point == (-1, 10)
    assert guide.read_answer("Here\nPOINT 500 500", None).point is None
    assert guide.read_answer("Here\nPOINT 1001 50", frame).point is None
    assert guide.read_answer("Here\nPOINT -1 50", frame).point is None
    with pytest.raises(ProviderError):
        guide.read_answer("", frame)


def test_single_turn_uses_shared_provider_and_disposes_client(monkeypatch):
    events = []
    class Provider:
        def __init__(self, model, *, key):
            events.append(model)
        async def stream(self, messages, **kwargs):
            assert [m.role for m in messages] == ["system", "user"]
            assert messages[-1].images == [b"jpeg"]
            yield "Use the "
            yield "menu.\nPOINT 250 500"
        async def aclose(self):
            events.append("closed")
    monkeypatch.setattr(guide, "GeminiProvider", Provider)
    out = asyncio.run(guide.ask("fake-test-key", "Where?", Frame(b"jpeg", 100, 100, (0, 0, 100, 100))))
    assert out.text == "Use the menu." and out.point == (25, 50)
    assert events[-1] == "closed"



@pytest.mark.parametrize("consent", [True, False])
def test_voice_only_offers_final_user_commands_and_waits_for_approval(panel, qt, monkeypatch, consent):
    from voxling.mac import live
    stopped = threading.Event()
    actions = []
    def confirm(*args):
        assert stopped.is_set() and panel.job is None
        return QMessageBox.Yes if consent else QMessageBox.No
    class Guide:
        def __init__(self, **kwargs):
            self.emit = kwargs["on_event"]
        async def run(self):
            for _ in range(400):
                if stopped.is_set():
                    return
                await asyncio.sleep(.01)
        def stop(self):
            stopped.set()
    monkeypatch.setattr(jobs, "perform_action", lambda action: actions.append(action.title) or "OK")
    monkeypatch.setattr(jobs, "is_open", lambda action: True)
    monkeypatch.setattr(window.Card, "exec", confirm)
    monkeypatch.setattr(live, "LiveGuide", Guide)
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")
    panel.talk.click()
    wait_for(qt, lambda: panel.job._cancel is not None)
    panel._event("reply", "Open Notes")
    panel._event("heard", "Open Notes")
    assert not panel.voice_action.isVisible()
    panel._event("final_input", "Open Notes")
    assert panel.voice_action.isVisible() and not actions
    panel._event("heard", "Actually, wait")
    assert not panel.voice_action.isVisible()
    panel._event("final_input", "Open Calculator")
    panel.voice_action.click()
    wait_for(qt, lambda: panel.job is None)
    assert actions == (["Open Calculator"] if consent else [])
