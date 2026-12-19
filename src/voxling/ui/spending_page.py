"""Settings > Spending: what Voxling has cost today and this month, and the user's limits.

The amounts come from the local spending ledger (``voxling.core.spending``): estimates from the
services' public prices, never the bill itself. Three limits, each "No limit" at zero: one
conversation, one day, one month. At 80% Voxling says so once. At a conversation's limit it asks
whether to raise it for that conversation; at a day's or a month's it ends the conversation or task
politely and starts nothing paid until the limit is raised or the period is over. Models on this PC cost nothing and are never limited.
"""
from __future__ import annotations

import logging
from typing import Any

import shiboken6
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from ..core import spending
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
        window._rows(totals, self.today_row, self.month_row)
        totals.addWidget(self.breakdown)
        note = W.label(tr("Estimates from each service's public prices. Your bill from the service is what counts. "
                          "Models on this PC cost nothing."), "caption", wrap=True)
        totals.addWidget(note)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        self.open_record = W.button(tr("Open the spending record"))  # tr: opens the folder with the local record of what Voxling spent
        self.open_record.setToolTip(tr("Amounts, model names and times only. Never what was said or seen."))  # tr: what the spending record holds
        actions.addWidget(self.open_record)
        actions.addStretch(1)
        holder = QWidget()
        holder.setLayout(actions)
        totals.addWidget(holder)

        limits = window._card(page, tr("Limits"))  # tr: heading: the spending limits the user sets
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
        try:
            summary = spending.ledger().summary()
        except Exception:
            log.warning("reading the spending record failed", exc_info=True)
            summary = spending.Summary()
        self.today.setText(spending.money(summary.today))
        self.month.setText(spending.money(summary.month))
        parts = [f"{tr(KIND_NAMES[k])} {spending.money(v)}" for k, v in
                 sorted(summary.by_kind.items(), key=lambda kv: -kv[1]) if k in KIND_NAMES and v > 0]
        if parts:
            self.breakdown.setText(tr("Where it went: {parts}", parts=" · ".join(parts)))  # tr: {parts} lists what this month's money went to, such as "conversations $1.20 · typed tasks $0.30"
        else:
            self.breakdown.setText(tr("Nothing paid yet this month."))
        self.breakdown.show()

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
        folder = spending.ledger().folder
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        W.open_folder(folder)
