"""A hidden Windows desktop for the screen benchmark.

The benchmark's windows must never appear on the user's screen and its input
must never touch the user's mouse. A second desktop in the interactive window
station (``CreateDesktopW``) gives both: windows on it are real windows with UI
Automation, but Windows never shows that desktop (nothing calls
``SwitchDesktop``) and the real mouse and keyboard only ever reach the input
desktop. A process started with ``STARTUPINFO.lpDesktop`` naming it, and every
process that one starts, lives there.

On that desktop the screen itself is not drawn, so screenshots come from
``PrintWindow`` (``voxling.bench.sandbox``), and ``SendInput`` does nothing, so the
benchmark's "hand" posts the same press / move / release stream as window
messages (``voxling.bench.sandbox.MessageInput``).

The desktops of one window station share one clipboard, so what runs on such a desktop reads and writes the user's.
``HiddenDesktop(own_clipboard=True)`` puts the desktop in a window station of its own instead: another clipboard, no
keyboard languages, and windows that Windows never calls visible (``IsWindowVisible`` is false for all of them).
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from ctypes import wintypes as W
from typing import Sequence

log = logging.getLogger("voxling.bench")

GENERIC_ALL = 0x10000000
CREATE_NO_WINDOW = 0x08000000
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
        ("dwX", W.DWORD), ("dwY", W.DWORD), ("dwXSize", W.DWORD), ("dwYSize", W.DWORD),
        ("dwXCountChars", W.DWORD), ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
        ("dwFlags", W.DWORD), ("wShowWindow", W.WORD), ("cbReserved2", W.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", W.HANDLE), ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE),
    ]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE), ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


def _api():
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.CreateDesktopW.restype = W.HANDLE
    u32.CreateDesktopW.argtypes = [W.LPCWSTR, W.LPCWSTR, ctypes.c_void_p, W.DWORD, W.DWORD, ctypes.c_void_p]
    u32.CloseDesktop.restype = W.BOOL
    u32.CloseDesktop.argtypes = [W.HANDLE]
    u32.CreateWindowStationW.restype = W.HANDLE
    u32.CreateWindowStationW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p]
    u32.CloseWindowStation.argtypes = [W.HANDLE]
    u32.GetProcessWindowStation.restype = W.HANDLE
    u32.SetProcessWindowStation.argtypes = [W.HANDLE]
    u32.GetUserObjectInformationW.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD,
                                              ctypes.POINTER(W.DWORD)]
    k32.CreateProcessW.restype = W.BOOL
    k32.CreateProcessW.argtypes = [W.LPCWSTR, W.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, W.BOOL, W.DWORD,
                                   ctypes.c_void_p, W.LPCWSTR, ctypes.POINTER(_StartupInfo),
                                   ctypes.POINTER(_ProcessInfo)]
    k32.WaitForSingleObject.restype = W.DWORD
    k32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    k32.GetExitCodeProcess.restype = W.BOOL
    k32.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.POINTER(W.DWORD)]
    k32.TerminateProcess.restype = W.BOOL
    k32.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
    k32.CloseHandle.restype = W.BOOL
    k32.CloseHandle.argtypes = [W.HANDLE]
    return u32, k32


class HiddenDesktop:
    """A desktop nobody sees. Use as a context manager; ``run`` starts a process on it."""

    def __init__(self, name: str = "", *, own_clipboard: bool = False) -> None:
        if sys.platform != "win32":
            raise RuntimeError("The screen benchmark runs on Windows only.")
        self.name = name or f"VoxlingBench{os.getpid()}"
        self._u32, self._k32 = _api()
        self.handle = 0
        self.own_clipboard = own_clipboard
        self.station, self._station = "WinSta0", 0

    def __enter__(self) -> "HiddenDesktop":
        if self.own_clipboard:
            return self._on_own_station()
        handle = self._u32.CreateDesktopW(self.name, None, None, 0, GENERIC_ALL, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateDesktopW failed")
        self.handle = handle
        return self

    def _on_own_station(self) -> "HiddenDesktop":
        # Without a name: Windows gives a station of this logon a name of its own (a named one needs an administrator).
        station = self._u32.CreateWindowStationW(None, 0, GENERIC_ALL, None)
        if not station:
            raise OSError(ctypes.get_last_error(), "CreateWindowStationW failed")
        name, need = ctypes.create_unicode_buffer(256), W.DWORD(0)
        self._u32.GetUserObjectInformationW(station, 2, name, ctypes.sizeof(name), ctypes.byref(need))  # UOI_NAME
        mine = self._u32.GetProcessWindowStation()
        self._station, self.station = station, name.value
        # A desktop is made in the station this process is in: be there for that moment only.
        self._u32.SetProcessWindowStation(station)
        try:
            self.handle = self._u32.CreateDesktopW(self.name, None, None, 0, GENERIC_ALL, None) or 0
        finally:
            self._u32.SetProcessWindowStation(mine)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateDesktopW failed")
        return self

    def __exit__(self, *exc) -> None:
        if self.handle:
            self._u32.CloseDesktop(self.handle)
            self.handle = 0
        if self._station:
            self._u32.CloseWindowStation(self._station)
            self._station = 0

    def run(self, argv: Sequence[str], *, cwd: str | None = None, env: dict | None = None,
            timeout_s: float = 600.0) -> int:
        """Run ``argv`` on the hidden desktop and wait for it. Returns its exit code (-1: killed on timeout)."""
        si = _StartupInfo()
        si.cb = ctypes.sizeof(_StartupInfo)
        si.lpDesktop = f"{self.station}\\{self.name}"
        pi = _ProcessInfo()
        cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
        block = None
        flags = CREATE_NO_WINDOW
        if env is not None:
            text = "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"
            block = ctypes.create_unicode_buffer(text, len(text))
            flags |= 0x400  # CREATE_UNICODE_ENVIRONMENT
        ok = self._k32.CreateProcessW(None, cmd, None, None, False, flags, block, cwd, ctypes.byref(si),
                                      ctypes.byref(pi))
        if not ok:
            raise OSError(ctypes.get_last_error(), "CreateProcessW failed")
        try:
            limit = INFINITE if timeout_s is None else int(timeout_s * 1000)
            if self._k32.WaitForSingleObject(pi.hProcess, limit) == WAIT_TIMEOUT:
                self._k32.TerminateProcess(pi.hProcess, 1)
                self._k32.WaitForSingleObject(pi.hProcess, 5000)
                return -1
            code = W.DWORD(0)
            self._k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            return int(code.value)
        finally:
            self._k32.CloseHandle(pi.hThread)
            self._k32.CloseHandle(pi.hProcess)


def on_hidden_desktop() -> bool:
    """True when this process runs on a desktop other than the one the user sees ("Default")."""
    if sys.platform != "win32":
        return False
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.GetThreadDesktop.restype = W.HANDLE
    u32.GetThreadDesktop.argtypes = [W.DWORD]
    u32.GetUserObjectInformationW.restype = W.BOOL
    u32.GetUserObjectInformationW.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD,
                                              ctypes.POINTER(W.DWORD)]
    k32.GetCurrentThreadId.restype = W.DWORD
    desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
    buf = ctypes.create_unicode_buffer(256)
    need = W.DWORD(0)
    if not u32.GetUserObjectInformationW(desk, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)):  # UOI_NAME
        return False
    return buf.value.lower() != "default"


def wait_for(predicate, timeout_s: float, poll_s: float = 0.05) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(poll_s)
    return bool(predicate())
