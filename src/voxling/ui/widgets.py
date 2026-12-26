"""Shared building blocks for Voxling's shell UI (tray, panel, onboarding,
settings, history), in the glass language of ``shell_glass``.

Every control here paints itself: glass on glass, a top sheen, a specular
edge, an orange focus ring that follows its squircle, and eased hover, press and
focus states. Qt's own widgets are used for behaviour only (text editing,
lists, spin boxes); none of their stock drawing shows.

Painted widgets read the current palette at paint time through ``pal()``, so
switching theme is one ``apply_theme`` call per window followed by a repaint.

Nothing in this module talks to the controller: widgets expose plain Qt
signals and the windows wire them to the ``Bridge``.
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from ..core import branding, frozen, service
from ..core.config import Settings, config_dir
from ..core.types import ProviderError, ProviderInfo
from . import glass, i18n, motion, theme
from . import shell_glass as SG
from .i18n import N_, tr, tr_n

log = logging.getLogger("voxling.ui.widgets")

SP = theme.SP
MODIFIERS: tuple[str, ...] = ("ctrl", "shift", "alt", "win")

# Plain-word names and one-line explanations for the four ways Voxling can work,
# in the order the panel shows them. The stored values ("dry-run",
# "background", "drive", "guide") never reach the user.
MODE_ORDER: tuple[str, ...] = ("dry-run", "background", "drive", "guide")
MODE_LABELS: dict[str, str] = {
    "dry-run": N_("Practice"),
    "background": N_("In the background"),
    "drive": N_("Use my mouse"),
    "guide": N_("Show me how"),
}
# One line each, without the name (shown beside it).
MODE_DESCRIPTIONS: dict[str, str] = {
    "dry-run": N_("Voxling shows what it would do and changes nothing."),
    "background": N_("Works inside the app and leaves your mouse alone. If a step needs the mouse, Voxling asks first."),
    "drive": N_("Moves your mouse and types like a person. Move the mouse to take over."),
    "guide": N_("Points and explains; you do the clicking."),
}
MODE_HELP: dict[str, str] = {
    "dry-run": N_("Practice: Voxling shows what it would do and changes nothing."),
    "background": N_("In the background: works inside the app and leaves your mouse alone. If a step needs the mouse, Voxling asks first."),
    "drive": N_("Use my mouse: moves your mouse and types like a person. Move the mouse to take over."),
    "guide": N_("Show me how: points and explains; you do the clicking."),
}

DISCLOSURE_TEXT = N_(
    "While Voxling is working, it sends pictures of your screen, the text of the app you are "
    "using and, if you talk to it, your voice to the service whose key you add (Google, unless you pick another). "
    "With a free Google key, Google may use what Voxling sends to improve its products. With a paid key, it does not. "
    "Nothing goes to us. Password fields are never read."
)


# The constants above stay English (they are the catalogue keys); show them through these.
def mode_label(mode: str) -> str:
    """The plain-word name of a mode, in the interface language."""
    return tr(MODE_LABELS[mode]) if mode in MODE_LABELS else mode


def mode_description(mode: str) -> str:
    return tr(MODE_DESCRIPTIONS[mode]) if mode in MODE_DESCRIPTIONS else ""


def test_version_text() -> str:
    """Which code this is, when Voxling was started from the code and not from its installed program."""
    commit = frozen.source_revision()
    return tr("Test version ({commit})", commit=commit) if commit else tr("Test version")  # tr: {commit} is a short code such as fce9377


def version_text(version: str) -> str:
    """The version for Settings: the installed Voxling and the test version can have the same number."""
    text = tr("Version {version}", version=version)
    return text if frozen.is_frozen() else f"{text} · {test_version_text()}"


def mode_help(mode: str) -> str:
    return tr(MODE_HELP[mode]) if mode in MODE_HELP else ""


# The same words as four points, for setup (each its own catalogue entry, so a
# translation is never cut at a full stop). Joined with spaces they are DISCLOSURE_TEXT.
DISCLOSURE_POINTS: tuple[str, ...] = (
    N_("While Voxling is working, it sends pictures of your screen, the text of the app you are "
       "using and, if you talk to it, your voice to the service whose key you add (Google, unless you pick another)."),
    N_("With a free Google key, Google may use what Voxling sends to improve its products. With a paid key, it does not."),
    N_("Nothing goes to us."),
    N_("Password fields are never read."),
)


# A subscriber's words: Voxling's own service, never the company behind it (core.branding).
SUBSCRIBER_DISCLOSURE_TEXT = N_(
    "While Voxling is working, it sends pictures of your screen, the text of the app you are "
    "using and, if you talk to it, your voice to Voxling's service. "
    "Password fields are never read."
)
SUBSCRIBER_DISCLOSURE_POINTS: tuple[str, ...] = (
    N_("While Voxling is working, it sends pictures of your screen, the text of the app you are "
       "using and, if you talk to it, your voice to Voxling's service."),
    N_("Password fields are never read."),
)


def disclosure_text(subscriber: bool = False) -> str:
    return tr(SUBSCRIBER_DISCLOSURE_TEXT if subscriber else DISCLOSURE_TEXT)


def disclosure_points(subscriber: bool = False) -> list[str]:
    return [tr(point) for point in (SUBSCRIBER_DISCLOSURE_POINTS if subscriber else DISCLOSURE_POINTS)]


PROJECT_URL = "https://github.com/zeyadmothafar/Voxling"
# Where history and memory are kept, as Windows names the folder (never the real path),
# kept left to right inside a right-to-left sentence (Unicode isolate marks) and on one line (word joiners).
DATA_FOLDER = "\u2066%LOCALAPPDATA%\u2060\\\u2060Voxling\u2069"


# --------------------------------------------------------------------------- theme plumbing

def use_theme(name: str) -> theme.Palette:
    """Make ``name`` (system | light | dark) the palette custom widgets paint with."""
    return SG.use_theme(name)


def pal() -> theme.Palette:
    return SG.pal()


def blend(a: str | QColor, b: str | QColor, t: float) -> QColor:
    """a moved a fraction ``t`` of the way towards b."""
    ca = theme.color(a) if isinstance(a, str) else QColor(a)
    cb = theme.color(b) if isinstance(b, str) else QColor(b)
    t = max(0.0, min(1.0, t))
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    )


def tone_color(tone: str, p: theme.Palette | None = None) -> QColor:
    """Ink for text or a line icon of this meaning, on glass (see ``shell_glass.ink``)."""
    return SG.ink(tone, p)


def qpalette(p: theme.Palette) -> QPalette:
    """A QPalette for the parts the stylesheet does not reach (placeholders, selection)."""
    q = QPalette()
    text, muted = SG.ink("text", p), SG.ink("muted", p)
    clear = QColor(0, 0, 0, 0)
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        disabled = group == QPalette.ColorGroup.Disabled
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase,
                     QPalette.ColorRole.Button):
            q.setColor(group, role, clear)
        q.setColor(group, QPalette.ColorRole.WindowText, muted if disabled else text)
        q.setColor(group, QPalette.ColorRole.Text, muted if disabled else text)
        q.setColor(group, QPalette.ColorRole.ButtonText, muted if disabled else text)
        q.setColor(group, QPalette.ColorRole.PlaceholderText, muted)
        q.setColor(group, QPalette.ColorRole.Highlight, SG.selection_color(p))
        q.setColor(group, QPalette.ColorRole.HighlightedText, text)
        q.setColor(group, QPalette.ColorRole.ToolTipText, text)
        q.setColor(group, QPalette.ColorRole.Link, SG.ink("accent", p))
    return q


def extra_stylesheet(p: theme.Palette) -> str:
    """The stylesheet for a glass window: type, ink and transparency."""
    return SG.shell_stylesheet(p)


def set_tone(widget: QWidget, tone: str) -> None:
    """Colour a label by meaning (ok | warn | danger | muted | faint | text | accent)."""
    if widget.property("tone") == tone:
        return
    widget.setProperty("tone", tone)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def apply_theme(window: QWidget, theme_name: str) -> theme.Palette:
    """Style one top-level window (and repaint its painted widgets)."""
    p = use_theme(theme_name)
    window.setPalette(qpalette(p))
    window.setStyleSheet(SG.shell_stylesheet(p))
    for child in window.findChildren(QWidget):
        child.update()
    window.update()
    return p


# --------------------------------------------------------------------------- Win32 helpers


def _on_windows_platform() -> bool:
    if sys.platform != "win32":
        return False
    app = QGuiApplication.instance()
    return app is not None and QGuiApplication.platformName() == "windows"


def set_dark_titlebar(window: QWidget, dark: bool) -> bool:
    """Ask DWM for a dark (or light) native title bar. Attribute 20 on current
    Windows, 19 on Windows 10 builds before 18985. Returns True when applied."""
    if not _on_windows_platform() or not window.isWindow():
        return False
    try:
        from ctypes import wintypes

        dwm = ctypes.WinDLL("dwmapi")
        fn = dwm.DwmSetWindowAttribute
        fn.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        fn.restype = ctypes.c_long
        hwnd = wintypes.HWND(int(window.winId()))
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):
            if fn(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                if window.isVisible():
                    _repaint_titlebar(hwnd, window.isActiveWindow())
                return True
    except (OSError, AttributeError, ValueError):
        pass
    return False


def _repaint_titlebar(hwnd, active: bool) -> None:
    """Windows 10 keeps drawing the old title bar colour on a window that is
    already showing until its frame is told to redraw."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    send = user32.SendMessageW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send.restype = ctypes.c_ssize_t
    wm_ncactivate = 0x0086
    send(hwnd, wm_ncactivate, 0 if active else 1, 0)
    send(hwnd, wm_ncactivate, 1 if active else 0, 0)


def force_foreground(window: QWidget) -> None:
    """Bring one of our windows to the front even when the request came from a
    global hotkey (Windows otherwise only flashes the taskbar)."""
    window.raise_()
    window.activateWindow()
    if not _on_windows_platform():
        return
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        hwnd = wintypes.HWND(int(window.winId()))
        fg = user32.GetForegroundWindow()
        if fg and int(fg) == int(window.winId()):
            return
        if user32.SetForegroundWindow(hwnd):
            return
        ours = kernel32.GetCurrentThreadId()
        theirs = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = bool(theirs and theirs != ours and user32.AttachThreadInput(theirs, ours, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(theirs, ours, False)
    except (OSError, AttributeError, ValueError):
        pass


def open_url(url: str) -> bool:
    """Open a web page in the user's browser. Only http(s) links are opened."""
    if not url.lower().startswith(("https://", "http://")):
        return False
    return bool(QDesktopServices.openUrl(QUrl(url)))


def open_folder(path: Path) -> bool:
    return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))


def register_window(ctx: Any, window: QWidget) -> None:
    """Tell the app this top-level window is Voxling's own (never a target).

    When the window is destroyed the app is told to forget it (where the app
    can): Windows reuses window handles, and a stale one would make Voxling
    ignore some later window of the user's."""
    try:
        hwnd = int(window.winId())
        ctx.register_window(hwnd)
    except Exception:  # a broken callback must not stop a window from opening
        log.debug("register_window failed", exc_info=True)
        return
    forget = getattr(ctx, "unregister_window", None)
    if callable(forget):
        window.destroyed.connect(lambda *_a, h=hwnd, f=forget: _forget_window(f, h))


def _forget_window(forget: Callable[[int], Any], hwnd: int) -> None:
    try:
        forget(hwnd)
    except Exception:  # noqa: BLE001 - a window closing must not raise
        log.debug("unregister_window failed", exc_info=True)


def center_on_pointer_screen(window: QWidget) -> None:
    screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    if screen is None:
        return
    handle = window.windowHandle()
    if handle is not None:
        handle.setScreen(screen)  # so a display with other scaling does not resize the window on arrival
    area = screen.availableGeometry()
    w = min(window.width(), area.width() - 40)
    h = min(window.height(), area.height() - 60)
    window.resize(w, h)
    window.move(area.x() + (area.width() - w) // 2, area.y() + max(20, (area.height() - h) // 2 - 10))


# --------------------------------------------------------------------------- small persistent UI state


def _ui_state_path() -> Path:
    return config_dir() / "ui_state.json"


def load_ui_state() -> dict:
    """Things only the shell cares about (how often a tip was shown, the last
    settings page). Never holds requests, keys or anything typed."""
    try:
        data = json.loads(_ui_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_ui_state(**changes: Any) -> None:
    data = load_ui_state()
    data.update(changes)
    try:
        _ui_state_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- other modules, imported defensively

# Labels and notes are English here (and in ``brain.providers``); show them
# through ``provider_label`` / ``short_label`` / ``provider_note``.
_FALLBACK_CATALOG: tuple[ProviderInfo, ...] = (
    ProviderInfo("gemini", "Google (Gemini)", "gemini", "https://aistudio.google.com/apikey",
                 default_model="gemini-4-hydrogen", models=("gemini-4-hydrogen",), supports_stt=True,
                 note=N_("Recommended. One key reads your screen and also understands your voice.")),
    ProviderInfo("openai", "OpenAI", "openai", "https://platform.openai.com/api-keys", supports_stt=True,
                 note=N_("The same key can also understand your voice.")),
    ProviderInfo("anthropic", "Anthropic (Claude)", "anthropic", "https://platform.claude.com/settings/keys",
                 default_model="claude-opus-5-5", models=("claude-opus-5-5",),
                 note=N_("Reads screens accurately. Voice needs a second key.")),
    ProviderInfo("openrouter", "OpenRouter", "openrouter", "https://openrouter.ai/keys",
                 note=N_("One key for many models.")),
    ProviderInfo("groq", "Groq", "groq", "https://console.groq.com/keys", supports_stt=True,
                 note=N_("Very fast. The same key can also understand your voice.")),
    ProviderInfo("ollama", N_("Ollama (on this PC)"), None, local=True,  # tr: a choice of service; keep the name Ollama
                 note=N_("Runs on your PC. Nothing leaves it.")),
    ProviderInfo("lmstudio", N_("LM Studio (on this PC)"), None, local=True,  # tr: a choice of service; keep the name LM Studio
                 note=N_("Runs on your PC. Nothing leaves it.")),
    ProviderInfo("openai-compatible", N_("Other (OpenAI-compatible)"), "openai-compatible",
                 note=N_("Any server that speaks the OpenAI API. You give its address.")),
    ProviderInfo("demo", N_("Demo (no key needed)"), None, local=True,
                 note=N_("A scripted tour. Nothing leaves this PC and nothing is clicked.")),
)

# ``voxling.brain.providers.catalog`` marks its own labels and notes. These are
# the short names ``short_label`` makes from two of its labels, used inside
# sentences ("Your screen goes to {service} ..."):
_CATALOG_TEXTS: tuple[str, ...] = (
    N_("Demo"),  # tr: the scripted demo, used as the name of a service inside sentences
    N_("Other"),  # tr: "another service", used as the name of a service inside sentences
)

# Labels that are only product names: the same in every language, never looked up.
_PRODUCT_NAMES: frozenset[str] = frozenset({
    "Google", "Google (Gemini)", "OpenAI", "OpenAI (GPT)", "Anthropic", "Anthropic (Claude)", "OpenRouter",
    "Groq", "Ollama", "LM Studio",
})


def _tr_catalog(text: str) -> str:
    """A catalogue label or note in the interface language (names stay as they are)."""
    if not text or text in _PRODUCT_NAMES:
        return text
    return tr(text)

# Vendors whose server address the user may need to set.
BASE_URL_VENDORS: dict[str, str] = {
    "ollama": "http://localhost:11434/v1",  # where its OpenAI-compatible API is (the bare address also works)
    "lmstudio": "http://localhost:1234/v1",
    "openai-compatible": "https://example.com/v1",
}


def catalog() -> tuple[ProviderInfo, ...]:
    """The provider catalogue, or a small local stand-in until it exists."""
    try:
        from ..brain.providers import CATALOG  # type: ignore[attr-defined]

        rows = tuple(r for r in CATALOG if isinstance(r, ProviderInfo))
        if rows:
            return rows
    except Exception:
        pass
    return _FALLBACK_CATALOG


def provider_info(vendor: str) -> ProviderInfo | None:
    vendor = "demo" if vendor == "fake" else vendor
    for row in catalog():
        if row.id == vendor:
            return row
    return None


def short_label(info: ProviderInfo | None, vendor: str = "") -> str:
    """'Anthropic (Claude)' -> 'Anthropic', in the interface language."""
    if info is None:
        if vendor:
            return vendor.capitalize()
        return tr("the service you picked")  # tr: stands in for a service name inside sentences such as "Your screen goes to {service} while Voxling works."
    english = PROVIDER_LABELS.get(info.id, info.label)
    return _tr_catalog(english.split(" (")[0].strip() or english)


# What the user reads for a provider, where the catalogue's own label uses a
# product name (the service is "Google" everywhere a user reads; only the key
# keeps Google's own name for it, "Gemini key").
PROVIDER_LABELS: dict[str, str] = {
    "gemini": N_("Google (recommended)"),  # tr: a choice of service; keep the name Google
    "openai": "OpenAI",
}


def provider_label(info: ProviderInfo | None, vendor: str = "") -> str:
    """What a user reads for a provider, in the interface language."""
    if info is None:
        return vendor
    return _tr_catalog(PROVIDER_LABELS.get(info.id, info.label))


# Plain-word notes for setup and settings, where the catalogue's own note uses
# words an everyday user should not have to know.
PROVIDER_NOTES: dict[str, str] = {
    "gemini": N_("One Gemini key from Google does everything: talking with you, seeing your screen and the "
                 "longer jobs."),
    "openrouter": N_("One key for many services."),
    "openai-compatible": N_("Any server that works the way OpenAI's does. Enter its address; a key is optional."),
}


def provider_note(info: ProviderInfo | None) -> str:
    """One plain line about a provider, in the interface language."""
    if info is None:
        return ""
    return _tr_catalog(PROVIDER_NOTES.get(info.id, info.note))


def model_is_here(info: ProviderInfo | None, settings: Settings) -> bool:
    """What a program on this PC says of itself ("nothing leaves your computer") is true of the model chosen in it.
    Ollama also has models that run on its own servers, and either program may run on another computer."""
    from ..brain.live.voice_parts import model_place

    return info is None or not info.local or is_demo(info.id) or model_place(settings) == "here"


# A subscriber's key: saved like the others (Credential Manager "Voxling:voxling", core.subscription).
class Said(QObject):
    """Brings what a thread found out to the interface: level ("info" or "warn"), message, hint (English)."""

    said = Signal(str, str, str)


def manage_subscription(ctx: Any, said: Any) -> None:
    """"Manage subscription": the service emails the link. ``said`` (a signal: level, message, hint) tells that it did, or
    what went wrong."""
    from ..core.subscription import voxling_key

    key = voxling_key(getattr(ctx, "secrets", None))
    if not key:
        return

    def ask() -> None:
        try:
            answer = ("info", service.email_manage_link(key), "")
        except ProviderError as exc:
            answer = ("warn", str(exc), getattr(exc, "hint", "") or "")
        except Exception:
            log.warning("the link to the subscription could not be asked for", exc_info=True)
            answer = ("warn", *service.PROBLEMS["voxling_busy"][:2])
        try:
            said.emit(*answer)
        except RuntimeError:  # its window is gone
            pass

    threading.Thread(target=ask, name="voxling-manage", daemon=True).start()


VOXLING_KEY = ProviderInfo(id="voxling", label="Voxling", key_name="voxling", key_url=service.SITE_URL)


def is_demo(vendor: str) -> bool:
    return vendor in ("demo", "fake")


# Vendors whose key field exists but may be left empty.
KEY_OPTIONAL: frozenset[str] = frozenset({"openai-compatible"})


def key_required(info: ProviderInfo | None) -> bool:
    return bool(info and info.key_name and info.id not in KEY_OPTIONAL)


def has_key(ctx: Any, info: ProviderInfo | None) -> bool:
    """True when the provider needs no key or one is saved."""
    if not key_required(info):
        return True
    try:
        return bool(ctx.secrets.get(info.key_name))  # type: ignore[union-attr]
    except Exception:
        return False


def voice_vendor(settings: Settings, secrets: Any = None) -> str | None:
    """Where speech is turned into text right now: a vendor id, "local", ""
    (voice is off or not set up) or None when that cannot be known."""
    stt = (settings.stt or "auto").strip().lower()
    if stt in ("off", "none", "disabled"):
        return ""
    if stt == "auto":
        try:
            from ..voice.stt import resolve_auto  # type: ignore[attr-defined]

            spec = resolve_auto(settings, secrets)
        except Exception:
            return None
        if not spec:
            return ""
        stt = str(spec).lower()
    return stt.split(":", 1)[0]


def talk_vendor(settings: Settings, secrets: Any = None) -> str | None:
    """Where the user's voice goes the way they talk now: in a conversation to the model that holds it or to
    what hears for the chosen model, else to what turns a recording into text. Answers as ``voice_vendor``."""
    if getattr(settings, "interaction", "live") != "live":
        return voice_vendor(settings, secrets)
    try:
        from ..brain.live import engines, voice_parts

        engine = engines.conversation_engine(settings, secrets)
        if engine != "own":
            return engine  # "" for the demo: its conversation is scripted
        hear = voice_parts.hear_part(settings, secrets)
    except Exception:
        return None
    if hear.problem or not hear.engine:
        return ""
    return "local" if hear.on_pc else "openai-compatible" if hear.engine == "server" else hear.engine


def _answers_sentence(settings: Settings, secrets: Any = None) -> str:
    """In a conversation through the chosen model: which other service reads its answers aloud ("" when none does)."""
    if getattr(settings, "interaction", "live") != "live":
        return ""
    try:
        from ..brain.live import engines, voice_parts

        speak = voice_parts.speak_part(settings, secrets)
        if (engines.conversation_engine(settings, secrets) != "own" or speak.on_pc or speak.problem
                or speak.engine == voice_parts.chat_vendor(settings)):
            return ""
    except Exception:
        return ""
    if speak.engine == "server":
        return tr("The answers go to your speech server to be read aloud.")
    return tr("The answers go to {voice_service} to be read aloud.",  # tr: {voice_service} is the name of a service, such as OpenAI
              voice_service=short_label(provider_info(speak.engine), speak.engine))


def privacy_sentence(settings: Settings, secrets: Any = None) -> str:
    """Plain words about where the screen, the voice and the answers read aloud go (in the
    interface language). Every variant is made of whole sentences."""
    if branding.is_subscriber(secrets):
        return _subscriber_privacy_sentence(settings, secrets)
    return " ".join(filter(None, (_screen_and_voice(settings, secrets), _answers_sentence(settings, secrets))))


def _screen_and_voice(settings: Settings, secrets: Any) -> str:
    vendor = settings.vendor()
    info = provider_info(vendor)
    name = short_label(info, vendor)
    voice = talk_vendor(settings, secrets)
    voice_cloud = voice not in (None, "", "local")
    own_server = voice == "openai-compatible"  # the user's own speech server: no name to show
    voice_name = short_label(provider_info(voice or ""), voice or "") if voice_cloud and not own_server else ""
    if is_demo(vendor):
        if voice_cloud:
            if own_server:
                return tr("Demo: your screen stays on this PC. Voice goes to your speech server.")
            return tr("Demo: your screen stays on this PC. Voice goes to {voice_service}.",  # tr: {voice_service} is the name of a service, such as OpenAI
                      voice_service=voice_name)
        return tr("Demo: nothing leaves this PC.")
    if info is not None and info.local:
        from ..brain.live.voice_parts import model_place

        place = model_place(settings)
        if place != "here":
            screen = (tr("{service} runs this model online, so your screen goes to its servers while Voxling works.",  # tr: {service} is a program such as Ollama
                         service=name) if place == "online" else
                      tr("{service} runs on another computer, so your screen goes there while Voxling works.",  # tr: {service} is a program such as Ollama
                         service=name))
            heard = (tr("Voice goes to your speech server.") if own_server else
                     tr("Voice goes to {voice_service}.", voice_service=voice_name) if voice_cloud else  # tr: {voice_service} is the name of a service, such as OpenAI
                     tr("Voice stays on this PC.") if voice == "local" else "")
            return " ".join(filter(None, (screen, heard)))
        if voice_cloud:
            if own_server:
                return tr("{service}: your screen stays on this PC. Voice goes to your speech server.",  # tr: {service} is a program on this PC, such as Ollama
                          service=name)
            return tr("{service}: your screen stays on this PC. Voice goes to {voice_service}.",  # tr: {service} is a program on this PC, such as Ollama; {voice_service} the name of a service, such as OpenAI
                      service=name, voice_service=voice_name)
        return tr("{service}: screen and voice stay on this PC.", service=name)  # tr: {service} is a program on this PC, such as Ollama
    if getattr(settings, "interaction", "live") == "live":
        from ..brain.live.engines import LABELS as LIVE_LABELS, conversation_vendor

        live = conversation_vendor(settings, secrets)
        if live and live != vendor:
            # The provider can't hold a conversation: a saved key of another one does.
            return tr("In a conversation your screen and voice go to {live_service}; typed requests go to {service}.",  # tr: {live_service} and {service} are names of services, such as Google Gemini and Claude
                      live_service=LIVE_LABELS[live], service=name)
    if voice is None or voice == vendor:
        return tr("Screen and voice go to {service} while Voxling works.", service=name)  # tr: {service} is the name of a service, such as Google
    if voice == "local":
        return tr("Your screen goes to {service} while Voxling works. Voice stays on this PC.", service=name)  # tr: {service} is the name of a service, such as Google
    if voice == "":
        return tr("Your screen goes to {service} while Voxling works.", service=name)  # tr: {service} is the name of a service, such as Google
    if own_server:
        return tr("Screen goes to {service} and voice to your speech server while Voxling works.",  # tr: {service} is the name of a service, such as Google
                  service=name)
    return tr("Screen goes to {service} and voice to {voice_service} while Voxling works.",  # tr: {service} and {voice_service} are names of services, such as Google and OpenAI
              service=name, voice_service=voice_name)


def _subscriber_privacy_sentence(settings: Settings, secrets: Any) -> str:
    """Where a subscriber's screen and voice go: Voxling's service, by no other name."""
    voice = talk_vendor(service.engine_settings(settings, secrets), service.engine_secrets(secrets))
    if voice == "local":
        return tr("Your screen goes to Voxling's service while Voxling works. Voice stays on this PC.")
    if voice == "":
        return tr("Your screen goes to Voxling's service while Voxling works.")
    return tr("Your screen and voice go to Voxling's service while Voxling works.")


def stt_choices() -> list[tuple[str, str]]:
    """(spec, label) for the cloud speech-to-text options, from the voice module when it is there."""
    try:
        from ..voice.stt import DEFAULT_MODELS, KEY_VENDORS  # type: ignore[attr-defined]

        pairs = [(v, DEFAULT_MODELS[v]) for v in KEY_VENDORS if v in DEFAULT_MODELS]
    except Exception:
        pairs = [("openai", "gpt-4o-mini-transcribe"), ("groq", "whisper-large-v3-turbo")]
    out = []
    for vendor, model in pairs:
        name = short_label(provider_info(vendor), vendor)
        out.append((f"{vendor}:{model}", tr("{service} (uses your {service} key)", service=name)))  # tr: a choice of speech service; {service} is its name, such as OpenAI
    return out


def stt_status_safe(settings: Settings, secrets: Any) -> tuple[bool | None, str]:
    """(usable, sentence in the interface language); usable is None when the
    voice module is not there yet. The sentence comes from ``voxling.voice.stt``
    in English and is looked up in the catalogue."""
    try:
        from ..voice import stt_status  # type: ignore[attr-defined]

        ok, sentence = stt_status(service.engine_settings(settings, secrets), service.engine_secrets(secrets))
    except Exception:
        return None, tr("Voice is not set up in this build yet. You can still type.")
    if branding.is_subscriber(secrets) and branding.names_vendor(str(sentence)):
        sentence = (N_("Voice uses your Voxling subscription.") if ok  # tr: a status line in Settings > Voice for a subscriber
                    else branding.neutral_sentence(str(sentence)))
    return bool(ok), tr(str(sentence))


def mic_status_safe() -> tuple[bool | None, str]:
    """(usable, sentence in the interface language). The sentence comes from
    ``voxling.voice.mic.MicRecorder.available`` in English."""
    try:
        from ..voice import MicRecorder  # type: ignore[attr-defined]

        ok, message = MicRecorder.available()
    except Exception:
        return None, tr("Could not check for a microphone.")
    return bool(ok), tr(str(message))


def list_voices_safe() -> list[tuple[str, str]]:
    try:
        from ..voice import list_voices  # type: ignore[attr-defined]

        return [(str(i), str(n)) for i, n in list_voices()]
    except Exception:
        return []


def remember_secret_safe(value: str) -> None:
    """Let the log scrubber know about a key the user just typed."""
    try:
        from ..core.redact import remember_secret  # type: ignore[attr-defined]

        remember_secret(value)
    except Exception:
        pass


# Key names as printed on key caps. English here; shown through ``key_label``.
_KEY_DISPLAY = {
    "ctrl": N_("Ctrl"), "shift": N_("Shift"), "alt": N_("Alt"), "win": N_("Win"),  # tr: name of a keyboard key as printed on keyboards in your language; keep it as short as on a key cap
    "escape": N_("Esc"), "enter": N_("Enter"), "space": N_("Space"), "tab": N_("Tab"),  # tr: name of a keyboard key as printed on keyboards in your language; keep it as short as on a key cap
    "backspace": N_("Backspace"), "delete": N_("Del"), "insert": N_("Ins"), "home": N_("Home"),  # tr: name of a keyboard key as printed on keyboards in your language; keep it as short as on a key cap
    "end": N_("End"), "pageup": N_("PgUp"), "pagedown": N_("PgDn"), "printscreen": N_("PrtSc"),  # tr: name of a keyboard key as printed on keyboards in your language; keep it as short as on a key cap
    "up": N_("Up"), "down": N_("Down"), "left": N_("Left"), "right": N_("Right"),  # tr: name of an arrow key on the keyboard (the Up arrow, ...); keep it as short as on a key cap
}
# Longer names where a key is written in a sentence rather than on a cap.
_KEY_TEXT = {
    "insert": N_("Insert"), "pageup": N_("Page Up"), "pagedown": N_("Page Down"),  # tr: name of a keyboard key as printed on keyboards in your language
    "printscreen": N_("Print Screen"), "capslock": N_("Caps Lock"),  # tr: name of a keyboard key as printed on keyboards in your language
}


def key_label(key: str, *, cap: bool = True) -> str:
    """One canonical key name ('ctrl', 'f5', 'a') as the user reads it, in the
    interface language: short as on a key cap, or (``cap=False``) as written
    in a sentence."""
    english = (None if cap else _KEY_TEXT.get(key)) or _KEY_DISPLAY.get(key)
    if english:
        return tr(english)
    return key.upper() if len(key) <= 3 else key.capitalize()


def normalize_combo(text: str) -> str:
    """'Ctrl + Win' -> 'ctrl+win' (modifiers first, in the canonical order).
    Raises ValueError for something that is not a shortcut."""
    parts: Sequence[str]
    try:
        from ..core.keys import parse_combo  # type: ignore[attr-defined]

        parts = tuple(parse_combo(text))
    except ImportError:
        aliases = {"control": "ctrl", "cmd": "win", "super": "win", "meta": "win", "windows": "win",
                   "option": "alt", "return": "enter", "esc": "escape", "del": "delete"}
        parts = tuple(aliases.get(s.strip().lower(), s.strip().lower()) for s in text.split("+"))
    except Exception as exc:  # CommandError from the real parser
        raise ValueError(str(exc)) from None
    if not parts or any(not s for s in parts):
        raise ValueError("empty shortcut")
    mods = [m for m in MODIFIERS if m in parts]
    rest = [k for k in parts if k not in MODIFIERS]
    return "+".join(mods + rest)


def combo_keys(combo: str) -> list[str]:
    """Key-cap names of each key in a canonical combo, in the interface
    language: 'ctrl+win' -> ['Ctrl', 'Win']."""
    return [key_label(k) for k in combo.split("+") if k]


def display_combo(combo: str) -> str:
    """'ctrl+win' -> 'Ctrl+Win', with key names in the interface language."""
    try:
        from ..core.keys import display_key, parse_combo  # type: ignore[attr-defined]

        keys = tuple(parse_combo(combo))
    except Exception:
        return "+".join(key_label(k, cap=False) for k in combo.split("+") if k)
    shown = []
    for key in keys:
        if key in _KEY_DISPLAY or key in _KEY_TEXT:
            shown.append(key_label(key, cap=False))
        else:  # letters, F keys, and the rarer names Windows uses (left in English)
            shown.append(str(display_key(key)))
    return "+".join(shown)


def human_duration(seconds: float) -> str:
    """'45 s', '3 min 05 s', '1 h 02 min', in the interface language."""
    s = max(0, int(round(seconds)))
    if s < 60:
        return tr("{s} s", s=s)  # tr: a duration in seconds, abbreviated as on a stopwatch
    m, s = divmod(s, 60)
    if m < 60:
        return tr("{m} min {ss} s", m=m, ss=f"{s:02d}")  # tr: a duration: {m} minutes and {ss} seconds (two digits), abbreviated
    h, m = divmod(m, 60)
    return tr("{h} h {mm} min", h=h, mm=f"{m:02d}")  # tr: a duration: {h} hours and {mm} minutes (two digits), abbreviated


def clock_duration(seconds: float) -> str:
    """'3:05': minutes and seconds, as on a clock (the same in every language)."""
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


# --------------------------------------------------------------------------- glyphs (drawn, no image files)
#
# Line icons on a 20 x 20 grid, stroked 1.5 units with round caps. Each builder
# returns (stroke_path, fill_path).


def _g_mic() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addRoundedRect(QRectF(7.25, 2.5, 5.5, 9.5), 2.75, 2.75)
    s.moveTo(4.75, 9.5)
    s.arcTo(QRectF(4.75, 4.25, 10.5, 10.5), 180, 180)
    s.moveTo(10, 14.75)
    s.lineTo(10, 17.5)
    s.moveTo(7.5, 17.5)
    s.lineTo(12.5, 17.5)
    return s, QPainterPath()


def _g_mic_off() -> tuple[QPainterPath, QPainterPath]:
    """The microphone struck through (muted)."""
    s, f = _g_mic()
    s.moveTo(4.0, 3.0)
    s.lineTo(16.0, 17.0)
    return s, f


def _g_send() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(10, 15.5)
    s.lineTo(10, 4.75)
    s.moveTo(5.5, 9.25)
    s.lineTo(10, 4.75)
    s.lineTo(14.5, 9.25)
    return s, QPainterPath()


def _g_stop() -> tuple[QPainterPath, QPainterPath]:
    f = QPainterPath()
    f.addRoundedRect(QRectF(5.5, 5.5, 9, 9), 2, 2)
    return QPainterPath(), f


def _g_close() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(5.75, 5.75)
    s.lineTo(14.25, 14.25)
    s.moveTo(14.25, 5.75)
    s.lineTo(5.75, 14.25)
    return s, QPainterPath()


def _g_check() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(4.75, 10.5)
    s.lineTo(8.5, 14.25)
    s.lineTo(15.5, 6.25)
    return s, QPainterPath()


def _g_minus() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(5.5, 10)
    s.lineTo(14.5, 10)
    return s, QPainterPath()


def _g_plus() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(5.5, 10)
    s.lineTo(14.5, 10)
    s.moveTo(10, 5.5)
    s.lineTo(10, 14.5)
    return s, QPainterPath()


def _g_chevron_down() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(5.75, 8)
    s.lineTo(10, 12.25)
    s.lineTo(14.25, 8)
    return s, QPainterPath()


def _g_chevron_right() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(8, 5.75)
    s.lineTo(12.25, 10)
    s.lineTo(8, 14.25)
    return s, QPainterPath()


def _g_history() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(10, 10), 7, 7)
    s.moveTo(10, 6)
    s.lineTo(10, 10)
    s.lineTo(12.75, 11.75)
    return s, QPainterPath()


def _g_settings() -> tuple[QPainterPath, QPainterPath]:
    # Three sliders: reads clearly at 16 px, where a toothed gear turns to mush.
    s = QPainterPath()
    for y, knob in ((5.5, 12.5), (10.0, 7.0), (14.5, 13.0)):
        s.moveTo(3.5, y)
        s.lineTo(knob - 2.1, y)
        s.moveTo(knob + 2.1, y)
        s.lineTo(16.5, y)
        s.addEllipse(QPointF(knob, y), 2.1, 2.1)
    return s, QPainterPath()


def _g_pin() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(6.75, 3.25)
    s.lineTo(13.25, 3.25)
    s.moveTo(8, 3.25)
    s.lineTo(8, 8.5)
    s.lineTo(5.5, 11.75)
    s.lineTo(14.5, 11.75)
    s.lineTo(12, 8.5)
    s.lineTo(12, 3.25)
    s.moveTo(10, 11.75)
    s.lineTo(10, 17.25)
    return s, QPainterPath()


def _g_eye() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(2.5, 10)
    s.cubicTo(5, 5.25, 15, 5.25, 17.5, 10)
    s.cubicTo(15, 14.75, 5, 14.75, 2.5, 10)
    s.addEllipse(QPointF(10, 10), 2.4, 2.4)
    return s, QPainterPath()


def _g_eye_off() -> tuple[QPainterPath, QPainterPath]:
    s, f = _g_eye()
    s.moveTo(4.25, 16)
    s.lineTo(15.75, 4)
    return s, f


def _g_refresh() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    rect = QRectF(4, 4.2, 12, 12)
    s.arcMoveTo(rect, 22)
    s.arcTo(rect, 22, 300)
    s.moveTo(16, 3.6)
    s.lineTo(16, 8)
    s.lineTo(11.6, 8)
    return s, QPainterPath()


def _g_info() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(10, 10), 7, 7)
    s.moveTo(10, 9.5)
    s.lineTo(10, 13.75)
    f = QPainterPath()
    f.addEllipse(QPointF(10, 6.6), 0.95, 0.95)
    return s, f


def _g_warn() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(10, 3.25)
    s.lineTo(17.25, 15.75)
    s.lineTo(2.75, 15.75)
    s.closeSubpath()
    s.moveTo(10, 8)
    s.lineTo(10, 11.25)
    f = QPainterPath()
    f.addEllipse(QPointF(10, 13.6), 0.95, 0.95)
    return s, f


def _g_error() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(10, 10), 7, 7)
    s.moveTo(7.5, 7.5)
    s.lineTo(12.5, 12.5)
    s.moveTo(12.5, 7.5)
    s.lineTo(7.5, 12.5)
    return s, QPainterPath()


def _g_ok() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(10, 10), 7, 7)
    s.moveTo(6.9, 10.3)
    s.lineTo(9.1, 12.5)
    s.lineTo(13.2, 7.8)
    return s, QPainterPath()


def _g_search() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(9, 9), 5, 5)
    s.moveTo(12.8, 12.8)
    s.lineTo(16.5, 16.5)
    return s, QPainterPath()


def _g_trash() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(4.25, 6)
    s.lineTo(15.75, 6)
    s.moveTo(8, 6)
    s.lineTo(8, 3.75)
    s.lineTo(12, 3.75)
    s.lineTo(12, 6)
    s.moveTo(5.75, 6)
    s.lineTo(6.6, 16.5)
    s.lineTo(13.4, 16.5)
    s.lineTo(14.25, 6)
    return s, QPainterPath()


def _g_shield() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(10, 2.9)
    s.lineTo(15.75, 5.1)
    s.lineTo(15.75, 9.75)
    s.cubicTo(15.75, 13.6, 13, 16.1, 10, 17.3)
    s.cubicTo(7, 16.1, 4.25, 13.6, 4.25, 9.75)
    s.lineTo(4.25, 5.1)
    s.closeSubpath()
    return s, QPainterPath()


def _g_bolt() -> tuple[QPainterPath, QPainterPath]:
    f = QPainterPath()
    f.addPolygon(QPolygonF([QPointF(11.6, 2.4), QPointF(4.6, 11.2), QPointF(9.2, 11.2), QPointF(8.4, 17.6),
                            QPointF(15.4, 8.8), QPointF(10.8, 8.8)]))
    f.closeSubpath()
    return QPainterPath(), f


def _g_cursor() -> tuple[QPainterPath, QPainterPath]:
    f = QPainterPath()
    f.addPolygon(QPolygonF([QPointF(5.2, 2.8), QPointF(5.2, 16.2), QPointF(8.7, 12.9), QPointF(11.0, 17.6),
                            QPointF(13.2, 16.6), QPointF(10.9, 12.0), QPointF(15.6, 12.0)]))
    f.closeSubpath()
    return QPainterPath(), f


def _g_dot() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.addEllipse(QPointF(10, 10), 3.4, 3.4)
    return s, QPainterPath()


def _g_arrow_right() -> tuple[QPainterPath, QPainterPath]:
    s = QPainterPath()
    s.moveTo(4.5, 10)
    s.lineTo(15.25, 10)
    s.moveTo(10.75, 5.5)
    s.lineTo(15.25, 10)
    s.lineTo(10.75, 14.5)
    return s, QPainterPath()


def _mirrored(builder: Callable[[], tuple[QPainterPath, QPainterPath]]) -> Callable[[], tuple[QPainterPath, QPainterPath]]:
    """A glyph flipped left to right on its 20-unit grid."""
    def build() -> tuple[QPainterPath, QPainterPath]:
        from PySide6.QtGui import QTransform

        flip = QTransform(-1, 0, 0, 1, 20, 0)
        s, f = builder()
        return flip.map(s), flip.map(f)
    return build


_GLYPH_BUILDERS: dict[str, Callable[[], tuple[QPainterPath, QPainterPath]]] = {
    "mic": _g_mic, "mic-off": _g_mic_off, "send": _g_send, "stop": _g_stop, "close": _g_close, "check": _g_check,
    "minus": _g_minus, "plus": _g_plus, "chevron-down": _g_chevron_down, "chevron-right": _g_chevron_right,
    "chevron-left": _mirrored(_g_chevron_right),
    "history": _g_history, "settings": _g_settings, "pin": _g_pin, "eye": _g_eye, "eye-off": _g_eye_off,
    "refresh": _g_refresh, "info": _g_info, "warn": _g_warn, "error": _g_error, "ok": _g_ok,
    "search": _g_search, "trash": _g_trash, "shield": _g_shield, "bolt": _g_bolt, "cursor": _g_cursor, "dot": _g_dot,
    "arrow-right": _g_arrow_right, "arrow-left": _mirrored(_g_arrow_right),
}
_glyph_cache: dict[str, tuple[QPainterPath, QPainterPath]] = {}

# Glyphs that point "forward": they point the other way while the interface
# reads right to left. Everything else (the microphone, check marks, clocks,
# media glyphs) is never mirrored.
_FORWARD_GLYPHS: dict[str, str] = {"chevron-right": "chevron-left", "arrow-right": "arrow-left"}


def directional_glyph(name: str, rtl: bool) -> str:
    """``name``, or its mirror image while right to left for glyphs that point forward."""
    return _FORWARD_GLYPHS.get(name, name) if rtl else name


def paint_glyph(painter: QPainter, name: str, rect: QRectF, color: QColor, stroke: float = 1.5) -> None:
    """Draw one line icon into ``rect`` (any size; the 20-unit grid is scaled)."""
    if name not in _glyph_cache:
        builder = _GLYPH_BUILDERS.get(name)
        if builder is None:
            return
        _glyph_cache[name] = builder()
    stroke_path, fill_path = _glyph_cache[name]
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / 20.0, rect.height() / 20.0)
    if not fill_path.isEmpty():
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(fill_path)
    if not stroke_path.isEmpty():
        pen = QPen(color, stroke)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(stroke_path)
    painter.restore()


def glyph_pixmap(name: str, color: QColor, size: int = 16, dpr: float = 1.0) -> QPixmap:
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    paint_glyph(painter, name, QRectF(0, 0, size, size), color)
    painter.end()
    return pm

# Tray / window icon: the orb's silhouette. A glass circle with a highlight dot,
# tinted by what Voxling is doing with the orb's own colours (theme.ORB_COLORS),
# so the tray says the same thing as the drop on the desktop. Listening and busy
# are both the orb's orange, so they also carry the orb's marks: a ring of light
# (listening) and the liquid's S swirl, turning (busy). A deep outline holds it
# on a light taskbar; the bright body and highlight hold it on a dark one.
TRAY_STATES: tuple[str, ...] = ("idle", "listening", "busy", "attention", "error", "done")
# Which of the orb's looks each tray state wears.
TRAY_ORB_LOOK: dict[str, str] = {
    "idle": "off",  # the resting bead: the liquid, dimmed
    "listening": "hearing",  # the orange, with a ring of light
    "busy": "thinking",  # the deeper ember, with the S swirl turning
    "attention": "paused",  # amber: waiting for you, or reconnecting
    "error": "error",  # red
    "done": "done",  # green
    "brand": "off",  # the app icon: the liquid at full strength
}
_TRAY_DIM = QColor("#857C78")  # what the idle orange is dimmed towards: a warm grey


def _rgb(hex_color: str) -> QColor:
    return QColor(hex_color)


def _shade(c: QColor, k: float, alpha: int = 255) -> QColor:
    """``c`` darkened (k < 1) or lightened towards white (k > 1)."""
    if k <= 1.0:
        out = QColor(int(c.red() * k), int(c.green() * k), int(c.blue() * k))
    else:
        t = min(1.0, k - 1.0)
        out = QColor(int(c.red() + (255 - c.red()) * t), int(c.green() + (255 - c.green()) * t),
                     int(c.blue() + (255 - c.blue()) * t))
    out.setAlpha(alpha)
    return out


def tray_colors(state: str) -> tuple[QColor, QColor, QColor]:
    """The three colours the tray orb is tinted with in ``state``."""
    look = TRAY_ORB_LOOK.get(state, "off")
    c0, c1, c2 = (_rgb(h) for h in theme.ORB_COLORS.get(look, theme.LIQUID))
    if state == "idle":
        c0, c1, c2 = (blend(c, _TRAY_DIM, 0.38) for c in (c0, c1, c2))
    return c0, c1, c2


def _paint_tile(painter: QPainter, size: float, state: str, frame: int) -> None:
    """The orb's silhouette in a ``size`` square: glass circle, colour inside, highlight dot."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c0, c1, c2 = tray_colors(state)
    cx = cy = size / 2.0
    outline_w = max(1.0, size / 22.0)
    r = size * 0.5 - outline_w * 0.5 - max(0.5, size * 0.03)
    circle = QPainterPath()
    circle.addEllipse(QPointF(cx, cy), r, r)

    # The body: the first colour lit from the top left, deepening to the bottom right.
    body = QRadialGradient(QPointF(cx - r * 0.35, cy - r * 0.40), r * 1.65)
    body.setColorAt(0.0, _shade(c1, 1.25))
    body.setColorAt(0.45, c0)
    body.setColorAt(1.0, _shade(c0, 0.55))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(circle, body)
    painter.setClipPath(circle)
    # A second colour drifting inside (it turns while Voxling is busy).
    ang = math.radians(35.0 + 45.0 * (frame % 8 if state == "busy" else 0))
    bx, by = cx + math.cos(ang) * r * 0.42, cy + math.sin(ang) * r * 0.42
    blob = QRadialGradient(QPointF(bx, by), r * 0.85)
    blob.setColorAt(0.0, _shade(c2, 1.0, 200))
    blob.setColorAt(1.0, _shade(c2, 1.0, 0))
    painter.fillRect(QRectF(0, 0, size, size), blob)
    # The caustic: light gathering in the bottom of the drop.
    caustic = QRadialGradient(QPointF(cx, cy + r * 0.62), r * 0.6)
    caustic.setColorAt(0.0, _shade(c1, 1.55, 150))
    caustic.setColorAt(1.0, _shade(c1, 1.55, 0))
    painter.fillRect(QRectF(0, 0, size, size), caustic)
    mark_w = max(1.0, size / 16.0)
    if state == "busy":  # the liquid's S swirl, turning a step each frame
        swirl = QPainterPath()
        for i in range(13):
            u = -1.0 + 2.0 * i / 12.0
            pt = QPointF(u * r, 0.46 * r * math.sin(math.pi * u))
            swirl.moveTo(pt) if i == 0 else swirl.lineTo(pt)
        painter.save()
        painter.translate(cx, cy)
        painter.rotate(-30.0 + 45.0 * (frame % 8))
        pen = QPen(_shade(c2, 1.35, 235), mark_w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(swirl)
        painter.restore()
    elif state == "listening":  # the orb's ring of light just inside the rim
        painter.setPen(QPen(_shade(c2, 1.35, 235), mark_w))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r * 0.64, r * 0.64)
    painter.setClipping(False)

    # The highlight dot, the orb's glint: a bright core with a soft edge.
    hx, hy, hr = cx - r * 0.36, cy - r * 0.40, max(1.1, r * 0.30)
    glint = QRadialGradient(QPointF(hx, hy), hr)
    glint.setColorAt(0.0, QColor(255, 255, 255, 250))
    glint.setColorAt(0.55, QColor(255, 255, 255, 215))
    glint.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setBrush(glint)
    painter.drawEllipse(QPointF(hx, hy), hr, hr)

    # Edges: a deep outline for light taskbars, a thin light rim inside it for dark ones.
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(_shade(c0, 0.38, 235), outline_w))
    painter.drawEllipse(QPointF(cx, cy), r, r)
    if size >= 20:
        painter.setPen(QPen(QColor(255, 255, 255, 110), max(0.8, size / 40.0)))
        inner = r - outline_w * 0.5 - max(0.4, size / 80.0)
        painter.drawEllipse(QPointF(cx, cy), inner, inner)
    painter.restore()


def paint_mark(painter: QPainter, rect: QRectF, state: str = "idle", frame: int = 0) -> None:
    """Draw the tray mark into a square rect."""
    painter.save()
    painter.translate(rect.topLeft())
    _paint_tile(painter, min(rect.width(), rect.height()), state, frame)
    painter.restore()


_mark_source: QPixmap | None = None
_mark_pixmaps: dict[tuple[int, int], QPixmap] = {}


def mark_pixmap(size: int, dpr: float = 1.0) -> QPixmap | None:
    """The orange V of the logo fitted in a ``size`` square (cached per size and
    ratio), or None when the picture is missing."""
    global _mark_source
    key = (int(size), int(round(dpr * 100)))
    pm = _mark_pixmaps.get(key)
    if pm is not None:
        return pm
    if _mark_source is None:
        path = Path(__file__).with_name("assets") / "voxling-mark.png"
        source = QPixmap(str(path)) if path.is_file() else QPixmap()
        _mark_source = source
    if _mark_source.isNull():
        return None
    px = max(1, round(size * dpr))
    pm = _mark_source.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    pm.setDevicePixelRatio(dpr)
    if len(_mark_pixmaps) > 32:
        _mark_pixmaps.clear()
    _mark_pixmaps[key] = pm
    return pm


class Mark(SG.Drop):
    """Voxling's mark in a window: the orange V of the logo (the glass orb if the
    picture is missing). The orb itself lives on the desktop."""

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        dpr = float(self.devicePixelRatioF()) or 1.0
        side = min(self.width(), self.height())
        pm = mark_pixmap(side, dpr)
        if pm is None:
            SG.paint_drop(p, QRectF(self.rect()))
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w, h = pm.width() / dpr, pm.height() / dpr
        p.drawPixmap(QPointF((self.width() - w) / 2.0, (self.height() - h) / 2.0), pm)


def tray_icon(state: str = "idle", frame: int = 0) -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        _paint_tile(painter, float(size), state, frame)
        painter.end()
        icon.addPixmap(pm)
    return icon


_app_icon: QIcon | None = None


def app_icon() -> QIcon:
    """Voxling's mark (the orange V from the logo) for windows and the taskbar.
    Falls back to the drawn tile if the picture is missing."""
    global _app_icon
    if _app_icon is None:
        mark = Path(__file__).with_name("assets") / "voxling-mark.png"
        if mark.is_file():
            source = QPixmap(str(mark))
            if not source.isNull():
                icon = QIcon()
                for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
                    icon.addPixmap(source.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
                _app_icon = icon
                return _app_icon
        icon = QIcon()
        for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            pm = QPixmap(size, size)
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            _paint_tile(painter, float(size), "brand", 0)
            painter.end()
            icon.addPixmap(pm)
        _app_icon = icon
    return _app_icon


# --------------------------------------------------------------------------- simple pieces


def label(text: str = "", name: str = "", *, wrap: bool = False, selectable: bool = False) -> QLabel:
    """A QLabel with an object-name variant (display, title, heading, section, strong, lead, muted, caption)."""
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    if wrap:
        lab.setWordWrap(True)
        lab.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


class Hairline(QWidget):
    """A light separator inside glass."""

    def __init__(self, vertical: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.vertical = vertical
        if vertical:
            self.setFixedWidth(1)
        else:
            self.setFixedHeight(1)
        self.setObjectName("sep")

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        c = QColor(255, 255, 255, 20) if SG.is_dark() else QColor(20, 30, 60, 28)
        p.fillRect(self.rect(), c)


def separator() -> QWidget:
    return Hairline()


class GlassCard(QFrame):
    """Glass on glass: a group of rows inside a pane. Never inside another card."""

    def __init__(self, parent: QWidget | None = None, strength: float = 0.7):
        super().__init__(parent)
        self.setObjectName("card")
        self.strength = strength

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        glass.paint_inner(p, r, theme.R_CARD, dark=SG.is_dark(), strength=self.strength)


def card(margins: int = 18, spacing: int = 12) -> tuple[QFrame, QVBoxLayout]:
    frame = GlassCard()
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(margins + 2, margins, margins + 2, margins)
    lay.setSpacing(spacing)
    return frame, lay


def scroll_area(inner: QWidget) -> QScrollArea:
    """A vertical scroll area on glass, with a thin capsule scroll bar."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    SG.glass_scrollbars(area)
    area.setWidget(inner)
    inner.setAutoFillBackground(False)  # setWidget turns it on
    area.viewport().setAutoFillBackground(False)
    return area


class ElidedLabel(QWidget):
    """One line of text that ends in an ellipsis when it does not fit (the
    full text is the tooltip)."""

    def __init__(self, text: str = "", weight: int = 400, size: float = 10.5, tone: str = "text",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._text, self._tone = text, tone
        self._font = theme.font(size, weight)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(int(QFontMetricsF(self._font).height()) + 2)
        self.setToolTip(text)

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:  # noqa: N802
        self._text = text
        self.setToolTip(text)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(int(QFontMetricsF(theme.for_text(self._font, self._text)).horizontalAdvance(self._text)) + 2,
                     self.height())

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        f = theme.for_text(self._font, self._text)
        painter.setFont(f)
        painter.setPen(tone_color(self._tone))
        fm = QFontMetricsF(f)
        shown = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, self.width())
        # Aligned to the interface's leading side; the words keep their own
        # direction (an English title in an Arabic window still reads left to right).
        side = Qt.AlignmentFlag.AlignRight if self.isRightToLeft() else Qt.AlignmentFlag.AlignLeft
        flags = int(Qt.AlignmentFlag.AlignVCenter | side | Qt.AlignmentFlag.AlignAbsolute | Qt.TextFlag.TextSingleLine)
        flags |= int(Qt.TextFlag.TextForceRightToLeft if SG.text_is_rtl(self._text) else Qt.TextFlag.TextForceLeftToRight)
        painter.drawText(QRectF(self.rect()), flags, shown)


class GlyphLabel(QWidget):
    """A small icon coloured by meaning."""

    def __init__(self, glyph: str, tone: str = "muted", size: int = 16, parent: QWidget | None = None):
        super().__init__(parent)
        self._glyph, self._tone, self._size = glyph, tone, size
        self.setFixedSize(size, size)

    def set(self, glyph: str, tone: str | None = None) -> None:
        self._glyph = glyph
        if tone is not None:
            self._tone = tone
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        paint_glyph(painter, directional_glyph(self._glyph, self.isRightToLeft()),
                    QRectF(0, 0, self._size, self._size), tone_color(self._tone), 1.5 if self._size < 30 else 1.2)


class Spinner(QWidget):
    """A quiet rotating arc while something is being done. With animation off
    it holds still (the words beside it say what is happening)."""

    def __init__(self, size: int = 16, tone: str = "accent", parent: QWidget | None = None):
        super().__init__(parent)
        self._size, self._tone, self._angle = size, tone, 0
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        if not motion.enabled():  # animation was switched off while it turned
            self._timer.stop()
            return
        self._angle = (self._angle + 24) % 360
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        if motion.enabled():
            self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        paint_spinner(painter, QRectF(0, 0, self._size, self._size), self._angle, tone_color(self._tone))


def paint_spinner(painter: QPainter, rect: QRectF, angle: int, color: QColor) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    w = max(1.6, rect.width() * 0.12)
    ring = rect.adjusted(w, w, -w, -w)
    track = QColor(color)
    track.setAlphaF(0.22)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(track, w))
    painter.drawEllipse(ring)
    pen = QPen(color, w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawArc(ring, int((90 - angle) * 16), int(-100 * 16))
    painter.restore()


# --------------------------------------------------------------------------- buttons

BUTTON_KINDS = ("primary", "secondary", "ghost", "danger", "stop", "link", "example")


class GlassButton(QPushButton):
    """A capsule of glass with words in it.

    kind: primary (orange, the one main action), secondary (glass on glass),
    ghost (quiet until hovered), danger (red words), stop (red glass, for Stop),
    link (words only), example (a wide row that fills the field).
    ``set_busy`` shows a spinner and holds clicks; ``set_error`` rings it red.
    """

    PAD_X = 18.0

    def __init__(self, text: str = "", kind: str = "secondary", tip: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.kind = kind if kind in BUTTON_KINDS else "secondary"
        if kind:
            self.setObjectName(kind)
        if tip:
            self.setToolTip(tip)
        self._own_tip = bool(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAutoDefault(False)
        self.setFlat(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fx = SG.Fx(self)
        self.busy = False
        self.error = False
        self._angle = 0
        self._spin = QTimer(self)
        self._spin.setInterval(50)
        self._spin.timeout.connect(self._tick)
        if self.kind == "example":
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def _tick(self) -> None:
        if not motion.enabled():  # animation was switched off while it turned
            self._spin.stop()
            self.update()
            return
        self._angle = (self._angle + 24) % 360
        self.update()

    def set_busy(self, on: bool) -> None:
        self.busy = bool(on)
        self.setEnabled(not on)
        if on and motion.enabled() and self.isVisible():
            self._spin.start()
        else:
            self._spin.stop()
        self.updateGeometry()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.busy and motion.enabled():
            self._spin.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._spin.stop()  # nothing to turn while nobody sees it
        super().hideEvent(event)
        self.update()

    def set_error(self, on: bool) -> None:
        self.error = bool(on)
        self.update()

    def _font(self):
        return theme.font(10.5, 600 if self.kind in ("primary", "stop") else 400, text=self.text())

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(self._font())
        w = fm.horizontalAdvance(self.text().replace("&", ""))
        pad = SG.FOCUS_PAD * 2
        if self.kind == "link":
            return QSize(int(w + 4 + pad), 30)
        extra = 22 if self.busy else 0
        return QSize(int(w + 2 * self.PAD_X + pad + extra + 1), SG.CONTROL_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        if self.kind == "example":
            return QSize(120, SG.CONTROL_H)
        return self.sizeHint()

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.updateGeometry()
        self._sync_elided_tip()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_elided_tip()

    def _sync_elided_tip(self) -> None:
        """A wide example row cut short shows its whole text as the tooltip."""
        if self.kind != "example" or getattr(self, "_own_tip", None) is None:
            return
        if self._own_tip:
            return
        text = self.text().replace("&", "")
        room = SG.body_rect(self.rect()).width() - 32
        self.setToolTip(text if QFontMetricsF(self._font()).horizontalAdvance(text) > room else "")

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        enabled = self.isEnabled() or self.busy
        body = SG.body_rect(self.rect())
        f = self._font()
        p.setFont(f)
        text = self.text().replace("&", "")
        if self.kind == "link":
            color = SG.text_color(enabled, "accent")
            if self.fx.hover > 0.5 and enabled:
                f.setUnderline(True)
                p.setFont(f)
            p.setPen(color)
            p.drawText(body, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
            SG.paint_focus_ring(p, body.adjusted(-2, 1, 2, -1), 8, self.fx.focus)
            return
        radius = body.height() / 2
        if self.kind == "example":
            radius = theme.R_CONTROL
        kind = {"primary": "primary", "stop": "danger", "ghost": "ghost"}.get(self.kind, "secondary")
        with SG.press_scale(p, body, self.fx.press):
            SG.paint_control(p, body, radius, self.fx, kind=kind, enabled=enabled,
                             rest=0.55 if self.kind == "example" else 0.75)
            if self.kind == "primary":
                color = SG.ink("on-accent")
                if not enabled:
                    color.setAlphaF(0.75)
            elif self.kind == "stop":
                color = QColor("#FFFFFF")
            elif self.kind == "danger":
                color = SG.text_color(enabled, "danger")
            elif self.kind == "ghost":
                color = SG.text_color(enabled, "text" if self.fx.hover > 0.4 else "muted")
            else:
                color = SG.text_color(enabled)
            p.setPen(color)
            inner = body.adjusted(self.PAD_X, 0, -self.PAD_X, 0)
            if self.busy:
                # The spinner sits before the words: on the left, or on the right while right to left.
                s = 14.0
                rtl = self.isRightToLeft()
                sx = inner.right() + 4 - s if rtl else inner.left() - 4
                paint_spinner(p, QRectF(sx, body.center().y() - s / 2, s, s), self._angle, color)
                if rtl:
                    inner.adjust(0, 0, -18, 0)
                else:
                    inner.adjust(18, 0, 0, 0)
            if self.kind == "example":
                inner = body.adjusted(16, 0, -16, 0)
                shown = QFontMetricsF(f).elidedText(text, Qt.TextElideMode.ElideRight, inner.width())
                p.drawText(inner, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), shown)
            else:
                p.drawText(inner, int(Qt.AlignmentFlag.AlignCenter), text)
        if self.error:
            SG.paint_focus_ring(p, body, radius, 1.0, SG.ink("danger"))
        else:
            SG.paint_focus_ring(p, body, radius, self.fx.focus)


def button(text: str, name: str = "", tip: str = "") -> GlassButton:
    """A glass button: '' (secondary), primary, ghost, danger, stop, example."""
    return GlassButton(text, name or "secondary", tip)


class LinkButton(GlassButton):
    """Words that behave like a link. With ``url`` it opens the browser."""

    def __init__(self, text: str, url: str = "", parent: QWidget | None = None):
        super().__init__(text, "link", parent=parent)
        self.setObjectName("link")
        self.url = url
        self.clicked.connect(self._open)

    def set_url(self, url: str) -> None:
        self.url = url
        self.setToolTip(url)

    def _open(self) -> None:
        if self.url:
            _open_url_hook(self.url)


def _open_url_hook(url: str) -> None:
    # One indirection so tests can replace ``widgets.open_url``.
    open_url(url)


class IconButton(QAbstractButton):
    """A round glass button with a line icon, a tooltip and a focus ring.

    ``kind``: "ghost" (default: quiet until hovered), "filled" (an orange drop),
    "glass" (always glass on glass) or "danger".
    """

    def __init__(self, glyph: str, tip: str = "", size: int = 34, kind: str = "ghost",
                 checkable: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._glyph, self._size, self._kind = glyph, size, kind
        self.setFixedSize(size, size)
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fx = SG.Fx(self)
        if tip:
            self.setToolTip(tip)
            self.setAccessibleName(tip)

    def set_glyph(self, glyph: str) -> None:
        self._glyph = glyph
        self.update()

    def glyph(self) -> str:
        return self._glyph

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._size, self._size)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = SG.body_rect(self.rect())
        side = min(body.width(), body.height())
        body = QRectF(body.center().x() - side / 2, body.center().y() - side / 2, side, side)
        r = side / 2
        enabled = self.isEnabled()
        with SG.press_scale(p, body, self.fx.press):
            if self._kind == "filled":
                SG.paint_control(p, body, r, self.fx, kind="primary", enabled=enabled)
                color = SG.ink("on-accent")
                if not enabled:
                    color.setAlphaF(0.7)
            else:
                kind = "secondary" if self._kind == "glass" else "ghost"
                SG.paint_control(p, body, r, self.fx, kind=kind, enabled=enabled, checked=self.isChecked())
                if not enabled:
                    color = SG.text_color(False, "muted")
                elif self.isChecked():
                    color = SG.ink("accent")
                elif self._kind == "danger":
                    color = SG.ink("danger")
                else:
                    color = SG.ink("text" if self.fx.hover > 0.4 else "muted")
            g = min(18.0, side * 0.56)
            paint_glyph(p, directional_glyph(self._glyph, self.isRightToLeft()),
                        QRectF(body.center().x() - g / 2, body.center().y() - g / 2, g, g), color, 1.6)
        SG.paint_focus_ring(p, body, r, self.fx.focus)


class MicButton(QAbstractButton):
    """Press and hold to talk (mouse, or Space / Enter when focused).

    Emits ``holdStarted`` / ``holdEnded``. ``set_listening`` and ``set_level``
    show what the microphone hears. With ``wide`` it is the panel's large glass
    capsule with one line of words; otherwise a round button.
    """

    holdStarted = Signal()
    holdEnded = Signal()

    def __init__(self, size: int = 40, parent: QWidget | None = None, *, wide: bool = False):
        super().__init__(parent)
        self._size = size
        self._wide = wide
        self._held = False
        self._listening = False
        self._level = 0.0
        self._shown = 0.0
        self.idle_text = tr("Hold to talk")  # tr: on the large microphone button: press and hold it to speak
        self.listening_text = tr("Listening. Let go when you are done.")  # tr: on the microphone button while it is held
        if wide:
            self.setFixedHeight(size)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fx = SG.Fx(self)
        self.setToolTip(tr("Hold to talk"))
        self.setAccessibleName(tr("Hold to talk"))
        self._decay = QTimer(self)
        self._decay.setInterval(40)
        self._decay.timeout.connect(self._fall)
        self._on = SG.Animator(self, lambda v: self.update(), 0.0)

    # state ------------------------------------------------------------
    def is_held(self) -> bool:
        return self._held

    def is_listening(self) -> bool:
        return self._listening or self._held

    def text_now(self) -> str:
        return self.listening_text if self.is_listening() else self.idle_text

    def set_listening(self, on: bool) -> None:
        if on == self._listening:
            return
        self._listening = on
        if not self.is_listening():
            self._level = self._shown = 0.0
            self._decay.stop()
        self._on.to(1.0 if self.is_listening() else 0.0, theme.DUR_STATE)
        self.update()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))
        self._shown = max(self._shown, self._level)
        if self.isVisible() and not self._decay.isActive():
            self._decay.start()
        self.update()

    def level(self) -> float:
        return self._shown

    def _fall(self) -> None:
        self._shown = max(self._level * 0.6, self._shown * 0.82)
        self._level *= 0.7
        if self._shown < 0.01:
            self._shown = 0.0
            self._decay.stop()
        self.update()

    # hold -------------------------------------------------------------
    def _start(self) -> None:
        if not self._held and self.isEnabled():
            self._held = True
            self._on.to(1.0, theme.DUR_STATE)
            self.update()
            self.holdStarted.emit()

    def _end(self) -> None:
        if self._held:
            self._held = False
            if not self._listening:
                self._on.to(0.0, theme.DUR_STATE)
            self.update()
            self.holdEnded.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._start()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._end()
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        event.accept()  # leaving the button while holding keeps the microphone open

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self._start()
            event.accept()
            return
        QWidget.keyPressEvent(self, event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self._end()
            event.accept()
            return
        QWidget.keyReleaseEvent(self, event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._end()
        super().focusOutEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._end()
        self._decay.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        on = self._on.value
        body = SG.body_rect(self.rect())
        if not self._wide:
            side = min(body.width(), body.height())
            body = QRectF(body.center().x() - side / 2, body.center().y() - side / 2, side, side)
        r = body.height() / 2
        with SG.press_scale(p, body, self.fx.press):
            SG.paint_control(p, body, r, self.fx, kind="secondary", enabled=self.isEnabled())
            if on > 0.01:
                p.save()
                p.setOpacity(on)
                top, bottom = SG.accent_fill()
                SG.paint_filled(p, body, r, top, bottom, lift=min(1.0, self._shown * 1.2))
                p.restore()
            disc_r = (body.height() - 12) / 2
            rtl = self.isRightToLeft()
            if not self._wide:
                c = body.center()
            elif rtl:  # the microphone disc leads: on the right while right to left
                c = QPointF(body.right() - 6 - disc_r, body.center().y())
            else:
                c = QPointF(body.left() + 6 + disc_r, body.center().y())
            if self._wide and on < 0.99:
                p.save()
                p.setOpacity(1.0 - on)
                glass.paint_inner(p, QRectF(c.x() - disc_r, c.y() - disc_r, 2 * disc_r, 2 * disc_r), disc_r,
                                  dark=SG.is_dark(), strength=1.2)
                p.restore()
            glyph_color = SG.ink("on-accent") if on > 0.5 else SG.ink("accent")
            if not self.isEnabled():
                glyph_color = SG.text_color(False, "muted")
            g = 20.0 if self._wide else 18.0
            paint_glyph(p, "mic", QRectF(c.x() - g / 2, c.y() - g / 2, g, g), glyph_color, 1.6)
            if self._wide:
                f = theme.font(12, 600)
                p.setFont(f)
                p.setPen(SG.ink("on-accent") if on > 0.5 else SG.text_color(self.isEnabled()))
                if rtl:
                    words = QRectF(body.left() + 18, body.top(), (c.x() - disc_r - 14) - (body.left() + 18), body.height())
                else:
                    words = QRectF(c.x() + disc_r + 14, body.top(), body.right() - (c.x() + disc_r + 14) - 18,
                                   body.height())
                text = self.text_now()
                flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                if QFontMetricsF(f).horizontalAdvance(text) > words.width():
                    # Longer languages: a smaller size, then two lines, and only then "…".
                    f = theme.font(10.5, 600)
                    p.setFont(f)
                    fm = QFontMetricsF(f)
                    if fm.horizontalAdvance(text) > words.width():
                        two = fm.boundingRect(words, flags | int(Qt.TextFlag.TextWordWrap), text)
                        if two.height() <= words.height() - 4 and two.height() <= fm.lineSpacing() * 2 + 1:
                            p.drawText(words, flags | int(Qt.TextFlag.TextWordWrap), text)
                            text = ""
                        else:
                            text = fm.elidedText(text, Qt.TextElideMode.ElideRight, words.width())
                if text:
                    p.drawText(words, flags, text)
        SG.paint_focus_ring(p, body, r, self.fx.focus)


class LevelBars(QWidget):
    """A short level meter: bars that follow the voice. Moves only while sound arrives."""

    def __init__(self, parent: QWidget | None = None, bars: int = 5, tone: str = "accent"):
        super().__init__(parent)
        self._levels = [0.0] * bars
        self.tone = tone
        self.setFixedSize(bars * 5 + 2, 18)

    def push(self, level: float) -> None:
        self._levels = self._levels[1:] + [max(0.0, min(1.0, float(level)))]
        self.update()

    def reset(self) -> None:
        self._levels = [0.0] * len(self._levels)
        self.update()

    def levels(self) -> list[float]:
        return list(self._levels)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tone_color(self.tone))
        w, gap = 3.0, 2.0
        rtl = self.isRightToLeft()  # the newest level enters on the trailing side
        for i, lv in enumerate(self._levels):
            h = 3 + (self.height() - 3) * min(1.0, lv * 1.3)
            bar = QRectF(1 + i * (w + gap), (self.height() - h) / 2, w, h)
            painter.drawRoundedRect(i18n.mirror_rect(bar, self.width(), rtl), w / 2, w / 2)


class Segmented(QWidget):
    """A segmented control: one choice out of a few. The thumb is a lens of
    glass that slides to the choice. Arrow keys move it."""

    changed = Signal(str)

    def __init__(self, options: Sequence[tuple[str, str]], value: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self._options = list(options)
        self._value = value if value is not None else (self._options[0][0] if self._options else "")
        self._hover = -1
        self._plain_tip: str | None = None
        self._pos = float(self._index())
        self.setAccessibleDescription(dict(self._options).get(self._value, self._value))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(SG.CONTROL_H)
        self.fx = SG.Fx(self, space=False)
        self._anim = SG.Animator(self, self._on_anim, self._pos)

    # value ------------------------------------------------------------
    def value(self) -> str:
        return self._value

    def values(self) -> list[str]:
        return [v for v, _ in self._options]

    def thumb_position(self) -> float:
        return self._pos

    def _index(self) -> int:
        for i, (v, _) in enumerate(self._options):
            if v == self._value:
                return i
        return -1

    def set_value(self, value: str, emit: bool = False) -> None:
        if value == self._value or value not in self.values():
            return
        self._value = value
        self.setAccessibleDescription(dict(self._options).get(value, value))
        target = float(self._index())
        if self.isVisible():
            self._anim.to(target, theme.DUR_STATE)
        else:
            self._anim.set(target)
        self.update()
        if emit:
            self.changed.emit(value)

    def _on_anim(self, v: float) -> None:
        self._pos = float(v)
        self.update()

    # geometry ---------------------------------------------------------
    def _font(self, bold: bool = False):
        return theme.font(10, 600 if bold else 400)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(self._font(True))
        widest = max((fm.horizontalAdvance(text) for _, text in self._options), default=40.0)
        return QSize(int((widest + 30) * max(1, len(self._options)) + 2 * SG.FOCUS_PAD + 8), SG.CONTROL_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(self._font(True))
        widest = max((fm.horizontalAdvance(text) for _, text in self._options), default=40.0)
        return QSize(int((widest + 14) * max(1, len(self._options)) + 2 * SG.FOCUS_PAD + 8), SG.CONTROL_H)

    def _track(self) -> QRectF:
        return SG.body_rect(self.rect())

    def _seg_rect(self, pos: float) -> QRectF:
        """The segment at (fractional) index ``pos``: the first is on the left,
        or on the right while right to left."""
        n = max(1, len(self._options))
        inner = self._track().adjusted(3, 3, -3, -3)
        w = inner.width() / n
        if self.isRightToLeft():
            return QRectF(inner.right() - (pos + 1) * w, inner.y(), w, inner.height())
        return QRectF(inner.x() + pos * w, inner.y(), w, inner.height())

    def _index_at(self, x: float) -> int:
        n = max(1, len(self._options))
        inner = self._track().adjusted(3, 3, -3, -3)
        w = inner.width() / n
        offset = (inner.right() - x) if self.isRightToLeft() else (x - inner.x())
        return max(0, min(n - 1, int(offset // max(1.0, w))))

    def _elided(self, i: int) -> bool:
        if not (0 <= i < len(self._options)):
            return False
        text = self._options[i][1]
        return QFontMetricsF(self._font(True)).horizontalAdvance(text) > self._seg_rect(float(i)).width() - 8

    # events -----------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._options:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.set_value(self._options[self._index_at(event.position().x())][0], emit=True)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        i = self._index_at(event.position().x())
        if i != self._hover:
            self._hover = i
            # A choice cut short by a narrow control shows its whole words as
            # the tooltip (the control's own tooltip otherwise).
            if self._plain_tip is None:
                self._plain_tip = self.toolTip()
            self.setToolTip(self._options[i][1] if self._elided(i) else self._plain_tip)
            self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        i = self._index()
        key = event.key()
        # Left and Right follow what the eye sees: Left moves towards the
        # first choice, or towards the last while right to left.
        back, forward = Qt.Key.Key_Left, Qt.Key.Key_Right
        if self.isRightToLeft():
            back, forward = forward, back
        if key in (back, Qt.Key.Key_Up):
            i = max(0, i - 1)
        elif key in (forward, Qt.Key.Key_Down):
            i = min(len(self._options) - 1, i + 1)
        elif key == Qt.Key.Key_Home:
            i = 0
        elif key == Qt.Key.Key_End:
            i = len(self._options) - 1
        else:
            super().keyPressEvent(event)
            return
        if self._options:
            self.set_value(self._options[i][0], emit=True)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        enabled = self.isEnabled()
        track = self._track()
        r = track.height() / 2
        glass.paint_inner(p, track, r, dark=SG.is_dark(), strength=(0.5 + 0.3 * self.fx.hover) if enabled else 0.3)
        if self._index() >= 0:
            pill = self._seg_rect(self._pos)
            with SG.press_scale(p, pill, self.fx.press):
                SG.paint_control(p, pill, pill.height() / 2, None, kind="secondary", enabled=enabled,
                                 rest=1.55 + 0.3 * self.fx.hover)
        for i, (value, text) in enumerate(self._options):
            selected = value == self._value
            f = theme.for_text(self._font(selected), text)
            p.setFont(f)
            if not enabled:
                color = SG.text_color(False, "muted")
            elif selected or i == self._hover:
                color = SG.ink("text")
            else:
                color = SG.ink("muted")
            p.setPen(color)
            seg = self._seg_rect(float(i))
            p.drawText(seg, int(Qt.AlignmentFlag.AlignCenter),
                       QFontMetricsF(f).elidedText(text, Qt.TextElideMode.ElideRight, seg.width() - 8))
        SG.paint_focus_ring(p, track, r, self.fx.focus)


class Toggle(QAbstractButton):
    """An on/off switch. The thumb is a bead of glass that slides and, while
    pressed, stretches. ``toggled(bool)`` as usual; Space flips it."""

    def __init__(self, checked: bool = False, name: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(54, 36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if name:
            self.setAccessibleName(name)
        self.fx = SG.Fx(self)
        self._pos = 1.0 if checked else 0.0
        self._anim = SG.Animator(self, self._on_anim, self._pos)
        self.toggled.connect(self._animate)

    def thumb_position(self) -> float:
        return self._pos

    def set_checked(self, on: bool) -> None:
        """Set without emitting ``toggled`` (for refreshing from settings)."""
        if on == self.isChecked():
            return
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        self._anim.set(1.0 if on else 0.0)
        self.update()

    def _animate(self, on: bool) -> None:
        if not self.isVisible():
            self._anim.set(1.0 if on else 0.0)
            return
        self._anim.to(1.0 if on else 0.0, theme.DUR_STATE)

    def _on_anim(self, v: float) -> None:
        self._pos = float(v)
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        track = QRectF(SG.FOCUS_PAD + 1, (self.height() - 28) / 2, self.width() - 2 * SG.FOCUS_PAD - 2, 28)
        r = track.height() / 2
        if not enabled:
            p.setOpacity(0.45)
        glass.paint_inner(p, track, r, dark=SG.is_dark(), strength=0.9 + 0.3 * self.fx.hover)
        if self._pos > 0.01:
            p.save()
            p.setOpacity(p.opacity() * self._pos)
            top, bottom = SG.accent_fill()
            SG.paint_filled(p, track, r, top, bottom, lift=0.4 * self.fx.hover)
            p.restore()
        d = track.height() - 6
        stretch = 6.0 * self.fx.press
        w = d + stretch
        x0 = track.left() + 3
        x1 = track.right() - 3 - w
        if self.isRightToLeft():  # "on" is the trailing side: the right, or the left while right to left
            x0, x1 = x1, x0
        x = x0 + (x1 - x0) * self._pos
        bead = QRectF(x, track.top() + 3, w, d)
        # the bead: a white lens of glass with its own little shadow
        shadow = QColor(0, 10, 40, 60)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawRoundedRect(bead.translated(0, 1.2), d / 2, d / 2)
        fill = QLinearGradient(bead.topLeft(), bead.bottomLeft())
        fill.setColorAt(0.0, QColor(255, 255, 255))
        fill.setColorAt(1.0, QColor(236, 240, 248))
        p.setBrush(fill)
        p.drawRoundedRect(bead, d / 2, d / 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 230), 1.0))
        p.drawRoundedRect(bead.adjusted(0.5, 0.5, -0.5, -0.5), d / 2 - 0.5, d / 2 - 0.5)
        p.setOpacity(1.0)
        SG.paint_focus_ring(p, track, r, self.fx.focus)


# --------------------------------------------------------------------------- text fields


class GlassLineEdit(QLineEdit):
    """A text field of glass with an orange caret and an orange ring while typing.

    ``bare=True`` draws no well (the parent control draws it). ``set_error``
    rings it red until the text changes.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None, *, bare: bool = False):
        super().__init__(text, parent)
        self.bare = bare
        self.error = False
        self.setFrame(False)
        self.setStyleSheet("QLineEdit { background: transparent; border: none; padding: 0px; }")
        self.setStyle(SG.no_caret_style())
        # Text margins on the leading and trailing sides; Qt's own margins are
        # absolute (left, right), so they are swapped while right to left.
        self._lead_margin, self._trail_margin = (0, 0) if bare else (14, 14)
        if not bare:
            self.setFixedHeight(SG.CONTROL_H)
            self._apply_margins()
        self.fx = SG.Fx(self, ring="always", space=False)
        self.textEdited.connect(lambda _t: self.set_error(False))
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, SG.ink("muted"))
        self.setPalette(pal)

    def set_error(self, on: bool) -> None:
        if on != self.error:
            self.error = on
            self.update()

    def set_text_margins(self, leading: int, trailing: int) -> None:
        """Room before and after the text (before = left, or right while right to left)."""
        self._lead_margin, self._trail_margin = leading, trailing
        self._apply_margins()

    def _apply_margins(self) -> None:
        lead, trail = self._lead_margin, self._trail_margin
        if self.isRightToLeft():
            lead, trail = trail, lead
        self.setTextMargins(lead, 0, trail, 0)

    def set_trailing(self, px: int) -> None:
        """Keep ``px`` free on the trailing side (the right, or the left while
        right to left) for a button that sits inside the field."""
        self.set_text_margins(self._lead_margin, 14 + px)

    def changeEvent(self, event) -> None:  # noqa: N802
        if SG.etype(event) == QEvent.Type.LayoutDirectionChange:
            self._apply_margins()
        if SG.etype(event) in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            pal = self.palette()
            if pal.color(QPalette.ColorRole.PlaceholderText) != SG.ink("muted"):
                pal.setColor(QPalette.ColorRole.PlaceholderText, SG.ink("muted"))
                self.setPalette(pal)
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.bare:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            body = SG.body_rect(self.rect())
            SG.paint_control(p, body, theme.R_CONTROL, self.fx, kind="field", enabled=self.isEnabled())
            if self.error:
                SG.paint_focus_ring(p, body, theme.R_CONTROL, 1.0, SG.ink("danger"))
            else:
                SG.paint_focus_ring(p, body, theme.R_CONTROL, self.fx.focus)
            p.end()
        super().paintEvent(event)
        if self.hasFocus() and not self.isReadOnly():
            p = QPainter(self)
            cr = QRectF(self.cursorRect())
            h = min(cr.height(), QFontMetricsF(self.font()).height() + 2)
            SG.paint_caret(p, cr.left() + 5, cr.center().y() - h / 2, h)


class SearchField(GlassLineEdit):
    """A glass field with a search mark before the text and a clear button
    after it that appears once something is typed (mirrored while right to left)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("", parent)
        self.setClearButtonEnabled(False)
        self.set_text_margins(38, 40)
        self.clear_button = IconButton("close", tr("Clear the search"), 32)
        self.clear_button.setParent(self)
        self.clear_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_button.setVisible(False)
        self.clear_button.clicked.connect(self.clear)
        self.textChanged.connect(lambda t: self.clear_button.setVisible(bool(t)))

    def _place_clear(self) -> None:
        x = self.width() - self.clear_button.width() - 6
        self.clear_button.move(int(i18n.mirror_x(x, self.width() - self.clear_button.width(), self.isRightToLeft())),
                               (self.height() - self.clear_button.height()) // 2)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_clear()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if SG.etype(event) == QEvent.Type.LayoutDirectionChange:
            self._place_clear()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.text():
            self.clear()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        g = 16.0
        mark = i18n.mirror_rect(QRectF(16, (self.height() - g) / 2, g, g), self.width(), self.isRightToLeft())
        paint_glyph(p, "search", mark, SG.ink("muted"), 1.6)


class Combo(QComboBox):
    """A choice from a list: a glass well with a chevron; the list opens as a
    glass menu. No accidental wheel changes."""

    def __init__(self, parent: QWidget | None = None, editable: bool = False):
        super().__init__(parent)
        self.setEditable(editable)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(12)
        self.setFixedHeight(SG.CONTROL_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restyle()
        self.fx = SG.Fx(self, ring="keyboard", space=False)
        self.currentTextChanged.connect(lambda _t: self._sync_tip())
        if editable:
            edit = GlassLineEdit(bare=True)
            self.setLineEdit(edit)
            self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            edit.installEventFilter(self)
        self.menu: SG.GlassMenu | None = None

    # The chevron sits on the trailing side (the right, or the left while right
    # to left); Qt's style sheet padding is absolute, so it is swapped too.
    _CHEVRON_ROOM = 34

    def _restyle(self) -> None:
        lead, trail = 15, self._CHEVRON_ROOM
        left, right = (trail, lead) if self.isRightToLeft() else (lead, trail)
        self.setStyleSheet(f"QComboBox {{ background: transparent; border: none; padding: 0px {right}px 0px {left}px; }}"
                           "QComboBox::drop-down { width: 34px; border: none; background: transparent; }"
                           "QComboBox::down-arrow { image: none; width: 0px; height: 0px; }")

    def changeEvent(self, event) -> None:  # noqa: N802
        if SG.etype(event) == QEvent.Type.LayoutDirectionChange:
            self._restyle()
        super().changeEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        t = SG.etype(event)
        if obj is self.lineEdit() and t in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.fx.force_focus_ring(t == QEvent.Type.FocusIn)
        return super().eventFilter(obj, event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()  # the page scrolls instead

    def _text_rect(self) -> QRectF:
        body = SG.body_rect(self.rect())
        if self.isRightToLeft():
            return body.adjusted(self._CHEVRON_ROOM, 0, -12, 0)
        return body.adjusted(12, 0, -self._CHEVRON_ROOM, 0)

    def sizeHint(self) -> QSize:  # noqa: N802
        """Wide enough for the longest choice (within reason), so longer
        languages are not cut short where there is room."""
        base = super().sizeHint()
        if self.isEditable() or self.count() == 0:
            return base
        fm = QFontMetricsF(theme.font(10.5))
        longest = max(fm.horizontalAdvance(self.itemText(i)) for i in range(self.count()))
        want = int(longest + 12 + self._CHEVRON_ROOM + 2 * SG.FOCUS_PAD + 4)
        return QSize(max(base.width(), min(want, 360)), base.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_tip()

    def _sync_tip(self) -> None:
        """The whole choice as the tooltip when it is cut short."""
        if self.isEditable():
            return
        mine = getattr(self, "_auto_tip", "")
        if self.toolTip() not in ("", mine):
            return  # a tooltip of the caller's own stays
        text = self.currentText()
        cut = QFontMetricsF(theme.font(10.5)).horizontalAdvance(text) > self._text_rect().width()
        self._auto_tip = text if cut else ""
        self.setToolTip(self._auto_tip)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        enabled = self.isEnabled()
        body = SG.body_rect(self.rect())
        kind = "field" if self.isEditable() else "secondary"
        with SG.press_scale(p, body, 0.0 if self.isEditable() else self.fx.press):
            SG.paint_control(p, body, theme.R_CONTROL, self.fx, kind=kind, enabled=enabled)
            if not self.isEditable():
                f = theme.font(10.5, text=self.currentText())
                p.setFont(f)
                p.setPen(SG.text_color(enabled))
                words = self._text_rect()
                p.drawText(words, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                           QFontMetricsF(f).elidedText(self.currentText(), Qt.TextElideMode.ElideRight, words.width()))
            chevron = i18n.mirror_rect(QRectF(body.right() - 27, body.center().y() - 7, 14, 14), self.width(),
                                       self.isRightToLeft())
            paint_glyph(p, "chevron-down", chevron, SG.text_color(enabled, "muted"), 1.6)
        SG.paint_focus_ring(p, body, theme.R_CONTROL, self.fx.focus)

    def showPopup(self) -> None:  # noqa: N802
        if self.count() == 0:
            return
        menu = SG.GlassMenu("", self)
        menu.min_pane_width = max(self.width() - 2 * int(SG.FOCUS_PAD), 160)
        menu.setProperty("voxlingGlass", True)
        # A field that can be typed in keeps its index while its words change: go by the words.
        now = self.findText(self.currentText()) if self.isEditable() else self.currentIndex()
        for i in range(self.count()):
            act = menu.addAction(self.itemText(i))
            act.setCheckable(True)
            act.setChecked(i == now)
            act.triggered.connect(lambda _=False, i=i: self._pick(i))
            if i == now:
                menu.current = act
        self.menu = menu
        menu.aboutToHide.connect(lambda: setattr(self, "menu", None))
        # A new menu per opening: let it go once closed (a chosen row has
        # already been handled by then; deletion waits for the event loop).
        menu.aboutToHide.connect(menu.deleteLater)
        pad = int(SG.FOCUS_PAD)
        pane_w = menu.sizeHint().width() - 2 * menu.M
        # The list lines up with the control's leading edge: its left, or its right while right to left.
        x = self.width() - pad - pane_w if self.isRightToLeft() else pad
        if menu.isRightToLeft():
            # popup_at mirrors by min_pane_width itself: undo that here, or a list
            # wider than the control is mirrored twice and hangs off to the left.
            x -= int(menu.min_pane_width) - pane_w
        top_left = self.mapToGlobal(QPoint(x, self.height() - pad + 4))
        menu.popup_at(top_left, QRect(self.mapToGlobal(QPoint(0, pad)), QSize(self.width(), self.height() - 2 * pad)))

    def hidePopup(self) -> None:  # noqa: N802
        if self.menu is not None:
            self.menu.hide()

    def _pick(self, i: int) -> None:
        if i != self.currentIndex():
            self.setCurrentIndex(i)
        elif self.isEditable():
            self.setEditText(self.itemText(i))  # other words were typed over it
        self.activated.emit(i)
        self.textActivated.emit(self.itemText(i))

    def set_items(self, items: Sequence[tuple[str, str]], current: str | None = None) -> None:
        """Fill with (data, label) pairs, keeping signals quiet."""
        self.blockSignals(True)
        self.clear()
        for data, text in items:
            self.addItem(text, data)
        if current is not None:
            i = self.findData(current)
            if i >= 0:
                self.setCurrentIndex(i)
        self.blockSignals(False)
        self.updateGeometry()
        self._sync_tip()
        self.update()

    def data(self) -> str:
        d = self.currentData()
        return "" if d is None else str(d)


class _Spin(QSpinBox):
    """The number in a stepper: a glass well around Qt's spin box."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setLineEdit(GlassLineEdit(bare=True))
        self.setFrame(False)
        self.setFixedHeight(SG.CONTROL_H)
        self.fx = SG.Fx(self, ring="never", space=False)
        self.lineEdit().installEventFilter(self)
        self._focus = SG.Animator(self, lambda v: self.update(), 0.0)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        t = SG.etype(event)
        if obj is self.lineEdit() and t in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._focus.to(1.0 if t == QEvent.Type.FocusIn else 0.0, theme.DUR_STATE)
        return super().eventFilter(obj, event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        body = SG.body_rect(self.rect())
        SG.paint_control(p, body, theme.R_CONTROL, self.fx, kind="field", enabled=self.isEnabled())
        SG.paint_focus_ring(p, body, theme.R_CONTROL, self._focus.value)


class Stepper(QWidget):
    """A number with clear minus and plus buttons on either side."""

    valueChanged = Signal(int)

    def __init__(self, low: int, high: int, value: int, step: int = 1, suffix: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.spin = _Spin()
        self.spin.setRange(low, high)
        self.spin.setSingleStep(step)
        self.spin.setValue(value)
        self.spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setKeyboardTracking(False)
        if suffix:
            self.spin.setSuffix(suffix)
        # Wide enough for the largest value with its unit ("16000 tokens").
        fm = self.spin.fontMetrics()
        widest = fm.horizontalAdvance(f"{high}{suffix}") if suffix else 0
        self.spin.setFixedWidth(max(104, widest + 36))
        self.minus = IconButton("minus", tr("Less"), 40, kind="glass")  # tr: lowers a number by one step
        self.plus = IconButton("plus", tr("More"), 40, kind="glass")  # tr: raises a number by one step
        self.minus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.plus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.minus.setAutoRepeat(True)
        self.plus.setAutoRepeat(True)
        self.minus.clicked.connect(self.spin.stepDown)
        self.plus.clicked.connect(self.spin.stepUp)
        lay.addWidget(self.minus)
        lay.addWidget(self.spin)
        lay.addWidget(self.plus)
        self.spin.valueChanged.connect(self.valueChanged)
        self.spin.valueChanged.connect(lambda _v: self._edges())
        self._edges()

    def _edges(self) -> None:
        self.minus.setEnabled(self.spin.value() > self.spin.minimum())
        self.plus.setEnabled(self.spin.value() < self.spin.maximum())

    def value(self) -> int:
        return self.spin.value()

    def set_value(self, value: int) -> None:
        self.spin.blockSignals(True)
        self.spin.setValue(value)
        self.spin.blockSignals(False)
        self._edges()


class Slider(QSlider):
    """A capsule track that fills with orange, and a bead of glass to drag."""

    def __init__(self, low: int, high: int, value: int, parent: QWidget | None = None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(low, high)
        self.setValue(value)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(160)
        self.setFixedHeight(SG.CONTROL_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QSlider::groove:horizontal { height: 6px; background: transparent; border: none; margin: 0px 3px; }"
            "QSlider::handle:horizontal { width: 24px; height: 24px; margin: -9px 0px; background: transparent; border: none; }"
        )
        self.fx = SG.Fx(self, space=False)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def handle_rect(self, position: int | None = None) -> QRectF:
        """Where Qt's style puts the handle (for the current value, or for ``position``)."""
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        if position is not None:
            opt.sliderPosition = position
            opt.sliderValue = position
        return QRectF(self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                                  QStyle.SubControl.SC_SliderHandle, self))

    def fills_from_right(self) -> bool:
        """True when the low end is on the right (a slider right to left, or
        inverted): the orange fill then runs from the right to the handle."""
        if self.maximum() == self.minimum():
            return self.isRightToLeft()
        return self.handle_rect(self.minimum()).center().x() > self.handle_rect(self.maximum()).center().x()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        if not enabled:
            p.setOpacity(0.45)
        h = self.handle_rect()
        cy = self.height() / 2
        track = QRectF(6, cy - 3.5, self.width() - 12, 7)
        glass.paint_inner(p, track, 3.5, dark=SG.is_dark(), strength=1.1)
        if self.fills_from_right():
            width = max(7.0, track.right() - h.center().x())
            fill = QRectF(track.right() - width, track.top(), width, track.height())
        else:
            fill = QRectF(track.left(), track.top(), max(7.0, h.center().x() - track.left()), track.height())
        top, bottom = SG.accent_fill()
        SG.paint_filled(p, fill, 3.5, top, bottom)
        d = 22.0 + 2.0 * self.fx.hover - 1.5 * self.fx.press
        bead = QRectF(h.center().x() - d / 2, cy - d / 2, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 10, 40, 55))
        p.drawEllipse(bead.translated(0, 1.4))
        g = QLinearGradient(bead.topLeft(), bead.bottomLeft())
        g.setColorAt(0.0, QColor(255, 255, 255))
        g.setColorAt(1.0, QColor(234, 238, 247))
        p.setBrush(g)
        p.drawEllipse(bead)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(20, 30, 60, 40) if not SG.is_dark() else QColor(255, 255, 255, 200), 1.0))
        p.drawEllipse(bead.adjusted(0.5, 0.5, -0.5, -0.5))
        p.setOpacity(1.0)
        SG.paint_focus_ring(p, bead, d / 2, self.fx.focus)


class InlineConfirm(QWidget):
    """A button that asks "are you sure?" in place, without a dialog.

    Click ``trigger``; the row turns into a question with ``confirm`` and
    ``cancel``. ``confirmed`` fires only after the second click.
    """

    confirmed = Signal()

    def __init__(self, text: str, question: str, confirm_text: str = "", cancel_text: str = "",
                 name: str = "danger", parent: QWidget | None = None):
        """All texts already in the interface language; ``confirm_text`` and
        ``cancel_text`` default to "Delete" and "Keep"."""
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.trigger = button(text, name)
        self.question = label(question, "muted")
        self.confirm = button(confirm_text or tr("Delete"), "stop")  # tr: button that confirms deleting something
        self.cancel = button(cancel_text or tr("Keep"), "secondary")  # tr: button that cancels a deletion: keep it as it is
        for w in (self.trigger, self.question, self.confirm, self.cancel):
            lay.addWidget(w)
        self.trigger.clicked.connect(self.ask)
        self.cancel.clicked.connect(self.reset)
        self.confirm.clicked.connect(self._yes)
        self.reset()

    def ask(self) -> None:
        self.trigger.hide()
        for w in (self.question, self.confirm, self.cancel):
            w.show()
        self.cancel.setFocus(Qt.FocusReason.OtherFocusReason)

    def reset(self) -> None:
        for w in (self.question, self.confirm, self.cancel):
            w.hide()
        self.trigger.show()

    def _yes(self) -> None:
        self.reset()
        self.confirmed.emit()


class InlineNotice(QFrame):
    """A message on glass with its next step. ``hint`` is what to do; an action
    appears when ``action_text`` is given."""

    actionClicked = Signal()
    dismissed = Signal()

    _GLYPHS = {"info": "info", "warn": "warn", "error": "error", "ok": "ok"}
    _TONES = {"info": "accent", "warn": "warn", "error": "danger", "ok": "ok"}
    _WASH = {"info": theme.BRAND, "warn": "#F5A524", "error": "#F26464", "ok": "#34C77B"}

    def __init__(self, level: str, message: str, hint: str = "", action_text: str = "", closable: bool = True,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("notice")
        self.level = level if level in self._GLYPHS else "info"
        self.message, self.hint = message, hint
        lay = QHBoxLayout(self)
        # More room on the glyph's side (layout margins do not follow the direction).
        lay.setContentsMargins(*((8, 12, 14, 12) if self.isRightToLeft() else (14, 12, 8, 12)))
        lay.setSpacing(12)
        self._icon = GlyphLabel(self._GLYPHS[self.level], self._TONES[self.level], 18)
        lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        self.message_label = label(message, "strong", wrap=True)
        col.addWidget(self.message_label)
        self.hint_label = label(hint, "muted", wrap=True)
        col.addWidget(self.hint_label)
        self.action = LinkButton(action_text)
        self.action.clicked.connect(self.actionClicked)
        col.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addLayout(col, 1)
        # Visibility only once they have a parent: a parentless widget that is
        # shown opens as a window of its own for a moment.
        self.hint_label.setVisible(bool(hint))
        self.action.setVisible(bool(action_text))
        self.close_button = IconButton("close", tr("Dismiss"), 30)  # tr: closes a notice
        self.close_button.clicked.connect(self.dismissed)
        lay.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        self.close_button.setVisible(closable)  # after it has a parent (see above)

    def set_text(self, message: str, hint: str = "") -> None:
        self.message, self.hint = message, hint
        self.message_label.setText(message)
        self.hint_label.setText(hint)
        self.hint_label.setVisible(bool(hint))

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        dark = SG.is_dark()
        glass.paint_inner(p, r, theme.R_CARD - 4, dark=dark, strength=0.8)
        glow_x = r.right() - 22 if self.isRightToLeft() else r.left() + 22  # behind the glyph
        wash = QRadialGradient(QPointF(glow_x, r.top() + 22), max(80.0, r.width() * 0.55))
        c = QColor(self._WASH[self.level])
        c.setAlphaF(0.20 if dark else 0.13)
        wash.setColorAt(0.0, c)
        c.setAlphaF(0.0)
        wash.setColorAt(1.0, c)
        p.save()
        p.setClipPath(glass.squircle(r, theme.R_CARD - 4))
        p.fillRect(r, wash)
        p.restore()


class StatusLine(QWidget):
    """An icon (or spinner) and one sentence: 'Microphone found', 'Checking'."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(9)
        self._stack = QStackedWidget()
        self._stack.setFixedSize(16, 16)
        self._icon = GlyphLabel("info", "muted", 16)
        self._spinner = Spinner(16)
        self._stack.addWidget(self._icon)
        self._stack.addWidget(self._spinner)
        self.text = label("", wrap=True)
        holder = QWidget()
        holder.setFixedSize(16, 22)
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(0, 3, 0, 3)  # sits on the first line of the sentence
        hl.addWidget(self._stack)
        lay.addWidget(holder, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.text, 1, Qt.AlignmentFlag.AlignTop)
        self.state = ""
        self.set("", "")

    def set(self, state: str, text: str) -> None:
        """state: ok | warn | error | info | busy | '' (hidden)."""
        self.state = state
        self.text.setText(text)
        self.setVisible(bool(state))
        if state == "busy":
            self._stack.setCurrentWidget(self._spinner)
            set_tone(self.text, "muted")
            return
        self._stack.setCurrentWidget(self._icon)
        glyph = {"ok": "ok", "warn": "warn", "error": "error"}.get(state, "info")
        tone = {"ok": "ok", "warn": "warn", "error": "danger"}.get(state, "muted")
        self._icon.set(glyph, tone)
        set_tone(self.text, "text" if state in ("ok", "warn", "error") else "muted")


# --------------------------------------------------------------------------- choices


class CheckBox(QAbstractButton):
    """A glass box with its sentence beside it (wraps when it must)."""

    def __init__(self, text: str, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(text)
        self.setAccessibleName(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._font = theme.font(10.5, 600)
        self.fx = SG.Fx(self)
        self._on = SG.Animator(self, lambda v: self.update(), 1.0 if checked else 0.0)
        self.toggled.connect(lambda on: self._on.to(1.0 if on else 0.0, theme.DUR_STATE))

    def _text_rect(self, width: int) -> QRectF:
        fm = QFontMetricsF(self._font)
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap)
        return fm.boundingRect(QRectF(0, 0, max(60, width - 40), 10000), flags, self.text())

    def sizeHint(self) -> QSize:  # noqa: N802
        r = self._text_rect(520)
        return QSize(int(r.width()) + 42, max(32, int(r.height()) + 10))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return max(32, int(self._text_rect(width).height()) + 10)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.setFixedHeight(self.heightForWidth(self.width()))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rtl = self.isRightToLeft()  # the box leads: on the right while right to left
        box = i18n.mirror_rect(QRectF(SG.FOCUS_PAD, 5, 22, 22), self.width(), rtl)
        on = self._on.value if motion.enabled() else (1.0 if self.isChecked() else 0.0)
        with SG.press_scale(p, box, self.fx.press):
            glass.paint_inner(p, box, 7, dark=SG.is_dark(), strength=1.0 + 0.4 * self.fx.hover)
            if on > 0.01:
                p.save()
                p.setOpacity(on)
                top, bottom = SG.accent_fill()
                SG.paint_filled(p, box, 7, top, bottom)
                paint_glyph(p, "check", box.adjusted(3, 3, -3, -3), SG.ink("on-accent"), 2.2)
                p.restore()
        SG.paint_focus_ring(p, box, 7, self.fx.focus)
        p.setFont(theme.for_text(self._font, self.text()))
        p.setPen(SG.text_color(self.isEnabled()))
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
        words = i18n.mirror_rect(QRectF(38, 0, self.width() - 40, self.height()), self.width(), rtl)
        p.drawText(words, flags, self.text())


class RadioCard(QAbstractButton):
    """One choice in a short list: a title, one line of explanation, a radio dot.
    Put several in a ``QButtonGroup`` to make them exclusive."""

    def __init__(self, value: str, title: str, description: str, badge: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.value, self.title, self.description, self.badge = value, title, description, badge
        self.setCheckable(True)
        self.setAccessibleName(f"{title}. {description}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(60)
        self.fx = SG.Fx(self)
        self._on = SG.Animator(self, lambda v: self.update(), 0.0)
        self.toggled.connect(lambda on: self._on.to(1.0 if on else 0.0, theme.DUR_STATE))

    def _desc_height(self, width: int) -> float:
        fm = QFontMetricsF(theme.font(10))
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap)
        return fm.boundingRect(QRectF(0, 0, max(80, width - 70), 10000), flags, self.description).height()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(360, self.heightForWidth(360))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return int(16 + QFontMetricsF(theme.font(11, 600)).height() + 2 + self._desc_height(width) + 16)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.setFixedHeight(self.heightForWidth(self.width()))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        on = self._on.value if motion.enabled() else (1.0 if self.isChecked() else 0.0)
        body = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        radius = theme.R_CARD - 2
        with SG.press_scale(p, body, self.fx.press * 0.5):
            glass.paint_inner(p, body, radius, dark=SG.is_dark(), strength=0.65 + 0.35 * self.fx.hover + 0.5 * on)
            if on > 0.01:
                c = QColor(theme.palette("dark" if SG.is_dark() else "light").accent)
                c.setAlphaF(0.85 * on)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(c, 1.6))
                p.drawPath(glass.squircle(body.adjusted(0.8, 0.8, -0.8, -0.8), radius - 0.8))
            # radio: a glass dot that fills with orange (on the leading side)
            rtl = self.isRightToLeft()
            tf = theme.font(11, 600, text=self.title)
            fm = QFontMetricsF(tf)
            c = QPointF(body.right() - 26 if rtl else body.left() + 26, body.top() + 15 + fm.height() / 2)
            glass.paint_inner(p, QRectF(c.x() - 10, c.y() - 10, 20, 20), 10, dark=SG.is_dark(), strength=1.3)
            if on > 0.01:
                top, bottom = SG.accent_fill()
                p.save()
                p.setOpacity(on)
                SG.paint_filled(p, QRectF(c.x() - 10, c.y() - 10, 20, 20), 10, top, bottom)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255))
                p.drawEllipse(c, 3.6, 3.6)
                p.restore()
            # The words: from 50 after the leading edge to 14 (18 for the description) before the trailing one.
            x = body.left() + 50.0
            text_w = body.right() - x - 14
            if rtl:
                x = body.left() + 14.0
            bf = theme.font(9, 600)
            bw = QFontMetricsF(bf).horizontalAdvance(self.badge) + 18 if self.badge else 0.0
            # The title gives way to the badge: cut short (whole in the accessible name) when both do not fit.
            title_room = max(0.0, text_w - (bw + 10 if self.badge else 0.0))
            title = fm.elidedText(self.title, Qt.TextElideMode.ElideRight, title_room)
            tw = fm.horizontalAdvance(title)
            p.setFont(tf)
            p.setPen(SG.text_color(self.isEnabled()))
            p.drawText(QRectF(x, body.top() + 15, text_w, fm.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), title)
            if self.badge:
                bx = (x + text_w - tw - 10 - bw) if rtl else (x + tw + 10)
                pill = QRectF(bx, body.top() + 15 + (fm.height() - 22) / 2, bw, 22)
                tint = QColor(theme.palette("dark" if SG.is_dark() else "light").accent)
                tint.setAlphaF(0.16 if not SG.is_dark() else 0.28)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(tint)
                p.drawPath(glass.squircle(pill, 11))
                p.setFont(bf)
                p.setPen(SG.ink("accent"))
                p.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), self.badge)
            p.setFont(theme.font(10, text=self.description))
            p.setPen(SG.ink("muted"))
            flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap)
            dx = body.left() + 18.0 if rtl else x
            p.drawText(QRectF(dx, body.top() + 15 + fm.height() + 2, text_w - 4, body.height()), flags,
                       self.description)
        SG.paint_focus_ring(p, body, radius, self.fx.focus)


class ChoiceList(QWidget):
    """One choice out of a few, as a short column of ``RadioCard``s: a name and
    one line of explanation each. The same interface as ``Segmented``
    (``value``, ``values``, ``set_value``, ``changed``); arrow keys move it."""

    changed = Signal(str)

    def __init__(self, options: Sequence[tuple[str, str, str]], value: str | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        from PySide6.QtWidgets import QButtonGroup

        self._options = list(options)
        self._value = value if value is not None else (self._options[0][0] if self._options else "")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.cards: dict[str, RadioCard] = {}
        for v, title, desc in self._options:
            c = RadioCard(v, title, desc)
            c.setMinimumHeight(52)
            c.installEventFilter(self)
            c.clicked.connect(lambda _=False, val=v: self.set_value(val, emit=True))
            self._group.addButton(c)
            self.cards[v] = c
            lay.addWidget(c)
        if self._value in self.cards:
            self.cards[self._value].setChecked(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocusProxy(self.cards.get(self._value))
        self.setAccessibleDescription(self._title(self._value))

    def _title(self, value: str) -> str:
        for v, t, _d in self._options:
            if v == value:
                return t
        return value

    def value(self) -> str:
        return self._value

    def values(self) -> list[str]:
        return [v for v, _t, _d in self._options]

    def set_value(self, value: str, emit: bool = False) -> None:
        if value not in self.cards:
            return
        if value == self._value:
            if not self.cards[value].isChecked():
                self.cards[value].setChecked(True)
            return
        self._value = value
        self.cards[value].setChecked(True)
        self.setFocusProxy(self.cards[value])
        self.setAccessibleDescription(self._title(value))
        if emit:
            self.changed.emit(value)

    def _step(self, key: int) -> bool:
        vals = self.values()
        if not vals:
            return False
        i = vals.index(self._value) if self._value in vals else 0
        # Left and Right mean back and forward in reading order: swapped while right to left.
        back, forward = Qt.Key.Key_Left, Qt.Key.Key_Right
        if self.isRightToLeft():
            back, forward = forward, back
        if key in (Qt.Key.Key_Up, back):
            i = max(0, i - 1)
        elif key in (Qt.Key.Key_Down, forward):
            i = min(len(vals) - 1, i + 1)
        elif key == Qt.Key.Key_Home:
            i = 0
        elif key == Qt.Key.Key_End:
            i = len(vals) - 1
        else:
            return False
        self.set_value(vals[i], emit=True)
        self.cards[vals[i]].setFocus(Qt.FocusReason.TabFocusReason)
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self._step(event.key()):
            super().keyPressEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if SG.etype(event) == QEvent.Type.KeyPress and obj in self.cards.values():
            if self._step(event.key()):
                return True
        return super().eventFilter(obj, event)


class Disclosure(QAbstractButton):
    """A quiet line that opens a section below it: a chevron, a title, and the
    current value in plain words ("How Voxling works  In the background")."""

    HEIGHT = 36

    def __init__(self, title: str, value_text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.title = title
        self.value_text = value_text
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)
        self.fx = SG.Fx(self)
        self.setAccessibleName(title)
        self.toggled.connect(lambda _on: self._sync())
        self._sync()

    def set_value_text(self, text: str) -> None:
        self.value_text = text
        self._sync()

    def _sync(self) -> None:
        if self.value_text:
            if self.isChecked():
                state = tr("{value}. Expanded", value=self.value_text)  # tr: read aloud by screen readers: {value} is the current choice, and the section below is showing
            else:
                state = tr("{value}. Collapsed", value=self.value_text)  # tr: read aloud by screen readers: {value} is the current choice, and the section below is hidden
        else:
            state = tr("Expanded") if self.isChecked() else tr("Collapsed")  # tr: read aloud by screen readers: the section below is showing / hidden
        self.setAccessibleDescription(state)
        self._sync_tip()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_tip()

    def _sync_tip(self) -> None:
        """The whole line as the tooltip when the words are cut short."""
        room = SG.body_rect(self.rect()).width() - 8 - 16 - 8 - 10
        need = QFontMetricsF(theme.font(10, 600)).horizontalAdvance(self.title)
        if self.value_text:
            need += 10 + QFontMetricsF(theme.font(10)).horizontalAdvance(self.value_text)
        if need <= room:
            self.setToolTip("")
        elif self.value_text:
            self.setToolTip(tr("{title}: {value}", title=self.title, value=self.value_text))  # tr: tooltip of a section: its name and its current choice
        else:
            self.setToolTip(self.title)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(theme.font(10, 600))
        want = 8 + 16 + 8 + fm.horizontalAdvance(self.title) + 10 + 60 + 2 * SG.FOCUS_PAD
        return QSize(max(300, int(want)), self.HEIGHT)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        body = SG.body_rect(self.rect())
        r = body.height() / 2
        with SG.press_scale(p, body, self.fx.press):
            SG.paint_control(p, body, r, self.fx, kind="ghost", enabled=self.isEnabled())
            # Laid out left to right, then mirrored as a whole while right to left
            # (the chevron leads, and a closed one points forward: to the left).
            rtl = self.isRightToLeft()
            width = self.width()
            g = 16.0
            x = body.left() + 8
            glyph = "chevron-down" if self.isChecked() else directional_glyph("chevron-right", rtl)
            paint_glyph(p, glyph, i18n.mirror_rect(QRectF(x, body.center().y() - g / 2, g, g), width, rtl),
                        SG.ink("muted"), 1.6)
            x += g + 8
            f = theme.font(10, 600, text=self.title)
            p.setFont(f)
            p.setPen(SG.ink("text"))
            fm = QFontMetricsF(f)
            title = fm.elidedText(self.title, Qt.TextElideMode.ElideRight, max(0.0, body.right() - 10 - x))
            tw = fm.horizontalAdvance(title)
            p.drawText(i18n.mirror_rect(QRectF(x, body.top(), tw + 2, body.height()), width, rtl),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), title)
            vx = x + tw + 10
            if self.value_text and body.right() - 10 - vx > 12:
                vf = theme.font(10, text=self.value_text)
                p.setFont(vf)
                p.setPen(SG.ink("muted"))
                shown = QFontMetricsF(vf).elidedText(self.value_text, Qt.TextElideMode.ElideRight,
                                                     max(0.0, body.right() - 10 - vx))
                p.drawText(i18n.mirror_rect(QRectF(vx, body.top(), body.right() - 10 - vx, body.height()), width, rtl),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), shown)
        SG.paint_focus_ring(p, body, r, self.fx.focus)


class Dots(QWidget):
    """Where you are in a short guide: an orange capsule slides along the dots."""

    def __init__(self, count: int, parent: QWidget | None = None):
        super().__init__(parent)
        self._count, self._current = count, 0
        self.setFixedSize(count * 14 + 22, 12)
        self._pos = SG.Animator(self, lambda v: self.update(), 0.0)

    def set_current(self, index: int) -> None:
        self._current = index
        if self.isVisible():
            self._pos.to(float(index), theme.DUR_STATE)
        else:
            self._pos.set(float(index))
        self.update()

    def current(self) -> int:
        return self._current

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        rtl, width = self.isRightToLeft(), self.width()  # progress runs right to left in Arabic
        for i in range(self._count):
            c = SG.ink("muted")
            c.setAlphaF(0.55 if i < self._current else 0.30)
            p.setBrush(c)
            p.drawEllipse(QPointF(i18n.mirror_x(4 + i * 14 + (8 if i > self._current else 0), width, rtl), 6), 3, 3)
        x = 4 + self._pos.value * 14 - 3
        top, bottom = SG.accent_fill()
        SG.paint_filled(p, i18n.mirror_rect(QRectF(x, 3, 20, 6), width, rtl), 3, top, bottom)


class ModelPicker(QWidget):
    """The model name: free text with the catalogue's suggestions, and a
    button that asks the provider for its current list."""

    changed = Signal(str)  # every edit
    committed = Signal(str)  # picked from the list, or typing finished
    refreshRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._committed = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.combo = Combo(editable=True)
        self.combo.setAccessibleName(tr("Model"))  # tr: the AI model a service uses (the field holds its name)
        self.combo.lineEdit().setPlaceholderText(tr("Model name"))  # tr: the AI model a service uses
        self.combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._stack = QStackedWidget()
        self._stack.setFixedSize(40, 40)
        self.refresh = IconButton("refresh", tr("Get the current list from the provider"), 40, kind="glass")  # tr: the provider is the AI service, such as Google
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(12, 12, 12, 12)
        self._spinner = Spinner(16)
        hl.addWidget(self._spinner)
        self._stack.addWidget(self.refresh)
        self._stack.addWidget(holder)
        lay.addWidget(self.combo, 1)
        lay.addWidget(self._stack)
        self.combo.currentTextChanged.connect(lambda t: self.changed.emit(t.strip()))
        self.combo.activated.connect(lambda _i: self._commit())
        self.combo.lineEdit().editingFinished.connect(self._commit)
        self.refresh.clicked.connect(self._ask)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(20000)
        self._timeout.timeout.connect(lambda: self.set_busy(False))

    def text(self) -> str:
        return self.combo.currentText().strip()

    def _commit(self) -> None:
        text = self.text()
        if text != self._committed:
            self._committed = text
            self.committed.emit(text)

    def models(self) -> list[str]:
        return [self.combo.itemText(i) for i in range(self.combo.count())]

    def set_models(self, models: Sequence[str], current: str | None = None) -> None:
        """Replace the suggestions; the typed text is kept unless ``current`` is given."""
        keep = self.text() if current is None else current
        self.combo.blockSignals(True)
        self.combo.clear()
        seen: list[str] = []
        for m in models:
            m = str(m).strip()
            if m and m not in seen:
                seen.append(m)
        self.combo.addItems(seen)
        self.combo.setCurrentText(keep)
        self.combo.blockSignals(False)
        if current is not None:
            self._committed = keep
        self.set_busy(False)

    def is_busy(self) -> bool:
        return self._stack.currentIndex() == 1

    def set_busy(self, on: bool) -> None:
        self._stack.setCurrentIndex(1 if on else 0)
        if on:
            self._timeout.start()
        else:
            self._timeout.stop()

    def _ask(self) -> None:
        self.set_busy(True)
        self.refreshRequested.emit()


# --------------------------------------------------------------------------- keys (secrets)

KEY_TEST_TIMEOUT_MS = 45000
KEY_REVEAL_MS = 30000  # a key shown with the eye hides itself again after this long


class KeyField(QWidget):
    """Entering, saving, replacing, removing and testing one provider's key.

    A saved key is never shown again: the field says "Saved" and offers Replace
    and Remove. While typing, the text is hidden unless the eye is pressed.
    The key goes to ``ctx.secrets`` under ``info.key_name`` and nowhere else.
    """

    changed = Signal()  # a key was saved or removed
    testRequested = Signal(str)  # the typed key, or "" to test the saved one
    edited = Signal()  # the typed text changed

    def __init__(self, ctx: Any, parent: QWidget | None = None, *, save_button: bool = True,
                 saved_note: str = ""):
        """``saved_note``: the line beside "Saved" (already in the interface
        language; "Kept in Windows Credential Manager." when empty)."""
        super().__init__(parent)
        self.ctx = ctx
        self.info: ProviderInfo | None = None
        self._replacing = False
        self._testing = False
        self._saved_at = 0.0  # when a key was saved here (monotonic): it may still be a new one
        self._waiting_since = 0.0  # a new Google key that is not switched on yet: since the first refusal
        self.show_get_key = True  # setup turns it off where it has its own, bigger way to the key page
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self._saves_here = save_button
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        root.addWidget(self.stack)

        # page 0: type a key
        edit_page = QWidget()
        erow = QHBoxLayout(edit_page)
        erow.setContentsMargins(0, 0, 0, 0)
        erow.setSpacing(4)
        self.edit = GlassLineEdit()
        self.edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit.setPlaceholderText(tr("Paste your key here"))  # tr: the key is a secret code from the AI service (an API key)
        self.edit.setAccessibleName(tr("Key"))  # tr: the secret code from the AI service (an API key), not a keyboard key
        self.edit.setClearButtonEnabled(False)
        self.edit.setInputMethodHints(Qt.InputMethodHint.ImhHiddenText | Qt.InputMethodHint.ImhNoPredictiveText
                                      | Qt.InputMethodHint.ImhSensitiveData)
        self.edit.set_trailing(36)
        self.eye = IconButton("eye", tr("Show the key"), 34, checkable=True)
        self.eye.setParent(self.edit)
        self.save = button(tr("Save"), "primary")
        self.cancel = button(tr("Cancel"), "ghost")
        erow.addWidget(self.edit, 1)
        erow.addWidget(self.save)
        erow.addWidget(self.cancel)
        self.save.setVisible(save_button)  # after it has a parent (see InlineNotice)
        self.stack.addWidget(edit_page)
        self.edit.installEventFilter(self)

        # page 1: a key is saved
        saved_page = QWidget()
        srow = QHBoxLayout(saved_page)
        srow.setContentsMargins(*((0, 0, 4, 0) if self.isRightToLeft() else (4, 0, 0, 0)))
        srow.setSpacing(8)
        srow.addWidget(GlyphLabel("ok", "ok", 18))
        self.saved_label = label(tr("Saved"), "strong")  # tr: a key has been saved
        srow.addWidget(self.saved_label)
        # One line, cut short with the whole sentence as its tooltip when the row is narrow.
        self.saved_where = ElidedLabel(saved_note or tr("Kept in Windows Credential Manager."), tone="muted")
        srow.addWidget(self.saved_where, 1)
        self.replace = button(tr("Replace"))  # tr: replace the saved key with a new one
        self.remove = InlineConfirm(tr("Remove"), tr("Remove this key?"), tr("Remove"), tr("Keep"), name="ghost")
        srow.addWidget(self.replace)
        srow.addWidget(self.remove)
        self.stack.addWidget(saved_page)

        # page 2: no key needed
        none_page = QWidget()
        nrow = QHBoxLayout(none_page)
        nrow.setContentsMargins(*((0, 0, 4, 0) if self.isRightToLeft() else (4, 0, 0, 0)))
        nrow.setSpacing(8)
        nrow.addWidget(GlyphLabel("shield", "ok", 18))
        self.none_label = label(tr("No key needed. This runs on your PC and nothing leaves it."), wrap=True)
        nrow.addWidget(self.none_label, 1)
        self.stack.addWidget(none_page)

        # test row
        trow = QHBoxLayout()
        trow.setContentsMargins(0, 0, 0, 0)
        trow.setSpacing(12)
        self.test = button(tr("Test"))  # tr: button that checks a key works
        self.test.setToolTip(tr("Check that this key works"))
        self.result = StatusLine()
        keep = self.result.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.result.setSizePolicy(keep)
        self.get_key = LinkButton(tr("Get a key"))  # tr: link to the service's page where you make a key
        trow.addWidget(self.test, 0, Qt.AlignmentFlag.AlignTop)
        result_col = QVBoxLayout()
        result_col.setContentsMargins(0, 9, 0, 0)
        result_col.addWidget(self.result)
        result_col.addStretch(1)
        trow.addLayout(result_col, 1)
        link_col = QVBoxLayout()
        link_col.setContentsMargins(0, 5, 0, 0)
        link_col.addWidget(self.get_key)
        link_col.addStretch(1)
        trow.addLayout(link_col)
        root.addLayout(trow)

        self.edit.textChanged.connect(self._on_text)
        self.edit.returnPressed.connect(self._on_return)
        self.eye.toggled.connect(self._on_eye)
        self.save.clicked.connect(self._on_save)
        self.cancel.clicked.connect(self._cancel_replace)
        self.replace.clicked.connect(self._start_replace)
        self.remove.confirmed.connect(self.remove_saved)
        self.test.clicked.connect(self._on_test)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(KEY_TEST_TIMEOUT_MS)
        self._timeout.timeout.connect(self._timed_out)
        self._again = QTimer(self)  # the next quiet try of a new key
        self._again.setSingleShot(True)
        self._again.timeout.connect(self._try_again)
        # A key left showing is one glance (or one screen share) from leaking.
        self._rehide = QTimer(self)
        self._rehide.setSingleShot(True)
        self._rehide.setInterval(KEY_REVEAL_MS)
        self._rehide.timeout.connect(lambda: self.eye.setChecked(False))
        self._refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        # Leaving the page or closing the window hides the key again.
        self.eye.setChecked(False)
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.edit and SG.etype(event) in (QEvent.Type.Resize, QEvent.Type.LayoutDirectionChange):
            # The eye sits at the end of the field: the right, or the left while right to left.
            x = 3 if self.edit.isRightToLeft() else self.edit.width() - self.eye.width() - 3
            self.eye.move(x, (self.edit.height() - self.eye.height()) // 2)
        return super().eventFilter(obj, event)

    # state ------------------------------------------------------------
    def set_provider(self, info: ProviderInfo | None) -> None:
        self.info = info
        self._replacing = False
        self._clear_typed()
        self.result.set("", "")
        self._testing = False
        self._timeout.stop()
        self._stop_waiting()
        self.test.set_busy(False)
        self.test.setText(tr("Test"))
        url = info.key_url if info else ""
        self.get_key.set_url(url)
        # Nothing to test in the demo. Saving a Voxling key checks it first, so beside Save there is no Test.
        self.test.setVisible(not (info is not None and is_demo(info.id)) and not (self._is_voxling() and self._saves_here))
        if info is not None and not info.key_name:
            if is_demo(info.id):
                self.none_label.setText(tr("No key needed. The demo is scripted and nothing leaves this PC."))
            else:
                self.runs_here(True)
        self._refresh()

    def runs_here(self, here: bool) -> None:
        """Beside a program that needs no key: whether the chosen model runs on this PC or somewhere else."""
        if self.info is not None and not self.info.key_name and not is_demo(self.info.id):
            self.none_label.setText(tr("No key needed. This runs on your PC and nothing leaves it.") if here
                                    else tr("No key needed."))

    def _is_voxling(self) -> bool:
        return self.info is not None and self.info.id == VOXLING_KEY.id

    def needs_key(self) -> bool:
        return bool(self.info and self.info.key_name)

    def has_saved(self) -> bool:
        if not self.needs_key():
            return False
        try:
            return bool(self.ctx.secrets.get(self.info.key_name))  # type: ignore[union-attr]
        except Exception:
            return False

    def typed_key(self) -> str:
        return self.edit.text().strip()

    def ready(self) -> bool:
        """True when the provider can be used: no key needed, one saved, or one typed."""
        return (not key_required(self.info)) or self.has_saved() or bool(self.typed_key())

    def _clear_typed(self) -> None:
        self.edit.blockSignals(True)
        self.edit.setText("")  # also drops the undo history
        self.edit.blockSignals(False)
        self.eye.setChecked(False)

    def _refresh(self) -> None:
        if not self.needs_key():
            self.stack.setCurrentIndex(2)
        elif self.has_saved() and not self._replacing:
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(0)
            self.cancel.setVisible(self._replacing)
            self.save.setEnabled(bool(self.typed_key()))
            if self._replacing:
                self.edit.setPlaceholderText(tr("Paste the new key here"))
            elif key_required(self.info):
                self.edit.setPlaceholderText(tr("Paste your key here"))
            else:
                self.edit.setPlaceholderText(tr("Paste a key if your server needs one"))
        self.get_key.setVisible(bool(self.info and self.info.key_url) and self.needs_key() and self.show_get_key
                                and not (self._is_voxling() and self.has_saved()))

    # actions ----------------------------------------------------------
    def _on_text(self, _text: str) -> None:
        self.save.setEnabled(bool(self.typed_key()))
        if self.waiting_for_key():  # another key is being typed: the wait was for the old one
            self._stop_waiting()
            self.set_testing(False)
            self.result.set("", "")
        if self.result.state in ("ok", "error", "warn"):
            self.result.set("", "")
            self.edit.set_error(False)
        self.edited.emit()

    def _on_eye(self, on: bool) -> None:
        if on:
            self._rehide.start()
        else:
            self._rehide.stop()
        self.edit.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        self.eye.set_glyph("eye-off" if on else "eye")
        words = tr("Hide the key") if on else tr("Show the key")
        self.eye.setToolTip(words)
        self.eye.setAccessibleName(words)

    def _on_return(self) -> None:
        if not self.save.isHidden():
            self._on_save()
        else:
            self._on_test()

    def _on_save(self) -> None:
        """Save the typed key. A Voxling key is checked first: the window saves it when Voxling's service knows it."""
        if self._is_voxling() and self.typed_key():
            self._on_test()
        else:
            self.save_typed()

    def _start_replace(self) -> None:
        self._replacing = True
        self.result.set("", "")
        self._refresh()
        self.edit.setFocus()

    def _cancel_replace(self) -> None:
        self._replacing = False
        self._clear_typed()
        self._refresh()

    def _misplaced(self) -> bool:
        """A Voxling key was typed where another service's key goes: it is neither saved there nor sent there."""
        if self._is_voxling() or not service.is_voxling_key(self.typed_key()):
            return False
        self.result.set("warn", tr(service.MISPLACED))
        self.edit.setFocus()
        return True

    def save_typed(self) -> bool:
        """Store the typed key in the secret store. Returns True when a key is saved."""
        value = self.typed_key()
        if not value or not self.needs_key():
            return self.has_saved()
        if self._misplaced():
            return False
        try:
            self.ctx.secrets.set(self.info.key_name, value)  # type: ignore[union-attr]
        except Exception as exc:  # never show the exception text: it could echo the key
            log.warning("could not save a key (%s)", type(exc).__name__)
            self.result.set("error", tr("Windows did not let Voxling save the key. Try again."))
            return False
        remember_secret_safe(value)
        value = ""
        self._saved_at = time.monotonic()
        self._replacing = False
        self._clear_typed()
        self._refresh()
        self.changed.emit()
        return True

    def remove_saved(self) -> None:
        if not self.needs_key():
            return
        try:
            self.ctx.secrets.delete(self.info.key_name)  # type: ignore[union-attr]
        except Exception as exc:
            log.warning("could not remove a key (%s)", type(exc).__name__)
        self._replacing = False
        self.result.set("", "")
        self._refresh()
        self.changed.emit()

    def _on_test(self) -> None:
        if self.needs_key() and not self.ready():
            self.result.set("warn", tr("Paste a key first."))
            self.edit.setFocus()
            return
        typed = self.typed_key() if self.stack.currentIndex() == 0 else ""
        if typed and self._misplaced():
            return
        self.set_testing(True)
        self.testRequested.emit(typed)

    def set_testing(self, on: bool) -> None:
        self._testing = on
        if not on:
            self._stop_waiting()
        self.test.set_busy(on)
        self.test.setText(tr("Checking") if on else tr("Test"))  # tr: shown on the Test button while a key is being checked
        if self._is_voxling():
            self.save.setEnabled(not on and bool(self.typed_key()))
        if on:
            busy = self._is_voxling() and self._saves_here
            self.result.set("busy" if busy else "", tr("Checking your key") if busy else "")  # tr: shown while Voxling checks a pasted key
            self._timeout.start()
        else:
            self._timeout.stop()

    def _timed_out(self) -> None:
        if self._testing:
            self.set_result(False, tr("No answer yet. Check your internet connection and try again."))

    def is_testing(self) -> bool:
        return self._testing

    # a new Google key, not switched on yet --------------------------------
    def waiting_for_key(self) -> bool:
        return self._waiting_since > 0.0

    def _new_key(self) -> str:
        """The key a test uses, when it may be new: typed here, or saved here in the last two minutes."""
        typed = self.typed_key() if self.stack.currentIndex() == 0 else ""
        if typed or not self._saved_at or time.monotonic() - self._saved_at > 120:
            return typed
        try:
            return (self.ctx.secrets.get(self.info.key_name) or "") if self.info is not None else ""
        except Exception:
            return ""

    def wait_for_new_key(self, message: str) -> bool:
        """A test was refused with ``message`` (English, from ``keyCheckResult``). When the key may be a new
        one that Google is still switching on, say so, try again in a few seconds and return True: the
        test is not over. False: the refusal stands (also once about a minute has passed)."""
        from . import first_run as FR

        if not self._testing or self.info is None or \
                not FR.may_be_switching_on(self.info.id, self._new_key(), message):
            return False
        now = time.monotonic()
        if not self._waiting_since:
            self._waiting_since = now
        if now - self._waiting_since >= FR.SWITCH_ON_S:
            return False
        self._timeout.stop()  # nothing is being asked between two tries
        self.result.set("busy", tr(FR.SWITCH_ON_LINE))
        self._again.start(FR.SWITCH_ON_EVERY_MS)
        return True

    def _try_again(self) -> None:
        if self._testing and self._waiting_since:
            self._timeout.start()
            self.testRequested.emit(self.typed_key() if self.stack.currentIndex() == 0 else "")

    def _stop_waiting(self) -> None:
        self._waiting_since = 0.0
        self._again.stop()

    def set_result(self, ok: bool, message: str) -> None:
        """Show the outcome of a test. ``message`` is the sentence from
        ``keyCheckResult``, already in the interface language (callers pass it
        through ``tr``); an empty one gets a sentence of our own."""
        self._timeout.stop()
        self._stop_waiting()
        self._testing = False
        self.test.set_busy(False)
        self.test.setText(tr("Test"))
        self.save.setEnabled(bool(self.typed_key()))
        fallback = tr("It works.") if ok else tr("That did not work. Check the key and try again.")
        self.result.set("ok" if ok else "error", message.strip() or fallback)
        self.edit.set_error(not ok and self.stack.currentIndex() == 0 and bool(self.typed_key()))


# --------------------------------------------------------------------------- shortcuts


def paint_keycaps(painter: QPainter, origin: QPointF, keys: Sequence[str], *, height: float = 26.0,
                  muted: bool = False) -> float:
    """Draw keys as small caps of glass joined by '+'. Returns the width used."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    f = theme.font(9.5, 600)
    painter.setFont(f)
    fm = QFontMetricsF(f)
    x = origin.x()
    for i, key in enumerate(keys):
        if i:
            painter.setPen(SG.ink("muted"))
            painter.drawText(QRectF(x, origin.y(), 14, height), int(Qt.AlignmentFlag.AlignCenter), "+")
            x += 14
        w = max(height, fm.horizontalAdvance(key) + 18)
        cap = QRectF(x + 0.5, origin.y() + 0.5, w - 1, height - 1)
        glass.paint_inner(painter, cap, 8, dark=SG.is_dark(), strength=1.35)
        painter.setPen(SG.ink("muted" if muted else "text"))
        painter.drawText(cap.translated(0, -0.5), int(Qt.AlignmentFlag.AlignCenter), key)
        x += w
    painter.restore()
    return x - origin.x()


def keycaps_width(keys: Sequence[str], height: float = 26.0) -> float:
    fm = QFontMetricsF(theme.font(9.5, 600))
    total = 0.0
    for i, key in enumerate(keys):
        total += (14 if i else 0) + max(height, fm.horizontalAdvance(key) + 18)
    return total


class KeyCaps(QWidget):
    """A fixed shortcut shown as key caps (not editable)."""

    def __init__(self, keys: Sequence[str], parent: QWidget | None = None):
        super().__init__(parent)
        self._keys = list(keys)
        self.setFixedSize(int(keycaps_width(self._keys)) + 2, 28)

    def set_keys(self, keys: Sequence[str]) -> None:
        self._keys = list(keys)
        self.setFixedSize(int(keycaps_width(self._keys)) + 2, 28)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        paint_keycaps(painter, QPointF(0, 1), self._keys)


_QT_MODIFIER_KEYS = {
    Qt.Key.Key_Control: "ctrl",
    Qt.Key.Key_Shift: "shift",
    Qt.Key.Key_Alt: "alt",
    Qt.Key.Key_AltGr: "alt",
    Qt.Key.Key_Meta: "win",
    Qt.Key.Key_Super_L: "win",
    Qt.Key.Key_Super_R: "win",
}
_QT_NAMED_KEYS = {
    Qt.Key.Key_Space: "space", Qt.Key.Key_Return: "enter", Qt.Key.Key_Enter: "enter", Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Backtab: "tab", Qt.Key.Key_Backspace: "backspace", Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Insert: "insert", Qt.Key.Key_Home: "home", Qt.Key.Key_End: "end", Qt.Key.Key_PageUp: "pageup",
    Qt.Key.Key_PageDown: "pagedown", Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right", Qt.Key.Key_Escape: "escape", Qt.Key.Key_Print: "printscreen",
    Qt.Key.Key_Comma: ",", Qt.Key.Key_Period: ".", Qt.Key.Key_Slash: "/", Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_Apostrophe: "'", Qt.Key.Key_BracketLeft: "[", Qt.Key.Key_BracketRight: "]",
    Qt.Key.Key_Backslash: "\\", Qt.Key.Key_Minus: "-", Qt.Key.Key_Equal: "=", Qt.Key.Key_QuoteLeft: "`",
}

# Chords Windows keeps for itself, each with the whole warning sentence (shown
# by ``shortcut_warning``; English here, translated where it is shown).
RESERVED_COMBOS: dict[str, str] = {
    "win+l": N_("Windows already uses {keys}: it locks the PC."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+alt+delete": N_("Windows already uses {keys}: it opens the security screen."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "alt+tab": N_("Windows already uses {keys}: it switches windows."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "alt+f4": N_("Windows already uses {keys}: it closes the window."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+d": N_("Windows already uses {keys}: it shows the desktop."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+e": N_("Windows already uses {keys}: it opens File Explorer."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+r": N_("Windows already uses {keys}: it opens Run."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+tab": N_("Windows already uses {keys}: it opens Task View."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+shift+escape": N_("Windows already uses {keys}: it opens Task Manager."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+escape": N_("Windows already uses {keys}: it opens Start."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+space": N_("Windows already uses {keys}: it switches keyboard language."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "alt+shift": N_("Windows already uses {keys}: it switches keyboard language."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+shift": N_("Windows already uses {keys}: it switches keyboard layout."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+v": N_("Windows already uses {keys}: it opens clipboard history."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+shift+s": N_("Windows already uses {keys}: it takes a screenshot."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+c": N_("Windows already uses {keys}: it copies."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+v": N_("Windows already uses {keys}: it pastes."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+x": N_("Windows already uses {keys}: it cuts."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+z": N_("Windows already uses {keys}: it undoes."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+a": N_("Windows already uses {keys}: it selects everything."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "ctrl+s": N_("Windows already uses {keys}: it saves."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "alt+space": N_("Windows already uses {keys}: it opens the window menu."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+a": N_("Windows already uses {keys}: it opens quick settings."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+i": N_("Windows already uses {keys}: it opens Settings."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+s": N_("Windows already uses {keys}: it opens Search."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+x": N_("Windows already uses {keys}: it opens the power menu."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "win+m": N_("Windows already uses {keys}: it minimises windows."),  # tr: {keys} is a keyboard shortcut, such as Win+L
    "printscreen": N_("Windows already uses {keys}: it takes a screenshot."),  # tr: {keys} is a keyboard shortcut, such as Win+L
}


def key_name_from_event(event: QKeyEvent) -> str | None:
    """The canonical name of the key in a Qt key event, or None if unknown."""
    key = event.key()
    try:
        qkey = Qt.Key(key)
    except ValueError:
        return None
    if qkey in _QT_MODIFIER_KEYS:
        return _QT_MODIFIER_KEYS[qkey]
    vk = event.nativeVirtualKey()
    if 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value:
        return chr(key).lower()
    if Qt.Key.Key_0.value <= key <= Qt.Key.Key_9.value:
        return chr(key)
    if Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F24.value:
        return f"f{key - Qt.Key.Key_F1.value + 1}"
    return _QT_NAMED_KEYS.get(qkey)


def shortcut_problem(combo: str) -> str:
    """Why a combo makes a poor global shortcut ('' = fine), in the interface language."""
    keys = [k for k in combo.split("+") if k]
    mods = [k for k in keys if k in MODIFIERS]
    rest = [k for k in keys if k not in MODIFIERS]
    names = {m: key_label(m) for m in ("ctrl", "alt", "shift", "win", "escape")}
    if not keys:
        return tr("Press the keys you want to use.")
    if "escape" in rest:
        return tr("{esc} is kept for stopping Voxling.", esc=names["escape"])  # tr: {esc} is the Esc key
    if len(rest) > 1:
        return tr("Use one key with {ctrl}, {alt}, {shift} or {win}.", ctrl=names["ctrl"], alt=names["alt"],  # tr: {ctrl}, {alt}, {shift} and {win} are the names of those keyboard keys
                  shift=names["shift"], win=names["win"])
    if not rest:
        if len(mods) < 2:
            return tr("One key alone would get in the way. Hold two, such as {ctrl} and {win}.",  # tr: {ctrl} and {win} are the names of those keyboard keys
                      ctrl=names["ctrl"], win=names["win"])
        return ""
    key = rest[0]
    is_function = key.startswith("f") and key[1:].isdigit()
    if not mods and not is_function:
        return tr("Add {ctrl}, {alt} or {win} so normal typing does not trigger it.",  # tr: {ctrl}, {alt} and {win} are the names of those keyboard keys
                  ctrl=names["ctrl"], alt=names["alt"], win=names["win"])
    if mods == ["shift"] and not is_function:
        return tr("{shift} with a key is normal typing. Add {ctrl}, {alt} or {win}.",  # tr: {shift}, {ctrl}, {alt} and {win} are the names of those keyboard keys
                  shift=names["shift"], ctrl=names["ctrl"], alt=names["alt"], win=names["win"])
    return ""


def shortcut_warning(combo: str) -> str:
    """A soft warning for chords Windows already uses ('' = none), in the interface language."""
    sentence = RESERVED_COMBOS.get(combo)
    return tr(sentence, keys=display_combo(combo)) if sentence else ""


class ShortcutField(QWidget):
    """Shows a shortcut as key caps; click it (or press Enter) and press the
    new keys. Captures modifier-only chords such as Ctrl+Win as well as chords
    with a key. ``value()`` is canonical lower case, e.g. ``ctrl+win``."""

    changed = Signal(str)
    captureChanged = Signal(bool)

    def __init__(self, value: str = "", name: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self._value = value
        self._capturing = False
        self._held: set[str] = set()
        self._peak: set[str] = set()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.field = _ShortcutButton(self)
        if name:
            self.field.setAccessibleName(name)
        self.hint = label("", "caption", wrap=True)
        self.hint.setVisible(False)
        self.hint.setMinimumWidth(220)
        lay.addWidget(self.field, 0, Qt.AlignmentFlag.AlignRight)
        lay.addWidget(self.hint)
        self.setFocusProxy(self.field)

    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        self._value = value
        self.field.refresh()

    def is_capturing(self) -> bool:
        return self._capturing

    def set_hint(self, text: str, tone: str = "muted") -> None:
        self.hint.setText(text)
        self.hint.setVisible(bool(text))
        self.hint.setAlignment(Qt.AlignmentFlag.AlignRight)
        set_tone(self.hint, tone if text else "muted")

    # capture ----------------------------------------------------------
    def start_capture(self) -> None:
        if self._capturing:
            return
        self._capturing = True
        self._held.clear()
        self._peak.clear()
        self.set_hint(tr("Press the new shortcut. {esc} cancels.", esc=key_label("escape")))  # tr: {esc} is the Esc key
        self.field.refresh()
        self.captureChanged.emit(True)

    def cancel_capture(self) -> None:
        if not self._capturing:
            return
        self._capturing = False
        self._held.clear()
        self._peak.clear()
        self.set_hint("")
        self.field.refresh()
        self.captureChanged.emit(False)

    def preview_keys(self) -> list[str]:
        if self._capturing:
            return [m for m in MODIFIERS if m in self._held]
        return [k for k in self._value.split("+") if k]

    def _finish(self, keys: Sequence[str]) -> None:
        mods = [m for m in MODIFIERS if m in keys]
        rest = [k for k in keys if k not in MODIFIERS]
        combo = "+".join(mods + rest)
        problem = shortcut_problem(combo)
        if not problem:
            try:
                combo = normalize_combo(combo)
            except ValueError:
                problem = tr("Voxling cannot use that key. Try another.")
        if problem:
            self._held.clear()
            self._peak.clear()
            self.set_hint(problem, "warn")
            self.field.refresh()
            return
        self._capturing = False
        self._held.clear()
        self._peak.clear()
        changed = combo != self._value
        self._value = combo
        self.set_hint("")
        self.field.refresh()
        self.captureChanged.emit(False)
        if changed:
            self.changed.emit(combo)

    def handle_key_press(self, event: QKeyEvent) -> bool:
        if not self._capturing or event.isAutoRepeat():
            return self._capturing
        name = key_name_from_event(event)
        if name is None:
            return True
        if name == "escape" and not self._held:
            self.cancel_capture()
            return True
        if name in MODIFIERS:
            self._held.add(name)
            self._peak |= self._held
            self.field.refresh()
            return True
        self._finish([*self._held, name])
        return True

    def handle_key_release(self, event: QKeyEvent) -> bool:
        if not self._capturing or event.isAutoRepeat():
            return self._capturing
        name = key_name_from_event(event)
        if name in MODIFIERS:
            self._held.discard(name)
            if not self._held and self._peak:
                self._finish(sorted(self._peak, key=MODIFIERS.index))
            else:
                self.field.refresh()
        return True


class _ShortcutButton(QAbstractButton):
    def __init__(self, owner: ShortcutField):
        super().__init__(owner)
        self._owner = owner
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tr("Click, then press the new shortcut"))
        self.fx = SG.Fx(self, space=False)
        self.clicked.connect(owner.start_capture)
        self.refresh()

    def refresh(self) -> None:
        self.setFixedSize(self.sizeHint())
        self.setAccessibleDescription(
            tr("Press the new shortcut") if self._owner.is_capturing()
            else (display_combo(self._owner.value()) or tr("Not set")))  # tr: no shortcut has been chosen
        self.update()

    def _keys(self) -> list[str]:
        return combo_keys("+".join(self._owner.preview_keys()))

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(theme.font(10.5))
        keys = self._keys()
        if self._owner.is_capturing():
            w = keycaps_width(keys) + (8 if keys else 0) + fm.horizontalAdvance(self._words(True))
        else:
            w = keycaps_width(keys) if keys else fm.horizontalAdvance(self._words(False))
        return QSize(int(max(104.0, w + 30 + 2 * SG.FOCUS_PAD)), 44)

    def event(self, event: QEvent) -> bool:
        # Tab normally moves focus before keyPressEvent sees it; keep it while a chord is being held.
        if SG.etype(event) == QEvent.Type.KeyPress and self._owner.is_capturing():
            assert isinstance(event, QKeyEvent)
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and self._owner._held:
                self._owner.handle_key_press(event)
                return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._owner.is_capturing():
            self._owner.handle_key_press(event)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._owner.start_capture()
            event.accept()
            return
        QWidget.keyPressEvent(self, event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._owner.is_capturing():
            self._owner.handle_key_release(event)
            event.accept()
            return
        QWidget.keyReleaseEvent(self, event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._owner.cancel_capture()
        super().focusOutEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        capturing = self._owner.is_capturing()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        body = SG.body_rect(self.rect())
        with SG.press_scale(p, body, self.fx.press):
            SG.paint_control(p, body, theme.R_CONTROL, self.fx, kind="secondary", enabled=self.isEnabled(), rest=0.6)
            keys = self._keys()
            # Key caps first, then the words: from the left, or from the right
            # while right to left (the caps themselves keep reading Ctrl+Win).
            rtl = self.isRightToLeft()
            y = body.center().y() - 13
            used = keycaps_width(keys) + 8 if keys else 0.0
            if keys:
                cx = body.right() - 10.0 - keycaps_width(keys) if rtl else body.left() + 10.0
                paint_keycaps(p, QPointF(cx, y), keys)
            if capturing or not keys:
                p.setFont(theme.font(10.5))
                p.setPen(SG.ink("accent" if capturing else "muted"))
                x = body.left() + 10.0 + used
                words = QRectF(x, body.top(), body.right() - x, body.height())
                if rtl:
                    words = QRectF(body.left(), body.top(), body.right() - x, body.height())
                p.drawText(words, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._words(capturing))
        SG.paint_focus_ring(p, body, theme.R_CONTROL, 1.0 if capturing else self.fx.focus)

    @staticmethod
    def _words(capturing: bool) -> str:
        if capturing:
            return tr("Press keys")  # tr: in the shortcut field while it waits for keys; keep it short
        return tr("Not set")  # tr: no shortcut has been chosen


# --------------------------------------------------------------------------- steps

STEP_STATES: tuple[str, ...] = ("pending", "running", "ok", "failed", "skipped")


class _StepMark(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = "pending"
        self._angle = 0
        self.setFixedSize(20, 22)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        self.state = state
        self._sync()
        self.update()

    def _sync(self) -> None:
        if self.state == "running" and self.isVisible() and motion.enabled():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def is_spinning(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        if not motion.enabled():  # animation was switched off while it turned
            self._sync()
            return
        self._angle = (self._angle + 24) % 360
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(1, 3, 17, 17)
        if self.state == "running":
            paint_spinner(painter, box, self._angle, SG.ink("accent"))
        elif self.state == "ok":
            paint_glyph(painter, "check", box, SG.ink("ok"), 2.0)
        elif self.state == "failed":
            paint_glyph(painter, "close", box, SG.ink("danger"), 2.0)
        elif self.state == "skipped":
            paint_glyph(painter, "minus", box, SG.ink("muted"))
        elif self.state == "note":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(SG.ink("muted"))
            painter.drawEllipse(box.center(), 2.4, 2.4)
        else:
            c = SG.ink("muted")
            painter.setPen(QPen(c, 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(box.center(), 3.6, 3.6)


class StepRow(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.mark = _StepMark()
        lay.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self.text = label("", wrap=True, selectable=False)
        self.detail = label("", "caption", wrap=True)
        self.detail.setVisible(False)
        col.addWidget(self.text)
        col.addWidget(self.detail)
        lay.addLayout(col, 1)
        self.when = label("", "caption")
        self.when.setVisible(False)
        lay.addWidget(self.when, 0, Qt.AlignmentFlag.AlignTop)
        self.state = "pending"

    def set_step(self, text: str, state: str, detail: str = "", when: str = "") -> None:
        """state: one of STEP_STATES, or "note" for a line that is not an action."""
        state = state if (state in STEP_STATES or state == "note") else "pending"
        self.state = state
        self.text.setText(text)
        theme.mark_script(self.text, text)  # Arabic words in Tajawal, in any interface language
        theme.mark_script(self.detail, detail)
        self.mark.set_state(state)
        self.when.setText(when)
        self.when.setVisible(bool(when))
        set_tone(self.text, {"pending": "muted", "skipped": "muted", "note": "muted"}.get(state, "text"))
        f = self.text.font()
        f.setWeight(theme.font(10, 600 if state == "running" else 400).weight())
        self.text.setFont(f)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        set_tone(self.detail, "danger" if state == "failed" else "muted")


class StepList(QWidget):
    """The live list of a task's steps, one row each, with a spinner on the
    running one."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self.rows: list[StepRow] = []

    def set_steps(self, steps: Sequence[dict]) -> None:
        steps = [s for s in steps if isinstance(s, dict)]
        while len(self.rows) > len(steps):
            row = self.rows.pop()
            self._lay.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        while len(self.rows) < len(steps):
            row = StepRow(self)
            self.rows.append(row)
            self._lay.addWidget(row)
        for row, step in zip(self.rows, steps):
            row.set_step(str(step.get("text", "")), str(step.get("state", "pending")),
                         str(step.get("detail", "") or ""), str(step.get("when", "") or ""))

    def states(self) -> list[str]:
        return [r.state for r in self.rows]

    def texts(self) -> list[str]:
        return [r.text.text() for r in self.rows]

    def running_row(self) -> StepRow | None:
        for r in self.rows:
            if r.state == "running":
                return r
        return None


# --------------------------------------------------------------------------- navigation


class _NavItem:
    def __init__(self, text: str):
        self._text = text

    def text(self) -> str:
        return self._text


class NavRail(QWidget):
    """A vertical rail of pages. The current page sits in a lens of glass that
    slides to it; arrow keys, Home and End move it. Behaves like a list:
    ``setCurrentRow``, ``currentRow``, ``currentItem().text()``,
    ``currentRowChanged``."""

    currentRowChanged = Signal(int)
    ROW_H = 42

    def __init__(self, titles: Sequence[str], parent: QWidget | None = None):
        super().__init__(parent)
        self._items = [_NavItem(t) for t in titles]
        self._row = -1
        self._hover = -1
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(int(len(self._items) * self.ROW_H + 2 * SG.FOCUS_PAD + 8))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.fx = SG.Fx(self, space=False)
        self._pos = SG.Animator(self, lambda _v: self.update(), 0.0)

    def count(self) -> int:
        return len(self._items)

    def currentRow(self) -> int:  # noqa: N802
        return self._row

    def currentItem(self) -> _NavItem | None:  # noqa: N802
        return self._items[self._row] if 0 <= self._row < len(self._items) else None

    def item(self, row: int) -> _NavItem:
        return self._items[row]

    def setCurrentRow(self, row: int) -> None:  # noqa: N802
        if not (0 <= row < len(self._items)) or row == self._row:
            return
        first = self._row < 0
        self._row = row
        if first or not self.isVisible():
            self._pos.set(float(row))
        else:
            self._pos.to(float(row), theme.DUR_STATE)
        self.setAccessibleDescription(self._items[row].text())
        self.update()
        self.currentRowChanged.emit(row)

    def thumb_position(self) -> float:
        return self._pos.value

    def _rail(self) -> QRectF:
        return SG.body_rect(self.rect())

    def _row_rect(self, pos: float) -> QRectF:
        rail = self._rail().adjusted(4, 4, -4, -4)
        return QRectF(rail.left(), rail.top() + pos * self.ROW_H, rail.width(), self.ROW_H)

    def _row_at(self, y: float) -> int:
        rail = self._rail().adjusted(4, 4, -4, -4)
        return max(0, min(len(self._items) - 1, int((y - rail.top()) // self.ROW_H)))

    def _text_rect(self, row: QRectF) -> QRectF:
        """Where a page's name goes: after the orange mark (mirrored while right to left)."""
        return row.adjusted(10, 0, -26, 0) if self.isRightToLeft() else row.adjusted(26, 0, -10, 0)

    def sizeHint(self) -> QSize:  # noqa: N802
        """As wide as the longest page name needs (the rail cuts names short,
        with a tooltip, only when its window gives it less)."""
        fm = QFontMetricsF(theme.font(10.5, 600))
        widest = max((fm.horizontalAdvance(it.text()) for it in self._items), default=80.0)
        return QSize(int(widest + 26 + 10 + 8 + 2 * SG.FOCUS_PAD + 2), self.height())

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setCurrentRow(self._row_at(event.position().y()))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        row = self._row_at(event.position().y())
        if row != self._hover:
            self._hover = row
            # A page name cut short shows in full as the tooltip.
            text = self._items[row].text() if 0 <= row < len(self._items) else ""
            room = self._text_rect(self._row_rect(float(row))).width()
            cut = QFontMetricsF(theme.font(10.5, 600)).horizontalAdvance(text) > room
            self.setToolTip(text if cut else "")
            self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hover = -1
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        row = self._row
        if key == Qt.Key.Key_Up:
            row = max(0, row - 1)
        elif key == Qt.Key.Key_Down:
            row = min(len(self._items) - 1, row + 1)
        elif key == Qt.Key.Key_Home:
            row = 0
        elif key == Qt.Key.Key_End:
            row = len(self._items) - 1
        else:
            super().keyPressEvent(event)
            return
        self.setCurrentRow(row)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rail = self._rail()
        if not self.isEnabled():
            p.setOpacity(0.45)
        glass.paint_inner(p, rail, theme.R_CARD, dark=SG.is_dark(), strength=0.45 + 0.25 * self.fx.hover)
        if 0 <= self._hover < len(self._items) and self._hover != self._row:
            hr = self._row_rect(float(self._hover))
            p.save()
            p.setOpacity(0.55 * self.fx.hover)
            glass.paint_inner(p, hr, hr.height() / 2, dark=SG.is_dark(), strength=0.9)
            p.restore()
        rtl = self.isRightToLeft()  # the orange mark leads: on the right while right to left
        if self._row >= 0:
            thumb = self._row_rect(self._pos.value)
            with SG.press_scale(p, thumb, self.fx.press):
                SG.paint_control(p, thumb, thumb.height() / 2, None, kind="secondary", rest=1.6)
                p.setPen(Qt.PenStyle.NoPen)
                top, bottom = SG.accent_fill()
                mark_x = thumb.right() - 14 if rtl else thumb.left() + 10
                SG.paint_filled(p, QRectF(mark_x, thumb.center().y() - 8, 4, 16), 2, top, bottom)
        for i, item in enumerate(self._items):
            r = self._row_rect(float(i))
            current = i == self._row
            f = theme.font(10.5, 600 if current else 400)
            p.setFont(f)
            p.setPen(SG.ink("text" if (current or i == self._hover) else "muted"))
            words = self._text_rect(r)
            p.drawText(words, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                       QFontMetricsF(f).elidedText(item.text(), Qt.TextElideMode.ElideRight, words.width()))
        if self._row >= 0 and self.fx.focus > 0.01:
            thumb = self._row_rect(self._pos.value)
            SG.paint_focus_ring(p, thumb, thumb.height() / 2, self.fx.focus)


# --------------------------------------------------------------------------- settings rows


def setting_row(title: str, description: str, control: QWidget | None, *, below: bool = False) -> QWidget:
    """A labelled setting: words on the left, the control on the right (or
    underneath for wide controls)."""
    row = QWidget()
    words = QVBoxLayout()
    words.setContentsMargins(0, 0, 0, 0)
    words.setSpacing(3)
    title_label = label(title, "strong", wrap=True)
    words.addWidget(title_label)
    desc_label = label(description, "muted", wrap=True)
    if not description:
        # Only ever hide here: showing a widget that has no parent yet opens it
        # as a window of its own for a moment (a flash on screen, and slow).
        desc_label.hide()
    words.addWidget(desc_label)
    row.title_label = title_label  # type: ignore[attr-defined]
    row.description_label = desc_label  # type: ignore[attr-defined]
    if control is not None and not control.accessibleName():
        control.setAccessibleName(title)
    if below or control is None:
        lay = QVBoxLayout(row)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(10)
        lay.addLayout(words)
        if control is not None:
            lay.addWidget(control)
    else:
        lay2 = QHBoxLayout(row)
        lay2.setContentsMargins(0, 2, 0, 2)
        lay2.setSpacing(24)
        lay2.addLayout(words, 1)
        lay2.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return row


def add_rows(card_layout: QVBoxLayout, *rows: QWidget) -> None:
    """Add setting rows to a card with hairlines between them. Use
    ``show_row`` to hide a row together with its hairline."""
    for i, row in enumerate(rows):
        if i:
            sep = separator()
            card_layout.addWidget(sep)
            row._sep = sep  # type: ignore[attr-defined]
        card_layout.addWidget(row)


def show_row(row: QWidget, visible: bool) -> None:
    row.setVisible(visible)
    sep = getattr(row, "_sep", None)
    if sep is not None:
        sep.setVisible(visible)


# --------------------------------------------------------------------------- windows


class Window(SG.GlassWindow):
    """A top-level glass window (setup, settings, history): frameless, a thick
    pane of live glass, its own caption buttons, Esc closes."""

    def __init__(self, ctx: Any, title: str, size: tuple[int, int], minimum: tuple[int, int], *,
                 level: str = "thick", resizable: bool = True):
        super().__init__(level=level, radius=theme.R_WINDOW, resizable=resizable)
        self.ctx = ctx
        self.setObjectName("window")
        self.setWindowTitle(title)
        self.setWindowIcon(app_icon())
        self.set_pane_minimum(*minimum)
        self.set_pane_size(*size)
        self._placed = False
        self._theme_applied = ""
        ctx.bridge.settingsChanged.connect(self._settings_changed)
        ctx.bridge.settingsSaved.connect(self._apply_look)  # glass and motion apply before the save echoes back
        self._apply_look()

    def caption_buttons(self, minimise: bool = True) -> QWidget:
        """Minimise and close, drawn on the glass, for the window's header."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.minimise_button = SG.CaptionButton("minus", tr("Minimise"))  # tr: shrinks the window to the taskbar
        self.minimise_button.clicked.connect(self.showMinimized)
        self.close_button = SG.CaptionButton("close", tr("Close (Esc)"))  # tr: closes the window; the Esc key also closes it (write Esc as on keyboards in your language)
        self.close_button.clicked.connect(self.close)
        lay.addWidget(self.minimise_button)
        lay.addWidget(self.close_button)
        self.minimise_button.setVisible(minimise)  # after it has a parent (see InlineNotice)
        return row

    def _apply_look(self) -> None:
        s = self.ctx.settings
        motion.set_preference(getattr(s, "motion", "system"))
        self.set_glass(bool(getattr(s, "glass", True)))

    def apply_theme(self) -> None:
        p = apply_theme(self, self.ctx.settings.theme)
        self._theme_applied = p.name
        self.set_dark(p.name == "dark")

    def _settings_changed(self) -> None:
        if theme.palette(self.ctx.settings.theme).name != self._theme_applied:
            self.apply_theme()
        self._apply_look()
        self.refresh()

    def refresh(self) -> None:
        """Re-read what the window shows from settings. Subclasses override."""

    def before_show(self) -> None:
        if not self._placed:
            center_on_pointer_screen(self)
            self._placed = True

    def present(self) -> None:
        """Show, un-minimise and bring to the front."""
        if self.isMinimized():
            self.showNormal()
        super().present()


def settle_layouts(root: QWidget) -> None:
    """Bring every nested layout under ``root`` up to date, deepest first.

    Qt only passes size changes from an inner widget to its parent through
    events, and skips them while the window is hidden. A panel that sizes
    itself before it is shown has to do the walk itself."""
    for child in reversed(root.findChildren(QWidget)):
        child.ensurePolished()
        lay = child.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
    root.ensurePolished()
    if root.layout() is not None:
        root.layout().invalidate()
        root.layout().activate()


def render(widget: QWidget, dpr: float = 1.0) -> QPixmap:
    """Paint a widget (shown or not) into a pixmap at a device pixel ratio."""
    settle_layouts(widget)
    size = widget.size()
    pm = QPixmap(math.ceil(size.width() * dpr), math.ceil(size.height() * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    widget.render(pm)
    return pm
