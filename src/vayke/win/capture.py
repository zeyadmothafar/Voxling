"""Screen capture: displays, the pointer position and JPEG frames.

Everything is in physical virtual-screen pixels ("screen px" in
``vayke.core.types``). Capture goes through GDI (``mss``), which honours
``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)``: Vayke's own windows are
simply not in the frames.
"""
from __future__ import annotations

import ctypes
import io
import logging
import re
import sys
import threading
import time
from ctypes import wintypes

from vayke.core.types import Display, Frame
from vayke.win.dpi import ensure_dpi_aware, monitor_scale

log = logging.getLogger("vayke.capture")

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


def encode_bgrx(raw, width: int, height: int, *, max_edge: int = 1280, quality: int = 70):
    """BGRX pixels -> (jpeg bytes, frame width, frame height, grayscale thumbnail bytes).

    Shrinks with an integer box reduce where the size allows it (cheap, and
    done before the colour conversion), then a bilinear resize for whatever
    is left. Never enlarges.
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

    def grab(self, display: Display | None = None, *, max_edge: int = 1280, quality: int = 70) -> Frame:
        """Capture one display (``None`` = the one under the pointer) as a JPEG frame."""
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
        jpeg, fw, fh, thumb = encode_bgrx(raw, display.width, display.height, max_edge=max_edge, quality=quality)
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
                shot = self._session().grab(region)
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
