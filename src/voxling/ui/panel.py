"""The Ask panel: a pane of glass that grows out of the orb.

Live is the main way in: one large button starts a conversation and ends it,
the conversation runs as captions above it, a meter follows the voice, and the
time and a calm "Ending in N s" line say what the conversation costs. Typing
still works in a smaller field below. The task card and the notices sit in
the same pane; how Voxling works (and the one-time question before it may use
the mouse) waits lower down, behind "How Voxling works", so nothing needs
choosing before the first conversation.

The pane grows with its content. On a screen with less room than that (a
laptop, or 125 % and 150 % scaling) the part in the middle scrolls (``fit_now``):
the header, the live button with End, Stop or Undo and the request box keep
their place, tips and examples fold away, and the newest step or the result is
scrolled into view.

It opens just above the orb, at the bottom centre of the display the pointer is
on, and grows out of it. Esc, or clicking somewhere else, closes it unless it
is pinned.
"""
from __future__ import annotations

import math
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetricsF,
    QGuiApplication,
    QKeyEvent,
    QPainter,
    QPalette,
    QPen,
    QTextCursor,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import allow_all, branding, private, service, subscription
from . import glass, i18n, motion, theme
from . import shell_glass as SG
from . import shell_live as L
from .receipt_view import ReceiptCard, ReceiptView
from . import widgets as W
from .bridge import AppContext
from .help_window import FIRST_THINGS, TipBook, first_success_pending, mark_first_success
from .i18n import N_, tr

# Requests to try: the same three setup suggests (help_window.FIRST_THINGS). English here (tests
# compare them), shown and typed in the interface language.
EXAMPLES: tuple[str, ...] = FIRST_THINGS

PANEL_WIDTH = 440  # the visible pane, in logical px
SHADOW = glass.shadow_margin()  # transparent room around the pane for its shadow
EDGE_GAP = 12  # distance from the taskbar and the screen edge
# Where the orb rests: bottom centre of the work area, its bottom this far up,
# and the panel's pane stops this far above the orb.
ORB_SIZE = 56
ORB_BOTTOM_GAP = 24
ORB_PANEL_GAP = 16
ORB_CLEARANCE = ORB_BOTTOM_GAP + ORB_SIZE + ORB_PANEL_GAP
MAX_ASK_LINES = 4
MAX_STEPS_HEIGHT = 208
MAX_RECEIPT_HEIGHT = MAX_STEPS_HEIGHT  # a finished job's receipt, in the steps' place: the panel never grows for it
# When the panel is taller than the screen allows:
MIN_MIDDLE = 200  # with less room than this for a running job, "How Voxling works" folds away until it ends
MIN_PART = 120  # and with the ways of working open too, neither part gets less than this (if it needs it)
ROOM_BACK = 16  # this much spare room is needed before the folded parts come back, so nothing flips to and fro
FOLDED_TIPS = ("typed", "conversation")  # tips that can wait until the job is over (the others are about this job)
ESC_TIP_TIMES = 3  # how many finished tasks show the "Esc twice" reminder

_SETTINGS_PAGE = re.compile(r"Settings\s*(?:>|›|→|/|:)\s*(Your key|[A-Za-z]+)", re.IGNORECASE)
# Settings pages whose title is not their name capitalised.
_PAGE_BY_TITLE = {"your key": ("models", "Your key"), "models": ("models", "Your key")}
_STATE_WORDS = {
    "listening": N_("Listening"),  # tr: a one-word state beside the name Voxling at the top of the panel
    "thinking": N_("Thinking"),  # tr: a one-word state beside the name Voxling at the top of the panel
    "working": N_("Working"),  # tr: a one-word state beside the name Voxling at the top of the panel
    "paused": N_("Paused"),  # tr: a one-word state beside the name Voxling at the top of the panel
}


SHARE_ONE = N_("Share only this window: Voxling sees and acts only in the window you were working in")  # tr: tooltip of the eye button in the panel


def _lr(left: int, top: int, right: int, bottom: int) -> tuple[int, int, int, int]:
    """Contents margins with the leading side first: Qt does not mirror
    margins, so the two sides swap while the interface reads right to left."""
    return (right, top, left, bottom) if i18n.is_rtl() else (left, top, right, bottom)


def _own_direction(label, text: str) -> None:
    """The user's own words (a request, a transcript) keep their direction
    whatever the interface language is; anything else follows the interface.
    Arabic words are written in Tajawal in any interface language."""
    theme.mark_script(label, text or (label.text() if hasattr(label, "text") else ""))
    if text:
        label.setLayoutDirection(Qt.LayoutDirection.RightToLeft if SG.text_is_rtl(text)
                                 else Qt.LayoutDirection.LeftToRight)
    else:
        label.unsetLayoutDirection()


# --------------------------------------------------------------------------- placement (pure, testable)


def taskbar_edge(full: QRect, avail: QRect) -> str:
    """Which screen edge the taskbar takes: bottom | top | left | right | none."""
    gaps = {
        "bottom": full.bottom() - avail.bottom(),
        "top": avail.top() - full.top(),
        "left": avail.left() - full.left(),
        "right": full.right() - avail.right(),
    }
    edge, size = max(gaps.items(), key=lambda kv: kv[1])
    return edge if size > 0 else "none"


def panel_origin(full: QRect, avail: QRect, size: QSize, where: str,
                 tray_on_left: bool = False) -> tuple[QPoint, str]:
    """Top-left of the panel window (shadow margin included) and the direction
    it grows when its height changes ("up" or "down").

    where="orb" (the default way it opens): just above the orb, at the bottom
    centre of the work area. where="tray": the corner of the work area nearest
    the notification area (``tray_on_left`` when Windows itself runs right to
    left and keeps it at the left end of a top or bottom taskbar; Voxling's own
    language does not move it). where="pointer": top-centre of the work area.
    """
    w, h = size.width(), size.height()
    if where == "orb":
        x = avail.x() + (avail.width() - w) // 2
        y = avail.y() + avail.height() - ORB_CLEARANCE - h + SHADOW
        y = max(y, avail.y() - SHADOW + EDGE_GAP)
        return QPoint(x, y), "up"
    if where == "pointer":
        x = avail.x() + (avail.width() - w) // 2
        y = avail.y() + max(24, int(avail.height() * 0.14)) - SHADOW
        return QPoint(x, y), "down"
    edge = taskbar_edge(full, avail)
    right = avail.x() + avail.width() - w + SHADOW - EDGE_GAP
    left = avail.x() - SHADOW + EDGE_GAP
    bottom = avail.y() + avail.height() - h + SHADOW - EDGE_GAP
    top = avail.y() - SHADOW + EDGE_GAP
    if edge == "top":
        return QPoint(left if tray_on_left else right, top), "down"
    if edge == "left":
        return QPoint(left, bottom), "up"
    if edge == "right":
        return QPoint(right, bottom), "up"
    return QPoint(left if tray_on_left else right, bottom), "up"


def windows_tray_on_left() -> bool:
    """Whether Windows shows its notification area at the left end of the
    taskbar (a right-to-left Windows). Decided by Windows, not by Voxling's language."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        # Its own prototypes: HWNDs are 64-bit, and ctypes' default int would cut them.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowExW.restype = wintypes.HWND
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        bar = user32.FindWindowW("Shell_TrayWnd", None)
        notify = user32.FindWindowExW(bar, None, "TrayNotifyWnd", None) if bar else None
        if not bar or not notify:
            return False
        a, b = wintypes.RECT(), wintypes.RECT()
        if not user32.GetWindowRect(bar, ctypes.byref(a)) or not user32.GetWindowRect(notify, ctypes.byref(b)):
            return False
        return (b.left + b.right) < (a.left + a.right)  # its centre is left of the taskbar's
    except Exception:
        return False


def orb_point(avail: QRect) -> QPoint:
    """The centre of the orb on a work area (global, logical px)."""
    return QPoint(avail.x() + avail.width() // 2, avail.y() + avail.height() - ORB_BOTTOM_GAP - ORB_SIZE // 2)


def settings_action(message: str, hint: str) -> tuple[str, str]:
    """('Open Settings > Your key', 'models') when a notice points at a settings
    page, ('Open History', 'history') for history, else ('', ''). It reads the
    English the rest of Voxling sends and returns English; ``action_label`` gives
    the words to show."""
    for text in (hint, message):
        m = _SETTINGS_PAGE.search(text or "")
        if m:
            page = m.group(1)
            key, title = _PAGE_BY_TITLE.get(page.lower(), (page.lower(), page.capitalize()))
            return f"Open Settings > {title}", key
    if re.search(r"\bsettings\b", hint or "", re.IGNORECASE):
        return "Open Settings", ""
    if re.search(r"\bhistory\b", hint or "", re.IGNORECASE):
        return "Open History", "history"
    return "", ""


def _page_title(key: str, fallback: str) -> str:
    """The name of a Settings page in the interface language."""
    try:
        from .settings import PAGES

        title = dict(PAGES).get(key, fallback)
    except Exception:
        title = fallback
    return tr(title)


def action_label(action: str, key: str = "") -> str:
    """The words on a notice's button for ``settings_action``'s (English)
    result, in the interface language."""
    if not action:
        return ""
    if action == "Open History":
        return tr("Open History")  # tr: a link under a message; opens the History window
    if action == "Open Settings":
        return tr("Open Settings")  # tr: a link under a message; opens the Settings window
    page = action.split(">", 1)[1].strip() if ">" in action else action
    return tr("Open Settings > {page}",  # tr: a link under a message; {page} is the name of a Settings page, e.g. Voice
              page=_page_title(key, page))


# --------------------------------------------------------------------------- the ask field


class AskEdit(QPlainTextEdit):
    """One line that grows to a few. Enter submits, Shift+Enter adds a line,
    Up and Down walk through recent requests. The caret is orange."""

    submitted = Signal(str)
    recall = Signal(int)  # -1 = older, +1 = newer

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ask")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTabChangesFocus(True)
        self.setAcceptDrops(False)
        SG.glass_scrollbars(self)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFont(theme.font(11))
        self.setCursorWidth(0)
        self.document().setDocumentMargin(3)
        # Right-to-left text (Arabic, Hebrew) lays out and aligns by itself.
        option = QTextOption()
        option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(option)
        self.setAccessibleName(tr("Ask Voxling"))
        self._placeholder_ink()
        self.textChanged.connect(self._align)
        self._align()
        # Arabic typed in any interface language is written in Tajawal (theme.arabic_rule).
        self.textChanged.connect(lambda: theme.mark_script(self, self.toPlainText()))
        self.textChanged.connect(self.fit)
        self.cursorPositionChanged.connect(self.viewport().update)
        self.fit()

    def _placeholder_ink(self) -> None:
        """The placeholder in the ink for secondary text on glass (4.5:1), not
        the half-transparent text colour a style sheet gives it."""
        want = SG.ink("muted")
        pal = self.palette()
        if pal.color(QPalette.ColorRole.PlaceholderText) != want:
            pal.setColor(QPalette.ColorRole.PlaceholderText, want)
            self.setPalette(pal)

    def _align(self) -> None:
        """The request sits on the side its own words start from (an Arabic
        request on the right, an English one on the left, whatever the
        interface language); an empty field follows the interface."""
        rtl = self.isRightToLeft()
        for ch in self.toPlainText():
            kind = unicodedata.bidirectional(ch)
            if kind in ("R", "AL"):
                rtl = True
                break
            if kind == "L":
                rtl = False
                break
        want = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignAbsolute
        option = self.document().defaultTextOption()
        if option.alignment() != want:
            option.setAlignment(want)
            self.document().setDefaultTextOption(option)

    def changeEvent(self, event) -> None:  # noqa: N802
        if SG.etype(event) in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._placeholder_ink()
        if SG.etype(event) == QEvent.Type.LayoutDirectionChange:
            self._align()
        super().changeEvent(event)

    def text(self) -> str:
        return self.toPlainText()

    def set_text(self, text: str) -> None:
        self.setPlainText(text)
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def visual_lines(self) -> int:
        """How many lines the text takes at the current width. Measured here,
        not read from the document, so it is right before the first paint."""
        doc = self.document()
        width = max(60.0, self.width() - 2 * doc.documentMargin() - 2)
        option = doc.defaultTextOption()
        lines = 0
        block = doc.begin()
        while block.isValid():
            layout = QTextLayout(block.text(), self.font())
            layout.setTextOption(option)
            layout.beginLayout()
            count = 0
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(width)
                count += 1
            layout.endLayout()
            lines += max(1, count)
            block = block.next()
        return max(1, lines)

    def fit(self) -> None:
        lines = self.visual_lines()
        shown = min(MAX_ASK_LINES, lines)
        h = shown * self.fontMetrics().lineSpacing() + 2 * self.document().documentMargin() + 2
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if lines > MAX_ASK_LINES else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        h = math.ceil(h)
        if h != self.height() or self.minimumHeight() != h:
            self.setFixedHeight(h)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.fit()

    def _on_first_line(self) -> bool:
        cursor = self.textCursor()
        return cursor.blockNumber() == 0 and cursor.block().layout().lineForTextPosition(cursor.positionInBlock()).lineNumber() <= 0

    def _on_last_line(self) -> bool:
        cursor = self.textCursor()
        block = cursor.block()
        if block.next().isValid():
            return False
        layout = block.layout()
        return layout.lineForTextPosition(cursor.positionInBlock()).lineNumber() >= layout.lineCount() - 1

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key, mods = event.key(), event.modifiers()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if mods & Qt.KeyboardModifier.ShiftModifier:
                self.insertPlainText("\n")
            else:
                self.submitted.emit(self.toPlainText())
            event.accept()
            return
        if key == Qt.Key.Key_Up and not mods and self._on_first_line():
            self.recall.emit(-1)
            event.accept()
            return
        if key == Qt.Key.Key_Down and not mods and self._on_last_line():
            self.recall.emit(1)
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            event.ignore()  # the panel closes
            return
        if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) and self.visual_lines() <= MAX_ASK_LINES:
            event.ignore()  # the panel scrolls what is above
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.hasFocus() and not self.isReadOnly():
            p = QPainter(self.viewport())
            r = QRectF(self.cursorRect())
            SG.paint_caret(p, r.left() + 0.5, r.top() + 1, max(12.0, r.height() - 2))


class _AskBox(QFrame):
    """The field's well: glass on glass, ringed in orange while you type."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("askbox")
        self.focused = False
        self.fx = SG.Fx(self, ring="never", space=False)
        self._focus = SG.Animator(self, lambda _v: self.update(), 0.0)

    def set_focused(self, on: bool) -> None:
        if on != self.focused:
            self.focused = on
            self._focus.to(1.0 if on else 0.0, theme.DUR_STATE)
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = SG.body_rect(self.rect())
        r = min(theme.R_CONTROL + 6, body.height() / 2)
        SG.paint_control(p, body, r, self.fx, kind="field")
        SG.paint_focus_ring(p, body, r, self._focus.value)


class PrivateChip(QWidget):  # noqa: D101 - AllowAllChip below shares its look
    """"Private" with a small shield, in Voxling orange, at the top of the panel while a private
    conversation is on. ``local``: it also stays on this PC."""

    H = 24
    GLYPH = "shield"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._local = False
        self.setFixedHeight(self.H)
        self.setAccessibleName(self.accessible_name())
        self._fit()

    def accessible_name(self) -> str:
        return tr("Private conversation")

    def text(self) -> str:
        if self._local:
            return tr("Private, this PC only")  # tr: a short tag at the top of the panel: a private conversation that stays on this PC
        return tr("Private")  # tr: a one-word tag at the top of the panel: this conversation is private

    def set_local(self, local: bool) -> None:
        self._local = bool(local)
        self._fit()
        self.update()

    def _fit(self) -> None:
        width = QFontMetricsF(theme.font(9.5, 600)).horizontalAdvance(self.text())
        self.setFixedWidth(int(math.ceil(width)) + 10 + 14 + 6 + 10)
        self.setToolTip(self.tip())

    def tip(self) -> str:
        return tr(private.LOCAL_LINE if self._local else private.CLOUD_LINE)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        accent = SG.ink("accent")
        fill = QColor(accent)
        fill.setAlphaF(0.14)
        line = QColor(accent)
        line.setAlphaF(0.45)
        p.setPen(QPen(line, 1.0))
        p.setBrush(fill)
        p.drawRoundedRect(body, body.height() / 2, body.height() / 2)
        rtl = self.isRightToLeft()
        g = 14.0
        gx = body.right() - 9 - g if rtl else body.left() + 9
        W.paint_glyph(p, self.GLYPH, QRectF(gx, body.center().y() - g / 2, g, g), accent, 1.6)
        p.setPen(accent)
        p.setFont(theme.font(9.5, 600))
        text = QRectF(body.left() + 10, body.top(), body.width() - 20 - g - 6, body.height())
        if not rtl:
            text.moveLeft(gx + g + 6)
        p.drawText(text, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeading), self.text())


class AllowAllChip(PrivateChip):
    """"Allow everything" with a lightning bolt, in Voxling orange, at the top of the panel while Voxling acts
    without asking first (``core.allow_all``). A click opens Settings > Safety, where it is turned off."""

    GLYPH = "bolt"
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def accessible_name(self) -> str:
        return tr("Allow everything is on")  # tr: read aloud by screen readers: the setting "Allow everything" is on

    def text(self) -> str:
        return tr("Allow everything")  # tr: a short tag at the top of the panel: the setting "Allow everything" is on; Voxling acts without asking

    def tip(self) -> str:
        return tr("Voxling acts without asking first. Money, passwords, personal data and security still ask. "
                  "Click to turn it off in Settings > Safety, or use the tray menu.")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _ElidingLabel(QLabel):
    """A one-line label that never widens the panel: text that does not fit
    ends in "…" and the whole of it is the tooltip. ``text()`` is the whole text."""

    def __init__(self, text: str = "", name: str = ""):
        super().__init__()
        if name:
            self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._full = ""
        self.setText(text)

    def text(self) -> str:  # noqa: D401 - the whole text, not the shortened one
        return self._full

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width()))
        if self.width() <= 0:
            shown = self._full
        super().setText(shown)
        self.setToolTip(self._full if shown != self._full else "")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if SG.etype(event) in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()


class _Scroller(QScrollArea):
    """A part of the panel that scrolls when the screen is too low for it, and otherwise looks
    like any other part: the cards in it keep their full width, because the scroll bar lies in the
    pane's margin beside it. A hairline marks the edge where the content goes on."""

    def __init__(self, inner: QWidget, parent: QWidget):
        super().__init__(parent)
        self.inner = inner
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        SG.glass_scrollbars(self)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Page Up and Page Down scroll it from the request box
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setWidget(inner)
        inner.setAutoFillBackground(False)  # setWidget turns it on
        self.viewport().setAutoFillBackground(False)
        self.follow = True  # keep the newest step or the result in view, until the user scrolls
        self._target = 0
        self.bar = SG.GlassScrollBar(Qt.Orientation.Vertical, parent)
        self.bar.hide()
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.viewport().installEventFilter(SG._ScrollWaker(self, self.bar))
        own = self.verticalScrollBar()
        own.rangeChanged.connect(self._sync)
        own.valueChanged.connect(self._sync)
        own.actionTriggered.connect(self._by_hand)  # the wheel
        self.bar.valueChanged.connect(own.setValue)
        self.bar.actionTriggered.connect(self._by_hand)  # a drag of the bar
        self._edges = _Edges(self)

    def _by_hand(self, _action: int) -> None:
        self.follow = False

    def _sync(self, *_a) -> None:
        own = self.verticalScrollBar()
        self.bar.blockSignals(True)
        self.bar.setRange(own.minimum(), own.maximum())
        self.bar.setPageStep(own.pageStep())
        self.bar.setSingleStep(own.singleStep())
        moved = self.bar.value() != own.value()
        self.bar.setValue(own.value())
        self.bar.blockSignals(False)
        self.bar.setVisible(own.maximum() > own.minimum() and not self.isHidden())
        if moved:
            self.bar.wake()
        self.bar.update()
        self._edges.update()

    def clipped(self) -> bool:
        return self.height() < self.inner.height()

    def set_view(self, content: int, view: int, target: int | None = None) -> None:
        """Show ``view`` px of ``content`` px, from ``target`` down (None: stay where it is)."""
        self.inner.setFixedHeight(max(0, content))
        self.setFixedHeight(max(0, view))
        if target is not None:
            self._target = max(0, min(target, content - view))
            self.settle()
            QTimer.singleShot(0, self, self.settle)  # Qt works its own range out once the sizes land

    def settle(self) -> None:
        own = self.verticalScrollBar()
        if self.follow or not self.clipped():
            most = max(0, self.inner.height() - self.height())
            if own.maximum() != most:
                own.setPageStep(self.height())
                own.setRange(0, most)
            own.setValue(min(self._target, most))

    def page(self, direction: int) -> bool:
        """Page Up (-1) or Page Down (+1). False when there is nothing to scroll."""
        own = self.verticalScrollBar()
        if own.maximum() <= own.minimum():
            return False
        self.follow = False
        own.setValue(own.value() + direction * max(40, self.height() - 40))
        return True

    def _place(self) -> None:
        # In the pane's trailing margin: the right, or the left while right to left.
        g = self.geometry()
        x = g.left() - self.bar.WIDTH - 1 if self.isRightToLeft() else g.right() + 2
        self.bar.setGeometry(x, g.top(), self.bar.WIDTH, g.height())
        self._edges.setGeometry(self.rect())
        self._edges.raise_()

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._place()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place()
        self._sync()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.bar.hide()


class _Edges(QWidget):
    """The hairlines at the top and bottom of a ``_Scroller`` where its content goes on."""

    def __init__(self, area: _Scroller):
        super().__init__(area)
        self._area = area
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:  # noqa: N802
        own = self._area.verticalScrollBar()
        p = QPainter(self)
        c = QColor(255, 255, 255, 46) if SG.is_dark() else QColor(20, 30, 60, 46)
        if own.value() > own.minimum():
            p.fillRect(0, 0, self.width(), 1, c)
        if own.value() < own.maximum():
            p.fillRect(0, self.height() - 1, self.width(), 1, c)


# --------------------------------------------------------------------------- the task card


class TaskCard(W.GlassCard):
    stopClicked = Signal()
    undoClicked = Signal()  # the Undo button of the job's receipt
    dismissed = Signal()
    changed = Signal()  # the content (and so the height) changed

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, strength=0.75)
        self.task: dict = {}
        self._first_seen = 0.0
        self._ended_at = 0.0
        self.show_esc_tip = False
        self.compact = False  # the panel is short of room (Panel.fit_now): no tip, and one scroll bar for all of it

        lay = QVBoxLayout(self)
        self._lay = lay
        lay.setContentsMargins(*_lr(18, 14, 12, 16))
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self.title = W.label("", "heading", wrap=True)
        head.addWidget(self.title, 1)
        self.dismiss = W.IconButton("close", tr("Clear this task"), 30)
        keep = self.dismiss.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # the title wraps the same whether or not the button shows
        self.dismiss.setSizePolicy(keep)
        self.dismiss.clicked.connect(self.dismissed)
        head.addWidget(self.dismiss, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        status = QHBoxLayout()
        status.setContentsMargins(0, 0, 0, 0)
        status.setSpacing(7)
        self.spinner = W.Spinner(14)
        self.state_icon = W.GlyphLabel("ok", "ok", 14)
        self.status = W.label("", "muted", wrap=True)  # longer languages wrap instead of clipping
        status.addWidget(self.spinner)
        status.addWidget(self.state_icon)
        status.addWidget(self.status, 1)
        lay.addLayout(status)
        lay.addSpacing(4)

        self.steps = W.StepList()
        holder = QWidget()
        holder_lay = QVBoxLayout(holder)
        holder_lay.setContentsMargins(*_lr(0, 4, 8, 4))  # room on the scroll bar's side
        holder_lay.addWidget(self.steps)
        # When the job is over, what it changed, did not do, and where (voxling.brain.receipt) takes the steps'
        # place: the same plain account, compact; the steps stay in History.
        self.receipt = ReceiptView()
        self.receipt.undoClicked.connect(self.undoClicked)
        holder_lay.addWidget(self.receipt)
        self.scroll = W.scroll_area(holder)
        self._holder = holder
        # The message comes first, then the steps or the receipt under it.
        self.summary = W.label("", wrap=True, selectable=True)
        lay.addWidget(self.summary)
        lay.addWidget(self.scroll)
        lay.addWidget(self.receipt.footer)  # Undo stays in sight while the receipt scrolls

        stop_row = QHBoxLayout()
        stop_row.setContentsMargins(0, 6, 0, 0)
        stop_row.setSpacing(12)
        self.stop = W.button(tr("Stop"),  # tr: a short button that stops the task
                             "stop", tr("Stop Voxling now"))  # tr: the tooltip of the Stop button
        self.stop.clicked.connect(self.stopClicked)
        self.stop_hint = W.label(tr("Esc twice also stops it"), "caption", wrap=True)  # tr: beside the Stop button
        stop_row.addWidget(self.stop, 0, Qt.AlignmentFlag.AlignVCenter)
        stop_row.addWidget(self.stop_hint, 1)
        self._stop_row = QWidget()
        self._stop_row.setLayout(stop_row)
        lay.addWidget(self._stop_row)

        self.esc_tip = W.label(tr("Esc twice stops Voxling at any time."), "caption", wrap=True)
        lay.addWidget(self.esc_tip)

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._update_status)

    # data -------------------------------------------------------------
    def task_id(self) -> str:
        return str(self.task.get("id", ""))

    def state(self) -> str:
        return str(self.task.get("state", ""))

    def is_active(self) -> bool:
        return self.state() in ("running", "waiting")

    def set_task(self, task: dict) -> None:
        new = str(task.get("id", "")) != self.task_id() or not self.task
        was_active = self.is_active()
        self.task = dict(task)
        if new:
            self._first_seen = time.time()
            self._ended_at = 0.0
        if self.is_active():
            self._ended_at = 0.0
        elif was_active or not self._ended_at:
            self._ended_at = time.time()
        # The title is the user's own request (voxling/brain/loop.py): shown as typed, in its own direction.
        request = str(task.get("title", "") or "")
        self.title.setText(request or tr("Working on your request"))
        _own_direction(self.title, request)
        steps = task.get("steps") or []
        steps = steps if isinstance(steps, list) else []
        summary = str(task.get("summary", "") or "")
        # The key store is read only when a line names a service (this runs on every step of a task).
        named = any(isinstance(st, dict) and branding.names_vendor(str(st.get("detail", "") or "")) for st in steps) \
            or (self.state() != "done" and branding.names_vendor(summary))
        sub = named and branding.is_subscriber(getattr(self, "ctx", None))
        self.steps.set_steps(self._shown_steps(steps, sub))
        active = self.is_active()
        self.dismiss.setVisible(not active)
        self._stop_row.setVisible(active)
        # Step texts and the summary come from voxling/brain (English, or the model's own words): a
        # catalogue entry is used when one exists; the summary keeps the direction of its own words.
        if sub and self.state() != "done":  # a failure in Voxling's own words, never a service's name
            summary = branding.neutral_sentence(summary)
        summary = tr(summary)
        _own_direction(self.summary, summary)
        self.summary.setText(summary)
        self.summary.setVisible(bool(summary))
        self.receipt.set_receipt(task.get("receipt") if not active else None)
        self.steps.setVisible(self.receipt.isHidden())
        self.esc_tip.setVisible(not active and self.show_esc_tip and not self.compact)
        self.scroll.setVisible(bool(self.steps.rows) or not self.receipt.isHidden())
        self._update_status()
        if active and self.isVisible():
            self._clock.start()
        elif not active:
            self._clock.stop()
        self.fit_steps()
        QTimer.singleShot(0, self._reveal_running)
        self.changed.emit()

    @staticmethod
    def _shown_steps(steps: list, subscriber: bool = False) -> list[dict]:
        """Steps with their text and detail in the interface language where a
        catalogue entry exists (they are written by voxling/brain in English).
        A subscriber's details never name a service (core.branding)."""
        out = []
        for s in steps:
            if not isinstance(s, dict):
                continue
            detail = str(s.get("detail", "") or "")
            if subscriber:
                detail = branding.neutral_sentence(detail)
            out.append(dict(s, text=tr(str(s.get("text", "") or "")), detail=tr(detail)))
        return out

    def _started(self) -> float:
        try:
            started = float(self.task.get("started") or 0.0)
        except (TypeError, ValueError):
            started = 0.0
        return started if started > 0 else self._first_seen

    def elapsed(self) -> float:
        end = self._ended_at if (self._ended_at and not self.is_active()) else time.time()
        return max(0.0, end - self._started())

    def _update_status(self) -> None:
        state = self.state()
        mode_key = str(self.task.get("mode", ""))
        mode = W.mode_label(mode_key) if mode_key in W.MODE_LABELS else ""
        running = state == "running"
        self.spinner.setVisible(running)
        self.state_icon.setVisible(not running)
        # One whole template per state, with and without the mode (it is left out for old tasks).
        # {time} is a running clock such as 0:12; {duration} a length such as "12 seconds";
        # {mode} how Voxling works, such as In the background.
        clock, length = W.clock_duration(self.elapsed()), W.human_duration(self.elapsed())
        if running and self.steps.rows:
            tone = "muted"
            if mode:
                line = tr("Working  ·  {time}  ·  {mode}", time=clock, mode=mode)  # tr: a task's status; {time} is a clock such as 0:12
            else:
                line = tr("Working  ·  {time}", time=clock)  # tr: a task's status; {time} is a clock such as 0:12
        elif running:
            tone = "muted"
            if mode:
                line = tr("Thinking  ·  {time}  ·  {mode}", time=clock, mode=mode)  # tr: a task's status; {time} is a clock such as 0:12
            else:
                line = tr("Thinking  ·  {time}", time=clock)  # tr: a task's status; {time} is a clock such as 0:12
        elif state == "waiting":
            self.state_icon.set("info", "warn")
            tone = "warn"
            if mode:
                line = tr("Waiting for you  ·  {time}  ·  {mode}", time=clock, mode=mode)  # tr: a task's status; {time} is a clock such as 0:12
            else:
                line = tr("Waiting for you  ·  {time}", time=clock)  # tr: a task's status; {time} is a clock such as 0:12
        elif state == "done":
            self.state_icon.set("ok", "ok")
            tone = "muted"
            if mode:
                line = tr("Done in {duration}  ·  {mode}", duration=length, mode=mode)  # tr: a task's status; {duration} is e.g. "12 seconds"
            else:
                line = tr("Done in {duration}", duration=length)  # tr: a task's status; {duration} is e.g. "12 seconds"
        elif state == "failed":
            self.state_icon.set("error", "danger")
            tone = "danger"
            if mode:
                line = tr("Did not finish  ·  {duration}  ·  {mode}", duration=length, mode=mode)  # tr: a task's status; {duration} is e.g. "12 seconds"
            else:
                line = tr("Did not finish  ·  {duration}", duration=length)  # tr: a task's status; {duration} is e.g. "12 seconds"
        else:
            self.state_icon.set("minus", "muted")
            tone = "muted"
            if mode:
                line = tr("Stopped after {duration}  ·  {mode}", duration=length, mode=mode)  # tr: a task's status; {duration} is e.g. "12 seconds"
            else:
                line = tr("Stopped after {duration}", duration=length)  # tr: a task's status; {duration} is e.g. "12 seconds"
        self.status.setText(line)
        W.set_tone(self.status, tone)

    def set_compact(self, on: bool) -> None:
        self.compact = bool(on)
        self.esc_tip.setVisible(bool(self.task) and not self.is_active() and self.show_esc_tip and not on)
        self.fit_steps()

    def unpin(self) -> None:
        """Stop and Undo back in their places in the card (a panel short of room keeps them beside it)."""
        if self._stop_row.parentWidget() is not self:
            self._lay.insertWidget(self._lay.indexOf(self.esc_tip), self._stop_row)
            self.stop_hint.setVisible(True)
        if self.receipt.footer.parentWidget() is not self:
            self._lay.insertWidget(self._lay.indexOf(self.scroll) + 1, self.receipt.footer)

    def newest(self) -> QWidget:
        """What must be in sight: the running step, else the last one, else what the task is doing."""
        if self.receipt.isHidden() and self.steps.rows:
            return self.steps.running_row() or self.steps.rows[-1]
        return self.status

    def fit_steps(self) -> None:
        """Size the step area (or the receipt in its place) to its rows, up to a limit; it scrolls beyond that.
        In a panel short of room there is no limit: the card as a whole scrolls with the rest."""
        receipt = not self.receipt.isHidden()
        if not self.steps.rows and not receipt:
            return
        limit = MAX_RECEIPT_HEIGHT if receipt else MAX_STEPS_HEIGHT
        if self.compact:
            limit = 1_000_000
        W.settle_layouts(self._holder)
        inner = max(120, self.width() - 30)  # the card's content width
        need = self._holder.heightForWidth(inner)
        if need > limit:
            need = self._holder.heightForWidth(inner - 12)  # room for the scroll bar
        if need <= 0:
            need = self._holder.sizeHint().height()
        self._holder.setFixedHeight(need)
        self.scroll.setFixedHeight(min(limit, need))

    def _reveal_running(self) -> None:
        if not self.receipt.isHidden():
            self.scroll.verticalScrollBar().setValue(0)  # a receipt reads from the top
            return
        row = self.steps.running_row() or (self.steps.rows[-1] if self.steps.rows else None)
        if row is not None:
            self.scroll.ensureWidgetVisible(row, 0, 24)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.is_active():
            self._clock.start()
            self._update_status()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._clock.stop()
        super().hideEvent(event)


def _settle_down(root: QWidget) -> None:
    """Give every widget under ``root`` its final place now, outermost first (Qt does it while showing)."""
    for w in [root, *root.findChildren(QWidget)]:
        lay = w.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()


# --------------------------------------------------------------------------- the panel


class Panel(SG.GlassWindow):
    """The Ask panel. ``open()`` shows it above the orb; everything it does goes
    through ``ctx.bridge``."""

    closed = Signal()

    def __init__(self, ctx: AppContext):
        super().__init__(level="regular", radius=theme.R_PANE, tool=True, on_top=True, resizable=False,
                         header_height=52)
        self.ctx = ctx
        self.bridge = ctx.bridge
        self.setWindowTitle(tr("Ask Voxling"))
        self.setWindowIcon(W.app_icon())
        self.setFixedWidth(PANEL_WIDTH + 2 * SHADOW)

        self._mode = ctx.settings.mode if ctx.settings.mode in W.MODE_ORDER else "background"
        self._where = "orb"
        self._grow = "up"
        self._orb: QPoint | None = None
        self._moved_by_user = False
        self._recent: list[str] = []
        self._recent_loaded = False
        self._recall_at: int | None = None
        self._draft = ""
        self._listening = False
        self._companion = "idle"
        self._live = "off"
        self._live_label = ""
        self._muted = False  # the microphone is muted in the conversation (bridge.liveMuted)
        self._private = (private.active(), private.local_only())  # (on, on this PC only), bridge.privateChanged
        self._private_recent: list[str] = []  # requests typed while private: forgotten when it ends
        self._notices: list[W.InlineNotice] = []
        self._setup_notice: W.InlineNotice | None = None
        self._setup_kind = ""
        self._esc_tips = int(W.load_ui_state().get("esc_tips", 0) or 0)
        self.tips = TipBook(bool(getattr(ctx.settings, "tips", True)))
        self._help_notice: W.InlineNotice | None = None
        self._help_kind = ""
        self._replied = False  # Voxling answered in this conversation (the first one is celebrated)
        self._counted_tasks: set[str] = set()
        self._voice_note = ""
        self.last_hidden = 0.0
        self._fit_pending = False
        self._tight = False  # the panel needs more height than the screen has: parts of it fold or scroll

        self._build()
        self._wire()
        self.apply_theme()
        self.refresh()
        self.fit_now()
        W.register_window(ctx, self)

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self.body)
        root.setContentsMargins(*_lr(18, 12, 14, 14))
        root.setSpacing(12)
        self._root = root

        # header (drags the panel)
        head = QHBoxLayout()
        head.setContentsMargins(*_lr(2, 0, 0, 0))
        head.setSpacing(10)
        head.addWidget(W.Mark(22))
        name = W.label("Voxling", "strong")  # the brand on its own
        head.addWidget(name)
        self.private_chip = PrivateChip()
        self.private_chip.setVisible(False)
        head.addWidget(self.private_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.allow_all_chip = AllowAllChip()
        self.allow_all_chip.setVisible(False)
        head.addWidget(self.allow_all_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state_label = _ElidingLabel("", "caption")  # one word; a longer one ends in "…" (full text as tooltip)
        head.addWidget(self.state_label, 1)
        self.private_button = W.IconButton("shield", tr("Private conversation: nothing is saved"), 34, checkable=True)  # tr: tooltip of the shield button that turns private mode on or off
        self.pin = W.IconButton("pin", tr("Keep open"), 34, checkable=True)  # tr: keeps the panel open when you click elsewhere
        self.close_button = W.IconButton("close", tr("Close (Esc)"), 34)
        head.addWidget(self.private_button)
        # Share only the window the user was working in (Voxling then sees and acts only there), or all again.
        self.share_button = W.IconButton("eye", tr(SHARE_ONE), 34, checkable=True)
        self._share: dict = {"shared": False}
        head.addWidget(self.share_button)
        head.addWidget(self.pin)
        head.addWidget(self.close_button)
        root.addLayout(head)

        # live: the main way in
        self.live = L.LiveButton()
        self.mic = W.MicButton(L.LiveButton.HEIGHT, wide=True)
        root.addWidget(self.live)
        # While a conversation is on: mute or unmute the microphone (at the leading edge, under the drop).
        self.mute_button = L.MuteButton()
        self.mute_row = QWidget()
        mute_lay = QHBoxLayout(self.mute_row)
        mute_lay.setContentsMargins(0, 0, 0, 0)
        mute_lay.setSpacing(0)
        mute_lay.addWidget(self.mute_button)
        mute_lay.addStretch(1)
        self.mute_row.setVisible(False)
        root.addWidget(self.mute_row)
        root.addWidget(self.mic)
        # While a conversation is on: what it has cost so far (an estimate), quiet, under the button.
        self.cost_line = W.label("", "caption")
        self.cost_line.setContentsMargins(6, 0, 6, 0)
        self.cost_line.setToolTip(tr("An estimate from the service's public prices. Your bill from the service is what counts."))  # tr: tooltip of the cost line under the live button
        self.cost_line.setVisible(False)
        root.addWidget(self.cost_line)
        self.usage_line = W.label("", "caption", wrap=True)
        self.usage_line.setContentsMargins(6, 0, 6, 0)
        self.usage_line.setVisible(False)
        root.addWidget(self.usage_line)

        # The middle: what was said, what was done, the notices and the task. It scrolls when the screen is too low.
        self._mid = QWidget()
        mid = QVBoxLayout(self._mid)
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(12)
        self.middle = _Scroller(self._mid, self.body)
        root.addWidget(self.middle)

        # what was said
        self.captions = L.CaptionsView()
        self.captions.setContentsMargins(4, 0, 4, 0)
        self.captions.setVisible(False)
        mid.addWidget(self.captions)

        # the receipt of the latest request in a conversation (a typed job's is in its task card)
        self.live_receipt = ReceiptCard()
        mid.addWidget(self.live_receipt)

        # notices
        self.notice_box = QVBoxLayout()
        self.notice_box.setContentsMargins(0, 0, 0, 0)
        self.notice_box.setSpacing(8)
        self._notice_holder = QWidget()
        self._notice_holder.setLayout(self.notice_box)
        self._notice_holder.setVisible(False)
        mid.addWidget(self._notice_holder)

        # the current task
        self.task_card = TaskCard()
        self.task_card.ctx = self.ctx  # a subscriber's task card names no service (core.branding)
        self.task_card.setVisible(False)
        mid.addWidget(self.task_card)

        # Short of room, the task's Stop (or its receipt's Undo) stays here, below the part that scrolls;
        # in a conversation Stop goes beside the mute button instead.
        self.pinned = QWidget()
        pin_lay = QVBoxLayout(self.pinned)
        pin_lay.setContentsMargins(*_lr(4, 0, 4, 0))
        pin_lay.setSpacing(4)
        self.pinned.setVisible(False)
        root.addWidget(self.pinned)

        # typing, smaller, below
        ask_col = QVBoxLayout()
        ask_col.setContentsMargins(0, 2, 0, 0)
        ask_col.setSpacing(4)
        self.ask_box = _AskBox()
        box = QHBoxLayout(self.ask_box)
        box.setContentsMargins(*_lr(17, 9, 8, 8))  # the send button sits at the trailing end
        box.setSpacing(4)
        self.edit = AskEdit()
        box.addWidget(self.edit, 1, Qt.AlignmentFlag.AlignVCenter)
        self.send = W.IconButton("send", tr("Send (Enter)"), 34, kind="filled")
        self.send.setEnabled(False)
        box.addWidget(self.send, 0, Qt.AlignmentFlag.AlignBottom)
        ask_col.addWidget(self.ask_box)

        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(*_lr(8, 0, 6, 0))
        hint_row.setSpacing(8)
        self.level_bars = W.LevelBars()
        self.level_bars.setVisible(False)
        self.hint = W.label("", "caption", wrap=True)
        self.voice_link = W.LinkButton(tr("Set up voice"))
        self.voice_link.setVisible(False)
        hint_row.addWidget(self.level_bars, 0, Qt.AlignmentFlag.AlignTop)
        hint_row.addWidget(self.hint, 1)
        hint_row.addWidget(self.voice_link, 0, Qt.AlignmentFlag.AlignTop)
        ask_col.addLayout(hint_row)
        root.addLayout(ask_col)

        # empty state: requests to try
        self.examples = QWidget()
        ex = QVBoxLayout(self.examples)
        ex.setContentsMargins(0, 0, 0, 0)
        ex.setSpacing(2)
        ex_title = W.label(tr("Try one of these"), "caption", wrap=True)  # tr: above a few example requests
        ex_title.setContentsMargins(*_lr(8, 0, 0, 2))
        ex.addWidget(ex_title)
        self.example_buttons = []
        room = PANEL_WIDTH - 32 - 32 - 2 * SG.FOCUS_PAD  # the pane's content width less the button's padding
        for text in EXAMPLES:
            shown = tr(text)  # typed into the box in the interface language, too
            b = W.button(shown, "example", tr("Put this in the box"))  # tr: tooltip of an example request
            if QFontMetricsF(theme.font(10.5)).horizontalAdvance(shown) > room:
                b.setToolTip(shown)  # it ends in "…": the tooltip has all of it
            b.clicked.connect(lambda _=False, t=shown: self.set_text(t))
            self.example_buttons.append(b)
            ex.addWidget(b)
        more = QHBoxLayout()
        more.setContentsMargins(*_lr(8, 2, 0, 0))
        self.more_examples = W.LinkButton(tr("More things to say"))  # tr: opens the list of example requests
        more.addWidget(self.more_examples)
        more.addStretch(1)
        ex.addLayout(more)
        root.addWidget(self.examples)

        # How Voxling works: lower down and closed, so nothing needs choosing before the first conversation
        self.mode_toggle = W.Disclosure(tr("How Voxling works"), W.mode_label(self._mode))
        root.addWidget(self.mode_toggle)
        self.mode_box = QWidget()
        # The ways of working and the question about the mouse: they scroll on a low screen, like the middle.
        self._low = QWidget()
        low = QVBoxLayout(self._low)
        low.setContentsMargins(0, 0, 0, 0)
        low.setSpacing(12)
        self.lower = _Scroller(self._low, self.body)
        root.addWidget(self.lower)
        mode_col = QVBoxLayout(self.mode_box)
        mode_col.setContentsMargins(0, 0, 0, 0)
        mode_col.setSpacing(6)
        self.mode = W.ChoiceList([(m, W.mode_label(m), W.mode_description(m)) for m in W.MODE_ORDER], self._mode)
        self.mode.setAccessibleName(tr("How Voxling works"))
        self.mode_help = W.label(W.mode_help(self._mode), "caption", wrap=True)
        self.mode_help.setVisible(False)  # the chosen card says it; kept for the words it holds
        mode_col.addWidget(self.mode)
        self.mode_box.setVisible(False)
        low.addWidget(self.mode_box)

        # the one-time question before Voxling may use the mouse and keyboard
        self.consent, consent_lay = W.card(16, 8)
        consent_lay.addWidget(W.label(tr("Let Voxling use your mouse and keyboard?"), "heading", wrap=True))
        consent_lay.addWidget(W.label(tr(
            "Voxling will move your pointer and type with your keyboard, like a person sitting at your PC. "
            "Move the mouse, or press Esc twice, and it stops at once."),
            "muted", wrap=True))
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(6)
        self.consent_allow = W.button(tr("Let Voxling use my mouse"), "primary")  # tr: button; agrees to the question above
        self.consent_deny = W.button(tr("Not now"))  # tr: button; declines the question above
        row.addWidget(self.consent_allow)
        row.addWidget(self.consent_deny)
        row.addStretch(1)
        self._consent_row = row
        # Longer languages: the two buttons go one above the other rather than past the pane's edge.
        if (self.consent_allow.sizeHint().width() + row.spacing() + self.consent_deny.sizeHint().width()
                > PANEL_WIDTH - 32 - 2 * 16):
            row.setDirection(QHBoxLayout.Direction.TopToBottom)
        consent_lay.addLayout(row)
        self.consent.setVisible(False)
        low.addWidget(self.consent)

        # footer
        root.addWidget(W.separator())
        foot = QHBoxLayout()
        foot.setContentsMargins(*_lr(6, 0, 0, 0))
        foot.setSpacing(8)
        foot.addWidget(W.GlyphLabel("shield", "muted", 15), 0, Qt.AlignmentFlag.AlignVCenter)
        self.privacy = W.label("", "caption", wrap=True)
        foot.addWidget(self.privacy, 1)
        self.history_button = W.IconButton("history", tr("History"), 34)
        self.settings_button = W.IconButton("settings", tr("Settings"), 34)
        foot.addWidget(self.history_button)
        foot.addWidget(self.settings_button)
        root.addLayout(foot)

        self.setTabOrder(self.live, self.mute_button)
        self.setTabOrder(self.mute_button, self.mic)
        self.setTabOrder(self.mic, self.edit)
        self.setTabOrder(self.edit, self.send)
        self.setTabOrder(self.send, self.mode_toggle)
        self.setTabOrder(self.mode_toggle, self.mode)

    def _wire(self) -> None:
        b = self.bridge
        self.edit.submitted.connect(self.submit)
        self.edit.recall.connect(self._recall)
        self.edit.textChanged.connect(self._on_text)
        self.edit.installEventFilter(self)
        self.send.clicked.connect(lambda: self.submit(self.edit.text()))
        self.live.clicked.connect(b.liveToggleRequested)
        self.mute_button.clicked.connect(b.muteToggleRequested)
        self.private_button.clicked.connect(self._private_clicked)
        self.mic.holdStarted.connect(self._talk_pressed)
        self.mic.holdEnded.connect(self._talk_released)
        self.mode.changed.connect(self._mode_clicked)
        self.mode_toggle.toggled.connect(self._show_modes)
        self.consent_allow.clicked.connect(self._allow_drive)
        self.consent_deny.clicked.connect(self._deny_drive)
        self.task_card.stopClicked.connect(b.stopRequested)
        self.task_card.dismissed.connect(self.clear_task)
        self.task_card.changed.connect(self.schedule_fit)
        self.close_button.clicked.connect(lambda: self.dismiss())
        self.share_button.clicked.connect(self._share_clicked)
        b.shareChanged.connect(self._on_share)
        self.history_button.clicked.connect(b.showHistoryRequested)
        self.settings_button.clicked.connect(lambda: b.showSettingsRequested.emit(""))
        self.voice_link.clicked.connect(lambda: b.showSettingsRequested.emit("voice"))
        self.more_examples.clicked.connect(b.showExamplesRequested)
        b.confirmRequested.connect(lambda _c: self.show_tip("confirm"))

        b.taskChanged.connect(self._on_task)
        b.modeChanged.connect(self._on_mode_changed)
        b.notice.connect(self.add_notice)
        from .spending_page import _StatusRelay

        self._plan_relay = _StatusRelay(self)  # the plan's state, fetched on another thread, back on this one
        self._plan_relay.got.connect(lambda _status: self._refresh_setup_notice())
        self._opens_timer = QTimer(self)
        self._opens_timer.setSingleShot(True)
        self._opens_timer.timeout.connect(self._refresh_setup_notice)
        b.micLevel.connect(self._on_level)
        b.transcript.connect(self._on_transcript)
        b.companionState.connect(self._on_companion)
        b.liveState.connect(self._on_live_state)
        b.receiptReady.connect(self._on_receipt)
        self.task_card.undoClicked.connect(self._undo)
        self.live_receipt.undoClicked.connect(self._undo)
        b.liveMuted.connect(self._on_muted)
        b.voiceLevel.connect(self._on_voice_level)
        b.caption.connect(self._on_caption)
        b.liveUsage.connect(self._on_usage)
        b.privateChanged.connect(self._on_private)
        b.allowAllChanged.connect(self._on_allow_all)
        self.allow_all_chip.clicked.connect(lambda: b.showSettingsRequested.emit("safety"))
        b.settingsChanged.connect(self._on_settings)
        b.settingsSaved.connect(self._on_settings)

        self._heard = QTimer(self)
        self._heard.setSingleShot(True)
        self._heard.setInterval(5000)
        self._heard.timeout.connect(self._update_hint)

    # ------------------------------------------------------------------ sharing one window
    def _share_clicked(self) -> None:
        self.bridge.shareRequested.emit("screen" if self._share.get("shared") else "window")
        self._show_share()  # the button shows the state it is in until the app answers

    def _on_share(self, state: dict) -> None:
        self._share = dict(state) if isinstance(state, dict) else {"shared": False}
        self._show_share()

    def _show_share(self) -> None:
        shared = bool(self._share.get("shared"))
        self.share_button.blockSignals(True)
        self.share_button.setChecked(shared)
        self.share_button.blockSignals(False)
        if shared:
            tip = tr("Voxling sees only {app}. Click to share the whole screen.",  # tr: tooltip of the eye button in the panel while one window is shared; {app} is an app such as Excel
                     app=str(self._share.get("name") or ""))
        else:
            tip = tr(SHARE_ONE)
        self.share_button.setToolTip(tip)
        self.share_button.setAccessibleName(tip)
        self.share_button.update()

    # ------------------------------------------------------------------ theme and text that follows settings
    def apply_theme(self) -> None:
        p = W.apply_theme(self, self.ctx.settings.theme)
        self._theme_name = p.name
        self.set_dark(p.name == "dark")

    def _on_settings(self) -> None:
        if theme.palette(self.ctx.settings.theme).name != getattr(self, "_theme_name", ""):
            self.apply_theme()
        self.refresh()

    def push_to_talk(self) -> bool:
        """Hold to talk: the setting, or a private conversation kept on this PC (a conversation is online)."""
        return self.ctx.settings.interaction == "push" or self._private[1]

    def refresh(self) -> None:
        """Re-read everything that depends on settings or saved keys."""
        s = self.ctx.settings
        motion.set_preference(s.motion)
        self.set_glass(s.glass)
        push = self.push_to_talk()
        self.live.setVisible(not push)
        self.mic.setVisible(push)
        self._sync_mute()
        self.live.set_keys(W.combo_keys(s.hotkey_talk) if s.hotkey_talk else [])
        if push:
            self.edit.setPlaceholderText(tr("Ask Voxling to do something"))
        else:
            self.edit.setPlaceholderText(tr("Or type a request"))  # tr: in the box below the large Start talking button
        self.tips.enabled = bool(getattr(s, "tips", True))
        on, local = self._private
        self.privacy.setText(tr(private.LOCAL_LINE if local else private.CLOUD_LINE) if on
                             else W.privacy_sentence(s, self.ctx.secrets))
        self.private_chip.setVisible(on)
        self.private_chip.set_local(local)
        self.private_button.setChecked(on)
        self.allow_all_chip.setVisible(allow_all.active(s))
        usable, sentence = W.stt_status_safe(s, self.ctx.secrets)
        self._voice_note = "" if (usable is not False or not push) else sentence
        self.privacy.setToolTip(sentence if usable else "")
        self.voice_link.setToolTip(self._voice_note)
        self._update_hint()
        self._refresh_setup_notice()
        self._ask_plan()
        self._update_examples()
        self.schedule_fit()

    def _talk_hint(self) -> str:
        combo = self.ctx.settings.hotkey_talk
        if not self.push_to_talk():
            if combo:
                return tr("Enter sends. {keys} starts and ends a conversation from anywhere.",  # tr: {keys} is a shortcut such as Ctrl+Win
                          keys=W.display_combo(combo))
            return tr("Enter sends, Shift+Enter adds a line.")  # tr: Enter and Shift+Enter are keys on the keyboard
        if self._voice_note:
            return tr("Voice is not set up yet. Type here; Enter sends.")
        if not combo:
            return tr("Hold the microphone button to talk. Enter sends.")
        return tr("Hold {keys} to talk. Enter sends, Shift+Enter adds a line.",  # tr: {keys} is a shortcut such as Ctrl+Win
                  keys=W.display_combo(combo))

    def _update_hint(self) -> None:
        if self._listening:
            return
        self.level_bars.setVisible(False)
        self.voice_link.setVisible(bool(self._voice_note))
        self.hint.setText(self._talk_hint())
        _own_direction(self.hint, "")
        W.set_tone(self.hint, "muted")
        self.schedule_fit()

    def _ask_plan(self) -> None:
        """A subscriber's plan, asked again when it may have changed; the strip at the top follows."""
        if branding.is_subscriber(self.ctx):
            subscription.subscription().refresh(self.ctx.secrets, self._plan_relay.got.emit)

    def _plan_notice(self) -> tuple[str, str, str, bool]:
        """(kind, message, hint, whether there is a plan to manage) while a subscriber's plan does not work; ("", ...) when it does."""
        from .spending_window import long_date_text

        plan = subscription.subscription()
        st, problem = plan.cached(self.ctx.secrets), plan.problem(self.ctx.secrets)
        if st is None:
            if getattr(problem, "code", "") != "voxling_key_unknown":
                return "", "", "", False
            message, hint = service.PROBLEMS["voxling_key_unknown"][:2]
            return "plan:key", tr(message), tr(hint), False
        if not st.active:
            return (f"plan:off:{st.can_manage}", tr(service.PROBLEMS["voxling_key_inactive"][0]),
                    tr("Manage subscription shows why, and starts it again."), st.can_manage)  # tr: "Manage subscription" is a button; use its translation
        if st.used_share < 1:
            first = st.held_back()
            if first is None or not first.used_up:
                return "", "", "", False
            left = (first.opens_at - datetime.now(timezone.utc)).total_seconds()
            self._opens_timer.start(int(min(max(left, 0) + 1, 86400) * 1000))  # the strip goes when the rest opens
            return (f"plan:first:{first.opens_at}", tr(service.PROBLEMS["voxling_first_days"][0]),
                    tr(service.rest_opens(first.opens_at)), False)
        if st.last_month:
            return (f"plan:used:{st.ends_at}:{st.can_manage}", tr(service.PROBLEMS["voxling_allowance_used"][0]),
                    " ".join((tr(service.plan_ends(st.ends_at)), tr("To keep it, press Manage subscription."))), st.can_manage)  # tr: "it" is the user's plan, which they cancelled; "Manage subscription" is a button; use its translation
        again = tr("It starts again on {date}.", date=long_date_text(st.resets_on)) if st.resets_on else ""  # tr: the monthly allowance; {date} is a date such as "1 January 2027"
        return (f"plan:used:{st.resets_on}:{st.can_manage}", tr(service.PROBLEMS["voxling_allowance_used"][0]),
                " ".join(x for x in (again, tr("A bigger plan works right away.")) if x), st.can_manage)  # tr: after "It starts again on ...": the user can move to a bigger plan

    def _refresh_setup_notice(self) -> None:
        s = self.ctx.settings
        info = W.provider_info(s.vendor())
        kind = ""
        if not s.onboarded and not s.disclosure_accepted:
            kind = "welcome"
        elif not W.has_key(self.ctx, info) and not branding.is_subscriber(self.ctx):
            kind = "key:" + s.vendor()  # a subscriber's Voxling key covers every service
        elif branding.is_subscriber(self.ctx):
            kind, plan_message, plan_hint, can_manage = self._plan_notice()
        if kind == self._setup_kind:
            return
        if self._setup_notice is not None:
            self._drop_notice(self._setup_notice)
        self._setup_kind = kind
        if not kind:
            return
        if kind == "welcome":
            notice = W.InlineNotice("info", tr("Voxling is not set up yet."),
                                    tr("Setup takes about a minute."),
                                    tr("Open setup"), closable=False)  # tr: a link that opens the setup guide
            notice.actionClicked.connect(self.bridge.showOnboardingRequested)
        elif kind.startswith("plan:"):
            notice = W.InlineNotice("warn", plan_message, plan_hint, tr("Manage subscription") if can_manage
                                    else action_label("Open Settings > Your key", "models"), closable=False)
            notice.actionClicked.connect((lambda: W.manage_subscription(self.ctx, self.bridge.notice)) if can_manage
                                         else (lambda: self.bridge.showSettingsRequested.emit("models")))
        else:
            name = W.short_label(info, s.vendor())
            notice = W.InlineNotice("warn", tr("Voxling needs a key for {service} before it can work.",  # tr: {service} is a provider such as Google or OpenAI
                                               service=name),
                                    tr("Add one, or switch to the demo, which needs no key."),
                                    action_label("Open Settings > Your key", "models"), closable=False)
            notice.actionClicked.connect(lambda: self.bridge.showSettingsRequested.emit("models"))
        self._setup_notice = notice
        self.notice_box.insertWidget(0, notice)
        self._notice_holder.setVisible(True)
        self.schedule_fit()

    def _update_examples(self) -> None:
        idle = (self.task_card.isHidden() and not self.captions.entries and not L.is_on(self._live))
        self.examples.setVisible(idle)

    # ------------------------------------------------------------------ asking
    def set_text(self, text: str) -> None:
        self.edit.set_text(text)
        self.edit.setFocus()

    def _on_text(self) -> None:
        self.send.setEnabled(bool(self.edit.text().strip()))
        self.schedule_fit()

    def submit(self, text: str | None = None) -> None:
        text = (self.edit.text() if text is None else text).strip()
        if not text:
            return
        if not self._recent or self._recent[-1] != text:
            self._recent.append(text)
            del self._recent[:-50]
            if self._private[0]:
                self._private_recent.append(text)
        self._recall_at = None
        self._draft = ""
        self.edit.clear()
        self.bridge.submitRequested.emit(text)
        if not self.push_to_talk() and not L.is_on(self._live):
            self.show_tip("typed")

    # ------------------------------------------------------------------ private conversations
    def private_state(self) -> tuple[bool, bool]:
        return self._private

    def _private_clicked(self) -> None:
        self.private_button.setChecked(self._private[0])  # the look follows bridge.privateChanged
        self.bridge.privateRequested.emit("toggle")

    def _on_allow_all(self, _value: str) -> None:
        """Allow everything turned on or off: the bolt tag at the top follows (the setting is the truth)."""
        self.allow_all_chip.setVisible(allow_all.active(self.ctx.settings))

    def allow_all_shown(self) -> bool:
        return not self.allow_all_chip.isHidden()

    def _on_private(self, on: bool, local: bool) -> None:
        was = self._private[0]
        self._private = (bool(on), bool(on and local))
        if was and not on:
            # The private conversation ended: what the panel kept of it goes too.
            gone = set(self._private_recent)
            self._recent = [r for r in self._recent if r not in gone]
            self._private_recent.clear()
            self._recall_at = None
            self.captions.clear()
            self.captions.setVisible(False)
        self.refresh()

    def _load_recent(self) -> None:
        """Past requests from run history (only if history is on), oldest first."""
        if self._recent_loaded:
            return
        self._recent_loaded = True
        if not self.ctx.settings.history_enabled:
            return
        try:
            from ..brain.history import list_runs

            titles = [r.title.strip() for r in list_runs(30) if r.title.strip()]
        except Exception:
            return
        older: list[str] = []
        for title in reversed(titles):
            if title not in older and title not in self._recent:
                older.append(title)
        self._recent = older + self._recent

    def _recall(self, direction: int) -> None:
        self._load_recent()
        if not self._recent:
            return
        if self._recall_at is None:
            if direction > 0:
                return
            if self.edit.text().strip() and self.edit.text() not in self._recent:
                self._draft = self.edit.text()
            self._recall_at = len(self._recent) - 1
        else:
            at = self._recall_at + direction
            if at < 0:
                return
            if at >= len(self._recent):
                self._recall_at = None
                self.edit.set_text(self._draft)
                return
            self._recall_at = at
        self.edit.set_text(self._recent[self._recall_at])

    # ------------------------------------------------------------------ live conversation
    def live_state(self) -> str:
        return self._live

    def _on_live_state(self, state: str, label: str) -> None:
        was_on = L.is_on(self._live)
        self._live = state if state in ("off", "error") or L.is_on(state) else "off"
        self._live_label = label or ""  # English from voxling/controller.py; L.live_words translates it where shown
        if L.is_on(self._live) and not was_on:
            self.captions.clear()  # a new conversation starts with a clean page
            self._replied = False
            self.show_tip("conversation")
        if was_on and not L.is_on(self._live) and self._replied:
            self.celebrate_first_success()
        self.live.set_state(self._live, self._live_label)
        if not L.is_on(self._live):
            self.usage_line.setVisible(False)
            self.cost_line.setVisible(False)
            self.cost_line.setText("")
            self._muted = False  # a conversation that ends takes its mute with it
        self._sync_mute()
        self._update_state_label()
        self._update_examples()
        self.captions.setVisible(bool(self.captions.entries))
        self.schedule_fit()

    def is_muted(self) -> bool:
        return self._muted

    def _on_muted(self, muted: bool) -> None:
        self._muted = bool(muted) and L.is_on(self._live)
        self._sync_mute()

    def _sync_mute(self) -> None:
        """The mute button shows while a conversation is on, and says what a click does."""
        on = L.is_on(self._live)
        self.mute_button.set_muted(self._muted)
        self.live.set_muted(self._muted)
        shown = on and not self.push_to_talk()
        if shown != (not self.mute_row.isHidden()):
            self.mute_row.setVisible(shown)
            self.schedule_fit()

    def _on_voice_level(self, mic: float, speaker: float) -> None:
        self.live.set_level(mic, speaker)

    def _on_caption(self, who: str, text: str, final: bool) -> None:
        # The panel always shows what was said; ``live_captions`` is for the captions by the orb.
        self.captions.add(who, text, final)
        if who == "voxling" and final and text.strip():
            self._replied = True
        self.captions.setVisible(bool(self.captions.entries))
        self._update_examples()
        self.schedule_fit()

    def _on_usage(self, usage: dict) -> None:
        if not isinstance(usage, dict):
            return
        elapsed, warning = L.usage_lines(usage)
        self.live.set_elapsed(elapsed)
        cost = L.cost_words(usage)
        cost_shown = bool(cost) and L.is_on(self._live)
        if cost_shown != (not self.cost_line.isHidden()) or self.cost_line.text() != cost:
            self.cost_line.setText(cost)
            self.cost_line.setVisible(cost_shown)
            self.schedule_fit()
        shown = bool(warning) and L.is_on(self._live)
        if shown != (not self.usage_line.isHidden()) or self.usage_line.text() != warning:
            self.usage_line.setText(warning)
            self.usage_line.setVisible(shown)
            self.schedule_fit()

    # ------------------------------------------------------------------ hold to talk
    def _talk_pressed(self) -> None:
        self._set_listening(True)
        self.bridge.talkPressed.emit()

    def _talk_released(self) -> None:
        self.bridge.talkReleased.emit()
        if self._companion != "listening":
            self._set_listening(False)

    def _set_listening(self, on: bool) -> None:
        if on == self._listening:
            return
        self._listening = on
        self.mic.set_listening(on)
        if on:
            self._heard.stop()
            self.level_bars.reset()
            self.level_bars.setVisible(True)
            self.voice_link.setVisible(False)
            self.hint.setText(tr("Listening. Let go when you are done."))  # tr: while the talk shortcut is held
            _own_direction(self.hint, "")
            W.set_tone(self.hint, "accent")
        else:
            self.level_bars.setVisible(False)
            if not self._heard.isActive():
                self._update_hint()
        self._update_state_label()
        self.schedule_fit()

    def _on_level(self, level: float) -> None:
        if not self._listening:
            return
        self.mic.set_level(level)
        self.level_bars.push(level)

    def _on_transcript(self, text: str, final: bool) -> None:
        text = (text or "").strip()
        if not text:
            if final:
                self._set_listening(False)
                self._update_hint()
            return
        if final:
            self._heard.start()
            self._set_listening(False)
            self.level_bars.setVisible(False)
            # The user's own words (voxling/voice, through the controller) are never translated.
            self.hint.setText(tr("Heard: “{words}”", words=text))  # tr: {words} is what the user said, word for word
            _own_direction(self.hint, "")
            W.set_tone(self.hint, "text")
        else:
            self.hint.setText(text)  # the user's words as they are heard: their own direction
            _own_direction(self.hint, text)
            W.set_tone(self.hint, "text")
        self.schedule_fit()

    def _on_companion(self, state: str, _label: str) -> None:
        self._companion = state
        if state == "listening":
            self._set_listening(True)
        elif not self.mic.is_held():
            self._set_listening(False)
        self._update_state_label()

    def _update_state_label(self) -> None:
        if L.is_on(self._live):
            word = ""  # the live button says it
        else:
            # The companion's label (voxling/controller.py) is not shown: the state picks a word of ours.
            word = _STATE_WORDS["listening"] if self._listening else _STATE_WORDS.get(self._companion, "")
        self.state_label.setText(tr(word) if word else "")

    # ------------------------------------------------------------------ mode
    def current_mode(self) -> str:
        return self._mode

    def request_mode(self, mode: str) -> bool:
        """Pick a mode as if the user clicked it. Returns False when using the
        mouse still needs the one-time consent (the panel then shows the question)."""
        if mode not in W.MODE_ORDER:
            return False
        return self._mode_clicked(mode)

    def _mode_clicked(self, mode: str) -> bool:
        if mode == "drive" and not self.ctx.settings.drive_allowed:
            self.mode.set_value(self._mode)  # stay where we are until the user agrees
            self.consent.setVisible(True)
            self.lower.follow = True
            self.consent_allow.setFocus(Qt.FocusReason.OtherFocusReason)
            self.schedule_fit()
            return False
        self.consent.setVisible(False)
        self._set_mode(mode)
        self.bridge.modeSelected.emit(mode)
        return True

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self.mode.set_value(mode)
        self.mode_help.setText(W.mode_help(mode))
        self.mode_toggle.set_value_text(W.mode_label(mode) if mode in W.MODE_LABELS else "")
        self.schedule_fit()

    def _show_modes(self, on: bool) -> None:
        self.mode_box.setVisible(bool(on))
        self.lower.follow = True
        self.schedule_fit()

    def _allow_drive(self) -> None:
        self.ctx.settings.drive_allowed = True
        self.bridge.settingsSaved.emit()
        self.consent.setVisible(False)
        self._set_mode("drive")
        self.bridge.modeSelected.emit("drive")
        self._focus_modes()

    def _deny_drive(self) -> None:
        self.consent.setVisible(False)
        self._focus_modes()
        self.schedule_fit()

    def _focus_modes(self) -> None:
        (self.mode if not self.mode_box.isHidden() else self.mode_toggle).setFocus()

    def _on_mode_changed(self, mode: str) -> None:
        if mode in W.MODE_ORDER:
            if mode != "drive" or self.ctx.settings.drive_allowed:
                self.consent.setVisible(False)
            if mode == "drive" and mode != self._mode:
                self.show_tip("mouse")
            self._set_mode(mode)

    # ------------------------------------------------------------------ task
    def _on_task(self, task: dict) -> None:
        if not isinstance(task, dict):
            return
        new = str(task.get("id", "")) != self.task_card.task_id()
        state = str(task.get("state", ""))
        if new and state in ("running", "waiting"):
            self._clear_notices()
            self.live_receipt.setVisible(False)  # a newer job: the conversation's last receipt is not the latest
        finished = state in ("done", "failed", "stopped")
        tid = str(task.get("id", ""))
        self.task_card.show_esc_tip = finished and (
            tid in self._counted_tasks or self._esc_tips < ESC_TIP_TIMES
        )
        if finished and tid not in self._counted_tasks and self._esc_tips < ESC_TIP_TIMES:
            self._counted_tasks.add(tid)
            self._esc_tips += 1
            W.save_ui_state(esc_tips=self._esc_tips)
        if new or state != self.task_card.state():
            self.middle.follow = True  # a new task, or a new turn in it: show it, wherever the user had scrolled
        self.task_card.setVisible(True)
        self.task_card.set_task(task)
        if state == "done":
            self.celebrate_first_success()
        elif state == "failed":
            self.show_tip("failed")
        self._update_examples()
        self.schedule_fit()

    def _on_receipt(self, receipt: dict) -> None:
        """A request in the conversation ended: its receipt goes under the last message."""
        if not isinstance(receipt, dict):
            return
        self.live_receipt.set_receipt(receipt)
        self.middle.follow = True
        self.schedule_fit()

    def _undo(self) -> None:
        """The receipt's Undo button: the last job's changes go back (each step through the normal checks)."""
        self.task_card.receipt.mark_undoing()
        self.live_receipt.view.mark_undoing()
        self.bridge.undoRequested.emit(tr("Undo that"))  # tr: the title of the run that undoes the last job

    def clear_task(self) -> None:
        self.task_card.task = {}
        self.task_card.setVisible(False)
        self._update_examples()
        self.edit.setFocus()
        self.schedule_fit()

    # ------------------------------------------------------------------ notices
    def notices(self) -> list[W.InlineNotice]:
        return list(self._notices)

    def add_notice(self, level: str, message: str, hint: str = "") -> W.InlineNotice | None:
        message, hint = (message or "").strip(), (hint or "").strip()
        if not message and not hint:
            return None
        if not message:
            message, hint = hint, ""
        if branding.is_subscriber(self.ctx):
            message, hint = branding.neutral_notice(message, hint)  # a subscriber never reads a service's name
            self._ask_plan()
        for old in list(self._notices):
            if getattr(old, "source", ("",))[0] == message:
                self._drop_notice(old)
        # The message and hint come from the rest of Voxling in English (voxling/controller.py, and
        # voxling/brain through the controller's events): matched in English, shown through tr.
        action, target = settings_action(message, hint)
        shown_hint = "" if action and hint.rstrip(". ").lower() == action.lower() else hint
        notice = W.InlineNotice(level, tr(message), tr(shown_hint), action_label(action, target))
        notice.source = (message, hint)  # the English it was made from (replayed after a language change)
        notice.dismissed.connect(lambda n=notice: self._drop_notice(n))
        if action:
            notice.actionClicked.connect(lambda t=target: self._notice_action(t))
        self._notices.append(notice)
        while len(self._notices) > 3:
            self._drop_notice(self._notices[0])
        self.notice_box.addWidget(notice)
        self._notice_holder.setVisible(True)
        if notice.level == "info":
            # Tied to the notice: a language change rebuilds the panel, and a timer
            # left behind must not reach a notice (or a panel) that is gone.
            QTimer.singleShot(9000, notice, lambda n=notice: self._drop_notice(n))
        self.schedule_fit()
        return notice

    def _notice_action(self, target: str) -> None:
        if target == "history":
            self.bridge.showHistoryRequested.emit()
        else:
            self.bridge.showSettingsRequested.emit(target)

    def _drop_notice(self, notice: W.InlineNotice) -> None:
        if notice in self._notices:
            self._notices.remove(notice)
        elif notice is self._setup_notice:
            self._setup_notice = None
        elif notice is self._help_notice:
            self._help_notice = None
            self._help_kind = ""
        else:
            return
        self.notice_box.removeWidget(notice)
        notice.setParent(None)
        notice.deleteLater()
        self._notice_holder.setVisible(bool(self._notices) or self._setup_notice is not None
                                       or self._help_notice is not None)
        self.schedule_fit()

    # ------------------------------------------------------------------ help: tips and the first success
    def _show_help(self, kind: str, level: str, message: str, hint: str, action: str = "") -> W.InlineNotice:
        """One quiet note at a time, under the other notices, until dismissed."""
        if self._help_notice is not None:
            self._drop_notice(self._help_notice)
        notice = W.InlineNotice(level, message, hint, action, closable=True)
        notice.dismissed.connect(lambda n=notice: self._drop_notice(n))
        if action:
            notice.actionClicked.connect(self.bridge.showExamplesRequested)
            notice.actionClicked.connect(lambda n=notice: self._drop_notice(n))
        self._help_notice, self._help_kind = notice, kind
        self.notice_box.addWidget(notice)
        self._notice_holder.setVisible(True)
        self.schedule_fit()
        return notice

    def help_kind(self) -> str:
        """What the help note shows: a tip's name, "first-success" or ""."""
        return self._help_kind

    def show_tip(self, tip: str) -> bool:
        """The tip for something that just happened for the first time, if it is due."""
        if not self.ctx.settings.onboarded or not self.tips.due(tip):
            return False
        self.tips.shown(tip)
        self._show_help(tip, "info", tr("Tip"), self.tips.text(tip))  # tr: a heading over a short tip
        return True

    def celebrate_first_success(self) -> bool:
        """The first finished job (or answered conversation) after setup gets a word of its own, once."""
        if not self.ctx.settings.onboarded or not first_success_pending():
            return False
        mark_first_success()
        self._show_help("first-success", "ok", tr("Your first job is done."),
                        tr("That is all there is to it. Voxling can do a lot more."), tr("What can I say?"))
        return True

    def _clear_notices(self) -> None:
        for n in list(self._notices):
            self._drop_notice(n)

    # ------------------------------------------------------------------ size and place
    def schedule_fit(self) -> None:
        if self._fit_pending:
            return
        self._fit_pending = True
        QTimer.singleShot(0, self.fit_now)

    def fit_now(self) -> None:
        """Size the panel to its content, at most to the room above the orb. With less room than it needs,
        tips and examples fold away, Stop (or Undo) moves out of the task card to a place of its own, and the
        middle scrolls, with the newest step or the result in view."""
        self._fit_pending = False
        full_width = PANEL_WIDTH + 2 * SHADOW
        inner = PANEL_WIDTH - 32
        self.edit.resize(inner - 17 - 8 - 34 - 4 - 2 * int(SG.FOCUS_PAD), self.edit.height())
        self.edit.fit()
        limit = self._height_limit()
        self._unfold()
        need, mid, low = self._measure()
        if need <= limit - (ROOM_BACK if self._tight else 0):
            if self._tight:
                self._tight = False
                self.task_card.unpin()
                self.pinned.setVisible(False)
                need, mid, low = self._measure()
            self.middle.set_view(mid, mid, 0)
            self.lower.set_view(low, low, 0)
        else:
            self._tight = True
            need = self._fit_tight(limit)
        h = max(160, min(need, limit))
        if h != self.height() or self.width() != full_width:
            bottom = self.y() + self.height()
            self.setFixedSize(full_width, h)
            self.resize(full_width, h)  # setFixedSize does nothing when the size it was given last is asked for again
            if self.isVisible() and self._grow == "up":
                self.move(self.x(), bottom - h)
        self.update()

    def _height_limit(self) -> int:
        # Not QWidget.screen(): PySide ties that wrapper's life to this widget, and
        # deleting the panel would then invalidate the screen object for everyone.
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        return (screen.availableGeometry().height() - ORB_CLEARANCE - EDGE_GAP + 2 * SHADOW) if screen else 900

    def _measure(self) -> tuple[int, int, int]:
        """The height the window needs with nothing scrolling, and how much of it the middle and the
        lower part take. Works while hidden too, so the first show is already the right size."""
        inner = PANEL_WIDTH - 32
        shown = [w for w in (self.captions, self.live_receipt, self._notice_holder, self.task_card) if not w.isHidden()]
        self.middle.setVisible(bool(shown))
        self.lower.setVisible(not self.mode_box.isHidden() or not self.consent.isHidden())
        if not self.task_card.isHidden():
            self.task_card.resize(inner, self.task_card.height())
            self.task_card.fit_steps()
        W.settle_layouts(self)
        heights = []
        for area in (self.middle, self.lower):
            lay = area.inner.layout()
            h = 0
            if not area.isHidden():
                h = lay.totalHeightForWidth(inner)
                h = h if h > 0 else lay.totalSizeHint().height()
                area.inner.resize(inner, h)
            area.inner.setFixedHeight(h)
            area.setFixedHeight(h)
            heights.append(h)
        W.settle_layouts(self)
        lay = self.layout()
        need = lay.totalHeightForWidth(PANEL_WIDTH + 2 * SHADOW)
        return (need if need > 0 else lay.totalSizeHint().height()), heights[0], heights[1]

    def _tip_line(self) -> bool:
        """The line under the box is only the standing tip (not what is heard, or that voice needs setting up)."""
        return not self._listening and not self._voice_note and not self._heard.isActive()

    def _unfold(self) -> None:
        """Everything as it is with room for all of it. While a job shows, the tip under the box is folded away."""
        self.task_card.set_compact(False)
        self.hint.setVisible(self.task_card.isHidden() or not self._tip_line())
        self._update_examples()
        for b in self.example_buttons:
            b.setVisible(True)
        self.mode_toggle.setVisible(True)
        self.mode_box.setVisible(self.mode_toggle.isChecked())
        if self._help_notice is not None:
            self._help_notice.setVisible(True)
            self._notice_holder.setVisible(True)

    def _fit_tight(self, limit: int) -> int:
        """Fold what can wait, then share the room that is left. Returns the height the panel takes."""
        busy = not self.task_card.isHidden() and self.task_card.is_active()
        asking = not self.consent.isHidden()
        self.task_card.set_compact(True)
        self._pin_task_buttons()
        self.hint.setVisible(not self._tip_line())
        if not self.mode_box.isHidden() or asking:
            self.examples.setVisible(False)
        wait = (busy and self._help_kind in FOLDED_TIPS) or (bool(self._notices) and not self.task_card.isHidden())
        if wait and self._help_notice is not None:
            self._help_notice.setVisible(False)
            self._notice_holder.setVisible(bool(self._notices) or self._setup_notice is not None)
        need, mid, low = self._measure()
        for b in reversed(self.example_buttons):  # an idle panel: fewer examples, until it fits
            if need <= limit or self.examples.isHidden():
                break
            b.setVisible(False)
            if b is self.example_buttons[0]:
                self.examples.setVisible(False)
            need, mid, low = self._measure()
        if busy and not asking and mid - (need - limit) < min(mid, MIN_MIDDLE):
            if self.mode_toggle.hasFocus() or self.mode_box.isAncestorOf(self.focusWidget() or self):
                self.edit.setFocus()
            self.mode_toggle.setVisible(False)  # the tray menu still has it; it is back when the job is over
            self.mode_box.setVisible(False)
            need, mid, low = self._measure()
        room = mid + low - max(0, need - limit)
        low_view = min(low, max(MIN_PART, room - min(mid, MIN_PART)))
        if asking:
            low_view = min(low, max(low_view, self.consent.height()))
        mid_view = min(mid, max(48, room - low_view)) if mid else 0
        target, mid_view = self._middle_target(mid, mid_view)
        self.middle.set_view(mid, mid_view, target)
        self.lower.set_view(low, low_view, self._lower_target(low, low_view))
        W.settle_layouts(self)
        return need - (mid - mid_view) - (low - low_view)

    def _pin_task_buttons(self) -> None:
        """Stop beside the mute button in a conversation, else below the part that scrolls; Undo always there."""
        card, stop = self.task_card, self.task_card._stop_row
        focused = stop.isAncestorOf(self.focusWidget() or self)
        beside = not self.mute_row.isHidden()
        home = self.mute_row if beside else self.pinned
        if stop.parentWidget() is not home:
            home.layout().addWidget(stop)
        if card.receipt.footer.parentWidget() is not self.pinned:
            self.pinned.layout().addWidget(card.receipt.footer)
        card.stop_hint.setVisible(not beside)
        shown = not card.isHidden()
        stop.setVisible(shown and card.is_active())
        self.pinned.setVisible(shown and ((card.is_active() and not beside) or not card.receipt.footer.isHidden()))
        if focused:
            card.stop.setFocus()

    def _middle_target(self, content: int, view: int) -> tuple[int, int]:
        """(where the middle's view starts, its height): the newest step while a job runs, else the result
        (from the task's title down), else the newest words. The view starts and ends between two lines where
        it can, so it may come out a little lower than ``view``."""
        if content <= view:
            return 0, view
        if not self.middle.follow:
            return self.middle.verticalScrollBar().value(), view
        _settle_down(self._mid)

        def top_of(w: QWidget) -> int:
            return w.mapTo(self._mid, QPoint(0, 0)).y()

        card = self.task_card
        first, last = 0, content
        if not card.isHidden():
            if card.is_active():
                newest = card.newest()
                first = top_of(newest)
                last = first + newest.height() + 8
                if card.steps.rows and newest is card.steps.rows[-1]:
                    last = content
            else:
                first = top_of(card)
                failed = card.state() != "done"  # then the notice says why; the status line is enough beside it
                result = card.status if failed or card.summary.isHidden() else card.summary
                if not self._notice_holder.isHidden() and \
                        top_of(result) + result.height() - top_of(self._notice_holder) <= view:
                    first = top_of(self._notice_holder)  # the notice and the result, when both fit
        elif not self.live_receipt.isHidden():
            first = top_of(self.live_receipt)
        start = first if last - first > view else last - view
        starts = [top_of(w) for w in (self.live_receipt, self._notice_holder, card) if not w.isHidden()]
        if not self.captions.isHidden():
            at = top_of(self.captions)
            starts += [at + int(box.y()) for _e, box, _o, line, _n in self.captions.paint_plan() if line == 0]
        if not card.isHidden():
            parts = [card.title, card.status, card.summary]
            parts += card.steps.rows if card.receipt.isHidden() else card.receipt.rows()
            starts += [top_of(w) - 4 for w in parts if not w.isHidden()]
        snapped = min((y for y in starts if start <= y <= first), default=max(0, start))
        snapped = min(snapped, content - 48)
        end = min(content, snapped + view)
        if end < content:  # the lower edge between two lines too, unless that would leave much of the room unused
            end = max((y for y in starts if snapped + 0.75 * view <= y <= end), default=end)
        return snapped, end - snapped

    def _lower_target(self, content: int, view: int) -> int:
        """The question about the mouse when it is asked, else the chosen way of working."""
        if content <= view:
            return 0
        if not self.lower.follow:
            return self.lower.verticalScrollBar().value()
        _settle_down(self._low)
        chosen = self.consent if not self.consent.isHidden() else self.mode.cards.get(self._mode)
        if chosen is None:
            return 0
        bottom = chosen.mapTo(self._low, QPoint(0, 0)).y() + chosen.height()
        return max(0, bottom - view)

    def _target_screen(self):
        if self._where in ("pointer", "orb"):
            return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        return QGuiApplication.primaryScreen()

    def _place(self, screen=None) -> None:
        screen = screen or self._target_screen()
        if screen is None:
            return
        # Tell Qt which display the window is going to first. Moved across
        # displays with different scaling, a window otherwise keeps its pixel
        # size for a moment and comes up 25% too big (or too small).
        handle = self.windowHandle()
        if handle is not None:
            handle.setScreen(screen)
        avail = screen.availableGeometry()
        origin, self._grow = panel_origin(screen.geometry(), avail, self.size(), self._where, self._tray_left())
        orb = getattr(self, "_orb_override", None)
        self._orb = (orb or orb_point(avail)) if self._where == "orb" else None
        self.move(origin)

    def _tray_left(self) -> bool:
        return self._where == "tray" and windows_tray_on_left()

    def set_orb_point(self, point: QPoint | None) -> None:
        """Where the orb really is (global logical px), from the overlay; the
        panel then grows out of that point instead of the estimated one."""
        self._orb_override = QPoint(point) if point is not None else None

    def anchor(self) -> QPointF:
        """The arrival grows out of the orb when the panel sits above it."""
        if self._orb is not None and not self._moved_by_user:
            local = self.mapFromGlobal(self._orb)
            return QPointF(local)
        return self.pane_rect().center()

    def open(self, where: str = "orb") -> None:
        """Show the panel. where: "orb" (above the orb, at the bottom centre of
        the display the pointer is on; it grows out of the orb), "tray" (next
        to the notification area) or "pointer" (top-centre of that display)."""
        keep_place = self.isVisible() and (self.pin.isChecked() or self._moved_by_user)
        self._where = where if where in ("orb", "tray", "pointer") else "orb"
        self.refresh()
        self.fit_now()
        screen = None
        if not keep_place:
            self._moved_by_user = False
            screen = self._target_screen()
            self._place(screen)
        self.present()
        self.edit.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        if screen is not None:
            # Once the window is really on that display, make sure the size and place held.
            QTimer.singleShot(0, self, lambda s=screen: self._settle_on(s))

    def _settle_on(self, screen) -> None:
        if not self.isVisible() or self._moved_by_user:
            return
        self.fit_now()
        origin, self._grow = panel_origin(screen.geometry(), screen.availableGeometry(), self.size(), self._where,
                                          self._tray_left())
        if origin != self.pos():
            self.move(origin)

    def toggle(self, where: str = "orb") -> None:
        if self.isVisible():
            self.hide()
        else:
            self.open(where)

    def moved_by_user(self) -> None:
        self._moved_by_user = True
        self._grow = "down"

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        t = SG.etype(event)
        if obj is self.edit and t in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.ask_box.set_focused(t == QEvent.Type.FocusIn)
        return super().eventFilter(obj, event)

    def event(self, event: QEvent) -> bool:
        if SG.etype(event) == QEvent.Type.WindowDeactivate and self.isVisible() and not self.pin.isChecked():
            QTimer.singleShot(0, self._hide_if_inactive)
        return super().event(event)

    def _hide_if_inactive(self) -> None:
        if self.isVisible() and not self.isActiveWindow() and not self.pin.isChecked():
            self.dismiss()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.last_hidden = time.monotonic()
        super().hideEvent(event)
        self.closed.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            if not self.consent.isHidden():
                self._deny_drive()
            else:
                self.dismiss()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            direction = -1 if event.key() == Qt.Key.Key_PageUp else 1
            if self.middle.page(direction) or self.lower.page(direction):
                event.accept()
                return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ a new language
    def carry_over(self, old: "Panel") -> None:
        """Take over what ``old`` (the same panel built in the previous
        language) was showing: mode, task, notices, the conversation, the typed
        text and where it sat. The tray calls this when the language changes."""
        self._recent, self._recent_loaded = list(old._recent), old._recent_loaded
        self._private_recent = list(old._private_recent)
        self._private = old._private
        self._orb_override = getattr(old, "_orb_override", None)
        self._where, self._grow, self._orb = old._where, old._grow, old._orb
        self._moved_by_user = old._moved_by_user
        self.pin.setChecked(old.pin.isChecked())
        if old._mode != self._mode:
            self._set_mode(old._mode)
        self.mode_toggle.setChecked(old.mode_toggle.isChecked())
        if not old.consent.isHidden():
            self.consent.setVisible(True)
        # the conversation: its state, what was said (the user's words, as they were) and its clock
        self._on_live_state(old._live, old._live_label)
        self._on_muted(old._muted)
        for line in getattr(old.captions, "entries", []):
            self.captions.add(line.who, line.text, line.final)
        self.captions.setVisible(bool(self.captions.entries))
        self.live.set_elapsed(old.live.elapsed)
        self._on_companion(old._companion, "")
        # the task card, with its clock and the Esc reminder's count (before the notices: a running
        # task that is new to this panel would clear them)
        self._esc_tips, self._counted_tasks = old._esc_tips, set(old._counted_tasks)
        card = old.task_card
        if card.task and not card.isHidden():
            self._on_task(dict(card.task))
            self.task_card._first_seen, self.task_card._ended_at = card._first_seen, card._ended_at
            self.task_card.show_esc_tip = card.show_esc_tip
            self.task_card.set_task(dict(card.task))
        # notices the rest of Voxling sent (the setup notice is made again by refresh())
        for notice in old.notices():
            source = getattr(notice, "source", None)
            if source:
                self.add_notice(notice.level, *source)
        text = old.edit.text()
        if text:
            self.edit.set_text(text)
        self.schedule_fit()

    # for tests and the demo ------------------------------------------------
    def body_rect(self) -> QRect:
        return self.rect().adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)

    def state_text(self) -> str:
        return self.state_label.text()
