"""GPU screen capture (win.gpu_capture) inside ScreenCapture: the backend chain and its fallbacks, the
masks on every path, pictures without Voxling's own windows, the change grid and the live frame gate,
and the screen worker's pixels and settle.

The unit tests use a made-up GPU backend and a made-up screen. The desktop tests at the end read the
real compositor, but only where windows these tests open are shown, and keep nothing."""
from __future__ import annotations

import asyncio
import ctypes
import io
import logging
import os
import subprocess
import sys
import threading
import time

import pytest
from PIL import Image

from voxling.core import config
from voxling.core.types import GRID_CELL, Display, Frame, frame_changed, frame_diff, grid_rects
from voxling.win import capture, gpu_capture
from voxling.win.capture import MASK_RGB

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows screen capture")
DISPLAY = Display(id=1, x=0, y=0, width=320, height=200, primary=True)
BLUE = (40, 90, 170)


def _bgrx(img: Image.Image) -> bytes:
    b, g, r = (img.getchannel(c) for c in "BGR")
    return Image.merge("RGBA", (b, g, r, Image.new("L", img.size, 255))).tobytes()


def _screen(colour=BLUE) -> Image.Image:
    img = Image.new("RGB", (DISPLAY.width, DISPLAY.height), colour)
    img.paste((250, 250, 250), (100, 60, 220, 140))  # "a password field"
    return img


class FakeGpu:
    """Stands in for WgcCapture / DxgiCapture: crops a made-up screen."""

    def __init__(self, name="dxgi", screen=None, *, fail=None, fresh=True, dirty=None):
        self.name = name
        self.screen = screen or _screen()
        self.fail = fail
        self.fresh = fresh
        self.dirty = dirty
        self.calls: list[tuple] = []
        self.closed = False
        self.borderless = None
        self.needs_borderless = False

    def grab(self, display_rect, box, after=None, wait_ms=0):
        self.calls.append((display_rect, box, after, wait_ms))
        if self.fail is not None:
            raise self.fail
        x, y, w, h = box
        crop = self.screen.crop((x - display_rect[0], y - display_rect[1], x - display_rect[0] + w,
                                 y - display_rect[1] + h))
        return gpu_capture.Grabbed(_bgrx(crop), w, h, self.dirty, self.name, self.fresh)

    def close(self):
        self.closed = True


class FakeSession:
    """mss's grab, on a made-up screen (the GDI path)."""

    def __init__(self, screen):
        self.screen = screen
        self.grabs = 0

    def grab(self, region):
        self.grabs += 1
        x, y, w, h = region["left"], region["top"], region["width"], region["height"]
        return type("Shot", (), {"raw": _bgrx(self.screen.crop((x, y, x + w, y + h)))})()


@pytest.fixture
def cap(monkeypatch):
    """A ScreenCapture on a made-up display; its GDI copy is a FakeSession, the GPU one what a test sets."""
    c = capture.ScreenCapture()
    monkeypatch.setattr(c, "displays", lambda: [DISPLAY])
    monkeypatch.setattr(c, "cursor_pos", lambda: (10, 10))
    session = FakeSession(_screen((10, 120, 30)))  # GDI sees green: tells the two paths apart
    monkeypatch.setattr(c, "_session", lambda: session)
    monkeypatch.setattr(capture, "_api", lambda: None)
    monkeypatch.setattr(capture, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(capture, "_own_changed", {})
    monkeypatch.setattr(capture, "_own_hidden_rects", [])
    monkeypatch.setattr(capture, "_own_depth", 0)
    c.gdi = session
    yield c
    capture._gpu.reset()


def use_gpu(monkeypatch, gpu, choice="dxgi"):
    monkeypatch.setattr(capture, "_backend_choice", choice)
    capture._gpu.reset()
    capture._gpu.gpu = gpu


def _picture(frame: Frame) -> Image.Image:
    return frame.image if frame.image is not None else Image.open(io.BytesIO(frame.jpeg)).convert("RGB")


def _near(px, colour, tol=24):
    return all(abs(a - b) <= tol for a, b in zip(px, colour))


# --------------------------------------------------------------------------- choosing a backend


def test_the_setting_and_its_choices():
    assert config.Settings().capture_backend == "auto"
    assert config.CHOICES["capture_backend"] == capture.CAPTURE_BACKENDS


@pytest.mark.parametrize("choice,build,order", [
    ("gdi", 22631, []),
    ("dxgi", 19045, ["dxgi"]),
    ("wgc", 19045, ["wgc", "dxgi"]),
    ("auto", 19045, ["dxgi"]),  # Windows 10: WGC's yellow border cannot be hidden
    ("auto", 22631, ["wgc", "dxgi"]),
])
def test_backend_order(monkeypatch, choice, build, order):
    monkeypatch.setattr(capture, "_windows_build", lambda: build)
    assert capture._gpu_order(choice) == order


def test_an_unknown_setting_is_auto():
    capture.set_capture_backend("nonsense")
    assert capture.capture_backend() == "auto"
    capture.set_capture_backend("gdi")


@windows_only
def test_gdi_setting_never_makes_a_gpu_backend(cap, monkeypatch):
    made = []
    monkeypatch.setattr(gpu_capture, "DxgiCapture", lambda: made.append(1))
    frame = cap.grab(DISPLAY, max_edge=320)
    assert frame.backend == "gdi" and not made and cap.gdi.grabs == 1


# --------------------------------------------------------------------------- the masks on every path


@windows_only
@pytest.mark.parametrize("backend", ["wgc", "dxgi", "gdi"])
def test_password_fields_and_the_shared_window_are_masked_on_every_backend(cap, monkeypatch, backend):
    if backend != "gdi":
        use_gpu(monkeypatch, FakeGpu(backend))
    blank = [(100, 60, 120, 80)]
    keep = [(0, 0, 200, 200)]
    frame = cap.grab(DISPLAY, max_edge=320, quality=95, keep=keep, blank=blank)
    assert frame.backend == backend
    img = _picture(frame)
    assert _near(img.getpixel((150, 100)), MASK_RGB), "the password field is painted over"
    assert _near(img.getpixel((260, 30)), MASK_RGB), "outside the shared window is masked"
    seen = img.getpixel((40, 30))
    assert _near(seen, BLUE if backend != "gdi" else (10, 120, 30)), "the rest shows what that backend saw"
    pixels = cap.grab_image(DISPLAY, keep=keep, blank=blank)
    assert pixels.jpeg == b"" and pixels.backend == backend
    assert pixels.image.getpixel((150, 100)) == MASK_RGB and pixels.image.getpixel((260, 30)) == MASK_RGB


@windows_only
@pytest.mark.parametrize("backend", ["wgc", "dxgi", "gdi"])
def test_the_scoped_paths_mask_on_every_backend(cap, monkeypatch, backend):
    """ScopedCapture's grab, grab_image and region_grabber all paint the secret areas, whatever copied the screen."""
    from voxling.win.scoped import ScopedCapture

    if backend != "gdi":
        use_gpu(monkeypatch, FakeGpu(backend))

    class Secrets:
        def lookup(self, region):
            return [(100, 60, 120, 80)], False

        def areas(self, region):
            return [(100, 60, 120, 80)]

        def moved(self, frame, reused):
            return False

        def forget(self):
            pass

    scoped = ScopedCapture(cap, None, Secrets())
    assert _near(_picture(scoped.grab(DISPLAY, max_edge=320, quality=95)).getpixel((150, 100)), MASK_RGB)
    assert scoped.grab_image(DISPLAY).image.getpixel((150, 100)) == MASK_RGB
    crop = scoped.region_grabber()((90, 50, 100, 60), 1)
    assert crop.getpixel((30, 30)) == MASK_RGB


@windows_only
def test_a_crop_spanning_no_single_display_goes_through_gdi(cap, monkeypatch):
    gpu = FakeGpu("dxgi")
    use_gpu(monkeypatch, gpu)
    raw = cap._grab_raw(Display(id=0, x=300, y=10, width=100, height=20))  # past the display's right edge
    assert not gpu.calls and cap.gdi.grabs == 1 and len(raw) == 100 * 20 * 4


# --------------------------------------------------------------------------- falling back


@windows_only
def test_a_failing_gpu_falls_back_to_gdi_logged_once_then_is_dropped(cap, monkeypatch, caplog):
    gpu = FakeGpu("dxgi", fail=gpu_capture.GpuCaptureError("access lost"))
    use_gpu(monkeypatch, gpu)
    caplog.set_level(logging.WARNING, "voxling.capture")
    for _ in range(capture.GPU_FAILS):
        assert cap.grab(DISPLAY, max_edge=320).backend == "gdi"
    assert len([r for r in caplog.records if "failed" in r.getMessage()]) == 1
    assert gpu.closed and capture._gpu.gpu is None
    assert capture._gpu.backend() is None, "not made again at once"
    assert capture._gpu.retry_at > time.monotonic()


@windows_only
def test_an_idle_display_with_no_picture_yet_is_one_gdi_grab_not_a_failure(cap, monkeypatch, caplog):
    gpu = FakeGpu("dxgi", fail=gpu_capture.NoPictureYet("nothing drawn"))
    use_gpu(monkeypatch, gpu)
    caplog.set_level(logging.WARNING, "voxling.capture")
    for _ in range(5):
        assert cap.grab(DISPLAY, max_edge=320).backend == "gdi"
    assert capture._gpu.gpu is gpu and not caplog.records


class EmptyGpu(FakeGpu):
    """A backend whose texture no frame was copied into: every byte zero."""

    def grab(self, display_rect, box, after=None, wait_ms=0):
        self.calls.append((display_rect, box, after, wait_ms))
        return gpu_capture.Grabbed(bytes(box[2] * box[3] * 4), box[2], box[3], None, self.name, True)


def test_an_empty_picture_is_told_from_a_black_screen():
    assert gpu_capture.is_empty(b"")
    assert gpu_capture.is_empty(bytes(320 * 200 * 4))
    assert not gpu_capture.is_empty(b"\0\0\0\xff" * (320 * 200)), "a black screen is opaque"
    assert not gpu_capture.is_empty(b"\0\0\0\xff"), "a single pixel"


@windows_only
@pytest.mark.parametrize("how", ["grab", "grab_image"])
def test_an_empty_gpu_picture_never_goes_out_gdi_does_logged_once(cap, monkeypatch, caplog, how):
    gpu = EmptyGpu("dxgi")
    use_gpu(monkeypatch, gpu)
    caplog.set_level(logging.WARNING, "voxling.capture")
    for _ in range(capture.GPU_FAILS):
        frame = getattr(cap, how)(DISPLAY, max_edge=320) if how == "grab" else cap.grab_image(DISPLAY)
        assert frame.backend == "gdi"
        assert _near(_picture(frame).getpixel((10, 10)), (10, 120, 30)), "GDI's picture, not black"
    assert gpu.calls, "the GPU was asked"
    assert len([r for r in caplog.records if "empty picture" in r.getMessage()]) == 1
    assert capture._gpu.gpu is None, "a backend that keeps giving nothing is dropped for a while"


class _Dupl:
    """IDXGIOutputDuplication handing over the frame a new duplication starts with (LastPresentTime 0)."""

    def __init__(self):
        self.released = 0

    def AcquireNextFrame(self, _timeout, info, _resource):
        info._obj.LastPresentTime = 0
        info._obj.AccumulatedFrames = 0

    def ReleaseFrame(self):
        self.released += 1


class _NoCopy:
    def __init__(self):
        self.c = gpu_capture._com()

    def copy(self, *_a):
        raise AssertionError("an empty desktop image was copied")

    read = copy


@windows_only
def test_the_frame_a_new_duplication_starts_with_is_not_a_picture():
    out = gpu_capture._DxgiOutput.__new__(gpu_capture._DxgiOutput)
    out.gpu, out.dupl, out.rect = _NoCopy(), _Dupl(), (0, 0, 320, 200)
    out.have = out.waited = False
    out.present = out.changed_at = 0
    out.changed = []
    out.protected = False
    assert out.pump(0) is False
    with pytest.raises(gpu_capture.NoPictureYet):
        out.grab((0, 0, 320, 200), None, 0)
    assert not out.have and out.dupl.released >= 2


class _Stamp:
    def total_seconds(self):
        return 10 ** 7  # far ahead of now, as a frame's "time it is meant to be shown" can be


@windows_only
def test_a_wgc_frame_is_dated_when_it_arrives_not_when_it_is_meant_to_be_shown():
    import threading

    src = gpu_capture._WgcSource.__new__(gpu_capture._WgcSource)
    src._cond = threading.Condition()
    src._latest = src._in_use = None
    src.present = src.changed_at = src.frames = 0
    frame = type("F", (), {"system_relative_time": _Stamp(), "close": lambda self: None})()
    pool = type("P", (), {"try_get_next_frame": lambda self: frame})()
    before = gpu_capture.qpc()
    src._arrived(pool, None)
    assert before <= src.present <= gpu_capture.qpc()
    assert src._latest is frame and src.frames == 1


def test_doctor_notices_a_black_picture():
    from voxling import doctor

    black = Frame(jpeg=b"", width=8, height=8, region=(0, 0, 8, 8), display_id=1, seq=1, t=0.0,
                  thumb=bytes(Frame.THUMB_W * Frame.THUMB_H))
    assert doctor.picture_is_black(black)
    lit = Frame(jpeg=b"", width=8, height=8, region=(0, 0, 8, 8), display_id=1, seq=1, t=0.0,
                thumb=bytes(Frame.THUMB_W * Frame.THUMB_H - 1) + b"\x80")
    assert not doctor.picture_is_black(lit)
    assert not doctor.picture_is_black(Frame(jpeg=b"", width=8, height=8, region=(0, 0, 8, 8), display_id=1,
                                             seq=1, t=0.0))


@windows_only
def test_a_backend_that_cannot_be_made_is_skipped_and_said_once(cap, monkeypatch, caplog):
    monkeypatch.setattr(capture, "_backend_choice", "wgc")
    capture._gpu.reset()

    def no_wgc():
        raise gpu_capture.GpuCaptureError("Windows Graphics Capture is not available")

    dxgi = FakeGpu("dxgi")
    monkeypatch.setattr(gpu_capture, "WgcCapture", no_wgc)
    monkeypatch.setattr(gpu_capture, "DxgiCapture", lambda: dxgi)
    caplog.set_level(logging.WARNING, "voxling.capture")
    assert cap.grab(DISPLAY, max_edge=320).backend == "dxgi"
    assert cap.grab(DISPLAY, max_edge=320).backend == "dxgi"
    assert len([r for r in caplog.records if "not available" in r.getMessage()]) == 1


@windows_only
def test_auto_leaves_wgc_when_its_border_cannot_be_hidden(cap, monkeypatch):
    wgc = FakeGpu("wgc")
    wgc.needs_borderless, wgc.borderless = True, False
    use_gpu(monkeypatch, wgc, choice="auto")
    dxgi = FakeGpu("dxgi")
    monkeypatch.setattr(gpu_capture, "DxgiCapture", lambda: dxgi)
    monkeypatch.setattr(capture, "_windows_build", lambda: 22631)
    cap.grab(DISPLAY, max_edge=320)
    assert wgc.closed and "wgc" in capture._gpu.tried
    assert cap.grab(DISPLAY, max_edge=320).backend == "dxgi"


# --------------------------------------------------------------------------- Voxling's own windows


class FakeAffinity:
    """user32's window calls for two windows of this process at known places."""

    voxling_pid = 7

    def __init__(self, rects):
        self.rects = rects
        self.affinity = {h: capture.WDA_NONE for h in rects}

    def EnumWindows(self, proc, _lparam):
        for h in self.rects:
            proc(h, 0)
        return 1

    def voxling_enum_windows_proc(self, fn):
        return fn

    def GetWindowThreadProcessId(self, hwnd, pid):
        pid._obj.value = self.voxling_pid
        return 1

    def IsWindowVisible(self, hwnd):
        return 1

    def GetWindowDisplayAffinity(self, hwnd, value):
        value._obj.value = self.affinity[hwnd]
        return 1

    def SetWindowDisplayAffinity(self, hwnd, value):
        self.affinity[hwnd] = value
        return 1

    def GetWindowRect(self, hwnd, rc):
        x, y, w, h = self.rects[hwnd]
        r = rc._obj
        r.left, r.top, r.right, r.bottom = x, y, x + w, y + h
        return 1


@windows_only
@pytest.mark.parametrize("where,waits", [((250, 150, 40, 30), True), ((2000, 150, 40, 30), False)])
def test_a_gpu_grab_waits_for_a_picture_without_voxling_only_where_voxling_is(cap, monkeypatch, where, waits):
    fake = FakeAffinity({501: where})
    monkeypatch.setattr(capture, "_affinity_api", lambda: fake)
    monkeypatch.setattr(capture, "_own_shown", True)
    gpu = FakeGpu("dxgi")
    use_gpu(monkeypatch, gpu)
    cap.grab(DISPLAY, max_edge=320)
    _rect, _box, after, wait_ms = gpu.calls[-1]
    assert (after is not None) is waits
    assert wait_ms == (capture.FRESH_WAIT_MS if waits else 0)
    assert fake.affinity[501] == capture.WDA_NONE, "shown again after the grab"


@windows_only
def test_a_picture_that_may_still_show_voxling_is_taken_again_through_gdi(cap, monkeypatch):
    gpu = FakeGpu("dxgi", fresh=False)
    use_gpu(monkeypatch, gpu)
    before = capture._gpu.stale_fallbacks
    frame = cap.grab(DISPLAY, max_edge=320)
    assert frame.backend == "gdi" and cap.gdi.grabs == 1
    assert capture._gpu.stale_fallbacks == before + 1


class _Hidden:
    """own_windows_hidden() with Voxling's windows just left out at ``rects``."""

    def __init__(self, rects):
        self.rects = rects

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def fresh_after(self, _rect):
        return 1

    def rects_in(self, _rect):
        return self.rects


@windows_only
@pytest.mark.parametrize("backend", ["wgc", "dxgi"])
def test_voxlings_places_in_a_gpu_picture_are_copied_again_through_gdi(cap, monkeypatch, backend):
    """The compositor leaves a window out a frame or two late, so a "fresh" GPU picture can still
    show it; GDI leaves it out at once. Where Voxling's windows are, the picture is GDI's."""
    monkeypatch.setattr(capture, "own_windows_hidden", lambda: _Hidden([(20, 20, 40, 30)]))
    use_gpu(monkeypatch, FakeGpu(backend), backend)
    before = capture._gpu.covered
    frame = cap.grab_image(DISPLAY)
    assert frame.backend == backend
    assert _near(frame.image.getpixel((30, 30)), (10, 120, 30)), "GDI's pixels where Voxling's window is"
    assert _near(frame.image.getpixel((5, 5)), BLUE) and _near(frame.image.getpixel((70, 30)), BLUE), "GPU elsewhere"
    assert capture._gpu.covered == before + 1


@windows_only
def test_no_cover_and_no_gdi_where_voxling_is_not(cap, monkeypatch):
    monkeypatch.setattr(capture, "own_windows_hidden", lambda: _Hidden([]))
    use_gpu(monkeypatch, FakeGpu("wgc"), "wgc")
    frame = cap.grab_image(DISPLAY)
    assert frame.backend == "wgc" and cap.gdi.grabs == 0
    assert _near(frame.image.getpixel((30, 30)), BLUE)


class _FailsSmall(FakeSession):
    def grab(self, region):
        if region["width"] < DISPLAY.width:
            raise OSError("BitBlt failed")
        return super().grab(region)


@windows_only
def test_when_gdi_cannot_cover_voxlings_place_the_whole_grab_is_gdi(cap, monkeypatch):
    session = _FailsSmall(_screen((10, 120, 30)))
    monkeypatch.setattr(cap, "_session", lambda: session)
    monkeypatch.setattr(capture, "own_windows_hidden", lambda: _Hidden([(20, 20, 40, 30)]))
    use_gpu(monkeypatch, FakeGpu("wgc"), "wgc")
    frame = cap.grab_image(DISPLAY)
    assert frame.backend == "gdi"
    assert _near(frame.image.getpixel((5, 5)), (10, 120, 30))


def test_voxlings_places_are_padded_for_shadows_and_clipped_to_the_display(monkeypatch):
    monkeypatch.setattr(capture, "_own_hidden_rects", [(300, 190, 50, 50), (100, 100, 10, 10), (900, 900, 5, 5)])
    assert capture._OwnWindowsHidden().rects_in((0, 0, 320, 200)) == [
        (300 - capture.OWN_PAD, 190 - capture.OWN_PAD, 20 + capture.OWN_PAD, 10 + capture.OWN_PAD),
        (100 - capture.OWN_PAD, 100 - capture.OWN_PAD, 10 + 2 * capture.OWN_PAD, 10 + 2 * capture.OWN_PAD),
    ]


@windows_only
def test_a_window_whose_place_cannot_be_read_counts_as_everywhere(cap, monkeypatch):
    fake = FakeAffinity({501: (250, 150, 40, 30)})
    fake.GetWindowRect = None  # an older stand-in, or a call that fails: every window still hidden
    monkeypatch.setattr(capture, "_affinity_api", lambda: fake)
    monkeypatch.setattr(capture, "_own_shown", True)
    gpu = FakeGpu("dxgi")
    use_gpu(monkeypatch, gpu)
    cap.grab(DISPLAY, max_edge=320)
    assert gpu.calls[-1][2] is not None


# --------------------------------------------------------------------------- what changed


def _frame(img: Image.Image, region=(0, 0, 640, 360)) -> Frame:
    from voxling.win.capture import change_grid, _thumb

    grid, size = change_grid(img)
    return Frame(jpeg=b"", width=img.width, height=img.height, region=region, thumb=_thumb(img), grid=grid,
                 grid_size=size)


def _desk() -> Image.Image:
    img = Image.new("RGB", (640, 360), (235, 235, 235))
    img.paste((30, 30, 30), (40, 40, 400, 48))  # a line of text
    return img


def test_a_blinking_caret_or_a_clock_digit_is_not_a_change():
    a = _desk()
    caret = a.copy()
    caret.paste((0, 0, 0), (300, 100, 302, 120))
    clock = a.copy()
    clock.paste((0, 0, 0), (600, 340, 610, 352))
    for b in (caret, clock):
        assert frame_diff(_frame(a), _frame(b)) < 1.0
        assert not frame_changed(_frame(a), _frame(b))


def test_a_small_real_change_counts_and_a_big_one_too():
    a = _desk()
    word = a.copy()
    word.paste((0, 0, 0), (40, 60, 100, 72))  # a typed word: 60 px wide
    assert frame_diff(_frame(a), _frame(word)) < 1.0, "the thumbnail alone would miss it"
    assert frame_changed(_frame(a), _frame(word))
    dialog = a.copy()
    dialog.paste((90, 140, 220), (200, 100, 500, 300))
    assert frame_changed(_frame(a), _frame(dialog))


def test_many_small_changes_at_once_count():
    a = _desk()
    table = a.copy()
    for i in range(7):
        table.paste((0, 0, 0), (60 + i * 70, 200, 66 + i * 70, 210))
    assert frame_changed(_frame(a), _frame(table))


def test_frames_without_grids_fall_back_to_the_thumbnail():
    a, b = _frame(_desk()), _frame(_desk())
    a.grid = None
    assert not frame_changed(a, b)
    assert frame_changed(None, b)


def test_grid_rects_are_screen_px():
    a = _desk()
    b = a.copy()
    b.paste((0, 0, 0), (320, 180, 340, 190))
    rects = grid_rects(_frame(a, (1000, 500, 1280, 720)), _frame(b, (1000, 500, 1280, 720)))
    assert len(rects) == 1
    x, y, w, h = rects[0]
    # frame px 320..340 x 180..190 at 2x: screen 1640..1680 x 860..880, rounded out to grid cells
    assert x <= 1640 and y <= 860 and x + w >= 1680 and y + h >= 880
    assert w <= 3 * GRID_CELL * 2 and h <= 3 * GRID_CELL * 2


@windows_only
def test_frames_say_what_changed_since_the_last_grab(cap, monkeypatch):
    first = cap.grab(DISPLAY, max_edge=320)
    assert first.grid and first.grid_size == (40, 25) and first.dirty is None
    cap.gdi.screen.paste((0, 0, 0), (20, 20, 60, 40))
    second = cap.grab(DISPLAY, max_edge=320)
    assert second.dirty and all(x <= 20 and y <= 20 and x + w >= 60 and y + h >= 40 for x, y, w, h in second.dirty)
    gpu = FakeGpu("dxgi", dirty=[(5, 5, 10, 10)])
    use_gpu(monkeypatch, gpu)
    assert cap.grab(DISPLAY, max_edge=320).dirty == ((5, 5, 10, 10),), "Desktop Duplication's own rects"


def test_dxgi_change_rects_ignore_voxlings_windows_and_other_places():
    area, own = (0, 0, 500, 500), [(400, 400, 100, 100)]
    assert not gpu_capture._counts([(410, 410, 20, 20)], area, own), "the orb moving"
    assert not gpu_capture._counts([(900, 900, 20, 20)], area, own), "somewhere else"
    assert gpu_capture._counts([(10, 10, 20, 20)], area, own)
    assert len(gpu_capture.fold_rects([(i, 0, 1, 1) for i in range(100)])) == 1


# --------------------------------------------------------------------------- the screen worker


class PixelCapture:
    """A capture that gives pixels (grab_image) and says when the screen changes."""

    def __init__(self, changes=(None,)):
        self.changes = list(changes)
        self.images = 0
        self.jpegs = 0
        self.order: list[str] = []

    def displays(self):
        return [DISPLAY]

    def display_at(self, x, y):
        return DISPLAY

    def grab_image(self, display=None):
        self.order.append("capture")
        time.sleep(0.05)
        self.images += 1
        return Frame(jpeg=b"", width=320, height=200, region=DISPLAY.rect, display_id=1, seq=9, t=1.0,
                     image=_screen())

    def grab(self, *a, **k):
        self.jpegs += 1
        raise AssertionError("no JPEG made and decoded again")

    def wait_change(self, area, since, timeout_s):
        value = self.changes.pop(0) if self.changes else False
        if value is False:
            time.sleep(timeout_s)
        return value


class SlowElements:
    def __init__(self, order):
        self.order = order

    def snapshot(self, frame, hwnd=None, limit=120):
        self.order.append("controls")
        time.sleep(0.05)
        from voxling.core.types import ElementTable

        return ElementTable(frame_seq=frame.seq)


def _worker(capture_):
    from voxling.brain.screen_worker import ScreenWorker

    w = ScreenWorker.__new__(ScreenWorker)
    w.capture = capture_
    w.elements = SlowElements(capture_.order)
    return w


def test_the_worker_takes_the_pixels_and_reads_the_controls_meanwhile():
    from voxling.core.types import WindowInfo

    cap_ = PixelCapture()
    worker = _worker(cap_)
    win = WindowInfo(hwnd=5, title="t", rect=(50, 20, 200, 150))
    # The capture and the reading of the controls each wait for the other to be under way: one after the other never is.
    both = threading.Barrier(2, timeout=10)
    met: list[str] = []
    for owner, name in ((cap_, "grab_image"), (worker.elements, "snapshot")):
        def meet(*a, _real=getattr(owner, name), _name=name, **kw):
            both.wait()
            met.append(_name)
            return _real(*a, **kw)

        setattr(owner, name, meet)
    t0 = time.perf_counter()
    shot = asyncio.run(worker.shoot(win))
    took = time.perf_counter() - t0
    assert cap_.images == 1 and cap_.jpegs == 0
    assert shot.frame.region == (50, 20, 200, 150) and shot.image.size == (200, 150)
    assert shot.frame.seq == 9 and shot.table.frame_seq == 9
    assert shot.png.startswith(b"\x89PNG")
    assert sorted(met) == ["grab_image", "snapshot"] and took < 5.0, "the capture and the controls ran side by side"


def test_settle_ends_once_the_window_changed_and_held_still(monkeypatch):
    from voxling.brain import screen_worker

    worker = _worker(PixelCapture(changes=[True, False]))
    shot = type("S", (), {"frame": Frame(jpeg=b"", width=10, height=10, region=(0, 0, 100, 100))})()
    t0 = time.perf_counter()
    asyncio.run(worker._settle(shot, time.monotonic()))
    took = time.perf_counter() - t0
    assert screen_worker.SETTLE_QUIET_S - 0.01 <= took < screen_worker.SETTLE_S - 0.1


def test_settle_waits_the_whole_cap_when_the_capture_cannot_tell(monkeypatch):
    from voxling.brain import screen_worker

    monkeypatch.setattr(screen_worker, "SETTLE_S", 0.12)
    worker = _worker(PixelCapture(changes=[None]))
    shot = type("S", (), {"frame": Frame(jpeg=b"", width=10, height=10, region=(0, 0, 100, 100))})()
    t0 = time.perf_counter()
    asyncio.run(worker._settle(shot, time.monotonic()))
    assert time.perf_counter() - t0 >= 0.09  # 0.12 less two ticks of Windows' 15.6 ms clock


# --------------------------------------------------------------------------- the real compositor
# Only the areas of windows these tests open are compared, as pixel colours; nothing is kept.


def _locked() -> bool:
    from voxling.ui import glass_hub

    try:
        return bool(glass_hub._session_locked())
    except Exception:  # noqa: BLE001
        return False


desktop = [pytest.mark.desktop, windows_only]
WANT = (200, 30, 160)


def _mean(raw: bytes, w: int, h: int) -> tuple[int, int, int]:
    from PIL import ImageStat

    img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
    r, g, b = (int(v) for v in ImageStat.Stat(img).mean)
    return r, g, b


@pytest.fixture
def other_process_flip_window():
    """A flip-model Direct3D window of another process (so it is not one of "Voxling's" windows)."""
    if _locked():
        pytest.skip("the session is locked: Windows composes nothing to capture")
    real = capture.ScreenCapture()
    d = real.displays()[0]
    rect = (d.x + 120, d.y + 120, 360, 240)
    here = os.path.dirname(__file__)
    proc = subprocess.Popen([sys.executable, os.path.join(here, "flip_window.py"), *map(str, rect), *map(str, WANT),
                             "20"], stdout=subprocess.PIPE, text=True)
    try:
        if proc.stdout.readline().strip() != "ready":
            pytest.skip("the flip-model window did not open")
        time.sleep(0.3)
        yield d, rect
    finally:
        proc.kill()
        proc.wait(5)


@pytest.mark.desktop
@windows_only
@pytest.mark.parametrize("backend", ["dxgi", "wgc"])
def test_gpu_backends_see_a_flip_model_window(other_process_flip_window, backend):
    d, (x, y, w, h) = other_process_flip_window
    if backend == "wgc" and not gpu_capture.wgc_supported():
        pytest.skip("no Windows Graphics Capture here")
    gpu = gpu_capture.DxgiCapture() if backend == "dxgi" else gpu_capture.WgcCapture()
    try:
        box = (x + 40, y + 40, 100, 80)
        got = None
        for _ in range(10):  # Desktop Duplication hands over a picture once something is drawn
            try:
                got = gpu.grab(d.rect, box, wait_ms=100)
                break
            except gpu_capture.NoPictureYet:
                time.sleep(0.05)
        assert got is not None and got.backend == backend
        assert _near(_mean(got.raw, 100, 80), WANT, 12)
    finally:
        gpu.close()


@pytest.mark.desktop
@windows_only
def test_a_new_duplication_never_hands_over_an_empty_picture(other_process_flip_window):
    """Every look, screen-worker step or first live frame may be a new duplication's first grab."""
    d, (x, y, w, h) = other_process_flip_window
    box = (x + 40, y + 40, 100, 80)
    seen = 0
    for _ in range(5):
        gpu = gpu_capture.DxgiCapture()
        try:
            got = gpu.grab(d.rect, box, wait_ms=0)
        except gpu_capture.NoPictureYet:
            continue  # GDI takes that one
        finally:
            gpu.close()
        assert not gpu_capture.is_empty(got.raw), "an empty first picture"
        assert _near(_mean(got.raw, 100, 80), WANT, 12)
        seen += 1
    assert seen, "Desktop Duplication never gave a picture of a window that draws all the time"


@pytest.mark.desktop
@windows_only
def test_the_password_mask_paints_over_gpu_pixels_on_a_real_window(other_process_flip_window):
    d, (x, y, w, h) = other_process_flip_window
    capture.set_capture_backend("dxgi")
    real = capture.ScreenCapture()
    frame = real.grab_image(d, blank=[(x + 50, y + 50, 100, 60)])
    assert frame.backend in ("dxgi", "gdi")
    assert frame.image.getpixel((x - d.x + 100, y - d.y + 80)) == MASK_RGB
    assert _near(frame.image.getpixel((x - d.x + 300, y - d.y + 200)), WANT, 12)


@pytest.mark.desktop
@windows_only
@pytest.mark.parametrize("backend", ["dxgi", "wgc"])
@pytest.mark.parametrize("still", [False, True], ids=["moving", "still"])
def test_voxlings_own_window_is_never_in_a_gpu_picture(backend, still):
    """A window of this process stands for Voxling's: with "screenshots show Voxling" on, it is left out
    of every picture Voxling takes, on the GPU paths too, and is capturable again afterwards. Moving: the
    compositor is mid-frame when it is hidden. Still: hiding it is the only change on screen."""
    from tests.flip_window import FlipWindow

    if _locked():
        pytest.skip("the session is locked: Windows composes nothing to capture")
    if backend == "wgc" and not gpu_capture.wgc_supported():
        pytest.skip("no Windows Graphics Capture here")
    capture.set_own_windows_shown(True)
    capture.set_capture_backend(backend)
    real = capture.ScreenCapture()
    d = real.displays()[0]
    rect = (d.x + 160, d.y + 160, 300, 200)
    with FlipWindow(rect, WANT, animate=not still, still=still) as win:
        for i in range(12):
            time.sleep(0.01 * (i % 4))  # hides at different points of the compositor's frame
            frame = real.grab_image(d)
            assert frame.backend == backend, "a GPU picture, not GDI's"
            for dx, dy in ((150, 100), (2, 2), (297, 197)):
                px = frame.image.getpixel((rect[0] - d.x + dx, rect[1] - d.y + dy))
                # all three colours: a grey desktop is near WANT in red and blue
                assert not _near(px[:3], WANT, 40), f"Voxling's window is in its own picture ({frame.backend}): {px}"
        user32 = ctypes.windll.user32
        value = ctypes.c_uint(99)
        user32.GetWindowDisplayAffinity(ctypes.c_void_p(win.hwnd), ctypes.byref(value))
        assert value.value == capture.WDA_NONE
