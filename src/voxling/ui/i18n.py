"""The language of Voxling's own screens.

Every sentence a user can read in the UI goes through ``tr``::

    from .i18n import tr, tr_n, N_

    tr("Save")                                   # a button
    tr("Press {keys} to end it.", keys="Ctrl+Win")  # placeholders are filled after lookup
    tr_n("{n} second", "{n} seconds", n)          # counts: one and many as two whole sentences

The English sentence is the key. Each language has a flat JSON catalogue in
``locales/<code>.json`` that maps the English source to its translation. A
missing or empty translation falls back to the English, never to nothing.
Placeholders such as ``{name}`` are filled after the lookup, so a translator
can move them; a translation that breaks its placeholders falls back to the
English for that one sentence.

Text that is evaluated at import time (module constants) is marked with
``N_("...")`` so the extractor finds it, and is passed through ``tr`` where it
is shown. Text that arrives from the rest of Voxling (notices, step titles) is
passed through ``tr`` too: the rest of Voxling marks it with ``N_`` and ``fmt``
from ``voxling.core.text`` (it must not import Qt), and ``tr`` translates a
``fmt`` message from its template, then fills in its values. The extractor
reads all of ``src/voxling``, not only the UI.

Translator notes: the extractor records where each string is used and what it
is (button label, tooltip, menu item ...). A comment ``# tr: <note>`` on the
line of the call adds a note of your own, for example a length limit.

Plurals: ``tr_n(one, many, n)`` picks ``one`` or ``many`` by the language's
rule (French counts 0 as one). Arabic has six forms. An Arabic catalogue may
add optional keys for the extra forms, named after the *many* source with a
suffix: ``"{n} seconds#zero"``, ``"#two"``, ``"#few"`` (3 to 10),
``"#many"`` (11 to 99). Anything left empty falls back to the translation of
``one`` (for 1) or of ``many`` (every other number).

Right to left: while Arabic is active the application's layout direction is
right-to-left; hand-painted widgets ask ``is_rtl()`` (or their own
``isRightToLeft()``) and mirror themselves.

Checking layouts without translations: two pseudo-languages are available to
tests and to ``VOXLING_PSEUDO_LOCALE`` (``1`` or ``xx``: every sentence about 35%
longer, bracketed and with accented letters; ``rtl`` or ``xx-rtl``: the same,
mirrored right to left). They are never offered to users.

Maintenance::

    python -m voxling.ui.i18n --extract   # rewrite locales/strings.json, add new keys to every catalogue
    python -m voxling.ui.i18n --check     # keys missing or untranslated per language
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import string
import sys
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QLocale, QObject, Qt, Signal

from ..core.text import Message, recall

log = logging.getLogger("voxling.ui.i18n")

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
UI_DIR = Path(__file__).resolve().parent
SRC_DIR = UI_DIR.parent  # src/voxling: the extractor reads all of it
ROOT_DIR = SRC_DIR.parent.parent  # where the paths in strings.json start

SOURCE = "en"
# The languages users can pick, each named in its own language.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("ar", "العربية"),
    ("es", "Español"),
    ("fr", "Français"),
    ("nl", "Nederlands"),
)
SUPPORTED: tuple[str, ...] = tuple(code for code, _ in LANGUAGES)
TRANSLATED: tuple[str, ...] = tuple(code for code in SUPPORTED if code != SOURCE)
PSEUDO: tuple[str, ...] = ("xx", "xx-rtl")
RTL_LANGUAGES: frozenset[str] = frozenset({"ar", "xx-rtl"})
PLURAL_SUFFIXES: tuple[str, ...] = ("#zero", "#two", "#few", "#many")  # Arabic's extra forms
PSEUDO_ENV = "VOXLING_PSEUDO_LOCALE"


def N_(text: str) -> str:  # noqa: N802 - the conventional name for a marker
    """Mark a string for translation without translating it now (module
    constants). Pass it through ``tr`` where it is shown."""
    return text


class _Notifier(QObject):
    languageChanged = Signal(str)  # the new language code


notifier = _Notifier()
languageChanged = notifier.languageChanged  # connect windows here to re-translate

_lang = SOURCE
_catalogue: dict[str, str] = {}
_cache: dict[str, dict[str, str]] = {}


# --------------------------------------------------------------------------- catalogues


def catalogue_path(code: str) -> Path:
    return LOCALES_DIR / f"{code}.json"


def load_catalogue(code: str) -> dict[str, str]:
    """The catalogue for a language ({} for English, pseudo or a broken file)."""
    if code == SOURCE or code in PSEUDO:
        return {}
    if code in _cache:
        return _cache[code]
    try:
        raw = json.loads(catalogue_path(code).read_text(encoding="utf-8"))
        cat = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        log.warning("the %s catalogue could not be read; showing English", code)
        cat = {}
    _cache[code] = cat
    return cat


def reload() -> None:
    """Forget loaded catalogues (after editing them)."""
    global _catalogue
    _cache.clear()
    _catalogue = load_catalogue(_lang)


# --------------------------------------------------------------------------- pseudo-languages

_ACCENTS = str.maketrans({
    "a": "á", "e": "é", "i": "í", "o": "ö", "u": "ü", "y": "ý", "c": "ç", "n": "ñ",
    "A": "Á", "E": "É", "I": "Í", "O": "Ö", "U": "Ü", "Y": "Ý", "C": "Ç", "N": "Ñ",
})
PSEUDO_OPEN, PSEUDO_CLOSE = "[", "]"
_FILLER = "ŵêłłşâÿ"


_FIELD_RE = re.compile(r"(\{[A-Za-z_][A-Za-z0-9_]*(?:![rsa])?(?::[^{}]*)?\})")


def pseudo(text: str, rtl: bool = False) -> str:
    """A longer, accented, bracketed copy of ``text`` that keeps its
    placeholders: about 35% longer, like Spanish, French or Dutch."""
    if not text.strip():
        return text
    letters = sum(1 for ch in text if ch.isalpha())
    body = "".join(piece if i % 2 else piece.translate(_ACCENTS) for i, piece in enumerate(_FIELD_RE.split(text)))
    pad = max(2, round(letters * 0.35))
    words: list[str] = []
    while pad > 0:
        n = min(pad, 7)
        words.append(_FILLER[:n])
        pad -= n + 1
    out = f"{PSEUDO_OPEN}{body} {' '.join(words)}{PSEUDO_CLOSE}"
    if rtl:
        # Right-to-left mark first (so the paragraph reads right to left), then
        # the letters shown mirrored: a stand-in for Arabic in layout checks.
        out = "‏‮" + out + "‬"
    return out


def has_pseudo_marker(text: str) -> bool:
    """True if ``text`` came out of the pseudo-language (tests use this)."""
    return PSEUDO_OPEN in text and PSEUDO_CLOSE in text and any(ch in text for ch in _FILLER)


# --------------------------------------------------------------------------- lookup


CONTEXT = "@@"  # "End@@ends the conversation": shows "End"; a separate entry for translators


def strip_context(text: str) -> str:
    """The English a user sees: the source without its translator context."""
    return text.split(CONTEXT, 1)[0] if CONTEXT in text else text


def _lookup(text: str) -> str:
    if not text:
        return text
    base = strip_context(text)
    if _lang == SOURCE:
        return base
    if _lang in PSEUDO:
        return pseudo(base, rtl=_lang == "xx-rtl")
    found = _catalogue.get(text)
    return found if found else base


def _fill(translated: str, source: str, fmt: dict[str, Any]) -> str:
    source = strip_context(source)
    try:
        return translated.format(**fmt)
    except (KeyError, IndexError, ValueError, AttributeError):
        if translated is not source:
            log.warning("a translation broke its placeholders: %r", source)
        try:
            return source.format(**fmt)
        except (KeyError, IndexError, ValueError, AttributeError):
            return source


def tr(text: str, /, **fmt: Any) -> str:
    """``text`` in the current language (English when there is no
    translation). Named placeholders are filled after the lookup. Without
    keyword arguments nothing is formatted, so braces in text that came from
    elsewhere are left alone.

    A ``Message`` from ``voxling.core.text`` (``fmt``, ``fmt_n``, ``join``) is
    translated from its template and then filled with its values; values that
    are ``Message`` objects are translated as well. A plain string that one of
    them was made from recently (it lost its type crossing a signal) is found
    again by its English text."""
    if not isinstance(text, str):
        return text
    if not isinstance(text, Message) and _lang != SOURCE and text not in _catalogue:
        text = recall(text) or text
    if isinstance(text, Message):
        return _tr_message(text, fmt)
    translated = _lookup(text)
    if fmt:
        return _fill(translated, text, fmt)
    return translated


def _tr_message(m: Message, extra: dict[str, Any]) -> str:
    if _lang == SOURCE and not extra:
        return m  # the English it already is
    if m.sep is not None:  # sentences side by side: each one on its own
        return m.sep.join(tr(v) for v in m.values.values())
    values = {k: (_tr_message(v, {}) if isinstance(v, Message) else v) for k, v in m.values.items()}
    values.update(extra)
    if m.plural is not None:
        return tr_n(m.plural[0], m.plural[1], m.n, **values)
    if not values:
        return _lookup(m.template)
    return _fill(_lookup(m.template), m.template, values)


def plural_category(n: int | float, lang: str | None = None) -> str:
    """The CLDR plural category of ``n`` for a language (integers only matter
    here): one of zero, one, two, few, many, other."""
    lang = lang or _lang
    try:
        i = abs(int(n))
    except (TypeError, ValueError):
        return "other"
    whole = float(n) == int(n) if isinstance(n, float) else True
    if lang == "ar":
        if not whole:
            return "other"
        if i == 0:
            return "zero"
        if i == 1:
            return "one"
        if i == 2:
            return "two"
        if 3 <= i % 100 <= 10:
            return "few"
        if 11 <= i % 100 <= 99:
            return "many"
        return "other"
    if lang == "fr":
        return "one" if i in (0, 1) else "other"
    return "one" if (i == 1 and whole) else "other"


def tr_n(one: str, many: str, n: int | float, /, **fmt: Any) -> str:
    """A count: ``one`` or ``many`` by the language's plural rule, with
    ``{n}`` (and any other placeholders) filled in."""
    fmt.setdefault("n", n)
    category = plural_category(n)
    if _lang in TRANSLATED and category in ("zero", "two", "few", "many"):
        extra = _catalogue.get(many + "#" + category)
        if extra:
            return _fill(extra, many, fmt)
    source = one if category == "one" else many
    return _fill(_lookup(source), source, fmt)


# --------------------------------------------------------------------------- the active language


def current() -> str:
    return _lang


def is_rtl(code: str | None = None) -> bool:
    return (code or _lang) in RTL_LANGUAGES


def layout_direction() -> Qt.LayoutDirection:
    return Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight


def mirror_x(x: float, width: float, rtl: bool | None = None) -> float:
    """An x coordinate inside a box ``width`` wide, mirrored while right to left."""
    return (width - x) if (is_rtl() if rtl is None else rtl) else x


def mirror_rect(rect: Any, width: float, rtl: bool | None = None) -> Any:
    """A QRect or QRectF inside a box ``width`` wide (from x = 0), mirrored
    while right to left. Use it for anything painted beside text: icons,
    chevrons, thumbs, badges. Text drawn with ``Qt.AlignLeft`` mirrors by
    itself (it means "leading" unless ``Qt.AlignAbsolute`` is added)."""
    if not (is_rtl() if rtl is None else rtl):
        return rect
    out = type(rect)(rect)
    out.moveLeft(width - rect.x() - rect.width())
    return out


def available() -> list[tuple[str, str]]:
    """The languages a user can pick: (code, name in its own language)."""
    return list(LANGUAGES)


def native_name(code: str) -> str:
    return dict(LANGUAGES).get(code, code)


def pseudo_from_env() -> str:
    v = (os.environ.get(PSEUDO_ENV) or "").strip().lower()
    if v in ("1", "xx", "long", "true", "yes"):
        return "xx"
    if v in ("rtl", "xx-rtl"):
        return "xx-rtl"
    return ""


def system_language() -> str:
    """Windows' display language, if Voxling speaks it, else English."""
    try:
        loc = QLocale.system()
        names = list(loc.uiLanguages()) or [loc.name()]
    except Exception:
        names = []
    if names:  # the first is the display language; the rest are the user's other languages
        code = str(names[0]).replace("_", "-").split("-")[0].lower()
        if code in SUPPORTED:
            return code
    return SOURCE


def resolve(setting: str | None) -> str:
    """The language code a ``settings.ui_language`` value means: "system"
    follows Windows, an unknown value falls back to English."""
    forced = pseudo_from_env()
    if forced:
        return forced
    s = (setting or "system").strip().lower()
    if s in SUPPORTED or s in PSEUDO:
        return s
    if s in ("", "system"):
        return system_language()
    base = s.replace("_", "-").split("-")[0]
    return base if base in SUPPORTED else SOURCE


def _apply_direction() -> None:
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is not None:
            QGuiApplication.setLayoutDirection(layout_direction())
    except Exception:
        log.debug("layout direction not applied", exc_info=True)


def set_language(code: str) -> bool:
    """Make ``code`` the language of every window from now on. Emits
    ``languageChanged`` when it actually changes; returns whether it did."""
    global _lang, _catalogue
    code = code if (code in SUPPORTED or code in PSEUDO) else SOURCE
    changed = code != _lang
    _lang = code
    _catalogue = load_catalogue(code)
    _apply_direction()
    try:
        from . import theme

        theme.language_changed()
    except Exception:
        log.debug("theme fonts not refreshed", exc_info=True)
    if changed:
        log.info("interface language: %s", code)
        notifier.languageChanged.emit(code)
    return changed


def apply_settings(settings: Any) -> bool:
    """Follow ``settings.ui_language`` (call before any window is built, and
    again whenever settings change; nothing happens if it is the same)."""
    return set_language(resolve(getattr(settings, "ui_language", "system")))


# --------------------------------------------------------------------------- extraction

MARKERS = {"tr": 1, "tr_n": 2, "N_": 1, "fmt": 1, "fmt_n": 2}
# What a string is, from the call it is passed to (a note for translators).
_CONTEXT = {
    "setToolTip": "Tooltip.",
    "setStatusTip": "Tooltip.",
    "setPlaceholderText": "Placeholder text in an empty field.",
    "setAccessibleName": "Accessible name, read aloud by screen readers.",
    "setAccessibleDescription": "Accessible description, read aloud by screen readers.",
    "setWindowTitle": "Window title.",
    "addAction": "Menu item.",
    "add_submenu": "Menu item that opens a submenu.",
    "setTitle": "Menu or group title.",
    "button": "Button label: keep it short.",
    "GlassButton": "Button label: keep it short.",
    "LinkButton": "Link.",
    "IconButton": "Tooltip and accessible name of an icon button.",
    "CaptionButton": "Tooltip of a window caption button.",
    "setting_row": "Settings row: a title or its one-line description.",
    "_page": "Page title or the lead sentence under it.",
    "_new_page": "Page title or the lead sentence under it.",
    "_card": "Heading of a group of settings.",
    "CheckBox": "Check box label.",
    "Toggle": "Switch label.",
    "InlineNotice": "Notice shown in a window.",
    "InlineConfirm": "Inline question with two buttons: keep the buttons short.",
    "showMessage": "Windows notification.",
    "_toast": "Windows notification.",
}
_NOTE_RE = re.compile(r"#\s*tr:\s*(.+?)\s*$")

# Outside the UI (``voxling.core.text`` markers): what a string is, from the call
# it is passed to and its place there (argument index or keyword).
_NOTICE = "Notice in the panel (and a Windows notification): what happened."
_HINT = "Hint under a notice or an error: what the user can do about it."
_ERROR = "Error message, shown to the user in a notice."
_ORB = "Short status beside the orb while a request runs: keep it short (about 30 characters)."
_LIVE = "Status of a live conversation, beside the orb and on the live button: keep it short."
_STEP = "Shown under a step in the panel's list of what Voxling did."
_CORE_CONTEXT: dict[str, dict[int | str, str]] = {
    "notice": {1: _NOTICE, "message": _NOTICE, 2: _HINT, "hint": _HINT},
    "make_error": {0: _ERROR, "message": _ERROR, "hint": _HINT},
    "ProviderError": {0: _ERROR, "message": _ERROR, "hint": _HINT},
    "_err": {0: _ERROR, 1: _HINT, "hint": _HINT},
    "MicError": {0: _ERROR},
    "SpeakerError": {0: _ERROR},
    "state": {1: _ORB, "label": _ORB},
    "companionState": {1: _ORB},
    "live_state": {1: _LIVE, "label": _LIVE},
    "liveState": {1: _LIVE},
    "_set_state": {1: _LIVE},
    "_live_failed": {0: _LIVE},
    "_try": {0: 'A part of Voxling, in the notice "{part} is not available (...)".'},
    "set_acting": {0: "What Voxling is doing right now in a live conversation, beside the orb: keep it short."},
    "Outcome": {1: "How a request ended, shown with the task in the panel and in History.",
                "summary": "How a request ended, shown with the task in the panel and in History."},
    "_fail": {1: "Why a step did not work. " + _STEP},
    "_ok": {1: "What a step did. " + _STEP},
    "needs": {0: "Why this step needs the real mouse or keyboard. " + _STEP},
    "Verdict": {1: "Why Voxling asks first or will not do a step: under the confirmation, or under the step.",
                "reason": "Why Voxling asks first or will not do a step: under the confirmation, or under the step."},
    "ProviderInfo": {"label": "Name of a service in the list of providers (Settings > Your key, setup).",
                     "note": "One line about a service, under its name in the list of providers."},
    "Profile": {"label": "Name of a service, used inside error messages."},
    "join": {"*": "A sentence shown on its own beside another one (a message and its hint)."},
}
# What the usual placeholders outside the UI stand for.
_PLACEHOLDER_NOTES = {
    "service": "{service} is the name of a service or program, such as OpenAI or Ollama.",
    "error": "{error} is a technical name or reason, usually in English.",
    "detail": "{detail} is the service's own explanation, usually in English.",
    "model": "{model} is a model id, such as gpt-6.1-terra.",
    "address": "{address} is a web address.",
    "url": "{url} is a web address.",
    "status": "{status} is a number (an error code).",
    "name": "{name} is a name as it is written on the screen or in a file.",
    "n": "{n} is a number.",
}
# Keys of a dict literal the UI reads (task views, confirmation requests).
_CORE_DICT_KEYS = {
    "title": "Title of the confirmation that asks before a step: keep it short.",
    "detail": "Why Voxling asks: under the title of the confirmation that asks before a step.",
    "summary": "How a request ended, shown with the task in the panel.",
    "text": "A step in the panel's list of what Voxling did.",
}


def _call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _signal_or_call_name(func: ast.AST) -> str:
    """``bridge.notice.emit(...)`` -> "notice"; anything else -> its call name."""
    if isinstance(func, ast.Attribute) and func.attr == "emit" and isinstance(func.value, ast.Attribute):
        return func.value.attr
    return _call_name(func)


def _core_note(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """A note from where a marked string outside the UI is used."""
    child, outer = node, parents.get(node)
    while outer is not None and not isinstance(outer, (ast.Call, ast.stmt, ast.Dict)):
        child, outer = outer, parents.get(outer)
    if isinstance(outer, ast.Dict):
        for key, value in zip(outer.keys, outer.values):
            if value is child and isinstance(key, ast.Constant) and key.value in _CORE_DICT_KEYS:
                return _CORE_DICT_KEYS[key.value]
        return ""
    if not isinstance(outer, ast.Call):
        return ""
    table = _CORE_CONTEXT.get(_signal_or_call_name(outer.func))
    if not table:
        return ""
    if "*" in table:
        return table["*"]
    for kw in outer.keywords:
        if kw is child or kw.value is child:
            return table.get(kw.arg or "", "")
    for i, arg in enumerate(outer.args):
        if arg is child:
            return table.get(i, "")
    return ""


_SKIP_FILES = frozenset({"ui/i18n.py", "ui/demo_shell.py", "ui/demo_overlay.py", "core/text.py"})


def _source_files() -> list[Path]:
    """Every module of ``src/voxling`` that can hold marked text."""
    return sorted(p for p in SRC_DIR.rglob("*.py")
                  if p.relative_to(SRC_DIR).as_posix() not in _SKIP_FILES and "__pycache__" not in p.parts)


def collect(files: Iterable[Path] | None = None, *, plural_flags: bool = False) -> list[dict]:
    """Every literal passed to ``tr``, ``tr_n`` or ``N_`` (the UI) or to ``N_``,
    ``fmt`` or ``fmt_n`` (``voxling.core.text``, anywhere in ``src/voxling``):
    ``{"text", "where", "note"}``, one entry per distinct text (all the places
    it is used are joined in ``where``)."""
    found: dict[str, dict] = {}
    for path in files or _source_files():
        src = path.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(path))
        in_ui = UI_DIR in path.resolve().parents
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node.func)
            if name not in MARKERS:
                continue
            literals = [a for a in node.args[: MARKERS[name]] if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if not literals:
                continue
            notes: list[str] = []
            outer = parents.get(node)
            while outer is not None and not isinstance(outer, (ast.Call, ast.stmt)):
                outer = parents.get(outer)
            if in_ui and isinstance(outer, ast.Call) and _call_name(outer.func) in _CONTEXT:
                kind = _call_name(outer.func)
                is_tip = any(kw.arg == "tip" and kw.value is node for kw in outer.keywords) or (
                    kind in ("button", "GlassButton", "IconButton") and node in outer.args[1:])
                notes.append("Tooltip." if is_tip and kind != "IconButton" else _CONTEXT[kind])
            elif not in_ui:
                note = _core_note(node, parents)
                if note:
                    notes.append(note)
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                m = _NOTE_RE.search(lines[ln - 1]) if ln - 1 < len(lines) else None
                if m:
                    notes.append(m.group(1))
            if name in ("tr_n", "fmt_n"):
                notes.append("A count: one of two forms (one / many); {n} is the number.")
                if len(literals) == 2:
                    notes.append(f"Singular: {literals[0].value!r}; plural: {literals[1].value!r}.")
            for lit in literals:
                text = lit.value
                fields = sorted({f for _, f, _, _ in _safe_parse(text) if f})
                own = list(notes)
                if fields:
                    own.append("Placeholders " + ", ".join("{" + f + "}" for f in fields)
                               + " are filled in by Voxling: keep them, you may move them.")
                    if not in_ui:
                        own += [_PLACEHOLDER_NOTES[f] for f in fields if f in _PLACEHOLDER_NOTES]
                where = f"{path.resolve().relative_to(ROOT_DIR).as_posix()}:{lit.lineno}"
                entry = found.setdefault(text, {"text": text, "where": [], "note": [], "many": False})
                if name in ("tr_n", "fmt_n") and lit is literals[-1] and len(literals) == 2:
                    entry["many"] = True
                entry["where"].append(where)
                for n in own:
                    if n not in entry["note"]:
                        entry["note"].append(n)
    out = []
    for text in sorted(found, key=lambda t: (found[t]["where"][0].split(":")[0], int(found[t]["where"][0].split(":")[1]))):
        e = found[text]
        item = {"text": text, "where": ", ".join(e["where"])}
        if e["note"]:
            item["note"] = " ".join(e["note"])
        if plural_flags and e["many"]:
            item["plural"] = "many"
        out.append(item)
    return out


def _safe_parse(text: str) -> list:
    try:
        return list(string.Formatter().parse(text))
    except ValueError:
        return []


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=isinstance(data, dict)) + "\n",
                    encoding="utf-8")


def extract(verbose: bool = True) -> dict[str, int]:
    """Rewrite ``locales/strings.json`` from the source and add every missing
    key (empty) to each catalogue; existing translations are never changed.
    Returns how many keys were added per language."""
    entries = collect(plural_flags=True)
    many_sources = [e.pop("plural") and e["text"] for e in entries if "plural" in e]
    _write_json(LOCALES_DIR / "strings.json", entries)
    added: dict[str, int] = {}
    for code in TRANSLATED:
        path = catalogue_path(code)
        try:
            cat = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(cat, dict):
                cat = {}
        except (OSError, ValueError):
            cat = {}
        n = 0
        keys = [e["text"] for e in entries]
        if code == "ar":
            keys += [m + suffix for m in many_sources for suffix in PLURAL_SUFFIXES]
        for key in keys:
            if key not in cat:
                cat[key] = ""
                n += 1
        _write_json(path, cat)
        added[code] = n
    _cache.clear()
    if verbose:
        print(f"{len(entries)} strings in {LOCALES_DIR / 'strings.json'}")
        for code, n in added.items():
            print(f"  {code}: {n} new keys")
    return added


def check(verbose: bool = True) -> dict[str, dict[str, list[str]]]:
    """Per language: keys missing from the catalogue, keys present but not
    translated, and keys no longer used by the source."""
    entries = collect()
    wanted = [e["text"] for e in entries]
    report: dict[str, dict[str, list[str]]] = {}
    for code in TRANSLATED:
        try:
            cat = json.loads(catalogue_path(code).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cat = {}
        optional = {k for k in cat if k.endswith(PLURAL_SUFFIXES)}
        report[code] = {
            "missing": [k for k in wanted if k not in cat],
            "untranslated": [k for k in wanted if k in cat and not str(cat[k]).strip()],
            "unused": sorted(k for k in cat if k not in wanted and k not in optional),
            "broken": [k for k in wanted if cat.get(k) and not _same_fields(k, str(cat[k]))],
        }
    if verbose:
        print(f"{len(wanted)} strings")
        for code, r in report.items():
            print(f"  {code} ({native_name(code)}): {len(wanted) - len(r['missing']) - len(r['untranslated'])} translated, "
                  f"{len(r['untranslated'])} untranslated, {len(r['missing'])} missing, "
                  f"{len(r['broken'])} with broken placeholders, {len(r['unused'])} unused")
    return report


def _same_fields(source: str, translated: str) -> bool:
    a = {f for _, f, _, _ in _safe_parse(source) if f}
    try:
        b = {f for _, f, _, _ in string.Formatter().parse(translated) if f}
    except ValueError:
        return False
    return a == b


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="python -m voxling.ui.i18n", description="Voxling's interface translations.")
    p.add_argument("--extract", action="store_true", help="rewrite strings.json and add new keys to every catalogue")
    p.add_argument("--check", action="store_true", help="report keys missing or untranslated per language")
    p.add_argument("--strict", action="store_true", help="with --check: fail on untranslated keys too")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if args.extract:
        extract()
    if args.check or not args.extract:
        report = check()
        bad = any(r["missing"] or r["broken"] or (args.strict and r["untranslated"]) for r in report.values())
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
