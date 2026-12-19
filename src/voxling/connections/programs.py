"""The program a server of the user's own starts on this PC, and the user's yes to starting it.

A stdio server is a program Voxling starts with the user's rights. Before it starts for the first time,
and again whenever what it would start changes, the Connections page shows the program as Windows
would really run it (``resolve``): its full path (found the way Windows finds a command, or the path
the user gave), its arguments, and whether the file carries a valid digital signature. The user's yes
is remembered for that exact path and those exact arguments (``Program.key``, kept in
``connections.json``); a different path (another program first on PATH, an edited command) or other
arguments ask again. A program that cannot be found is never started. The manager then starts the
full path it showed, not the bare command, so what runs is what was approved.

Pure Python apart from one Windows call (``WinVerifyTrust``, with no network use), no Qt.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from dataclasses import dataclass

from ..core.text import N_

log = logging.getLogger("voxling.connections.programs")

SIGNED, UNSIGNED, UNKNOWN = "signed", "unsigned", "unknown"

NOT_FOUND = N_("Voxling could not find the program {program} on this PC, so it does not start it.")  # tr: why a connection to a server of the user's own did not start; {program} is a program name such as npx
NEEDS_YES = N_("Voxling needs your yes before it starts this program. Press Connect to see what it runs.")  # tr: state message of a server of the user's own that runs a program on this PC; "Connect" is a button
QUESTION = N_("Start this program on this PC?")  # tr: heading of a question before Voxling starts a program for a server of the user's own
SIGNATURE_TEXT = {
    SIGNED: N_("It has a valid digital signature."),  # tr: about the program a server of the user's own starts
    UNSIGNED: N_("It has no valid digital signature, so Windows cannot tell who made it."),  # tr: about the program a server of the user's own starts
    UNKNOWN: N_("Voxling could not check its digital signature."),  # tr: about the program a server of the user's own starts
}


@dataclass(frozen=True)
class Program:
    """What a stdio server would really start."""

    path: str  # the full path of the file
    args: tuple[str, ...]

    @property
    def key(self) -> str:
        """What the user's yes is remembered for: the exact path and arguments."""
        return json.dumps([os.path.normcase(self.path), list(self.args)], ensure_ascii=False)

    def command_line(self) -> str:
        return " ".join(_quote(p) for p in (self.path, *self.args))

    def args_line(self) -> str:
        return " ".join(_quote(a) for a in self.args)


def _quote(part: str) -> str:
    return f'"{part}"' if (not part or any(c.isspace() for c in part)) and not part.startswith('"') else part


def resolve(command: str, args: tuple[str, ...] | list[str] = ()) -> Program | None:
    """The file ``command`` starts (an existing absolute path, or what Windows finds on PATH with its
    PATHEXT), or None when there is no such program."""
    command = str(command or "").strip().strip('"')
    if not command or "\0" in command:
        return None
    args = tuple(str(a) for a in args)
    expanded = os.path.expandvars(os.path.expanduser(command))
    if os.path.isabs(expanded) or os.sep in expanded or (os.altsep and os.altsep in expanded):
        path = os.path.abspath(expanded)
        if os.path.isfile(path):
            return Program(path, args)
        found = shutil.which(path)  # "C:\\tools\\server" without its .exe
        return Program(os.path.abspath(found), args) if found and os.path.isfile(found) else None
    found = shutil.which(expanded)
    if not found or not os.path.isfile(found):
        return None
    return Program(os.path.abspath(found), args)


def signature(path: str) -> str:
    """SIGNED when the file carries a valid Authenticode signature (checked with no network use: no
    revocation check) or its hash is in a catalog Windows installed (how Windows' own programs are
    signed), UNSIGNED when neither (scripts such as .cmd files never are), UNKNOWN when it cannot be
    checked."""
    if sys.platform != "win32":
        return UNKNOWN
    try:
        return _win_verify(path)
    except Exception:  # noqa: BLE001 - a check that fails is reported as not checked
        log.warning("checking a program's signature failed", exc_info=True)
        return UNKNOWN


def _win_verify(path: str) -> str:
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class WINTRUST_FILE_INFO(ctypes.Structure):
        _fields_ = [("cbStruct", wintypes.DWORD), ("pcwszFilePath", wintypes.LPCWSTR),
                    ("hFile", wintypes.HANDLE), ("pgKnownSubject", ctypes.POINTER(GUID))]

    class WINTRUST_DATA(ctypes.Structure):
        _fields_ = [("cbStruct", wintypes.DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
                    ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", wintypes.DWORD),
                    ("fdwRevocationChecks", wintypes.DWORD), ("dwUnionChoice", wintypes.DWORD),
                    ("pFile", ctypes.POINTER(WINTRUST_FILE_INFO)), ("dwStateAction", wintypes.DWORD),
                    ("hWVTStateData", wintypes.HANDLE), ("pwszURLReference", wintypes.LPCWSTR),
                    ("dwProvFlags", wintypes.DWORD), ("dwUIContext", wintypes.DWORD),
                    ("pSignatureSettings", ctypes.c_void_p)]

    action = GUID(0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
    info = WINTRUST_FILE_INFO(ctypes.sizeof(WINTRUST_FILE_INFO), path, None, None)
    data = WINTRUST_DATA()
    data.cbStruct = ctypes.sizeof(WINTRUST_DATA)
    data.dwUIChoice = 2  # WTD_UI_NONE
    data.fdwRevocationChecks = 0  # WTD_REVOKE_NONE
    data.dwUnionChoice = 1  # WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(info)
    data.dwStateAction = 0  # WTD_STATEACTION_IGNORE: nothing to close
    data.dwProvFlags = 0x10 | 0x1000  # WTD_REVOCATION_CHECK_NONE | WTD_CACHE_ONLY_URL_RETRIEVAL: no network
    wintrust = ctypes.WinDLL("wintrust")
    verify = wintrust.WinVerifyTrust
    verify.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.c_void_p]
    verify.restype = ctypes.c_long
    result = verify(None, ctypes.byref(action), ctypes.byref(data))
    if result == 0:
        return SIGNED
    return SIGNED if _in_windows_catalog(path) else UNSIGNED


def _in_windows_catalog(path: str) -> bool:
    """Whether the file's hash is in a catalog Windows installed (how Windows' own programs are signed)."""
    import ctypes
    from ctypes import wintypes

    wintrust = ctypes.WinDLL("wintrust")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                       wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel32.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    acquire = wintrust.CryptCATAdminAcquireContext2
    acquire.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                        wintypes.DWORD]
    acquire.restype = wintypes.BOOL
    calc = wintrust.CryptCATAdminCalcHashFromFileHandle2
    calc.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
                     wintypes.DWORD]
    calc.restype = wintypes.BOOL
    enum = wintrust.CryptCATAdminEnumCatalogFromHash
    enum.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    enum.restype = wintypes.HANDLE
    release_cat = wintrust.CryptCATAdminReleaseCatalogContext
    release_cat.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD]
    release = wintrust.CryptCATAdminReleaseContext
    release.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    invalid = wintypes.HANDLE(-1).value
    handle = create(path, 0x80000000, 1, None, 3, 0, None)  # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING
    if not handle or handle == invalid:
        return False
    try:
        for algorithm in ("SHA256", None):  # Windows 8 and later use SHA-256 catalogs; older ones SHA-1
            admin = wintypes.HANDLE()
            if not acquire(ctypes.byref(admin), None, algorithm, None, 0):
                continue
            try:
                size = wintypes.DWORD(0)
                calc(admin, handle, ctypes.byref(size), None, 0)
                if not size.value or size.value > 256:
                    continue
                digest = (ctypes.c_ubyte * size.value)()
                if not calc(admin, handle, ctypes.byref(size), digest, 0):
                    continue
                info = enum(admin, digest, size.value, 0, None)
                if info:
                    release_cat(admin, info, 0)
                    return True
            finally:
                release(admin, 0)
        return False
    finally:
        close(handle)


__all__ = ["Program", "resolve", "signature", "SIGNED", "UNSIGNED", "UNKNOWN", "NOT_FOUND", "NEEDS_YES",
           "QUESTION", "SIGNATURE_TEXT"]
