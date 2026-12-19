"""The desktop's own folder view: how many icons it shows, how they are sorted,
and sorting them the way the desktop's right-click "Sort by" menu does.

The path to the view is the one Raymond Chen describes in "Manipulating the
positions of desktop icons":

    IShellWindows.FindWindowSW(CSIDL_DESKTOP, SWC_DESKTOP, SWFO_NEEDDISPATCH)
      -> IServiceProvider.QueryService(SID_STopLevelBrowser, IShellBrowser)
      -> IShellBrowser.QueryActiveShellView -> IShellView -> IFolderView2

The interfaces are declared here with ``comtypes`` in the exact vtable order of
the Windows SDK headers (ExDisp.h, servprov.h, ShObjIdl.h, ShObjIdl_core.h); ``VTABLE`` lists the
slot of every method this module calls, and the tests check the declarations
against it. Every call runs on a fresh thread in a single-threaded apartment
with a time limit, so a hung Explorer never hangs the caller.

Sorting is checked by where the icons really are, not by reading the sort back:
item names, dates and sizes are read into memory only to compare the on-screen
order with the order asked for. Nothing here logs or returns them: counts only.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from voxling.core.text import N_, fmt

log = logging.getLogger("voxling.desktop_view")

TIMEOUT_S = 10.0
SORT_TIMEOUT_S = 15.0  # sorting may wait twice for Explorer to lay the icons out
SETTLE_S = 2.0  # how long to wait for the icons to reach their places after a change
POLL_S = 0.15
_clock = time.monotonic  # tests replace these
_sleep = time.sleep

# PKEY_ItemNameDisplay, PKEY_DateModified, PKEY_Size, PKEY_ItemTypeText (all in FMTID_Storage).
FMTID_STORAGE = "{B725F130-47EF-101A-A5F1-02608C9EEBAC}"
SORT_BY: dict[str, int] = {"name": 10, "date_modified": 14, "size": 12, "type": 4}
SORT_ASCENDING, SORT_DESCENDING = 1, -1

CLSID_SHELL_WINDOWS = "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"
SID_STOP_LEVEL_BROWSER = "{4C96BE40-915C-11CF-99D3-00AA004AE837}"
CSIDL_DESKTOP = 0
SWC_DESKTOP = 0x8
SWFO_NEEDDISPATCH = 0x1
SVGIO_ALLVIEW = 0x2
FWF_AUTOARRANGE = 0x1
FWF_SNAPTOGRID = 0x4
FWF_NOICONS = 0x1000
SVSI_POSITIONITEM = 0x80  # SelectAndPositionItems: only place the items, select nothing
PID_FILE_ATTRIBUTES = 13  # PKEY_FileAttributes, FMTID_Storage
FILE_ATTRIBUTE_DIRECTORY = 0x10

# Slot (0-based, IUnknown's three methods first) of each method called here, from the SDK headers.
VTABLE: dict[str, dict[str, int]] = {
    "IShellWindows": {"FindWindowSW": 15},
    "IServiceProvider": {"QueryService": 3},
    "IShellBrowser": {"GetWindow": 3, "QueryActiveShellView": 15},
    "IShellView": {"GetWindow": 3},
    "IFolderView2": {"Item": 6, "ItemCount": 7, "GetItemPosition": 11, "GetSpacing": 12, "SetCurrentFolderFlags": 24, "GetCurrentFolderFlags": 25,
                     "GetSortColumnCount": 26, "SetSortColumns": 27, "GetSortColumns": 28},
    "IShellItem2": {"GetFileTime": 15, "GetString": 17, "GetUInt32": 18, "GetUInt64": 19},
}

UNREACHABLE = N_("Voxling could not reach the desktop icons. Windows Explorer may not be running.")
ICONS_HIDDEN = N_("The desktop icons are hidden. To show them, right-click the desktop and choose "
                  "View > Show desktop icons.")
NO_ANSWER = N_("Windows Explorer did not answer in time.")
NEEDS_WINDOWS = N_("The desktop icons can only be sorted on Windows.")
NOT_MOVED = N_("Windows recorded the sort, but the desktop icons did not move.")
NOT_IN_ORDER = N_("The desktop icons moved, but Voxling could not confirm they are in the order you asked for.")


class DesktopViewError(Exception):
    """A plain sentence for the user (marked for translation)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------- COM declarations

_types: dict[str, Any] | None = None


def interfaces() -> dict[str, Any]:
    """The interface classes and structures, declared once, lazily (``comtypes`` is Windows-only)."""
    global _types
    if _types is not None:
        return _types
    from ctypes import POINTER, Structure, c_int, c_long, c_uint, c_void_p, c_wchar_p
    from ctypes.wintypes import BOOL, DWORD, FILETIME, HWND, POINT

    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    from comtypes.automation import VARIANT, IDispatch

    class PROPERTYKEY(Structure):
        _fields_ = [("fmtid", GUID), ("pid", DWORD)]

    class SORTCOLUMN(Structure):
        _fields_ = [("propkey", PROPERTYKEY), ("direction", c_int)]

    class IServiceProvider(IUnknown):  # servprov.h
        _iid_ = GUID("{6D5140C1-7436-11CE-8034-00AA006009FA}")
        _methods_ = [
            COMMETHOD([], HRESULT, "QueryService", (["in"], POINTER(GUID), "guidService"),
                      (["in"], POINTER(GUID), "riid"), (["out"], POINTER(POINTER(IUnknown)), "ppvObject")),
        ]

    class IShellWindows(IDispatch):  # ExDisp.h (dual)
        _iid_ = GUID("{85CB6900-4D95-11CF-960C-0080C7F4EE85}")
        _methods_ = [
            COMMETHOD([], HRESULT, "get_Count", (["out"], POINTER(c_long), "Count")),
            COMMETHOD([], HRESULT, "Item", (["in"], VARIANT, "index"), (["out"], POINTER(POINTER(IDispatch)), "Folder")),
            COMMETHOD([], HRESULT, "_NewEnum", (["out"], POINTER(POINTER(IUnknown)), "ppunk")),
            COMMETHOD([], HRESULT, "Register", (["in"], POINTER(IDispatch), "pid"), (["in"], c_long, "hwnd"),
                      (["in"], c_int, "swClass"), (["out"], POINTER(c_long), "plCookie")),
            COMMETHOD([], HRESULT, "RegisterPending", (["in"], c_long, "lThreadId"),
                      (["in"], POINTER(VARIANT), "pvarloc"), (["in"], POINTER(VARIANT), "pvarlocRoot"),
                      (["in"], c_int, "swClass"), (["out"], POINTER(c_long), "plCookie")),
            COMMETHOD([], HRESULT, "Revoke", (["in"], c_long, "lCookie")),
            COMMETHOD([], HRESULT, "OnNavigate", (["in"], c_long, "lCookie"), (["in"], POINTER(VARIANT), "pvarLoc")),
            COMMETHOD([], HRESULT, "OnActivated", (["in"], c_long, "lCookie"), (["in"], ctypes.c_short, "fActive")),
            COMMETHOD([], HRESULT, "FindWindowSW", (["in"], POINTER(VARIANT), "pvarLoc"),
                      (["in"], POINTER(VARIANT), "pvarLocRoot"), (["in"], c_int, "swClass"),
                      (["out"], POINTER(c_long), "phwnd"), (["in"], c_int, "swfwOptions"),
                      (["out"], POINTER(POINTER(IDispatch)), "ppdispOut")),
            COMMETHOD([], HRESULT, "OnCreated", (["in"], c_long, "lCookie"), (["in"], POINTER(IUnknown), "punk")),
            COMMETHOD([], HRESULT, "ProcessAttachDetach", (["in"], ctypes.c_short, "fAttach")),
        ]

    class IOleWindow(IUnknown):  # oleidl.h
        _iid_ = GUID("{00000114-0000-0000-C000-000000000046}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetWindow", (["out"], POINTER(HWND), "phwnd")),
            COMMETHOD([], HRESULT, "ContextSensitiveHelp", (["in"], BOOL, "fEnterMode")),
        ]

    class IShellView(IOleWindow):  # ShObjIdl.h
        _iid_ = GUID("{000214E3-0000-0000-C000-000000000046}")
        _methods_ = [
            COMMETHOD([], HRESULT, "TranslateAccelerator", (["in"], c_void_p, "pmsg")),
            COMMETHOD([], HRESULT, "EnableModeless", (["in"], BOOL, "fEnable")),
            COMMETHOD([], HRESULT, "UIActivate", (["in"], c_uint, "uState")),
            COMMETHOD([], HRESULT, "Refresh"),
            COMMETHOD([], HRESULT, "CreateViewWindow", (["in"], c_void_p, "psvPrevious"),
                      (["in"], c_void_p, "pfs"), (["in"], c_void_p, "psb"), (["in"], c_void_p, "prcView"),
                      (["out"], POINTER(HWND), "phWnd")),
            COMMETHOD([], HRESULT, "DestroyViewWindow"),
            COMMETHOD([], HRESULT, "GetCurrentInfo", (["in"], c_void_p, "pfs")),
            COMMETHOD([], HRESULT, "AddPropertySheetPages", (["in"], DWORD, "dwReserved"),
                      (["in"], c_void_p, "pfn"), (["in"], c_void_p, "lparam")),
            COMMETHOD([], HRESULT, "SaveViewState"),
            COMMETHOD([], HRESULT, "SelectItem", (["in"], c_void_p, "pidlItem"), (["in"], c_uint, "uFlags")),
            COMMETHOD([], HRESULT, "GetItemObject", (["in"], c_uint, "uItem"), (["in"], POINTER(GUID), "riid"),
                      (["in"], POINTER(c_void_p), "ppv")),
        ]

    class IShellBrowser(IOleWindow):  # ShObjIdl.h
        _iid_ = GUID("{000214E2-0000-0000-C000-000000000046}")
        _methods_ = [
            COMMETHOD([], HRESULT, "InsertMenusSB", (["in"], c_void_p, "hmenuShared"), (["in"], c_void_p, "lpMenuWidths")),
            COMMETHOD([], HRESULT, "SetMenuSB", (["in"], c_void_p, "hmenuShared"), (["in"], c_void_p, "holemenuRes"),
                      (["in"], HWND, "hwndActiveObject")),
            COMMETHOD([], HRESULT, "RemoveMenusSB", (["in"], c_void_p, "hmenuShared")),
            COMMETHOD([], HRESULT, "SetStatusTextSB", (["in"], c_wchar_p, "pszStatusText")),
            COMMETHOD([], HRESULT, "EnableModelessSB", (["in"], BOOL, "fEnable")),
            COMMETHOD([], HRESULT, "TranslateAcceleratorSB", (["in"], c_void_p, "pmsg"), (["in"], ctypes.c_ushort, "wID")),
            COMMETHOD([], HRESULT, "BrowseObject", (["in"], c_void_p, "pidl"), (["in"], c_uint, "wFlags")),
            COMMETHOD([], HRESULT, "GetViewStateStream", (["in"], DWORD, "grfMode"), (["in"], POINTER(c_void_p), "ppStrm")),
            COMMETHOD([], HRESULT, "GetControlWindow", (["in"], c_uint, "id"), (["out"], POINTER(HWND), "phwnd")),
            COMMETHOD([], HRESULT, "SendControlMsg", (["in"], c_uint, "id"), (["in"], c_uint, "uMsg"),
                      (["in"], c_void_p, "wParam"), (["in"], c_void_p, "lParam"), (["in"], c_void_p, "pret")),
            COMMETHOD([], HRESULT, "QueryActiveShellView", (["out"], POINTER(POINTER(IShellView)), "ppshv")),
            COMMETHOD([], HRESULT, "OnViewWindowActive", (["in"], POINTER(IShellView), "pshv")),
            COMMETHOD([], HRESULT, "SetToolbarItems", (["in"], c_void_p, "lpButtons"), (["in"], c_uint, "nButtons"),
                      (["in"], c_uint, "uFlags")),
        ]

    class IFolderView(IUnknown):  # ShObjIdl.h
        _iid_ = GUID("{CDE725B0-CCC9-4519-917E-325D72FAB4CE}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCurrentViewMode", (["out"], POINTER(c_uint), "pViewMode")),
            COMMETHOD([], HRESULT, "SetCurrentViewMode", (["in"], c_uint, "ViewMode")),
            COMMETHOD([], HRESULT, "GetFolder", (["in"], POINTER(GUID), "riid"), (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "Item", (["in"], c_int, "iItemIndex"), (["out"], POINTER(c_void_p), "ppidl")),
            COMMETHOD([], HRESULT, "ItemCount", (["in"], c_uint, "uFlags"), (["out"], POINTER(c_int), "pcItems")),
            COMMETHOD([], HRESULT, "Items", (["in"], c_uint, "uFlags"), (["in"], POINTER(GUID), "riid"),
                      (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetSelectionMarkedItem", (["out"], POINTER(c_int), "piItem")),
            COMMETHOD([], HRESULT, "GetFocusedItem", (["out"], POINTER(c_int), "piItem")),
            COMMETHOD([], HRESULT, "GetItemPosition", (["in"], c_void_p, "pidl"), (["out"], POINTER(POINT), "ppt")),
            COMMETHOD([], HRESULT, "GetSpacing", (["in"], POINTER(POINT), "ppt")),
            COMMETHOD([], HRESULT, "GetDefaultSpacing", (["in"], c_void_p, "ppt")),
            COMMETHOD([], HRESULT, "GetAutoArrange"),
            COMMETHOD([], HRESULT, "SelectItem", (["in"], c_int, "iItem"), (["in"], DWORD, "dwFlags")),
            COMMETHOD([], HRESULT, "SelectAndPositionItems", (["in"], c_uint, "cidl"), (["in"], c_void_p, "apidl"),
                      (["in"], c_void_p, "apt"), (["in"], DWORD, "dwFlags")),
        ]

    class IFolderView2(IFolderView):  # ShObjIdl.h
        _iid_ = GUID("{1AF3A467-214F-4298-908E-06B03E0B39F9}")
        _methods_ = [
            COMMETHOD([], HRESULT, "SetGroupBy", (["in"], POINTER(PROPERTYKEY), "key"), (["in"], BOOL, "fAscending")),
            COMMETHOD([], HRESULT, "GetGroupBy", (["in"], POINTER(PROPERTYKEY), "pkey"), (["in"], POINTER(BOOL), "pfAscending")),
            COMMETHOD([], HRESULT, "SetViewProperty", (["in"], c_void_p, "pidl"), (["in"], POINTER(PROPERTYKEY), "propkey"),
                      (["in"], c_void_p, "propvar")),
            COMMETHOD([], HRESULT, "GetViewProperty", (["in"], c_void_p, "pidl"), (["in"], POINTER(PROPERTYKEY), "propkey"),
                      (["in"], c_void_p, "ppropvar")),
            COMMETHOD([], HRESULT, "SetTileViewProperties", (["in"], c_void_p, "pidl"), (["in"], c_wchar_p, "pszPropList")),
            COMMETHOD([], HRESULT, "SetExtendedTileViewProperties", (["in"], c_void_p, "pidl"),
                      (["in"], c_wchar_p, "pszPropList")),
            COMMETHOD([], HRESULT, "SetText", (["in"], c_int, "iType"), (["in"], c_wchar_p, "pwszText")),
            COMMETHOD([], HRESULT, "SetCurrentFolderFlags", (["in"], DWORD, "dwMask"), (["in"], DWORD, "dwFlags")),
            COMMETHOD([], HRESULT, "GetCurrentFolderFlags", (["out"], POINTER(DWORD), "pdwFlags")),
            COMMETHOD([], HRESULT, "GetSortColumnCount", (["out"], POINTER(c_int), "pcColumns")),
            COMMETHOD([], HRESULT, "SetSortColumns", (["in"], POINTER(SORTCOLUMN), "rgSortColumns"),
                      (["in"], c_int, "cColumns")),
            COMMETHOD([], HRESULT, "GetSortColumns", (["in"], POINTER(SORTCOLUMN), "rgSortColumns"),
                      (["in"], c_int, "cColumns")),
            COMMETHOD([], HRESULT, "GetItem", (["in"], c_int, "iItem"), (["in"], POINTER(GUID), "riid"),
                      (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetVisibleItem", (["in"], c_int, "iStart"), (["in"], BOOL, "fPrevious"),
                      (["out"], POINTER(c_int), "piItem")),
            COMMETHOD([], HRESULT, "GetSelectedItem", (["in"], c_int, "iStart"), (["out"], POINTER(c_int), "piItem")),
            COMMETHOD([], HRESULT, "GetSelection", (["in"], BOOL, "fNoneImpliesFolder"), (["in"], POINTER(c_void_p), "ppsia")),
            COMMETHOD([], HRESULT, "GetSelectionState", (["in"], c_void_p, "pidl"), (["out"], POINTER(DWORD), "pdwFlags")),
            COMMETHOD([], HRESULT, "InvokeVerbOnSelection", (["in"], ctypes.c_char_p, "pszVerb")),
            COMMETHOD([], HRESULT, "SetViewModeAndIconSize", (["in"], c_int, "uViewMode"), (["in"], c_int, "iImageSize")),
            COMMETHOD([], HRESULT, "GetViewModeAndIconSize", (["out"], POINTER(c_int), "puViewMode"),
                      (["out"], POINTER(c_int), "piImageSize")),
            COMMETHOD([], HRESULT, "SetGroupSubsetCount", (["in"], c_uint, "cVisibleRows")),
            COMMETHOD([], HRESULT, "GetGroupSubsetCount", (["out"], POINTER(c_uint), "pcVisibleRows")),
            COMMETHOD([], HRESULT, "SetRedraw", (["in"], BOOL, "fRedrawOn")),
            COMMETHOD([], HRESULT, "IsMoveInSameFolder"),
            COMMETHOD([], HRESULT, "DoRename"),
        ]

    class IShellItem(IUnknown):  # ShObjIdl_core.h
        _iid_ = GUID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
        _methods_ = [
            COMMETHOD([], HRESULT, "BindToHandler", (["in"], c_void_p, "pbc"), (["in"], POINTER(GUID), "bhid"),
                      (["in"], POINTER(GUID), "riid"), (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetParent", (["out"], POINTER(c_void_p), "ppsi")),
            COMMETHOD([], HRESULT, "GetDisplayName", (["in"], c_int, "sigdnName"), (["out"], POINTER(c_void_p), "ppszName")),
            COMMETHOD([], HRESULT, "GetAttributes", (["in"], DWORD, "sfgaoMask"), (["out"], POINTER(DWORD), "psfgaoAttribs")),
            COMMETHOD([], HRESULT, "Compare", (["in"], c_void_p, "psi"), (["in"], DWORD, "hint"),
                      (["out"], POINTER(c_int), "piOrder")),
        ]

    class IShellItem2(IShellItem):  # ShObjIdl_core.h
        _iid_ = GUID("{7E9FB0D3-919F-4307-AB2E-9B1860310C93}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetPropertyStore", (["in"], c_int, "flags"), (["in"], POINTER(GUID), "riid"),
                      (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetPropertyStoreWithCreateObject", (["in"], c_int, "flags"),
                      (["in"], c_void_p, "punkCreateObject"), (["in"], POINTER(GUID), "riid"),
                      (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetPropertyStoreForKeys", (["in"], c_void_p, "rgKeys"), (["in"], c_uint, "cKeys"),
                      (["in"], c_int, "flags"), (["in"], POINTER(GUID), "riid"), (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "GetPropertyDescriptionList", (["in"], POINTER(PROPERTYKEY), "keyType"),
                      (["in"], POINTER(GUID), "riid"), (["in"], POINTER(c_void_p), "ppv")),
            COMMETHOD([], HRESULT, "Update", (["in"], c_void_p, "pbc")),
            COMMETHOD([], HRESULT, "GetProperty", (["in"], POINTER(PROPERTYKEY), "key"), (["in"], c_void_p, "ppropvar")),
            COMMETHOD([], HRESULT, "GetCLSID", (["in"], POINTER(PROPERTYKEY), "key"), (["out"], POINTER(GUID), "pclsid")),
            COMMETHOD([], HRESULT, "GetFileTime", (["in"], POINTER(PROPERTYKEY), "key"),
                      (["out"], POINTER(FILETIME), "pft")),
            COMMETHOD([], HRESULT, "GetInt32", (["in"], POINTER(PROPERTYKEY), "key"), (["out"], POINTER(c_int), "pi")),
            COMMETHOD([], HRESULT, "GetString", (["in"], POINTER(PROPERTYKEY), "key"),
                      (["out"], POINTER(c_void_p), "ppsz")),
            COMMETHOD([], HRESULT, "GetUInt32", (["in"], POINTER(PROPERTYKEY), "key"),
                      (["out"], POINTER(ctypes.c_ulong), "pui")),
            COMMETHOD([], HRESULT, "GetUInt64", (["in"], POINTER(PROPERTYKEY), "key"),
                      (["out"], POINTER(ctypes.c_ulonglong), "pull")),
            COMMETHOD([], HRESULT, "GetBool", (["in"], POINTER(PROPERTYKEY), "key"), (["out"], POINTER(BOOL), "pf")),
        ]

    _types = {
        "IShellItem": IShellItem, "IShellItem2": IShellItem2, "PROPERTYKEY": PROPERTYKEY, "SORTCOLUMN": SORTCOLUMN, "IServiceProvider": IServiceProvider,
        "IShellWindows": IShellWindows, "IOleWindow": IOleWindow, "IShellView": IShellView,
        "IShellBrowser": IShellBrowser, "IFolderView": IFolderView, "IFolderView2": IFolderView2,
    }
    return _types


def vtable_slot(iface: Any, method: str) -> int:
    """The 0-based vtable slot ``comtypes`` gives ``method`` of ``iface`` (bases first)."""
    names: list[str] = []
    for cls in reversed(iface.__mro__):
        own = cls.__dict__.get("_methods_")
        if own:
            names.extend(m.name for m in own)
    return names.index(method)


# --------------------------------------------------------------------------- running on an STA thread


def _on_sta_thread(job: Callable[[], Any], timeout_s: float) -> Any:
    """Run ``job`` on a new thread in a single-threaded apartment; give up after ``timeout_s``."""
    if sys.platform != "win32":
        raise DesktopViewError(NEEDS_WINDOWS)
    import comtypes  # imported here first, so the new thread's own CoInitializeEx decides its apartment

    box: dict[str, Any] = {}

    def work() -> None:
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
        except OSError as exc:
            log.warning("desktop view: COM did not start (%s)", type(exc).__name__)
            box["error"] = DesktopViewError(UNREACHABLE)
            return
        try:
            box["result"] = job()
        except DesktopViewError as exc:
            box["error"] = DesktopViewError(exc.message)  # fresh: no traceback holding COM objects
        except comtypes.COMError as exc:
            code = (exc.hresult or 0) & 0xFFFFFFFF
            log.warning("desktop view: COM error 0x%08X", code)
            box["error"] = DesktopViewError(fmt("Windows Explorer reported an error ({code}).", code=f"0x{code:08X}"))
        except Exception as exc:  # noqa: BLE001 - handed to the caller as a plain error
            log.warning("desktop view failed: %s", type(exc).__name__)
            box["error"] = DesktopViewError(UNREACHABLE)
        finally:
            comtypes.CoUninitialize()

    thread = threading.Thread(target=work, name="voxling-desktop-view", daemon=True)
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        log.warning("desktop view: no answer within %.0f s", timeout_s)
        raise DesktopViewError(NO_ANSWER)
    if "error" in box:
        raise box.pop("error")
    return box.get("result")


def explorer_folders(timeout_s: float = 3.0) -> list[Path]:
    """The folders open in File Explorer windows right now (real folders on disk only), so a file
    the user can see in one ("the presentation in this folder") can be found by its name.
    Empty when Explorer does not answer in time. Reads only; changes nothing."""
    if sys.platform != "win32":
        return []

    def job() -> list[str]:
        found: list[str] = []
        for window in _explorer_windows():
            try:
                path = str(window.Document.Folder.Self.Path or "")
            except Exception:  # noqa: BLE001 - an Internet Explorer window, a closing window
                continue
            if path and path not in found:
                found.append(path)
        return found

    try:
        paths = _on_sta_thread(job, timeout_s) or []
    except DesktopViewError:
        return []
    out: list[Path] = []
    for raw in paths:
        try:
            folder = Path(raw)
            if folder.is_dir():
                out.append(folder)
        except (OSError, ValueError):
            continue
    return out


def _explorer_windows() -> Iterable[Any]:
    import comtypes.client

    shell = comtypes.client.CreateObject("Shell.Application", dynamic=True)
    windows = shell.Windows()
    for i in range(int(windows.Count)):
        try:
            window = windows.Item(i)
        except comtypes.COMError:
            continue  # the window can close while we enumerate
        if window is not None:
            yield window


def _shell_browser(window: Any) -> Any:
    from comtypes import GUID

    t = interfaces()
    provider = window.QueryInterface(t["IServiceProvider"])
    unknown = provider.QueryService(ctypes.byref(GUID(SID_STOP_LEVEL_BROWSER)),
                                    ctypes.byref(t["IShellBrowser"]._iid_))
    if not unknown:
        raise DesktopViewError(UNREACHABLE)
    return unknown.QueryInterface(t["IShellBrowser"])


def _active_explorer_location() -> tuple[int, int]:
    from .shell import WindowsShell, _api

    window = WindowsShell(warm_index=False).foreground()
    if window is None or window.app != "explorer":
        return 0, 0
    # On tabbed Explorer, the active tab is first in child-window Z order.
    tab = _api().user32.FindWindowExW(window.hwnd, None, "ShellTabWindowClass", None)
    return window.hwnd, int(tab or 0)


def _explorer_folder_at(windows: Iterable[Any], hwnd: int, tab: int) -> Path | None:
    paths: set[Path] = set()
    for window in windows:
        try:
            if int(window.HWND or 0) != hwnd:
                continue
            if tab and _shell_browser(window).GetWindow() != tab:
                continue
            folder = Path(str(window.Document.Folder.Self.Path or ""))
            if not folder.is_absolute() or not folder.is_dir():
                return None  # a virtual location such as Home, This PC or Search Results
            if tab:
                return folder
            paths.add(folder)
        except Exception:  # noqa: BLE001 - transient or non-Explorer shell window
            continue
    return paths.pop() if len(paths) == 1 else None


def active_explorer_folder(timeout_s: float = 3.0) -> Path | None:
    """Return the filesystem path of the foreground Explorer window's active tab."""
    if sys.platform != "win32":
        return None

    def job() -> Path | None:
        hwnd, tab = _active_explorer_location()
        if not hwnd:
            return None
        folder = _explorer_folder_at(_explorer_windows(), hwnd, tab)
        return folder if _active_explorer_location() == (hwnd, tab) else None

    try:
        return _on_sta_thread(job, timeout_s)
    except DesktopViewError:
        return None


def _folder_view() -> tuple[Any, Any]:
    """(IFolderView2, IShellView) of the desktop. Call on an STA thread."""
    import comtypes
    from comtypes import GUID
    from comtypes.automation import VARIANT

    t = interfaces()
    try:
        windows = comtypes.CoCreateInstance(GUID(CLSID_SHELL_WINDOWS), t["IShellWindows"], comtypes.CLSCTX_ALL)
    except comtypes.COMError:
        raise DesktopViewError(UNREACHABLE) from None
    loc, root = VARIANT(CSIDL_DESKTOP), VARIANT()
    hwnd, disp = windows.FindWindowSW(ctypes.byref(loc), ctypes.byref(root), SWC_DESKTOP, SWFO_NEEDDISPATCH)
    if not disp:
        raise DesktopViewError(UNREACHABLE)
    browser = _shell_browser(disp)
    view = browser.QueryActiveShellView()
    if not view:
        raise DesktopViewError(UNREACHABLE)
    return view.QueryInterface(t["IFolderView2"]), view


def _window_class(hwnd: Any) -> str:
    buf = ctypes.create_unicode_buffer(64)
    ctypes.windll.user32.GetClassNameW(ctypes.c_void_p(hwnd), buf, 64)
    return buf.value


def _sort_name(fmtid: str, pid: int) -> str:
    if fmtid.upper() == FMTID_STORAGE:
        for name, value in SORT_BY.items():
            if pid == value:
                return name
    return f"{fmtid} {pid}"


@dataclass
class Icon:
    """One desktop icon, in memory only: ``handle`` is what the view takes to find it (a PIDL),
    ``ident`` tells icons apart, ``folder`` is None for items that are not files or folders
    (This PC, the Recycle Bin), ``key`` is its value for the sort column (None when it has none)."""

    handle: Any
    ident: Any
    folder: bool | None
    key: Any


class ComDesktop:
    """The desktop view through ``IFolderView2``. Use on the STA thread that opened it; ``close`` frees
    the item IDs it read."""

    def __init__(self, fv: Any, view: Any):
        self.fv, self.view = fv, view
        self._pidls: list[int] = []
        self._ole32 = ctypes.WinDLL("ole32")
        self._ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self._ole32.CoTaskMemFree.restype = None
        self._shell32 = ctypes.WinDLL("shell32")
        self._shell32.ILGetSize.argtypes = [ctypes.c_void_p]
        self._shell32.ILGetSize.restype = ctypes.c_uint
        self._shell32.SHCreateItemFromIDList.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        self._shell32.SHCreateItemFromIDList.restype = ctypes.c_long

    def flags(self) -> int:
        return int(self.fv.GetCurrentFolderFlags())

    def set_flags(self, mask: int, value: int) -> None:
        self.fv.SetCurrentFolderFlags(mask, value)

    def item_count(self) -> int:
        return int(self.fv.ItemCount(SVGIO_ALLVIEW))

    def sort_columns(self) -> list[dict[str, Any]]:
        count = int(self.fv.GetSortColumnCount())
        if count <= 0:
            return []
        columns = (interfaces()["SORTCOLUMN"] * count)()
        self.fv.GetSortColumns(columns, count)
        return [{"by": _sort_name(str(c.propkey.fmtid), c.propkey.pid), "descending": c.direction == SORT_DESCENDING}
                for c in columns]

    def set_sort(self, by: str, descending: bool) -> None:
        from comtypes import GUID

        t = interfaces()
        column = t["SORTCOLUMN"](t["PROPERTYKEY"](GUID(FMTID_STORAGE), SORT_BY[by]),
                                 SORT_DESCENDING if descending else SORT_ASCENDING)
        self.fv.SetSortColumns(ctypes.byref(column), 1)

    def spacing(self) -> tuple[int, int]:
        from ctypes.wintypes import POINT

        pt = POINT()
        self.fv.GetSpacing(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def view_class(self) -> str:
        return _window_class(self.view.GetWindow())

    def icons(self, by: str) -> list[Icon]:
        out: list[Icon] = []
        for i in range(self.item_count()):
            pidl = self.fv.Item(i)
            if not pidl:
                continue
            self._pidls.append(pidl)
            ident = ctypes.string_at(pidl, self._shell32.ILGetSize(pidl))
            folder, key = self._facts(pidl, by)
            out.append(Icon(pidl, ident, folder, key))
        return out

    def _facts(self, pidl: int, by: str) -> tuple[bool | None, Any]:
        """(is a folder, value for ``by``), read in this process from the item ID; never logged."""
        import comtypes
        from comtypes import GUID

        t = interfaces()
        item = ctypes.POINTER(t["IShellItem2"])()
        if self._shell32.SHCreateItemFromIDList(pidl, ctypes.byref(t["IShellItem2"]._iid_), ctypes.byref(item)) < 0 \
                or not item:
            return None, None
        storage = GUID(FMTID_STORAGE)
        try:
            attrs = int(item.GetUInt32(ctypes.byref(t["PROPERTYKEY"](storage, PID_FILE_ATTRIBUTES))))
        except comtypes.COMError:
            return None, None  # not a file or folder (This PC, the Recycle Bin, ...)
        key = ctypes.byref(t["PROPERTYKEY"](storage, SORT_BY[by]))
        try:
            if by in ("name", "type"):
                raw = item.GetString(key)
                if not raw:
                    return bool(attrs & FILE_ATTRIBUTE_DIRECTORY), None
                try:
                    value: Any = ctypes.wstring_at(raw)
                finally:
                    self._ole32.CoTaskMemFree(raw)
            elif by == "date_modified":
                ft = item.GetFileTime(key)
                value = ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) // 10_000_000  # whole seconds
            else:
                value = int(item.GetUInt64(key))
        except comtypes.COMError:
            value = None  # e.g. a folder has no size
        return bool(attrs & FILE_ATTRIBUTE_DIRECTORY), value

    def position(self, icon: Icon) -> tuple[int, int] | None:
        import comtypes

        try:
            pt = self.fv.GetItemPosition(icon.handle)
        except comtypes.COMError:
            return None  # the item went away meanwhile
        return int(pt.x), int(pt.y)

    def place(self, pairs: list[tuple[Icon, tuple[int, int]]]) -> None:
        """Put icons at view positions (``GetItemPosition``'s coordinates), selecting nothing."""
        from ctypes.wintypes import POINT

        n = len(pairs)
        if not n:
            return
        pidls = (ctypes.c_void_p * n)(*[icon.handle for icon, _pt in pairs])
        points = (POINT * n)(*[POINT(int(x), int(y)) for _icon, (x, y) in pairs])
        self.fv.SelectAndPositionItems(n, ctypes.cast(pidls, ctypes.c_void_p), ctypes.cast(points, ctypes.c_void_p),
                                       SVSI_POSITIONITEM)

    def close(self) -> None:
        for pidl in self._pidls:
            self._ole32.CoTaskMemFree(pidl)
        self._pidls.clear()


def _open_desktop() -> Any:
    """The desktop view (tests replace this with a fake). Call on an STA thread."""
    fv, view = _folder_view()
    return ComDesktop(fv, view)


# --------------------------------------------------------------------------- order and layout


def _compare(a: Any, b: Any) -> int:
    if isinstance(a, str) and isinstance(b, str):
        if sys.platform == "win32":  # Explorer's own name order ("file2" before "file10")
            cmp = ctypes.windll.shlwapi.StrCmpLogicalW
            cmp.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            cmp.restype = ctypes.c_int
            return int(cmp(a, b))
        a, b = a.casefold(), b.casefold()
    return (a > b) - (a < b)


def visual_order(icons: list[Icon], positions: dict[Any, tuple[int, int]], spacing: tuple[int, int]) -> list[Icon]:
    """The icons as the eye reads the desktop: columns top to bottom, columns left to right. In a
    right-to-left layout the view's coordinates are mirrored, so the first column is on the right."""
    step = max(int(spacing[0] or 0), 1)
    placed = [i for i in icons if i.ident in positions]
    return sorted(placed, key=lambda i: (round(positions[i.ident][0] / step), positions[i.ident][1]))


def in_order(seq: list[Icon], descending: bool) -> tuple[bool, int]:
    """(in order, how many icons were compared). Folders and files are checked separately (Explorer
    keeps folders together); icons without a value (This PC, a folder's size) and ties are skipped."""
    groups: dict[bool, list[Any]] = {True: [], False: []}
    for icon in seq:
        if icon.folder is not None and icon.key is not None:
            groups[icon.folder].append(icon.key)
    ok = True
    for keys in groups.values():
        for a, b in zip(keys, keys[1:]):
            c = _compare(a, b)
            if (c > 0 and not descending) or (c < 0 and descending):
                ok = False
    return ok, len(groups[True]) + len(groups[False])


def _positions(desk: Any, icons: list[Icon]) -> dict[Any, tuple[int, int]]:
    out = {}
    for icon in icons:
        pt = desk.position(icon)
        if pt is not None:
            out[icon.ident] = pt
    return out


def _check(desk: Any, icons: list[Icon], descending: bool, spacing: tuple[int, int]) -> tuple[bool, dict]:
    positions = _positions(desk, icons)
    return in_order(visual_order(icons, positions, spacing), descending)[0], positions


def _settle(desk: Any, icons: list[Icon], descending: bool, spacing: tuple[int, int],
            wait_s: float) -> tuple[bool, dict]:
    """Check the order until it is right or ``wait_s`` has passed (Explorer lays icons out a moment later)."""
    deadline = _clock() + wait_s
    while True:
        ok, positions = _check(desk, icons, descending, spacing)
        if ok or _clock() >= deadline:
            return ok, positions
        _sleep(POLL_S)


def _read_state(desk: Any) -> dict[str, Any]:
    flags = desk.flags()
    return {
        "items": desk.item_count(),
        "sort": desk.sort_columns(),
        "auto_arrange": bool(flags & FWF_AUTOARRANGE),
        "align_to_grid": bool(flags & FWF_SNAPTOGRID),
        "icons_shown": not flags & FWF_NOICONS,
        "view_class": desk.view_class(),
    }


def _with_desktop(job: Callable[[Any], Any], timeout_s: float) -> Any:
    def run() -> Any:
        desk = _open_desktop()
        try:
            return job(desk)
        finally:
            desk.close()

    return _on_sta_thread(run, timeout_s)


# --------------------------------------------------------------------------- public


def desktop_state(timeout_s: float = TIMEOUT_S) -> dict[str, Any]:
    """Read-only: ``items`` (icons on the desktop), ``sort`` (``[{"by", "descending"}]``; ``by`` is
    name / date_modified / size / type, or the property key for another column), ``auto_arrange``,
    ``align_to_grid``, ``icons_shown`` and ``view_class`` (the view window's class)."""
    return _with_desktop(_read_state, timeout_s)


def desktop_layout(by: str = "name", timeout_s: float = TIMEOUT_S) -> dict[str, Any]:
    """Read-only, counts only: ``items``, ``positions`` (icons whose place was read), ``columns``,
    ``compared`` (icons with a value for ``by``), and whether the icons are laid out in ``by`` order
    (``in_order``) or in reverse (``in_reverse_order``)."""
    if by not in SORT_BY:
        raise ValueError(f"unknown sort column {by!r}")

    def job(desk: Any) -> dict[str, Any]:
        icons = desk.icons(by)
        spacing = desk.spacing()
        positions = _positions(desk, icons)
        seq = visual_order(icons, positions, spacing)
        up, compared = in_order(seq, False)
        down, _ = in_order(seq, True)
        step = max(spacing[0], 1)
        return {"items": len(icons), "positions": len(positions), "compared": compared,
                "columns": len({round(x / step) for x, _ in positions.values()}),
                "in_order": up, "in_reverse_order": down}

    return _with_desktop(job, timeout_s)


def sort_desktop(by: str = "name", descending: bool = False, timeout_s: float = SORT_TIMEOUT_S) -> dict[str, Any]:
    """Sort the desktop icons by ``by`` (name, date_modified, size or type), like the desktop's
    "Sort by" menu, and check where the icons really are afterwards.

    ``SetSortColumns`` records the order; when auto-arrange is off it may leave the icons where they
    are. If the icons are not in order then, auto-arrange is turned on for a moment (which lays them
    out in the sort order) and set back to what the user had; align-to-grid is never touched.

    Returns the state afterwards plus ``by``, ``descending``, ``sort_before``, ``arranged`` (the icons'
    places confirm the order), ``already_in_order``, ``moved`` (icons whose place changed),
    ``compared`` and ``method`` ("sort", "auto_arrange" or None)."""
    if by not in SORT_BY:
        raise ValueError(f"unknown sort column {by!r}")

    def job(desk: Any) -> dict[str, Any]:
        before = _read_state(desk)
        if not before["icons_shown"]:
            raise DesktopViewError(ICONS_HIDDEN)
        icons = desk.icons(by)
        spacing = desk.spacing()
        already, start = _check(desk, icons, descending, spacing)
        desk.set_sort(by, descending)
        ok, now = _settle(desk, icons, descending, spacing, SETTLE_S)
        method = "sort" if ok else None
        if not ok:
            was_on = before["auto_arrange"]
            try:
                if was_on:  # off and on again makes Explorer lay them out afresh
                    desk.set_flags(FWF_AUTOARRANGE, 0)
                desk.set_flags(FWF_AUTOARRANGE, FWF_AUTOARRANGE)
                ok, now = _settle(desk, icons, descending, spacing, SETTLE_S)
            finally:
                if not was_on:
                    desk.set_flags(FWF_AUTOARRANGE, 0)  # the user's setting, as it was
            if ok and not was_on:
                _sleep(POLL_S)
                ok, now = _check(desk, icons, descending, spacing)  # still in place with auto-arrange off
            method = "auto_arrange" if ok else None
        after = _read_state(desk)
        moved = sum(1 for ident, pt in now.items() if ident in start and start[ident] != pt)
        after.update(by=by, descending=bool(descending), sort_before=before["sort"], arranged=ok,
                     already_in_order=already, moved=moved, method=method,
                     compared=in_order(visual_order(icons, now, spacing), descending)[1],
                     # where each icon was, for "Undo that" (in memory only: an icon's ID holds its name)
                     positions_before=[[bytes(ident).hex(), int(x), int(y)] for ident, (x, y) in start.items()
                                       if isinstance(ident, (bytes, bytearray))])
        log.info("desktop sort: %d icons, %d moved, arranged=%s by %s", after["items"], moved, ok, method or "-")
        return after

    return _with_desktop(job, timeout_s)


def restore_desktop(positions: list[Any], sort: list[Any], timeout_s: float = SORT_TIMEOUT_S) -> dict[str, Any]:
    """Undo a sort: the sort column as it was, then each icon back at its old place (``positions``:
    ``[[ident hex, x, y], ...]`` as ``sort_desktop`` returned them in ``positions_before``).

    With auto-arrange on, Explorer places the icons by the sort itself, so only the sort comes back.
    Returns ``placed`` (icons put back), ``total`` and ``in_place`` (their places read back)."""
    want: dict[bytes, tuple[int, int]] = {}
    for item in positions:
        try:
            want[bytes.fromhex(str(item[0]))] = (int(item[1]), int(item[2]))
        except (ValueError, TypeError, IndexError):
            continue

    def job(desk: Any) -> dict[str, Any]:
        state = _read_state(desk)
        if not state["icons_shown"]:
            raise DesktopViewError(ICONS_HIDDEN)
        old = next((c for c in sort if isinstance(c, dict) and c.get("by") in SORT_BY), None)
        if old is not None:
            desk.set_sort(str(old["by"]), bool(old.get("descending")))
        icons = [i for i in desk.icons("name") if i.ident in want]
        if state["auto_arrange"]:
            return {"placed": 0, "total": 0 if old is not None else len(want), "in_place": old is not None,
                    "auto_arrange": True}
        desk.place([(i, want[i.ident]) for i in icons])
        deadline = _clock() + SETTLE_S
        while True:
            now = _positions(desk, icons)
            back = sum(1 for i in icons if now.get(i.ident) == want[i.ident])
            if back == len(icons) or _clock() >= deadline:
                break
            _sleep(POLL_S)
        log.info("desktop undo: %d of %d icons back in place", back, len(want))
        return {"placed": back, "total": len(want), "in_place": back == len(icons) and len(icons) > 0}

    return _with_desktop(job, timeout_s)
