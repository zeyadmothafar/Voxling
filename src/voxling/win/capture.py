"""Screen capture: displays, the pointer position and JPEG frames.

Everything is in physical virtual-screen pixels ("screen px" in
``voxling.core.types``). Capture goes through GDI (``mss``), which honours
``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``.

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
        k.GetCurrentProcessId.restype = wintypes.DWORD
        u.voxling_pid = int(k.GetCurrentProcessId())
        _affinity = u
    return _affinity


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
        global _own_depth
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
        except Exception:  # noqa: BLE001 - a grab must still happen; the worst is Voxling in its own picture
            log.debug("could not hide Voxling's windows for a grab", exc_info=True)
        return self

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


def encode_bgrx(raw, width: int, height: int, *, max_edge: int = 1280, quality: int = 70, keep=None,
                region=None, blank=None):
    """BGRX pixels -> (jpeg bytes, frame width, frame height, grayscale thumbnail bytes).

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
    return out.getvalue(), fw, fh, thumb


def _display_number(device: str, fallback: int) -> int:
    r"""'\\.\DISPLAY2' -> 2 (stable for a monitor while it stays connected)."""
    m = re.search(r"(\d+)$", device or "")
    return int(m.group(1)) if m else fallback


# --------------------------------------------------------------------------- backend


class ScreenCapture:
    """``CaptureBackend`` for Windows. Every method is callable from any thread."""

    def __init__(self) -> None:
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._local = threading.local()  # one mss object per thread: they are thread-affine
        self._sessions: dict[int, tuple[threading.Thread, object]] = {}  # to free those of threads that ended
        self._sessions_lock = threading.Lock()
        self._failing = False  # the last grab could not copy the screen (warned once until it works again)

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
        if display is None:
            try:
                display = self.display_at(*self.cursor_pos())
            except CaptureError:
                display = self.displays()[0]
        if display.width <= 0 or display.height <= 0:
            raise CaptureError(f"Display {display.id} has no area.")
        raw = self._grab_raw(display)
        t = time.monotonic()
        jpeg, fw, fh, thumb = encode_bgrx(raw, display.width, display.height, max_edge=max_edge, quality=quality,
                                          keep=keep, region=display.rect, blank=blank)
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        return Frame(
            jpeg=jpeg, width=fw, height=fh, region=display.rect, display_id=display.id, seq=seq, t=t, thumb=thumb
        )

    def close(self) -> None:
        """Release the calling thread's capture resources (optional)."""
        self._drop_session()
        self._sweep()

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
