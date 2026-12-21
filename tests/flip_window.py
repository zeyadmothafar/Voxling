"""A test window drawn with Direct3D 11 through a flip-model swap chain (``DXGI_SWAP_EFFECT_FLIP_DISCARD``),
the way games and video players draw. Covering a whole display it is "independent flip": the
compositor hands the screen to it, and GDI (BitBlt) sees black or an old picture there.

``FlipWindow(rect, colour)`` opens it on its own thread, clears it to ``colour`` (RGB 0..255) and
presents every frame (``animate``: the colour drifts, so the screen keeps changing; ``still``: a few frames,
then none, so nothing is composed until something else changes). Nothing of the
user's screen is read here. Windows only."""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
PM_REMOVE = 1

_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", _WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


class _SAMPLE(ctypes.Structure):
    _fields_ = [("Count", wintypes.UINT), ("Quality", wintypes.UINT)]


class _SWAP_CHAIN_DESC1(ctypes.Structure):
    _fields_ = [("Width", wintypes.UINT), ("Height", wintypes.UINT), ("Format", wintypes.UINT), ("Stereo", wintypes.BOOL),
                ("SampleDesc", _SAMPLE), ("BufferUsage", wintypes.UINT), ("BufferCount", wintypes.UINT),
                ("Scaling", wintypes.UINT), ("SwapEffect", wintypes.UINT), ("AlphaMode", wintypes.UINT),
                ("Flags", wintypes.UINT)]


class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> "_GUID":
        h = text.strip("{}").replace("-", "")
        return cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                   (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:])))


IID_FACTORY2 = "{50c83a1c-e072-4c48-87b0-3630fa36a6d0}"
IID_TEXTURE2D = "{6f15aaf2-d208-4e89-9ab4-489535d34f9c}"


def _vcall(obj: int, index: int, restype, argtypes, *args):
    vtable = ctypes.cast(ctypes.c_void_p(obj), ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])
    return fn(obj, *args)


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} failed ({hr & 0xFFFFFFFF:#x})")


class FlipWindow:
    def __init__(self, rect: tuple[int, int, int, int], colour: tuple[int, int, int], *, animate: bool = False,
                 still: bool = False, title: str = "voxling-flip-test") -> None:
        self.rect = rect
        self.colour = colour
        self.animate = animate
        self.still = still  # draw a few frames, then nothing: the compositor has no reason to compose again
        self.title = title
        self.hwnd = 0
        self.presents = 0
        self.error: BaseException | None = None
        self._ready = threading.Event()
        self._halt = threading.Event()
        self._thread = threading.Thread(target=self._run, name="flip-window", daemon=True)

    def __enter__(self) -> "FlipWindow":
        self._thread.start()
        if not self._ready.wait(5):
            raise TimeoutError("the flip-model window did not open")
        if self.error is not None:
            raise self.error
        time.sleep(0.3)  # shown and composed (or flipped) a few times
        return self

    def __exit__(self, *_exc) -> None:
        self._halt.set()
        self._thread.join(5)

    def _run(self) -> None:
        try:
            self._loop()
        except BaseException as exc:  # noqa: BLE001
            self.error = exc
            self._ready.set()

    def _loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                           wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                        wintypes.UINT]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE  # not the default int: a 64-bit handle
        proc = _WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
        name = f"VoxlingFlipTest{id(self)}"
        wc = _WNDCLASSW(lpfnWndProc=proc, lpszClassName=name, hInstance=kernel32.GetModuleHandleW(None))
        user32.RegisterClassW(ctypes.byref(wc))
        x, y, w, h = self.rect
        self.hwnd = user32.CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, name, self.title,
                                           WS_POPUP | WS_VISIBLE, x, y, w, h, None, None, wc.hInstance, None)
        if not self.hwnd:
            raise OSError(f"CreateWindowExW failed ({ctypes.get_last_error()})")
        d3d11 = ctypes.WinDLL("d3d11")
        dxgi = ctypes.WinDLL("dxgi")
        device, context, level = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.UINT()
        _check(d3d11.D3D11CreateDevice(None, 1, None, 0x20, None, 0, 7, ctypes.byref(device), ctypes.byref(level),
                                       ctypes.byref(context)), "D3D11CreateDevice")
        factory = ctypes.c_void_p()
        _check(dxgi.CreateDXGIFactory1(ctypes.byref(_GUID.parse(IID_FACTORY2)), ctypes.byref(factory)),
               "CreateDXGIFactory1")
        desc = _SWAP_CHAIN_DESC1(Width=w, Height=h, Format=87, SampleDesc=_SAMPLE(1, 0), BufferUsage=0x20,
                                 BufferCount=2, Scaling=0, SwapEffect=4, AlphaMode=0, Flags=0)  # FLIP_DISCARD
        chain = ctypes.c_void_p()
        _check(_vcall(factory.value, 15, ctypes.c_long,
                      [ctypes.c_void_p, wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.POINTER(ctypes.c_void_p)],
                      device, self.hwnd, ctypes.byref(desc), None, None, ctypes.byref(chain)),
               "CreateSwapChainForHwnd")
        buffer = ctypes.c_void_p()
        _check(_vcall(chain.value, 9, ctypes.c_long, [wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                      0, ctypes.byref(_GUID.parse(IID_TEXTURE2D)), ctypes.byref(buffer)), "GetBuffer")
        rtv = ctypes.c_void_p()
        _check(_vcall(device.value, 9, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                      buffer, None, ctypes.byref(rtv)), "CreateRenderTargetView")
        msg = wintypes.MSG()
        self._ready.set()
        t0 = time.monotonic()
        try:
            while not self._halt.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                if self.still and self.presents >= 4:
                    time.sleep(0.005)
                    continue
                r, g, b = self.colour
                if self.animate:
                    g = int(g + 60 * (1 + __import__("math").sin((time.monotonic() - t0) * 6))) % 256
                rgba = (ctypes.c_float * 4)(r / 255, g / 255, b / 255, 1.0)
                # OMSetRenderTargets (33) then ClearRenderTargetView (50): flip model unbinds after each Present.
                _vcall(context.value, 33, None, [wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p],
                       1, ctypes.byref(rtv), None)
                _vcall(context.value, 50, None, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)], rtv, rgba)
                _vcall(chain.value, 8, ctypes.c_long, [wintypes.UINT, wintypes.UINT], 1, 0)  # Present, vsync
                self.presents += 1
        finally:
            for obj in (rtv, buffer, chain, factory, context, device):
                if obj.value:
                    _vcall(obj.value, 2, wintypes.ULONG, [])  # Release
            user32.DestroyWindow(self.hwnd)
            user32.UnregisterClassW(name, wc.hInstance)


if __name__ == "__main__":  # another process's window: python flip_window.py x y w h r g b [seconds]
    import sys

    a = [int(v) for v in sys.argv[1:8]]
    seconds = float(sys.argv[8]) if len(sys.argv) > 8 else 10.0
    with FlipWindow(tuple(a[:4]), tuple(a[4:7])):
        print("ready", flush=True)
        time.sleep(seconds)
