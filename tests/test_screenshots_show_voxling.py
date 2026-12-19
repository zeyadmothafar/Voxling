"""Voxling's windows show in the user's screenshots, never in the pictures Voxling takes for the model.

* ``voxling.win.capture.own_windows_hidden``: every grab of Voxling's own leaves
  its showing windows out (excluded for the length of the grab), then puts them
  back, so a screenshot taken a moment later shows them.
* "Let screenshots show Voxling" (Settings > General, on by default): off brings
  back the old way, every window hidden from all capture.
* The glass no longer needs the windows hidden: ``glass.ambient_behind`` makes
  it from the screen around a window, never from under it.

Everything here runs against a made-up screen and a stand-in for user32; the
real-window check is ``test_win_capture.test_own_windows_absent_from_frames_but_not_screenshots``.
"""
from __future__ import annotations

import io
import sys
import time

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QRectF
from PySide6.QtWidgets import QApplication, QWidget

from voxling.core.config import Settings
from voxling.core.types import Display
from voxling.ui import glass
from voxling.ui import overlay_win32 as win32
from voxling.ui.overlay_backdrop import CaptureHub
from voxling.win import capture

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows display affinity")

MAGENTA = (255, 0, 255)  # what a Voxling window looks like on the made-up screen
OUR_PID, THEIR_PID = 4242, 777


def _is_magenta(rgb) -> bool:
    r, g, b = rgb[:3]
    return r > 200 and g < 70 and b > 200


def _magenta_pixels(img: Image.Image) -> int:
    return sum(1 for px in img.convert("RGB").get_flattened_data() if _is_magenta(px))


@pytest.fixture(scope="session")
def app():
    # Offscreen on the command line, as tests/test_ui_shell.py does: an environment variable would
    # leak into programs other tests start.
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture
def keep():
    held: list = []
    yield held.append
    for w in held:
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    QCoreApplication.processEvents()


# --------------------------------------------------------------------------- a made-up screen


class FakeScreen:
    """A 640x400 screen with windows on it, and the user32 calls capture.py makes about them.

    A window with affinity WDA_NONE shows in a grab, WDA_MONITOR shows black and
    WDA_EXCLUDEFROMCAPTURE is absent, as on Windows."""

    def __init__(self, accepts=(capture.WDA_NONE, capture.WDA_MONITOR, capture.WDA_EXCLUDEFROMCAPTURE)):
        self.accepts = set(accepts)
        self.voxling_pid = OUR_PID
        self.calls: list[tuple[int, int]] = []
        # hwnd -> [rect, affinity, visible, pid]
        self.windows: dict[int, list] = {
            101: [(40, 40, 200, 120), capture.WDA_NONE, True, OUR_PID],  # the settings window
            102: [(560, 320, 64, 64), capture.WDA_NONE, True, OUR_PID],  # the orb
            103: [(300, 40, 100, 100), capture.WDA_NONE, False, OUR_PID],  # a closed menu
            201: [(300, 200, 200, 150), capture.WDA_NONE, True, THEIR_PID],  # the user's app
        }

    # user32 ------------------------------------------------------------------------------
    @staticmethod
    def voxling_enum_windows_proc(fn):
        return fn

    def EnumWindows(self, proc, _lparam):  # noqa: N802
        for hwnd in list(self.windows):
            if not proc(hwnd, 0):
                break
        return 1

    def GetWindowThreadProcessId(self, hwnd, ref):  # noqa: N802
        ref._obj.value = self.windows[hwnd][3]
        return 1

    def IsWindowVisible(self, hwnd):  # noqa: N802
        return int(self.windows[hwnd][2])

    def GetWindowDisplayAffinity(self, hwnd, ref):  # noqa: N802
        if hwnd not in self.windows:
            return 0
        ref._obj.value = self.windows[hwnd][1]
        return 1

    def SetWindowDisplayAffinity(self, hwnd, value):  # noqa: N802
        value = int(value)
        self.calls.append((int(hwnd), value))
        if hwnd not in self.windows or self.windows[hwnd][3] != OUR_PID or value not in self.accepts:
            return 0
        self.windows[hwnd][1] = value
        return 1

    # the screen ----------------------------------------------------------------------------
    def picture(self, region=(0, 0, 640, 400)) -> Image.Image:
        """What a grab of ``region`` returns right now (the user's screenshot uses the same)."""
        x, y, w, h = region
        img = Image.new("RGB", (640, 400), (40, 90, 170))
        theirs = Image.new("RGB", (200, 150), (250, 250, 250))
        for hwnd, (rect, affinity, visible, pid) in self.windows.items():
            if not visible:
                continue
            if pid != OUR_PID:
                img.paste(theirs, rect[:2])
            elif affinity == capture.WDA_NONE:
                img.paste(MAGENTA, (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3]))
            elif affinity == capture.WDA_MONITOR:
                img.paste((0, 0, 0), (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3]))
        return img.crop((x, y, x + w, y + h))

    def affinities(self) -> dict[int, int]:
        return {h: v[1] for h, v in self.windows.items()}


class FakeSession:
    """mss's grab, on the made-up screen."""

    def __init__(self, screen: FakeScreen):
        self.screen = screen

    def grab(self, region):
        img = self.screen.picture((region["left"], region["top"], region["width"], region["height"]))
        b, g, r = (img.getchannel(c) for c in "BGR")
        bgrx = Image.merge("RGBA", (b, g, r, Image.new("L", img.size, 255)))
        return type("Shot", (), {"raw": bgrx.tobytes()})()


@pytest.fixture
def screen(monkeypatch):
    fake = FakeScreen()
    monkeypatch.setattr(capture, "_affinity_api", lambda: fake)
    monkeypatch.setattr(capture, "_own_shown", True)
    monkeypatch.setattr(capture, "_own_depth", 0)
    monkeypatch.setattr(capture, "_own_changed", {})
    return fake


def _voxling_frame(fake: FakeScreen, monkeypatch) -> Image.Image:
    cap = capture.ScreenCapture()
    session = FakeSession(fake)
    monkeypatch.setattr(cap, "_session", lambda: session)
    frame = cap.grab(Display(id=1, x=0, y=0, width=640, height=400), max_edge=640, quality=95)
    return Image.open(io.BytesIO(frame.jpeg)).convert("RGB")


# --------------------------------------------------------------------------- the default


def test_screenshots_show_voxling_by_default():
    assert Settings().screenshots_show_voxling is True
    assert capture.own_windows_shown() is True


@windows_only
def test_voxling_frames_never_hold_voxling_windows_but_screenshots_do(screen, monkeypatch):
    """A frame for the model has no Voxling window in it; the user's screenshot right after has them."""
    assert _magenta_pixels(screen.picture()) > 0, "the made-up screen shows Voxling's windows"
    frame = _voxling_frame(screen, monkeypatch)
    assert _magenta_pixels(frame) == 0, "Voxling's frame shows none of its own windows"
    # The user's app is still in the frame: only Voxling's windows are left out.
    assert frame.getpixel((400, 275))[0] > 230
    # Put back at once: the user's screenshot shows Voxling, and no window is left excluded.
    assert all(v == capture.WDA_NONE for v in screen.affinities().values())
    assert _magenta_pixels(screen.picture()) > 0
    # Only Voxling's showing windows were touched: not the closed menu, never the user's app.
    touched = {hwnd for hwnd, _ in screen.calls}
    assert touched == {101, 102}


@windows_only
def test_frames_and_crops_and_the_screenshot_skill_all_use_the_guard(screen, monkeypatch):
    """Every grab of Voxling's own goes through _grab_raw: the resolver's sharp crops and the screenshot skill too."""
    from voxling.skills.clipboard import WindowsGrabber
    from voxling.win.scoped import ScopedCapture

    cap = capture.ScreenCapture()
    session = FakeSession(screen)
    monkeypatch.setattr(cap, "_session", lambda: session)
    crop = ScopedCapture(cap, None).region_grabber()((0, 0, 640, 400), 1)
    assert _magenta_pixels(crop) == 0
    skill = WindowsGrabber()
    monkeypatch.setattr(skill._cap, "_session", lambda: session)
    assert _magenta_pixels(skill.grab((0, 0, 640, 400))) == 0
    assert all(v == capture.WDA_NONE for v in screen.affinities().values())


@windows_only
def test_before_windows_10_2004_frames_show_black_boxes_then_voxling_again(monkeypatch):
    """No WDA_EXCLUDEFROMCAPTURE: the frame has black boxes (WDA_MONITOR), never Voxling; then it shows again."""
    fake = FakeScreen(accepts=(capture.WDA_NONE, capture.WDA_MONITOR))
    monkeypatch.setattr(capture, "_affinity_api", lambda: fake)
    monkeypatch.setattr(capture, "_own_shown", True)
    monkeypatch.setattr(capture, "_own_depth", 0)
    monkeypatch.setattr(capture, "_own_changed", {})
    frame = _voxling_frame(fake, monkeypatch)
    assert _magenta_pixels(frame) == 0
    assert max(frame.getpixel((100, 80))) < 20, "a black box where the window is"
    assert all(v == capture.WDA_NONE for v in fake.affinities().values())


@windows_only
def test_grabs_on_two_threads_put_windows_back_after_the_last(screen):
    """Overlapping grabs: the windows come back when the last one ends, not in the middle of the other."""
    outer = capture.own_windows_hidden()
    outer.__enter__()
    with capture.own_windows_hidden():
        assert screen.windows[101][1] == capture.WDA_EXCLUDEFROMCAPTURE
    assert screen.windows[101][1] == capture.WDA_EXCLUDEFROMCAPTURE, "the first grab is still running"
    outer.__exit__(None, None, None)
    assert screen.windows[101][1] == capture.WDA_NONE


@windows_only
def test_a_window_asked_during_a_grab_is_not_taken_for_hidden(screen):
    """Glass that starts while a grab has the window excluded must not choose live glass (it would
    then capture itself once the grab ends)."""
    with capture.own_windows_hidden():
        assert screen.windows[101][1] == capture.WDA_EXCLUDEFROMCAPTURE
        assert capture.apply_own_affinity(101) == capture.WDA_NONE
    assert screen.windows[101][1] == capture.WDA_NONE


@windows_only
def test_setting_changed_during_a_grab_wins_when_it_ends(screen):
    with capture.own_windows_hidden():
        capture.set_own_windows_shown(False)
    assert screen.windows[101][1] == capture.WDA_EXCLUDEFROMCAPTURE, "the setting is off: it stays hidden"
    capture.set_own_windows_shown(True)
    assert screen.windows[101][1] == capture.WDA_NONE


# --------------------------------------------------------------------------- the setting


@windows_only
def test_setting_off_hides_every_window_and_on_shows_them_again(screen, monkeypatch):
    capture.set_own_windows_shown(False)
    assert capture.own_windows_shown() is False
    ours = {h for h, v in screen.windows.items() if v[3] == OUR_PID}
    assert all(screen.windows[h][1] == capture.WDA_EXCLUDEFROMCAPTURE for h in ours), "closed ones too"
    assert screen.windows[201][1] == capture.WDA_NONE, "never another app's window"
    assert _magenta_pixels(screen.picture()) == 0, "the user's screenshot has no Voxling, as before"
    # Off: a grab of Voxling's own changes nothing (they are hidden already).
    screen.calls.clear()
    assert _magenta_pixels(_voxling_frame(screen, monkeypatch)) == 0
    assert screen.calls == []
    capture.set_own_windows_shown(True)
    assert all(screen.windows[h][1] == capture.WDA_NONE for h in ours)
    assert _magenta_pixels(screen.picture()) > 0


@windows_only
def test_glass_affinity_is_no_longer_exclude_from_capture_by_default(app, keep, monkeypatch):
    """A window that shows (and its glass starts) is left in screenshots; its glass is ambient."""
    from PySide6.QtGui import QGuiApplication

    from tests.test_audit2_ui import FakeAffinity

    w = QWidget()
    w.resize(120, 80)
    keep(w)
    monkeypatch.setattr(QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    monkeypatch.setattr(capture, "_own_shown", True)
    fresh = FakeAffinity(glass.WDA_NONE, {glass.WDA_NONE, glass.WDA_EXCLUDEFROMCAPTURE, glass.WDA_MONITOR})
    monkeypatch.setattr(glass, "_affinity_api", lambda: fresh)
    assert glass.capture_mode(w) == "ambient"
    assert glass.hidden_from_capture(w) is False
    assert fresh.calls == [], "nothing is excluded"
    # A window excluded before (the setting was off) is shown again.
    old = FakeAffinity(glass.WDA_EXCLUDEFROMCAPTURE, {glass.WDA_NONE, glass.WDA_EXCLUDEFROMCAPTURE})
    monkeypatch.setattr(glass, "_affinity_api", lambda: old)
    assert glass.capture_mode(w) == "ambient" and old.calls == [glass.WDA_NONE]
    # Off: hidden, and live glass.
    monkeypatch.setattr(capture, "_own_shown", False)
    assert glass.capture_mode(w) == "live" and old.calls[-1] == glass.WDA_EXCLUDEFROMCAPTURE


def test_registered_windows_are_excluded_only_when_the_setting_is_off():
    from types import SimpleNamespace

    from voxling.controller import Controller

    excluded: list[int] = []
    shell = SimpleNamespace(register_own_window=lambda h: None, exclude_from_capture=excluded.append)
    me = SimpleNamespace(shell=shell, settings=Settings())
    Controller._register_now(me, 11)
    assert excluded == []
    me.settings.screenshots_show_voxling = False
    Controller._register_now(me, 12)
    assert excluded == [12]


# --------------------------------------------------------------------------- the glass, made from around


def _desk() -> Image.Image:
    from voxling.ui.demo_shell import made_up_desktop

    return made_up_desktop(800, 500, 1.0, False)


def _grabber(screen_img: Image.Image):
    def grab(x, y, w, h):
        canvas = Image.new("RGB", (w, h), (0, 0, 0))  # off the screen reads black, as BitBlt gives
        sw, sh = screen_img.size
        canvas.paste(screen_img.crop((max(0, x), max(0, y), min(sw, x + w), min(sh, y + h))), (max(0, -x), max(0, -y)))
        return canvas

    return grab


def test_ambient_behind_never_uses_the_screen_under_the_window():
    desk = _desk()
    shown = desk.copy()
    avoid = (200, 100, 360, 260)
    shown.paste(MAGENTA, (avoid[0], avoid[1], avoid[0] + avoid[2], avoid[1] + avoid[3]))  # Voxling, captured
    inner = (244, 144, 272, 172)
    amb = glass.ambient_behind(_grabber(shown), inner, avoid, [(0, 0, 800, 500)], 10)
    assert amb is not None and amb.size == inner[2:]
    assert _magenta_pixels(amb) == 0
    assert amb == glass.ambient_behind(_grabber(desk), inner, avoid, [(0, 0, 800, 500)], 10), \
        "what is under the window changes nothing"


def test_ambient_behind_leaves_out_what_is_off_the_screen():
    """The orb in a corner: the strips off the display read black and must not darken the glass."""
    desk = Image.new("RGB", (800, 500), (230, 230, 230))
    inner = (740, 440, 50, 50)
    avoid = (724, 424, 82, 82)
    amb = glass.ambient_behind(_grabber(desk), inner, avoid, [(0, 0, 800, 500)], 10)
    assert amb is not None and min(amb.convert("L").get_flattened_data()) > 200
    assert glass.ambient_behind(_grabber(desk), (0, 0, 50, 50), (-5, -5, 900, 600), [(0, 0, 800, 500)], 10) is None


def _flat(q) -> Image.Image:
    q = q.convertToFormat(q.Format.Format_RGBA8888)
    return Image.frombuffer("RGBA", (q.width(), q.height()), bytes(q.constBits()), "raw", "RGBA",
                            q.bytesPerLine(), 1).convert("RGB")


@pytest.mark.parametrize("level", ["thin", "regular", "thick"])
@pytest.mark.parametrize("dark", [False, True])
def test_offscreen_render_ambient_glass_is_close_to_live(app, level, dark):
    """Offscreen renders: glass made from around the window looks much like glass over what is really
    behind it, and much more so than frosted glass."""
    from PIL import ImageChops, ImageStat

    from voxling.ui.demo_shell import made_up_desktop

    desk = made_up_desktop(1200, 800, 1.0, dark)
    x, y, w, h = 400, 200, 420, 300
    M = glass.shadow_margin()
    avoid = (x - M, y - M, w + 2 * M, h + 2 * M)
    shown = desk.copy()
    shown.paste(MAGENTA, (avoid[0], avoid[1], avoid[0] + avoid[2], avoid[1] + avoid[3]))
    amb = glass.ambient_behind(_grabber(shown), (x, y, w, h), avoid, [(0, 0, 1200, 800)], 10)
    live = _flat(glass.render_glass(desk.crop((x, y, x + w, y + h)), w, h, 18, level=level, dark=dark))
    ambient = _flat(glass.render_glass(amb, w, h, 18, level=level, dark=dark))
    frosted = _flat(glass.render_glass(None, w, h, 18, level=level, dark=dark))

    def diff(a, b) -> float:
        return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3

    assert diff(live, ambient) < 12, "within a few levels of the real thing"
    assert diff(live, ambient) < diff(live, frosted)
    assert _magenta_pixels(ambient) == 0


class _PaintedGrabber:
    """A ScreenGrabber stand-in: the screen is blue, with Voxling's window (magenta) where the backdrop's job says."""

    made: list = []
    backdrop = None

    def __init__(self) -> None:
        self.boxes: list = []
        _PaintedGrabber.made.append(self)

    def grab(self, x, y, w, h):
        self.boxes.append((x, y, w, h))
        img = Image.new("RGB", (w, h), (40, 90, 170))
        job = _PaintedGrabber.backdrop._job
        if job is not None and len(job) > 7:
            ax, ay, aw, ah = job[7]
            img.paste(MAGENTA, (ax - x, ay - y, ax - x + aw, ay - y + ah))
        return img

    def close(self) -> None:
        pass


def test_backdrop_ambient_samples_around_its_window(app, keep, monkeypatch):
    monkeypatch.setattr(win32, "ScreenGrabber", _PaintedGrabber)
    monkeypatch.setattr(glass, "capture_mode", lambda w: "ambient")
    monkeypatch.setattr(glass._Displays, "boxes", lambda self: None)
    _PaintedGrabber.made = []
    w = QWidget()
    w.resize(200, 120)
    w.show()
    keep(w)
    b = glass.Backdrop(w, lambda: QRectF(20, 20, 160, 80), 12, "regular")
    _PaintedGrabber.backdrop = b
    b.start()
    assert b.mode == "ambient"
    end = time.monotonic() + 3
    while b.image() is None and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    img = b.image()
    b.close()
    assert img is not None, "ambient glass was made"
    job = b._job
    assert len(job) == 9
    ax, ay, aw, ah = job[7]
    px, py, pw, ph = job[:4]
    assert ax <= px and ay <= py and ax + aw >= px + pw and ay + ah >= py + ph, "the window holds the pane"
    gx, gy, gw, gh = _PaintedGrabber.made[0].boxes[0]
    assert gx < ax and gy < ay and gx + gw > ax + aw, "the grab reaches past the window"
    assert _magenta_pixels(_flat(img)) == 0, "nothing of the window itself is in its glass"


def test_overlay_hub_ambient_never_uses_the_screen_under_the_orb(app):
    orb = (300, 200, 60, 60)

    def source(box):
        x, y, w, h = box
        img = Image.new("RGB", (w, h), (40, 90, 170))
        # The orb and its glow, as a capture of the real (capturable) overlay would show them.
        img.paste(MAGENTA, (orb[0] - 20 - x, orb[1] - 20 - y, orb[0] + orb[2] + 20 - x, orb[1] + orb[3] + 20 - y))
        return img

    hub = CaptureHub(None, source=source, threaded=False)
    hub.set_enabled(True)
    hub.set_region("orb", orb, 1.0, 100, "thin")
    hub.pump()
    live = hub.material("orb")
    assert live is not None and _magenta_pixels(_flat(live.body)) > 0, "under the orb: the orb itself"
    hub.set_ambient(True)
    hub.pump()
    amb = hub.material("orb")
    assert amb is not None and amb.version > live.version
    assert _magenta_pixels(_flat(amb.body)) == 0
    hub.close()
