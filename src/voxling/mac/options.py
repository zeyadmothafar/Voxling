"""Session choices. Language and limits are saved; the orb and shortcuts are not.

Saved preferences only leave Keychain on explicit request.
"""
from __future__ import annotations

from functools import partial
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..core import frozen, spending
from ..core.text import N_
from ..ui.i18n import tr
from . import logs
from .control import ControlError, request_accessibility
from .guide import MAX_CONTEXT_LENGTH
from .labels import own, shown
from .plan import VOXLING
from .shortcuts import input_monitoring_allowed, request_input_monitoring


# brain.live.prompt.ARABIC_DIALECTS, by the names people use for them
DIALECTS = {
    "match": N_("Match my dialect"),
    "egyptian": N_("Egyptian Arabic"),
    "gulf": N_("Gulf Arabic"),
    "levantine": N_("Levantine Arabic"),
    "iraqi": N_("Iraqi Arabic"),
    "maghrebi": N_("Maghrebi Arabic"),
    "sudanese": N_("Sudanese Arabic"),
    "msa": N_("Modern Standard Arabic"),
}


def notices_text() -> str:
    """What this copy contains first (the build writes it into PACKAGES.txt), then the notices and the other licences."""
    texts = frozen.others_licences()
    main = {name: frozen.licence_text(name) for name in ("NOTICE", "LICENSE")}
    if not all(main.values()):
        return ""
    order = {name: texts.pop(name) for name in frozen.BUILT_LICENCE_TEXTS if name in texts} | main | texts
    return "\n\n\n".join(f"{'#' * 78}\n{name}\n{'#' * 78}\n\n{text.strip()}" for name, text in order.items()) + "\n"


class Options(QDialog):
    def __init__(self, window):
        super().__init__(window)
        put = window.words.put
        self._change = window._save
        self._chosen = lambda: window.provider.currentData()
        put(self.setWindowTitle, N_("Voxling settings"))
        self.setMinimumWidth(640)  # wide enough that all of it fits on a 13-inch MacBook's screen
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        def note(text):
            item = QLabel()
            put(item.setText, text)
            item.setWordWrap(True)
            item.setObjectName("note")
            item.setTextFormat(Qt.PlainText)
            layout.addWidget(item)
            return item

        def toggle(title, callback):
            item = QCheckBox()
            put(item.setText, title)
            item.toggled.connect(callback)
            layout.addWidget(item)
            return item

        def action(row, title, callback):
            item = QPushButton()
            put(item.setText, title)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            row.addWidget(item)
            return item

        note(N_("The floating orb and shortcuts turn off when Voxling quits."))
        toggle(N_("Show floating voice orb"), window.orb.set_enabled)
        toggle(N_("Show live captions beside the orb"), window.orb.set_captions_enabled)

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
                self.say(str(exc))
            else:
                self.say(N_("Shortcuts enabled for this session."))

        self.hotkeys = toggle(N_("Control + Option + Space for voice, Esc twice to stop"), shortcuts)
        note(N_("Shortcuts require Input Monitoring. Control needs Accessibility. Sharing the screen or a window and "
                "finding text need Screen Recording and Accessibility, so that passwords can be covered."))
        row = QHBoxLayout()
        layout.addLayout(row)
        action(row, N_("Check Accessibility"), lambda: self.say(
            N_("Accessibility is ready.") if request_accessibility() else
            N_("Allow Accessibility in System Settings, then try again.")))
        action(row, N_("Check Screen Recording"), window.request_capture)
        row = QHBoxLayout()
        layout.addLayout(row)
        about = note(N_("Say a name instead of an address in calendar and email drafts."))
        layout.removeWidget(about)
        row.addWidget(about, 1)
        action(row, N_("Your people"), self._people)
        note(N_("Arabic voice dialect"))
        self.dialect = QComboBox()
        for code, title in DIALECTS.items():
            self.dialect.addItem("", code)
            put(partial(self.dialect.setItemText, self.dialect.count() - 1), title)
        layout.addWidget(self.dialect)
        note(N_("Optional preferences for a typed question. Load or type them here, then choose "
             "Include once. Review the text before sharing it with your selected provider."))
        self.context = QLineEdit()
        self.context.setMaxLength(MAX_CONTEXT_LENGTH)
        put(self.context.setPlaceholderText, N_("For example, use short steps and Mac shortcuts"))
        layout.addWidget(self.context)

        def change(kind):
            try:
                if kind == "save":
                    if not self.context.text().strip():
                        self.say(N_("Type a preference to save."))
                        return
                    window.store.set("guide-preferences", self.context.text().strip())
                    self.say(N_("Saved in Keychain."))
                elif kind == "load":
                    self.context.setText(window.store.get("guide-preferences") or "")
                    self.say(N_("Loaded.") if self.context.text() else N_("No saved preferences."))
                else:
                    window.store.delete("guide-preferences")
                    self.context.clear()
                    self.say(N_("Removed from Keychain."))
            except OSError:
                self.say(N_("Keychain is unavailable."))

        row = QHBoxLayout()
        layout.addLayout(row)
        action(row, N_("Load"), lambda: change("load"))
        action(row, N_("Save in Keychain"), lambda: change("save"))
        action(row, N_("Delete"), lambda: change("delete"))
        self.include = toggle(N_("Include once with my next typed question"), window._update_label)
        self.context.textChanged.connect(lambda: self.include.setChecked(False))
        self.totals = note("")
        row = QHBoxLayout()
        layout.addLayout(row)

        def limit(title, name):
            head = QLabel()
            put(head.setText, title)
            row.addWidget(head)
            box = QDoubleSpinBox()
            box.setRange(0, spending.MAX_LIMIT_USD)
            put(box.setSpecialValueText, N_("Off"))
            box.setPrefix("$")
            box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)  # typed, or the up and down keys
            box.setValue(getattr(window.saved, name))
            box.valueChanged.connect(lambda value: self._change(**{name: value}))
            row.addWidget(box)
            return box

        self.daily = limit(N_("Limits (USD)   Daily"), "spend_limit_day")
        self.monthly = limit(N_("Monthly"), "spend_limit_month")
        self.message = note("")
        note(own("If something goes wrong, the log says what Voxling did. It never holds your keys or what you say or type."))
        row = QHBoxLayout()
        layout.addLayout(row)
        action(row, own("Show log in Finder"), lambda: logs.show_in_finder() or self.say(own("There is no log yet.")))
        action(row, own("Copy diagnostics"), self._copy_diagnostics)
        action(row, N_("Open-source notices"), self._notices)
        action(layout, N_("Done"), self.accept)

    def _notices(self):
        """The licence texts, read-only. In English and left to right, whatever the interface language."""
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Open-source notices"))
        dialog.resize(720, 560)
        text = QPlainTextEdit(notices_text() or tr("The licence files are missing from this copy of Voxling. "
                                                   "You can read them on the project page."))
        text.setReadOnly(True)
        text.setLayoutDirection(Qt.LeftToRight)
        text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))  # the lists line up with spaces
        text.setAccessibleName(tr("Open-source notices"))
        QVBoxLayout(dialog).addWidget(text)
        dialog.exec()
        dialog.deleteLater()

    def _copy_diagnostics(self):
        QGuiApplication.clipboard().setText(logs.diagnostics(str(self._chosen() or "")))
        self.say(own("Copied. It holds versions, permissions and the last problems, and nothing you said or typed."))

    def _people(self):
        from .people import People

        dialog = People(self)
        dialog.exec()
        dialog.deleteLater()

    def say(self, text):
        self.message.setText(shown(text))

    def showEvent(self, event):
        super().showEvent(event)
        if self._chosen() == VOXLING:
            self.totals.setText(tr("With a Voxling key your plan's monthly allowance counts, not these limits. Choose API key "
                                   "to see how much is used."))  # tr: "API key" is a button; use its translation
            return
        try:
            summary = spending.ledger().summary()
        except OSError:
            self.totals.setText(tr("Spending history unavailable. Check Application Support permissions."))
            return
        self.totals.setText(tr("Estimated API use today ${today}  ·  This month ${month}. Reports can be late. An active "
                               "call can exceed the limit.", today=f"{summary.today:.4f}", month=f"{summary.month:.4f}"))

    def limits(self):
        if self._chosen() == VOXLING:
            return SimpleNamespace(spend_limit_day=0.0, spend_limit_month=0.0)
        return SimpleNamespace(spend_limit_day=self.daily.value(), spend_limit_month=self.monthly.value())

    def limit_message(self):
        if self._chosen() == VOXLING:
            return ""
        try:
            status = spending.blocked(self.limits())
        except OSError:
            return N_("Cannot verify your spending limit. Check storage access.")
        if status is None:
            return ""
        return (N_("Daily estimate reached. See Settings.") if status.period == "day"
                else N_("Monthly estimate reached. See Settings."))

    def clear_once(self):
        self.include.setChecked(False)
        self.context.clear()
