"""The confirmation pill: a small glass window that asks before Voxling acts.

It is the one piece of the overlay that takes clicks, so it is its own
top-level window. It never activates: clicking Allow or Not now leaves the
keyboard focus in the user's app. The Overlay decides where it goes, feeds it
the material behind it (``set_material``) and drives its animation from the
shared frame timer.

Controls are glass on glass (``glass.paint_inner``): resting, hovered,
pressed, and an orange focus ring when the keyboard is on them. A quiet ring
counts down the time left.

A question of a kind the user may allow for good (``core.standing``: making
images, summarizing a video) has a third button between the two, "Always
allow": it answers yes and says "always" (``always``, sent just before
``answered``). No other question ever shows it.

Language: the buttons and the fallback question are translated; the title and
detail come from the planner in English and are shown through ``tr`` (a
catalogue entry is used when one exists). While the interface reads right to
left the whole row is mirrored: the countdown ring leads on the right, then
the question, then "Not now" and the primary button at the far left. Each text
keeps its own direction inside its column. ``retranslate`` lays it all out
again in the current language (the Overlay calls it on ``languageChanged``).
"""
from __future__ import annotations

import math
import time
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from . import glass, i18n, theme
from .i18n import N_, tr
from .overlay_geometry import Tween
from .overlay_glass import SHADOW_PAD, Placed, capsule, paint_glass, paint_shadow
from .overlay_model import Wake, soonest
from .overlay_paint import TextBlock, _clean, layout_text, muted_on_glass

MARGIN = SHADOW_PAD + 1.0  # transparent room around the pill for its shadow
PAD_X = 16.0
PAD_Y = 12.0
RING_D = 26.0
RING_GAP = 12.0
TEXT_MIN_W = 96.0
TEXT_MAX_W = 280.0
TEXT_WIDE_W = 380.0  # a question that would be cut at TEXT_MAX_W may grow this wide (longer languages)
TEXT_BUTTON_GAP = 18.0
BUTTON_H = 34.0
# The primary button's orange (the base of ``glass.paint_inner``'s fill; its top is 12 % lighter
# and a sheen lies over it). Deep enough in both themes that the white words hold 4.5:1 wherever
# they sit (rest 4.7:1 on light glass, 5.5:1 on dark); hovered and pressed deepen it a little.
ALLOW_FILL = {"rest": "#A3340A", "hover": "#952F08", "pressed": "#882A07"}
BUTTON_PAD = 16.0
BUTTON_MIN_W = 78.0
BUTTON_TEXT_MAX_W = 200.0  # past this a button's words are cut with an ellipsis
BUTTON_GAP = 8.0
MIN_H = 60.0
# The detail is often what is being approved (a command, a path, a file name):
# it may take this many lines before it is cut (and one more where cutting
# would happen anyway, see _layout_question). The question itself stays short.
TITLE_LINES = 2
DETAIL_LINES = 5
RADIUS = float(theme.R_PANE)
COUNTDOWN_TICK_MS = 100.0  # the ring moves slowly: ten repaints a second is smooth
STALE_GRACE_MS = 1500.0  # hide a pill nobody resolved this long after its deadline
URGENT_S = 5.0
# The primary button can be pressed this long after a question came up, and not before: a click that was on its way to
# the app underneath allows nothing (as on the guest card). "Not now" works at once.
ARM_MS = 500.0

# English keys (module constants stay English): shown through tr().
CANCEL_TEXT = N_("Not now")  # tr: Button on the confirmation pill that declines one risky step. Short: about 14 characters.
ALLOW_TEXT = N_("Allow")  # tr: Button on the confirmation pill that lets Voxling do one risky step. Short: about 14 characters.
DRIVE_TEXT = N_("Use my mouse")  # tr: Button on the confirmation pill: lets Voxling use the real mouse and keyboard for one step. Short: about 18 characters.
GO_ON_TEXT = N_("Go on")  # tr: Button on the question pill after a step of a saved workflow failed: goes on with the next step. Short: about 14 characters.
RAISE_TEXT = N_("Raise it")  # tr: Button on the question pill at a conversation's spending limit: raises the limit for this conversation and keeps going. Short: about 14 characters.
DEFAULT_TITLE = N_("Allow this?")  # tr: Question on the confirmation pill when the step has no description of its own.
BUTTONS = ("cancel", "primary")
ALWAYS = "always"  # the third button, only on a question that offers it (``ConfirmPill.buttons``)


def primary_text(kind: str) -> str:
    """The primary button's words, in the current language."""
    if kind == "workflow":
        return tr(GO_ON_TEXT)
    if kind == "limit":
        return tr(RAISE_TEXT)
    from ..core import standing

    if kind == standing.GRANT_KIND:
        return tr(standing.BUTTON)  # Voxling's own question about a standing permission: "Always allow" is its yes
    return tr(DRIVE_TEXT) if kind == "drive" else tr(ALLOW_TEXT)


def cancel_text() -> str:
    """The cancel button's words, in the current language."""
    return tr(CANCEL_TEXT)


def always_text() -> str:
    """The "Always allow" button's words, in the current language."""
    from ..core import standing

    return tr(standing.BUTTON)


def _layout_question(text: str, font, lines: int, room: float) -> TextBlock:
    """Wrap a question to TEXT_MAX_W (or ``room``, if narrower). If that would
    cut it (longer languages), let it grow up to TEXT_WIDE_W within ``room``,
    then take one more line, before cutting it with an ellipsis."""
    room = max(TEXT_MIN_W, room)
    whole = _clean(text)
    block = layout_text(text, font, min(TEXT_MAX_W, room), lines)
    if block.text != whole and room > TEXT_MAX_W:
        block = layout_text(text, font, min(TEXT_WIDE_W, room), lines)
    if block.text != whole:
        block = layout_text(text, font, min(TEXT_WIDE_W, room), lines + 1)
    return block


class ConfirmPill(QWidget):
    """Title, detail, a countdown ring and two glass buttons (three where "Always allow" is offered)."""

    answered = Signal(str, bool)  # confirm id, approved
    always = Signal(str)  # confirm id: "Always allow" was pressed (sent just before ``answered`` with a yes)

    def __init__(self, pal: theme.Palette, clock: Callable[[], float] | None = None):
        super().__init__(None)
        self._clock = clock or (lambda: time.monotonic() * 1000.0)  # ms, the clock ``present`` gets its time from
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setWindowTitle(tr("Voxling confirmation"))  # tr: Name of the small window that asks before a risky step (read by screen readers).
        self._pal = pal
        self._rtl = False  # laid out right to left (the interface's direction at the last layout)
        self._room = math.inf  # the widest the pill may be (its display's work area), DIPs
        self.animate = True
        self.headless = False  # laid out and painted, never shown (review stills, tests)
        self.request_id = ""
        self.kind = "risk"
        self._title = ""
        self._detail = ""
        self._timeout_ms = 0.0
        self._t0 = 0.0
        self._now = 0.0
        self._fade = Tween(0.0)
        self._answered = False
        self._up_at = 0.0  # when this question came up (``ARM_MS``)
        self._hover = ""  # "", "cancel", "primary"
        self._pressed = ""
        self.focus_button = ""  # the button the keyboard is on ("" = none)
        self._title_block: TextBlock | None = None
        self._detail_block: TextBlock | None = None
        self._w = 340.0
        self._h = MIN_H
        self._ring = QRectF()
        self._text_x = 0.0
        self._text_y = 0.0
        self._text_w = TEXT_MIN_W
        self._cancel = QRectF()
        self._primary = QRectF()
        self._cancel_block: TextBlock | None = None
        self._primary_block: TextBlock | None = None
        self.offers_always = False  # this question may be allowed for good: it has the third button
        self._always = QRectF()
        self._always_block: TextBlock | None = None
        self._placed: Placed | None = None
        self._clarity = 0.0

    # ----- content ------------------------------------------------------------

    @property
    def active(self) -> bool:
        """True while a request is up (or fading in)."""
        return bool(self.request_id) and self._fade.target > 0.0

    def visual_size(self) -> tuple[float, float]:
        """The pill itself, without the shadow margin (DIPs)."""
        return (self._w, self._h)

    def set_palette(self, pal: theme.Palette) -> None:
        self._pal = pal
        self.update()

    def set_material(self, placed: Placed | None, clarity: float) -> None:
        """What is behind the pill, in widget coordinates (None = frosted)."""
        if placed is self._placed and abs(clarity - self._clarity) < 1e-3:
            return
        self._placed, self._clarity = placed, clarity
        self.update()

    def present(self, request: dict, now: float) -> None:
        """Show a request. A new one simply replaces the old."""
        self.request_id = str(request.get("id") or "")
        self.kind = str(request.get("kind") or "risk")
        self._title = str(request.get("title") or "")  # English from the planner; translated when laid out
        self._detail = str(request.get("detail") or "")
        from ..core import standing

        # Only a question whose asker offered it (a kind that is not sensitive) shows "Always allow".
        self.offers_always = standing.offered(request)
        try:
            timeout = float(request.get("timeout_s") or 0)
        except (TypeError, ValueError):
            timeout = 0.0
        self._timeout_ms = max(0.0, timeout) * 1000.0 if math.isfinite(timeout) else 0.0
        self._t0 = now
        self._now = now
        self._answered = False
        self._up_at = self._clock()
        self._hover = self._pressed = ""
        self.focus_button = ""
        self._relayout()
        self._fade.set(0.0)
        self._fade.to(1.0, now, theme.DUR_PANE if self.animate else 0.0)
        self.update()

    def dismiss(self, now: float) -> None:
        if self._fade.target != 0.0:
            self._fade.to(0.0, now, theme.DUR_STATE if self.animate else 0.0)
            self.update()

    def remaining_s(self, now: float) -> float | None:
        if self._timeout_ms <= 0.0:
            return None
        return max(0.0, (self._t0 + self._timeout_ms - now) / 1000.0)

    def set_room(self, width: float) -> None:
        """The widest the pill may be (DIPs, without the shadow margin): the
        question wraps narrower so the pill stays on its display."""
        width = float(width) if width and math.isfinite(width) else math.inf
        if abs(width - self._room) < 0.5 or (math.isinf(width) and math.isinf(self._room)):
            return
        self._room = width
        if self.request_id:
            self._relayout()
            self.update()

    def retranslate(self) -> None:
        """The interface language changed: every word and the row's direction
        are laid out again (the caller places the pill again: its size may change)."""
        self.setWindowTitle(tr("Voxling confirmation"))
        if self.request_id:
            self._relayout()
        self.update()

    def _relayout(self) -> None:
        # The title and detail are the planner's English: a catalogue entry is used when one exists.
        title = tr(self._title) if self._title.strip() else tr(DEFAULT_TITLE)
        detail = tr(self._detail) if self._detail.strip() else ""
        self.setAccessibleName(title)
        self.setAccessibleDescription(detail)
        self._rtl = i18n.is_rtl()
        has_ring = self._timeout_ms > 0.0
        # Everything in the row but the question, for a one-line-high pill: the ends, the ring, the gaps.
        frame = PAD_X + 4.0 + (RING_D + RING_GAP if has_ring else 0.0) + TEXT_BUTTON_GAP + BUTTON_GAP + (MIN_H - BUTTON_H) / 2.0

        # The buttons size from their words (longer languages make them wider), never past half
        # of what the display leaves after the question's narrowest width.
        count = 3 if self.offers_always else 2
        if self.offers_always:
            frame += BUTTON_GAP
        button_text_w = min(BUTTON_TEXT_MAX_W, max(40.0, (self._room - frame - TEXT_MIN_W) / count - 2 * BUTTON_PAD))
        self._cancel_block = layout_text(cancel_text(), theme.font(10, 500), button_text_w, 1)
        self._primary_block = layout_text(primary_text(self.kind), theme.font(10, 600), button_text_w, 1)
        self._always_block = layout_text(always_text(), theme.font(10, 500), button_text_w, 1) if self.offers_always else None
        cancel_w = max(BUTTON_MIN_W, self._cancel_block.width + 2 * BUTTON_PAD)
        primary_w = max(BUTTON_MIN_W, self._primary_block.width + 2 * BUTTON_PAD)
        always_w = max(BUTTON_MIN_W, self._always_block.width + 2 * BUTTON_PAD) if self._always_block is not None else 0.0
        buttons_w = cancel_w + always_w + primary_w

        room = self._room - frame - buttons_w  # the widest the question may be
        for _ in range(5):  # narrower can mean more lines, a taller pill and a wider far end: settle
            self._title_block = _layout_question(title, theme.font(10.5, 600), TITLE_LINES, room)
            self._detail_block = _layout_question(detail, theme.font(9.5, 400), DETAIL_LINES, room) if detail else None
            text_w = max(TEXT_MIN_W, self._title_block.width, self._detail_block.width if self._detail_block else 0.0)
            text_h = self._title_block.height + (self._detail_block.height + 2.0 if self._detail_block else 0.0)
            h = max(MIN_H, math.ceil(text_h + 2 * PAD_Y))
            # A taller pill's far end is wider (the button sits as far from it as from the top).
            over = text_w + frame - (4.0 if h > MIN_H + 1 else 0.0) + (h - MIN_H) / 2.0 + buttons_w - self._room
            if over <= 0.5 or room <= TEXT_MIN_W:
                break
            room = max(TEXT_MIN_W, room - over - 1.0)

        self._h = h
        x = MARGIN + PAD_X + (4.0 if self._h <= MIN_H + 1 else 0.0)  # a capsule's end needs a little more room
        mid = MARGIN + self._h / 2.0
        if has_ring:
            self._ring = QRectF(x, mid - RING_D / 2.0, RING_D, RING_D)
            x += RING_D + RING_GAP
        else:
            self._ring = QRectF()
        self._text_x = x
        self._text_w = text_w
        self._text_y = mid - text_h / 2.0
        x += text_w + TEXT_BUTTON_GAP
        self._cancel = QRectF(x, mid - BUTTON_H / 2.0, cancel_w, BUTTON_H)
        x += cancel_w + BUTTON_GAP
        if self.offers_always:  # between the two: "Not now", "Always allow", then the primary button at the end
            self._always = QRectF(x, mid - BUTTON_H / 2.0, always_w, BUTTON_H)
            x += always_w + BUTTON_GAP
        else:
            self._always = QRectF()
        self._primary = QRectF(x, mid - BUTTON_H / 2.0, primary_w, BUTTON_H)
        x += primary_w + (self._h - BUTTON_H) / 2.0  # the button sits as far from the end as from the top
        self._w = math.ceil(x - MARGIN)
        self.setFixedSize(int(self._w + 2 * MARGIN), int(self._h + 2 * MARGIN))
        if self._rtl:
            # Right to left: the same row read from the right (ring, question, Not now, primary).
            # The ring itself is a clock and does not mirror; each text keeps its own direction.
            width = self._w + 2 * MARGIN
            if not self._ring.isNull():
                self._ring = i18n.mirror_rect(self._ring, width, True)
            self._cancel = i18n.mirror_rect(self._cancel, width, True)
            self._primary = i18n.mirror_rect(self._primary, width, True)
            if not self._always.isNull():
                self._always = i18n.mirror_rect(self._always, width, True)
            self._text_x = width - self._text_x - self._text_w

    def pill_rect(self) -> QRectF:
        return QRectF(MARGIN, MARGIN, self._w, self._h)

    # ----- time ---------------------------------------------------------------

    def advance(self, now: float) -> Wake:
        self._now = now
        if not self.request_id:
            return None
        wake: Wake = None
        if self._fade.active(now):
            self.update()
            return 0.0
        if self._fade.target == 0.0:
            self.request_id = ""  # fully faded: gone
            if self.isVisible():
                self.hide()
            return None
        remaining = self.remaining_s(now)
        if remaining is not None:
            if now > self._t0 + self._timeout_ms + STALE_GRACE_MS:
                # The controller owns the timeout; this only tidies up a pill
                # that was never resolved. It answers nothing.
                self.dismiss(now)
                return 0.0
            self.update(self._ring.toAlignedRect().adjusted(-2, -2, 2, 2))
            wake = soonest(wake, COUNTDOWN_TICK_MS)
        return wake

    # ----- painting -------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt name)
        p = QPainter(self)
        self.paint(p)
        p.end()

    def paint(self, p: QPainter) -> None:
        """Paint the pill in widget coordinates (also used for review stills)."""
        if not self.request_id:
            return
        pal = self._pal
        dark = pal.name == "dark"
        now = self._now
        fade = self._fade.value(now)
        if fade <= 0.0:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setOpacity(p.opacity() * fade)
        p.translate(0.0, (1.0 - fade) * 8.0)
        rect = self.pill_rect()
        radius = min(RADIUS, rect.height() / 2.0)
        paint_shadow(p, rect, radius, dark=dark)
        paint_glass(p, capsule(rect, radius), rect, level="regular", dark=dark, placed=self._placed, clarity=self._clarity, text=True)

        # The countdown: a quiet ring, the accent orange until the last seconds (then amber).
        remaining = self.remaining_s(now)
        if remaining is not None and not self._ring.isNull():
            frac = remaining * 1000.0 / self._timeout_ms if self._timeout_ms else 0.0
            ring = self._ring.adjusted(1.5, 1.5, -1.5, -1.5)
            p.setBrush(Qt.BrushStyle.NoBrush)
            track = QColor(255, 255, 255, 40) if dark else QColor(20, 30, 60, 30)
            p.setPen(QPen(track, 2.0))
            p.drawEllipse(ring)
            urgent = remaining <= URGENT_S
            pen = QPen(theme.color(pal.warn) if urgent else theme.color(pal.accent), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            if frac > 0.002:
                p.drawArc(ring, 90 * 16, int(round(-360.0 * 16 * frac)))
            p.setFont(theme.font(8.0, 600))
            p.setPen(muted_on_glass(pal))
            p.drawText(self._ring, Qt.AlignmentFlag.AlignCenter, str(int(math.ceil(remaining - 1e-6))))

        y = self._text_y
        if self._title_block is not None:
            tx = self._text_x + (self._text_w - self._title_block.width if self._title_block.rtl else 0.0)
            self._title_block.draw(p, tx, y, theme.color(pal.text))
            y += self._title_block.height + 2.0
        if self._detail_block is not None:
            tx = self._text_x + (self._text_w - self._detail_block.width if self._detail_block.rtl else 0.0)
            self._detail_block.draw(p, tx, y, muted_on_glass(pal))

        self._paint_button(p, self._cancel, self._cancel_block, "cancel", dark)
        if self.offers_always:
            self._paint_button(p, self._always, self._always_block, ALWAYS, dark)
        self._paint_button(p, self._primary, self._primary_block, "primary", dark)
        p.restore()

    def button_state(self, name: str) -> str:
        """"rest", "hover" or "pressed" (for tests and stills)."""
        hover = self._hover == name and not self._answered
        if self._pressed == name and hover:
            return "pressed"
        return "hover" if hover else "rest"

    def _paint_button(self, p: QPainter, rect: QRectF, block: TextBlock | None, name: str, dark: bool) -> None:
        pal = self._pal
        state = self.button_state(name)
        r = rect.height() / 2.0
        body = rect.adjusted(0.5, 0.5, -0.5, -0.5) if state == "pressed" else rect
        if name == "primary":
            glass.paint_inner(p, body, r, dark=dark, accent=QColor(ALLOW_FILL[state]))
            text = QColor("#FFFFFF")
        else:
            strength = {"rest": 0.9, "hover": 1.35, "pressed": 1.7}[state]
            glass.paint_inner(p, body, r, dark=dark, strength=strength)
            text = theme.color(pal.text)
        if self.focus_button == name:
            ring = QPen(theme.color(pal.accent), 2.0)
            p.setPen(ring)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(capsule(rect.adjusted(-3.0, -3.0, 3.0, 3.0)))
        if block is not None:
            block.draw(p, rect.x() + (rect.width() - block.width) / 2.0, rect.y() + (rect.height() - block.height) / 2.0 - 0.5, text)

    # ----- input ----------------------------------------------------------------

    def buttons(self) -> tuple[str, ...]:
        """The buttons this question has, in the order they are read."""
        return ("cancel", ALWAYS, "primary") if self.offers_always else BUTTONS

    def button_rect(self, name: str) -> QRectF:
        """A button's rectangle in widget coordinates ("cancel", "primary", or "always" where it is offered: an
        empty rectangle where not)."""
        if name == ALWAYS:
            return QRectF(self._always) if self.offers_always else QRectF()
        return QRectF(self._primary if name == "primary" else self._cancel)

    @property
    def armed(self) -> bool:
        """The question has been up long enough for its primary button to count (``ARM_MS``)."""
        return self._clock() - self._up_at >= ARM_MS

    def _hit(self, pos: QPointF) -> str:
        if not self.active or self._answered:
            return ""
        if self._primary.contains(pos):
            return "primary" if self.armed else ""
        if self.offers_always and self._always.contains(pos):
            return ALWAYS if self.armed else ""  # it is a yes too: never from a click that was on its way elsewhere
        if self._cancel.contains(pos):
            return "cancel"
        return ""

    def _set_hover(self, name: str) -> None:
        if name != self._hover:
            self._hover = name
            self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor if name else Qt.CursorShape.ArrowCursor))
            self.update()

    def _answer(self, name: str) -> None:
        if self._answered or not self.active or (name in ("primary", ALWAYS) and not self.armed):
            return
        if name == ALWAYS and not self.offers_always:
            return
        self._answered = True
        if name == ALWAYS:
            self.always.emit(self.request_id)  # first: whoever asked reads it when the yes arrives
        self.answered.emit(self.request_id, name in ("primary", ALWAYS))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._set_hover(self._hit(event.position()))

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._set_hover("")
        self._pressed = ""

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._hit(event.position())
            self._set_hover(self._pressed)
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        name = self._hit(event.position())
        pressed, self._pressed = self._pressed, ""
        self.update()
        if name and name == pressed:
            self._answer(name)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        """Tab and the arrows move between the buttons, Enter or Space answers, Esc says not now.

        The pill never takes the keyboard focus, on purpose: it appears while
        the user may be typing in their own app, and a keystroke meant for that
        app (an Enter, a space) must never answer "Allow". So these keys reach
        it only when something delivers them to it directly (tests, a future
        accessibility bridge); people answer with the mouse or by voice, and
        Esc twice stops the task."""
        key = event.key()
        if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab, Qt.Key.Key_Left, Qt.Key.Key_Right):
            order = list(self.buttons())
            i = order.index(self.focus_button) if self.focus_button in order else -1
            # The arrows follow what the eye sees: right to left, "Not now" is on the right.
            back = Qt.Key.Key_Right if self._rtl else Qt.Key.Key_Left
            step = -1 if key in (Qt.Key.Key_Backtab, back) else 1
            self.focus_button = order[(i + step) % len(order)] if i >= 0 else ("primary" if step > 0 else "cancel")
            self.update()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.focus_button:
            self._answer(self.focus_button)
        elif key == Qt.Key.Key_Escape:
            self._answer("cancel")
        else:
            super().keyPressEvent(event)
            return
        event.accept()
