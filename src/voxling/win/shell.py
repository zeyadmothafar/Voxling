"""The Windows shell: which window the user is in, activating windows, opening things.

``WindowsShell`` implements ``ShellBackend``. Every method is blocking and
callable from any thread. Rectangles and points are screen px.
"""
from __future__ import annotations

import ctypes
import difflib
import logging
import os
import re
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass

from voxling.core.types import ActionResult, Rect, WindowInfo
from voxling.win.dpi import ensure_dpi_aware

log = logging.getLogger("voxling.shell")

WDA_NONE = 0x00
WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14

_GWL_EXSTYLE = -20
_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_GA_ROOT, _GA_ROOTOWNER = 2, 3

_SW_SHOWNORMAL, _SW_SHOWNOACTIVATE, _SW_RESTORE = 1, 4, 9

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_TOKEN_INTEGRITY_LEVEL = 25
_ERROR_ACCESS_DENIED = 5

_SEE_MASK_NOASYNC = 0x00000100
_SEE_MASK_FLAG_NO_UI = 0x00000400

_SIGDN_NORMALDISPLAY = 0x00000000
_SIGDN_PARENTRELATIVEPARSING = 0x80018001

# Shell windows that are never "the window the user is working in".
_SHELL_CHROME_CLASSES = frozenset(
    {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland"}
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


_KNOWN_FOLDERS: dict[str, tuple[str, str]] = {
    "downloads": ("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    "documents": ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents"),
    "desktop": ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop"),
    "pictures": ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures"),
    "music": ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "Music"),
    "videos": ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "Videos"),
    "home": ("{5E6C858F-0E22-4760-9AFE-EA3317B67173}", "your user folder"),
}
_FOLDER_ALIASES = {"download": "downloads", "document": "documents", "picture": "pictures", "video": "videos",
                   "user": "home", "profile": "home", "user profile": "home"}
_FOLDERID_PROGRAMS = "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}"
_FOLDERID_COMMON_PROGRAMS = "{0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8}"

# Well-known apps: (names people say, display name, candidates tried in order).
# Candidate kinds: "exe" (found through App Paths or the Windows folders),
# "uri" (always available), "app" (looked up by name in the app index).
_WELL_KNOWN: tuple[tuple[tuple[str, ...], str, tuple[tuple[str, str], ...]], ...] = (
    (("notepad",), "Notepad", (("exe", "notepad.exe"),)),
    (("calculator", "calc"), "Calculator", (("exe", "calc.exe"), ("app", "Calculator"))),
    (("paint", "mspaint", "ms paint"), "Paint", (("exe", "mspaint.exe"), ("app", "Paint"))),
    (("file explorer", "explorer", "windows explorer", "file manager", "files"), "File Explorer",
     (("exe", "explorer.exe"),)),
    (("settings", "windows settings", "pc settings"), "Settings", (("uri", "ms-settings:"),)),
    (("terminal", "windows terminal"), "Terminal",
     (("exe", "wt.exe"), ("app", "Terminal"), ("app", "Windows Terminal"), ("exe", "powershell.exe"))),
    (("command prompt", "cmd", "command line"), "Command Prompt", (("exe", "cmd.exe"),)),
    (("powershell", "windows powershell"), "PowerShell", (("exe", "powershell.exe"),)),
    (("task manager", "taskmgr"), "Task Manager", (("exe", "taskmgr.exe"),)),
    (("control panel",), "Control Panel", (("exe", "control.exe"),)),
    (("snipping tool", "snip", "snip sketch", "snip and sketch"), "Snipping Tool",
     (("exe", "SnippingTool.exe"), ("app", "Snipping Tool"), ("app", "Snip & Sketch"), ("uri", "ms-screenclip:"))),
    (("edge", "microsoft edge"), "Microsoft Edge", (("exe", "msedge.exe"), ("app", "Microsoft Edge"))),
    (("chrome", "google chrome"), "Google Chrome", (("exe", "chrome.exe"), ("app", "Google Chrome"))),
    (("firefox", "mozilla firefox"), "Firefox", (("exe", "firefox.exe"), ("app", "Firefox"))),
    (("word", "microsoft word", "ms word"), "Word", (("exe", "winword.exe"), ("app", "Word"))),
    (("excel", "microsoft excel", "ms excel"), "Excel", (("exe", "excel.exe"), ("app", "Excel"))),
    (("powerpoint", "power point", "microsoft powerpoint"), "PowerPoint",
     (("exe", "powerpnt.exe"), ("app", "PowerPoint"))),
    (("outlook", "microsoft outlook"), "Outlook",
     (("exe", "outlook.exe"), ("app", "Outlook"), ("app", "Outlook (new)"))),
    (("onenote",), "OneNote", (("exe", "onenote.exe"), ("app", "OneNote"))),
    (("vs code", "vscode", "visual studio code", "code"), "Visual Studio Code",
     (("app", "Visual Studio Code"), ("exe", "code.exe"))),
    (("wordpad",), "WordPad", (("exe", "wordpad.exe"), ("exe", "write.exe"))),
    (("microsoft store", "store", "windows store"), "Microsoft Store", (("uri", "ms-windows-store:"),)),
)

_COMMON_TLDS = frozenset(
    "com org net edu gov io ai app dev co me tv info biz uk us ca de fr es it nl se no fi dk pl ru jp cn in br au "
    "sa ae eg qa kw bh om jo ma tr ch at be ie nz za mx ar kr sg hk tw id xyz tech site online store cloud".split()
)
_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]{1,31}):(\S.*)?$", re.I)
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9\-]+\.)+([a-z]{2,})(?::\d+)?(?:[/?#]\S*)?$", re.I)

_SKIP_WORDS = frozenset(
    {"uninstall", "uninstaller", "readme", "help", "documentation", "manual", "license", "website", "faq",
     "changelog", "guide", "repair", "remove"}
)
_VERSION_RE = re.compile(r"^(v?\d+([._]\d+)*|x64|x86|64|32|bit|64bit|32bit)$")
_QUERY_LEAD = ("open ", "launch ", "start ", "run ", "the ", "my ")
_QUERY_TAIL = (" app", " application", " program", ".exe", ".lnk")


# --------------------------------------------------------------------------- pure helpers


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(re.sub(r"[^\w+#]+", " ", text.casefold()).split())


def _key(text: str) -> str:
    return " ".join(_tokens(text))


def clean_target(target: str) -> str:
    """Trim whitespace and one pair of surrounding quotes."""
    text = (target or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def classify_target(text: str) -> tuple[str, str, str] | None:
    """Recognise URLs and URIs: ``("url" | "uri", value, display name)`` or None."""
    # Any whitespace (a no-break space too) makes it a name: the gate reads "ms-msdt:/id\u00a0x" the same way.
    if not text or re.search(r"\s", text.strip()) and not text.lower().startswith(("http://", "https://", "mailto:")):
        return None
    if re.match(r"^[a-z]:[\\/]", text, re.I) or text.startswith("\\\\"):
        return None  # a drive or UNC path, not a scheme
    m = _SCHEME_RE.match(text)
    if m:
        scheme, rest = m.group(1).lower(), m.group(2) or ""
        if re.fullmatch(r"\d+(/\S*)?", rest):
            return ("url", "http://" + text, text)  # host:port, e.g. localhost:3000
        if scheme in ("http", "https", "ftp", "file"):
            return ("url", text, text)
        return ("uri", text, text)
    m = _DOMAIN_RE.match(text)
    if m and (text.lower().startswith("www.") or m.group(1).lower() in _COMMON_TLDS):
        return ("url", "https://" + text, text)
    return None


def looks_like_path(text: str) -> bool:
    return bool(re.match(r"^([a-z]:|\\\\|~|\.{1,2}[\\/]|%[^%]+%)", text, re.I)) or "\\" in text


def app_query(text: str) -> str:
    """'Open the Calculator app' -> 'calculator' (the key used for matching)."""
    q = " ".join(text.strip().lower().split())
    changed = True
    while changed:
        changed = False
        for lead in _QUERY_LEAD:
            if q.startswith(lead) and len(q) > len(lead):
                q, changed = q[len(lead):], True
        for tail in _QUERY_TAIL:
            if q.endswith(tail) and len(q) > len(tail):
                q, changed = q[: -len(tail)], True
    return _key(q)


@dataclass(frozen=True)
class AppEntry:
    """One launchable thing found on this PC."""

    name: str  # display name, e.g. "Visual Studio Code"
    kind: str  # "shortcut" (a .lnk path) | "aumid" (a Store/AppsFolder id)
    value: str


def score_name(query: tuple[str, ...], name: tuple[str, ...]) -> int:
    """How well an app name matches what was asked for: 0 (no) .. 100 (exact)."""
    if not query or not name:
        return 0
    core = tuple(t for t in name if not _VERSION_RE.match(t)) or name
    if query == name:
        return 100
    if query == core:
        return 96
    joined = "".join(query)
    if joined in ("".join(name), "".join(core)):
        return 94
    extras = len(core) - len(query)
    if 0 < extras <= 3 and core[: len(query)] == query:
        return 90 - 4 * extras
    if 0 < extras <= 2 and core[-len(query):] == query:
        return 86 - 4 * extras
    if 0 < extras <= 2 and all(t in core for t in query):
        return 80 - 4 * extras
    if len(joined) >= 5 and abs(len(joined) - len("".join(core))) <= 2:
        if difflib.SequenceMatcher(None, " ".join(query), " ".join(core)).ratio() >= 0.9:
            return 72
    return 0


def match_app(query: str, entries: list[AppEntry]) -> AppEntry | None:
    """The entry a name most plausibly means, or None. Conservative: a tie between
    different apps below a near-exact match is treated as "not found"."""
    q = _tokens(query)
    if not q:
        return None
    wants_skipped = bool(_SKIP_WORDS & set(q))
    best: list[tuple[int, int, AppEntry]] = []
    seen: dict[str, int] = {}
    for order, entry in enumerate(entries):
        n = _tokens(entry.name)
        if not wants_skipped and _SKIP_WORDS & set(n):
            continue
        s = score_name(q, n)
        if s < 72:
            continue
        key = " ".join(n)
        if seen.get(key, -1) >= s:
            continue  # the same app listed twice (Start Menu and AppsFolder)
        seen[key] = s
        best.append((s, order, entry))
    if not best:
        return None
    best.sort(key=lambda item: (-item[0], len(item[2].name), item[1]))
    top = best[0]
    if top[0] < 90:
        rivals = {_key(e.name) for s, _o, e in best if s == top[0]}
        if len(rivals) > 1:
            return None
    return top[2]


# --------------------------------------------------------------------------- Win32

_libs = None
_WNDENUMPROC = None


class _Libs:
    pass


def _api() -> _Libs:
    """The DLLs with prototypes set. Windows only."""
    global _libs, _WNDENUMPROC
    if sys.platform != "win32":
        raise OSError("The Windows shell is only available on Windows.")
    if _libs is not None:
        return _libs
    L = _Libs()
    u = L.user32 = ctypes.WinDLL("user32", use_last_error=True)
    k = L.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a = L.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    s = L.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    o = L.ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    try:
        d = L.dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        d.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        d.DwmGetWindowAttribute.restype = ctypes.c_long
    except OSError:
        L.dwmapi = None

    H, B, D = wintypes.HWND, wintypes.BOOL, wintypes.DWORD
    _WNDENUMPROC = ctypes.WINFUNCTYPE(B, H, wintypes.LPARAM)

    def proto(dll, name, argtypes, restype):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = argtypes, restype

    proto(u, "GetForegroundWindow", [], H)
    proto(u, "GetWindowThreadProcessId", [H, ctypes.POINTER(D)], D)
    proto(u, "IsWindow", [H], B)
    proto(u, "IsWindowVisible", [H], B)
    proto(u, "IsIconic", [H], B)
    proto(u, "IsHungAppWindow", [H], B)
    proto(u, "GetWindowTextLengthW", [H], ctypes.c_int)
    proto(u, "GetWindowTextW", [H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int)
    proto(u, "GetClassNameW", [H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int)
    L.GetWindowLongPtr = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
    L.GetWindowLongPtr.argtypes, L.GetWindowLongPtr.restype = [H, ctypes.c_int], ctypes.c_ssize_t
    proto(u, "EnumWindows", [_WNDENUMPROC, wintypes.LPARAM], B)
    proto(u, "GetWindowRect", [H, ctypes.POINTER(wintypes.RECT)], B)
    proto(u, "WindowFromPoint", [wintypes.POINT], H)
    proto(u, "GetAncestor", [H, wintypes.UINT], H)
    proto(u, "FindWindowExW", [H, H, wintypes.LPCWSTR, wintypes.LPCWSTR], H)
    proto(u, "ShowWindow", [H, ctypes.c_int], B)
    proto(u, "SetForegroundWindow", [H], B)
    proto(u, "BringWindowToTop", [H], B)
    proto(u, "AttachThreadInput", [D, D, B], B)
    proto(u, "SwitchToThisWindow", [H, B], None)
    proto(u, "AllowSetForegroundWindow", [D], B)
    proto(u, "SetWindowDisplayAffinity", [H, D], B)

    proto(k, "OpenProcess", [D, B, D], wintypes.HANDLE)
    proto(k, "CloseHandle", [wintypes.HANDLE], B)
    proto(k, "QueryFullProcessImageNameW", [wintypes.HANDLE, D, wintypes.LPWSTR, ctypes.POINTER(D)], B)
    proto(k, "GetCurrentProcessId", [], D)
    proto(k, "GetCurrentThreadId", [], D)
    proto(k, "GetCurrentProcess", [], wintypes.HANDLE)

    proto(a, "OpenProcessToken", [wintypes.HANDLE, D, ctypes.POINTER(wintypes.HANDLE)], B)
    proto(a, "GetTokenInformation", [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, D, ctypes.POINTER(D)], B)
    proto(a, "GetSidSubAuthorityCount", [ctypes.c_void_p], ctypes.POINTER(ctypes.c_ubyte))
    proto(a, "GetSidSubAuthority", [ctypes.c_void_p, D], ctypes.POINTER(D))

    proto(s, "SHGetKnownFolderPath",
          [ctypes.POINTER(_GUID), D, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)], ctypes.c_long)
    proto(s, "ShellExecuteExW", [ctypes.POINTER(_SHELLEXECUTEINFOW)], B)
    proto(s, "SHCreateItemFromParsingName",
          [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)], ctypes.c_long)

    proto(o, "CoTaskMemFree", [ctypes.c_void_p], None)
    proto(o, "CoInitializeEx", [ctypes.c_void_p, D], ctypes.c_long)
    proto(o, "CoUninitialize", [], None)
    _libs = L
    return L


class _Com:
    """Initialise COM on this thread for the duration of a block."""

    def __enter__(self):
        hr = _api().ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        self._undo = hr in (0, 1)  # S_OK or S_FALSE; RPC_E_CHANGED_MODE needs no undo
        return self

    def __exit__(self, *exc):
        if self._undo:
            _api().ole32.CoUninitialize()
        return False


def _com_call(ptr, index: int, restype, argtypes, *args):
    """Call method ``index`` of a raw COM interface pointer."""
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])
    return fn(ptr, *args)


def _release(ptr) -> None:
    if ptr:
        _com_call(ptr, 2, ctypes.c_ulong, [])


def known_folder_path(folder_id: str) -> str | None:
    """A known folder's path from its FOLDERID GUID."""
    L = _api()
    out = ctypes.c_void_p()
    guid = _GUID.parse(folder_id)
    if L.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0 or not out.value:
        return None
    try:
        return ctypes.wstring_at(out.value)
    finally:
        L.ole32.CoTaskMemFree(out)


def _token_integrity(L: _Libs, process_handle) -> int | None:
    """The integrity level RID of a process (0x2000 medium, 0x3000 high), or None if unreadable."""
    token = wintypes.HANDLE()
    if not L.advapi32.OpenProcessToken(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD(0)
        L.advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not L.advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buf, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_MANDATORY_LABEL.Label.Sid
        if not sid:
            return None
        count_ptr = L.advapi32.GetSidSubAuthorityCount(sid)
        if not count_ptr:
            return None  # a NULL pointer: reading it would crash, and "unreadable" means "do not drive"
        count = count_ptr[0]
        if not count:
            return None
        rid_ptr = L.advapi32.GetSidSubAuthority(sid, count - 1)
        if not rid_ptr:
            return None
        return int(rid_ptr[0])
    finally:
        L.kernel32.CloseHandle(token)


def is_elevated() -> bool:
    """Is this process running as administrator (elevated)?"""
    if sys.platform != "win32":
        return False
    L = _api()
    token = wintypes.HANDLE()
    if not L.advapi32.OpenProcessToken(L.kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        elevation, size = wintypes.DWORD(0), wintypes.DWORD(0)
        ok = L.advapi32.GetTokenInformation(
            token, _TOKEN_ELEVATION, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size)
        )
        return bool(ok and elevation.value)
    finally:
        L.kernel32.CloseHandle(token)


def exclude_from_capture(hwnd: int) -> bool:
    """Hide one of this process's windows from screen capture.

    Uses ``WDA_EXCLUDEFROMCAPTURE`` (the window is simply absent); on builds
    older than Windows 10 2004 it falls back to ``WDA_MONITOR`` (the window is
    captured as a black box). Windows of other processes cannot be changed.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    L = _api()
    if L.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return True
    err = ctypes.get_last_error()
    if L.user32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR):
        log.info("WDA_EXCLUDEFROMCAPTURE is not available (error %s); the window will be captured as black", err)
        return True
    log.warning("could not exclude window %#x from capture (error %s)", hwnd, ctypes.get_last_error())
    return False


# --------------------------------------------------------------------------- finding apps


def _app_path(exe: str) -> str | None:
    """Look an executable up in the App Paths registry keys."""
    import winreg

    sub = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for root, view in (
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    ):
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as key:
                value, _type = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        path = os.path.expandvars(str(value or "").strip().strip('"'))
        if path and os.path.lexists(path):
            return path
    return None


def _find_exe(exe: str) -> str | None:
    """App Paths first, then the Windows folders and the per-user app aliases."""
    if os.sep in exe or "/" in exe or ".." in exe:
        return None
    found = _app_path(exe)
    if found:
        return found
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    folders = [os.path.join(windir, "System32"), windir]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders.append(os.path.join(local, "Microsoft", "WindowsApps"))
    for folder in folders:
        path = os.path.join(folder, exe)
        if os.path.lexists(path):
            return path
    return None


def _start_menu_entries() -> list[AppEntry]:
    roots: list[str] = []
    for folder_id, env, tail in (
        (_FOLDERID_PROGRAMS, "APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
        (_FOLDERID_COMMON_PROGRAMS, "ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
    ):
        path = None
        try:
            path = known_folder_path(folder_id)
        except Exception:
            pass
        if not path and os.environ.get(env):
            path = os.path.join(os.environ[env], tail)
        if path and os.path.isdir(path) and path not in roots:
            roots.append(path)
    out: list[AppEntry] = []
    for root in roots:
        for folder, _dirs, files in os.walk(root):
            for name in files:
                stem, ext = os.path.splitext(name)
                if ext.lower() in (".lnk", ".appref-ms"):
                    out.append(AppEntry(stem, "shortcut", os.path.join(folder, name)))
    return out


def _apps_folder_entries() -> list[AppEntry]:
    """Everything in shell:AppsFolder (Store apps included) as name -> AUMID. Needs COM on this thread."""
    L = _api()
    iid_item = _GUID.parse("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")  # IShellItem
    bhid_enum = _GUID.parse("{94F60519-2850-4924-AA5A-D15E84868039}")  # BHID_EnumItems
    iid_enum = _GUID.parse("{70629033-E363-4A28-A567-0DB78006E6D7}")  # IEnumShellItems
    folder = ctypes.c_void_p()
    hr = L.shell32.SHCreateItemFromParsingName("shell:AppsFolder", None, ctypes.byref(iid_item), ctypes.byref(folder))
    if hr != 0 or not folder:
        raise OSError(f"shell:AppsFolder is not available (0x{hr & 0xFFFFFFFF:08X})")
    out: list[AppEntry] = []
    enum = ctypes.c_void_p()
    try:
        hr = _com_call(  # IShellItem::BindToHandler
            folder, 3, ctypes.c_long,
            [ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
            None, ctypes.byref(bhid_enum), ctypes.byref(iid_enum), ctypes.byref(enum),
        )
        if hr != 0 or not enum:
            raise OSError(f"could not list shell:AppsFolder (0x{hr & 0xFFFFFFFF:08X})")

        def display_name(item, sigdn: int) -> str:
            text = ctypes.c_void_p()
            hr2 = _com_call(  # IShellItem::GetDisplayName
                item, 5, ctypes.c_long, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], sigdn, ctypes.byref(text)
            )
            if hr2 != 0 or not text.value:
                return ""
            try:
                return ctypes.wstring_at(text.value)
            finally:
                L.ole32.CoTaskMemFree(text)

        while True:
            item, fetched = ctypes.c_void_p(), ctypes.c_ulong(0)
            hr = _com_call(  # IEnumShellItems::Next
                enum, 3, ctypes.c_long,
                [ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_ulong)],
                1, ctypes.byref(item), ctypes.byref(fetched),
            )
            if hr != 0 or not fetched.value or not item:
                break
            try:
                name = display_name(item, _SIGDN_NORMALDISPLAY)
                aumid = display_name(item, _SIGDN_PARENTRELATIVEPARSING)
                if name and aumid:
                    out.append(AppEntry(name, "aumid", aumid))
            finally:
                _release(item)
    finally:
        _release(enum)
        _release(folder)
    return out


class AppIndex:
    """The apps installed on this PC, scanned once on a background thread and cached."""

    def __init__(self, *, ttl_s: float = 600.0) -> None:
        self.ttl_s = ttl_s
        self.build_seconds = 0.0  # how long the last scan took
        self._lock = threading.Lock()
        self._entries: list[AppEntry] | None = None
        self._built_at = 0.0
        self._building: threading.Event | None = None

    def warm(self) -> threading.Event:
        """Start a scan unless a fresh one exists or one is running. Returns its "done" event."""
        with self._lock:
            if self._building is not None:
                return self._building
            done = threading.Event()
            if sys.platform != "win32":  # nothing to scan: an empty, finished index
                if self._entries is None:
                    self._entries, self._built_at = [], time.monotonic()
                done.set()
                return done
            if self._entries is not None and time.monotonic() - self._built_at < self.ttl_s:
                done.set()
                return done
            self._building = done
        threading.Thread(target=self._build, args=(done,), name="voxling-app-index", daemon=True).start()
        return done

    def refresh(self) -> threading.Event:
        with self._lock:
            self._built_at = -1e9
        return self.warm()

    def age(self) -> float:
        with self._lock:
            return time.monotonic() - self._built_at if self._entries is not None else float("inf")

    def entries(self, timeout: float = 15.0) -> list[AppEntry]:
        """The cached list, waiting for a scan when there is none yet."""
        done = self.warm()
        with self._lock:
            stale = self._entries
        if stale is not None and not done.is_set():
            return stale  # a refresh is running; the old list is good enough for now
        done.wait(timeout)
        with self._lock:
            return list(self._entries or [])

    def find(self, name: str, timeout: float = 15.0) -> AppEntry | None:
        return match_app(name, self.entries(timeout))

    def _build(self, done: threading.Event) -> None:
        t0 = time.perf_counter()
        entries: list[AppEntry] = []
        try:
            with _Com():
                try:
                    entries.extend(_start_menu_entries())
                except Exception:
                    log.exception("scanning the Start Menu failed")
                try:
                    entries.extend(_apps_folder_entries())
                except Exception as exc:
                    log.warning("listing Store apps failed: %s", exc)
        except Exception:
            log.exception("building the app index failed")
        finally:
            with self._lock:
                self._entries = entries
                self._built_at = time.monotonic()
                self.build_seconds = time.perf_counter() - t0
                self._building = None
            done.set()
            log.info("app index: %d entries in %.2f s", len(entries), self.build_seconds)


# --------------------------------------------------------------------------- the shell


class WindowsShell:
    """``ShellBackend`` for Windows."""

    def __init__(self, *, warm_index: bool = True) -> None:
        self._lock = threading.Lock()
        self._own: set[int] = set()
        self._index = AppIndex()
        self._pid_cache: dict[int, tuple[float, str, bool]] = {}  # pid -> (time, app, elevated)
        self._own_integrity: int | None = None
        if warm_index and sys.platform == "win32":
            self._index.warm()

    # ---- Voxling's own windows

    def register_own_window(self, hwnd: int) -> None:
        """Tell the shell that a window belongs to Voxling (never a target)."""
        if hwnd:
            with self._lock:
                self._own.add(int(hwnd))

    def unregister_own_window(self, hwnd: int) -> None:
        with self._lock:
            self._own.discard(int(hwnd))

    def exclude_from_capture(self, hwnd: int) -> bool:
        """Hide one of Voxling's windows from screen capture."""
        return exclude_from_capture(hwnd)

    def is_elevated(self) -> bool:
        """Is Voxling itself running as administrator?"""
        return is_elevated()

    # ---- windows

    def foreground(self) -> WindowInfo | None:
        """The window the user is working in, ignoring Voxling's own windows."""
        L = _api()
        ensure_dpi_aware()
        hwnd = L.user32.GetForegroundWindow()
        if hwnd and not self._is_own(L, hwnd) and self._class_name(L, hwnd) not in _SHELL_CHROME_CLASSES:
            return self._info(L, hwnd)
        for candidate in self._top_windows(L):
            if self._is_work_window(L, candidate):
                return self._info(L, candidate)
        return None

    def window_at(self, sx: int, sy: int, *, include_own: bool = False) -> WindowInfo | None:
        """The top-level window under a screen point, ignoring Voxling's own windows.

        ``include_own``: report one of Voxling's own windows (``own=True``) when it is what a click
        there would hit, so the executor never clicks its own confirmation pill. Click-through
        overlays are never what a click hits."""
        L = _api()
        ensure_dpi_aware()
        sx, sy = int(sx), int(sy)
        hwnd = L.user32.WindowFromPoint(wintypes.POINT(sx, sy))
        root = L.user32.GetAncestor(hwnd, _GA_ROOT) if hwnd else None
        if root and not self._is_own(L, root):
            return self._info(L, root)
        if root and include_own and not self._click_through(L, root):
            return self._info(L, root)
        for candidate in self._top_windows(L):
            if not L.user32.IsWindowVisible(candidate) or L.user32.IsIconic(candidate):
                continue
            if self._is_own(L, candidate) or self._cloaked(L, candidate):
                continue
            if self._click_through(L, candidate):
                continue
            x, y, w, h = self._rect(L, candidate)
            if w > 0 and h > 0 and x <= sx < x + w and y <= sy < y + h:
                return self._info(L, candidate)
        return None

    def layers(self) -> list:
        """The visible top-level windows, front first, as ``voxling.core.access.Layer`` (for masking
        what is not shared). Cloaked windows (other virtual desktops) and click-through layers are left
        out; the taskbar and notifications are in, so they can be masked like any other window."""
        L = _api()
        ensure_dpi_aware()
        out = []
        for hwnd in self._top_windows(L):
            try:
                if not L.user32.IsWindowVisible(hwnd) or L.user32.IsIconic(hwnd) or self._cloaked(L, hwnd):
                    continue
                rect = self._rect(L, hwnd)
                if rect[2] <= 0 or rect[3] <= 0:
                    continue
                out.append(self._layer(L, hwnd, rect, minimised=False))
            except Exception:  # noqa: BLE001 - a window that went away meanwhile
                continue
        return out

    def layer(self, hwnd: int):
        """One window as a ``Layer`` (minimised ones too), or None when it no longer exists."""
        L = _api()
        ensure_dpi_aware()
        if not hwnd or not L.user32.IsWindow(hwnd):
            return None
        minimised = bool(L.user32.IsIconic(hwnd)) or not L.user32.IsWindowVisible(hwnd)
        return self._layer(L, int(hwnd), self._rect(L, hwnd), minimised=minimised)

    def _layer(self, L: _Libs, hwnd: int, rect: Rect, *, minimised: bool):
        from voxling.core.access import Layer

        u = L.user32
        pid_out = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
        pid = int(pid_out.value)
        app, _elevated = self._process_facts(L, pid)
        owner = int(u.GetAncestor(hwnd, _GA_ROOTOWNER) or 0)
        style = int(L.GetWindowLongPtr(hwnd, _GWL_STYLE)) & 0xFFFFFFFF
        popup = bool(style & _WS_POPUP) and (style & _WS_CAPTION) != _WS_CAPTION
        length = u.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(min(length, 512) + 1)
            u.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value
        return Layer(hwnd=int(hwnd), rect=rect, pid=pid, app=app, title=title,
                     owner=owner if owner != hwnd else 0, popup=popup, own=self._is_own(L, hwnd),
                     minimised=minimised)

    def window_info(self, hwnd: int) -> WindowInfo | None:
        """Describe any top-level window (``own`` is set for Voxling's)."""
        L = _api()
        ensure_dpi_aware()
        if not hwnd or not L.user32.IsWindow(hwnd):
            return None
        return self._info(L, hwnd)

    def activate(self, hwnd: int) -> bool:
        """Bring a window to the foreground. Returns whether it is the foreground window now."""
        L = _api()
        u = L.user32
        if not hwnd or not u.IsWindow(hwnd):
            return False
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, _SW_RESTORE)

        def is_front() -> bool:
            fg = u.GetForegroundWindow()
            return bool(fg) and (fg == hwnd or u.GetAncestor(fg, _GA_ROOTOWNER) == hwnd)

        def settle(timeout: float = 0.25) -> bool:
            end = time.monotonic() + timeout
            while True:
                if is_front():
                    return True
                if time.monotonic() >= end:
                    return False
                time.sleep(0.01)

        if is_front():
            return True
        # 1. Plain request: works when Voxling owns the foreground or the lock has expired.
        u.SetForegroundWindow(hwnd)
        if settle(0.1):
            return True
        # 2. Windows lets the process that received the last input event set the
        #    foreground window. A tagged no-op mouse event makes that Voxling.
        self._claim_last_input()
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        if settle():
            return True
        # 3. Borrow the foreground thread's input state (skipped if that app is hung).
        fg = u.GetForegroundWindow()
        if fg and not u.IsHungAppWindow(fg):
            fg_thread = u.GetWindowThreadProcessId(fg, None)
            me = L.kernel32.GetCurrentThreadId()
            if fg_thread and fg_thread != me and u.AttachThreadInput(me, fg_thread, True):
                try:
                    u.BringWindowToTop(hwnd)
                    u.SetForegroundWindow(hwnd)
                finally:
                    u.AttachThreadInput(me, fg_thread, False)
                if settle():
                    return True
        # 4. Last resort: what Alt+Tab does.
        u.SwitchToThisWindow(hwnd, True)
        return settle()

    # ---- opening things

    def resolve(self, target: str) -> tuple[str, str, str] | None:
        """Work out what ``target`` means without opening anything.

        Returns ``(kind, value, display_name)`` or None. ``kind`` is one of
        ``url``, ``uri``, ``path``, ``folder``, ``exe``, ``shortcut``, ``aumid``.
        """
        text = clean_target(target)
        if not text:
            return None
        hit = classify_target(text)
        if hit:
            return hit
        expanded = os.path.expandvars(os.path.expanduser(text))
        if os.path.isabs(expanded) or expanded.startswith("\\\\"):
            if os.path.exists(expanded):
                path = os.path.normpath(expanded)
                return ("path", path, os.path.basename(path) or path)
            return None
        if looks_like_path(text):
            return None
        query = app_query(text)
        if not query:
            return None

        folder_key = _key(re.sub(r"\b(folder|directory)\b", " ", query)) or query
        folder_key = _FOLDER_ALIASES.get(folder_key, folder_key)
        if folder_key in _KNOWN_FOLDERS and sys.platform == "win32":
            folder_id, display = _KNOWN_FOLDERS[folder_key]
            path = known_folder_path(folder_id)
            if path and os.path.isdir(path):
                return ("folder", path, display)

        for names, display, candidates in _WELL_KNOWN:
            if query in names:
                hit = self._first_candidate(candidates, display)
                if hit:
                    return hit
                break

        # Any other name: only the App Paths registry, never a bare search of the
        # Windows folders ("open logoff" must not find System32's logoff.exe).
        if re.fullmatch(r"[\w+\-. ]+", query):
            exe = self._app_path(query + ".exe") or self._app_path(query.replace(" ", "") + ".exe")
            if exe:
                return ("exe", exe, _display_for(text))

        entry = self._find_app(query)
        if entry is not None:
            return (entry.kind, entry.value, entry.name)
        return None

    def open(self, target: str, *, activate: bool = True) -> ActionResult:
        """Open an app by name, a folder, a file path or a URL."""
        text = clean_target(target)
        try:
            hit = self.resolve(text)
        except Exception as exc:
            log.exception("resolving an open target failed")
            return ActionResult(ok=False, via="shell", error="failed", detail=f"Could not look that up: {exc}")
        return self.open_resolved(text, hit, activate=activate)

    def open_resolved(self, target: str, hit: tuple[str, str, str] | None, *, activate: bool = True) -> ActionResult:
        """Launch exactly what ``resolve(target)`` returned (``hit``), so what the safety gate
        judged is what starts; ``None`` reports that nothing was found."""
        text = clean_target(target)
        if hit is None:
            if not text:
                detail = "Nothing to open: the name is empty."
            elif looks_like_path(text) or os.path.isabs(text):
                detail = f'Could not find the file or folder "{text}"'
            else:
                detail = f'Could not find an app called "{text}"'
            return ActionResult(ok=False, via="shell", error="no_target", detail=detail)
        kind, value, display = hit
        try:
            self._launch(kind, value, activate)
        except OSError as exc:
            code = getattr(exc, "winerror", None) or 0
            if code in (2, 3):
                return ActionResult(ok=False, via="shell", error="no_target", detail=f"Could not find {display}")
            if code == 1223:
                return ActionResult(ok=False, via="shell", error="cancelled", detail=f"Opening {display} was cancelled")
            if code == 1155:
                return ActionResult(
                    ok=False, via="shell", error="failed", detail=f"Windows has no app set up to open {display}"
                )
            reason = (exc.strerror or str(exc)).strip().rstrip(".")
            return ActionResult(ok=False, via="shell", error="failed", detail=f"Windows could not open {display}: {reason}")
        return ActionResult(ok=True, via="shell", detail=f"Opened {display}")

    def open_in(self, program: str, url: str, *, activate: bool = True) -> ActionResult:
        """Open a web address in one particular browser (its program's full path): the browser the user
        chose, not whichever one Windows would pick. The address reaches it as one quoted argument."""
        link = launch_link(url)
        if not re.match(r"^https?://", link, re.I):
            return ActionResult(ok=False, via="shell", error="refused", detail="Only web addresses open in a browser.")
        name = os.path.basename(program)
        try:
            L = _api()
            if activate:
                self._claim_last_input()
                L.user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
            info = _SHELLEXECUTEINFOW()
            info.cbSize = ctypes.sizeof(info)
            info.fMask = _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
            info.lpVerb = "open"
            info.lpFile = program
            info.lpParameters = '"' + link + '"'
            info.lpDirectory = os.path.expanduser("~")
            info.nShow = _SW_SHOWNORMAL if activate else _SW_SHOWNOACTIVATE
            follow = self._follow("exe", program) if activate else None
            with _Com():
                ok = L.shell32.ShellExecuteExW(ctypes.byref(info))
                err = ctypes.get_last_error()
            if not ok:
                raise ctypes.WinError(err or 1)
            if follow is not None:
                follow.start()
        except OSError as exc:
            reason = (exc.strerror or str(exc)).strip().rstrip(".")
            return ActionResult(ok=False, via="shell", error="failed", detail=f"Windows could not start {name}: {reason}")
        return ActionResult(ok=True, via="shell", detail=f"Opened the page in {name}")

    def open_tabs(self, program: str, links: list[str], *, activate: bool = True) -> ActionResult:
        """Open several web addresses (and the browser's own new-tab pages) in one start of ``program``, a
        browser's full path: a browser that is already running opens them as new tabs of its window, in order.
        Each address reaches it as one quoted argument; nothing but http(s) and a new-tab page is accepted."""
        args = []
        for raw in links:
            link = launch_link(raw)
            if not (re.match(r"^https?://", link, re.I) or link in NEW_TAB_PAGES):
                return ActionResult(ok=False, via="shell", error="refused", detail="Only web addresses open in a browser.")
            args.append('"' + link + '"')
        params = " ".join(args)
        if not args or len(params) > 30000:
            return ActionResult(ok=False, via="shell", error="refused", detail="Too many addresses for one start.")
        name = os.path.basename(program)
        try:
            L = _api()
            if activate:
                self._claim_last_input()
                L.user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
            info = _SHELLEXECUTEINFOW()
            info.cbSize = ctypes.sizeof(info)
            info.fMask = _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
            info.lpVerb = "open"
            info.lpFile = program
            info.lpParameters = params
            info.lpDirectory = os.path.expanduser("~")
            info.nShow = _SW_SHOWNORMAL if activate else _SW_SHOWNOACTIVATE
            follow = self._follow("exe", program) if activate else None
            with _Com():
                ok = L.shell32.ShellExecuteExW(ctypes.byref(info))
                err = ctypes.get_last_error()
            if not ok:
                raise ctypes.WinError(err or 1)
            if follow is not None:
                follow.start()
        except OSError as exc:
            reason = (exc.strerror or str(exc)).strip().rstrip(".")
            return ActionResult(ok=False, via="shell", error="failed", detail=f"Windows could not start {name}: {reason}")
        return ActionResult(ok=True, via="shell", detail=f"Opened {len(args)} tab(s) in {name}")

    def shortcut_target(self, lnk: str) -> str:
        """The program a .lnk shortcut starts ("" when there is none, such as a Store app's)."""
        return self.shortcut_parts(lnk)[0]

    def shortcut_parts(self, lnk: str) -> tuple[str, str]:
        """(the program a .lnk shortcut starts, the arguments it gives it)."""
        if sys.platform != "win32" or not str(lnk).lower().endswith(".lnk"):
            return "", ""
        try:
            import comtypes.client

            with _Com():
                link = comtypes.client.CreateObject("WScript.Shell", dynamic=True).CreateShortcut(str(lnk))
                return str(link.TargetPath or ""), str(link.Arguments or "")
        except Exception:
            log.debug("could not read a shortcut's target", exc_info=True)
            return "", ""

    def _started_by_name(self, name: str) -> tuple[str, str] | None:
        """(the program, its arguments) that ``open`` with this app's name starts, from what is known already."""
        entry = self._index.find(name, 1.0)
        if entry is not None:
            return self.shortcut_parts(entry.value) if entry.kind == "shortcut" else None
        exe = self._app_path(name + ".exe") if re.fullmatch(r"[\w+\-. ]+", name) else None
        return (exe, "") if exe else None

    def what_opens(self, window: Any, how: str, texts: tuple[str, ...]) -> str | None:
        """Whether a double-click or Enter in ``window`` starts a program (``win.what_opens``)."""
        from .what_opens import kind_of_link, what_opens

        return what_opens(window, how, texts,
                          lambda name, lnk: kind_of_link(name, lnk, self.shortcut_parts, self._started_by_name))

    def warm_index(self) -> None:
        """Start scanning installed apps in the background (also done by the constructor)."""
        self._index.warm()

    @property
    def index(self) -> AppIndex:
        return self._index

    # ---- internals: resolving and launching

    def _find_exe(self, exe: str) -> str | None:
        return _find_exe(exe) if sys.platform == "win32" else None

    def _app_path(self, exe: str) -> str | None:
        return _app_path(exe) if sys.platform == "win32" else None

    def _find_app(self, name: str) -> AppEntry | None:
        if sys.platform != "win32":
            return None
        entry = self._index.find(name)
        if entry is None and self._index.age() > 30.0:
            self._index.refresh().wait(15.0)  # maybe it was installed a moment ago
            entry = self._index.find(name)
        return entry

    def _first_candidate(self, candidates, display: str) -> tuple[str, str, str] | None:
        for kind, value in candidates:
            if kind == "uri":
                return ("uri", value, display)
            if kind == "exe":
                path = self._find_exe(value)
                if path:
                    return ("exe", path, display)
            elif kind == "app":
                entry = self._find_app(value)
                if entry is not None and score_name(_tokens(value), _tokens(entry.name)) >= 94:
                    return (entry.kind, entry.value, display)
        return None

    def _launch(self, kind: str, value: str, activate: bool) -> None:
        """Start the resolved target. Raises OSError (with ``winerror``) on failure."""
        L = _api()
        file, params, verb = value, None, "open"
        if kind == "aumid":
            # Explorer from the Windows folder, never one found on the search path; the id quoted.
            file, params = _explorer_exe(), '"shell:AppsFolder\\' + value.replace('"', "") + '"'
        elif kind in ("url", "uri"):
            file = launch_link(value)
        elif kind == "path":
            verb = None  # a document opens with its own default action (Play, Open, ...)
        if activate:
            # Let the new app take the foreground even though Voxling is in the background.
            self._claim_last_input()
            L.user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
        info = _SHELLEXECUTEINFOW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
        info.lpVerb = verb
        info.lpFile = file
        info.lpParameters = params
        # The app starts in the user's folder, never in the folder of the file it opens: a program
        # started in Downloads could load a planted DLL from there.
        info.lpDirectory = os.path.expanduser("~")
        info.nShow = _SW_SHOWNORMAL if activate else _SW_SHOWNOACTIVATE
        follow = self._follow(kind, value) if activate else None
        with _Com():
            ok = L.shell32.ShellExecuteExW(ctypes.byref(info))
            err = ctypes.get_last_error()
        if not ok:
            raise ctypes.WinError(err or 1)
        if follow is not None:
            follow.start()

    def _follow(self, kind: str, value: str) -> Any:
        """The window of what is started now gets the whole screen when it is one to work in
        (``voxling.skills.new_window``). Never a reason not to start it."""
        try:
            from voxling.skills import new_window

            return new_window.launching(self, kind, value)
        except Exception as exc:  # noqa: BLE001
            log.debug("the new window is not followed: %s", type(exc).__name__)
            return None

    def _claim_last_input(self) -> None:
        """Inject one tagged, empty mouse event so Windows counts Voxling as the last input source."""
        try:
            from voxling.win import input as _input

            _input._send_input([_input.mouse_input(0)])
        except Exception:
            pass

    # ---- internals: windows

    def _top_windows(self, L: _Libs) -> list[int]:
        """Top-level windows from front to back."""
        found: list[int] = []

        def collect(hwnd, _lparam):
            if hwnd:
                found.append(int(hwnd))
            return True

        callback = _WNDENUMPROC(collect)
        L.user32.EnumWindows(callback, 0)
        return found

    def _is_own(self, L: _Libs, hwnd: int) -> bool:
        with self._lock:
            own = set(self._own)
        if hwnd in own:
            return True
        owner = L.user32.GetAncestor(hwnd, _GA_ROOTOWNER)
        if owner and owner in own:
            return True
        pid = wintypes.DWORD(0)
        L.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == L.kernel32.GetCurrentProcessId()

    def _click_through(self, L: _Libs, hwnd: int) -> bool:
        ex = L.GetWindowLongPtr(hwnd, _GWL_EXSTYLE)
        return bool(ex & _WS_EX_TRANSPARENT and ex & _WS_EX_LAYERED)

    def _cloaked(self, L: _Libs, hwnd: int) -> bool:
        if L.dwmapi is None:
            return False
        value = wintypes.DWORD(0)
        hr = L.dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        return hr == 0 and value.value != 0

    def _class_name(self, L: _Libs, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        L.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _rect(self, L: _Libs, hwnd: int) -> Rect:
        rc = wintypes.RECT()
        ok = False
        if L.dwmapi is not None:
            ok = L.dwmapi.DwmGetWindowAttribute(
                hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rc), ctypes.sizeof(rc)
            ) == 0
        if not ok and not L.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return (0, 0, 0, 0)
        return (int(rc.left), int(rc.top), max(0, int(rc.right - rc.left)), max(0, int(rc.bottom - rc.top)))

    def _is_work_window(self, L: _Libs, hwnd: int) -> bool:
        """Could this be the window the user is working in?"""
        u = L.user32
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
            return False
        ex = L.GetWindowLongPtr(hwnd, _GWL_EXSTYLE)
        if ex & (_WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE):
            return False
        if self._cloaked(L, hwnd) or self._is_own(L, hwnd):
            return False
        _x, _y, w, h = self._rect(L, hwnd)
        return w > 0 and h > 0

    def _process_facts(self, L: _Libs, pid: int) -> tuple[str, bool]:
        """(app name, elevated) for a process, cached briefly."""
        now = time.monotonic()
        with self._lock:
            hit = self._pid_cache.get(pid)
            if hit and now - hit[0] < 5.0:
                return hit[1], hit[2]
        app, elevated = "", False
        handle = L.kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid) if pid else None
        if not handle:
            # A process Voxling cannot even look at (access denied, a protected process, an unknown
            # owner) is treated as one it must not drive: failing open would let it act there.
            elevated = True
            if not pid:
                return app, elevated  # no owner to remember
        else:
            try:
                size = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(size.value)
                if L.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    app = os.path.basename(buf.value).lower()
                    if app.endswith(".exe"):
                        app = app[:-4]
                theirs = _token_integrity(L, handle)
                if self._own_integrity is None:
                    self._own_integrity = _token_integrity(L, L.kernel32.GetCurrentProcess()) or 0x2000
                elevated = theirs is None or theirs > self._own_integrity
            finally:
                L.kernel32.CloseHandle(handle)
        with self._lock:
            if len(self._pid_cache) > 256:
                self._pid_cache.clear()
            self._pid_cache[pid] = (now, app, elevated)
        return app, elevated

    def _info(self, L: _Libs, hwnd: int) -> WindowInfo:
        u = L.user32
        pid_out = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
        pid = int(pid_out.value)
        app, elevated = self._process_facts(L, pid)
        if app == "applicationframehost":
            # A Store app: the frame belongs to the host, the content to the real app.
            core = u.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
            if core:
                core_pid = wintypes.DWORD(0)
                u.GetWindowThreadProcessId(core, ctypes.byref(core_pid))
                if core_pid.value and core_pid.value != pid:
                    real_app, real_elevated = self._process_facts(L, int(core_pid.value))
                    # An elevated Store app's process cannot be opened, so it has no name; its
                    # elevation still counts.
                    elevated = elevated or real_elevated
                    if real_app:
                        pid, app = int(core_pid.value), real_app
        length = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, length) + 1)
        u.GetWindowTextW(hwnd, buf, len(buf))
        return WindowInfo(
            hwnd=int(hwnd),
            pid=pid,
            app=app,
            title=buf.value,
            rect=self._rect(L, hwnd),
            elevated=elevated,
            own=self._is_own(L, hwnd),
        )


def _explorer_exe() -> str:
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return os.path.join(windir, "explorer.exe")


# A browser's own page for a new, empty tab: the only addresses besides http(s) a browser is started with.
NEW_TAB_PAGES = frozenset({"chrome://newtab/", "edge://newtab/", "brave://newtab/", "about:newtab", "about:blank"})


def launch_link(value: str) -> str:
    """A URL or URI as handed to Windows: spaces and quotes percent-encoded, so the browser
    receives one address and never an extra command-line argument."""
    return re.sub(r"[\s\"<>]", lambda m: "%{:02X}".format(ord(m.group(0))), value.strip())


def _display_for(text: str) -> str:
    """A tidy display name for something the user named in lower case."""
    name = re.sub(r"\.(exe|lnk)$", "", text.strip(), flags=re.I)
    return name.title() if name == name.lower() else name
