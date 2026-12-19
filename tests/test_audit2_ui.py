"""Regression tests for the second audit's interface findings (C7, H27, H28,
H30, H31 and the UI polish row).

Everything runs on Qt's offscreen platform, asked for on the QApplication the
way tests/test_ui_shell.py does. No real window is shown, no real screen is
captured: the screen grabber and Win32 calls are stand-ins.
"""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QWidget

from voxling.core.config import Settings
from voxling.ui import autostart, glass, motion
from voxling.ui import overlay_win32 as win32
from voxling.ui import shell_glass as SG
from voxling.ui import widgets as W
from voxling.ui.bridge import AppContext, Bridge


@pytest.fixture(scope="module")
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    monkeypatch.setattr(motion, "_preference", "system")


@pytest.fixture
def keep(app):
    made: list = []
    yield made.append
    for w in made:
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _delete_now(obj) -> None:
    obj.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class MemSecrets:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name):
        return self.items.get(name)

    def set(self, name, value):
        self.items[name] = value

    def delete(self, name):
        self.items.pop(name, None)


def make_ctx():
    settings = Settings(theme="light", onboarded=True, disclosure_accepted=True)
    return AppContext(settings=settings, secrets=MemSecrets(), bridge=Bridge(), register_window=lambda h: None)


# --------------------------------------------------------------------------- C7.1 MonitorRect fields


class _Screen:
    def __init__(self, name: str, x: int, y: int, w: int, h: int, dpr: float):
        self._name, self._geo, self._dpr = name, QRect(x, y, w, h), dpr

    def name(self):
        return self._name

    def geometry(self):
        return self._geo

    def devicePixelRatio(self):
        return self._dpr


def _monitor(name, left, top, right, bottom):
    return win32.MonitorRect(name, left, top, right, bottom, left, top, right, bottom - 40)


def test_screen_origin_reads_monitor_rect_fields(monkeypatch):
    """C7.1: the physical origin comes from MonitorRect's real fields (it used m.x / m.w and always fell back)."""
    # A 150 % primary and a 100 % display to its right: Qt's logical x for the
    # second (1707) is not its physical x (2560), which only Windows knows.
    monitors = [_monitor(r"\\.\DISPLAY1", 0, 0, 2560, 1440), _monitor(r"\\.\DISPLAY2", 2560, 0, 4480, 1080)]
    monkeypatch.setattr(win32, "enum_monitors", lambda: monitors)
    by_name = _Screen(r"\\.\DISPLAY2", 1707, 0, 1920, 1080, 1.0)
    assert glass._screen_physical_origin(by_name, None) == (2560, 0)
    # By size, when Qt reports a model name instead of the device name.
    by_size = _Screen("DELL U2419H", 1707, 0, 1920, 1080, 1.0)
    assert glass._screen_physical_origin(by_size, None) == (2560, 0)


# --------------------------------------------------------------------------- C7.2 / H31 the glass backdrop


class FakeGrabber:
    made: list["FakeGrabber"] = []

    def __init__(self) -> None:
        self.closed = False
        self.grabs = 0
        FakeGrabber.made.append(self)

    def grab(self, x, y, w, h):
        self.grabs += 1
        time.sleep(0.01)
        return Image.new("RGB", (max(1, w), max(1, h)), (40, 90, 160))

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_capture(monkeypatch):
    FakeGrabber.made = []
    monkeypatch.setattr(win32, "ScreenGrabber", FakeGrabber)
    monkeypatch.setattr(glass, "capture_mode", lambda w: "live")
    return FakeGrabber


def _glass_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "voxling-glass" and t.is_alive()]


def _wait(cond, timeout=2.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _surface(keep) -> QWidget:
    w = QWidget()
    w.resize(160, 90)
    w.show()
    keep(w)
    return w


def test_backdrop_reopened_quickly_runs_one_worker(app, keep, fake_capture):
    """C7.2: stop and start again within a frame: the old worker ends (it used to run on forever)."""
    before = len(_glass_threads())
    w = _surface(keep)
    b = glass.Backdrop(w, lambda: QRectF(w.rect()), 12)
    b.start()
    assert _wait(lambda: fake_capture.made and fake_capture.made[0].grabs > 0)
    b.stop()
    b.start()  # within the first worker's frame
    time.sleep(0.3)
    assert len(_glass_threads()) - before == 1, "the first worker stopped; only the new one runs"
    assert fake_capture.made[0].closed, "the first worker gave back its GDI objects"
    b.close()
    assert _wait(lambda: len(_glass_threads()) == before)
    assert all(g.closed for g in fake_capture.made)


def test_backdrop_worker_is_joined_when_its_widget_goes(app, keep, fake_capture):
    """C7.2: the widget is destroyed: its worker is waited for, not left emitting into a deleted object."""
    before = len(_glass_threads())
    w = QWidget()
    w.resize(120, 80)
    w.show()
    b = glass.Backdrop(w, lambda: QRectF(w.rect()), 12)
    b.start()
    assert _wait(lambda: fake_capture.made and fake_capture.made[0].grabs > 0)
    _delete_now(w)
    assert len(_glass_threads()) == before
    assert fake_capture.made[0].closed


def test_backdrop_slows_down_while_nothing_changes(app, keep, fake_capture):
    """H31, M8: a backdrop that has found nothing new for a second is asked about 1.5 times a
    second; a move brings the full rate back."""
    from voxling.ui import glass_hub

    w = _surface(keep)
    b = glass.Backdrop(w, lambda: QRectF(w.rect()), 12)
    b.start()
    base = b._pace()
    assert base == b._base_ms
    assert _wait(lambda: b._still >= 2), "the worker counts captures that found nothing new"
    b._steady_since = time.monotonic() - glass_hub.IDLE_AFTER_S - 0.01
    assert b._pace() == glass_hub.IDLE_MS
    b.refresh()
    assert b._pace() == base and b._still == 0
    b.close()


def test_backdrop_posts_no_capture_while_minimised(app, keep, fake_capture):
    """H31: a minimised window (still "visible" to Qt on Windows) asks for no capture."""
    w = _surface(keep)
    b = glass.Backdrop(w, lambda: QRectF(w.rect()), 12)
    w.setWindowState(Qt.WindowState.WindowMinimized)
    b._job = None
    b._post_job()
    assert b._job is None
    w.setWindowState(Qt.WindowState.WindowNoState)
    b._post_job()
    assert b._job is not None


# --------------------------------------------------------------------------- H27 capture exclusion


class FakeAffinity:
    def __init__(self, current: int, accepts: set[int]):
        self.current, self.accepts, self.calls = current, accepts, []

    def GetWindowDisplayAffinity(self, hwnd, ref):  # noqa: N802
        ref._obj.value = self.current
        return 1

    def SetWindowDisplayAffinity(self, hwnd, value):  # noqa: N802
        self.calls.append(int(value))
        if int(value) in self.accepts:
            self.current = int(value)
            return 1
        return 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display affinity")
def test_capture_exclusion_falls_back_to_monitor(app, keep, monkeypatch):
    """H27: with "Let screenshots show Voxling" off, where WDA_EXCLUDEFROMCAPTURE is refused, the window
    is still kept out as a black box (WDA_MONITOR)."""
    from PySide6.QtGui import QGuiApplication

    from voxling.win import capture

    w = _surface(keep)
    monkeypatch.setattr(QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    monkeypatch.setattr(capture, "_own_shown", False)
    old = FakeAffinity(0, {glass.WDA_MONITOR})
    monkeypatch.setattr(glass, "_affinity_api", lambda: old)
    assert glass.hidden_from_capture(w) is False, "black in captures: live glass would be black"
    assert old.calls == [glass.WDA_EXCLUDEFROMCAPTURE, glass.WDA_MONITOR]
    assert glass.capture_mode(w) == "ambient", "so the glass is made from the screen around the window"
    new = FakeAffinity(0, {glass.WDA_EXCLUDEFROMCAPTURE, glass.WDA_MONITOR})
    monkeypatch.setattr(glass, "_affinity_api", lambda: new)
    assert glass.hidden_from_capture(w) is True and new.calls == [glass.WDA_EXCLUDEFROMCAPTURE]


def test_every_window_of_ours_is_excluded_as_it_shows(app, keep, monkeypatch):
    """H27: a plain Qt context menu (a text field's right click) is hidden from capture before it appears."""
    seen: list = []
    monkeypatch.setattr(SG, "exclude_from_capture", lambda w: seen.append((w, w.isVisible())))
    SG.install_glass_tooltips()
    menu = QMenu()
    keep(menu)
    menu.addAction("Copy")
    child = QLabel("inside", menu)
    menu.show()
    assert any(w is menu for w, _ in seen)
    assert not any(w is child for w, _ in seen), "only windows, not every widget"
    menu.hide()


def test_glass_tip_hides_from_capture_as_it_shows(app, keep, monkeypatch):
    """H27: the tooltip starts its glass (which excludes it from capture) in showEvent, before it reaches the screen."""
    tip = SG.GlassTip()
    keep(tip)
    started: list = []
    monkeypatch.setattr(tip.backdrop, "start", lambda: started.append(True))
    tip.set_text("Hold to talk")
    tip.show()
    assert started == [True]
    tip.hide()


def test_overlay_excludes_every_window_even_after_a_failure(monkeypatch):
    """H27: all(...) stopped at the first window that failed; every window must still be asked."""
    from voxling.ui.overlay import Overlay

    asked: list = []
    modes = {"a": "frosted", "b": "live", "c": "live"}
    monkeypatch.setattr(glass, "capture_mode", lambda w: asked.append(w) or modes[w])
    enabled: list = []
    ambient: list = []
    fake = SimpleNamespace(
        _ctx=SimpleNamespace(settings=SimpleNamespace(glass=True)), _capture_source=None, _headless=False,
        _native=lambda: True, _windows={"1": "a", "2": "b", "3": "c"},
        capture=SimpleNamespace(set_enabled=enabled.append, set_ambient=ambient.append), _windows_hidden=True,
    )
    Overlay._update_capture(fake)
    assert asked == ["a", "b", "c"]
    assert fake._windows_hidden is False and enabled == [False]
    # In screenshots (the default): glass from around each element, not frosted.
    modes.update(a="ambient", b="ambient", c="ambient")
    Overlay._update_capture(fake)
    assert enabled[-1] is True and ambient[-1] is True
    # Hidden from capture (the setting is off): live glass under the orb.
    modes.update(a="live", b="live", c="live")
    Overlay._update_capture(fake)
    assert fake._windows_hidden is True and enabled[-1] is True and ambient[-1] is False


def test_destroyed_windows_are_unregistered(app):
    """H27: Windows reuses handles; a destroyed window of ours is forgotten (where the app can)."""
    got: dict[str, list[int]] = {"reg": [], "unreg": []}
    ctx = SimpleNamespace(register_window=got["reg"].append, unregister_window=got["unreg"].append)
    w = QWidget()
    W.register_window(ctx, w)
    hwnd = got["reg"][0]
    assert got["unreg"] == []
    _delete_now(w)
    assert got["unreg"] == [hwnd]
    # An app without unregister_window still works.
    w2 = QWidget()
    W.register_window(SimpleNamespace(register_window=lambda h: None), w2)
    _delete_now(w2)


# --------------------------------------------------------------------------- H28 prototypes


def test_foreground_watcher_hooks_only_its_two_events(monkeypatch):
    """H31/H28: two single-event hooks, not the 0x3..0xB range (every app's menus and mouse captures)."""
    calls: list = []
    unhooked: list = []
    fake = SimpleNamespace(
        SetWinEventHook=lambda lo, hi, *rest: calls.append((lo, hi)) or len(calls),
        UnhookWinEvent=lambda h: unhooked.append(h) or 1,
    )
    monkeypatch.setattr(win32, "is_windows", lambda: True)
    monkeypatch.setattr(win32, "_user32", lambda: fake)
    watcher = win32.ForegroundWatcher(lambda hwnd: None)
    assert watcher.start()
    assert calls == [(0x0003, 0x0003), (0x000B, 0x000B)]
    watcher.stop()
    assert unhooked == [1, 2]


def test_screen_grabber_gives_back_a_half_made_setup(monkeypatch):
    """Polish row: no screen DC means an error, and nothing half-made is left behind."""
    released: list = []
    monkeypatch.setattr(win32, "is_windows", lambda: True)
    monkeypatch.setattr(win32, "_user32", lambda: SimpleNamespace(GetDC=lambda h: None, ReleaseDC=lambda h, dc: released.append(dc)))
    monkeypatch.setattr(win32, "_gdi32", lambda: SimpleNamespace(CreateCompatibleDC=lambda dc: 7, DeleteDC=lambda dc: 1))
    grabber = win32.ScreenGrabber()
    with pytest.raises(OSError):
        grabber.grab(0, 0, 10, 10)
    assert grabber._gdi is None and grabber._screen_dc is None and grabber._mem_dc is None


def test_win32_prototypes_are_set_once():
    """H28: the prototypes the glass workers use are set when user32/gdi32 are first loaded, not lazily per call."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    import ctypes
    from ctypes import wintypes

    u = win32._user32()
    assert u.GetDC.restype is wintypes.HDC and u.MonitorFromWindow.restype is wintypes.HANDLE
    assert u.SetWinEventHook.restype is wintypes.HANDLE
    assert win32._gdi32().CreateDIBSection.restype is wintypes.HBITMAP
    assert ctypes.sizeof(wintypes.HDC) == ctypes.sizeof(ctypes.c_void_p)


def test_tray_on_left_check_runs():
    from voxling.ui.panel import windows_tray_on_left

    assert windows_tray_on_left() in (True, False)


def test_system_animation_setting_is_read_at_most_every_two_seconds(monkeypatch):
    monkeypatch.undo()  # the real _system_animations
    if sys.platform != "win32":
        pytest.skip("Windows only")
    reads: list = []
    monkeypatch.setattr(win32, "client_animations_enabled", lambda: reads.append(1) or False)
    monkeypatch.setattr(motion, "_system_cache", (-1e9, True))
    monkeypatch.setattr(motion, "_preference", "system")
    assert [motion.enabled() for _ in range(20)] == [False] * 20
    assert len(reads) == 1


# --------------------------------------------------------------------------- H30 leaks, RTL, FadeStack, timers


def test_combo_menu_is_deleted_after_it_closes(app, keep):
    """H30: each opening made a GlassMenu (and its backdrop) that was never deleted."""
    combo = W.Combo()
    keep(combo)
    combo.set_items([("a", "Automatic"), ("b", "Speakers")], "a")
    for _ in range(3):
        combo.showPopup()
        combo.hidePopup()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert combo.findChildren(SG.GlassMenu) == []
    assert combo.menu is None


def test_combo_list_lines_up_with_its_right_edge_in_arabic(app, keep, monkeypatch):
    """H30: right to left a list wider than the combo was mirrored twice and hung off to the left."""
    at: list[QPoint] = []
    monkeypatch.setattr(SG.GlassMenu, "popup", lambda self, p, *a: at.append(QPoint(p)))
    # As in Arabic: the whole application reads right to left, menus included.
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    try:
        host = QWidget()
        keep(host)
        combo = W.Combo(host)
        combo.setFixedWidth(130)  # narrower than the list (at least 160 wide)
        combo.set_items([("a", "تلقائي"), ("b", "مكبرات الصوت الخارجية المتصلة بالحاسوب عبر البلوتوث")], "a")
        assert combo.isRightToLeft()
        combo.showPopup()
        menu = combo.menu
        pane_w = menu.sizeHint().width() - 2 * menu.M
        assert pane_w > menu.min_pane_width, "the case that went wrong: a list wider than the combo"
        pane_left = at[0].x() + menu.M
        want_right = combo.mapToGlobal(QPoint(combo.width() - int(SG.FOCUS_PAD), 0)).x()
        assert pane_left + pane_w == want_right
        # Left to right the pane starts at the combo's left edge, as before.
        at.clear()
        app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        assert not combo.isRightToLeft()
        combo.showPopup()
        assert at[0].x() + combo.menu.M == combo.mapToGlobal(QPoint(int(SG.FOCUS_PAD), 0)).x()
    finally:
        app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def test_fade_stack_two_quick_switches_leave_no_blank_page(app, keep, monkeypatch):
    """H30: switching twice within a fade left the middle page at opacity 0 for good."""
    monkeypatch.setattr(motion, "_preference", "on")
    stack = SG.FadeStack()
    keep(stack)
    pages = [QLabel(f"page {i}") for i in range(3)]
    for p in pages:
        stack.addWidget(p)
    stack.resize(200, 120)
    stack.show()
    stack.setCurrentIndex(1)
    assert pages[1].graphicsEffect() is not None  # fading in
    stack.setCurrentIndex(2)
    assert pages[1].graphicsEffect() is None, "the interrupted page is fully shown again"
    monkeypatch.setattr(motion, "_preference", "off")
    stack.setCurrentIndex(1)
    assert pages[1].graphicsEffect() is None and stack.currentWidget() is pages[1]


def test_notice_timer_is_tied_to_the_notice(app, keep, monkeypatch):
    """H30: the 9 s timer that drops an info notice dies with the notice (a language change rebuilds the panel)."""
    from voxling.ui import panel as P

    shots: list = []

    class FakeTimer:
        @staticmethod
        def singleShot(ms, *args):  # noqa: N802
            shots.append((ms, args))

    p = P.Panel(make_ctx())
    keep(p)
    monkeypatch.setattr(P, "QTimer", FakeTimer)
    notice = p.add_notice("info", "Saved.")
    nine = [args for ms, args in shots if ms == 9000]
    assert nine and nine[0][0] is notice and callable(nine[0][1])


def test_tray_stop_stops_its_timers_and_listens_no_more(app):
    """H30: after stop() the done timer is off and the bridge no longer reaches the tray."""
    from voxling.ui.tray import Tray

    ctx = make_ctx()
    tray = Tray(ctx)
    tray._wire()
    tray._done_timer.start()
    tray._spin.start()
    tray.stop()
    assert not tray._done_timer.isActive() and not tray._spin.isActive()
    ctx.bridge.taskChanged.emit({"id": "t", "state": "done"})
    assert tray._task == {}, "no longer wired"
    tray.stop()  # twice is harmless (quit calls it again)


def test_busy_button_stops_spinning_while_hidden(app, keep, monkeypatch):
    """Polish row: a spinner does not keep a 20 Hz timer running in a hidden window."""
    monkeypatch.setattr(motion, "_preference", "on")
    host = QWidget()
    keep(host)
    b = W.button("Test")
    b.setParent(host)
    host.show()
    b.set_busy(True)
    assert b._spin.isActive()
    host.hide()
    assert not b._spin.isActive()
    host.show()
    assert b._spin.isActive()
    monkeypatch.setattr(motion, "_preference", "off")
    b._tick()
    assert not b._spin.isActive(), "animation switched off: it stops at the next frame"


# --------------------------------------------------------------------------- polish row


def test_autostart_left_by_a_moved_install_reads_as_off(monkeypatch, tmp_path):
    """Polish row: a Run value pointing at a program that is gone starts nothing, so it is not shown as on."""
    real = tmp_path / "Voxling.exe"
    real.write_bytes(b"")
    for registered, want in (
        (None, False),
        ('"C:\\Old place\\Voxling\\Voxling.exe"', False),
        (f'"{real}"', True),
        (f'"{real}" -m voxling', True),
        ("voxling.exe", True),
    ):
        monkeypatch.setattr(autostart, "current_command", lambda key_path=None, r=registered: r)
        assert autostart.is_enabled() is want, registered
    monkeypatch.setattr(autostart, "current_command", lambda key_path=None: autostart.command())
    assert autostart.is_current() and autostart.is_enabled()


def test_key_field_hides_a_shown_key_again(app, keep):
    """Polish row: the eye's reveal ends by itself, and when the field is hidden."""
    from PySide6.QtWidgets import QLineEdit

    field = W.KeyField(make_ctx())
    keep(field)
    field.show()
    field.eye.setChecked(True)
    assert field.edit.echoMode() == QLineEdit.EchoMode.Normal and field._rehide.isActive()
    assert field._rehide.interval() == W.KEY_REVEAL_MS
    field._rehide.timeout.emit()
    assert not field.eye.isChecked() and field.edit.echoMode() == QLineEdit.EchoMode.Password
    field.eye.setChecked(True)
    field.hide()
    assert not field.eye.isChecked() and field.edit.echoMode() == QLineEdit.EchoMode.Password
    assert not field._rehide.isActive()


def test_history_reload_reads_only_new_run_files(app, monkeypatch):
    """Polish row: reloading History after each request read every run file again on the UI thread."""
    from voxling.brain import history as H
    from voxling.ui import history as UH

    for i in range(3):
        H.RunLog(f"Request {i}", "guide", "demo:").close("done", "Shown.")
        time.sleep(0.002)
    real = H._summarise
    reads: list = []
    monkeypatch.setattr(H, "_summarise", lambda p: reads.append(p) or real(p))
    UH._summaries.clear()
    first = UH.list_runs_cached()
    assert len(first) == 3 and len(reads) == 3
    assert [r.title for r in first] == [r.title for r in H.list_runs(300)]
    reads.clear()
    assert len(UH.list_runs_cached()) == 3 and reads == [], "nothing changed: nothing read"
    time.sleep(1.05)  # run files are named by the second
    H.RunLog("A newer one", "guide", "demo:").close("done", "Shown.")
    runs = UH.list_runs_cached()
    assert runs[0].title == "A newer one" and len(reads) == 1


def test_capture_hub_worker_has_its_own_stop_token(app, monkeypatch):
    """C7.2 for the overlay's hub: a restarted worker never shares the old one's stop flag."""
    from voxling.ui.overlay_backdrop import CaptureHub

    monkeypatch.setattr(win32, "ScreenGrabber", FakeGrabber)
    hub = CaptureHub()
    hub.set_enabled(True)
    first, token = hub._thread, hub._halt
    hub.set_enabled(False)
    assert token.is_set() and not first.is_alive()
    hub.set_enabled(True)
    assert hub._halt is not token and not hub._halt.is_set()
    hub.close()


def test_capture_hub_sleeps_without_regions(app, monkeypatch):
    """H31: with nothing to capture (the overlay hidden, no glass showing) the shared glass
    worker waits for a region instead of waking once a second; disabled, the hub takes no part."""
    from voxling.ui import glass_hub
    from voxling.ui.overlay_backdrop import CaptureHub

    monkeypatch.setattr(win32, "ScreenGrabber", FakeGrabber)
    shared = glass_hub.shared()
    hub = CaptureHub()
    assert hub._thread is None and hub not in shared._tenants, "disabled: no part in the capture at all"
    hub.set_enabled(True)
    assert hub in shared._tenants
    assert hub._next_due() is None and shared._wait_s() is None, "no regions: no timed wake-ups"
    hub.set_region("orb", (100.0, 100.0, 60.0, 60.0), 1.0, 400.0, "thin")
    wait = shared._wait_s()
    assert wait is not None and wait <= 1.0, "a region: woken when it is due"
    hub.remove("orb")
    assert shared._wait_s() is None
    hub.set_enabled(False)
    assert hub._thread is None and hub not in shared._tenants
    hub.close()


# --------------------------------------------------------------------------- the confirmation pill's detail


def test_pill_shows_the_whole_command_it_asks_about(app):
    """The detail (often the command or path being approved) is no longer cut at two lines."""
    from voxling.ui import i18n, theme
    from voxling.ui.overlay_paint import _clean
    from voxling.ui.overlay_pill import DETAIL_LINES, ConfirmPill

    path = r"del /q C:\Users\someone\Documents\Projects\Quarterly report 2026\archive\old-drafts\*.docx"
    pill = ConfirmPill(theme.palette("light"))
    pill.headless = True
    pill.set_room(900.0)
    pill.present({"id": "c1", "title": "Run this command?", "detail": path, "timeout_s": 30}, 0.0)
    block = pill._detail_block
    assert block.text == _clean(path), "all of it is shown"
    assert 2 < block.layout.lineCount() <= DETAIL_LINES + 1
    assert pill.visual_size()[1] >= block.height + pill._title_block.height, "the pill grew to hold it"
    assert pill.visual_size()[0] <= 900.0
    # Something absurdly long is still cut, with an ellipsis, at a tidy height.
    pill.present({"id": "c2", "title": "Run this command?", "detail": path * 12, "timeout_s": 30}, 0.0)
    assert pill._detail_block.text.endswith("\u2026")
    assert pill._detail_block.layout.lineCount() <= DETAIL_LINES + 1
    # Right to left (Arabic): the row mirrors and an Arabic detail reads right to left.
    try:
        i18n.set_language("ar")
        detail = "حذف الملفات المؤقتة من مجلد التنزيلات " * 3
        pill.present({"id": "c3", "title": "تشغيل هذا الأمر؟", "detail": detail, "timeout_s": 30}, 0.0)
        assert pill._rtl and pill._detail_block.rtl
        assert pill._detail_block.text == _clean(detail)
        assert pill.button_rect("primary").right() < pill.button_rect("cancel").left(), "primary at the far left"
        assert pill._text_x + pill._text_w <= pill._ring.left() + 0.5, "the question sits left of the ring"
    finally:
        i18n.set_language("en")
