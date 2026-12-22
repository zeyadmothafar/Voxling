"""The Ask panel's live conversation: the live button, the running captions and
the words for each state.

The controller drives all of it through the bridge (``liveState``,
``voiceLevel``, ``caption``, ``liveUsage``, ``liveMuted``); clicking the live
button asks for ``liveToggleRequested``, the mute button below it for
``muteToggleRequested``. Nothing here moves on its own: the orb follows the
voice (it animates only while a conversation is on), the captions follow what
was said, and with animation off every change lands in one step.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Sequence

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetricsF, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from . import glass, i18n, motion, theme
from . import shell_glass as SG
from .i18n import tr, tr_n

ON_STATES: tuple[str, ...] = ("connecting", "listening", "hearing", "thinking", "speaking", "acting", "reconnecting")
SILENCE_WARNING_S = 20  # the calm "Ending in N s" line shows in the last 20 seconds of silence


def live_words(state: str, label: str = "", muted: bool = False) -> str:
    """The one plain line the live button says for a state, in the UI's language.
    ``muted``: the microphone is muted, so Voxling is not listening and never says it is.

    ``label`` comes from the controller (the bridge's ``liveState``): a step
    title while acting, a reason on error. It is English for now and is shown
    through ``tr`` so a catalogue entry is used when one exists."""
    label = (label or "").strip()
    if state == "listening":
        if label:  # a step waits for the user's yes: the question shows until it is answered
            return tr("Waiting for your OK: {step}", step=tr(label))  # tr: {step} is the step that needs a yes, e.g. Generate 5 images
        if muted:
            return tr("Muted")  # tr: the live button: the microphone is muted, Voxling does not hear you; best under ~22 characters
        return tr("Listening")  # tr: the live button, Voxling waits for you to speak; best under ~22 characters
    if state == "hearing":
        if muted:
            return tr("Muted")
        return tr("You're speaking")  # tr: the live button while you talk; best under ~22 characters
    if state == "thinking":
        return tr("Thinking")  # tr: the live button; best under ~22 characters
    if state == "speaking":
        return tr("Speaking")  # tr: the live button while Voxling talks; best under ~22 characters
    if state == "acting":
        if label and label != "Working":  # the live session sends "Working" when it has no step title
            return tr("Working: {task}", task=tr(label))  # tr: {task} is the step Voxling is doing, e.g. Clicking "Send"
        return tr("Working")  # tr: the live button while Voxling acts on the PC; best under ~22 characters
    if state == "connecting":
        return tr("Starting")  # tr: the live button while a conversation starts; best under ~22 characters
    if state == "reconnecting":
        return tr("Reconnecting")  # tr: the live button while the connection comes back
    if state == "error":
        return tr(label) if label else tr("The conversation could not start. Click to try again.")  # tr: the live button after a failure (wraps over up to three short lines)
    return tr("Start talking")  # tr: the live button before a conversation (a verb: start one); best under ~22 characters


def is_on(state: str) -> bool:
    return state in ON_STATES


def clock(seconds: float) -> str:
    s = max(0, int(seconds))
    if s >= 3600:
        return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def usage_lines(usage: dict) -> tuple[str, str]:
    """(elapsed, warning) from a ``liveUsage`` payload. The warning is empty
    unless the conversation is about to end for silence."""
    try:
        seconds = float(usage.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    left = usage.get("silence_left_s")
    warning = ""
    if left is not None:
        try:
            n = max(0, int(round(float(left))))
        except (TypeError, ValueError):
            n = -1
        if 0 <= n <= SILENCE_WARNING_S:
            warning = tr_n("Ending in {n} s unless you speak", "Ending in {n} s unless you speak",  # tr: {n} is whole seconds, "s" the short unit; one line under the live button
                           n)
    return clock(seconds), warning


def cost_words(usage: dict) -> str:
    """The quiet cost line of a ``liveUsage`` payload ("≈ $0.04 so far"), or "" (the practice
    demo, or no cost reported). Always an estimate: the provider's bill is what counts."""
    from ..core.spending import money

    if not isinstance(usage, dict) or usage.get("free") or "cost_usd" not in usage:
        return ""
    try:
        cost = float(usage.get("cost_usd") or 0.0)
    except (TypeError, ValueError):
        return ""
    return tr("≈ {amount} so far", amount=money(cost))  # tr: the estimated cost of the conversation so far, under the live button and on the orb; {amount} is money such as $0.04


# --------------------------------------------------------------------------- the live button


ORB_SIZE = 40.0  # the orb inside the live button, in DIPs


def orb_live_state(state: str) -> str:
    """The orb's live state for the button's state ("off" for anything that is not a conversation)."""
    from .bridge import LIVE_STATES

    return state if state in LIVE_STATES else "off"


class LiveButton(QAbstractButton):
    """The panel's main control: a large capsule of glass with one line saying
    what the conversation is doing. Click to start a conversation, click again
    to end it.

    Off, an orange drop with a microphone invites you to start. While a
    conversation is on the drop is the orb itself, the same glass drop the
    desktop shows, driven by the same live state and voice level: it swells and
    ripples while you speak, swirls while it thinks and glows while it speaks.
    The time runs beside it and a labelled End pill says how to stop. The
    capsule stays glass in both themes; only the orb carries colour.
    """

    HEIGHT = 72

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        from .overlay_model import OrbModel

        self.state = "off"
        self.label = ""
        self.muted = False
        self.mic = 0.0
        self.speaker = 0.0
        self.elapsed = ""
        self.keys: list[str] = []
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fx = SG.Fx(self)
        self._on = SG.Animator(self, lambda _v: self.update(), 0.0)
        # The orb: the overlay's own model, resting at (0, 0) and painted where the drop sits.
        self.orb = OrbModel()
        self.orb.animate = False
        self.orb.set_home((0.0, 0.0), self._now())
        self.orb.advance(self._now())  # placed and fully present from the start
        self._tick = QTimer(self)
        self._tick.setSingleShot(True)
        self._tick.timeout.connect(self.update)
        self.frames = 0  # orb frames painted (tests: nothing moves while off or with motion off)
        self._elided = False  # the last paint had to shorten the words
        self._sync_names()

    @staticmethod
    def _now() -> float:
        return time.monotonic() * 1000.0

    # state ------------------------------------------------------------
    def text_now(self) -> str:
        return live_words(self.state, self.label, self.muted)

    def is_on(self) -> bool:
        return is_on(self.state)

    def set_state(self, state: str, label: str = "") -> None:
        self.state = state or "off"
        self.label = label or ""
        on = is_on(self.state)
        self._on.to(1.0 if on else 0.0, theme.DUR_STATE)
        if not on:
            self.muted = False
            self.mic = self.speaker = 0.0
            self.elapsed = ""
        self.orb.set_live(orb_live_state(self.state) if on else "off", "", self._now())  # "off" also unmutes it
        self._sync_names()
        self.update()

    def _sync_names(self) -> None:
        if self.is_on():
            name = tr("End conversation")  # tr: accessible name of the live button while a conversation is on
            tip = tr("End the conversation")  # tr: tooltip of the live button
        else:
            name = tr("Start talking")
            tip = tr("Start a conversation. Talk freely; it ends after a quiet minute.")  # tr: tooltip of the live button
        self.setAccessibleName(name)
        words = self.text_now()
        self.setAccessibleDescription(words)
        # The words were shortened to fit: the tooltip carries them whole.
        self.setToolTip(f"{words}\n{tip}" if self._elided else tip)

    def set_keys(self, keys: Sequence[str]) -> None:
        self.keys = list(keys)
        self.update()

    def set_muted(self, muted: bool) -> None:
        """The microphone is muted in the conversation: the words say so (for screen readers too),
        and the orb in the button shows it."""
        muted = bool(muted) and self.is_on()
        changed = self.orb.set_muted(muted, self._now())
        if muted != self.muted:
            self.muted = muted
            self._sync_names()
            changed = True
        if changed:
            self.update()

    def set_level(self, mic: float, speaker: float) -> None:
        if not self.is_on():
            return
        self.mic = max(0.0, min(1.0, float(mic)))
        self.speaker = max(0.0, min(1.0, float(speaker)))
        if self.orb.set_levels(self.mic, self.speaker):
            self.update()

    def levels(self) -> tuple[float, float]:
        """(microphone, speaker) as the orb last heard them; (0, 0) while off."""
        return (self.mic, self.speaker)

    def set_elapsed(self, text: str) -> None:
        self.elapsed = text if self.is_on() else ""
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._tick.stop()
        super().hideEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(400, self.HEIGHT)

    # the orb's clock ------------------------------------------------------
    def _advance_orb(self) -> None:
        """Step the orb to now and decide when it next needs a frame: only while
        a conversation is on, shown, and animation is allowed; otherwise one still."""
        animate = motion.enabled()
        if animate != self.orb.animate:
            self.orb.animate = animate
        wake = self.orb.advance(self._now())
        self.orb.dirty = False
        if animate and self.is_on() and self.isVisible() and wake is not None:
            self._tick.start(max(16, int(wake)))
        else:
            self._tick.stop()

    @staticmethod
    def end_word() -> str:
        return tr("End@@ends the conversation")  # tr: a small pill in the live button that ends the conversation; keep it short (not the End key)

    def _mirror(self, rect: QRectF) -> QRectF:
        """``rect`` (laid out left to right) on the mirrored side while right to left."""
        return i18n.mirror_rect(rect, float(self.width()), self.isRightToLeft())

    def _end_pill_ltr(self) -> QRectF:
        body = SG.body_rect(self.rect())
        f = theme.font(10.5, 600)
        w = QFontMetricsF(f).horizontalAdvance(self.end_word()) + 16 + 12 + 18
        h = 34.0
        return QRectF(body.right() - 16 - w, body.center().y() - h / 2, w, h)

    def end_pill_rect(self) -> QRectF:
        """Where the labelled End pill sits (local coordinates): at the trailing
        end, the right in left-to-right and the left in right-to-left."""
        return self._mirror(self._end_pill_ltr())

    @staticmethod
    def _fit_wrapped(words: str, rect: QRectF, sizes: Sequence[float] = (10.5, 9.5)) -> tuple:
        """(font, text) for wrapped words that fit ``rect``: each size in turn,
        then the last one shortened at a word with an ellipsis."""
        flags = int(Qt.TextFlag.TextWordWrap)
        f = theme.font(sizes[0], 600, text=words)
        for size in sizes:
            f = theme.font(size, 600, text=words)
            if QFontMetricsF(f).boundingRect(QRectF(0, 0, rect.width(), 10000), flags, words).height() <= rect.height():
                return f, words
        fm = QFontMetricsF(f)
        cut = words.split(" ")
        while len(cut) > 1:
            cut.pop()
            shown = " ".join(cut).rstrip(",.;:") + "\u2026"
            if fm.boundingRect(QRectF(0, 0, rect.width(), 10000), flags, shown).height() <= rect.height():
                return f, shown
        return f, fm.elidedText(words, Qt.TextElideMode.ElideRight, rect.width())

    # paint ------------------------------------------------------------
    def paintEvent(self, _event) -> None:  # noqa: N802
        from .widgets import keycaps_width, paint_glyph, paint_keycaps

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        body = SG.body_rect(self.rect())
        r = body.height() / 2
        on = self._on.value
        live = self.is_on()
        error = self.state == "error"
        dark = SG.is_dark()
        # Everything below is laid out left to right and placed with ``m``, which
        # mirrors it while right to left: the drop leads, the End pill trails.
        # Glyphs (microphone, stop, the orb) and the words themselves are not mirrored.
        m = self._mirror
        with SG.press_scale(p, body, self.fx.press):
            SG.paint_control(p, body, r, self.fx, kind="secondary", enabled=self.isEnabled(),
                             rest=0.95 + 0.25 * on)

            # the drop at the leading end: orange with a microphone; the orb itself while a conversation is on
            d = body.height() - 14
            disc = m(QRectF(body.left() + 7, body.top() + 7, d, d))
            if on < 0.99:
                p.save()
                p.setOpacity(1.0 - on)
                top, bottom = SG.accent_fill()
                SG.paint_filled(p, disc, d / 2, top, bottom, lift=0.4 * self.fx.hover)
                g = 22.0
                paint_glyph(p, "mic", QRectF(disc.center().x() - g / 2, disc.center().y() - g / 2, g, g),
                            SG.ink("on-accent"), 1.7)
                p.restore()
            if on > 0.01 and live:
                self._advance_orb()
                frame = self.orb.frame(self._now())
                p.save()
                p.setOpacity(on)
                SG.paint_orb_at(p, disc.center(), ORB_SIZE, frame, dark=dark)
                p.restore()
                self.frames += 1
            else:
                self._tick.stop()

            # the words
            x = body.left() + 7 + d + 16
            right = body.right() - 20
            if live:
                pill = self._end_pill_ltr()
                SG.paint_control(p, m(pill), pill.height() / 2, None, kind="secondary", rest=1.5)
                s = 10.0
                stop = QRectF(pill.left() + 14, pill.center().y() - s / 2, s, s)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(SG.ink("danger"))
                p.drawPath(glass.squircle(m(stop), 2.5))
                f_end = theme.font(10.5, 600)
                p.setFont(f_end)
                p.setPen(SG.ink("text"))
                p.drawText(m(QRectF(stop.right() + 8, pill.top(), pill.right() - stop.right() - 8, pill.height())),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self.end_word())
                right = pill.left() - 12
                if self.elapsed:
                    f_time = theme.font(10.5, 600)
                    time_w = QFontMetricsF(f_time).horizontalAdvance(self.elapsed) + 4
                    p.setFont(f_time)
                    p.setPen(SG.ink("muted"))
                    # AlignRight is the trailing side: next to the End pill in both directions.
                    p.drawText(m(QRectF(right - time_w, body.top(), time_w, body.height())),
                               int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), self.elapsed)
                    right -= time_w + 12
            elif self.keys and not error:
                kw = keycaps_width(self.keys)
                if right - kw > x + 130:
                    caps = m(QRectF(right - kw, body.center().y() - 13, kw, 26))
                    paint_keycaps(p, caps.topLeft(), self.keys, muted=True)
                    right -= kw + 14
            words = self.text_now()
            f = theme.font(13, 600, text=words)
            p.setFont(f)
            if error:
                p.setPen(SG.ink("danger"))
            else:
                p.setPen(SG.text_color(self.isEnabled()))
            # AlignLeft is the leading side: beside the drop in both directions.
            if error:
                text_rect = QRectF(x, body.top() + 6, right - x, body.height() - 12)
                f, shown = self._fit_wrapped(words, text_rect)
                p.setFont(f)
                p.drawText(m(text_rect),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                           shown)
            else:
                text_rect = QRectF(x, body.top(), right - x, body.height())
                flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
                shown = words
                if QFontMetricsF(f).horizontalAdvance(words) > text_rect.width():
                    # A long line (a step title, a longer language) steps down, then takes
                    # two lines, and only then shortens (the tooltip has it whole).
                    f = theme.font(11, 600, text=words)
                    if QFontMetricsF(f).horizontalAdvance(words) > text_rect.width():
                        text_rect = text_rect.adjusted(0, 6, 0, -6)
                        f, shown = self._fit_wrapped(words, text_rect, (11,))
                        flags |= Qt.TextFlag.TextWordWrap
                    p.setFont(f)
                p.drawText(m(text_rect), int(flags), shown)
        if error:
            SG.paint_focus_ring(p, body, r, 0.9, SG.ink("danger"))
        SG.paint_focus_ring(p, body, r, self.fx.focus)
        p.end()
        elided = shown != words
        if elided != self._elided:
            self._elided = elided
            self._sync_names()


# --------------------------------------------------------------------------- the mute button


def mute_words(muted: bool) -> str:
    """What the mute control says: what a click does now."""
    if muted:
        return tr("Unmute microphone")  # tr: the small button beside the orb (and a menu item) while the microphone is muted in a conversation
    return tr("Mute microphone")  # tr: the small button beside the orb (and a menu item) during a conversation; Voxling stops hearing you until you unmute


class MuteButton(QAbstractButton):
    """A glass capsule under the live button while a conversation is on: a
    microphone and "Mute microphone", or the microphone struck through and
    "Unmute microphone" while it is muted. Clicking asks the controller
    (``muteToggleRequested``); the look follows ``liveMuted``."""

    PAD_X = 16.0
    GLYPH = 18.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.muted = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(SG.CONTROL_H)
        self.fx = SG.Fx(self)
        self._sync()

    def set_muted(self, muted: bool) -> None:
        if bool(muted) != self.muted:
            self.muted = bool(muted)
            self._sync()
            self.updateGeometry()
            self.update()

    def _sync(self) -> None:
        words = mute_words(self.muted)
        self.setText(words)
        self.setAccessibleName(words)
        self.setToolTip(tr("Voxling does not hear you while the microphone is muted."))  # tr: Read by screen readers for the mute button beside the orb

    def _font(self):
        return theme.font(10.5, 600, text=self.text())

    def sizeHint(self) -> QSize:  # noqa: N802
        w = QFontMetricsF(self._font()).horizontalAdvance(self.text())
        return QSize(int(w + self.GLYPH + 8 + 2 * self.PAD_X + 2 * SG.FOCUS_PAD + 1), SG.CONTROL_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        from .widgets import paint_glyph

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        body = SG.body_rect(self.rect())
        r = body.height() / 2
        enabled = self.isEnabled()
        with SG.press_scale(p, body, self.fx.press):
            # Muted, it stays a little pressed in (checked glass); the words say what a click does.
            SG.paint_control(p, body, r, self.fx, kind="secondary", enabled=enabled, checked=self.muted)
            color = SG.text_color(enabled)
            # The microphone leads: on the left, or on the right while right to left (it is never mirrored).
            g = self.GLYPH
            lx = body.left() + self.PAD_X
            glyph = i18n.mirror_rect(QRectF(lx, body.center().y() - g / 2, g, g), float(self.width()), self.isRightToLeft())
            paint_glyph(p, "mic-off" if self.muted else "mic", glyph, color, 1.6)
            p.setFont(self._font())
            p.setPen(color)
            text = i18n.mirror_rect(QRectF(lx + g + 8, body.top(), body.right() - self.PAD_X - (lx + g + 8), body.height()),
                                    float(self.width()), self.isRightToLeft())
            p.drawText(text, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self.text())
        SG.paint_focus_ring(p, body, r, self.fx.focus)
        p.end()


# --------------------------------------------------------------------------- captions


@dataclass
class Line:
    who: str  # "you" | "voxling"
    text: str
    final: bool
    born: float = field(default_factory=time.monotonic)


class CaptionsView(QWidget):
    """What was said, as a short conversation: you at the trailing side in a
    bubble of glass (the right, or the left while the UI is right to left),
    Voxling at the leading side in plain words on the glass. Newest at the bottom.
    Every line is painted at full strength: what no longer fits at the top is
    left out whole (a line of text is never shown faded or cut). Each line
    reads in its own direction, by its first letter, whatever the UI's: an
    Arabic line reads and aligns right to left in an English UI, an English
    line left to right in an Arabic one. Captions are what was said: they are
    never translated."""

    KEEP = 12
    MAX_HEIGHT = 196
    GAP = 8.0
    BUBBLE_PAD = (12.0, 7.0)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.entries: list[Line] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._arrive = SG.Animator(self, lambda _v: self.update(), 1.0)
        self.setAccessibleName(tr("Conversation"))  # tr: accessible name of the live captions (what you and Voxling said)

    # data -------------------------------------------------------------
    def add(self, who: str, text: str, final: bool) -> None:
        who = "you" if who == "you" else "voxling"
        text = (text or "").strip()
        last = self.entries[-1] if self.entries else None
        if last is not None and last.who == who and not last.final:
            if text:
                last.text = text
            last.final = bool(final)
            if not last.text:
                self.entries.pop()
        elif text:
            self.entries.append(Line(who, text, bool(final)))
            del self.entries[:-self.KEEP]
            self._arrive.set(0.0)
            self._arrive.to(1.0, theme.DUR_STATE)
        self.setAccessibleDescription(self.entries[-1].text if self.entries else "")
        self.updateGeometry()
        self.update()

    def clear(self) -> None:
        self.entries.clear()
        self.updateGeometry()
        self.update()

    def lines(self) -> list[tuple[str, str, bool]]:
        return [(e.who, e.text, e.final) for e in self.entries]

    # layout -----------------------------------------------------------
    def _font(self, who: str):
        return theme.font(11.5, 400) if who == "voxling" else theme.font(10.5)

    def _box(self, line: Line, width: float) -> tuple[float, float]:
        """(text width, text height) for a line inside the column it may use."""
        max_w = width * (0.86 if line.who == "voxling" else 0.78) - (2 * self.BUBBLE_PAD[0] if line.who == "you" else 0)
        layout = self._layout(line, max_w)
        w = max((layout.lineAt(i).naturalTextWidth() for i in range(layout.lineCount())), default=0.0)
        h = layout.boundingRect().height()
        return min(max_w, w + 1), h

    def _layout(self, line: Line, width: float) -> QTextLayout:
        layout = QTextLayout(line.text, theme.for_text(self._font(line.who), line.text))
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        rtl = SG.text_is_rtl(line.text)
        opt.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
        # Absolute: the line's own direction decides its side, not the widget's.
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        opt.setAlignment(side | Qt.AlignmentFlag.AlignAbsolute)
        layout.setTextOption(opt)
        layout.beginLayout()
        y = 0.0
        while True:
            ln = layout.createLine()
            if not ln.isValid():
                break
            ln.setLineWidth(max(40.0, width))
            ln.setPosition(QPointF(0, y))
            y += ln.height()
        layout.endLayout()
        return layout

    def _heights(self, width: float) -> list[float]:
        out = []
        for e in self.entries:
            _w, h = self._box(e, width)
            out.append(h + (2 * self.BUBBLE_PAD[1] if e.who == "you" else 0))
        return out

    def content_height(self, width: float) -> float:
        hs = self._heights(width)
        return sum(hs) + self.GAP * max(0, len(hs) - 1)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        if not self.entries:
            return 0
        return int(min(self.MAX_HEIGHT, self.content_height(float(width))) + 2)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(400, self.heightForWidth(400))

    # paint ------------------------------------------------------------
    MIN_OPACITY = 0.85  # no text is ever painted fainter than this: it is readable, or it is not there

    def paint_plan(self) -> list[tuple[Line, QRectF, float, int, int]]:
        """What the next paint draws, newest last: (line, box, opacity, first
        text line, last text line + 1). Lines are bottom-aligned; a turn that
        no longer fits at the top keeps only its text lines that fit whole (a
        bubble of yours is shown whole or not at all). Nothing is faded by age."""
        width = float(self.width())
        y = float(self.height())
        out: list[tuple[Line, QRectF, float, int, int]] = []
        for e in reversed(self.entries):
            tw, th = self._box(e, width)
            bubble = e.who == "you"
            bw = tw + (2 * self.BUBBLE_PAD[0] if bubble else 0)
            bh = th + (2 * self.BUBBLE_PAD[1] if bubble else 0)
            top = y - bh
            trailing = bubble != self.isRightToLeft()  # yours trail, Voxling's lead; mirrored right to left
            x = width - bw if trailing else 0.0
            if top >= 0.0:
                layout = self._layout(e, tw)
                out.append((e, QRectF(x, top, bw, bh), 1.0, 0, layout.lineCount()))
                y = top - self.GAP
                continue
            if not bubble:
                layout = self._layout(e, tw)
                first = 0
                while first < layout.lineCount() and top + layout.lineAt(first).y() < 0.0:
                    first += 1
                if first < layout.lineCount():
                    out.append((e, QRectF(x, top, bw, bh), 1.0, first, layout.lineCount()))
            break
        out.reverse()
        return out

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self.entries:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setClipRect(QRectF(self.rect()))
        arrive = self._arrive.value
        newest = self.entries[-1]
        for e, rect, opacity, first, last in self.paint_plan():
            bubble = e.who == "you"
            # The newest line slides up into place; it does not fade in.
            dy = 8.0 * (1.0 - arrive) if (e is newest and arrive < 1.0) else 0.0
            p.save()
            p.setOpacity(max(self.MIN_OPACITY, opacity))
            p.translate(0, dy)
            if bubble:
                glass.paint_inner(p, rect, min(16.0, rect.height() / 2), dark=SG.is_dark(), strength=1.25)
                origin = QPointF(rect.x() + self.BUBBLE_PAD[0], rect.y() + self.BUBBLE_PAD[1])
                tw = rect.width() - 2 * self.BUBBLE_PAD[0]
            else:
                origin = QPointF(rect.x(), rect.y())
                tw = rect.width()
            # Your words still being heard are the secondary ink (4.5:1 on glass), never fainter.
            color = SG.ink("muted") if (bubble and not e.final) else SG.ink("text")
            p.setPen(color)
            layout = self._layout(e, tw)
            for i in range(first, last):
                layout.lineAt(i).draw(p, origin)
            p.restore()
