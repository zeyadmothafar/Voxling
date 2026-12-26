"""The spending window: where the money for the AI services goes, day by day, in plain words.

Opened from Settings > Spending ("See the details"). Everything is read from the local spending
ledger (``core.spending_report``): estimates from the services' public prices, never the bill.

Two faces:

- **Your own key** (the user pays Google or OpenAI): dollars. This month at a glance (so far, today,
  a day on average, an estimate for the month's end), a bar for each day (this month, the last 30
  days, or an earlier month), what it went on, which service and model, the costliest
  conversations (each can open in History), the plain numbers (a conversation, an hour of
  conversation) and the limits from Settings > Spending.
- **A Voxling subscription** (a Voxling key is saved, ``core.subscription``): no dollars at all.
  The plan, the share of this month's allowance used, the hours of conversation left at the
  user's own pace, the day it resets, "Manage subscription", and every breakdown as a share of
  the allowance.

Charts are painted (QPainter) to the dataviz marks: one neutral hue for every bar, the orange only
on the selected day (The One Orange Rule), 4 px rounded data ends square at the baseline, hairline
grid, a dashed reference line for the average and a daily limit. Hover, click or the arrow keys
pick a day; the line under the chart reads it out, and is the chart's accessible description.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import private, service, spending, spending_report as R, subscription as S
from ..core.date_words import MONTHS, date_words
from . import glass, theme
from . import shell_glass as SG
from . import widgets as W
from .i18n import N_, tr, tr_n

log = logging.getLogger("voxling.ui.spending_window")

TOP_CONVERSATIONS = 5
_MONTHS_SHORT = (N_("Jan"), N_("Feb"), N_("Mar"), N_("Apr"), N_("May"), N_("Jun"),  # tr: short month name in a date
                 N_("Jul"), N_("Aug"), N_("Sep"), N_("Oct"), N_("Nov"), N_("Dec"))  # tr: short month name in a date
# What each kind is called on its own line (capitalised), as in "Conversations 70%".
KIND_TITLES: dict[str, str] = {
    "conversation": N_("Conversations"),  # tr: a row in "What it went on": spoken conversations
    "task": N_("Typed tasks"),  # tr: a row in "What it went on": requests typed in the Ask panel
    "screen": N_("Screen work"),  # tr: a row in "What it went on": Voxling working in an app's window step by step
    "check": N_("Checks"),  # tr: a row in "What it went on": quick looks that confirm what happened on screen
    "image": N_("Pictures"),  # tr: a row in "What it went on": generated images
    "voice": N_("Voice"),  # tr: a row in "What it went on": turning speech into text and text into speech
}
CSV_HEADERS = (N_("Date"), N_("Time of day"), N_("What"), N_("Service"),  # tr: a column of the exported spending record
               N_("Model"), N_("Estimated cost (US dollars)"),  # tr: a column of the exported spending record
               N_("Words in (tokens)"), N_("Words out (tokens)"),  # tr: a column of the exported spending record: the units services charge by
               N_("Conversation started"))  # tr: a column of the exported spending record
# A subscriber's export: no service, no model, no dollars (core.branding).
PLAN_CSV_HEADERS = (N_("Date"), N_("Time of day"), N_("What"),
                    N_("Share of allowance (%)"),  # tr: a column of a subscriber's exported record: percent of the monthly allowance
                    N_("Words in (tokens)"), N_("Words out (tokens)"), N_("Conversation started"))


# --------------------------------------------------------------------------- words for numbers


def isolate(text: str) -> str:
    """Right to left, a left-to-right number ("$3.00", "gemini-4-live") is set apart so it keeps its own order
    inside an Arabic sentence; left to right it is left as it is."""
    from .i18n import is_rtl

    return f"\u2066{text}\u2069" if text and is_rtl() else text


def money(usd: float) -> str:
    """``spending.money``, kept whole inside right-to-left text."""
    return isolate(spending.money(usd))



def percent_text(share: float) -> str:
    """0.62 -> "62%"; any use under half a percent -> "< 1%"."""
    share = max(0.0, float(share or 0.0))
    if share <= 0:
        return tr("{n}%", n=0)  # tr: a percentage, such as 62%; write it as your language does
    if share < 0.005:
        return tr("< 1%")  # tr: a percentage under one percent
    return tr("{n}%", n=int(round(min(share, 9.99) * 100)))  # tr: a percentage, such as 62%; write it as your language does


def day_text(d: date) -> str:
    return tr("{day} {month}", day=d.day, month=tr(_MONTHS_SHORT[d.month - 1]))  # tr: a short date such as "12 Dec": order it as your language does


def long_date_text(d: date) -> str:
    return tr(date_words(d))


def month_text(month: str) -> str:
    year, mon = (int(x) for x in month.split("-"))
    return tr("{month} {year}", month=tr(MONTHS[mon - 1]), year=year)  # tr: a month and its year, such as "December 2026"


def length_text(seconds: float) -> str:
    """How long a conversation was, in plain words: "under a minute", "14 min", "1 h 05 min"."""
    s = max(0.0, float(seconds or 0.0))
    if s < 60:
        return tr("under a minute")  # tr: how long a conversation was
    minutes = int(round(s / 60))
    if minutes < 60:
        return tr_n("{n} min", "{n} min", minutes)  # tr: how long a conversation was, in minutes (abbreviated)
    h, m = divmod(minutes, 60)
    return tr("{h} h {mm} min", h=h, mm=f"{m:02d}")  # tr: a duration: {h} hours and {mm} minutes (two digits), abbreviated


def hours_left_text(hours: float | None) -> str:
    if hours is None:
        return tr("Talk for a while and Voxling works out how long the rest lasts.")  # tr: a subscriber's allowance: no conversation yet to measure the pace
    if hours < 1:
        return tr("Less than an hour of conversation left at your usual pace.")  # tr: a subscriber's allowance
    n = int(math.floor(hours)) if hours < 10 else int(round(hours))
    return tr_n("About {n} hour of conversation left at your usual pace.",  # tr: a subscriber's allowance; {n} is a whole number of hours
                "About {n} hours of conversation left at your usual pace.", n)


def plan_left_text(status: S.SubscriptionStatus, folder: Path | None = None, now: float | None = None) -> str:
    """How long the rest lasts; nothing while the part for the first days is used up, when none of the rest can be used."""
    first = status.held_back(None if now is None else datetime.fromtimestamp(now, timezone.utc))
    return "" if first is not None and first.used_up else hours_left_text(plan_hours_left(status, folder, now))


def renewal_text(status: S.SubscriptionStatus) -> str:
    """When the allowance starts again; for a plan that was cancelled, when it ends. "" when neither is known, and for a plan
    that is off: nothing starts again then."""
    if not status.active:
        return ""
    words = []
    if status.resets_on and not status.last_month:
        words.append(tr("Resets on {date}.", date=long_date_text(status.resets_on)))  # tr: when the allowance starts again; {date} is a date such as "1 January 2027"
    if status.ends_at is not None:
        words.append(tr(service.plan_ends(status.ends_at)))
        if status.used_share < 1 or not status.last_month:
            words.append(tr("Your key works until then."))  # tr: after "Your plan ends on ... and won't renew."
    return " ".join(words)


def first_days_text(status: S.SubscriptionStatus, now: float | None = None) -> str:
    """In the first days of a new plan: how much of the month can be used for now, and when the rest opens. Else ""."""
    first = status.held_back(None if now is None else datetime.fromtimestamp(now, timezone.utc))
    if first is None or status.used_share >= 1:  # the month itself is used up: nothing opens then
        return ""
    opens = tr(service.rest_opens(first.opens_at))
    if first.used_up:
        return " ".join((tr(service.PROBLEMS["voxling_first_days"][0]), opens))
    return " ".join((tr("In the first days of your plan you can use up to {percent} of the month's allowance.",  # tr: a new subscription; {percent} is a percentage such as 30%
                        percent=percent_text(first.share)), opens))


def pace(folder: Path | None = None, now: float | None = None) -> float | None:
    """What an hour of conversation costs at the user's own pace (the ledger's estimate): the last
    30 days, else this month; None with too little conversation to tell."""
    now = time.time() if now is None else now
    for view in (R.View("last30"), R.this_month(now)):
        try:
            rate = R.report(view, folder, now).per_hour
        except Exception:
            rate = None
        if rate:
            return rate
    return None


def plan_scale(status: S.SubscriptionStatus | None, folder: Path | None = None, now: float | None = None) -> float:
    """The share of a plan's allowance that one dollar of this PC's record stands for: what the service
    says was used, spread over what this month's record holds (its own estimates), so every share on
    screen adds up to the service's figure. 0 while nothing says it yet."""
    if status is None:
        return 0.0
    try:
        local = R.report(R.this_month(now), folder, now).total
    except Exception:
        local = 0.0
    return status.used_share / local if local > 0 else 0.0


def plan_hours_left(status: S.SubscriptionStatus, folder: Path | None = None, now: float | None = None) -> float | None:
    """Hours of conversation the rest of the allowance lasts at the user's own pace."""
    per_hour = pace(folder, now)
    if per_hour is None:
        return None
    return S.hours_left(status, per_hour * plan_scale(status, folder, now))


def when_text(epoch: float, now: float | None = None) -> str:
    from .history import when_text as history_when

    return history_when(epoch, now)


def _tick_money(v: float) -> str:
    """An axis number: "$0", "$0.50", "$1.50", "$20"."""
    if v <= 0:
        return isolate("$0")
    if v >= 10:
        return isolate(f"${v:,.0f}")
    return isolate(f"${v:,.2f}")


def nice_top(value: float) -> tuple[float, float]:
    """A round top for an axis that holds ``value``, and its step (3 or 4 steps)."""
    if value <= 0 or not math.isfinite(value):
        return 1.0, 0.5
    raw = value / 3
    mag = 10 ** math.floor(math.log10(raw))
    for k in (1, 2, 2.5, 5, 10):
        step = k * mag
        if step * 3 >= value - 1e-12:
            return step * 3, step
    return 30 * mag, 10 * mag


# --------------------------------------------------------------------------- the day chart


class DayChart(QWidget):
    """A column for each day; the selected one in orange. ``values`` are in the unit ``fmt`` reads out."""

    selectedChanged = Signal(int)
    H = 196

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.days: list[R.Day] = []
        self.values: list[float] = []
        self.fmt: Callable[[float], str] = money
        self.tick: Callable[[float], str] = _tick_money
        self.refs: list[tuple[float, str]] = []  # (value, "Average $0.31")
        self.selected = -1
        self.setFixedHeight(self.H)
        self.setMinimumWidth(320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(self, days: Sequence[R.Day], values: Sequence[float], *, fmt: Callable[[float], str],
                 tick: Callable[[float], str], refs: Sequence[tuple[float, str]] = (), selected: int = -1) -> None:
        self.days, self.values = list(days), [max(0.0, v) for v in values]
        self.fmt, self.tick, self.refs = fmt, tick, list(refs)
        self.selected = selected if 0 <= selected < len(self.days) else -1
        self.update()

    # geometry

    def _fonts(self):
        return theme.font(9.0), QFontMetricsF(theme.font(9.0))

    def _top(self) -> tuple[float, float]:
        high = max([*self.values, *(v for v, _ in self.refs)], default=0.0)
        return nice_top(high)

    def plot_rect(self) -> QRectF:
        _f, fm = self._fonts()
        top, step = self._top()
        label_w = max(fm.horizontalAdvance(self.tick(step * i)) for i in range(4)) + 10
        left, right = (6.0, label_w) if self.isRightToLeft() else (label_w, 6.0)
        return QRectF(left, 18.0, self.width() - left - right, self.height() - 18.0 - 26.0)

    def slot(self, i: int) -> QRectF:
        """Day ``i``'s column of the plot (mirrored right to left)."""
        plot = self.plot_rect()
        n = max(1, len(self.days))
        w = plot.width() / n
        x = plot.left() + i * w
        if self.isRightToLeft():
            x = plot.right() - (i + 1) * w
        return QRectF(x, plot.top(), w, plot.height())

    def bar_rect(self, i: int) -> QRectF:
        plot = self.plot_rect()
        top, _step = self._top()
        s = self.slot(i)
        bw = min(24.0, max(3.0, s.width() - 2.0 if s.width() < 8 else s.width() * 0.64))
        h = plot.height() * (self.values[i] / top if top > 0 else 0.0)
        if self.values[i] > 0:
            h = max(h, 2.0)
        return QRectF(s.center().x() - bw / 2, plot.bottom() - h, bw, h)

    def index_at(self, x: float) -> int:
        for i in range(len(self.days)):
            s = self.slot(i)
            if s.left() <= x < s.right():
                return i
        return -1

    # painting

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font, fm = self._fonts()
        p.setFont(font)
        plot = self.plot_rect()
        top, step = self._top()
        rtl = self.isRightToLeft()
        muted = SG.ink("muted")
        # The grid: hairlines at each step, the numbers on the leading side.
        for k in range(4):
            v = step * k
            y = plot.bottom() - plot.height() * (v / top)
            SG.hairline(p, plot.left(), plot.right(), y - 0.5)
            text = self.tick(v)
            w = fm.horizontalAdvance(text)
            x = plot.right() + 6 if rtl else plot.left() - 6 - w
            p.setPen(muted)
            p.drawText(QPointF(x, y + fm.ascent() / 2 - 1), text)
        # The columns: one neutral hue; the selected day in orange.
        base = QColor(SG.ink("text"))
        base.setAlphaF(0.34 if SG.is_dark() else 0.30)
        top_c, bottom_c = SG.accent_fill()
        for i, d in enumerate(self.days):
            if d.ahead or self.values[i] <= 0:
                continue
            r = self.bar_rect(i)
            path = _top_rounded(r, min(4.0, r.width() / 2, r.height()))
            p.fillPath(path, top_c if i == self.selected else base)
        # Reference lines: dashed, secondary ink, the name and number at the trailing end.
        for value, words in self.refs:
            if value <= 0 or value > top:
                continue
            y = plot.bottom() - plot.height() * (value / top)
            pen = QPen(muted, 1.5)
            pen.setDashPattern([4.0, 2.7])
            p.setPen(pen)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            w = fm.horizontalAdvance(words)
            x = plot.left() + 2 if rtl else plot.right() - w - 2
            back = QRectF(x - 4, y - fm.height() - 3, w + 8, fm.height() + 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 120) if not SG.is_dark() else QColor(20, 24, 32, 150))
            p.drawPath(glass.squircle(back, 5))
            p.setPen(muted)
            p.drawText(QPointF(x, y - 5 - fm.descent()), words)
        # Day labels under the plot: the first, every few days, and the last.
        n = len(self.days)
        every = 1 if n <= 8 else 5 if n <= 31 else 7
        p.setPen(muted)
        shown_right = -1e9 if not rtl else 1e9
        for i, d in enumerate(self.days):
            if not (i == 0 or (i + 1) % every == 0 or i == self.selected or (n <= 8 and i == n - 1)):
                continue
            whole_month = self.days[0].day.day == 1 and self.days[-1].day.month == self.days[0].day.month
            text = str(d.day.day) if whole_month else day_text(d.day)
            w = fm.horizontalAdvance(text)
            cx = self.slot(i).center().x()
            x = cx - w / 2
            x = max(plot.left(), min(plot.right() - w, x))
            if (not rtl and x < shown_right + 6) or (rtl and x + w > shown_right - 6):
                if i != self.selected:
                    continue
            p.setPen(SG.ink("text") if i == self.selected else muted)
            p.setFont(theme.font(9.0, 600 if i == self.selected else 400))
            p.drawText(QPointF(x, plot.bottom() + 6 + fm.ascent()), text)
            p.setFont(font)
            shown_right = x + w if not rtl else x
        if self.hasFocus() and self.selected >= 0:
            s = self.slot(self.selected)
            ring = QRectF(s.center().x() - 15, plot.top() - 4, 30, plot.height() + 8)
            SG.paint_focus_ring(p, ring, 8, 1.0)

    # picking a day

    def pick(self, i: int) -> None:
        if 0 <= i < len(self.days) and i != self.selected and not self.days[i].ahead:
            self.selected = i
            self.update()
            self.selectedChanged.emit(i)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self.pick(self.index_at(event.position().x()))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.pick(self.index_at(event.position().x()))

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        forward, back = (Qt.Key.Key_Left, Qt.Key.Key_Right) if self.isRightToLeft() else (Qt.Key.Key_Right, Qt.Key.Key_Left)
        last = max((i for i, d in enumerate(self.days) if not d.ahead), default=-1)
        if key == forward:
            self.pick(min(last, self.selected + 1))
        elif key == back:
            self.pick(max(0, self.selected - 1))
        elif key == Qt.Key.Key_Home:
            self.pick(0)
        elif key == Qt.Key.Key_End:
            self.pick(last)
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.update()


def _top_rounded(r: QRectF, radius: float) -> QPainterPath:
    """A column with rounded top corners, square at the baseline."""
    path = QPainterPath()
    if r.height() <= 0 or r.width() <= 0:
        return path
    rad = max(0.0, min(radius, r.width() / 2, r.height()))
    path.moveTo(r.left(), r.bottom())
    path.lineTo(r.left(), r.top() + rad)
    path.quadTo(r.left(), r.top(), r.left() + rad, r.top())
    path.lineTo(r.right() - rad, r.top())
    path.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
    path.lineTo(r.right(), r.bottom())
    path.closeSubpath()
    return path


# --------------------------------------------------------------------------- shares and meters


class ShareBars(QWidget):
    """Rows of a name, its number at the trailing side, and under them a thin bar of its share."""

    ROW = 46

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[tuple[str, str, str, float]] = []  # name, note (muted), number, share 0..1
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_rows(self, rows: Sequence[tuple[str, str, str, float]]) -> None:
        self.rows = list(rows)
        self.setFixedHeight(max(1, len(self.rows)) * self.ROW)
        self.setAccessibleDescription("; ".join(f"{n} {note} {num}".replace("  ", " ") for n, note, num, _s in self.rows))
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(420, max(1, len(self.rows)) * self.ROW)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rtl = self.isRightToLeft()
        width = float(self.width())
        base = QColor(SG.ink("text"))
        base.setAlphaF(0.52 if SG.is_dark() else 0.46)
        for i, (name, note, number, share) in enumerate(self.rows):
            y = i * self.ROW
            body, strong, small = theme.font(10.0, 400, text=name), theme.font(10.0, 600, text=number), theme.font(9.0, text=note)
            fb, fs, fn = QFontMetricsF(body), QFontMetricsF(strong), QFontMetricsF(small)
            num_w = fs.horizontalAdvance(number)
            base_y = y + 4 + fb.ascent()
            p.setFont(strong)
            p.setPen(SG.ink("text"))
            p.drawText(QPointF(0 if rtl else width - num_w, base_y), number)
            room = width - num_w - 16
            name_w = min(fb.horizontalAdvance(name), room)
            shown = fb.elidedText(name, Qt.TextElideMode.ElideRight, room)
            p.setFont(body)
            p.drawText(QPointF(width - name_w if rtl else 0, base_y), shown)
            if note and name_w + 8 < room:
                p.setFont(small)
                p.setPen(SG.ink("muted"))
                left = room - name_w - 8
                nt = fn.elidedText(note, Qt.TextElideMode.ElideRight, left)
                nw = fn.horizontalAdvance(nt)
                p.drawText(QPointF(width - name_w - 8 - nw if rtl else name_w + 8, base_y), nt)
            track = QRectF(0, y + 26, width, 8)
            glass.paint_inner(p, track, 4, dark=SG.is_dark(), strength=0.9)
            fill_w = track.width() * max(0.0, min(1.0, share))
            if fill_w > 0:
                fill_w = max(fill_w, 8.0)
                fill = QRectF(track.right() - fill_w if rtl else track.left(), track.top(), fill_w, track.height())
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(base)
                p.drawRoundedRect(fill, 4, 4)


class Meter(QWidget):
    """How much of a whole is used: an orange fill, amber from 80% and red when it is all used. The words
    beside it say the same, so it never rests on colour alone."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.value = 0.0
        self.setFixedHeight(12)
        self.setMinimumWidth(160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: float) -> None:
        self.value = max(0.0, min(1.0, float(value or 0.0)))
        self.setAccessibleDescription(percent_text(self.value))
        self.update()

    def level(self) -> str:
        return "over" if self.value >= 1.0 - 1e-9 else "warn" if self.value >= spending.WARN_AT - 1e-9 else "ok"

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRectF(1, 1.5, self.width() - 2, 9)
        glass.paint_inner(p, track, 4.5, dark=SG.is_dark(), strength=1.1)
        if self.value <= 0:
            return
        w = max(track.height(), track.width() * self.value)
        r = QRectF(track.right() - w if self.isRightToLeft() else track.left(), track.top(), w, track.height())
        level = self.level()
        if level == "ok":
            top, bottom = SG.accent_fill()
        elif level == "warn":
            top, bottom = QColor("#F5A524"), QColor("#D98A0B")  # the status amber (DESIGN.md)
        else:
            top, bottom = SG.danger_fill()
        SG.paint_filled(p, r, 4.5, top, bottom)


# --------------------------------------------------------------------------- pieces of the page


def _section(page: QVBoxLayout, heading: str) -> tuple[QWidget, QVBoxLayout, Any]:
    """A section heading and its card; the holder hides both."""
    holder = QWidget()
    lay = QVBoxLayout(holder)
    lay.setContentsMargins(0, 12, 0, 0)
    lay.setSpacing(6)
    head = W.label(heading, "section", wrap=True)
    head.setContentsMargins(4, 0, 4, 2)
    lay.addWidget(head)
    frame, inner = W.card(18, 12)
    lay.addWidget(frame)
    page.addWidget(holder)
    holder.heading = head  # type: ignore[attr-defined]
    return holder, inner, frame


def _clear(layout: QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()


class _Figure(QWidget):
    """A number with its name over it: "Today" / "$2.22"."""

    def __init__(self, name: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.name = W.label(name, "muted", wrap=True)
        self.value = W.label("", "heading")
        # A number alone has no direction of its own: it keeps to the reading side, like the words over it.
        lead = Qt.AlignmentFlag.AlignAbsolute | (Qt.AlignmentFlag.AlignRight if self.isRightToLeft() else Qt.AlignmentFlag.AlignLeft)
        self.value.setAlignment(lead | Qt.AlignmentFlag.AlignVCenter)
        self.note = W.label("", "caption", wrap=True)
        lay.addWidget(self.name)
        lay.addWidget(self.value)
        lay.addWidget(self.note)
        self.note.hide()

    def set(self, name: str, value: str, note: str = "") -> None:
        self.name.setText(name)
        self.value.setText(value)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.setAccessibleName(f"{name} {value} {note}".strip())


class _StatusRelay(QObject):
    got = Signal(object)


# --------------------------------------------------------------------------- the window


class SpendingWindow(W.Window):
    """Where the money goes (own key) or how the allowance is used (a Voxling subscription)."""

    def __init__(self, ctx: Any, *, folder: Path | None = None, clock: Callable[[], float] = time.time,
                 subscription: S.Subscription | None = None) -> None:
        super().__init__(ctx, tr("Voxling spending"), (780, 760), (600, 520))  # tr: the window's title
        self.folder = folder
        self.clock = clock
        self.subscription = subscription or S.subscription()
        self.status: S.SubscriptionStatus | None = None
        self.report: R.Report | None = None
        self._views: list[R.View] = []
        self._relay = _StatusRelay(self)
        self._relay.got.connect(self._on_status)
        self._manage_answer = W.Said(self)
        self._manage_answer.said.connect(self._on_manage_said)
        self._export_to: Callable[[str], str] | None = None  # tests: where "Export as CSV" saves
        self.conversation_rows: list[QWidget] = []
        self.plain_lines: list[str] = []
        self.limit_meters: dict[str, Meter] = {}

        outer = QVBoxLayout(self.body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        rtl = self.isRightToLeft()
        top = QHBoxLayout()
        top.setContentsMargins(*((12, 14, 26, 0) if rtl else (26, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        self.heading = W.label(tr("Spending"), "heading")  # tr: the spending window's heading
        top.addWidget(self.heading)
        top.addStretch(1)
        top.addWidget(self.caption_buttons(minimise=True))
        outer.addLayout(top)
        self.header_height = 60

        content = QWidget()
        page = QVBoxLayout(content)
        page.setContentsMargins(26, 6, 26, 18)
        page.setSpacing(6)
        self.page = page

        # ---- at a glance
        glance = QWidget()
        gl = QVBoxLayout(glance)
        gl.setContentsMargins(4, 4, 4, 0)
        gl.setSpacing(10)
        pick = QHBoxLayout()
        pick.setSpacing(12)
        self.period = W.Combo()
        self.period.setAccessibleName(tr("Which days"))  # tr: picks the days the spending window shows
        self.period.setMinimumContentsLength(14)
        pick.addWidget(self.period)
        pick.addStretch(1)
        gl.addLayout(pick)
        hero = QHBoxLayout()
        hero.setSpacing(28)
        big = QVBoxLayout()
        big.setSpacing(0)
        big.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.total_name = W.label("", "muted")
        self.total = W.label("", "display")
        self.total.setAlignment(Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
                                | (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft))
        big.addWidget(self.total_name)
        big.addWidget(self.total)
        hero.addLayout(big)
        self.figures = [_Figure(), _Figure(), _Figure()]
        for f in self.figures:
            hero.addWidget(f, 1, Qt.AlignmentFlag.AlignTop)
        gl.addLayout(hero)
        self.meter = Meter()  # a subscriber's allowance
        self.meter_words = W.label("", "strong", wrap=True)
        self.left_words = W.label("", "muted", wrap=True)
        self.manage = W.button(tr("Manage subscription"), "primary")  # tr: opens the page to change or cancel the plan and see invoices
        self.manage.clicked.connect(self._manage)
        manage_row = QHBoxLayout()
        manage_row.setContentsMargins(0, 2, 0, 0)
        manage_row.addWidget(self.manage)
        manage_row.addStretch(1)
        self._manage_holder = QWidget()
        self._manage_holder.setLayout(manage_row)
        for w in (self.meter, self.meter_words, self.left_words, self._manage_holder):
            gl.addWidget(w)
        self.notice = W.label("", "caption", wrap=True)  # private mode, or the plan could not be read
        gl.addWidget(self.notice)
        page.addWidget(glance)
        self.glance = glance

        # ---- nothing yet
        self.empty, empty_lay, _f = _section(page, "")
        self.empty.heading.hide()
        self.empty_title = W.label("", "heading", wrap=True)
        self.empty_body = W.label("", "muted", wrap=True)
        empty_lay.addWidget(self.empty_title)
        empty_lay.addWidget(self.empty_body)

        # ---- each day
        self.days_box, days_lay, _f = _section(page, tr("Each day"))  # tr: heading over a bar for each day
        self.chart = DayChart()
        self.chart.setAccessibleName(tr("What each day cost"))  # tr: the bar chart of each day's spending
        self.chart.selectedChanged.connect(self._on_day)
        self.readout = W.label("", "strong")
        days_lay.addWidget(self.chart)
        days_lay.addWidget(self.readout)

        # ---- what it went on, which service
        self.kinds_box, kinds_lay, _f = _section(page, tr("What it went on"))  # tr: heading: spending by kind (conversations, pictures, ...)
        self.kinds = ShareBars()
        self.kinds.setAccessibleName(tr("What it went on"))
        kinds_lay.addWidget(self.kinds)
        self.models_box, models_lay, _f = _section(page, tr("Which service"))  # tr: heading: spending by AI service (Google, OpenAI, ...)
        self.models = ShareBars()
        self.models.setAccessibleName(tr("Which service"))
        models_lay.addWidget(self.models)

        # ---- the costliest conversations
        self.convs_box, self.convs_lay, _f = _section(page, tr("The costliest conversations"))  # tr: heading over a short list
        # ---- plain numbers
        self.plain_box, self.plain_lay, _f = _section(page, tr("In plain numbers"))  # tr: heading over a few simple averages
        # ---- limits
        self.limits_box, self.limits_lay, _f = _section(page, tr("Your limits"))  # tr: heading: the spending limits set in Settings
        page.addStretch(1)

        self.scroll = W.scroll_area(content)
        outer.addWidget(self.scroll, 1)

        # ---- the foot: what the numbers are, and the record itself
        foot = QVBoxLayout()
        foot.setContentsMargins(*((26, 8, 30, 20) if rtl else (30, 8, 26, 20)))
        foot.setSpacing(8)
        self.foot_note = W.label("", "caption", wrap=True)
        foot.addWidget(self.foot_note)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.export = W.button(tr("Export as CSV"), "secondary")  # tr: saves the spending record as a spreadsheet file (CSV)
        self.export.setToolTip(tr("A spreadsheet file of the days shown: each paid call's time, kind, service and cost."))
        self.open_folder = W.button(tr("Open the folder"), "ghost")  # tr: opens the folder with the spending record
        self.open_folder.setToolTip(tr("Amounts, model names and times only. Never what was said or seen."))  # tr: what the spending record holds
        actions.addWidget(self.export)
        actions.addWidget(self.open_folder)
        actions.addStretch(1)
        foot.addLayout(actions)
        outer.addLayout(foot)
        self.export.clicked.connect(self._export)
        self.open_folder.clicked.connect(self._open_folder)
        self.period.currentIndexChanged.connect(lambda _i: self.show_view())

        ctx.bridge.privateChanged.connect(self._private_changed)  # a bound slot: let go with the window
        self.apply_theme()

    def _private_changed(self, _on: bool, _local: bool) -> None:
        self.show_view()

    # ------------------------------------------------------------------ data

    @property
    def subscriber(self) -> bool:
        return S.is_subscriber(getattr(self.ctx, "secrets", None))

    def _folder(self) -> Path:
        return Path(self.folder) if self.folder is not None else spending.ledger().folder

    def reload(self) -> None:
        """Read the record again (cheap when nothing changed), and the plan for a subscriber."""
        now = self.clock()
        keep = self.current_view()
        self._views = R.views(self._folder(), now)
        self.period.blockSignals(True)
        self.period.clear()
        for v in self._views:
            self.period.addItem(self._view_name(v, now), v.id)
        ids = [v.id for v in self._views]
        self.period.setCurrentIndex(ids.index(keep.id) if keep is not None and keep.id in ids else 0)
        self.period.blockSignals(False)
        if self.subscriber:
            self.status = self.subscription.cached(self.ctx.secrets)
            self.subscription.refresh(self.ctx.secrets, self._relay.got.emit)
        else:
            self.status = None
        self.show_view()

    def refresh(self) -> None:
        self.reload()

    def current_view(self) -> R.View | None:
        i = self.period.currentIndex()
        return self._views[i] if 0 <= i < len(self._views) else None

    def _view_name(self, v: R.View, now: float) -> str:
        if v.kind == "last30":
            return tr("Last 30 days")  # tr: a choice of days to show
        if v == R.this_month(now):
            return tr("This month")  # tr: a choice of days to show
        return month_text(v.month)

    def _on_status(self, status: object) -> None:
        if status is not self.status:
            self.status = status if isinstance(status, S.SubscriptionStatus) else None
            self.show_view()

    # ------------------------------------------------------------------ showing

    def show_view(self) -> None:
        view = self.current_view()
        now = self.clock()
        if view is None:
            view = R.this_month(now)
        try:
            self.report = R.report(view, self._folder(), now)
        except Exception:
            log.warning("the spending record could not be added up", exc_info=True)
            self.report = R.build(view, (), now)
        rep = self.report
        sub = self.subscriber
        anything = bool(R.months_on_disk(self._folder()))
        self.heading.setText(tr("Your plan") if sub else tr("Spending"))  # tr: the spending window's heading for a subscriber
        self._show_glance(rep, sub, now)
        empty = rep.empty
        self.empty.setVisible(empty)
        if empty:
            self._show_empty(anything)
        for box in (self.days_box, self.kinds_box, self.models_box, self.convs_box, self.plain_box):
            box.setVisible(not empty)
        self.models_box.setVisible(not empty and not sub)  # a subscriber never sees the services behind the plan
        if not empty:
            self._show_days(rep, sub)
            self._show_kinds(rep, sub)
            if not sub:
                self._show_models(rep, sub)
            self._show_conversations(rep, sub, now)
            self._show_plain(rep, sub)
        self._show_limits(sub, now)
        self.export.setVisible(anything)
        self.export.setEnabled(not empty)
        if sub:
            self.export.setToolTip(tr("A spreadsheet file of the days shown: each call's time, kind and share of "
                                      "your allowance."))  # tr: the export button's tooltip for a subscriber
            self.open_folder.setToolTip(tr("What was used and when. Never what was said or seen."))  # tr: what the spending record holds, for a subscriber
        else:
            self.export.setToolTip(tr("A spreadsheet file of the days shown: each paid call's time, kind, service and cost."))
            self.open_folder.setToolTip(tr("Amounts, model names and times only. Never what was said or seen."))
        if sub:
            self.foot_note.setText(tr("Shares of your plan's allowance, worked out from the record on this PC. "
                                      "Your subscription page shows what counts. Models on this PC use none of it."))
        else:
            self.foot_note.setText(tr("Estimates from each service's public prices. Your bill from the service is what counts. "
                                      "Models on this PC cost nothing."))

    def _share_of_allowance(self, rep: R.Report) -> float:
        """How much of the allowance one dollar of this PC's record stands for (0 without a plan)."""
        return plan_scale(self.status, self._folder(), self.clock())

    def _allowance(self, usd: float) -> str:
        """A part of this PC's record as a share of the plan's allowance ("3% of your allowance")."""
        k = self._share_of_allowance(self.report) if self.report is not None else 0.0
        return tr("{share} of your allowance", share=percent_text(usd * k))  # tr: {share} is a percentage such as 3%

    def _show_glance(self, rep: R.Report, sub: bool, now: float) -> None:
        privately = private.active()
        notices = []
        if privately:
            notices.append(tr("A private conversation is on. What it costs is still counted here: amounts only, never what was said."))  # tr: private mode
        for w in (self.meter, self.meter_words, self.left_words, self._manage_holder):
            w.setVisible(sub)
        for f in self.figures:
            f.setVisible(not sub)
        self.total_name.setVisible(True)
        if sub:
            st = self.status
            self.period.setVisible(not rep.empty or len(self._views) > 2)
            if st is None:
                self.total_name.setText(tr("Your plan"))
                self.total.setText(tr("Voxling subscription"))  # tr: shown while the plan's name is not known
                self.meter.hide()
                self.meter_words.setText(tr("Voxling can't show your allowance right now."))
                self.left_words.setText(tr("It shows here once Voxling reaches your account. Your conversations keep working."))
                self._manage_holder.hide()
                self.meter_words.show()
                self.left_words.show()
            else:
                self.total_name.setText(tr("Your plan"))  # tr: over the subscription plan's name
                self.total.setText(st.plan)
                self.meter.set_value(st.used_share)
                self.meter.setAccessibleName(tr("This month's allowance used"))
                self.meter_words.setText(tr("{percent} of this month's allowance used", percent=percent_text(st.used_share)))  # tr: {percent} is a percentage such as 62%
                left = plan_left_text(st, self._folder(), now)
                first = first_days_text(st, now)
                self.left_words.setText(" ".join(x for x in (left, renewal_text(st), first) if x))
                self._manage_holder.setVisible(st.can_manage)
                if not st.active:
                    notices.insert(0, tr("Your subscription isn't active, so paid conversations and tasks don't start. "
                                         "Manage subscription to start it again."))
            self.notice.setText(" ".join(notices))
            self.notice.setVisible(bool(notices))
            return
        self.period.setVisible(True)
        view = rep.view
        if view.kind == "last30":
            self.total_name.setText(tr("The last 30 days"))  # tr: over the total of the last 30 days
        elif rep.current:
            self.total_name.setText(tr("This month so far"))  # tr: over this month's total
        else:
            self.total_name.setText(month_text(view.month))
        self.total.setText(money(rep.total))
        a, b, c = self.figures
        if rep.current:
            a.set(tr("Today"), money(rep.today_usd))
        else:
            busiest = rep.busiest
            a.set(tr("The busiest day"), money(busiest.usd) if busiest else money(0),  # tr: the day that cost the most
                  day_text(busiest.day) if busiest else "")
        b.set(tr("A day on average"), money(rep.per_day))  # tr: the average cost of one day
        end = rep.month_end
        if end is not None:
            c.set(tr("By the month's end"), tr("about {amount}", amount=money(end)),  # tr: {amount} is money, such as $14.00
                  tr("An estimate at this month's pace"))  # tr: under the month-end figure: it is a guess
            c.show()
        else:
            c.hide()
        self.notice.setText(" ".join(notices))
        self.notice.setVisible(bool(notices))

    def _local_only(self) -> bool:
        info = W.provider_info(self.ctx.settings.vendor())
        return bool(info is not None and info.local and not W.is_demo(info.id))

    def _show_empty(self, anything: bool) -> None:
        if anything:
            self.empty_title.setText(tr("Nothing paid in these days"))  # tr: the chosen days have no spending
            self.empty_body.setText(tr("Pick other days above to see what they cost."))
        elif self._local_only():
            self.empty_title.setText(tr("Models on this PC cost nothing"))  # tr: the user uses a model that runs on their own PC
            self.empty_body.setText(tr("Voxling uses a model on this PC, so there is nothing to pay. "
                                       "If you use an online service, what it costs shows here, day by day."))
        else:
            self.empty_title.setText(tr("Nothing paid yet"))  # tr: no spending has been recorded
            self.empty_body.setText(tr("When Voxling uses an online service, what it costs shows here, day by day."))

    def _show_days(self, rep: R.Report, sub: bool) -> None:
        k = self._share_of_allowance(rep) if sub else 0.0
        if sub and k <= 0:
            k = 1.0 / rep.total if rep.total > 0 else 0.0  # no plan known: each day as a share of the use shown
        values = [d.usd * k for d in rep.days] if sub else [d.usd for d in rep.days]
        refs: list[tuple[float, str]] = []
        if not sub and rep.per_day > 0:
            refs.append((rep.per_day, tr("Average {amount}", amount=money(rep.per_day))))  # tr: a dashed line on the chart: the average day
            limit = spending.Limits.from_settings(self.ctx.settings).day
            if 0 < limit <= 2 * max(values, default=0.0):
                refs.append((limit, tr("Daily limit {amount}", amount=money(limit))))  # tr: a dashed line on the chart: the daily spending limit
        # The latest day that cost something (today when it did), else today.
        selected = max((i for i, d in enumerate(rep.days) if values[i] > 0 and not d.ahead), default=-1)
        if selected < 0:
            selected = next((i for i, d in enumerate(rep.days) if d.day == rep.today), len(rep.days) - 1)
        fmt = percent_text if sub else money
        tick = (lambda v: percent_text(v) if v > 0 else tr("{n}%", n=0)) if sub else _tick_money
        self.chart.set_data(rep.days, values, fmt=fmt, tick=tick, refs=refs, selected=selected)
        self.chart.setAccessibleDescription(tr("A bar for each day. The left and right arrow keys pick a day."))
        self._on_day(self.chart.selected)

    def _on_day(self, i: int) -> None:
        rep = self.report
        if rep is None or not (0 <= i < len(rep.days)):
            self.readout.setText("")
            return
        d = rep.days[i]
        value = self.chart.values[i] if i < len(self.chart.values) else 0.0
        name = tr("Today, {date}", date=day_text(d.day)) if d.day == rep.today else day_text(d.day)  # tr: {date} is a short date such as "20 Dec"
        amount = self.chart.fmt(value)
        if self.subscriber and self.status is not None:
            amount = tr("{share} of your allowance", share=amount)
        text = tr("{day}: {amount}", day=name, amount=amount)  # tr: the chosen day and what it cost, such as "12 Dec: $0.42"
        self.readout.setText(text)
        self.chart.setAccessibleDescription(text)

    def _show_kinds(self, rep: R.Report, sub: bool) -> None:
        if sub:
            st = self.status
            if st is not None:
                parts = R.allowance_shares(rep.by_kind, st.used_share, st.by_kind or None)
                rows = [(tr(KIND_TITLES.get(k, k)), "", percent_text(v), v) for k, v in parts]
                self.kinds_box.heading.setText(tr("What it went on, as a share of your allowance"))  # tr: heading for a subscriber
            else:
                rows = [(tr(KIND_TITLES.get(p.key, p.key)), "", percent_text(p.share), p.share) for p in rep.by_kind]
                self.kinds_box.heading.setText(tr("What it went on"))
        else:
            rows = [(tr(KIND_TITLES.get(p.key, p.key)), percent_text(p.share), money(p.usd), p.share)
                    for p in rep.by_kind]
            self.kinds_box.heading.setText(tr("What it went on"))
        self.kinds.set_rows(rows)

    def _show_models(self, rep: R.Report, sub: bool) -> None:
        rows = []
        for p in rep.by_model[:8]:
            name = p.service or tr("Other")  # tr: a service whose name is not known
            note = p.model
            if sub:
                rows.append((name, note, percent_text(p.share), p.share))
            else:
                rows.append((name, f"{note} · {percent_text(p.share)}" if note else percent_text(p.share),
                             money(p.usd), p.share))
        self.models_box.heading.setText(tr("Which service, as a share of what was used") if sub else tr("Which service"))  # tr: heading for a subscriber
        self.models.set_rows(rows)

    def _show_conversations(self, rep: R.Report, sub: bool, now: float) -> None:
        _clear(self.convs_lay)
        top = rep.top_conversations(TOP_CONVERSATIONS)
        self.convs_box.setVisible(bool(top))
        rows = []
        for conv in top:
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 2, 0, 2)
            lay.setSpacing(14)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(W.label(when_text(conv.started, now), "strong"))
            words.addWidget(W.label(length_text(conv.seconds), "muted"))
            lay.addLayout(words, 1)
            cost = W.label(self._allowance(conv.usd) if sub and self.status is not None
                           else percent_text(conv.usd / rep.total if rep.total else 0) if sub
                           else money(conv.usd), "strong")
            lay.addWidget(cost, 0, Qt.AlignmentFlag.AlignVCenter)
            show = W.button(tr("Show in History"), "ghost")  # tr: opens this conversation in the History window
            show.setAccessibleName(tr("Show the conversation of {when} in History", when=when_text(conv.started, now)))
            show.clicked.connect(lambda _c=False, t=conv.started: self.ctx.bridge.showHistoryAtRequested.emit(float(t)))
            lay.addWidget(show, 0, Qt.AlignmentFlag.AlignVCenter)
            row.conversation = conv  # type: ignore[attr-defined]
            row.show_button = show  # type: ignore[attr-defined]
            rows.append(row)
        W.add_rows(self.convs_lay, *rows)
        self.conversation_rows = rows

    def _plain_row(self, text: str) -> QWidget:
        lab = W.label(text, wrap=True)
        return lab

    def _show_plain(self, rep: R.Report, sub: bool) -> None:
        _clear(self.plain_lay)
        lines: list[str] = []
        n = len(rep.conversations)
        per_conv, per_hour = rep.per_conversation, rep.per_hour
        if sub:
            k = self._share_of_allowance(rep)
            if per_conv is not None and k > 0:
                lines.append(tr("A conversation uses about {share} of your allowance.", share=percent_text(per_conv * k)))
            if per_hour is not None and k > 0:
                lines.append(tr("An hour of conversation uses about {share} of your allowance.", share=percent_text(per_hour * k)))
        else:
            if per_conv is not None:
                lines.append(tr("A conversation costs about {amount}.", amount=money(per_conv)))  # tr: {amount} is money, such as $0.42
            if per_hour is not None:
                lines.append(tr("An hour of conversation costs about {amount}.", amount=money(per_hour)))  # tr: {amount} is money, such as $1.80
        if n:
            lines.append(tr_n("{n} conversation, {length} in all.", "{n} conversations, {length} in all.", n,
                              length=length_text(rep.conversation_seconds)))  # tr: {length} is a duration such as "2 h 05 min"
        if not lines:
            lines.append(tr("No conversations in these days."))
        self.plain_lines = lines
        W.add_rows(self.plain_lay, *(self._plain_row(t) for t in lines))

    def _show_limits(self, sub: bool, now: float) -> None:
        _clear(self.limits_lay)
        limits = spending.Limits.from_settings(self.ctx.settings)
        if sub or (limits.day <= 0 and limits.month <= 0 and limits.conversation <= 0):
            self.limits_box.hide()
            return
        try:
            month = R.report(R.this_month(now), self._folder(), now)
        except Exception:
            month = R.build(R.this_month(now), (), now)
        rows = []
        self.limit_meters: dict[str, Meter] = {}
        for period, spent, title in (("day", month.today_usd, tr("Today")), ("month", month.total, tr("This month"))):
            limit = limits.of(period)
            if limit <= 0:
                continue
            row = QWidget()
            lay = QVBoxLayout(row)
            lay.setContentsMargins(0, 2, 0, 2)
            lay.setSpacing(6)
            words = W.label(tr("{period}: {spent} of {limit}", period=title, spent=money(spent),  # tr: such as "Today: $2.22 of $5.00"
                               limit=money(limit)), "strong")
            meter = Meter()
            meter.set_value(spent / limit)
            meter.setAccessibleName(words.text())
            lay.addWidget(words)
            lay.addWidget(meter)
            if meter.level() == "over":
                lay.addWidget(W.label(tr("Reached: nothing paid starts until you raise it or the period is over."), "caption", wrap=True))
            self.limit_meters[period] = meter
            rows.append(row)
        if limits.conversation > 0:
            rows.append(W.label(tr("Each conversation: up to {limit}. Voxling asks before going past it.",  # tr: {limit} is money, such as $1.00
                                   limit=money(limits.conversation)), wrap=True))
        self.limits_box.setVisible(bool(rows))
        W.add_rows(self.limits_lay, *rows)

    # ------------------------------------------------------------------ actions

    def _manage(self) -> None:
        st = self.status
        if st is not None and st.can_manage:
            W.manage_subscription(self.ctx, self._manage_answer.said)

    def _on_manage_said(self, _level: str, message: str, hint: str) -> None:
        self.left_words.setText(" ".join(tr(x) for x in (message, hint) if x))

    def _open_folder(self) -> None:
        folder = self._folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        W.open_folder(folder)

    def _plan_csv_scale(self) -> float | None:
        """None for an own-key user; a subscriber's share of the allowance per dollar of the record (0: unknown)."""
        if not self.subscriber:
            return None
        return self._share_of_allowance(self.report) if self.status is not None else 0.0

    def csv_for_view(self) -> str:
        rep = self.report
        if rep is None:
            return ""
        kinds = {k: tr(v) for k, v in KIND_TITLES.items()}
        scale = self._plan_csv_scale()
        if scale is not None:
            return R.plan_csv_text(rep.charges, [tr(h) for h in PLAN_CSV_HEADERS], kinds, scale)
        return R.csv_text(rep.charges, [tr(h) for h in CSV_HEADERS], kinds)

    def _export(self) -> None:
        rep = self.report
        if rep is None or rep.empty:
            return
        name = f"voxling-spending-{rep.view.month or 'last-30-days'}.csv"
        if self._export_to is not None:
            target = self._export_to(name)
        else:
            start = str(Path.home() / "Documents" / name)
            target, _ = QFileDialog.getSaveFileName(self, tr("Export as CSV"), start, tr("Spreadsheet (*.csv)"))  # tr: the file type in the save box
        if not target:
            return
        try:
            scale = self._plan_csv_scale()
            headers = PLAN_CSV_HEADERS if scale is not None else CSV_HEADERS
            R.write_csv(Path(target), rep.charges, [tr(h) for h in headers], {k: tr(v) for k, v in KIND_TITLES.items()},
                        plan_scale=scale)
        except OSError:
            log.warning("the spending record could not be exported", exc_info=True)
            self.notice.setText(tr("The file could not be saved there. Try another folder."))
            self.notice.show()

