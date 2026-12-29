"""How the Mac window looks: its colours, typefaces, icons and the controls it is made of.

Sizes are in pixels on purpose. A point is one pixel on a Mac and a third more on Windows, so sizes in points that look
right in a picture made on Windows come out a quarter too small on the Mac itself.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEvent, QEventLoop, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QTextDocument, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QScrollArea,
    QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from ..ui.i18n import tr
from ..ui.theme import DARK, LIGHT, R_CONTROL, TAJAWAL, Palette, load_fonts
from .labels import own, shown

BODY, SMALL, LARGE, TITLE = 14, 12.5, 15, 24  # px


@dataclass(frozen=True)
class Look:
    """The window's colours. Every text colour here is at least 4.5:1 on every surface it is used on."""

    dark: bool
    top: str  # the window, from its top...
    bottom: str  # ...to its bottom
    panel: str  # fields, cards, menus
    raised: str  # a button on the window or on a panel
    hover: str
    line: str
    text: str
    muted: str
    accent: str  # orange words and icons
    ring: str  # keyboard focus
    fill: tuple[str, str]  # the main button
    fill_hover: tuple[str, str]
    on_fill: str
    stop: tuple[str, str]
    stop_hover: tuple[str, str]
    mine: str  # behind the user's words
    ok: str
    warn: str
    danger: str


LIGHT_LOOK = Look(
    False, "#FBFAF8", "#F3F1EC", "#FFFFFF", "#FFFFFF", "#EFEDE7", "#D9D6CE", "#15171A", "#4B5059", "#963210", "#C23F0C",
    ("#C23F0C", "#A93609"), ("#AE380A", "#932E07"), "#FFFFFF", ("#C43030", "#A52020"), ("#AF2828", "#8F1A1A"),
    "#F8E4DA", "#0B5E30", "#7A4800", "#A61B1B",
)
DARK_LOOK = Look(
    True, "#17191F", "#0F1115", "#1D2027", "#262A33", "#303540", "#363B47", "#ECEEF2", "#B4BAC5", "#FF8A5C", "#FF7038",
    ("#FF7038", "#FE5014"), ("#FF8250", "#FF6229"), "#0B0F1A", ("#C43030", "#A52020"), ("#D23B3B", "#B52828"),
    "#3A2A23", "#3DD68A", "#F5B341", "#FF8A8A",
)


def system_palette() -> Palette:
    app = QGuiApplication.instance()
    if app is not None and app.styleHints().colorScheme() == Qt.ColorScheme.Light:
        return LIGHT
    return DARK


def look() -> Look:
    return LIGHT_LOOK if system_palette() is LIGHT else DARK_LOOK


def prepare_fonts(app: QApplication) -> None:
    """Keep native macOS Latin typography and register Tajawal for Arabic."""
    font = QFont(app.font())
    font.setPixelSize(BODY)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if load_fonts():
        families = font.families()
        if TAJAWAL not in families:
            font.setFamilies([*families, TAJAWAL])
    app.setFont(font)


def _shade(pair: tuple[str, str]) -> str:
    return f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {pair[0]}, stop:1 {pair[1]})"


_drawn: TemporaryDirectory | None = None  # removed when Voxling ends


def _chevron(ink: Look) -> str:
    """The arrow of a list in the other windows, as a file: a stylesheet takes a picture from nowhere else."""
    global _drawn
    try:
        if _drawn is None:
            _drawn = TemporaryDirectory(prefix="voxling-look-", ignore_cleanup_errors=True)
        path = Path(_drawn.name) / f"chevron-{'dark' if ink.dark else 'light'}.png"
        if not path.exists():
            image = QImage(48, 48, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as p:
                draw_icon(p, "chevron", QRectF(0, 0, 48, 48), QColor(ink.muted), 4.5)
            image.save(str(path))
        return path.as_posix()
    except OSError:
        return ""


def _stylesheet(ink: Look) -> str:
    return f"""
QWidget {{ color: {ink.text}; font-size: {BODY}px; }}
QWidget#window {{ background: {_shade((ink.top, ink.bottom))}; }}
QDialog, QMessageBox {{ background: {ink.top}; }}
QScrollArea, QWidget#clear {{ background: transparent; border: none; }}
QLabel {{ background: transparent; }}
QDialog QWidget {{ font-size: 13px; }}
QLabel#brand {{ font-weight: 600; font-size: {LARGE}px; }}
QLabel#sub, QLabel#note {{ color: {ink.muted}; font-size: {SMALL}px; }}
QLabel#lead {{ color: {ink.muted}; font-size: {LARGE}px; }}
QLabel#title {{ font-size: {TITLE}px; font-weight: 600; }}
QLabel#heading {{ font-weight: 600; }}
QLabel#status {{ font-weight: 600; }}
QLabel#ok {{ color: {ink.ok}; font-weight: 600; }}
QLabel#problem {{ color: {ink.danger}; }}

QPushButton, QComboBox {{
    background: {ink.raised}; padding: 6px 14px; min-height: 20px;
    border-radius: 11px; border: 1px solid {ink.line};
}}
QPushButton:hover, QComboBox:hover {{ background: {ink.hover}; }}
QPushButton:pressed {{ background: {ink.line}; }}
QPushButton:focus, QComboBox:focus {{ border: 2px solid {ink.ring}; padding: 5px 13px; }}
QPushButton:disabled, QComboBox:disabled {{ color: {ink.muted}; background: transparent; }}
QDialog QPushButton, QDialog QComboBox {{ padding: 4px 12px; min-height: 18px; border-radius: 9px; }}
QDialog QPushButton:focus, QDialog QComboBox:focus {{ padding: 3px 11px; }}
QPushButton#primary {{ background: {_shade(ink.fill)}; color: {ink.on_fill}; border: none; padding: 7px 18px; font-weight: 600; }}
QPushButton#primary:hover {{ background: {_shade(ink.fill_hover)}; }}
QPushButton#primary:pressed {{ background: {ink.fill[1]}; }}
QPushButton#primary:focus {{ border: 2px solid {ink.text}; padding: 5px 16px; }}
QPushButton#primary:disabled {{ background: {ink.hover}; color: {ink.muted}; }}
QPushButton#stop {{ background: {_shade(ink.stop)}; color: #FFFFFF; border: none; padding: 7px 18px; font-weight: 600; }}
QPushButton#stop:hover {{ background: {_shade(ink.stop_hover)}; }}
QPushButton#stop:focus {{ border: 2px solid {ink.text}; padding: 5px 16px; }}
QPushButton#stop:disabled {{ background: {ink.hover}; color: {ink.muted}; }}
QPushButton[big="true"] {{ font-size: {LARGE}px; min-height: 28px; border-radius: 14px; padding: 7px 24px; }}
QPushButton[big="true"]:focus {{ padding: 5px 22px; }}
QPushButton#ghost {{ background: transparent; border: 1px solid transparent; color: {ink.muted}; padding: 5px 10px; }}
QPushButton#ghost:hover {{ background: {ink.hover}; color: {ink.text}; }}
QPushButton#ghost:focus {{ border: 2px solid {ink.ring}; padding: 4px 9px; }}
QPushButton#ghost::menu-indicator {{ image: none; width: 0; }}
QPushButton#send {{ background: {_shade(ink.fill)}; border: none; border-radius: 17px; padding: 0;
    min-width: 34px; max-width: 34px; min-height: 34px; max-height: 34px; }}
QPushButton#send:hover {{ background: {_shade(ink.fill_hover)}; }}
QPushButton#send:focus {{ border: 2px solid {ink.text}; }}
QPushButton#send:disabled {{ background: {ink.hover}; }}
QPushButton#choice {{ text-align: left; border-radius: {R_CONTROL}px; padding: 0; }}
QPushButton#maker {{ background: transparent; }}
QPushButton#maker:hover {{ background: {ink.hover}; }}
QPushButton#maker:checked {{ background: {ink.raised}; border: 2px solid {ink.ring}; font-weight: 600; padding: 5px 13px; }}
QPushButton#maker:focus {{ border: 2px solid {ink.text}; padding: 5px 13px; }}

QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox {{
    border: 1px solid {ink.line}; border-radius: 11px; background: {ink.panel}; padding: 7px 12px;
    selection-background-color: {ink.fill[0]}; selection-color: {ink.on_fill};
}}
QLineEdit {{ min-height: 20px; lineedit-password-character: 8226; }}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{ border: 2px solid {ink.ring}; padding: 6px 11px; }}
QLineEdit:disabled {{ color: {ink.muted}; }}
QAbstractSpinBox {{ padding: 5px 10px; min-height: 20px; }}
QAbstractSpinBox:focus {{ border: 2px solid {ink.ring}; padding: 4px 9px; }}
QAbstractSpinBox QLineEdit, QAbstractSpinBox QLineEdit:focus {{ border: none; background: transparent; padding: 0; }}
QFrame#composer {{ background: {ink.panel}; border: 1px solid {ink.line}; border-radius: 18px; }}
QFrame#composer[active="true"] {{ border: 1px solid {ink.ring}; }}
QFrame#composer QLineEdit, QFrame#composer QLineEdit:focus {{
    border: none; background: transparent; padding: 6px 4px; font-size: {LARGE}px; min-height: 24px;
}}
QFrame#card {{ background: {ink.panel}; border: 1px solid {ink.line}; border-radius: 18px; }}
QFrame#mine {{ background: {ink.mine}; border: none; border-radius: 14px; }}
QFrame#trouble {{ background: {ink.panel}; border: 1px solid {ink.line}; border-radius: 14px; }}
QTextEdit#words, QTextEdit#words:focus {{ background: transparent; border: none; padding: 0; font-size: {LARGE}px; }}
QTextEdit#quiet, QTextEdit#quiet:focus {{ background: transparent; border: none; padding: 0; color: {ink.muted}; }}

QCheckBox {{ spacing: 8px; padding: 4px 0; }}
QCheckBox:disabled {{ color: {ink.muted}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 6px; border: 1px solid {ink.muted}; }}
QCheckBox::indicator:checked {{ background: {ink.fill[0]}; border: 2px solid {ink.on_fill}; }}
QCheckBox::indicator:focus {{ border-color: {ink.ring}; }}
QCheckBox::indicator:disabled {{ border-color: {ink.line}; }}
QComboBox::drop-down {{ border: none; background: transparent; width: 26px; }}
QComboBox::down-arrow {{ image: url("{_chevron(ink)}"); width: 16px; height: 16px; }}
QComboBox QAbstractItemView {{
    background: {ink.panel}; border: 1px solid {ink.line};
    selection-background-color: {ink.hover}; selection-color: {ink.text};
}}
QMenu {{ background: {ink.panel}; border: 1px solid {ink.line}; border-radius: 12px; padding: 6px; }}
QMenu::item {{ padding: 7px 28px 7px 12px; border-radius: 7px; }}
QMenu::item:selected {{ background: {ink.hover}; }}
QMenu::item:disabled {{ color: {ink.muted}; }}
QMenu::item:checked {{ font-weight: 600; color: {ink.accent}; }}
QMenu::indicator {{ width: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {ink.line}; border-radius: 3px; min-height: 32px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QToolTip {{ background: {ink.panel}; color: {ink.text}; border: 1px solid {ink.line}; padding: 4px 8px; }}
*[script="arabic"] {{ font-family: "{TAJAWAL}"; }}
"""


def window_style(arabic: bool = False) -> str:
    """The stylesheet for the desktop's current colour scheme. An Arabic window is in Tajawal throughout."""
    return _stylesheet(look()) + (f'\nQWidget {{ font-family: "{TAJAWAL}"; }}' if arabic else "")


# --------------------------------------------------------------------------- icons


def draw_icon(p: QPainter, name: str, rect: QRectF, ink: QColor, width: float = 1.6) -> None:
    """A line icon, drawn on a grid of 20 by 20."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(rect.width() / 20, rect.height() / 20)
    p.setPen(QPen(ink, width * 20 / max(1.0, rect.width()), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()

    def line(*points):
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)

    if name == "send":
        line((10, 16), (10, 4))
        line((5, 9), (10, 4), (15, 9))
    elif name == "mic":
        path.addRoundedRect(QRectF(7.2, 2.5, 5.6, 9.5), 2.8, 2.8)
        path.moveTo(4.5, 9.5)
        path.arcTo(QRectF(4.5, 4, 11, 11), 180, 180)
        line((10, 15), (10, 17.5))
    elif name == "stop":
        p.setBrush(ink)
        path.addRoundedRect(QRectF(5.5, 5.5, 9, 9), 1.5, 1.5)
    elif name == "chevron":
        line((6, 8), (10, 12), (14, 8))
    elif name == "check":
        line((4.5, 10.5), (8.5, 14.5), (15.5, 6))
    elif name == "close":
        line((6, 6), (14, 14))
        line((14, 6), (6, 14))
    elif name == "lock":
        path.addRoundedRect(QRectF(4.5, 9, 11, 7.5), 2, 2)
        path.moveTo(6.8, 9)
        path.lineTo(6.8, 6.7)
        path.arcTo(QRectF(6.8, 3.5, 6.4, 6.4), 180, -180)
        path.lineTo(13.2, 9)
    elif name == "out":  # leaves the Mac
        path.addRoundedRect(QRectF(3.5, 6.5, 10, 10), 2.4, 2.4)
        line((9, 11), (16.5, 3.5))
        line((11.5, 3.5), (16.5, 3.5), (16.5, 8.5))
    elif name == "alert":
        path.addEllipse(QRectF(2.5, 2.5, 15, 15))
        line((10, 6.3), (10, 10.6))
        line((10, 13.5), (10, 13.6))
    elif name == "screen":
        path.addRoundedRect(QRectF(2.5, 3.5, 15, 10), 2, 2)
        line((7, 17), (13, 17))
    elif name == "picture":
        path.addRoundedRect(QRectF(2.5, 4, 15, 12), 2.4, 2.4)
        path.addEllipse(QRectF(5.6, 6.8, 2.6, 2.6))
        line((3.5, 14.5), (8.3, 11), (10.6, 12.8), (13.6, 9.6), (17, 12.8))
    elif name == "hand":  # Accessibility: help for the user, inside a circle
        path.addEllipse(QRectF(2.5, 2.5, 15, 15))
        path.addEllipse(QRectF(9.2, 5.1, 1.6, 1.6))
        line((6, 8.6), (10, 9.4), (14, 8.6))
        line((10, 9.4), (10, 11.6))
        line((7.8, 15), (10, 11.6), (12.2, 15))
    elif name == "key":
        path.addEllipse(QRectF(3, 8, 7.4, 7.4))
        line((9.4, 9.2), (16, 3.5))
        line((13.4, 5.8), (15.6, 8.2))
    elif name == "mail":
        path.addRoundedRect(QRectF(2.5, 4.5, 15, 11), 2.2, 2.2)
        line((3.4, 6), (10, 11), (16.6, 6))
    p.drawPath(path)
    p.restore()


def icon(name: str, ink: str, size: int = 18, off: str | None = None, pad: int = 0) -> QIcon:
    """``pad``: room on both sides, between the icon and the words of a button."""
    made = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, ink), (QIcon.Mode.Disabled, off or ink)):
        image = QPixmap((size + 2 * pad) * 3, size * 3)
        image.setDevicePixelRatio(3)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as p:
            draw_icon(p, name, QRectF(pad, 0, size, size), QColor(tint), 1.7)
        made.addPixmap(image, mode)
    return made


class Roomy(QObject):
    """Makes a dialog as tall as its sentences need at its width. Qt measures them on one long line, and then the last
    lines of a longer language or a larger typeface are cut off."""

    def __init__(self, dialog: QWidget):
        super().__init__(dialog)
        dialog.installEventFilter(self)

    def eventFilter(self, dialog, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            form = dialog.layout()
            if form is not None and form.hasHeightForWidth():
                need = form.totalHeightForWidth(dialog.width())
                screen = dialog.screen()
                if screen is not None:
                    need = min(need, max(screen.availableGeometry().height() - 40, form.totalMinimumSize().height()))
                if dialog.minimumHeight() != need:
                    dialog.setMinimumHeight(need)
        return False


class Icon(QWidget):
    """An icon beside a sentence. It says nothing the sentence does not."""

    def __init__(self, name: str, tint: str = "muted", size: int = 18):
        super().__init__()
        self.name, self.tint = name, tint
        self.setFixedSize(size, size)

    def show_as(self, name: str, tint: str | None = None) -> None:
        self.name, self.tint = name, tint or self.tint
        self.update()

    def paintEvent(self, _event):
        with QPainter(self) as p:
            draw_icon(p, self.name, QRectF(self.rect()), QColor(getattr(look(), self.tint)), 1.5)


# --------------------------------------------------------------------------- pieces


def label(text: str = "", kind: str = "note") -> QLabel:
    item = QLabel(text)
    item.setObjectName(kind)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    return item


def button(text, callback, primary=False, kind=""):
    item = QPushButton(text)
    if primary or kind:
        item.setObjectName(kind or "primary")
    item.clicked.connect(callback)
    return item


def _ring(p: QPainter, rect: QRectF, radius: float, ink: Look) -> None:
    p.setPen(QPen(QColor(ink.ring), 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)


class Picker(QComboBox):
    """A choice in one quiet line: what it is about, what is chosen, and a menu under it."""

    def __init__(self, caption: str = ""):
        super().__init__()
        self._caption = caption
        self._menu: QMenu | None = None
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.currentIndexChanged.connect(lambda _: self.updateGeometry())

    def set_caption(self, text: str) -> None:
        self._caption = text
        self.updateGeometry()
        self.update()

    def _widths(self) -> tuple[int, int]:
        fm = QFontMetrics(self.font())
        return (fm.horizontalAdvance(self._caption) + 6 if self._caption else 0), fm.horizontalAdvance(self.currentText())

    def sizeHint(self) -> QSize:
        return QSize(sum(self._widths()) + 10 + 24, 32)

    minimumSizeHint = sizeHint

    def wheelEvent(self, event):
        event.ignore()  # scrolling past a choice must not change it

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.showPopup()
        else:
            super().keyPressEvent(event)

    def showPopup(self):
        menu = QMenu(self)
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        for i in range(self.count()):
            action = menu.addAction(self.itemText(i))
            action.setCheckable(True)
            action.setChecked(i == self.currentIndex())
            action.triggered.connect(lambda _=False, i=i: self.setCurrentIndex(i))
        menu.setActiveAction(menu.actions()[self.currentIndex()])
        menu.aboutToHide.connect(menu.deleteLater)
        corner = self.rect().bottomLeft()
        if self.isRightToLeft():
            corner = self.rect().bottomRight()
            corner.setX(corner.x() - menu.sizeHint().width())
        self._menu = menu
        menu.popup(self.mapToGlobal(corner))

    def hidePopup(self):
        pass  # the menu closes itself

    def paintEvent(self, _event):
        ink = look()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            box = QRectF(self.rect())
            if self.underMouse() and self.isEnabled():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ink.hover))
                p.drawRoundedRect(box, 9, 9)
            if self.hasFocus():
                _ring(p, box, 9, ink)
            caption, value = self._widths()
            rtl = self.isRightToLeft()
            x = 10.0
            for text, width, tint in ((self._caption, caption, ink.muted),
                                      (self.currentText(), value, ink.text if self.isEnabled() else ink.muted)):
                if text:
                    p.setPen(QColor(tint))
                    at = box.width() - x - width if rtl else x
                    p.drawText(QRectF(at, 0, width + 1, box.height()),
                               int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
                                   | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)), text)
                x += width
            at = box.width() - x - 18 if rtl else x + 2
            draw_icon(p, "chevron", QRectF(at, box.center().y() - 7, 16, 16), QColor(ink.muted), 1.5)


class Switch(QCheckBox):
    """On or off, seen at a glance: the display is shared, or it is not."""

    def sizeHint(self) -> QSize:
        return QSize(QFontMetrics(self.font()).horizontalAdvance(self.text()) + 10 + 32 + 8 + 10, 32)

    minimumSizeHint = sizeHint

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _event):
        ink = look()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            box = QRectF(self.rect())
            if self.underMouse() and self.isEnabled():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ink.hover))
                p.drawRoundedRect(box, 9, 9)
            if self.hasFocus():
                _ring(p, box, 9, ink)
            rtl, on = self.isRightToLeft(), self.isChecked()
            track = QRectF(box.width() - 42 if rtl else 10, box.center().y() - 9, 32, 18)
            p.setPen(Qt.PenStyle.NoPen if on else QPen(QColor(ink.muted), 1.3))
            p.setBrush(QColor(ink.fill[0]) if on else Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(0.7, 0.7, -0.7, -0.7), 9, 9)
            right = on != rtl
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.on_fill if on else ink.muted))
            p.drawEllipse(QPointF(track.right() - 9 if right else track.left() + 9, track.center().y()), 5.6, 5.6)
            p.setPen(QColor(ink.text if self.isEnabled() else ink.muted))
            words = box.adjusted(10, 0, -50, 0) if rtl else box.adjusted(50, 0, -8, 0)
            p.drawText(words, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignAbsolute
                                  | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)), self.text())


class Flow(QWidget):
    """Buttons side by side in the middle, on a second line when a language needs more room."""

    def __init__(self, gap: int = 8):
        super().__init__()
        self.setObjectName("clear")
        self._gap, self._items = gap, []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add(self, item: QWidget) -> None:
        item.setParent(self)
        self._items.append(item)

    def _rows(self, width: int):
        rows, used = [[]], 0
        for item in self._items:
            if item.isHidden():
                continue
            w = item.sizeHint().width()
            if rows[-1] and used + w > width:
                rows.append([])
                used = 0
            rows[-1].append(item)
            used += w + self._gap
        return rows

    def arrange(self) -> None:
        top = 0
        for row in self._rows(self.width()):
            if not row:
                continue
            sizes = [item.sizeHint() for item in row]
            x = (self.width() - sum(s.width() for s in sizes) - self._gap * (len(row) - 1)) // 2
            for item, size in zip(reversed(row) if self.isRightToLeft() else row,
                                  reversed(sizes) if self.isRightToLeft() else sizes):
                item.setGeometry(x, top, size.width(), size.height())
                x += size.width() + self._gap
            top += max(s.height() for s in sizes) + self._gap
        self.setFixedHeight(max(0, top - self._gap))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def event(self, event):
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.LayoutDirectionChange):
            self.arrange()
        return super().event(event)


_MARKDOWN = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML
_PICTURE = re.compile(r"!\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])?")


class Words(QTextEdit):
    """Text to read, select and copy: as tall as it needs, each paragraph in the direction of its own language."""

    def __init__(self, kind: str = "words"):
        super().__init__(readOnly=True)
        self.setObjectName(kind)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.document().setDocumentMargin(0)
        self.viewport().setAutoFillBackground(False)
        self._shown = ""  # the Markdown on show

    def set_words(self, text: str, rich: bool = False) -> None:
        """``rich``: Markdown, as a model writes it. No HTML, no pictures and nothing to click in it."""
        if rich:
            if text != self._shown:
                self._shown = text
                self._script(text)
                self.document().setDefaultFont(self.font())
                self.document().setMarkdown(_PICTURE.sub(r"\1", text), _MARKDOWN)
                self._drop_pictures()
        elif text != self.toPlainText() or self._shown:
            self._shown = ""
            self._script(text)
            self.setPlainText(text)

    def loadResource(self, _kind, _name):
        """Nothing is fetched or read for an answer, whatever its Markdown asks for."""
        return None

    def _drop_pictures(self) -> None:
        cursor = self.document().find("\ufffc")
        while not cursor.isNull():
            cursor.removeSelectedText()
            cursor = self.document().find("\ufffc")

    def _script(self, text: str) -> None:
        arabic = any("\u0600" <= c <= "\u06ff" for c in text)
        if bool(self.property("script")) != arabic:
            self.setProperty("script", "arabic" if arabic else None)
            self.style().unpolish(self)
            self.style().polish(self)

    def fit(self, limit: int) -> int:
        """Take the width the text needs, at most ``limit``; returns it."""
        self.ensurePolished()
        doc = self.document()
        doc.setDefaultFont(self.font())
        doc.setTextWidth(-1)
        width = max(1, min(limit, int(doc.idealWidth()) + 2))
        doc.setTextWidth(width)
        self.setFixedSize(width, int(doc.size().height()) + 1)
        return width

    def wheelEvent(self, event):
        event.ignore()


class Choice(QPushButton):
    """A button that says what it means: an icon, a name and a sentence, as tall as they need."""

    def __init__(self, name: str, title: str, more: str, callback):
        super().__init__()
        self.setObjectName("choice")
        self.setAccessibleName(title)
        self.setAccessibleDescription(more)
        self.clicked.connect(callback)
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 14, 18, 14)
        row.setSpacing(16)
        row.addWidget(Icon(name, "accent", 26))
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(label(title, "heading"))
        words.addWidget(label(more, "note"))
        row.addLayout(words, 1)
        for item in self.findChildren(QWidget):
            item.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def sizeHint(self) -> QSize:
        width = max(self.width(), 300)
        return QSize(width, max(68, self.layout().heightForWidth(width)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMinimumHeight(max(68, self.layout().heightForWidth(self.width())))


# --------------------------------------------------------------------------- the conversation


class _Turn(QWidget):
    """What one side said, or what went wrong and the buttons that help."""

    def __init__(self, kind: str):
        super().__init__()
        self.setObjectName("clear")
        self.kind = kind
        self.source, self.heading_source, self.said = "", "", False  # said: words of a person or a model, never translated
        self.rich = False  # ... in Markdown
        self.actions: list[tuple[str, object]] = []
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(5)
        self.who = label("", "sub")
        self.frame = QFrame()
        self.frame.setObjectName({"you": "mine", "problem": "trouble"}.get(kind, "clear"))
        self.inside = QVBoxLayout(self.frame)
        self.heading = label("", "heading")
        self.heading.hide()
        self.words = Words()
        self.row = QHBoxLayout()
        self.row.setSpacing(8)
        side = Qt.AlignmentFlag.AlignTrailing if kind == "you" else Qt.AlignmentFlag.AlignLeading
        self._side = side
        if kind == "problem":
            self.inside.setContentsMargins(16, 14, 16, 14)
            self.inside.setSpacing(8)
            top = QHBoxLayout()
            top.setSpacing(10)
            self.mark = Icon("alert", "warn", 20)
            top.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
            top.addWidget(self.heading, 1)
            self.inside.addLayout(top)
            self.inside.addWidget(self.words)
            self.inside.addLayout(self.row)
            self.who.hide()
            whole.addWidget(self.frame)
        else:
            pad = (14, 9, 14, 9) if kind == "you" else (0, 0, 0, 0)
            self.inside.setContentsMargins(*pad)
            self.inside.addWidget(self.words)
            whole.addWidget(self.who, 0, side)
            whole.addWidget(self.frame, 0, side)
        self.retranslate()

    def set(self, text: str, *, heading: str = "", said: bool = False, rich: bool = False) -> None:
        self.source, self.heading_source, self.said, self.rich = text, heading, said, rich
        self.retranslate()

    def set_actions(self, actions) -> None:
        for name, callback in actions:
            item = button("", lambda _=False, callback=callback: callback())
            self.actions.append((name, item))
            self.row.addWidget(item)
        self.row.addStretch()
        self.retranslate()

    def retranslate(self) -> None:
        self.who.setText(shown(own("You")) if self.kind == "you" else "Voxling")
        self.words.set_words(self.source if self.said else shown(self.source), self.rich)
        self.words.setVisible(bool(self.source))
        self.words.setAccessibleName(tr("Voxling response") if self.kind != "you" else self.who.text())
        self.heading.setText(shown(self.heading_source))
        self.heading.setVisible(bool(self.heading_source))
        for name, item in self.actions:
            item.setText(shown(name))

    def fit(self, width: int) -> None:
        room = width - 32 if self.kind == "problem" else round(width * 0.8) - 28 if self.kind == "you" else width
        self.words.fit(max(80, room))


class Conversation(QScrollArea):
    """What was said, the newest at the bottom. ``toPlainText`` is Voxling's latest words, without the rest."""

    cleared = Signal()

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setAutoFillBackground(False)
        page = QWidget()
        page.setObjectName("clear")
        self._column = QVBoxLayout(page)
        self._column.setContentsMargins(0, 8, 14, 12)
        self._column.setSpacing(18)
        self._column.addStretch(1)
        self.setWidget(page)
        self._turns: list[QWidget] = []
        self._reply: _Turn | None = None
        self._mine: _Turn | None = None
        self._line: _Turn | None = None  # what Voxling is saying aloud
        self._waiting = label("", "note")
        self._waiting.hide()
        self.forget = button("", self.cleared.emit, kind="ghost")
        self.forget.hide()
        last = QVBoxLayout()
        last.setSpacing(6)
        last.addWidget(self._waiting)
        last.addWidget(self.forget, 0, Qt.AlignmentFlag.AlignLeading)
        self._column.addLayout(last)
        self._follow = True
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: bar.setValue(high) if self._follow else None)
        bar.valueChanged.connect(self._scrolled)

    def _scrolled(self, value: int) -> None:
        self._follow = value >= self.verticalScrollBar().maximum() - 24

    def _add(self, item: QWidget) -> None:
        self._turns.append(item)
        self._column.insertWidget(self._column.count() - 1, item)
        self._follow = True
        item.show()

    def _fit(self, item: QWidget) -> None:
        if isinstance(item, _Turn):
            item.fit(self.viewport().width() - 14)

    # ---- what is said

    def ask(self, text: str) -> None:
        """The user's words; what comes next answers them."""
        self._reply = None
        self._mine = _Turn("you")
        self._mine.set(text, said=True)
        self._add(self._mine)
        self._fit(self._mine)

    def correct(self, text: str) -> None:
        """The same words of the user, heard further or better."""
        if self._mine is None:
            self.ask(text)
            return
        self._mine.set(text, said=True)
        self._fit(self._mine)

    def take_back(self) -> None:
        """Those were not the user's words."""
        if self._mine is not None:
            self._drop(self._mine)
            self._mine = None

    def begin_line(self) -> None:
        """Voxling begins to say something new."""
        self._line = None

    def speak(self, text: str) -> None:
        """What Voxling has said of its line so far. The line stays one, also when the user speaks in between."""
        if self._line is None or self._line not in self._turns:
            self._reply = None
            self.say(text, said=True)
            self._line = self._reply
        else:
            self._line.set(text, said=True)
            self._fit(self._line)

    def note(self, text: str) -> None:
        """What an approved request did, in Voxling's own words, apart from what the assistant says about it."""
        self._reply = None
        self.say(text)
        self._reply = None

    def say(self, text: str, *, heading: str = "", problem: bool = False, actions=(), said: bool = False,
            rich: bool = False) -> None:
        kind = "problem" if problem else "voxling"
        if self._reply is not None and (self._reply.kind != kind or problem):
            if self._reply.kind == "problem":  # settled, or replaced by the newer one
                self._drop(self._reply)
            self._reply = None
        if self._reply is None:
            self._reply = _Turn(kind)
            self._add(self._reply)
        self._reply.set(text, heading=heading, said=said, rich=rich)
        if actions:
            self._reply.set_actions(actions)
        self._fit(self._reply)

    def setPlainText(self, text: str) -> None:
        """Voxling's words exactly as they are: an answer, or something already translated."""
        self.say(text, said=True)

    def setMarkdown(self, text: str) -> None:
        """A model's written answer: bold words, lists and code as they are meant."""
        self.say(text, said=True, rich=True)

    def toPlainText(self) -> str:
        return self._reply.words.toPlainText() if self._reply is not None else ""

    def picture(self, image: QImage, *, mine: bool = False) -> None:
        shape = QLabel()
        shape.setAlignment(Qt.AlignmentFlag.AlignTrailing if mine else Qt.AlignmentFlag.AlignLeading)
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        soft = QPixmap(image.size())
        soft.fill(Qt.GlobalColor.transparent)
        with QPainter(soft) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(QRectF(image.rect()), 14, 14)
            p.setClipPath(path)
            p.drawImage(0, 0, image)
        shape.setPixmap(soft)
        self._add(shape)

    def clear(self) -> None:
        """The next words start a reply of their own."""
        self._reply = None

    def reset(self) -> None:
        for item in list(self._turns):
            self._drop(item)
        self._reply = self._mine = self._line = None
        self.set_waiting("")

    def _drop(self, item: QWidget) -> None:
        self._turns.remove(item)
        self._column.removeWidget(item)
        item.hide()
        item.deleteLater()

    def set_waiting(self, text: str) -> None:
        self._waiting.setText(text)
        self._waiting.setVisible(bool(text))

    def is_empty(self) -> bool:
        return not self._turns

    def retranslate(self) -> None:
        for item in self._turns:
            if isinstance(item, _Turn):
                item.retranslate()
                self._fit(item)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for item in self._turns:
            self._fit(item)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            QTimer.singleShot(0, self, self.retranslate)


# --------------------------------------------------------------------------- asking for a Yes


class Card(QFrame):
    """What Voxling is about to do, and whether it may. Only a press on Yes is a yes: Return, Esc, Stop and closing the
    window are all a No. It has the words of a ``QMessageBox`` so that both can be asked the same way."""

    answered = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self._answer = QMessageBox.StandardButton.No
        self._loop: QEventLoop | None = None
        self._then = None  # who gets the answer of a question that does not hold up the window
        form = QVBoxLayout(self)
        form.setContentsMargins(20, 18, 20, 16)
        form.setSpacing(10)
        self._text = label("", "heading")
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addWidget(self._text)
        self._area = QScrollArea()
        self._area.setWidgetResizable(True)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("clear")
        inner = QVBoxLayout(holder)
        inner.setContentsMargins(0, 0, 0, 0)
        self._details = Words("quiet")
        inner.addWidget(self._details)
        inner.addStretch()
        self._area.setWidget(holder)
        form.addWidget(self._area)
        row = QHBoxLayout()
        row.setSpacing(10)
        self._note = label("", "note")
        row.addWidget(self._note, 1)
        self._no = button("", self.reject)
        self._yes = button("", self._accept, True)
        for item in (self._no, self._yes):
            item.setMinimumWidth(92)
            row.addWidget(item)
        form.addLayout(row)
        self.hide()

    def ask(self, text: str, details: str = "", *, talks: bool = False) -> None:
        """Both already in the window's language. ``talks``: a conversation is on, where a spoken yes is one too."""
        self._text.setText(text)
        self._details.set_words(details)
        self._area.setVisible(bool(details))
        self._note.setText(shown(own("Say “yes” or press the button. The conversation goes on.") if talks else
                                 own("Nothing happens until you click Yes.")))
        self._no.setText(tr("No"))
        self._yes.setText(tr("Yes"))
        self.setAccessibleName(text)
        self._no.setAccessibleDescription(text)  # read aloud when the question comes up
        self._answer = QMessageBox.StandardButton.No

    def text(self) -> str:
        return self._text.text()

    def informativeText(self) -> str:
        return self._details.toPlainText()

    def detailedText(self) -> str:
        return ""

    def button(self, which) -> QPushButton:
        return self._yes if which == QMessageBox.StandardButton.Yes else self._no

    def defaultButton(self) -> QPushButton:
        return self._no

    def exec(self):
        """Show the question and wait. The rest of the window rests meanwhile."""
        self.show()
        self._fit()
        self._no.setFocus()
        self._loop = QEventLoop()
        self._loop.exec()
        self._loop = None
        self.hide()
        return self._answer

    def open(self, then) -> None:
        """Show the question and go on; ``then(yes)`` gets the button that was pressed."""
        self._then = then
        self.show()
        self._fit()
        self._no.setFocus()

    def take_back(self) -> None:
        """Hide a question nobody has to answer any more."""
        if self._then is not None:
            self._then = None
            self.hide()

    def _accept(self) -> None:
        self._close(QMessageBox.StandardButton.Yes)

    def reject(self) -> None:
        self._close(QMessageBox.StandardButton.No)

    def _close(self, answer) -> None:
        if self._loop is not None and self._loop.isRunning():
            self._answer = answer
            self._loop.quit()
        elif self._then is not None:
            then, self._then = self._then, None
            self.hide()
            then(answer == QMessageBox.StandardButton.Yes)

    def _fit(self) -> None:
        """The details as tall as they are, up to what the window has room for; then they scroll."""
        room = max(120, self._area.viewport().width() - 4)
        self._details.fit(room)
        whole = self._details.height()
        self._area.setFixedHeight(min(whole + 2, max(100, self.window().height() - 510)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._details.toPlainText():
            self._fit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.reject()
        else:
            super().keyPressEvent(event)
