"""M8: every glass surface shares one capture of the screen.

* Panes close together (and the orb beside them) are grabbed in one go; each crops its own part,
  and what it shows is exactly what its own grab would have shown.
* A surface whose picture has not changed for a second is asked once a second.
* Nothing is grabbed for a pane that is hidden, minimised or covered, or while the session is locked.

All against a made-up screen (a grabber that paints by screen position); no window is shown.
"""
from __future__ import annotations

import threading
import time

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QRectF, Qt
from PySide6.QtWidgets import QApplication, QWidget

from voxling.ui import glass, glass_hub
from voxling.ui import overlay_win32 as win32
from voxling.ui.overlay_backdrop import CaptureHub


@pytest.fixture(scope="session")
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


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


def _screen(x: int, y: int, w: int, h: int, still: bool = True) -> Image.Image:
    """The made-up screen at (x, y, w, h): a colour that depends on where, so any two ways of
    reading the same place give the same pixels."""
    img = Image.new("RGB", (w, h))
    px = img.load()
    for j in range(0, h):
        for i in range(0, w):
            sx, sy = x + i, y + j
            px[i, j] = ((sx * 7) % 256, (sy * 5) % 256, ((sx + sy) * 3) % 256)
    return img


class PaintedGrabber:
    """A ScreenGrabber stand-in: the made-up screen, and a record of every grab."""

    made: list["PaintedGrabber"] = []

    def __init__(self) -> None:
        self.boxes: list[tuple[int, int, int, int]] = []
        self.closed = False
        PaintedGrabber.made.append(self)

    def grab(self, x, y, w, h):
        self.boxes.append((int(x), int(y), int(w), int(h)))
        return Image.new("RGB", (max(1, int(w)), max(1, int(h))), (40, 90, 160))

    def close(self) -> None:
        self.closed = True


class ExactGrabber(PaintedGrabber):
    def grab(self, x, y, w, h):
        self.boxes.append((int(x), int(y), int(w), int(h)))
        return _screen(int(x), int(y), int(w), int(h))


class NoDisplays:
    def boxes(self):
        return None


@pytest.fixture
def fake_screen(monkeypatch):
    PaintedGrabber.made = []
    monkeypatch.setattr(win32, "ScreenGrabber", PaintedGrabber)
    monkeypatch.setattr(glass, "capture_mode", lambda w: "ambient")
    monkeypatch.setattr(glass._Displays, "boxes", lambda self: None)
    yield PaintedGrabber


def _wait(cond, timeout=3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _pane(keep, x=100, y=100, w=240, h=160) -> tuple[QWidget, glass.Backdrop]:
    wid = QWidget()
    wid.resize(w, h)
    wid.move(x, y)
    wid.show()
    keep(wid)
    b = glass.Backdrop(wid, lambda: QRectF(20, 20, w - 40, h - 40), 12, "regular")
    return wid, b


def _grabs() -> int:
    return sum(len(g.boxes) for g in PaintedGrabber.made)


# --------------------------------------------------------------------------- planning


def test_close_boxes_share_one_grab_far_ones_do_not():
    panel = (1000, 400, 560, 700)
    orb = (1200, 1120, 140, 140)  # just under the panel
    menu = (100, 100, 300, 360)  # across the display
    plan = glass_hub.plan_grabs([panel, orb, menu])
    assert len(plan) == 2
    together = next(box for box, members in plan if members == [0, 1])
    assert glass_hub.contains(together, panel) and glass_hub.contains(together, orb)
    assert (menu, [2]) in plan


def test_nested_and_overlapping_boxes_always_share():
    settings = (100, 100, 1200, 900)
    popup = (400, 300, 300, 400)  # a combo's list over Settings
    plan = glass_hub.plan_grabs([settings, popup], free=0)
    assert plan == [(settings, [0, 1])]


def test_a_grab_never_spans_two_displays():
    displays = [(0, 0, 2560, 1440), (-1920, 0, 1920, 1080)]
    left = (-300, 500, 200, 200)
    right = (20, 500, 200, 200)
    plan = glass_hub.plan_grabs([left, right], displays)
    assert sorted(m for _b, m in plan) == [[0], [1]]


def test_subtract_leaves_what_is_not_covered():
    pane = (0, 0, 100, 100)
    assert glass_hub.subtract([pane], (-10, -10, 200, 200)) == []
    rest = glass_hub.subtract([pane], (20, 20, 50, 50))
    assert sum(w * h for _x, _y, w, h in rest) == 100 * 100 - 50 * 50
    rest = glass_hub.subtract(rest, (0, 0, 100, 100))
    assert rest == []
    assert glass_hub.subtract([pane], (200, 200, 10, 10)) == [pane]


def test_surfaces_with_the_same_rate_fall_due_together():
    a = glass_hub.next_slot(10.03, 1.0)
    b = glass_hub.next_slot(10.45, 1.0)
    assert a == b == 11.0, "started apart, asked in the same frame"
    assert glass_hub.next_slot(10.71, 1.0) == 12.0, "never sooner than half an interval"
    assert glass_hub.next_slot(12.0, 1.0) == 13.0


# --------------------------------------------------------------------------- one frame


def test_one_grab_serves_a_pane_and_the_orb_beside_it(app, keep):
    _w, b = _pane(keep)
    b.mode = "ambient"
    b._post_job()
    job = b._job
    pane_box = glass.backdrop_grab_box(job)
    hub = CaptureHub()
    hub.set_ambient(True)
    hub.set_region("orb", (pane_box[0] + pane_box[2] + 30.0, pane_box[1] + 10.0, 60.0, 60.0), 1.0, 400.0, "thin")
    r = hub.regions["orb"]
    shared = glass_hub.SharedCapture()
    grabber = ExactGrabber()
    shared._frame(grabber, NoDisplays(), [(b, b._gen, job, 0)], [(hub, r)], threading.Event())
    assert len(grabber.boxes) == 1, "one grab for both"
    assert glass_hub.contains(grabber.boxes[0], pane_box) and glass_hub.contains(grabber.boxes[0], hub._grab_box(r))
    assert b.image() is not None and hub.material("orb") is not None
    hub.close()


@pytest.mark.parametrize("mode", ["ambient", "live"])
def test_a_shared_grab_gives_the_same_glass_as_a_grab_of_its_own(app, keep, mode):
    """The look is unchanged: cropped from a shared grab, a pane gets the very pixels its own grab read."""
    _w, b = _pane(keep)
    b.mode = mode
    b._post_job()
    job = b._job
    box = glass.backdrop_grab_box(job)

    def render(neighbour):
        b._last_sig = None
        jobs = [(b, b._gen, job, 0)]
        if neighbour:
            other = (box[0] + box[2] + 20, box[1] - 30, 30, 30, 30, 30, 1.0)
            jobs.append((_Other(), 0, other, 0))
        shared = glass_hub.SharedCapture()
        grabber = ExactGrabber()
        shared._frame(grabber, NoDisplays(), jobs, [], threading.Event())
        assert len(grabber.boxes) == 1
        img = b.image()
        return grabber.boxes[0], bytes(img.constBits())

    alone_box, alone = render(False)
    shared_box, together = render(True)
    assert shared_box != alone_box, "the shared grab is larger"
    assert together == alone


class _Other:
    """Another surface of the same frame (just enough of a Backdrop)."""

    def __init__(self) -> None:
        self._gen, self._still, self._steady_since, self._last_sig = 0, 0, 0.0, None
        self._lock = threading.Lock()
        self.dark, self.level, self.radius, self.accent, self.enabled = False, "thin", 8, None, True
        self._image = None
        self.changed = _Signal()


class _Signal:
    def emit(self) -> None:
        pass


# --------------------------------------------------------------------------- the worker


def test_still_panes_are_asked_once_a_second(app, keep, fake_screen):
    _w, b = _pane(keep)
    b.start()
    assert _wait(lambda: b._still >= 2)
    assert b._pace() == b._base_ms, "still for less than a second: the full rate"
    b._steady_since -= glass_hub.IDLE_AFTER_S
    assert b._pace() == glass_hub.IDLE_MS == 1000
    b.refresh()
    assert b._pace() == b._base_ms, "a move brings the full rate back"
    b.close()


def test_a_still_overlay_region_is_visited_once_a_second(app):
    hub = CaptureHub()
    hub.set_region("orb", (100.0, 100.0, 60.0, 60.0), 1.0, 400.0, "thin")
    r = hub.regions["orb"]
    now = time.monotonic()
    assert hub._interval_s(r, now) == pytest.approx(0.4)
    r.steady_since = now - glass_hub.IDLE_AFTER_S - 0.01
    assert hub._interval_s(r, now) == pytest.approx(glass_hub.IDLE_MS / 1000.0)
    hub.close()


def test_two_panes_side_by_side_take_one_grab_per_frame(app, keep, fake_screen):
    shared = glass_hub.shared()
    _w1, a = _pane(keep, 100, 100)
    _w2, b = _pane(keep, 360, 100)
    frames0 = shared.frames
    a.start()
    b.start()
    assert _wait(lambda: a.image() is not None and b.image() is not None)
    assert _wait(lambda: shared.frames - frames0 >= 6)
    a.close()
    b.close()
    frames, grabs = shared.frames - frames0, _grabs()
    assert grabs <= frames + 1, f"{grabs} grabs for {frames} frames: the two panes share"


def test_nothing_is_grabbed_while_the_session_is_locked(app, keep, fake_screen, monkeypatch):
    locked = [True]
    monkeypatch.setattr(glass_hub, "screen_locked", lambda: locked[0])
    shared = glass_hub.shared()
    shared._lock_read = -1e9
    _w, b = _pane(keep)
    hub = CaptureHub()
    hub.set_ambient(True)
    hub.set_region("orb", (600.0, 600.0, 60.0, 60.0), 1.0, 100.0, "thin")
    hub.set_enabled(True)
    b.start()
    time.sleep(0.4)
    QCoreApplication.processEvents()
    assert _grabs() == 0, "locked: no grab for the pane or the orb"
    assert b.image() is None
    locked[0] = False
    assert _wait(lambda: b.image() is not None and hub.material("orb") is not None, timeout=4.0), "unlocked: back"
    b.close()
    hub.close()


def test_a_covered_pane_is_not_grabbed(app, keep, fake_screen, monkeypatch):
    covered = [True]
    asked: list = []

    def window_covered(hwnd, box):
        asked.append(hwnd)
        return covered[0]

    monkeypatch.setattr(glass_hub, "window_covered", window_covered)
    monkeypatch.setattr(glass, "_native_handle", lambda w: 4242)
    _w, b = _pane(keep)
    b.start()
    assert _wait(lambda: asked), "the worker asked whether the pane is covered"
    time.sleep(0.3)
    QCoreApplication.processEvents()
    assert _grabs() == 0 and b.image() is None, "covered: nothing grabbed"
    assert b._pace() == glass_hub.COVERED_MS
    covered[0] = False
    b.refresh()
    assert _wait(lambda: b.image() is not None), "uncovered: glass again"
    b.close()


def test_a_hidden_pane_stops_the_worker_and_gives_back_the_grabber(app, keep, fake_screen):
    shared = glass_hub.shared()
    w, b = _pane(keep)
    b.start()
    assert _wait(lambda: b.image() is not None)
    thread = shared.thread
    assert thread is not None and thread.is_alive()
    w.hide()
    b.close()
    assert not thread.is_alive() and shared.thread is None, "no surface left: no worker"
    assert all(g.closed for g in fake_screen.made)
    n = _grabs()
    time.sleep(0.25)
    QCoreApplication.processEvents()
    assert _grabs() == n


def test_a_minimised_pane_posts_nothing_and_is_asked_rarely(app, keep, fake_screen):
    w, b = _pane(keep)
    b.start()
    assert _wait(lambda: b.image() is not None)
    w.setWindowState(Qt.WindowState.WindowMinimized)
    b._post_job()
    assert b._parked and b._pace() == glass_hub.COVERED_MS
    w.setWindowState(Qt.WindowState.WindowNoState)
    b._post_job()
    assert not b._parked
    b.close()


def test_a_pane_with_nothing_on_a_display_around_it_slows_down(app, keep):
    """ambient_behind finds no side on any display: nothing new, so the pane idles instead of
    being grabbed at the full rate for ever."""
    _w, b = _pane(keep)
    b.mode = "ambient"
    b._post_job()

    class Offscreen:
        def boxes(self):
            return [(-50000, -50000, 10, 10)]

    shared = glass_hub.SharedCapture()
    for _ in range(3):
        shared._frame(ExactGrabber(), Offscreen(), [(b, b._gen, b._job, 0)], [], threading.Event())
    assert b._still == 3 and b.image() is None


def test_screen_locked_and_window_covered_answer_without_raising():
    """The real Windows calls: an answer, never an exception (whatever the state of this PC)."""
    assert isinstance(glass_hub._session_locked(), bool)
    assert glass_hub.window_covered(0, (0, 0, 10, 10)) is False
    assert glass_hub.window_covered(0x7FFFFFF0, (0, 0, 10, 10)) is False, "no such window: not covered"
