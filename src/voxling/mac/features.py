"""Local and media operations for the Mac window."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
from pathlib import Path
import threading
import unicodedata

from PySide6.QtCore import QCameraPermission, QIODevice, QSaveFile, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from ..core.text import N_, fmt, fmt_n, join, marked
from ..ui.i18n import tr
from .actions import MacActionError, match_action
from .apps import match_app
from .attachments import choose_image, take_photo
from .browser import BrowserError, BrowserRequest, browser_request_targets, open_browser_tabs
from .calendar_event import EventPlan
from .capture import CaptureError, MacCapture, request_screen_access, screen_allowed
from .control import ControlError, NativeControl, request_accessibility
from .find import FindError, find_on_screen
from .generate import ImageGenerationError, generate_image
from .jobs import Plan, match_local, prepare_plan, run_step
from .labels import own, shown
from .logs import Plain
from .mail import MailDraft
from .options import Options
from .pages import export_pages, page_urls
from .orb import VoiceOrbController
from .plan import cost
from .screen_mask import PERMISSION, accessibility_ready
from .shortcuts import GlobalShortcuts
from .stories import Stories
from .summaries import Summaries, context, make
from .tasks import LocalTask
from .tools import needs_yes

log = logging.getLogger("voxling.mac.features")

NAVIGATION = {
    "back": "back", "forward": "forward", "next field": "tab_next",
    "previous field": "tab_previous", "page down": "page_down", "page up": "page_up",
    "escape": "escape", "home": "home", "end": "end",
}

# mode -> (what to type, what it does, the button, the note under it)
MODES = {
    N_("Assistant"): (own("Ask a question, or say what to do"), "", "", ""),
    N_("Practice"): (N_("Type an app command"), N_("Try “new Word document”. Nothing runs in Practice."), N_("Preview"),
                     N_("Offline rehearsal. No actions, provider requests or history.")),
    N_("Plan a job"): (N_("Describe a job of several steps"),
                       N_("Describe a job in your own words. The provider's planning model writes the steps, and you "
                          "approve each step before it runs. A plan can open apps, folders and web addresses, create "
                          "empty documents and prepare calendar and email drafts."), N_("Plan"),
                       N_("The words of the job go to {p}. No photo or screen is sent.")),
    N_("Find on screen"): (N_("Text to locate"),
                           N_("Type a label to locate it on your main display. For text recognition, allow Screen "
                              "Recording in Settings."), N_("Find"),
                           N_("Local Accessibility and text recognition. No clicks.")),
    N_("Control"): (N_("Button label or navigation command"),
                    fmt("Type an exact button label to review a click in the previous app. Move Voxling away from the "
                        "target. For navigation, type one of these: {commands}.", commands=", ".join(NAVIGATION)),
                    N_("Review"), N_("Requires Accessibility. Only verified controls can be clicked.")),
    N_("Local apps"): (N_("Type an app command"),
                       N_("Open a Mac app or create a document. Only recognized app commands run here. Unmatched text "
                          "stays on your Mac."), N_("Review"),
                       N_("App commands only. No AI requests or screen sharing.")),
    N_("Safari to Word"): (N_("Paste open HTTPS addresses separated by spaces"),
                           N_("Open the pages in one Safari window. Paste up to 10 exact HTTPS addresses without query "
                              "strings or fragments. Choose an empty folder and review the request. Each matching page "
                              "becomes a separate Word file with its title, address and up to 48,000 characters of page "
                              "text. Existing files are skipped."), N_("Review"),
                           N_("Reads matching Safari tabs locally. No AI request.")),
    N_("Create image"): (N_("Describe an image"),
                         N_("Choose an aspect ratio and describe your image. Preview it before saving a PNG."),
                         N_("Review"), N_("{p} generates one image.")),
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
        self._job_plan, self._job_results = None, []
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
        self._say(N_("Ready"))
        if self.mode.currentData() == "Assistant":
            self._welcome()
        else:
            self._say(text=MODES[self.mode.currentData()][1])

    def _clear_media(self):
        if self.attachment is not None:
            self.response.clear()
        self.attachment = None
        self.share.setChecked(False)
        self.options.clear_once()
        self._update_label()

    def _local_kind(self, text):
        """(a command of the Mac's own, or one that is nearly right and gets an explanation; it is for summaries)."""
        try:
            found = match_local(text, can_resume=self._browser_result is not None)
        except (BrowserError, MacActionError):
            return True, False
        return found is not None, isinstance(found, Summaries)

    def _update_label(self, *_):
        mode = self.mode.currentData()
        assistant = mode == "Assistant"
        provider = self.provider.currentText()
        hint, _, title, note = MODES[mode]
        title = tr(title) if title else ""
        if assistant:
            local, summarizes = self._local_kind(self.input.text().strip())
            title = tr("Review") if local else tr("Ask {p}", p=provider)
            note = N_("Typed questions go to {p}. Voice uses {p}.")
            if local:
                note = (N_("Voxling reads the pages and sends their text to {p}, after your yes.")
                        if summarizes else
                        N_("This typed command stays on your Mac. No photo or screen is sent."))
            elif self.share.isChecked():
                note = N_("One screenshot goes to {p} with text. Voice shares repeated frames with {p}.")
            elif self.attachment:
                note = N_("One image will go to {p} with your typed question.")
        costs = mode in ("Plan a job", "Create image") or assistant and (
            summarizes if local else not self.share.isChecked() and not self.attachment)
        note = tr(note, p=provider)
        if costs:
            note += " " + tr(cost(self.provider.currentData()))
        if assistant and not local and self.options.include.isChecked():
            note += " " + tr("Your preferences will be included once with text.")
        self.submit.setText(title)
        self.notice.setText(note)
        self.photo.setText(tr("Remove image") if self.attachment else tr("Attach photo"))
        self.input.setPlaceholderText(shown(hint))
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

    def _documents(self):
        from .documents import Documents

        # Local reading and a checked Word copy. There is no AI rewrite: it would send a whole document to a provider,
        # and nothing here shows its cost first.
        dialog = Documents(self)
        dialog.exec()
        dialog.deleteLater()

    def _confirm(self, title, text, details="", collapsed=""):
        """The one approval step: No is the default, and Stop is a No. ``collapsed`` is said when the details are too
        long to show at once. macOS never shows ``title``: what the user has to know goes in the text."""
        box = QMessageBox(self)
        box.setWindowTitle(tr(title))
        box.setTextFormat(Qt.PlainText)
        box.setText(tr(text))
        details = tr(details)
        if len(details) <= 350 or not collapsed:
            box.setInformativeText(details)
        else:
            box.setInformativeText(tr(collapsed))
            box.setDetailedText(details)
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText(tr("Yes"))
        box.button(QMessageBox.No).setText(tr("No"))
        box.setDefaultButton(QMessageBox.No)
        self._review_box = box
        approved = box.exec() == QMessageBox.Yes
        self._review_box = None
        box.deleteLater()
        if not approved or self._closing:
            self._say(N_("Cancelled"))
            return False
        return True

    def _review_request(self, request, *, practice=False):
        """Every local request, typed or spoken, on its way to the approval step. Practice only describes it."""
        if practice:
            self._practice(request)
            return
        self._clear_media()
        self.marker.hide()
        self.usage.clear()
        if not isinstance(request, BrowserRequest):
            self._browser_result = None
        if isinstance(request, BrowserRequest):
            try:
                self._review_browser(request)
            except BrowserError as exc:
                self._say(N_("Check Safari request"), str(exc))
        elif isinstance(request, Stories):
            self._local_task(request.read, lambda found: self._review_links(request, found),
                             N_("Reading the page in Safari…"))
        elif isinstance(request, Summaries):
            self._local_task(request.read, lambda found: self._review_summaries(request, found),
                             N_("Reading the page in Safari…"))
        elif isinstance(request, Plan):
            self._start_plan(request)
        else:
            self._approve(request)

    def _practice(self, request):
        if isinstance(request, BrowserRequest):
            try:
                targets = browser_request_targets(request, self._browser_result if request.is_resume else None)
            except BrowserError as exc:
                self._say(N_("Check Safari request"), str(exc))
                return
            text = join(request.title, _numbered(targets), N_("Nothing opened."), sep="\n\n")
        elif isinstance(request, EventPlan):
            text = join(request.title, join(*request.schedule, sep="\n"), N_("Nothing opened or saved."), sep="\n\n")
        elif isinstance(request, MailDraft):
            text = join(request.title, join(*request.details, sep="\n"), N_("Nothing opened."), sep="\n\n")
        elif isinstance(request, (Stories, Summaries)):
            text = join(request.title, N_("Nothing was read or opened."), sep="\n\n")
        elif isinstance(request, Plan):
            text = join(request.title, _numbered(request.details), N_("Nothing ran."), sep="\n\n")
        else:
            text = (fmt("Would run after approval: {title}.", title=request.title) if needs_yes(request) else
                    own("Would run at once: {title}.", title=request.title))
        self._say(N_("Practice"), text)

    def _question(self, step):
        """(what is asked, what the user has to look at) for one action or calendar draft."""
        if isinstance(step, EventPlan):
            return fmt("{title}?", title=step.title), join(*step.schedule, sep="\n")
        if isinstance(step, MailDraft):
            return fmt("{title}?", title=step.title), join(*step.details, sep="\n")
        if isinstance(step, BrowserRequest):
            return fmt("{title}?", title=step.title), _numbered(step.targets)
        return fmt("{title} on this Mac?", title=step.title), own(
            "This app may start working as soon as it opens.") if getattr(step, "acts", False) else ""

    def _runs_at_once(self, step):
        """What only opens something runs without a question, as when the assistant is asked for it."""
        return not needs_yes(step, self._said[-1] if self._said else "")

    def _at_once(self, text, mode):
        """The same about words that are still being typed."""
        try:
            found = match_action(text) or match_app(text) if mode == "Local apps" else (
                match_local(text, can_resume=self._browser_result is not None) if mode == "Assistant" else None)
        except (BrowserError, MacActionError):
            return False
        return found is not None and not needs_yes(found, text)

    def _approve(self, step):
        if self._runs_at_once(step) or self._confirm(N_("Local action"), *self._question(step)):
            self.input.clear()
            self._local_task(lambda: run_step(step), self._acted, N_("Waiting for the app…"), partial=True)

    def _acted(self, result):
        log.info("local command: %s", Plain("ok" if result.verified else "ok, not checked" if result.ok else "failed"))
        self._say(N_("Done") if result.verified else N_("Check the app"), result.text)

    # ----------------------------------------------------------------------- jobs of several steps

    def _plan(self, text):
        """Commands Voxling knows need no model. Anything else goes to the provider's planning model."""
        try:
            found = match_local(text)
        except MacActionError:
            found = None  # nearly a command here, but the planning model may understand it
        except BrowserError as exc:
            self._say(N_("Check Safari request"), str(exc))
            return
        if found is not None:
            self._review_request(found)
            return
        code = self.provider.currentData()
        key = self._key(code)
        if not key:
            return
        self._cancel.clear()
        limits = self.options.limits()
        self._local_task(lambda: asyncio.run(prepare_plan(text, code, key, limits, self._cancel.is_set)),
                         self._start_plan, fmt("Asking {service} for a plan…", service=self.provider.currentText()))

    def _start_plan(self, plan):
        self.input.clear()
        self._cancel.clear()
        self._job_plan, self._job_results = plan, []
        self._next_step()

    def _next_step(self):
        plan, number = self._job_plan, len(self._job_results) + 1
        if number > len(plan.steps):
            self._plan_over()
            return
        self._show_steps(N_("Your job"))
        step = plan.steps[number - 1]
        place = fmt("Step {number} of {n}", number=number, n=len(plan.steps))
        asked, details = self._question(step)
        if self._cancel.is_set() or not self._confirm(place, join(place, asked, sep="\n\n"), details):
            self._plan_over()
            return
        self._local_task(lambda: run_step(step), self._step_done,
                         fmt("Step {number} of {n}…", number=number, n=len(plan.steps)), partial=True)

    def _step_done(self, result):
        self._job_results.append(result)
        if result.tabs is not None and result.tabs.can_resume:
            self._browser_result = result.tabs
        if self._closing or not result.ok or self._cancel.is_set():
            self._plan_over()
        else:
            self._next_step()

    def _show_steps(self, heading):
        lines = []
        for i, title in enumerate(self._job_plan.details):
            result = self._job_results[i] if i < len(self._job_results) else None
            lines.append(title if result is None else join(title, result.text, sep=": "))
        self._say(text=join(heading, _numbered(lines), sep="\n\n"))

    def _plan_over(self):
        """Say how far the job came. It is only called done when every step was checked."""
        results, n = self._job_results, len(self._job_plan.steps)
        ran = sum(result.ok for result in results)
        if ran == n and all(result.verified for result in results):
            self._say(N_("Done"))
            self._show_steps(fmt_n("The step is done and checked.", "All {n} steps are done and checked.", n))
        elif ran == n:
            self._say(N_("Check the app"))
            self._show_steps(N_("Every step ran, but Voxling could not check all of them. Look at the steps below."))
        else:
            self._say(N_("Job stopped"))
            self._show_steps(fmt("Stopped after {done} of {n} steps. Steps without a result did not run.",
                                 done=ran, n=n))

    def _review_links(self, stories, found):
        request = BrowserRequest(tuple(url for _title, url in found))
        text = fmt("{title}?", title=request.title)
        if len(found) < stories.count:
            text = join(fmt("Voxling found {found} of {n} links on this page.", found=len(found), n=stories.count), text)
        self._review_browser(request, text=text,
                             lines=[f"{title}\n    {url}" if title else url for title, url in found])

    def _review_summaries(self, request, found):
        """Every page, the service that gets their text and the folder: one yes for all of it."""
        code, service = self.provider.currentData(), self.provider.currentText()
        key = self._key(code)
        if not key:
            return
        self._cancel.clear()
        folder = QFileDialog.getExistingDirectory(self, tr("Choose a folder for new Word documents"))
        if not folder or self._closing or self._cancel.is_set():
            self._say(N_("Cancelled"))
            return
        n = len(found)
        if n == 1:
            text = fmt("Read this web page, send its text to {service} for a summary and save it as a new Word file in "
                       "{folder}?", service=service, folder=folder)
        elif request.separate:
            text = fmt("Read these web pages, send their text to {service} for summaries and save each one as a new Word file "
                       "in {folder}?", service=service, folder=folder)
        else:
            text = fmt("Read these web pages, send their text to {service} for summaries and save them in one new Word file "
                       "in {folder}?", service=service, folder=folder)
        text = join(text, cost(code))
        if n < request.count:
            text = join(fmt("Voxling found {found} of {n} links on this page.", found=n, n=request.count), text)
        if not self._confirm(N_("Summaries in Word"), text,
                             _numbered([f"{title}\n    {url}" if title else url for title, url in found]),
                             N_("Expand details to review the exact addresses.")) or self._cancel.is_set():
            return
        self.input.clear()
        ctx = context(self._limited(), code, key)
        urls, language = tuple(url for _title, url in found), self.language.currentData()
        self._local_task(lambda: make(urls, Path(folder), ctx, language, request.separate, self._cancel.is_set),
                         lambda report: self._say(N_("Summaries in Word"), report), N_("Reading and summarizing…"),
                         partial=True)

    def _limited(self):
        """The saved settings with the limits as the Settings window shows them now."""
        limits = self.options.limits()
        return replace(self.saved, spend_limit_day=limits.spend_limit_day, spend_limit_month=limits.spend_limit_month)

    def _passwords_can_be_covered(self):
        """A picture of the screen needs Accessibility too: without it nobody can say where a password field is. The
        user just asked for a picture, so macOS may show its question."""
        if accessibility_ready():
            return True
        request_accessibility()
        self._say(N_("Allow Accessibility in System Settings, then try again."), PERMISSION)
        return False

    def _window_snapshot(self):
        if not screen_allowed() and not request_screen_access():
            self._say(N_("Allow Screen Recording and reopen Voxling."))
            return
        if not self._passwords_can_be_covered():
            return
        self.share.setChecked(False)
        capture = MacCapture()

        def grab(ref):
            try:
                return capture.grab_window(ref)
            except CaptureError as exc:
                raise MacActionError(str(exc)) from None

        def select(refs):
            if not refs:
                self._say(N_("No shareable windows"))
                return
            labels = [f"{ref.app} — {ref.title[:85]} ({ref.number})" for ref in refs]
            choice, ok = QInputDialog.getItem(self, tr("One window"), tr("Preview a snapshot locally"),
                                                labels, 0, False)
            if ok and choice in labels:
                ref = refs[labels.index(choice)]
                self._local_task(lambda: grab(ref),
                                 lambda frame: self._attach(lambda _: frame), N_("Capturing one window…"))
            else:
                self._say(N_("Cancelled"))

        self._local_task(capture.windows, select, N_("Looking for windows…"))

    def _photo(self):
        if self.attachment:
            self._clear_media()
            self.response.clear()
            self._say(N_("Image removed"))
        else:
            self._attach(choose_image)

    def _camera(self):
        app = QApplication.instance()
        permission = QCameraPermission()
        if app.checkPermission(permission) == Qt.PermissionStatus.Undetermined:
            self._generation += 1
            token = self._pending = self._generation
            self._busy(True)
            self._say(N_("Waiting for camera permission."))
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
            self._say(N_("Allow Camera in Privacy & Security."))

    def _attach(self, choose):
        try:
            frame = choose(self)
        except Exception:
            self._say(N_("Cannot load photo. Check access and size."))
            return
        if frame is not None:
            self.share.setChecked(False)
            self.attachment = frame
            self._preview(frame.jpeg)
            self._say(N_("Image attached"))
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
        self.job = LocalTask(operation, partial=partial)
        self.job.result.connect(self._local_result)
        self.job.update.connect(self._event)
        self.job.finished.connect(self._finished)
        self._busy(True)
        self._say(status)
        self.job.start()

    def _local_result(self, result):
        if self.job and (self.job.partial or not self.job.stopped):
            self._next = (self._result, result)

    def _review_browser(self, request, *, text=None, lines=None):
        previous = self._browser_result if request.is_resume else None
        targets = browser_request_targets(request, previous)
        if not (self._runs_at_once(request) or self._confirm(
                N_("Review Safari tabs"), text or fmt("{title}?", title=request.title), _numbered(lines or targets),
                N_("Expand details to inspect the full list of destinations."))):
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
            self._say(N_("Verified") if result.verified else N_("Check Safari"), result.summary)

        self._local_task(execute, finished, N_("Opening Safari tabs…"))

    def _export_pages(self, text):
        try:
            urls = page_urls(text)
        except MacActionError as exc:
            self._say(N_("Check addresses"), str(exc))
            return
        self._cancel.clear()
        folder = QFileDialog.getExistingDirectory(self, tr("Choose a folder for new Word documents"))
        if not folder or self._closing or self._cancel.is_set():
            self._say(N_("Cancelled"))
            return
        if not self._confirm(N_("Safari to Word"),
                             fmt_n("Read the text of {n} matching page in the front Safari window and save it as a Word "
                                   "file in {folder}?", "Read the text of {n} matching pages in the front Safari window "
                                   "and save a Word file for each in {folder}?", len(urls), folder=folder),
                             _numbered(urls), N_("Expand details to review the exact addresses.")):
            return
        if self._cancel.is_set():
            self._say(N_("Cancelled"))
            return
        self._local_task(lambda: export_pages(urls, Path(folder), self._cancel.is_set),
                         lambda report: self._say(N_("Export results"), report),
                         N_("Reading Safari pages."), partial=True)

    def _generate(self, prompt):
        name, code, ratio = self.provider.currentText(), self.provider.currentData(), self.ratio.currentText()
        if not self._confirm(N_("Generate one image"),
                             join(fmt("Send this prompt to {service} for one {ratio} image?", service=name, ratio=ratio),
                                  cost(code))):
            return
        key = self._key(code)
        if key:
            def generate():
                try:
                    return generate_image(key, prompt, provider=code, ratio=ratio)
                except ImageGenerationError as exc:
                    raise MacActionError(str(exc)) from None
            self._local_task(generate, self._generated, N_("Creating image…"))

    def _generated(self, data):
        self.generated = data
        self.save_image.show()
        self._preview(data)
        self._say(N_("Image ready"))

    def _save_image(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Save image"), "Voxling.png", "PNG (*.png)")
        if path and self.generated:
            dest = QSaveFile(path)
            if (path.lower().endswith(".png") and dest.open(QIODevice.WriteOnly)
                    and dest.write(self.generated) == len(self.generated) and dest.commit()):
                self._say(N_("Saved"))
            else:
                self._say(N_("Choose a writable .png file."))

    def _search(self, query, pid, exact):
        try:
            return find_on_screen(query, pid=pid, exact=exact)
        except FindError as exc:
            raise MacActionError(str(exc)) from None

    def _find(self, text, control):
        self.marker.hide()
        target = self.native.previous_app() if control else None
        if control and target is None:
            self._say(N_("Open the target app first."))
            return
        if control and text.casefold() in NAVIGATION:
            self._review_input(target, text.casefold(), None)
            return
        pid = target.pid if target else None
        self._local_task(lambda: self._search(text, pid, control),
                         lambda found: self._found(target, found), N_("Searching locally…"))

    def _found(self, target, found):
        if found is None:
            self._say(N_("No visible match"))
            return
        self.marker.mark(found.point)
        self.response.setPlainText(found.label)
        self._say(N_("Found on screen"))
        if target:
            if found.source != "accessibility" or not found.actionable or found.pid != target.pid:
                self._say(N_("Cannot verify one clickable control."))
                return
            self._review_input(target, found.label, found)

    def _review_input(self, target, label_text, found):
        if any(unicodedata.category(c).startswith("C") for c in target.name + label_text):
            self._say(N_("The label is unsafe to display."))
            return
        text = (fmt("Click “{button}” in {app}?", button=label_text, app=target.name) if found else
                fmt("Use “{button}” in {app}?", button=label_text, app=target.name))
        approved = self._confirm(N_("Review one action"), text,
                                 fmt("{bundle}   ·   Process {pid}", bundle=target.bundle_id, pid=target.pid))
        self.marker.hide()
        if not approved:
            return
        self._cancel.clear()
        if found is None:
            self._post(target, NAVIGATION[label_text], None)
            return

        def checked(fresh):
            if fresh != found:
                self._say(N_("The target changed. Nothing clicked."))
            else:
                self._post(target, None, fresh.point)

        self._local_task(lambda: self._search(label_text, target.pid, True),
                         checked, N_("Checking the target again…"))

    def _post(self, target, navigation, point):
        if self._closing or self._cancel.is_set():
            self._say(N_("Cancelled"))
            return
        try:
            if point is not None:
                self.native.click(target, *point, restore_focus=True, cancelled=self._cancel.is_set)
            else:
                self.native.navigate(target, navigation, restore_focus=True, cancelled=self._cancel.is_set)
        except ControlError as exc:
            self._say(N_("Action stopped"), str(exc))
        else:
            self._say(N_("Input sent"))
            self.input.clear()


def _numbered(lines):
    return join(*(fmt("{number}. {line}", number=i, line=marked(line or N_("Blank tab")))
                  for i, line in enumerate(lines, 1)), sep="\n")
