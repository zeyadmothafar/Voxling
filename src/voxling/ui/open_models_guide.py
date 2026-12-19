"""The open models guide: which free model to use for each job, on this PC or on Groq.

One pane of glass, like Settings. At the top the user picks the service
(Ollama, LM Studio or Groq) and the kind of PC (detected; they can change it).
Then one card per job Voxling has: the recommended model, whether it is already
there (a green tick), a Download button for Ollama models (with progress and
Cancel), a Copy button for the command otherwise, "Use this" to make it the
model for that job, and in plain words what does not work with open models.

The recommendations and the checks live in ``voxling.brain.providers.open_models``.
Checks and downloads run on a worker thread; the results come back through
signals. Nothing is downloaded unless the user clicks Download.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from typing import Callable

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from ..brain.providers import open_models as om
from . import glass, i18n
from . import shell_glass as SG
from . import widgets as W
from .bridge import AppContext
from .i18n import N_, tr, tr_n

log = logging.getLogger("voxling.ui.open_models")

ROUTE_CHOICES: tuple[tuple[str, str], ...] = (("ollama", "Ollama"), ("lmstudio", "LM Studio"), ("groq", "Groq"))
GET_ROUTE = {
    "ollama": N_("Get Ollama"),  # tr: a link to Ollama's download page; keep the name Ollama
    "lmstudio": N_("Get LM Studio"),  # tr: a link to LM Studio's download page; keep the name LM Studio
    "groq": N_("Get a Groq key"),  # tr: a link to the page where you make a Groq key
}
TASK_GLYPH = "info"


def run_in_background(work: Callable[[], None]) -> None:
    """Run ``work`` on its own thread (tests replace this to run it at once)."""
    threading.Thread(target=work, name="voxling-open-models", daemon=True).start()


def _gb(value: float) -> str:
    """A size in GB as people write it: 6.2, 18, 0.5."""
    return f"{value:.1f}".rstrip("0").rstrip(".") if value < 10 else f"{value:.0f}"


def hardware_sentence(hw: om.Hardware) -> str:
    memory = _gb(hw.ram_gb) if hw.ram_gb else "?"
    if hw.vram_gb >= 1:
        return tr("This PC has {memory} GB of memory and a graphics card with {graphics} GB.",
                  memory=memory, graphics=_gb(hw.vram_gb))
    return tr("This PC has {memory} GB of memory and no separate graphics card.", memory=memory)


class _Worker(QObject):
    """Carries results from the worker thread back to the UI thread."""

    detected = Signal(str, object)  # route, Installed
    progress = Signal(str, object)  # model, PullProgress (a copy)
    pulled = Signal(str, object)  # model, PullProgress


class ProgressBar(QWidget):
    """A capsule track that fills with orange from the leading edge (the right, right to left).
    ``None`` is a download whose size is not known yet: a short fill."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.value: float | None = 0.0
        self.setFixedHeight(10)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: float | None) -> None:
        self.value = None if value is None else max(0.0, min(1.0, float(value)))
        self.setAccessibleDescription("" if value is None else f"{round(self.value * 100)}%")
        self.update()

    def fill_rect(self) -> QRectF:
        track = QRectF(1, 1.5, self.width() - 2, 7)
        share = 0.06 if self.value is None else self.value
        width = max(track.height(), track.width() * share)
        if self.isRightToLeft():
            return QRectF(track.right() - width, track.top(), width, track.height())
        return QRectF(track.left(), track.top(), width, track.height())

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRectF(1, 1.5, self.width() - 2, 7)
        glass.paint_inner(p, track, 3.5, dark=SG.is_dark(), strength=1.1)
        if self.value is None or self.value > 0:
            top, bottom = SG.accent_fill()
            SG.paint_filled(p, self.fill_rect(), 3.5, top, bottom)


class TaskCard(QWidget):
    """One job: its recommendation, its state, its buttons and its limits."""

    def __init__(self, task: str):
        super().__init__()
        self.task = task
        self.pick: om.Pick | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        heading = W.label(tr(om.TASK_TITLES[task]), "section", wrap=True)
        heading.setContentsMargins(*((0, 0, 4, 2) if i18n.is_rtl() else (4, 0, 0, 2)))
        lay.addWidget(heading)
        self.heading = heading
        frame, body = W.card(18, 10)
        self.frame = frame
        lay.addWidget(frame)
        body.addWidget(W.label(tr(om.TASK_HELP[task]), "muted", wrap=True))

        self.pick_box = QWidget()
        pick_lay = QVBoxLayout(self.pick_box)
        pick_lay.setContentsMargins(0, 4, 0, 0)
        pick_lay.setSpacing(8)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(18)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(3)
        self.name = W.label("", "strong", wrap=True)
        self.details = W.label("", "caption", wrap=True, selectable=True)
        self.note = W.label("", "muted", wrap=True)
        self.hardware = W.label("", "caption", wrap=True)
        for widget in (self.name, self.details, self.note, self.hardware):
            words.addWidget(widget)
        top.addLayout(words, 1)
        buttons = QVBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        self.use = W.button(tr("Use this"), "secondary")  # tr: makes this model the one Voxling uses for this job
        self.download = W.button(tr("Download"), "primary")  # tr: downloads the model through Ollama
        self.copy = W.button(tr("Copy command"), "secondary")  # tr: copies a command to paste in a terminal
        for button in (self.download, self.copy, self.use):
            buttons.addWidget(button, 0, Qt.AlignmentFlag.AlignRight)
        buttons.addStretch(1)
        top.addLayout(buttons)
        pick_lay.addLayout(top)

        self.status = W.StatusLine()
        pick_lay.addWidget(self.status)
        self.command = W.label("", "caption", wrap=True, selectable=True)
        pick_lay.addWidget(self.command)

        self.progress_box = QWidget()
        prog = QHBoxLayout(self.progress_box)
        prog.setContentsMargins(0, 0, 0, 0)
        prog.setSpacing(12)
        self.bar = ProgressBar()
        self.bar.setAccessibleName(tr("Download progress"))
        self.progress_text = W.label("", "caption")
        self.cancel = W.button(tr("Cancel"), "ghost")  # tr: stops a download
        prog.addWidget(self.bar, 1)
        prog.addWidget(self.progress_text)
        prog.addWidget(self.cancel)
        pick_lay.addWidget(self.progress_box)
        body.addWidget(self.pick_box)

        # Every limit sentence once; each route shows its own.
        self.limit_rows: list[tuple[om.Limit, QWidget]] = []
        lims = [lim for lim in om.LIMITS if lim.task == task]
        if lims:
            body.addWidget(W.separator())
        for lim in lims:
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(10)
            holder = QWidget()
            holder.setFixedSize(16, 20)
            hl = QVBoxLayout(holder)
            hl.setContentsMargins(0, 2, 0, 2)
            hl.addWidget(W.GlyphLabel("info", "muted", 16))
            rl.addWidget(holder, 0, Qt.AlignmentFlag.AlignTop)
            rl.addWidget(W.label(tr(lim.text), "muted", wrap=True), 1)
            body.addWidget(row)
            self.limit_rows.append((lim, row))
        self.pick_box.setVisible(task in om.PICK_TASKS)
        self.progress_box.setVisible(False)

    def limit_texts(self) -> list[str]:
        """The limit sentences shown now (in the interface language)."""
        return [tr(lim.text) for lim, row in self.limit_rows if not row.isHidden()]


class OpenModelsGuide(W.Window):
    """The guide window. ``route``: the service to show first ("" = the one in use, else Ollama)."""

    def __init__(self, ctx: AppContext, route: str = ""):
        super().__init__(ctx, tr("Open models"), (780, 720), (640, 520))  # tr: window title: the guide to free, open AI models
        self.bridge = ctx.bridge
        vendor = ctx.settings.vendor()
        self.route = route if route in om.ROUTES else (vendor if vendor in om.ROUTES else "ollama")
        self.hardware = om.detect_hardware()
        self.detected_tier = om.tier_for(self.hardware)
        self.tier = self.detected_tier
        self.installed: dict[str, om.Installed] = {}
        self._checking: set[str] = set()
        self.cancels: dict[str, threading.Event] = {}  # model -> stop a download
        self.pull_state: dict[str, om.PullProgress] = {}  # model -> the last progress (or the outcome)
        self.worker = _Worker(self)
        self.worker.detected.connect(self._on_detected)
        self.worker.progress.connect(self._on_progress)
        self.worker.pulled.connect(self._on_pulled)

        self._root = QVBoxLayout(self.body)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(0)
        self._content: QWidget | None = None
        self._build()

        self.apply_theme()
        self.refresh()
        self.check()
        W.register_window(ctx, self)
        _GUIDES.append(weakref.ref(self))
        # Like the windows the tray owns: a new language rebuilds it, Windows' light or dark follows,
        # and quitting closes it. A closed or deleted guide stops its downloads.
        i18n.languageChanged.connect(self.retranslate)
        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_system_theme)
        ctx.bridge.quitRequested.connect(self.close)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.cancel_all)
        cancels = self.cancels  # the dict, not self: the window is gone when destroyed fires
        self.destroyed.connect(lambda *_a, c=cancels: _stop_all(c))

    def _build(self) -> None:
        """The header and the page, in the current language (built again for a new one)."""
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(*((12, 12, 24, 0) if self.isRightToLeft() else (24, 12, 12, 0)))
        bar.setSpacing(10)
        bar.addWidget(W.Mark(22))
        bar.addWidget(W.label(tr("Open models"), "strong"))
        bar.addStretch(1)
        bar.addWidget(self.caption_buttons(minimise=True))
        root.addLayout(bar)
        self.header_height = 56

        inner = QWidget()
        page = QVBoxLayout(inner)
        page.setContentsMargins(30, 4, 34, 36)
        page.setSpacing(10)
        page.addWidget(W.label(tr("Use free, open models"), "title", wrap=True))  # tr: title of the open models guide
        page.addWidget(W.label(tr("Ollama and LM Studio run open models on this PC, so nothing leaves it. Groq runs "
                                  "them on its computers with your Groq key. Here is what to get for each job, and "
                                  "what works less well."), "muted", wrap=True))
        page.addSpacing(6)

        frame, setup = W.card(18, 12)
        self.route_choice = W.Segmented(list(ROUTE_CHOICES), self.route)
        self.route_choice.setFixedWidth(max(300, self.route_choice.minimumSizeHint().width() + 12))
        self.route_row = W.setting_row(tr("Service"), "", self.route_choice, below=True)  # tr: the service that runs the open models
        self.tier_choice = W.Segmented([(t, tr(om.TIER_LABELS[t])) for t in om.TIERS], self.tier)
        self.tier_choice.setFixedWidth(max(300, self.tier_choice.minimumSizeHint().width() + 12))
        self.tier_row = W.setting_row(tr("Your PC"), hardware_sentence(self.hardware), self.tier_choice, below=True)  # tr: the kind of PC the models should suit
        self.tier_note = W.label("", "caption", wrap=True)
        self.tier_row.layout().addWidget(self.tier_note)
        # At the leading edge under their words (AlignLeft mirrors right to left).
        self.route_row.layout().setAlignment(self.route_choice, Qt.AlignmentFlag.AlignLeft)
        self.tier_row.layout().setAlignment(self.tier_choice, Qt.AlignmentFlag.AlignLeft)
        W.add_rows(setup, self.route_row, self.tier_row)
        status_row = QWidget()
        sl = QHBoxLayout(status_row)
        sl.setContentsMargins(0, 4, 0, 0)
        sl.setSpacing(12)
        self.route_status = W.StatusLine()
        sl.addWidget(self.route_status, 1)
        self.get_link = W.LinkButton("")
        self.recheck = W.button(tr("Check again"), "secondary")  # tr: checks again what is installed
        sl.addWidget(self.get_link, 0, Qt.AlignmentFlag.AlignTop)
        sl.addWidget(self.recheck, 0, Qt.AlignmentFlag.AlignTop)
        setup.addWidget(W.separator())
        setup.addWidget(status_row)
        page.addWidget(frame)

        self.cards: dict[str, TaskCard] = {}
        for task in om.TASKS:
            page.addSpacing(8)
            card = TaskCard(task)
            self.cards[task] = card
            page.addWidget(card)
            card.use.clicked.connect(lambda _c=False, t=task: self.use(t))
            card.download.clicked.connect(lambda _c=False, t=task: self.download(t))
            card.copy.clicked.connect(lambda _c=False, t=task: self.copy_command(t))
            card.cancel.clicked.connect(lambda _c=False, t=task: self.cancel_download(t))
        page.addStretch(1)
        self.scroll = W.scroll_area(inner)
        root.addWidget(self.scroll, 1)
        root.addSpacing(10)

        self.route_choice.changed.connect(self.set_route)
        self.tier_choice.changed.connect(self.set_tier)
        self.recheck.clicked.connect(lambda: self.check(force=True))
        self._root.addWidget(content, 1)
        self._content = content

    def retranslate(self, _code: str = "") -> None:
        """Build the page again in the current language, keeping the service, the PC and any download."""
        if not shiboken6.isValid(self) or self._content is None:
            return
        old, scrolled = self._content, self.scroll.verticalScrollBar().value()
        self.setWindowTitle(tr("Open models"))
        self._root.removeWidget(old)
        old.hide()
        old.deleteLater()
        self._build()
        self.apply_theme()
        self.refresh()
        self.scroll.verticalScrollBar().setValue(scrolled)

    def _on_system_theme(self, *_args) -> None:
        if shiboken6.isValid(self) and self.ctx.settings.theme == "system":
            self.apply_theme()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.cancel_all()  # closing the window stops its downloads (they continue next time)
        super().closeEvent(event)

    # ------------------------------------------------------------------ choosing
    def set_route(self, route: str) -> None:
        if route not in om.ROUTES:
            return
        self.route = route
        if self.route_choice.value() != route:
            self.route_choice.set_value(route)
        self.refresh()
        self.check()

    def set_tier(self, tier: str) -> None:
        if tier not in om.TIERS:
            return
        self.tier = tier
        if self.tier_choice.value() != tier:
            self.tier_choice.set_value(tier)
        self.refresh()

    def pick_for(self, task: str) -> om.Pick | None:
        return om.pick(self.route, task, self.tier)

    # ------------------------------------------------------------------ what is there
    def check(self, force: bool = False) -> None:
        """Ask the current service what it has (on a worker thread)."""
        route = self.route
        if route in self._checking or (route in self.installed and not force):
            return
        self._checking.add(route)
        self._show_route_status()
        settings, secrets, worker = self.ctx.settings, self.ctx.secrets, self.worker

        def work() -> None:
            async def go():
                return await om.detect(route, settings, secrets)

            try:
                result = asyncio.run(go())
            except Exception as exc:  # never the text: it could carry a key
                log.warning("open model check failed (%s)", type(exc).__name__)
                result = om.Installed(route, False, problem=om.GROQ_FAILED if route == "groq" else "")
            _emit(worker.detected, route, result)

        run_in_background(work)

    def _on_detected(self, route: str, result: object) -> None:
        self._checking.discard(route)
        if isinstance(result, om.Installed):
            self.installed[route] = result
        if shiboken6.isValid(self):
            self.refresh()

    def _show_route_status(self) -> None:
        route, found = self.route, self.installed.get(self.route)
        name = om.ROUTE_LABELS[route]
        self.get_link.setText(tr(GET_ROUTE[route]))
        self.get_link.set_url(om.ROUTE_URLS[route])
        if route in self._checking:
            self.route_status.set("busy", tr("Checking {service}…", service=name))  # tr: {service} is Ollama, LM Studio or Groq
            self.get_link.setVisible(False)
            return
        if found is None:
            self.route_status.set("info", "")
            self.get_link.setVisible(True)
            return
        if not found.reachable:
            self.route_status.set("warn", tr(found.problem or om.OLLAMA_DOWN) + (" " + tr(found.hint) if found.hint else ""))
            self.get_link.setVisible(True)
            return
        self.get_link.setVisible(False)
        if route == "groq":
            self.route_status.set("ok", tr("Your Groq key works."))
        elif route == "ollama":
            self.route_status.set("ok", tr_n("Ollama is running, with {n} model downloaded.",
                                             "Ollama is running, with {n} models downloaded.", len(found.models)))
        else:
            self.route_status.set("ok", tr_n("LM Studio's server is running, with {n} model available.",
                                             "LM Studio's server is running, with {n} models available.",
                                             len(found.models)))

    # ------------------------------------------------------------------ showing
    def refresh(self) -> None:
        if not hasattr(self, "cards"):
            return  # the base class asks before the window is built
        cloud = self.route == "groq"
        W.show_row(self.tier_row, not cloud)
        self.tier_note.setText(tr(om.TIER_HELP[self.tier]) + ("" if self.tier == self.detected_tier else
                                                             " " + tr("Voxling suggested {tier} for this PC.",
                                                                      tier=tr(om.TIER_LABELS[self.detected_tier]))))
        self._show_route_status()
        for task, card in self.cards.items():
            self._show_card(task, card)

    def _show_card(self, task: str, card: TaskCard) -> None:
        for lim, row in card.limit_rows:
            row.setVisible(self.route in lim.routes)
        p = self.pick_for(task)
        card.pick = p
        if p is None:
            return
        name = {"chat": tr("The main model"), "windows": tr("Windows voices")}.get(p.kind, p.label)  # tr: the model chosen above does this job too
        card.name.setText(name)
        if p.model and p.size_gb > 0:
            card.details.setText(tr("{model} · a {size} GB download", model=p.model, size=_gb(p.size_gb)))  # tr: {model} is a model id such as qwen3-vl:8b
        elif p.model:
            card.details.setText(p.model)
        else:
            card.details.setText("")
        card.details.setVisible(bool(p.model))
        card.note.setText(tr(p.note))
        card.hardware.setText(tr(p.hardware))

        using = om.in_use(p, self.ctx.settings)
        card.use.setText(tr("In use") if using else tr("Use this"))  # tr: this model is the one Voxling uses for this job now
        # "The main model" means this service's: until it is the main one, there is nothing to switch on.
        needs_main = p.kind == "chat" and self.ctx.settings.vendor() != self.route
        card.use.setEnabled(not using and not needs_main)
        card.use.setToolTip(tr("First pick a main model from this service, above.") if needs_main else "")

        downloading = p.model in self.cancels and p.kind == "ollama"
        state, text, have = self._state(p)
        card.status.set(state, text)
        card.download.setVisible(p.downloadable and not have and not downloading
                                 and self.installed.get("ollama", om.Installed("ollama", True)).reachable)
        command = p.command if (p.kind in ("ollama", "lmstudio", "whisper") and not have) else ""
        card.copy.setVisible(bool(command))
        card.copy.setToolTip(command)
        if command and p.kind == "lmstudio":
            card.command.setText(tr("Type {command} in a terminal, or search for {model} in LM Studio's Discover tab.",
                                    command=command, model=p.model))  # tr: keep {command} and {model} as they are
        elif command:
            card.command.setText(tr("Or type {command} in a terminal.", command=command))  # tr: keep {command} as it is
        else:
            card.command.setText("")
        card.command.setVisible(bool(command))
        card.progress_box.setVisible(downloading)
        if downloading:
            self._show_progress(card, self.pull_state.get(p.model) or om.PullProgress())

    def _state(self, p: om.Pick) -> tuple[str, str, bool]:
        """(StatusLine state, sentence, whether it is already there) for a pick."""
        if p.kind in ("chat", "windows"):
            return "ok", tr("Nothing to set up."), True
        if p.kind == "whisper":
            if om.whisper_installed():
                return "ok", tr("The voice add-on is installed."), True
            return "info", tr("The voice add-on is not installed yet."), False
        outcome = self.pull_state.get(p.model) if p.kind == "ollama" else None
        if outcome is not None and p.model not in self.cancels:
            if outcome.error:
                return "error", tr(outcome.error), False
            if outcome.cancelled:
                return "info", tr("Download stopped. Next time it continues where it left off."), False
        found = self.installed.get(p.route)
        if found is None or not found.reachable:
            return "", "", False
        if found.has(p.model):
            if p.route == "groq":
                return "ok", tr("Ready on Groq."), True
            return "ok", tr("Downloaded."), True  # tr: the model is on this PC
        if p.route == "groq":
            return "warn", tr("Groq does not offer this model to your key right now."), False
        if p.route == "lmstudio":
            return "info", tr("Not in LM Studio yet. Download it there, then check again."), False
        return "info", tr("Not downloaded yet."), False

    # ------------------------------------------------------------------ actions
    def use(self, task: str) -> None:
        p = self.pick_for(task)
        if p is None:
            return
        if om.use_pick(p, self.ctx.settings):
            self.bridge.settingsSaved.emit()
        self.refresh()

    def copy_command(self, task: str) -> None:
        p = self.pick_for(task)
        card = self.cards.get(task)
        if p is None or card is None or not p.command:
            return
        try:
            QGuiApplication.clipboard().setText(p.command)
        except Exception:  # no clipboard (rare): the command is shown to type by hand
            log.info("could not copy the command")
            return
        card.copy.setText(tr("Copied"))  # tr: the command was copied
        QTimer.singleShot(1600, lambda: shiboken6.isValid(card.copy) and card.copy.setText(tr("Copy command")))

    def download(self, task: str) -> None:
        """Download the task's model through Ollama (only ever on the user's click)."""
        p = self.pick_for(task)
        if p is None or not p.downloadable or p.model in self.cancels:
            return
        model, settings, worker = p.model, self.ctx.settings, self.worker
        cancel = threading.Event()
        self.cancels[model] = cancel
        self.pull_state[model] = om.PullProgress(status="starting")
        self.refresh()

        def work() -> None:
            def report(progress: om.PullProgress) -> None:
                _emit(worker.progress, model, om.PullProgress(**vars(progress)))

            async def go():
                return await om.pull_ollama(model, settings, on_progress=report, cancel=cancel)

            try:
                result = asyncio.run(go())
            except Exception as exc:
                log.warning("ollama download crashed (%s)", type(exc).__name__)
                result = om.PullProgress(error=om.PULL_FAILED)
            _emit(worker.pulled, model, result)

        run_in_background(work)

    def cancel_download(self, task: str) -> None:
        p = self.pick_for(task)
        if p is not None and p.model in self.cancels:
            self.cancels[p.model].set()
            card = self.cards[task]
            card.progress_text.setText(tr("Stopping…"))  # tr: a download is being stopped

    def cancel_all(self) -> None:
        """Stop every download (the window closed, or Voxling is quitting)."""
        _stop_all(self.cancels)

    def _on_progress(self, model: str, progress: object) -> None:
        if model not in self.cancels or not isinstance(progress, om.PullProgress):
            return
        self.pull_state[model] = progress
        for card in self.cards.values():
            if card.pick is not None and card.pick.kind == "ollama" and card.pick.model == model:
                self._show_progress(card, progress)

    def _show_progress(self, card: TaskCard, progress: om.PullProgress) -> None:
        card.bar.set_value(progress.fraction)
        if self.cancels.get(card.pick.model if card.pick else "", threading.Event()).is_set():
            card.progress_text.setText(tr("Stopping…"))
        elif progress.total > 0:
            card.progress_text.setText(tr("{done} of {total} GB", done=_gb(progress.completed / 1e9),
                                          total=_gb(progress.total / 1e9)))  # tr: download progress, e.g. "2.1 of 6.2 GB"
        else:
            card.progress_text.setText(tr("Starting…"))  # tr: a download is starting

    def _on_pulled(self, model: str, result: object) -> None:
        self.cancels.pop(model, None)
        if isinstance(result, om.PullProgress):
            self.pull_state[model] = result
            if result.done:
                found = self.installed.get("ollama")
                names = set(found.models) if found is not None and found.reachable else set()
                self.installed["ollama"] = om.Installed("ollama", True, frozenset(names | {model}))
        if shiboken6.isValid(self):
            self.refresh()


def _stop_all(cancels: dict[str, threading.Event]) -> None:
    for event in list(cancels.values()):
        event.set()


_GUIDES: list[weakref.ref] = []  # the guides made, so one is reused (Settings is rebuilt for a new language)


def open_guide(ctx: AppContext, route: str = "") -> OpenModelsGuide:
    """The one guide for ``ctx``: the open one (showing ``route`` when given) or a new one. Not shown yet."""
    _GUIDES[:] = [r for r in _GUIDES if r() is not None and shiboken6.isValid(r())]
    for ref in _GUIDES:
        guide = ref()
        if guide is not None and guide.ctx is ctx:
            if route in om.ROUTES:
                guide.set_route(route)
            return guide
    return OpenModelsGuide(ctx, route)


def _emit(signal, *args) -> None:
    try:
        signal.emit(*args)
    except RuntimeError:  # the window closed meanwhile
        pass


__all__ = ["OpenModelsGuide", "ProgressBar", "TaskCard", "hardware_sentence", "open_guide", "run_in_background"]
