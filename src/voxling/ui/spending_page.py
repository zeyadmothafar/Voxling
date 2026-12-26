"""Settings > Spending: what Voxling has cost today and this month, and the user's limits.

The amounts come from the local spending ledger (``voxling.core.spending``): estimates from the
services' public prices, never the bill itself. Three limits, each "No limit" at zero: one
conversation, one day, one month. At 80% Voxling says so once. At a conversation's limit it asks
whether to raise it for that conversation; at a day's or a month's it ends the conversation or task
politely and starts nothing paid until the limit is raised or the period is over. Models on this PC cost nothing and are never limited.

"See the details" opens the spending window (``spending_window``). With a Voxling key saved
(``core.subscription``) the "So far" card shows the plan instead of dollars: the share of this month's
allowance used, the hours of conversation left at the user's pace, the day it resets, and "Manage
subscription".
"""
from __future__ import annotations

import logging
from typing import Any

import shiboken6
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from ..core import spending, spending_report as R, subscription as S
from . import widgets as W
from .i18n import N_, tr

log = logging.getLogger("voxling.ui.spending")

# (setting, title, description, step in cents, highest in cents)
LIMITS: tuple[tuple[str, str, str, int, int], ...] = (
    ("spend_limit_conversation", N_("Each conversation"),  # tr: a spending limit for one conversation
     N_("Voxling tells you at 80%. At the limit it asks whether to raise it for that conversation, and ends it politely if not."), 25, 10_000),
    ("spend_limit_day", N_("Each day"),  # tr: a spending limit for one calendar day
     N_("Conversations and typed tasks stop at the limit until tomorrow."), 100, 100_000),
    ("spend_limit_month", N_("Each month"),  # tr: a spending limit for one calendar month
     N_("Conversations and typed tasks stop at the limit until next month."), 500, 1_000_000),
)
KIND_NAMES: dict[str, str] = {
    "conversation": N_("conversations"),  # tr: part of "Where it went: conversations $1.20 · typed tasks $0.30"
    "task": N_("typed tasks"),  # tr: part of "Where it went: conversations $1.20 · typed tasks $0.30"
    "screen": N_("screen work"),  # tr: part of "Where it went: …"; Voxling working in an app's window step by step
    "check": N_("checks"),  # tr: part of "Where it went: …"; quick looks that confirm what happened on screen
    "image": N_("pictures"),  # tr: part of "Where it went: …"; generated images
    "voice": N_("voice"),  # tr: part of "Where it went: …"; turning speech into text and text into speech
}
REFRESH_MS = 5000  # the totals refresh this often while the page shows


class MoneySpin(W._Spin):
    """Whole cents shown as dollars ("$1.25") in the stepper's glass well; zero reads "No limit"."""

    def textFromValue(self, value: int) -> str:  # noqa: N802 - Qt name
        return f"${value / 100:,.2f}"

    def valueFromText(self, text: str) -> int:  # noqa: N802
        cleaned = "".join(ch for ch in text if ch.isdigit() or ch in ".,")
        cleaned = cleaned.replace(",", "") if "." in cleaned else cleaned.replace(",", ".")
        try:
            return max(self.minimum(), min(self.maximum(), int(round(float(cleaned) * 100))))
        except ValueError:
            return self.minimum()

    def validate(self, text: str, pos: int):  # noqa: N802
        if text == self.specialValueText():
            return QValidator.State.Acceptable, text, pos
        if not all(ch.isdigit() or ch in "$., " for ch in text):
            return QValidator.State.Invalid, text, pos
        if not any(ch.isdigit() for ch in text):
            return QValidator.State.Intermediate, text, pos
        return QValidator.State.Acceptable, text, pos


class MoneyStepper(QWidget):
    """A limit in dollars between clear minus and plus buttons, like ``widgets.Stepper``."""

    valueChanged = Signal(int)  # cents

    def __init__(self, step_cents: int, high_cents: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.spin = MoneySpin()
        self.spin.setRange(0, high_cents)
        self.spin.setSingleStep(step_cents)
        self.spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setKeyboardTracking(False)
        self.spin.setSpecialValueText(tr("No limit"))  # tr: a spending limit that is off; best under ~12 characters
        fm = self.spin.fontMetrics()
        widest = max(fm.horizontalAdvance(tr("No limit")), fm.horizontalAdvance(self.spin.textFromValue(high_cents)))
        self.spin.setFixedWidth(max(120, int(widest) + 36))
        self.minus = W.IconButton("minus", tr("Less"), 40, kind="glass")  # tr: lowers a number by one step
        self.plus = W.IconButton("plus", tr("More"), 40, kind="glass")  # tr: raises a number by one step
        for b in (self.minus, self.plus):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setAutoRepeat(True)
        self.minus.clicked.connect(self.spin.stepDown)
        self.plus.clicked.connect(self.spin.stepUp)
        lay.addWidget(self.minus)
        lay.addWidget(self.spin)
        lay.addWidget(self.plus)
        self.spin.valueChanged.connect(self.valueChanged)
        self.spin.valueChanged.connect(lambda _v: self._edges())
        self._edges()

    def _edges(self) -> None:
        self.minus.setEnabled(self.spin.value() > self.spin.minimum())
        self.plus.setEnabled(self.spin.value() < self.spin.maximum())

    def value(self) -> int:
        return self.spin.value()

    def set_value(self, cents: int) -> None:
        self.spin.blockSignals(True)
        self.spin.setValue(int(cents))
        self.spin.blockSignals(False)
        self._edges()


class SpendingPage:
    """Builds the page into the settings window's layout ``page``."""

    def __init__(self, window: Any, page: QVBoxLayout) -> None:
        self.window = window
        self.ctx = window.ctx

        totals = window._card(page, tr("So far"))  # tr: heading: what Voxling has cost until now
        self.today = W.label("", "strong")
        self.month = W.label("", "strong")
        self.breakdown = W.label("", "muted", wrap=True)
        self.today_row = W.setting_row(tr("Today"), "", self.today)
        self.month_row = W.setting_row(tr("This month"), "", self.month)
        # A subscriber's plan, in place of the dollars (shown only with a Voxling key).
        self.plan = W.label("", "strong")
        self.plan_row = W.setting_row(tr("Your plan"), "", self.plan)  # tr: the Voxling subscription plan
        allowance = QWidget()
        al = QVBoxLayout(allowance)
        al.setContentsMargins(0, 2, 0, 2)
        al.setSpacing(8)
        self.allowance_words = W.label("", "strong", wrap=True)
        from .spending_window import Meter

        self.allowance = Meter()
        self.allowance.setAccessibleName(tr("This month's allowance used"))
        self.allowance_left = W.label("", "muted", wrap=True)
        al.addWidget(self.allowance_words)
        al.addWidget(self.allowance)
        al.addWidget(self.allowance_left)
        self.allowance_row = allowance
        window._rows(totals, self.today_row, self.month_row, self.plan_row, self.allowance_row)
        totals.addWidget(self.breakdown)
        self.note = W.label("", "caption", wrap=True)
        totals.addWidget(self.note)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(6)
        self.open_record = W.button(tr("See the details"))  # tr: opens the spending window: each day, what it went on, the costliest conversations
        self.open_record.setToolTip(tr("Each day, what it went on, and the costliest conversations."))  # tr: what the spending window shows
        self.manage = W.button(tr("Manage subscription"), "ghost")  # tr: opens the page to change or cancel the plan and see invoices
        self.manage.clicked.connect(self._manage)
        actions.addWidget(self.open_record)
        actions.addWidget(self.manage)
        actions.addStretch(1)
        holder = QWidget()
        holder.setLayout(actions)
        totals.addWidget(holder)

        limits = window._card(page, tr("Limits"))  # tr: heading: the spending limits the user sets
        self.limits_card = window._last_card  # dollar limits are for a key of one's own; a plan has its allowance
        self.steppers: dict[str, MoneyStepper] = {}
        rows = []
        for name, title, description, step, high in LIMITS:
            stepper = MoneyStepper(step, high)
            stepper.spin.setAccessibleName(tr(title))
            self.steppers[name] = stepper
            rows.append(W.setting_row(tr(title), tr(description), stepper))
            stepper.valueChanged.connect(lambda cents, n=name: self._on_limit(n, cents))
        window._rows(limits, *rows)
        limits.addWidget(W.label(tr("When a limit is reached, Voxling starts nothing paid until you raise it or the day "
                                    "or month is over. Models on this PC keep working."), "caption", wrap=True))
        page.addStretch(1)

        self.open_record.clicked.connect(self._open_record)
        self.spending_window = None
        self.status: S.SubscriptionStatus | None = None
        self._relay = _StatusRelay()
        self._relay.got.connect(self._on_status)
        self._manage_answer = W.Said()
        self._manage_answer.said.connect(self._on_manage_said)
        self._timer = QTimer(page.parentWidget() or None)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh_totals)

    # -- loading

    def load(self) -> None:
        s = self.ctx.settings
        for name, stepper in self.steppers.items():
            stepper.set_value(int(round(spending.sanitize_limit(getattr(s, name, 0.0)) * 100)))
        self.refresh_totals()

    def refresh_totals(self) -> None:
        if not shiboken6.isValid(self.today):
            self._timer.stop()
            return
        subscriber = S.is_subscriber(getattr(self.ctx, "secrets", None))
        for row in (self.today_row, self.month_row):
            W.show_row(row, not subscriber)
        for row in (self.plan_row, self.allowance_row):
            W.show_row(row, subscriber)
        for w in self.limits_card:
            w.setVisible(not subscriber)
        if getattr(self.plan_row, "_sep", None) is not None:
            self.plan_row._sep.hide()  # the plan is the card's first row
        if subscriber:
            sub = S.subscription()
            self.status = sub.cached(self.ctx.secrets)
            sub.refresh(self.ctx.secrets, self._relay.got.emit)
            self._show_plan()
            return
        self.manage.hide()
        self.note.setText(tr("Estimates from each service's public prices. Your bill from the service is what counts. "
                             "Models on this PC cost nothing."))
        try:
            summary = spending.ledger().summary()
        except Exception:
            log.warning("reading the spending record failed", exc_info=True)
            summary = spending.Summary()
        self.today.setText(spending.money(summary.today))
        self.month.setText(spending.money(summary.month))
        from .spending_window import money

        parts = [f"{tr(KIND_NAMES[k])} {money(v)}" for k, v in
                 sorted(summary.by_kind.items(), key=lambda kv: -kv[1]) if k in KIND_NAMES and v > 0]
        if parts:
            self.breakdown.setText(tr("Where it went: {parts}", parts=" · ".join(parts)))  # tr: {parts} lists what this month's money went to, such as "conversations $1.20 · typed tasks $0.30"
        else:
            self.breakdown.setText(tr("Nothing paid yet this month."))
        self.breakdown.show()

    def _on_status(self, status: object) -> None:
        if not shiboken6.isValid(self.plan):
            return
        self.status = status if isinstance(status, S.SubscriptionStatus) else None
        if S.is_subscriber(getattr(self.ctx, "secrets", None)):
            self._show_plan()

    def _show_plan(self) -> None:
        """A subscriber's "So far": the plan and its allowance, never dollars."""
        from .spending_window import KIND_TITLES, first_days_text, isolate, long_date_text, percent_text, plan_left_text

        st = self.status
        self.note.setText(tr("Shares of your plan's allowance, worked out from the record on this PC. "
                             "Your subscription page shows what counts. Models on this PC use none of it."))
        if st is None:
            self.plan.setText(tr("Voxling subscription"))  # tr: shown while the plan's name is not known
            self.allowance_words.setText(tr("Voxling can't show your allowance right now."))
            self.allowance.hide()
            self.allowance_left.setText(tr("It shows here once Voxling reaches your account. Your conversations keep working."))
            self.breakdown.hide()
            self.manage.hide()
            return
        self.plan.setText(st.plan)
        self.allowance.show()
        self.allowance.set_value(st.used_share)
        self.allowance_words.setText(tr("{percent} of this month's allowance used", percent=percent_text(st.used_share)))  # tr: {percent} is a percentage such as 62%
        left = plan_left_text(st)
        resets = tr("Resets on {date}.", date=long_date_text(st.resets_on)) if st.resets_on else ""  # tr: when the allowance starts again; {date} is a date such as "1 January 2027"
        inactive = "" if st.active else tr("Your subscription isn't active, so paid conversations and tasks don't start. "
                                           "Manage subscription to start it again.")
        self.allowance_left.setText(" ".join(x for x in (inactive, left, resets, first_days_text(st)) if x))
        try:
            kinds = R.report(R.this_month()).by_kind
        except Exception:
            kinds = []
        shares = R.allowance_shares(kinds, st.used_share, st.by_kind or None)
        parts = [f"{tr(KIND_NAMES.get(k, KIND_TITLES.get(k, k)))} {isolate(percent_text(v))}" for k, v in shares]
        if parts:
            self.breakdown.setText(tr("Where it went: {parts}", parts=" · ".join(parts)))
            self.breakdown.show()
        else:
            self.breakdown.hide()
        self.manage.setVisible(st.can_manage)

    def _manage(self) -> None:
        st = self.status
        if st is not None and st.can_manage:
            W.manage_subscription(self.ctx, self._manage_answer.said)

    def _on_manage_said(self, _level: str, message: str, hint: str) -> None:
        self.allowance_left.setText(" ".join(tr(x) for x in (message, hint) if x))

    def shown(self, visible: bool) -> None:
        """The page came into view (refresh now and every few seconds) or left it."""
        if visible:
            self.refresh_totals()
            self._timer.start()
        else:
            self._timer.stop()

    # -- changes

    def _on_limit(self, name: str, cents: int) -> None:
        self.window._set(name, spending.sanitize_limit(cents / 100))

    def _open_record(self) -> None:
        """The spending window: each day, what it went on, the costliest conversations."""
        from .spending_window import SpendingWindow

        win = self.spending_window
        if win is None or not shiboken6.isValid(win):
            win = self.spending_window = SpendingWindow(self.ctx)
        win.reload()
        win.present()


class _StatusRelay(QObject):
    """Brings a subscription status fetched on another thread to the window's thread."""

    got = Signal(object)
