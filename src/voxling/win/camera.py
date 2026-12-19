"""The webcam: a list of cameras and JPEG frames from one of them.

Frames are the same ``Frame`` the screen capture returns (JPEG bytes, width,
height, a thumbnail), so a live conversation sends them like screen frames.
``region`` is the camera's own picture size, not a place on the screen, and
``display_id`` is 0 (no display): nothing may be clicked on a camera frame.

OpenCV (``opencv-python-headless``) is imported only when a camera is turned
on, so Voxling starts without it. Camera names come from Media Foundation (no
camera is opened to list them); its order is the order OpenCV's Media
Foundation backend uses for camera indexes.

Every ``CameraSource`` method is thread-safe and blocking: from asyncio, call
them through ``asyncio.to_thread``. ``close`` always releases the device (the
camera light goes off), also after an error, and may be called any number of
times from any thread.
"""
from __future__ import annotations

import ctypes
import io
import logging
import os
import sys
import threading
import time
import uuid
from typing import Any, Callable

from voxling.core.text import N_
from voxling.core.types import Frame
from voxling.win.capture import fit_size

log = logging.getLogger("voxling.camera")

NO_OPENCV = N_("The camera needs OpenCV, which is not installed. Install the opencv-python-headless package, "
               "then try again.")
NO_CAMERA = N_("Voxling could not find a camera. Check that one is connected and turned on.")
CAMERA_MISSING = N_("Voxling could not find that camera. It may have been unplugged.")
BLOCKED = N_("Windows privacy settings block desktop apps from using the camera. Open Settings > "
             "Privacy & security > Camera and turn on \"Camera access\" and \"Let desktop apps access your camera\".")
BUSY_OR_BLOCKED = N_("The camera could not be turned on. Another app may be using it (close video calls and the "
                     "Camera app), or Windows may be blocking it: check Settings > Privacy & security > Camera > "
                     "\"Let desktop apps access your camera\".")
LOST = N_("The camera stopped sending pictures. It may have been unplugged or taken by another app.")
CAMERA_OFF = N_("The camera is turned off.")


class CameraError(RuntimeError):
    """A plain sentence for the user (marked for translation)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# Requested picture size; the camera picks its nearest mode.
REQUEST_W, REQUEST_H = 1280, 720
WARMUP_S = 1.5  # how long dark frames after opening are skipped
START_TIMEOUT_S = 4.0  # how long a camera may take to send its first frame
READ_TIMEOUT_S = 2.0  # how long ``grab`` retries before the camera counts as lost
DARK_MEAN = 12.0  # mean brightness (0..255) below which a warm-up frame counts as dark
FRESH_WAIT_S = 0.012  # a grab that waited at least this long got a new frame, not a buffered one
MAX_DRAIN = 8  # at most this many buffered frames are dropped per grab
WARM_FRAME_FRESH_S = 0.25  # the warm-up's last frame serves the first grab only this soon after it
LIST_TIMEOUT_S = 2.0


# --------------------------------------------------------------------------- OpenCV


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _load_cv2():
    """``cv2``, or ``CameraError(NO_OPENCV)``."""
    # Opening a camera through Media Foundation is much faster without its hardware transforms, and
    # OpenCV's own warnings ("can't grab frame") would only clutter the console.
    os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")
    os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
    try:
        import cv2
    except ImportError:
        raise CameraError(NO_OPENCV) from None
    return cv2


def _backends(cv2) -> list[int]:
    """Media Foundation first, DirectShow as the fallback."""
    return [api for api in (getattr(cv2, "CAP_MSMF", None), getattr(cv2, "CAP_DSHOW", None)) if api is not None]


def _brightness(img) -> float:
    """Mean brightness 0..255 of a BGR image, from a sample of its pixels."""
    try:
        return float(img[::8, ::8].mean())
    except Exception:  # noqa: BLE001 - not an array: count it as bright, it is not a warm-up frame
        return 255.0


def _release(cap) -> None:
    try:
        cap.release()
    except Exception:  # noqa: BLE001 - nothing more can be done; the device is gone with the object
        log.warning("releasing the camera failed", exc_info=True)


# --------------------------------------------------------------------------- Windows


def _privacy_blocked() -> bool:
    """Windows' privacy settings deny desktop apps the camera (as far as the registry says)."""
    if sys.platform != "win32":
        return False
    import winreg

    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"
    for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, ""), (winreg.HKEY_CURRENT_USER, ""),
                      (winreg.HKEY_CURRENT_USER, r"\NonPackaged")):
        try:
            with winreg.OpenKey(hive, base + sub) as key:
                value, _kind = winreg.QueryValueEx(key, "Value")
        except OSError:
            continue
        if str(value).strip().lower() == "deny":
            return True
    return False


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


_MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE = "c60ac5fe-252a-478f-a0ef-bc8fa5f7cad3"
_MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID = "8ac3587a-4ae7-42d8-99e0-0a6013eef90f"
_MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME = "60d0e559-52f8-4fa2-bbce-acdb34a8ec01"
_MF_VERSION = 0x00020070
_MFSTARTUP_LITE = 1
# IMFAttributes vtable slots (IUnknown's three methods first), from mfobjects.h.
_RELEASE, _GET_ALLOCATED_STRING, _SET_GUID = 2, 13, 24


def _com_call(ptr, slot: int, *args, argtypes: tuple = ()) -> int:
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
    return proto(vtable[slot])(ptr, *args)


def _mf_names() -> list[str]:
    """Video capture devices from Media Foundation, in its order. Raises OSError when it cannot tell."""
    ole32 = ctypes.WinDLL("ole32")
    mfplat = ctypes.WinDLL("mfplat")
    mf = ctypes.WinDLL("mf")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    mfplat.MFStartup.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    mfplat.MFStartup.restype = ctypes.c_long
    mfplat.MFShutdown.restype = ctypes.c_long
    mfplat.MFCreateAttributes.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32]
    mfplat.MFCreateAttributes.restype = ctypes.c_long
    mf.MFEnumDeviceSources.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
                                       ctypes.POINTER(ctypes.c_uint32)]
    mf.MFEnumDeviceSources.restype = ctypes.c_long

    com = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; this is a thread of our own
    started = False
    attrs = ctypes.c_void_p()
    array = ctypes.POINTER(ctypes.c_void_p)()
    count = ctypes.c_uint32(0)
    try:
        if mfplat.MFStartup(_MF_VERSION, _MFSTARTUP_LITE) < 0:
            raise OSError("MFStartup failed")
        started = True
        if mfplat.MFCreateAttributes(ctypes.byref(attrs), 1) < 0 or not attrs:
            raise OSError("MFCreateAttributes failed")
        key, vidcap = _GUID.of(_MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE), _GUID.of(_MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID)
        if _com_call(attrs, _SET_GUID, ctypes.byref(key), ctypes.byref(vidcap),
                     argtypes=(ctypes.POINTER(_GUID), ctypes.POINTER(_GUID))) < 0:
            raise OSError("SetGUID failed")
        if mf.MFEnumDeviceSources(attrs, ctypes.byref(array), ctypes.byref(count)) < 0:
            raise OSError("MFEnumDeviceSources failed")
        names: list[str] = []
        name_key = _GUID.of(_MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME)
        for i in range(count.value):
            activate = array[i]
            text = ctypes.c_wchar_p()
            length = ctypes.c_uint32(0)
            try:
                hr = _com_call(activate, _GET_ALLOCATED_STRING, ctypes.byref(name_key), ctypes.byref(text),
                               ctypes.byref(length), argtypes=(ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_wchar_p),
                                                               ctypes.POINTER(ctypes.c_uint32)))
                names.append((text.value or "").strip() if hr >= 0 else "")
                if text:
                    ole32.CoTaskMemFree(ctypes.cast(text, ctypes.c_void_p))
            finally:
                if activate:
                    _com_call(activate, _RELEASE)
        return names
    finally:
        if array:
            ole32.CoTaskMemFree(ctypes.cast(array, ctypes.c_void_p))
        if attrs:
            _com_call(attrs, _RELEASE)
        if started:
            mfplat.MFShutdown()
        if com in (0, 1):  # S_OK, S_FALSE: this call initialised COM on the thread
            ole32.CoUninitialize()


def _mf_cameras(timeout: float = LIST_TIMEOUT_S) -> list[str] | None:
    """Camera names from Media Foundation, or None when it cannot tell (not Windows, an error, too slow).

    Runs on a thread of its own, so the caller's COM state is untouched and a hung driver cannot hold it.
    """
    if sys.platform != "win32":
        return None
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["names"] = _mf_names()
        except Exception as exc:  # noqa: BLE001 - reported as "unknown"
            result["error"] = exc

    worker = threading.Thread(target=run, name="voxling-camera-list", daemon=True)
    worker.start()
    worker.join(timeout)
    if "names" in result:
        return result["names"]
    log.info("Media Foundation could not list the cameras (%s)", result.get("error", "timed out"))
    return None


def _cv2_cameras(timeout: float) -> list[str]:
    """Camera names through OpenCV: its device list when it has one, else by opening each index briefly."""
    cv2 = _load_cv2()
    try:
        found = cv2.videoio_registry.enumerateDevices(cv2.CAP_MSMF)
        if found:
            return [str(getattr(d, "cam_name", "") or "") for d in found]
    except Exception:  # noqa: BLE001 - an OpenCV without device lists
        pass
    names: list[str] = []
    deadline = time.monotonic() + timeout
    api = getattr(cv2, "CAP_DSHOW", 0)
    for index in range(8):
        if time.monotonic() >= deadline:
            break
        cap = None
        try:
            cap = cv2.VideoCapture(index, api)
            opened = bool(cap.isOpened())
        except Exception:  # noqa: BLE001
            opened = False
        finally:
            if cap is not None:
                _release(cap)
        if not opened:
            break
        names.append("")
    return names


def list_cameras(timeout: float = LIST_TIMEOUT_S) -> list[tuple[int, str]]:
    """``[(index, name), ...]`` for ``CameraSource(index)``. Leaves no camera open.

    Names come from Windows; without them the cameras are called "Camera 1", "Camera 2", ...
    Raises ``CameraError(NO_OPENCV)`` only when Windows cannot list the cameras and OpenCV is missing.
    """
    names = _mf_cameras(timeout)
    if names is None:
        names = _cv2_cameras(timeout)
    out: list[tuple[int, str]] = []
    seen: dict[str, int] = {}
    for i, name in enumerate(names):
        name = name or f"Camera {i + 1}"
        seen[name] = seen.get(name, 0) + 1
        out.append((i, name if seen[name] == 1 else f"{name} ({seen[name]})"))
    return out


# --------------------------------------------------------------------------- encoding


def encode_bgr(img, *, max_edge: int = 1280, quality: int = 70) -> tuple[bytes, int, int, bytes]:
    """A BGR image (height x width x 3) -> (jpeg bytes, frame width, frame height, grayscale thumbnail)."""
    from PIL import Image

    shape = tuple(getattr(img, "shape", ()))
    if len(shape) != 3 or shape[2] != 3 or shape[0] <= 0 or shape[1] <= 0:
        raise CameraError(LOST)
    height, width = int(shape[0]), int(shape[1])
    data = img.tobytes()  # C order, whatever the array's strides
    rgb = Image.frombuffer("RGB", (width, height), data, "raw", "BGR", 0, 1)
    fw, fh = fit_size(width, height, max_edge)
    factor = min(width // fw, height // fh)
    if factor >= 2:
        rgb = rgb.reduce(factor)
    if rgb.size != (fw, fh):
        rgb = rgb.resize((fw, fh), Image.BILINEAR)
    out = io.BytesIO()
    rgb.save(out, "JPEG", quality=max(1, min(95, int(quality))))
    thumb = rgb.convert("L").resize((Frame.THUMB_W, Frame.THUMB_H), Image.BILINEAR).tobytes()
    return out.getvalue(), fw, fh, thumb


# --------------------------------------------------------------------------- the camera


class CameraSource:
    """One camera, giving a current JPEG ``Frame`` on each ``grab``.

    ``open()`` turns the camera on (Media Foundation, then DirectShow), asks for about 1280x720 and
    skips the dark frames of the first moments. ``grab()`` drops the frames the camera has buffered, so
    the picture is current, and scales it so its longest side is ``max_edge``. ``close()`` turns the
    camera off. All three are blocking and thread-safe; ``close`` interrupts an ``open`` or ``grab``
    running on another thread.
    """

    def __init__(self, index: int = 0, *, max_edge: int = 1280, quality: int = 70, warmup: float = WARMUP_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.index = int(index)
        self.max_edge = int(max_edge)
        self.quality = int(quality)
        self.warmup = float(warmup)
        self._clock = clock
        self._lock = threading.RLock()
        self._gen = 0  # bumped by every close: an open or grab started before it gives up
        self._op_gen = 0  # ``_gen`` when the running open or grab was called
        self._cap = None
        self._backend: int | None = None
        self._seq = 0
        self._last = None  # (image, time) of the warm-up's last frame: the first grab uses it while it is current

    # ---- state

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def __enter__(self) -> "CameraSource":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:  # safety net: never leave the camera light on
        try:
            if getattr(self, "_cap", None) is not None:
                self.close()
        except Exception:  # noqa: BLE001
            pass

    # ---- open, grab, close

    def open(self) -> None:
        """Turn the camera on. Does nothing when it is already on. Raises ``CameraError``."""
        gen = self._gen
        with self._lock:
            self._op_gen = gen
            self._check_stop()  # a close came in while this open waited for the lock
            if self._cap is not None:
                return
            cv2 = _load_cv2()
            names = _mf_cameras()
            if names is not None and not names:
                raise CameraError(NO_CAMERA)
            if names is not None and not 0 <= self.index < len(names):
                raise CameraError(CAMERA_MISSING)
            for api in _backends(cv2):
                self._check_stop()
                cap = self._try_open(cv2, api)
                if cap is not None:
                    self._cap, self._backend = cap, api
                    log.info("camera %d on (backend %s)", self.index, api)
                    return
            self._check_stop()
            raise CameraError(BLOCKED if _privacy_blocked() else BUSY_OR_BLOCKED)

    def grab(self) -> Frame:
        """A current picture from the camera. Raises ``CameraError`` (the camera is then off when it was lost)."""
        gen = self._gen
        with self._lock:
            self._op_gen = gen
            cap = self._cap
            if cap is None:
                raise CameraError(CAMERA_OFF)
            img = None
            if self._last is not None and self._clock() - self._last[1] < WARM_FRAME_FRESH_S:
                img = self._last[0]
            self._last = None
            if img is None:
                try:
                    img = self._read_fresh(cap)
                except CameraError:
                    raise
                except Exception:  # noqa: BLE001 - an OpenCV error mid-way
                    log.warning("reading the camera failed", exc_info=True)
                    img = None
                if img is None:
                    self._check_stop()
                    self._close_locked()
                    raise CameraError(LOST)
            t = self._clock()
            jpeg, fw, fh, thumb = encode_bgr(img, max_edge=self.max_edge, quality=self.quality)
            self._seq += 1
            return Frame(jpeg=jpeg, width=fw, height=fh, region=(0, 0, int(img.shape[1]), int(img.shape[0])),
                         display_id=0, seq=self._seq, t=t, thumb=thumb)

    def close(self) -> None:
        """Turn the camera off. Safe to call at any time, any number of times."""
        self._gen += 1  # an open or grab on another thread gives up the lock quickly
        with self._lock:
            self._close_locked()

    # ---- internals

    def _close_locked(self) -> None:
        cap, self._cap, self._last = self._cap, None, None
        if cap is not None:
            _release(cap)
            log.info("camera %d off", self.index)

    def _check_stop(self) -> None:
        if self._gen != self._op_gen:
            raise CameraError(CAMERA_OFF)

    def _try_open(self, cv2, api: int):
        """An opened, warmed-up capture through one backend, or None. Never leaves the device open on failure."""
        cap = None
        try:
            cap = cv2.VideoCapture(self.index, api)
            if not cap.isOpened():
                return None  # released below
            for prop, value in ((getattr(cv2, "CAP_PROP_FRAME_WIDTH", 3), REQUEST_W),
                                (getattr(cv2, "CAP_PROP_FRAME_HEIGHT", 4), REQUEST_H),
                                (getattr(cv2, "CAP_PROP_BUFFERSIZE", 38), 1)):
                try:
                    cap.set(prop, value)
                except Exception:  # noqa: BLE001 - a backend without that property
                    pass
            img = self._warm_up(cap)
            if img is None:
                log.info("camera %d opened through backend %s but sent no picture", self.index, api)
                return None
            self._last = (img, self._clock())
            opened, cap = cap, None  # kept open: not released below
            return opened
        except CameraError:
            raise
        except Exception:  # noqa: BLE001 - cv2.error and the like: try the next backend
            log.info("opening camera %d through backend %s failed", self.index, api, exc_info=True)
            return None
        finally:
            if cap is not None:
                _release(cap)

    def _warm_up(self, cap):
        """Read until a frame is bright enough or ``warmup`` seconds after the first frame; the last frame read."""
        start = self._clock()
        first_at: float | None = None
        last = None
        while True:
            self._check_stop()
            now = self._clock()
            if first_at is None and now - start >= START_TIMEOUT_S:
                return None
            if first_at is not None and now - first_at >= self.warmup:
                return last
            ok, img = cap.read()
            if not ok or img is None:
                _pause(0.02)
                continue
            if first_at is None:
                first_at = self._clock()
            last = img
            if _brightness(img) >= DARK_MEAN:
                return img

    def _read_fresh(self, cap):
        """Drop buffered frames and return a current one, or None when the camera sends nothing."""
        deadline = self._clock() + READ_TIMEOUT_S
        while True:
            self._check_stop()
            got = False
            for _ in range(MAX_DRAIN):
                t0 = self._clock()
                if not cap.grab():
                    break
                got = True
                if self._clock() - t0 >= FRESH_WAIT_S:
                    break  # it waited for the camera: this frame is new
            if got:
                ok, img = cap.retrieve()
                if ok and img is not None:
                    return img
            if self._clock() >= deadline:
                return None
            _pause(0.02)
