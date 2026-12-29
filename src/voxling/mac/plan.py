"""The Voxling key on a Mac: one key for everything, as a choice beside Gemini and OpenAI.

A subscriber chooses Voxling in the window and pastes the key from their email. It is checked before it is kept in
Keychain (name ``voxling``), and from then on Voxling is chosen when the window opens. Which address a key goes to is
decided by the key itself (``core.service``); ``vendor`` makes sure that a Voxling key is used for Voxling only, that
no other key is used in its place, and that nothing falls back to another service.
"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from ..core import branding, service, subscription, text as sentences
from ..core.subscription import KEY_NAME as VOXLING
from ..core.text import N_, join
from ..core.types import ProviderError
from ..ui import i18n
from ..ui.i18n import tr

log = logging.getLogger("voxling.mac.plan")

MISPLACED = N_("This is a Voxling key. Choose Voxling in the list of services first, then paste it.")
CHARGES = N_("API charges may apply.")
ALLOWANCE = N_("This uses some of this month's Voxling allowance.")
NOT_KEPT = N_("Could not update Keychain. Check access and try again.")

# The shared hints name a page that the Windows app has. Here the key and the plan are behind the button "API key".
_HERE = {
    service.PROBLEMS["voxling_key_unknown"][1]:
        N_("Copy the whole key from your Voxling email, then choose API key and paste it."),  # tr: "API key" is a button; use its translation
    service.PROBLEMS["voxling_key_inactive"][1]:
        N_("Choose API key and press Manage subscription to see why."),  # tr: "API key" and "Manage subscription" are buttons; use their translations
    service.PROBLEMS["voxling_allowance_used"][1]:
        N_("Choose API key to see the day it starts again. Manage subscription there has bigger plans."),  # tr: "API key" and "Manage subscription" are buttons; use their translations
    service.PROBLEMS["voxling_first_days"][1]:
        N_("Choose API key to see when the rest opens."),  # tr: "API key" is a button; use its translation. The rest of the month's allowance, which can be used after the first days
    "To keep it, open Settings > Your key and press Manage subscription.":  # after the end of a cancelled plan (``service.error``)
        N_("To keep it, choose API key and press Manage subscription."),  # tr: "it" is the user's plan, which they cancelled; "API key" and "Manage subscription" are buttons; use their translations
    branding.KEY[1]: N_("Choose API key to check your Voxling key."),  # tr: "API key" is a button; use its translation
    branding.ALLOWANCE[1]: N_("Choose API key to see the day it starts again."),  # tr: "API key" is a button; use its translation
    # A conversation with a Google or OpenAI key of one's own. The Mac has no choice of models.
    **dict.fromkeys(("Check the Gemini key in Settings > Your key.", "Check the OpenAI key in Settings > Your key."),
                    N_("Choose API key and paste the key again.")),  # tr: "API key" is a button; use its translation
    **dict.fromkeys(("Pick another live model in Settings > Your key.", "Pick another conversation model in Settings > Your key."),
                    service.PROBLEMS["voxling_not_offered"][1]),
}


def here(text: str) -> str:
    """``text`` with the shared hints in it as they are on a Mac."""
    whole = sentences.recall(text)
    if whole is not None and whole.sep is not None:
        return join(*(here(part) for part in whole.values.values()), sep=whole.sep)
    return _HERE.get(str(text), text)


def told(error: BaseException) -> str:
    """What went wrong with a call to Voxling's service, and what to do."""
    hint = getattr(error, "hint", "") or ""
    return here(join(error.args[0] if error.args else "", hint) if hint else str(error))


def vendor(provider: str, key: str) -> str:
    """The model client that answers for ``provider`` with ``key``. A key in the wrong place is refused here, before
    anything is sent: a Voxling key opens Voxling's service only, and Voxling is opened by no other key."""
    if service.is_voxling_key(key) != (provider == VOXLING):
        raise ProviderError(MISPLACED) if provider != VOXLING else ProviderError(told(service.error("voxling_key_unknown")))
    return "gemini" if provider == VOXLING else provider


def cost(provider: str) -> str:
    """What a request costs, in one sentence, before the user says yes to it."""
    return ALLOWANCE if provider == VOXLING else CHARGES


def plan_words(store) -> str:
    """The plan, how much of this month is used and when it starts again or the plan ends; or what is wrong. Already translated."""
    from ..ui.spending_window import first_days_text, percent_text, renewal_text

    shared = subscription.subscription()
    status, problem = shared.cached(store), shared.problem(store)
    if status is None:
        return tr(told(problem)) if problem is not None else ""
    lines = [status.plan]
    if service.address_ignored():
        lines.append(tr("The settings file names another address for Voxling's service. Voxling does not send your key there."))
    if not status.active:
        lines.append(tr("Your plan is not active, so Voxling can't work with this key. Manage subscription shows why."))
    lines.append(tr("{percent} of this month's allowance used", percent=percent_text(status.used_share)))
    # When the month starts again or a cancelled plan ends; how much can be used in the first days of a new plan.
    lines += [line for line in (renewal_text(status), first_days_text(status)) if line]
    side = "\u200f" if i18n.is_rtl() else ""  # a plan's name in Latin letters does not turn the line around
    return "\n".join(side + line for line in lines)


class VoxlingKey(QDialog):
    """Paste, check and keep the Voxling key, see the plan, ask for the link to manage it, or remove the key.

    ``saved``: the key was kept (True) or removed (False), None when nothing changed."""

    _checked = Signal(str, bool, str)  # the key, whether it is right, what to say
    _asked = Signal(str)
    _known = Signal()

    def __init__(self, parent, store) -> None:
        super().__init__(parent)
        self.store = store
        self.saved: bool | None = None
        self._open = True
        self.setWindowTitle(tr("Voxling key"))
        self.setMinimumWidth(396)
        form = QVBoxLayout(self)
        form.setSpacing(14)

        def text(words: str = "") -> QLabel:
            item = QLabel(words)
            item.setObjectName("note")
            item.setTextFormat(Qt.TextFormat.PlainText)
            item.setWordWrap(True)
            form.addWidget(item)
            return item

        def press(row, words, callback) -> QPushButton:
            item = QPushButton(words)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            row.addWidget(item)
            return item

        text(tr("One key for everything, from your Voxling email. Voxling checks it, keeps it in macOS Keychain and sends "
                "it to its own service only."))
        self.plan = text()
        self.field = QLineEdit()
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        self.field.setPlaceholderText(tr("Paste a new key"))
        self.field.setAccessibleName(tr("Voxling key"))
        form.addWidget(self.field)
        self.message = text()
        row = QHBoxLayout()
        form.addLayout(row)
        press(row, tr("Open voxling.app"), lambda: QDesktopServices.openUrl(QUrl(service.SITE_URL)))
        self.manage = press(row, tr("Manage subscription"), self._manage)
        row.addStretch()
        row = QHBoxLayout()
        form.addLayout(row)
        self.remove = press(row, tr("Remove key"), self._remove)
        row.addStretch()
        press(row, tr("Close"), self.reject)
        self.save = press(row, tr("Check and save"), self._check)
        self.save.setObjectName("primary")
        self.save.setDefault(True)
        self.save.setEnabled(False)
        self.field.textChanged.connect(lambda value: self.save.setEnabled(bool(value.strip())))
        self._checked.connect(self._answer)
        self._asked.connect(self.message.setText)
        self._known.connect(self._show_plan)
        self._show_plan()
        subscription.subscription().refresh(store, lambda _status: self._tell(self._known))

    def done(self, result: int) -> None:
        """An answer that comes after the window closed changes nothing: the key is not kept."""
        self._open = False
        self.field.clear()
        super().done(result)

    def _tell(self, signal, *values) -> None:
        try:
            signal.emit(*values)
        except RuntimeError:
            pass  # the window is gone

    def _show_plan(self) -> None:
        if not self._open:
            return
        self.plan.setText(plan_words(self.store))
        self.plan.setVisible(bool(self.plan.text()))
        status = subscription.subscription().cached(self.store)
        self.manage.setVisible(status is not None and status.can_manage)
        self.manage.setEnabled(True)

    def _check(self) -> None:
        key = self.field.text().strip()
        if not key:
            return
        self.save.setEnabled(False)
        self.field.setEnabled(False)
        self.message.setText(tr("Checking…"))

        def ask() -> None:
            try:
                right, said = True, service.check_key(key)
            except ProviderError as error:
                right, said = False, told(error)
            except Exception:
                log.warning("the Voxling key could not be checked", exc_info=True)
                right, said = False, join(*service.PROBLEMS["voxling_busy"][:2])
            self._tell(self._checked, key, right, said)

        threading.Thread(target=ask, name="voxling-key-check", daemon=True).start()

    def _answer(self, key: str, right: bool, said: str) -> None:
        if not self._open:
            return
        self.field.setEnabled(True)
        if right:
            try:
                self.store.set(VOXLING, key)
            except (OSError, ValueError):
                right, said = False, NOT_KEPT
        if right:
            self.saved = True
            self.field.clear()
        self.save.setEnabled(bool(self.field.text().strip()))
        self.message.setText(tr(said))
        self._show_plan()

    def _manage(self) -> None:
        key = subscription.voxling_key(self.store)
        if not key:
            return
        self.manage.setEnabled(False)
        self.message.setText(tr("Checking…"))

        def ask() -> None:
            try:
                said = service.email_manage_link(key)
            except ProviderError as error:
                said = told(error)
            except Exception:
                log.warning("the link to the subscription could not be asked for", exc_info=True)
                said = join(*service.PROBLEMS["voxling_busy"][:2])
            self._tell(self._asked, tr(said))
            self._tell(self._known)

        threading.Thread(target=ask, name="voxling-manage", daemon=True).start()

    def _remove(self) -> None:
        try:
            self.store.delete(VOXLING)
        except (OSError, ValueError):
            self.message.setText(tr(NOT_KEPT))
            return
        self.saved = False
        self.accept()
