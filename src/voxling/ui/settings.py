"""The settings window: one pane of thick glass, a rail of pages on the left,
settings changes apply at once.

Setting controls edit ``ctx.settings`` and emit ``bridge.settingsSaved``.
Keys go to ``ctx.secrets``. Preference notes have their own save action.
"""
from __future__ import annotations

from typing import Any

import shiboken6

import logging

import asyncio
import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ..core import allow_all, branding, service, standing
from ..core.config import Settings, data_dir, log_path
from ..core.types import ProviderInfo
from . import autostart, i18n, theme
from . import shell_glass as SG
from . import widgets as W
from .bridge import AppContext
from .i18n import N_, tr, tr_n

log = logging.getLogger("voxling.ui.settings")

# Page keys and their English titles (the titles are catalogue keys: show them through tr).
PAGES: tuple[tuple[str, str], ...] = (
    ("conversation", N_("Conversation")),  # tr: settings page name in the side rail
    ("models", N_("Your key")),  # tr: settings page name in the side rail: the user's own API key
    ("spending", N_("Spending")),  # tr: settings page name in the side rail: what Voxling costs, and limits
    ("voice", N_("Voice")),  # tr: settings page name in the side rail
    ("shortcuts", N_("Shortcuts")),  # tr: settings page name in the side rail: keyboard shortcuts
    ("safety", N_("Safety")),  # tr: settings page name in the side rail
    ("connections", N_("Connections")),  # tr: settings page name in the side rail: apps such as Notion that Voxling works in
    ("apps", N_("Apps")),  # tr: settings page name in the side rail: where Voxling may act and look, app by app
    ("workflows", N_("Workflows")),  # tr: settings page name in the side rail: saved routines Voxling runs again by name
    ("people", N_("People")),  # tr: settings page name in the side rail: the people the user invites, with their email addresses
    ("privacy", N_("Privacy")),  # tr: settings page name in the side rail
    ("general", N_("General")),  # tr: settings page name in the side rail
    ("advanced", N_("Advanced")),  # tr: settings page name in the side rail
    ("about", N_("About")),  # tr: settings page name in the side rail
)

DRIVE_ALLOWED_NAME = N_("Let Voxling use my mouse and keyboard")
HANDBACK_NAME = N_("Give the mouse back after each step")  # tr: a switch: after using the real mouse, Voxling puts the pointer back where it was
PAUSE_NAME = N_("Pause when I touch the mouse")  # tr: a switch: Voxling pauses when the user moves the mouse or types while it acts
PAUSE_HELP = N_("Moving the mouse or typing while Voxling uses them pauses it until you say \"continue\". Off, "
                "Voxling keeps going until you press Esc twice.")
PAUSE_FORCED_HELP = N_("Always on while Allow everything is on: your touch is how you stop Voxling.")

POINTER_NORMAL = 6
POINTER_ASSISTIVE = 24

# The language the user speaks (speech to text), named in the interface language.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("", N_("Detect automatically")),  # tr: the spoken language is detected automatically
    ("en", N_("English")), ("ar", N_("Arabic")), ("zh", N_("Chinese")), ("nl", N_("Dutch")),
    ("fr", N_("French")), ("de", N_("German")), ("hi", N_("Hindi")), ("id", N_("Indonesian")),
    ("it", N_("Italian")), ("ja", N_("Japanese")), ("ko", N_("Korean")), ("fa", N_("Persian")),
    ("pl", N_("Polish")), ("pt", N_("Portuguese")), ("ru", N_("Russian")), ("es", N_("Spanish")),
    ("tr", N_("Turkish")), ("uk", N_("Ukrainian")), ("ur", N_("Urdu")),
)

# Speech-to-text choices that are not tied to the catalogue.
STT_BASE: tuple[tuple[str, str], ...] = (
    ("auto", N_("Automatic (recommended)")),
    ("local:base", N_("On this PC, fast")),
    ("local:small", N_("On this PC, more accurate")),
    ("local:large-v3-turbo", N_("On this PC, most accurate (best with a graphics card)")),
    ("off", N_("Off: typing only")),
)
OPENAI_VOICES: tuple[str, ...] = ("alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer")

SPEED_HELP = {
    "fast": N_("A quicker model. If a step goes wrong, the main model takes over. Best for short requests."),
    "balanced": N_("The main model, thinking briefly. Short one-step requests still start on the quicker model."),
    "careful": N_("The main model, thinking longer. Slower, for tricky jobs."),
}
FALLBACK_CHOICES = (
    ("session", N_("Ask once each session")),  # tr: a choice: ask the first time, then not again until Voxling closes
    ("always", N_("Always allow")),
    ("ask", N_("Ask every time")),
    ("never", N_("Never")),
)
DRIVE_FALLBACK_HELP = {
    "session": N_("Voxling asks the first time. After a yes it does not ask again until you close it or press Esc twice."),
    "ask": N_("Voxling asks before it uses your mouse for that step."),
    "always": N_("Voxling uses your mouse for that step without asking."),
    "never": N_("The step is skipped and Voxling tells you why."),
}
SKILLS_NAME = N_("Let Voxling work in the background")  # tr: a switch: Voxling does jobs directly (files, Office, settings) instead of clicking through windows
COMMAND_POLICY_CHOICES = (
    ("ask", N_("Always ask, showing the command")),  # tr: a choice for commands (PowerShell or Command Prompt) Voxling wants to run
    ("quiet", N_("Run read-only commands without asking")),  # tr: a choice for commands (PowerShell or Command Prompt) Voxling wants to run
)
COMMAND_POLICY_HELP = {
    "ask": N_("Voxling shows you every command it wants to run and waits for your yes."),
    "quiet": N_("Commands that only look, such as listing files, run at once; anything that changes something still asks."),
}
# Other names a hint may use for a page ("Settings > Your key").
PAGE_ALIASES: dict[str, str] = {"your key": "models", "key": "models", "your": "models", "models": "models",
                                "contacts": "people", "people list": "people", "guests": "people"}

ARABIC_DIALECT_CHOICES = (  # settings.arabic_dialect; brain/live/prompt.ARABIC_DIALECTS says how each speaks
    ("match", N_("Match how I speak")),  # tr: Arabic dialect: use the same dialect as the user
    ("egyptian", N_("Egyptian")),
    ("gulf", N_("Gulf")),  # tr: Arabic dialect of Saudi Arabia, the Emirates, Kuwait, Qatar, Bahrain, Oman
    ("levantine", N_("Levantine")),  # tr: Arabic dialect of Syria, Lebanon, Jordan, Palestine
    ("iraqi", N_("Iraqi")),
    ("maghrebi", N_("Maghrebi")),  # tr: Arabic dialect of Morocco, Algeria, Tunisia, Libya
    ("sudanese", N_("Sudanese")),
    ("msa", N_("Modern Standard Arabic")),  # tr: formal written Arabic (Fusha)
)
INTERACTION_HELP = {
    "live": N_("Start a conversation and talk the way you would to a person. Voxling hears when you start "
               "and stop, answers out loud, and you can interrupt it."),
    "push": N_("Hold the shortcut while you speak and let go when you are done. Nothing is heard in between."),
}

SPEAKER_HELP = {
    "auto": N_("Voxling works out from your sound device whether it can hear itself."),
    "headphones": N_("Voxling cannot hear itself, so you can talk over it at any moment."),
    "speakers": N_("Voxling takes care not to hear its own voice, so talking over it may take a moment to work."),
}
# "Speakers" (or speakers found) while echo cancellation is on.
SPEAKER_HELP_CANCEL = N_("Voxling removes its own voice from what your microphone hears, so you can talk over it.")

VOICE_DETECTION_HELP = {  # settings.live_voice_detection
    "standard": N_("Voxling notices speech by how loud it is. Quick, and right in most rooms."),  # tr: the "Standard" choice for voice detection
    "smart": N_("A small speech model on this PC tells voices from fans, typing and other noise, so a noisy room "
                "does not keep Voxling waiting. It may notice that you stopped a moment later."),  # tr: the "Smart" choice for voice detection
}

# The job worker's model (settings.job_model; core.config.CHOICES): measured in scripts/job_brain_bench.py
# (docs/fix-log.md, 22 Dec 2026). Carbon is not offered: it cost the most and was no more accurate.
PLANNING_MODELS = (("gemini-4-hydrogen", N_("Gemini 4 Hydrogen (default)")),  # tr: a model choice
                   ("gemini-4-neon", N_("Gemini 4 Neon (more accurate, costs more)")))  # tr: a model choice
TALK_HELP = {  # settings.live_talk; brain/live/prompt.talk_rule says what the model is told
    "little": N_("Voxling says its plan, anything that needs you, and the result. Every step still shows beside "
                 "the orb."),  # tr: the "A little" choice for how much Voxling talks while it works
    "lot": N_("Voxling says each step aloud as it works."),  # tr: the "A lot" choice for how much Voxling talks while it works
}

NOISE_HELP = {
    "standard": N_("Voxling hears you in an ordinary room."),  # tr: the "Standard" choice for background noise
    "strong": N_("Voxling ignores more background sound, so speak a little louder or closer to the microphone."),  # tr: the "Strong filter" choice for background noise
}

MOTION_HELP = {
    "system": N_("Follows the Windows setting “Show animations”."),  # tr: use the name of the Windows setting in your language
    "on": N_("Panes grow in, switches slide and pages cross-fade."),
    "off": N_("Everything changes in one step."),
}

# The decision model: quick yes-or-no and "which one" questions about the screen.
DECIDER_CHOICES: tuple[tuple[str, str], ...] = (
    ("auto", N_("Automatic (Google when Gemini is your model)")),
    ("google", N_("Google Decisions API")),
    ("openai", N_("OpenAI Decisions API (your OpenAI key)")),
    ("cloudflare", N_("Cloudflare Workers AI: Clef")),
    ("openrouter", N_("OpenRouter")),
    ("ollama", N_("Clef on this PC (Ollama)")),
    ("generative", N_("The chat model (slower)")),  # tr: the decision model choice that asks the ordinary AI model instead
)
DECIDER_HELP = {
    "auto": N_("Google's decision model when Gemini is your model, otherwise the chat model. Nothing to set up."),
    "google": N_("About a second for each check, and very cheap. Uses the Gemini key from Your key."),
    "openai": N_("OpenAI's decision model. Pick OpenAI on the Your key page and save an OpenAI key there first."),
    "cloudflare": N_("Fast and cheap. Needs your Cloudflare account ID and a Cloudflare key that can use Workers AI."),
    "openrouter": N_("Decision models from several companies with one OpenRouter key, saved on the Your key page. "
                     "The price depends on the model."),
    "ollama": N_("Free, and nothing leaves your PC. Needs Ollama and a 12 GB download: run “ollama pull clef-flash” "
                 "first. Its speed depends on your graphics card."),  # tr: keep the command as it is
    "generative": N_("Asks the model for quick checks instead. Slower, about one and a half seconds for each check, "
                     "and works with every service."),
}
CLOUDFLARE_TOKEN = ProviderInfo(id="cloudflare", label="Cloudflare", key_name="cloudflare",
                                key_url="https://dash.cloudflare.com/profile/api-tokens")

# Services that run free, open models: the Your key page offers the open models guide for them.
OPEN_MODEL_ROUTES: tuple[str, ...] = ("ollama", "lmstudio", "groq")


def _open_models():
    """The open model recommendations (imported when first needed)."""
    from ..brain.providers import open_models

    return open_models


# A control wider than this (in pixels) goes under its words instead of beside them.
SIDE_CONTROL_MAX = 340


def tokens_to_words(tokens: int) -> int:
    """The reply limit as shown: words, about three quarters of a token each, in steps of 75."""
    return max(150, int(round(tokens * 0.75 / 75.0)) * 75)


def words_to_tokens(words: int) -> int:
    return max(200, int(round(words / 0.75)))


# Google's prebuilt voices for the live conversation, with the character Google
# gives each. Every name was checked against gemini-4-live (16 December 2026):
# an unknown name is only refused when the model first speaks, so the list is
# the safe way to choose.
# Each entry is (the voice's name, how it sounds); the names are Google's and stay as they are.
LIVE_VOICE_DEFAULT = N_("Default (Google chooses)")  # tr: the first choice in the list of conversation voices
LIVE_VOICES: tuple[tuple[str, str], ...] = (
    ("Zephyr", N_("bright")), ("Puck", N_("upbeat")), ("Charon", N_("informative")),  # tr: how a voice sounds
    ("Kore", N_("firm")), ("Fenrir", N_("excitable")), ("Leda", N_("youthful")),  # tr: how a voice sounds
    ("Orus", N_("firm")), ("Aoede", N_("breezy")), ("Callirrhoe", N_("easy-going")),  # tr: how a voice sounds
    ("Autonoe", N_("bright")), ("Enceladus", N_("breathy")), ("Iapetus", N_("clear")),  # tr: how a voice sounds
    ("Umbriel", N_("easy-going")), ("Algieba", N_("smooth")), ("Despina", N_("smooth")),  # tr: how a voice sounds
    ("Erinome", N_("clear")), ("Algenib", N_("gravelly")), ("Rasalgethi", N_("informative")),  # tr: how a voice sounds
    ("Laomedeia", N_("upbeat")), ("Achernar", N_("soft")), ("Alnilam", N_("firm")),  # tr: how a voice sounds
    ("Schedar", N_("even")), ("Gacrux", N_("mature")), ("Pulcherrima", N_("forward")),  # tr: how a voice sounds
    ("Achird", N_("friendly")), ("Zubenelgenubi", N_("casual")),  # tr: how a voice sounds
    ("Vindemiatrix", N_("gentle")), ("Sadachbia", N_("lively")),  # tr: how a voice sounds
    ("Sadaltager", N_("knowledgeable")), ("Sulafat", N_("warm")),  # tr: how a voice sounds
)


OPENAI_LIVE_VOICES: tuple[tuple[str, str], ...] = (  # used when the module is not there to ask
    ("marin", N_("natural")), ("cedar", N_("natural")), ("alloy", N_("neutral")), ("ash", N_("clear")),
    ("ballad", N_("warm")), ("coral", N_("friendly")), ("echo", N_("calm")), ("sage", N_("gentle")),
    ("shimmer", N_("bright")), ("verse", N_("expressive")),
)


def neutral_voice_choices(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """A subscriber's voice list: the same voice ids, named by number and how they sound ("Voice 3: Warm"),
    never by the names the voices' maker gives them (core.branding)."""
    rows = [("", tr("Default (Voxling chooses)"))]  # tr: the first choice in a subscriber's list of conversation voices
    for n, (name, character) in enumerate(pairs, 1):
        how = tr(character)
        rows.append((name, tr("Voice {number}: {character}", number=n,  # tr: a voice in a subscriber's list, e.g. "Voice 3: warm"
                              character=how[:1].upper() + how[1:])))
    return rows


def openai_voice_choices(subscriber: bool = False) -> list[tuple[str, str]]:
    """(value, label) for OpenAI Realtime's voices, in the interface language."""
    try:
        from ..brain.live.openai_realtime import REALTIME_VOICES

        pairs = [(name, str(character)) for name, character in REALTIME_VOICES]
    except Exception:  # noqa: BLE001 - the engine module is not there yet
        pairs = list(OPENAI_LIVE_VOICES)
    if subscriber:
        return neutral_voice_choices(pairs)
    rows = [("", tr("Default (OpenAI chooses)"))]  # tr: the first choice in the list of OpenAI conversation voices
    for name, character in pairs:
        rows.append((name, tr("{voice}: {character}", voice=name.capitalize(), character=tr(character))))
    return rows


def live_voice_choices(subscriber: bool = False) -> list[tuple[str, str]]:
    """(value, label) for the conversation voice list, in the interface language."""
    if subscriber:
        return neutral_voice_choices(list(LIVE_VOICES))
    rows = [("", tr(LIVE_VOICE_DEFAULT))]
    for name, character in LIVE_VOICES:
        rows.append((name, tr("{voice}: {character}", voice=name,  # tr: a voice in a list, e.g. "Kore: firm"
                              character=tr(character))))
    return rows


def _mirror_margins(widget: QWidget, left: int, top: int, right: int, bottom: int) -> None:
    """A widget's own contents margins do not follow the layout direction: swap
    the sides while the interface reads right to left."""
    if i18n.is_rtl():
        left, right = right, left
    widget.setContentsMargins(left, top, right, bottom)


def _fit(control: QWidget, width: int, below: bool = False) -> bool:
    """Size a segmented control for its words: ``width`` when they fit, wider
    when they need it. Returns True when it is too wide to sit beside its
    row's words and should go underneath (then it sizes itself)."""
    need = control.minimumSizeHint().width() + 12
    if need <= width:
        control.setFixedWidth(width)
        return below
    if not below and need <= SIDE_CONTROL_MAX:
        control.setFixedWidth(need)
        return False
    return True


class _DeciderTest(QObject):
    """Runs the decision model test off the UI thread; ``done`` comes back on the UI thread."""

    done = Signal(bool, float, str)

    def start(self, settings: Settings, secrets) -> None:
        def work() -> None:
            from ..brain.decide import run_test
            from ..brain.providers.base import close_shared_clients

            async def go():
                try:
                    return await run_test(settings, secrets)
                finally:
                    await close_shared_clients()  # this thread's own loop: nothing else uses its clients

            try:
                ok, ms, text = asyncio.run(go())
            except Exception as exc:  # never the exception text: it could carry a key
                log.warning("the decision model test crashed (%s)", type(exc).__name__)
                ok, ms, text = False, 0.0, N_("The test failed because of a problem inside Voxling.")
            try:
                self.done.emit(ok, float(ms), str(text))
            except RuntimeError:  # the window closed meanwhile
                pass

        threading.Thread(target=work, name="voxling-decider-test", daemon=True).start()


class SettingsWindow(W.Window):
    def __init__(self, ctx: AppContext):
        super().__init__(ctx, tr("Voxling settings"), (940, 680), (820, 560))
        self.bridge = ctx.bridge
        self._loading = False
        self._vendor = ctx.settings.vendor()
        self._fetched: dict[str, list[str]] = {}  # model lists the providers sent back
        self._page_layouts: dict[str, QVBoxLayout] = {}

        root = QHBoxLayout(self.body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        titles = [tr(title) for _key, title in PAGES]
        side = QWidget()
        # Wide enough for the longest page name (the rail elides past that), within reason.
        fm = QFontMetricsF(theme.font(10.5, 600))
        widest = max(fm.horizontalAdvance(t) for t in titles)
        side.setFixedWidth(max(236, min(300, int(widest + 26 + 10 + 8 + 2 * SG.FOCUS_PAD + 28 + 4))))
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(18, 20, 10, 18)
        side_lay.setSpacing(16)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 0)
        brand.setSpacing(10)
        brand.addWidget(W.Mark(24))
        brand.addWidget(W.label(tr("Settings"), "heading", wrap=True), 1)  # tr: heading above the list of settings pages
        side_lay.addLayout(brand)
        side_lay.addSpacing(4)
        self.nav = W.NavRail(titles)
        self.nav.setAccessibleName(tr("Settings pages"))
        side_lay.addWidget(self.nav)
        side_lay.addStretch(1)
        note = W.label(tr("Changes apply right away."), "caption", wrap=True)
        _mirror_margins(note, 8, 0, 0, 0)
        side_lay.addWidget(note)
        root.addWidget(side)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 10, 12, 0)
        bar.addStretch(1)
        bar.addWidget(self.caption_buttons(minimise=True))
        right_lay.addLayout(bar)
        self.stack = SG.FadeStack()
        right_lay.addWidget(self.stack, 1)
        right_lay.addSpacing(10)
        root.addWidget(right, 1)
        self.header_height = 56

        from .spending_page import _StatusRelay

        self._plan_relay = _StatusRelay(self)  # a subscription status fetched on another thread, back on this one
        self._plan_relay.got.connect(self._on_plan_status)
        self._manage_answer = W.Said(self)
        self._manage_answer.said.connect(self._on_manage_said)
        builders = {
            "conversation": self._build_conversation, "models": self._build_models, "voice": self._build_voice,
            "shortcuts": self._build_shortcuts, "safety": self._build_safety, "privacy": self._build_privacy,
            "connections": self._build_connections, "apps": self._build_apps, "workflows": self._build_workflows,
            "spending": self._build_spending, "people": self._build_people,
            "general": self._build_general, "advanced": self._build_advanced, "about": self._build_about,
        }
        for key, _title in PAGES:
            builders[key]()

        self.nav.currentRowChanged.connect(self._on_nav)
        self.bridge.keyCheckResult.connect(self._on_key_result)
        self.bridge.modelsResult.connect(self._on_models)
        # A bound method, not a lambda: Qt drops the connection when this window is deleted, so a mode
        # change after Settings was closed never reaches widgets that no longer exist.
        self.bridge.modeChanged.connect(self._on_mode_changed)

        self.apply_theme()
        self.refresh()
        last = str(W.load_ui_state().get("settings_page", "conversation"))
        self.open_page(last if last in dict(PAGES) else "conversation")
        W.register_window(ctx, self)

    def _on_mode_changed(self, _mode: str) -> None:
        if shiboken6.isValid(self) and shiboken6.isValid(self.conv_mode):
            self.refresh()

    # ------------------------------------------------------------------ scaffolding
    def _new_page(self, key: str, title: str, lead: str = "") -> QVBoxLayout:
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(30, 0, 34, 36)
        lay.setSpacing(10)
        lay.addWidget(W.label(title, "title"))
        if lead:
            lay.addWidget(W.label(lead, "muted", wrap=True))
        lay.addSpacing(6)
        self.stack.addWidget(W.scroll_area(inner))
        self._page_layouts[key] = lay
        return lay

    def _card(self, page: QVBoxLayout, heading: str = "") -> QVBoxLayout:
        head = None
        if heading:
            page.addSpacing(12)  # more room above a heading than below it
            head = W.label(heading, "section", wrap=True)
            _mirror_margins(head, 4, 0, 0, 2)
            page.addWidget(head)
        frame, lay = W.card(18, 14)
        page.addWidget(frame)
        self._last_card = tuple(w for w in (head, frame) if w is not None)  # to hide a whole card later
        return lay

    def subscriber(self) -> bool:
        """A Voxling key is saved: no service, model or company behind Voxling is named (core.branding)."""
        return branding.is_subscriber(self.ctx)

    @staticmethod
    def _rows(card: QVBoxLayout, *rows: QWidget) -> None:
        W.add_rows(card, *rows)

    @staticmethod
    def _fitted_row(title: str, description: str, control: QWidget, width: int, *, below: bool = False) -> QWidget:
        """A setting row whose segmented control is sized for its words: beside
        them while it fits, underneath (at its leading edge) when it does not."""
        below = _fit(control, width, below)
        row = W.setting_row(title, description, control, below=below)
        if below:
            row.layout().setAlignment(control, Qt.AlignmentFlag.AlignLeft)  # leading: mirrors right to left
        return row

    def _save(self) -> None:
        if not self._loading:
            self.bridge.settingsSaved.emit()

    def _set(self, name: str, value) -> None:
        """Change one setting and save, if it really changed."""
        if self._loading:
            return
        if getattr(self.ctx.settings, name) != value:
            setattr(self.ctx.settings, name, value)
            self.bridge.settingsSaved.emit()

    # ------------------------------------------------------------------ navigation
    def page(self) -> str:
        return PAGES[max(0, self.stack.currentIndex())][0]

    def open_page(self, name: str = "") -> None:
        """Show a page by name ("conversation", "models", …). "" keeps the current one."""
        key = (name or "").strip().lower()
        keys = [k for k, _ in PAGES]
        titles = {title.lower(): k for k, title in PAGES}
        titles.update({tr(title).lower(): k for k, title in PAGES})
        key = PAGE_ALIASES.get(key, titles.get(key, key))
        if key in keys:
            row = keys.index(key)
            if key == "privacy" and row == self.nav.currentRow():
                self._load_preference_notes()
            self.nav.setCurrentRow(row)
        elif self.nav.currentRow() < 0:
            self.nav.setCurrentRow(0)
        elif self.page() == "privacy":
            self._load_preference_notes()

    def _on_nav(self, row: int) -> None:
        if row < 0:
            return
        self.stack.direction = 1 if row >= self.stack.currentIndex() else -1
        self.stack.setCurrentIndex(row)
        W.save_ui_state(settings_page=PAGES[row][0])
        self.spending.shown(PAGES[row][0] == "spending")
        if PAGES[row][0] == "voice":
            self._refresh_voice_status()
            self._loading = True
            try:  # the conversation voice may have changed on the Conversation page
                self._fill_voices(self._tts_engine_value())
            finally:
                self._loading = False
        elif PAGES[row][0] == "privacy":
            self._load_preference_notes()
        elif PAGES[row][0] == "connections":
            self.connections.refresh()
        elif PAGES[row][0] == "workflows":
            self.workflows.refresh()
        elif PAGES[row][0] == "people":
            self.people.refresh()  # a job that is running reads the same file
        elif PAGES[row][0] == "apps":
            self.apps.refresh()

    # ------------------------------------------------------------------ Conversation
    def _build_conversation(self) -> None:
        page = self._new_page("conversation", tr("Conversation"),
                              tr("How a conversation with Voxling works. It listens only while a conversation is on."))
        acts = self._card(page, tr("How Voxling acts"))
        self.conv_mode = W.Combo()
        self.conv_mode.setMinimumWidth(240)
        self.conv_mode.set_items([(m, W.mode_label(m)) for m in W.MODE_ORDER])
        self.conv_mode_row = W.setting_row(tr("How Voxling works"), "", self.conv_mode)
        self.conv_fallback = W.Combo()
        self.conv_fallback.setMinimumWidth(240)
        self.conv_fallback.set_items([(v, tr(t)) for v, t in FALLBACK_CHOICES])
        self.conv_fallback_row = W.setting_row(tr("When a step needs your mouse"), "", self.conv_fallback)
        self._rows(acts, self.conv_mode_row, self.conv_fallback_row)
        self.conv_mode.currentIndexChanged.connect(lambda _i: self._pick_mode(self.conv_mode.data()))
        self.conv_fallback.currentIndexChanged.connect(lambda _i: self._pick_fallback(self.conv_fallback.data()))

        how = self._card(page)
        self.interaction = W.Segmented([("live", tr("Talk freely")), ("push", tr("Hold to talk"))])
        self.interaction_row = self._fitted_row(tr("How you talk"), tr(INTERACTION_HELP["live"]), self.interaction, 280)
        self.live_voice = W.Combo()
        self.live_voice.setFixedWidth(280)
        self.live_voice.setAccessibleName(tr("Voice"))
        self.live_speaker = W.Segmented([("auto", tr("Automatic")), ("headphones", tr("Headphones")),
                                         ("speakers", tr("Speakers"))])
        self.speaker_row = self._fitted_row(tr("Headphones or speakers"), tr(SPEAKER_HELP["auto"]), self.live_speaker,
                                            330, below=True)
        self.live_noise_filter = W.Segmented([("standard", tr("Standard")),  # tr: background noise: the usual filter
                                              ("strong", tr("Strong filter"))])  # tr: background noise: filters out more sound
        self.noise_row = self._fitted_row(tr("Background noise"), tr(NOISE_HELP["standard"]),  # tr: a setting: how much background sound Voxling ignores
                                          self.live_noise_filter, 280)
        self.live_echo_cancel = W.Toggle(name=tr("Echo cancellation"))  # tr: a setting: remove Voxling's own voice from the microphone
        self.echo_cancel_row = W.setting_row(
            tr("Echo cancellation"),
            tr("Removes Voxling's own voice from what the microphone hears, so you can interrupt it at a normal "
               "voice. Not needed with headphones."),
            self.live_echo_cancel)
        self.live_voice_detection = W.Segmented([("standard", tr("Standard")),  # tr: voice detection: by loudness
                                                 ("smart", tr("Smart"))])  # tr: voice detection: a speech model tells voices from noise
        self.voice_detection_row = self._fitted_row(tr("Voice detection"),  # tr: a setting: how Voxling notices that you are speaking
                                                    tr(VOICE_DETECTION_HELP["standard"]), self.live_voice_detection, 280)
        self.live_voice_row = W.setting_row(tr("Voice"), tr("The Google voice Voxling talks with in a conversation."),
                                            self.live_voice)
        self.live_talk = W.Segmented([("little", tr("A little")),  # tr: how much Voxling talks while it works: a little
                                      ("lot", tr("A lot"))])  # tr: how much Voxling talks while it works: a lot
        self.live_talk_row = self._fitted_row(tr("Talk while working"),  # tr: a setting: how much Voxling says aloud during a job
                                              tr(TALK_HELP["little"]), self.live_talk, 280)
        self.arabic_dialect = W.Combo()
        self.arabic_dialect.setFixedWidth(280)
        self.arabic_dialect.setAccessibleName(tr("Arabic dialect"))
        self.arabic_dialect_row = W.setting_row(
            tr("Arabic dialect"),  # tr: a setting: which kind of spoken Arabic Voxling uses in a conversation
            tr("How Voxling speaks Arabic in a conversation. Matching follows the dialect you speak."),
            self.arabic_dialect)
        self.live_web_search = W.Toggle(name=tr("Search the web for current facts"))  # tr: a setting
        self.live_captions = W.Toggle(name=tr("Captions on screen"))
        self.live_mute_button = W.Toggle(name=tr("Mute button beside the orb"))  # tr: a setting; the small button that mutes the microphone in a conversation
        self.mute_button_row = W.setting_row(
            tr("Mute button beside the orb"),
            tr("During a conversation, a small button next to the orb mutes your microphone."),
            self.live_mute_button)
        self.live_scroll_list = W.Toggle(name=tr("Show the screen after scrolling"))  # tr: a setting
        self.scroll_list_row = W.setting_row(
            tr("Show the screen after scrolling"),
            tr("After Voxling scrolls a window, what is now on screen comes back with that step, so it needs one "
               "answer less to read it. Makes conversations cost less."), self.live_scroll_list)
        self.live_job_worker = W.Toggle(name=tr("Cheaper model for jobs (test)"))  # tr: a setting; a test feature
        self.job_worker_row = W.setting_row(
            tr("Cheaper model for jobs (test)"),
            tr("Voxling's voice only talks, and each job on the PC runs on a cheaper text model, with the same "
               "questions and checks. Costs less, but is not yet as accurate."),
            self.live_job_worker)
        self.live_job_brain = W.Toggle(name=tr("Hand multi-step jobs to a worker"))  # tr: a setting
        self.job_brain_row = W.setting_row(
            tr("Hand multi-step jobs to a worker"),  # tr: a setting: requests of several steps go to a second model
            tr("A request of two or more steps goes from Voxling's voice to a stronger text model, which plans and "
               "does every step with the same questions and checks, then tells you the result. Each real step "
               "shows beside the orb."),
            self.live_job_brain)
        self.live_job_progress = W.Toggle(name=tr("Say the job's real steps"))  # tr: a setting
        self.job_progress_row = W.setting_row(
            tr("Say the job's real steps"),  # tr: a setting: while a job runs, Voxling says what it is really doing
            tr("While a job runs, Voxling may say each real step as it starts, not only show it beside the orb. It "
               "never describes a step that has not happened. Costs a little more."), self.live_job_progress)
        self.job_model = W.Combo()
        self.job_model.setFixedWidth(280)
        self.job_model.setAccessibleName(tr("Planning model"))
        self.job_model_row = W.setting_row(
            tr("Planning model"),  # tr: a setting: which AI model plans and does the jobs on the PC
            tr("The model that plans and does jobs of several steps with your Gemini key. Neon gets more jobs right "
               "and costs about twice as much for each job."), self.job_model)
        self.job_model.currentIndexChanged.connect(
            lambda _i: self._set("job_model", self.job_model.data() or "gemini-4-hydrogen"))
        self.live_done_gate = W.Toggle(name=tr("No \"done\" before the check"))  # tr: a setting
        self.done_gate_row = W.setting_row(
            tr("No \"done\" before the check"),  # tr: a setting: Voxling never says a job is done before it was checked
            tr("While a job runs, or when a step could not be checked, Voxling holds its voice for about a second "
               "until it knows what it is about to say, so it never tells you something is done before it was "
               "checked. Turn it off if the short wait bothers you."), self.live_done_gate)
        self.live_done_gate.toggled.connect(lambda on: self._set("live_done_gate", bool(on)))
        self.live_job_brain.toggled.connect(lambda on: self._set("live_job_brain", bool(on)))
        self.live_job_progress.toggled.connect(lambda on: self._set("live_job_progress", bool(on)))
        self.live_next_step = W.Toggle(name=tr("Keep stalled jobs moving"))  # tr: a setting
        self.next_step_row = W.setting_row(
            tr("Keep stalled jobs moving"),  # tr: a setting: what Voxling does when it stops partway through a job
            tr("When Voxling stops partway through a job, a quick model works out the next step and Voxling is told "
               "to do it. Costs a little, only when that happens."), self.live_next_step)
        self.live_next_step.toggled.connect(lambda on: self._set("live_next_step", bool(on)))
        self.live_scroll_list.toggled.connect(lambda on: self._set("live_scroll_list", bool(on)))
        self.live_job_worker.toggled.connect(lambda on: self._set("live_job_worker", bool(on)))
        self.web_search_row = W.setting_row(
            tr("Search the web for current facts"),
            tr("For news, weather, prices and other things that change, Voxling asks Google Search. "
               "Everything else it answers from what it knows."), self.live_web_search)
        self._rows(
            how,
            self.interaction_row,
            self.live_voice_row,
            self.live_talk_row,
            self.arabic_dialect_row,
            self.web_search_row,
            self.speaker_row,
            self.echo_cancel_row,
            self.noise_row,
            self.voice_detection_row,
            W.setting_row(tr("Captions on screen"), tr("Shows what you and Voxling say, next to the orb."),
                          self.live_captions),
            self.mute_button_row,
            self.next_step_row,
            self.job_brain_row,
            self.job_model_row,
            self.job_progress_row,
            self.done_gate_row,
            self.scroll_list_row,
            self.job_worker_row,
        )

        # Which AI holds a conversation, and with the provider's own model how it hears and speaks
        # (brain/live/voice_parts.py). Rows show only when they apply.
        talk = self._card(page, tr("Who holds conversations"))  # tr: a group of settings: which AI hears and answers in a conversation
        self.talk_card = self._last_card  # hidden for a subscriber: Voxling holds every conversation
        self.live_engine = W.Combo()
        self.live_engine.setMinimumWidth(300)
        self.live_engine.setAccessibleName(tr("Who holds conversations"))
        self.live_engine_row = W.setting_row(tr("Conversations"), "", self.live_engine, below=True)
        self.live_hear = W.Combo()
        self.live_hear.setFixedWidth(280)
        self.live_hear.setAccessibleName(tr("Hearing you"))
        self.live_hear_row = W.setting_row(tr("Hearing you"),  # tr: a setting: what turns the user's voice into words
                                           tr("What turns your voice into words in a conversation."), self.live_hear)
        self.live_speak = W.Combo()
        self.live_speak.setFixedWidth(280)
        self.live_speak.setAccessibleName(tr("Speaking"))
        self.live_speak_row = W.setting_row(tr("Speaking"),  # tr: a setting: the voice Voxling answers with
                                            tr("The voice Voxling answers with in a conversation."), self.live_speak)
        self.speech_url = W.GlassLineEdit()
        self.speech_url.setFixedWidth(280)
        self.speech_url.setPlaceholderText("http://localhost:8000/v1")
        self.speech_url_row = W.setting_row(
            tr("Speech server"),  # tr: a setting: the address of a speech program the user runs
            tr("The address of a speech program on this PC that hears and speaks, such as Speaches (speaches.ai). "
               "Any model it runs can hear you and answer aloud."), self.speech_url)
        self.talk_note = W.label("", "caption", wrap=True)
        self._rows(talk, self.live_engine_row, self.live_hear_row, self.live_speak_row, self.speech_url_row)
        talk.addWidget(self.talk_note)

        ends = self._card(page, tr("When a conversation ends"))
        self.live_silence_end_s = W.Stepper(10, 600, 60, 10, tr(" s"))  # tr: unit after a number of seconds; keep the leading space
        self.live_max_minutes = W.Stepper(1, 120, 20, 1, tr(" min"))  # tr: unit after a number of minutes; keep the leading space
        self._rows(
            ends,
            W.setting_row(tr("End after silence"), tr("A conversation costs money while it is open, so it ends after "
                                                      "this long with nobody speaking."), self.live_silence_end_s),
            W.setting_row(tr("Longest conversation"), tr("It ends after this long, even while you are still talking."),
                          self.live_max_minutes),
        )
        page.addWidget(W.label(tr("Press Esc twice to end a conversation and stop everything at once."), "caption",
                               wrap=True))
        page.addStretch(1)

        self.interaction.changed.connect(self._on_interaction)
        self.live_voice.currentIndexChanged.connect(lambda _i: self._set("live_voice", self.live_voice.data()))
        self.live_web_search.toggled.connect(lambda on: self._set("live_web_search", bool(on)))
        self.arabic_dialect.currentIndexChanged.connect(
            lambda _i: self._set("arabic_dialect", self.arabic_dialect.data() or "match"))
        self.live_speaker.changed.connect(self._on_speaker)
        self.live_talk.changed.connect(self._on_talk)
        self.live_captions.toggled.connect(lambda on: self._set("live_captions", bool(on)))
        self.live_noise_filter.changed.connect(self._on_noise_filter)
        self.live_echo_cancel.toggled.connect(self._on_echo_cancel)
        self.live_voice_detection.changed.connect(self._on_voice_detection)
        self.live_mute_button.toggled.connect(lambda on: self._set("live_mute_button", bool(on)))
        self.live_silence_end_s.valueChanged.connect(lambda v: self._set("live_silence_end_s", int(v)))
        self.live_max_minutes.valueChanged.connect(lambda v: self._set("live_max_minutes", int(v)))
        self.live_engine.currentIndexChanged.connect(lambda _i: self._on_talk_part("live_engine", self.live_engine))
        self.live_hear.currentIndexChanged.connect(lambda _i: self._on_talk_part("live_hear", self.live_hear))
        self.live_speak.currentIndexChanged.connect(lambda _i: self._on_talk_part("live_speak", self.live_speak))
        self.speech_url.editingFinished.connect(self._on_speech_url)

    def _talk_choices(self, field: str, values: tuple[str, ...], labels: dict[str, str]) -> tuple[list, str]:
        """(items, current) for a hearing or speaking combo: what can work now, plus the current choice."""
        from ..brain.live import voice_parts
        from ..brain.providers.base import read_key
        from ..voice.stt import local_available

        current = str(getattr(self.ctx.settings, field, "auto") or "auto").split(":", 1)[0].strip().lower()
        current = current if current in values else "auto"
        items = []
        for value in values:
            usable = {"local": local_available, "server": lambda: True, "windows": lambda: True,
                      "auto": lambda: True}.get(value)
            ok = usable() if usable is not None else bool(read_key(self.ctx.secrets, voice_parts.KEY_NAMES.get(value, value)))
            if ok or value == current:
                items.append((value, labels[value]))
        return items, current

    def _load_talk(self) -> None:
        """The "Who holds conversations" card: the engine, and with the provider's own model its parts."""
        from ..brain.live import engines, voice_parts
        from ..brain.providers.catalog import info

        s = self.ctx.settings
        engine = engines.conversation_engine(s, self.ctx.secrets)
        row = info(voice_parts.chat_vendor(s))
        service = tr(row.label) if row is not None else s.vendor()
        choices = engines.engine_choices(s, self.ctx.secrets)
        engine_labels = {
            "auto": tr("Automatic (recommended)"),  # tr: who holds conversations
            "own": tr("{service}, hearing and speaking separately", service=service),  # tr: who holds conversations; {service} is the chosen AI, such as Claude
            "gemini": tr("Gemini Live with your saved key (quickest)"),  # tr: who holds conversations
            "openai": tr("OpenAI Realtime with your saved key (quickest)"),  # tr: who holds conversations
        }
        chosen = str(getattr(s, "live_engine", "auto") or "auto")
        chosen = chosen if chosen in choices else "auto"
        self.live_engine.set_items([(c, engine_labels[c]) for c in choices], chosen)
        self.live_engine_row.setVisible(bool(choices))
        own = engine == "own"
        names = {row.id: row.label for row in W.catalog()}  # product names, as the service list shows them
        hear_labels = {"auto": tr("Automatic"), "local": tr("Whisper on this PC"), "groq": names["groq"],
                       "openai": names["openai"], "gemini": names["gemini"], "openrouter": names["openrouter"],
                       "server": tr("Your speech server")}
        speak_labels = {"auto": tr("Automatic"), "windows": tr("Windows voices (free, stay on this PC)"),
                        "groq": tr("Groq voices (English and Arabic)"), "openai": names["openai"],
                        "gemini": names["gemini"], "server": tr("Your speech server")}
        items, current = self._talk_choices("live_hear", voice_parts.HEAR_CHOICES, hear_labels)
        self.live_hear.set_items(items, current)
        hear = voice_parts.hear_part(s, self.ctx.secrets)
        speak = voice_parts.speak_part(s, self.ctx.secrets)
        if current == "auto" and hear.engine:
            self.live_hear.setToolTip(tr("Now: {service}", service=tr(hear.label)))  # tr: what the automatic choice uses right now
        items, current = self._talk_choices("live_speak", voice_parts.SPEAK_CHOICES, speak_labels)
        self.live_speak.set_items(items, current)
        if current == "auto" and speak.engine:
            self.live_speak.setToolTip(tr("Now: {service}", service=tr(speak.label)))  # tr: what the automatic choice uses right now
        url = voice_parts.speech_url(s)
        if not self.speech_url.hasFocus():
            self.speech_url.setText(url)
        self.live_hear_row.setVisible(own)
        self.live_speak_row.setVisible(own)
        self.speech_url_row.setVisible(own and bool(url or "server" in (hear.engine, speak.engine)
                                                    or str(s.live_hear).startswith("server")
                                                    or str(s.live_speak).startswith("server")))
        if own:
            lines = [tr(line) for line in voice_parts.describe(s, self.ctx.secrets) if line]
        else:
            lines = [tr(engines.note(s, self.ctx.secrets))]
        self.talk_note.setText(" ".join(lines))

    def _on_talk_part(self, field: str, combo) -> None:
        if self._loading:
            return
        value = combo.data() or "auto"
        old = str(getattr(self.ctx.settings, field, "auto") or "auto")
        if old.split(":", 1)[0] == value:
            return  # the same engine: keep a model or voice typed into the settings file
        self._set(field, value)
        self._loading = True
        try:
            self._load_talk()
            self._load_live_model()
        finally:
            self._loading = False

    def _on_speech_url(self) -> None:
        if self._loading:
            return
        from ..brain.live.voice_parts import SPEECH_URL_KEY

        url = self.speech_url.text().strip()
        urls = dict(self.ctx.settings.base_urls)
        if url:
            urls[SPEECH_URL_KEY] = url
        else:
            urls.pop(SPEECH_URL_KEY, None)
        self._set("base_urls", urls)
        self._loading = True
        try:
            self._load_talk()
        finally:
            self._loading = False

    def _load_conversation(self) -> None:
        s = self.ctx.settings
        self._load_conversation_acts()
        mode = s.interaction if s.interaction in ("live", "push") else "live"
        self.interaction.set_value(mode)
        self.interaction_row.description_label.setText(tr(INTERACTION_HELP[mode]))
        from ..brain.live.engines import conversation_vendor

        engine = conversation_vendor(*self._engine_view())
        sub = self.subscriber()
        voices = openai_voice_choices(sub) if engine == "openai" else live_voice_choices(sub)
        if s.live_voice and s.live_voice not in dict(voices) and engine != "openai":
            # A name typed in an older version.
            voices.append((s.live_voice, tr("Your own voice choice") if sub else s.live_voice))  # tr: a subscriber's voice typed into the settings file
        self.live_voice.set_items(voices, s.live_voice if s.live_voice in dict(voices) else "")
        if sub:
            self.live_voice_row.description_label.setText(tr("The voice Voxling talks with in a conversation."))
        else:
            self.live_voice_row.description_label.setText(
                tr("The OpenAI voice Voxling talks with in a conversation.") if engine == "openai"
                else tr("The Google voice Voxling talks with in a conversation."))
        W.show_row(self.web_search_row, not sub)  # a plan has no search inside a conversation
        for w in self.talk_card:
            w.setVisible(not sub)
        self.live_web_search.set_checked(bool(getattr(s, "live_web_search", True)))
        talk = getattr(s, "live_talk", "little")
        talk = talk if talk in TALK_HELP else "little"
        self.live_talk.set_value(talk)
        self.live_talk_row.description_label.setText(tr(TALK_HELP[talk]))
        dialect = getattr(s, "arabic_dialect", "match")
        dialect = dialect if dialect in dict(ARABIC_DIALECT_CHOICES) else "match"
        self.arabic_dialect.set_items([(k, tr(v)) for k, v in ARABIC_DIALECT_CHOICES], dialect)
        # Only when the conversation speaks Arabic: Voxling's language is Arabic, or the speech language is.
        speaks_arabic = (s.language or "").lower().startswith("ar") or i18n.resolve(s.ui_language) == "ar"
        self.arabic_dialect_row.setVisible(speaks_arabic)
        speaker = s.live_speaker if s.live_speaker in SPEAKER_HELP else "auto"
        self.live_speaker.set_value(speaker)
        self.live_echo_cancel.set_checked(bool(getattr(s, "live_echo_cancel", True)))
        self._speaker_help(speaker)
        detection = getattr(s, "live_voice_detection", "standard")
        detection = detection if detection in VOICE_DETECTION_HELP else "standard"
        self.live_voice_detection.set_value(detection)
        self.voice_detection_row.description_label.setText(tr(VOICE_DETECTION_HELP[detection]))
        self.live_captions.set_checked(s.live_captions)
        noise = getattr(s, "live_noise_filter", "standard")
        noise = noise if noise in NOISE_HELP else "standard"
        self.live_noise_filter.set_value(noise)
        self.noise_row.description_label.setText(tr(NOISE_HELP[noise]))
        self.live_mute_button.set_checked(bool(getattr(s, "live_mute_button", True)))
        self.live_scroll_list.set_checked(bool(getattr(s, "live_scroll_list", True)))
        self.live_next_step.set_checked(bool(getattr(s, "live_next_step", True)))
        self.live_job_worker.set_checked(bool(getattr(s, "live_job_worker", False)))
        self.live_job_brain.set_checked(bool(getattr(s, "live_job_brain", True)))
        self.live_done_gate.set_checked(bool(getattr(s, "live_done_gate", True)))
        planner = getattr(s, "job_model", "gemini-4-hydrogen")
        self.job_model.set_items([(k, tr(v)) for k, v in PLANNING_MODELS],
                                 planner if planner in dict(PLANNING_MODELS) else "gemini-4-hydrogen")
        # The worker runs on Google's models: with another provider that provider's own model does every job.
        from ..brain.live.engines import worker_provider

        worker = self.subscriber() or worker_provider(s)
        for row in (self.job_brain_row, self.job_progress_row, self.job_worker_row):
            W.show_row(row, worker)
        W.show_row(self.job_model_row, worker and bool(getattr(s, "live_job_brain", True)) and not self.subscriber())
        self.live_job_progress.set_checked(bool(getattr(s, "live_job_progress", False)))
        self.live_silence_end_s.set_value(s.live_silence_end_s)
        self.live_max_minutes.set_value(s.live_max_minutes)
        self._load_talk()

    def _on_interaction(self, value: str) -> None:
        self.interaction_row.description_label.setText(tr(INTERACTION_HELP.get(value, "")))
        self._set("interaction", value)
        self._load_shortcut_words()

    def _on_noise_filter(self, value: str) -> None:
        value = value if value in NOISE_HELP else "standard"
        self.noise_row.description_label.setText(tr(NOISE_HELP[value]))
        self._set("live_noise_filter", value)

    def _on_talk(self, value: str) -> None:
        value = value if value in TALK_HELP else "little"
        self.live_talk_row.description_label.setText(tr(TALK_HELP[value]))
        self._set("live_talk", value)

    def _on_speaker(self, value: str) -> None:
        self._speaker_help(value)
        self._set("live_speaker", value)

    def _speaker_help(self, value: str) -> None:
        """The headphones-or-speakers line, which depends on echo cancellation too; that row hides with
        headphones chosen (there is no echo to cancel)."""
        cancel = self.live_echo_cancel.isChecked()
        text = SPEAKER_HELP_CANCEL if value == "speakers" and cancel else SPEAKER_HELP.get(value, "")
        self.speaker_row.description_label.setText(tr(text))
        self.echo_cancel_row.setVisible(value != "headphones")

    def _on_echo_cancel(self, on: bool) -> None:
        self._set("live_echo_cancel", bool(on))
        self._speaker_help(self.live_speaker.value())

    def _on_voice_detection(self, value: str) -> None:
        value = value if value in VOICE_DETECTION_HELP else "standard"
        self.voice_detection_row.description_label.setText(tr(VOICE_DETECTION_HELP[value]))
        self._set("live_voice_detection", value)

    # ------------------------------------------------------------------ Models
    def _build_models(self) -> None:
        page = self._new_page("models", tr("Your key"), tr("Voxling uses your own key to understand you, see your "
                                                           "screen and decide what to do. One Gemini or OpenAI key "
                                                           "covers it all, conversations included."))
        self.models_lead = page.itemAt(1).widget()
        # A subscriber's plan, in place of the services: only "Voxling" is named (core.branding).
        plan_card = self._card(page)
        self.plan_card = self._last_card
        self.plan_name = W.label("", "strong", wrap=True)
        self.plan_row = W.setting_row(tr("Voxling subscription"), "", self.plan_name)  # tr: a row on the Your key page for a subscriber
        self.manage_plan = W.button(tr("Manage subscription"), "secondary")  # tr: opens the page to change or cancel the plan and see invoices
        self.manage_plan.clicked.connect(self._manage_plan)
        self.manage_row = W.setting_row(tr("Your plan"), tr("Change or cancel your plan, and see your invoices."),  # tr: the Voxling subscription plan
                                        self.manage_plan)
        self._rows(plan_card, self.plan_row, self.manage_row)
        self._plan_status = None
        self._picks_voxling = False  # "Voxling key" is chosen in the list of services, and none is saved yet
        card = self._card(page)
        self.provider = W.Combo()
        self.provider.setMinimumWidth(300)
        self.provider_row = W.setting_row(tr("Service"), "", self.provider, below=True)  # tr: the AI service whose key is used
        self.base_url = W.GlassLineEdit()
        self.base_url.setMinimumWidth(300)
        self.base_url_row = W.setting_row(tr("Address"), tr("Where the server on your network listens."), self.base_url)
        self.key = W.KeyField(self.ctx, saved_note=tr("Voxling does not show it again."))
        self.key_row = W.setting_row(tr("Key"), tr("Kept in Windows Credential Manager, never in a file."), self.key,
                                     below=True)
        self.open_models_button = W.button(tr("Open the guide"), "secondary")  # tr: opens the guide to open models
        self.open_models_row = W.setting_row(tr("Open models"), "", self.open_models_button)  # tr: free AI models that run on this PC or on Groq
        self._rows(card, self.provider_row, self.base_url_row, self.key_row, self.open_models_row)
        self._guide = None

        self.where = W.StatusLine()
        _mirror_margins(self.where, 6, 4, 0, 0)
        page.addWidget(self.where)

        speed_card = self._card(page)
        self.planner_speed = W.Segmented([("fast", tr("Fast")), ("balanced", tr("Balanced")),
                                          ("careful", tr("Careful"))])  # tr: how fast Voxling works on typed requests and long jobs
        self.speed_row = self._fitted_row(tr("Speed"), tr(SPEED_HELP["balanced"]), self.planner_speed, 300)
        self._rows(speed_card, self.speed_row)
        self.planner_speed.changed.connect(self._on_planner_speed)

        # Names of the service's own versions: for people who know them. The defaults just work.
        tune = self._card(page, tr("For experts"))
        self.tune_card = self._last_card  # a subscriber has no models to pick
        tune.addWidget(W.label(tr("Voxling picks all of these for you. Change them only if you know you need to."),
                               "muted", wrap=True))
        self.model = W.ModelPicker()
        self.model.setMinimumWidth(280)
        self.model_row = W.setting_row(tr("Model"), tr("The version of the service Voxling uses. Pick one from the list "
                                                       "or type its name."), self.model)
        self.effort = W.Segmented([("low", tr("Quick")), ("medium", tr("Balanced")), ("high", tr("Careful"))])  # tr: how carefully the AI thinks
        self.fast = W.GlassLineEdit()
        self.fast.setPlaceholderText(tr("Automatic"))
        self.fast.setFixedWidth(280)
        self.live_model = W.GlassLineEdit()
        self.live_model.setFixedWidth(280)
        self.live_model.setPlaceholderText(Settings().live_model)
        self.live_model_row = W.setting_row(tr("Model for conversations"), "", self.live_model)
        self._rows(
            tune,
            self.model_row,
            self._fitted_row(tr("How carefully it thinks"), tr("Used when Speed is Balanced. Careful takes longer. "
                                                                 "Some services ignore this."),
                             self.effort, 280),
            W.setting_row(tr("Model for quick checks"), tr("A smaller, faster version for quick checks. Leave it empty "
                                                           "and Voxling picks one."), self.fast),
            self.live_model_row,
        )
        page.addStretch(1)

        self.provider.currentIndexChanged.connect(lambda _i: self._on_provider(self.provider.data()))
        self.model.committed.connect(self._on_model)
        self.model.refreshRequested.connect(lambda: self.bridge.modelsRequested.emit(self._vendor, self._typed_key()))
        self.base_url.editingFinished.connect(self._on_base_url)
        self.key.changed.connect(self._on_key_changed)
        self.key.testRequested.connect(self._test_key)
        self.open_models_button.clicked.connect(lambda: self.open_models_guide())
        self.effort.changed.connect(lambda v: self._set("effort", v))
        self.fast.editingFinished.connect(self._on_fast)
        self.live_model.editingFinished.connect(self._on_live_model)

    def _live_engine(self) -> str:
        from ..brain.live.engines import conversation_vendor

        return conversation_vendor(*self._engine_view())

    def _load_live_model(self) -> None:
        """The conversation model follows the provider: Gemini Live, OpenAI Realtime, or none."""
        from ..brain.live import engines

        s = self.ctx.settings
        live = self._live_engine()
        self.live_model.setEnabled(bool(live))
        if not self.live_model.hasFocus():
            self.live_model.setText(engines.model_for(s, live) if live else "")
        models = engines.models_for(live)
        own = engines.conversation_engine(s, self.ctx.secrets) == "own"
        self.live_model.setPlaceholderText(models[0] if models else tr("The main model") if own  # tr: conversations use the model chosen above
                                           else tr("Not available"))  # tr: no conversation model
        about = tr(engines.note(s, self.ctx.secrets))
        if live and len(models) > 1:
            about += " " + tr("Options: {models}.", models=", ".join(models))  # tr: {models} lists model names
        self.live_model_row.description_label.setText(about)
        self.live_model_row.description_label.setVisible(True)

    def _on_live_model(self) -> None:
        from ..brain.live import engines

        live = self._live_engine()
        if not live:
            return
        engines.set_model(self.ctx.settings, live, self.live_model.text())  # .live_model, or .live_models[engine]
        self.bridge.settingsSaved.emit()

    def _typed_key(self) -> str:
        return self.key.typed_key() if self.key.stack.currentIndex() == 0 else ""

    def _load_models(self) -> None:
        s = self.ctx.settings
        sub = self.subscriber()
        for w in (*self.plan_card, *self.tune_card):
            w.setVisible(sub if w in self.plan_card else not sub)
        if sub:
            self._load_plan()
            return
        self.key_row.description_label.setText(tr("Kept in Windows Credential Manager, never in a file."))
        self.models_lead.setText(tr("Voxling uses your own key to understand you, see your screen and decide what to "
                                    "do. One Gemini or OpenAI key covers it all, conversations included."))
        W.show_row(self.provider_row, True)
        self.key_row._sep.setVisible(True)
        rows = [(W.VOXLING_KEY.id, tr("Voxling key (from your subscription email)"))]  # tr: the first choice in the list of services on the Your key page
        rows += [(info.id, W.provider_label(info)) for info in W.catalog()]
        vendor = "demo" if W.is_demo(s.vendor()) else s.vendor()
        if self._picks_voxling:  # chosen in the list; it counts once the key is saved
            vendor = W.VOXLING_KEY.id
        if vendor not in [r[0] for r in rows]:
            rows.append((vendor, vendor))
        self.provider.set_items(rows, vendor)
        self._show_vendor(vendor, s.model())
        if self.effort.value() != s.effort and s.effort in self.effort.values():
            self.effort.set_value(s.effort)
        speed = s.planner_speed if s.planner_speed in SPEED_HELP else "balanced"
        if self.planner_speed.value() != speed:
            self.planner_speed.set_value(speed)
        self.speed_row.description_label.setText(tr(SPEED_HELP[speed]))
        if not self.fast.hasFocus():
            self.fast.setText(self._fast_display(s.fast_provider))
        self._load_live_model()

    def _engine_view(self) -> tuple[Any, Any]:
        """The settings and keys as conversations, jobs and voices see them (a Voxling key decides some)."""
        return service.engine_settings(self.ctx.settings, self.ctx.secrets), service.engine_secrets(self.ctx.secrets)

    def _load_plan(self) -> None:
        """A subscriber's Your key page: the plan, Manage subscription and the Voxling key. No service list,
        no model pickers, no address."""
        from ..core import subscription as S

        self.models_lead.setText(tr("Your Voxling subscription covers understanding you, seeing your screen and "
                                    "conversations. One thing is not included: Voxling does not look facts up on the "
                                    "web by itself during a conversation. It offers to open a web search instead."))
        for row in (self.provider_row, self.base_url_row, self.open_models_row):
            W.show_row(row, False)
        self.key_row._sep.setVisible(False)  # the key is the card's first row
        if self.key.info is not W.VOXLING_KEY:
            self.key.set_provider(W.VOXLING_KEY)
        self.key_row.title_label.setText(tr("Voxling key"))  # tr: the key from the Voxling subscription email
        self.key_row.description_label.setText(
            tr("Kept in Windows Credential Manager, never in a file. To use a key of your own instead, remove this one."))
        self.key_row.description_label.setVisible(True)
        sub = S.subscription()
        self._plan_status = sub.cached(self.ctx.secrets)
        self._show_plan_status()
        sub.refresh(self.ctx.secrets, self._plan_relay.got.emit)
        speed = self.ctx.settings.planner_speed if self.ctx.settings.planner_speed in SPEED_HELP else "balanced"
        if self.planner_speed.value() != speed:
            self.planner_speed.set_value(speed)
        self.speed_row.description_label.setText(tr(SPEED_HELP[speed]))
        self._show_where()

    def _show_plan_status(self) -> None:
        st = self._plan_status
        self.plan_name.setText(st.plan if st is not None else tr("Voxling subscription"))  # tr: shown while the plan's name is not known
        self.plan_row.description_label.setText(self._plan_words())
        self.plan_row.description_label.setVisible(bool(self.plan_row.description_label.text()))
        self.manage_plan.setEnabled(st is not None and st.can_manage)
        self.manage_row.description_label.setText(
            tr("Change or cancel your plan, and see your invoices. The link comes by email.") if st is not None and st.can_manage  # tr: under Manage subscription
            else tr("This opens once Voxling reaches your account."))  # tr: under Manage subscription while the account can't be reached

    def _plan_words(self) -> str:
        """Under the plan's name: the share used and the day it starts again or the plan ends, or what is wrong."""
        from ..core import subscription as S
        from .spending_window import first_days_text, percent_text, renewal_text

        problem = S.subscription().problem(self.ctx.secrets)
        st = self._plan_status
        if st is None:
            return tr(service.sentence(problem)) if problem is not None else ""
        words = [tr("The settings file names another address for Voxling's service. Voxling does not send your key there.")] \
            if service.address_ignored() else []  # tr: a warning in Settings > Your key
        words += [] if st.active else [tr("Your plan is not active, so Voxling can't work with this key. Manage "
                                         "subscription shows why.")]  # tr: "Manage subscription" is a button; use its translation
        used = tr("{percent} of this month's allowance used", percent=percent_text(st.used_share))
        return " ".join([*words, " · ".join(x for x in (used, renewal_text(st)) if x), *filter(None, [first_days_text(st)])])

    def _on_plan_status(self, status: object) -> None:
        from ..core import subscription as S

        if not shiboken6.isValid(self) or not shiboken6.isValid(self.plan_name):
            return
        self._plan_status = status if isinstance(status, S.SubscriptionStatus) else None
        self._show_plan_status()

    def _on_manage_said(self, _level: str, message: str, hint: str) -> None:
        if shiboken6.isValid(self) and shiboken6.isValid(self.manage_plan):
            self.manage_row.description_label.setText(" ".join(tr(x) for x in (message, hint) if x))

    def _manage_plan(self) -> None:
        st = self._plan_status
        if st is not None and st.can_manage:
            W.manage_subscription(self.ctx, self._manage_answer.said)

    def _show_vendor(self, vendor: str, model: str) -> None:
        s = self.ctx.settings
        self._picks_voxling = vendor == W.VOXLING_KEY.id
        for w in self.tune_card:
            w.setVisible(not self._picks_voxling)
        if self._picks_voxling:
            self._show_voxling_choice()
            return
        info = W.provider_info(vendor)
        changed = vendor != self._vendor or self.key.info is not info
        self._vendor = vendor
        if changed or not self.model.combo.hasFocus():
            self.model.set_models(self._fetched.get(vendor) or (info.models if info else ()), model)
        W.show_row(self.model_row, not W.is_demo(vendor))
        show_url = vendor in W.BASE_URL_VENDORS
        W.show_row(self.base_url_row, show_url)
        if show_url and not self.base_url.hasFocus():
            self.base_url.setPlaceholderText(W.BASE_URL_VENDORS[vendor])
            self.base_url.setText(s.base_urls.get(vendor, ""))
        if changed:
            self.key.set_provider(info)
        self.key_row.title_label.setText(tr("Key") if (info is None or info.key_name) else tr("No key needed"))
        self.key_row.description_label.setVisible(bool(info is None or info.key_name))
        self._show_open_models(vendor)
        self._show_where()

    def _show_where(self) -> None:
        """Where the screen and the voice go, and under a program on this PC, that nothing leaves it while that is
        true of the model chosen in it."""
        self.where.set("info", W.privacy_sentence(self.ctx.settings, self.ctx.secrets))
        if self._picks_voxling:
            return
        info = W.provider_info(self._vendor)
        here = W.model_is_here(info, self.ctx.settings)
        note = W.provider_note(info) if here else ""
        self.provider_row.description_label.setText(note)
        self.provider_row.description_label.setVisible(bool(note))
        self.key.runs_here(here)

    def _show_voxling_choice(self) -> None:
        """"Voxling key" is picked in the list and none is saved: only the field to paste it in."""
        self._vendor = W.VOXLING_KEY.id
        self.provider_row.description_label.setText(
            tr("One key for everything, with nothing else to set up. Paste the key from your email, and Voxling "
               "checks it and shows your plan."))  # tr: under "Voxling key" in the list of services
        self.provider_row.description_label.setVisible(True)
        for row in (self.base_url_row, self.open_models_row):
            W.show_row(row, False)
        if self.key.info is not W.VOXLING_KEY:
            self.key.set_provider(W.VOXLING_KEY)
        self.key_row.title_label.setText(tr("Voxling key"))
        self.key_row.description_label.setVisible(True)
        self._show_where()

    def _show_open_models(self, vendor: str) -> None:
        """The open models guide row: only for a service that runs open models."""
        show = vendor in OPEN_MODEL_ROUTES
        W.show_row(self.open_models_row, show)
        if not show:
            return
        if vendor == "groq":
            text = tr("Which of Groq's open models to use for each job, and what works less well.")
        else:
            om = _open_models()
            text = tr("Free models that suit this PC. We recommend {model}. The guide shows what to download "
                      "for each job, and what works less well.", model=om.recommended_model(vendor, om.pc_tier()))  # tr: {model} is a model id such as qwen3-vl:8b
        self.open_models_row.description_label.setText(text)
        self.open_models_row.description_label.setVisible(True)

    def open_models_guide(self, route: str = "") -> None:
        """Open the open models guide (one window, reused), showing ``route`` or the service in use."""
        from .open_models_guide import open_guide

        route = route if route in OPEN_MODEL_ROUTES else self._vendor
        guide = self._guide = open_guide(self.ctx, route)  # the one guide, also after Settings was rebuilt
        guide.present()

    def _on_provider(self, vendor: str) -> None:
        if self._loading or not vendor:
            return
        if vendor == W.VOXLING_KEY.id:  # nothing changes until its key is saved
            self._show_vendor(vendor, "")
            return
        if self._picks_voxling and vendor == self.ctx.settings.vendor():  # back to the service in use, as it was
            self._loading = True
            self._show_vendor(vendor, self.ctx.settings.model())
            self._loading = False
            return
        info = W.provider_info(vendor)
        model = (info.default_model or (info.models[0] if info.models else "")) if info else ""
        if vendor in OPEN_MODEL_ROUTES:  # the open model that suits this PC (a smaller one on a small PC)
            om = _open_models()
            model = om.recommended_model(vendor, om.pc_tier()) or model
        if vendor != self.ctx.settings.vendor():
            self.ctx.settings.fast_provider = ""  # a quick model of the old provider would keep sending there
        self.ctx.settings.provider = f"{vendor}:{model}"
        self._loading = True
        self._show_vendor(vendor, model)
        self._loading = False
        self.bridge.settingsSaved.emit()

    def _on_model(self, text: str) -> None:
        if self._loading:
            return
        self._set("provider", f"{self._vendor}:{text}")
        self._show_where()

    def _on_base_url(self) -> None:
        if self._loading:
            return
        url = self.base_url.text().strip()
        urls = dict(self.ctx.settings.base_urls)
        if url:
            urls[self._vendor] = url
        else:
            urls.pop(self._vendor, None)
        self._set("base_urls", urls)
        self._show_where()

    def _fast_display(self, spec: str) -> str:
        prefix = self._vendor + ":"
        return spec[len(prefix):] if spec.startswith(prefix) else spec

    def _on_fast(self) -> None:
        if self._loading:
            return
        text = self.fast.text().strip()
        if text:
            known = [info.id for info in W.catalog()]
            if text.split(":", 1)[0] not in known:
                text = f"{self._vendor}:{text}"
        self._set("fast_provider", text)

    def _on_key_changed(self) -> None:
        # The key itself lives in the secret store; saving tells the controller to pick it up.
        self._picks_voxling = False
        self.bridge.settingsSaved.emit()
        if self.key.info is W.VOXLING_KEY:
            self.refresh()  # saved: the plan shows; removed: the services and models show again
            return
        self._refresh_voice_status()
        self._show_where()
        self._load_privacy()

    def _test_key(self, typed: str) -> None:
        if self.key.info is W.VOXLING_KEY:
            self.bridge.keyCheckRequested.emit(W.VOXLING_KEY.id, "", typed)
            return
        self.bridge.keyCheckRequested.emit(self._vendor, self.model.text(), typed)

    def _on_key_result(self, vendor: str, ok: bool, message: str) -> None:
        if vendor == W.VOXLING_KEY.id:
            if self.key.info is W.VOXLING_KEY and self.key.is_testing():
                if ok and self.key.typed_key() and not self.key.save_typed():
                    return  # Windows did not keep it: the field says so
                self.key.set_result(ok, tr(message))
            return
        if vendor == self._vendor and self.key.is_testing():
            if not ok and self.key.wait_for_new_key(message):
                return  # a new Google key that is still being switched on: it is tested again
            # The sentence comes from the key check outside the UI (English): a catalogue entry is used if one exists.
            self.key.set_result(ok, tr(message))

    def _on_models(self, vendor: str, models: list) -> None:
        names = [str(m) for m in models if str(m).strip()]
        if names:
            self._fetched[vendor] = names
        if vendor == self._vendor:
            self.model.set_models(names or self.model.models())

    # ------------------------------------------------------------------ Voice
    def _build_voice(self) -> None:
        page = self._new_page("voice", tr("Voice"))
        self.voice_lead = W.label("", "muted", wrap=True)  # who hears you depends on the provider: set on load
        page.insertWidget(1, self.voice_lead)
        hear = self._card(page, tr("Listening@@heading of the Voice page group about how Voxling hears you"))
        self.stt = W.Combo()
        self.stt.setMinimumWidth(300)
        self.language = W.Combo()
        self.language.setMinimumWidth(300)
        self.mic_status = W.StatusLine()
        self.stt_status = W.StatusLine()
        status = QWidget()
        st = QVBoxLayout(status)
        st.setContentsMargins(0, 0, 0, 0)
        st.setSpacing(8)
        st.addWidget(self.mic_status)
        st.addWidget(self.stt_status)
        self._rows(
            hear,
            W.setting_row(tr("Speech to text"), tr("What turns your voice into words."), self.stt),
            status,
            W.setting_row(tr("Language"), tr("The language you speak to Voxling. Detecting takes a little longer."),  # tr: the language the user speaks
                          self.language),
        )

        speak = self._card(page, tr("Reading answers aloud@@heading of the Voice page group about spoken replies"))
        self.tts_enabled = W.Toggle(name=tr("Spoken replies"))
        self.tts_engine = W.Combo()
        self.tts_engine.setMinimumWidth(300)
        self.tts_engine.set_items((("match", tr("Same voice as conversations")),
                                   ("windows", tr("Windows voices (free, stay on this PC)"))))
        self.tts_voice = W.Combo()
        self.tts_voice.setMinimumWidth(300)
        rate = QWidget()
        rl = QHBoxLayout(rate)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(12)
        self.tts_rate = W.Slider(50, 200, 100)
        self.tts_rate.setSingleStep(5)
        self.tts_rate.setPageStep(25)
        self.tts_rate.setFixedWidth(230)
        self.tts_rate_label = W.label(self._rate_text(1.0), "muted")
        self.tts_rate_label.setMinimumWidth(44)  # grows with a longer translation; digits keep one width
        self.tts_rate_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        rl.addWidget(self.tts_rate)
        rl.addWidget(self.tts_rate_label)
        self.test_voice = W.button(tr("Test voice"))
        self.tts_engine_row = W.setting_row(tr("Speak with"), "", self.tts_engine)
        self.tts_voice_row = W.setting_row(tr("Voice"), "", self.tts_voice)
        self.tts_rate_row = W.setting_row(tr("Speed"), "", rate)  # tr: how fast the voice speaks
        self.voice_rows = [
            self.tts_engine_row,
            self.tts_voice_row,
            self.tts_rate_row,
            W.setting_row(tr("Hear it"), tr("Says one short sentence."), self.test_voice),
        ]
        self.tts_rate.setAccessibleName(tr("Speed"))
        self.tts_enabled_row = W.setting_row(tr("Spoken replies"), tr("For typed requests and hold-to-talk."),
                                             self.tts_enabled)
        # Under the words of the first row: where the voice of a conversation is chosen instead.
        self.open_conversation_voice = W.LinkButton(tr("Choose the conversation voice"))  # tr: opens the Conversation page of Settings
        self.open_conversation_voice.clicked.connect(lambda: self.open_page("conversation"))
        self.tts_enabled_row.layout().itemAt(0).layout().addWidget(self.open_conversation_voice, 0,
                                                                   Qt.AlignmentFlag.AlignLeft)
        self._rows(speak, self.tts_enabled_row, *self.voice_rows)
        page.addStretch(1)

        self.stt.currentIndexChanged.connect(lambda _i: self._on_stt())
        self.language.currentIndexChanged.connect(lambda _i: self._set("language", self.language.data()))
        self.tts_enabled.toggled.connect(self._on_tts_enabled)
        self.tts_engine.currentIndexChanged.connect(lambda _i: self._on_tts_engine())
        self.tts_voice.currentIndexChanged.connect(lambda _i: self._on_tts_voice())
        self.tts_rate.valueChanged.connect(self._on_rate_moved)
        self.tts_rate.sliderReleased.connect(self._commit_rate)
        self._rate_timer = QTimer(self)
        self._rate_timer.setSingleShot(True)
        self._rate_timer.setInterval(400)
        self._rate_timer.timeout.connect(self._commit_rate)
        self.test_voice.clicked.connect(self._test_voice)

    @staticmethod
    def _rate_text(rate: float) -> str:
        return tr("{speed}×", speed=f"{rate:.1f}")  # tr: speaking speed, e.g. "1.5×" (one and a half times normal)

    def _stt_choices(self) -> list[tuple[str, str]]:
        """What can turn speech into text with this provider and these keys: services without a saved key are
        left out (unless chosen already), and Automatic says what it picks right now."""
        from ..brain.providers.base import read_key

        s, secrets = self._engine_view()
        current = s.stt or "auto"
        sub = self.subscriber()
        rows = [(value, tr(text)) for value, text in STT_BASE]
        cloud = [(spec, label) for spec, label in W.stt_choices()
                 if not sub and (spec == current or read_key(secrets, spec.split(":", 1)[0]))]
        rows[1:1] = cloud
        try:
            from ..voice.stt import LABELS as STT_LABELS, resolve_auto

            auto = resolve_auto(s, secrets)
        except Exception:  # noqa: BLE001 - the voice module isn't there
            auto, STT_LABELS = None, {}
        if auto:
            vendor = auto.split(":", 1)[0]
            now = tr("on this PC") if vendor == "local" else STT_LABELS.get(vendor, vendor)  # tr: where speech is turned into text
            if sub and vendor != "local":
                now = branding.PUBLIC_NAME
            rows[0] = ("auto", tr("Automatic (now: {service})", service=now))  # tr: {service} is where speech goes now
        if current not in [r[0] for r in rows]:
            rows.append((current, branding.PUBLIC_NAME if sub else current))
        return rows

    def _tts_engine_value(self) -> str:
        """The "Speak with" choice the ``tts`` setting is: match, windows or openai."""
        tts = (self._engine_view()[0].tts or "match").strip().lower()
        if tts.startswith("openai"):
            return "openai"
        return "match" if tts.startswith(("match", "gemini")) else "windows"

    def _speech_now(self) -> str:
        """Who reads answers aloud with these settings: gemini, openai or windows."""
        from ..voice.tts import speech_engine

        engine, _arg = speech_engine(*self._engine_view())
        return engine if engine in ("gemini", "openai") else "windows"

    def _load_voice(self) -> None:
        from ..brain.live.engines import LABELS as LIVE_LABELS, conversation_vendor
        from ..brain.providers.base import read_key

        s, secrets = self._engine_view()
        sub = self.subscriber()
        engine = conversation_vendor(s, secrets)
        service = branding.PUBLIC_NAME if sub else LIVE_LABELS.get(engine, engine)
        self.voice_lead.setText(
            tr("Only for holding to talk and for typed requests. In a conversation, {service} hears you.",
               service=service) if engine
            else tr("How Voxling hears you when you hold the shortcut to talk, and how it reads its answers aloud."))
        self.tts_enabled_row.description_label.setText(
            tr("For typed requests and hold-to-talk. In a conversation, Voxling uses the {service} voice from the "
               "Conversation page.", service=service) if engine
            else tr("For typed requests and hold-to-talk."))
        self.open_conversation_voice.setVisible(bool(engine))
        openai_key = bool(read_key(self.ctx.secrets, "openai"))
        choice = self._tts_engine_value()
        # The service is named in the lines above and below: a longer label is cut short in some languages.
        engines = [("match", tr("Same voice as conversations")),
                   ("windows", tr("Windows voices (free, stay on this PC)"))]
        if sub:
            pass  # a plan has Voxling's voice and the ones on this PC
        elif openai_key:
            engines.append(("openai", tr("OpenAI voices (use your OpenAI key)")))
        elif choice == "openai":
            engines.append(("openai", tr("OpenAI voices (need an OpenAI key)")))
        self.tts_engine.blockSignals(True)
        self.tts_engine.set_items(engines)
        self.tts_engine.blockSignals(False)
        self.stt.set_items(self._stt_choices(), s.stt or "auto")
        langs = [(code, tr(name)) for code, name in LANGUAGES]
        if s.language not in [code for code, _ in langs]:
            langs.append((s.language, s.language))
        self.language.set_items(langs, s.language)
        speaking = s.tts_enabled and s.tts != "off"
        self.tts_enabled.set_checked(speaking)
        self.tts_engine.blockSignals(True)
        self.tts_engine.setCurrentIndex(max(0, self.tts_engine.findData(choice)))
        self.tts_engine.blockSignals(False)
        self._fill_voices(choice)
        self.tts_rate.blockSignals(True)
        self.tts_rate.setValue(int(round(max(0.5, min(2.0, s.tts_rate)) * 100)))
        self.tts_rate.blockSignals(False)
        self.tts_rate_label.setText(self._rate_text(s.tts_rate))
        for row in self.voice_rows:
            row.setEnabled(speaking)

    def _engine_note(self, choice: str, now: str) -> str:
        """The short line under "Speak with": where the words go and what it costs."""
        from ..brain.providers.base import read_key

        if now in ("gemini", "openai") and self.subscriber():
            return tr("Sends the answer's text to Voxling's service. It counts toward your plan.")  # tr: under the choice of voice, for a subscriber
        if now == "gemini":
            if not read_key(self.ctx.secrets, "gemini"):
                return tr("No Gemini key is saved, so Windows voices read the answers.")
            return tr("Sends the answer's text to Google. Costs a little.")  # tr: under the choice of voice
        if now == "openai":
            if not read_key(self.ctx.secrets, "openai"):
                return tr("No OpenAI key is saved, so Windows voices read the answers.")
            return tr("Sends the answer's text to OpenAI. Costs a little.")  # tr: under the choice of voice
        if choice == "match":
            return tr("Windows voices read these answers. Conversations use the voice chosen on the Conversation page.")
        return ""

    def _fill_voices(self, choice: str) -> None:
        s = self.ctx.settings
        now = self._speech_now()
        note = self._engine_note(choice, now)
        self.tts_engine_row.description_label.setText(note)
        self.tts_engine_row.description_label.setVisible(bool(note))
        voice_note = ""
        sub = self.subscriber()
        if choice == "match" and now == "openai":
            rows = openai_voice_choices(sub)
            if s.live_voice and s.live_voice not in dict(rows):
                rows.append((s.live_voice, s.live_voice))
            self.tts_voice.set_items(rows, s.live_voice)
            voice_note = tr("Also the voice in conversations.")
        elif choice == "match" and now == "gemini":
            rows = live_voice_choices(sub)
            if s.live_voice and s.live_voice not in dict(rows):
                rows.append((s.live_voice, s.live_voice))
            self.tts_voice.set_items(rows, s.live_voice)
            voice_note = tr("Also the voice in conversations.")
        elif choice == "openai":
            current = s.tts.split(":", 1)[1] if ":" in s.tts else OPENAI_VOICES[0]
            rows = [(v, v.capitalize()) for v in OPENAI_VOICES]
            if current not in OPENAI_VOICES:
                rows.append((current, current))
            self.tts_voice.set_items(rows, current)
        else:
            rows = [("", tr("System default"))] + W.list_voices_safe()  # tr: the Windows default voice
            if s.tts_voice and s.tts_voice not in [r[0] for r in rows]:
                rows.append((s.tts_voice, s.tts_voice))
            self.tts_voice.set_items(rows, s.tts_voice)
        self.tts_voice_row.description_label.setText(voice_note)
        self.tts_voice_row.description_label.setVisible(bool(voice_note))
        pace = "" if now != "gemini" else (tr("Voxling's voices follow this roughly.") if sub  # tr: under the speed slider, for a subscriber
                                           else tr("Google's voices follow this roughly."))  # tr: under the speed slider
        self.tts_rate_row.description_label.setText(pace)
        self.tts_rate_row.description_label.setVisible(bool(pace))

    def _refresh_voice_status(self) -> None:
        ok, message = W.mic_status_safe()
        if ok is None:
            self.mic_status.set("info", message)
        else:
            fallback = tr("Microphone found.") if ok else tr("No microphone found.")
            self.mic_status.set("ok" if ok else "warn", message or fallback)  # message: W.mic_status_safe translates it
        usable, sentence = W.stt_status_safe(self.ctx.settings, self.ctx.secrets)
        if usable is None:
            self.stt_status.set("info", sentence)
        else:
            self.stt_status.set("ok" if usable else "warn", sentence)

    def _on_stt(self) -> None:
        self._set("stt", self.stt.data() or "auto")
        self._refresh_voice_status()

    def _on_tts_enabled(self, on: bool) -> None:
        if self._loading:
            return
        s = self.ctx.settings
        s.tts_enabled = bool(on)
        if on and s.tts == "off":
            s.tts = "match"
        for row in self.voice_rows:
            row.setEnabled(bool(on))
        self.bridge.settingsSaved.emit()

    def _on_tts_engine(self) -> None:
        if self._loading:
            return
        engine = self.tts_engine.data()
        self.ctx.settings.tts = {"openai": f"openai:{OPENAI_VOICES[0]}", "match": "match"}.get(engine, "windows")
        self._loading = True
        self._fill_voices(engine)
        self._loading = False
        self.bridge.settingsSaved.emit()

    def _on_tts_voice(self) -> None:
        if self._loading:
            return
        choice = self._tts_engine_value()
        if choice == "openai":
            self._set("tts", f"openai:{self.tts_voice.data() or OPENAI_VOICES[0]}")
        elif choice == "match" and self._speech_now() != "windows":
            # One voice for both: the Conversation page shows the same choice.
            voice = self.tts_voice.data() or ""
            self.live_voice.blockSignals(True)
            self.live_voice.setCurrentIndex(max(0, self.live_voice.findData(voice)))
            self.live_voice.blockSignals(False)
            self._set("live_voice", voice)
        else:
            self._set("tts_voice", self.tts_voice.data())

    def _on_rate_moved(self, value: int) -> None:
        self.tts_rate_label.setText(self._rate_text(value / 100))
        if not self._loading and not self.tts_rate.isSliderDown():
            self._rate_timer.start()

    def _commit_rate(self) -> None:
        self._rate_timer.stop()
        self._set("tts_rate", round(self.tts_rate.value() / 100, 2))

    def _close_test_voice(self) -> None:
        tts, self._tts = getattr(self, "_tts", None), None
        if tts is not None:
            try:
                tts.close()
            except Exception:  # noqa: BLE001 - a voice that won't close must not break Settings
                log.debug("closing the test voice failed", exc_info=True)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._close_test_voice()
        super().closeEvent(event)

    def _test_voice(self) -> None:
        """Speak one sentence with the current voice settings."""
        note = self.voice_rows[-1].description_label
        try:
            from ..voice import make_tts  # type: ignore[attr-defined]

            self._close_test_voice()  # each test used to leave two speech threads running
            self._tts = make_tts(*self._engine_view())
            self._tts.speak(tr("Hello. This is how Voxling sounds."))  # tr: spoken aloud by the chosen voice to test it
            note.setText(tr("Says one short sentence."))
            W.set_tone(note, "muted")
            self._watch_test_voice(self._tts, 0)
        except Exception as exc:
            log.info("test voice unavailable (%s)", type(exc).__name__)
            note.setText(tr("Voxling could not play the voice. Check that a voice is installed and the speakers are on."))
            W.set_tone(note, "warn")

    def _watch_test_voice(self, tts, waited_ms: int) -> None:
        """Once the test sentence is spoken: say so when the cloud voice failed and Windows spoke instead."""
        if tts is not getattr(self, "_tts", None) or not shiboken6.isValid(self):
            return
        if getattr(tts, "speaking", False) and waited_ms < 30000:
            QTimer.singleShot(250, lambda: self._watch_test_voice(tts, waited_ms + 250))
            return
        name = getattr(tts, "name", "windows")
        if name in ("gemini", "openai") and getattr(tts, "last_error", ""):
            from ..voice.tts import CLOUD_LABELS

            note = self.voice_rows[-1].description_label
            if self.subscriber():
                note.setText(tr(branding.VOICE_FELL_BACK))
            else:
                note.setText(tr("{service} did not answer, so a Windows voice spoke instead.",
                                service=CLOUD_LABELS[name]))
            W.set_tone(note, "warn")

    # ------------------------------------------------------------------ Shortcuts
    def _build_shortcuts(self) -> None:
        page = self._new_page("shortcuts", tr("Shortcuts"), tr("These work from anywhere in Windows."))
        card = self._card(page)
        self.hotkey_talk = W.ShortcutField(name=tr("Talk shortcut"))
        self.hotkey_panel = W.ShortcutField(name=tr("Open the ask panel"))
        fixed = QWidget()
        fl = QVBoxLayout(fixed)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(4)
        fl.addWidget(W.KeyCaps([W.key_label("escape"), W.key_label("escape")]), 0, Qt.AlignmentFlag.AlignRight)
        fixed_note = W.label(tr("Always on"), "caption")  # tr: this shortcut is always on and cannot be changed
        fixed_note.setAlignment(Qt.AlignmentFlag.AlignRight)
        fl.addWidget(fixed_note)
        self.talk_row = W.setting_row(tr("Start or end a conversation"), "", self.hotkey_talk)
        self._rows(
            card,
            self.talk_row,
            W.setting_row(tr("Open the ask panel"), tr("Shows the panel where you talk or type."), self.hotkey_panel),
            W.setting_row(tr("Stop everything"), tr("Pressing Esc twice within a second stops Voxling, in every mode. "
                                                    "This one cannot be changed."), fixed),
        )
        page.addWidget(W.label(tr("To change a shortcut, click it and press the new keys."), "caption", wrap=True))
        page.addStretch(1)
        self.hotkey_talk.changed.connect(lambda combo: self._on_hotkey("hotkey_talk", combo))
        self.hotkey_panel.changed.connect(lambda combo: self._on_hotkey("hotkey_panel", combo))

    def _load_shortcut_words(self) -> None:
        if self.ctx.settings.interaction == "push":
            self.talk_row.title_label.setText(tr("Hold to talk"))
            self.talk_row.description_label.setText(tr("Hold it, say what you want, let go."))  # tr: "it" is the shortcut
        else:
            self.talk_row.title_label.setText(tr("Start or end a conversation"))
            self.talk_row.description_label.setText(tr("Press it to start talking. Press it again to end."))  # tr: "it" is the shortcut
        self.talk_row.description_label.setVisible(True)

    def _on_hotkey(self, name: str, combo: str) -> None:
        self._set(name, combo)
        self._check_shortcuts()

    def _check_shortcuts(self) -> None:
        s = self.ctx.settings
        for field, mine, other in ((self.hotkey_talk, s.hotkey_talk, s.hotkey_panel),
                                   (self.hotkey_panel, s.hotkey_panel, s.hotkey_talk)):
            if field.is_capturing():
                continue
            if mine and mine == other:
                field.set_hint(tr("Both shortcuts are the same. Change one of them."), "warn")
            elif mine and other and set(mine.split("+")) < set(other.split("+")) and field is self.hotkey_talk:
                field.set_hint(tr("{keys} starts with these keys, so talking may start first.",  # tr: {keys} is the other shortcut, e.g. Ctrl+Shift+Space
                                  keys=W.display_combo(other)), "warn")
            else:
                field.set_hint(W.shortcut_warning(mine), "warn")

    def _load_shortcuts(self) -> None:
        s = self.ctx.settings
        if not self.hotkey_talk.is_capturing():
            self.hotkey_talk.set_value(s.hotkey_talk)
        if not self.hotkey_panel.is_capturing():
            self.hotkey_panel.set_value(s.hotkey_panel)
        self._load_shortcut_words()
        self._check_shortcuts()

    # ------------------------------------------------------------------ Safety
    def _build_safety(self) -> None:
        page = self._new_page("safety", tr("Safety"), tr("What Voxling may do on its own, and when it asks first."))
        act = self._card(page, tr("How Voxling acts"))
        self.mode = W.Combo()
        self.mode.setMinimumWidth(240)
        self.mode.set_items([(m, W.mode_label(m)) for m in W.MODE_ORDER])
        self.mode_row = W.setting_row(tr("How Voxling works"), "", self.mode)
        self.drive_allowed = W.Toggle(name=tr(DRIVE_ALLOWED_NAME))
        self.drive_fallback = W.Combo()
        self.drive_fallback.setMinimumWidth(240)
        self.drive_fallback.set_items([(v, tr(t)) for v, t in FALLBACK_CHOICES])
        self.fallback_row = W.setting_row(tr("When a step needs your mouse"), "", self.drive_fallback)
        self._rows(
            act,
            self.mode_row,
            W.setting_row(tr(DRIVE_ALLOWED_NAME), tr("Voxling moves your mouse and types like a person, then gives "
                                                     "the pointer back."), self.drive_allowed),
            self.fallback_row,
        )

        confirm = self._card(page, tr("Confirmations"))
        self.confirmations = W.Toggle(name=tr("Ask before risky actions"))
        self.confirm_warning = W.InlineNotice(
            "warn", tr("Voxling will send, delete and run programs without asking first."),
            tr("Money, passwords, personal data leaving this PC and security changes still ask. Turn this back on "
               "unless you are watching every step."), closable=False)
        self.confirm_timeout = W.Stepper(5, 300, 30, 5, tr(" s"))  # tr: unit after a number of seconds; keep the leading space
        self._rows(
            confirm,
            W.setting_row(tr("Ask before risky actions"), tr("Sending, deleting, paying, signing in and system changes "
                                                             "wait for your yes. Off, Voxling still asks before money, "
                                                             "passwords, personal data and security changes."),
                          self.confirmations),
            W.setting_row(tr("Wait for an answer"), tr("After this long with no answer, Voxling takes it as a no."),
                          self.confirm_timeout),
        )
        confirm.insertWidget(1, self.confirm_warning)
        self._build_standing(page)

        # Allow everything (expert): only the warning dialog turns it on; here and the tray turn it off.
        expert = self._card(page, tr("For experts"))  # tr: a group of settings on the Safety page for experienced users
        self.allow_all = W.Toggle(name=tr(allow_all.NAME))
        self.allow_all_row = W.setting_row(
            tr(allow_all.NAME),
            tr("Voxling stops asking before risky actions, and uses your mouse without asking. Money, passwords, "
               "personal data and security still ask. A warning explains it first."), self.allow_all)
        self.allow_all_notice = W.InlineNotice("warn", tr("Allow everything is on: Voxling acts without asking first."),
                                               "", closable=False)
        self._rows(expert, self.allow_all_row)
        expert.insertWidget(1, self.allow_all_notice)
        self._allow_all_dialog: list = []

        skills = self._card(page, tr("Background skills"))  # tr: a group of settings: jobs Voxling does directly, without clicking through windows
        self.skills_enabled = W.Toggle(name=tr(SKILLS_NAME))
        self.command_policy = W.Combo()
        self.command_policy.setMinimumWidth(240)
        self.command_policy.set_items([(v, tr(t)) for v, t in COMMAND_POLICY_CHOICES])
        self.command_policy_row = W.setting_row(tr("Commands"), "", self.command_policy)  # tr: a setting: what Voxling does before it runs a command (PowerShell or Command Prompt)
        self._rows(
            skills,
            W.setting_row(tr(SKILLS_NAME), tr("Voxling does jobs such as files, Office documents and settings directly, "
                                              "without clicking through windows."), self.skills_enabled),
            self.command_policy_row,
        )

        take = self._card(page, tr("Taking over"))  # tr: the user taking control of the mouse back from Voxling
        self.pointer_preset = W.Segmented([("normal", tr("Normal")), ("assistive", tr("Assistive pointer")),
                                           ("custom", tr("Custom"))])
        self.pointer_px = W.Stepper(1, 120, POINTER_NORMAL, 1, tr(" px"))  # tr: unit after a number of pixels; keep the leading space
        self.mouse_handback = W.Toggle(name=tr(HANDBACK_NAME))
        self.pause_on_touch = W.Toggle(name=tr(PAUSE_NAME))
        self.pause_row = W.setting_row(tr(PAUSE_NAME), tr(PAUSE_HELP), self.pause_on_touch)
        self._rows(
            take,
            W.setting_row(tr(HANDBACK_NAME), tr("Voxling borrows the pointer only for a moment, then puts it back "
                                                "where it was, and brings your window back to the front."),
                          self.mouse_handback),
            self.pause_row,
            self._fitted_row(tr("Pointer sensitivity"), tr("How far the pointer may drift before Voxling decides you "
                                                           "took over. Assistive suits eye trackers, head pointers and "
                                                           "unsteady hands."), self.pointer_preset, 360, below=True),
            W.setting_row(tr("Drift allowed"), "", self.pointer_px),  # tr: how far the pointer may drift, in pixels
        )
        page.addStretch(1)

        self.mode.currentIndexChanged.connect(lambda _i: self._on_mode())
        self.drive_allowed.toggled.connect(self._on_drive_allowed)
        self.drive_fallback.currentIndexChanged.connect(lambda _i: self._on_fallback(self.drive_fallback.data()))
        self.confirmations.toggled.connect(self._on_confirmations)
        self.allow_all.toggled.connect(self._on_allow_all)
        self.confirm_timeout.valueChanged.connect(lambda v: self._set("confirm_timeout_s", int(v)))
        self.skills_enabled.toggled.connect(self._on_skills_enabled)
        self.command_policy.currentIndexChanged.connect(lambda _i: self._on_command_policy(self.command_policy.data()))
        self.pointer_preset.changed.connect(self._on_pointer_preset)
        self.pointer_px.valueChanged.connect(self._on_pointer_px)
        self.mouse_handback.toggled.connect(lambda on: self._set("mouse_handback", bool(on)))
        self.pause_on_touch.toggled.connect(self._on_pause_on_touch)

    # ------------------------------------------------------------------ Connections
    def _build_connections(self) -> None:
        page = self._new_page("connections", tr("Connections"), tr("Let Voxling work directly in apps you use, "
                                                                   "through each app's own connection."))
        from .connections_page import ConnectionsPage

        self.connections = ConnectionsPage(self, page)

    def _build_workflows(self) -> None:
        page = self._new_page("workflows", tr("Workflows"), tr("Save something Voxling did under a name, then say "
                                                               "\"run\" and the name to do it again. Each step still "
                                                               "asks before anything risky."))
        from .workflows_page import WorkflowsPage

        self.workflows = WorkflowsPage(self, page)

    def _build_people(self) -> None:
        page = self._new_page("people", tr("People"), tr("The people you invite, with their email addresses. Say a name, "
                                                         "and Voxling takes the address from here, never a guess."))
        from .people_page import PeoplePage

        self.people = PeoplePage(self, page)

    # ------------------------------------------------------------------ Apps
    def _build_apps(self) -> None:
        page = self._new_page("apps", tr("Apps"), tr("Where Voxling may act, app by app, and what it may see."))
        from .apps_page import AppsPage

        self.apps = AppsPage(self, page)

    def _build_spending(self) -> None:
        page = self._new_page("spending", tr("Spending"), tr("What Voxling costs at the AI service you chose, and the "
                                                             "limits you set on it."))
        self.spending_lead = page.itemAt(1).widget()
        from .spending_page import SpendingPage

        self.spending = SpendingPage(self, page)

    # ------------------------------------------------------------------ Safety: done without asking
    def _build_standing(self, page: QVBoxLayout) -> None:
        """What Voxling does without asking (``core.standing``): one row for each kind the user chose "Always allow"
        for, each with its own "Ask again", and one control that asks again for everything. Only kinds that are not
        sensitive can ever stand here; nothing on this page can add one."""
        card = self._card(page, tr("Done without asking"))  # tr: a group on the Safety page: the kinds of steps the user chose "Always allow" for
        self.standing_card = self._last_card
        self.standing_intro = W.setting_row(tr("What Voxling does without asking first"), "", None)  # tr: title of the list of kinds of steps the user chose "Always allow" for
        self.standing_rows: dict[str, QWidget] = {}
        self.standing_buttons: dict[str, QWidget] = {}
        rows: list[QWidget] = [self.standing_intro]
        for kind in standing.ALLOWABLE:
            again = W.button(tr("Ask again"), "ghost")  # tr: button beside one kind of step Voxling does without asking: from now on Voxling asks before it again
            again.setAccessibleName(tr("Ask again: {what}", what=tr(kind.name)))  # tr: screen-reader name of the "Ask again" button; {what} is a kind of step such as "Making images"
            again.clicked.connect(lambda _checked=False, k=kind.id: self._on_standing_revoke(k))
            row = W.setting_row(tr(kind.name), "", again)
            self.standing_rows[kind.id], self.standing_buttons[kind.id] = row, again
            rows.append(row)
        self.standing_clear = W.button(tr("Ask again for everything"), "secondary")  # tr: button: Voxling goes back to asking before every kind of step
        self.standing_clear_row = W.setting_row(
            tr("Start over"),  # tr: title of the row with the "Ask again for everything" button
            tr("Voxling goes back to asking before each of these."), self.standing_clear)
        rows.append(self.standing_clear_row)
        self._rows(card, *rows)
        self.standing_clear.clicked.connect(lambda _checked=False: self._on_standing_revoke(""))
        # A bound method: Qt drops the connection when this window is deleted.
        self.bridge.standingChanged.connect(self._load_standing)

    def _load_standing(self) -> None:
        """Show the user's standing permissions as they are now."""
        from datetime import date

        from ..core.date_words import date_words

        s = self.ctx.settings
        held = {g.kind.id: g for g in standing.listed(s)}
        for kind in standing.ALLOWABLE:
            row, grant = self.standing_rows[kind.id], held.get(kind.id)
            W.show_row(row, grant is not None)
            if grant is None:
                continue
            words = tr("Since {day}. Voxling still asks when one request needs more than {n} at once.",  # tr: under a kind of step Voxling does without asking; {day} is a date such as "29 December 2026", {n} a number
                       day=tr(date_words(date.fromisoformat(grant.since))), n=kind.most)
            if kind.spends and self.subscriber():
                words += " " + tr("It also asks when this month's allowance is nearly used up.")  # tr: under a kind of step Voxling does without asking, for a subscriber
            row.description_label.setText(words)
            row.description_label.setVisible(True)
        intro = self.standing_intro.description_label
        intro.setText(
            tr("You chose “Always allow” for these. Sending, deleting, paying, settings, passwords, programs and "
               "anything in your apps are never on this list: Voxling asks before them every time.") if held else
            tr("Nothing yet. When Voxling asks before making images or summarizing a video, you can choose “Always "
               "allow” on the question, or answer “yes, always”. Sending, deleting, paying, settings, passwords, "
               "programs and anything in your apps always ask."))
        intro.setVisible(True)
        W.show_row(self.standing_clear_row, bool(held))

    def _on_standing_revoke(self, kind_id: str) -> None:
        """"Ask again" for one kind, or for everything ("")."""
        if self._loading:
            return
        s = self.ctx.settings
        changed = bool(standing.clear(s)) if not kind_id else standing.revoke(s, kind_id)
        if changed:
            self.bridge.settingsSaved.emit()
        self._load_standing()

    def _load_safety(self) -> None:
        s = self.ctx.settings
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(max(0, self.mode.findData(s.mode)))
        self.mode.blockSignals(False)
        self.mode.update()
        self.mode_row.description_label.setText(W.mode_description(s.mode))
        self.mode_row.description_label.setVisible(True)
        W.set_tone(self.mode_row.description_label, "muted")
        self.drive_allowed.set_checked(s.drive_allowed)
        self.drive_fallback.blockSignals(True)
        self.drive_fallback.setCurrentIndex(max(0, self.drive_fallback.findData(s.drive_fallback)))
        self.drive_fallback.blockSignals(False)
        self.drive_fallback.update()
        self.fallback_row.description_label.setText(tr(DRIVE_FALLBACK_HELP.get(s.drive_fallback, "")))
        self.fallback_row.description_label.setVisible(True)
        self.confirmations.set_checked(s.confirmations)
        self.confirm_warning.setVisible(not s.confirmations)
        self.confirm_timeout.set_value(s.confirm_timeout_s)
        self._load_standing()
        on = allow_all.active(s)
        self.allow_all.set_checked(on)
        self.allow_all_notice.setVisible(on)
        if on:
            self.allow_all_notice.set_text(
                tr("Allow everything is on: Voxling acts without asking first."),
                tr("Always, also after Voxling restarts. Turn it off here or from the tray menu.")
                if s.allow_all == allow_all.ALWAYS
                else tr("Until Voxling closes. Turn it off here or from the tray menu."))
        self.skills_enabled.set_checked(s.skills_enabled)
        policy = s.command_policy if s.command_policy in COMMAND_POLICY_HELP else "ask"
        self.command_policy.blockSignals(True)
        self.command_policy.setCurrentIndex(max(0, self.command_policy.findData(policy)))
        self.command_policy.blockSignals(False)
        self.command_policy.update()
        self.command_policy.setEnabled(s.skills_enabled)
        self.command_policy_row.description_label.setText(tr(COMMAND_POLICY_HELP[policy]))
        self.command_policy_row.description_label.setVisible(True)
        self.pointer_px.set_value(s.pointer_tolerance_px)
        preset = {POINTER_NORMAL: "normal", POINTER_ASSISTIVE: "assistive"}.get(s.pointer_tolerance_px, "custom")
        self.pointer_preset.set_value(preset)
        self.mouse_handback.set_checked(bool(getattr(s, "mouse_handback", True)))
        forced = allow_all.active(s)  # with Allow everything on, your touch is the brake: it cannot be turned off
        self.pause_on_touch.set_checked(bool(getattr(s, "pause_on_touch", True)) or forced)
        self.pause_on_touch.setEnabled(not forced)
        self.pause_row.description_label.setText(tr(PAUSE_FORCED_HELP if forced else PAUSE_HELP))

    def _on_planner_speed(self, value: str) -> None:
        if self._loading or value not in SPEED_HELP:
            return
        self.speed_row.description_label.setText(tr(SPEED_HELP[value]))
        self._set("planner_speed", value)

    def _load_conversation_acts(self) -> None:
        """The Conversation page's copy of the mode and the mouse choice follows the settings."""
        s = self.ctx.settings
        for combo, value in ((self.conv_mode, s.mode), (self.conv_fallback, s.drive_fallback)):
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(value)))
            combo.blockSignals(False)
            combo.update()
        self.conv_mode_row.description_label.setText(W.mode_description(s.mode))
        self.conv_mode_row.description_label.setVisible(True)
        W.set_tone(self.conv_mode_row.description_label, "muted")
        self.conv_fallback_row.description_label.setText(tr(DRIVE_FALLBACK_HELP.get(s.drive_fallback, "")))
        self.conv_fallback_row.description_label.setVisible(True)

    def _pick_mode(self, mode: str) -> None:
        """A mode picked on the Conversation page: the Safety page's list does the rest."""
        if self._loading or not mode:
            return
        if mode == "drive" and not self.ctx.settings.drive_allowed:
            self._load_conversation_acts()
            self.conv_mode_row.description_label.setText(
                tr("Turn on “{setting}” in Settings > Safety first.", setting=tr(DRIVE_ALLOWED_NAME)))  # tr: {setting} is the name of a switch on the Safety page
            W.set_tone(self.conv_mode_row.description_label, "warn")
            return
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))  # runs _on_mode
        self._load_conversation_acts()

    def _pick_fallback(self, value: str) -> None:
        if self._loading or not value:
            return
        self.drive_fallback.setCurrentIndex(max(0, self.drive_fallback.findData(value)))  # runs _on_fallback
        self._load_conversation_acts()

    def _on_mode(self) -> None:
        if self._loading:
            return
        mode = self.mode.data()
        s = self.ctx.settings
        if mode == "drive" and not s.drive_allowed:
            self.mode.blockSignals(True)
            self.mode.setCurrentIndex(max(0, self.mode.findData(s.mode)))
            self.mode.blockSignals(False)
            self.mode_row.description_label.setText(
                tr("Turn on “{setting}” below first.", setting=tr(DRIVE_ALLOWED_NAME)))  # tr: {setting} is the name of a switch further down the page
            W.set_tone(self.mode_row.description_label, "warn")
            return
        if mode and mode != s.mode:
            s.mode = mode
            self.mode_row.description_label.setText(W.mode_description(mode))
            W.set_tone(self.mode_row.description_label, "muted")
            self.bridge.settingsSaved.emit()
            self.bridge.modeSelected.emit(mode)
            self._load_conversation_acts()

    def _on_drive_allowed(self, on: bool) -> None:
        if self._loading:
            return
        s = self.ctx.settings
        s.drive_allowed = bool(on)
        left_drive = not on and s.mode == "drive"
        if left_drive:
            s.mode = "background"
        self.bridge.settingsSaved.emit()
        if left_drive:
            self.bridge.modeSelected.emit("background")
        self._loading = True
        self._load_safety()
        self._loading = False

    def _on_fallback(self, value: str) -> None:
        if self._loading or not value:
            return
        self.fallback_row.description_label.setText(tr(DRIVE_FALLBACK_HELP.get(value, "")))
        if value == "always" and not self.ctx.settings.drive_allowed:
            self.ctx.settings.drive_allowed = True  # "always allow" is the user's consent to the mouse
            self.drive_allowed.set_checked(True)
        self._set("drive_fallback", value)
        self._load_conversation_acts()

    def _on_confirmations(self, on: bool) -> None:
        self.confirm_warning.setVisible(not on)
        self._set("confirmations", bool(on))

    def _on_allow_all(self, on: bool) -> None:
        """On: the warning opens, and only its "Yes, allow everything" turns it on. Off: off at once."""
        if self._loading:
            return
        from .allow_all_dialog import offer, turn_off

        if on and not allow_all.active(self.ctx.settings):
            self.allow_all.set_checked(False)  # stays off until the warning is confirmed
            offer(self.ctx, self._allow_all_dialog)
        elif not on:
            turn_off(self.ctx)

    def _on_skills_enabled(self, on: bool) -> None:
        self.command_policy.setEnabled(bool(on))
        self._set("skills_enabled", bool(on))

    def _on_command_policy(self, value: str) -> None:
        if self._loading or value not in COMMAND_POLICY_HELP:
            return
        self.command_policy_row.description_label.setText(tr(COMMAND_POLICY_HELP[value]))
        self._set("command_policy", value)

    def _on_pointer_preset(self, preset: str) -> None:
        if preset == "normal":
            self.pointer_px.set_value(POINTER_NORMAL)
            self._set("pointer_tolerance_px", POINTER_NORMAL)
        elif preset == "assistive":
            self.pointer_px.set_value(POINTER_ASSISTIVE)
            self._set("pointer_tolerance_px", POINTER_ASSISTIVE)
        else:
            self.pointer_px.spin.setFocus()
            self.pointer_px.spin.selectAll()

    def _on_pause_on_touch(self, on: bool) -> None:
        if self._loading:
            return
        if not on and allow_all.active(self.ctx.settings):
            self.pause_on_touch.set_checked(True)  # never off while Allow everything is on
            return
        self._set("pause_on_touch", bool(on))

    def _on_pointer_px(self, value: int) -> None:
        preset = {POINTER_NORMAL: "normal", POINTER_ASSISTIVE: "assistive"}.get(int(value), "custom")
        self.pointer_preset.set_value(preset)
        self._set("pointer_tolerance_px", int(value))

    # ------------------------------------------------------------------ Privacy
    def _build_privacy(self) -> None:
        page = self._new_page("privacy", tr("Privacy"), tr("What leaves this PC, and what Voxling keeps on it."))
        leaves = self._card(page, tr("What leaves your computer"))
        self.disclosure_label = W.label(W.disclosure_text(), wrap=True)
        leaves.addWidget(self.disclosure_label)
        self.privacy_now = W.StatusLine()
        leaves.addWidget(self.privacy_now)
        self.accepted = W.label("", "caption", wrap=True)
        leaves.addWidget(self.accepted)

        camera = self._card(page, tr("Camera"))
        camera_name = tr("Let Voxling look through the camera")  # tr: a setting; Voxling may turn on the webcam when asked
        self.camera_allowed = W.Toggle(name=camera_name)
        self._rows(camera, W.setting_row(
            camera_name,
            tr("Off until you turn it on. Then only when you ask in a conversation (\"turn on the camera\", "
               "\"what am I holding?\"). Your AI service sees the camera instead of your screen until you say "
               "stop; a camera badge by the orb and the camera light show while it's on."),
            self.camera_allowed))

        private_card = self._card(page, tr("Private conversations"))
        private_card.addWidget(W.label(tr(
            "A private conversation leaves no trace on this PC: no history, no screenshots and no request text in "
            "the log, and your memory is neither used nor added to. Turn one on from the shield in the panel, the "
            "tray menu, or by saying \"private mode\". It ends with the conversation."), "muted", wrap=True))
        self.private_cloud_line = W.StatusLine()
        private_card.addWidget(self.private_cloud_line)
        always_name = tr("Make every conversation private")  # tr: a setting
        local_name = tr("Keep private conversations on this PC")  # tr: a setting; nothing goes online
        self.private_always = W.Toggle(name=always_name)
        self.private_local = W.Toggle(name=local_name)
        self._rows(
            private_card,
            W.setting_row(always_name, tr("Each conversation starts private, and nothing is saved until you turn "
                                          "this off."), self.private_always),
            W.setting_row(local_name, tr("Uses only the AI on this PC: no conversation online, no online voice, "
                                         "pictures, web search or app connections. Hold the shortcut to talk, or "
                                         "type."), self.private_local),
        )
        local_row = QVBoxLayout()  # one above the other: a long translation never runs past the edge
        local_row.setContentsMargins(0, 0, 0, 0)
        local_row.setSpacing(4)
        self.private_local_note = W.label(tr("No AI on this PC is set up yet."), "caption", wrap=True)
        self.private_setup = W.LinkButton(tr("Set up an AI on this PC"))  # tr: opens the open models guide
        self.private_setup.setMinimumWidth(1)  # GlassButton elides its text and supplies the full tooltip
        local_row.addWidget(self.private_local_note)
        local_row.addWidget(self.private_setup, 0, Qt.AlignmentFlag.AlignLeading)
        private_card.addLayout(local_row)

        memory = self._card(page, tr("Personal memory"))
        memory_name = tr("Use personal memory")
        cloud_name = tr("Let the AI use my memory")
        self.memory_enabled = W.Toggle(name=memory_name)
        self.memory_cloud = W.Toggle(name=cloud_name)
        self._rows(
            memory,
            W.setting_row(memory_name, tr("Save preferences on this PC and recall them offline. With history on, "
                                          "Voxling also saves live conversation text. Memory stores text only."),
                          self.memory_enabled),
            W.setting_row(cloud_name, tr("The AI model you use reads your preferences and a short list of recent conversations, and "
                                         "looks up older ones only when a request needs them. Everything stays saved on this PC."), self.memory_cloud),
        )
        memory.addWidget(W.separator())
        notes_name = tr("Preference notes")
        memory.addWidget(W.label(notes_name, "section", wrap=True))
        memory.addWidget(W.label(tr("Write up to 2,000 characters about how you want Voxling to work. Leave out "
                                    "passwords and access keys."), "muted", wrap=True))
        self.preference_notes = QPlainTextEdit()
        self.preference_notes.setAccessibleName(notes_name)
        self.preference_notes.setTabChangesFocus(True)
        self.preference_notes.setFixedHeight(112)
        SG.glass_scrollbars(self.preference_notes)
        self._saved_preferences = ""
        memory.addWidget(self.preference_notes)
        preference_actions = QVBoxLayout()
        preference_actions.setSpacing(6)
        self.save_preferences = W.button(tr("Save preferences"), "primary")
        self.save_preferences.setMinimumWidth(1)
        self.clear_preferences = W.InlineConfirm(tr("Clear preferences"), tr("Delete saved preference notes?"))
        preference_actions.addWidget(self.save_preferences, 0, Qt.AlignmentFlag.AlignLeading)
        self._add_privacy_confirmation(preference_actions, self.clear_preferences)
        memory.addLayout(preference_actions)
        self.preferences_result = W.StatusLine()
        memory.addWidget(self.preferences_result)

        hist = self._card(page, tr("History"))
        self.history_enabled = W.Toggle(name=tr("Keep a history of requests"))
        self.keep_screenshots = W.Toggle(name=tr("Keep screenshots in history"))
        self.screenshot_warning = W.InlineNotice(
            "warn", tr("Screenshots can show private things: messages, documents, anything on screen."),
            tr("They stay on this PC in the data folder until you clear history."), closable=False)
        self._rows(
            hist,
            W.setting_row(tr("Keep a history of requests"), tr(
                "Saves what you asked and what Voxling did as ordinary files on this PC, in {folder}. Nothing there "
                "is sent anywhere. Turn this off to stop saving; Clear history below deletes what is saved, "
                "conversations too.", folder=W.DATA_FOLDER),  # tr: {folder} is a Windows folder name: keep it as it is
                          self.history_enabled),
            W.setting_row(tr("Keep screenshots in history"), tr("Off unless you turn it on. Useful when something goes "
                                                                "wrong and you want to see why."), self.keep_screenshots),
        )
        hist.addWidget(self.screenshot_warning)
        hist.addWidget(W.separator())
        actions = QVBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.open_data = W.button(tr("Open the data folder"))
        self.open_data.setMinimumWidth(1)
        self.clear_history = W.InlineConfirm(tr("Clear history"), tr("Delete every saved run?"), tr("Delete all"),
                                             tr("Keep"))  # tr: Keep = do not delete
        self.clear_result = W.label("", "muted", wrap=True)
        self.clear_result.hide()
        actions.addWidget(self.open_data, 0, Qt.AlignmentFlag.AlignLeading)
        self._add_privacy_confirmation(actions, self.clear_history)
        actions.addWidget(self.clear_result)
        hist.addLayout(actions)
        page.addStretch(1)

        self.memory_enabled.toggled.connect(self._on_memory_enabled)
        self.memory_cloud.toggled.connect(lambda on: self._set("memory_cloud", bool(on)))
        self.camera_allowed.toggled.connect(lambda on: self._set("camera_allowed", bool(on)))
        self.private_always.toggled.connect(lambda on: self._set("private_always", bool(on)))
        self.private_local.toggled.connect(self._on_private_local)
        self.private_setup.clicked.connect(lambda: self.open_models_guide())
        self.preference_notes.textChanged.connect(self._on_preference_edit)
        self.save_preferences.clicked.connect(self._save_preferences)
        self.clear_preferences.confirmed.connect(self._clear_preferences)
        self.history_enabled.toggled.connect(lambda on: self._set("history_enabled", bool(on)))
        self.keep_screenshots.toggled.connect(self._on_keep_screenshots)
        self.open_data.clicked.connect(lambda: W.open_folder(data_dir()))
        self.clear_history.confirmed.connect(self._clear_history)

    @staticmethod
    def _add_privacy_confirmation(actions: QVBoxLayout, confirm: W.InlineConfirm) -> None:
        # The question can wrap on its own line at narrow widths or with longer translations.
        confirm.layout().removeWidget(confirm.question)
        confirm.question.setWordWrap(True)
        for button in (confirm.trigger, confirm.confirm, confirm.cancel):
            button.setMinimumWidth(1)  # GlassButton elides its text and supplies the full tooltip
        actions.addWidget(confirm.question)
        actions.addWidget(confirm, 0, Qt.AlignmentFlag.AlignLeading)

    def _load_privacy(self) -> None:
        s = self.ctx.settings
        self.privacy_now.set("info", tr("Right now: {sentence}",  # tr: {sentence} says where the screen and voice go
                                        sentence=W.privacy_sentence(s, self.ctx.secrets)))
        self.accepted.setText(tr("You accepted this during setup.") if s.disclosure_accepted
                              else tr("Not accepted yet. Setup asks before Voxling starts working."))
        self.camera_allowed.set_checked(bool(getattr(s, "camera_allowed", False)))
        self._load_private()
        self.memory_enabled.set_checked(s.memory_enabled)
        self.memory_cloud.set_checked(s.memory_cloud)
        self._load_preference_notes()
        self.history_enabled.set_checked(s.history_enabled)
        self.keep_screenshots.set_checked(s.keep_screenshots)
        self.screenshot_warning.setVisible(s.keep_screenshots)

    def _on_private_local(self, on: bool) -> None:
        from ..core import private

        self._set("private_local", bool(on))
        self.private_cloud_line.set("ok" if on else "info", tr(private.LOCAL_LINE if on else private.CLOUD_LINE))

    def _load_private(self) -> None:
        from ..brain.memory import _local_spec
        from ..core import private

        s = self.ctx.settings
        ready = _local_spec(s, s.provider)  # an AI on this PC is the model Voxling uses
        self.private_always.set_checked(bool(getattr(s, "private_always", False)))
        self.private_local.set_checked(bool(getattr(s, "private_local", False)) and ready)
        self.private_local.setEnabled(ready)
        self.private_local_note.setVisible(not ready)
        self.private_setup.setVisible(not ready)
        local = ready and bool(getattr(s, "private_local", False))
        self.private_cloud_line.set("ok" if local else "info", tr(private.LOCAL_LINE if local else private.CLOUD_LINE))

    def _load_preference_notes(self) -> None:
        from ..brain.memory import read_preferences

        old_preferences = self._saved_preferences
        self._saved_preferences = read_preferences(user=True)
        if self.preference_notes.toPlainText() == old_preferences and self._saved_preferences != old_preferences:
            self.preference_notes.setPlainText(self._saved_preferences)
        self._update_preference_actions()

    def _on_memory_enabled(self, on: bool) -> None:
        self._set("memory_enabled", bool(on))
        self._update_preference_actions()

    def _on_preference_edit(self) -> None:
        self.preferences_result.set("", "")
        self._update_preference_actions()

    def _update_preference_actions(self) -> None:
        enabled = self.memory_enabled.isChecked()
        self.memory_cloud.setEnabled(enabled)
        self.preference_notes.setReadOnly(not enabled)
        draft = self.preference_notes.toPlainText().strip()
        self.save_preferences.setEnabled(enabled and bool(draft) and draft != self._saved_preferences)
        has_preferences = bool(self._saved_preferences)
        if not has_preferences:
            self.clear_preferences.reset()
        self.clear_preferences.setEnabled(has_preferences)

    def _save_preferences(self) -> None:
        from ..brain.memory import read_preferences, save_preferences

        draft = self.preference_notes.toPlainText().strip()
        if not draft or not self.ctx.settings.memory_enabled:
            return
        if not save_preferences(draft, user=True):
            self.preferences_result.set("error", tr("Preferences could not be saved."))
            return
        self._saved_preferences = read_preferences(user=True)
        self.preference_notes.setPlainText(self._saved_preferences)
        self.clear_preferences.reset()
        self._update_preference_actions()
        self.preferences_result.set("ok", tr("Preferences saved on this PC."))

    def _clear_preferences(self) -> None:
        from ..brain.memory import save_preferences

        if not save_preferences("", user=True):
            self.preferences_result.set("error", tr("Preferences could not be cleared."))
            return
        self._saved_preferences = ""
        self.preference_notes.clear()
        self._update_preference_actions()
        self.preferences_result.set("ok", tr("Saved preferences cleared."))

    def _on_keep_screenshots(self, on: bool) -> None:
        self.screenshot_warning.setVisible(bool(on))
        self._set("keep_screenshots", bool(on))

    def _clear_history(self) -> None:
        try:
            from ..brain.history import clear_runs

            n = clear_runs()
        except Exception:
            n = 0
        if n == 0:
            self.clear_result.setText(tr("Nothing to clear."))
        else:
            self.clear_result.setText(tr_n("Deleted {n} run.", "Deleted {n} runs.", n))  # tr: a run is one request Voxling worked on
        self.clear_result.show()
        self.bridge.historyChanged.emit()

    # ------------------------------------------------------------------ General
    def _build_general(self) -> None:
        page = self._new_page("general", tr("General"))
        look = self._card(page, tr("Appearance"))
        # The language of Voxling's own windows. Each language is named in its own language (never translated).
        self.ui_language = W.Combo()
        self.ui_language.setMinimumWidth(280)
        self.ui_language.setAccessibleName(tr("Language"))
        self.ui_language.set_items([("system", tr("Follow Windows"))] + i18n.available())  # tr: use the language Windows is set to
        self.theme = W.Segmented([("system", tr("System")), ("light", tr("Light")), ("dark", tr("Dark"))])  # tr: System = follow the Windows theme
        self.glass = W.Toggle(name=tr("See-through glass"))
        self.motion = W.Segmented([("system", tr("Follow Windows")), ("on", tr("On")), ("off", tr("Off"))])  # tr: animations on or off
        self.motion_row = self._fitted_row(tr("Animation"), tr(MOTION_HELP["system"]), self.motion, 360)
        self._rows(
            look,
            W.setting_row(tr("Language"), tr("The language of Voxling's own windows. Speech works in any language."),  # tr: the language of the interface
                          self.ui_language),
            self._fitted_row(tr("Theme"), tr("System follows the Windows setting."), self.theme, 280),
            W.setting_row(tr("See-through glass"), tr("Your desktop shows softly through Voxling's windows. Turn it off "
                                                      "on a slow PC; the glass turns frosted."), self.glass),
            self.motion_row,
        )
        card = self._card(page, tr("On your PC"))
        self.web_browser = W.Combo()
        self.web_browser.setMinimumWidth(240)
        self.web_browser.setAccessibleName(tr("Browser for web tasks"))
        self.companion = W.Toggle(name=tr("Show the companion"))
        self.screenshots = W.Toggle(name=tr("Let screenshots show Voxling"))  # tr: Voxling's windows appear in the user's screenshots
        self.capture_backend = W.Combo()
        self.capture_backend.setMinimumWidth(240)
        self.capture_backend.setAccessibleName(tr("Screen capture"))
        self.capture_backend.set_items([
            ("auto", tr("Automatic (recommended)")),
            ("wgc", tr("Windows Graphics Capture")),  # tr: the name of a Windows feature; keep it if Windows does
            ("dxgi", tr("Desktop Duplication")),  # tr: the name of a Windows feature that copies the screen
            ("gdi", tr("Classic (games may be black)")),  # tr: the old way of copying the screen
        ])
        self.autostart = W.Toggle(name=tr("Start with Windows"))
        self.autostart_row = W.setting_row(tr("Start with Windows"), tr("Voxling waits quietly in the tray after you "
                                                                        "sign in."), self.autostart)
        self._rows(
            card,
            W.setting_row(tr("Show the companion"), tr("The orb on screen that shows where Voxling is looking "
                                                       "and what it is doing."), self.companion),
            W.setting_row(tr("Let screenshots show Voxling"),
                          tr("Voxling's windows and the orb show in your screenshots, recordings and screen sharing. "
                             "Voxling never sees itself either way. Turn it off to keep Voxling out of every capture; "
                             "the glass then shows what is behind it more exactly."), self.screenshots),
            W.setting_row(tr("Screen capture"),
                          tr("How Voxling copies your screen. Automatic also sees full-screen games and video "
                             "players; protected videos stay black either way."), self.capture_backend),
            self.autostart_row,
            W.setting_row(tr("Browser for web tasks"), tr("Where Voxling opens pages, Gmail and YouTube when you "
                                                          "don't name a browser."), self.web_browser),
        )
        self._build_saving(page)
        helpcard = self._card(page, tr("Help"))  # tr: a group of settings about getting help
        self.tips = W.Toggle(name=tr("Show tips"))
        self.tour = W.button(tr("Show me around again"))  # tr: opens setup again, from the first step
        self.examples = W.button(tr("What can I say?"))  # tr: opens a list of example requests
        self._rows(
            helpcard,
            W.setting_row(tr("Show tips"), tr("A short tip the first time something new happens. Each one shows "
                                              "only once."), self.tips),
            W.setting_row(tr("Setup and tour"), tr("Go through setup again: your key, your microphone and how "
                                                   "Voxling helps."), self.tour),  # tr: a setting's title; the button opens setup again
            W.setting_row(tr("Things to say"), tr("Requests that work well, by kind."), self.examples),  # tr: a setting's title; the button opens a list of example requests
        )
        page.addStretch(1)
        self.tips.toggled.connect(lambda on: self._set("tips", bool(on)))
        self.tour.clicked.connect(self.bridge.showOnboardingRequested)
        self.examples.clicked.connect(self.bridge.showExamplesRequested)
        self.ui_language.currentIndexChanged.connect(lambda _i: self._on_ui_language())
        self.theme.changed.connect(self._on_theme)
        self.glass.toggled.connect(lambda on: self._set("glass", bool(on)))
        self.motion.changed.connect(self._on_motion)
        self.companion.toggled.connect(lambda on: self._set("companion_enabled", bool(on)))
        self.screenshots.toggled.connect(self._on_screenshots)
        self.capture_backend.currentIndexChanged.connect(lambda _i: self._on_capture_backend())
        self.autostart.toggled.connect(self._on_autostart)
        self.web_browser.currentIndexChanged.connect(lambda _i: self._on_web_browser())

    def _build_saving(self, page: QVBoxLayout) -> None:
        """Where new files go (``core.save_place``): a folder, and whether Voxling asks each time."""
        card = self._card(page, tr("Saving files"))  # tr: a group of settings about where Voxling saves the files it makes
        self.save_folder_path = W.label("", "muted", wrap=True, selectable=True)
        self.save_folder_pick = W.button(tr("Change folder"))  # tr: opens a folder picker for where Voxling saves new files
        self.save_folder_open = W.button(tr("Open"), "ghost")  # tr: opens the folder where Voxling saves new files
        self.save_folder_reset = W.button(tr("Use the Voxling folder"), "ghost")  # tr: goes back to Documents\Voxling
        controls = QWidget()
        column = QVBoxLayout(controls)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(self.save_folder_path)  # the folder itself, then what to do with it
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        column.addLayout(row)
        row.addWidget(self.save_folder_pick)
        row.addWidget(self.save_folder_open)
        row.addWidget(self.save_folder_reset)
        row.addStretch(1)
        self.save_ask = W.Toggle(name=tr("Ask me where to save each time"))
        self.save_status = W.StatusLine()
        self.save_status.set("", "")
        self._rows(
            card,
            W.setting_row(tr("Save new files to"),
                          tr("Documents, pictures, slides and other files Voxling makes for you go here, unless you "
                             "say another place."), controls, below=True),
        )
        card.addWidget(self.save_status)
        self._rows(
            card,
            W.setting_row(tr("Ask me where to save each time"),
                          tr("Before saving something it made, Voxling asks once: your Voxling folder, the desktop, or "
                             "somewhere else. Off: it saves straight into the folder above. Saying a place in your "
                             "request always works."), self.save_ask),
        )
        self.pick_save_folder = lambda start: QFileDialog.getExistingDirectory(  # tests replace this
            self, tr("Save new files to"), start)
        self.save_folder_pick.clicked.connect(self._on_pick_save_folder)
        self.save_folder_open.clicked.connect(self._open_save_folder)
        self.save_folder_reset.clicked.connect(lambda: self._set_save_folder(""))
        self.save_ask.toggled.connect(lambda on: self._set("save_ask", bool(on)))

    def _save_context(self):
        from ..skills.base import SkillContext

        return SkillContext(settings=self.ctx.settings, home=getattr(self, "save_home", None))

    def _current_save_folder(self):
        from ..core import save_place

        return save_place.default_folder(self.ctx.settings, self._save_context())

    def _load_saving(self) -> None:
        s = self.ctx.settings
        self.save_ask.set_checked(bool(getattr(s, "save_ask", True)))
        folder = self._current_save_folder()
        custom = bool(str(getattr(s, "save_folder", "") or "").strip())
        self.save_folder_path.setText(str(folder))
        self.save_folder_reset.setVisible(custom)

    def _on_pick_save_folder(self) -> None:
        chosen = self.pick_save_folder(str(self._current_save_folder()))
        if chosen:
            self._set_save_folder(str(chosen))

    def _set_save_folder(self, chosen: str) -> None:
        """Keep ``chosen`` (or "" for Documents\\Voxling) when it is one of the user's own folders."""
        from pathlib import Path

        from ..core import save_place

        if chosen:
            try:
                save_place.check_folder(Path(chosen), self._save_context())
            except save_place.PlaceRefused as exc:
                self.save_status.set("error", tr(exc.message))
                return
        self.save_status.set("", "")
        self._set("save_folder", chosen)
        self._load_saving()

    def _open_save_folder(self) -> None:
        folder = self._current_save_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        W.open_folder(folder)

    def _load_general(self) -> None:
        s = self.ctx.settings
        language = s.ui_language if s.ui_language in i18n.SUPPORTED else "system"
        self.ui_language.blockSignals(True)
        self.ui_language.setCurrentIndex(max(0, self.ui_language.findData(language)))
        self.ui_language.blockSignals(False)
        self.ui_language.update()
        if s.theme in self.theme.values():
            self.theme.set_value(s.theme)
        self.glass.set_checked(s.glass)
        motion_value = s.motion if s.motion in MOTION_HELP else "system"
        self.motion.set_value(motion_value)
        self.motion_row.description_label.setText(tr(MOTION_HELP[motion_value]))
        self.companion.set_checked(s.companion_enabled)
        self.screenshots.set_checked(bool(getattr(s, "screenshots_show_voxling", True)))
        self.capture_backend.blockSignals(True)
        self.capture_backend.setCurrentIndex(max(0, self.capture_backend.findData(
            str(getattr(s, "capture_backend", "auto") or "auto"))))
        self.capture_backend.blockSignals(False)
        self._load_web_browser()
        self._load_saving()
        self.tips.set_checked(bool(getattr(s, "tips", True)))
        # The registry is the truth: a reinstall or a cleanup tool may have changed it.
        self.autostart.set_checked(autostart.is_enabled())

    def _on_ui_language(self) -> None:
        if self._loading:
            return
        value = self.ui_language.data() or "system"
        if value == self.ctx.settings.ui_language:
            return
        self._set("ui_language", value)
        # Emits i18n.languageChanged: the tray rebuilds every window afterwards (not from here).
        i18n.apply_settings(self.ctx.settings)

    def _load_web_browser(self) -> None:
        from ..skills import browsers

        current = str(getattr(self.ctx.settings, "web_browser", "") or "")
        items = [("", tr("Windows default"))]  # tr: use the browser Windows opens links with
        items += [(b.key, b.label) for b in browsers.installed()]
        if current and all(key != current for key, _label in items):
            items.append((current, browsers.label_of(current)))  # saved, but not found now: still shown
        self.web_browser.blockSignals(True)
        self.web_browser.set_items(items)
        self.web_browser.setCurrentIndex(max(0, self.web_browser.findData(current)))
        self.web_browser.blockSignals(False)

    def _on_web_browser(self) -> None:
        if self._loading:
            return
        value = self.web_browser.data() or ""
        if value != getattr(self.ctx.settings, "web_browser", ""):
            self._set("web_browser", value)

    def _on_theme(self, value: str) -> None:
        if self._loading:
            return
        self.ctx.settings.theme = value
        self.apply_theme()
        self.bridge.settingsSaved.emit()

    def _on_motion(self, value: str) -> None:
        self.motion_row.description_label.setText(tr(MOTION_HELP.get(value, "")))
        self._set("motion", value)
        from . import motion

        motion.set_preference(value)

    def _on_screenshots(self, on: bool) -> None:
        if self._loading:
            return
        from ..win import capture

        capture.set_own_windows_shown(bool(on))  # every window now; the glass follows on the save
        self._set("screenshots_show_voxling", bool(on))

    def _on_capture_backend(self) -> None:
        if self._loading:
            return
        from ..win import capture

        value = self.capture_backend.data() or "auto"
        capture.set_capture_backend(value)  # the next grab uses it
        self._set("capture_backend", value)

    def _on_autostart(self, on: bool) -> None:
        if self._loading:
            return
        ok = autostart.set_enabled(bool(on))
        desc = self.autostart_row.description_label
        if ok:
            desc.setText(tr("Voxling waits quietly in the tray after you sign in."))
            W.set_tone(desc, "muted")
            self._set("start_with_windows", bool(on))
        else:
            desc.setText(tr("Windows did not let Voxling change this. Try again, or add it in Task Manager > Startup."))  # tr: use the names Windows shows in your language
            W.set_tone(desc, "warn")
            self.autostart.set_checked(autostart.is_enabled())

    # ------------------------------------------------------------------ Advanced
    def _build_advanced(self) -> None:
        # The whole page is the expert section; its lead says so before anything else.
        page = self._new_page("advanced", tr("Advanced"), tr("For experts. The defaults suit most people; change "
                                                             "these only if you know you need to."))
        limits = self._card(page, tr("Limits for one request"))
        # Stepper units are shown after every value (one form for all numbers): keep their leading space.
        self.max_turns = W.Stepper(1, 100, 15, 1, tr(" times"))  # tr: unit after a number of looks at the screen ("15 times"); keep the leading space
        self.max_seconds = W.Stepper(30, 3600, 240, 30, tr(" s"))  # tr: unit after a number of seconds; keep the leading space
        # Stored in tokens (what the model counts); shown in words, about 3/4 of a token each.
        self.max_tokens = W.Stepper(150, 12000, 1125, 75, tr(" words"))  # tr: unit after a number of words; keep the leading space
        self.verify_done = W.Toggle(name=tr("Double-check before saying done"))
        self._rows(
            limits,
            W.setting_row(tr("Looks at the screen"), tr("Voxling stops and tells you how far it got after looking at "
                                                        "the screen this many times."), self.max_turns),
            W.setting_row(tr("Time"), tr("In seconds. Voxling stops after this long, finished or not."),
                          self.max_seconds),
            W.setting_row(tr("Longest reply"), tr("About how many words Voxling may write each time it decides what to "
                                                  "do. Larger allows longer plans and costs more."), self.max_tokens),
            W.setting_row(tr("Double-check before saying done"), tr("Looks at the screen once more before reporting "
                                                                    "success. When it is off, a change that nothing "
                                                                    "read back is reported as finished, not confirmed."),
                          self.verify_done),
        )
        screen = self._card(page, tr("What Voxling sees"))
        self.max_edge = W.Stepper(640, 2560, 1280, 160, tr(" px"))  # tr: unit after a number of pixels; keep the leading space
        self.jpeg_quality = W.Stepper(30, 95, 70, 5, tr(" / 100"))  # tr: after a score, e.g. "70 / 100"; keep the leading space
        self.settle = W.Stepper(200, 10000, 1500, 100, tr(" ms"))  # tr: unit after a number of milliseconds; keep the leading space
        self.element_limit = W.Stepper(20, 600, 160, 10, tr(" controls"))  # tr: unit after a number of buttons, fields and links; keep the leading space
        self._rows(
            screen,
            W.setting_row(tr("Screenshot size"), tr("The longest side of each screenshot, in pixels. Smaller is faster "
                                                    "and cheaper; larger reads small text better."), self.max_edge),
            W.setting_row(tr("Picture sharpness"), tr("A score out of 100, from 30 (smallest file) to 95 (sharpest "
                                                      "picture)."), self.jpeg_quality),
            W.setting_row(tr("Wait for the screen"), tr("In milliseconds (1,000 ms is one second): how long Voxling "
                                                        "waits for the screen to react after each step."), self.settle),
            W.setting_row(tr("Controls read per window"), tr("How many buttons, fields and links Voxling reads in each "
                                                             "window."), self.element_limit),
        )
        self._build_decider(page)
        row = QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        self.reset_advanced = W.InlineConfirm(tr("Reset this page to the defaults"), tr("Reset all eight?"),  # tr: the eight settings on this page
                                              tr("Reset"), tr("Cancel"), name="")
        row.addWidget(self.reset_advanced)
        row.addStretch(1)
        page.addLayout(row)
        page.addStretch(1)

        self._advanced = {
            "max_turns": self.max_turns, "max_seconds": self.max_seconds,
            "max_edge": self.max_edge, "jpeg_quality": self.jpeg_quality, "settle_timeout_ms": self.settle,
            "element_limit": self.element_limit,
        }
        for name, stepper in self._advanced.items():
            stepper.valueChanged.connect(lambda v, n=name: self._set(n, int(v)))
        self.max_tokens.valueChanged.connect(lambda v: self._set("max_tokens", words_to_tokens(int(v))))
        self.verify_done.toggled.connect(lambda on: self._set("verify_done", bool(on)))
        self.reset_advanced.confirmed.connect(self._reset_advanced)

    def _load_advanced(self) -> None:
        s = self.ctx.settings
        for name, stepper in self._advanced.items():
            stepper.set_value(int(getattr(s, name)))
        self.max_tokens.set_value(tokens_to_words(int(s.max_tokens)))
        self.verify_done.set_checked(s.verify_done)
        self._load_decider()

    # ---- the decision model
    def _build_decider(self, page: QVBoxLayout) -> None:
        card = self._card(page, tr("Decision model"))  # tr: a fast AI model that only answers yes-or-no and pick-one questions
        self.decider_card = self._last_card  # a subscriber has no models to pick
        card.addWidget(W.label(tr("Answers quick questions about the screen, such as “is this step done?” or "
                                  "“which of these buttons is it?”, much faster than the chat model."),
                               "muted", wrap=True))
        self.decider = W.Combo()
        self.decider.setMinimumWidth(300)
        self.decider.set_items([(v, tr(t)) for v, t in DECIDER_CHOICES])
        self.decider.setAccessibleName(tr("Decision model"))
        self.decider_row = W.setting_row(tr("Decision model"), tr(DECIDER_HELP["auto"]), self.decider, below=True)
        self.decider_model = W.GlassLineEdit()
        self.decider_model.setFixedWidth(280)
        self.decider_model.setAccessibleName(tr("Decision model name"))
        self.decider_model_row = W.setting_row(tr("Model"), tr("Leave it empty for the usual one."),
                                               self.decider_model)
        self.cloudflare_account_id = W.GlassLineEdit()
        self.cloudflare_account_id.setFixedWidth(280)
        self.cloudflare_account_id.setPlaceholderText(tr("32 letters and digits"))  # tr: what a Cloudflare account ID looks like
        self.cloudflare_account_id.setAccessibleName(tr("Cloudflare account ID"))
        self.cloudflare_account_row = W.setting_row(
            tr("Cloudflare account ID"), tr("On your Cloudflare dashboard, under Workers AI."), self.cloudflare_account_id)
        self.cloudflare_token = W.KeyField(self.ctx, saved_note=tr("Voxling does not show it again."))
        self.cloudflare_token.set_provider(CLOUDFLARE_TOKEN)
        self.cloudflare_token.test.setVisible(False)  # the Test button below checks the whole decision model
        self.cloudflare_token_row = W.setting_row(
            tr("Cloudflare key"), tr("Kept in Windows Credential Manager, never in a file."),
            self.cloudflare_token, below=True)
        test_row = QWidget()
        test_lay = QHBoxLayout(test_row)
        test_lay.setContentsMargins(0, 0, 0, 0)
        test_lay.setSpacing(12)
        self.decider_test = W.button(tr("Test"))  # tr: button that asks the decision model one question
        self.decider_test.setToolTip(tr("Ask the decision model one question about a small picture"))
        self.decider_result = W.StatusLine()
        test_lay.addWidget(self.decider_test, 0, Qt.AlignmentFlag.AlignTop)
        test_lay.addWidget(self.decider_result, 1)
        self._rows(card, self.decider_row, self.decider_model_row, self.cloudflare_account_row,
                   self.cloudflare_token_row, test_row)
        self._decider_tester = _DeciderTest(self)
        self._decider_tester.done.connect(self._on_decider_result)

        self.decider.currentIndexChanged.connect(lambda _i: self._on_decider(self.decider.data()))
        self.decider_model.editingFinished.connect(
            lambda: self._set("decider_model", self.decider_model.text().strip()))
        self.cloudflare_account_id.editingFinished.connect(
            lambda: self._set("cloudflare_account_id", self.cloudflare_account_id.text().strip()))
        self.cloudflare_token.changed.connect(self.bridge.settingsSaved.emit)
        self.decider_test.clicked.connect(self._test_decider)

    def _load_decider(self) -> None:
        from ..brain.decide import DECIDERS

        for w in self.decider_card:
            w.setVisible(not self.subscriber())
        s = self.ctx.settings
        choice = s.decider if s.decider in DECIDERS else "auto"
        if self.decider.data() != choice:
            self.decider.set_items([(v, tr(t)) for v, t in DECIDER_CHOICES], choice)
        self._show_decider(choice)
        if not self.decider_model.hasFocus():
            self.decider_model.setText(s.decider_model)
        if not self.cloudflare_account_id.hasFocus():
            self.cloudflare_account_id.setText(s.cloudflare_account_id)

    def _show_decider(self, choice: str) -> None:
        from ..brain.decide import DEFAULT_MODELS

        self.decider_row.description_label.setText(tr(DECIDER_HELP.get(choice, DECIDER_HELP["auto"])))
        default = DEFAULT_MODELS.get("google" if choice == "auto" else choice, "")
        self.decider_model.setPlaceholderText(default)
        W.show_row(self.decider_model_row, choice != "generative")
        W.show_row(self.cloudflare_account_row, choice == "cloudflare")
        W.show_row(self.cloudflare_token_row, choice == "cloudflare")

    def _on_decider(self, choice: str) -> None:
        if self._loading or not choice:
            return
        self._show_decider(choice)
        self.decider_result.set("", "")
        if choice != self.ctx.settings.decider:
            self.ctx.settings.decider_model = ""  # a model name belongs to one service
            self.decider_model.setText("")
        self._set("decider", choice)

    def _test_decider(self) -> None:
        self.decider_test.set_busy(True)
        self.decider_result.set("busy", tr("Asking the decision model"))  # tr: shown while the Test runs
        self._decider_tester.start(self.ctx.settings, self.ctx.secrets)

    def _on_decider_result(self, ok: bool, ms: float, text: str) -> None:
        self.decider_test.set_busy(False)
        if ok:
            self.decider_result.set("ok", tr("It works. It answered in {ms} ms.", ms=int(round(ms))))  # tr: {ms} is a number of milliseconds
        else:
            # The sentence comes from outside the UI (English): a catalogue entry is used if one exists.
            self.decider_result.set("error", tr(text))

    def _reset_advanced(self) -> None:
        defaults = Settings()
        for name in (*self._advanced, "max_tokens", "verify_done"):
            setattr(self.ctx.settings, name, getattr(defaults, name))
        self._loading = True
        self._load_advanced()
        self._loading = False
        self.bridge.settingsSaved.emit()

    # ------------------------------------------------------------------ About
    def _build_about(self) -> None:
        page = self._new_page("about", tr("About"))
        head = QHBoxLayout()
        head.setContentsMargins(2, 4, 0, 8)
        head.setSpacing(18)
        head.addWidget(W.Mark(56), 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(W.label("Voxling", "heading"))
        self.version = W.label(W.version_text(self.ctx.version), "muted", selectable=True)
        words.addWidget(self.version)
        words.addWidget(W.label(tr("A voice and screen agent for Windows. Say it, and it is done."), "muted",
                                wrap=True))
        head.addLayout(words, 1)
        page.addLayout(head)
        card = self._card(page)
        self.notices_button = W.button(tr("View"))  # tr: button; opens a window with the licence texts
        self.notices_window = None
        self.project_link = W.LinkButton(tr("Project page"), W.PROJECT_URL)
        self._rows(
            card,
            W.setting_row(tr("Licence"), tr("Free and open source."), W.label("MIT")),  # tr: the software licence
            W.setting_row(tr("Open-source notices"), tr("Voxling includes Qt and PySide6, used under the LGPL, and other open-source work."),  # tr: the texts of the licences of others' work in Voxling
                          self.notices_button),
            W.setting_row(tr("Source code"), tr("Read it, report a problem, or help out."), self.project_link),
            self._telemetry_row(),
        )
        self._build_updates(page)
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 0)
        row.setSpacing(6)
        self.welcome_again = W.button(tr("Show me around again"))
        self.open_logs = W.button(tr("Open the log folder"))
        row.addWidget(self.welcome_again)
        row.addWidget(self.open_logs)
        row.addStretch(1)
        page.addLayout(row)
        page.addStretch(1)
        self.notices_button.clicked.connect(self._open_notices)
        self.welcome_again.clicked.connect(self.bridge.showOnboardingRequested)
        self.open_logs.clicked.connect(lambda: W.open_folder(log_path().parent))

    def _open_notices(self) -> None:
        from .notices_window import NoticesWindow

        if self.notices_window is None or not shiboken6.isValid(self.notices_window):
            self.notices_window = NoticesWindow(self.ctx)
        self.notices_window.present()

    def _telemetry_row(self) -> QWidget:
        self.telemetry_row = W.setting_row(tr("No telemetry"), tr("Voxling sends nothing to its makers. Your screen and voice go only "
                                                                  "to the service whose key you added."), None)
        return self.telemetry_row

    def _build_updates(self, page: QVBoxLayout) -> None:
        from . import updates

        card = self._card(page, tr("Updates"))
        self.check_updates = W.Toggle(name=tr("Check for updates"))
        self.update_status = W.label("", "muted", wrap=True, selectable=True)
        self.check_now = W.button(tr("Check now"))  # tr: button; asks GitHub for the newest version
        self.update_download = W.LinkButton(tr("Download"))
        self.update_download.hide()
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self.check_now)
        actions.addWidget(self.update_download)
        actions.addStretch(1)
        status = QWidget()
        status_lay = QVBoxLayout(status)
        status_lay.setContentsMargins(0, 0, 0, 0)
        status_lay.setSpacing(6)
        status_lay.addWidget(self.update_status)
        status_lay.addLayout(actions)
        self._rows(
            card,
            W.setting_row(tr("Check for updates"), tr("Once a day, Voxling asks GitHub for the number of the newest "
                                                      "version. Nothing about you or this PC is sent. Voxling never "
                                                      "installs anything by itself."), self.check_updates),
            status,
        )
        self.updates = updates.checker(self.ctx.version)
        self.updates.changed.connect(self._show_update_state)
        self.check_updates.toggled.connect(lambda on: self._set("check_updates", bool(on)))
        self.check_now.clicked.connect(self.updates.check_now)
        self.update_download.clicked.connect(self._open_update)
        self._show_update_state()

    def _show_update_state(self) -> None:
        state, latest = self.updates.state, self.updates.latest
        if state == "checking":
            text, tone = tr("Checking…"), "muted"  # tr: while asking GitHub for the newest version
        elif state == "available" and latest is not None:
            text, tone = tr("Voxling {version} is available.", version=latest.version), "accent"
        elif state == "current":
            text, tone = tr("You have the newest version."), "ok"
        elif state == "failed":
            text, tone = tr("Voxling could not reach GitHub. Check your internet connection and try again."), "warn"
        else:
            text, tone = tr("Version {version}", version=self.ctx.version), "muted"
        self.update_status.setText(text)
        W.set_tone(self.update_status, tone)
        self.check_now.setEnabled(state != "checking")
        self.update_download.setVisible(state == "available" and latest is not None)

    def _open_update(self) -> None:
        if self.updates.latest is not None:
            W.open_url(self.updates.latest.download_url)

    def _load_about(self) -> None:
        self.check_updates.set_checked(self.ctx.settings.check_updates)
        sub = self.subscriber()
        self.telemetry_row.description_label.setText(
            tr("Voxling collects nothing about how you use it. Your screen and voice go only to Voxling's service, "
               "while it works for you.") if sub
            else tr("Voxling sends nothing to its makers. Your screen and voice go only to the service whose key you added."))
        # The pages whose words name a service: the plan's words for a subscriber.
        self.spending_lead.setText(
            tr("How much of your plan you have used, and when it starts again.") if sub  # tr: the Spending page's lead for a subscriber
            else tr("What Voxling costs at the AI service you chose, and the limits you set on it."))
        self.disclosure_label.setText(W.disclosure_text(sub))

    # ------------------------------------------------------------------ refresh
    def apply_theme(self) -> None:
        super().apply_theme()
        p = theme.palette(self.ctx.settings.theme)
        self.preference_notes.setStyleSheet(
            f"QPlainTextEdit {{ background: {p.surface}; border: 2px solid {p.border}; "
            f"border-radius: {theme.R_CONTROL}px; padding: 8px; }}"
            f"QPlainTextEdit:focus {{ border-color: {p.accent}; }}"
        )
        self.people.apply_theme()

    def refresh(self) -> None:
        """Re-read every control from ``ctx.settings`` without saving anything."""
        self._loading = True
        try:
            self._load_conversation()
            self._load_models()
            self._load_voice()
            self._load_shortcuts()
            self._load_safety()
            self.spending.load()
            self._load_privacy()
            self._load_general()
            self._load_advanced()
            self._load_about()
        finally:
            self._loading = False
