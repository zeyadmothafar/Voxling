"""The warning that turns on Allow everything (``voxling.core.allow_all``).

This window is the only way to turn it on: from Settings > Safety, from the tray menu, or when the user said
"allow everything" or "stop asking me" (voice only opens it). It says plainly what Voxling may now do without
asking and what still asks, lets the user choose how long it lasts ("only until Voxling closes", the default, or
"always"), and enables "Yes, allow everything" only once "I understand" is ticked and a few seconds have
passed. Voxling never acts on its own windows, so it cannot press the button itself.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..core import allow_all
from . import widgets as W
from .bridge import AppContext
from .i18n import N_, tr

WAIT_S = 4  # seconds before "Yes, allow everything" can be pressed

# What Voxling may do without asking, and what still asks (English; shown through tr()).
SKIPPED: tuple[str, ...] = (
    N_("Use your mouse and keyboard, click and type anywhere"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
    N_("Run commands, and open the Run dialog, Command Prompt and PowerShell"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
    N_("Delete files and folders (they go to the Recycle Bin)"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
    N_("Close apps, even with unsaved work"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
    N_("Change Windows settings"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
    N_("Send ordinary messages and emails, and edit Office documents"),  # tr: a line in the Allow everything warning: what Voxling may do without asking
)
KEPT: tuple[str, ...] = (
    N_("Money: paying, ordering, checkout, cards, bank, wallets and crypto"),  # tr: a line in the Allow everything warning: what Voxling still asks about
    N_("Passwords, PINs, one-time codes, keys and password managers"),  # tr: a line in the Allow everything warning: what Voxling still asks about
    N_("Personal data or files leaving this PC: ID, passport, health, bank papers, uploads"),  # tr: a line in the Allow everything warning: what Voxling still asks about
    N_("Security: antivirus, firewall, accounts, administrator rights, erasing for good, formatting drives"),  # tr: a line in the Allow everything warning: what Voxling still asks about
    N_("Installing, updating or removing programs, and shutting down or restarting the PC"),  # tr: a line in the Allow everything warning: what Voxling still asks about
    N_("Commands that Voxling cannot judge, such as Python or other scripts"),  # tr: a line in the Allow everything warning: what Voxling still asks about
)
STILL = N_("Esc twice still stops everything, and moving your mouse takes control back. Blocked apps, sharing one "
           "window, Practice and your spending limits still apply. Windows running as administrator stay "
           "off limits.")


class AllowAllDialog(W.Window):
    """The Allow everything warning. ``accepted_with`` carries the chosen duration ("session" or "always")
    after the user confirmed; closing it any other way changes nothing."""

    accepted_with = Signal(str)

    def __init__(self, ctx: AppContext, *, clock=time.monotonic):
        super().__init__(ctx, tr("Allow everything?"), (580, 760), (500, 600), resizable=True)  # tr: the title of the warning before turning on the setting "Allow everything"
        self._clock = clock
        self._opened = clock()
        self._done = False
        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.GlyphLabel("bolt", "accent", 22))
        top.addWidget(W.label(tr("Allow everything?"), "strong"))  # tr: the title of the warning before turning on the setting "Allow everything"
        top.addStretch(1)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 60

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(32, 6, 32, 20)
        lay.setSpacing(10)
        self.warning = W.InlineNotice(
            "warn", tr("Voxling will stop asking before it acts."),
            tr("Turn this on only if you watch what Voxling does. A mistake can't always be undone."), closable=False)
        lay.addWidget(self.warning)
        lay.addWidget(W.label(tr("Without asking first, Voxling may:"), "section", wrap=True))
        self.skipped_rows = [self._line("minus", "warn", text) for text in SKIPPED]
        for row in self.skipped_rows:
            lay.addWidget(row)
        lay.addWidget(W.label(tr("Voxling still always asks before:"), "section", wrap=True))
        self.kept_rows = [self._line("shield", "ok", text) for text in KEPT]
        for row in self.kept_rows:
            lay.addWidget(row)
        lay.addWidget(W.label(tr(STILL), "muted", wrap=True))
        lay.addStretch(1)
        self.area = W.scroll_area(inner)
        root.addWidget(self.area, 1)

        # Always in sight: how long, "I understand", and the buttons.
        confirm = QVBoxLayout()
        confirm.setContentsMargins(32, 10, 32, 0)
        confirm.setSpacing(10)
        how = QHBoxLayout()
        how.setSpacing(12)
        how.addWidget(W.label(tr("How long?"), "section"))  # tr: beside the choice of how long Allow everything stays on
        self.duration = W.Segmented([
            (allow_all.SESSION, tr("Until Voxling closes")),  # tr: a choice: Allow everything stays on only until Voxling is closed
            (allow_all.ALWAYS, tr("Always")),  # tr: a choice: Allow everything stays on, also after Voxling restarts
        ])
        self.duration.set_value(allow_all.SESSION)
        how.addWidget(self.duration, 1)
        confirm.addLayout(how)
        self.understand = W.CheckBox(tr("I understand that Voxling will act without asking me first."))
        confirm.addWidget(self.understand)
        root.addLayout(confirm)

        foot = QHBoxLayout()
        foot.setContentsMargins(32, 10, 32, 20)
        foot.setSpacing(10)
        self.wait_note = W.label("", "caption", wrap=True)
        foot.addWidget(self.wait_note, 1)
        self.cancel = W.button(tr("Cancel"), "secondary")
        self.yes = W.button(tr("Yes, allow everything"), "primary")  # tr: the button that turns on Allow everything
        self.yes.setEnabled(False)
        foot.addWidget(self.cancel)
        foot.addWidget(self.yes)
        root.addLayout(foot)

        self.cancel.clicked.connect(self.close)
        self.yes.clicked.connect(self._confirm)
        self.understand.toggled.connect(lambda _on: self._update())
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update)
        self._timer.start()
        self._update()
        self.apply_theme()
        W.register_window(ctx, self)

    @staticmethod
    def _line(glyph: str, tone: str, text: str) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(W.GlyphLabel(glyph, tone, 14), 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(W.label(tr(text), wrap=True), 1)
        return row

    def seconds_left(self) -> int:
        return max(0, int(WAIT_S - (self._clock() - self._opened) + 0.999))

    def ready(self) -> bool:
        """"Yes, allow everything" can be pressed: "I understand" is ticked and the wait is over."""
        return self.understand.isChecked() and self.seconds_left() == 0

    def _update(self) -> None:
        left = self.seconds_left()
        self.yes.setEnabled(self.ready())
        if left:
            self.wait_note.setText(tr("Read this first. You can confirm in {n} s.", n=left))  # tr: under the Allow everything warning; {n} is a number of seconds
        elif not self.understand.isChecked():
            self.wait_note.setText(tr("Tick \"I understand\" to confirm."))  # tr: under the Allow everything warning; "I understand" is the tick box above
        else:
            self.wait_note.setText("")
        if not left and self._timer.isActive() and self.understand.isChecked():
            self._timer.stop()

    def _confirm(self) -> None:
        if not self.ready() or self._done:
            return
        self._done = True
        value = self.duration.value() if self.duration.value() in (allow_all.SESSION, allow_all.ALWAYS) \
            else allow_all.SESSION
        s = self.ctx.settings
        s.allow_all = value
        self.ctx.bridge.settingsSaved.emit()  # saved ("until Voxling closes" is written as off) and applied
        self.accepted_with.emit(value)
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)


def offer(ctx: AppContext, parent_ref: list | None = None) -> AllowAllDialog | None:
    """Open the warning (one at a time). ``parent_ref``: a one-item list that keeps the open dialog alive."""
    if allow_all.active(ctx.settings):
        return None
    if parent_ref is not None and parent_ref and parent_ref[0] is not None and parent_ref[0].isVisible():
        dialog = parent_ref[0]
    else:
        dialog = AllowAllDialog(ctx)
        if parent_ref is not None:
            if parent_ref:
                parent_ref[0] = dialog
            else:
                parent_ref.append(dialog)
    dialog.present()
    return dialog


def turn_off(ctx: AppContext) -> None:
    """Allow everything off (the tray menu, Settings > Safety): Voxling asks before risky actions again."""
    if ctx.settings.allow_all != allow_all.OFF:
        ctx.settings.allow_all = allow_all.OFF
        ctx.bridge.settingsSaved.emit()


__all__ = ["AllowAllDialog", "offer", "turn_off", "WAIT_S", "SKIPPED", "KEPT", "STILL"]
