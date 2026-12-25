"""Screen capture through the GPU: Windows Graphics Capture (WGC) and DXGI Desktop Duplication.

GDI (``mss``, BitBlt) copies the desktop as GDI sees it. A game or a video player that
draws with DirectX flip-model swap chains, or in exclusive full screen, is black there.
Both APIs here read what the compositor (DWM) actually shows, so those come out as they
look. They are used by ``voxling.win.capture.ScreenCapture``; GDI stays as the last
fallback, and the masks (the shared window, hidden apps, password fields) are painted
on the pixels these return exactly as on GDI's, before anything is encoded.

* **WGC** (``Windows.Graphics.Capture``, Windows 10 1903+): one capture session per
  display, frames delivered by Windows as the screen changes; Voxling keeps only the
  newest. On Windows 10 Windows draws a yellow border around a captured display and
  there is no way to hide it; Windows 11 lets an app turn it off
  (``GraphicsCaptureSession.IsBorderRequired``). So "auto" uses WGC only where the
  border can be hidden.
* **DXGI Desktop Duplication** (Windows 8+): no border, frames pulled on demand,
  and Windows reports which rectangles changed (dirty and moved rects). "auto" uses it
  where WGC would show the border (all of Windows 10).

Both leave out windows marked ``WDA_EXCLUDEFROMCAPTURE`` (Voxling's own, see
``voxling.win.capture.own_windows_hidden``), and both give black for DRM-protected
video (PlayReady, Netflix in Edge, ...): Windows blanks that for every capture API.

D3D11 and DXGI are reached through comtypes with only the calls capture needs: an
interface's unused slots are placeholders that keep the vtable order. Every object
here is used under one lock (the D3D11 immediate context is not thread-safe); a grab
holds it for the copy and the read, a few milliseconds.
"""
from __future__ import annotations

import ctypes
import functools
import logging
import sys
import threading
import time
from ctypes import wintypes
from types import SimpleNamespace
from typing import Any

log = logging.getLogger("voxling.capture")

Rect = tuple[int, int, int, int]

DXGI_FORMAT_B8G8R8A8_UNORM = 87
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D11_SDK_VERSION = 7
D3D_DRIVER_TYPE_UNKNOWN = 0
D3D_DRIVER_TYPE_HARDWARE = 1

DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_MODE_ROTATION_UNSPECIFIED = 0
DXGI_MODE_ROTATION_IDENTITY = 1

MAX_RECTS = 48  # more changed rectangles than this are folded into their bounding box
LOCK_S = 2.0  # how long a grab waits for the one before it (they take 5 to 50 ms, a new session up to about 0.5 s)
FIRST_FRAME_MS = 250  # a new duplication or session: how long to wait for its first picture


class GpuCaptureError(RuntimeError):
    """This backend cannot capture (now or at all); the caller falls back to the next one."""


class GpuBusy(GpuCaptureError):
    """Another grab has held the GPU capture for ``LOCK_S``: Windows is not answering it."""


class _InTurn:
    """The lock of a GPU capture, waited for ``LOCK_S`` at most: a grab that never comes back must not take every
    later one, the closing of the capture and with them all of Voxling's looks at the screen down too."""

    def __init__(self, lock) -> None:
        self.lock = lock

    def __enter__(self) -> None:
        if not self.lock.acquire(timeout=LOCK_S):
            raise GpuBusy("an earlier grab has not come back")

    def __exit__(self, *_exc) -> None:
        self.lock.release()


class NoPictureYet(GpuCaptureError):
    """Nothing has been drawn since the capture started (an idle or sleeping display): this grab
    falls back, the backend stays."""


class Grabbed:
    """One grab: BGRA pixels of the asked rectangle, and what changed since the last grab of it."""

    __slots__ = ("raw", "width", "height", "dirty", "backend", "fresh")

    def __init__(self, raw: bytes, width: int, height: int, dirty: list[Rect] | None, backend: str,
                 fresh: bool = True) -> None:
        self.raw = raw
        self.width = width
        self.height = height
        self.dirty = dirty  # screen px rectangles changed since this backend's last grab of the display; None: unknown
        self.backend = backend
        self.fresh = fresh  # False: a picture taken after the asked moment did not come in time


EMPTY_SAMPLE = 389  # bytes between samples (not a multiple of 4, so every channel is looked at)


def is_empty(raw: bytes) -> bool:
    """True for a picture with nothing in it: every sampled byte zero, transparent black. The
    composed desktop is opaque (alpha 255) even where it is black, so this is a texture no frame
    was ever copied into, never a dark screen."""
    sample = raw if len(raw) <= 64 * 1024 else raw[::EMPTY_SAMPLE]
    return not sample.strip(b"\0")


# --------------------------------------------------------------------------- D3D11 / DXGI (comtypes)


@functools.cache
def _com() -> SimpleNamespace:
    """The interfaces and structures, made on first use (comtypes is Windows-only)."""
    from comtypes import GUID, HRESULT, STDMETHOD, IUnknown

    P = ctypes.POINTER
    UINT, BOOL, INT = wintypes.UINT, wintypes.BOOL, wintypes.INT
    VP = ctypes.c_void_p  # interface pointers passed in: an address (a comtypes pointer made by a cast would Release)

    def pad(name: str, n: int) -> list:
        return [STDMETHOD(HRESULT, f"_{name}{i}") for i in range(n)]

    class DXGI_RATIONAL(ctypes.Structure):
        _fields_ = [("Numerator", UINT), ("Denominator", UINT)]

    class DXGI_MODE_DESC(ctypes.Structure):
        _fields_ = [("Width", UINT), ("Height", UINT), ("RefreshRate", DXGI_RATIONAL), ("Format", UINT),
                    ("ScanlineOrdering", UINT), ("Scaling", UINT)]

    class DXGI_OUTDUPL_DESC(ctypes.Structure):
        _fields_ = [("ModeDesc", DXGI_MODE_DESC), ("Rotation", UINT), ("DesktopImageInSystemMemory", BOOL)]

    class DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
        _fields_ = [("Position", wintypes.POINT), ("Visible", BOOL)]

    class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
        _fields_ = [("LastPresentTime", ctypes.c_longlong), ("LastMouseUpdateTime", ctypes.c_longlong),
                    ("AccumulatedFrames", UINT), ("RectsCoalesced", BOOL), ("ProtectedContentMaskedOut", BOOL),
                    ("PointerPosition", DXGI_OUTDUPL_POINTER_POSITION), ("TotalMetadataBufferSize", UINT),
                    ("PointerShapeBufferSize", UINT)]

    class DXGI_OUTDUPL_MOVE_RECT(ctypes.Structure):
        _fields_ = [("SourcePoint", wintypes.POINT), ("DestinationRect", wintypes.RECT)]

    class DXGI_OUTPUT_DESC(ctypes.Structure):
        _fields_ = [("DeviceName", wintypes.WCHAR * 32), ("DesktopCoordinates", wintypes.RECT),
                    ("AttachedToDesktop", BOOL), ("Rotation", UINT), ("Monitor", wintypes.HMONITOR)]

    class DXGI_SAMPLE_DESC(ctypes.Structure):
        _fields_ = [("Count", UINT), ("Quality", UINT)]

    class D3D11_TEXTURE2D_DESC(ctypes.Structure):
        _fields_ = [("Width", UINT), ("Height", UINT), ("MipLevels", UINT), ("ArraySize", UINT), ("Format", UINT),
                    ("SampleDesc", DXGI_SAMPLE_DESC), ("Usage", UINT), ("BindFlags", UINT),
                    ("CPUAccessFlags", UINT), ("MiscFlags", UINT)]

    class D3D11_BOX(ctypes.Structure):
        _fields_ = [("left", UINT), ("top", UINT), ("front", UINT), ("right", UINT), ("bottom", UINT),
                    ("back", UINT)]

    class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
        _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", UINT), ("DepthPitch", UINT)]

    class ID3D11DeviceChild(IUnknown):
        _iid_ = GUID("{1841e5c8-16b0-489b-bcc8-44cfb0d5deae}")
        _methods_ = pad("dc", 4)

    class ID3D11Resource(ID3D11DeviceChild):
        _iid_ = GUID("{dc8e63f3-d12b-4952-b47b-5e45026a862d}")
        _methods_ = pad("res", 3)

    class ID3D11Texture2D(ID3D11Resource):
        _iid_ = GUID("{6f15aaf2-d208-4e89-9ab4-489535d34f9c}")
        _methods_ = [STDMETHOD(None, "GetDesc", [P(D3D11_TEXTURE2D_DESC)])]

    class ID3D11DeviceContext(ID3D11DeviceChild):
        _iid_ = GUID("{c0bfa96c-e089-44fb-8eaf-26f8796190da}")
        _methods_ = (
            pad("a", 7)  # VSSetConstantBuffers .. Draw
            + [STDMETHOD(HRESULT, "Map", [VP, UINT, UINT, UINT, P(D3D11_MAPPED_SUBRESOURCE)]),
               STDMETHOD(None, "Unmap", [VP, UINT])]
            + pad("b", 30)  # PSSetConstantBuffers .. RSSetScissorRects
            + [STDMETHOD(None, "CopySubresourceRegion", [VP, UINT, UINT, UINT, UINT, VP, UINT, P(D3D11_BOX)]),
               STDMETHOD(None, "CopyResource", [VP, VP])]
        )

    class ID3D11Device(IUnknown):
        _iid_ = GUID("{db6f6ddb-ac77-4e88-8253-819df9bbf140}")
        _methods_ = (
            pad("a", 2)  # CreateBuffer, CreateTexture1D
            + [STDMETHOD(HRESULT, "CreateTexture2D", [P(D3D11_TEXTURE2D_DESC), ctypes.c_void_p,
                                                      P(P(ID3D11Texture2D))])]
            + pad("b", 34)  # CreateTexture3D .. GetDeviceRemovedReason
            + [STDMETHOD(None, "GetImmediateContext", [P(P(ID3D11DeviceContext))])]
        )

    class IDXGIObject(IUnknown):
        _iid_ = GUID("{aec22fb8-76f3-4639-9be0-28eb43a67a2e}")
        _methods_ = pad("obj", 4)

    class IDXGIOutputDuplication(IDXGIObject):
        _iid_ = GUID("{191cfac3-a341-470d-b26e-a864f428319c}")
        _methods_ = [
            STDMETHOD(None, "GetDesc", [P(DXGI_OUTDUPL_DESC)]),
            STDMETHOD(HRESULT, "AcquireNextFrame", [UINT, P(DXGI_OUTDUPL_FRAME_INFO), P(P(IUnknown))]),
            STDMETHOD(HRESULT, "GetFrameDirtyRects", [UINT, P(wintypes.RECT), P(UINT)]),
            STDMETHOD(HRESULT, "GetFrameMoveRects", [UINT, P(DXGI_OUTDUPL_MOVE_RECT), P(UINT)]),
            STDMETHOD(HRESULT, "GetFramePointerShape"),
            STDMETHOD(HRESULT, "MapDesktopSurface"),
            STDMETHOD(HRESULT, "UnMapDesktopSurface"),
            STDMETHOD(HRESULT, "ReleaseFrame"),
        ]

    class IDXGIOutput(IDXGIObject):
        _iid_ = GUID("{ae02eedb-c735-4690-8d52-5a8dc20213aa}")
        _methods_ = [STDMETHOD(HRESULT, "GetDesc", [P(DXGI_OUTPUT_DESC)])] + pad("o", 11)

    class IDXGIOutput1(IDXGIOutput):
        _iid_ = GUID("{00cddea8-939b-4b83-a340-a685226666cc}")
        _methods_ = pad("o1", 3) + [
            STDMETHOD(HRESULT, "DuplicateOutput", [VP, P(P(IDXGIOutputDuplication))])]

    class IDXGIAdapter(IDXGIObject):
        _iid_ = GUID("{2411e7e1-12ac-4ccf-bd14-9798e8534dc0}")
        _methods_ = [STDMETHOD(HRESULT, "EnumOutputs", [UINT, P(P(IDXGIOutput))])] + pad("ad", 2)

    class IDXGIAdapter1(IDXGIAdapter):
        _iid_ = GUID("{29038f61-3839-4626-91fd-086879011a05}")
        _methods_ = pad("ad1", 1)

    class IDXGIFactory(IDXGIObject):
        _iid_ = GUID("{7b7166ec-21c7-44ae-b21a-c9ae321ae369}")
        _methods_ = pad("f", 5)

    class IDXGIFactory1(IDXGIFactory):
        _iid_ = GUID("{770aae78-f26f-4dba-a829-253c83d1b387}")
        _methods_ = [STDMETHOD(HRESULT, "EnumAdapters1", [UINT, P(P(IDXGIAdapter1))]),
                     STDMETHOD(BOOL, "IsCurrent")]

    class IDXGIDevice(IDXGIObject):
        _iid_ = GUID("{54ec77fa-1377-44e6-8c32-88fd5f44c84c}")
        _methods_ = pad("dev", 5)

    d3d11 = ctypes.WinDLL("d3d11")
    d3d11.D3D11CreateDevice.argtypes = [ctypes.c_void_p, UINT, ctypes.c_void_p, UINT, ctypes.c_void_p, UINT, UINT,
                                        P(P(ID3D11Device)), P(UINT), P(P(ID3D11DeviceContext))]
    d3d11.D3D11CreateDevice.restype = HRESULT
    dxgi = ctypes.WinDLL("dxgi")
    dxgi.CreateDXGIFactory1.argtypes = [P(GUID), P(P(IDXGIFactory1))]
    dxgi.CreateDXGIFactory1.restype = HRESULT
    kernel32 = ctypes.WinDLL("kernel32")
    del INT
    return SimpleNamespace(**{k: v for k, v in locals().items() if not k.startswith("_")})


def _hresult(exc: BaseException) -> int:
    return (getattr(exc, "hresult", None) or (exc.args[0] if exc.args and isinstance(exc.args[0], int) else 0)) & 0xFFFFFFFF


def _addr(pointer: Any) -> ctypes.c_void_p:
    """An interface pointer's address, for a call (no comtypes object that would Release it later)."""
    return ctypes.c_void_p(ctypes.cast(pointer, ctypes.c_void_p).value)


def qpc() -> int:
    """The performance counter now (the clock DXGI stamps frames with)."""
    now = ctypes.c_longlong(0)
    ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(now))
    return int(now.value)


class _Gpu:
    """One D3D11 device and its immediate context, and the readback of a texture."""

    def __init__(self, adapter: Any = None) -> None:
        c = _com()
        self.c = c
        self.device = ctypes.POINTER(c.ID3D11Device)()
        self.context = ctypes.POINTER(c.ID3D11DeviceContext)()
        level = wintypes.UINT(0)
        c.d3d11.D3D11CreateDevice(
            ctypes.cast(adapter, ctypes.c_void_p) if adapter else None,
            D3D_DRIVER_TYPE_UNKNOWN if adapter else D3D_DRIVER_TYPE_HARDWARE,
            None, D3D11_CREATE_DEVICE_BGRA_SUPPORT, None, 0, D3D11_SDK_VERSION,
            ctypes.byref(self.device), ctypes.byref(level), ctypes.byref(self.context))
        self._staging: dict[tuple[int, int], Any] = {}

    def staging(self, w: int, h: int) -> Any:
        tex = self._staging.get((w, h))
        if tex is None:
            c = self.c
            desc = c.D3D11_TEXTURE2D_DESC(Width=w, Height=h, MipLevels=1, ArraySize=1,
                                          Format=DXGI_FORMAT_B8G8R8A8_UNORM, SampleDesc=c.DXGI_SAMPLE_DESC(1, 0),
                                          Usage=D3D11_USAGE_STAGING, BindFlags=0,
                                          CPUAccessFlags=D3D11_CPU_ACCESS_READ, MiscFlags=0)
            tex = ctypes.POINTER(c.ID3D11Texture2D)()
            self.device.CreateTexture2D(ctypes.byref(desc), None, ctypes.byref(tex))
            if len(self._staging) >= 4:  # sizes asked for come and go (crops); keep a few
                self._staging.clear()
            self._staging[(w, h)] = tex
        return tex

    def copy(self, dst: Any, src: Any, box: tuple[int, int, int, int] | None = None) -> None:
        """GPU copy of ``src`` (or its ``box``: left, top, right, bottom) to the top left of ``dst``."""
        d, s = _addr(dst), _addr(src)
        if box is None:
            self.context.CopyResource(d, s)
        else:
            b = self.c.D3D11_BOX(box[0], box[1], 0, box[2], box[3], 1)
            self.context.CopySubresourceRegion(d, 0, 0, 0, 0, s, 0, ctypes.byref(b))

    def read(self, staging: Any, box: tuple[int, int, int, int]) -> bytes:
        """BGRA bytes of ``box`` (left, top, right, bottom) of a staging texture, rows packed."""
        import numpy as np

        res = _addr(staging)
        mapped = self.c.D3D11_MAPPED_SUBRESOURCE()
        self.context.Map(res, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped))
        try:
            left, top, right, bottom = box
            pitch = int(mapped.RowPitch)
            w = right - left
            if left == 0 and pitch == w * 4:
                return ctypes.string_at(mapped.pData + top * pitch, (bottom - top) * pitch)
            rows = (ctypes.c_ubyte * (pitch * bottom)).from_address(mapped.pData)
            arr = np.frombuffer(rows, dtype=np.uint8).reshape(bottom, pitch)
            return arr[top:bottom, left * 4:right * 4].tobytes()
        finally:
            self.context.Unmap(res, 0)


def _union(a: Rect, b: Rect) -> Rect:
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
    return (x0, y0, x1 - x0, y1 - y0)


def _overlaps(a: Rect, b: Rect) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _inside(a: Rect, b: Rect) -> bool:
    return b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3]


def _counts(rects: list[Rect], area: Rect | None, ignore: list[Rect] | None) -> bool:
    """Does any of these changes touch ``area`` outside every ``ignore`` rectangle?"""
    for r in rects:
        if area is not None and not _overlaps(r, area):
            continue
        if ignore and any(_inside(r, i) for i in ignore):
            continue
        return True
    return False


def fold_rects(rects: list[Rect]) -> list[Rect]:
    """At most ``MAX_RECTS`` rectangles: past that, their bounding box."""
    rects = [r for r in rects if r[2] > 0 and r[3] > 0]
    if len(rects) <= MAX_RECTS:
        return rects
    box = rects[0]
    for r in rects[1:]:
        box = _union(box, r)
    return [box]


# --------------------------------------------------------------------------- DXGI Desktop Duplication


class _DxgiOutput:
    """The duplication of one display. The desktop image of its last acquired frame is kept in a
    staging texture; a grab acquires whatever came since, copies it and reads the part asked for."""

    def __init__(self, gpu: _Gpu, output1: Any, rect: Rect) -> None:
        c = gpu.c
        self.gpu = gpu
        self.rect = rect
        self.dupl = ctypes.POINTER(c.IDXGIOutputDuplication)()
        output1.DuplicateOutput(_addr(gpu.device), ctypes.byref(self.dupl))
        desc = c.DXGI_OUTDUPL_DESC()
        self.dupl.GetDesc(ctypes.byref(desc))
        if desc.Rotation not in (DXGI_MODE_ROTATION_UNSPECIFIED, DXGI_MODE_ROTATION_IDENTITY):
            raise GpuCaptureError("a rotated display (Desktop Duplication gives it unrotated)")
        self.size = (int(desc.ModeDesc.Width), int(desc.ModeDesc.Height))
        if self.size != (rect[2], rect[3]):
            raise GpuCaptureError(f"display size {self.size} is not its desktop size {rect[2:]}")
        self.image = gpu.staging(*self.size)
        self.gpu._staging.pop(self.size, None)  # this one is the display's own, not shared with crops
        self.have = False  # the staging texture holds a picture
        self.waited = False  # a grab already waited for the first picture
        self.present = 0  # QPC time of that picture
        self.changed: list[Rect] = []  # screen px, since the last grab
        self.changed_at = 0  # QPC time of the last frame that changed the picture
        self.protected = False

    def _rects(self, info: Any) -> list[Rect]:
        c = self.gpu.c
        size = int(info.TotalMetadataBufferSize)
        if size <= 0:
            return []
        ox, oy = self.rect[0], self.rect[1]
        out: list[Rect] = []
        need = wintypes.UINT(0)
        moves = (c.DXGI_OUTDUPL_MOVE_RECT * (size // ctypes.sizeof(c.DXGI_OUTDUPL_MOVE_RECT) + 1))()
        try:
            self.dupl.GetFrameMoveRects(ctypes.sizeof(moves), moves, ctypes.byref(need))
            for m in moves[: need.value // ctypes.sizeof(c.DXGI_OUTDUPL_MOVE_RECT)]:
                d = m.DestinationRect
                w, h = d.right - d.left, d.bottom - d.top
                out.append((ox + d.left, oy + d.top, w, h))  # where it moved to
                out.append((ox + m.SourcePoint.x, oy + m.SourcePoint.y, w, h))  # and what it uncovered
        except Exception:  # noqa: BLE001 - unknown changes: the whole display
            return [self.rect]
        dirty = (wintypes.RECT * (size // ctypes.sizeof(wintypes.RECT) + 1))()
        try:
            self.dupl.GetFrameDirtyRects(ctypes.sizeof(dirty), dirty, ctypes.byref(need))
            for d in dirty[: need.value // ctypes.sizeof(wintypes.RECT)]:
                out.append((ox + d.left, oy + d.top, d.right - d.left, d.bottom - d.top))
        except Exception:  # noqa: BLE001
            return [self.rect]
        return out

    def pump(self, timeout_ms: int) -> bool:
        """Take the next frame within ``timeout_ms``; True when its picture changed (and is copied)."""
        c = self.gpu.c
        info = c.DXGI_OUTDUPL_FRAME_INFO()
        resource = ctypes.POINTER(c.IUnknown)()
        try:
            self.dupl.AcquireNextFrame(max(0, int(timeout_ms)), ctypes.byref(info), ctypes.byref(resource))
        except Exception as exc:  # noqa: BLE001 - comtypes raises COMError (or OSError) on a failed HRESULT
            hr = _hresult(exc)
            if hr == DXGI_ERROR_WAIT_TIMEOUT:
                return False
            raise GpuCaptureError(f"AcquireNextFrame failed ({hr:#x})") from exc
        try:
            if not info.LastPresentTime:
                # Only the pointer moved, or this is the frame a new duplication starts with: its
                # desktop image is empty (all zeros) until something is drawn. Never take it as a picture.
                return False
            self.changed.extend(self._rects(info) if self.have else [self.rect])
            if len(self.changed) > MAX_RECTS * 4:
                self.changed = fold_rects(self.changed)
            texture = resource.QueryInterface(c.ID3D11Texture2D)
            self.gpu.copy(self.image, texture)
            # Read one pixel row's worth now: Map waits for the copy, so the desktop image is not
            # touched again (by the next AcquireNextFrame) while the GPU still reads it.
            self.gpu.read(self.image, (0, 0, 1, 1))
            self.have = True
            self.present = int(info.LastPresentTime) or qpc()
            self.changed_at = self.present
            self.protected = bool(info.ProtectedContentMaskedOut)
            return True
        finally:
            try:
                self.dupl.ReleaseFrame()
            except Exception:  # noqa: BLE001
                pass

    def grab(self, box: Rect, after: int | None, wait_ms: int) -> Grabbed:
        """``box`` (screen px, inside this display). ``after``: a picture from after that QPC time is
        wanted (Voxling's windows were just left out), waited for up to ``wait_ms``."""
        # The first grab waits a moment for a first picture; later ones on a display that still drew
        # nothing do not (each would cost that wait before falling back).
        first_wait = FIRST_FRAME_MS if not self.have and not self.waited else 0
        self.waited = True
        first_until = time.monotonic() + first_wait / 1000
        self.pump(first_wait)
        while not self.have and time.monotonic() < first_until:  # past the empty frame it starts with
            self.pump(max(1, int((first_until - time.monotonic()) * 1000)))
        while self.pump(0):  # everything that is already there
            pass
        deadline = time.monotonic() + wait_ms / 1000
        fresh = after is None or self.present >= after
        while self.have and not fresh and time.monotonic() < deadline:
            left_ms = max(1, int((deadline - time.monotonic()) * 1000))
            if self.pump(left_ms):
                fresh = after is None or self.present >= after
        if not self.have:
            raise NoPictureYet("no picture from Desktop Duplication yet")
        x, y, w, h = box
        ox, oy = self.rect[0], self.rect[1]
        raw = self.gpu.read(self.image, (x - ox, y - oy, x - ox + w, y - oy + h))
        changed = None
        if tuple(box) == tuple(self.rect):  # a crop leaves them for the next whole-display grab
            changed, self.changed = fold_rects(self.changed), []
        return Grabbed(raw, w, h, changed, "dxgi", fresh)

    def close(self) -> None:
        """Let the duplication go now (a display allows only one per device at a time)."""
        self.dupl = None
        self.image = None

    def wait_change(self, since: int, timeout_s: float, area: Rect | None = None,
                    ignore: list[Rect] | None = None) -> bool:
        """Did the picture change in ``area`` after ``since`` (QPC), waiting up to ``timeout_s``?
        Changes wholly inside an ``ignore`` rectangle (Voxling's own windows) do not count. The
        changes found stay queued for the next grab's dirty rects."""
        deadline = time.monotonic() + timeout_s
        first = True
        while True:
            left = deadline - time.monotonic()
            if left <= 0 and not first:
                return False
            mark = len(self.changed)
            got = self.pump(0 if first else max(1, int(left * 1000)))
            first = False
            if got and self.present > since and _counts(self.changed[mark:] or [self.rect], area, ignore):
                return True


class DxgiCapture:
    """Desktop Duplication for every display, made on first use of each."""

    name = "dxgi"

    def __init__(self) -> None:
        c = _com()
        self.c = c
        self.factory = ctypes.POINTER(c.IDXGIFactory1)()
        c.dxgi.CreateDXGIFactory1(ctypes.byref(c.IDXGIFactory1._iid_), ctypes.byref(self.factory))
        self._gpus: dict[int, _Gpu] = {}
        self._outputs: dict[Rect, _DxgiOutput] = {}
        self._lock = threading.RLock()

    def _find(self, rect: Rect) -> _DxgiOutput:
        out = self._outputs.get(rect)
        if out is not None:
            return out
        c = self.c
        index = 0
        while True:
            adapter = ctypes.POINTER(c.IDXGIAdapter1)()
            try:
                self.factory.EnumAdapters1(index, ctypes.byref(adapter))
            except Exception as exc:  # noqa: BLE001
                if _hresult(exc) == DXGI_ERROR_NOT_FOUND:
                    break
                raise
            o = 0
            while True:
                output = ctypes.POINTER(c.IDXGIOutput)()
                try:
                    adapter.EnumOutputs(o, ctypes.byref(output))
                except Exception as exc:  # noqa: BLE001
                    if _hresult(exc) == DXGI_ERROR_NOT_FOUND:
                        break
                    raise
                desc = c.DXGI_OUTPUT_DESC()
                output.GetDesc(ctypes.byref(desc))
                d = desc.DesktopCoordinates
                if desc.AttachedToDesktop and (d.left, d.top, d.right - d.left, d.bottom - d.top) == rect:
                    gpu = self._gpus.get(index)
                    if gpu is None:
                        gpu = self._gpus[index] = _Gpu(adapter)
                    out = _DxgiOutput(gpu, output.QueryInterface(c.IDXGIOutput1), rect)
                    self._outputs[rect] = out
                    return out
                o += 1
            index += 1
        raise GpuCaptureError(f"no DXGI output at {rect}")

    def grab(self, display_rect: Rect, box: Rect, after: int | None = None, wait_ms: int = 0) -> Grabbed:
        with _InTurn(self._lock):
            out = self._find(display_rect)
            try:
                return out.grab(box, after, wait_ms)
            except NoPictureYet:
                raise
            except GpuCaptureError:
                # Access lost (a mode change, a full-screen app taking over, the secure desktop): once more.
                self._drop(display_rect)
                return self._find(display_rect).grab(box, after, wait_ms)

    def _drop(self, rect: Rect) -> None:
        out = self._outputs.pop(rect, None)
        if out is not None:
            out.close()

    def wait_change(self, display_rect: Rect, since: int, timeout_s: float, area: Rect | None = None,
                    ignore: list[Rect] | None = None) -> bool:
        end = time.monotonic() + timeout_s
        while True:  # in slices, so a grab from another thread (a live frame) is not held up
            with _InTurn(self._lock):
                out = self._find(display_rect)
                if not out.have:
                    raise NoPictureYet("nothing drawn yet")
                try:
                    if out.wait_change(since, min(0.05, max(0.0, end - time.monotonic())), area, ignore):
                        return True
                except GpuCaptureError:
                    self._drop(display_rect)
                    raise
            if time.monotonic() >= end:
                return False

    def close(self) -> None:
        try:
            with _InTurn(self._lock):
                for rect in list(self._outputs):
                    self._drop(rect)
                self._gpus.clear()
        except GpuBusy:
            pass  # in use by a grab that hangs: let go with it


# --------------------------------------------------------------------------- Windows Graphics Capture


@functools.cache
def _winrt() -> SimpleNamespace:
    import winrt.windows.graphics.capture as cap
    import winrt.windows.graphics.capture.interop as cap_interop
    import winrt.windows.graphics.directx as dx
    import winrt.windows.graphics.directx.direct3d11.interop as d3d_interop

    return SimpleNamespace(cap=cap, cap_interop=cap_interop, dx=dx, d3d_interop=d3d_interop)


_apartment = threading.local()


def _init_apartment() -> None:
    if getattr(_apartment, "done", False):
        return
    _apartment.done = True
    try:
        import winrt.runtime as rt

        rt.init_apartment(rt.MTA)
    except Exception:  # noqa: BLE001 - already initialised (an STA thread: Qt's, comtypes'): agile objects still work
        pass


def wgc_supported() -> bool:
    """Is Windows Graphics Capture there (Windows 10 1903+, the packages installed)?"""
    if sys.platform != "win32":
        return False
    try:
        return bool(_winrt().cap.GraphicsCaptureSession.is_supported())
    except Exception:  # noqa: BLE001
        return False


class _WgcSource:
    """One capture session (a display, or one window). Windows hands over frames as the picture
    changes; the newest is kept (older ones go back to the pool at once, so it never fills)."""

    def __init__(self, gpu: _Gpu, winrt_device: Any, item: Any, origin: tuple[int, int]) -> None:
        w = _winrt()
        self.gpu = gpu
        self.origin = origin
        self.item = item
        size = item.size
        self.size = (int(size.width), int(size.height))
        self._cond = threading.Condition()
        self._latest: Any = None
        self._in_use: Any = None  # the frame a grab is reading
        self.present = 0  # QPC of the newest frame
        self.changed_at = 0
        self.frames = 0
        self.closed = False
        self.pool = w.cap.Direct3D11CaptureFramePool.create_free_threaded(
            winrt_device, w.dx.DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED, 2, size)
        self.session = self.pool.create_capture_session(item)
        try:
            self.session.is_cursor_capture_enabled = False
        except Exception:  # noqa: BLE001
            pass
        self.borderless = False
        try:
            self.session.is_border_required = False
            self.borderless = not bool(self.session.is_border_required)
        except Exception:  # noqa: BLE001 - before Windows 11 the border cannot be turned off
            pass
        self._token = self.pool.add_frame_arrived(self._arrived)
        try:
            self._closed_token = item.add_closed(self._item_closed)
        except Exception:  # noqa: BLE001
            self._closed_token = None
        self.session.start_capture()

    def _arrived(self, pool: Any, _args: Any) -> None:
        try:
            frame = pool.try_get_next_frame()
        except Exception:  # noqa: BLE001
            return
        if frame is None:
            return
        # When it arrived, not the frame's own system_relative_time: that is the time it is meant to
        # be shown, about two refreshes ahead, so a frame composed before Voxling's windows were left
        # out carries a later time than that and would pass for a fresh one.
        stamp = qpc()
        # Never wait here for a grab's GPU work: this runs on Windows' capture thread, which a grab's
        # copy may be waiting for. The lock is only held to swap references.
        with self._cond:
            old, self._latest = self._latest, frame
            if old is not None and old is self._in_use:
                old = None  # the grab reading it closes it when done
            self.present = stamp
            self.changed_at = stamp
            self.frames += 1
            self._cond.notify_all()
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass

    def _item_closed(self, *_args: Any) -> None:
        with self._cond:
            self.closed = True
            self._cond.notify_all()

    def grab(self, box: Rect | None, after: int | None, wait_ms: int) -> Grabbed:
        deadline = time.monotonic() + (max(wait_ms, FIRST_FRAME_MS) if self._latest is None else wait_ms) / 1000
        with self._cond:
            while not self.closed and (self._latest is None or (after is not None and self.present < after)):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self.closed:
                raise GpuCaptureError("the captured display or window is gone")
            frame = self._latest
            if frame is None:
                raise NoPictureYet("no picture from Windows Graphics Capture yet")
            fresh = after is None or self.present >= after
            content = frame.content_size
            fw, fh = int(content.width), int(content.height)
            if (fw, fh) != self.size:
                raise GpuCaptureError("the display changed size")
            if box is None:
                bx, by, bw, bh = 0, 0, fw, fh
            else:
                bx, by, bw, bh = box[0] - self.origin[0], box[1] - self.origin[1], box[2], box[3]
                if bx < 0 or by < 0 or bx + bw > fw or by + bh > fh:
                    raise GpuCaptureError("the asked area is outside the captured picture")
            self._in_use = frame  # kept open (not handed back to the pool) until it is read
        try:
            c = self.gpu.c
            surface = _winrt().d3d_interop.get_dxgi_surface_from_object(frame.surface)
            if not surface:
                raise GpuCaptureError("no surface in the frame")
            texture = ctypes.cast(surface, ctypes.POINTER(c.IUnknown)).QueryInterface(c.ID3D11Texture2D)
            staging = self.gpu.staging(bw, bh)
            self.gpu.copy(staging, texture, (bx, by, bx + bw, by + bh))
            raw = self.gpu.read(staging, (0, 0, bw, bh))  # Map waits for the copy
        finally:
            with self._cond:
                self._in_use = None
                stale = frame is not self._latest
            if stale:  # a newer one came meanwhile: this one goes back to the pool now
                try:
                    frame.close()
                except Exception:  # noqa: BLE001
                    pass
        return Grabbed(raw, bw, bh, None, "wgc", fresh)

    def close(self) -> None:
        for step in (lambda: self.pool.remove_frame_arrived(self._token), self.session.close, self.pool.close):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        with self._cond:
            frame, self._latest = self._latest, None
        if frame is not None:
            try:
                frame.close()
            except Exception:  # noqa: BLE001
                pass


_MONITOR_DEFAULTTONEAREST = 2


def _monitor_at(rect: Rect) -> int:
    u = ctypes.windll.user32
    u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    u.MonitorFromPoint.restype = wintypes.HMONITOR
    return int(u.MonitorFromPoint(wintypes.POINT(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2),
                                  _MONITOR_DEFAULTTONEAREST) or 0)


class WgcCapture:
    """Windows Graphics Capture: one session per display, started on its first grab and kept."""

    name = "wgc"

    def __init__(self) -> None:
        if not wgc_supported():
            raise GpuCaptureError("Windows Graphics Capture is not available")
        _init_apartment()
        w = _winrt()
        self.gpu = _Gpu()
        c = self.gpu.c
        dxgi_device = self.gpu.device.QueryInterface(c.IDXGIDevice)
        self.winrt_device = w.d3d_interop.create_direct3d11_device_from_dxgi_device(
            ctypes.cast(dxgi_device, ctypes.c_void_p).value)
        self._sources: dict[Rect, _WgcSource] = {}
        self._lock = threading.RLock()
        self.borderless: bool | None = None  # known after the first session starts

    def _source(self, rect: Rect) -> _WgcSource:
        src = self._sources.get(rect)
        if src is not None and not src.closed:
            return src
        if src is not None:
            src.close()
        _init_apartment()
        hmon = _monitor_at(rect)
        if not hmon:
            raise GpuCaptureError(f"no monitor at {rect}")
        item = _winrt().cap_interop.create_for_monitor(hmon)
        src = _WgcSource(self.gpu, self.winrt_device, item, (rect[0], rect[1]))
        if src.size != (rect[2], rect[3]):
            src.close()
            raise GpuCaptureError(f"display size {src.size} is not its desktop size {rect[2:]}")
        self.borderless = src.borderless
        self._sources[rect] = src
        return src

    def grab(self, display_rect: Rect, box: Rect, after: int | None = None, wait_ms: int = 0) -> Grabbed:
        with _InTurn(self._lock):
            src = self._source(display_rect)
            try:
                return src.grab(box, after, wait_ms)
            except NoPictureYet:
                raise
            except GpuCaptureError:
                src.close()
                self._sources.pop(display_rect, None)
                return self._source(display_rect).grab(box, after, wait_ms)

    def grab_window(self, hwnd: int, wait_ms: int = FIRST_FRAME_MS) -> Grabbed:
        """One window's own pixels, even where it is covered (a session made for this grab).
        Not used for sharing: a window's menus and dialogs are other windows and would be missing."""
        with _InTurn(self._lock):
            _init_apartment()
            item = _winrt().cap_interop.create_for_window(int(hwnd))
            src = _WgcSource(self.gpu, self.winrt_device, item, (0, 0))
            try:
                return src.grab(None, None, wait_ms)
            finally:
                src.close()

    def close(self) -> None:
        try:
            with _InTurn(self._lock):
                for src in self._sources.values():
                    src.close()
                self._sources.clear()
        except GpuBusy:
            pass  # in use by a grab that hangs: let go with it
