"""Local and media operations for the Mac window."""
from __future__ import annotations

from pathlib import Path
import threading
import unicodedata

from PySide6.QtCore import QCameraPermission, QIODevice, QSaveFile, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from .actions import MacActionError, match_action
from .attachments import choose_image, take_photo
from .browser import BrowserError, browser_request_targets, match_browser_request, open_browser_tabs
from .capture import MacCapture, request_screen_access, screen_allowed
from .control import ControlError, NativeControl
from .find import FindError, find_on_screen
from .generate import ImageGenerationError, generate_image
from .options import Options
from .pages import export_pages, page_urls
from .labels import translated
from .orb import VoiceOrbController
from .shortcuts import GlobalShortcuts
from .tasks import LocalTask

NAVIGATION = {
    "back": "back", "forward": "forward", "next field": "tab_next",
    "previous field": "tab_previous", "page down": "page_down", "page up": "page_up",
    "escape": "escape", "home": "home", "end": "end",
}

MODES = {
    "Assistant": ("Type a question or local command", "Ask a question or choose a local command below."),
    "Practice": ("Type an app command", "Try “new Word document”. Nothing runs in Practice."),
    "Find on screen": ("Text to locate", "Type a label to locate it on your main display. "
                       "For text recognition, allow Screen Recording in Settings."),
    "Control": ("Button label or navigation command",
                "Type an exact button label to review a click in the previous app. "
                "Move Voxling away from the target. For navigation, type " + ", ".join(NAVIGATION) + "."),
    "Local apps": ("Type an app command", "Open a Mac app or create a document. Only recognized "
                   "app commands run here. Unmatched text stays on your Mac."),
    "Safari to Word": ("Paste open HTTPS addresses separated by spaces",
                       "Open the pages in one Safari window. Paste up to 10 exact HTTPS addresses without "
                       "query strings or fragments. Choose an empty folder and review the request. "
                       "Each matching page becomes a separate Word file with its title, address and "
                       "up to 48,000 characters of page text. Existing files are skipped."),
    "Create image": ("Describe an image", "Choose an aspect ratio and describe your image. Preview it before saving a PNG."),
}


class Features:
    def _init_features(self):
        self._cancel = threading.Event()
        self.global_stop.connect(self.stop)
        self.global_voice.connect(self._external_voice)
        self.shortcuts = GlobalShortcuts(self.global_voice.emit, self._emergency, self._cancel.set)
        self.orb = VoiceOrbController(self)
        self.orb.start_requested.connect(self._external_voice)
        self.orb.stop_requested.connect(self.stop)
        self.native = NativeControl()
        self.options = Options(self)
        self.connections = self.attachment = self.generated = None
        self._local = self._closed = False
        self._next = self._result = self._review_box = None
        self._browser_result = None
        self._service = "Gemini"

    def _cleanup(self):
        if self._closed:
            return
        self._closed = True
        self.shortcuts.stop()
        self.orb.shutdown()
        if self.connections is not None:
            self.connections.shutdown()

    def _emergency(self):
        self._cancel.set()
        self.global_stop.emit()

    def _external_voice(self):
        if QApplication.activeModalWidget() is None and self.talk.isEnabled() and not self._closing:
            self._voice()

    def _switch(self):
        self.marker.hide()
        self._clear_media()
        self.input.clear()
        self._browser_result = None
        self.generated = None
        self.save_image.hide()
        self._busy(False)
        self.status.setText(translated("Ready", self.language.currentText()))
        if self.mode.currentData() == "Assistant":
            self._welcome(self.language.currentText())
        else:
            self.response.setPlainText(MODES[self.mode.currentData()][1])

    def _clear_media(self):
        if self.attachment is not None:
            self.response.clear()
        self.attachment = None
        self.photo.setText("Attach photo")
        self.share.setChecked(False)
        self.options.clear_once()
        self._update_label()

    def _update_label(self, *_):
        mode = self.mode.currentData()
        language = self.language.currentText()
        local = match_action(self.input.text().strip()) is not None
        if not local and mode == "Assistant":
            try:
                request = match_browser_request(self.input.text().strip())
                local = request is not None and (
                    not request.is_resume or self._browser_result is not None
                    or self.input.text().strip().casefold().rstrip(".!?") != "continue")
            except BrowserError:
                local = True
        self.photo.setText(translated("Remove image" if self.attachment else "Attach photo", language))
        assistant = mode == "Assistant"
        if assistant:
            title = "Review" if local else translated("Ask", language) + " " + self.provider.currentText()
            note = "Typed questions go to {p}. Voice uses {p}. API charges may apply."
            if local:
                note = "This typed command stays on your Mac. No photo or screen is sent."
            elif self.share.isChecked():
                note = "One screenshot goes to {p} with text. Voice shares repeated frames with {p}."
            elif self.attachment:
                note = "One image will go to {p} with your typed question."
            note = translated(note, language)
            if not local and self.options.include.isChecked():
                note += translated(" Your preferences will be included once with text.", language)
        else:
            title, note = {
                "Local apps": ("Review", "App commands only. No AI requests or screen sharing."),
                "Practice": ("Preview", "Offline rehearsal. No actions, provider requests or history."),
                "Find on screen": ("Find", "Local Accessibility and text recognition. No clicks."),
                "Control": ("Review", "Requires Accessibility. Only verified controls can be clicked."),
                "Safari to Word": ("Review", "Reads matching Safari tabs locally. No AI request."),
                "Create image": ("Review", "{p} generates one image. API charges may apply."),
            }[mode]
        self.submit.setText(translated(title, language))
        self.notice.setText(translated(note, language).format(p=self.provider.currentText()))
        self.input.setPlaceholderText(translated(MODES[mode][0], language))
        if not self.job and not self._pending:
            self.share.setEnabled(assistant and self.attachment is None)
            self.snapshot.setEnabled(assistant and self.attachment is None)
            self.camera.setEnabled(assistant and self.attachment is None)
            self.talk.setEnabled(assistant and self.attachment is None)
            self.orb.set_actions_available(start=self.talk.isEnabled(), stop=False)

    def _apps(self):
        if self.connections is None:
            from .connections import Connections
            self.connections = Connections(self, self.store)
        self.connections.exec()

    def _window_snapshot(self):
        if not screen_allowed() and not request_screen_access():
            self.status.setText("Allow Screen Recording and reopen Voxling.")
            return
        self.share.setChecked(False)
        capture = MacCapture()

        def select(refs):
            if not refs:
                self.status.setText("No shareable windows")
                return
            labels = [f"{ref.app} — {ref.title[:85]} ({ref.number})" for ref in refs]
            choice, ok = QInputDialog.getItem(self, "One window", "Preview a snapshot locally", labels, 0, False)
            if ok and choice in labels:
                ref = refs[labels.index(choice)]
                self._local_task(lambda: capture.grab_window(ref),
                                 lambda frame: self._attach(lambda _: frame), "Capturing one window…")
            else:
                self.status.setText("Cancelled")

        self._local_task(capture.windows, select, "Looking for windows…")

    def _photo(self):
        if self.attachment:
            self._clear_media()
            self.response.clear()
            self.status.setText("Image removed")
        else:
            self._attach(choose_image)

    def _camera(self):
        app = QApplication.instance()
        permission = QCameraPermission()
        if app.checkPermission(permission) == Qt.PermissionStatus.Undetermined:
            self._generation += 1
            token = self._pending = self._generation
            self._busy(True)
            self.status.setText("Waiting for camera permission.")
            app.requestPermission(permission, lambda *_: self._camera_ready(token))
            return
        self._camera_ready(0)

    def _camera_ready(self, token):
        if self._closing or token != self._pending:
            return
        self._pending = 0
        self._busy(False)
        if QApplication.instance().checkPermission(QCameraPermission()) == Qt.PermissionStatus.Granted:
            self._attach(take_photo)
        else:
            self.status.setText("Allow Camera in Privacy & Security.")

    def _attach(self, choose):
        try:
            frame = choose(self)
        except Exception:
            self.status.setText("Cannot load photo. Check access and size.")
            return
        if frame is not None:
            self.share.setChecked(False)
            self.attachment = frame
            self.photo.setText("Remove image")
            self._preview(frame.jpeg)
            self.status.setText("Image attached")
            self._update_label()

    def _preview(self, data):
        preview = QPixmap()
        if not preview.loadFromData(data):
            return
        self.response.clear()
        image = preview.scaled(380, max(120, self.response.height() - 45),
                               Qt.KeepAspectRatio, Qt.SmoothTransformation).toImage()
        self.response.textCursor().insertImage(image)

    def _local_task(self, operation, then, status, *, partial=False):
        self._live = self._error = False
        self._local = True
        self._next = None
        self._result = then
        self._review = self._proposal = None
        self.job = LocalTask(operation, partial=partial)
        self.job.result.connect(self._local_result)
        self.job.update.connect(self._event)
        self.job.finished.connect(self._finished)
        self._busy(True)
        self.status.setText(status)
        self.job.start()

    def _local_result(self, result):
        if self.job and (self.job.partial or not self.job.stopped):
            self._next = (self._result, result)

    def _review_browser(self, request, *, practice):
        previous = self._browser_result if request.is_resume else None
        targets = browser_request_targets(request, previous)
        details = "\n".join(f"{i}. {url or 'Blank tab'}" for i, url in enumerate(targets, 1))
        if practice:
            self.status.setText("Practice")
            self.response.setPlainText(f"{request.title}\n\n{details}\n\nNothing opened.")
            return
        self._clear_media()
        self.marker.hide()
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Review Safari tabs")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(request.title + "?")
        if len(details) <= 350:
            dialog.setInformativeText(details)
        else:
            dialog.setInformativeText("Expand details to inspect the full list of destinations.")
            dialog.setDetailedText(details)
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        dialog.setDefaultButton(QMessageBox.No)
        self._review_box = dialog
        approved = dialog.exec() == QMessageBox.Yes
        self._review_box = None
        dialog.deleteLater()
        if not approved or self._closing:
            self.status.setText("Cancelled")
            return
        self._browser_result = None
        self.input.clear()

        def execute():
            try:
                return open_browser_tabs(request, previous)
            except BrowserError as exc:
                raise MacActionError(str(exc)) from None

        def finished(result):
            self._browser_result = result
            self.status.setText("Verified" if result.verified else "Check Safari")
            self.response.setPlainText(result.summary)

        self._local_task(execute, finished, "Opening Safari tabs…")

    def _export_pages(self, text):
        try:
            urls = page_urls(text)
        except MacActionError as exc:
            self.status.setText("Check addresses")
            self.response.setPlainText(str(exc))
            return
        self._cancel.clear()
        folder = QFileDialog.getExistingDirectory(self, "Choose a folder for new Word documents")
        if not folder or self._closing or self._cancel.is_set():
            self.status.setText("Cancelled")
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Safari to Word")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(f"Read text from {len(urls)} matching pages in the front Safari window "
                       f"and save a Word file for each in {folder}?")
        details = "\n".join(f"{i}. {url}" for i, url in enumerate(urls, 1))
        if len(details) > 350:
            dialog.setInformativeText("Expand details to review the exact addresses.")
            dialog.setDetailedText(details)
        else:
            dialog.setInformativeText(details)
        dialog.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        dialog.setDefaultButton(QMessageBox.No)
        self._review_box = dialog
        approved = dialog.exec() == QMessageBox.Yes
        self._review_box = None
        dialog.deleteLater()
        if not approved or self._closing or self._cancel.is_set():
            self.status.setText("Cancelled")
            return

        def finished(report):
            self.status.setText("Export results")
            self.response.setPlainText(report)

        self._local_task(lambda: export_pages(urls, Path(folder), self._cancel.is_set), finished,
                         "Reading Safari pages.", partial=True)

    def _generate(self, prompt):
        name, code, ratio = self.provider.currentText(), self.provider.currentData(), self.ratio.currentText()
        if QMessageBox.question(self, "Generate one image",
                                f"Send this prompt to {name} for one {ratio} image? API charges may apply.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        key = self._key(code)
        if key:
            def generate():
                try:
                    return generate_image(key, prompt, provider=code, ratio=ratio)
                except ImageGenerationError as exc:
                    raise MacActionError(str(exc)) from None
            self._local_task(generate, self._generated, "Creating image…")

    def _generated(self, data):
        self.generated = data
        self.save_image.show()
        self._preview(data)
        self.status.setText("Image ready")

    def _save_image(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save image", "Voxling.png", "PNG (*.png)")
        if path and self.generated:
            dest = QSaveFile(path)
            if (path.lower().endswith(".png") and dest.open(QIODevice.WriteOnly)
                    and dest.write(self.generated) == len(self.generated) and dest.commit()):
                self.status.setText("Saved")
            else:
                self.status.setText("Choose a writable .png file.")

    def _search(self, query, pid, exact):
        try:
            return find_on_screen(query, pid=pid, exact=exact)
        except FindError as exc:
            raise MacActionError(str(exc)) from None

    def _find(self, text, control):
        self.marker.hide()
        target = self.native.previous_app() if control else None
        if control and target is None:
            self.status.setText("Open the target app first.")
            return
        if control and text.casefold() in NAVIGATION:
            self._review_input(target, text.casefold(), None)
            return
        pid = target.pid if target else None
        self._local_task(lambda: self._search(text, pid, control),
                         lambda found: self._found(target, found), "Searching locally…")

    def _found(self, target, found):
        if found is None:
            self.status.setText("No visible match")
            return
        self.marker.mark(found.point)
        self.response.setPlainText(found.label)
        self.status.setText("Found on screen")
        if target:
            if found.source != "accessibility" or not found.actionable or found.pid != target.pid:
                self.status.setText("Cannot verify one clickable control.")
                return
            self._review_input(target, found.label, found)

    def _review_input(self, target, label_text, found):
        if any(unicodedata.category(c).startswith("C") for c in target.name + label_text):
            self.status.setText("The label is unsafe to display.")
            return
        box = QMessageBox(self)
        box.setWindowTitle("Review one action")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Click “{label_text}” in {target.name}?" if found else
                    f"Use “{label_text}” in {target.name}?")
        box.setInformativeText(f"{target.bundle_id}   ·   Process {target.pid}")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        self._review_box = box
        approved = box.exec() == QMessageBox.Yes
        self._review_box = None
        box.deleteLater()
        self.marker.hide()
        if not approved or self._closing:
            self.status.setText("Cancelled")
            return
        self._cancel.clear()
        if found is None:
            self._post(target, NAVIGATION[label_text], None)
            return

        def checked(fresh):
            if fresh != found:
                self.status.setText("The target changed. Nothing clicked.")
            else:
                self._post(target, None, fresh.point)

        self._local_task(lambda: self._search(label_text, target.pid, True),
                         checked, "Checking the target again…")

    def _post(self, target, navigation, point):
        if self._closing or self._cancel.is_set():
            self.status.setText("Cancelled")
            return
        try:
            if point is not None:
                self.native.click(target, *point, restore_focus=True, cancelled=self._cancel.is_set)
            else:
                self.native.navigate(target, navigation, restore_focus=True, cancelled=self._cancel.is_set)
        except ControlError as exc:
            self.status.setText("Action stopped")
            self.response.setPlainText(str(exc))
        else:
            self.status.setText("Input sent")
            self.input.clear()
