"""DPI awareness: make every Win32 coordinate a real (physical) pixel.

Voxling works in physical virtual-screen pixels everywhere. That only holds if
the process is per-monitor DPI aware, so every module in ``voxling.win`` calls
``ensure_dpi_aware()`` before it asks Windows for a position or a rectangle.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading

log = logging.getLogger("voxling.dpi")

# DPI_AWARENESS_CONTEXT handles are small negative pseudo-handles.
_CTX_PER_MONITOR_V2 = -4
_CTX_PER_MONITOR = -3
_PROCESS_PER_MONITOR = 2  # PROCESS_DPI_AWARENESS
_MDT_EFFECTIVE_DPI = 0

_lock = threading.Lock()
# "" = not decided yet
# "process" = the whole process is per-monitor aware (nothing more to do)
# "thread"  = the host locked the process to a lower mode; each calling thread
#             is switched individually on every call
# "none"    = this Windows cannot do per-monitor awareness at all
_mode = ""
_libs: tuple | None = None


def _dlls() -> tuple:
    """(user32, shcore or None) with prototypes set. Windows only."""
    global _libs
    if _libs is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for name, argtypes, restype in (
            ("SetProcessDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_int),
            ("SetThreadDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p),
            ("GetThreadDpiAwarenessContext", [], ctypes.c_void_p),
            ("GetAwarenessFromDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_int),
        ):
            fn = getattr(user32, name, None)  # missing before Windows 10 1607/1703
            if fn is not None:
                fn.argtypes, fn.restype = argtypes, restype
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
            shcore.GetProcessDpiAwareness.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            shcore.GetProcessDpiAwareness.restype = ctypes.c_long
            shcore.GetDpiForMonitor.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)
            ]
            shcore.GetDpiForMonitor.restype = ctypes.c_long
        except (OSError, AttributeError):
            shcore = None
        _libs = (user32, shcore)
    return _libs


def _process_awareness(shcore) -> int:
    """0 unaware, 1 system aware, 2 per-monitor aware, -1 unknown."""
    if shcore is None:
        return -1
    value = ctypes.c_int(-1)
    if shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) != 0:
        return -1
    return value.value


def _switch_thread(user32) -> bool:
    set_thread = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if set_thread is None:
        return False
    return bool(set_thread(ctypes.c_void_p(_CTX_PER_MONITOR_V2)) or set_thread(ctypes.c_void_p(_CTX_PER_MONITOR)))


def ensure_dpi_aware() -> None:
    """Make the process per-monitor DPI aware (v2 where available). Idempotent.

    Safe to call from any thread, any number of times. When the host process
    already chose a DPI mode (Qt does this at start-up) the call just checks
    that the mode gives physical pixels. If the process is locked to a lower
    mode, the calling thread is switched instead, on every call.
    """
    global _mode
    if sys.platform != "win32" or _mode in ("process", "none"):
        return
    if _mode == "thread":
        _switch_thread(_dlls()[0])
        return
    with _lock:
        if _mode:
            if _mode == "thread":
                _switch_thread(_dlls()[0])
            return
        user32, shcore = _dlls()
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_context is not None and set_context(ctypes.c_void_p(_CTX_PER_MONITOR_V2)):
            _mode = "process"
            return
        # Refused: either this is an older Windows, or the mode was already set.
        if _process_awareness(shcore) == _PROCESS_PER_MONITOR:
            _mode = "process"
            return
        if shcore is not None and shcore.SetProcessDpiAwareness(_PROCESS_PER_MONITOR) == 0:
            _mode = "process"
            return
        if _switch_thread(user32):
            _mode = "thread"
            log.warning(
                "The process is not per-monitor DPI aware and cannot be switched; "
                "switching each thread instead. Call ensure_dpi_aware() before creating any window."
            )
            return
        _mode = "none"
        log.warning("Per-monitor DPI awareness is not available; coordinates may be scaled on high-DPI displays.")


def is_per_monitor_aware() -> bool:
    """True when the calling thread sees physical pixels on every monitor."""
    if sys.platform != "win32":
        return False
    user32, shcore = _dlls()
    get_ctx = getattr(user32, "GetThreadDpiAwarenessContext", None)
    from_ctx = getattr(user32, "GetAwarenessFromDpiAwarenessContext", None)
    if get_ctx is not None and from_ctx is not None:
        return from_ctx(get_ctx()) == _PROCESS_PER_MONITOR
    return _process_awareness(shcore) == _PROCESS_PER_MONITOR


def monitor_scale(hmonitor: int) -> float:
    """The DPI scale factor of a monitor (1.0 = 96 dpi, 1.25 = 125%)."""
    if sys.platform != "win32":
        return 1.0
    shcore = _dlls()[1]
    if shcore is None:
        return 1.0
    dpi_x, dpi_y = ctypes.c_uint(0), ctypes.c_uint(0)
    hr = shcore.GetDpiForMonitor(ctypes.c_void_p(hmonitor), _MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    if hr != 0 or not dpi_x.value:
        return 1.0
    return round(dpi_x.value / 96.0, 4)
