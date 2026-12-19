"""Tests for voxling.win.dpi and voxling.win.capture.

The live tests only read the screen. One of them shows a small, topmost,
non-activating coloured window for about a second to check that windows
excluded from capture really are absent from frames.
"""
from __future__ import annotations

import ctypes
import io
import sys
import threading
import time
from ctypes import wintypes

import pytest

from voxling.core.types import CaptureBackend, Display, Frame, frame_diff
from voxling.win import capture, dpi
from voxling.win.capture import ScreenCapture, encode_bgrx, fit_size, nearest_display

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


# --------------------------------------------------------------------------- a tiny test window


class ColourWindow:
    """A small solid-colour popup owned by this process: topmost, never activated, not in the taskbar."""

    _registered: dict[str, object] = {}

    def __init__(self, x: int, y: int, w: int = 100, h: int = 100, rgb: tuple[int, int, int] = (255, 0, 255)):
        u = self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        g = ctypes.WinDLL("gdi32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HANDLE),
            ]

        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u.RegisterClassExW.restype = wintypes.ATOM
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, ctypes.c_void_p,
        ]
        u.CreateWindowExW.restype = wintypes.HWND
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.UpdateWindow.argtypes = [wintypes.HWND]
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowDisplayAffinity.restype = wintypes.BOOL
        g.CreateSolidBrush.argtypes = [wintypes.DWORD]
        g.CreateSolidBrush.restype = wintypes.HANDLE
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE

        hinst = k.GetModuleHandleW(None)
        class_name = "VoxlingTestWindow_%02x%02x%02x" % rgb
        if class_name not in ColourWindow._registered:
            proc = WNDPROC(lambda hwnd, msg, wp, lp: u.DefWindowProcW(hwnd, msg, wp, lp))
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = proc
            wc.hInstance = hinst
            wc.hbrBackground = g.CreateSolidBrush(rgb[0] | (rgb[1] << 8) | (rgb[2] << 16))
            wc.lpszClassName = class_name
            if not u.RegisterClassExW(ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())
            ColourWindow._registered[class_name] = (proc, wc)  # keep the callback alive
        WS_POPUP = 0x80000000
        WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x08000000
        self.rect = (x, y, w, h)
        self.hwnd = u.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, class_name, "voxling test window", WS_POPUP,
            x, y, w, h, None, None, hinst, None,
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        u.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
        u.UpdateWindow(self.hwnd)
        self.pump(0.2)

    def pump(self, seconds: float = 0.15) -> None:
        """Process this thread's messages for a while (lets the window paint and DWM catch up)."""
        msg = wintypes.MSG()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                self.user32.TranslateMessage(ctypes.byref(msg))
                self.user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.01)

    def affinity(self) -> int:
        value = wintypes.DWORD(0xFFFF)
        self.user32.GetWindowDisplayAffinity(self.hwnd, ctypes.byref(value))
        return value.value

    def close(self) -> None:
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.pump(0.05)

    def __enter__(self) -> "ColourWindow":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _decode(frame: Frame):
    from PIL import Image

    return Image.open(io.BytesIO(frame.jpeg)).convert("RGB")


def _mean_colour(frame: Frame, screen_rect) -> tuple[float, float, float]:
    """Mean RGB of the middle of a screen rectangle as it appears in a frame."""
    x, y, w, h = screen_rect
    fx0, fy0 = frame.from_screen(x + w * 0.3, y + h * 0.3)
    fx1, fy1 = frame.from_screen(x + w * 0.7, y + h * 0.7)
    crop = _decode(frame).crop((fx0, fy0, max(fx0 + 1, fx1), max(fy0 + 1, fy1)))
    from PIL import Image

    return crop.resize((1, 1), Image.BOX).getpixel((0, 0))


def _is_magenta(rgb) -> bool:
    r, g, b = rgb
    return r > 200 and g < 70 and b > 200


# --------------------------------------------------------------------------- pure helpers


def test_fit_size_never_upscales():
    assert fit_size(2560, 1440, 1280) == (1280, 720)
    assert fit_size(1920, 1080, 1280) == (1280, 720)
    assert fit_size(1080, 1920, 1280) == (720, 1280)
    assert fit_size(800, 600, 1280) == (800, 600)
    assert fit_size(3440, 1440, 1280) == (1280, 536)
    assert fit_size(1280, 720, 1280) == (1280, 720)
    assert fit_size(5000, 3, 100) == (100, 1)


def test_nearest_display_handles_gaps_and_negative_origins():
    primary = Display(id=1, x=0, y=0, width=2560, height=1440, primary=True)
    left = Display(id=2, x=-1920, y=0, width=1920, height=1080)
    ds = [primary, left]
    assert nearest_display(ds, 10, 10) is primary
    assert nearest_display(ds, -1, 500) is left
    assert nearest_display(ds, -1920, 0) is left
    assert nearest_display(ds, 2559, 1439) is primary
    # Below the smaller display there is a gap: the nearest display wins.
    assert nearest_display(ds, -1000, 1300) is left
    assert nearest_display(ds, -50, 1400) is primary
    assert nearest_display(ds, 99999, 0) is primary
    assert nearest_display(ds, -99999, -5) is left
    with pytest.raises(capture.CaptureError):
        nearest_display([], 0, 0)


def _solid(width: int, height: int, b: int, g: int, r: int) -> bytearray:
    return bytearray(bytes((b, g, r, 0)) * (width * height))


@pytest.mark.parametrize(
    "size, expected",
    [((2560, 1440), (1280, 720)), ((1920, 1080), (1280, 720)), ((800, 600), (800, 600)), ((3440, 1440), (1280, 536))],
)
def test_encode_sizes_and_channel_order(size, expected):
    from PIL import Image

    w, h = size
    jpeg, fw, fh, thumb = encode_bgrx(_solid(w, h, b=10, g=120, r=250), w, h, max_edge=1280, quality=80)
    assert (fw, fh) == expected
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG" and img.size == expected
    r, g, b = img.convert("RGB").getpixel((fw // 2, fh // 2))
    assert abs(r - 250) < 12 and abs(g - 120) < 12 and abs(b - 10) < 12  # BGRX became RGB, not BGR
    assert len(thumb) == Frame.THUMB_W * Frame.THUMB_H
    luma = 0.299 * 250 + 0.587 * 120 + 0.114 * 10
    assert all(abs(v - luma) < 6 for v in thumb)


def test_encode_thumb_follows_the_picture():
    w, h = 640, 360
    raw = bytearray(w * h * 4)
    for y in range(h):  # left half white, right half black
        row = y * w * 4
        raw[row: row + (w // 2) * 4] = b"\xff\xff\xff\x00" * (w // 2)
    _jpeg, fw, fh, thumb = encode_bgrx(raw, w, h, max_edge=1280, quality=70)
    assert (fw, fh) == (w, h)
    tw = Frame.THUMB_W
    assert thumb[5] > 240 and thumb[tw - 5] < 15
    assert thumb[tw * 20 + 5] > 240 and thumb[tw * 20 + tw - 5] < 15


def test_encode_rejects_short_buffer():
    with pytest.raises(capture.CaptureError):
        encode_bgrx(bytearray(10), 100, 100)


def test_modules_import_and_noop_off_windows():
    dpi.ensure_dpi_aware()  # idempotent, never raises
    dpi.ensure_dpi_aware()
    assert isinstance(ScreenCapture(), CaptureBackend)


# --------------------------------------------------------------------------- live, read-only


@windows_only
def test_dpi_awareness_gives_physical_pixels():
    dpi.ensure_dpi_aware()
    assert dpi.is_per_monitor_aware()
    done = []
    t = threading.Thread(target=lambda: (dpi.ensure_dpi_aware(), done.append(dpi.is_per_monitor_aware())))
    t.start()
    t.join()
    assert done == [True]


@windows_only
@pytest.mark.desktop
def test_displays_are_listed_primary_first():
    cap = ScreenCapture()
    ds = cap.displays()
    assert ds and ds[0].primary
    assert sum(d.primary for d in ds) == 1
    assert (ds[0].x, ds[0].y) == (0, 0)
    assert len({d.id for d in ds}) == len(ds)
    for d in ds:
        assert d.width > 0 and d.height > 0
        assert d.name.upper().startswith("\\\\.\\DISPLAY")
        assert 0.5 <= d.scale <= 5.0
        assert cap.display_at(d.x + d.width // 2, d.y + d.height // 2) == d
    assert cap.displays() == ds  # stable ids and order
    # A point far outside every display still resolves to one.
    assert cap.display_at(10**6, 10**6) in ds


@windows_only
def test_monitor_scale_of_bad_handle_is_one():
    assert dpi.monitor_scale(0) == 1.0


@windows_only
@pytest.mark.desktop
def test_cursor_position_is_on_or_near_a_display():
    cap = ScreenCapture()
    x, y = cap.cursor_pos()
    d = cap.display_at(x, y)
    assert d.x - 2 <= x <= d.x + d.width + 2 and d.y - 2 <= y <= d.y + d.height + 2


@windows_only
@pytest.mark.desktop
def test_grab_fills_every_frame_field():
    cap = ScreenCapture()
    before = time.monotonic()
    for d in cap.displays():
        f = cap.grab(d, max_edge=1280, quality=70)
        assert f.region == d.rect and f.display_id == d.id
        assert max(f.width, f.height) <= 1280
        assert (f.width, f.height) == fit_size(d.width, d.height, 1280)
        assert _decode(f).size == (f.width, f.height)
        assert f.thumb is not None and len(f.thumb) == Frame.THUMB_W * Frame.THUMB_H
        assert before <= f.t <= time.monotonic()
        # Frame px map back into the display (interior points; see the report
        # about Frame.to_screen truncating toward zero at negative coordinates).
        assert d.contains(*f.to_screen(1, 1))
        assert d.contains(*f.to_screen(f.width - 3, f.height - 3))
        assert f.from_screen(d.x + d.width // 2, d.y + d.height // 2) == (f.width // 2, f.height // 2)
    a = cap.grab(max_edge=640)
    b = cap.grab(max_edge=640)
    assert b.seq == a.seq + 1 and b.t >= a.t
    assert max(a.width, a.height) <= 640
    assert frame_diff(a, b) < 255.0  # comparable thumbnails
    small = cap.grab(cap.displays()[0], max_edge=100000)
    assert (small.width, small.height) == (cap.displays()[0].width, cap.displays()[0].height)  # never upscaled


@windows_only
@pytest.mark.desktop
def test_frame_size_predicts_the_grab_without_capturing():
    cap = ScreenCapture()
    for d in cap.displays():
        for edge in (1280, 640, 320):
            f = cap.grab(d, max_edge=edge)
            assert cap.frame_size(d, edge) == (f.width, f.height)


@windows_only
@pytest.mark.desktop
def test_grab_is_thread_safe():
    cap = ScreenCapture()
    display = cap.displays()[0]
    frames: list[Frame] = []
    errors: list[BaseException] = []

    def work():
        try:
            for _ in range(3):
                frames.append(cap.grab(display, max_edge=640))
            cap.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    assert len(frames) == 9 and len({f.seq for f in frames}) == 9
    assert cap._sessions == {}  # each thread released its capture buffers


@windows_only
@pytest.mark.desktop
def test_buffers_of_finished_threads_are_freed():
    cap = ScreenCapture()
    display = cap.displays()[0]
    t = threading.Thread(target=lambda: cap.grab(display, max_edge=320))  # never calls close()
    t.start()
    t.join(30)
    assert len(cap._sessions) == 1
    cap.grab(display, max_edge=320)  # a new thread's first grab sweeps the dead one
    assert list(cap._sessions) == [threading.get_ident()]
    cap.close()
    assert cap._sessions == {}


@windows_only
@pytest.mark.desktop
def test_excluded_window_is_absent_from_frames(monkeypatch):
    """SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) must be honoured by the capture method."""
    import contextlib

    from voxling.win.shell import WDA_EXCLUDEFROMCAPTURE, exclude_from_capture

    # Without the guard that hides this process's windows for each grab: this test window must show first.
    monkeypatch.setattr(capture, "own_windows_hidden", contextlib.nullcontext)
    dpi.ensure_dpi_aware()
    cap = ScreenCapture()
    primary = cap.displays()[0]
    x, y = primary.x + 90, primary.y + 90
    with ColourWindow(x, y, 100, 100, rgb=(255, 0, 255)) as win:
        visible = cap.grab(primary, max_edge=100000, quality=92)
        seen = _mean_colour(visible, win.rect)
        if not _is_magenta(seen):
            pytest.skip(f"the test window is covered by another topmost window (saw {seen})")

        assert exclude_from_capture(win.hwnd) is True
        win.pump(0.25)
        if win.affinity() != WDA_EXCLUDEFROMCAPTURE:
            pytest.skip("this Windows build only supports WDA_MONITOR (the window is captured as black)")
        hidden = cap.grab(primary, max_edge=100000, quality=92)
        gone = _mean_colour(hidden, win.rect)
        assert not _is_magenta(gone), f"the excluded window is still in the frame: {gone}"
        # It is absent, not blacked out... unless whatever is behind it happens to be black.
        behind_is_dark = max(gone) < 8
        if behind_is_dark:
            print("note: region behind the test window is black; cannot tell 'absent' from 'blacked out'")


@windows_only
@pytest.mark.desktop
def test_own_windows_absent_from_frames_but_not_screenshots(monkeypatch):
    """A window of this process (as Voxling's are) is left out of ScreenCapture's frames, yet a plain
    screen copy right after (what Snipping Tool, Win+Shift+S or PrintScreen make) shows it."""
    import mss

    monkeypatch.setattr(capture, "_own_shown", True)
    dpi.ensure_dpi_aware()
    cap = ScreenCapture()
    primary = cap.displays()[0]
    x, y = primary.x + 90, primary.y + 90
    with ColourWindow(x, y, 100, 100, rgb=(255, 0, 255)) as win:
        assert win.affinity() == capture.WDA_NONE, "not excluded from capture"
        region = {"left": x + 30, "top": y + 30, "width": 40, "height": 40}

        def screenshot():
            with (getattr(mss, "MSS", None) or mss.mss)() as sct:
                shot = sct.grab(region)
            from PIL import Image

            return Image.frombytes("RGB", shot.size, shot.rgb).resize((1, 1)).getpixel((0, 0))

        if not _is_magenta(screenshot()):
            pytest.skip("the test window is covered by another topmost window")
        frame = cap.grab(primary, max_edge=100000, quality=92)
        assert not _is_magenta(_mean_colour(frame, win.rect)), "Voxling's own frame shows its own window"
        assert win.affinity() == capture.WDA_NONE, "put back after the grab"
        assert _is_magenta(screenshot()), "the user's screenshot still shows it"
    cap.close()
