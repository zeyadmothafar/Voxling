"""History: past runs on the left, a replay of the selected run on the right,
on one pane of thick glass.

Everything here is read from the run logs on this PC
(``voxling.brain.history``). Nothing is uploaded.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QModelIndex, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from . import glass, motion, theme
from . import shell_glass as SG
from . import widgets as W
from .receipt_view import ReceiptView
from ..brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL
from ..core import allow_all, branding
from .bridge import AppContext
from .i18n import N_, tr, tr_n

# English (marked for translation); shown through tr().
# How a run ended (``brain.history.END_STATES``; older records are read into these).
_STATE_WORDS = {"done": N_("Finished"),  # tr: how a past request ended: it really was done
                "interrupted": N_("Interrupted"),  # tr: how a past request ended: the user stopped it, or the connection dropped
                "failed": N_("Failed"),  # tr: how a past request ended: an error stopped it
                "gave_up": N_("Gave up"),  # tr: how a past request ended: Voxling stopped trying before it was done
                "waiting": N_("Waiting for your answer"),
                "running": N_("Running"),  # tr: a request that still runs
                # The completion contract (brain.evidence): a change confirmed, or not.
                "checked": CHECKED_LABEL, "unconfirmed": UNCONFIRMED_LABEL}
_STATE_GLYPHS = {"done": ("ok", "ok"), "interrupted": ("minus", "muted"), "failed": ("error", "danger"),
                 "gave_up": ("warn", "warn"), "waiting": ("info", "accent"), "running": ("dot", "accent"),
                 "checked": ("ok", "ok"), "unconfirmed": ("warn", "warn")}
_TEXT_KEYS = ("text", "describe", "description", "title", "command", "line", "raw", "message", "question")
# One sentence per kind of note in a run log; {what} is what was said, asked or noted.
_NOTE_KINDS = {"say": N_("Said: {what}"), "ask": N_("Asked: {what}"),  # tr: a line in a replay of what Voxling did
               "answer": N_("You answered: {what}"), "note": N_("Note: {what}"),  # tr: a line in a replay of what Voxling did
               "notice": N_("Notice: {what}"), "confirm": N_("Asked first: {what}"),  # tr: a line in a replay of what Voxling did
               "heard": N_("Heard: {what}"), "error": N_("Problem: {what}"),  # tr: a line in a replay of what Voxling did
               "observe": N_("Looked at the screen: {what}"), "plan": N_("Plan: {what}"),  # tr: a line in a replay
               "turn": N_("Round: {what}")}  # tr: a line in a replay of what Voxling did; a round of a conversation
# What the user said or typed is already in their language: never looked up.
_USER_KINDS = frozenset({"heard", "answer"})
_MONTHS = (N_("Jan"), N_("Feb"), N_("Mar"), N_("Apr"), N_("May"), N_("Jun"),  # tr: short month name in a date
           N_("Jul"), N_("Aug"), N_("Sep"), N_("Oct"), N_("Nov"), N_("Dec"))  # tr: short month name in a date

ROW_HEIGHT = 62
RUNS_SHOWN = 300

# path -> ((mtime_ns, size), summary or None). A finished run's file never
# changes, so a reload after each request reads only what is new instead of
# every run file again on the UI thread.
_summaries: dict[str, tuple[tuple[int, int], object]] = {}


def list_runs_cached(limit: int = RUNS_SHOWN) -> list:
    """``brain.history.list_runs``, reading only run files that are new or changed since the last call."""
    from ..brain import history as H

    summarise = getattr(H, "_summarise", None)
    if summarise is None:  # not ours to rely on: fall back to reading everything
        return list(H.list_runs(limit))
    out: list = []
    seen: dict[str, tuple[tuple[int, int], object]] = {}
    for path in sorted(H.runs_dir().glob("*.jsonl"), reverse=True):
        try:
            st = path.stat()
        except OSError:
            continue
        key, name = (st.st_mtime_ns, st.st_size), str(path)
        hit = _summaries.get(name)
        summary = hit[1] if hit is not None and hit[0] == key else summarise(path)
        seen[name] = (key, summary)
        if summary is not None:
            out.append(summary)
        if len(out) >= limit:
            break
    _summaries.clear()
    _summaries.update(seen)  # runs deleted or past the limit are forgotten
    return out
_TITLE_ROLE = Qt.ItemDataRole.UserRole + 1
_META_ROLE = Qt.ItemDataRole.UserRole + 2
_STATE_ROLE = Qt.ItemDataRole.UserRole + 3


def when_text(epoch: float, now: float | None = None) -> str:
    """'Today 14:02', 'Yesterday 09:30', '12 Dec 14:02', '3 Jan 2025' (in the
    language of the screens)."""
    if not epoch:
        return ""
    now = time.time() if now is None else now
    then, today = time.localtime(epoch), time.localtime(now)
    clock = time.strftime("%H:%M", then)
    if then.tm_year == today.tm_year and then.tm_yday == today.tm_yday:
        return tr("Today {time}", time=clock)  # tr: {time} is a clock time such as 14:02
    yesterday = time.localtime(now - 86400)
    if then.tm_year == yesterday.tm_year and then.tm_yday == yesterday.tm_yday:
        return tr("Yesterday {time}", time=clock)  # tr: {time} is a clock time such as 09:30
    month = tr(_MONTHS[then.tm_mon - 1])
    if then.tm_year == today.tm_year:
        return tr("{day} {month} {time}", day=then.tm_mday, month=month,
                  time=clock)  # tr: a date this year such as "12 Dec 14:02": order it as your language does
    return tr("{day} {month} {year}", day=then.tm_mday, month=month,
              year=then.tm_year)  # tr: an older date such as "3 Jan 2025": order it as your language does


def steps_from_rows(rows: list[dict], subscriber: bool = False) -> list[dict]:
    """Turn a run log into rows for ``StepList`` (text, state, detail, when). For a ``subscriber``, a detail
    or an error that names a service is said in Voxling's own words (core.branding)."""
    plain = branding.neutral_sentence if subscriber else (lambda text: text)
    start = 0.0
    for r in rows:
        if r.get("kind") == "start":
            try:
                start = float(r.get("t", 0.0))
            except (TypeError, ValueError):
                start = 0.0
            break
    out: list[dict] = []
    for r in rows:
        kind = str(r.get("kind", ""))
        if kind in ("start", "end", "receipt", ""):
            continue
        text = ""
        for key in _TEXT_KEYS:
            value = r.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
        when = ""
        try:
            offset = float(r.get("t", 0.0)) - start
            if start and offset >= 0:
                when = W.clock_duration(offset)
        except (TypeError, ValueError):
            pass
        if kind == "step":
            state = str(r.get("state", ""))
            if state not in W.STEP_STATES or state in ("pending", "running"):
                ok = r.get("ok")
                state = "failed" if ok is False else ("skipped" if state == "skipped" else "ok")
            detail = plain(str(r.get("detail") or r.get("error") or ""))
            # Step titles and details come from the planner and the executor, in English.
            shown_detail = tr(detail) if detail else ""
            if r.get("unasked") is True and state == "ok":
                # Allow everything skipped this step's question: History says so under it.
                unasked = tr(allow_all.UNASKED)
                shown_detail = f"{shown_detail}  ·  {unasked}" if shown_detail else unasked
            out.append({"text": tr(text) if text else tr("A step"), "state": state,
                        "detail": shown_detail, "when": when})
        else:
            if not text:
                continue
            if kind == "error":
                text = plain(text)
            shown = text if kind in _USER_KINDS else tr(text)
            template = _NOTE_KINDS.get(kind)
            if template:
                line = tr(template, what=shown)
            else:
                line = tr("{kind}: {what}", kind=kind.replace("_", " ").capitalize(),
                          what=shown)  # tr: {kind} is an internal English word for a kind of note
            out.append({"text": line, "state": "failed" if kind == "error" else "note",
                        "detail": "", "when": when})
    return out


def receipts_from_rows(rows: list[dict]) -> list[dict]:
    """The receipts a run log holds (``voxling.brain.receipt``), in order; a newer one of a request replaces it."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("kind") == "receipt" and isinstance(r.get("changed", []), list):
            key = str(r.get("id") or len(out))
            out.pop(key, None)
            out[key] = r
    return list(out.values())


def run_meta(run) -> str:
    """When, how and how long, for a row of the list: a list of facts, not a sentence."""
    bits = [when_text(run.started), W.mode_label(run.mode)]
    if run.duration_s:
        bits.append(W.human_duration(run.duration_s))
    return "  ·  ".join(b for b in bits if b)


def state_word(state: str) -> str:
    """How a run ended, as the user reads it."""
    return tr(_STATE_WORDS[state]) if state in _STATE_WORDS else state.capitalize()


def shown_state(run) -> str:
    """The state a run is shown as: "checked" for a done run whose changes were confirmed
    ("Done ✓ (checked)"); "unconfirmed" ("Finished, not confirmed"); otherwise its end state."""
    return "checked" if run.state == "done" and getattr(run, "checked", False) else run.state


class RunRows(QStyledItemDelegate):
    """Paints one past request as a row on glass: the current one is a lens of
    glass with an orange mark, a hovered one brightens."""

    def __init__(self, window: "HistoryWindow"):
        super().__init__(window)
        self._window = window

    def sizeHint(self, option, index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(100, ROW_HEIGHT)

    def paint(self, p: QPainter, option, index: QModelIndex) -> None:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        alpha = self._window.row_alpha(index.row())
        p.setOpacity(alpha)
        if alpha < 1.0:
            p.translate(0, 6.0 * (1.0 - alpha))
        r = QRectF(option.rect).adjusted(4, 2, -4, -2)
        # Right to left the mark, the state glyph and the text swap sides.
        rtl = option.direction == Qt.LayoutDirection.RightToLeft

        def at(x: float, w: float) -> float:
            """The left edge of something ``w`` wide that sits at ``x`` left to right."""
            return (r.left() + r.right() - x - w) if rtl else x

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        dark = SG.is_dark()
        if selected:
            glass.paint_inner(p, r, theme.R_CONTROL + 2, dark=dark, strength=1.55)
            top, bottom = SG.accent_fill()
            SG.paint_filled(p, QRectF(at(r.left() + 6, 4), r.center().y() - 9, 4, 18), 2, top, bottom)
        elif hover:
            glass.paint_inner(p, r, theme.R_CONTROL + 2, dark=dark, strength=0.7)
        state = str(index.data(_STATE_ROLE) or "")
        glyph, tone = _STATE_GLYPHS.get(state, ("minus", "muted"))
        W.paint_glyph(p, glyph, QRectF(at(r.left() + 18, 17), r.top() + 13, 17, 17), SG.ink(tone), 1.6)
        width = max(0.0, r.right() - (r.left() + 46) - 12)
        x = at(r.left() + 46, width)
        title = str(index.data(_TITLE_ROLE) or "")
        tf = theme.font(10.5, 600, text=title)
        p.setFont(tf)
        p.setPen(SG.ink("text"))
        fm = QFontMetricsF(tf)
        # The title is the user's own words: it reads in its own direction
        # (an Arabic request right to left in an English window, and the other way round).
        own_rtl = SG.text_is_rtl(title)
        p.setLayoutDirection(Qt.LayoutDirection.RightToLeft if own_rtl else Qt.LayoutDirection.LeftToRight)
        side = Qt.AlignmentFlag.AlignRight if own_rtl else Qt.AlignmentFlag.AlignLeft
        p.drawText(QRectF(x, r.top() + 9, width, fm.height()),
                   int(Qt.AlignmentFlag.AlignAbsolute | side | Qt.AlignmentFlag.AlignVCenter),
                   fm.elidedText(title, Qt.TextElideMode.ElideRight, width))
        meta = str(index.data(_META_ROLE) or "")
        mf = theme.font(9.5, text=meta)
        p.setFont(mf)
        p.setPen(SG.ink("muted"))
        mfm = QFontMetricsF(mf)
        p.setLayoutDirection(option.direction)
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        p.drawText(QRectF(x, r.top() + 11 + fm.height(), width, mfm.height()),
                   int(Qt.AlignmentFlag.AlignAbsolute | side | Qt.AlignmentFlag.AlignVCenter),
                   mfm.elidedText(meta, Qt.TextElideMode.ElideRight, width))
        view = self._window.list
        if selected and view.hasFocus() and self._window.list_fx.focus > 0.01:
            SG.paint_focus_ring(p, r, theme.R_CONTROL + 2, self._window.list_fx.focus)
        p.restore()


def _asking_width(confirm: "W.InlineConfirm") -> int:
    """How wide an InlineConfirm is while it asks its question."""
    parts = (confirm.question, confirm.confirm, confirm.cancel)
    for w in parts:
        w.ensurePolished()
    spacing = max(0, confirm.layout().spacing())
    return sum(w.sizeHint().width() for w in parts) + spacing * (len(parts) - 1)


class _ListWell(QWidget):
    """The glass well the list of past requests sits in."""

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        glass.paint_inner(p, QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), theme.R_CARD, dark=SG.is_dark(),
                          strength=0.5)


class HistoryWindow(W.Window):
    askAgain = Signal(str)  # put this request back in the ask panel
    saveAsWorkflow = Signal(dict)  # {"name", "steps"}: open it in Settings > Workflows to check and save

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Voxling history"), (980, 660), (800, 500))
        self.bridge = ctx.bridge
        self._runs: list = []
        self._shown: list = []
        self._current: Path | None = None
        self._dirty = True
        self._appear_at = 0.0

        outer = QVBoxLayout(self.body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        top = QHBoxLayout()
        # Layout margins are not mirrored by Qt: swap the sides right to left.
        rtl = self.isRightToLeft()
        top.setContentsMargins(*((12, 14, 26, 0) if rtl else (26, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        top.addWidget(W.label(tr("History"), "heading"))  # tr: the window's heading: past requests
        self.count = W.label("", "caption")
        top.addWidget(self.count, 1, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.caption_buttons(minimise=True))
        outer.addLayout(top)
        self.header_height = 60

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)

        # ---- page 0: the list and the detail
        split = QWidget()
        root = QHBoxLayout(split)
        root.setContentsMargins(*((0, 10, 18, 0) if rtl else (18, 10, 0, 0)))
        root.setSpacing(0)

        left = QWidget()
        left.setFixedWidth(360)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 18)
        ll.setSpacing(10)
        self.search = W.SearchField()
        self.search.setPlaceholderText(tr("Search requests"))
        self.search.setAccessibleName(tr("Search requests"))
        ll.addWidget(self.search)
        well = _ListWell()
        wl = QVBoxLayout(well)
        wl.setContentsMargins(4, 6, 4, 6)
        self.list = QListWidget()
        self.list.setObjectName("runs")
        SG.glass_scrollbars(self.list)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setMouseTracking(True)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setAccessibleName(tr("Past requests"))
        self.list.viewport().setAutoFillBackground(False)
        self.list.setItemDelegate(RunRows(self))
        self.list_fx = SG.Fx(self.list, space=False)
        wl.addWidget(self.list)
        ll.addWidget(well, 1)
        self.no_match = W.label("", "muted", wrap=True)
        self.no_match.setContentsMargins(8, 0, 8, 0)
        self.no_match.setVisible(False)
        ll.addWidget(self.no_match)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        self.clear_all = W.InlineConfirm(tr("Clear all"), tr("Delete every run?"), tr("Delete all"),
                                         tr("Keep"), name="ghost")  # tr: deletes every past request after asking
        foot.addWidget(self.clear_all)
        foot.addStretch(1)
        ll.addLayout(foot)
        self._left = left
        root.addWidget(left)

        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(34, 4, 34, 24)
        dl.setSpacing(10)
        self.title = W.label("", "title", wrap=True, selectable=True)
        dl.addWidget(self.title)
        status = QHBoxLayout()
        status.setSpacing(8)
        self.state_icon = W.GlyphLabel("ok", "ok", 16)
        icon_holder = QWidget()
        icon_holder.setFixedSize(16, 22)
        ih = QVBoxLayout(icon_holder)
        ih.setContentsMargins(0, 3, 0, 3)
        ih.addWidget(self.state_icon)
        self._icon_holder = icon_holder
        self.state_text = W.label("", "strong")
        self.meta = W.label("", "muted", wrap=True)
        status.addWidget(icon_holder, 0, Qt.AlignmentFlag.AlignTop)
        status.addWidget(self.state_text, 0, Qt.AlignmentFlag.AlignTop)
        status.addWidget(self.meta, 1, Qt.AlignmentFlag.AlignTop)
        dl.addLayout(status)
        self.summary = W.label("", wrap=True, selectable=True)
        dl.addWidget(self.summary)
        # The run's receipt: what it changed, did not do, and where (one per request in a conversation).
        self.receipts_box = QVBoxLayout()
        self.receipts_box.setContentsMargins(0, 0, 0, 0)
        self.receipts_box.setSpacing(10)
        self._receipts_holder = QWidget()
        self._receipts_holder.setLayout(self.receipts_box)
        self._receipts_holder.setVisible(False)
        self.receipt_views: list[ReceiptView] = []
        dl.addWidget(self._receipts_holder)
        dl.addSpacing(14)
        self.steps_heading = W.label(tr("What Voxling did"), "section")
        dl.addWidget(self.steps_heading)
        dl.addSpacing(2)
        self.steps = W.StepList()
        self.no_steps = W.label(tr("This run has no recorded steps."), "muted", wrap=True)
        dl.addWidget(self.steps)
        dl.addWidget(self.no_steps)
        dl.addStretch(1)
        self.detail_scroll = W.scroll_area(detail)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.detail_scroll, 1)
        actions = QHBoxLayout()
        actions.setContentsMargins(*((26, 10, 30, 18) if rtl else (30, 10, 26, 18)))
        actions.setSpacing(6)
        self.again = W.button(tr("Ask this again"), "primary", tr("Puts the request back in the ask panel"))
        self.delete = W.InlineConfirm(tr("Delete"), tr("Delete this run?"), tr("Delete"), tr("Keep"))
        self.save_workflow = W.button(tr("Save as workflow"), "secondary",  # tr: button in History: keep this request as a workflow to run again by name
                                      tr("Keeps these steps under a name, to run again"))  # tr: tooltip of "Save as workflow"
        self.tokens = W.label("", "caption")
        actions.addWidget(self.again)
        actions.addWidget(self.save_workflow)
        actions.addWidget(self.delete)
        # While "Delete this run?" is asked, the question takes the room of "Ask this again".
        self.delete.trigger.clicked.connect(self.again.hide)
        self.delete.trigger.clicked.connect(self.save_workflow.hide)
        self.delete.cancel.clicked.connect(lambda: self.again.setVisible(self.current_run() is not None))
        self.delete.cancel.clicked.connect(lambda: self.save_workflow.setVisible(self._can_save(self.current_run())))
        actions.addStretch(1)
        actions.addWidget(self.tokens)
        rl.addLayout(actions)
        root.addWidget(right, 1)
        self.pages.addWidget(split)

        # ---- page 1: nothing to show
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.setContentsMargins(40, 30, 40, 60)
        el.setSpacing(10)
        el.addStretch(1)
        el.addWidget(_EmptyMark(), 0, Qt.AlignmentFlag.AlignHCenter)
        el.addSpacing(10)
        self.empty_title = W.label(tr("Nothing here yet"), "title", wrap=True)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.empty_text = W.label("", "muted", wrap=True)
        self.empty_text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.empty_text.setFixedWidth(480)
        el.addWidget(self.empty_title)
        el.addWidget(self.empty_text, 0, Qt.AlignmentFlag.AlignHCenter)
        el.addSpacing(10)
        self.empty_action = W.button(tr("Ask Voxling something"), "primary")
        el.addWidget(self.empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_ideas = W.LinkButton(tr("What can I say?"))  # tr: opens a list of example requests
        el.addWidget(self.empty_ideas, 0, Qt.AlignmentFlag.AlignHCenter)
        el.addStretch(2)
        self.pages.addWidget(empty)

        self._stagger = QTimer(self)
        self._stagger.setInterval(16)
        self._stagger.timeout.connect(self._stagger_tick)

        self.search.textChanged.connect(lambda _t: self._apply_filter())
        self.list.currentRowChanged.connect(self._on_row)
        self.clear_all.confirmed.connect(self._clear_all)
        self.delete.confirmed.connect(self._delete_current)
        self.again.clicked.connect(self._ask_again)
        self.save_workflow.clicked.connect(self._save_as_workflow)
        self.empty_action.clicked.connect(self._empty_action)
        self.empty_ideas.clicked.connect(self.bridge.showExamplesRequested)
        self.bridge.historyChanged.connect(self._history_changed)

        self.apply_theme()
        # The list is wide enough for the "Delete every run?" question and its
        # two buttons, which run longer in some languages (measured once styled).
        self._left.setFixedWidth(max(360, min(440, _asking_width(self.clear_all))))
        self.reload()
        W.register_window(ctx, self)

    # ------------------------------------------------------------------ rows arriving together
    def row_alpha(self, row: int) -> float:
        """How far row ``row`` has arrived (rows that appear together stagger by 30 ms)."""
        if not self._appear_at:
            return 1.0
        t = (time.monotonic() - self._appear_at) * 1000.0 - SG.stagger_delay(row)
        if t <= 0:
            return 0.0
        return motion.ease_out(t / theme.DUR_STATE)

    def _start_stagger(self) -> None:
        if motion.enabled() and self.isVisible():
            self._appear_at = time.monotonic()
            self._stagger.start()
        else:
            self._appear_at = 0.0

    def _stagger_tick(self) -> None:
        if (time.monotonic() - self._appear_at) * 1000.0 > 150 + theme.DUR_STATE + 40:
            self._appear_at = 0.0
            self._stagger.stop()
        self.list.viewport().update()

    # ------------------------------------------------------------------ data
    def _history_changed(self) -> None:
        if self.isVisible():
            QTimer.singleShot(0, self.reload)
        else:
            self._dirty = True

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._dirty:
            self.reload()
        self._start_stagger()

    def refresh(self) -> None:
        self._update_empty_state()

    def reload(self) -> None:
        """Read the run logs again, keeping the selection."""
        self._dirty = False
        try:
            self._runs = list_runs_cached(RUNS_SHOWN)
        except Exception:
            self._runs = []
        self._apply_filter()

    def runs(self) -> list:
        return list(self._shown)

    NEAR_S = 180.0  # a conversation's run starts a moment before its first paid turn

    def show_run_near(self, started: float) -> bool:
        """Select the run that started closest to ``started`` (within ``NEAR_S``), clearing the search.
        False when none is that close (a private conversation keeps no run, for one)."""
        if self.search.text():
            self.search.clear()  # the filter runs again, showing every run
            self._apply_filter()
        best, gap = -1, self.NEAR_S
        for i, run in enumerate(self._shown):
            d = abs(float(run.started or 0.0) - float(started))
            if d <= gap:
                best, gap = i, d
        if best < 0:
            return False
        self.list.setCurrentRow(best)
        self._show_run(self._shown[best])
        return True

    def _apply_filter(self) -> None:
        query = self.search.text().strip().casefold()
        if query:
            def hit(run) -> bool:
                # English words match as well as the words on screen.
                hay = " ".join((run.title, run.summary, tr(run.summary) if run.summary else "",
                                W.MODE_LABELS.get(run.mode, run.mode), W.mode_label(run.mode),
                                _STATE_WORDS.get(shown_state(run), run.state), state_word(shown_state(run)))).casefold()
                return all(word in hay for word in query.split())

            shown = [r for r in self._runs if hit(r)]
        else:
            shown = list(self._runs)
        self._shown = shown
        keep = self._current
        self.list.blockSignals(True)
        self.list.clear()
        for run in shown:
            item = QListWidgetItem()
            item.setSizeHint(QSize(100, ROW_HEIGHT))
            item.setData(Qt.ItemDataRole.UserRole, str(run.path))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, run.title)
            item.setData(_TITLE_ROLE, run.title or tr("Untitled request"))
            item.setData(_META_ROLE, run_meta(run))
            item.setData(_STATE_ROLE, shown_state(run))
            item.setToolTip(run.title)
            self.list.addItem(item)
        self.list.blockSignals(False)
        total = len(self._runs)
        if not total:
            self.count.setText("")
        elif query:
            self.count.setText(tr("{shown} of {total}", shown=len(shown),
                                  total=total))  # tr: how many past requests match a search, e.g. "3 of 40"
        else:
            self.count.setText(tr_n("{n} request", "{n} requests", total))
        self.no_match.setVisible(bool(query) and not shown)
        self.no_match.setText(tr("No request matches “{query}”.",
                                 query=self.search.text().strip()))  # tr: {query} is what the user typed in the search
        row = 0
        if keep is not None:
            for i, run in enumerate(shown):
                if Path(run.path) == keep:
                    row = i
                    break
        if shown:
            self.list.setCurrentRow(row)
            self._show_run(shown[row])
        else:
            self._show_run(None)
        self._update_empty_state()

    def _update_empty_state(self) -> None:
        if self._runs:
            self.pages.setCurrentIndex(0)
            return
        self.pages.setCurrentIndex(1)
        if self.ctx.settings.history_enabled:
            self.empty_title.setText(tr("Nothing here yet"))
            self.empty_text.setText(tr("Requests you make show up here, with what Voxling did step by step. "
                                       "They are kept only on this PC."))
            self.empty_action.setText(tr("Ask Voxling something"))
            self.empty_ideas.setVisible(True)
        else:
            self.empty_title.setText(tr("History is off"))
            self.empty_text.setText(tr("Turn it on to keep a list of what you asked and what Voxling did. "
                                       "It stays on this PC."))
            self.empty_action.setText(tr("Open Settings > Privacy"))  # tr: a button; Settings > Privacy is a page
            self.empty_ideas.setVisible(False)
        # A centred, wrapped label does not ask its layout for enough height by itself.
        self.empty_text.ensurePolished()
        self.empty_text.setFixedHeight(self.empty_text.heightForWidth(self.empty_text.width()) + 2)

    def _empty_action(self) -> None:
        if self.ctx.settings.history_enabled:
            self.bridge.showPanelRequested.emit()
        else:
            self.bridge.showSettingsRequested.emit("privacy")

    # ------------------------------------------------------------------ detail
    def _on_row(self, row: int) -> None:
        if 0 <= row < len(self._shown):
            self._show_run(self._shown[row])

    def current_run(self):
        for run in self._shown:
            if self._current is not None and Path(run.path) == self._current:
                return run
        return None

    def _show_run(self, run) -> None:
        has = run is not None
        for w in (self.title, self._icon_holder, self.state_text, self.meta, self.steps_heading, self.again, self.delete):
            w.setVisible(has)
        self.save_workflow.setVisible(self._can_save(run))
        self.delete.reset()
        if not has:
            self._current = None
            self._show_receipts([])
            self.summary.setVisible(False)
            self.steps.set_steps([])
            self.no_steps.setVisible(False)
            self.tokens.setText("")
            return
        self._current = Path(run.path)
        self.title.setText(run.title or tr("Untitled request"))
        theme.mark_script(self.title, self.title.text())  # the user's words: Arabic in Tajawal in any language
        # The request is the user's own words: it reads in its own direction.
        own = Qt.LayoutDirection.RightToLeft if SG.text_is_rtl(self.title.text()) else Qt.LayoutDirection.LeftToRight
        self.title.setLayoutDirection(own)
        glyph, tone = _STATE_GLYPHS.get(shown_state(run), ("minus", "muted"))
        self.state_icon.set(glyph, tone)
        self.state_text.setText(state_word(shown_state(run)))
        bits = [when_text(run.started), W.mode_label(run.mode)]
        if run.duration_s:
            bits.append(W.human_duration(run.duration_s))
        if run.steps:
            bits.append(tr_n("{n} step", "{n} steps", run.steps))
        self.meta.setText("  ·  ".join(b for b in bits if b))
        # The summary is written by the planner, in English. A subscriber's failed run says why in Voxling's words.
        sub = branding.is_subscriber(self.ctx)
        summary = branding.neutral_sentence(run.summary) if sub and run.summary and run.state != "done" else run.summary
        self.summary.setText(tr(summary) if summary else "")
        theme.mark_script(self.summary, self.summary.text())
        self.summary.setVisible(bool(run.summary))
        try:
            from ..brain.history import read_run

            rows = read_run(run.path)
        except Exception:
            rows = []
        self._show_receipts(receipts_from_rows(rows))
        steps = steps_from_rows(rows, sub)
        self.steps.set_steps(steps)
        self.steps.setVisible(bool(steps))
        self.no_steps.setVisible(not steps)
        # Which service or model answered is not something a user needs to read here.
        self.tokens.setText("")
        self.tokens.setVisible(False)
        self.detail_scroll.verticalScrollBar().setValue(0)

    def _show_receipts(self, receipts: list[dict]) -> None:
        for view in self.receipt_views:
            view.setParent(None)
            view.deleteLater()
        self.receipt_views = []
        for receipt in receipts:
            view = ReceiptView(undo=False)  # only the last job can be undone, from the panel or by voice
            view.set_receipt(receipt)
            self.receipts_box.addWidget(view)
            self.receipt_views.append(view)
        self._receipts_holder.setVisible(bool(self.receipt_views))

    @staticmethod
    def _can_save(run) -> bool:
        """A run that did its job can be kept as a workflow (not one that failed or was stopped)."""
        return run is not None and run.state in ("done", "unconfirmed") and bool(run.title)

    def _save_as_workflow(self) -> None:
        run = self.current_run()
        if not self._can_save(run):
            return
        try:
            from ..brain.history import read_run
            from ..brain.workflows import steps_from_run

            steps = [s.label() for s in steps_from_run(read_run(run.path), run.title)]
        except Exception:
            steps = [run.title]
        name = " ".join(run.title.split())
        self.saveAsWorkflow.emit({"name": name[:40] if len(name) <= 40 else "", "steps": steps or [run.title]})

    def _ask_again(self) -> None:
        run = self.current_run()
        if run is not None and run.title:
            self.askAgain.emit(run.title)

    def _delete_current(self) -> None:
        run = self.current_run()
        if run is None:
            return
        try:
            from ..brain.history import delete_run

            delete_run(run.path)
        except Exception:
            pass
        row = self.list.currentRow()
        self._current = None
        self.reload()
        if self._shown:
            self.list.setCurrentRow(min(row, len(self._shown) - 1))

    def _clear_all(self) -> None:
        try:
            from ..brain.history import clear_runs

            clear_runs()
        except Exception:
            pass
        self._current = None
        self.search.clear()
        self.reload()


class _EmptyMark(QWidget):
    """The empty page's picture: a clock drawn in a lens of glass."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(84, 84)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        glass.paint_inner(p, r, r.height() / 2, dark=SG.is_dark(), strength=1.3)
        W.paint_glyph(p, "history", r.adjusted(22, 22, -22, -22), SG.ink("accent"), 1.3)
