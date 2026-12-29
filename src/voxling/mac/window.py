"""The Mac preview window. Consent is scoped to one request or conversation."""
from __future__ import annotations

import asyncio
from collections import deque
import logging
from pathlib import Path
import threading
import time

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QGuiApplication, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import __version__
from ..brain.providers import close_shared_clients, info, make_provider
from ..core import safe_file, service
from ..core import text as sentences
from ..core.config import Settings, save_settings
from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt, join
from ..core.types import ProviderError
from ..ui import i18n
from ..ui.first_run import GOOGLE_KEY_URL, key_problem, looks_like_key, may_be_switching_on
from ..ui.i18n import tr
from . import PREVIEW
from .actions import MacActionError, match_action
from .apps import match_app
from .browser import BrowserError
from .calls import Call, Calls
from .capture import MacCapture, request_screen_access, screen_allowed
from .control import request_accessibility
from .credentials import KeychainStore
from .features import MODES, Features
from .guide import GUIDANCE_PROVIDERS
from .jobs import match_local
from .labels import EXAMPLES, LANGUAGES, Words, own, shown
from .orb import OrbFace
from .plan import MISPLACED, NOT_KEPT, VOXLING, VoxlingKey, told
from .permissions import microphone_status, request_microphone
from .screen_mask import accessibility_ready
from .theme import Card, Choice, Conversation, Flow, Icon, Picker, Roomy, Switch, button, icon, label, look, window_style
from .work import Request

log = logging.getLogger("voxling.mac.window")

_ICON = Path(__file__).resolve().parents[1] / "ui" / "assets" / "voxling-app-256.png"
NEW_KEY_S = 120.0  # how long after saving a Google key a refusal may only mean "not switched on yet"

GOOGLE_KINDS = N_("Google makes two kinds of key, and both work here: one starts with AIza, the newer one with AQ.")
# The same sentence as the Windows setup (ui.onboarding, which a Mac does not have).
GOOGLE_MONEY = N_("A free key costs nothing. If you turn on billing for it, you pay Google for every conversation and job, "
                  "and Google no longer uses what Voxling sends to improve its products.")
OPENAI_MONEY = N_("OpenAI has no free key: you pay OpenAI for every conversation, question and image.")

# What happened to a damaged settings file or people list (core.safe_file).
FILE_NOTICES = {
    ("settings", "reset"): N_("Your settings file was damaged, so Voxling reset it."),
    ("settings", "restored"): N_("Your settings file was damaged. Voxling restored your settings from its copy."),
    ("settings", "locked"): N_("Another program is using your settings file, so Voxling started with new settings "
                               "for now."),
    ("people", "reset"): N_("The file with your people list was damaged and there was no copy to restore, so the list "
                            "is empty."),
    ("people", "restored"): N_("The file with your people list was damaged. Voxling restored it from its copy."),
}
FILE_HINTS = {
    "reset": N_("Check your spending limits in Settings."),
    "locked": N_("Nothing is lost. Quit Voxling and start it again."),
}

FAILED = N_("Could not complete the request")

# A status that means the user has to do something: (why, what helps). A status that came with a text of its own keeps
# that text. The names of what helps are in ``Window._fix``.
TROUBLE: dict[str, tuple[str, tuple[str, ...]]] = {
    N_("Allow Microphone in System Settings → Privacy & Security."): (
        own("Voxling needs the microphone to hear you. Switch it on for Voxling there, then try again."),
        ("microphone", "again")),
    N_("Allow Screen Recording and reopen Voxling."): (
        own("Voxling needs this to see the display or window you choose to share. macOS applies it only after you quit "
            "Voxling and open it again."), ("screen", "quit")),
    N_("Allow Screen Recording in Privacy & Security and reopen Voxling."): (
        own("Voxling needs this to see the display or window you choose to share. macOS applies it only after you quit "
            "Voxling and open it again."), ("screen", "quit")),
    N_("Allow Accessibility in System Settings, then try again."): ("", ("accessibility",)),
    N_("Allow Camera in Privacy & Security."): ("", ("camera",)),
    N_("Keychain is unavailable. Check access and try again."): (
        own("Keys are kept in macOS Keychain. If macOS asks whether Voxling may use it, choose Allow."), ("again",)),
    N_("Could not update Keychain. Check access and try again."): (
        own("Keys are kept in macOS Keychain. If macOS asks whether Voxling may use it, choose Allow."), ("key",)),
    N_("Remove private keys or numbers before sending."): (
        own("Nothing was sent. Your words seem to hold a key, a password or a card number. Take it out and send again."), ()),
    N_("Cannot identify the main display. Nothing was shared."): ("", ("again",)),
    N_("Daily estimate reached. See Settings."): (own("Nothing was sent. You can change the limit in Settings."), ("settings",)),
    N_("Monthly estimate reached. See Settings."): (own("Nothing was sent. You can change the limit in Settings."), ("settings",)),
    N_("Cannot verify your spending limit. Check storage access."): ("", ("again",)),
    N_("Voxling could not save your settings."): ("", ()),
    N_("Cannot load photo. Check access and size."): ("", ()),
    N_("No shareable windows"): (own("Open the window you want to show, then try again."), ()),
    N_("No visible match"): (own("Check the spelling, or bring the window with that text to the front."), ("again",)),
    N_("Cannot verify one clickable control."): ("", ()),
    N_("The target changed. Nothing clicked."): ("", ("again",)),
    N_("Open the target app first."): ("", ("again",)),
}
# A text with one of these is about something that did not go as asked; with any other status it is an answer.
ASIDE = {N_("Check your request"), N_("Check Safari request"), N_("No matching app command"), N_("Check addresses"),
         N_("Action stopped"), N_("Check Safari"), N_("Check the app"), N_("Settings")}
# What the voice says it is doing -> the state of the orb.
VOICE_STATES = {N_("Listening"): "listening", N_("Speaking"): "speaking"}
_PRIVACY = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
SYSTEM_PAGES = {
    "microphone": _PRIVACY + "Microphone", "screen": _PRIVACY + "ScreenCapture",
    "accessibility": _PRIVACY + "Accessibility", "camera": _PRIVACY + "Camera",
    "sound": "x-apple.systempreferences:com.apple.preference.sound",
}


def system_settings(page: str) -> None:
    QDesktopServices.openUrl(QUrl(SYSTEM_PAGES[page]))


def saved_keys(store) -> list[str] | None:
    """The services with a key in Keychain, Voxling's first; None when Keychain does not say. Reads no key."""
    try:
        return [code for code in (VOXLING, *GUIDANCE_PROVIDERS) if store.has(code)]
    except OSError:
        return None


def check_own_key(code: str, key: str, settings: Settings) -> tuple[bool, str]:
    """Ask the key's own service whether it is right: (yes or no, the service's sentence). Blocks."""
    async def ask():
        row = info(code)
        provider = make_provider(f"{code}:{row.default_model}", service.own_settings(settings), {row.key_name: key})
        try:
            return await asyncio.wait_for(provider.check(), 30)
        finally:
            await provider.aclose()
            await close_shared_clients()

    remember_secret(key)
    return asyncio.run(ask())


class Highlight(QWidget):
    """A brief click-through pointer. Never moves the real cursor."""

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(62, 62)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.hide)

    def mark(self, point):
        self.move(point[0] - 31, point[1] - 31)
        self.show()
        self.timer.start(5500)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            for color, width in (("#ffffff", 8), ("#fe5014", 5)):
                painter.setPen(QPen(QColor(color), width))
                painter.drawEllipse(8, 8, 46, 46)


class Permission(QFrame):
    """One thing macOS asks about: what it is for, and whether it is on."""

    def __init__(self, name: str, title: str, reason: str, press):
        super().__init__()
        self.setObjectName("trouble")
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 12, 14, 12)
        row.setSpacing(14)
        row.addWidget(Icon(name, "accent", 24))
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(shown(title), "heading"))
        words.addWidget(label(shown(reason)))
        row.addLayout(words, 1)
        self.tick = Icon("check", "ok", 18)
        self.on = label(tr("Allowed"), "ok")
        self.on.setWordWrap(False)
        self.press = button("", press)
        self.press.setAccessibleDescription(shown(title))
        for item in (self.tick, self.on, self.press):
            row.addWidget(item)

    def tell(self, allowed: bool, words: str) -> None:
        self.tick.setVisible(allowed)
        self.on.setVisible(allowed)
        self.press.setVisible(not allowed)
        self.press.setText(words)


class Setup(QWidget):
    """The first time: where the answers come from, the key, and what macOS has to allow. Every step can be left for later.

    Keys go to Keychain the way the key windows do it, and nothing is asked of macOS before the user presses Allow."""

    finished = Signal()
    kept = Signal(str)  # the service whose key was just saved
    _checked = Signal(int, bool, str, bool)
    _heard = Signal(bool)

    def __init__(self, window: Window):
        super().__init__()
        self.window_ = window
        self.step, self.code, self._said, self._draft = "start", "gemini", "", ""
        self._news = ""  # what the check of the key said, for the next step
        self._asking = 0
        self._asked: set[str] = set()
        self._rows: dict[str, Permission] = {}
        whole = QVBoxLayout(self)
        whole.setContentsMargins(24, 14, 24, 20)
        corner = QHBoxLayout()
        self.corner = corner
        corner.addStretch()
        whole.addLayout(corner)
        middle = QHBoxLayout()
        self._holder = QVBoxLayout()
        middle.addStretch(1)
        middle.addLayout(self._holder, 0)
        middle.addStretch(1)
        whole.addLayout(middle, 1)
        self._body: QWidget | None = None
        self._watch = QTimer(self, interval=1500)
        self._watch.timeout.connect(self._look)
        self._checked.connect(self._answer)
        self._heard.connect(lambda _allowed: self._look())

    # ---- the steps

    def go(self, step: str) -> None:
        self.step, self._said, self._draft = step, "", ""
        self._asking += 1
        self.build()

    def build(self) -> None:
        """The step in the window's language."""
        if self._body is not None:
            self._holder.removeWidget(self._body)
            self._body.hide()
            self._body.deleteLater()
        self._body = body = QWidget()
        body.setObjectName("clear")
        body.setFixedWidth(500)
        self._form = form = QVBoxLayout(body)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(12)
        form.addStretch(1)
        self._watch.stop()
        self._first: QWidget | None = None
        {"start": self._start, "permissions": self._permissions}.get(self.step, self._paste)()
        form.addStretch(2)
        self._holder.addWidget(body)
        body.show()
        (self._first or self).setFocus()

    def _titles(self, title: str, lead: str, middle: bool = False) -> None:
        for words, kind in ((title, "title"), (lead, "lead")):
            item = label(words, kind)
            if middle:
                item.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self._form.addWidget(item)
        self._form.addSpacing(8)

    def _start(self) -> None:
        self._form.addWidget(OrbFace(132, lit=True), 0, Qt.AlignmentFlag.AlignHCenter)
        self._titles(tr("Welcome to Voxling"),
                     shown(own("Voxling listens, answers and does small jobs on your Mac. First, choose how it gets its "
                               "answers.")), True)
        self._form.addWidget(Choice("mail", shown(own("I have a Voxling key")),
                                    shown(own("It is in the email you got when you subscribed. One key for everything.")),
                                    lambda: self.go("voxling")))
        self._form.addWidget(Choice("key", shown(own("I have my own AI key")),
                                    shown(own("From Google or OpenAI. Google also gives free ones.")),
                                    lambda: self.go("own")))
        self._form.addSpacing(4)
        later = button(tr("Not now"), self._later, kind="ghost")
        self._form.addWidget(later, 0, Qt.AlignmentFlag.AlignHCenter)
        note = label(shown(own("Without a key, commands such as “{example}” still work. You can add one later with the API "
                               "key button.", example=EXAMPLES[i18n.current()][0])))
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._form.addWidget(note)

    def _later(self) -> None:
        self._news = ""
        self.go("permissions")

    def _paste(self) -> None:
        ours = self.step == "voxling"
        if ours:
            self._titles(shown(own("Paste your Voxling key")),
                         shown(own("Copy the whole key from your Voxling email. Voxling checks it, then keeps it in macOS "
                                   "Keychain.")))
        else:
            self._titles(shown(own("Paste your AI key")),
                         shown(own("Choose who made your key. Voxling checks it, then keeps it in macOS Keychain.")))
            row = QHBoxLayout()
            row.setSpacing(10)
            for code, name in (("gemini", "Google Gemini"), ("openai", "OpenAI")):
                item = button(name, lambda _=False, code=code: self._made_by(code), kind="maker")
                item.setCheckable(True)
                item.setChecked(code == self.code)
                row.addWidget(item, 1)
            self._form.addLayout(row)
            for text in (GOOGLE_KINDS, GOOGLE_MONEY) if self.code == "gemini" else (OPENAI_MONEY,):
                self._form.addWidget(label(tr(text)))
        page = ((tr("Open voxling.app"), service.SITE_URL) if ours else
                (tr("Open Google AI Studio"), GOOGLE_KEY_URL) if self.code == "gemini" else None)
        if page is not None:
            self._form.addWidget(button(page[0], lambda: QDesktopServices.openUrl(QUrl(page[1]))), 0,
                                 Qt.AlignmentFlag.AlignLeading)
        self.field = QLineEdit(self._draft)
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        self.field.setPlaceholderText(tr("Paste your key here"))
        self.field.setAccessibleName(tr("Voxling key") if ours else
                                     tr("{service} API key", service=GUIDANCE_PROVIDERS[self.code]))
        self._form.addWidget(self.field)
        self.message = label(self._said, "problem")
        self.message.setVisible(bool(self._said))
        self._form.addWidget(self.message)
        self._form.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.back = button(tr("Back"), lambda: self.go("start"), kind="ghost")
        row.addWidget(self.back)
        row.addStretch()
        self.anyway = button(shown(own("Save without checking")), lambda: self._keep(self.field.text().strip()))
        self.anyway.hide()
        row.addWidget(self.anyway)
        self.check = button(tr("Check and save"), self._check, True)
        self.check.setEnabled(bool(self._draft))
        row.addWidget(self.check)
        self._form.addLayout(row)
        self.field.textChanged.connect(self._typed)
        self.field.returnPressed.connect(self._check)
        self._first = self.field

    def _made_by(self, code: str) -> None:
        self.code, self._said, self._draft = code, "", self.field.text()
        self._asking += 1
        self.build()

    def _typed(self, value: str) -> None:
        self._draft = value
        self.check.setEnabled(bool(value.strip()))
        self.anyway.hide()
        self._tell("")

    def _tell(self, words: str, kind: str = "problem") -> None:
        self._said = words
        self.message.setObjectName(kind)
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(words)
        self.message.setVisible(bool(words))

    # ---- the key

    def _check(self) -> None:
        key = self.field.text().strip()
        if not key or not self.check.isEnabled():
            return
        if service.is_voxling_key(key) != (self.step == "voxling"):
            # The other kind of key: nothing is sent to a service it is not for.
            other = next((code for code in ("gemini", "openai") if looks_like_key(key, code)), None)
            if self.step == "own" or other is not None:
                self.step, self.code = ("voxling", self.code) if self.step == "own" else ("own", other)
                self._draft = key
                self.build()
        elif self.step == "own":
            other = "openai" if self.code == "gemini" else "gemini"
            if looks_like_key(key, other) and not looks_like_key(key, self.code):
                self._made_by(other)
        self.check.setEnabled(False)
        self.field.setEnabled(False)
        self.anyway.hide()
        self._tell(tr("Checking…"), "note")
        self._asking += 1
        token, code, settings = self._asking, VOXLING if self.step == "voxling" else self.code, self.window_.saved

        def ask() -> None:
            sure = True  # whether the key itself was refused
            try:
                right, said = (True, service.check_key(key)) if code == VOXLING else check_own_key(code, key, settings)
            except ProviderError as error:
                right, said = False, told(error) if code == VOXLING else str(error)
            except Exception:
                log.warning("the key could not be checked", exc_info=True)
                right, said, sure = False, join(*service.PROBLEMS["voxling_busy"][:2]) if code == VOXLING else "", False
            try:
                self._checked.emit(token, right, said, sure)
            except RuntimeError:
                pass  # the window is gone

        threading.Thread(target=ask, name="mac-setup-key", daemon=True).start()

    def _answer(self, token: int, right: bool, said: str, sure: bool) -> None:
        if token != self._asking or self.window_._closing:
            return  # the user went on to something else: that key is not kept
        self.field.setEnabled(True)
        key = self.field.text().strip()
        self.check.setEnabled(bool(key))
        if right:
            self._keep(key, said)
            return
        if self.step == "voxling":
            self._tell(shown(said))
        else:
            self._tell(self._why(key, said) if sure else self._why(key, ""))
            self.anyway.show()
        self.field.setFocus()

    def _why(self, key: str, said: str) -> str:
        name, kind = GUIDANCE_PROVIDERS[self.code], key_problem(said) if said else "other"
        if may_be_switching_on(self.code, key, said):
            return tr("Google is still switching this key on. Wait a minute and try again.")
        what, then = {
            "key": (fmt("{service} did not accept this key.", service=name), N_("Copy it again and paste the whole key.")),
            "billing": (N_("This key has no free use left right now."),
                        own("Wait a minute and try again, or turn on billing for the key where you made it.")),
            "region": (fmt("{service} does not offer this in your country yet.", service=name),
                       own("Choose the other service, or go back and use a Voxling key.")),
            "network": (fmt("Voxling could not reach {service}.", service=name),
                        N_("Check your internet connection and try again.")),
        }.get(kind, (N_("The key could not be checked."), own("Try again in a moment, or save it without checking.")))
        return f"{shown(what)} {shown(then)}"

    def _keep(self, key: str, said: str = "") -> None:
        code = VOXLING if self.step == "voxling" else self.code
        if not key or service.is_voxling_key(key) != (code == VOXLING):
            self._tell(tr(MISPLACED))
            return
        try:
            self.window_.store.set(code, key)
        except (OSError, ValueError):
            self._tell(tr(NOT_KEPT))
            return
        self.field.clear()
        self.kept.emit(code)
        self._news = said if code == VOXLING and said else N_("Key saved in Keychain")
        self.go("permissions")

    # ---- what macOS has to allow

    def _permissions(self) -> None:
        if self._news:
            self._form.addWidget(label(shown(self._news), "ok"))
        self._titles(shown(own("Let Voxling hear and see")),
                     shown(own("macOS asks you about each of these. Allow the ones you want; the rest can wait until you "
                               "need them.")))
        self._rows = {}
        for name, sign, title, reason in (
            ("microphone", "mic", own("Microphone"), own("To hear you, only after you start a conversation.")),
            ("screen", "screen", own("Screen Recording"),
             own("To see your display or one window, only when you choose to share it.")),
            ("accessibility", "hand", own("Accessibility"),
             own("To cover password fields before a picture is taken, and to click a button after your Yes.")),
        ):
            self._rows[name] = row = Permission(sign, title, reason, lambda _=False, name=name: self._allow(name))
            self._form.addWidget(row)
        self.reopen = QWidget()
        self.reopen.setObjectName("clear")
        again = QHBoxLayout(self.reopen)
        again.setContentsMargins(4, 6, 0, 0)
        again.setSpacing(12)
        again.addWidget(Icon("alert", "warn", 20))
        again.addWidget(label(shown(own("macOS turns on Screen Recording only after you quit Voxling and open it again. "
                                        "What you set up here is kept."))), 1)
        again.addWidget(button(tr("Quit Voxling"), self._quit))
        self._form.addWidget(self.reopen)
        self._form.addSpacing(8)
        row = QHBoxLayout()
        row.addWidget(button(tr("Back"), lambda: self.go("start"), kind="ghost"))
        row.addStretch()
        self.finish = button(tr("Done"), self.finished.emit, True)
        row.addWidget(self.finish)
        self._form.addLayout(row)
        self._look()
        self._watch.start()
        self._first = self.finish

    def _look(self) -> None:
        """How things stand now. Asks macOS nothing the user would see."""
        if self.step != "permissions" or not self._rows:
            return
        heard = microphone_status()
        states = {"microphone": heard == "allowed", "screen": screen_allowed(), "accessibility": accessibility_ready()}
        refused = self._asked | ({"microphone"} if heard in ("denied", "restricted") else set())
        for name, row in self._rows.items():
            row.tell(states[name], shown(own("Open System Settings")) if name in refused else tr("Allow"))
        self.reopen.setVisible("screen" in self._asked and not states["screen"])

    def _allow(self, name: str) -> None:
        if name in self._asked or name == "microphone" and microphone_status() in ("denied", "restricted"):
            system_settings(name)
        elif name == "microphone":
            request_microphone(self._microphone_told)
        else:
            self._asked.add(name)
            (request_screen_access if name == "screen" else request_accessibility)()
        self._look()

    def _microphone_told(self, allowed: bool) -> None:
        try:
            self._heard.emit(allowed)
        except RuntimeError:
            pass  # the window is gone

    def _quit(self) -> None:
        self.finished.emit()
        QApplication.quit()

    def rest(self) -> None:
        """Nothing is watched while the page is not on the screen."""
        self._watch.stop()
        self._asking += 1


class Window(QWidget, Features):
    permission_result = Signal(int, bool)
    global_voice = Signal()
    global_stop = Signal()

    def __init__(self, settings: Settings | None = None):
        """``settings``: the saved ones, kept up to date from here. None (the checks) saves nothing."""
        super().__init__()
        self._saves = settings is not None
        self.saved = settings or Settings(ui_language="en")
        service.configure(self.saved)
        code = i18n.resolve(self.saved.ui_language)
        i18n.set_language(code if code in LANGUAGES else "en")
        self.words = Words()
        self.setObjectName("window")
        self.words.put(self.setWindowTitle, N_("Voxling for Mac"))
        self.setWindowIcon(QIcon(str(_ICON)))
        self.store = KeychainStore()
        self.job = None
        self._pending = 0
        self._closing = False
        self._generation = 0
        self._live = self._error = False
        self._said: deque[str] = deque(maxlen=6)  # the user's own last lines
        self._past: list[tuple[str, str]] = []  # typed questions and their answers, until the conversation is cleared
        self._past_with = ""  # ... and the service that has them
        self._question_sent = ""
        self._new_key = ("", 0.0)
        self._status_said = N_("Ready")
        self._heard = self._reply = ""
        self._working = self._hearing = False
        self._answers = ""
        self._troubled = False  # the last status is a problem
        self._keyless = False  # Keychain holds no key at all, as far as it was asked
        self._met = self._told_past = False
        self._again = None  # does the last thing asked once more
        self._talking: bool | None = None  # whether the window shows the conversation; None before it is laid out
        self.permission_result.connect(self._permission_ready)
        self.marker = Highlight()
        self._init_features()
        self.calls = Calls(self)
        Roomy(self.options)
        self._build()
        self.resize(690, 760)
        self.setMinimumHeight(620)
        self._restyle()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._restyle)
        self._welcome()
        self._busy(False)
        self._say(N_("Ready"))
        self.input.setFocus()

    # ------------------------------------------------------------------------------- how it looks

    def _build(self):
        put = self.words.put

        def named(widget, text):
            put(widget.setAccessibleName, text)
            return widget

        def press(text, callback, kind=""):
            item = button("", callback, kind=kind)
            put(item.setText, text)
            return item

        self.pages = QStackedWidget()
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.addWidget(self.pages)
        page = QWidget()
        page.setObjectName("clear")
        self.pages.addWidget(page)
        self.setup = Setup(self)
        self.setup.finished.connect(self._set_up)
        self.setup.kept.connect(self._key_kept)
        self.pages.addWidget(self.setup)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 14, 24, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(2)
        mark = QLabel()
        art = QPixmap(str(_ICON)).scaled(84, 84, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        art.setDevicePixelRatio(3)
        mark.setPixmap(art)
        header.addWidget(mark)
        header.addSpacing(8)
        name = QVBoxLayout()
        name.setSpacing(0)
        name.addWidget(label("Voxling", "brand"))
        version = label("", "sub")
        version.setWordWrap(False)
        put(version.setText, fmt("Mac preview {n}  ·  {version}", n=PREVIEW, version=__version__))
        name.addWidget(version)
        header.addLayout(name)
        header.addStretch(1)
        self.keys = press(N_("API key"), self._open_keys, "ghost")
        self.apps = press(N_("Apps"), self._apps, "ghost")
        self.documents = press(N_("Documents"), self._documents, "ghost")
        self.settings = press(N_("Settings"), self.options.exec, "ghost")
        for item in (self.documents, self.apps, self.keys, self.settings):
            header.addWidget(item)
        layout.addLayout(header)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Preferences), self, self.settings.click)

        # What the voice needs. It moves between the welcome and the line above the conversation.
        self.talk = press(N_("Start talking"), self._voice, "primary")
        self.stop_button = press(N_("Stop"), self.stop, "stop")
        self.stop_button.setEnabled(False)
        self.language = named(Picker(), N_("Language for questions and voice"))
        for code, title in LANGUAGES.items():
            self.language.addItem(i18n.native_name(code), title)
        self.language.setCurrentIndex(list(LANGUAGES).index(i18n.current()))
        put(self.language.setToolTip, N_("Language for questions and voice"))
        self.status = label("", "status")
        self.usage = label("")
        self.resting = label("", "status")  # beside a problem, whose own words are in the conversation
        put(self.resting.setText, N_("Ready"))

        layout.addWidget(self._build_hero(), 1)
        self.response = named(Conversation(), N_("Voxling response"))
        put(self.response.forget.setText, own("Clear conversation"))
        self.response.cleared.connect(self._forget)
        layout.addWidget(self.response, 1)

        self.card = Card()
        layout.addWidget(self.card)
        self.save_image = press(N_("Save PNG"), self._save_image)
        self.save_image.hide()
        layout.addWidget(self.save_image, 0, Qt.AlignmentFlag.AlignLeading)
        layout.addWidget(self._build_bar())
        layout.addWidget(self._build_composer(named, put))
        line = QHBoxLayout()
        line.setContentsMargins(8, 0, 8, 0)
        line.setSpacing(8)
        self.where = Icon("out", "muted", 16)
        line.addWidget(self.where, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.notice = label("")
        self.asks = label("")
        put(self.asks.setText, own("Voxling asks for your Yes before it does this."))
        words.addWidget(self.notice)
        words.addWidget(self.asks)
        line.addLayout(words, 1)
        layout.addLayout(line)

        self._controls = (self.ratio, self.talk, self.input, self.keys, self.language, self.share, self.submit,
                          self.mode, self.provider, self.apps, self.documents, self.settings, self.pictures, self.snapshot,
                          self.photo, self.camera, self.save_image, self.add_key, self.response.forget, *self.examples)
        self.input.textChanged.connect(self._update_label)
        self.share.toggled.connect(self._update_label)
        self.mode.currentIndexChanged.connect(self._switch)
        self.provider.currentIndexChanged.connect(self._clear_media)
        self.language.currentIndexChanged.connect(self._language)

    def _build_hero(self):
        """Before anything was said: the orb, what to do first, and three things to try."""
        self.hero = QWidget()
        self.hero.setObjectName("clear")
        form = QVBoxLayout(self.hero)
        form.setContentsMargins(20, 0, 20, 0)
        form.setSpacing(10)
        form.addStretch(3)
        self.big_face = OrbFace(148, lit=True)
        form.addWidget(self.big_face, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = label("", "title")
        self.lead = label("", "lead")
        for item in (self.title, self.lead):
            item.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        form.addWidget(self.title)
        form.addWidget(self.lead, 0, Qt.AlignmentFlag.AlignHCenter)
        form.addSpacing(8)
        self.start_row = QHBoxLayout()
        self.start_row.setSpacing(8)
        self.start_row.addStretch(1)
        self.add_key = button("", self._open_keys, True)
        self.add_key.setProperty("big", True)
        self.words.put(self.add_key.setText, own("Add a key"))
        self.words.put(self.add_key.setToolTip, N_("Add an API key for voice or text help. To show one app, choose One window "
                                                   "and review the snapshot first."))
        self.start_row.addWidget(self.add_key)
        self.start_row.addStretch(1)
        form.addLayout(self.start_row)
        self.hero_status = QVBoxLayout()
        form.addLayout(self.hero_status)
        form.addStretch(2)
        self.samples = Flow()
        self.examples = []
        for _ in range(3):
            sample = button("", self._use_example)
            self.words.put(sample.setToolTip, N_("Choose a local command below and review it before it runs."))
            self.examples.append(sample)
            self.samples.add(sample)
        form.addWidget(self.samples)
        form.addStretch(1)
        return self.hero

    def _build_bar(self):
        """While something is said or done: what Voxling is doing now, and the way to stop it."""
        self.bar = QWidget()
        self.bar.setObjectName("clear")
        self.bar_row = QHBoxLayout(self.bar)
        self.bar_row.setContentsMargins(0, 0, 0, 0)
        self.bar_row.setSpacing(8)
        self.face = OrbFace(60)
        self.bar_row.addWidget(self.face)
        self.bar_words = QVBoxLayout()
        self.bar_words.setSpacing(0)
        self.bar_words.addStretch()
        self.bar_words.addWidget(self.resting)
        self.bar_words.addWidget(self.usage)
        self.bar_words.addStretch()
        self.bar_row.addLayout(self.bar_words, 1)
        self.bar_row.addWidget(self.stop_button)
        return self.bar

    def _build_composer(self, named, put):
        self.composer = QFrame()
        self.composer.setObjectName("composer")
        form = QVBoxLayout(self.composer)
        form.setContentsMargins(14, 10, 10, 8)
        form.setSpacing(4)
        self.attached = QWidget()
        self.attached.setObjectName("clear")
        row = QHBoxLayout(self.attached)
        row.setContentsMargins(0, 2, 0, 4)
        row.setSpacing(10)
        self.thumbnail = QLabel()
        row.addWidget(self.thumbnail)
        said = label("", "note")
        put(said.setText, N_("Image attached"))
        row.addWidget(said, 1)
        remove = button("", lambda: self._photo(), kind="ghost")
        put(remove.setText, N_("Remove image"))
        row.addWidget(remove)
        self.attached.hide()
        form.addWidget(self.attached)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = named(QLineEdit(), N_("Question or command"))
        self.input.setMaxLength(4000)
        self.input.returnPressed.connect(self._submit)
        self.input.installEventFilter(self)
        row.addWidget(self.input, 1)
        self.submit = named(button("", self._submit, kind="send"), own("Send"))
        put(self.submit.setToolTip, own("Send"))
        row.addWidget(self.submit)
        form.addLayout(row)

        tools = QHBoxLayout()
        tools.setSpacing(2)
        self.mode = named(Picker(), N_("Task mode"))
        put(self.mode.set_caption, own("Task"))
        for name in MODES:
            self.mode.addItem(tr(name), name)
        self.provider = named(Picker(), N_("Provider for voice, text and images"))
        put(self.provider.set_caption, N_("Service"))
        for code, title in GUIDANCE_PROVIDERS.items():
            self.provider.addItem(title, code)
        self.ratio = named(Picker(), N_("Image aspect ratio"))
        self.ratio.addItems(["1:1", "3:2", "2:3", "16:9", "9:16"])
        self.share = Switch()
        put(self.share.setText, N_("Share main display"))
        self.pictures = button("", self._show_pictures, kind="ghost")
        put(self.pictures.setText, own("Picture"))
        self.snapshot, self.photo, self.camera = QAction(self), QAction(self), QAction(self)
        put(self.snapshot.setText, N_("One window"))
        put(self.camera.setText, N_("Camera"))
        for action, does in ((self.snapshot, self._window_snapshot), (self.photo, self._photo), (self.camera, self._camera)):
            action.triggered.connect(lambda _=False, does=does: does())
        for item in (self.mode, self.ratio, self.share, self.pictures):
            tools.addWidget(item)
        tools.addStretch(1)
        tools.addWidget(self.provider)
        form.addLayout(tools)
        return self.composer

    def _show_pictures(self):
        menu = QMenu(self)
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.addActions([self.snapshot, self.photo, self.camera])
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.pictures.mapToGlobal(self.pictures.rect().bottomLeft()))

    def _restyle(self, *_):
        """The colours of the desktop, and Tajawal in an Arabic window."""
        self.setStyleSheet(window_style(i18n.is_rtl()))
        ink = look()
        for item, name, tint, size in ((self.talk, "mic", ink.on_fill, 18), (self.stop_button, "stop", "#FFFFFF", 16),
                                       (self.submit, "send", ink.on_fill, 18), (self.pictures, "picture", ink.muted, 17)):
            pad = 0 if item is self.submit else 3
            item.setIcon(icon(name, tint, size, ink.muted, pad))
            item.setIconSize(QSize(size + 2 * pad, size))

    def _arrange(self):
        """The welcome until something is asked, then the conversation."""
        talking = self._working or not self.response.is_empty()
        if talking != self._talking:
            self._talking = talking
            self.talk.setProperty("big", not talking)
            self.talk.style().unpolish(self.talk)
            self.talk.style().polish(self.talk)
            self._place_language()
            if talking:
                self.bar_row.insertWidget(self.bar_row.indexOf(self.stop_button), self.talk)
                self.bar_words.insertWidget(1, self.status)
                self.status.setAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
            else:
                self.start_row.insertWidget(2, self.talk)
                self.hero_status.addWidget(self.status)
                self.status.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.hero.setVisible(not talking)
            self.bar.setVisible(talking)
            self.response.setVisible(talking)
        assistant = self.mode.currentData() == "Assistant"
        self.talk.setVisible(assistant and not self._working and (talking or not self._keyless))
        self.add_key.setVisible(assistant and self._keyless)
        self.stop_button.setVisible(self._working)
        self.language.setVisible(not self._working or not talking)
        told = talking and self._troubled and not self._working
        self.status.setVisible(not told and (talking or self._status_said != "Ready"))
        self.resting.setVisible(told)
        self.usage.setVisible(bool(self.usage.text()))
        self.response.forget.setVisible(not self._working and not self.response.is_empty())
        self.setMinimumWidth(max(600, self.pages.minimumSizeHint().width()))  # what the language's words need

    def _place_language(self):
        if self.pages.currentWidget() is self.setup:
            self.setup.corner.addWidget(self.language)
        elif self._talking:
            self.bar_row.insertWidget(self.bar_row.indexOf(self.stop_button), self.language)
        else:
            self.start_row.insertWidget(self.start_row.count() - 1, self.language)
        self.language.show()

    def eventFilter(self, item, event):
        if item is self.input and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.composer.setProperty("active", event.type() == QEvent.Type.FocusIn)
            self.composer.style().unpolish(self.composer)
            self.composer.style().polish(self.composer)
        return super().eventFilter(item, event)

    # ------------------------------------------------------------------------------- what it says

    def _say(self, status=None, text=None):
        """Show a status and a longer text, both written in English, in the interface language. What went wrong is shown
        with the reason and with buttons for what helps."""
        trouble = None
        if status is not None:
            self._status_said = str(status)
            trouble = self._trouble(status, text)
            # The words of a problem are in the conversation; the line above it only says how Voxling is.
            self.status.setText(shown(status))
            self._troubled = trouble is not None
        if trouble is not None:
            self.response.set_waiting("")
            self.response.say(trouble[0], heading=status, problem=True, actions=trouble[1])
        elif text is not None:
            self.response.set_waiting("")
            self.response.say(text)
        self._arrange()

    def _trouble(self, status, text):
        """(why, the buttons) when ``status`` is about something the user has to do, else None."""
        whole = sentences.recall(status)
        known = whole.template if whole is not None else str(status)
        if known == FAILED:
            why, fixes = text or "", self._fixes(str(text or ""))
        elif known == "Add a {service} key.":
            why, fixes = own("Voice and answers need a key. Commands such as “{example}” work without one.",
                             example=EXAMPLES[i18n.current()][0]), ("add",)
        elif known in TROUBLE:
            why, fixes = TROUBLE[known]
            why = text or why
        elif text is not None and known in ASIDE:
            why, fixes = text, ()
        else:
            return None
        return why, [self._fix(name) for name in fixes if name != "again" or self._again is not None]

    def _fixes(self, text):
        """What helps against an error of a service or of the Mac, from its English words."""
        low = text.lower()
        if "settings > sound" in low:
            return ("sound", "again")
        if "screen recording" in low:
            return ("screen", "quit")
        if "accessibility" in low:
            return ("accessibility", "again")
        if "microphone" in low and ("allow" in low or "privacy" in low):
            return ("microphone", "again")
        if "allowance" in low or "voxling plan" in low or "manage subscription" in low:
            return ("key",)
        if "switching this key on" not in low and key_problem(text) in ("key", "billing"):
            return ("key", "again")
        return ("again",)

    def _fix(self, name):
        """(the button's words, what it does)."""
        if name in SYSTEM_PAGES:
            return own("Open System Settings"), lambda: system_settings(name)
        again = self._again  # this one, also after something else was asked
        return {
            "again": (own("Try again"), lambda: self._once_more(again)),
            "key": (own("Check the key"), self._key_dialog),
            "add": (own("Add a key"), self._open_keys),
            "settings": (N_("Settings"), self.settings.click),
            "quit": (N_("Quit Voxling"), QApplication.quit),
        }[name]

    def _once_more(self, again):
        if self.job is not None and self._error:
            QTimer.singleShot(150, self, lambda: self._once_more(again))  # the failed request is still closing
        elif not self._working:
            again()

    def _ask_again(self, text, mode):
        if self.mode.currentData() == mode:
            self.input.setText(text)
            self._submit()

    def _refill(self, text):
        """The words of a question that went out with a picture. A picture is never sent again without being chosen."""
        self.input.setText(text)
        self.input.setFocus()
        self.response.set_waiting(shown(own("Your question is below again. Share the display or attach the picture once more, "
                                            "then send it.")))

    def _show_state(self, state):
        for face in (self.big_face, self.face):
            face.set_state(state)
        self.orb.set_voice_state(state)

    def _forget(self):
        self.response.reset()
        self.usage.clear()
        self.save_image.hide()
        self.generated = None
        self._again = None
        self._past.clear()
        self._said.clear()
        self._told_past = False
        self._met = True
        self._welcome()
        self._say(N_("Ready"))
        self.input.setFocus()

    def _use_example(self):
        self._sample(self.sender().text())

    def _sample(self, text):
        self.input.setText(text)
        self.input.setFocus()

    def _welcome(self):
        """The words of the start: what this task is for, or what to do first."""
        mode = self.mode.currentData()
        assistant = mode == "Assistant"
        samples = EXAMPLES[i18n.current()]
        self.title.setText(tr("What would you like to do?") if assistant else tr(mode))
        if not assistant:
            lead = MODES[mode][1]
        elif self._keyless:
            lead = own("Add a key to talk and ask questions. Commands such as “{example}” work without one.", example=samples[0])
        elif self._met:
            lead = N_("Ask a new question or try one of the commands below.")
        else:
            lead = own("Ask out loud, or type below, in your own words. Voxling opens apps and folders at once, and asks for "
                       "your Yes before anything else on your Mac.")
        self.lead.setFixedWidth(470)
        self.lead.setText(shown(lead))
        self.lead.setFixedHeight(self.lead.heightForWidth(self.lead.width()))
        self.big_face.set_side(148 if assistant else 104)
        for item, text in zip(self.examples, samples):
            item.setText(text)
        self.samples.setVisible(mode in ("Assistant", "Practice", "Local apps"))
        self.samples.arrange()

    def _language(self):
        code = list(LANGUAGES)[self.language.currentIndex()]
        i18n.set_language(code)
        self.setLayoutDirection(i18n.layout_direction())
        self._restyle()
        self.words.refresh()
        for idx, key in enumerate(MODES):
            self.mode.setItemText(idx, tr(key))
        self.mode.updateGeometry()
        self.status.setText(shown(self._status_said))
        self.response.retranslate()
        self._welcome()
        self._update_label()
        if self.pages.currentWidget() is self.setup:
            self.setup.build()
        self._save(ui_language=code)

    def _save(self, **changed):
        for name, value in changed.items():
            setattr(self.saved, name, value)
        if self._saves:
            try:
                save_settings(self.saved)
            except OSError:
                self._say(N_("Voxling could not save your settings."))

    def tell_saved_files(self):
        """Say what happened to a settings file that was damaged when Voxling started."""
        happened = safe_file.take_events()
        for event, message in FILE_NOTICES.items():
            if event in happened:
                hint = FILE_HINTS.get(event[1]) if event[0] == "settings" else None
                self._say(N_("Settings"), join(message, hint) if hint else message)
                return

    def request_capture(self):
        allowed = screen_allowed() or request_screen_access()
        self.options.say(N_("Screen Recording is ready.") if allowed else
                         N_("Allow Screen Recording and reopen Voxling."))

    # ------------------------------------------------------------------------------- the first time, and keys

    def use_saved_plan(self):
        """The service whose key is saved is chosen from the start, Voxling before the others. The keys themselves are not
        read for this. Someone new, without any key, is led through the setup first."""
        keys = saved_keys(self.store)
        if keys is None:
            return  # asked again, with a message, when something is sent
        if keys:
            self.provider.setCurrentIndex(self.provider.findData(keys[0]))
        self._know_keys(keys)
        if not keys and self._saves and not self.saved.onboarded:
            self.open_setup()

    def _know_keys(self, keys=None):
        keys = saved_keys(self.store) if keys is None else keys
        self._keyless = keys == []
        self._welcome()
        self._arrange()

    def _key_changed(self, saved):
        self._know_keys([self.provider.currentData()] if saved else None)

    def _external_voice(self):
        """From the floating orb or the keyboard. The first steps come before a conversation."""
        if self.pages.currentWidget() is self.setup:
            self.orb.restore_window()
        else:
            super()._external_voice()

    def open_setup(self):
        self.pages.setCurrentWidget(self.setup)
        self._place_language()
        self.setup.go("start")

    def _set_up(self):
        self.setup.rest()
        self.pages.setCurrentIndex(0)
        self._place_language()
        self._know_keys()
        self._save(onboarded=True)
        self.input.setFocus()

    def _key_kept(self, code):
        self._new_key = (code, time.monotonic())
        self.provider.setCurrentIndex(self.provider.findData(code))

    def _open_keys(self):
        """The key of the chosen service; without any key yet, the choice between a Voxling key and one's own."""
        if self._keyless:
            self.open_setup()
        else:
            self._key_dialog()

    def _voxling_key(self):
        dialog = VoxlingKey(self, self.store)
        Roomy(dialog)
        dialog.exec()
        saved = dialog.saved
        dialog.deleteLater()
        if saved is not None:
            self._key_changed(saved)
            self._say(N_("Key saved in Keychain") if saved else N_("Key removed"))

    def _key_dialog(self, code=None):
        code = code or self.provider.currentData()
        if code == VOXLING:
            self._voxling_key()
            return
        provider = GUIDANCE_PROVIDERS[code]
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("{service} key", service=provider))
        dialog.setMinimumWidth(440)
        Roomy(dialog)
        form = QVBoxLayout(dialog)
        form.setSpacing(14)
        form.addWidget(label(tr("Save your {service} API key in macOS Keychain. Local commands work without a key.",
                                service=provider)))
        for text in (GOOGLE_KINDS, GOOGLE_MONEY) if code == "gemini" else (OPENAI_MONEY,):
            form.addWidget(label(tr(text)))
        if code == "gemini":
            form.addWidget(button(tr("Open Google AI Studio"),
                                  lambda: QDesktopServices.openUrl(QUrl(GOOGLE_KEY_URL))))
        field = QLineEdit()
        field.setEchoMode(QLineEdit.Password)
        field.setPlaceholderText(tr("Paste a new key"))
        field.setAccessibleName(tr("{service} API key", service=provider))
        form.addWidget(field)
        shape = label("")
        form.addWidget(shape)
        buttons = QHBoxLayout()
        form.addLayout(buttons)

        def change(remove):
            try:
                if remove:
                    self.store.delete(code)
                else:
                    self.store.set(code, field.text().strip())
            except (OSError, ValueError):
                self._say(N_("Could not update Keychain. Check access and try again."))
            else:
                self._new_key = ("", 0.0) if remove else (code, time.monotonic())
                self._key_changed(not remove)
                self._say(N_("Key removed") if remove else N_("Key saved in Keychain"))
            field.clear()
            dialog.accept()

        def typed(value):
            ours = service.is_voxling_key(value)  # it would open nothing at this service, and must not go there
            save.setEnabled(bool(value.strip()) and not ours)
            if ours:
                shape.setText(tr(MISPLACED))
                return
            odd = bool(value.strip()) and not looks_like_key(value, code)
            shape.setText(tr("This does not look like a whole {service} key. You can still save it.", service=provider)
                          if odd else "")

        buttons.addWidget(button(tr("Remove key"), lambda: change(True)))
        buttons.addStretch()
        buttons.addWidget(button(tr("Cancel"), dialog.reject))
        save = button(tr("Save"), lambda: change(False), True)
        save.setEnabled(False)
        field.textChanged.connect(typed)
        buttons.addWidget(save)
        field.setFocus()
        dialog.exec()
        field.clear()
        dialog.deleteLater()

    # ------------------------------------------------------------------------------- questions, commands and voice

    def _submit(self):
        text = self.input.text().strip()
        if self.job or self._pending or self.calls.busy or not text:
            return
        mode = self.mode.currentData()
        self._again = lambda: self._ask_again(text, mode)
        self.response.set_waiting("")
        self.response.ask(scrub(text))  # a secret typed by mistake does not stay on the screen
        self._said.append(text)
        if mode in ("Find on screen", "Control"):
            self._find(text, mode == "Control")
        elif mode == "Safari to Word":
            self._export_pages(text)
        elif mode == "Create image":
            self._generate(text)
        elif mode == "Plan a job":
            self._plan(text)
        elif mode == "Local apps":
            action = match_action(text) or match_app(text)
            if action is None:
                self._say(N_("No matching app command"),
                          N_("Nothing was sent. Try “Open Calendar” or “New Excel workbook”."))
            else:
                self._review_request(action)
        else:
            practice = mode == "Practice"
            try:
                request = match_local(text, can_resume=self._browser_result is not None)
                if request is not None:
                    self._review_request(request, practice=practice)
                    return
            except BrowserError as exc:
                self._say(N_("Check Safari request"), str(exc))
                return
            except MacActionError as exc:
                self._say(N_("Check your request"), str(exc))
                return
            if practice:
                self._say(N_("Practice"), N_("No matching local command. Nothing was sent or run."))
            else:
                self._browser_result = None
                self._begin(text)

    def _voice(self):
        if self.job or self._pending or self.mode.currentData() != "Assistant" or self.attachment:
            return
        self._again = self._voice
        permission = microphone_status()
        if permission == "unknown":
            self._generation += 1
            self._pending = token = self._generation
            self._busy(True)
            self._say(N_("Waiting for microphone permission…"))
            request_microphone(lambda allowed: self.permission_result.emit(token, allowed))
            return
        self._permission_ready(0, permission == "allowed")

    def _permission_ready(self, token, allowed):
        if token != self._pending or self._closing:
            return
        self._pending = 0
        self._busy(False)
        if not allowed:
            self._say(N_("Allow Microphone in System Settings → Privacy & Security."))
            return
        self._begin(None)

    def _key(self, code):
        reason = self.options.limit_message()
        if reason:
            self._say(reason)
            return None
        try:
            key = self.store.get(code)
        except OSError:
            self._say(N_("Keychain is unavailable. Check access and try again."))
            return
        if not key:
            self._say(fmt("Add a {service} key.", service=GUIDANCE_PROVIDERS[code]))
        return key

    def _begin(self, question):
        code = self.provider.currentData()
        if question is not None:
            context = self.options.context.text() if self.options.include.isChecked() else ""
            if scrub(question) != question or scrub(context) != context:
                self._say(N_("Remove private keys or numbers before sending."))
                return
        key = self._key(code)
        if not key:
            return
        self._local = False
        self._service = GUIDANCE_PROVIDERS[code]
        display = None
        if self.share.isChecked():
            if not screen_allowed() and not request_screen_access():
                self._say(N_("Allow Screen Recording in Privacy & Security and reopen Voxling."))
                return
            if not self._passwords_can_be_covered():
                return
            try:
                display = next(d for d in MacCapture().displays() if d.primary)
            except Exception:
                self._say(N_("Cannot identify the main display. Nothing was shared."))
                return
        self.marker.hide()
        self._live = question is None
        self._cancel.clear()
        self._error = False
        self._heard = self._reply = self._answers = ""
        self._hearing = False
        if self._past_with != code:  # another service does not get what was said to this one
            self._past.clear()
            self._past_with = code
        self._question_sent = question or ""
        if self._live:
            self._said.clear()
        self.usage.clear()
        self.response.clear()
        waiting = (fmt("Connecting to {service}…", service=self._service) if self._live
                   else fmt("Waiting for {service}…", service=self._service))
        self.response.set_waiting(tr(waiting))
        if not self._live:
            if display or self.attachment:
                self._again = lambda: self._refill(question)
            if self.attachment:
                self.response.picture(self.thumbnail.pixmap().toImage(), mine=True)
            self.input.clear()
        self._busy(True)
        self._say(N_("Starting voice…") if self._live else fmt("Asking {service}…", service=self._service))
        if self._live:
            sent = (N_("Live microphone audio and repeated frames of the main display go to {p}.") if display
                    else N_("Live microphone audio goes to {p}."))
        elif display:
            sent = N_("Your question and one screenshot go to {p}.")
        elif self.attachment:
            sent = N_("Your question and your image go to {p}.")
        else:
            sent = N_("Your question goes to {p}.")
        self.notice.setText(tr(sent, p=self._service) + " " + tr("Press Stop or Esc in this window to end."))
        self.where.show_as("out")
        self.asks.hide()
        self._show_state("connecting" if self._live else "processing")
        context = self.options.context.text() if self.options.include.isChecked() and not self._live else ""
        self.job = Request(key, question, display, self.language.currentData(), provider=code,
                           dialect=self.options.dialect.currentData(), context=context,
                           attachment=self.attachment, past=() if self._live else tuple(self._past))
        self.attachment = None
        self.attached.hide()
        self.job.update.connect(self._event)
        self.job.answer.connect(self._answer)
        self.job.called.connect(self._called)
        self.job.dropped.connect(self.calls.cancel)
        self.job.finished.connect(self._finished)
        self.job.start()

    def _busy(self, value):
        self._working = value
        for control in self._controls:
            control.setEnabled(not value)
        self.stop_button.setEnabled(value)
        mode = self.mode.currentData()
        assistant = mode == "Assistant"
        self.ratio.setVisible(mode == "Create image")
        self.provider.setVisible(mode in ("Assistant", "Create image", "Plan a job"))
        self.share.setVisible(assistant)
        self.pictures.setVisible(assistant)
        for item in (self.settings, self.keys, self.apps, self.documents):
            item.setEnabled(not value and mode != "Practice")
        if value:
            if self._local and self.job is not None:
                self._show_state("acting")
            self.orb.set_actions_available(start=False, stop=True)
        else:
            self._show_state("idle")
            self._update_label()
        self._arrange()

    def _update_label(self, *_):
        """What a press on Send does with the words as they are now: whether they leave the Mac, and whether Voxling asks
        first. The button itself always says the same."""
        super()._update_label()
        self.submit.setText("")
        mode = self.mode.currentData()
        text = self.input.text().strip()
        local, summarizes = (self._local_kind(text) if mode == "Assistant" else
                             (mode not in ("Create image", "Plan a job"), False))
        self.where.show_as("lock" if local and not summarizes else "out")
        self.asks.setVisible(local and not summarizes and mode not in ("Practice", "Find on screen")
                             and not self._at_once(text, mode))
        self.attached.setVisible(self.attachment is not None)
        if not self._working:
            self.submit.setEnabled(bool(self.input.text().strip()))
            self.pictures.setEnabled(mode == "Assistant" and not self.share.isChecked())

    def _switch(self):
        self.marker.hide()
        self._clear_media()
        self.input.clear()
        self._past.clear()
        self._told_past = False
        self._browser_result = self.generated = self._again = None
        self.save_image.hide()
        self.usage.clear()
        self.response.reset()
        self._welcome()
        self._busy(False)
        self._say(N_("Ready"))

    def _preview(self, data):
        """A picture to send waits above the question; one that was made is part of the conversation."""
        art = QPixmap()
        if not art.loadFromData(data):
            return
        if self.attachment is None:
            room = max(200, self.response.viewport().width() - 40)
            self.response.picture(art.scaled(min(420, room), 420, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation).toImage())
            return
        self.thumbnail.setPixmap(art.scaled(120, 64, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        self.attached.show()

    def _confirm(self, title, text, details="", collapsed=""):
        """The one approval step, inside the window: No is the default, and Stop, Esc and closing are a No. The details
        are always all there; long ones scroll."""
        card = self.card
        card.ask(shown(text), shown(details))
        self._review_box = card
        self.response.set_waiting("")
        self._busy(True)
        self._show_state("waiting")
        self._say(N_("Waiting for your yes"))
        if self.isMinimized() or not self.isVisible():
            self.orb.restore_window()
        QApplication.alert(self)
        approved = card.exec() == QMessageBox.StandardButton.Yes
        self._review_box = None
        self._busy(False)
        if not approved or self._closing:
            self._say(N_("Cancelled"))
            return False
        return True

    def _event(self, kind, text):
        if not self.job or self.job.stopped:
            return
        if kind == "error":
            self._error = True
            self.calls.close()
            self._say(FAILED, self._explained(text))
        elif self._error:
            return
        elif kind in ("final_input", "final_unsure") and self._live:
            self._hearing = False
            if self.face.state == "hearing":
                self._show_state("processing")
                self._say(N_("Thinking"))
            if kind == "final_input" and text:
                self._said.append(text)
            self.calls.heard(text, kind == "final_input", self._answers)
            self._answers = ""
        elif kind == "answers":
            self._answers = text  # which question the next line can answer
        elif kind == "trouble":  # the service failed once; the conversation goes on
            self.response.set_waiting("")
            self.response.note(self._explained(text))
        elif kind == "unheard":
            self.response.take_back()  # it was Voxling's own voice
            self._hearing = False
        elif kind == "line":
            self.response.begin_line()
        elif kind == "usage":
            self.usage.setText(tr(text))
            self.usage.show()
        elif kind == "status":
            self._status_event(text)
        elif kind in ("heard", "reply"):
            self.orb.set_caption(text)
            self.response.set_waiting("")
            if kind == "heard":
                self._was_heard(text)
            else:
                self._reply = text
                self.response.speak(text)

    def _status_event(self, text):
        bare = text.rstrip(".…")
        state = VOICE_STATES.get(bare)
        if state is not None:
            self.response.set_waiting("")
            if state == "listening" and self.calls.asking:
                state, bare = "waiting", N_("Waiting for your yes")
            self._show_state(state)
            self._say(bare)
            return
        for word in ("Connecting", "Reconnecting"):
            if bare.startswith(word):
                self._show_state(word.lower())
        self._say(text)

    def _was_heard(self, text):
        if self._hearing and (not self._reply or text.startswith(self._heard[:12])):
            self.response.correct(text)
        else:
            self.response.ask(text)
            self._reply = ""
        self._hearing = True
        self._heard = text
        if self.face.state == "listening":
            self._show_state("hearing")
            self._say(N_("Hearing you"))

    # ------------------------------------------------------------------------------- what the assistant asks for

    def _called(self, call_id, name, args):
        """A tool call of the running conversation or request (``calls``)."""
        job = self.job
        if job is None or job.stopped or self.sender() not in (None, job):
            return
        self.calls.take(Call(call_id, name, args, lambda result: job.answer_call(call_id, name, result),
                             job.tell if self._live else None, "\n".join(self._said)))

    def _waits(self, value):
        if self.job is not None and not self._local:
            self.job.wait_for_user(value, self.calls.number)

    def _show_question(self, text, details, then, talks):
        """Ask inside the conversation. The window goes on, and so does the voice."""
        self.response.set_waiting("")
        self.card.ask(shown(text), shown(details), talks=talks)
        self._waits(True)
        self._show_state("waiting")
        self._say(N_("Waiting for your yes"))
        if self.isMinimized() or not self.isVisible():
            self.orb.restore_window()
        QApplication.alert(self)
        self.card.open(then)

    def _hide_question(self):
        self.card.take_back()
        self._waits(False)
        if self.job is not None:
            self._show_state("listening" if self._live else "processing")

    def _show_working(self):
        self._waits(True)
        self._show_state("acting")
        self._say(N_("Waiting for the app…"))

    def _show_result(self, status, text, note):
        """How a request of the assistant ended. ``note``: in the conversation too, beside what the assistant says of it."""
        self._waits(self.calls.asking)
        if note and text:
            self.response.note(text)
        self._show_state("idle" if self.job is None else "waiting" if self.calls.asking else
                         "listening" if self._live else "processing")
        self._say(status)

    def _calls_rest(self):
        """Nothing runs any more. The window may have waited for that."""
        if self.job is None and not self.calls.busy:
            self._busy(False)
            if self._closing:
                self.close()

    def _explained(self, text):
        """The error, or what it means when a Google key was saved a moment ago."""
        code, saved = self._new_key
        if code == "gemini" and time.monotonic() - saved < NEW_KEY_S:
            try:
                if may_be_switching_on(code, self.store.get(code) or "", text):
                    return N_("Google is still switching this key on. Wait a minute and try again.")
            except OSError:
                pass
        return text

    def _answer(self, answer):
        if not self.job or self.job.stopped:
            return
        self.response.set_waiting("")
        self.response.clear()
        self.response.setMarkdown(answer.text)
        self._past += [("user", self._question_sent), ("assistant", answer.text)]
        del self._past[:-40]
        if not self._told_past:
            self._told_past = True
            self.response.set_waiting(shown(own("Voxling remembers this conversation until you clear it.")))
        if answer.point is not None and self.share.isChecked():
            self.marker.mark(answer.point)
        self._say(fmt("Answer from {service}", service=self._service))

    def _finished(self):
        job, self.job = self.job, None
        if job.stopped:
            self._say(N_("Stopped waiting. Check the destination app.") if self._local else N_("Stopped"))
        partial = self._local and job.partial
        job.deleteLater()
        if not self._local:
            self.calls.close()
        if self._local:
            self._local = False
            follow = self._next
            self._next = self._result = None
            self._busy(False)
            if self._closing:
                self.close()
            elif follow and (partial or not job.stopped) and not self._error:
                callback, result = follow
                callback(result)
            return
        self._clear_media()
        if job.stopped:
            self.response.set_waiting("")
        self.share.setChecked(False)
        self._busy(self.calls.busy)
        if not self.calls.busy:
            self._update_label()
        self.input.setFocus()
        if self._closing:
            self.close()

    def stop(self):
        self._cancel.set()
        if self._review_box is not None:
            self._review_box.reject()
        self.calls.close()
        self.marker.hide()
        if self._pending:
            self._pending = 0
            self._busy(False)
            self.share.setChecked(False)
            self._say(N_("Cancelled"))
        if self.job:
            self.stop_button.setEnabled(False)
            self._say(N_("Waiting for the current operation to end…") if self._local else N_("Stopping…"))
            self.job.stop()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.stop()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self._closing = True
        self.stop()
        if self.job or self.calls.busy:
            event.ignore()
        else:
            self._cleanup()
            event.accept()

    def shutdown(self):
        self._closing = True
        self.stop()
        if self.job:
            # Qt can quit directly via Cmd+Q without delivering closeEvent.
            # Never destroy a QThread while its backend is releasing devices.
            self.job.wait()
        self.calls.wait()
        self._cleanup()
