"""Setup: eight short steps from install to a first conversation, on one pane
of thick glass. It is the same for a download and a copy from GitHub.

1. Language        Voxling's screens in one of its five languages, first
2. Welcome         what Voxling is, and a practice run that needs no key
3. What leaves your computer   the disclosure, with an explicit "I understand"
4. Your key        a free Google key in four numbered steps, a paste box that
                   notices a key on the clipboard, a test with help for what
                   usually goes wrong; other services behind "Other options"
5. Sound           "say something" with a level meter, a test sentence, the shortcut
6. How Voxling helps how it starts (In the background, Practice or Show me how),
                   the mouse and the camera, one sentence each
7. Memory          may the AI use saved preferences and recent conversations,
                   and where history is kept on this PC
8. Ready           where the orb is, how to talk and stop, three things to say

Closing the window early is fine: it reopens from the tray menu, and
Settings > About has "Show me around again". The key goes only to the
secret store (Windows Credential Manager), through ``KeyField``.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent, QPainter
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ..core import branding
from . import first_run as FR
from . import glass, i18n, theme
from . import shell_glass as SG
from . import widgets as W
from .bridge import AppContext
from .help_window import FIRST_THINGS
from .i18n import N_, tr

STEP_NAMES: tuple[str, ...] = ("language", "welcome", "disclosure", "model", "voice", "acting", "memory", "try")
RECOMMENDED_VENDOR = "gemini"  # Google: one key does everything
OPEN_MODEL_ROUTES = ("ollama", "lmstudio", "groq")  # services with free, open models: the guide helps pick one
LANGUAGE_STEP = 0
WELCOME_STEP = 1
DISCLOSURE_STEP = 2
MODEL_STEP = 3
VOICE_STEP = 4
ACTING_STEP = 5
CONSENT_STEP = ACTING_STEP  # the mouse question is asked on "How Voxling helps"
MEMORY_STEP = 6
TRY_STEP = 7
PRACTICE_RETURN_MS = 90_000  # setup comes back after a practice run, even if no end is heard

# The languages, named in the interface language under their own name.
LANGUAGE_NAMES: dict[str, str] = {
    "en": N_("English"),  # tr: the name of the language, in your language
    "ar": N_("Arabic"),  # tr: the name of the language, in your language
    "es": N_("Spanish"),  # tr: the name of the language, in your language
    "fr": N_("French"),  # tr: the name of the language, in your language
    "nl": N_("Dutch"),  # tr: the name of the language, in your language
}

# English (marked for translation); shown through tr().
CONSENT_POINTS: tuple[tuple[str, str], ...] = (
    ("mic", N_("Voxling listens only while a conversation is on. You start one with the shortcut or a click on the "
               "orb, and it ends after a quiet minute.")),
    ("cursor", N_("When a job needs it, Voxling uses your mouse and keyboard, the way a person at your PC would. "
                  "Move the mouse and it stops at once.")),
    ("shield", N_("It asks before anything risky: sending, deleting, paying or typing a password.")),
)

# How Voxling starts out, in the order setup offers them; the first is suggested.
# "Use my mouse" is not offered here: the mouse switch below the cards gives
# the same permission, and the panel and Settings still offer the mode.
MODE_CHOICES: tuple[str, ...] = ("background", "dry-run", "guide")
# One short line each, for a first choice (the panel and Settings keep their own lines).
SETUP_MODE_LINES: dict[str, str] = {
    "background": N_("Does it for you, and asks before risky steps."),  # tr: setup, under "In the background"
    "dry-run": N_("Shows what it would do and changes nothing."),  # tr: setup, under "Practice"
    "guide": N_("Points the way, and you click."),  # tr: setup, under "Show me how"
}

GOOGLE_STEPS: tuple[str, ...] = (
    N_("Open Google AI Studio."),  # tr: Google AI Studio is the name of Google's page; keep it
    N_("Sign in with your Google account."),
    N_('Click "Create API key". Google may ask you to pick or make a project first: any name is fine.'),  # tr: "Create API key" is the button's name on Google's page; write it as Google shows it in your language
    N_("Copy the key, then paste it below."),
)

# What a Google key costs, and what Google does with what it is sent (https://aistudio.google.com/docs/pricing).
GOOGLE_MONEY = N_("A free key costs nothing. If you turn on billing for it, you pay Google for every conversation and job, "
                  "and Google no longer uses what Voxling sends to improve its products.")
# What a key test can say that means the key cannot be used now (not "no connection" or "could not check").
REFUSED = ("key", "billing", "region")


def _page(title: str, lead: str = "") -> tuple[QWidget, QVBoxLayout]:
    """A step: its words in a scroll area, so long languages and large text still fit."""
    inner = QWidget()
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(44, 6, 44, 6)
    lay.setSpacing(11)
    title_label = W.label(title, "display", wrap=True)
    lay.addWidget(title_label)
    inner.title_label = title_label  # type: ignore[attr-defined]
    lead_label = W.label(lead, "lead", wrap=True)
    lay.addWidget(lead_label)
    lead_label.setVisible(bool(lead))
    inner.lead_label = lead_label  # type: ignore[attr-defined]
    area = W.scroll_area(inner)
    area.inner = inner  # type: ignore[attr-defined]
    return area, lay


def _roomy(label: QLabel) -> QLabel:
    """Room at the end of a right-to-left line: Qt keeps the space a line wraps at, at the start of that
    line, and a full line then loses its last letter."""
    if label.layoutDirection() == Qt.LayoutDirection.RightToLeft:
        label.setContentsMargins(8, 0, 0, 0)
    return label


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


def _numbered(n: int, text: str, extra: QWidget | None = None) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(14)
    num = W.label(str(n), "strong")
    W.set_tone(num, "accent")
    num.setFixedWidth(16)
    num.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    lay.addWidget(num, 0, Qt.AlignmentFlag.AlignVCenter if extra is not None else Qt.AlignmentFlag.AlignTop)
    words = W.label(text, wrap=True)
    lay.addWidget(words, 1, Qt.AlignmentFlag.AlignVCenter if extra is not None else Qt.AlignmentFlag.AlignTop)
    if extra is not None:
        lay.addWidget(extra, 0, Qt.AlignmentFlag.AlignVCenter)
    row.words = words  # type: ignore[attr-defined]
    return row


class _GridCard(W.RadioCard):
    """A choice card in a grid: every card in ``peers`` takes the height of the tallest,
    so the rows line up whatever each one says."""

    def __init__(self, value: str, title: str, description: str, badge: str = "", *, peers: list):
        super().__init__(value, title, description, badge)
        self.peers = peers
        peers.append(self)

    def own_height(self, width: int) -> int:
        return super().heightForWidth(width)

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return max(p.own_height(width) for p in self.peers)


class OrbScene(QWidget):
    """The bottom of a screen with the orb resting above the taskbar: where to find Voxling."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(176, 112)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = SG.is_dark()
        screen = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        glass.paint_inner(p, screen, theme.R_CARD - 6, dark=dark, strength=0.9)
        bar = QRectF(screen.left() + 1, screen.bottom() - 17, screen.width() - 2, 16)
        p.save()
        p.setClipPath(glass.squircle(screen, theme.R_CARD - 6))
        glass.paint_inner(p, bar, 0, dark=dark, strength=1.5)
        p.restore()
        # a few quiet lines of "the user's work" above
        line = SG.ink("muted")
        line.setAlphaF(0.22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(line)
        for i, w in enumerate((0.62, 0.48, 0.55)):
            r = QRectF(screen.left() + 16, screen.top() + 14 + i * 11, screen.width() * w, 5)
            p.drawRoundedRect(i18n.mirror_rect(r, self.width(), self.isRightToLeft()), 2.5, 2.5)
        dpr = float(self.devicePixelRatioF()) or 1.0
        size = 42
        pm = SG.orb_pixmap(size, dpr, dark, "listening")
        c = QPointF(screen.center().x(), bar.top() - 4 - size / 2.0 + 6)
        p.drawPixmap(QPointF(c.x() - size / 2.0, c.y() - size / 2.0), pm)


class Onboarding(W.Window):
    finished = Signal()

    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Set up Voxling"), (760, 640), (700, 600))
        self.bridge = ctx.bridge
        self._index = 0
        self._vendor = ctx.settings.vendor()
        self._loading = False
        self._practicing = False
        self._others_open = False
        # A Voxling subscription: the key step asks only for the Voxling key and names no service
        # (core.branding). On by itself when a Voxling key is saved.
        self._voxling = branding.is_subscriber(ctx)
        self._key_problem = ""
        self._mode_pick = ""  # the mode picked on "How Voxling helps" (kept across a settings echo)
        self._kept_mode = ""  # a saved mode setup does not offer ("Use my mouse"), kept unless another is picked

        root = QVBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        top = QHBoxLayout()
        # Layout margins are not mirrored by Qt: swap the sides right to left.
        top.setContentsMargins(*((12, 14, 24, 0) if self.isRightToLeft() else (24, 14, 12, 0)))
        top.setSpacing(10)
        top.addWidget(W.Mark(22))
        top.addWidget(W.label(tr("Set up Voxling"), "strong"))
        top.addStretch(1)
        self.dots = W.Dots(len(STEP_NAMES))
        top.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addSpacing(10)
        top.addWidget(self.caption_buttons(minimise=False))
        root.addLayout(top)
        self.header_height = 60

        self.stack = SG.FadeStack()
        root.addWidget(self.stack, 1)
        self.pages: list[QWidget] = []
        for build in (self._build_language, self._build_welcome, self._build_disclosure, self._build_model,
                      self._build_voice, self._build_acting, self._build_memory, self._build_try):
            page = build()
            self.pages.append(page)
            self.stack.addWidget(page)

        bar = QHBoxLayout()
        bar.setContentsMargins(40, 8, 40, 22)
        bar.setSpacing(6)
        self.back = W.button(tr("Back"), "ghost")  # tr: goes to the previous step of setup
        self.gate_hint = W.label("", "caption")
        self.next = W.button(tr("Next"), "primary")
        self.next.setMinimumWidth(124)
        bar.addWidget(self.back)
        bar.addSpacing(8)
        bar.addWidget(self.footer_links)
        bar.addStretch(1)
        bar.addWidget(self.gate_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addSpacing(8)
        bar.addWidget(self.next)
        self.nav = QWidget()
        self.nav.setLayout(bar)
        root.addWidget(self.nav)

        # Asked in the footer's place when Next is pressed with a key the service has just refused.
        self.no_key = QWidget()
        ask = QHBoxLayout(self.no_key)
        ask.setContentsMargins(44, 8, 40, 22)
        ask.setSpacing(10)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.no_key_question = W.label(tr("Continue without a working key?"), "strong", wrap=True)
        words.addWidget(self.no_key_question)
        words.addWidget(_roomy(W.label(
            tr("Voxling cannot hear you or see your screen until you add one in Settings > Your key."), "caption", wrap=True)))
        ask.addLayout(words, 1)
        self.no_key_go = W.button(tr("Continue anyway"), "secondary")  # tr: button: goes on with setup without a key that works
        self.no_key_back = W.button(tr("Back to the key"), "primary")  # tr: button: stays on the step where the key is pasted
        ask.addWidget(self.no_key_go)
        ask.addWidget(self.no_key_back)
        self.no_key.setVisible(False)
        root.addWidget(self.no_key)
        self.no_key_go.clicked.connect(self._continue_without_key)
        self.no_key_back.clicked.connect(self._back_to_key)

        self.back.clicked.connect(self.go_back)
        self.next.clicked.connect(self.go_next)
        self.bridge.keyCheckResult.connect(self._on_key_result)
        self.bridge.modelsResult.connect(self._on_models)
        self.bridge.taskChanged.connect(self._on_task)

        self._practice_timer = QTimer(self)
        self._practice_timer.setSingleShot(True)
        self._practice_timer.setInterval(PRACTICE_RETURN_MS)
        self._practice_timer.timeout.connect(self._back_from_practice)

        self.apply_theme()
        self.refresh()
        self._load_permissions()
        self._load_memory_choice()
        self._show_step(0)
        W.register_window(ctx, self)

    # ------------------------------------------------------------------ pages
    def _build_language(self) -> QWidget:
        page, lay = _page(tr("Choose your language"),
                          tr("Voxling's screens will be in this language. You can talk to Voxling in any language."))
        page.inner.layout().insertWidget(0, W.Mark(52), 0, Qt.AlignmentFlag.AlignLeading)
        page.inner.layout().insertSpacing(1, 6)
        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.language_group = QButtonGroup(self)
        self.language_group.setExclusive(True)
        self.language_cards: dict[str, W.RadioCard] = {}
        rows = [("system", tr("Follow Windows"), "")] + [  # tr: use the language Windows is in
            (code, name, tr(LANGUAGE_NAMES.get(code, name))) for code, name in i18n.available()]
        peers: list[W.RadioCard] = []
        for i, (code, title, desc) in enumerate(rows):
            # Each language under its own name, with its name in the current language below
            # (left out where the two are the same).
            card = _GridCard(code, title, "" if desc == title else desc, peers=peers)
            card.clicked.connect(lambda _=False, c=code: self._on_language(c))
            self.language_group.addButton(card)
            self.language_cards[code] = card
            grid.addWidget(card, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addStretch(1)
        return page

    def _build_welcome(self) -> QWidget:
        page, lay = _page(tr("Welcome to Voxling"), tr(
            "Talk to your PC the way you would to a person. Voxling listens, sees your screen and does what you ask "
            "while you watch."))
        frame, c = W.card(20, 10)
        row = QHBoxLayout()
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(W.label(tr("See it first, no key needed"), "strong", wrap=True))
        words.addWidget(W.label(tr("A short practice run: the orb moves around your screen and shows what it would "
                                   "do. Nothing is clicked and nothing leaves this PC."), "muted", wrap=True))
        row.addLayout(words, 1)
        self.demo_button = W.button(tr("Try it without a key"))
        self.demo_button.clicked.connect(self.practice)
        row.addWidget(self.demo_button, 0, Qt.AlignmentFlag.AlignVCenter)
        c.addLayout(row)
        self.practice_status = W.StatusLine()
        c.addWidget(self.practice_status)
        lay.addWidget(frame)
        lay.addSpacing(4)
        lay.addWidget(W.label(tr("Setting up takes about two minutes"), "section", wrap=True))  # tr: heading over the setup steps ahead
        ahead = QGridLayout()
        ahead.setContentsMargins(0, 0, 0, 0)
        ahead.setHorizontalSpacing(18)
        ahead.setVerticalSpacing(8)
        for i, text in enumerate((tr("See what Voxling sends, and where."),
                                  tr("Paste your Voxling key, or get a free key from Google, with help at each step."),
                                  tr("Check that Voxling can hear you."),
                                  tr("Choose how Voxling helps, then say your first request.")), 1):
            ahead.addWidget(_numbered(i, text), (i - 1) // 2, (i - 1) % 2)
        ahead.setColumnStretch(0, 1)
        ahead.setColumnStretch(1, 1)
        lay.addLayout(ahead)
        lay.addStretch(1)
        stop = QHBoxLayout()
        stop.setContentsMargins(0, 0, 0, 6)
        stop.setSpacing(12)
        stop.addWidget(W.KeyCaps([W.key_label("escape"), W.key_label("escape")]), 0, Qt.AlignmentFlag.AlignVCenter)
        stop.addWidget(W.label(tr("Pressing Esc twice stops Voxling at any time."), "muted", wrap=True), 1)
        lay.addLayout(stop)
        return page

    def _build_disclosure(self) -> QWidget:
        page, lay = _page(tr("What leaves your computer"))
        frame, c = W.card(20, 16)
        sentences = W.disclosure_points(branding.is_subscriber(self.ctx))
        self.disclosure_labels = []
        # What is sent and what a free key means, then the two promises.
        glyphs = (("info", "accent"),) * (len(sentences) - 2) + (("shield", "ok"),) * 2 if len(sentences) > 2 else \
            (("info", "accent"), ("shield", "ok"))
        for i, sentence in enumerate(sentences):
            glyph, tone = glyphs[i]
            c.addWidget(_bullet(glyph, tone, sentence))
            self.disclosure_labels.append(sentence)
        lay.addWidget(frame)
        lay.addSpacing(4)
        lay.addWidget(W.label(
            tr("You choose the service in the next step. One that runs on your PC keeps everything on it."),
            "muted", wrap=True))
        lay.addSpacing(12)
        self.accept = W.CheckBox(tr("I understand what Voxling sends while it works"))
        self.accept.toggled.connect(self._on_accept)
        lay.addWidget(self.accept)
        lay.addStretch(1)
        return page

    def _build_model(self) -> QWidget:
        page, lay = _page(tr("Connect Voxling to Google"), "")
        self.model_page = page

        # First: the key somebody who subscribed got by email. Nothing else to set up.
        self.voxling_card, vc = W.card(18, 8)
        vrow = QHBoxLayout()
        vrow.setSpacing(16)
        vwords = QVBoxLayout()
        vwords.setSpacing(3)
        vwords.addWidget(W.label(tr("Do you have a Voxling key?"), "strong", wrap=True))  # tr: on the key step of setup, for somebody who bought a Voxling plan
        vwords.addWidget(W.label(tr("It came by email with your subscription. Paste it, and there is nothing else to set "
                                    "up."), "muted", wrap=True))
        vrow.addLayout(vwords, 1)
        self.voxling_button = W.button(tr("Use my Voxling key"), "secondary")
        self.voxling_button.clicked.connect(lambda: self.use_voxling_key(True))
        vrow.addWidget(self.voxling_button, 0, Qt.AlignmentFlag.AlignVCenter)
        vc.addLayout(vrow)
        lay.addWidget(self.voxling_card)

        # The recommended way: four numbered steps on Google's page.
        self.google_steps, gs = W.card(18, 8)
        self.open_studio = W.button(tr("Open Google AI Studio"), "secondary")  # tr: Google AI Studio is the name of Google's page; keep it
        self.open_studio.setToolTip(FR.GOOGLE_KEY_URL)
        self.open_studio.clicked.connect(self.open_key_page)
        for i, text in enumerate(GOOGLE_STEPS, 1):
            gs.addWidget(_numbered(i, tr(text), self.open_studio if i == 1 else None))
        lay.addWidget(self.google_steps)
        self.money_note = _roomy(W.label(tr(GOOGLE_MONEY), "muted", wrap=True))
        lay.addWidget(self.money_note)

        # Other services and models on this PC: out of the way until asked for.
        self.others = QWidget()
        grid = QGridLayout(self.others)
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
        lay.addWidget(self.others)
        self.others.hide()

        # The key itself: pasted here, kept only in Windows Credential Manager.
        self.clip_notice = W.InlineNotice("info", tr("There is a key on your clipboard."),
                                          tr("Paste it here and Voxling checks it for you."),
                                          tr("Paste it"), closable=True)  # tr: a link that pastes the copied key
        self.clip_notice.actionClicked.connect(self.paste_key)
        self.clip_notice.dismissed.connect(lambda: self._show_clip_notice(False, dismissed=True))
        self._clip_dismissed = False
        lay.addWidget(self.clip_notice)
        krow = QHBoxLayout()
        krow.setSpacing(18)
        self.key = W.KeyField(self.ctx, save_button=False)
        self.key_label = self._field_label(tr("Key"))  # tr: field label: an API key
        self.key_label.setMinimumWidth(78)
        krow.addWidget(self.key_label, 0, Qt.AlignmentFlag.AlignTop)
        krow.addWidget(self.key, 1)
        lay.addLayout(krow)
        self.key_help = W.InlineNotice("warn", "", "", tr("Test again"), closable=False)
        self.key_help.actionClicked.connect(self._key_help_action)
        lay.addWidget(self.key_help)

        # The other ways on: in the footer beside Back, so they never scroll out of sight.
        self.footer_links = QWidget()
        links = QHBoxLayout(self.footer_links)
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(18)
        self.other_link = W.LinkButton(tr("Other options"))  # tr: shows the other services and models on this PC
        self.other_link.setToolTip(tr("Another service, or a model that runs on this PC"))
        self.demo_link = W.LinkButton(tr("Try without a key"))
        self.voxling_link = W.LinkButton(tr("Use my own key instead"))  # tr: a link back to the user's own AI key
        links.addWidget(self.other_link, 0, Qt.AlignmentFlag.AlignVCenter)
        links.addWidget(self.demo_link, 0, Qt.AlignmentFlag.AlignVCenter)
        links.addWidget(self.voxling_link, 0, Qt.AlignmentFlag.AlignVCenter)
        self.demo_note = W.label("", "caption", wrap=True)
        lay.addWidget(self.demo_note)
        lay.addStretch(1)

        self.provider.currentIndexChanged.connect(lambda _i: self._on_provider(self.provider.data()))
        self.model.changed.connect(self._on_model)
        self.model.refreshRequested.connect(self._request_models)
        self.base_url.editingFinished.connect(self._on_base_url)
        self.key.testRequested.connect(self._test)
        self.key.changed.connect(self._update_nav)
        self.key.changed.connect(self._refresh_key_parts)
        self.key.edited.connect(self._on_key_edited)
        self.demo_link.clicked.connect(self.use_demo)
        self.voxling_link.clicked.connect(lambda: self.use_voxling_key(not self._voxling))
        self.other_link.clicked.connect(self._on_other_link)
        self.open_models_link.clicked.connect(self.open_models_guide)
        return page

    def _field_label(self, text: str) -> QWidget:
        lab = W.label(text, "muted")
        lab.setContentsMargins(0, 11, 0, 0)
        return lab

    def _build_voice(self) -> QWidget:
        page, lay = _page(tr("Check your sound"),
                          tr('Click Start, then say something, such as "Hello, Voxling".'))  # tr: "Hello, Voxling" is an example of something to say
        frame, c = W.card(20, 12)
        mic_row = QHBoxLayout()
        mic_row.setSpacing(14)
        self.mic_button = W.button(tr("Start"), "secondary")  # tr: starts the microphone check
        self.mic_button.setToolTip(tr("Listen for a few seconds. Nothing is kept or sent."))
        self.mic_button.clicked.connect(self.start_mic_check)
        mic_row.addWidget(self.mic_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.meter = W.LevelBars(bars=18)
        self.meter.setFixedSize(18 * 5 + 2, 26)
        self.meter.setAccessibleName(tr("Microphone level"))
        mic_row.addWidget(self.meter, 0, Qt.AlignmentFlag.AlignVCenter)
        mic_col = QVBoxLayout()
        mic_col.setSpacing(4)
        self.mic_status = W.StatusLine()
        mic_col.addWidget(self.mic_status)
        self.mic_fix = W.LinkButton("")
        mic_col.addWidget(self.mic_fix, 0, Qt.AlignmentFlag.AlignLeading)
        mic_row.addLayout(mic_col, 1)
        c.addLayout(mic_row)
        self.stt_status = W.StatusLine()
        c.addWidget(self.stt_status)
        c.addWidget(W.separator())
        speak_box = QWidget()
        sb = QHBoxLayout(speak_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(10)
        self.speak_test = W.button(tr("Play a test"), "ghost")  # tr: says one sentence out loud to check the speakers
        self.speak_test.clicked.connect(self.play_test)
        self.speak = W.Toggle(self.ctx.settings.tts_enabled, tr("Spoken replies"))
        self.speak.toggled.connect(self._on_speak)
        sb.addWidget(self.speak_test)
        sb.addWidget(self.speak)
        c.addWidget(W.setting_row(tr("Spoken replies"), tr("Voxling says short answers out loud."), speak_box))
        c.addWidget(W.separator())
        self.talk = W.ShortcutField(self.ctx.settings.hotkey_talk, tr("Talk shortcut"))
        self.talk.changed.connect(self._on_talk_changed)
        self.talk_row = W.setting_row(tr("Start or end a conversation"), tr("Click the shortcut to change it."),
                                      self.talk)
        c.addWidget(self.talk_row)
        lay.addWidget(frame)
        lay.addSpacing(2)
        lay.addWidget(_bullet("mic", "accent", tr(CONSENT_POINTS[0][1])))
        lay.addStretch(1)

        self.mic_check = FR.MicCheck(self)
        self.mic_check.level.connect(self.meter.push)
        self.mic_check.finished.connect(self._on_mic_done)
        self.mic_fix.clicked.connect(self._open_mic_fix)
        self.mic_fix.setVisible(False)
        self._mic_fix_url = ""
        return page

    def _build_acting(self) -> QWidget:
        page, lay = _page(tr("How should Voxling start?"),  # tr: setup step title: the way Voxling works at first
                          tr("You can change all of this any time from the panel or Settings."))
        cards = QVBoxLayout()
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_cards: dict[str, W.RadioCard] = {}
        for value in MODE_CHOICES:
            badge = tr("Recommended") if value == "background" else ""  # tr: a small badge on the suggested choice: keep it short
            cardw = W.RadioCard(value, W.mode_label(value), tr(SETUP_MODE_LINES[value]), badge)
            cardw.clicked.connect(lambda _=False, v=value: self._on_mode_card(v))
            self.mode_group.addButton(cardw)
            self.mode_cards[value] = cardw
            cards.addWidget(cardw)
        lay.addLayout(cards)
        lay.addSpacing(4)
        frame, c = W.card(18, 8)
        self.mouse = W.Toggle(False, tr("Use my mouse and keyboard when a job needs it"))
        self.mouse_row = W.setting_row(
            tr("Use my mouse and keyboard when a job needs it"),
            tr("Off: Voxling asks you first. It always asks before anything risky."), self.mouse)
        c.addWidget(self.mouse_row)
        c.addWidget(W.separator())
        self.camera = W.Toggle(False, tr("Look through my camera when I ask"))
        self.camera_row = W.setting_row(
            tr("Look through my camera when I ask"),
            tr("Only when you ask it to look. Off keeps the camera closed."), self.camera)
        c.addWidget(self.camera_row)
        lay.addWidget(frame)
        lay.addStretch(1)
        self.mouse.toggled.connect(self._on_mouse_toggled)
        return page

    def _build_memory(self) -> QWidget:
        page, lay = _page(
            tr("Let Voxling use your saved preferences and recent conversations in its answers?"),  # tr: setup question; Yes or No below
            tr("They stay on this PC; only the parts that matter go to the AI model with your request."))
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        self.memory_group = QButtonGroup(self)
        self.memory_group.setExclusive(True)
        peers: list[W.RadioCard] = []
        self.memory_yes = _GridCard(
            "yes", tr("Yes"), tr("Answers fit what you like and what you did lately."),  # tr: setup, under Yes: memory helps answers
            tr("Recommended"), peers=peers)
        self.memory_no = _GridCard(
            "no", tr("No"), tr("The AI model gets only your request. Your preferences stay saved on this PC."),  # tr: setup, under No
            peers=peers)
        for i, cardw in enumerate((self.memory_yes, self.memory_no)):
            cardw.clicked.connect(lambda _=False: self._on_memory_card())
            self.memory_group.addButton(cardw)
            grid.addWidget(cardw, 0, i)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addSpacing(4)
        frame, c = W.card(20, 10)
        self.history_where = tr(
            "Voxling keeps a history of what you ask and what it did, as ordinary files on this PC in {folder}. "
            "They are not sent anywhere.", folder=W.DATA_FOLDER)  # tr: {folder} is a Windows folder name: keep it as it is
        c.addWidget(_bullet("info", "accent", self.history_where))
        c.addWidget(_bullet("shield", "ok", tr(
            "In Settings > Privacy you can change this answer, stop saving history, or clear it, at any time.")))
        self.privacy_link = W.LinkButton(tr("Open privacy settings"))  # tr: opens Settings on its Privacy page
        self.privacy_link.clicked.connect(lambda: self.bridge.showSettingsRequested.emit("privacy"))
        c.addWidget(self.privacy_link, 0, Qt.AlignmentFlag.AlignLeading)
        lay.addWidget(frame)
        lay.addStretch(1)
        return page

    def _build_try(self) -> QWidget:
        page, lay = _page(tr("You're ready"))
        intro = QHBoxLayout()
        intro.setSpacing(20)
        intro.addWidget(OrbScene(), 0, Qt.AlignmentFlag.AlignTop)
        how = QVBoxLayout()
        how.setSpacing(10)
        how.addWidget(W.label(tr("This is Voxling. It waits at the bottom of your screen, just above the taskbar."),
                              "strong", wrap=True))
        talk = QHBoxLayout()
        talk.setSpacing(12)
        self.talk_caps = W.KeyCaps([])
        talk.addWidget(self.talk_caps, 0, Qt.AlignmentFlag.AlignVCenter)
        self.talk_how = W.label("", "muted", wrap=True)
        talk.addWidget(self.talk_how, 1)
        how.addLayout(talk)
        stop = QHBoxLayout()
        stop.setSpacing(12)
        stop.addWidget(W.KeyCaps([W.key_label("escape"), W.key_label("escape")]), 0, Qt.AlignmentFlag.AlignVCenter)
        stop.addWidget(W.label(tr("Press Esc twice to stop Voxling at any time."), "muted", wrap=True), 1)
        how.addLayout(stop)
        intro.addLayout(how, 1)
        lay.addLayout(intro)
        lay.addSpacing(6)
        lay.addWidget(W.label(tr("Try saying one of these first"), "section", wrap=True))
        self.first_things: list[W.GlassButton] = []
        for text in FIRST_THINGS:
            shown = tr(text)
            b = W.button(shown, "example", tr("Put this in the box"))  # tr: tooltip of an example request
            b.clicked.connect(lambda _=False, t=shown: self.finish(first_request=t))
            self.first_things.append(b)
            lay.addWidget(b)
        more = QHBoxLayout()
        more.setContentsMargins(0, 0, 0, 0)
        more.setSpacing(16)
        self.more_link = W.LinkButton(tr("What else can I say?"))  # tr: opens a list of example requests
        self.more_link.clicked.connect(self.bridge.showExamplesRequested)
        more.addWidget(self.more_link, 0, Qt.AlignmentFlag.AlignTop)
        self.panel_hint = W.label("", "caption", wrap=True)
        more.addWidget(self.panel_hint, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(more)
        self.demo_ready = W.label("", "caption", wrap=True)
        lay.addWidget(self.demo_ready)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------ state from settings
    def refresh(self) -> None:
        """Follow settings without disturbing what the user is in the middle of:
        a half-typed key, a running test and the choices on the last steps all
        survive a ``settingsChanged``."""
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
        self.talk_caps.set_keys(W.combo_keys(s.hotkey_talk) if s.hotkey_talk else [])
        self.talk_caps.setVisible(bool(s.hotkey_talk))
        if live:
            self.talk_how.setText(
                tr("Press {keys} or click the orb, then just talk. It ends by itself after a quiet minute.",
                   keys=talk)  # tr: {keys} is a shortcut such as Ctrl+Win
                if talk else tr("Click the orb, then just talk. It ends by itself after a quiet minute."))
            self.talk_row.title_label.setText(tr("Start or end a conversation"))
        else:
            self.talk_how.setText(tr("Hold the shortcut, say what you want, and let go. You can always type instead."))
            self.talk_row.title_label.setText(tr("Hold to talk"))
        if STEP_NAMES[self._index] == "voice" and not self.mic_check.running():
            self.refresh_voice_status()  # looks for a microphone, so only while that step shows
        panel = W.display_combo(s.hotkey_panel) if s.hotkey_panel else ""
        self.panel_hint.setText(
            tr("{keys} opens the ask panel, to type instead.", keys=panel)  # tr: {keys} is a shortcut such as Ctrl+Alt+Space
            if panel else tr("The ask panel opens from the tray icon."))
        if not self._mode_pick:
            self._load_mode_choice()
        self.demo_ready.setText(
            tr("You are trying Voxling without a key: it shows what it would do and changes nothing. Add a Google "
               "key in Settings > Your key whenever you like.") if W.is_demo(s.vendor()) else "")
        self.demo_ready.setVisible(W.is_demo(s.vendor()))
        self._update_nav()

    def _load_permissions(self) -> None:
        """The mouse and camera switches, from settings: only when setup starts, so a
        settings echo never undoes a choice made on "How Voxling helps"."""
        s = self.ctx.settings
        self.mouse.set_checked(bool(s.drive_allowed and s.drive_fallback == "always") or self._kept_mode == "drive")
        self.camera.set_checked(bool(s.camera_allowed) and bool(s.onboarded))  # off until chosen here

    def _load_mode_choice(self) -> None:
        mode = self.ctx.settings.mode
        self._kept_mode = mode if mode not in self.mode_cards and mode in W.MODE_LABELS else ""
        if self._kept_mode:  # e.g. "Use my mouse", chosen later: none of the cards, until one is picked
            checked = self.mode_group.checkedButton()
            if checked is not None:
                self.mode_group.setExclusive(False)
                checked.setChecked(False)
                self.mode_group.setExclusive(True)
            return
        self.mode_cards[mode if mode in self.mode_cards else "background"].setChecked(True)

    def _load_memory_choice(self) -> None:
        """Yes or No from settings: only when setup starts, like the mouse and camera."""
        (self.memory_yes if self.ctx.settings.memory_cloud else self.memory_no).setChecked(True)

    def memory_choice(self) -> bool:
        return not self.memory_no.isChecked()

    def refresh_voice_status(self) -> None:
        ok, message = W.mic_status_safe()
        if ok is None:
            self.mic_status.set("info", message)
        else:
            self.mic_status.set("ok" if ok else "warn",
                                message or (tr("Microphone found.") if ok else tr("No microphone found.")))
        self._set_mic_fix("" if ok is not False else "sound")
        usable, sentence = W.stt_status_safe(self.ctx.settings, self.ctx.secrets)
        if self.ctx.settings.interaction != "push":
            self.stt_status.set("", "")  # a conversation hears you through the key from the earlier step
        elif usable is None:
            self.stt_status.set("info", sentence)
        else:
            self.stt_status.set("ok" if usable else "warn", sentence)

    def _load_language(self) -> None:
        """The language cards follow ``settings.ui_language`` (signals quiet)."""
        value = str(getattr(self.ctx.settings, "ui_language", "system") or "system")
        card = self.language_cards.get(value)
        if card is None:
            checked = self.language_group.checkedButton()
            if checked is not None:  # e.g. a pseudo-language while checking layouts: none of the cards
                self.language_group.setExclusive(False)
                checked.setChecked(False)
                self.language_group.setExclusive(True)
            return
        card.setChecked(True)
        system = self.language_cards.get("system")
        if system is not None:
            now = i18n.native_name(i18n.resolve("system"))
            system.description = tr("Now: {language}", language=now)  # tr: {language} is the name of a language, such as English
            system.setAccessibleName(f"{system.title}. {system.description}")
            system.update()

    def language(self) -> str:
        checked = self.language_group.checkedButton()
        return checked.value if isinstance(checked, W.RadioCard) else str(self.ctx.settings.ui_language)

    def _on_language(self, code: str) -> None:
        """Show Voxling's screens in another language. The tray rebuilds this
        window on the same step once ``languageChanged`` has been handled."""
        if self._loading or not code or code == self.ctx.settings.ui_language:
            return
        self.ctx.settings.ui_language = code
        self.bridge.settingsSaved.emit()
        i18n.apply_settings(self.ctx.settings)

    def restart(self) -> None:
        """Start again from the first step (reopened from the tray, or "Show me around again")."""
        self._mode_pick = ""
        self.refresh()
        self._load_mode_choice()
        self._load_permissions()
        self._load_memory_choice()
        self._show_step(0)

    # ------------------------------------------------------------------ welcome: the practice run
    def practice(self) -> None:
        """A practice run with the demo service: the window steps aside while it plays."""
        self._practicing = True
        self.practice_status.set("busy", tr("Watch the orb. Setup comes back when the practice run ends."))
        self.bridge.demoRequested.emit()
        self._practice_timer.start()
        if self.isVisible():
            self.dismiss()

    def is_practicing(self) -> bool:
        return self._practicing

    def _on_task(self, task: dict) -> None:
        if not self._practicing or str(task.get("state", "")) not in ("done", "failed", "stopped"):
            return
        QTimer.singleShot(900, self, self._back_from_practice)  # a moment to see the orb finish

    def _back_from_practice(self) -> None:
        if not self._practicing:
            return
        self._practicing = False
        self._practice_timer.stop()
        self.practice_status.set("ok", tr("That was a practice run. Nothing on your PC changed."))
        self.present()

    # ------------------------------------------------------------------ model step
    def vendor(self) -> str:
        return self._vendor

    def _on_provider(self, vendor: str, from_settings: bool = False) -> None:
        if self._loading or not vendor:
            return
        s = self.ctx.settings
        info = W.provider_info(vendor)
        key_info = W.VOXLING_KEY if self._voxling else info  # a subscriber's key is the Voxling key
        same = vendor == self._vendor and self.key.info is key_info
        self._vendor = vendor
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
            self.key.set_provider(key_info)  # this clears a typed key, so only when the provider really changed
            self._set_key_problem("")
            self._clip_dismissed = False
        self.key.show_get_key = self._voxling or vendor != RECOMMENDED_VENDOR  # Google has its own button above
        self.key.get_key.setVisible(self.key.show_get_key and bool(key_info and key_info.key_url) and self.key.needs_key()
                                    and not (self._voxling and self.key.has_saved()))
        self.key_label.setText(tr("Key") if (info is None or info.key_name) else "")
        self.key_label.setVisible(bool(info is None or info.key_name))
        self.demo_link.setVisible(not demo)
        self.demo_link.setToolTip(tr("Voxling shows what it would do, without doing it. Add a key later in Settings."))
        self.demo_note.setText(tr("Nothing here needs a key. You can add one later in Settings."))
        self.demo_note.setVisible(demo)
        self.show_others(self._others_open)  # another service in use keeps its choices in view
        self._show_voxling_parts()
        if not from_settings:
            self._write_provider()
        self._show_place()
        self._refresh_key_parts()
        self._update_nav()

    def _show_place(self) -> None:
        """The line about the service, and "nothing leaves it" beside the key, while true of the chosen model."""
        info = W.provider_info(self._vendor)
        here = W.model_is_here(info, self.ctx.settings)
        note = W.provider_note(info) if here else ""
        self.provider_note.setText(note)
        self.provider_note.setVisible(bool(note))
        self.key.runs_here(here)

    def use_voxling_key(self, on: bool = True) -> None:
        """The key step asks for a Voxling subscription key (on) or the user's own key (off)."""
        if bool(on) == self._voxling:
            return
        self._voxling = bool(on)
        self.key.show_get_key = self._voxling
        self.key.set_provider(W.VOXLING_KEY if self._voxling else W.provider_info(self._vendor))
        self._set_key_problem("")
        self._clip_dismissed = False
        if not self._voxling:
            self.use_google()
        self._show_voxling_parts()
        self._refresh_key_parts()
        self._update_nav()

    def voxling_mode(self) -> bool:
        return self._voxling

    def _show_voxling_parts(self) -> None:
        """With a Voxling key: no service, no model, no Google steps; only the key."""
        sub = self._voxling
        self.voxling_link.setVisible(sub)
        self.voxling_card.setVisible(not sub)
        self.other_link.setVisible(not sub)
        self.demo_link.setVisible(not sub and not W.is_demo(self._vendor))
        if sub:
            self.others.setVisible(False)
            self.google_steps.setVisible(False)
            self.money_note.setVisible(False)
            self.demo_note.setVisible(False)
            self.key_label.setText(tr("Voxling key"))  # tr: the key from the Voxling subscription email
            self.key_label.setVisible(True)

    def show_others(self, on: bool) -> None:
        """Other services and models on this PC, behind a link. A service other
        than Google (or the demo) keeps them in view."""
        self._others_open = bool(on) or self._vendor not in (RECOMMENDED_VENDOR, "demo", "fake")
        self.others.setVisible(self._others_open)
        if self._vendor != RECOMMENDED_VENDOR:
            self.other_link.setText(tr("Use Google instead"))
        else:
            self.other_link.setText(tr("Hide other options") if self._others_open else tr("Other options"))
        self._refresh_key_parts()

    def _on_other_link(self) -> None:
        if self._vendor != RECOMMENDED_VENDOR:
            self.use_google()
        else:
            self.show_others(not self._others_open)

    def others_open(self) -> bool:
        return self._others_open

    def _refresh_key_parts(self) -> None:
        saved = self.key.has_saved()
        if self._voxling:
            page = self.model_page.inner
            self.google_steps.setVisible(False)
            self.money_note.setVisible(False)
            self.others.setVisible(False)
            page.title_label.setText(tr("Connect your Voxling subscription"))  # tr: title of the key step for a subscriber
            page.lead_label.setText(
                tr("Your Voxling key is saved. Voxling is ready to hear you and see your screen.") if saved else
                tr("Paste the Voxling key from your subscription email. Voxling keeps it in Windows Credential "
                   "Manager, never in a file."))
            page.lead_label.setVisible(True)
            if saved:
                self._show_clip_notice(False)
            return
        google = self._vendor == RECOMMENDED_VENDOR
        self.google_steps.setVisible(google and not saved)
        self.money_note.setVisible(google and not saved)
        page = self.model_page.inner
        if google:
            page.title_label.setText(tr("Connect Voxling to Google"))
            page.lead_label.setText(
                tr("Your Google key is saved. Voxling is ready to hear you and see your screen.") if saved else
                tr("Voxling needs a key from Google to hear you and see your screen. Getting one is free and takes "
                   "about two minutes."))
        elif W.is_demo(self._vendor):
            page.title_label.setText(tr("Try Voxling without a key"))
            page.lead_label.setText(tr("Voxling shows what it would do and changes nothing. You can add a key at any "
                                       "time in Settings > Your key."))
        else:
            page.title_label.setText(tr("Your key"))
            page.lead_label.setText(tr("Voxling uses your own key to see your screen and talk with you."))
        page.lead_label.setVisible(True)
        if saved or not self.key.needs_key():
            self._show_clip_notice(False)

    def _on_model(self, _text: str) -> None:
        if not self._loading:
            self._write_provider()
            self._show_place()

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
            self._show_place()

    def open_models_guide(self) -> None:
        """The guide to open models, for the service picked here."""
        from .open_models_guide import open_guide

        self._guide = open_guide(self.ctx, self._vendor)  # the one guide, also after setup was rebuilt
        self._guide.present()

    def open_key_page(self) -> None:
        """Google AI Studio's key page (or the chosen service's), in the browser."""
        info = W.provider_info(self._vendor)
        url = FR.GOOGLE_KEY_URL if self._vendor == RECOMMENDED_VENDOR else (info.key_url if info else "")
        if url:
            W.open_url(url)

    def use_demo(self) -> None:
        i = self.provider.findData("demo")
        if i >= 0:
            self.provider.setCurrentIndex(i)
        else:
            self._on_provider("demo")

    def use_google(self) -> None:
        i = self.provider.findData(RECOMMENDED_VENDOR)
        if i >= 0:
            self.provider.setCurrentIndex(i)
        self.show_others(False)

    # the clipboard -----------------------------------------------------
    def clipboard_text(self) -> str:
        clip = QGuiApplication.clipboard()
        return clip.text() if clip is not None else ""

    def check_clipboard(self) -> bool:
        """Offer to paste when the clipboard holds a key for this service.
        The text is only matched against the key's pattern: never shown or kept."""
        if self._index != MODEL_STEP or self._clip_dismissed or not self.key.needs_key() \
                or self.key.has_saved() or self.key.typed_key():
            self._show_clip_notice(False)
            return False
        text = self.clipboard_text()
        found = FR.looks_like_key(text, W.VOXLING_KEY.id) or (not self._voxling
                                                              and FR.looks_like_key(text, self._vendor))
        self._show_clip_notice(found)
        return found

    def _show_clip_notice(self, on: bool, dismissed: bool = False) -> None:
        if dismissed:
            self._clip_dismissed = True
        self.clip_notice.setVisible(bool(on) and not self._clip_dismissed)

    def paste_key(self) -> None:
        """Put the copied key in the field and test it straight away."""
        text = self.clipboard_text().strip()
        if FR.looks_like_key(text, W.VOXLING_KEY.id):
            self.use_voxling_key(True)
        elif self._voxling or not FR.looks_like_key(text, self._vendor):
            self._show_clip_notice(False)
            return
        if self.key.stack.currentIndex() != 0:
            self.key._start_replace()
        self.key.edit.setText(text)
        text = ""
        self._show_clip_notice(False)
        self.key._on_test()

    def _on_key_edited(self) -> None:
        if self.key.typed_key():
            self._show_clip_notice(False)
        self._set_key_problem("")
        self._ask_no_key(False)
        self._update_nav()

    # a refused key -----------------------------------------------------
    def key_refused(self) -> bool:
        """The service has just refused the key on this step, or is still switching it on."""
        return self._key_problem in REFUSED or self.key.waiting_for_key()

    def asking_no_key(self) -> bool:
        return not self.no_key.isHidden()

    def _ask_no_key(self, on: bool) -> None:
        self.no_key.setVisible(on)
        self.nav.setVisible(not on)
        if on:
            self.no_key_back.setFocus(Qt.FocusReason.OtherFocusReason)
            QTimer.singleShot(0, self, self._see_key_help)

    def _back_to_key(self) -> None:
        self._ask_no_key(False)
        if self.key.stack.currentIndex() == 0:
            self.key.edit.setFocus(Qt.FocusReason.OtherFocusReason)
            self.key.edit.selectAll()
        else:
            self.next.setFocus(Qt.FocusReason.OtherFocusReason)

    def _continue_without_key(self) -> None:
        self._ask_no_key(False)
        self._go_on()

    # testing -----------------------------------------------------------
    def _test(self, typed: str) -> None:
        self._set_key_problem("")
        if self._voxling:
            self.bridge.keyCheckRequested.emit(W.VOXLING_KEY.id, "", typed)
            return
        self._write_provider()
        self.bridge.settingsSaved.emit()
        self.bridge.keyCheckRequested.emit(self._vendor, self.model.text(), typed)

    def _on_key_result(self, vendor: str, ok: bool, message: str) -> None:
        if vendor != (W.VOXLING_KEY.id if self._voxling else self._vendor) or not self.key.is_testing():
            return
        if ok and self.key.typed_key():
            self.key.save_typed()
        if self._voxling:  # the service's own sentence says it all: the plan, or what is wrong with the key
            self.key.set_result(ok, tr(message))
            self._key_problem = "" if ok else FR.key_problem(message)
            if ok:
                self._ask_no_key(False)
            self._refresh_key_parts()
            self._update_nav()
            return
        name = W.short_label(W.provider_info(vendor), vendor)
        if ok:
            # The check's own sentence can name a model; say it plainly here.
            self.key.set_result(True, tr("It works. Voxling is connected to {service}.", service=name))  # tr: {service} is a service such as Google
            self._set_key_problem("")
            self._ask_no_key(False)
        elif self.key.wait_for_new_key(message):
            return  # a new Google key that is still being switched on: it is tested again
        else:
            self.key.set_result(False, tr(message))  # the sentence comes from the controller's key check, in English
            problem = FR.key_problem(message)
            if problem != "other":
                self.key.result.set("", "")  # the note below says it in plain words, with what to do
            self._set_key_problem(problem)
        self._refresh_key_parts()
        self._update_nav()

    def key_problem(self) -> str:
        return self._key_problem

    def _set_key_problem(self, problem: str) -> None:
        self._key_problem = problem
        if not problem:
            self.key_help.setVisible(False)
            return
        name = W.short_label(W.provider_info(self._vendor), self._vendor)
        message, hint = FR.key_help(problem, name, self._vendor)
        self.key_help.set_text(message, hint)
        if problem in ("key", "billing"):
            action = tr("Open Google AI Studio") if self._vendor == RECOMMENDED_VENDOR else tr("Open the key page")
        elif problem == "region":
            action = tr("Show other options")
        else:
            action = tr("Test again")
        self.key_help.action.setText(action)
        self.key_help.action.setVisible(True)
        self.key_help.setVisible(True)
        QTimer.singleShot(0, self, self._see_key_help)

    def _see_key_help(self) -> None:
        """The reason a key was refused is in view, also in a long language and above the question."""
        if not self.key_help.isHidden():
            W.settle_layouts(self)  # the notice has just appeared: its place is not known yet
            self.model_page.ensureWidgetVisible(self.key_help, 0, 8)

    def _key_help_action(self) -> None:
        if self._key_problem in ("key", "billing"):
            self.open_key_page()
        elif self._key_problem == "region":
            self.show_others(True)
        else:
            self.key._on_test()

    def _request_models(self) -> None:
        self.bridge.modelsRequested.emit(self._vendor, self.key.typed_key())

    def _on_models(self, vendor: str, models: list) -> None:
        if vendor != self._vendor:
            return
        self._loading = True
        self.model.set_models([str(m) for m in models] or self.model.models())
        self._loading = False

    # ------------------------------------------------------------------ sound step
    def start_mic_check(self) -> None:
        if self.mic_check.running():
            return
        self.meter.reset()
        self.mic_button.set_busy(True)
        self.mic_button.setText(tr("Listening"))  # tr: shown on the button while the microphone is checked
        self.mic_status.set("busy", tr("Say something now."))
        self._set_mic_fix("")
        self.mic_check.start()

    def _on_mic_done(self, outcome: str, sentence: str) -> None:
        self.mic_button.set_busy(False)
        self.mic_button.setText(tr("Check again"))  # tr: runs the microphone check once more
        if outcome == "cancelled":
            self.meter.reset()
            self.mic_status.set("", "")
            self.mic_button.setText(tr("Start"))
            return
        if outcome == "heard":
            self.mic_status.set("ok", tr("Voxling can hear you."))
            self._set_mic_fix("")
        elif outcome == "quiet":
            self.mic_status.set("warn", tr("Voxling heard nothing. Check that the microphone is not muted, then try "
                                           "again closer to it."))
            self._set_mic_fix("sound")
        elif outcome == "no-mic":
            self.mic_status.set("error", tr("No microphone was found. Plug one in or turn on the one in your PC, "
                                            "then check again. You can always type instead."))
            self._set_mic_fix("sound")
        elif outcome == "blocked":
            self.mic_status.set("error", tr("Windows is not letting Voxling use the microphone. Allow desktop apps to "
                                            "use it, then check again."))
            self._set_mic_fix("privacy")
        else:
            self.mic_status.set("warn", tr(sentence) if sentence else tr("Could not check for a microphone."))
            self._set_mic_fix("sound")

    def mic_outcome_shown(self) -> str:
        return self.mic_status.state

    def _set_mic_fix(self, kind: str) -> None:
        if kind == "privacy":
            self._mic_fix_url = FR.MIC_PRIVACY_URL
            self.mic_fix.setText(tr("Open microphone privacy settings"))  # tr: opens the Windows settings page
        elif kind == "sound":
            self._mic_fix_url = FR.SOUND_SETTINGS_URL
            self.mic_fix.setText(tr("Open sound settings"))  # tr: opens the Windows settings page
        else:
            self._mic_fix_url = ""
        self.mic_fix.setVisible(bool(self._mic_fix_url))

    def _open_mic_fix(self) -> None:
        if self._mic_fix_url:
            W.open_url(self._mic_fix_url)

    def play_test(self) -> None:
        self.bridge.speakTestRequested.emit(tr("Hello. This is how Voxling sounds."))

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

    # ------------------------------------------------------------------ how Voxling helps
    def _on_mode_card(self, mode: str) -> None:
        self._mode_pick = mode
        self._kept_mode = ""

    def _on_mouse_toggled(self, on: bool) -> None:
        if not on and self._kept_mode == "drive":
            self._kept_mode = ""  # "Use my mouse" needs the mouse: back to the suggested card
            self.mode_cards["background"].setChecked(True)
            self._mode_pick = "background"

    def allow_consent(self) -> None:
        """Listening while a conversation is on, and the mouse and keyboard when needed."""
        self.mouse.setChecked(True)
        self._save_permissions()

    # ------------------------------------------------------------------ memory
    def _on_memory_card(self) -> None:
        self._save_memory()

    def _save_memory(self) -> None:
        on = self.memory_choice()
        if bool(self.ctx.settings.memory_cloud) != on:
            self.ctx.settings.memory_cloud = on
            self.bridge.settingsSaved.emit()

    def _save_permissions(self) -> None:
        s = self.ctx.settings
        if self.mouse.isChecked():
            s.drive_allowed = True
            s.drive_fallback = "always"
        elif s.drive_fallback == "always":
            s.drive_fallback = "session"  # back to asking once a session
        s.camera_allowed = bool(self.camera.isChecked())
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
        self.back.setVisible(self._index > 0)
        if self._index == WELCOME_STEP:
            self.next.setText(tr("Get started"))
        elif last:
            self.next.setText(tr("Finish"))  # tr: ends setup
        else:
            self.next.setText(tr("Next"))
        ok = self.can_advance()
        self.next.setEnabled(ok)
        self.footer_links.setVisible(self._index == MODEL_STEP)
        hint = ""
        if not ok and self._index == DISCLOSURE_STEP:
            hint = tr("Tick the box to continue")
        # (On the key step the footer's own links say what else there is: no hint beside them.)
        self.gate_hint.setText(hint)
        self.gate_hint.setVisible(bool(hint))
        self.dots.set_current(self._index)
        where = tr("Step {n} of {total}", n=self._index + 1, total=len(STEP_NAMES))
        self.dots.setAccessibleName(where)
        self.dots.setToolTip(where)

    def _show_step(self, index: int) -> None:
        index = max(0, min(len(STEP_NAMES) - 1, index))
        if self._index == VOICE_STEP and index != VOICE_STEP and self.mic_check.running():
            self.mic_check.cancel()  # the microphone closes when the step is left
        self.stack.direction = 1 if index >= self._index else -1
        self._index = index
        self._ask_no_key(False)
        self.stack.setCurrentIndex(self._index)
        name = STEP_NAMES[self._index]
        if name == "voice" and not self.mic_check.running():
            self.refresh_voice_status()
        if name == "model":
            self.check_clipboard()
        self._update_nav()

    def _leave_step(self) -> None:
        """Save what the current step decided."""
        if self._index == DISCLOSURE_STEP and self.accept.isChecked():
            self.ctx.settings.disclosure_accepted = True
            self.bridge.settingsSaved.emit()
        elif self._index == MODEL_STEP:
            waiting = self.key.waiting_for_key()
            if waiting:
                self.key.set_testing(False)
            if self._key_problem == "key" and self.key.typed_key():
                # Google said no to it: not kept, so the panel says that a key is needed instead of failing later.
                self.key._clear_typed()
                self.key.result.set("", "")
                self.key.edit.set_error(False)
                self._set_key_problem("")
            elif self.key.typed_key():
                self.key.save_typed()
            self._write_provider()
            self._on_base_url()
            self.bridge.settingsSaved.emit()
        elif self._index == ACTING_STEP:
            self._save_permissions()
        elif self._index == MEMORY_STEP:
            self._save_memory()

    def go_next(self) -> None:
        if not self.can_advance():
            self._update_nav()
            return
        if self._index == MODEL_STEP and self.key_refused():
            self._ask_no_key(True)
            return
        self._go_on()

    def _go_on(self) -> None:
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
        "How Voxling helps" is passed as it is, or with the mouse allowed when ``allow``."""
        while self._index < index:
            before = self._index
            if self._index == ACTING_STEP and allow:
                self.mouse.setChecked(True)
            self.go_next()
            if self._index == before:
                return False
        if index < self._index:
            self._show_step(index)
        return True

    def selected_mode(self) -> str:
        if self._kept_mode:
            return self._kept_mode
        for value, cardw in self.mode_cards.items():
            if cardw.isChecked():
                return value
        return "background"

    def finish(self, first_request: str = "") -> None:
        """End setup: save the choices, close, and open the panel (with a first request in the box)."""
        if self._index == ACTING_STEP:
            self._save_permissions()
        s = self.ctx.settings
        s.memory_cloud = self.memory_choice()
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
        if first_request:
            self.bridge.askTextRequested.emit(first_request)
        else:
            self.bridge.showPanelRequested.emit()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if SG.etype(event) == QEvent.Type.ActivationChange and self.isActiveWindow():
            if hasattr(self, "key"):
                self.check_clipboard()  # back from Google's page with the key copied

    def hideEvent(self, event) -> None:  # noqa: N802
        check = getattr(self, "mic_check", None)
        if check is not None and check.running():
            self.mic_check.cancel()
        super().hideEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.talk.is_capturing():
            return
        if event.key() == Qt.Key.Key_Escape and self.asking_no_key():
            self._back_to_key()
            return
        super().keyPressEvent(event)
