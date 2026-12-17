"""Setup: six short steps from install to a first conversation, on one pane of
thick glass.

1. Welcome            what Vayke is and what the next minute looks like
2. What leaves your computer   the disclosure, with an explicit "I understand"
3. Your key           Google first: one key does everything; or another service, or the demo
4. Listening and acting   consent to listen while a conversation is on and to
                      use the mouse and keyboard when needed
5. Talk to it         the shortcut, the microphone, spoken replies
6. See it work        a practice run, how Vayke starts out, Finish

Closing the window early is fine: it reopens from the tray menu.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from . import i18n
from . import shell_glass as SG
from . import widgets as W
from .bridge import AppContext
from .i18n import N_, tr

STEP_NAMES: tuple[str, ...] = ("welcome", "disclosure", "model", "consent", "voice", "try")
RECOMMENDED_VENDOR = "gemini"  # Google: one key does everything
OPEN_MODEL_ROUTES = ("ollama", "lmstudio", "groq")  # services with free, open models: the guide helps pick one
DISCLOSURE_STEP = 1
MODEL_STEP = 2
CONSENT_STEP = 3
VOICE_STEP = 4
TRY_STEP = 5

# English (marked for translation); shown through tr().
CONSENT_POINTS: tuple[tuple[str, str], ...] = (
    ("mic", N_("Vayke listens only while a conversation is on. You start one with the shortcut or a click on the "
               "orb, and it ends after a quiet minute.")),
    ("cursor", N_("When a job needs it, Vayke uses your mouse and keyboard, the way a person at your PC would. "
                  "Move the mouse and it stops at once.")),
    ("shield", N_("It asks before anything risky: sending, deleting, paying or typing a password.")),
)


def _page(title: str, lead: str = "") -> tuple[QWidget, QVBoxLayout]:
    page = QWidget()
    lay = QVBoxLayout(page)
    lay.setContentsMargins(48, 8, 48, 8)
    lay.setSpacing(12)
    lay.addWidget(W.label(title, "display", wrap=True))
    if lead:
        lay.addWidget(W.label(lead, "lead", wrap=True))
        lay.addSpacing(8)
    return page, lay


def _bullet(glyph: str, tone: str, text: str, strong: bool = False) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(14)
    icon = W.GlyphLabel(glyph, tone, 20)
    holder = QWidget()
    holder.setFixedSize(20, 24)
    hl = QVBoxLayout(holder)
    hl.setContentsMargins(0, 2, 0, 2)
    hl.addWidget(icon)
    lay.addWidget(holder, 0, Qt.AlignmentFlag.AlignTop)
    lay.addWidget(W.label(text, "strong" if strong else "", wrap=True), 1)
    return row


def _numbered(n: int, text: str) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(14)
    num = W.label(str(n), "strong")
    W.set_tone(num, "accent")
    num.setFixedWidth(16)
    num.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    lay.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
    lay.addWidget(W.label(text, wrap=True), 1)
    return row


class Onboarding(W.Window):
    finished = Signal()

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Set up Vayke"), (760, 640), (700, 600))
        self.bridge = ctx.bridge
        self._index = 0
        self._vendor = ctx.settings.vendor()
        self._loading = False

        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        # Layout margins are not mirrored by Qt: swap the sides right to left.
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        top.addWidget(W.label(tr("Set up Vayke"), "strong"))
        top.addStretch(1)
        self.dots = W.Dots(len(STEP_NAMES))
        top.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addSpacing(10)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 60

        self.stack = SG.FadeStack()
        root.addWidget(self.stack, 1)
        for build in (self._build_welcome, self._build_disclosure, self._build_model, self._build_consent,
                      self._build_voice, self._build_try):
            self.stack.addWidget(build())

        bar = QHBoxLayout()
        bar.setContentsMargins(40, 10, 40, 24)
        bar.setSpacing(6)
        self.back = W.button(tr("Back"), "ghost")  # tr: goes to the previous step of setup
        self.gate_hint = W.label("", "caption")
        self.decline = W.button(tr("Not now"), "secondary")  # tr: declines the mouse-and-keyboard consent for now
        self.next = W.button(tr("Next"), "primary")
        self.next.setMinimumWidth(124)
        bar.addWidget(self.back)
        bar.addStretch(1)
        bar.addWidget(self.gate_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addSpacing(8)
        bar.addWidget(self.decline)
        bar.addWidget(self.next)
        root.addLayout(bar)

        self.back.clicked.connect(self.go_back)
        self.next.clicked.connect(self.go_next)
        self.decline.clicked.connect(self.decline_consent)
        self.bridge.keyCheckResult.connect(self._on_key_result)
        self.bridge.modelsResult.connect(self._on_models)

        self.apply_theme()
        self.refresh()
        self._show_step(0)
        W.register_window(ctx, self)

    # ------------------------------------------------------------------ pages
    def _build_welcome(self) -> QWidget:
        page, lay = _page(tr("Welcome to Vayke"))
        lay.insertWidget(0, W.Mark(60))
        lay.insertSpacing(1, 10)
        lay.addWidget(W.label(
            tr("Talk to your PC the way you would to a person. Vayke listens, sees your screen and does what you ask "
               "while you watch."), "lead", wrap=True))
        lay.addSpacing(18)
        well, wl = W.card(20, 12)
        wl.addWidget(W.label(tr("The next minute"), "section"))  # tr: heading over the three setup steps ahead
        wl.addSpacing(2)
        wl.addWidget(_numbered(1, tr("See exactly what leaves your computer.")))
        wl.addWidget(_numbered(2, tr("Add your key, or try the demo with no key.")))
        wl.addWidget(_numbered(3, tr("Say what Vayke may do, then watch a practice run.")))
        lay.addWidget(well)
        lay.addSpacing(14)
        # The language of these screens: a quiet row, each language named in its own language.
        lang = QHBoxLayout()
        lang.setContentsMargins(0, 0, 0, 0)
        lang.setSpacing(12)
        self.ui_language = W.Combo()
        self.ui_language.setAccessibleName(tr("Language"))
        lang.addWidget(W.label(tr("Language"), "muted"), 0, Qt.AlignmentFlag.AlignVCenter)  # tr: the language of Vayke's screens
        lang.addWidget(self.ui_language, 0, Qt.AlignmentFlag.AlignVCenter)
        lang.addStretch(1)
        lay.addLayout(lang)
        self.ui_language.currentIndexChanged.connect(lambda _i: self._on_language(self.ui_language.data()))
        lay.addStretch(1)
        stop = QHBoxLayout()
        stop.setContentsMargins(0, 0, 0, 6)
        stop.setSpacing(12)
        stop.addWidget(W.KeyCaps([W.key_label("escape"), W.key_label("escape")]), 0, Qt.AlignmentFlag.AlignVCenter)
        stop.addWidget(W.label(tr("Pressing Esc twice stops Vayke at any time."), "muted", wrap=True), 1)
        lay.addLayout(stop)
        return page

    def _build_disclosure(self) -> QWidget:
        page, lay = _page(tr("What leaves your computer"))
        frame, c = W.card(20, 16)
        sentences = W.disclosure_points()
        self.disclosure_labels = []
        glyphs = (("info", "accent"), ("shield", "ok"), ("shield", "ok"))
        for i, sentence in enumerate(sentences):
            glyph, tone = glyphs[min(i, len(glyphs) - 1)]
            c.addWidget(_bullet(glyph, tone, sentence))
            self.disclosure_labels.append(sentence)
        lay.addWidget(frame)
        lay.addSpacing(4)
        lay.addWidget(W.label(
            tr("You choose the service in the next step. One that runs on your PC keeps everything on it."),
            "muted", wrap=True))
        lay.addSpacing(12)
        self.accept = W.CheckBox(tr("I understand what Vayke sends while it works"))
        self.accept.toggled.connect(self._on_accept)
        lay.addWidget(self.accept)
        lay.addStretch(1)
        return page

    def _build_model(self) -> QWidget:
        page, lay = _page(tr("Your key"), tr("Vayke uses your own key to see your screen and talk with you. "
                                             "Google comes first because one key covers everything."))
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(12)
        grid.setColumnMinimumWidth(0, 78)  # a minimum: the column grows with longer labels
        grid.setColumnStretch(1, 1)

        self.provider = W.Combo()
        self.provider.setAccessibleName(tr("Service"))
        self.provider_note = W.label("", "muted", wrap=True)
        pcol = QVBoxLayout()
        pcol.setSpacing(6)
        pcol.addWidget(self.provider)
        pcol.addWidget(self.provider_note)
        self.open_models_link = W.LinkButton(tr("Which open model should I use?"))  # tr: opens the guide to free, open models
        pcol.addWidget(self.open_models_link, 0, Qt.AlignmentFlag.AlignLeft)
        self._guide = None
        grid.addWidget(self._field_label(tr("Service")), 0, 0, Qt.AlignmentFlag.AlignTop)  # tr: field label: the AI service
        grid.addLayout(pcol, 0, 1)

        self.model = W.ModelPicker()
        self.model_label = self._field_label(tr("Model"))  # tr: field label: the AI model
        grid.addWidget(self.model_label, 1, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.model, 1, 1)

        self.base_url = W.GlassLineEdit()
        self.base_url.setAccessibleName(tr("Address"))
        self.base_url_label = self._field_label(tr("Address"))  # tr: field label: the web address of a local service
        grid.addWidget(self.base_url_label, 2, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.base_url, 2, 1)

        self.key = W.KeyField(self.ctx, save_button=False)
        self.key_label = self._field_label(tr("Key"))  # tr: field label: an API key
        grid.addWidget(self.key_label, 3, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.key, 3, 1)
        lay.addLayout(grid)
        lay.addStretch(1)

        demo = QHBoxLayout()
        demo.setContentsMargins(0, 0, 0, 6)
        demo.setSpacing(10)
        self.demo_link = W.LinkButton(tr("Try the demo first, no key needed"))
        self.demo_note = W.label(tr("A scripted tour. You can add a key later in Settings."), "caption", wrap=True)
        demo.addWidget(self.demo_link, 0, Qt.AlignmentFlag.AlignVCenter)
        demo.addWidget(self.demo_note, 1)
        lay.addLayout(demo)

        self.provider.currentIndexChanged.connect(lambda _i: self._on_provider(self.provider.data()))
        self.model.changed.connect(self._on_model)
        self.model.refreshRequested.connect(self._request_models)
        self.base_url.editingFinished.connect(self._on_base_url)
        self.key.testRequested.connect(self._test)
        self.key.changed.connect(self._update_nav)
        self.key.edited.connect(self._update_nav)
        self.demo_link.clicked.connect(self.use_demo)
        self.open_models_link.clicked.connect(self.open_models_guide)
        return page

    def _field_label(self, text: str) -> QWidget:
        lab = W.label(text, "muted")
        lab.setContentsMargins(0, 11, 0, 0)
        return lab

    def _build_consent(self) -> QWidget:
        page, lay = _page(tr("Listening and acting"), tr("Vayke needs two things to help the way a person would. "
                                                         "You can change both later in Settings."))
        frame, c = W.card(20, 16)
        for glyph, text in CONSENT_POINTS:
            c.addWidget(_bullet(glyph, "accent", tr(text)))
        lay.addWidget(frame)
        lay.addSpacing(4)
        self.consent_note = W.label("", "muted", wrap=True)
        lay.addWidget(self.consent_note)
        lay.addStretch(1)
        return page

    def _build_voice(self) -> QWidget:
        page, lay = _page(tr("Talk to it"), "")
        self.voice_lead = W.label("", "lead", wrap=True)
        lay.addWidget(self.voice_lead)
        lay.addSpacing(8)
        frame, c = W.card(20, 14)
        self.talk = W.ShortcutField(self.ctx.settings.hotkey_talk, tr("Talk shortcut"))
        self.talk.changed.connect(self._on_talk_changed)
        self.talk_row = W.setting_row(tr("Start or end a conversation"), tr("Click the shortcut to change it."),
                                      self.talk)
        c.addWidget(self.talk_row)
        c.addWidget(W.separator())
        self.mic_status = W.StatusLine()
        self.stt_status = W.StatusLine()
        c.addWidget(self.mic_status)
        c.addWidget(self.stt_status)
        c.addWidget(W.separator())
        self.speak = W.Toggle(self.ctx.settings.tts_enabled, tr("Spoken replies"))
        self.speak.toggled.connect(self._on_speak)
        c.addWidget(W.setting_row(tr("Spoken replies"), tr("Vayke says short answers out loud."), self.speak))
        lay.addWidget(frame)
        self.panel_hint = W.label("", "muted", wrap=True)
        lay.addWidget(self.panel_hint)
        lay.addStretch(1)
        return page

    def _build_try(self) -> QWidget:
        page, lay = _page(tr("See it work"))
        frame, c = W.card(20, 10)
        row = QHBoxLayout()
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(W.label(tr("Watch a practice run"), "strong", wrap=True))
        words.addWidget(W.label(tr("The orb moves around your screen and shows what it would do. "
                                   "Nothing is clicked."), "muted", wrap=True))
        row.addLayout(words, 1)
        self.demo_button = W.button(tr("Show me a practice run"))
        self.demo_button.clicked.connect(self.bridge.demoRequested)
        row.addWidget(self.demo_button, 0, Qt.AlignmentFlag.AlignVCenter)
        c.addLayout(row)
        lay.addWidget(frame)
        lay.addSpacing(14)
        lay.addWidget(W.label(tr("How should Vayke start out?"), "heading", wrap=True))
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_cards: dict[str, W.RadioCard] = {}
        choices = (
            ("background", W.mode_label("background"), W.mode_description("background"),
             tr("Recommended")),  # tr: a small badge on the suggested choice: keep it short
            ("drive", W.mode_label("drive"), tr("Moves your mouse and types like a person. Choosing this allows "
                                                "it; move the mouse to take over."), ""),
            ("dry-run", W.mode_label("dry-run"), W.mode_description("dry-run"), ""),
        )
        for value, title, desc, badge in choices:
            cardw = W.RadioCard(value, title, desc, badge)
            self.mode_group.addButton(cardw)
            self.mode_cards[value] = cardw
            lay.addWidget(cardw)
        lay.addWidget(W.label(tr("You can change this any time from the panel."), "caption", wrap=True))
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------ state from settings
    def refresh(self) -> None:
        """Follow settings without disturbing what the user is in the middle of:
        a half-typed key, a running test and the mode picked on the last step
        all survive a ``settingsChanged``."""
        s = self.ctx.settings
        self._loading = True
        self._load_language()
        self.accept.setChecked(s.disclosure_accepted)
        rows = [(info.id, W.provider_label(info)) for info in W.catalog()]
        if s.vendor() not in [r[0] for r in rows] and not W.is_demo(s.vendor()):
            rows.append((s.vendor(), s.vendor()))
        self.provider.set_items(rows, "demo" if W.is_demo(s.vendor()) else s.vendor())
        self._loading = False
        self._on_provider(self.provider.data(), from_settings=True)
        if not self.talk.is_capturing():
            self.talk.set_value(s.hotkey_talk)
        self.speak.set_checked(s.tts_enabled)
        live = s.interaction != "push"
        talk = W.display_combo(s.hotkey_talk) if s.hotkey_talk else ""
        if live:
            self.voice_lead.setText(
                tr("Press {keys} or click the orb, then just talk. Press it again to end, or stop talking and the "
                   "conversation ends by itself after a quiet minute. You can always type instead.",
                   keys=talk)  # tr: {keys} is a shortcut such as Ctrl+Win
                if talk else tr("Click the orb, then just talk. You can always type instead."))
            self.talk_row.title_label.setText(tr("Start or end a conversation"))
        else:
            self.voice_lead.setText(tr("Hold the shortcut, say what you want, and let go. You can always type instead."))
            self.talk_row.title_label.setText(tr("Hold to talk"))
        if STEP_NAMES[self._index] == "voice":
            self.refresh_voice_status()  # looks for a microphone, so only while that step shows
        panel = W.display_combo(s.hotkey_panel) if s.hotkey_panel else ""
        self.panel_hint.setText(
            tr("{keys} opens the ask panel from anywhere. Both shortcuts can be changed later in Settings.",
               keys=panel)  # tr: {keys} is a shortcut such as Ctrl+Alt+Space
            if panel else tr("The ask panel opens from the tray icon."))
        self.consent_note.setText(
            tr("You have allowed this.") if (s.drive_allowed and s.drive_fallback == "always")
            else tr("Not now keeps your mouse and keyboard yours: Vayke asks each time it needs them. "
                    "You can change this in Settings > Safety."))  # tr: "Not now" is the button; Settings > Safety is a page
        if self.mode_group.checkedButton() is None:
            self._load_mode_choice()
        self._update_nav()

    def _load_mode_choice(self) -> None:
        start = self.ctx.settings.mode if self.ctx.settings.mode in self.mode_cards else "background"
        self.mode_cards[start].setChecked(True)

    def refresh_voice_status(self) -> None:
        ok, message = W.mic_status_safe()
        if ok is None:
            self.mic_status.set("info", message)
        else:
            self.mic_status.set("ok" if ok else "warn",
                                message or (tr("Microphone found.") if ok else tr("No microphone found.")))
        usable, sentence = W.stt_status_safe(self.ctx.settings, self.ctx.secrets)
        if self.ctx.settings.interaction != "push":
            self.stt_status.set("", "")  # a conversation hears you through the key from the last step
        elif usable is None:
            self.stt_status.set("info", sentence)
        else:
            self.stt_status.set("ok" if usable else "warn", sentence)

    def _load_language(self) -> None:
        """The language row follows ``settings.ui_language`` (signals quiet)."""
        value = str(getattr(self.ctx.settings, "ui_language", "system") or "system")
        rows = [("system", tr("Follow Windows"))] + i18n.available()  # tr: use the language Windows is in
        if value not in [code for code, _name in rows]:
            rows.append((value, value))  # e.g. a pseudo-language while checking layouts
        self.ui_language.set_items(rows, value)

    def _on_language(self, code: str) -> None:
        """Show Vayke's screens in another language. The tray rebuilds this
        window on the same step once ``languageChanged`` has been handled."""
        if self._loading or not code or code == self.ctx.settings.ui_language:
            return
        self.ctx.settings.ui_language = code
        self.bridge.settingsSaved.emit()
        i18n.apply_settings(self.ctx.settings)

    def restart(self) -> None:
        """Start again from the first step (reopened from the tray)."""
        self.refresh()
        self._load_mode_choice()
        self._show_step(0)

    # ------------------------------------------------------------------ model step
    def vendor(self) -> str:
        return self._vendor

    def _on_provider(self, vendor: str, from_settings: bool = False) -> None:
        if self._loading or not vendor:
            return
        s = self.ctx.settings
        info = W.provider_info(vendor)
        same = vendor == self._vendor and self.key.info is info
        self._vendor = vendor
        note = W.provider_note(info)
        self.provider_note.setText(note)
        self.provider_note.setVisible(bool(note))
        self.open_models_link.setVisible(vendor in OPEN_MODEL_ROUTES)
        current = s.model() if s.vendor() == vendor or (W.is_demo(vendor) and W.is_demo(s.vendor())) else ""
        if not current and info is not None:
            current = info.default_model or (info.models[0] if info.models else "")
        if not same:
            self.model.set_models(info.models if info else (), current)
        elif not self.model.combo.hasFocus() and self.model.text() != current:
            self.model.set_models(self.model.models(), current)
        demo = W.is_demo(vendor)
        # The recommended service picks its own model; the choice shows only for another service.
        show_model = not demo and vendor != RECOMMENDED_VENDOR
        self.model.setVisible(show_model)
        self.model_label.setVisible(show_model)
        show_url = vendor in W.BASE_URL_VENDORS
        self.base_url.setVisible(show_url)
        self.base_url_label.setVisible(show_url)
        if show_url and not self.base_url.hasFocus():
            self.base_url.setPlaceholderText(W.BASE_URL_VENDORS[vendor])
            self.base_url.setText(s.base_urls.get(vendor, ""))
        if not same:
            self.key.set_provider(info)  # this clears a typed key, so only when the provider really changed
        self.key_label.setText(tr("Key") if (info is None or info.key_name) else "")
        self.key_label.setVisible(bool(info is None or info.key_name))
        self.demo_link.setVisible(not demo)
        self.demo_note.setText(tr("A scripted tour. You can add a key later in Settings.") if not demo
                               else tr("Nothing here needs a key. You can add one later in Settings."))
        if not from_settings:
            self._write_provider()
        self._update_nav()

    def _on_model(self, _text: str) -> None:
        if not self._loading:
            self._write_provider()

    def _write_provider(self) -> None:
        model = "" if W.is_demo(self._vendor) else self.model.text()
        self.ctx.settings.provider = f"{self._vendor}:{model}"

    def _on_base_url(self) -> None:
        url = self.base_url.text().strip()
        urls = dict(self.ctx.settings.base_urls)
        if url:
            urls[self._vendor] = url
        else:
            urls.pop(self._vendor, None)
        if urls != self.ctx.settings.base_urls:
            self.ctx.settings.base_urls = urls
            self.bridge.settingsSaved.emit()

    def open_models_guide(self) -> None:
        """The guide to open models, for the service picked here."""
        import shiboken6

        from .open_models_guide import OpenModelsGuide

        if self._guide is None or not shiboken6.isValid(self._guide):
            self._guide = OpenModelsGuide(self.ctx, self._vendor)
        else:
            self._guide.set_route(self._vendor)
        self._guide.present()

    def use_demo(self) -> None:
        i = self.provider.findData("demo")
        if i >= 0:
            self.provider.setCurrentIndex(i)
        else:
            self._on_provider("demo")

    def _test(self, typed: str) -> None:
        self._write_provider()
        self.bridge.settingsSaved.emit()
        self.bridge.keyCheckRequested.emit(self._vendor, self.model.text(), typed)

    def _on_key_result(self, vendor: str, ok: bool, message: str) -> None:
        if vendor != self._vendor or not self.key.is_testing():
            return
        if ok and self.key.typed_key():
            self.key.save_typed()
        self.key.set_result(ok, tr(message))  # the sentence comes from the controller's key check, in English
        self._update_nav()

    def _request_models(self) -> None:
        self.bridge.modelsRequested.emit(self._vendor, self.key.typed_key())

    def _on_models(self, vendor: str, models: list) -> None:
        if vendor != self._vendor:
            return
        self._loading = True
        self.model.set_models([str(m) for m in models] or self.model.models())
        self._loading = False

    # ------------------------------------------------------------------ consent step
    def allow_consent(self) -> None:
        """Listening while a conversation is on, and the mouse and keyboard when needed."""
        s = self.ctx.settings
        s.drive_allowed = True
        s.drive_fallback = "always"
        self.bridge.settingsSaved.emit()

    def decline_consent(self) -> None:
        """Go on without it; the step can be revisited or changed in Settings."""
        if self._index == CONSENT_STEP:
            self._show_step(self._index + 1)

    # ------------------------------------------------------------------ voice step
    def _on_talk_changed(self, combo: str) -> None:
        self.ctx.settings.hotkey_talk = combo
        warning = W.shortcut_warning(combo)
        if combo == self.ctx.settings.hotkey_panel:
            warning = tr("This is also the shortcut that opens the panel. Pick a different one.")
        self.talk.set_hint(warning, "warn")
        self.bridge.settingsSaved.emit()

    def _on_speak(self, on: bool) -> None:
        self.ctx.settings.tts_enabled = bool(on)
        self.bridge.settingsSaved.emit()

    # ------------------------------------------------------------------ navigation
    def step(self) -> int:
        return self._index

    def step_name(self) -> str:
        return STEP_NAMES[self._index]

    def can_advance(self) -> bool:
        if self._index == DISCLOSURE_STEP:
            return self.accept.isChecked()
        if self._index == MODEL_STEP:
            return self.key.ready()
        return True

    def _on_accept(self, on: bool) -> None:
        if self._loading:
            return
        if bool(on) != self.ctx.settings.disclosure_accepted:
            self.ctx.settings.disclosure_accepted = bool(on)
            self.bridge.settingsSaved.emit()
        self._update_nav()

    def _update_nav(self) -> None:
        last = self._index == len(STEP_NAMES) - 1
        consent = self._index == CONSENT_STEP
        self.back.setVisible(self._index > 0)
        if self._index == 0:
            self.next.setText(tr("Get started"))
        elif consent:
            self.next.setText(tr("Allow"))  # tr: allows Vayke to use the mouse and keyboard
        elif last:
            self.next.setText(tr("Finish"))  # tr: ends setup
        else:
            self.next.setText(tr("Next"))
        self.decline.setVisible(consent)
        ok = self.can_advance()
        self.next.setEnabled(ok)
        hint = ""
        if not ok and self._index == DISCLOSURE_STEP:
            hint = tr("Tick the box to continue")
        elif not ok and self._index == MODEL_STEP:
            hint = tr("Paste a key, or try the demo")
        self.gate_hint.setText(hint)
        self.gate_hint.setVisible(bool(hint))
        self.dots.set_current(self._index)
        where = tr("Step {n} of {total}", n=self._index + 1, total=len(STEP_NAMES))
        self.dots.setAccessibleName(where)
        self.dots.setToolTip(where)

    def _show_step(self, index: int) -> None:
        index = max(0, min(len(STEP_NAMES) - 1, index))
        self.stack.direction = 1 if index >= self._index else -1
        self._index = index
        self.stack.setCurrentIndex(self._index)
        if STEP_NAMES[self._index] == "voice":
            self.refresh_voice_status()
        self._update_nav()

    def _leave_step(self) -> None:
        """Save what the current step decided."""
        if self._index == DISCLOSURE_STEP and self.accept.isChecked():
            self.ctx.settings.disclosure_accepted = True
            self.bridge.settingsSaved.emit()
        elif self._index == MODEL_STEP:
            if self.key.typed_key():
                self.key.save_typed()
            self._write_provider()
            self._on_base_url()
            self.bridge.settingsSaved.emit()
        elif self._index == CONSENT_STEP:
            self.allow_consent()

    def go_next(self) -> None:
        if not self.can_advance():
            self._update_nav()
            return
        self._leave_step()
        if self._index == len(STEP_NAMES) - 1:
            self.finish()
        else:
            self._show_step(self._index + 1)

    def go_back(self) -> None:
        if self._index == MODEL_STEP:
            self._write_provider()
        self._show_step(self._index - 1)

    def go_to(self, index: int, *, allow: bool = False) -> bool:
        """Jump forward only through steps whose gate is satisfied (tests, demo).
        The consent step is passed with "Not now" unless ``allow``."""
        while self._index < index:
            before = self._index
            if self._index == CONSENT_STEP and not allow:
                self.decline_consent()
            else:
                self.go_next()
            if self._index == before:
                return False
        if index < self._index:
            self._show_step(index)
        return True

    def selected_mode(self) -> str:
        for value, cardw in self.mode_cards.items():
            if cardw.isChecked():
                return value
        return "background"

    def finish(self) -> None:
        s = self.ctx.settings
        mode = self.selected_mode()
        s.mode = mode
        if mode == "drive":
            s.drive_allowed = True  # choosing "Use my mouse" here is the consent, as the card says
        s.disclosure_accepted = True
        s.onboarded = True
        self.bridge.settingsSaved.emit()
        self.bridge.modeSelected.emit(mode)
        self.finished.emit()
        self.close()
        self.bridge.showPanelRequested.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.talk.is_capturing():
            return
        super().keyPressEvent(event)
