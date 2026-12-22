"""The Mac preview window. Consent is scoped to one request or conversation."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from .actions import MacActionError, match_action, perform_action
from .capture import MacCapture, request_screen_access, screen_allowed
from .credentials import KeychainStore
from .permissions import microphone_status, request_microphone
from .work import Request
from .features import Features, MODES
from .labels import LANGUAGES, translated
from .guide import GUIDANCE_PROVIDERS
from .theme import system_palette, window_style
from ..core.redact import scrub
from .browser import BrowserError, match_browser_request
from .. import __version__

_ICON = Path(__file__).resolve().parents[1] / "ui" / "assets" / "voxling-app-256.png"


def label(text: str, kind: str = "note") -> QLabel:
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

    def __init__(self):
        super().__init__()
        self.setObjectName("window")
        self.setWindowTitle("Voxling for Mac")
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
        self._proposal = self._review = None
        self.permission_result.connect(self._permission_ready)
        self.marker = Highlight()
        self._init_features()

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
        brand.addWidget(label(f"Mac preview  ·  {__version__}", "sub"))
        header.addLayout(brand, 1)
        self.keys = button("API key", lambda: self._key_dialog())
        self.apps = button("Apps", self._apps)
        self.settings = button("Settings", self.options.exec)
        for widget in (self.apps, self.keys, self.settings):
            header.addWidget(widget)
        layout.addLayout(header)

        status = QHBoxLayout()
        self.status = label("Ready", "status")
        self.usage = label("")
        self.mode = QComboBox()
        self.mode.setAccessibleName("Task mode")
        for name in MODES:
            self.mode.addItem(name, name)
        self.provider = QComboBox()
        self.provider.setAccessibleName("Provider for voice, text and images")
        for code, title in GUIDANCE_PROVIDERS.items():
            self.provider.addItem(title, code)
        self.ratio = QComboBox()
        self.ratio.setAccessibleName("Image aspect ratio")
        self.ratio.addItems(["1:1", "3:2", "2:3", "16:9", "9:16"])
        status.addWidget(self.mode)
        status.addWidget(self.ratio)
        status.addWidget(self.provider)
        status.addWidget(self.status, 1)
        status.addWidget(self.usage)
        layout.addLayout(status)

        self.response = QTextEdit(readOnly=True)
        self.response.setAccessibleName("Voxling response")
        self.response.setMinimumHeight(120)
        self._welcome("English")
        layout.addWidget(self.response, 1)
        samples = QHBoxLayout()
        self.examples = []
        for title in ("Open Notes", "Open Downloads", "افتح الحاسبة"):
            sample = button(title, self._use_example)
            self.examples.append(sample)
            samples.addWidget(sample)
        samples.addStretch()
        self.save_image = button("Save PNG", self._save_image)
        self.save_image.hide()
        samples.addWidget(self.save_image)
        layout.addLayout(samples)
        self.voice_action = button("", self._review_voice)
        self.voice_action.hide()
        layout.addWidget(self.voice_action)
        self.input = QLineEdit()
        self.input.setMaxLength(4000)
        self.input.setPlaceholderText("Type a question or local command")
        self.input.setAccessibleName("Question or command")
        self.input.returnPressed.connect(self._submit)
        prompt = QHBoxLayout()
        prompt.addWidget(self.input, 1)
        self.submit = button("Ask", self._submit, True)
        self.input.textChanged.connect(self._update_label)
        prompt.addWidget(self.submit)
        layout.addLayout(prompt)

        voice = QHBoxLayout()
        self.talk = button("Start voice", self._voice)
        voice.addWidget(self.talk)
        self.language = QComboBox()
        self.language.setAccessibleName("Language for questions and voice")
        self.language.addItems(LANGUAGES)
        voice.addWidget(self.language)
        voice.addStretch()
        self.stop_button = button("Stop", self.stop)
        self.stop_button.setEnabled(False)
        voice.addWidget(self.stop_button)
        layout.addLayout(voice)
        media = QHBoxLayout()
        self.share = QCheckBox("Share main display")
        self.photo = button("Attach photo", self._photo)
        self.snapshot = button("One window", self._window_snapshot)
        self.camera = button("Camera", self._camera)
        media.addWidget(self.share, 1)
        media.addWidget(self.snapshot)
        media.addWidget(self.photo)
        media.addWidget(self.camera)
        layout.addLayout(media)
        self.notice = label("")
        layout.addWidget(self.notice)
        self.share.toggled.connect(self._update_label)
        self._controls = (self.ratio, self.talk, self.input, self.keys, self.language, self.share, self.submit,
                          self.mode, self.provider, self.apps, self.settings, self.snapshot, self.photo, self.camera,
                          self.save_image, *self.examples)
        self.mode.currentIndexChanged.connect(self._switch)
        self.provider.currentIndexChanged.connect(self._clear_media)
        self.language.currentTextChanged.connect(self._language)
        self._busy(False)
        self.input.setFocus()

    def _use_example(self):
        self._sample(self.sender().text())

    def _sample(self, text):
        self.input.setText(text)
        self.input.setFocus()

    def _welcome(self, name):
        title = translated("What would you like to do?", name)
        local = translated("Choose a local command below and review it before it runs.", name)
        cloud = translated("Add an API key for voice or text help. To show one app, choose One window "
                           "and review the snapshot first.", name)
        direction = "rtl" if name == "Arabic" else "ltr"
        muted = system_palette().text_muted
        self.response.setHtml(
            f"<p dir='{direction}' style='font-size:20px;font-weight:600'>{title}</p>"
            f"<p dir='{direction}' style='color:{muted}'>{local}</p>"
            f"<p dir='{direction}' style='color:{muted}'>{cloud}</p>"
        )
        self._welcome_text = self.response.toPlainText()

    def _language(self, name):
        if self.response.toPlainText() == self._welcome_text:
            self._welcome(name)
        self.setLayoutDirection(Qt.RightToLeft if name == "Arabic" else Qt.LeftToRight)
        for widget, key in (
            (self.keys, "API key"), (self.apps, "Apps"), (self.settings, "Settings"),
            (self.talk, "Start voice"), (self.stop_button, "Stop"), (self.share, "Share main display"),
            (self.snapshot, "One window"), (self.camera, "Camera"), (self.save_image, "Save PNG"),
        ):
            widget.setText(translated(key, name))
        for idx, key in enumerate(MODES):
            self.mode.setItemText(idx, translated(key, name))
        for item, key in zip(self.examples, ("Open Notes", "Open Downloads", "افتح الحاسبة")):
            item.setText(translated(key, name))
        if self.status.text() in [translated("Ready", lang) for lang in LANGUAGES]:
            self.status.setText(translated("Ready", name))
        self._update_label()

    def request_capture(self):
        allowed = screen_allowed() or request_screen_access()
        self.options.message.setText("Screen Recording is ready." if allowed else
                                     "Allow Screen Recording and reopen Voxling.")

    def _key_dialog(self, code=None):
        code = code or self.provider.currentData()
        provider = GUIDANCE_PROVIDERS[code]
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{provider} key")
        dialog.setMinimumWidth(396)
        form = QVBoxLayout(dialog)
        form.setSpacing(14)
        form.addWidget(label(f"Save your {provider} API key in macOS Keychain. "
                             "Local commands work without a key."))
        field = QLineEdit()
        field.setEchoMode(QLineEdit.Password)
        field.setPlaceholderText("Paste a new key")
        field.setAccessibleName(f"{provider} API key")
        form.addWidget(field)
        buttons = QHBoxLayout()
        form.addLayout(buttons)

        def change(remove):
            try:
                if remove:
                    self.store.delete(code)
                else:
                    self.store.set(code, field.text().strip())
            except (OSError, ValueError):
                self.status.setText("Could not update Keychain. Check access and try again.")
            else:
                self.status.setText("Key removed" if remove else "Key saved in Keychain")
            field.clear()
            dialog.accept()

        buttons.addWidget(button("Remove key", lambda: change(True)))
        buttons.addStretch()
        buttons.addWidget(button("Cancel", dialog.reject))
        save = button("Save", lambda: change(False), True)
        save.setEnabled(False)
        field.textChanged.connect(lambda value: save.setEnabled(bool(value.strip())))
        buttons.addWidget(save)
        dialog.exec()
        field.clear()
        dialog.deleteLater()

    def _submit(self):
        text = self.input.text().strip()
        if self.job or self._pending or not text:
            return
        mode = self.mode.currentData()
        action = match_action(text)
        if mode in ("Assistant", "Practice") and action is None:
            try:
                browser = match_browser_request(text)
                if browser and (not browser.is_resume or self._browser_result is not None
                                or text.casefold().rstrip(".!?") != "continue"):
                    self._review_browser(browser, practice=mode == "Practice")
                    return
            except BrowserError as exc:
                self.status.setText("Check Safari request")
                self.response.setPlainText(str(exc))
                return
        if mode == "Practice":
            self.status.setText("Practice")
            self.response.setPlainText(f"Would run after approval — {action.title}." if action else
                                       "No matching local app command. Nothing was sent or run.")
            return
        if mode in ("Find on screen", "Control"):
            self._find(text, mode == "Control")
            return
        if mode == "Safari to Word":
            self._export_pages(text)
            return
        if mode == "Create image":
            self._generate(text)
            return
        self._browser_result = None
        if mode == "Local apps" and action is None:
            self.status.setText("No matching app command")
            self.response.setPlainText("Nothing was sent. Try “Open Calendar” or “New Excel workbook”.")
            return
        if action is None:
            self._begin(text)
            return
        self._clear_media()
        self.marker.hide()
        self.usage.clear()
        self._approve(action)

    def _review_voice(self):
        # Stop audio and screen sharing before opening another app. A user
        # click only requests review. Execution requires a separate yes.
        if self.job and self._live and self._proposal and not self.job.stopped:
            self._review = self._proposal
            self.voice_action.hide()
            self.stop_button.setEnabled(False)
            self.status.setText("Ending voice before review…")
            self.job.stop()

    def _approve(self, action):
        if QMessageBox.question(self, "Local action", action.title + " on this Mac?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            self.status.setText("Cancelled")
            return
        if action.uses_automation:
            self._local_task(lambda: perform_action(action), self._created, "Waiting for the app…")
            return
        try:
            self.response.setPlainText(perform_action(action))
            self.status.setText("Local action")
            self.input.clear()
        except MacActionError as exc:
            self.status.setText(str(exc))

    def _created(self, text):
        self.response.setPlainText(text)
        self.input.clear()
        self.status.setText("Local action")

    def _voice(self):
        if self.job or self._pending or self.mode.currentData() != "Assistant" or self.attachment:
            return
        permission = microphone_status()
        if permission == "unknown":
            self._generation += 1
            self._pending = token = self._generation
            self._busy(True)
            self.status.setText("Waiting for microphone permission…")
            request_microphone(lambda allowed: self.permission_result.emit(token, allowed))
            return
        self._permission_ready(0, permission == "allowed")

    def _permission_ready(self, token, allowed):
        if token != self._pending or self._closing:
            return
        self._pending = 0
        self._busy(False)
        if not allowed:
            self.status.setText("Allow Microphone in System Settings → Privacy & Security.")
            return
        self._begin(None)

    def _key(self, code):
        reason = self.options.limit_message()
        if reason:
            self.status.setText(reason)
            return None
        try:
            key = self.store.get(code)
        except OSError:
            self.status.setText("Keychain is unavailable. Check access and try again.")
            return
        if not key:
            self.status.setText(f"Add a {GUIDANCE_PROVIDERS[code]} key.")
            self._key_dialog(code)
        return key

    def _begin(self, question):
        code = self.provider.currentData()
        if question is not None:
            context = self.options.context.text() if self.options.include.isChecked() else ""
            if scrub(question) != question or scrub(context) != context:
                self.status.setText("Remove private keys or numbers before sending.")
                return
        key = self._key(code)
        if not key:
            return
        self._local = False
        self._service = GUIDANCE_PROVIDERS[code]
        display = None
        if self.share.isChecked():
            if not screen_allowed() and not request_screen_access():
                self.status.setText("Allow Screen Recording in Privacy & Security and reopen Voxling.")
                return
            try:
                display = next(d for d in MacCapture().displays() if d.primary)
            except Exception:
                self.status.setText("Cannot identify the main display. Nothing was shared.")
                return
        self.marker.hide()
        self._live = question is None
        self._proposal = self._review = None
        self._error = False
        self._heard = self._reply = ""
        self.usage.clear()
        self.response.clear()
        self.response.setPlaceholderText(f"Connecting to {self._service}…" if self._live else f"Waiting for {self._service}…")
        if not self._live:
            self.input.clear()
        self._busy(True)
        self.status.setText("Starting voice…" if self._live else f"Asking {self._service}…")
        self.notice.setText(
            ("Live microphone audio" if self._live else "Your question")
            + ((" and repeated frames of the main display" if self._live else " and one screenshot")
               if display else "")
            + (" and your image" if self.attachment else "")
            + f" go to {self._service}. Press Stop or Esc in this window to end."
        )
        self.orb.set_voice_state("connecting" if self._live else "processing")
        context = self.options.context.text() if self.options.include.isChecked() and not self._live else ""
        self.job = Request(key, question, display, self.language.currentText(), provider=code,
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
        assistant = self.mode.currentData() == "Assistant"
        creating = self.mode.currentData() == "Create image"
        self.ratio.setVisible(creating)
        self.provider.setVisible(assistant or creating)
        for control in (self.share, self.snapshot, self.camera, self.photo, self.talk, self.language, self.apps):
            control.setVisible(assistant)
        self.settings.setEnabled(not value and self.mode.currentData() != "Practice")
        self.keys.setVisible(assistant or creating)
        for sample in self.examples:
            sample.setVisible(assistant or self.mode.currentData() in ("Practice", "Local apps"))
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
            self.voice_action.hide()
            self._proposal = None
            self.status.setText("Could not complete the request")
            self.response.setPlainText(text)
        elif self._error:
            return
        elif kind == "final_input" and self._live:
            self._proposal = match_action(text)
            if self._proposal:
                self.voice_action.setText(f"End voice and review “{self._proposal.title}”")
                self.voice_action.show()
            else:
                self.voice_action.hide()
        elif kind == "usage":
            self.usage.setText(text)
        elif kind == "status":
            self.status.setText(text)
            self.orb.set_voice_state(text.rstrip(".").lower())
        elif kind in ("heard", "reply"):
            self.orb.set_caption(text)
            if kind == "heard":
                self._proposal = None
                self.voice_action.hide()
                self._heard = text
                self._reply = ""
            else:
                self._reply = text
            self.response.setPlainText("\n\n".join(t for t in (self._heard, self._reply) if t))
            self.response.verticalScrollBar().setValue(self.response.verticalScrollBar().maximum())

    def _answer(self, answer):
        if not self.job or self.job.stopped:
            return
        self.response.setPlainText(answer.text)
        if answer.point is not None and self.share.isChecked():
            self.marker.mark(answer.point)
        self.status.setText(f"Answer from {self._service}")

    def _finished(self):
        job, self.job = self.job, None
        if job.stopped:
            self.status.setText("Stopped" if not self._local else "Stopped waiting. Check the destination app.")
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
        self.response.setPlaceholderText("Ask a new question or try “Open Notes”.")
        self.share.setChecked(False)
        self._busy(False)
        self._update_label()
        self.input.setFocus()
        self.voice_action.hide()
        review = self._review
        self._proposal = self._review = None
        if self._closing:
            self.close()
        elif review is not None and not self._error:
            self._approve(review)

    def stop(self):
        self._cancel.set()
        if self._review_box is not None:
            self._review_box.reject()
        self._review = self._proposal = None
        self.voice_action.hide()
        self.marker.hide()
        if self._pending:
            self._pending = 0
            self._busy(False)
            self.share.setChecked(False)
            self.status.setText("Cancelled")
        if self.job:
            self.stop_button.setEnabled(False)
            self.status.setText("Stopping…" if not self._local else "Waiting for the current operation to end…")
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
