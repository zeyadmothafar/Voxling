"""The Mac preview window. Consent is scoped to one request or conversation."""
from __future__ import annotations

from pathlib import Path
import time

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from .. import __version__
from ..brain.live.answers import NO, YES, answer_kind
from ..core import safe_file, service
from ..core.config import Settings, save_settings
from ..core.redact import scrub
from ..core.text import N_, fmt, join
from ..ui import i18n
from ..ui.first_run import GOOGLE_KEY_URL, looks_like_key, may_be_switching_on
from ..ui.i18n import tr
from . import PREVIEW
from .actions import MacActionError, match_action
from .browser import BrowserError
from .capture import MacCapture, request_screen_access, screen_allowed
from .credentials import KeychainStore
from .features import MODES, Features
from .guide import GUIDANCE_PROVIDERS
from .jobs import match_local
from .labels import EXAMPLES, LANGUAGES, Words
from .plan import MISPLACED, VOXLING, VoxlingKey
from .permissions import microphone_status, request_microphone
from .theme import system_palette, window_style
from .work import Request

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


def label(text: str = "", kind: str = "note") -> QLabel:
    item = QLabel(text)
    item.setObjectName(kind)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    return item


def button(text, callback, primary=False):
    item = QPushButton(text)
    if primary:
        item.setObjectName("primary")
    item.clicked.connect(callback)
    return item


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
        self.setStyleSheet(window_style())
        self.resize(655, 680)
        self.setMinimumWidth(570)
        self.store = KeychainStore()
        self.job = None
        self._pending = 0
        self._closing = False
        self._generation = 0
        self._live = False
        self._proposal = self._offered = self._review = None
        self._new_key = ("", 0.0)
        self._status_said = ""
        self.permission_result.connect(self._permission_ready)
        self.marker = Highlight()
        self._init_features()
        put = self.words.put

        def named(widget, text):
            put(widget.setAccessibleName, text)
            return widget

        def press(text, callback, primary=False):
            item = button("", callback, primary)
            put(item.setText, text)
            return item

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)
        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(QPixmap(str(_ICON)).scaled(46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        header.addWidget(icon)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        brand.addWidget(label("Voxling", "brand"))
        version = label("", "sub")
        put(version.setText, fmt("Mac preview {n}  ·  {version}", n=PREVIEW, version=__version__))
        brand.addWidget(version)
        header.addLayout(brand, 1)
        self.keys = press(N_("API key"), lambda: self._key_dialog())
        self.apps = press(N_("Apps"), self._apps)
        self.documents = press(N_("Documents"), self._documents)
        self.settings = press(N_("Settings"), self.options.exec)
        for widget in (self.documents, self.apps, self.keys, self.settings):
            header.addWidget(widget)
        layout.addLayout(header)

        status = QHBoxLayout()
        self.status = label("", "status")
        self.usage = label("")
        self.mode = named(QComboBox(), N_("Task mode"))
        for name in MODES:
            self.mode.addItem(tr(name), name)
        self.provider = named(QComboBox(), N_("Provider for voice, text and images"))
        for code, title in GUIDANCE_PROVIDERS.items():
            self.provider.addItem(title, code)
        self.ratio = named(QComboBox(), N_("Image aspect ratio"))
        self.ratio.addItems(["1:1", "3:2", "2:3", "16:9", "9:16"])
        status.addWidget(self.mode)
        status.addWidget(self.ratio)
        status.addWidget(self.provider)
        status.addWidget(self.status, 1)
        status.addWidget(self.usage)
        layout.addLayout(status)

        self.response = named(QTextEdit(readOnly=True), N_("Voxling response"))
        self.response.setMinimumHeight(120)
        layout.addWidget(self.response, 1)
        samples = QHBoxLayout()
        self.examples = []
        for _ in range(3):
            sample = button("", self._use_example)
            self.examples.append(sample)
            samples.addWidget(sample)
        samples.addStretch()
        self.save_image = press(N_("Save PNG"), self._save_image)
        self.save_image.hide()
        samples.addWidget(self.save_image)
        layout.addLayout(samples)
        self.voice_action = button("", self._review_voice)
        self.voice_action.hide()
        layout.addWidget(self.voice_action)
        self.input = named(QLineEdit(), N_("Question or command"))
        self.input.setMaxLength(4000)
        self.input.returnPressed.connect(self._submit)
        prompt = QHBoxLayout()
        prompt.addWidget(self.input, 1)
        self.submit = button("", self._submit, True)
        self.input.textChanged.connect(self._update_label)
        prompt.addWidget(self.submit)
        layout.addLayout(prompt)

        voice = QHBoxLayout()
        self.talk = press(N_("Start voice"), self._voice)
        voice.addWidget(self.talk)
        self.language = named(QComboBox(), N_("Language for questions and voice"))
        for code, name in LANGUAGES.items():
            self.language.addItem(i18n.native_name(code), name)
        self.language.setCurrentIndex(list(LANGUAGES).index(i18n.current()))
        voice.addWidget(self.language)
        voice.addStretch()
        self.stop_button = press(N_("Stop"), self.stop)
        self.stop_button.setEnabled(False)
        voice.addWidget(self.stop_button)
        layout.addLayout(voice)
        media = QHBoxLayout()
        self.share = QCheckBox()
        put(self.share.setText, N_("Share main display"))
        self.photo = button("", self._photo)
        self.snapshot = press(N_("One window"), self._window_snapshot)
        self.camera = press(N_("Camera"), self._camera)
        media.addWidget(self.share, 1)
        media.addWidget(self.snapshot)
        media.addWidget(self.photo)
        media.addWidget(self.camera)
        layout.addLayout(media)
        self.notice = label("")
        layout.addWidget(self.notice)
        self.share.toggled.connect(self._update_label)
        self._controls = (self.ratio, self.talk, self.input, self.keys, self.language, self.share, self.submit,
                          self.mode, self.provider, self.apps, self.documents, self.settings, self.snapshot, self.photo,
                          self.camera, self.save_image, *self.examples)
        self.mode.currentIndexChanged.connect(self._switch)
        self.provider.currentIndexChanged.connect(self._clear_media)
        self.language.currentIndexChanged.connect(self._language)
        self._say(N_("Ready"))
        self._welcome()
        self._show_examples()
        self._busy(False)
        self.input.setFocus()

    def _say(self, status=None, text=None):
        """Show a status and a longer text, both written in English, in the interface language."""
        if status is not None:
            self._status_said = status
            self.status.setText(tr(status))
        if text is not None:
            self.response.setPlainText(tr(text))

    def _use_example(self):
        self._sample(self.sender().text())

    def _sample(self, text):
        self.input.setText(text)
        self.input.setFocus()

    def _show_examples(self):
        for item, text in zip(self.examples, EXAMPLES[i18n.current()]):
            item.setText(text)

    def _welcome(self):
        direction = "rtl" if i18n.is_rtl() else "ltr"
        muted = system_palette().text_muted
        self.response.setHtml(
            f"<p dir='{direction}' style='font-size:20px;font-weight:600'>{tr('What would you like to do?')}</p>"
            + "".join(f"<p dir='{direction}' style='color:{muted}'>{line}</p>" for line in (
                tr("Choose a local command below and review it before it runs."),
                tr("Add an API key for voice or text help. To show one app, choose One window and review the "
                   "snapshot first."))))
        self._welcome_text = self.response.toPlainText()

    def _language(self):
        code = list(LANGUAGES)[self.language.currentIndex()]
        welcome = self.response.toPlainText() == self._welcome_text
        i18n.set_language(code)
        self.setLayoutDirection(i18n.layout_direction())
        self.words.refresh()
        for idx, key in enumerate(MODES):
            self.mode.setItemText(idx, tr(key))
        self._show_examples()
        self.status.setText(tr(self._status_said))
        if welcome:
            self._welcome()
        self._update_label()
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

    def use_saved_plan(self):
        """Voxling is the service from the start when its key is saved. The key itself is not read for this."""
        try:
            if self.store.has(VOXLING):
                self.provider.setCurrentIndex(self.provider.findData(VOXLING))
        except OSError:
            pass  # asked again, with a message, when something is sent

    def _voxling_key(self):
        dialog = VoxlingKey(self, self.store)
        dialog.exec()
        saved = dialog.saved
        dialog.deleteLater()
        if saved is not None:
            self._say(N_("Key saved in Keychain") if saved else N_("Key removed"))

    def _key_dialog(self, code=None):
        code = code or self.provider.currentData()
        if code == VOXLING:
            self._voxling_key()
            return
        provider = GUIDANCE_PROVIDERS[code]
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("{service} key", service=provider))
        dialog.setMinimumWidth(396)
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
        dialog.exec()
        field.clear()
        dialog.deleteLater()

    def _submit(self):
        text = self.input.text().strip()
        if self.job or self._pending or not text:
            return
        mode = self.mode.currentData()
        if mode in ("Find on screen", "Control"):
            self._find(text, mode == "Control")
        elif mode == "Safari to Word":
            self._export_pages(text)
        elif mode == "Create image":
            self._generate(text)
        elif mode == "Plan a job":
            self._plan(text)
        elif mode == "Local apps":
            action = match_action(text)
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

    def _review_voice(self):
        # Stop audio and screen sharing before opening another app. A user
        # click only requests review. Execution requires a separate yes.
        if self.job and self._live and self._proposal and not self.job.stopped:
            self._review = self._proposal
            self.voice_action.hide()
            self.stop_button.setEnabled(False)
            self._say(N_("Ending voice before review…"))
            self.job.stop()

    def _voice(self):
        if self.job or self._pending or self.mode.currentData() != "Assistant" or self.attachment:
            return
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
            self._key_dialog(code)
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
        self._proposal = self._offered = self._review = None
        self._error = False
        self._heard = self._reply = ""
        self.usage.clear()
        self.response.clear()
        waiting = (fmt("Connecting to {service}…", service=self._service) if self._live
                   else fmt("Waiting for {service}…", service=self._service))
        self.response.setPlaceholderText(tr(waiting))
        if not self._live:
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
        self.orb.set_voice_state("connecting" if self._live else "processing")
        context = self.options.context.text() if self.options.include.isChecked() and not self._live else ""
        self.job = Request(key, question, display, self.language.currentData(), provider=code,
                           dialect=self.options.dialect.currentData(), context=context,
                           attachment=self.attachment)
        self.attachment = None
        self.job.update.connect(self._event)
        self.job.answer.connect(self._answer)
        self.job.finished.connect(self._finished)
        self.job.start()

    def _busy(self, value):
        for control in self._controls:
            control.setEnabled(not value)
        self.stop_button.setEnabled(value)
        mode = self.mode.currentData()
        assistant = mode == "Assistant"
        paid = mode in ("Assistant", "Create image", "Plan a job")
        self.ratio.setVisible(mode == "Create image")
        self.provider.setVisible(paid)
        for control in (self.share, self.snapshot, self.camera, self.photo, self.talk, self.apps, self.documents):
            control.setVisible(assistant)
        self.settings.setEnabled(not value and mode != "Practice")
        self.keys.setVisible(paid)
        for sample in self.examples:
            sample.setVisible(assistant or mode in ("Practice", "Local apps"))
        if value:
            self.orb.set_actions_available(start=False, stop=True)
        else:
            self.orb.set_voice_state("idle")
            self._update_label()

    def _event(self, kind, text):
        if not self.job or self.job.stopped:
            return
        if kind == "error":
            self._error = True
            self._drop_proposal()
            self._say(N_("Could not complete the request"), self._explained(text))
        elif self._error:
            return
        elif kind == "final_input" and self._live:
            self._final_words(text)
        elif kind == "usage":
            self.usage.setText(tr(text))
        elif kind == "status":
            self._say(text)
            self.orb.set_voice_state(text.rstrip(".").lower())
        elif kind in ("heard", "reply"):
            self.orb.set_caption(text)
            if kind == "heard":
                self._offered = self._proposal or self._offered
                self._drop_proposal()
                self._heard = text
                self._reply = ""
            else:
                self._reply = text
            self.response.setPlainText("\n\n".join(t for t in (self._heard, self._reply) if t))
            self.response.verticalScrollBar().setValue(self.response.verticalScrollBar().maximum())

    def _drop_proposal(self):
        self._proposal = None
        self.voice_action.hide()

    def _final_words(self, text):
        """A whole line of the user's, as the provider heard it. A request in it is offered for review; a plain yes
        in the very next line is the same as a click on that offer. Neither runs anything."""
        offered, self._offered = self._proposal or self._offered, None
        self._drop_proposal()
        kind = answer_kind(text, str(offered.title)) if offered is not None else None
        if kind == YES:
            self._proposal = offered
            self._review_voice()
            return
        if kind == NO:
            return
        try:
            self._proposal = match_local(text, can_resume=self._browser_result is not None)
        except (BrowserError, MacActionError) as exc:
            self._say(str(exc))
            return
        if self._proposal is not None:
            self.voice_action.setText(tr("End voice and review “{title}”", title=tr(self._proposal.title)))
            self.voice_action.show()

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
        self.response.setPlainText(answer.text)
        if answer.point is not None and self.share.isChecked():
            self.marker.mark(answer.point)
        self._say(fmt("Answer from {service}", service=self._service))

    def _finished(self):
        job, self.job = self.job, None
        if job.stopped:
            self._say(N_("Stopped waiting. Check the destination app.") if self._local else N_("Stopped"))
        partial = self._local and job.partial
        job.deleteLater()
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
        self.response.setPlaceholderText(tr("Ask a new question or try one of the commands below."))
        self.share.setChecked(False)
        self._busy(False)
        self._update_label()
        self.input.setFocus()
        self.voice_action.hide()
        review = self._review
        self._proposal = self._offered = self._review = None
        if self._closing:
            self.close()
        elif review is not None and not self._error:
            self._review_request(review)

    def stop(self):
        self._cancel.set()
        if self._review_box is not None:
            self._review_box.reject()
        self._review = self._offered = None
        self._drop_proposal()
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
        if self.job:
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
        self._cleanup()
