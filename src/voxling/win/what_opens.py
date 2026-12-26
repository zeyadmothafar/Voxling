"""What a double-click or Enter in File Explorer would open: a program, or a folder or document.

Explorer hides the extensions of known file types by default, so a row named "invoice" (or "invoice.pdf") may be a
program. The gate (``core.safety.opening``) must not trust the name: this looks at the folder the window shows and at
the files of that name in it. Everything here only reads, and "cannot tell" is ``None``: the gate then asks.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
from pathlib import Path
from typing import Any, Iterable

from ..core.safety import PLAIN, RUNS, runs_when_opened

log = logging.getLogger("voxling.win.what_opens")

LOOK_S = 1.5  # Explorer answers in a few ms; one that hangs makes the question come up instead
MAX_ENTRIES = 20_000
MAX_ITEMS = 500
_IMPLIED = (".exe", ".com", ".bat", ".cmd")  # what Windows adds to a typed name that has no extension


def kind_of_path(path: str) -> str | None:
    """Of a full path: a folder or a file that opens in its app, a program or script, or None when there is nothing."""
    try:
        if os.path.isdir(path):
            return PLAIN
        if os.path.isfile(path):
            return RUNS if runs_when_opened(path) else PLAIN
        if any(os.path.isfile(path + ext) for ext in _IMPLIED):
            return RUNS
    except (OSError, ValueError):
        pass
    return None


def kind_in_folders(folders: Iterable[Path | str], shown: str) -> str | None:
    """Of the item a window shows as ``shown``: every file whose name is that, with its extension or without it."""
    want = shown.strip().casefold()
    if not want:
        return None
    found: str | None = None
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                for i, entry in enumerate(entries):
                    if i >= MAX_ENTRIES:
                        return None
                    name = entry.name.casefold()
                    if name != want and os.path.splitext(name)[0] != want:
                        continue
                    if not entry.is_dir() and runs_when_opened(entry.name):
                        return RUNS
                    found = PLAIN
        except (OSError, ValueError):
            return None
    return found


def kind_of_line(line: str, folders: Iterable[Path | str] = ()) -> str | None:
    """Of a path or a name typed into an address bar, the Run dialog or Start."""
    text = os.path.expandvars(line.strip().strip('"').strip())
    if text.startswith(("\\\\", "//")):
        return None  # another computer: looking there sends the user's sign-in, so the gate asks by the name alone
    if os.path.isabs(text):
        return kind_of_path(text)
    for folder in folders:
        kind = kind_of_path(os.path.join(str(folder), text)) if text else None
        if kind is not None:
            return kind
    return None


def kind_among(items: Iterable[tuple[str, str, bool]], shown: str) -> str | None:
    """The same among a shell folder's (name shown, path, is a folder), for places that are no folder on the disk."""
    want = shown.strip().casefold()
    found: str | None = None
    for name, path, folder in items:
        if name.strip().casefold() != want or not want:
            continue
        if not folder and runs_when_opened(path):
            return RUNS
        found = PLAIN
    return found


def _is_desktop(hwnd: int) -> bool:
    from .shell import _api

    buf = ctypes.create_unicode_buffer(64)
    _api().user32.GetClassNameW(hwnd, buf, 64)
    return buf.value in ("Progman", "WorkerW")


def _shell_items(folder: Any) -> list[tuple[str, str, bool]]:
    items = folder.Items()
    found = []
    for i in range(min(int(items.Count), MAX_ITEMS)):
        item = items.Item(i)
        found.append((str(item.Name or ""), str(item.Path or ""), bool(item.IsFolder)))
    return found


def _look(hwnd: int, how: str) -> tuple[list[Path], list[tuple[str, str, bool]], list[str]]:
    """(the folder the window shows, or else the items of its place, the paths of what is selected). On an STA thread."""
    import comtypes.client

    from . import desktop_view as dv
    from .shell import _api

    if _is_desktop(hwnd):
        desktop = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace(0)
        return [], _shell_items(desktop) if how != "selected" else [], []
    tab = int(_api().user32.FindWindowExW(hwnd, None, "ShellTabWindowClass", None) or 0)
    for window in dv._explorer_windows():
        if int(window.HWND or 0) != hwnd or (tab and dv._shell_browser(window).GetWindow() != tab):
            continue
        view = window.Document
        if how == "selected":
            chosen = view.SelectedItems()
            return [], [], [str(chosen.Item(i).Path or "") for i in range(min(int(chosen.Count), MAX_ITEMS))]
        folder = Path(str(view.Folder.Self.Path or ""))
        if folder.is_absolute() and folder.is_dir():
            return [folder], [], []
        return [], _shell_items(view.Folder) if how == "row" else [], []
    return [], [], []


def what_opens(window: Any, how: str, texts: tuple[str, ...]) -> str | None:
    """``core.safety.RUNS``, ``PLAIN`` or None (cannot tell) for an ``Opening`` of the gate in ``window``."""
    if sys.platform != "win32" or how not in ("row", "selected", "line"):
        return None
    app = str(getattr(window, "app", "") or "").casefold().removesuffix(".exe")
    hwnd = int(getattr(window, "hwnd", 0) or 0)
    try:
        folders: list[Path] = []
        items: list[tuple[str, str, bool]] = []
        selected: list[str] = []
        if app == "explorer" and hwnd and not (how == "line" and all(os.path.isabs(t.strip('"')) for t in texts)):
            from .desktop_view import DesktopViewError, _on_sta_thread

            try:
                folders, items, selected = _on_sta_thread(lambda: _look(hwnd, how), LOOK_S)
            except DesktopViewError:
                pass
        if how == "line":
            kinds = {kind_of_line(t, folders) for t in texts}
        elif how == "row":
            name = texts[0] if texts else ""
            kinds = {kind_in_folders(folders, name) if folders else kind_among(items, name)}
        else:
            kinds = {PLAIN if p.startswith("::") else kind_of_path(p) for p in selected}
        return RUNS if RUNS in kinds else PLAIN if kinds == {PLAIN} else None
    except Exception:  # noqa: BLE001 - "cannot tell": the gate asks
        log.debug("looking up what a step opens failed", exc_info=True)
        return None


__all__ = ["kind_among", "kind_in_folders", "kind_of_line", "kind_of_path", "what_opens"]
