"""Win32 calls the overlay needs, through ctypes.

Importing this module is safe on any OS. Every function checks the platform
when it is called and returns a neutral value (empty list, ``None``, ``True``)
where Windows is not available, so the overlay still runs under Qt's offscreen
platform and in tests.
"""
from __future__ import annotations

import ctypes
import functools
import logging
import sys
from ctypes import wintypes
from typing import NamedTuple

log = logging.getLogger("voxling.overlay")

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

# What a click-through overlay window must carry, and what the pill must carry.
OVERLAY_EX_STYLE = WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
PILL_EX_STYLE = WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW

_GWL_EXSTYLE = -20
_MONITORINFOF_PRIMARY = 0x1
_SPI_GETCLIENTAREAANIMATION = 0x1042
_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_NOOWNERZORDER = 0x0200
_SWP_NOSENDCHANGING = 0x0400


class MonitorRect(NamedTuple):
    """One monitor as Windows reports it, in physical screen px."""

    name: str  # the device name, e.g. r"\\.\DISPLAY1"
    left: int
    top: int
    right: int
    bottom: int
    work_left: int
    work_top: int
    work_right: int
    work_bottom: int
    primary: bool = False
    handle: int = 0  # HMONITOR


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def is_windows() -> bool:
    return sys.platform == "win32"


# A Mac has no WINFUNCTYPE: there this module only has to load, nothing in it is called.
_WINEVENTPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
)


# Every prototype is set once, here, under the cache: the glass workers call
# into user32 and gdi32 from their own threads, and an argtypes list changed
# on one thread while another calls through it is a race.
@functools.lru_cache(maxsize=1)
def _user32():
    """user32 with argtypes and restype set on everything we call."""
    u = ctypes.WinDLL("user32", use_last_error=True)

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    u.voxling_enum_proc = enum_proc
    u.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), enum_proc, wintypes.LPARAM]
    u.EnumDisplayMonitors.restype = wintypes.BOOL
    u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFOEXW)]
    u.GetMonitorInfoW.restype = wintypes.BOOL
    u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u.GetCursorPos.restype = wintypes.BOOL
    u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    u.SystemParametersInfoW.restype = wintypes.BOOL
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetWindowRect.restype = wintypes.BOOL
    u.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    u.SetWindowPos.restype = wintypes.BOOL
    u.GetForegroundWindow.argtypes = []
    u.GetForegroundWindow.restype = wintypes.HWND
    u.IsWindow.argtypes = [wintypes.HWND]
    u.IsWindow.restype = wintypes.BOOL
    u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    u.MonitorFromWindow.restype = wintypes.HANDLE
    u.GetDC.argtypes = [wintypes.HWND]
    u.GetDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    u.SetWinEventHook.argtypes = [
        wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, _WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    ]
    u.SetWinEventHook.restype = wintypes.HANDLE
    u.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    u.UnhookWinEvent.restype = wintypes.BOOL

    # The pointer-sized variants only exist in 64-bit user32.
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        get_long, set_long = u.GetWindowLongPtrW, u.SetWindowLongPtrW
    else:
        get_long, set_long = u.GetWindowLongW, u.SetWindowLongW
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_long.restype = ctypes.c_ssize_t
    set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_long.restype = ctypes.c_ssize_t
    u.voxling_get_long, u.voxling_set_long = get_long, set_long
    return u


def enum_monitors() -> list[MonitorRect]:
    """Every monitor's physical rectangle and work area. Empty off Windows."""
    if not is_windows():
        return []
    u = _user32()
    found: list[MonitorRect] = []

    def _each(hmon, _hdc, _rect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if u.GetMonitorInfoW(hmon, ctypes.byref(info)):
            m, w = info.rcMonitor, info.rcWork
            found.append(
                MonitorRect(
                    info.szDevice, m.left, m.top, m.right, m.bottom, w.left, w.top, w.right, w.bottom,
                    bool(info.dwFlags & _MONITORINFOF_PRIMARY), int(hmon or 0),
                )
            )
        return True

    callback = u.voxling_enum_proc(_each)
    if not u.EnumDisplayMonitors(None, None, callback, 0):
        log.debug("EnumDisplayMonitors failed: %s", ctypes.get_last_error())
    return found


def cursor_pos() -> tuple[int, int] | None:
    """The pointer in physical screen px, or None when it cannot be read."""
    if not is_windows():
        return None
    pt = wintypes.POINT()
    if not _user32().GetCursorPos(ctypes.byref(pt)):
        return None  # e.g. the secure desktop is showing
    return int(pt.x), int(pt.y)


def client_animations_enabled() -> bool:
    """Windows' "Show animations in Windows" setting. True when unknown."""
    if not is_windows():
        return True
    value = wintypes.BOOL(1)
    if not _user32().SystemParametersInfoW(_SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(value), 0):
        return True
    return bool(value.value)


def ex_style(hwnd: int) -> int:
    if not is_windows() or not hwnd:
        return 0
    return int(_user32().voxling_get_long(wintypes.HWND(hwnd), _GWL_EXSTYLE)) & 0xFFFFFFFF


def ensure_ex_style(hwnd: int, required: int, forbidden: int = WS_EX_APPWINDOW) -> int:
    """Add any missing ``required`` bits (and drop ``forbidden`` ones).

    Returns the extended style the window ends up with (0 off Windows)."""
    if not is_windows() or not hwnd:
        return 0
    u = _user32()
    current = ex_style(hwnd)
    wanted = (current | required) & ~forbidden
    if wanted != current:
        # c_ssize_t is signed: keep the value in range for 32-bit builds.
        signed = wanted - (1 << 32) if ctypes.sizeof(ctypes.c_void_p) == 4 and wanted & 0x80000000 else wanted
        u.voxling_set_long(wintypes.HWND(hwnd), _GWL_EXSTYLE, signed)
        u.SetWindowPos(
            wintypes.HWND(hwnd), None, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_FRAMECHANGED | _SWP_NOOWNERZORDER | 0x0004,  # NOZORDER
        )
        current = ex_style(hwnd)
    return current


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) in physical screen px."""
    if not is_windows() or not hwnd:
        return None
    r = wintypes.RECT()
    if not _user32().GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return None
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def set_window_rect(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    """Place a window in physical px, above everything, without activating it."""
    if not is_windows() or not hwnd:
        return False
    return bool(
        _user32().SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(_HWND_TOPMOST), int(x), int(y), int(w), int(h),
            _SWP_NOACTIVATE | _SWP_NOOWNERZORDER,
        )
    )


def raise_topmost(hwnd: int) -> bool:
    """Bring a window to the top of the topmost band without activating it."""
    if not is_windows() or not hwnd:
        return False
    return bool(
        _user32().SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(_HWND_TOPMOST), 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER | _SWP_NOSENDCHANGING,
        )
    )


def foreground_window() -> int:
    if not is_windows():
        return 0
    return int(_user32().GetForegroundWindow() or 0)


# --------------------------------------------------------------------------- the display the user works on

_MONITOR_DEFAULTTONEAREST = 2


def monitor_rect_of_window(hwnd: int) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) of the display a window is on, in physical px."""
    if not is_windows() or not hwnd:
        return None
    u = _user32()
    try:
        hmon = u.MonitorFromWindow(wintypes.HWND(hwnd), _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not u.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        r = info.rcMonitor
        return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:  # noqa: BLE001
        return None


_EVENT_SYSTEM_FOREGROUND = 0x0003
_EVENT_SYSTEM_MOVESIZEEND = 0x000B
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002


class ForegroundWatcher:
    """Calls ``on_change(hwnd)`` when another app's window comes to the front
    or is dropped after a move. No polling: Windows calls us (on the thread
    that installed the hook, through its message loop, i.e. the Qt UI thread).
    """

    def __init__(self, on_change) -> None:
        self._on_change = on_change
        self._hooks: list = []
        self._proc = None

    def start(self) -> bool:
        if not is_windows() or self._hooks:
            return bool(self._hooks)
        try:
            u = _user32()

            def _proc(_hook, event, hwnd, id_object, _id_child, _thread, _time):
                try:
                    if id_object == 0 and event in (_EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_MOVESIZEEND):
                        self._on_change(int(hwnd or 0))
                except Exception:  # noqa: BLE001 - never let an exception cross into Windows
                    log.debug("foreground callback failed", exc_info=True)

            self._proc = _WINEVENTPROC(_proc)
            # One hook per event, not one for the range between them: that range
            # also holds every menu, popup and mouse-capture event of every app,
            # each of which would wake Voxling's UI thread for nothing.
            for event in (_EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_MOVESIZEEND):
                hook = u.SetWinEventHook(
                    event, event, None, self._proc, 0, 0, _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS,
                )
                if hook:
                    self._hooks.append(hook)
        except Exception:  # noqa: BLE001
            log.debug("SetWinEventHook failed", exc_info=True)
        return bool(self._hooks)

    def stop(self) -> None:
        for hook in self._hooks:
            try:
                _user32().UnhookWinEvent(hook)
            except Exception:  # noqa: BLE001
                pass
        self._hooks = []
        self._proc = None


# --------------------------------------------------------------------------- screen capture

_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


@functools.lru_cache(maxsize=1)
def _gdi32():
    """gdi32 with the prototypes the screen grabber uses."""
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE, wintypes.DWORD,
    ]
    g.CreateDIBSection.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    g.DeleteDC.argtypes = [wintypes.HDC]
    g.DeleteDC.restype = wintypes.BOOL
    g.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD,
    ]
    g.BitBlt.restype = wintypes.BOOL
    g.GdiFlush.argtypes = []
    g.GdiFlush.restype = wintypes.BOOL
    return g


class ScreenGrabber:
    """Copies a small part of the screen, in physical px, into a PIL image.

    A plain BitBlt *without* CAPTUREBLT: with that flag Windows hides and
    re-shows the mouse pointer around every copy, which makes the pointer
    flicker when it happens several times a second (mss always sets it).
    With desktop composition the copy is of the composed desktop, and windows
    marked ``WDA_EXCLUDEFROMCAPTURE`` are left out of it (Voxling's, while "Let
    screenshots show Voxling" is off; otherwise the glass samples only around them).

    Use it from one thread only. ``close()`` releases the GDI objects.
    """

    def __init__(self) -> None:
        self._screen_dc = None
        self._mem_dc = None
        self._bitmap = None
        self._old = None
        self._bits = ctypes.c_void_p()
        self._size = (0, 0)
        self._gdi = None

    def _setup(self) -> None:
        self._gdi = _gdi32()
        self._screen_dc = _user32().GetDC(None)
        self._mem_dc = self._gdi.CreateCompatibleDC(self._screen_dc) if self._screen_dc else None
        if not self._screen_dc or not self._mem_dc:
            self.close()  # give back whichever one was made
            raise OSError("no device context for the screen")

    def _ensure(self, w: int, h: int) -> None:
        if self._gdi is None:
            self._setup()
        if self._size == (w, h) and self._bitmap:
            return
        g = self._gdi
        if self._bitmap:
            g.SelectObject(self._mem_dc, self._old)
            g.DeleteObject(self._bitmap)
            self._bitmap = None
        header = _BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.biWidth = w
        header.biHeight = -h  # top-down rows
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0  # BI_RGB
        self._bits = ctypes.c_void_p()
        self._bitmap = g.CreateDIBSection(self._screen_dc, ctypes.byref(header), _DIB_RGB_COLORS, ctypes.byref(self._bits), None, 0)
        if not self._bitmap or not self._bits:
            self._bitmap = None
            raise OSError("CreateDIBSection failed")
        self._old = g.SelectObject(self._mem_dc, self._bitmap)
        self._size = (w, h)

    def grab(self, x: int, y: int, w: int, h: int):
        """The screen at (x, y, w, h) physical px as a PIL RGB image, or None."""
        if not is_windows() or w <= 0 or h <= 0:
            return None
        from PIL import Image

        self._ensure(int(w), int(h))
        g = self._gdi
        if not g.BitBlt(self._mem_dc, 0, 0, int(w), int(h), self._screen_dc, int(x), int(y), _SRCCOPY):
            return None
        g.GdiFlush()
        data = ctypes.string_at(self._bits, int(w) * int(h) * 4)
        return Image.frombuffer("RGB", (int(w), int(h)), data, "raw", "BGRX", 0, 1)

    def close(self) -> None:
        g = self._gdi
        if g is None:
            return
        try:
            if self._bitmap:
                g.SelectObject(self._mem_dc, self._old)
                g.DeleteObject(self._bitmap)
            if self._mem_dc:
                g.DeleteDC(self._mem_dc)
            if self._screen_dc:
                _user32().ReleaseDC(None, self._screen_dc)
        except Exception:  # noqa: BLE001
            pass
        self._gdi = None
        self._bitmap = self._mem_dc = self._screen_dc = None
        self._size = (0, 0)
