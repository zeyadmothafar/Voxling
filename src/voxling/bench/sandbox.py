"""Backends that make the benchmark's hidden desktop look like a screen to Voxling.

Voxling's real code (the live tools, the executor, the resolver, UI Automation,
the screen worker) runs unchanged; only the four OS backends are swapped:

* ``SandboxCapture``: a "display" whose picture is composed from
  ``PrintWindow`` images of the benchmark's windows (a hidden desktop is never
  drawn, so the screen itself cannot be copied).
* ``MessageInput``: carries out the executor's input events (press, small moves
  with pauses, release, keys, text) by posting the same mouse and key messages
  to the window under the point. The apps turn them back into real Qt events.
* ``SandboxShell``: only the benchmark's windows exist; the newest one is "in
  front" (a hidden desktop has no foreground window).
* ``SandboxMonitor``: the kill switch is "alive" (nothing real can be touched).

Everything here refuses to run on the user's own desktop.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes as W
from typing import Iterable, Sequence

from ..core.types import ActionResult, Display, Frame, InputEvent, WindowInfo
from .desktop import on_hidden_desktop

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x200, 0x201, 0x202, 0x203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MOUSEWHEEL = 0x204, 0x205, 0x20A
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x100, 0x101, 0x102
MK_LBUTTON, MK_RBUTTON, MK_SHIFT, MK_CONTROL = 0x1, 0x2, 0x4, 0x8
PW_RENDERFULLCONTENT = 0x2
GA_ROOT = 2


def _require_hidden() -> None:
    if not on_hidden_desktop():
        raise RuntimeError("The benchmark sandbox only runs on its hidden desktop, never on the user's screen.")


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
                ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
                ("biClrImportant", W.DWORD)]


_API = None


def _api():
    global _API
    if _API is not None:
        return _API
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    H = W.HANDLE
    u32.PrintWindow.argtypes = [W.HWND, W.HDC, W.UINT]
    u32.PrintWindow.restype = W.BOOL
    u32.GetWindowDC.argtypes = [W.HWND]
    u32.GetWindowDC.restype = W.HDC
    u32.ReleaseDC.argtypes = [W.HWND, W.HDC]
    u32.ReleaseDC.restype = ctypes.c_int
    u32.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u32.GetWindowRect.restype = W.BOOL
    u32.IsWindowVisible.argtypes = [W.HWND]
    u32.IsWindowVisible.restype = W.BOOL
    u32.IsWindow.argtypes = [W.HWND]
    u32.IsWindow.restype = W.BOOL
    u32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    u32.GetWindowThreadProcessId.restype = W.DWORD
    u32.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u32.PostMessageW.restype = W.BOOL
    u32.ScreenToClient.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    u32.ScreenToClient.restype = W.BOOL
    u32.WindowFromPoint.argtypes = [W.POINT]
    u32.WindowFromPoint.restype = W.HWND
    u32.GetAncestor.argtypes = [W.HWND, W.UINT]
    u32.GetAncestor.restype = W.HWND
    u32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM), W.LPARAM]
    u32.EnumWindows.restype = W.BOOL
    gdi.CreateCompatibleDC.argtypes = [W.HDC]
    gdi.CreateCompatibleDC.restype = W.HDC
    gdi.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
    gdi.CreateCompatibleBitmap.restype = H
    gdi.SelectObject.argtypes = [W.HDC, H]
    gdi.SelectObject.restype = H
    gdi.DeleteObject.argtypes = [H]
    gdi.DeleteObject.restype = W.BOOL
    gdi.DeleteDC.argtypes = [W.HDC]
    gdi.DeleteDC.restype = W.BOOL
    gdi.GetDIBits.argtypes = [W.HDC, H, W.UINT, W.UINT, ctypes.c_void_p, ctypes.POINTER(_BIH), W.UINT]
    gdi.GetDIBits.restype = ctypes.c_int
    _API = (u32, gdi)
    return _API


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    u32, _ = _api()
    r = W.RECT()
    if not u32.GetWindowRect(W.HWND(hwnd), ctypes.byref(r)):
        return (0, 0, 0, 0)
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def window_title(hwnd: int) -> str:
    u32, _ = _api()
    buf = ctypes.create_unicode_buffer(256)
    u32.GetWindowTextW(W.HWND(hwnd), buf, 256)
    return buf.value


def window_pid(hwnd: int) -> int:
    u32, _ = _api()
    pid = W.DWORD(0)
    u32.GetWindowThreadProcessId(W.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def print_window(hwnd: int):
    """The window's own picture as a PIL image (RGB) and its screen rect."""
    from PIL import Image

    u32, gdi = _api()
    x, y, w, h = window_rect(hwnd)
    if w <= 0 or h <= 0:
        return None, (x, y, w, h)
    hdc = u32.GetWindowDC(W.HWND(hwnd))
    mdc = gdi.CreateCompatibleDC(hdc)
    bmp = gdi.CreateCompatibleBitmap(hdc, w, h)
    old = gdi.SelectObject(mdc, bmp)
    try:
        u32.PrintWindow(W.HWND(hwnd), mdc, PW_RENDERFULLCONTENT)
        bi = _BIH()
        bi.biSize = ctypes.sizeof(_BIH)
        bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
        img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi.SelectObject(mdc, old)
        gdi.DeleteObject(bmp)
        gdi.DeleteDC(mdc)
        u32.ReleaseDC(W.HWND(hwnd), hdc)
    return img, (x, y, w, h)


class Windows:
    """The benchmark's own visible top-level windows, front first (by the processes it started)."""

    def __init__(self) -> None:
        self.pids: set[int] = set()

    def list(self) -> list[int]:
        u32, _ = _api()
        found: list[int] = []

        @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def each(hwnd, _lp):
            h = int(hwnd or 0)
            if h and u32.IsWindowVisible(hwnd) and window_pid(h) in self.pids:
                x, y, w, hh = window_rect(h)
                if w > 0 and hh > 0:
                    found.append(h)
            return True

        u32.EnumWindows(each, 0)
        return found  # EnumWindows goes from the top of the z-order down

    def info(self, hwnd: int) -> WindowInfo:
        return WindowInfo(hwnd=hwnd, pid=window_pid(hwnd), app="benchapp", title=window_title(hwnd),
                          rect=window_rect(hwnd))


class SandboxCapture:
    """``CaptureBackend`` over the hidden desktop: one display, drawn from the benchmark's windows."""

    def __init__(self, windows: Windows, display: Display, pointer: "Pointer") -> None:
        _require_hidden()
        self.windows = windows
        self.display = display
        self.pointer = pointer
        self._seq = 0
        self._lock = threading.Lock()
        self.grabs = 0

    def displays(self) -> list[Display]:
        return [self.display]

    def display_at(self, sx: int, sy: int) -> Display:
        return self.display

    def cursor_pos(self) -> tuple[int, int]:
        return self.pointer.pos

    def frame_size(self, display: Display, max_edge: int = 1280) -> tuple[int, int]:
        from ..win.capture import fit_size

        return fit_size(display.width, display.height, max_edge)

    def picture(self):
        """The whole display as a PIL image."""
        from PIL import Image

        d = self.display
        canvas = Image.new("RGB", (d.width, d.height), (32, 48, 64))
        for hwnd in reversed(self.windows.list()):
            img, (x, y, _w, _h) = print_window(hwnd)
            if img is not None:
                canvas.paste(img, (x - d.x, y - d.y))
        return canvas

    def grab(self, display: Display | None = None, *, max_edge: int = 1280, quality: int = 70) -> Frame:
        from ..win.capture import encode_bgrx

        img = self.picture()
        raw = img.convert("RGBX").tobytes("raw", "BGRX")
        jpeg, fw, fh, thumb = encode_bgrx(raw, img.width, img.height, max_edge=max_edge, quality=quality)
        with self._lock:
            self._seq += 1
            self.grabs += 1
            seq = self._seq
        return Frame(jpeg=jpeg, width=fw, height=fh, region=self.display.rect, display_id=self.display.id,
                     seq=seq, t=time.monotonic(), thumb=thumb)

    def close(self) -> None:
        pass


class Pointer:
    def __init__(self) -> None:
        self.pos = (0, 0)


class MessageInput:
    """``InputBackend`` that posts mouse and key messages to the benchmark's windows."""

    name = "messages"

    def __init__(self, windows: Windows, pointer: Pointer) -> None:
        _require_hidden()
        self.windows = windows
        self.pointer = pointer
        self.buttons: set[str] = set()
        self.mods: set[str] = set()
        self.capture_hwnd = 0  # the window that got the button press keeps the mouse until release
        self.key_hwnd = 0
        self.events = 0
        self.drag_moves = 0  # moves while a button was held

    def _target(self, x: int, y: int) -> int:
        if self.capture_hwnd:
            return self.capture_hwnd
        u32, _ = _api()
        h = int(u32.WindowFromPoint(W.POINT(x, y)) or 0)
        if h:
            root = int(u32.GetAncestor(W.HWND(h), GA_ROOT) or 0) or h
            if window_pid(root) in self.windows.pids:
                return root
        return 0

    def _wparam(self) -> int:
        w = 0
        if "left" in self.buttons:
            w |= MK_LBUTTON
        if "right" in self.buttons:
            w |= MK_RBUTTON
        if "shift" in self.mods:
            w |= MK_SHIFT
        if "ctrl" in self.mods:
            w |= MK_CONTROL
        return w

    def _post_mouse(self, msg: int, x: int, y: int) -> None:
        u32, _ = _api()
        hwnd = self._target(x, y)
        if not hwnd:
            return
        pt = W.POINT(x, y)
        u32.ScreenToClient(W.HWND(hwnd), ctypes.byref(pt))
        lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
        u32.PostMessageW(W.HWND(hwnd), msg, self._wparam(), lp)
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            self.key_hwnd = hwnd

    def _key_target(self) -> int:
        if self.key_hwnd and window_pid(self.key_hwnd) in self.windows.pids:
            return self.key_hwnd
        front = self.windows.list()
        return front[0] if front else 0

    def _post_key(self, msg: int, vk: int) -> None:
        u32, _ = _api()
        hwnd = self._key_target()
        if hwnd:
            u32.PostMessageW(W.HWND(hwnd), msg, vk, 1)

    def post(self, events: Sequence[InputEvent]) -> None:
        from ..core.keys import VK

        for ev in events:
            self.events += 1
            k = ev.kind
            if k == "sleep":
                time.sleep(max(0, ev.ms) / 1000)
                continue
            if k in ("mouse_move", "mouse_down", "mouse_up", "scroll") and ev.x is not None and ev.y is not None:
                self.pointer.pos = (int(ev.x), int(ev.y))
            x, y = self.pointer.pos
            if k == "mouse_move":
                if self.buttons:
                    self.drag_moves += 1
                self._post_mouse(WM_MOUSEMOVE, x, y)
            elif k == "mouse_down":
                self.buttons.add(ev.button)
                self._post_mouse(WM_LBUTTONDOWN if ev.button == "left" else WM_RBUTTONDOWN, x, y)
                self.capture_hwnd = self._target(x, y)
            elif k == "mouse_up":
                self.buttons.discard(ev.button)
                self._post_mouse(WM_LBUTTONUP if ev.button == "left" else WM_RBUTTONUP, x, y)
                if not self.buttons:
                    self.capture_hwnd = 0
            elif k == "scroll":
                u32, _ = _api()
                hwnd = self._target(x, y)
                if hwnd and ev.dy:
                    delta = -120 * ev.dy
                    u32.PostMessageW(W.HWND(hwnd), WM_MOUSEWHEEL, ((delta & 0xFFFF) << 16) | self._wparam(),
                                     ((y & 0xFFFF) << 16) | (x & 0xFFFF))
            elif k in ("key_down", "key_up"):
                key = ev.key
                if key in ("ctrl", "shift", "alt", "win"):
                    (self.mods.add if k == "key_down" else self.mods.discard)(key)
                vk = VK.get(key)
                if vk is not None:
                    self._post_key(WM_KEYDOWN if k == "key_down" else WM_KEYUP, vk)
            elif k == "text":
                for ch in ev.text:
                    if ch == "\n":
                        self._post_key(WM_KEYDOWN, 0x0D)
                        self._post_key(WM_KEYUP, 0x0D)
                    elif ch == "\t":
                        self._post_key(WM_KEYDOWN, 0x09)
                        self._post_key(WM_KEYUP, 0x09)
                    else:
                        self._post_key(WM_CHAR, ord(ch))
            time.sleep(0.002)

    def release_all(self) -> None:
        x, y = self.pointer.pos
        for b in list(self.buttons):
            self.post([InputEvent("mouse_up", x, y, button=b)])
        for m in list(self.mods):
            self.post([InputEvent("key_up", key=m)])

    def held(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return tuple(sorted(self.mods)), tuple(sorted(self.buttons))


class SandboxShell:
    """Only the benchmark's windows exist; the topmost one is in front."""

    def __init__(self, windows: Windows) -> None:
        self.windows = windows

    def foreground(self) -> WindowInfo | None:
        front = self.windows.list()
        return self.windows.info(front[0]) if front else None

    def window_at(self, sx: int, sy: int, include_own: bool = False) -> WindowInfo | None:
        for h in self.windows.list():
            x, y, w, hh = window_rect(h)
            if x <= sx < x + w and y <= sy < y + hh:
                return self.windows.info(h)
        return None

    def is_foreground(self, hwnd: int) -> bool:
        return True

    def activate(self, hwnd: int) -> bool:
        return True

    def open(self, target: str, *, activate: bool = True) -> ActionResult:
        return ActionResult(False, error="refused", detail="Nothing can be opened in the benchmark.")

    def register_own_window(self, hwnd: int) -> None:
        pass

    def exclude_from_capture(self, hwnd: int) -> bool:
        return True

    def is_elevated(self) -> bool:
        return False


class SandboxMonitor:
    """The kill switch, as far as the executor can tell: nothing on this desktop is the user's."""

    error = ""

    def healthy(self) -> bool:
        return True

    def probe(self, keyboard: bool = False) -> bool:
        return True

    def held_modifiers(self) -> frozenset[str]:
        return frozenset()

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


def first(items: Iterable[int]) -> int:
    return next(iter(items), 0)


class BenchElements:
    """UI Automation as it is, but for the keyboard focus: a window on a hidden desktop is never the active one, so
    Windows names no focused control there. An app that tells it in its state file ("focus") is believed."""

    def __init__(self, elements: Any, state: Any) -> None:
        self._elements, self._state = elements, state

    def __getattr__(self, name: str) -> Any:
        return getattr(self._elements, name)

    def focused_element(self, frame: Any, hwnd: int | None = None) -> Any:
        from ..core.types import Element

        focus = (self._state() or {}).get("focus")
        if not isinstance(focus, dict) or frame is None:
            return None
        x, y, w, h = focus["rect"]
        x0, y0 = frame.from_screen(x, y)
        x1, y1 = frame.from_screen(x + w, y + h)
        return Element(0, "field", str(focus.get("name") or ""), str(focus.get("value") or ""), focused=True,
                       rect=(x0, y0, x1 - x0, y1 - y0), screen_rect=(x, y, w, h))
