"""Tests for the interface language: lookup and fallback, placeholders,
plurals, the string catalogue, nothing left untranslated in the windows,
switching language without a restart, and right-to-left mirroring.

Everything runs on Qt's offscreen platform against a temporary VOXLING_HOME and
an in-memory secret store, like test_ui_shell. Catalogue tests use a small
fixture catalogue in a temporary folder; the real catalogues are only read.
"""
from __future__ import annotations

import ast
import json
import re
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QWidget,
)

from voxling.core.config import Settings
from voxling.ui import autostart, i18n, motion
from voxling.ui import widgets as W
from voxling.ui.bridge import AppContext, Bridge

UI = Path(i18n.__file__).resolve().parent


class MemSecrets:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str):
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)


@pytest.fixture(scope="session")
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def english(tmp_path, monkeypatch):
    """English to start with, whatever this PC's display language, and English
    again afterwards; a throwaway VOXLING_HOME; no audio, no autostart, no motion."""
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.delenv(i18n.PSEUDO_ENV, raising=False)
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    monkeypatch.setattr(autostart, "set_enabled", lambda enabled, key_path=None: True)
    monkeypatch.setattr(autostart, "is_enabled", lambda key_path=None: False)
    monkeypatch.setattr(W, "mic_status_safe", lambda: (True, "Microphone: Test microphone"))
    monkeypatch.setattr(W, "list_voices_safe", lambda: [("voice-1", "Test voice one")])
    monkeypatch.setattr(W, "open_url", lambda url: True)
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    monkeypatch.setattr(motion, "_preference", "system")
    i18n.set_language("en")
    yield
    i18n.set_language("en")
    i18n.reload()


@pytest.fixture(scope="module", autouse=True)
def tidy(app):
    """Leave nothing behind for the next test file: every window and timer this
    file made is gone before it ends."""
    yield
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent

    for _ in range(3):
        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


@pytest.fixture
def catalogues(tmp_path, monkeypatch):
    """A tiny Spanish and Arabic catalogue (test fixtures, not the real ones)."""
    folder = tmp_path / "locales"
    folder.mkdir()
    (folder / "es.json").write_text(json.dumps({
        "Save": "Guardar",
        "Cancel": "",  # untranslated: falls back to English
        "Press {keys} to end it.": "Pulsa {keys} para terminarla.",
        "Hello {name}.": "Hola {nombre}.",  # broken placeholder: falls back to English
        "{n} second": "{n} segundo",
        "{n} seconds": "{n} segundos",
    }, ensure_ascii=False), encoding="utf-8")
    (folder / "fr.json").write_text(json.dumps({
        "{n} second": "{n} seconde", "{n} seconds": "{n} secondes",
    }, ensure_ascii=False), encoding="utf-8")
    (folder / "ar.json").write_text(json.dumps({
        "{n} second": "ثانية واحدة",
        "{n} seconds": "{n} ثانية",
        "{n} seconds#two": "ثانيتان",
        "{n} seconds#few": "{n} ثوانٍ",
        "{n} seconds#zero": "",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(i18n, "LOCALES_DIR", folder)
    i18n.reload()
    yield folder
    monkeypatch.undo()
    i18n.reload()


@pytest.fixture
def ctx(app):
    settings = Settings(theme="light", onboarded=True, disclosure_accepted=True, motion="off")
    secrets = MemSecrets()
    secrets.set("gemini", "saved-key")
    return AppContext(settings=settings, secrets=secrets, bridge=Bridge())


@pytest.fixture
def keep(app):
    made: list = []
    yield made.append
    for w in made:
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()


def pump(app, n: int = 4) -> None:
    for _ in range(n):
        app.processEvents()


# --------------------------------------------------------------------------- lookup


def test_lookup_uses_the_catalogue_and_falls_back_to_english(catalogues):
    assert i18n.tr("Save") == "Save", "English is the default"
    assert i18n.set_language("es") is True
    assert i18n.current() == "es" and not i18n.is_rtl()
    assert i18n.tr("Save") == "Guardar"
    assert i18n.tr("Cancel") == "Cancel", "an empty translation falls back to English, never to nothing"
    assert i18n.tr("Not in the catalogue") == "Not in the catalogue"
    assert i18n.tr("") == ""
    assert i18n.set_language("es") is False, "the same language again changes nothing"
    i18n.set_language("de")
    assert i18n.current() == "en", "a language Voxling does not speak means English"


def test_placeholders_are_filled_after_lookup(catalogues):
    i18n.set_language("es")
    assert i18n.tr("Press {keys} to end it.", keys="Ctrl+Win") == "Pulsa Ctrl+Win para terminarla."
    assert i18n.tr("Hello {name}.", name="Lina") == "Hello Lina.", "a broken translation falls back to English"
    assert i18n.tr("{text} and {one}", text="a", one="b") == "a and b", "any placeholder name works"
    assert i18n.tr("Braces {stay} as they are") == "Braces {stay} as they are", "no arguments: nothing is formatted"


def test_plurals_follow_each_language(catalogues):
    assert [i18n.tr_n("{n} second", "{n} seconds", n) for n in (0, 1, 2)] == ["0 seconds", "1 second", "2 seconds"]
    i18n.set_language("es")
    assert [i18n.tr_n("{n} second", "{n} seconds", n) for n in (0, 1, 5)] == ["0 segundos", "1 segundo", "5 segundos"]
    i18n.set_language("fr")
    assert [i18n.tr_n("{n} second", "{n} seconds", n) for n in (0, 1, 2)] == ["0 seconde", "1 seconde", "2 secondes"]
    i18n.set_language("ar")
    got = [i18n.tr_n("{n} second", "{n} seconds", n) for n in (0, 1, 2, 3, 11, 100)]
    # zero is empty in the fixture: it falls back to the plural; 11 has no "#many": the plural too
    assert got == ["0 ثانية", "ثانية واحدة", "ثانيتان", "3 ثوانٍ", "11 ثانية", "100 ثانية"]
    assert [i18n.plural_category(n, "ar") for n in (0, 1, 2, 7, 15, 102)] == ["zero", "one", "two", "few", "many", "other"]


def test_messages_from_outside_the_ui_are_translated_whole(catalogues):
    from voxling.core.text import N_, fmt, fmt_n, join, marked

    (catalogues / "es.json").write_text(json.dumps({
        "Could not reach {service}.": "No se pudo conectar con {service}.",
        "OpenAI-compatible server": "servidor compatible con OpenAI",
        "Check your internet connection.": "Revisa tu conexión a internet.",
        "Ended after {span} of quiet.": "Terminó tras {span} de silencio.",
        "{n} second": "{n} segundo", "{n} seconds": "{n} segundos",
    }, ensure_ascii=False), encoding="utf-8")
    i18n.reload()
    message = fmt("Could not reach {service}.", service=marked(N_("OpenAI-compatible server")))
    plain = fmt("Could not reach {service}.", service="Ollama")
    pair = join(message, N_("Check your internet connection."))
    quiet = fmt("Ended after {span} of quiet.", span=fmt_n("{n} second", "{n} seconds", 45))
    assert message == "Could not reach OpenAI-compatible server." and isinstance(message, str)
    assert i18n.tr(message) is message, "English: the very same text"
    i18n.set_language("es")
    assert i18n.tr(message) == "No se pudo conectar con servidor compatible con OpenAI."
    assert i18n.tr(plain) == "No se pudo conectar con Ollama.", "other values are shown as they are"
    assert i18n.tr(str(plain)) == "No se pudo conectar con Ollama.", "found again after a str signal dropped its type"
    assert i18n.tr(str(pair)) == "No se pudo conectar con servidor compatible con OpenAI. Revisa tu conexión a internet."
    assert i18n.tr(quiet) == "Terminó tras 45 segundos de silencio."
    assert i18n.tr("Could not reach Groq.") == "Could not reach Groq.", "never made by fmt: left alone"


def test_resolve_follows_windows_and_never_offers_pseudo(monkeypatch):
    assert i18n.resolve("fr") == "fr" and i18n.resolve("ar") == "ar"
    assert i18n.resolve("xx-YY") == "en" and i18n.resolve("") == "en"
    monkeypatch.setattr(i18n, "system_language", lambda: "nl")
    assert i18n.resolve("system") == "nl"
    assert [code for code, _ in i18n.available()] == ["en", "ar", "es", "fr", "nl"]
    assert dict(i18n.available()) == {"en": "English", "ar": "العربية", "es": "Español", "fr": "Français",
                                      "nl": "Nederlands"}
    monkeypatch.setenv(i18n.PSEUDO_ENV, "1")
    assert i18n.resolve("fr") == "xx"
    monkeypatch.setenv(i18n.PSEUDO_ENV, "rtl")
    assert i18n.resolve("system") == "xx-rtl"


def test_apply_settings_sets_the_language_and_signals(app):
    seen: list[str] = []
    i18n.languageChanged.connect(seen.append)
    try:
        assert i18n.apply_settings(Settings(ui_language="nl")) is True
        assert i18n.current() == "nl" and seen == ["nl"]
        assert i18n.apply_settings(Settings(ui_language="nl")) is False and seen == ["nl"]
        i18n.apply_settings(Settings())  # "system" -> English on this test's Windows
        assert i18n.current() == "en" and seen == ["nl", "en"]
    finally:
        i18n.languageChanged.disconnect(seen.append)


def test_pseudo_language_is_longer_bracketed_and_keeps_placeholders():
    i18n.set_language("xx")
    out = i18n.tr("Press {keys} to start talking.", keys="Ctrl+Win")
    assert i18n.has_pseudo_marker(out) and "Ctrl+Win" in out
    assert len(out) >= len("Press Ctrl+Win to start talking.") * 1.3
    assert not i18n.has_pseudo_marker("Press Ctrl+Win to start talking.")
    assert i18n.has_pseudo_marker(i18n.tr_n("{n} run", "{n} runs", 3)) and "3" in i18n.tr_n("{n} run", "{n} runs", 3)
    i18n.set_language("xx-rtl")
    assert i18n.is_rtl() and i18n.tr("Save").startswith("‏")


# --------------------------------------------------------------------------- the catalogue


SRC = UI.parent  # src/voxling: text outside the UI is marked with voxling.core.text (N_, fmt, fmt_n)
_MARKED = {"tr": 1, "tr_n": 2, "N_": 1, "fmt": 1, "fmt_n": 2}  # marker -> how many leading arguments are text


def _tr_calls():
    """(file, line, function, first argument node) of every tr/tr_n/N_ call in the UI and every
    N_/fmt/fmt_n call in the rest of src/voxling."""
    skip = {"ui/i18n.py", "ui/demo_shell.py", "ui/demo_overlay.py", "core/text.py"}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel in skip:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
                if name in _MARKED:
                    yield rel, node.lineno, name, node


def test_every_wrapped_string_is_in_strings_json_and_every_catalogue():
    entries = json.loads((i18n.LOCALES_DIR / "strings.json").read_text(encoding="utf-8"))
    listed = {e["text"] for e in entries}
    assert all(set(e) <= {"text", "where", "note"} and e["where"] for e in entries)
    # an independent scan of the source: every literal passed to tr/tr_n/N_
    source_texts: set[str] = set()
    for fname, line, name, node in _tr_calls():
        for arg in node.args[: _MARKED[name]]:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                source_texts.add(arg.value)
    missing = sorted(source_texts - listed)
    assert not missing, f"run `python -m voxling.ui.i18n --extract`: {missing[:10]}"
    assert not sorted(listed - source_texts), "strings.json lists text the source no longer uses"
    assert len(listed) > 400
    for code in i18n.TRANSLATED:
        cat = json.loads(i18n.catalogue_path(code).read_text(encoding="utf-8"))
        assert isinstance(cat, dict) and all(isinstance(v, str) for v in cat.values())
        assert not sorted(listed - set(cat)), f"{code}.json is missing keys: run --extract"
        raw = i18n.catalogue_path(code).read_text(encoding="utf-8")
        assert raw == json.dumps(cat, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "sorted, UTF-8, readable"
    report = i18n.check(verbose=False)
    assert all(not r["missing"] and not r["broken"] for r in report.values())


def test_translated_text_is_never_built_from_pieces():
    """tr() gets a literal (or text from elsewhere), never an f-string or a
    sum, so every sentence reaches translators whole."""
    bad = []
    for fname, line, name, node in _tr_calls():
        for arg in node.args[: _MARKED[name]]:
            if isinstance(arg, (ast.JoinedStr, ast.BinOp)):
                bad.append(f"{fname}:{line}")
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and re.search(r"\{\}|\{\d+\}", arg.value):
                bad.append(f"{fname}:{line} (positional placeholder)")
    assert not bad, bad


def test_arabic_catalogue_offers_the_extra_plural_forms():
    cat = json.loads(i18n.catalogue_path("ar").read_text(encoding="utf-8"))
    plurals = [node.args[1].value for _, _, name, node in _tr_calls()
               if name in ("tr_n", "fmt_n") and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)]
    assert plurals
    for many in plurals:
        assert all(many + suffix in cat for suffix in i18n.PLURAL_SUFFIXES)


# --------------------------------------------------------------------------- nothing left in English


def _sample_runs() -> None:
    from voxling.core.config import runs_dir

    now = time.time()
    rows = [{"kind": "start", "t": now - 60, "title": "Open my Downloads folder", "mode": "background"},
            {"kind": "step", "t": now - 58, "text": "Not a catalogue sentence", "ok": True},
            {"kind": "end", "t": now - 50, "state": "done", "summary": "", "duration_s": 10}]
    (runs_dir() / "20261216-120000-00000001.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _visible_texts(root: QWidget) -> list[tuple[str, str, str]]:
    out = []
    for w in [root, *root.findChildren(QWidget)]:
        found: list[tuple[str, str]] = []
        if isinstance(w, (QLabel, QAbstractButton)):
            found.append(("text", w.text()))
        if isinstance(w, (QLineEdit, QPlainTextEdit)):
            found.append(("placeholder", w.placeholderText()))
        if isinstance(w, W.ElidedLabel):
            found.append(("text", w.text()))
        if isinstance(w, QComboBox):
            found += [("item", w.itemText(i)) for i in range(w.count())]
        found += [("tooltip", w.toolTip()), ("accessible name", w.accessibleName()),
                  ("accessible description", w.accessibleDescription())]
        if w.isWindow():
            found.append(("title", w.windowTitle()))
        out += [(type(w).__name__, kind, text) for kind, text in found if text and text.strip()]
    return out


def _is_value(text: str) -> bool:
    """Words that are not the interface's: the brand, names, numbers, ids."""
    t = text.strip()
    names = {"Voxling", "MIT"} | {name for _, name in i18n.available()}
    names |= {info.label for info in W.catalog()} | set(W.PROVIDER_LABELS.values())  # product names
    from voxling.connections.catalog import CLI_PRESETS, CURATED

    names |= {s.name for s in CURATED if s.name != "Jira and Confluence"}  # apps Voxling connects to
    names |= {p.name for p in CLI_PRESETS if p.name != "ChatGPT (Codex)"}  # command-line apps it asks
    return (t in names or re.fullmatch(r"[\d\s:.,%+×/-]+", t) is not None
            or re.fullmatch(r"<? ?\$[\d,.]+", t) is not None  # amounts of money, such as $0.04
            or re.match(r"https?://", t) is not None
            or re.fullmatch(r"(?:[A-Za-z]:\\|/Users/)[^\n]*", t) is not None  # a folder, such as where new files are saved
            or re.fullmatch(r"[a-z0-9][a-z0-9.\-]*", t) is not None  # model ids
            or t.startswith("Test voice") or t == "Open my Downloads folder")  # system voices, the user's request


def test_no_user_visible_string_is_left_unwrapped(app, ctx, keep):
    from voxling.ui.history import HistoryWindow
    from voxling.ui.onboarding import Onboarding
    from voxling.ui.panel import Panel
    from voxling.ui.settings import SettingsWindow

    _sample_runs()
    i18n.set_language("xx")
    history = HistoryWindow(ctx)
    history.reload()
    windows = {"panel": Panel(ctx), "settings": SettingsWindow(ctx), "setup": Onboarding(ctx), "history": history}
    for w in windows.values():
        keep(w)
    pump(app)
    left = [(name, *item) for name, w in windows.items() for item in _visible_texts(w)
            if not i18n.has_pseudo_marker(item[2]) and not _is_value(item[2])]
    assert not left, "\n".join(map(str, left[:20]))
    assert all(i18n.has_pseudo_marker(w.windowTitle()) for w in windows.values())


# --------------------------------------------------------------------------- switching language


def test_switching_language_rebuilds_windows_and_the_tray_menu(app, ctx, keep):
    from voxling.ui.tray import Tray

    tray = Tray(ctx)
    tray.start()
    tray.show_settings("general")
    pump(app)
    old_settings, old_panel, old_menu = tray.settings_window, tray.panel, tray.menu
    keep(old_settings)
    page = old_settings.page()
    assert [a.text() for a in tray.menu.actions()][-1] == "Quit Voxling"
    assert ctx.settings.ui_language == "system" and old_settings.ui_language.data() == "system"

    # the Language row: pick the long pseudo-language (as a user picks Français)
    ctx.settings.ui_language = "xx"
    ctx.bridge.settingsSaved.emit()
    pump(app, 8)  # the rebuild is scheduled after the handler returns
    assert i18n.current() == "xx"
    assert tray.menu is not old_menu and tray.panel is not old_panel and tray.settings_window is not old_settings
    keep(tray.settings_window)
    keep(tray.panel)
    labels = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
    assert labels and all(i18n.has_pseudo_marker(t) for t in labels), labels
    assert i18n.has_pseudo_marker(tray.tooltip())
    assert tray.settings_window.page() == page, "the window opens again on the same page"
    assert i18n.has_pseudo_marker(tray.settings_window.windowTitle())
    assert tray.settings_window.ui_language.data() == "xx" or ctx.settings.ui_language == "xx"

    ctx.settings.ui_language = "en"
    ctx.bridge.settingsSaved.emit()
    pump(app, 8)
    keep(tray.settings_window)
    keep(tray.panel)
    assert i18n.current() == "en"
    assert [a.text() for a in tray.menu.actions() if not a.isSeparator()][-1] == "Quit Voxling"
    assert tray.settings_window.windowTitle() == "Voxling settings"
    tray.stop()


def test_settings_and_setup_have_a_language_row(app, ctx, keep):
    from voxling.ui.onboarding import Onboarding
    from voxling.ui.settings import SettingsWindow

    win = SettingsWindow(ctx)
    keep(win)
    combo = win.ui_language
    items = [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]
    assert items[0] == ("system", "Follow Windows")
    assert items[1:] == i18n.available(), "each language is named in its own language"
    # Setup asks first, with one card per language, each named in its own language.
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.step_name() == "language"
    cards = [(code, card.title) for code, card in ob.language_cards.items()]
    assert cards[0] == ("system", "Follow Windows")
    assert cards[1:] == i18n.available()
    assert ob.language_cards["ar"].description == "Arabic", "and named in the current language under it"
    assert ob.language_cards["en"].description == "", "not twice where both are the same"


# --------------------------------------------------------------------------- right to left


def _x_in(window: QWidget, widget: QWidget) -> float:
    return widget.mapTo(window, QPoint(0, 0)).x() + widget.width() / 2


@pytest.mark.parametrize("lang", ["xx-rtl", "ar"])
def test_right_to_left_mirrors_the_header_and_the_segmented_control(app, ctx, keep, lang):
    from voxling.ui.settings import SettingsWindow

    ltr = SettingsWindow(ctx)
    keep(ltr)
    W.settle_layouts(ltr)
    pump(app)
    assert QGuiApplication.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert _x_in(ltr, ltr.close_button) > ltr.width() / 2, "left to right: caption buttons on the right"

    i18n.set_language(lang)
    assert QGuiApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft
    rtl = SettingsWindow(ctx)
    keep(rtl)
    W.settle_layouts(rtl)
    pump(app)
    assert rtl.isRightToLeft()
    assert _x_in(rtl, rtl.close_button) < rtl.width() / 2, "right to left: caption buttons on the left"
    assert _x_in(rtl, rtl.close_button) < _x_in(rtl, rtl.minimise_button)
    assert _x_in(rtl, rtl.nav) > rtl.width() / 2, "the rail of pages moves to the right"

    seg = W.Segmented([("a", "One"), ("b", "Two"), ("c", "Three")], "a")
    keep(seg)
    seg.resize(300, 36)
    assert seg.isRightToLeft()
    assert seg._index_at(290) == 0 and seg._index_at(10) == 2, "the first option is on the right"
    assert seg._seg_rect(0).center().x() > seg._seg_rect(2).center().x()

    toggle = W.Toggle(True)
    keep(toggle)
    assert toggle.isRightToLeft()

    i18n.set_language("en")
    assert QGuiApplication.layoutDirection() == Qt.LayoutDirection.LeftToRight
    seg2 = W.Segmented([("a", "One"), ("b", "Two")], "a")
    keep(seg2)
    seg2.resize(200, 36)
    assert seg2._index_at(10) == 0


def test_arabic_uses_a_font_with_arabic_letters(app):
    from voxling.ui import theme

    i18n.set_language("ar")
    assert theme.font(10).family() in theme.ARABIC_FAMILIES
    i18n.set_language("en")
    fams = theme.font(10).families()
    assert any(f in fams for f in ("Segoe UI", "Tahoma")), "Arabic text in an English interface still has glyphs"
