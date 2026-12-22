"""Session choices. Saved preferences only leave Keychain on explicit request."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from ..brain.live.prompt import ARABIC_DIALECTS
from ..core import spending
from .control import ControlError, request_accessibility
from .guide import MAX_CONTEXT_LENGTH
from .shortcuts import input_monitoring_allowed, request_input_monitoring


class Options(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("Voxling settings")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        def note(text):
            item = QLabel(text)
            item.setWordWrap(True)
            item.setObjectName("note")
            item.setTextFormat(Qt.PlainText)
            layout.addWidget(item)
            return item

        def toggle(title, callback):
            item = QCheckBox(title)
            item.toggled.connect(callback)
            layout.addWidget(item)
            return item

        def action(row, title, callback):
            item = QPushButton(title)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            row.addWidget(item)
            return item

        note("The floating orb and shortcuts turn off when Voxling quits.")
        toggle("Show floating voice orb", window.orb.set_enabled)
        toggle("Show live captions beside the orb", window.orb.set_captions_enabled)

        def shortcuts(enabled):
            if not enabled:
                window.shortcuts.stop()
                return
            try:
                if not input_monitoring_allowed():
                    request_input_monitoring()
                window.shortcuts.start()
            except ControlError as exc:
                self.hotkeys.setChecked(False)
                self.message.setText(str(exc))
            else:
                self.message.setText("Shortcuts enabled for this session.")

        self.hotkeys = toggle("Control + Option + Space for voice, Esc twice to stop", shortcuts)
        note("Shortcuts require Input Monitoring. Control also needs Accessibility. "
             "Use Screen Recording for local text recognition or screen sharing.")
        row = QHBoxLayout()
        layout.addLayout(row)
        action(row, "Check Accessibility", lambda: self.message.setText(
            "Accessibility is ready." if request_accessibility() else
            "Allow Accessibility in System Settings, then try again."))
        action(row, "Check Screen Recording", window.request_capture)
        note("Arabic voice dialect")
        self.dialect = QComboBox()
        self.dialect.addItem("Match my dialect", "match")
        for code, title in ARABIC_DIALECTS.items():
            self.dialect.addItem(title.split(" (")[0], code)
        layout.addWidget(self.dialect)
        note("Optional preferences for a typed question. Load or type them here, then choose "
             "Include once. Review the text before sharing it with your selected provider.")
        self.context = QLineEdit()
        self.context.setMaxLength(MAX_CONTEXT_LENGTH)
        self.context.setPlaceholderText("For example, use short steps and Mac shortcuts")
        layout.addWidget(self.context)

        def change(kind):
            try:
                if kind == "save":
                    if not self.context.text().strip():
                        self.message.setText("Type a preference to save.")
                        return
                    window.store.set("guide-preferences", self.context.text().strip())
                    self.message.setText("Saved in Keychain.")
                elif kind == "load":
                    self.context.setText(window.store.get("guide-preferences") or "")
                    self.message.setText("Loaded." if self.context.text() else "No saved preferences.")
                else:
                    window.store.delete("guide-preferences")
                    self.context.clear()
                    self.message.setText("Removed from Keychain.")
            except OSError:
                self.message.setText("Keychain is unavailable.")

        row = QHBoxLayout()
        layout.addLayout(row)
        action(row, "Load", lambda: change("load"))
        action(row, "Save in Keychain", lambda: change("save"))
        action(row, "Delete", lambda: change("delete"))
        self.include = toggle("Include once with my next typed question", window._update_label)
        self.context.textChanged.connect(lambda: self.include.setChecked(False))
        self.totals = note("")
        row = QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(QLabel("Session limits (USD)   Daily"))
        self.daily = QDoubleSpinBox()
        self.daily.setRange(0, 10000)
        self.daily.setSpecialValueText("Off")
        self.daily.setPrefix("$")
        row.addWidget(self.daily)
        row.addWidget(QLabel("Monthly"))
        self.monthly = QDoubleSpinBox()
        self.monthly.setRange(0, spending.MAX_LIMIT_USD)
        self.monthly.setSpecialValueText("Off")
        self.monthly.setPrefix("$")
        row.addWidget(self.monthly)
        self.message = note("")
        action(layout, "Done", self.accept)

    def showEvent(self, event):
        super().showEvent(event)
        try:
            summary = spending.ledger().summary()
        except OSError:
            self.totals.setText("Spending history unavailable. Check Application Support permissions.")
            return
        self.totals.setText(f"Estimated API use today ${summary.today:.4f}  ·  This month ${summary.month:.4f}. "
                            "Reports can be late. An active call can exceed the limit.")

    def limit_message(self):
        limits = SimpleNamespace(spend_limit_day=self.daily.value(), spend_limit_month=self.monthly.value())
        try:
            status = spending.blocked(limits)
        except OSError:
            return "Cannot verify your spending limit. Check storage access."
        if status is None:
            return ""
        period = "Daily" if status.period == "day" else "Monthly"
        return f"{period} estimate reached. See Settings."

    def clear_once(self):
        self.include.setChecked(False)
        self.context.clear()
