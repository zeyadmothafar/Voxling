"""A tiny window for the UI Automation tests.

Run as a subprocess::

    python tests/fixture_app.py --state <json path> --x <px> --y <px> [--win32]

It is shown without taking focus, rewrites its state to the JSON file on every
change (so tests can check effects without trusting UI Automation), exits when
``<json path>.quit`` appears, and exits on its own after ``--lifetime``
seconds whatever happens.

The default window is Qt (a native UI Automation provider). ``--win32`` builds
the same form from classic Win32 controls instead, which reach UI Automation
through the MSAA bridge like most older Windows apps; its "Open dialog" button
runs a modal loop inside the click handler. Neither window can come to the
foreground by itself.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

TITLE = "Voxling Fixture"
WIN32_TITLE = "Voxling Fixture Win32"
GHOST_OPACITY = 0.02  # still a real, on-screen window to UI Automation
DIALOG_TITLE = "Voxling Fixture Dialog"
SECRET = "S3cr3t-Voxling-Fixture-Pw!"
COLOURS = ("Red", "Green", "Blue")
ITEMS = ("Alpha", "Beta", "Gamma")
# The Win32 list holds more than fits, so it scrolls.
WIN32_ITEMS = ITEMS + ("Delta", "Epsilon", "Zeta", "Eta", "Theta", "Iota", "Kappa", "Lambda", "Mu")


class Fixture(QWidget):
    def __init__(self, state_path: str, freeze_s: float, ghost: bool = False) -> None:
        super().__init__()
        self.state_path = state_path
        self.freeze_s = freeze_s
        self.ghost = ghost
        if ghost:
            self.setWindowFlag(Qt.WindowType.Tool, True)  # no taskbar button
            self.setWindowOpacity(GHOST_OPACITY)
        self.search_clicks = 0
        self.disabled_clicks = 0
        self.dialogs_opened = 0
        self.dialogs_closed = 0
        self.dialog_open = False
        self.freezes = 0
        self.setWindowTitle(TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setAccessibleName("Name")
        form.addRow(QLabel("Name"), self.name)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setAccessibleName("Password")
        self.password.setText(SECRET)
        form.addRow(QLabel("Password"), self.password)
        # No accessible name: the label beside it has to be found by position.
        self.city = QLineEdit()
        city_row = QHBoxLayout()
        city_row.addWidget(QLabel("City:"))
        city_row.addWidget(self.city)
        self.colour = QComboBox()
        self.colour.addItems(COLOURS)
        self.colour.setAccessibleName("Colour")
        form.addRow(QLabel("Colour"), self.colour)

        self.search = QPushButton("Search")
        self.result = QLabel("No results yet")
        self.result.setFixedHeight(22)
        self.remember = QCheckBox("Remember me")
        # Ticking this opens the modal dialog from inside the toggle handler.
        self.ask = QCheckBox("Ask first")
        self.items = QListWidget()
        self.items.setAccessibleName("Items")
        self.items.addItems(ITEMS)
        self.items.setFixedHeight(72)
        self.unavailable = QPushButton("Unavailable")
        self.unavailable.setEnabled(False)
        self.open_dialog = QPushButton("Open dialog")
        self.freeze = QPushButton("Freeze")

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(city_row)
        for widget in (self.search, self.result, self.remember, self.ask, self.items, self.unavailable,
                       self.open_dialog, self.freeze):
            layout.addWidget(widget)

        self.search.clicked.connect(self.on_search)
        self.unavailable.clicked.connect(self.on_unavailable)
        self.open_dialog.clicked.connect(self.on_open_dialog)
        self.freeze.clicked.connect(self.on_freeze)
        self.ask.toggled.connect(self.on_ask)
        self.name.textChanged.connect(self.write_state)
        self.password.textChanged.connect(self.write_state)
        self.city.textChanged.connect(self.write_state)
        self.remember.stateChanged.connect(self.write_state)
        self.colour.currentIndexChanged.connect(self.write_state)
        self.items.currentRowChanged.connect(self.write_state)
        self.items.itemSelectionChanged.connect(self.write_state)

    # -- handlers

    def on_search(self) -> None:
        self.search_clicks += 1
        self.result.setText("Results for %s" % self.name.text())
        self.write_state()

    def on_unavailable(self) -> None:
        self.disabled_clicks += 1
        self.write_state()

    def on_open_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(DIALOG_TITLE)
        dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if self.ghost:
            dialog.setWindowOpacity(GHOST_OPACITY)
        box = QVBoxLayout(dialog)
        box.addWidget(QLabel("A modal dialog is open"))
        close = QPushButton("Close dialog")
        close.clicked.connect(dialog.accept)
        box.addWidget(close)
        self.dialogs_opened += 1
        self.dialog_open = True
        self.write_state()
        dialog.exec()  # blocks: this is what keeps InvokePattern.Invoke from returning
        self.dialog_open = False
        self.dialogs_closed += 1
        self.write_state()

    def on_ask(self, checked: bool) -> None:
        self.write_state()
        if checked:
            self.on_open_dialog()

    def on_freeze(self) -> None:
        """Stop answering messages for a while, like an app that is not responding."""
        self.freezes += 1
        self.write_state()
        time.sleep(self.freeze_s)

    # -- state

    def write_state(self, *_args: object) -> None:
        selected = self.items.selectedItems()
        state = {
            "ready": True,
            "pid": os.getpid(),
            "hwnd": int(self.winId()),
            "name": self.name.text(),
            "password": self.password.text(),
            "city": self.city.text(),
            "result": self.result.text(),
            "search_clicks": self.search_clicks,
            "remember": self.remember.isChecked(),
            "ask": self.ask.isChecked(),
            "colour": self.colour.currentText(),
            "selected": selected[0].text() if selected else None,
            "disabled_clicks": self.disabled_clicks,
            "dialog_open": self.dialog_open,
            "dialogs_opened": self.dialogs_opened,
            "dialogs_closed": self.dialogs_closed,
            "freezes": self.freezes,
        }
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # the test is reading it right now; the next change writes again


GRID_TITLE = "Voxling Fixture Grid"
GRID_ROWS, GRID_COLUMNS = 1000, 6


class GridFixture(QWidget):
    """A spreadsheet-like window: a toolbar and a name box above a big table, sheet buttons below it."""

    def __init__(self, state_path: str, ghost: bool = False) -> None:
        super().__init__()
        from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

        self.state_path = state_path
        if ghost:
            self.setWindowFlag(Qt.WindowType.Tool, True)
            self.setWindowOpacity(GHOST_OPACITY)
        self.setWindowTitle(GRID_TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        tools = QHBoxLayout()
        for label in ("Bold", "Italic"):
            tools.addWidget(QPushButton(label))
        self.name_box = QLineEdit("C6")
        self.name_box.setAccessibleName("Name Box")
        tools.addWidget(self.name_box)
        self.table = QTableWidget(GRID_ROWS, GRID_COLUMNS)
        self.table.setAccessibleName("Sheet")
        for r in range(12):
            for c in range(GRID_COLUMNS):
                self.table.setItem(r, c, QTableWidgetItem("r%dc%d" % (r, c)))
        self.table.setCurrentCell(5, 2)
        sheets = QHBoxLayout()
        for label in ("Sheet1", "Sheet2"):
            sheets.addWidget(QPushButton(label))
        layout = QVBoxLayout(self)
        layout.addLayout(tools)
        layout.addWidget(self.table)
        layout.addLayout(sheets)

    def write_state(self, *_args: object) -> None:
        state = {"ready": True, "pid": os.getpid(), "hwnd": int(self.winId()),
                 "current": [self.table.currentRow(), self.table.currentColumn()]}
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass


def place(hwnd: int, x: int, y: int) -> None:
    """Move to physical screen px without activating or resizing."""
    if sys.platform != "win32":
        return
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.restype = wt.BOOL
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)  # NOSIZE | NOZORDER | NOACTIVATE


def run_win32(args: argparse.Namespace) -> int:
    """The same form from classic Win32 controls (BUTTON, EDIT, COMBOBOX, LISTBOX)."""
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE),
            ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
        ]

    def fn(dll: object, name: str, restype: object, *argtypes: object) -> object:
        f = getattr(dll, name)
        f.restype = restype
        f.argtypes = list(argtypes)
        return f

    SetAware = fn(user32, "SetProcessDpiAwarenessContext", wt.BOOL, ctypes.c_void_p)
    RegisterClassW = fn(user32, "RegisterClassW", wt.ATOM, ctypes.POINTER(WNDCLASSW))
    CreateWindowExW = fn(user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                         ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
    DefWindowProcW = fn(user32, "DefWindowProcW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    DestroyWindow = fn(user32, "DestroyWindow", wt.BOOL, wt.HWND)
    ShowWindow = fn(user32, "ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)
    EnableWindow = fn(user32, "EnableWindow", wt.BOOL, wt.HWND, wt.BOOL)
    IsWindow = fn(user32, "IsWindow", wt.BOOL, wt.HWND)
    GetMessageW = fn(user32, "GetMessageW", ctypes.c_int, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
    TranslateMessage = fn(user32, "TranslateMessage", wt.BOOL, ctypes.POINTER(wt.MSG))
    DispatchMessageW = fn(user32, "DispatchMessageW", LRESULT, ctypes.POINTER(wt.MSG))
    PostQuitMessage = fn(user32, "PostQuitMessage", None, ctypes.c_int)
    SendMessageW = fn(user32, "SendMessageW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    SetWindowTextW = fn(user32, "SetWindowTextW", wt.BOOL, wt.HWND, wt.LPCWSTR)
    GetWindowTextW = fn(user32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    SetTimer = fn(user32, "SetTimer", ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
    GetDpiForWindow = fn(user32, "GetDpiForWindow", wt.UINT, wt.HWND)
    GetModuleHandleW = fn(kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
    GetStockObject = fn(gdi32, "GetStockObject", wt.HANDLE, ctypes.c_int)
    SetAware(ctypes.c_void_p(-4))

    WS_CHILD, WS_VISIBLE, WS_BORDER, WS_TABSTOP, WS_DISABLED = 0x40000000, 0x10000000, 0x00800000, 0x00010000, 0x08000000
    WS_OVERLAPPED, WS_CAPTION, WS_SYSMENU, WS_POPUP, WS_VSCROLL = 0, 0x00C00000, 0x00080000, 0x80000000, 0x00200000
    WM_DESTROY, WM_CLOSE, WM_COMMAND, WM_TIMER, WM_SETFONT = 0x0002, 0x0010, 0x0111, 0x0113, 0x0030
    BN_CLICKED, EN_CHANGE, CBN_SELCHANGE, LBN_SELCHANGE = 0, 0x0300, 1, 1
    ID_NAME, ID_PASSWORD, ID_SEARCH, ID_RESULT, ID_REMEMBER, ID_COLOUR, ID_ITEMS = 101, 102, 103, 104, 105, 106, 107
    ID_UNAVAILABLE, ID_OPEN, ID_FREEZE, ID_CLOSE_DIALOG = 108, 109, 110, 201

    # A classic button takes the focus when it is pressed, and that brings its window to the
    # front whenever this process is allowed to (it is, when the tests were started from the
    # window the person is working in). WS_EX_NOACTIVATE keeps the fixture in the background.
    NOACTIVATE = 0x08000000
    if args.ghost:
        NOACTIVATE |= 0x00000080 | 0x00080000  # WS_EX_TOOLWINDOW (no taskbar button) | WS_EX_LAYERED
    SetLayeredWindowAttributes = fn(user32, "SetLayeredWindowAttributes", wt.BOOL, wt.HWND, wt.DWORD, ctypes.c_ubyte,
                                    wt.DWORD)

    def fade(hwnd: int) -> None:
        if args.ghost:
            SetLayeredWindowAttributes(hwnd, 0, max(1, int(255 * GHOST_OPACITY)), 0x2)  # LWA_ALPHA
    instance = GetModuleHandleW(None)
    font = GetStockObject(17)  # DEFAULT_GUI_FONT
    box: dict[str, object] = {
        "search_clicks": 0, "disabled_clicks": 0, "dialogs_opened": 0, "dialogs_closed": 0, "dialog": 0,
        "freezes": 0, "result": "No results yet", "started": time.monotonic(),
    }
    controls: dict[int, int] = {}
    quit_path = args.state + ".quit"

    def send_text(hwnd: int, message: int, text: str) -> None:
        buf = ctypes.create_unicode_buffer(text)
        SendMessageW(hwnd, message, 0, ctypes.addressof(buf))

    def text_of(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def write_state() -> None:
        if ID_FREEZE not in controls:
            return  # still being built
        index = SendMessageW(controls[ID_COLOUR], 0x0147, 0, 0)  # CB_GETCURSEL
        row = SendMessageW(controls[ID_ITEMS], 0x0188, 0, 0)  # LB_GETCURSEL
        state = {
            "ready": True, "pid": os.getpid(), "hwnd": int(box["main"]),  # type: ignore[call-overload]
            "name": text_of(controls[ID_NAME]), "password": text_of(controls[ID_PASSWORD]), "city": "",
            "result": box["result"], "search_clicks": box["search_clicks"],
            "remember": SendMessageW(controls[ID_REMEMBER], 0x00F0, 0, 0) == 1,  # BM_GETCHECK
            "ask": False, "colour": COLOURS[index] if 0 <= index < len(COLOURS) else None,
            "selected": WIN32_ITEMS[row] if 0 <= row < len(WIN32_ITEMS) else None,
            "top_index": int(SendMessageW(controls[ID_ITEMS], 0x018E, 0, 0)),  # LB_GETTOPINDEX
            "disabled_clicks": box["disabled_clicks"], "dialog_open": bool(box["dialog"]),
            "dialogs_opened": box["dialogs_opened"], "dialogs_closed": box["dialogs_closed"], "freezes": box["freezes"],
        }
        tmp = args.state + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            os.replace(tmp, args.state)
        except OSError:
            pass

    def open_dialog(owner: int, scale: float) -> None:
        """A modal dialog the classic way: disable the owner, pump messages until it closes."""
        def px(value: int) -> int:
            return int(value * scale)

        EnableWindow(owner, False)
        dialog = CreateWindowExW(NOACTIVATE, "VoxlingFixtureWin32", DIALOG_TITLE, WS_POPUP | WS_CAPTION | WS_SYSMENU,
                                 args.x + px(40), args.y + px(120), px(220), px(120), owner, None, instance, None)
        label = CreateWindowExW(0, "STATIC", "A modal dialog is open", WS_CHILD | WS_VISIBLE, px(12), px(10), px(190),
                                px(20), dialog, None, instance, None)
        close = CreateWindowExW(0, "BUTTON", "Close dialog", WS_CHILD | WS_VISIBLE | WS_TABSTOP, px(12), px(40),
                                px(120), px(28), dialog, ID_CLOSE_DIALOG, instance, None)
        for child in (label, close):
            SendMessageW(child, WM_SETFONT, font, 1)
        fade(dialog)
        box["dialog"] = dialog
        box["dialogs_opened"] = int(box["dialogs_opened"]) + 1  # type: ignore[call-overload]
        ShowWindow(dialog, 4)  # SW_SHOWNOACTIVATE
        write_state()
        msg = wt.MSG()
        while box["dialog"] and GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            TranslateMessage(ctypes.byref(msg))
            DispatchMessageW(ctypes.byref(msg))
        EnableWindow(owner, True)
        box["dialogs_closed"] = int(box["dialogs_closed"]) + 1  # type: ignore[call-overload]
        write_state()

    def close_dialog() -> None:
        dialog, box["dialog"] = box["dialog"], 0
        if dialog:
            DestroyWindow(dialog)

    def wndproc(hwnd: int, message: int, wparam: int, lparam: int) -> int:
        if message == WM_COMMAND:
            ident, code = wparam & 0xFFFF, (wparam >> 16) & 0xFFFF
            if ident == ID_CLOSE_DIALOG and code == BN_CLICKED:
                close_dialog()
            elif ident == ID_SEARCH and code == BN_CLICKED:
                box["search_clicks"] = int(box["search_clicks"]) + 1  # type: ignore[call-overload]
                box["result"] = "Results for %s" % text_of(controls[ID_NAME])
                SetWindowTextW(controls[ID_RESULT], str(box["result"]))
                write_state()
            elif ident == ID_UNAVAILABLE and code == BN_CLICKED:
                box["disabled_clicks"] = int(box["disabled_clicks"]) + 1  # type: ignore[call-overload]
                write_state()
            elif ident == ID_OPEN and code == BN_CLICKED:
                open_dialog(int(box["main"]), float(box["scale"]))  # type: ignore[arg-type]
            elif ident == ID_FREEZE and code == BN_CLICKED:
                box["freezes"] = int(box["freezes"]) + 1  # type: ignore[call-overload]
                write_state()
                time.sleep(args.freeze)
            elif (ident in (ID_NAME, ID_PASSWORD) and code == EN_CHANGE) or (ident == ID_REMEMBER and code == BN_CLICKED) \
                    or (ident == ID_COLOUR and code == CBN_SELCHANGE) or (ident == ID_ITEMS and code == LBN_SELCHANGE):
                write_state()
            return 0
        if message == WM_TIMER:
            top_index = SendMessageW(controls[ID_ITEMS], 0x018E, 0, 0) if ID_ITEMS in controls else 0
            if top_index != box.get("top_index", 0):  # scrolling sends no notification: notice it here
                box["top_index"] = top_index
                write_state()
            if os.path.exists(quit_path) or time.monotonic() - float(box["started"]) > args.lifetime:  # type: ignore[arg-type]
                close_dialog()
                if IsWindow(box["main"]):
                    DestroyWindow(box["main"])
            return 0
        if message == WM_CLOSE:
            if hwnd == box.get("dialog"):
                close_dialog()
            else:
                DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            if hwnd == box.get("main"):
                PostQuitMessage(0)
            return 0
        return DefWindowProcW(hwnd, message, wparam, lparam)

    proc = WNDPROC(wndproc)
    cls = WNDCLASSW()
    cls.lpfnWndProc = proc
    cls.hInstance = instance
    cls.hbrBackground = 16  # COLOR_BTNFACE + 1
    cls.lpszClassName = "VoxlingFixtureWin32"
    if not RegisterClassW(ctypes.byref(cls)):
        return 2

    main_hwnd = CreateWindowExW(NOACTIVATE, "VoxlingFixtureWin32", WIN32_TITLE, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
                                args.x, args.y, 300, 440, None, None, instance, None)
    box["main"] = main_hwnd
    fade(main_hwnd)
    scale = max(1.0, GetDpiForWindow(main_hwnd) / 96.0)
    box["scale"] = scale
    place_size = fn(user32, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, wt.UINT)
    place_size(main_hwnd, None, args.x, args.y, int(300 * scale), int(400 * scale), 0x0004 | 0x0010)

    def add(cls_name: str, text: str, style: int, x: int, y: int, w: int, h: int, ident: int = 0, ex: int = 0) -> int:
        hwnd = CreateWindowExW(ex, cls_name, text, WS_CHILD | WS_VISIBLE | style, int(x * scale), int(y * scale),
                               int(w * scale), int(h * scale), main_hwnd, ident or None, instance, None)
        SendMessageW(hwnd, WM_SETFONT, font, 1)
        if ident:
            controls[ident] = hwnd
        return hwnd

    edge = 0x00000200  # WS_EX_CLIENTEDGE
    add("STATIC", "Name:", 0, 12, 14, 70, 20)
    add("EDIT", "", WS_TABSTOP | 0x0080, 90, 12, 180, 22, ID_NAME, edge)  # ES_AUTOHSCROLL
    add("STATIC", "Password:", 0, 12, 44, 70, 20)
    add("EDIT", SECRET, WS_TABSTOP | 0x0080 | 0x0020, 90, 42, 180, 22, ID_PASSWORD, edge)  # ES_PASSWORD
    add("STATIC", "Colour:", 0, 12, 74, 70, 20)
    add("COMBOBOX", "", WS_TABSTOP | WS_VSCROLL | 0x0003, 90, 72, 180, 120, ID_COLOUR)  # CBS_DROPDOWNLIST
    add("BUTTON", "Search", WS_TABSTOP, 12, 104, 258, 26, ID_SEARCH)
    add("STATIC", "No results yet", 0, 12, 136, 258, 20, ID_RESULT)
    add("BUTTON", "Remember me", WS_TABSTOP | 0x0003, 12, 160, 258, 22, ID_REMEMBER)  # BS_AUTOCHECKBOX
    add("LISTBOX", "", WS_TABSTOP | WS_BORDER | WS_VSCROLL | 0x0001, 12, 188, 258, 64, ID_ITEMS)  # LBS_NOTIFY
    add("BUTTON", "Unavailable", WS_TABSTOP | WS_DISABLED, 12, 258, 258, 26, ID_UNAVAILABLE)
    add("BUTTON", "Open dialog", WS_TABSTOP, 12, 290, 258, 26, ID_OPEN)
    add("BUTTON", "Freeze", WS_TABSTOP, 12, 322, 258, 26, ID_FREEZE)
    for colour in COLOURS:
        send_text(controls[ID_COLOUR], 0x0143, colour)  # CB_ADDSTRING
    SendMessageW(controls[ID_COLOUR], 0x014E, 0, 0)  # CB_SETCURSEL
    for item in WIN32_ITEMS:
        send_text(controls[ID_ITEMS], 0x0180, item)  # LB_ADDSTRING

    ShowWindow(main_hwnd, 4)  # SW_SHOWNOACTIVATE
    SetTimer(main_hwnd, 1, 80, None)
    write_state()
    msg = wt.MSG()
    while GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        TranslateMessage(ctypes.byref(msg))
        DispatchMessageW(ctypes.byref(msg))
    os._exit(0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--x", type=int, default=60)
    parser.add_argument("--y", type=int, default=60)
    parser.add_argument("--lifetime", type=float, default=60.0)
    parser.add_argument("--freeze", type=float, default=4.0)
    parser.add_argument("--win32", action="store_true")
    parser.add_argument("--grid", action="store_true", help="a spreadsheet-like window instead of the form")
    parser.add_argument("--ghost", action="store_true",
                        help="almost transparent and off the taskbar, so a test run does not disturb whoever is at the PC")
    args = parser.parse_args()
    if args.win32:
        return run_win32(args)

    app = QApplication(sys.argv[:1])
    # A tool window does not count as "the last window": closing the dialog must not end the app.
    app.setQuitOnLastWindowClosed(False)
    if args.grid:
        window = GridFixture(args.state, args.ghost)
    else:
        window = Fixture(args.state, args.freeze, args.ghost)
        if args.ghost:
            window.colour.view().window().setWindowOpacity(GHOST_OPACITY)  # the drop-down list
    window.resize(300, 440)
    window.move(args.x, args.y)
    window.show()
    place(int(window.winId()), args.x, args.y)

    quit_path = args.state + ".quit"
    watcher = QTimer()
    watcher.setInterval(80)

    def check() -> None:
        if os.path.exists(quit_path):
            for top in app.topLevelWidgets():
                if isinstance(top, QDialog):
                    top.reject()
            app.quit()

    watcher.timeout.connect(check)
    watcher.start()
    QTimer.singleShot(int(args.lifetime * 1000), app.quit)
    QTimer.singleShot(0, window.write_state)
    code = app.exec()
    # A modal dialog's own loop may still be on the stack: leave without waiting for it.
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
