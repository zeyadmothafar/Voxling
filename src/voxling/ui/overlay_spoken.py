"""Voxling's caption while it speaks: each word appears when it is heard, and nothing else moves.

The words come in with ``bridge.voiceCaption``: the line so far, and how much of it has been spoken. The words that
are known but not spoken yet are laid out and never drawn, so a word appears where it will stay: it does not shift
when more follow, in Arabic with English names in it neither.

What moves, and when:

- a new word fades in where it is;
- a full row rolls up, once, on the way to the next row's first word. Two rows show;
- the glass is as wide as the sentence when the whole sentence is known and fits in one row, and at its full width
  otherwise. It opens with that width, grows only between sentences, and never gets narrower while it is shown.

``SpokenCaption`` is state on an explicit clock (ms), like the models of ``overlay_model``; ``SpokenBlock`` is that
state laid out; ``paint_spoken`` draws it. ``Overlay`` places it as it places the other captions.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter

from . import theme
from .overlay_geometry import Box, Tween, clamp, ease_out, is_rtl
from .overlay_glass import Placed, capsule, paint_glass, paint_shadow
from .overlay_model import CAPTION_FADE_MS, CAPTION_LINGER_MS, Wake, soonest
from .overlay_paint import (
    CAPTION_PAD_X,
    CAPTION_PAD_Y,
    CAPTION_RADIUS,
    caption_font,
    run_layout,
)

ROWS = 2  # how many rows show
WORD_MS = 160.0  # a new word fading in
WORD_STEPS = 5  # ... in so many steps: a word costs this many small repaints
ROLL_MS = float(theme.DUR_STATE)  # a row rolling up, the glass growing
SETTLE_MS = 220.0  # a caption waits this long for the end of a short sentence, to open at the right width
KEEP_LINES = 3  # Voxling's lines (a step, an answer) kept to roll out of sight

_SENTENCE_END = re.compile(r"[.!?\u061f\u3002\u2026]+[\"'\u201d\u2019\u00bb)\]]*(?=\s|$)")


@dataclass
class _Line:
    n: int
    text: str = ""  # what is laid out: all the words known so far
    spoken: int = 0  # characters of it that were heard
    final: bool = False
    skip: int = 0  # characters that were shown in a caption that has gone: this one starts after them
    born: list[tuple[int, int, float]] = field(default_factory=list)  # (from, up to this character, heard at)


class _Word(NamedTuple):
    start: int
    end: int
    runs: tuple[Any, ...]  # QGlyphRun
    x0: float  # from the row's left edge; right to left, from its right edge (so it is negative)
    x1: float


class _Row(NamedTuple):
    start: int
    end: int
    y: float
    height: float
    width: float  # of its words
    words: tuple[_Word, ...]
    edge: float  # the x its glyphs count from: 0, or right to left where the row starts at the right


class _Laid(NamedTuple):
    rows: tuple[_Row, ...]
    height: float
    rtl: bool
    keep: Any  # the QTextLayout: its glyph runs share its data


def lay_out(text: str, width: float) -> _Laid:
    """One line of Voxling's, wrapped to ``width``, with the glyphs of every word."""
    rtl = is_rtl(text)
    layout, _, height = run_layout(text, caption_font(), width, rtl)
    rows = []
    for i in range(layout.lineCount()):
        ln = layout.lineAt(i)
        start, end = ln.textStart(), ln.textStart() + ln.textLength()
        words = []
        for m in re.finditer(r"\S+", text[start:end]):
            a, b = start + m.start(), start + m.end()
            runs = tuple(ln.glyphRuns(a, b - a))
            boxes = [r.boundingRect() for r in runs]
            x0 = min((r.left() for r in boxes), default=0.0)
            x1 = max((r.right() for r in boxes), default=0.0)
            words.append(_Word(a, b, runs, x0, x1))
        edge = max((w.x1 for w in words), default=0.0) if rtl else 0.0
        words = [w._replace(x0=w.x0 - edge, x1=w.x1 - edge) for w in words]
        rows.append(_Row(start, end, ln.y(), ln.height(), math.ceil(ln.naturalTextWidth()), tuple(words), edge))
    return _Laid(tuple(rows), height, rtl, layout)


class SpokenBlock:
    """What the caption shows in one frame. ``text``: the words on the screen, no other."""

    __slots__ = ("text", "rtl", "width", "height", "key", "rows", "scroll", "inner", "fading")

    def __init__(self) -> None:
        self.text = ""
        self.rtl = False
        self.width = self.height = 0.0  # of the text area, as large as this caption can get
        self.key: tuple[Any, ...] = ()  # changes when anything but the newest words does
        self.rows: list[tuple[float, _Row, bool, list[tuple[_Word, float]]]] = []  # y, row, rtl, (word, strength)
        self.scroll = 0.0
        self.inner = (0.0, 0.0)  # the text area now
        self.fading: tuple[Any, ...] = ()


class SpokenCaption:
    """The words of Voxling's answer that have been heard, as rows that roll up."""

    def __init__(self) -> None:
        self.on = False  # this conversation's captions follow the voice (else they come as whole sentences)
        self.animate = True
        self.fade = Tween(0.0)
        self.expire: float | None = None
        self.lines: list[_Line] = []
        self.state = "gone"  # gone | waiting (for the width it opens with) | shown | leaving
        self._since = 0.0  # when its first word was heard
        self._seen = (-1, 0)  # (line, characters) heard so far: a caption that opens later does not show them again
        self._solid = (-1, 0)  # ... and those last drawn at full strength
        self._width = Tween(0.0, ease_out)
        self._height = Tween(0.0, ease_out)
        self._scroll = Tween(0.0, ease_out)
        self._laid: dict[tuple[str, int], _Laid] = {}
        self._base = 0.0  # the height of the lines that were dropped at the top
        self._still: tuple[float, SpokenBlock] | None = None  # (room, the caption) while nothing in it changes

    # -- what happened

    def begin(self, now: float) -> None:
        """A conversation starts whose words come with the voice."""
        self.reset(now)
        self.on = True

    def reset(self, now: float) -> None:
        self.on = False
        self._seen = self._solid = (-1, 0)
        self.clear(now)

    def heard(self, line: int, text: str, spoken: int, final: bool, now: float) -> None:
        """``spoken`` characters of this line have been heard."""
        self._still = None
        spoken = max(0, min(int(spoken), len(text)))
        entry = next((x for x in self.lines if x.n == line), None) if self.state != "gone" else None
        before = self._seen[1] if self._seen[0] == line else 0
        if spoken > before or entry is None and self.state != "gone":
            if self.state == "gone":
                self._start(now)
            elif self.state == "leaving":  # more words: it stays, and they go on below
                self._open(now)
        elif entry is None:
            return  # nothing new was heard, and the caption has gone
        if entry is None:
            entry = _Line(line, spoken=before, skip=before)
            self.lines.append(entry)
        entry.text, entry.final = text, bool(final)
        if spoken > entry.spoken:
            entry.born = [b for b in entry.born if now - b[2] < WORD_MS]
            entry.born.append((entry.spoken, spoken, now if self.animate else now - WORD_MS))
            entry.spoken = spoken
        self._seen = (line, max(spoken, before))
        if self.state == "waiting" and self._settled(now):
            self._open(now)
        if self.state != "leaving":
            self.expire = now + CAPTION_LINGER_MS if all(x.final for x in self.lines) else None

    def passed(self, line: int, spoken: int) -> None:
        """Words that were heard while captions were off: they are not shown later."""
        self._seen = (line, max(0, int(spoken)))

    def settle(self, now: float) -> None:
        """The conversation is over: what shows stays a moment, then fades."""
        for x in self.lines:
            x.final = True
        if self.state in ("waiting", "shown") and self.expire is None:
            self.expire = now + CAPTION_LINGER_MS

    def clear(self, now: float) -> None:
        self.expire = None
        if self.state == "shown":
            self.state = "leaving"
            self.fade.to(0.0, now, CAPTION_FADE_MS if self.animate else 0.0)
        elif self.state == "waiting":
            self.state = "gone"
            self.lines.clear()

    def advance(self, now: float) -> Wake:
        if self.expire is not None and now >= self.expire:
            self.clear(now)
        wake: Wake = None
        if self.state == "waiting":
            if self._settled(now):
                self._open(now)
            else:
                wake = max(1.0, self._since + SETTLE_MS - now)
        if any(x.active(now) for x in (self.fade, self._width, self._height, self._scroll)):
            wake = 0.0
        elif self.state == "leaving":
            self.state = "gone"
            self.lines.clear()
        if any(now - t < WORD_MS for x in self.lines for *_, t in x.born):
            wake = soonest(wake, WORD_MS / WORD_STEPS)
        if self.expire is not None:
            wake = soonest(wake, max(1.0, self.expire - now))
        return wake

    def opacity(self, now: float) -> float:
        return self.fade.value(now) if self.lines else 0.0

    def moving(self, now: float) -> bool:
        """The glass grows or a row rolls: every frame counts."""
        return self._width.active(now) or self._height.active(now) or self._scroll.active(now)

    def forget_layouts(self) -> None:
        """The fonts changed (another interface language)."""
        self._laid.clear()
        self._still = None

    # -- inside

    def _start(self, now: float) -> None:
        self.lines.clear()
        self._still = None
        self.state, self._since = "waiting", now
        self._base = 0.0
        for tween in (self.fade, self._width, self._height, self._scroll):
            tween.set(0.0)

    def _open(self, now: float) -> None:
        self.state = "shown"
        self.fade.to(1.0, now, float(theme.DUR_STATE) if self.animate else 0.0)

    def _settled(self, now: float) -> bool:
        """The caption may open: its first sentence is known to the end, or it waited long enough."""
        line = self.lines[0]
        return (line.final or bool(_SENTENCE_END.search(line.text, line.skip)) or now - self._since >= SETTLE_MS)

    def _lay(self, line: _Line, width: float) -> _Laid:
        text = line.text[line.skip:].lstrip()
        key = (text, round(width))
        laid = self._laid.get(key)
        if laid is None:
            if len(self._laid) > 24:
                self._laid.clear()
            laid = self._laid[key] = lay_out(text, width)
        return laid

    @staticmethod
    def _offset(line: _Line) -> int:
        """Where the laid out text starts in the line."""
        rest = line.text[line.skip:]
        return line.skip + len(rest) - len(rest.lstrip())

    def _room_for(self, line: _Line, laid: _Laid, spoken: int, room: float) -> float:
        """How wide the text area must be for the sentence that is spoken now (or comes next)."""
        text = line.text[self._offset(line):]
        ends = [m.end() for m in _SENTENCE_END.finditer(text)]
        end = next((e for e in ends if e > spoken), None)
        if end is None:
            if text[spoken:].strip() or not (line.final or ends and ends[-1] == spoken):
                return room  # the sentence goes on, nobody knows how far
            end = spoken
        first = laid.rows[0]
        if len(laid.rows) > 1 and end > first.end:
            return room
        inside = [w for w in first.words if w.start < end]
        if not inside:
            return 0.0
        return min(room, math.ceil(-min(w.x0 for w in inside) if laid.rtl else max(w.x1 for w in inside)) + 1.0)

    def frame(self, now: float, room: float) -> SpokenBlock | None:
        """The caption now, with at most ``room`` for the text. None: nothing to show."""
        if not self.lines or self.opacity(now) <= 0.0:
            return None
        if self._still is not None and self._still[0] == room:
            return self._still[1]
        moving = ROLL_MS if self.animate else 0.0
        while len(self.lines) > KEEP_LINES and not self._scroll.active(now):
            self._base += self._lay(self.lines[0], room).height
            del self.lines[0]
        placed: list[tuple[float, _Row, _Line, _Laid, int]] = []
        y, want = self._base, 0.0
        for i, line in enumerate(self.lines):
            laid = self._lay(line, room)
            spoken = line.spoken - self._offset(line)
            if spoken <= 0:
                continue
            reach = spoken
            newest = i == len(self.lines) - 1
            if newest and not line.final and not _SENTENCE_END.search(line.text[:line.spoken][-3:]):
                reach += 2  # within a sentence the next row comes up as soon as this one is full
            rows = [r for r in laid.rows if r.start < reach]
            placed.extend((y + r.y, r, line, laid, spoken) for r in rows)
            want = max(want, self._room_for(line, laid, spoken, room) if newest else max(r.width for r in rows))
            y += sum(r.height for r in rows) if newest else laid.height
        if not placed:
            return None
        shown = placed[-ROWS:]
        top = shown[0][0]
        height = shown[-1][0] + shown[-1][1].height - top
        want = min(room, max(want, self._width.target))
        fresh = self._height.target == 0.0
        for tween, target in ((self._width, want), (self._height, height), (self._scroll, top)):
            if fresh:
                tween.set(target)
            elif tween.target != target:
                tween.to(target, now, moving)

        block = SpokenBlock()
        scroll, tall = self._scroll.value(now), self._height.value(now)
        block.scroll, block.inner = scroll, (self._width.value(now), tall)
        block.width, block.height = room, ROWS * max(r.height for _, r, *_ in placed)
        block.rtl = placed[-1][3].rtl
        fading: list[tuple[bool, float, float, float, float, float]] = []
        solid = self._solid
        texts = []
        for ry, row, line, laid, spoken in placed:
            if ry + row.height <= scroll + 0.5 or ry >= scroll + tall - 0.5 and not self._height.active(now):
                continue
            offset = self._offset(line)
            words = []
            for w in row.words:
                if w.end > spoken:
                    break
                alpha = 1.0
                for since, upto, t in line.born:
                    if since <= w.start + offset < upto:
                        k = clamp((now - t) / WORD_MS, 0.0, 1.0)
                        alpha = math.ceil(ease_out(k) * WORD_STEPS) / WORD_STEPS if k < 1.0 else 1.0
                        break
                words.append((w, alpha))
                at = offset + w.start  # (a row may break inside "seventy-six")
                texts.append((" " if texts and line.text[at - 1: at].strip() == "" else "") + line.text[at: offset + w.end])
                if alpha < 1.0 or (line.n, w.end + offset) > self._solid:  # (or it became solid since the last frame)
                    fading.append((laid.rtl, w.x0, ry - scroll, w.x1 - w.x0, row.height, alpha))
                    if alpha == 1.0:
                        solid = max(solid, (line.n, w.end + offset))
            block.rows.append((ry - scroll, row, laid.rtl, words))
        block.text = "".join(texts)
        self._solid = solid
        block.fading = tuple(fading)
        block.key = (round(scroll, 2), round(tall, 2), round(block.inner[0], 1))
        if not fading and not self.moving(now):
            self._still = (room, block)
        return block


def spoken_size(block: SpokenBlock) -> tuple[float, float]:
    """The glass now, in DIPs."""
    return block.inner[0] + 2 * CAPTION_PAD_X, block.inner[1] + 2 * CAPTION_PAD_Y


def fading_box(box: Box, block: SpokenBlock) -> Box | None:
    """Where the words that are fading in are, given the caption's glass: only that is repainted for them."""
    if not block.fading:
        return None
    x0, y0, x1, y1 = 1e9, 1e9, -1e9, -1e9
    for rtl, x, y, w, h, _ in block.fading:
        left = (box[0] + box[2] - CAPTION_PAD_X if rtl else box[0] + CAPTION_PAD_X) + x
        x0, x1 = min(x0, left), max(x1, left + w)
        y0, y1 = min(y0, box[1] + CAPTION_PAD_Y + y), max(y1, box[1] + CAPTION_PAD_Y + y + h)
    return (x0 - 3.0, y0 - 2.0, x1 - x0 + 6.0, y1 - y0 + 4.0)


def paint_spoken(p: QPainter, box: Box, block: SpokenBlock, *, dark: bool, color: QColor, placed: Placed | None,
                 clarity: float, opacity: float, rise: float = 0.0) -> None:
    """The glass, and the words that were heard on it."""
    if opacity <= 0.0:
        return
    rect = QRectF(box[0], box[1] + rise, box[2], box[3])
    r = min(CAPTION_RADIUS, box[3] / 2.0)
    p.save()
    p.setOpacity(p.opacity() * opacity)
    paint_shadow(p, rect, r, dark=dark)
    paint_glass(p, capsule(rect, r), rect, level="thin", dark=dark, placed=placed, clarity=clarity, text=True)
    p.setClipRect(rect.adjusted(CAPTION_PAD_X * 0.5, 3.0, -CAPTION_PAD_X * 0.5, -3.0), Qt.ClipOperation.IntersectClip)
    p.setPen(color)
    base = p.opacity()
    tall = block.inner[1]
    for y, row, rtl, words in block.rows:
        # A row on its way out (or in) at the edge of the glass fades with it.
        inside = clamp((min(y + row.height, tall) - max(y, 0.0)) / row.height, 0.0, 1.0)
        x = rect.right() - CAPTION_PAD_X - row.edge if rtl else rect.left() + CAPTION_PAD_X
        at = QPointF(x, rect.top() + CAPTION_PAD_Y + y - row.y)
        for word, alpha in words:
            p.setOpacity(base * inside * alpha)
            for run in word.runs:
                p.drawGlyphRun(at, run)
    p.restore()
