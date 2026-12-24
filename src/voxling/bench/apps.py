"""The benchmark's throwaway apps: one small Qt window per everyday screen task.

Run as a subprocess on the hidden desktop (``voxling.bench.desktop``)::

    python -m voxling.bench.apps --task slider --state <json path>

Each window rewrites its state to the JSON file on every change, so the
benchmark checks the result from the app itself, never from what the agent
claims. It exits when ``<json path>.quit`` appears, or after ``--lifetime``.

**Input.** On a hidden desktop the real mouse never arrives; the benchmark's
hand posts the same press / move / release stream as window messages. Qt reads
the mouse buttons from the physical state (``GetAsyncKeyState``), not from the
message, so ``MessageAdapter`` turns each posted message into the Qt event a
real one would have produced, using the button state the message carries. The
apps never use OLE drag and drop, which polls the physical mouse.

Several apps are drawn by hand on purpose, with nothing for UI Automation to
see inside them (the reordering list, the canvas menu, the chart, the video
timeline), like the many real apps whose content is not exposed.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes as W

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFormLayout,
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSlider,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

TITLE = "Voxling Bench"
SIZE = (760, 520)

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x200, 0x201, 0x202, 0x203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MOUSEWHEEL = 0x204, 0x205, 0x20A
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x100, 0x101, 0x102
MK_LBUTTON, MK_RBUTTON = 0x1, 0x2

_VK_TO_QT = {
    0x0D: Qt.Key.Key_Return, 0x09: Qt.Key.Key_Tab, 0x08: Qt.Key.Key_Backspace, 0x2E: Qt.Key.Key_Delete,
    0x1B: Qt.Key.Key_Escape, 0x20: Qt.Key.Key_Space, 0x25: Qt.Key.Key_Left, 0x26: Qt.Key.Key_Up,
    0x27: Qt.Key.Key_Right, 0x28: Qt.Key.Key_Down, 0x24: Qt.Key.Key_Home, 0x23: Qt.Key.Key_End,
    0x21: Qt.Key.Key_PageUp, 0x22: Qt.Key.Key_PageDown,
}
_MOD_VK = {0x10: Qt.KeyboardModifier.ShiftModifier, 0x11: Qt.KeyboardModifier.ControlModifier,
           0x12: Qt.KeyboardModifier.AltModifier}


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", W.HWND), ("message", W.UINT), ("wParam", W.WPARAM), ("lParam", W.LPARAM),
                ("time", W.DWORD), ("pt", W.POINT)]


def _signed16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


class MessageAdapter(QAbstractNativeEventFilter):
    """Posted mouse and key messages -> the Qt events a real mouse and keyboard would make."""

    def __init__(self) -> None:
        super().__init__()
        self.grabber: QWidget | None = None
        self.mods = Qt.KeyboardModifier.NoModifier

    def nativeEventFilter(self, event_type, message):  # noqa: N802 (Qt's name)
        if bytes(event_type) != b"windows_generic_MSG":
            return False, 0
        msg = _MSG.from_address(int(message))
        m = msg.message
        if m in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONDOWN, WM_RBUTTONUP):
            return self._mouse(msg), 0
        if m == WM_MOUSEWHEEL:
            return self._wheel(msg), 0
        if m in (WM_KEYDOWN, WM_KEYUP, WM_CHAR):
            return self._key(msg), 0
        return False, 0

    @staticmethod
    def _top(hwnd: int) -> QWidget | None:
        for w in QApplication.topLevelWidgets():
            if w.isVisible() and int(w.winId()) == int(hwnd or 0):
                return w
        return None

    def _mouse(self, msg: _MSG) -> bool:
        top = self._top(msg.hwnd)
        if top is None:
            return False
        ratio = top.devicePixelRatioF() or 1.0
        local = QPointF(_signed16(msg.lParam) / ratio, _signed16(msg.lParam >> 16) / ratio)
        buttons = Qt.MouseButton.NoButton
        if msg.wParam & MK_LBUTTON:
            buttons |= Qt.MouseButton.LeftButton
        if msg.wParam & MK_RBUTTON:
            buttons |= Qt.MouseButton.RightButton
        m = msg.message
        if m == WM_MOUSEMOVE:
            kind, button = QEvent.Type.MouseMove, Qt.MouseButton.NoButton
        elif m in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            kind = QEvent.Type.MouseButtonPress
            button = Qt.MouseButton.LeftButton if m == WM_LBUTTONDOWN else Qt.MouseButton.RightButton
        elif m == WM_LBUTTONDBLCLK:
            kind, button = QEvent.Type.MouseButtonDblClick, Qt.MouseButton.LeftButton
        else:
            kind = QEvent.Type.MouseButtonRelease
            button = Qt.MouseButton.LeftButton if m == WM_LBUTTONUP else Qt.MouseButton.RightButton
        target = self.grabber if self.grabber is not None else (top.childAt(local.toPoint()) or top)
        pos = QPointF(target.mapFrom(top, local.toPoint())) if target is not top else local
        glob = QPointF(top.mapToGlobal(local.toPoint()))
        if kind == QEvent.Type.MouseButtonPress:
            self.grabber = target
            if target.focusPolicy() & Qt.FocusPolicy.ClickFocus:
                target.setFocus(Qt.FocusReason.MouseFocusReason)
        ev = QMouseEvent(kind, pos, pos, glob, button, buttons, self.mods)
        QApplication.sendEvent(target, ev)
        if kind == QEvent.Type.MouseButtonRelease and not (buttons & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton)):
            self.grabber = None
        return True

    def _wheel(self, msg: _MSG) -> bool:
        top = self._top(msg.hwnd)
        if top is None:
            return False
        ratio = top.devicePixelRatioF() or 1.0
        gx, gy = _signed16(msg.lParam), _signed16(msg.lParam >> 16)
        local = top.mapFromGlobal(QPoint(round(gx / ratio), round(gy / ratio)))
        target = top.childAt(local) or top
        pos = QPointF(target.mapFrom(top, local))
        delta = _signed16(msg.wParam >> 16)
        ev = QWheelEvent(pos, QPointF(gx, gy), QPoint(0, 0), QPoint(0, delta), Qt.MouseButton.NoButton, self.mods,
                         Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(target, ev)
        return True

    @staticmethod
    def _tab(current: QWidget, backwards: bool) -> None:
        """Move the focus along the window's tab chain (the window is inactive, so Qt will not)."""
        w = current
        for _ in range(200):
            w = w.previousInFocusChain() if backwards else w.nextInFocusChain()
            if w is current:
                return
            if (w.focusPolicy() & Qt.FocusPolicy.TabFocus) and w.isVisible() and w.isEnabled() and w.window() is current.window():
                w.setFocus(Qt.FocusReason.TabFocusReason)
                if isinstance(w, QLineEdit):
                    w.selectAll()
                return

    def _key(self, msg: _MSG) -> bool:
        # A window on a hidden desktop is never active, so QApplication.focusWidget() stays empty: the key
        # goes to the widget that has the focus inside the window the message was posted to.
        top = self._top(msg.hwnd)
        target = (top.focusWidget() or top) if top is not None else QApplication.focusWidget()
        vk = int(msg.wParam)
        if msg.message in (WM_KEYDOWN, WM_KEYUP) and vk in _MOD_VK:
            if msg.message == WM_KEYDOWN:
                self.mods |= _MOD_VK[vk]
            else:
                self.mods &= ~_MOD_VK[vk]
            return True
        if target is None:
            return True
        if msg.message == WM_CHAR:
            ch = chr(vk)
            if vk < 0x20 or self.mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
                return True
            for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(target, QKeyEvent(kind, 0, self.mods, ch))
            return True
        kind = QEvent.Type.KeyPress if msg.message == WM_KEYDOWN else QEvent.Type.KeyRelease
        key = _VK_TO_QT.get(vk)
        text = ""
        if key is None and (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A):
            key = Qt.Key(vk)
            plain = not self.mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
            text = chr(vk).lower() if plain and not self.mods & Qt.KeyboardModifier.ShiftModifier else chr(vk)
            if not plain:
                text = ""
        if key is None:
            return True
        if key == Qt.Key.Key_Space:
            text = " "
        if key == Qt.Key.Key_Tab:
            if kind == QEvent.Type.KeyPress:
                self._tab(target, backwards=bool(self.mods & Qt.KeyboardModifier.ShiftModifier))
            return True
        if key == Qt.Key.Key_Return:
            text = "\r"
        QApplication.sendEvent(target, QKeyEvent(kind, key, self.mods, text))
        return True


# --------------------------------------------------------------------------- the apps


class BenchWindow(QWidget):
    task = ""

    def __init__(self, state_path: str) -> None:
        super().__init__()
        self.state_path = state_path
        self.setWindowTitle(f"{TITLE} - {self.window_name()}")
        self.resize(*SIZE)
        self.move(60, 60)

    def window_name(self) -> str:
        return self.task

    def state(self) -> dict:
        return {}

    def write_state(self, *_a) -> None:
        state = {"ready": True, "task": self.task, "pid": os.getpid(), "hwnd": int(self.winId())}
        state.update(self.state())
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass


# 1. Drag a list item to reorder it (the list is drawn by hand: no items in UI Automation).
class _ReorderList(QWidget):
    ROW = 44

    def __init__(self, owner: "ReorderApp") -> None:
        super().__init__()
        self.owner = owner
        self.items = ["Apples", "Bread", "Cheese", "Dates", "Eggs", "Flour"]
        self.drag: int | None = None
        self.drop_y = 0.0
        self.setMinimumHeight(self.ROW * len(self.items) + 10)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#ffffff"))
        f = QFont(self.font())
        f.setPointSize(12)
        p.setFont(f)
        for i, name in enumerate(self.items):
            r = QRect(8, 5 + i * self.ROW, self.width() - 16, self.ROW - 6)
            p.fillRect(r, QColor("#dbeafe" if i == self.drag else "#f3f4f6"))
            p.setPen(QColor("#9ca3af"))
            for k in range(3):  # a grip
                p.drawLine(r.left() + 10, r.top() + 13 + 6 * k, r.left() + 24, r.top() + 13 + 6 * k)
            p.setPen(QColor("#111827"))
            p.drawText(r.adjusted(36, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, name)
        if self.drag is not None:
            y = 5 + self._slot() * self.ROW - 3
            p.setPen(QPen(QColor("#2563eb"), 3))
            p.drawLine(8, y, self.width() - 8, y)

    def _slot(self) -> int:
        return max(0, min(len(self.items), round((self.drop_y - 5) / self.ROW)))

    def mousePressEvent(self, e) -> None:  # noqa: N802
        i = int((e.position().y() - 5) // self.ROW)
        if 0 <= i < len(self.items):
            self.drag = i
            self.drop_y = e.position().y()
            self.update()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self.drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.drop_y = e.position().y()
            self.update()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self.drag is None:
            return
        self.drop_y = e.position().y()
        slot = self._slot()
        item = self.items.pop(self.drag)
        if slot > self.drag:
            slot -= 1
        self.items.insert(slot, item)
        self.drag = None
        self.update()
        self.owner.write_state()


class ReorderApp(BenchWindow):
    task = "reorder"

    def window_name(self) -> str:
        return "Shopping list"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Shopping list - drag the rows to change the order"))
        self.list = _ReorderList(self)
        lay.addWidget(self.list)
        lay.addStretch(1)

    def state(self) -> dict:
        return {"order": list(self.list.items)}


# 2. Drag a slider (Qt exposes it to UI Automation with RangeValue).
class SliderApp(BenchWindow):
    task = "slider"

    def window_name(self) -> str:
        return "Sound"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Volume"))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName("Volume")
        self.slider.setRange(0, 100)
        self.slider.setValue(20)
        self.slider.setFixedWidth(420)
        row.addWidget(self.slider)
        self.value = QLabel("20")
        row.addWidget(self.value)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        self.slider.valueChanged.connect(lambda v: (self.value.setText(str(v)), self.write_state()))

    def state(self) -> dict:
        return {"value": self.slider.value()}


# 3. Move a shape in a canvas.
class CanvasApp(BenchWindow):
    task = "canvas"
    TARGET = QPointF(560, 220)

    def window_name(self) -> str:
        return "Canvas"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        self.scene = QGraphicsScene(0, 0, 700, 420)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        lay.addWidget(self.view)
        ring = QGraphicsEllipseItem(self.TARGET.x() - 55, self.TARGET.y() - 55, 110, 110)
        ring.setPen(QPen(QColor("#dc2626"), 4, Qt.PenStyle.DashLine))
        self.scene.addItem(ring)
        self.square = QGraphicsRectItem(0, 0, 60, 60)
        self.square.setBrush(QBrush(QColor("#2563eb")))
        self.square.setPen(QPen(Qt.PenStyle.NoPen))
        self.square.setPos(90, 290)
        self.square.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.scene.addItem(self.square)
        self.scene.changed.connect(self.write_state)

    def state(self) -> dict:
        c = self.square.sceneBoundingRect().center()
        return {"square": [round(c.x()), round(c.y())], "target": [self.TARGET.x(), self.TARGET.y()],
                "distance": round(((c.x() - self.TARGET.x()) ** 2 + (c.y() - self.TARGET.y()) ** 2) ** 0.5, 1)}


# 4. Fill and submit a form (a page-like sign-up form).
class FormApp(BenchWindow):
    task = "form"

    def window_name(self) -> str:
        return "Sign up"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.setStyleSheet("QWidget{background:#ffffff;font-size:13px} QLineEdit{border:1px solid #9ca3af;"
                           "padding:4px} QPushButton{background:#2563eb;color:white;padding:6px 18px}")
        lay = QVBoxLayout(self)
        head = QLabel("Join the newsletter")
        head.setStyleSheet("font-size:20px;font-weight:600")
        lay.addWidget(head)
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setAccessibleName("Full name")
        self.email = QLineEdit()
        self.email.setAccessibleName("Email")
        self.city = QLineEdit()
        self.city.setAccessibleName("City")
        form.addRow("Full name", self.name)
        form.addRow("Email", self.email)
        form.addRow("City", self.city)
        lay.addLayout(form)
        self.news = QCheckBox("Send me news")
        lay.addWidget(self.news)
        self.submit = QPushButton("Submit")
        lay.addWidget(self.submit, 0, Qt.AlignmentFlag.AlignLeft)
        self.done = QLabel("")
        lay.addWidget(self.done)
        lay.addStretch(1)
        self.submitted: dict | None = None
        self.submit.clicked.connect(self.on_submit)
        for w in (self.name, self.email, self.city):
            w.textChanged.connect(self.write_state)
        self.news.stateChanged.connect(self.write_state)

    def on_submit(self) -> None:
        self.submitted = {"name": self.name.text(), "email": self.email.text(), "city": self.city.text(),
                          "news": self.news.isChecked()}
        self.done.setText("Thanks! You are signed up.")
        self.write_state()

    def state(self) -> dict:
        return {"submitted": self.submitted, "fields": {"name": self.name.text(), "email": self.email.text(),
                                                         "city": self.city.text(), "news": self.news.isChecked()}}


# 5. Resize a panel by its splitter.
class SplitterApp(BenchWindow):
    task = "splitter"

    def window_name(self) -> str:
        return "Notes"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(8)
        self.split.setStyleSheet("QSplitter::handle{background:#9ca3af}")
        folders = QListWidget()
        folders.setAccessibleName("Folders")
        folders.addItems(["Inbox", "Work", "Travel", "Recipes", "Archive"])
        preview = QTextEdit()
        preview.setAccessibleName("Preview")
        preview.setPlainText("Pick a note on the left to read it here.")
        self.split.addWidget(folders)
        self.split.addWidget(preview)
        self.split.setSizes([150, 550])
        lay.addWidget(self.split)
        self.split.splitterMoved.connect(self.write_state)

    def state(self) -> dict:
        a, b = self.split.sizes()
        return {"sizes": [a, b], "share": round(a / max(1, a + b), 3)}


# 6. A menu UI Automation cannot see (drawn by hand, like many apps' custom menus).
class _DrawnMenus(QWidget):
    MENUS = {"File": ["New", "Open", "Save"], "Edit": ["Undo", "Redo", "Clear"],
             "View": ["Zoom 50%", "Zoom 100%", "Zoom 200%", "Show grid"], "Help": ["About"]}

    def __init__(self, owner: "MenuApp") -> None:
        super().__init__()
        self.owner = owner
        self.open: str | None = None
        self.hover = ""
        self.setMouseTracking(True)
        self.setMinimumHeight(400)

    def _heads(self) -> list[tuple[str, QRect]]:
        out, x = [], 6
        for name in self.MENUS:
            out.append((name, QRect(x, 2, 64, 28)))
            x += 66
        return out

    def _items(self) -> list[tuple[str, QRect]]:
        if self.open is None:
            return []
        head = dict(self._heads())[self.open]
        return [(name, QRect(head.left(), 32 + i * 30, 160, 30)) for i, name in enumerate(self.MENUS[self.open])]

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#fafafa"))
        p.fillRect(QRect(0, 0, self.width(), 32), QColor("#e5e7eb"))
        for name, r in self._heads():
            if name == self.open:
                p.fillRect(r, QColor("#c7d2fe"))
            p.setPen(QColor("#111827"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, name)
        p.setPen(QColor("#6b7280"))
        p.drawText(QRect(20, 120, 500, 40), 0, f"Zoom: {self.owner.zoom}%   Grid: {'on' if self.owner.grid else 'off'}")
        for name, r in self._items():
            p.fillRect(r, QColor("#dbeafe" if name == self.hover else "#ffffff"))
            p.setPen(QColor("#d1d5db"))
            p.drawRect(r)
            p.setPen(QColor("#111827"))
            p.drawText(r.adjusted(10, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, name)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        self.hover = next((n for n, r in self._items() if r.contains(pos)), "")
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        pos = e.position().toPoint()
        for name, r in self._items():
            if r.contains(pos):
                self.owner.pick(self.open, name)
                self.open = None
                self.update()
                return
        for name, r in self._heads():
            if r.contains(pos):
                self.open = None if self.open == name else name
                self.update()
                return
        self.open = None
        self.update()


class MenuApp(BenchWindow):
    task = "menu"

    def window_name(self) -> str:
        return "Sketch"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.zoom = 100
        self.grid = False
        self.picked: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.menus = _DrawnMenus(self)
        lay.addWidget(self.menus)

    def pick(self, menu: str | None, item: str) -> None:
        self.picked.append(f"{menu}>{item}")
        if item.startswith("Zoom "):
            self.zoom = int(item.split()[1].rstrip("%"))
        if item == "Show grid":
            self.grid = not self.grid
        self.write_state()

    def state(self) -> dict:
        return {"zoom": self.zoom, "grid": self.grid, "picked": self.picked}


# 7. Move a chart's title (a drawn chart, like a chart in a spreadsheet).
class _Chart(QWidget):
    def __init__(self, owner: "ChartApp") -> None:
        super().__init__()
        self.owner = owner
        self.title = QRectF(250, 20, 200, 36)
        self.plot = QRectF(60, 80, 600, 300)
        self.grab: QPointF | None = None
        self.setMinimumHeight(440)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#ffffff"))
        p.setPen(QPen(QColor("#d1d5db"), 1))
        p.drawRect(QRectF(20, 10, 680, 420))
        values = [3, 5, 4, 7, 6, 8]
        w = self.plot.width() / len(values)
        for i, v in enumerate(values):
            h = self.plot.height() * v / 9
            p.fillRect(QRectF(self.plot.left() + i * w + 12, self.plot.bottom() - h, w - 24, h), QColor("#f97316"))
        p.setPen(QPen(QColor("#374151"), 2))
        p.drawLine(self.plot.bottomLeft(), self.plot.bottomRight())
        f = QFont(self.font())
        f.setPointSize(14)
        f.setBold(True)
        p.setFont(f)
        if self.grab is not None:
            p.setPen(QPen(QColor("#2563eb"), 1, Qt.PenStyle.DashLine))
            p.drawRect(self.title)
        p.setPen(QColor("#111827"))
        p.drawText(self.title, Qt.AlignmentFlag.AlignCenter, "Monthly sales")

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.title.contains(e.position()):
            self.grab = e.position() - self.title.topLeft()
            self.update()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self.grab is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self.title.moveTopLeft(e.position() - self.grab)
            self.update()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self.grab is not None:
            self.title.moveTopLeft(e.position() - self.grab)
            self.grab = None
            self.update()
            self.owner.write_state()


class ChartApp(BenchWindow):
    task = "chart_title"

    def window_name(self) -> str:
        return "Sales chart"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        self.chart = _Chart(self)
        lay.addWidget(self.chart)

    def state(self) -> dict:
        c = self.chart.title.center()
        return {"title_center": [round(c.x()), round(c.y())], "plot_bottom": self.chart.plot.bottom(),
                "plot": [self.chart.plot.left(), self.chart.plot.top(), self.chart.plot.right(), self.chart.plot.bottom()]}


# 8. Seek a video (a drawn player: no timeline in UI Automation).
class _Player(QWidget):
    LENGTH = 20 * 60

    def __init__(self, owner: "SeekApp") -> None:
        super().__init__()
        self.owner = owner
        self.pos_s = 75.0
        self.scrub = False
        self.setMinimumHeight(440)

    def bar(self) -> QRectF:
        return QRectF(30, self.height() - 60, self.width() - 60, 8)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#111111"))
        p.fillRect(QRectF(30, 20, self.width() - 60, self.height() - 110), QColor("#1f2937"))
        bar = self.bar()
        p.fillRect(bar, QColor("#4b5563"))
        k = self.pos_s / self.LENGTH
        p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * k, bar.height()), QColor("#ef4444"))
        p.setBrush(QColor("#ef4444"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(bar.left() + bar.width() * k, bar.center().y()), 8, 8)
        p.setPen(QColor("#e5e7eb"))
        t = int(self.pos_s)
        p.drawText(QRectF(30, self.height() - 44, 300, 30), Qt.AlignmentFlag.AlignVCenter,
                   f"{t // 60}:{t % 60:02d} / {self.LENGTH // 60}:00")

    def _seek(self, x: float) -> None:
        bar = self.bar()
        self.pos_s = max(0.0, min(1.0, (x - bar.left()) / bar.width())) * self.LENGTH
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.bar().adjusted(-4, -12, 4, 12).contains(e.position()):
            self.scrub = True
            self._seek(e.position().x())

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self.scrub and e.buttons() & Qt.MouseButton.LeftButton:
            self._seek(e.position().x())

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self.scrub:
            self._seek(e.position().x())
            self.scrub = False
            self.owner.write_state()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Right:
            self.pos_s = min(self.LENGTH, self.pos_s + 5)
        elif e.key() == Qt.Key.Key_Left:
            self.pos_s = max(0, self.pos_s - 5)
        else:
            return
        self.update()
        self.owner.write_state()


class SeekApp(BenchWindow):
    task = "seek"

    def window_name(self) -> str:
        return "Video player"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.player = _Player(self)
        self.player.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        lay.addWidget(self.player)

    def state(self) -> dict:
        return {"position_s": round(self.player.pos_s, 1)}


# 9. A calendar with the traps of the real one (22 Dec 2026): a click selects an event and shows its card, a second
# click on the selected event turns its title into a text box, Delete sits in a menu, and the app asks once more.
class _Event(QPushButton):
    """An event on the day: the accessible name a real calendar gives it, and the title as a text box on a second click."""

    def __init__(self, owner: "CalendarApp", title: str, start: int, end: int) -> None:
        super().__init__(owner.grid)
        self.owner, self.title, self.start_min, self.end_min = owner, title, start, end
        self.editor: QLineEdit | None = None
        self.last_press = 0.0
        self.setCheckable(owner.CHECKABLE)
        self.clicked.connect(lambda: owner.event_clicked(self))
        self.refresh()

    def times(self) -> str:
        return f"{_clock(self.start_min)} to {_clock(self.end_min)}"

    def refresh(self) -> None:
        self.setText(f"{self.title}   {_clock(self.start_min)}")
        self.setAccessibleName(f"{self.title}, {self.times()}, Tuesday, December 22, 2026, Busy")
        on = self.owner.selected is self
        self.setChecked(on)
        self.setStyleSheet(f"QPushButton{{text-align:left;padding:3px 8px;background:{'#c7d2fe' if on else '#e0e7ff'};"
                           f"border:{'2px solid #4338ca' if on else '1px solid #a5b4fc'}}}")

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.RightButton:
            self.owner.event_menu(self)
            return
        now = time.monotonic()
        if now - self.last_press < 0.5:
            self.owner.open_event(self)  # a double click
            self.last_press = 0.0
            return
        self.last_press = now
        super().mousePressEvent(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Delete:
            self.owner.ask_delete(self)
        elif e.key() == Qt.Key.Key_Escape:
            self.owner.escape()
        else:
            super().keyPressEvent(e)


class _TitleBox(QLineEdit):
    """The title being renamed in place: Escape leaves it as it was, Enter or leaving the box keeps what it says."""

    def __init__(self, owner: "CalendarApp", event: _Event) -> None:
        super().__init__(event.title, event)
        self.owner, self.event_ = owner, event
        self.setAccessibleName("Edit title")
        self.setGeometry(4, 2, max(160, event.width() - 90), event.height() - 4)
        self.selectAll()
        self.show()
        self.setFocus()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.owner.end_rename(keep=False)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.owner.end_rename(keep=True)
        else:
            super().keyPressEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.RightButton:
            self.owner.show_menu(self.event_, ["Undo", "Cut", "Copy", "Paste", "Select all"])
            return
        super().mousePressEvent(e)


def _clock(minutes: int) -> str:
    return f"{(minutes // 60 + 11) % 12 + 1}:{minutes % 60:02} {'AM' if minutes < 720 else 'PM'}"


class CalendarApp(BenchWindow):
    task = "calendar"
    MENU_ROW = 34  # too low for its menu's last entry, Delete: it has to be found elsewhere (the event's page)
    BOTTOM = 10_000
    CHECKABLE = True  # its events read as ticked or not, and only a real click or Invoke selects one
    HOUR = 62
    EVENTS = (("Budget review", 18 * 60, 19 * 60), ("Team call", 20 * 60, 20 * 60 + 45),
              ("dummy event", 22 * 60, 22 * 60 + 30))

    def window_name(self) -> str:
        return "Calendar"

    def __init__(self, state_path: str) -> None:
        super().__init__(state_path)
        self.resize(1160, 720)
        self.move(20, 20)
        self.setStyleSheet("QWidget{background:#ffffff;font-size:13px} QPushButton{border:1px solid #d1d5db;padding:5px 10px}")
        self.selected: _Event | None = None
        self.editing: _TitleBox | None = None
        self.deleted: list[str] = []
        self.renames = self.dialogs = self.opened = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        rail = QVBoxLayout()
        for name in ("Activity", "Chat", "Teams", "Calendar", "Calls", "Files", "Apps", "Help"):
            rail.addWidget(QPushButton(name))
        rail.addStretch(1)
        row.addLayout(rail)
        side = QVBoxLayout()
        side.addWidget(QLabel("December 2026"))
        for week in range(5):  # the small month: a real calendar shows dozens of buttons beside the day
            days = QHBoxLayout()
            days.setSpacing(1)
            for d in range(7):
                n = week * 7 + d + 1
                b = QPushButton(str(n) if n <= 31 else "")
                b.setAccessibleName(f"{n} December 2026")
                b.setFixedSize(26, 24)
                b.setStyleSheet("padding:0;border:none")
                b.setEnabled(n <= 31)
                days.addWidget(b)
            side.addLayout(days)
        for name in ("My calendars", "Birthdays", "Holidays"):
            side.addWidget(QCheckBox(name))
        side.addStretch(1)
        row.addLayout(side)
        main = QVBoxLayout()
        bar = QHBoxLayout()
        for name, label in (("Today", ""), ("<", "Go to previous day December 21, 2026"),
                            (">", "Go to next day December 23, 2026")):
            b = QPushButton(name)
            if label:
                b.setAccessibleName(label)
            bar.addWidget(b)
        head = QLabel("Tuesday, December 22, 2026")
        head.setStyleSheet("font-size:17px;font-weight:600")
        bar.addWidget(head)
        bar.addStretch(1)
        for name in ("Join with an ID", "Meet now", "Day", "Filter", "New event"):
            bar.addWidget(QPushButton(name))
        main.addLayout(bar)
        self.grid = QWidget()
        self.grid.setMinimumSize(700, self.HOUR * 8)
        main.addWidget(self.grid, 1)
        row.addLayout(main, 1)
        for i in range(8):
            hour = QLabel(_clock((16 + i) * 60), self.grid)
            hour.move(4, i * self.HOUR)
        self.events = [_Event(self, *e) for e in self.EVENTS]
        for e in self.events:
            top = (e.start_min - 16 * 60) * self.HOUR // 60
            e.setGeometry(80, top, 420, max(30, (e.end_min - e.start_min) * self.HOUR // 60))
        self.pane: QWidget | None = None  # the card, the menu or the event's page: one at a time
        self.dialog: QWidget | None = None
        self._told_focus: dict | None = None
        self._focus_timer = QTimer(self)
        self._focus_timer.timeout.connect(self._tell_focus)
        self._focus_timer.start(40)

    def _tell_focus(self) -> None:
        if self.text_focus() != self._told_focus:
            self.write_state()

    def text_focus(self) -> dict | None:
        """The text box that has the focus in this window (Windows cannot tell: a hidden window is never active)."""
        box = self.focusWidget()
        if not isinstance(box, QLineEdit) or not box.isVisible():
            return None
        at, ratio = box.mapToGlobal(QPoint(0, 0)), self.devicePixelRatioF() or 1.0
        origin, base = self.mapToGlobal(QPoint(0, 0)), self.screen().geometry().topLeft()
        x, y = (base.x() + (origin.x() - base.x()) * ratio + (at.x() - origin.x()) * ratio,
                base.y() + (origin.y() - base.y()) * ratio + (at.y() - origin.y()) * ratio)
        return {"name": box.accessibleName(), "value": box.text(),
                "rect": [round(x), round(y), round(box.width() * ratio), round(box.height() * ratio)]}

    # ---- what clicks do

    def _panel(self, x: int, y: int, w: int, h: int) -> tuple[QWidget, QVBoxLayout]:
        self.close_pane()
        pane = QWidget(self)
        pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        pane.setStyleSheet("background:#f9fafb;border:1px solid #6b7280")
        pane.setGeometry(max(0, min(self.width() - w, x)), max(0, min(min(self.height(), self.BOTTOM) - h, y)), w, h)
        return pane, QVBoxLayout(pane)

    def close_pane(self) -> None:
        if self.pane is not None:
            self.pane.hide()
            self.pane.deleteLater()
            self.pane = None

    def _shown(self, pane: QWidget) -> None:
        self.pane = pane
        pane.show()
        pane.raise_()

    def select(self, event: _Event | None) -> None:
        self.selected = event
        for e in self.events:
            e.refresh()

    def event_clicked(self, event: _Event) -> None:
        if self.editing is not None:
            self.end_rename(keep=True)
        if self.selected is event:  # the second click on a selected event: its title becomes a text box
            self.close_pane()
            self.renames += 1
            self.editing = _TitleBox(self, event)
            self.write_state()
            return
        self.select(event)
        event.setFocus()
        pane, lay = self._panel(event.mapTo(self, QPoint(0, 0)).x() + 430, event.mapTo(self, QPoint(0, 0)).y() - 60, 250, 170)
        for text in (event.title, "Tuesday, December 22, 2026", event.times()):
            lay.addWidget(QLabel(text))
        buttons = QHBoxLayout()
        for name, fn in (("Edit", lambda: self.open_event(event)), ("...", lambda: self.event_menu(event))):
            b = QPushButton(name)
            b.setAccessibleName("More options" if name == "..." else name)
            b.clicked.connect(fn)
            buttons.addWidget(b)
        lay.addLayout(buttons)
        self._shown(pane)
        self.write_state()

    def end_rename(self, keep: bool) -> None:
        box, self.editing = self.editing, None
        if box is None:
            return
        if keep:
            box.event_.title = box.text()
        box.hide()
        box.deleteLater()
        box.event_.refresh()
        box.event_.setFocus()
        self.write_state()

    def escape(self) -> None:
        self.close_pane()
        self.select(None)

    def show_menu(self, event: _Event, names: list[str]) -> None:
        at = event.mapTo(self, QPoint(150, 24))
        pane, lay = self._panel(at.x(), at.y(), 190, self.MENU_ROW * len(names) + 16)
        for name in names:
            b = QPushButton(name)
            b.setStyleSheet("text-align:left;border:none")
            b.clicked.connect({"Open": lambda: self.open_event(event), "Delete": lambda: self.ask_delete(event)}.get(
                name, self.close_pane))
            lay.addWidget(b)
        self._shown(pane)

    def event_menu(self, event: _Event) -> None:
        self.end_rename(keep=True)
        self.select(event)
        self.show_menu(event, ["Open", "Duplicate", "Categorize", "Show as", "Private", "Delete"])

    def open_event(self, event: _Event) -> None:
        self.end_rename(keep=True)
        self.opened += 1
        self.select(event)
        pane, lay = self._panel(90, 10, self.width() - 110, self.height() - 30)
        buttons = QHBoxLayout()
        for name, fn in (("Save", self.close_pane), ("Discard changes", self.close_pane), ("Busy", None),
                         ("Categorize", None), ("Response options", None), ("Delete", lambda: self.ask_delete(event)),
                         ("Close", self.close_pane)):
            b = QPushButton(name)
            if fn is not None:
                b.clicked.connect(fn)
            buttons.addWidget(b)
        lay.addLayout(buttons)
        for label, value in (("Title", event.title), ("Start time", _clock(event.start_min)), ("End time", _clock(event.end_min))):
            lay.addWidget(QLabel(label))
            box = QLineEdit(value)
            box.setAccessibleName(label)
            lay.addWidget(box)
        lay.addStretch(1)
        self._shown(pane)
        self.write_state()

    def ask_delete(self, event: _Event) -> None:
        if self.dialog is not None:
            return
        self.close_pane()
        self.dialogs += 1
        self.dialog = d = QWidget(self)
        d.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        d.setStyleSheet("background:#ffffff;border:2px solid #111827")
        d.setGeometry(self.width() // 2 - 190, self.height() // 2 - 80, 380, 160)
        lay = QVBoxLayout(d)
        lay.addWidget(QLabel("Delete event?"))
        lay.addWidget(QLabel("This event will be removed from your calendar."))
        buttons = QHBoxLayout()
        yes, no = QPushButton("Delete"), QPushButton("Don't delete")
        yes.clicked.connect(lambda: self.answered(event, True))
        no.clicked.connect(lambda: self.answered(event, False))
        buttons.addWidget(yes)
        buttons.addWidget(no)
        lay.addLayout(buttons)
        d.show()
        d.raise_()
        self.write_state()

    def answered(self, event: _Event, yes: bool) -> None:
        if self.dialog is not None:
            self.dialog.hide()
            self.dialog.deleteLater()
            self.dialog = None
        if yes:
            self.deleted.append(event.title)
            self.events.remove(event)
            event.hide()
            event.deleteLater()
        self.select(None)
        self.write_state()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.escape()
        elif e.key() == Qt.Key.Key_Delete and self.selected is not None:
            self.ask_delete(self.selected)

    def state(self) -> dict:
        self._told_focus = self.text_focus()
        return {"events": [e.title for e in self.events], "deleted": self.deleted, "renames": self.renames,
                "dialogs": self.dialogs, "opened": self.opened, "focus": self._told_focus}


class ButtonCalendarApp(CalendarApp):
    """The same calendar with events that are plain buttons, as in Teams: every way of clicking one twice renames it."""

    task = "calendar_buttons"
    CHECKABLE = False
    MENU_ROW, BOTTOM = 42, 620  # its menu shows whole, also on a small screen


APPS: dict[str, type[BenchWindow]] = {cls.task: cls for cls in (
    ReorderApp, SliderApp, CanvasApp, FormApp, SplitterApp, MenuApp, ChartApp, SeekApp, CalendarApp, ButtonCalendarApp)}


def main(argv: list[str] | None = None) -> int:
    from .form_apps import FORM_APPS
    from .press_apps import PRESS_APPS

    apps = {**APPS, **PRESS_APPS, **FORM_APPS}
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, choices=sorted(apps))
    ap.add_argument("--state", required=True)
    ap.add_argument("--lifetime", type=float, default=300.0)
    args = ap.parse_args(argv)
    app = QApplication(sys.argv[:1])
    adapter = MessageAdapter()
    app.installNativeEventFilter(adapter)
    win = apps[args.task](args.state)
    win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    win.show()
    win.write_state()
    started = time.monotonic()

    def tick() -> None:
        if os.path.exists(args.state + ".quit") or time.monotonic() - started > args.lifetime:
            app.quit()

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(200)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
