"""Screen capture: displays, the pointer position and JPEG frames.

Everything is in physical virtual-screen pixels ("screen px" in
``voxling.core.types``). The pixels come from the GPU where Windows allows it
(``voxling.win.gpu_capture``: Windows Graphics Capture, or DXGI Desktop
Duplication), which sees full-screen games and video players that GDI gives as
black; GDI (``mss``) is the fallback, for a grab the GPU path cannot serve or for
good when it fails (logged once). ``set_capture_backend`` picks the order
(Settings ``capture_backend``). Every path honours
``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``, and every path's pixels
go through the same masking (``encode_bgrx``: the shared window, hidden apps,
password fields) before anything is encoded.

Voxling's own windows are never in the pictures Voxling takes, but they are in the
user's own screenshots (Snipping Tool, Win+Shift+S, PrintScreen, recordings):

* By default ("Let screenshots show Voxling", ``set_own_windows_shown(True)``)
  the windows are capturable like any other. Every grab of Voxling's own
  (``ScreenCapture._grab_raw``: frames for the model, the resolver's crops, the
  screenshot skill) runs inside ``own_windows_hidden()``, which excludes the
  windows of this process that are showing for just the length of that grab
  (about 17 ms for a small area, 30-40 ms for a whole display) and puts them
  back. Measured on Windows 10 22H2: honoured by the very next BitBlt every
  time, 0.04 ms a call, from any thread, even while the UI thread is busy.
* With the setting off, every window is excluded all the time, as before
  (hidden from screen sharing too); ``own_windows_hidden()`` then finds them
  excluded already and changes nothing.

Before Windows 10 2004 there is no ``WDA_EXCLUDEFROMCAPTURE``: the fallback is
``WDA_MONITOR``, which shows the window as a black box in captures.

The GPU paths deliver pictures the compositor made, so after Voxling's windows are
left out the picture must be one composed after that (``own_windows_hidden``
records when, and where the windows were): the grab waits for it, up to
``FRESH_WAIT_MS``, and takes that grab through GDI when it does not come. With the
setting off nothing is toggled and nothing waits.

Each frame also carries a small grayscale change grid (``Frame.grid``) and the
rectangles that changed since the previous grab of that display (``Frame.dirty``:
Desktop Duplication's own dirty and moved rects, or the grids compared), so the
live frame gate can tell a blinking caret from a real change
(``voxling.core.types.frame_changed``).
"""
from __future__ import annotations

import ctypes
import io
import logging
import math
import re
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

from voxling.core.types import Display, Frame
from voxling.win.dpi import ensure_dpi_aware, monitor_scale

log = logging.getLogger("voxling.capture")

_MONITORINFOF_PRIMARY = 1
_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN, _SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 76, 77, 78, 79


class CaptureError(RuntimeError):
    """The screen could not be captured."""


class ScreenUnavailable(CaptureError):
    """Windows refused to copy the screen: usually the secure desktop (a UAC prompt, the lock screen)
    is showing. Expected and temporary; ``repeated`` is True when the last grab failed the same way,
    so a caller logging every frame can stay quiet."""

    def __init__(self, message: str, repeated: bool = False) -> None:
        super().__init__(message)
        self.repeated = repeated


class SecretsUnknown(CaptureError):
    """The controls of the window in front could not be read (an error, a time limit, web content not
    there yet), so whether it shows a password field is not known: no picture of the screen goes out
    (``voxling.win.secret_mask``). Temporary; ``repeated`` as for ``ScreenUnavailable``."""

    def __init__(self, message: str, repeated: bool = False) -> None:
        super().__init__(message)
        self.repeated = repeated


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_user32 = None
_MONITORENUMPROC = None


def _api():
    """user32 with prototypes set. Windows only."""
    global _user32, _MONITORENUMPROC
    if sys.platform != "win32":
        raise CaptureError("Screen capture needs Windows.")
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        _MONITORENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
        )
        u.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), _MONITORENUMPROC, wintypes.LPARAM]
        u.EnumDisplayMonitors.restype = wintypes.BOOL
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        _user32 = u
    return _user32


# --------------------------------------------------------------------------- Voxling's own windows

WDA_NONE = 0x00
WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+

_own_shown = True  # "Let screenshots show Voxling" (core.config.Settings.screenshots_show_voxling)
_own_lock = threading.Lock()
_own_depth = 0  # grabs in progress inside own_windows_hidden()
_own_changed: dict[int, int] = {}  # hwnd -> the affinity to put back when the last grab ends
_own_hidden_at = 0  # QPC time the windows in _own_changed were left out
_own_hidden_rects: list[tuple[int, int, int, int]] = []  # and where they were (screen px)
OWN_PAD = 16  # px around a window copied again with it (its shadow)
_affinity = None


def _affinity_api():
    """user32's window and affinity calls, prototyped once (HWNDs are pointer-sized)."""
    global _affinity
    if _affinity is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.voxling_enum_windows_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [u.voxling_enum_windows_proc, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowDisplayAffinity.restype = wintypes.BOOL
        u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        k.GetCurrentProcessId.restype = wintypes.DWORD
        u.voxling_pid = int(k.GetCurrentProcessId())
        _affinity = u
    return _affinity


def _window_rect(u, hwnd: int) -> tuple[int, int, int, int]:
    """Where a window is (screen px); the whole virtual screen when that cannot be read, so a GPU grab
    anywhere waits for a picture without it."""
    try:
        rc = wintypes.RECT()
        if u.GetWindowRect(hwnd, ctypes.byref(rc)):
            return (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top))
    except Exception:  # noqa: BLE001
        pass
    return (-(1 << 20), -(1 << 20), 1 << 21, 1 << 21)


def own_windows_shown() -> bool:
    """Do Voxling's windows show in screenshots (the user's, not Voxling's own)?"""
    return _own_shown


def _process_windows(u, visible_only: bool) -> list[int]:
    """This process's top-level windows (menus, tooltips and dialogs included)."""
    found: list[int] = []
    pid = wintypes.DWORD(0)

    def each(hwnd, _lparam):
        try:
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == u.voxling_pid and (not visible_only or u.IsWindowVisible(hwnd)):
                found.append(int(hwnd))
        except Exception:  # noqa: BLE001 - never let an exception cross the C callback
            pass
        return True

    u.EnumWindows(u.voxling_enum_windows_proc(each), 0)
    return found


def _get_affinity(u, hwnd: int) -> int | None:
    value = wintypes.DWORD(0)
    if not u.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
        return None
    return int(value.value)


def _exclude(u, hwnd: int) -> int | None:
    """Exclude one window from capture: the affinity it now has, or None."""
    if u.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return WDA_EXCLUDEFROMCAPTURE
    if u.SetWindowDisplayAffinity(hwnd, WDA_MONITOR):  # before Windows 10 2004: a black box
        return WDA_MONITOR
    return None


def apply_own_affinity(hwnd: int, api=None) -> int | None:
    """Give one of Voxling's windows the affinity the setting asks for; the affinity it now has
    (``WDA_NONE``, ``WDA_EXCLUDEFROMCAPTURE`` or ``WDA_MONITOR``), or None when it cannot be read.
    ``api``: a stand-in for user32 (tests)."""
    if sys.platform != "win32" or not hwnd:
        return None
    u = api if api is not None else _affinity_api()
    with _own_lock:
        current = _get_affinity(u, hwnd)
        if hwnd in _own_changed:
            # Excluded for a grab in progress: it gets the setting's value when the grab ends, and
            # that is the answer (a glass window must not take a moment's exclusion for "hidden").
            _own_changed[hwnd] = WDA_NONE if _own_shown else WDA_EXCLUDEFROMCAPTURE
            return _own_changed[hwnd]
        if _own_shown:
            if current == WDA_NONE:
                return WDA_NONE
            return WDA_NONE if u.SetWindowDisplayAffinity(hwnd, WDA_NONE) else current
        if current in (WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR):
            return current
        result = _exclude(u, hwnd)
        if result is None:
            log.warning("could not hide window %#x from capture (error %s)", hwnd, ctypes.get_last_error())
        return result


def set_own_windows_shown(shown: bool) -> None:
    """Apply "Let screenshots show Voxling" to every window this process has, open or not."""
    global _own_shown
    _own_shown = bool(shown)
    if sys.platform != "win32":
        return
    try:
        for hwnd in _process_windows(_affinity_api(), visible_only=False):
            apply_own_affinity(hwnd)
    except Exception:  # noqa: BLE001
        log.debug("could not apply the screenshot setting to every window", exc_info=True)


class _OwnWindowsHidden:
    """``with own_windows_hidden():`` Voxling's showing windows are left out of a grab made inside it.

    Nests and overlaps across threads: the first grab to start hides them, the
    last to end puts them back. Windows that were already excluded (the
    setting is off) are left alone. A window that opens during the grab is not
    in the list; it is one frame and it is Voxling's to show.
    """

    def __enter__(self) -> "_OwnWindowsHidden":
        global _own_depth, _own_hidden_at
        if sys.platform != "win32":
            return self
        try:
            u = _affinity_api()
            with _own_lock:
                _own_depth += 1
                if _own_depth == 1:
                    for hwnd in _process_windows(u, visible_only=True):
                        if _get_affinity(u, hwnd) == WDA_NONE and _exclude(u, hwnd) is not None:
                            _own_changed[hwnd] = WDA_NONE
                            _own_hidden_rects.append(_window_rect(u, hwnd))
                    if _own_changed:
                        from voxling.win.gpu_capture import qpc

                        _own_hidden_at = qpc()
        except Exception:  # noqa: BLE001 - a grab must still happen; the worst is Voxling in its own picture
            log.debug("could not hide Voxling's windows for a grab", exc_info=True)
        return self

    def fresh_after(self, rect) -> int | None:
        """The QPC time from which a composed picture of ``rect`` (screen px) is without Voxling's
        windows, when some were just left out there; None when any picture will do."""
        with _own_lock:
            if not _own_changed or not _own_hidden_at:
                return None
            x, y, w, h = rect
            for ox, oy, ow, oh in _own_hidden_rects:
                if ox < x + w and x < ox + ow and oy < y + h and y < oy + oh:
                    return _own_hidden_at
            return None

    def rects_in(self, rect) -> list[tuple[int, int, int, int]]:
        """Where in ``rect`` (screen px) Voxling's windows were just left out, a little wider for
        their shadows; clipped to ``rect``."""
        x, y, w, h = rect
        out = []
        with _own_lock:
            for ox, oy, ow, oh in _own_hidden_rects:
                x0, y0 = max(x, ox - OWN_PAD), max(y, oy - OWN_PAD)
                x1, y1 = min(x + w, ox + ow + OWN_PAD), min(y + h, oy + oh + OWN_PAD)
                if x1 > x0 and y1 > y0:
                    out.append((x0, y0, x1 - x0, y1 - y0))
        return out

    def __exit__(self, *_exc) -> None:
        global _own_depth
        if sys.platform != "win32":
            return
        try:
            u = _affinity_api()
            with _own_lock:
                _own_depth = max(0, _own_depth - 1)
                if _own_depth == 0:
                    for hwnd, value in _own_changed.items():
                        u.SetWindowDisplayAffinity(hwnd, value)
                    _own_changed.clear()
                    _own_hidden_rects.clear()
        except Exception:  # noqa: BLE001
            log.debug("could not show Voxling's windows again after a grab", exc_info=True)


def own_windows_hidden() -> _OwnWindowsHidden:
    return _OwnWindowsHidden()


# --------------------------------------------------------------------------- pure helpers


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """The size after scaling so the longest side is at most ``max_edge`` (never larger)."""
    longest = max(width, height)
    if max_edge <= 0 or longest <= max_edge:
        return max(1, width), max(1, height)
    scale = max_edge / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def nearest_display(displays: list[Display], sx: int, sy: int) -> Display:
    """The display containing the point, or the closest one when it is in a gap."""
    if not displays:
        raise CaptureError("Windows reported no displays.")
    best, best_d = displays[0], None
    for d in displays:
        if d.contains(sx, sy):
            return d
        dx = max(d.x - sx, 0, sx - (d.x + d.width - 1))
        dy = max(d.y - sy, 0, sy - (d.y + d.height - 1))
        dist = dx * dx + dy * dy
        if best_d is None or dist < best_d:
            best, best_d = d, dist
    return best


MASK_RGB = (38, 38, 42)  # what a masked part of the screen shows: a flat dark grey


def mask_image(img, keep, region, fill=MASK_RGB):
    """``img`` (PIL, showing the screen-px ``region``) with everything outside the ``keep`` rectangles
    (screen px) painted ``fill``. ``keep=None`` leaves it as it is; an empty list masks all of it."""
    if keep is None:
        return img
    from PIL import Image

    rx, ry, rw, rh = region
    sx, sy = img.width / max(1, rw), img.height / max(1, rh)
    out = Image.new(img.mode, img.size, fill if img.mode != "L" else fill[0])
    for kx, ky, kw, kh in keep:
        # Rounded to the nearest pixel, so pieces of one kept area meet without a seam.
        left, top = max(0, round((kx - rx) * sx)), max(0, round((ky - ry) * sy))
        right, bottom = min(img.width, round((kx + kw - rx) * sx)), min(img.height, round((ky + kh - ry) * sy))
        if right > left and bottom > top:
            out.paste(img.crop((left, top, right, bottom)), (left, top))
    return out


SECRET_PAD = 3  # screen px around a secret area that are painted over too (its border, a caret, a glow)


def blank_image(img, rects, region, fill=MASK_RGB):
    """``img`` (PIL, showing the screen-px ``region``) with the ``rects`` (screen px: password fields,
    a credential dialog) painted ``fill``, in place. Rounded outwards, so no edge of one shows."""
    if not rects:
        return img
    from PIL import ImageDraw

    rx, ry, rw, rh = region
    sx, sy = img.width / max(1, rw), img.height / max(1, rh)
    draw = ImageDraw.Draw(img)
    colour = fill if img.mode != "L" else fill[0]
    for bx, by, bw, bh in rects:
        if bw <= 0 or bh <= 0:
            continue
        left = max(0, math.floor((bx - SECRET_PAD - rx) * sx))
        top = max(0, math.floor((by - SECRET_PAD - ry) * sy))
        right = min(img.width, math.ceil((bx + bw + SECRET_PAD - rx) * sx))
        bottom = min(img.height, math.ceil((by + bh + SECRET_PAD - ry) * sy))
        if right > left and bottom > top:
            draw.rectangle((left, top, right - 1, bottom - 1), fill=colour)
    return img


def _thumb(rgb) -> bytes:
    from PIL import Image

    tw, th = Frame.THUMB_W, Frame.THUMB_H
    small = rgb
    factor = min(rgb.width // tw, rgb.height // th)
    if factor >= 2:
        small = small.reduce(factor)
    return small.convert("L").resize((tw, th), Image.BILINEAR).tobytes()


def mask_frame(frame: Frame, keep, *, quality: int = 70, blank=None) -> Frame:
    """A copy of an encoded frame with everything outside ``keep`` (screen px) masked and the ``blank``
    rects painted over. For capture backends that cannot mask while they encode (test doubles);
    ``ScreenCapture.grab`` masks for free."""
    from PIL import Image

    if keep is None and not blank:
        return frame
    try:
        img = Image.open(io.BytesIO(frame.jpeg))
        img.load()
        img = img.convert("RGB")
    except Exception as exc:  # not a picture: send nothing rather than an unmasked frame
        raise CaptureError("The screen picture could not be masked.") from exc
    img = mask_image(img, keep, tuple(frame.region))
    blank_image(img, blank, tuple(frame.region))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=max(1, min(95, int(quality))))
    return Frame(jpeg=out.getvalue(), width=frame.width, height=frame.height, region=frame.region,
                 display_id=frame.display_id, seq=frame.seq, t=frame.t, thumb=_thumb(img))


def change_grid(rgb) -> tuple[bytes, tuple[int, int]]:
    """The change grid of a (masked) frame picture: mean grey per ``Frame`` grid cell."""
    from voxling.core.types import GRID_CELL

    grey = rgb.convert("L").reduce(GRID_CELL)
    return grey.tobytes(), grey.size


def image_bgrx(raw, width: int, height: int, *, keep=None, region=None, blank=None):
    """BGRX pixels -> a full-resolution PIL RGB picture with ``keep`` and ``blank`` applied, as
    ``encode_bgrx`` would before encoding (for a caller that wants pixels, not a JPEG)."""
    from PIL import Image

    if len(raw) < width * height * 4:
        raise CaptureError("The captured image is smaller than its reported size.")
    rgb = Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1)
    if keep is not None:
        rgb = mask_image(rgb, keep, region or (0, 0, width, height))
    if blank:
        if rgb.readonly:  # still the captured buffer itself: paint a copy
            rgb = rgb.copy()
        blank_image(rgb, blank, region or (0, 0, width, height))
    if rgb.readonly:
        rgb = rgb.copy()  # its own pixels: the capture buffer is reused by the next grab
    return rgb


def encode_bgrx(raw, width: int, height: int, *, max_edge: int = 1280, quality: int = 70, keep=None,
                region=None, blank=None):
    """BGRX pixels -> (jpeg bytes, frame width, frame height, grayscale thumbnail bytes)."""
    return encode_frame(raw, width, height, max_edge=max_edge, quality=quality, keep=keep, region=region,
                        blank=blank)[:4]


def encode_frame(raw, width: int, height: int, *, max_edge: int = 1280, quality: int = 70, keep=None,
                 region=None, blank=None):
    """BGRX pixels -> (jpeg bytes, frame width, frame height, grayscale thumbnail bytes, (grid, grid size)).

    Shrinks with an integer box reduce where the size allows it (cheap, and
    done before the colour conversion), then a bilinear resize for whatever
    is left. Never enlarges. ``keep`` (screen px rectangles, with ``region`` the
    screen px the pixels show): only those parts are shown, the rest is masked
    before anything is encoded. ``blank`` (screen px rectangles: password fields) are painted over
    before anything is encoded too.
    """
    from PIL import Image

    if len(raw) < width * height * 4:
        raise CaptureError("The captured image is smaller than its reported size.")
    fw, fh = fit_size(width, height, max_edge)
    factor = min(width // fw, height // fh)
    if factor >= 2:
        # Wrap without copying (channels stay B,G,R,X), box-reduce, then swap
        # the channels on the small image.
        img = Image.frombuffer("RGBX", (width, height), raw, "raw", "RGBX", 0, 1).reduce(factor)
        b, g, r, _x = img.split()
        rgb = Image.merge("RGB", (r, g, b))
    else:
        rgb = Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1)
    if rgb.size != (fw, fh):
        rgb = rgb.resize((fw, fh), Image.BILINEAR)
    if keep is not None:
        rgb = mask_image(rgb, keep, region or (0, 0, width, height))
    if blank:
        if rgb.readonly:  # still the captured buffer itself: paint a copy
            rgb = rgb.copy()
        blank_image(rgb, blank, region or (0, 0, width, height))

    out = io.BytesIO()
    rgb.save(out, "JPEG", quality=max(1, min(95, int(quality))))

    tw, th = Frame.THUMB_W, Frame.THUMB_H
    small = rgb
    factor = min(fw // tw, fh // th)
    if factor >= 2:
        small = small.reduce(factor)
    thumb = small.convert("L").resize((tw, th), Image.BILINEAR).tobytes()
    return out.getvalue(), fw, fh, thumb, change_grid(rgb)


def _display_number(device: str, fallback: int) -> int:
    r"""'\\.\DISPLAY2' -> 2 (stable for a monitor while it stays connected)."""
    m = re.search(r"(\d+)$", device or "")
    return int(m.group(1)) if m else fallback


# --------------------------------------------------------------------------- backend

CAPTURE_BACKENDS = ("auto", "wgc", "dxgi", "gdi")  # core.config.CHOICES["capture_backend"]
FRESH_WAIT_MS = 100  # how long a GPU grab waits for a picture composed after Voxling's windows left it
GPU_FAILS = 3  # failed GPU grabs in a row before GDI takes over...
GPU_RETRY_S = 30.0  # ...for this long, before the GPU path is made again
WIN11_BUILD = 22000  # the first Windows that lets an app hide the capture border

_backend_choice = "auto"


def set_capture_backend(name: str) -> None:
    """How the screen is copied (Settings ``capture_backend``): "auto", "wgc", "dxgi" or "gdi"."""
    global _backend_choice
    choice = name if name in CAPTURE_BACKENDS else "auto"
    if choice == _backend_choice:
        return
    _backend_choice = choice
    _gpu.reset()


def capture_backend() -> str:
    return _backend_choice


def _windows_build() -> int:
    try:
        return int(sys.getwindowsversion().build)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return 0


def _gpu_order(choice: str) -> list[str]:
    """The GPU backends to try, in order, for a setting ("gdi": none)."""
    if choice == "gdi":
        return []
    if choice == "dxgi":
        return ["dxgi"]
    if choice == "wgc":
        return ["wgc", "dxgi"]
    # auto: WGC only where its yellow border can be turned off; the border would sit around the
    # display the whole time a conversation runs.
    return (["wgc"] if _windows_build() >= WIN11_BUILD else []) + ["dxgi"]


def _contains(outer, inner) -> bool:
    return (outer[0] <= inner[0] and outer[1] <= inner[1] and inner[0] + inner[2] <= outer[0] + outer[2]
            and inner[1] + inner[3] <= outer[1] + outer[3])


class _GpuChain:
    """The GPU backend of the whole process, shared by every ``ScreenCapture``: Windows lets a process
    duplicate a display only once, and one capture session per display is all it needs."""

    def __init__(self) -> None:
        self.gpu: Any = None  # gpu_capture.WgcCapture / DxgiCapture, made on first use
        self.lock = threading.Lock()
        self.tried: set[str] = set()  # backends that could not be made (each logged once)
        self.fails = 0
        self.retry_at = 0.0
        self.warned = False  # a failing stretch is logged once
        self.stale_fallbacks = 0  # grabs that went to GDI because no picture without Voxling came in time
        self.covered = 0  # GPU grabs whose places of Voxling's windows were copied again through GDI
        self.announced: set[str] = set()  # backends whose start was logged (once, not after every retry)

    def reset(self) -> None:
        with self.lock:
            gpu, self.gpu = self.gpu, None
            self.tried.clear()
            self.fails = 0
            self.retry_at = 0.0
            self.warned = False
        if gpu is not None:
            try:
                gpu.close()
            except Exception:  # noqa: BLE001
                pass

    def backend(self) -> Any:
        if self.gpu is not None:
            return self.gpu
        if sys.platform != "win32" or time.monotonic() < self.retry_at:
            return None
        with self.lock:
            if self.gpu is not None:
                return self.gpu
            choice = _backend_choice
            for name in _gpu_order(choice):
                if name in self.tried:
                    continue
                try:
                    from voxling.win import gpu_capture

                    gpu = gpu_capture.WgcCapture() if name == "wgc" else gpu_capture.DxgiCapture()
                except Exception as exc:  # noqa: BLE001 - not on this PC: the next one, GDI last
                    self.tried.add(name)
                    log.warning("screen capture: %s is not available here (%s); trying the next way",
                                name, str(exc)[:160] or type(exc).__name__)
                    continue
                gpu.needs_borderless = choice == "auto" and name == "wgc"
                self.gpu = gpu
                if name not in self.announced:
                    self.announced.add(name)
                    log.info("screen capture: %s (setting %s)", name, choice)
                return gpu
            self.retry_at = float("inf")  # none can be made: GDI from now on
            if _gpu_order(choice):
                log.warning("screen capture: no GPU capture here; GDI, where full-screen games may be black")
            return None

    def failed(self, gpu: Any, exc: BaseException) -> None:
        busy = type(exc).__name__ == "GpuBusy"  # a grab hangs in it: nobody waits behind that one again
        with self.lock:
            self.fails += 1
            if not self.warned:
                self.warned = True
                log.warning("screen capture: %s failed (%s); GDI for now", getattr(gpu, "name", "?"),
                            str(exc)[:160] or type(exc).__name__)
            if (self.fails < GPU_FAILS and not busy) or self.gpu is not gpu:
                return
            self.gpu = None
            self.fails = 0
            self.retry_at = time.monotonic() + GPU_RETRY_S
        try:
            gpu.close()
        except Exception:  # noqa: BLE001
            pass

    def ok(self, gpu: Any) -> None:
        if self.fails or self.warned:
            with self.lock:
                if self.warned:
                    log.info("screen capture: %s works again", getattr(gpu, "name", "?"))
                self.fails = 0
                self.warned = False
        if getattr(gpu, "needs_borderless", False) and getattr(gpu, "borderless", None) is False:
            # "auto" tried WGC, but this Windows keeps its yellow border: Desktop Duplication instead.
            log.info("screen capture: Windows Graphics Capture shows a border here; using DXGI instead")
            with self.lock:
                self.tried.add("wgc")
                if self.gpu is gpu:
                    self.gpu = None
            gpu.close()


_gpu = _GpuChain()


class ScreenCapture:
    """``CaptureBackend`` for Windows. Every method is callable from any thread."""

    def __init__(self) -> None:
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._local = threading.local()  # one mss object per thread: they are thread-affine
        self._sessions: dict[int, tuple[threading.Thread, object]] = {}  # to free those of threads that ended
        self._sessions_lock = threading.Lock()
        self._failing = False  # the last grab could not copy the screen (warned once until it works again)
        self._grids: dict[tuple, tuple[bytes, tuple[int, int]]] = {}  # region -> the last grab's change grid

    # ---- displays and pointer

    def displays(self) -> list[Display]:
        """All monitors in screen px, the primary one first."""
        user32 = _api()
        ensure_dpi_aware()
        found: list[Display] = []

        def collect(hmonitor, _hdc, _rect, _lparam):
            try:
                info = _MONITORINFOEXW()
                info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
                if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                    rc = info.rcMonitor
                    found.append(
                        Display(
                            id=_display_number(info.szDevice, len(found) + 1),
                            x=int(rc.left),
                            y=int(rc.top),
                            width=int(rc.right - rc.left),
                            height=int(rc.bottom - rc.top),
                            scale=monitor_scale(int(hmonitor or 0)),
                            primary=bool(info.dwFlags & _MONITORINFOF_PRIMARY),
                            name=info.szDevice,
                        )
                    )
            except Exception:  # never let an exception cross the C callback
                log.exception("reading a monitor failed")
            return True

        callback = _MONITORENUMPROC(collect)  # keep a reference for the duration of the call
        if not user32.EnumDisplayMonitors(None, None, callback, 0) and not found:
            raise CaptureError(f"Windows could not list the displays (error {ctypes.get_last_error()}).")
        if not found:
            raise CaptureError("Windows reported no displays.")
        found.sort(key=lambda d: (not d.primary, d.x, d.y, d.id))
        return found

    def cursor_pos(self) -> tuple[int, int]:
        """Pointer position in screen px."""
        user32 = _api()
        ensure_dpi_aware()
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            # Happens on the secure desktop (UAC prompt, lock screen).
            raise CaptureError(f"Windows would not report the pointer position (error {ctypes.get_last_error()}).")
        return int(pt.x), int(pt.y)

    def display_at(self, sx: int, sy: int) -> Display:
        """The display under a screen point (the nearest one for a point in a gap)."""
        return nearest_display(self.displays(), int(sx), int(sy))

    # ---- frames

    def frame_size(self, display: Display, max_edge: int = 1280) -> tuple[int, int]:
        """The width and height ``grab(display, max_edge=...)`` will give, without capturing anything
        (so the element table can be read for that frame while the screenshot is taken)."""
        return fit_size(display.width, display.height, max_edge)

    def grab(self, display: Display | None = None, *, max_edge: int = 1280, quality: int = 70,
             keep=None, blank=None) -> Frame:
        """Capture one display (``None`` = the one under the pointer) as a JPEG frame. ``keep``: only
        these screen px rectangles are shown, the rest is masked (``voxling.core.access``). ``blank``:
        these screen px rectangles are painted over (password fields, ``voxling.win.secret_mask``)."""
        _api()
        ensure_dpi_aware()
        display = self._pick(display)
        raw = self._grab_raw(display)
        t = time.monotonic()
        backend, dirty = getattr(self._local, "backend", "gdi"), getattr(self._local, "dirty", None)
        jpeg, fw, fh, thumb, (grid, grid_size) = encode_frame(
            raw, display.width, display.height, max_edge=max_edge, quality=quality, keep=keep, region=display.rect,
            blank=blank)
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        frame = Frame(jpeg=jpeg, width=fw, height=fh, region=display.rect, display_id=display.id, seq=seq, t=t,
                      thumb=thumb, grid=grid, grid_size=grid_size, backend=backend)
        frame.dirty = self._dirty(frame, dirty)
        return frame

    def grab_image(self, display: Display | None = None, *, keep=None, blank=None) -> Frame:
        """A display at full resolution as a masked PIL picture (``Frame.image``; ``jpeg`` is empty), for a
        caller that would otherwise decode the JPEG again (the screen worker). Masked like ``grab``."""
        _api()
        ensure_dpi_aware()
        display = self._pick(display)
        raw = self._grab_raw(display)
        t = time.monotonic()
        backend = getattr(self._local, "backend", "gdi")
        img = image_bgrx(raw, display.width, display.height, keep=keep, region=display.rect, blank=blank)
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        return Frame(jpeg=b"", width=img.width, height=img.height, region=display.rect, display_id=display.id,
                     seq=seq, t=t, thumb=_thumb(img), backend=backend, image=img)

    def wait_change(self, area, since: float, timeout_s: float) -> bool | None:
        """Wait until something in ``area`` (screen px) changes on screen after ``since``
        (``time.monotonic()``), up to ``timeout_s``: True when it did, False when not, None when this
        capture cannot tell (GDI; WGC, which does not say where). Voxling's own windows (the orb moving
        while it works) do not count."""
        gpu = _gpu.gpu
        if gpu is None or timeout_s <= 0 or not callable(getattr(gpu, "wait_change", None)):
            return None
        parent = self._parent(tuple(area))
        if parent is None:
            return None
        from voxling.win import gpu_capture

        since_qpc = gpu_capture.qpc() - int(max(0.0, time.monotonic() - since) * gpu_capture._qpc_frequency())
        ignore: list = []
        if sys.platform == "win32":
            try:
                u = _affinity_api()
                ignore = [_window_rect(u, h) for h in _process_windows(u, visible_only=True)]
            except Exception:  # noqa: BLE001
                ignore = []
        try:
            return gpu.wait_change(tuple(parent.rect), since_qpc, timeout_s, area=tuple(area), ignore=ignore)
        except Exception:  # noqa: BLE001 - not known; the caller waits as it did before
            return None

    def _dirty(self, frame: Frame, dirty) -> tuple | None:
        """What changed since the last grab of this region: the backend's own rects, or the grids compared."""
        key = tuple(frame.region)
        with self._seq_lock:  # grabs on several threads
            prev = self._grids.get(key)
            self._grids[key] = (frame.grid or b"", frame.grid_size)
            if len(self._grids) > 16:  # crops come and go
                self._grids.pop(next(iter(self._grids)))
        if dirty is not None:
            return tuple(dirty)
        if prev is None:
            return None
        from dataclasses import replace

        from voxling.core.types import grid_rects

        rects = grid_rects(replace(frame, grid=prev[0], grid_size=prev[1]), frame)
        return tuple(rects) if rects is not None else None

    def _pick(self, display: Display | None) -> Display:
        if display is None:
            try:
                display = self.display_at(*self.cursor_pos())
            except CaptureError:
                display = self.displays()[0]
        if display.width <= 0 or display.height <= 0:
            raise CaptureError(f"Display {display.id} has no area.")
        return display

    def close(self) -> None:
        """Release the calling thread's capture resources (optional)."""
        self._drop_session()
        self._sweep()

    @property
    def backend(self) -> str:
        """The GPU backend in use ("wgc", "dxgi"), or "gdi"."""
        gpu = _gpu.gpu
        return getattr(gpu, "name", "gdi") if gpu is not None else "gdi"

    def _parent(self, rect) -> Display | None:
        """The display that holds all of ``rect`` (screen px), or None (it spans two, or none)."""
        try:
            for d in self.displays():
                if _contains(d.rect, rect):
                    return d
        except CaptureError:
            pass
        return None

    def _grab_gpu(self, display: Display):
        gpu = _gpu.backend()
        if gpu is None:
            return None
        parent = self._parent(display.rect)
        if parent is None:
            return None
        from voxling.win import gpu_capture

        with own_windows_hidden() as hidden:
            after = hidden.fresh_after(display.rect)
            try:
                got = gpu.grab(tuple(parent.rect), tuple(display.rect), after=after,
                               wait_ms=FRESH_WAIT_MS if after is not None else 0)
            except gpu_capture.NoPictureYet:
                return None  # an idle display has not drawn anything since the capture started: GDI this once
            except Exception as exc:  # noqa: BLE001
                _gpu.failed(gpu, exc)
                return None
            if gpu_capture.is_empty(got.raw):
                # A picture no frame was copied into: never sent anywhere as "the screen is black".
                _gpu.failed(gpu, gpu_capture.GpuCaptureError("an empty picture"))
                return None
            _gpu.ok(gpu)
            if not got.fresh:
                _gpu.stale_fallbacks += 1  # Voxling's windows may still be in it: GDI this once
                return None
            if len(got.raw) < display.width * display.height * 4:
                return None
            cover = hidden.rects_in(display.rect) if after is not None else []
            if cover:
                # The compositor leaves a window out a frame or two after it is told to, and a frame
                # it was already making when the windows were hidden still shows them; GDI leaves them
                # out at once. Where Voxling's windows are, GDI's pixels, taken while still hidden.
                raw = self._cover_with_gdi(got.raw, display, cover)
                if raw is None:
                    return None
                got.raw = raw
                _gpu.covered += 1
        return got

    def _cover_with_gdi(self, raw, display: Display, rects) -> bytearray | None:
        """``raw`` (BGRX pixels of ``display``) with ``rects`` (screen px, inside it) copied again
        through GDI. None when GDI cannot (the whole grab then goes through GDI)."""
        import numpy as np

        w, h = display.width, display.height
        buf = bytearray(raw[: w * h * 4])
        out = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
        try:
            session = self._session()
            for x, y, rw, rh in rects:
                shot = session.grab({"left": x, "top": y, "width": rw, "height": rh})
                part = np.frombuffer(shot.raw, dtype=np.uint8)[: rw * rh * 4].reshape(rh, rw, 4)
                out[y - display.y:y - display.y + rh, x - display.x:x - display.x + rw] = part
        except Exception:  # noqa: BLE001
            log.debug("could not copy Voxling's windows' places through GDI", exc_info=True)
            self._drop_session()
            return None
        return buf

    # ---- internals

    def _session(self):
        user32 = _api()
        metrics = tuple(
            user32.GetSystemMetrics(i)
            for i in (_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN, _SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN)
        )
        sct = getattr(self._local, "sct", None)
        if sct is not None and getattr(self._local, "metrics", None) != metrics:
            self._drop_session()  # the display layout changed: the old screen DC is stale
            sct = None
        if sct is None:
            import mss

            factory = getattr(mss, "MSS", None) or mss.mss
            sct = factory()
            self._local.sct = sct
            self._local.metrics = metrics
            thread = threading.current_thread()
            with self._sessions_lock:
                old = self._sessions.get(thread.ident or 0)
                self._sessions[thread.ident or 0] = (thread, sct)
            if old is not None and old[0] is not thread:  # an ended thread whose id was reused
                self._close_quietly(old[1], dead=True)
            self._sweep()
        return sct

    def _drop_session(self) -> None:
        sct = getattr(self._local, "sct", None)
        self._local.sct = None
        if sct is not None:
            with self._sessions_lock:
                self._sessions.pop(threading.get_ident(), None)
            self._close_quietly(sct)

    def _sweep(self) -> None:
        """Free the capture buffers (a full-screen bitmap each) of threads that have ended."""
        with self._sessions_lock:
            dead = [ident for ident, (thread, _sct) in self._sessions.items() if not thread.is_alive()]
            gone = [self._sessions.pop(ident)[1] for ident in dead]
        for sct in gone:
            self._close_quietly(sct, dead=True)

    @staticmethod
    def _close_quietly(sct, *, dead: bool = False) -> None:
        """Close a capture session. ``dead``: its thread has ended, and this runs on another one.

        The bitmap and memory DC are freed from any thread. The screen DC is not released: ReleaseDC
        works only on the thread that got it, Windows already let it go when that thread ended, and the
        same handle may by now belong to someone else.
        """
        if dead:
            impl = getattr(sct, "_impl", sct)
            try:
                if getattr(impl, "_srcdc", None):
                    impl._srcdc = None
            except Exception:  # noqa: BLE001 - another mss version: close it as it is
                pass
        try:
            sct.close()
        except Exception:
            pass

    def _grab_raw(self, display: Display):
        """BGRX pixels of ``display`` (any screen px rectangle): from the GPU where it can, else GDI.
        ``self._local.backend`` / ``.dirty`` say which and what changed, for this thread's grab."""
        got = self._grab_gpu(display)
        if got is not None:
            self._local.backend, self._local.dirty = got.backend, got.dirty
            return got.raw
        self._local.backend, self._local.dirty = "gdi", None
        return self._grab_gdi(display)

    def _grab_gdi(self, display: Display):
        region = {"left": display.x, "top": display.y, "width": display.width, "height": display.height}
        last: Exception | None = None
        for attempt in (0, 1):
            try:
                session = self._session()
                with own_windows_hidden():  # Voxling never sees itself; the user's screenshots still do
                    shot = session.grab(region)
                raw = shot.raw
            except CaptureError:
                raise
            except Exception as exc:  # stale DC after a display change, locked screen, ...
                last = exc
                self._drop_session()
                continue
            if self._failing:
                self._failing = False
                log.info("screen capture works again")
            return raw
        repeated, self._failing = self._failing, True
        if not repeated:  # once per stretch of failures, not once per frame
            log.warning("could not capture display %s (%s); the screen may be locked or showing a system prompt",
                        display.id, type(last).__name__)
        raise ScreenUnavailable(
            f"Could not capture display {display.id} ({last}). The screen may be locked or showing a system prompt.",
            repeated=repeated,
        )
