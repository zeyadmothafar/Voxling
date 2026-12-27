"""Tests for the shell UI: tray, ask panel, setup, settings, history, the
glass vocabulary, shared widgets and autostart.

Everything runs on Qt's offscreen platform against a temporary VOXLING_HOME and
an in-memory secret store. No tray icon is shown, nothing is spoken, and the
real settings file and the real Run key are never touched. Animation is off
unless a test turns it on, so every change lands in one step.
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from dataclasses import asdict, fields

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QRadioButton,
    QScrollBar,
    QSlider,
    QSpinBox,
    QToolButton,
    QWidget,
)

from voxling.core.config import Settings
from voxling.ui import autostart, glass, motion, theme
from voxling.ui import shell_glass as SG
from voxling.ui import shell_live as L
from voxling.ui import widgets as W
from voxling.ui.bridge import LIVE_STATES, AppContext, Bridge
from voxling.ui.history import HistoryWindow, steps_from_rows, when_text
from voxling.ui.onboarding import (
    ACTING_STEP,
    DISCLOSURE_STEP,
    MODEL_STEP,
    STEP_NAMES,
    TRY_STEP,
    VOICE_STEP,
    WELCOME_STEP,
    Onboarding,
)
from voxling.ui.panel import (
    EXAMPLES,
    ORB_CLEARANCE,
    SHADOW,
    Panel,
    orb_point,
    panel_origin,
    settings_action,
    taskbar_edge,
)
from voxling.ui.settings import PAGES, POINTER_ASSISTIVE, SettingsWindow
from voxling.ui.tray import Tray

SECRET = "sk-test-THIS-IS-A-SECRET-0123456789"
REAL_OPEN_URL = W.open_url  # the autouse fixture below replaces the module attribute
REAL_SET_ENABLED, REAL_IS_ENABLED = autostart.set_enabled, autostart.is_enabled


class MemSecrets:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)


class Spy:
    """Records every emission of a signal."""

    def __init__(self, signal) -> None:
        self.calls: list[tuple] = []
        signal.connect(lambda *args: self.calls.append(args))

    def __len__(self) -> int:
        return len(self.calls)

    @property
    def last(self) -> tuple:
        return self.calls[-1]


@pytest.fixture(scope="session")
def app():
    # The offscreen platform is asked for on the command line, not through
    # QT_QPA_PLATFORM: an environment variable would leak into every program
    # other tests start (the UI Automation tests launch a real window).
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A throwaway VOXLING_HOME, and an autostart that only remembers."""
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    state = {"on": False, "calls": []}

    def fake_set(enabled: bool, key_path=None) -> bool:
        state["calls"].append(bool(enabled))
        state["on"] = bool(enabled)
        return True

    monkeypatch.setattr(autostart, "set_enabled", fake_set)
    monkeypatch.setattr(autostart, "is_enabled", lambda key_path=None: state["on"])
    # No audio in these tests: looking for a microphone starts PortAudio, which also
    # puts COM on this thread in a mode the voice tests' Windows voices cannot share.
    monkeypatch.setattr(W, "mic_status_safe", lambda: (True, "Microphone: Test microphone"))
    monkeypatch.setattr(W, "list_voices_safe", lambda: [("voice-1", "Test voice one"), ("voice-2", "Test voice two")])
    monkeypatch.setattr(W, "open_url", lambda url: state["calls"].append(url) or True)
    monkeypatch.setattr(W, "open_folder", lambda path: state["calls"].append(str(path)) or True)
    # Animation follows Windows by default; in these tests Windows says no, so every
    # change lands in one step. Tests about motion turn it on themselves.
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    monkeypatch.setattr(motion, "_preference", "system")
    return state


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """These tests read English: "Follow Windows" means English here whatever
    this PC's display language is, and no test leaves another language behind."""
    from voxling.ui import i18n

    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    monkeypatch.delenv(i18n.PSEUDO_ENV, raising=False)
    i18n.set_language("en")
    yield
    i18n.set_language("en")


# These tests walk the Claude key flow. The shipped default is Gemini (see
# test_the_shipped_default_is_gemini), so they name Claude explicitly.
CLAUDE = "anthropic:claude-opus-5-5"


@pytest.fixture
def ctx(app):
    registered: list[int] = []
    settings = Settings(theme="light", onboarded=True, disclosure_accepted=True, provider=CLAUDE)
    secrets = MemSecrets()
    secrets.set("anthropic", "saved-key")
    c = AppContext(settings=settings, secrets=secrets, bridge=Bridge(), register_window=registered.append)
    c.registered = registered  # type: ignore[attr-defined]
    return c


@pytest.fixture
def keep(app):
    """Close and delete every window a test made."""
    made: list = []
    yield made.append
    for w in made:
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()


def pump(app, n: int = 3) -> None:
    for _ in range(n):
        app.processEvents()


def is_shown(widget) -> bool:
    """Not explicitly hidden (windows in these tests are usually not shown at all)."""
    return not widget.isHidden()


def task(state: str = "running", steps=None, **extra) -> dict:
    base = {"id": "t-1", "title": "Open my Downloads folder", "mode": "background", "state": state,
            "steps": steps or [], "summary": "", "started": time.time() - 5}
    base.update(extra)
    return base


# --------------------------------------------------------------------------- rendering


def pane_color(widget, image, dpr: float) -> QColor:
    """The glass just inside the pane's left edge, half way down (away from text)."""
    pane = widget.pane_rect()
    return image.pixelColor(int((pane.left() + 8) * dpr), int(pane.center().y() * dpr))


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_every_window_renders_in_both_themes(app, ctx, keep, theme_name):
    ctx.settings.theme = theme_name
    light = theme_name == "light"

    def looks_right(widget, image, dpr: float) -> None:
        assert not image.isNull()
        assert image.pixelColor(0, 0).alpha() == 0, "outside the pane and its shadow the window is clear"
        c = pane_color(widget, image, dpr)
        assert c.alpha() >= 250, "the pane is glass, painted (frosted here: there is no screen behind it)"
        assert (c.lightnessF() > 0.8) if light else (c.lightnessF() < 0.25), c.name()

    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.taskChanged.emit(task(steps=[{"text": "Click “Sort”", "state": "running", "detail": ""}]))
    ctx.bridge.notice.emit("warn", "Something needs a look.", "Open Settings > Your key.")
    panel.fit_now()
    image = W.render(panel, 1.25).toImage()
    assert image.width() > 500
    looks_right(panel, image, 1.25)

    ob = Onboarding(ctx)
    keep(ob)
    for i in range(len(STEP_NAMES)):
        ob._show_step(i)
        looks_right(ob, W.render(ob, 1.0).toImage(), 1.0)

    win = SettingsWindow(ctx)
    keep(win)
    for key, _title in PAGES:
        win.open_page(key)
        assert win.page() == key
        looks_right(win, W.render(win, 1.0).toImage(), 1.0)

    hist = HistoryWindow(ctx)
    keep(hist)
    looks_right(hist, W.render(hist, 1.25).toImage(), 1.25)


def test_windows_register_themselves(app, ctx, keep):
    for cls in (Panel, Onboarding, SettingsWindow, HistoryWindow):
        keep(cls(ctx))
    assert len(ctx.registered) == 4 and all(isinstance(h, int) for h in ctx.registered)


def test_theme_follows_settings_changed(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    assert W.pal().name == "light"
    ctx.settings.theme = "dark"
    ctx.bridge.settingsChanged.emit()
    assert W.pal().name == "dark" and win.backdrop.dark is True
    assert pane_color(win, W.render(win).toImage(), 1.0).lightnessF() < 0.25


def test_icons_are_drawn_for_every_state(app):
    for state in W.TRAY_STATES:
        pm = W.tray_icon(state, 2).pixmap(16, 16)
        assert not pm.isNull()
        img = pm.toImage()
        assert img.pixelColor(8, 3).alpha() > 200, state
    assert not W.app_icon().pixmap(256, 256).isNull()
    # a different picture per state
    idle = W.tray_icon("idle").pixmap(32, 32).toImage()
    assert idle != W.tray_icon("error").pixmap(32, 32).toImage()
    assert idle != W.tray_icon("listening").pixmap(32, 32).toImage()


# --------------------------------------------------------------------------- panel: asking


def test_enter_submits_and_shift_enter_adds_a_line(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    submitted = Spy(ctx.bridge.submitRequested)

    QTest.keyClicks(panel.edit, "open notepad")
    assert panel.send.isEnabled()
    QTest.keyClick(panel.edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert len(submitted) == 0
    assert panel.edit.text() == "open notepad\n"
    QTest.keyClicks(panel.edit, "and type hello")
    QTest.keyClick(panel.edit, Qt.Key.Key_Return)
    assert submitted.calls == [("open notepad\nand type hello",)]
    assert panel.edit.text() == ""
    assert not panel.send.isEnabled()

    QTest.keyClicks(panel.edit, "   ")
    QTest.keyClick(panel.edit, Qt.Key.Key_Return)
    assert len(submitted) == 1, "blank text is not a request"

    panel.set_text("sort by date")
    panel.send.click()
    assert submitted.last == ("sort by date",)


def test_up_arrow_recalls_recent_requests(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    for text in ("first request", "second request"):
        panel.submit(text)
    QTest.keyClicks(panel.edit, "a draft")
    QTest.keyClick(panel.edit, Qt.Key.Key_Up)
    assert panel.edit.text() == "second request"
    QTest.keyClick(panel.edit, Qt.Key.Key_Up)
    assert panel.edit.text() == "first request"
    QTest.keyClick(panel.edit, Qt.Key.Key_Up)
    assert panel.edit.text() == "first request"
    QTest.keyClick(panel.edit, Qt.Key.Key_Down)
    assert panel.edit.text() == "second request"
    QTest.keyClick(panel.edit, Qt.Key.Key_Down)
    assert panel.edit.text() == "a draft"


def test_ask_field_grows_and_handles_right_to_left_text(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    panel.fit_now()
    one_line = panel.edit.height()
    panel.set_text("word " * 60)
    panel.fit_now()
    assert panel.edit.height() > one_line * 2
    assert panel.edit.visual_lines() > 4 and panel.edit.height() < one_line * 5, "stops growing after a few lines"
    panel.set_text("افتح مجلد التنزيلات")
    assert panel.edit.document().defaultTextOption().textDirection() == Qt.LayoutDirection.LayoutDirectionAuto
    assert panel.edit.document().firstBlock().textDirection() == Qt.LayoutDirection.RightToLeft
    panel.set_text("open downloads")
    assert panel.edit.document().firstBlock().textDirection() == Qt.LayoutDirection.LeftToRight


def test_examples_fill_the_field_without_sending(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    submitted = Spy(ctx.bridge.submitRequested)
    assert is_shown(panel.examples) and len(panel.example_buttons) == 3
    panel.example_buttons[1].click()
    assert panel.edit.text() == EXAMPLES[1]
    assert len(submitted) == 0


def test_hint_shows_the_real_talk_shortcut(app, ctx, keep, monkeypatch):
    monkeypatch.setattr(W, "stt_status_safe", lambda settings, secrets: (True, "Voice uses your OpenAI key."))
    ctx.settings.hotkey_talk = "ctrl+alt+f9"
    panel = Panel(ctx)
    keep(panel)
    assert "Ctrl+Alt+F9 starts and ends a conversation" in panel.hint.text(), "live: the shortcut starts talking"
    assert panel.live.keys == ["Ctrl", "Alt", "F9"]
    ctx.settings.interaction = "push"
    ctx.bridge.settingsChanged.emit()
    assert "Hold Ctrl+Alt+F9 to talk" in panel.hint.text()
    assert panel.voice_link.isHidden()
    ctx.settings.hotkey_talk = "ctrl+win"
    ctx.bridge.settingsChanged.emit()
    assert "Hold Ctrl+Win to talk" in panel.hint.text()

    monkeypatch.setattr(W, "stt_status_safe", lambda settings, secrets: (False, "Voice needs a key."))
    ctx.bridge.settingsChanged.emit()
    assert "not set up" in panel.hint.text() and is_shown(panel.voice_link)
    opened = Spy(ctx.bridge.showSettingsRequested)
    panel.voice_link.click()
    assert opened.last == ("voice",)


# --------------------------------------------------------------------------- panel: voice


def test_mic_button_is_press_and_hold_and_shows_the_level(app, ctx, keep):
    ctx.settings.interaction = "push"
    panel = Panel(ctx)
    keep(panel)
    assert is_shown(panel.mic) and panel.live.isHidden(), "hold to talk replaces the live button"
    assert panel.mic.text_now() == "Hold to talk"
    pressed, released = Spy(ctx.bridge.talkPressed), Spy(ctx.bridge.talkReleased)

    QTest.mousePress(panel.mic, Qt.MouseButton.LeftButton)
    assert len(pressed) == 1 and len(released) == 0
    assert panel.mic.is_listening() and panel.state_text() == "Listening"
    assert panel.mic.text_now().startswith("Listening")
    ctx.bridge.micLevel.emit(0.8)
    assert panel.mic.level() > 0.5
    ctx.bridge.transcript.emit("open my down", False)
    assert panel.hint.text() == "open my down"
    QTest.mouseRelease(panel.mic, Qt.MouseButton.LeftButton)
    assert len(released) == 1
    assert not panel.mic.is_listening()

    ctx.bridge.transcript.emit("Open my downloads", True)
    assert "Open my downloads" in panel.hint.text()

    # the keyboard works too, and key repeat does not restart it
    QTest.keyPress(panel.mic, Qt.Key.Key_Space)
    app.sendEvent(panel.mic, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ", True))
    assert len(pressed) == 2
    QTest.keyRelease(panel.mic, Qt.Key.Key_Space)
    assert len(released) == 2


def test_hotkey_listening_is_reflected_without_touching_the_button(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.companionState.emit("listening", "Listening")
    assert panel.mic.is_listening() and is_shown(panel.level_bars)
    ctx.bridge.micLevel.emit(0.6)
    assert panel.mic.level() > 0.3
    ctx.bridge.companionState.emit("thinking", "Thinking")
    assert not panel.mic.is_listening() and panel.level_bars.isHidden()
    assert panel.state_text() == "Thinking"


# --------------------------------------------------------------------------- panel: mode


def test_mode_switch_emits_and_follows(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    selected = Spy(ctx.bridge.modeSelected)
    assert panel.mode.values() == ["dry-run", "background", "drive", "guide"]
    assert panel.mode.value() == "background"
    assert panel.mode_help.text() == "In the background: works inside the app and leaves your mouse alone. If a step needs the mouse, Voxling asks first."
    # nothing to choose before the first conversation: the choice waits, closed, under "How Voxling works"
    assert panel.mode_box.isHidden() and panel.mode_toggle.value_text == "In the background"
    panel.mode_toggle.click()
    assert is_shown(panel.mode_box)
    assert [c.title for c in panel.mode.cards.values()] == ["Practice", "In the background", "Use my mouse",
                                                             "Show me how"]

    panel.mode.set_value("guide", emit=True)
    assert selected.calls == [("guide",)]
    assert panel.mode_help.text() == "Show me how: points and explains; you do the clicking."
    assert panel.mode_toggle.value_text == "Show me how"

    ctx.bridge.modeChanged.emit("dry-run")
    assert panel.mode.value() == "dry-run" and panel.current_mode() == "dry-run"
    assert panel.mode_help.text() == "Practice: Voxling shows what it would do and changes nothing."
    assert len(selected) == 1, "following the controller does not echo back"
    panel.mode.cards["guide"].click()
    assert selected.last == ("guide",)
    ctx.bridge.modeChanged.emit("dry-run")

    # arrow keys move the choice
    QTest.keyClick(panel.mode, Qt.Key.Key_Right)
    assert selected.last == ("background",)


def test_first_drive_asks_for_consent_once(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    selected, saved = Spy(ctx.bridge.modeSelected), Spy(ctx.bridge.settingsSaved)
    assert panel.consent.isHidden()

    panel.mode.set_value("drive", emit=True)
    assert is_shown(panel.consent)
    assert panel.mode.value() == "background", "nothing changes until the user agrees"
    assert len(selected) == 0 and ctx.settings.drive_allowed is False

    panel.consent_deny.click()
    assert panel.consent.isHidden() and ctx.settings.drive_allowed is False and len(selected) == 0

    assert panel.request_mode("drive") is False
    panel.consent_allow.click()
    assert ctx.settings.drive_allowed is True
    assert len(saved) == 1
    assert selected.calls == [("drive",)]
    assert panel.mode.value() == "drive" and panel.consent.isHidden()
    assert panel.mode_help.text().startswith("Use my mouse: moves your mouse and types like a person.")
    assert panel.consent_allow.text() == "Let Voxling use my mouse"

    panel.mode.set_value("background", emit=True)
    assert panel.request_mode("drive") is True, "the question is asked only once"
    assert panel.consent.isHidden()


# --------------------------------------------------------------------------- panel: task, notices, footer


def test_task_sequence_updates_the_step_list_and_stop_emits(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    stopped = Spy(ctx.bridge.stopRequested)
    card = panel.task_card
    assert card.isHidden()

    ctx.bridge.taskChanged.emit(task())
    assert is_shown(card) and panel.examples.isHidden()
    assert card.title.text() == "Open my Downloads folder"
    assert card.steps.states() == [] and "Thinking" in card.status.text()
    assert is_shown(card._stop_row) and card.dismiss.isHidden()

    steps = [{"text": "Open “Downloads”", "state": "running", "detail": ""}]
    ctx.bridge.taskChanged.emit(task(steps=steps))
    assert card.steps.states() == ["running"]
    assert "Working" in card.status.text() and "In the background" in card.status.text()

    steps = [{"text": "Open “Downloads”", "state": "ok", "detail": ""},
             {"text": "Click “Sort”", "state": "failed", "detail": "The button was not there."},
             {"text": "Click “Date”", "state": "running", "detail": ""},
             {"text": "Check the order", "state": "pending", "detail": ""},
             {"text": "Close the menu", "state": "skipped", "detail": ""}]
    ctx.bridge.taskChanged.emit(task(steps=steps))
    assert card.steps.states() == ["ok", "failed", "running", "pending", "skipped"]
    assert card.steps.texts()[1] == "Click “Sort”"
    failed_row = card.steps.rows[1]
    assert failed_row.detail.text() == "The button was not there." and is_shown(failed_row.detail)
    assert card.steps.rows[0].detail.isHidden()
    assert card.steps.running_row() is card.steps.rows[2]

    card.stop.click()
    assert len(stopped) == 1

    ctx.bridge.taskChanged.emit(task("waiting", steps=steps))
    assert "Waiting for you" in card.status.text() and is_shown(card._stop_row)

    done = [dict(s, state="ok", detail="") for s in steps]
    ctx.bridge.taskChanged.emit(task("done", steps=done, summary="Downloads is sorted by date."))
    assert card.steps.states() == ["ok"] * 5
    assert card._stop_row.isHidden() and is_shown(card.dismiss)
    assert card.summary.text() == "Downloads is sorted by date." and is_shown(card.summary)
    assert card.status.text().startswith("Done in")
    assert is_shown(card.esc_tip) and "Esc twice" in card.esc_tip.text()

    card.dismiss.click()
    assert card.isHidden() and is_shown(panel.examples)


def test_long_step_lists_scroll_inside_a_bounded_panel(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    steps = [{"text": f"Step number {i} with a fairly long description of what it does", "state": "ok", "detail": ""}
             for i in range(40)]
    ctx.bridge.taskChanged.emit(task(steps=steps))
    panel.fit_now()
    assert panel.task_card.scroll.height() <= 208
    assert panel.height() < 1000


def test_esc_reminder_shows_only_the_first_few_times(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    shown = []
    for i in range(5):
        ctx.bridge.taskChanged.emit(task("running", id=f"t-{i}"))
        ctx.bridge.taskChanged.emit(task("done", id=f"t-{i}", summary="Done."))
        shown.append(is_shown(panel.task_card.esc_tip))
    assert shown == [True, True, True, False, False]
    assert W.load_ui_state()["esc_tips"] == 3
    again = Panel(ctx)  # a new session remembers
    keep(again)
    ctx.bridge.taskChanged.emit(task("done", id="t-9", summary="Done."))
    assert again.task_card.esc_tip.isHidden()


def test_notice_shows_its_hint_and_a_settings_button(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    opened = Spy(ctx.bridge.showSettingsRequested)
    ctx.bridge.notice.emit("error", "The key was rejected.", "Check it in Settings > Your key.")
    (notice,) = panel.notices()
    assert notice.level == "error" and notice.message_label.text() == "The key was rejected."
    assert notice.hint_label.text() == "Check it in Settings > Your key." and is_shown(notice.hint_label)
    assert notice.action.text() == "Open Settings > Your key" and is_shown(notice.action)
    notice.action.click()
    assert opened.calls == [("models",)]

    ctx.bridge.notice.emit("warn", "No microphone.", "Open Settings > Voice")
    second = panel.notices()[-1]
    assert second.hint_label.isHidden(), "the button already says it"
    assert second.action.text() == "Open Settings > Voice"

    ctx.bridge.notice.emit("info", "Copied.", "")
    plain = panel.notices()[-1]
    assert plain.action.isHidden() and plain.hint_label.isHidden()

    plain.close_button.click()
    assert len(panel.notices()) == 2
    # a new task clears what the last one left behind
    ctx.bridge.taskChanged.emit(task("running", id="t-new"))
    assert panel.notices() == []


def test_settings_action_parsing():
    assert settings_action("x", "Open Settings > Your key") == ("Open Settings > Your key", "models")
    assert settings_action("x", "Check it in Settings > Your key.") == ("Open Settings > Your key", "models")
    assert settings_action("x", "Open Settings > Models") == ("Open Settings > Your key", "models")
    assert settings_action("x", "Let Voxling use your mouse in Settings > Safety.") == ("Open Settings > Safety", "safety")
    assert settings_action("x", "Change it in settings.") == ("Open Settings", "")
    assert settings_action("x", "See History for details.") == ("Open History", "history")
    assert settings_action("x", "Try again in a minute.") == ("", "")


def test_footer_says_where_the_screen_goes(app, ctx, keep, monkeypatch):
    monkeypatch.setattr(W, "voice_vendor", lambda settings, secrets=None: None)
    panel = Panel(ctx)
    keep(panel)
    # Talking freely with Claude, and conversations set to Gemini Live with a saved key: the footer says so.
    ctx.secrets.set("gemini", "saved-gemini-key")
    ctx.settings.live_engine = "gemini"
    ctx.bridge.settingsChanged.emit()
    assert panel.privacy.text() == (
        "In a conversation your screen and voice go to Google Gemini; typed requests go to Anthropic.")
    ctx.settings.interaction = "push"
    ctx.bridge.settingsChanged.emit()
    assert panel.privacy.text() == "Screen and voice go to Anthropic while Voxling works."
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    ctx.bridge.settingsChanged.emit()
    assert "stay on this PC" in panel.privacy.text() and "Ollama" in panel.privacy.text()
    ctx.settings.provider = "demo:"
    ctx.bridge.settingsChanged.emit()
    assert panel.privacy.text() == "Demo: nothing leaves this PC."

    history, settings = Spy(ctx.bridge.showHistoryRequested), Spy(ctx.bridge.showSettingsRequested)
    panel.history_button.click()
    panel.settings_button.click()
    assert len(history) == 1 and settings.calls == [("",)]


def test_privacy_sentence_is_accurate_about_voice(monkeypatch):
    s = Settings(provider="anthropic:claude-opus-5-5", interaction="push")
    for voice, expected in (
        ("anthropic", "Screen and voice go to Anthropic while Voxling works."),
        ("openai", "Screen goes to Anthropic and voice to OpenAI while Voxling works."),
        ("local", "Your screen goes to Anthropic while Voxling works. Voice stays on this PC."),
        ("", "Your screen goes to Anthropic while Voxling works."),
    ):
        monkeypatch.setattr(W, "voice_vendor", lambda settings, secrets=None, v=voice: v)
        assert W.privacy_sentence(s) == expected
    s.stt = "off"
    monkeypatch.undo()
    assert W.voice_vendor(s) == ""


def test_panel_tells_a_new_user_what_is_missing(app, ctx, keep):
    ctx.secrets.delete("anthropic")
    panel = Panel(ctx)
    keep(panel)
    assert panel._setup_notice is not None
    assert "needs a key for Anthropic" in panel._setup_notice.message_label.text()
    opened = Spy(ctx.bridge.showSettingsRequested)
    panel._setup_notice.action.click()
    assert opened.last == ("models",)
    ctx.secrets.set("anthropic", "k")
    ctx.bridge.settingsChanged.emit()
    assert panel._setup_notice is None

    ctx.settings.onboarded = False
    ctx.settings.disclosure_accepted = False
    ctx.bridge.settingsChanged.emit()
    guide = Spy(ctx.bridge.showOnboardingRequested)
    panel._setup_notice.action.click()
    assert len(guide) == 1


def test_panel_placement_respects_the_taskbar():
    full = QRect(0, 0, 1920, 1080)
    m = SHADOW
    size = QSize(440 + 2 * m, 400)  # 440 wide pane + shadow margins
    cases = {
        "bottom": QRect(0, 0, 1920, 1040),
        "top": QRect(0, 40, 1920, 1040),
        "left": QRect(60, 0, 1860, 1080),
        "right": QRect(0, 0, 1860, 1080),
        "none": QRect(0, 0, 1920, 1080),
    }
    for edge, avail in cases.items():
        assert taskbar_edge(full, avail) == edge
        origin, grow = panel_origin(full, avail, size, "tray")
        card = QRect(origin + QPoint(m, m), QSize(size.width() - 2 * m, size.height() - 2 * m))
        assert avail.contains(card), edge
        if edge == "top":
            assert grow == "down" and card.top() - avail.top() == 12 and avail.right() - card.right() == 12
        elif edge == "left":
            assert grow == "up" and card.left() - avail.left() == 12 and avail.bottom() - card.bottom() == 12
        else:
            assert grow == "up" and avail.right() - card.right() == 12 and avail.bottom() - card.bottom() == 12

    # a second display to the left of the primary, opened with the hotkey
    left = QRect(-2560, 0, 2560, 1400)
    origin, grow = panel_origin(left, left, size, "pointer")
    assert grow == "down"
    assert origin.x() + size.width() // 2 == left.center().x() + 1 or abs(origin.x() + size.width() / 2 - left.center().x()) <= 1
    assert left.top() < origin.y() + m < left.top() + left.height() // 3


def test_the_panel_sits_above_the_orb_and_grows_out_of_it(app, ctx, keep):
    full = QRect(0, 0, 1920, 1080)
    avail = QRect(0, 0, 1920, 1040)
    size = QSize(440 + 2 * SHADOW, 500)
    origin, grow = panel_origin(full, avail, size, "orb")
    pane = QRect(origin + QPoint(SHADOW, SHADOW), QSize(440, 500 - 2 * SHADOW))
    assert grow == "up"
    assert abs(pane.center().x() - avail.center().x()) <= 1, "bottom centre, like the orb"
    assert avail.bottom() - pane.bottom() == ORB_CLEARANCE
    orb = orb_point(avail)
    assert pane.bottom() < orb.y() < avail.bottom()
    origin, _ = panel_origin(full, avail, QSize(size.width(), 2000), "orb")
    assert origin.y() + SHADOW >= avail.top(), "a very tall panel never leaves the work area"

    panel = Panel(ctx)
    keep(panel)
    panel.open()
    assert panel.anchor().y() > panel.pane_rect().bottom(), "the arrival grows from the orb below the pane"


def test_escape_closes_the_panel(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    panel.open()
    assert panel.isVisible()
    QTest.keyClick(panel.edit, Qt.Key.Key_Escape)
    assert not panel.isVisible()
    panel.toggle()
    assert panel.isVisible()
    panel.toggle()
    assert not panel.isVisible()


# --------------------------------------------------------------------------- keys


def test_key_save_replace_remove_goes_through_the_secret_store(app, ctx, keep, tmp_path):
    ctx.secrets.delete("anthropic")
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    field = win.key
    assert field.info.id == "anthropic" and field.stack.currentIndex() == 0
    assert field.edit.echoMode() == QLineEdit.EchoMode.Password
    assert not field.save.isEnabled()

    field.edit.setText(SECRET)
    field.eye.click()
    assert field.edit.echoMode() == QLineEdit.EchoMode.Normal
    field.eye.click()
    assert field.edit.echoMode() == QLineEdit.EchoMode.Password
    field.save.click()

    assert ctx.secrets.get("anthropic") == SECRET
    assert len(saved) == 1
    assert field.stack.currentIndex() == 1 and field.saved_label.text() == "Saved"
    assert field.edit.text() == "" and not field.edit.isUndoAvailable()

    def nowhere_else() -> None:
        assert SECRET not in json.dumps(asdict(ctx.settings))
        for path in tmp_path.rglob("*"):
            if path.is_file():
                assert SECRET not in path.read_text(encoding="utf-8", errors="ignore"), path
        for lab in win.findChildren(type(field.saved_label)):
            assert SECRET not in lab.text()
        for edit in win.findChildren(QLineEdit):
            assert SECRET not in edit.text() and SECRET not in edit.displayText()

    from voxling.core.config import save_settings

    save_settings(ctx.settings)
    nowhere_else()

    # replace
    field.replace.click()
    assert field.stack.currentIndex() == 0 and is_shown(field.cancel)
    assert field.edit.text() == "", "the saved key is never put back in the field"
    field.cancel.click()
    assert field.stack.currentIndex() == 1 and ctx.secrets.get("anthropic") == SECRET
    field.replace.click()
    field.edit.setText("second-key-value")
    QTest.keyClick(field.edit, Qt.Key.Key_Return)
    assert ctx.secrets.get("anthropic") == "second-key-value" and field.stack.currentIndex() == 1

    # remove asks first
    field.remove.trigger.click()
    assert ctx.secrets.get("anthropic") == "second-key-value"
    field.remove.cancel.click()
    assert ctx.secrets.get("anthropic") == "second-key-value"
    field.remove.trigger.click()
    field.remove.confirm.click()
    assert ctx.secrets.get("anthropic") is None
    assert field.stack.currentIndex() == 0
    nowhere_else()


def test_a_failing_secret_store_never_leaks_the_key(app, ctx, keep, caplog):
    class Broken(MemSecrets):
        def set(self, name: str, value: str) -> None:
            raise OSError(f"could not store {value}")

    ctx.secrets = Broken()
    field = W.KeyField(ctx)
    keep(field)
    field.set_provider(W.provider_info("anthropic"))
    field.edit.setText(SECRET)
    with caplog.at_level("DEBUG"):
        assert field.save_typed() is False
    assert field.result.state == "error" and SECRET not in field.result.text.text()
    assert SECRET not in caplog.text


def test_key_test_button_and_result_states(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    asked = Spy(ctx.bridge.keyCheckRequested)
    win.key.test.click()
    assert asked.last == ("anthropic", "claude-opus-5-5", ""), "a saved key is tested without passing it around"
    assert win.key.is_testing() and win.key.test.busy and not win.key.test.isEnabled()
    assert win.key.test.text() == "Checking"
    ctx.bridge.keyCheckResult.emit("openai", True, "wrong vendor")
    assert win.key.is_testing()
    ctx.bridge.keyCheckResult.emit("anthropic", True, "It works.")
    assert win.key.result.state == "ok" and win.key.result.text.text() == "It works."
    assert win.key.test.isEnabled() and not win.key.test.busy and win.key.test.text() == "Test"

    win.key.replace.click()
    win.key.edit.setText("typed-key")
    win.key.test.click()
    assert asked.last == ("anthropic", "claude-opus-5-5", "typed-key")
    ctx.bridge.keyCheckResult.emit("anthropic", False, "The key was rejected.")
    assert win.key.result.state == "error" and win.key.result.text.text() == "The key was rejected."
    assert win.key.edit.error, "the field rings red until the key is changed"
    QTest.keyClicks(win.key.edit, "x")
    assert not win.key.edit.error
    assert ctx.secrets.get("anthropic") == "saved-key", "testing does not save"


def test_local_providers_need_no_key(app, ctx, keep):
    field = W.KeyField(ctx)
    keep(field)
    field.set_provider(W.provider_info("ollama"))
    assert field.stack.currentIndex() == 2 and field.ready()
    assert "nothing leaves" in field.none_label.text()
    assert field.get_key.isHidden()
    field.set_provider(W.provider_info("anthropic"))
    assert is_shown(field.get_key) and field.get_key.url.startswith("https://")


def test_get_a_key_opens_the_provider_page(app, ctx, keep, home):
    field = W.KeyField(ctx)
    keep(field)
    info = W.provider_info("anthropic")
    field.set_provider(info)
    field.get_key.click()
    assert info.key_url in home["calls"]


def test_open_url_refuses_non_web_links(monkeypatch):
    opened: list[str] = []

    class FakeServices:
        @staticmethod
        def openUrl(url) -> bool:  # noqa: N802
            opened.append(url.toString())
            return True

    monkeypatch.setattr(W, "QDesktopServices", FakeServices)
    assert REAL_OPEN_URL("file:///C:/Windows/System32/calc.exe") is False
    assert REAL_OPEN_URL("javascript:alert(1)") is False
    assert opened == []
    assert REAL_OPEN_URL("https://example.com/keys") is True
    assert opened == ["https://example.com/keys"]


# --------------------------------------------------------------------------- shortcuts


def press(field: W.ShortcutField, *keys) -> None:
    for key in keys:
        QTest.keyPress(field.field, key)


def release(field: W.ShortcutField, *keys) -> None:
    for key in keys:
        QTest.keyRelease(field.field, key)


def test_shortcut_capture_produces_canonical_strings(app, keep):
    field = W.ShortcutField("ctrl+alt+space")
    keep(field)
    changed = Spy(field.changed)
    K = Qt.Key

    # a chord of modifiers only: Win first, then Ctrl; stored in canonical order
    field.field.click()
    assert field.is_capturing()
    press(field, K.Key_Meta, K.Key_Control)
    assert field.preview_keys() == ["ctrl", "win"]
    release(field, K.Key_Control, K.Key_Meta)
    assert field.value() == "ctrl+win" and changed.last == ("ctrl+win",)
    assert not field.is_capturing()

    # modifiers with a key ends on the key
    field.start_capture()
    press(field, K.Key_Shift, K.Key_Control, K.Key_T)
    assert field.value() == "ctrl+shift+t" and not field.is_capturing()
    release(field, K.Key_T, K.Key_Control, K.Key_Shift)

    field.start_capture()
    press(field, K.Key_Alt, K.Key_Control, K.Key_Space)
    assert field.value() == "ctrl+alt+space"
    release(field, K.Key_Space, K.Key_Control, K.Key_Alt)

    field.start_capture()
    press(field, K.Key_F8)
    assert field.value() == "f8", "a function key alone is fine"

    # things that would break typing are refused, with a reason
    before, count = field.value(), len(changed)
    field.start_capture()
    press(field, K.Key_A)
    assert field.is_capturing() and field.value() == before and "typing" in field.hint.text()
    release(field, K.Key_A)
    press(field, K.Key_Shift, K.Key_A)
    assert field.value() == before and field.is_capturing()
    release(field, K.Key_A, K.Key_Shift)
    press(field, K.Key_Control)
    release(field, K.Key_Control)
    assert field.value() == before and "One key alone" in field.hint.text()
    press(field, K.Key_Control, K.Key_Escape)
    assert field.value() == before and "Esc" in field.hint.text()
    release(field, K.Key_Escape, K.Key_Control)

    # Esc cancels
    press(field, K.Key_Escape)
    assert not field.is_capturing() and field.value() == before and len(changed) == count

    # Enter starts a capture from the keyboard
    QTest.keyClick(field.field, K.Key_Return)
    assert field.is_capturing()
    field.cancel_capture()


def test_shortcut_helpers():
    assert W.normalize_combo("Win + Ctrl") == "ctrl+win"
    assert W.normalize_combo("Alt+Ctrl+Space") == "ctrl+alt+space"
    assert W.display_combo("ctrl+win") == "Ctrl+Win"
    assert W.combo_keys("ctrl+alt+space") == ["Ctrl", "Alt", "Space"]
    with pytest.raises(ValueError):
        W.normalize_combo("ctrl+")
    assert W.shortcut_problem("ctrl+win") == ""
    assert W.shortcut_problem("win") != ""
    assert W.shortcut_problem("a") != ""
    assert W.shortcut_problem("ctrl+escape") != ""
    assert "locks" in W.shortcut_warning("win+l")
    assert W.shortcut_warning("ctrl+win") == ""


# --------------------------------------------------------------------------- settings


def test_settings_edits_apply_at_once(app, ctx, keep, home, monkeypatch):
    from voxling.brain.providers import open_models

    # Picking Ollama pre-fills the model that suits this PC: make it an everyday (balanced) one.
    monkeypatch.setattr(open_models, "detect_hardware", lambda: open_models.Hardware(16.0, 8.0, ""))
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    s = ctx.settings

    def changed(action, name: str, value) -> None:
        before = len(saved)
        action()
        assert getattr(s, name) == value, name
        assert len(saved) > before, f"{name} did not emit settingsSaved"

    # Safety
    assert win.confirm_warning.isHidden()
    changed(win.confirmations.click, "confirmations", False)
    assert is_shown(win.confirm_warning), "turning confirmations off shows a plain warning"
    assert "without asking" in win.confirm_warning.message_label.text()
    changed(win.confirmations.click, "confirmations", True)
    assert win.confirm_warning.isHidden()
    changed(lambda: win.confirm_timeout.plus.click(), "confirm_timeout_s", 35)
    changed(lambda: win.drive_fallback.setCurrentIndex(win.drive_fallback.findData("never")), "drive_fallback", "never")
    assert "skipped" in win.fallback_row.description_label.text()
    changed(lambda: win.pointer_preset.set_value("assistive", emit=True), "pointer_tolerance_px", POINTER_ASSISTIVE)
    assert win.pointer_px.value() == POINTER_ASSISTIVE
    changed(lambda: win.pointer_px.spin.setValue(40), "pointer_tolerance_px", 40)
    assert win.pointer_preset.value() == "custom"
    changed(lambda: win.pointer_preset.set_value("normal", emit=True), "pointer_tolerance_px", 6)

    # Drive must be allowed before it can be the mode
    selected = Spy(ctx.bridge.modeSelected)
    win.mode.setCurrentIndex(win.mode.findData("drive"))
    assert s.mode == "background" and win.mode.data() == "background" and len(selected) == 0
    changed(win.drive_allowed.click, "drive_allowed", True)
    changed(lambda: win.mode.setCurrentIndex(win.mode.findData("drive")), "mode", "drive")
    assert selected.last == ("drive",)
    changed(win.drive_allowed.click, "drive_allowed", False)
    assert s.mode == "background" and selected.last == ("background",), "taking Drive away leaves Drive mode"

    # Models
    changed(lambda: win.effort.set_value("high", emit=True), "effort", "high")
    changed(lambda: win.provider.setCurrentIndex(win.provider.findData("openai")), "provider",
            f"openai:{W.provider_info('openai').default_model}")
    win.model.combo.setCurrentText("my-own-model")
    changed(win.model._commit, "provider", "openai:my-own-model")
    win.fast.setText("tiny-model")
    changed(win.fast.editingFinished.emit, "fast_provider", "openai:tiny-model")
    win.fast.setText("")
    changed(win.fast.editingFinished.emit, "fast_provider", "")
    assert win.base_url_row.isHidden()
    changed(lambda: win.provider.setCurrentIndex(win.provider.findData("ollama")), "provider",
            f"ollama:{W.provider_info('ollama').default_model}")
    assert is_shown(win.base_url_row)
    win.base_url.setText("http://192.168.1.20:11434")
    changed(win.base_url.editingFinished.emit, "base_urls", {"ollama": "http://192.168.1.20:11434"})
    assert win.key.stack.currentIndex() == 2

    # Voice
    changed(lambda: win.stt.setCurrentIndex(win.stt.findData("off")), "stt", "off")
    changed(lambda: win.language.setCurrentIndex(win.language.findData("ar")), "language", "ar")
    changed(win.tts_enabled.click, "tts_enabled", False)
    assert not win.voice_rows[0].isEnabled()
    changed(win.tts_enabled.click, "tts_enabled", True)
    assert [win.tts_voice.itemText(i) for i in range(win.tts_voice.count())] == [
        "System default", "Test voice one", "Test voice two"]
    changed(lambda: win.tts_voice.setCurrentIndex(win.tts_voice.findData("voice-2")), "tts_voice", "voice-2")
    assert win.tts_engine.findData("openai") < 0  # no OpenAI key: its voices aren't offered
    ctx.secrets.set("openai", "saved-openai-key")
    win.refresh()
    assert "OpenAI" in win.stt.itemText(win.stt.findData("openai:gpt-4o-mini-transcribe")) or win.stt.count() > 5
    changed(lambda: win.tts_engine.setCurrentIndex(win.tts_engine.findData("openai")), "tts", "openai:alloy")
    changed(lambda: win.tts_voice.setCurrentIndex(win.tts_voice.findData("sage")), "tts", "openai:sage")
    win.tts_rate.setValue(150)
    changed(win._commit_rate, "tts_rate", 1.5)
    assert win.tts_rate_label.text() == "1.5×"

    # Shortcuts
    changed(lambda: win.hotkey_talk.changed.emit("ctrl+alt+f9"), "hotkey_talk", "ctrl+alt+f9")
    changed(lambda: win.hotkey_panel.changed.emit("ctrl+alt+f9"), "hotkey_panel", "ctrl+alt+f9")
    assert "same" in win.hotkey_panel.hint.text() and is_shown(win.hotkey_panel.hint)
    changed(lambda: win.hotkey_panel.changed.emit("win+l"), "hotkey_panel", "win+l")
    assert "Windows already uses" in win.hotkey_panel.hint.text()

    # Privacy
    changed(win.history_enabled.click, "history_enabled", False)
    assert win.screenshot_warning.isHidden()
    changed(win.keep_screenshots.click, "keep_screenshots", True)
    assert is_shown(win.screenshot_warning)

    # General
    changed(lambda: win.theme.set_value("dark", emit=True), "theme", "dark")
    assert W.pal().name == "dark"
    changed(win.companion.click, "companion_enabled", False)
    changed(win.autostart.click, "start_with_windows", True)
    assert home["calls"][-1] is True, "start with Windows goes through autostart.set_enabled"
    changed(win.autostart.click, "start_with_windows", False)

    # Advanced
    changed(win.max_turns.plus.click, "max_turns", 16)
    changed(win.max_seconds.minus.click, "max_seconds", 210)
    # shown in words, stored in tokens: 1,500 words is 2,000 tokens
    changed(lambda: win.max_tokens.spin.setValue(1500), "max_tokens", 2000)
    assert win.max_tokens.spin.suffix() == " words"
    changed(win.verify_done.click, "verify_done", False)
    changed(win.max_edge.plus.click, "max_edge", 1440)
    changed(win.jpeg_quality.minus.click, "jpeg_quality", 65)
    changed(lambda: win.settle.spin.setValue(2000), "settle_timeout_ms", 2000)
    changed(win.element_limit.plus.click, "element_limit", 170)
    win.reset_advanced.trigger.click()
    changed(win.reset_advanced.confirm.click, "max_turns", 15)
    assert (s.max_seconds, s.max_tokens, s.verify_done, s.max_edge, s.jpeg_quality, s.settle_timeout_ms,
            s.element_limit) == (240, 1500, True, 1280, 70, 1500, 160)

    # nothing the window did put a key in settings
    assert "saved-key" not in json.dumps(asdict(s))


def test_background_skills_rows_on_the_safety_page(app, ctx, keep, home):
    win = SettingsWindow(ctx)
    keep(win)
    s = ctx.settings
    saved = Spy(ctx.bridge.settingsSaved)
    assert s.skills_enabled is True and s.command_policy == "ask"
    assert win.skills_enabled.isChecked() and win.command_policy.data() == "ask" and win.command_policy.isEnabled()
    assert [win.command_policy.itemText(i) for i in range(win.command_policy.count())] == [
        "Always ask, showing the command", "Run read-only commands without asking"]
    assert "waits for your yes" in win.command_policy_row.description_label.text()

    win.command_policy.setCurrentIndex(win.command_policy.findData("quiet"))
    assert s.command_policy == "quiet" and len(saved) == 1
    assert "still asks" in win.command_policy_row.description_label.text()
    win.skills_enabled.click()
    assert s.skills_enabled is False and len(saved) == 2 and not win.command_policy.isEnabled()
    win.skills_enabled.click()
    assert s.skills_enabled is True and win.command_policy.isEnabled()

    s.command_policy, s.skills_enabled = "ask", False  # read back from settings without saving
    before = len(saved)
    ctx.bridge.settingsChanged.emit()
    assert len(saved) == before and win.command_policy.data() == "ask" and not win.skills_enabled.isChecked()


def test_an_unknown_command_policy_is_read_as_ask(tmp_path):
    from voxling.core.config import load_settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"command_policy": "never-ask", "skills_enabled": False}), encoding="utf-8")
    s = load_settings(path)
    assert s.command_policy == "ask" and s.skills_enabled is False


def test_refreshing_settings_does_not_save(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    ctx.settings.confirmations = False
    ctx.settings.theme = "dark"
    ctx.settings.mode = "guide"
    ctx.settings.tts_rate = 1.3
    ctx.settings.hotkey_talk = "ctrl+shift+space"
    ctx.bridge.settingsChanged.emit()
    assert len(saved) == 0, "re-reading settings must not echo a save back"
    assert not win.confirmations.isChecked() and win.theme.value() == "dark"
    assert win.mode.data() == "guide" and win.hotkey_talk.value() == "ctrl+shift+space"
    assert win.tts_rate.value() == 130


def test_every_setting_is_reachable_from_the_window():
    import inspect

    from voxling.ui import apps_page
    from voxling.ui import settings as settings_module
    from voxling.ui import spending_page

    source = (inspect.getsource(settings_module) + inspect.getsource(apps_page)  # pages built in their own module
              + inspect.getsource(spending_page))
    reached_elsewhere = {"onboarded", "disclosure_accepted"}  # the welcome guide, reopened from About
    reached_elsewhere |= {"settings_version"}  # bookkeeping, not a choice
    for f in fields(Settings):
        if f.name in reached_elsewhere:
            continue
        assert f'"{f.name}"' in source or f".{f.name}" in source, f"{f.name} has no control in Settings"


def test_the_decision_model_group_on_the_advanced_page(app, ctx, keep, monkeypatch):
    import voxling.brain.decide as decide

    win = SettingsWindow(ctx)
    keep(win)
    s = ctx.settings
    saved = Spy(ctx.bridge.settingsSaved)
    labels = [win.decider.itemText(i) for i in range(win.decider.count())]
    assert labels == ["Automatic (Google when Gemini is your model)", "Google Decisions API",
                      "OpenAI Decisions API (your OpenAI key)", "Cloudflare Workers AI: Clef", "OpenRouter",
                      "Clef on this PC (Ollama)", "The chat model (slower)"]
    assert win.decider.data() == "auto" and win.decider_model.placeholderText() == "gemini-decision-2"
    assert win.cloudflare_account_row.isHidden() and win.cloudflare_token_row.isHidden()

    win.decider.setCurrentIndex(win.decider.findData("cloudflare"))
    assert s.decider == "cloudflare" and len(saved) == 1
    assert is_shown(win.cloudflare_account_row) and is_shown(win.cloudflare_token_row)
    assert win.decider_model.placeholderText() == "clef-flash"
    assert "account ID" in win.decider_row.description_label.text()
    win.cloudflare_account_id.setText("0123456789abcdef0123456789abcdef")
    win.cloudflare_account_id.editingFinished.emit()
    assert s.cloudflare_account_id == "0123456789abcdef0123456789abcdef"
    win.decider_model.setText("clef")
    win.decider_model.editingFinished.emit()
    assert s.decider_model == "clef"
    win.cloudflare_token.edit.setText("cf-token-typed")
    assert win.cloudflare_token.save_typed() and ctx.secrets.get("cloudflare") == "cf-token-typed"
    assert win.cloudflare_token.test.isHidden(), "one Test button for the whole decision model"

    win.decider.setCurrentIndex(win.decider.findData("generative"))
    assert s.decider == "generative" and s.decider_model == "", "a model name belongs to one service"
    assert win.decider_model_row.isHidden() and win.cloudflare_account_row.isHidden()

    asked = []

    async def fake_test(settings, secrets):
        asked.append(settings.decider)
        return (True, 812.4, "fake:model") if len(asked) == 1 else (False, 0.0, "Cloudflare needs your account ID.")

    monkeypatch.setattr(decide, "run_test", fake_test)
    for want, words in (("ok", "812 ms"), ("error", "account ID")):
        win.decider_test.click()
        deadline = time.monotonic() + 5
        while win.decider_result.state not in ("ok", "error") and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert win.decider_result.state == want and words in win.decider_result.text.text()
        assert win.decider_test.isEnabled()
        win.decider_result.set("busy", "")
    assert asked == ["generative", "generative"]
    assert "cf-token-typed" not in json.dumps(asdict(s))


def test_settings_opens_the_named_page(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    for key, title in PAGES:
        win.open_page(key.upper())
        assert win.page() == key and win.nav.currentItem().text() == title
    win.open_page("")
    assert win.page() == "about", "an empty name keeps the page"
    win.open_page("nonsense")
    assert win.page() == "about"
    again = SettingsWindow(ctx)
    keep(again)
    assert again.page() == "about", "the last page is remembered"


def test_about_and_privacy_content(app, ctx, keep, home, tmp_path):
    win = SettingsWindow(ctx)
    keep(win)
    texts = " ".join(lab.text() for lab in win.findChildren(type(win.version)))
    assert "Version 0.1.0" in texts and "MIT" in texts
    assert "Open-source notices" in texts and "Voxling includes Qt and PySide6, used under the LGPL, and other open-source work." in texts
    assert "Freefall" not in texts, "other projects are named in the notices, not on the page"
    assert W.DISCLOSURE_TEXT in texts
    win.project_link.click()
    assert W.PROJECT_URL in home["calls"]
    guide = Spy(ctx.bridge.showOnboardingRequested)
    win.welcome_again.click()
    assert len(guide) == 1
    win.open_data.click()
    assert str(tmp_path / "data") in home["calls"]


@pytest.mark.parametrize("language", ["en", "ar"])
def test_the_open_source_notices_open_inside_voxling(app, ctx, keep, language):
    from voxling.core.frozen import LICENCE_TEXTS, licence_text, others_licences
    from voxling.ui import i18n

    i18n.set_language(language)
    win = SettingsWindow(ctx)
    keep(win)
    win.notices_button.click()
    notices = win.notices_window
    keep(notices)
    assert notices.isVisible() and notices.windowTitle() == i18n.tr("Open-source notices")
    assert notices.isRightToLeft() == (language == "ar")
    shown = notices.text.toPlainText()
    for name in ("NOTICE", "LICENSE"):
        assert licence_text(name).strip() in shown, "the whole text, as it is"
    others = others_licences()
    assert set(LICENCE_TEXTS) <= set(others)
    for name, text in others.items():
        assert text.strip() in shown, f"{name}: the licences of others' work, whole"
    assert notices.text.isReadOnly()
    assert theme.font(mono=True).family() in notices.text.styleSheet(), "columns line up; setFont loses to the app's style"
    assert notices.text.layoutDirection() == Qt.LayoutDirection.LeftToRight, "the texts are English in any language"
    QTest.keyClick(notices.text, Qt.Key.Key_Escape)  # the text has the keyboard; Escape still closes the window
    assert not notices.isVisible()
    win.notices_button.click()
    assert win.notices_window is notices and notices.isVisible(), "the same window opens again"


def test_missing_licence_files_are_said(app, ctx, keep, monkeypatch):
    from voxling.ui import notices_window

    monkeypatch.setattr(notices_window, "licence_text", lambda name: "")
    win = notices_window.NoticesWindow(ctx)
    keep(win)
    assert "missing from this copy of Voxling" in win.text.toPlainText()


def test_clear_history_from_settings_asks_first(app, ctx, keep):
    from voxling.brain.history import RunLog, list_runs

    for i in range(3):
        log = RunLog(f"request {i}", "background", "demo:")
        log.close("done", "ok")
    win = SettingsWindow(ctx)
    keep(win)
    changed = Spy(ctx.bridge.historyChanged)
    win.clear_history.trigger.click()
    assert len(list_runs()) == 3
    win.clear_history.cancel.click()
    assert len(list_runs()) == 3
    win.clear_history.trigger.click()
    win.clear_history.confirm.click()
    assert list_runs() == [] and len(changed) == 1
    assert "3 runs" in win.clear_result.text()


def test_memory_settings_save_toggles_and_keep_an_unsaved_preference_draft(app, ctx, keep):
    from voxling.brain.memory import read_preferences

    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("privacy")
    saved = Spy(ctx.bridge.settingsSaved)
    assert win.memory_enabled.isChecked() and win.memory_cloud.isChecked()
    assert not win.save_preferences.isEnabled()
    draft = "Use British English.\nKeep summaries to one page."
    win.preference_notes.setPlainText(draft)
    assert win.save_preferences.isEnabled() and read_preferences() == ""

    win.memory_cloud.click()
    assert not ctx.settings.memory_cloud and len(saved) == 1
    ctx.bridge.settingsChanged.emit()
    assert win.preference_notes.toPlainText() == draft and read_preferences() == ""

    win.save_preferences.click()
    assert read_preferences() == draft
    assert win.preferences_result.state == "ok" and not win.save_preferences.isEnabled()

    win.memory_enabled.click()
    assert not ctx.settings.memory_enabled and len(saved) == 2
    assert not win.memory_cloud.isEnabled() and win.preference_notes.isReadOnly()
    assert win.preference_notes.toPlainText() == draft


def test_privacy_can_clear_saved_preferences_after_confirmation(app, ctx, keep):
    from voxling.brain.memory import read_preferences, save_preferences

    draft = "Use British English."
    assert save_preferences(draft)
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("privacy")
    assert win.preference_notes.toPlainText() == draft

    win.preference_notes.setPlainText("x" * 2001)
    win.save_preferences.click()
    assert win.preferences_result.state == "error" and read_preferences() == draft
    win.preference_notes.clear()
    assert not win.save_preferences.isEnabled() and read_preferences() == draft

    win.memory_enabled.click()
    win.clear_preferences.trigger.click()
    win.clear_preferences.cancel.click()
    assert read_preferences() == draft
    win.clear_preferences.trigger.click()
    win.clear_preferences.confirm.click()
    assert read_preferences() == "" and win.preference_notes.toPlainText() == ""
    assert win.preferences_result.state == "ok" and not win.clear_preferences.isEnabled()


def test_privacy_actions_fit_a_narrow_window_with_long_translations(app, ctx, keep):
    from voxling.brain.memory import save_preferences
    from voxling.ui import i18n

    assert save_preferences("Use British English.")
    i18n.set_language("xx")
    win = SettingsWindow(ctx)
    keep(win)
    win.set_pane_size(820, 560)
    win.open_page("privacy")
    win.present()
    pump(app)
    page = win.stack.currentWidget()
    assert page.widget().width() <= page.viewport().width()

    win.clear_preferences.trigger.click()
    pump(app)
    assert win.clear_preferences.question.isVisible()
    assert page.widget().width() <= page.viewport().width()


def test_models_list_can_be_refreshed(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    asked = Spy(ctx.bridge.modelsRequested)
    win.model.refresh.click()
    assert asked.last == ("anthropic", "") and win.model.is_busy()
    ctx.bridge.modelsResult.emit("openai", ["gpt-x"])
    assert win.model.is_busy(), "another vendor's list is not ours"
    ctx.bridge.modelsResult.emit("anthropic", ["claude-a", "claude-b"])
    assert not win.model.is_busy()
    assert win.model.models() == ["claude-a", "claude-b"]
    assert win.model.text() == "claude-opus-5-5", "the chosen model stays"
    ctx.bridge.settingsChanged.emit()
    assert win.model.models() == ["claude-a", "claude-b"], "a refresh survives a settings reload"


# --------------------------------------------------------------------------- onboarding


def test_onboarding_cannot_pass_the_disclosure_without_acceptance(app, keep):
    ctx = AppContext(Settings(theme="light", provider=CLAUDE), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    saved = Spy(ctx.bridge.settingsSaved)
    assert ob.step_name() == "language" and ob.back.isHidden(), "the language comes first"
    ob.next.click()
    assert ob.step() == WELCOME_STEP and ob.next.text() == "Get started"
    ob.next.click()
    assert ob.step() == DISCLOSURE_STEP
    shown = " ".join(ob.disclosure_labels)
    assert shown == W.DISCLOSURE_TEXT, "the disclosure is shown word for word"

    assert not ob.next.isEnabled() and not ob.can_advance()
    ob.next.click()
    ob.go_next()
    assert ob.go_to(TRY_STEP) is False
    assert ob.step() == DISCLOSURE_STEP and ctx.settings.disclosure_accepted is False
    assert is_shown(ob.gate_hint)

    ob.accept.click()
    assert ctx.settings.disclosure_accepted is True and len(saved) >= 1
    assert ob.next.isEnabled()
    ob.accept.click()
    assert ctx.settings.disclosure_accepted is False and not ob.next.isEnabled()
    QTest.keyClick(ob.accept, Qt.Key.Key_Space)
    assert ob.accept.isChecked()
    ob.next.click()
    assert ob.step() == MODEL_STEP
    ob.back.click()
    assert ob.step() == DISCLOSURE_STEP and ob.accept.isChecked()


def test_onboarding_model_step_key_test_and_demo(app, keep):
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True, provider=CLAUDE), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MODEL_STEP)
    assert ob.vendor() == "anthropic" and ob.model.text() == "claude-opus-5-5"
    assert [ob.provider.itemData(i) for i in range(ob.provider.count())][0] == "gemini"  # the recommended one leads
    assert ob.provider_note.text() == W.provider_note(W.provider_info("anthropic"))
    assert not ob.next.isEnabled(), "a key (or the demo) is needed to go on"

    # a wrong key
    asked = Spy(ctx.bridge.keyCheckRequested)
    ob.key.edit.setText("bad-key")
    assert ob.next.isEnabled()
    ob.key.test.click()
    assert asked.last == ("anthropic", "claude-opus-5-5", "bad-key") and ob.key.test.busy
    ctx.bridge.keyCheckResult.emit("anthropic", False, "Anthropic did not accept this key.")
    assert ob.key_problem() == "key" and is_shown(ob.key_help), "a wrong key gets plain help with a way on"
    assert ob.key_help.message_label.text() == "Anthropic did not accept this key."

    assert ctx.secrets.get("anthropic") is None

    # the right key is saved by a successful test
    ob.key.edit.setText(SECRET)
    ob.key.test.click()
    ctx.bridge.keyCheckResult.emit("anthropic", True, "Anthropic is ready with claude-opus-5-5.")
    assert ob.key.result.state == "ok" and ob.key_help.isHidden()
    assert ob.key.result.text.text() == "It works. Voxling is connected to Anthropic.", "no model names on success"
    assert ctx.secrets.get("anthropic") == SECRET and ob.key.stack.currentIndex() == 1
    assert ob.key.edit.text() == ""
    assert SECRET not in json.dumps(asdict(ctx.settings))

    # models can be listed
    models = Spy(ctx.bridge.modelsRequested)
    ob.model.refresh.click()
    assert models.last == ("anthropic", "")
    ctx.bridge.modelsResult.emit("anthropic", ["claude-x", "claude-y"])
    assert ob.model.models() == ["claude-x", "claude-y"]
    ob.model.combo.setCurrentText("claude-y")
    assert ctx.settings.provider == "anthropic:claude-y"

    # switching provider
    ob.provider.setCurrentIndex(ob.provider.findData("ollama"))
    assert ctx.settings.provider.startswith("ollama:") and ob.next.isEnabled()
    assert is_shown(ob.base_url) and ob.key.stack.currentIndex() == 2
    ob.provider.setCurrentIndex(ob.provider.findData("openai"))
    assert not ob.next.isEnabled() and is_shown(ob.footer_links)

    # the demo path needs nothing
    ob.demo_link.click()
    assert ctx.settings.provider == "demo:" and ob.vendor() == "demo"
    assert ob.next.isEnabled() and ob.model.isHidden() and ob.demo_link.isHidden()
    ob.next.click()
    assert ob.step_name() == "voice"


def test_a_controller_echo_does_not_disturb_what_the_user_is_doing(app, keep):
    """The real controller answers every settingsSaved with settingsChanged."""
    ctx = AppContext(Settings(theme="light", provider=CLAUDE), MemSecrets(), Bridge())
    ctx.bridge.settingsSaved.connect(ctx.bridge.settingsChanged)
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(DISCLOSURE_STEP)
    ob.accept.click()
    assert ob.accept.isChecked() and ctx.settings.disclosure_accepted is True
    ob.go_next()
    assert ob.step_name() == "model"
    ob.key.edit.setText(SECRET)
    ob.model.combo.setCurrentText("claude-sonnet-5-5")
    ob.key.test.click()  # saves settings, which echoes back
    assert ob.key.typed_key() == SECRET, "a half-typed key survives the echo"
    assert ob.key.is_testing() and ob.model.text() == "claude-sonnet-5-5"
    ctx.bridge.keyCheckResult.emit("anthropic", True, "It works.")
    assert ob.key.result.state == "ok" and ctx.secrets.get("anthropic") == SECRET
    assert ob.go_to(TRY_STEP)
    ob.mode_cards["dry-run"].click()
    ob.speak.click()  # another save and echo, from an earlier step's control
    assert ob.selected_mode() == "dry-run", "the choice on the last step survives too"

    win = SettingsWindow(ctx)
    keep(win)
    win.key.replace.click()
    win.key.edit.setText("half-typed")
    win.companion.click()
    assert win.key.typed_key() == "half-typed" and win.key.stack.currentIndex() == 0
    win.key.test.click()
    win.confirmations.click()
    assert win.key.is_testing()


def test_onboarding_saves_a_typed_key_when_moving_on(app, keep):
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True, provider=CLAUDE), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(MODEL_STEP)
    ob.key.edit.setText(SECRET)
    ob.next.click()
    assert ob.step_name() == "voice"
    assert ctx.secrets.get("anthropic") == SECRET
    assert ctx.settings.provider == "anthropic:claude-opus-5-5"
    assert SECRET not in json.dumps(asdict(ctx.settings))


def test_onboarding_voice_step(app, keep, monkeypatch):
    monkeypatch.setattr(W, "mic_status_safe", lambda: (True, "Microphone found: Headset."))
    monkeypatch.setattr(W, "stt_status_safe", lambda settings, secrets: (False, "Voice needs a key."))
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True, provider="demo:", interaction="push"),
                     MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(VOICE_STEP)
    assert ob.mic_status.state == "ok" and ob.mic_status.text.text() == "Microphone found: Headset."
    assert ob.stt_status.state == "warn" and ob.stt_status.text.text() == "Voice needs a key."
    assert ob.talk.value() == "ctrl+win"
    assert "Ctrl+Alt+Space" in ob.panel_hint.text()

    saved = Spy(ctx.bridge.settingsSaved)
    ob.talk.start_capture()
    press(ob.talk, Qt.Key.Key_Control, Qt.Key.Key_Alt)
    release(ob.talk, Qt.Key.Key_Alt, Qt.Key.Key_Control)
    assert ctx.settings.hotkey_talk == "ctrl+alt" and len(saved) == 1
    ob.speak.click()
    assert ctx.settings.tts_enabled is False and len(saved) == 2


def test_onboarding_finish_sets_onboarded_and_opens_the_panel(app, keep):
    ctx = AppContext(Settings(theme="light", provider=CLAUDE), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    ob.show()
    assert ob.go_to(DISCLOSURE_STEP)
    ob.accept.click()
    ob.go_next()
    ob.use_demo()
    assert ob.go_to(ACTING_STEP)
    assert ob.selected_mode() == "background"
    ob.mode_cards["guide"].click()
    assert ob.selected_mode() == "guide" and not ob.mode_cards["background"].isChecked()
    ob.mouse.click()
    assert ctx.settings.drive_allowed is False, "nothing is allowed before the step is left"
    assert ob.go_to(TRY_STEP) and ob.step_name() == "try"
    assert ob.next.text() == "Finish"
    assert ctx.settings.onboarded is False

    saved, panel = Spy(ctx.bridge.settingsSaved), Spy(ctx.bridge.showPanelRequested)
    selected, finished = Spy(ctx.bridge.modeSelected), Spy(ob.finished)
    ob.next.click()
    assert ctx.settings.onboarded is True and ctx.settings.disclosure_accepted is True
    assert ctx.settings.mode == "guide" and ctx.settings.drive_allowed is True
    assert len(saved) >= 1 and len(panel) == 1 and selected.last == ("guide",) and len(finished) == 1
    assert not ob.isVisible()


def test_onboarding_can_be_closed_early_and_reopened(app, keep):
    ctx = AppContext(Settings(theme="light", provider=CLAUDE), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    ob.show()
    ob.go_next()
    ob.close()
    assert not ob.isVisible() and ctx.settings.onboarded is False
    ob.restart()
    assert ob.step_name() == "language"


# --------------------------------------------------------------------------- history


def make_runs() -> None:
    from voxling.brain.history import RunLog

    log = RunLog("Open my Downloads folder and sort by date", "background", "anthropic:claude-opus-5-5")
    log.event("step", text="Open “Downloads”", ok=True)
    log.event("step", text="Click “Sort”", ok=False, detail="The button was not there.")
    log.event("say", text="I could not find Sort.")
    log.close("failed", "The Sort button was missing.", input_tokens=1200, output_tokens=80)
    time.sleep(1.05)  # file names carry the second
    log = RunLog("Turn on dark mode", "drive", "openai:gpt-x")
    log.event("step", text="Open “Settings”", state="ok")
    log.close("done", "Dark mode is on.")


def test_history_lists_searches_and_replays(app, ctx, keep):
    make_runs()
    hist = HistoryWindow(ctx)
    keep(hist)
    assert hist.pages.currentIndex() == 0
    assert [r.title for r in hist.runs()] == ["Turn on dark mode", "Open my Downloads folder and sort by date"]
    assert hist.count.text() == "2 requests"
    assert hist.title.text() == "Turn on dark mode" and hist.state_text.text() == "Finished"
    assert "Use my mouse" in hist.meta.text() and "1 step" in hist.meta.text()
    assert "Drive" not in hist.meta.text()
    assert hist.summary.text() == "Dark mode is on."
    assert hist.steps.states() == ["ok"]

    hist.list.setCurrentRow(1)
    assert hist.title.text() == "Open my Downloads folder and sort by date"
    assert hist.state_text.text() == "Failed"
    assert hist.steps.states() == ["ok", "failed", "note"]
    assert hist.steps.texts() == ["Open “Downloads”", "Click “Sort”", "Said: I could not find Sort."]
    assert hist.steps.rows[1].detail.text() == "The button was not there."
    assert hist.tokens.text() == "" and hist.tokens.isHidden(), "which model answered is not for the user to read"

    hist.search.setText("downloads")
    assert [r.title for r in hist.runs()] == ["Open my Downloads folder and sort by date"]
    assert hist.count.text() == "1 of 2"
    hist.search.setText("mouse dark")
    assert [r.title for r in hist.runs()] == ["Turn on dark mode"]
    hist.search.setText("zebra")
    assert hist.runs() == [] and is_shown(hist.no_match) and "zebra" in hist.no_match.text()
    assert hist.again.isHidden() and hist.delete.isHidden()
    hist.search.setText("")
    assert len(hist.runs()) == 2

    again = Spy(hist.askAgain)
    hist.again.click()
    assert again.last == ("Turn on dark mode",)


def test_history_delete_clear_and_refresh(app, ctx, keep):
    from voxling.brain.history import RunLog, list_runs

    make_runs()
    hist = HistoryWindow(ctx)
    keep(hist)
    hist.show()

    hist.delete.trigger.click()
    assert len(list_runs()) == 2, "delete asks first"
    hist.delete.confirm.click()
    assert [r.title for r in list_runs()] == ["Open my Downloads folder and sort by date"]
    assert [r.title for r in hist.runs()] == ["Open my Downloads folder and sort by date"]

    # a new run appears when the controller says history changed
    time.sleep(1.05)
    RunLog("A newer request", "guide", "demo:").close("done", "Shown.")
    ctx.bridge.historyChanged.emit()
    pump(app)
    assert [r.title for r in hist.runs()][0] == "A newer request"

    hist.clear_all.trigger.click()
    hist.clear_all.cancel.click()
    assert len(list_runs()) == 2
    hist.clear_all.trigger.click()
    hist.clear_all.confirm.click()
    assert list_runs() == [] and hist.pages.currentIndex() == 1
    assert hist.empty_title.text() == "Nothing here yet"
    asked = Spy(ctx.bridge.showPanelRequested)
    hist.empty_action.click()
    assert len(asked) == 1


def test_history_empty_state_when_history_is_off(app, ctx, keep):
    ctx.settings.history_enabled = False
    hist = HistoryWindow(ctx)
    keep(hist)
    assert hist.pages.currentIndex() == 1 and hist.empty_title.text() == "History is off"
    opened = Spy(ctx.bridge.showSettingsRequested)
    hist.empty_action.click()
    assert opened.last == ("privacy",)


def test_history_helpers():
    now = time.mktime((2026, 12, 15, 18, 0, 0, 0, 0, -1))
    assert when_text(now - 3600, now).startswith("Today ")
    assert when_text(now - 86400, now).startswith("Yesterday ")
    assert when_text(now - 86400 * 5, now).startswith("10 Dec ")
    assert when_text(now - 86400 * 400, now).endswith("2025")
    rows = [{"kind": "start", "t": 100.0, "title": "x"},
            {"kind": "step", "t": 103.0, "command": "click #3", "ok": True},
            {"kind": "step", "t": 104.0, "text": "Type it", "state": "skipped"},
            {"kind": "error", "t": 105.0, "message": "The model stopped answering."},
            {"kind": "usage", "t": 106.0},
            {"kind": "end", "t": 107.0, "state": "failed"}]
    steps = steps_from_rows(rows)
    assert [(s["text"], s["state"], s["when"]) for s in steps] == [
        ("click #3", "ok", "0:03"), ("Type it", "skipped", "0:04"),
        ("Problem: The model stopped answering.", "failed", "0:05")]


# --------------------------------------------------------------------------- tray


def test_tray_starts_panel_and_onboarding_on_first_run(app, keep):
    registered: list[int] = []
    ctx = AppContext(Settings(theme="light", provider=CLAUDE), MemSecrets(), Bridge(), register_window=registered.append)
    tray = Tray(ctx)
    tray.start()
    for w in tray.windows():
        keep(w)
    assert tray.panel is not None and not tray.panel.isVisible()
    assert tray.onboarding is not None and tray.onboarding.isVisible(), "first run opens the welcome guide"
    assert tray.setup_action.isVisible()
    assert len(registered) == 2
    tray.start()
    assert len(registered) == 2, "start() twice is harmless"
    tray.stop()
    assert not tray.onboarding.isVisible()


def test_tray_menu_state_and_windows(app, ctx, keep):
    tray = Tray(ctx)
    tray.start()
    assert tray.onboarding is None, "an onboarded user is not interrupted"
    titles = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
    assert titles == ["Start talking", "Mute microphone", "Ask Voxling…", "Finish setting up…", "What can I say?",
                      "Share only this window", "Private conversation", "Private and on this PC only",
                      "Allow everything (expert)", "How Voxling works: In the background", "Stop", "History", "Settings",
                      "Download the new version of Voxling…", "Quit Voxling"]
    assert not tray.update_action.isVisible(), "the download item shows only when a new version is out"
    assert isinstance(tray.menu, SG.GlassMenu) and isinstance(tray.mode_menu, SG.GlassMenu)
    assert not tray.setup_action.isVisible()
    assert not tray.mute_action.isVisible(), "muting is offered only during a conversation"
    assert [a.text() for a in tray.mode_menu.actions()] == ["Practice", "In the background", "Use my mouse",
                                                            "Show me how"]
    assert [a.isChecked() for a in tray.mode_menu.actions()] == [False, True, False, False]
    assert tray.state() == "idle" and tray.tooltip().splitlines()[0] == "Voxling: idle. Press Ctrl+Win to start talking."
    assert not tray.stop_action.isEnabled()

    # state follows the bridge
    ctx.bridge.busyChanged.emit(True)
    ctx.bridge.taskChanged.emit(task(title="Sort my files"))
    assert tray.state() == "busy" and tray.stop_action.isEnabled()
    assert "Sort my files" in tray.tooltip() and "Esc twice" in tray.tooltip()
    stopped = Spy(ctx.bridge.stopRequested)
    tray.stop_action.trigger()
    assert len(stopped) == 1
    ctx.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Click Send"})
    assert tray.state() == "attention"
    ctx.bridge.confirmResolved.emit("c-1")
    assert tray.state() == "busy"
    ctx.bridge.companionState.emit("listening", "")
    assert tray.state() == "listening"
    ctx.bridge.companionState.emit("working", "")
    ctx.bridge.busyChanged.emit(False)
    ctx.bridge.taskChanged.emit(task("done", title="Sort my files", summary="Sorted."))
    assert tray.state() == "done" and not tray.stop_action.isEnabled(), "the tray orb turns green, like the orb"
    tray._done_over()
    assert tray.state() == "idle"
    assert tray.toasts == [], "routine success never raises a toast"

    # mode menu
    selected = Spy(ctx.bridge.modeSelected)
    tray._mode_actions["guide"].trigger()
    assert selected.last == ("guide",) and tray._mode_actions["guide"].isChecked()
    ctx.bridge.modeChanged.emit("dry-run")
    assert tray._mode_actions["dry-run"].isChecked() and tray.mode_menu.title() == "How Voxling works: Practice"
    tray._mode_actions["drive"].trigger()
    assert selected.last == ("guide",), "using the mouse waits for consent"
    assert tray.panel.isVisible() and is_shown(tray.panel.consent)
    assert tray._mode_actions["dry-run"].isChecked()
    tray.panel.hide()

    # windows on demand, one instance each
    ctx.bridge.showSettingsRequested.emit("privacy")
    first = tray.settings_window
    assert first is not None and first.isVisible() and first.page() == "privacy"
    ctx.bridge.showSettingsRequested.emit("voice")
    assert tray.settings_window is first and first.page() == "voice"
    ctx.bridge.showHistoryRequested.emit()
    assert tray.history_window is not None and tray.history_window.isVisible()
    ctx.bridge.showOnboardingRequested.emit()
    assert tray.onboarding is not None and tray.onboarding.isVisible()
    ctx.bridge.showPanelRequested.emit()
    assert tray.panel.isVisible()
    assert len(ctx.registered) == 4
    for w in tray.windows():
        keep(w)

    tray.history_window.askAgain.emit("do it again")
    assert tray.panel.edit.text() == "do it again"

    quit_spy = Spy(ctx.bridge.quitRequested)
    tray.quit_action.trigger()
    assert len(quit_spy) == 1
    assert all(not w.isVisible() for w in tray.windows()), "quit closes every window"


@pytest.mark.skipif(sys.platform != "win32", reason="named kernel objects are Windows'")
def test_starting_voxling_again_opens_the_running_panel(app, ctx, keep):
    """The wiring app.main uses: a second start sets the event, the waiting thread emits the
    bridge's signal, and the panel opens on the Qt thread."""
    from voxling.win import instance

    tray = Tray(ctx)
    tray.start()
    for w in tray.windows():
        keep(w)
    claim = instance.SingleInstance()
    assert claim.acquire()
    try:
        claim.listen(ctx.bridge.showPanelRequested.emit)
        assert not tray.panel.isVisible()
        assert instance.summon_running()
        deadline = time.monotonic() + 5
        while not tray.panel.isVisible() and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        assert tray.panel.isVisible()
    finally:
        claim.close()
        tray.stop()


def test_tray_toasts_only_for_trouble_while_the_panel_is_closed(app, ctx, keep):
    tray = Tray(ctx)
    tray.start()
    for w in tray.windows():
        keep(w)
    ctx.bridge.notice.emit("info", "Copied.", "")
    assert tray.toasts == []
    ctx.bridge.notice.emit("error", "The key was rejected.", "Check it in Settings > Your key.")
    assert tray.toasts == [("error", "Voxling ran into a problem", "The key was rejected. Check it in Settings > Your key.")]
    assert tray.state() == "error" and "did not finish" in tray.tooltip()
    ctx.bridge.taskChanged.emit(task("failed", summary="It could not finish."))
    assert len(tray.toasts) == 1, "one problem, one toast"

    tray._last_toast = 0.0
    tray.show_panel()
    assert tray.state() == "idle", "opening the panel acknowledges the problem"
    ctx.bridge.notice.emit("error", "Another problem.", "Try again.")
    assert len(tray.toasts) == 1, "the open panel already shows it"
    assert tray.panel.notices()[-1].message_label.text() == "Another problem."
    tray.panel.hide()

    tray._last_toast = 0.0
    ctx.bridge.taskChanged.emit(task("running", id="t-7"))
    ctx.bridge.taskChanged.emit(task("failed", id="t-7", title="Send the report", summary="The window closed."))
    assert tray.toasts[-1] == ("error", "Voxling could not finish", "The window closed.")


def test_tray_click_toggles_the_panel(app, ctx, keep):
    tray = Tray(ctx)
    tray.start()
    keep(tray.panel)
    tray.toggle_panel()
    assert tray.panel.isVisible()
    tray.toggle_panel()
    assert not tray.panel.isVisible()
    tray.toggle_panel()
    assert not tray.panel.isVisible(), "the click that closed it by taking focus does not reopen it"
    tray.panel.last_hidden -= 1.0
    tray.toggle_panel()
    assert tray.panel.isVisible()


# --------------------------------------------------------------------------- autostart


@pytest.mark.skipif(sys.platform != "win32", reason="the Run key is a Windows thing")
def test_autostart_against_a_throwaway_registry_key(monkeypatch, tmp_path):
    import winreg

    set_enabled, is_enabled = REAL_SET_ENABLED, REAL_IS_ENABLED  # the real functions, not the fixture's fakes
    parent = rf"Software\VoxlingTests-{uuid.uuid4().hex}"
    key_path = parent + r"\Run"
    try:
        assert autostart.RUN_KEY == r"Software\Microsoft\Windows\CurrentVersion\Run"
        assert is_enabled(key_path) is False
        assert set_enabled(False, key_path) is True, "turning off what is not on is fine"

        assert set_enabled(True, key_path) is True
        assert is_enabled(key_path) is True and autostart.is_current(key_path) is True
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, kind = winreg.QueryValueEx(key, "Voxling")
        assert kind == winreg.REG_SZ and value == autostart.command()
        assert value.endswith(" -m voxling") and value.startswith('"')
        assert "python" in value.lower()

        assert set_enabled(True, key_path) is True, "twice is the same as once"
        assert set_enabled(False, key_path) is True
        assert is_enabled(key_path) is False and autostart.current_command(key_path) is None

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        program = tmp_path / "Voxling" / "Voxling.exe"  # installed (tests/test_packaging.py has voxling-cli.exe)
        program.parent.mkdir()
        program.write_bytes(b"MZ")
        monkeypatch.setattr(sys, "executable", str(program))
        assert autostart.command() == f'"{program}"'
    finally:
        for path in (key_path, parent):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                pass
    with pytest.raises(OSError):
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, parent)


def test_the_shipped_default_is_gemini(app):
    """One key for the screen and for voice: setup opens on Gemini and recommends it."""
    assert Settings().provider == "gemini:gemini-4-hydrogen"
    first = W.catalog()[0]
    assert first.id == "gemini" and first.note.startswith("Recommended")
    assert first.supports_stt, "the recommended provider must also cover voice"
    assert [row.id for row in W.catalog() if row.note.startswith("Recommended")] == ["gemini"]


# --------------------------------------------------------------------------- live conversation in the panel


def test_live_button_says_each_state_and_asks_to_toggle(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    toggles = Spy(ctx.bridge.liveToggleRequested)
    assert is_shown(panel.live) and panel.mic.isHidden(), "talking freely is the default"
    assert panel.live.text_now() == "Start talking" and panel.live.accessibleName() == "Start talking"
    panel.live.click()
    assert len(toggles) == 1
    QTest.keyClick(panel.live, Qt.Key.Key_Return)
    assert len(toggles) == 2

    expected = {
        "off": "Start talking", "connecting": "Starting", "listening": "Listening", "hearing": "You're speaking",
        "thinking": "Thinking", "speaking": "Speaking", "acting": 'Working: Clicking "Send"',
        "reconnecting": "Reconnecting", "error": "Voxling could not connect. Check your internet and try again.",
    }
    for state in LIVE_STATES:
        label = {"acting": 'Clicking "Send"', "error": expected["error"]}.get(state, "")
        ctx.bridge.liveState.emit(state, label)
        assert panel.live.text_now() == expected[state], state
        assert panel.live_state() == state
        on = state not in ("off", "error")
        assert panel.live.is_on() is on
        assert panel.live.accessibleName() == ("End conversation" if on else "Start talking")
    ctx.bridge.liveState.emit("acting", "")
    assert panel.live.text_now() == "Working"
    ctx.bridge.liveState.emit("nonsense", "")
    assert panel.live_state() == "off", "an unknown state is treated as no conversation"
    for state in ("thinking", "speaking"):  # the header does not repeat what the button says
        ctx.bridge.liveState.emit(state, "")
        assert panel.state_text() == ""


def test_voice_level_drives_the_orb_only_while_a_conversation_is_on(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.voiceLevel.emit(0.9, 0.0)
    assert panel.live.levels() == (0.0, 0.0), "no conversation, nothing follows the voice"
    ctx.bridge.liveState.emit("hearing", "")
    assert panel.live.orb.live == "hearing", "the panel's orb is in the same state as the conversation"
    ctx.bridge.voiceLevel.emit(0.8, 0.1)
    assert panel.live.levels()[0] == pytest.approx(0.8), "while you speak the orb follows the microphone"
    assert panel.live.orb.mic.target == pytest.approx(0.8)
    ctx.bridge.liveState.emit("speaking", "")
    ctx.bridge.voiceLevel.emit(0.1, 0.6)
    assert panel.live.levels()[1] == pytest.approx(0.6), "while Voxling speaks it follows the speaker"
    assert panel.live.orb.spk.target == pytest.approx(0.6)
    ctx.bridge.liveState.emit("off", "")
    assert panel.live.levels() == (0.0, 0.0) and panel.live.orb.live == "off"


def test_words_that_follow_the_voice_are_for_the_orb_only(app, ctx, keep):
    """A screen reader reads the panel's lines: whole sentences, each once, and not a new text for every word."""
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.liveState.emit("speaking", "")
    told = []

    def note() -> None:
        if not told or told[-1] != panel.captions.accessibleDescription():
            told.append(panel.captions.accessibleDescription())

    note()
    text = "Your mail is open. Sara wrote twice today."
    ctx.bridge.caption.emit("voxling", "Your mail is open.", False)
    note()
    for i, ch in enumerate(text + " "):
        if ch == " ":
            ctx.bridge.voiceCaption.emit(0, text, i, i == len(text))
            note()
    assert panel.captions.lines() == [("voxling", "Your mail is open.", False)]
    ctx.bridge.caption.emit("voxling", text, True)
    note()
    assert panel.captions.lines() == [("voxling", text, True)]
    assert len(told) == 3, told


def test_captions_build_a_short_conversation(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    assert panel.captions.isHidden() and is_shown(panel.examples)
    ctx.bridge.liveState.emit("listening", "")
    assert panel.examples.isHidden(), "a conversation replaces the examples"
    ctx.bridge.caption.emit("you", "Open my", False)
    ctx.bridge.caption.emit("you", "Open my downloads", False)
    assert panel.captions.lines() == [("you", "Open my downloads", False)], "the whole line so far replaces the last"
    ctx.bridge.caption.emit("you", "Open my downloads folder", True)
    ctx.bridge.caption.emit("voxling", "Opening it", False)
    ctx.bridge.caption.emit("voxling", "Opening it now.", True)
    ctx.bridge.caption.emit("you", "thanks", True)
    assert panel.captions.lines() == [("you", "Open my downloads folder", True), ("voxling", "Opening it now.", True),
                                      ("you", "thanks", True)]
    assert is_shown(panel.captions)
    assert 0 < panel.captions.heightForWidth(400) <= L.CaptionsView.MAX_HEIGHT
    for i in range(30):
        ctx.bridge.caption.emit("voxling" if i % 2 else "you", f"line {i}", True)
    assert len(panel.captions.lines()) == L.CaptionsView.KEEP, "only the recent conversation is kept"
    assert panel.captions.heightForWidth(400) <= L.CaptionsView.MAX_HEIGHT + 2, "older lines leave at the top"
    image = W.render(panel.captions, 1.0).toImage()
    assert not image.isNull()

    # a new conversation starts with a clean page; the last one stays readable after it ends
    ctx.bridge.liveState.emit("off", "")
    assert panel.captions.lines()
    ctx.bridge.liveState.emit("connecting", "")
    assert panel.captions.lines() == []


def test_captions_read_right_to_left(app, ctx, keep):
    arabic = "افتح مجلد التنزيلات ورتّب الملفات حسب التاريخ"
    assert SG.text_is_rtl(arabic) and not SG.text_is_rtl("open downloads") and not SG.text_is_rtl("123 ok")
    assert SG.text_is_rtl("2024 " + arabic), "digits have no direction; the first letter decides"
    view = L.CaptionsView()
    keep(view)
    view.add("you", arabic, True)
    view.add("voxling", "Done.", True)
    layout = view._layout(view.entries[0], 300)
    option = layout.textOption()
    assert option.textDirection() == Qt.LayoutDirection.RightToLeft
    assert option.alignment() & Qt.AlignmentFlag.AlignRight
    assert view._layout(view.entries[1], 300).textOption().textDirection() == Qt.LayoutDirection.LeftToRight
    view.resize(400, view.heightForWidth(400))
    assert not W.render(view, 1.25).toImage().isNull()


def test_usage_shows_the_time_and_a_calm_line_before_the_end(app, ctx, keep):
    assert L.usage_lines({"seconds": 84, "silence_left_s": None}) == ("1:24", "")
    assert L.usage_lines({"seconds": 3725, "silence_left_s": 41}) == ("1:02:05", "")
    assert L.usage_lines({"seconds": 90, "silence_left_s": 14.4}) == ("1:30", "Ending in 14 s unless you speak")
    assert L.usage_lines({"seconds": "x", "silence_left_s": "y"}) == ("0:00", "")
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.liveState.emit("listening", "")
    ctx.bridge.liveUsage.emit({"seconds": 84, "cost_usd": 0.07, "silence_left_s": 41})
    assert panel.live.elapsed == "1:24" and panel.usage_line.isHidden()
    ctx.bridge.liveUsage.emit({"seconds": 101, "silence_left_s": 20})
    assert is_shown(panel.usage_line) and panel.usage_line.text() == "Ending in 20 s unless you speak"
    ctx.bridge.liveUsage.emit({"seconds": 102, "silence_left_s": None})
    assert panel.usage_line.isHidden(), "speaking again clears it"
    ctx.bridge.liveUsage.emit({"seconds": 140, "silence_left_s": 5})
    ctx.bridge.liveState.emit("off", "")
    assert panel.usage_line.isHidden() and panel.live.elapsed == ""
    ctx.bridge.liveUsage.emit("not a dict")  # ignored


def test_typing_still_works_while_talking(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    submitted = Spy(ctx.bridge.submitRequested)
    ctx.bridge.liveState.emit("listening", "")
    assert is_shown(panel.ask_box) and panel.edit.placeholderText() == "Or type a request"
    panel.set_text("open notepad")
    panel.send.click()
    assert submitted.calls == [("open notepad",)]


# --------------------------------------------------------------------------- settings: the new fields


def test_let_screenshots_show_voxling_applies_and_saves(app, ctx, keep, monkeypatch):
    """Settings > General: the switch reaches every window at once and is saved; on by default."""
    from voxling.win import capture

    applied: list[bool] = []
    monkeypatch.setattr(capture, "set_own_windows_shown", applied.append)
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    assert win.screenshots.isChecked() is True
    win.screenshots.click()
    assert ctx.settings.screenshots_show_voxling is False and applied == [False] and len(saved) == 1
    win.screenshots.click()
    assert ctx.settings.screenshots_show_voxling is True and applied == [False, True]


def test_screen_capture_choice_applies_and_saves(app, ctx, keep, monkeypatch):
    """Settings > General: how the screen is copied; the next grab uses it, and it is saved."""
    from voxling.win import capture

    applied: list[str] = []
    monkeypatch.setattr(capture, "set_capture_backend", applied.append)
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    assert win.capture_backend.data() == "auto"
    win.capture_backend.setCurrentIndex(win.capture_backend.findData("gdi"))
    assert ctx.settings.capture_backend == "gdi" and applied == ["gdi"] and len(saved) == 1


def test_conversation_and_look_settings_apply_at_once(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    saved = Spy(ctx.bridge.settingsSaved)
    s = ctx.settings
    assert win.interaction.value() == "live" and "talk the way you would to a person" in \
        win.interaction_row.description_label.text()

    def changed(action, name: str, value) -> None:
        before = len(saved)
        action()
        assert getattr(s, name) == value, name
        assert len(saved) > before, f"{name} did not emit settingsSaved"

    changed(lambda: win.interaction.set_value("push", emit=True), "interaction", "push")
    assert "Hold the shortcut" in win.interaction_row.description_label.text()
    assert win.talk_row.title_label.text() == "Hold to talk"
    changed(lambda: win.interaction.set_value("live", emit=True), "interaction", "live")
    assert win.talk_row.title_label.text() == "Start or end a conversation"
    # the voice is a list of Google's voices, "Default" first
    assert win.live_voice.data() == "" and win.live_voice.currentText().startswith("Default")
    assert win.live_voice.count() == 31
    changed(lambda: win.live_voice.setCurrentIndex(win.live_voice.findData("Kore")), "live_voice", "Kore")
    changed(lambda: win.live_voice.setCurrentIndex(0), "live_voice", "")
    for value in ("headphones", "speakers", "auto"):
        changed(lambda v=value: win.live_speaker.set_value(v, emit=True), "live_speaker", value)
        assert win.speaker_row.description_label.text().endswith(".")
    assert len({win_text for win_text in (
        __import__("voxling.ui.settings", fromlist=["SPEAKER_HELP"]).SPEAKER_HELP.values())}) == 3
    changed(win.live_captions.click, "live_captions", False)
    changed(win.live_silence_end_s.plus.click, "live_silence_end_s", 70)
    changed(win.live_max_minutes.minus.click, "live_max_minutes", 19)
    # With Claude chosen, conversations go through Claude itself unless the user picks Gemini Live with a
    # saved Gemini key: then the field shows Gemini's model.
    ctx.secrets.set("gemini", "saved-gemini-key")
    ctx.settings.live_engine = "gemini"
    win.refresh()
    assert win.live_model.isEnabled() and "Gemini" in win.live_model_row.description_label.text()
    win.live_model.setText("gemini-4-live-preview")
    changed(win.live_model.editingFinished.emit, "live_model", "gemini-4-live-preview")
    win.live_model.setText("")
    changed(win.live_model.editingFinished.emit, "live_model", Settings().live_model)

    changed(win.glass.click, "glass", False)
    assert win.backdrop.enabled is False, "frosted glass right away"
    changed(win.glass.click, "glass", True)
    changed(lambda: win.motion.set_value("on", emit=True), "motion", "on")
    assert motion.enabled()
    changed(lambda: win.motion.set_value("off", emit=True), "motion", "off")
    assert not motion.enabled() and win.motion_row.description_label.text() == "Everything changes in one step."
    changed(lambda: win.motion.set_value("system", emit=True), "motion", "system")

    s.interaction, s.live_speaker, s.live_captions = "push", "speakers", True
    before = len(saved)
    ctx.bridge.settingsChanged.emit()
    assert len(saved) == before, "re-reading does not save"
    assert win.interaction.value() == "push" and win.live_speaker.value() == "speakers"
    assert win.live_captions.isChecked()


def test_no_jargon_where_a_user_reads(app, ctx, keep):
    import re

    windows = [SettingsWindow(ctx), Onboarding(ctx), Panel(ctx), HistoryWindow(ctx)]
    for w in windows:
        keep(w)
    words = []
    for w in windows:
        for lab in w.findChildren(type(W.label(""))):
            words.append(lab.text())
        for b in w.findChildren(QPushButton):
            words.append(b.text())
    words += [W.provider_note(info) for info in W.catalog()]
    # Another program's own button, named in quotes so it can be found ("Create API key" on
    # Google's page), is not Voxling's jargon.
    text = re.sub(r'"[^"]*"', "", " ".join(words))
    for bad in (" API", "token", "WebSocket", "VAD", "model spec"):
        assert bad not in text, bad


# --------------------------------------------------------------------------- setup: consent


def test_setup_asks_consent_to_listen_and_act(app, keep):
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True, provider="demo:"), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    assert STEP_NAMES[MODEL_STEP] == "model" and STEP_NAMES[ACTING_STEP] == "acting"
    assert ob.go_to(ACTING_STEP) and ob.step_name() == "acting"
    assert ob.next.text() == "Next" and ob.next.isEnabled()
    assert not ob.mouse.isChecked() and not ob.camera.isChecked(), "the mouse and the camera start off"
    # Going on with both off changes nothing: Voxling keeps asking once a session
    ob.next.click()
    assert ob.step_name() == "memory"
    assert ctx.settings.drive_allowed is False and ctx.settings.drive_fallback == "session"
    assert ctx.settings.camera_allowed is False
    ob.back.click()
    saved = Spy(ctx.bridge.settingsSaved)
    ob.mouse.click()
    ob.camera.click()
    assert ctx.settings.drive_allowed is False, "a toggle decides nothing until the step is left"
    ob.next.click()
    assert ctx.settings.drive_allowed is True and ctx.settings.drive_fallback == "always"
    assert ctx.settings.camera_allowed is True and len(saved) >= 1
    # turned off again: back to asking once a session
    ob.back.click()
    ob.mouse.click()
    ob.next.click()
    assert ctx.settings.drive_fallback == "session"


def test_setup_leads_with_gemini_and_says_one_key_does_everything(app, keep):
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True), MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MODEL_STEP)
    assert ob.provider.itemData(0) == "gemini" and ob.vendor() == "gemini"
    assert "One Gemini key from Google does everything" in ob.provider_note.text()
    assert ob.provider.itemText(0) == "Google (recommended)", "the service is called Google where a user reads it"
    assert not ob.next.isEnabled() and ob.gate_hint.isHidden(), "the footer's links say what else there is"
    assert is_shown(ob.footer_links) and is_shown(ob.demo_link) and is_shown(ob.other_link)
    assert is_shown(ob.google_steps) and ob.others.isHidden(), "Google's steps up front, other services behind a link"


# --------------------------------------------------------------------------- tray: live items


def test_tray_starts_and_ends_a_conversation(app, ctx, keep):
    tray = Tray(ctx)
    tray.start()
    for w in tray.windows():
        keep(w)
    toggles = Spy(ctx.bridge.liveToggleRequested)
    assert tray.menu.actions()[0] is tray.live_action and tray.live_action.text() == "Start talking"
    tray.live_action.trigger()
    assert len(toggles) == 1
    ctx.bridge.liveState.emit("hearing", "")
    assert tray.live_action.text() == "End conversation"
    assert tray.state() == "listening" and "conversation" in tray.tooltip()
    ctx.bridge.liveState.emit("acting", "Clicking Send")
    assert tray.state() == "busy"
    ctx.bridge.liveState.emit("off", "")
    assert tray.live_action.text() == "Start talking" and tray.state() == "idle"
    ctx.settings.interaction = "push"
    ctx.bridge.settingsChanged.emit()
    assert not tray.live_action.isVisible(), "hold to talk has no conversation to start"
    assert tray.tooltip().splitlines()[0] == "Voxling: idle. Hold Ctrl+Win to talk."


# --------------------------------------------------------------------------- motion


def test_with_motion_off_every_change_is_one_step(app, ctx, keep):
    assert not motion.enabled()
    toggle = W.Toggle()
    keep(toggle)
    toggle.show()
    toggle.click()
    assert toggle.thumb_position() == 1.0
    seg = W.Segmented([("a", "A"), ("b", "B"), ("c", "C")], "a")
    keep(seg)
    seg.show()
    seg.set_value("c", emit=True)
    assert seg.thumb_position() == 2.0
    nav = W.NavRail(["One", "Two", "Three"])
    keep(nav)
    nav.show()
    nav.setCurrentRow(2)
    assert nav.thumb_position() == 2.0
    button = W.button("Go")
    keep(button)
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.fx.press == 1.0
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    assert button.fx.press == 0.0

    win = SettingsWindow(ctx)
    keep(win)
    win.present()
    assert win.isVisible() and win.appear == 1.0 and not win.is_animating()
    win.open_page("privacy")
    assert win.stack.currentIndex() == [k for k, _ in PAGES].index("privacy")
    win.dismiss()
    assert not win.isVisible(), "leaving is immediate too"


def _wait_for(cond, timeout_ms: int) -> bool:
    """Process events until ``cond()`` is true or the time runs out (PySide has no qWaitFor)."""
    import time as _time

    end = _time.monotonic() + timeout_ms / 1000
    while _time.monotonic() < end:
        if cond():
            return True
        QTest.qWait(10)
    return bool(cond())


def test_with_motion_on_panes_grow_in_and_controls_ease(app, ctx, keep):
    ctx.settings.motion = "on"
    win = SettingsWindow(ctx)
    keep(win)
    assert motion.enabled()
    win.present()
    assert win.isVisible() and win.is_animating() and win.appear < 1.0, "it arrives, growing from 0.94"
    # Real timers: under a loaded test run (or on a slow CI machine) frames can come late, so wait for
    # the end of the motion (up to 10 s) rather than a fixed time. 3 s was too short on GitHub's runner.
    assert _wait_for(lambda: win.appear == pytest.approx(1.0) and not win.is_animating(), 10000)
    toggle = win.live_captions
    toggle.click()
    assert 0.0 < toggle.thumb_position() <= 1.0 or toggle.thumb_position() == 1.0
    assert _wait_for(lambda: toggle.thumb_position() in (0.0, 1.0), 10000)
    win.close()
    assert win.isVisible(), "closing plays the leaving motion first"
    assert _wait_for(lambda: not win.isVisible(), 10000)


def test_history_rows_arriving_together_stagger_within_150_ms(app, ctx, keep):
    assert [SG.stagger_delay(i) for i in range(8)] == [0, 30, 60, 90, 120, 150, 150, 150]
    hist = HistoryWindow(ctx)
    keep(hist)
    assert hist.row_alpha(5) == 1.0, "with motion off every row is there at once"


# --------------------------------------------------------------------------- the glass


def test_glass_is_frosted_when_the_backdrop_is_off(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    win.show()
    assert win.backdrop.enabled is False, "offscreen there is no screen to see through"
    img = W.render(win).toImage()
    assert pane_color(win, img, 1.0).alpha() >= 250
    ctx.settings.glass = False
    ctx.bridge.settingsChanged.emit()
    assert win.glass_on is False
    assert pane_color(win, W.render(win).toImage(), 1.0).alpha() >= 250, "frosted looks finished too"
    panel = Panel(ctx)
    keep(panel)
    assert panel.glass_on is False


def test_windows_are_frameless_glass_with_their_own_captions(app, ctx, keep):
    for cls in (SettingsWindow, HistoryWindow, Onboarding, Panel):
        w = cls(ctx)
        keep(w)
        assert w.windowFlags() & Qt.WindowType.FramelessWindowHint, cls.__name__
        assert w.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert w.layout().contentsMargins().left() == glass.shadow_margin(), "room for the shadow"
        assert w.property("voxlingGlass") is True
        assert w.close_button is not None
    win = SettingsWindow(ctx)
    keep(win)
    win.present()
    win.close_button.clicked.emit()
    assert not win.isVisible()
    win.present()
    QTest.keyClick(win, Qt.Key.Key_Escape)
    assert not win.isVisible(), "Esc closes"
    win.present()
    QTest.keyClick(win, Qt.Key.Key_F4, Qt.KeyboardModifier.AltModifier)
    assert not win.isVisible(), "Alt+F4 closes"
    assert win.resizable and win.minimumWidth() > 800


def test_ink_on_glass_holds_its_contrast():
    def lum(c: QColor) -> float:
        def ch(v: float) -> float:
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        return 0.2126 * ch(c.redF()) + 0.7152 * ch(c.greenF()) + 0.0722 * ch(c.blueF())

    def ratio(a: QColor, b: QColor) -> float:
        la, lb = sorted((lum(a), lum(b)), reverse=True)
        return (la + 0.05) / (lb + 0.05)

    worst = {"light": QColor.fromRgbF(glass.TARGET_LUMA_LIGHT, glass.TARGET_LUMA_LIGHT, glass.TARGET_LUMA_LIGHT),
             "dark": QColor.fromRgbF(glass.TARGET_LUMA_DARK, glass.TARGET_LUMA_DARK, glass.TARGET_LUMA_DARK)}
    for name in ("light", "dark"):
        p = theme.palette(name)
        for tone in ("text", "muted", "accent", "danger", "ok"):
            assert ratio(SG.ink(tone, p), worst[name]) >= 4.5, (name, tone)
        assert ratio(SG.ink("warn", p), worst[name]) >= 3.0, (name, "warn")
        top, bottom = SG.accent_fill(p)
        assert ratio(SG.ink("on-accent", p), bottom) >= 4.5, (name, "text on the primary button")


# --------------------------------------------------------------------------- every control: states, and nothing stock

STOCK = (QPushButton, QComboBox, QSpinBox, QSlider, QListWidget, QCheckBox, QRadioButton, QToolButton, QMenu,
         QScrollBar, QLineEdit)
GLASS_OK = (W.GlassButton, W.Combo, W._Spin, W.Slider, SG.GlassMenu, SG.GlassScrollBar, W.GlassLineEdit)


def test_no_stock_control_inside_a_pane(app, ctx, keep):
    ctx.secrets.delete("anthropic")
    windows = [Panel(ctx), SettingsWindow(ctx), HistoryWindow(ctx), Onboarding(ctx)]
    tray = Tray(ctx)
    tray._build_menu()
    for w in windows:
        keep(w)
    pump(app)
    def inside_combo(widget) -> bool:  # QComboBox keeps a list it never shows: Combo opens a GlassMenu
        q = widget.parent()
        while q is not None:
            if isinstance(q, W.Combo):
                return True
            q = q.parent()
        return False

    for w in windows:
        for child in w.findChildren(QWidget):
            if isinstance(child, STOCK) and not isinstance(child, GLASS_OK) and not inside_combo(child):
                if isinstance(child, QListWidget) and child is getattr(w, "list", None):
                    assert isinstance(child.itemDelegate(), __import__("voxling.ui.history", fromlist=["RunRows"]).RunRows)
                    assert isinstance(child.verticalScrollBar(), SG.GlassScrollBar)
                    continue
                pytest.fail(f"{type(w).__name__} shows a stock {type(child).__name__}: {child.objectName()!r}")
    assert isinstance(tray.menu, SG.GlassMenu)


def _render_differs(widget, change) -> bool:
    widget.resize(widget.sizeHint().expandedTo(QSize(60, 30)))
    before = W.render(widget, 1.0).toImage()
    change()
    after = W.render(widget, 1.0).toImage()
    return before != after


CONTROLS = {
    "primary": lambda: W.button("Allow", "primary"),
    "secondary": lambda: W.button("Replace"),
    "ghost": lambda: W.button("Back", "ghost"),
    "stop": lambda: W.button("Stop", "stop"),
    "example": lambda: W.button("Open Notepad", "example"),
    "icon": lambda: W.IconButton("settings", "Settings"),
    "field": lambda: W.GlassLineEdit("Kore"),
    "search": lambda: W.SearchField(),
    "combo": lambda: W.Combo(),
    "toggle": lambda: W.Toggle(),
    "segmented": lambda: W.Segmented([("a", "A"), ("b", "B")]),
    "checkbox": lambda: W.CheckBox("I understand"),
    "radio": lambda: W.RadioCard("a", "Background", "Works inside the app."),
    "slider": lambda: W.Slider(0, 10, 5),
    "nav": lambda: W.NavRail(["One", "Two"]),
    "live": lambda: L.LiveButton(),
    "mic": lambda: W.MicButton(64, wide=True),
    "shortcut": lambda: W.ShortcutField("ctrl+win").field,
    "caption": lambda: SG.CaptionButton("close", "Close"),
}


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_every_control_shows_hover_press_focus_and_disabled(app, keep, name):
    W.use_theme("light")
    w = CONTROLS[name]()
    keep(w.window())
    if name == "nav":
        w.setCurrentRow(0)
    fx = w.fx
    assert isinstance(fx, SG.Fx)
    assert _render_differs(w, lambda: fx._h.set(1.0)), "hover"
    fx._h.set(0.0)
    if name not in ("field", "search", "combo", "nav", "segmented", "slider", "shortcut"):
        assert _render_differs(w, lambda: fx._p.set(1.0)), "press"
        fx._p.set(0.0)
    assert _render_differs(w, lambda: fx.force_focus_ring(True)), "focus"
    fx.force_focus_ring(False)
    assert _render_differs(w, lambda: w.setEnabled(False)), "disabled"


def test_busy_and_error_states(app, keep):
    b = W.button("Test")
    keep(b)
    assert _render_differs(b, lambda: b.set_busy(True))
    assert not b.isEnabled() and b.busy
    b.set_busy(False)
    assert b.isEnabled()
    assert _render_differs(b, lambda: b.set_error(True))
    f = W.GlassLineEdit("x")
    keep(f)
    assert _render_differs(f, lambda: f.set_error(True))
    QTest.keyClicks(f, "y")
    assert not f.error, "typing clears the error"


def test_menus_and_tooltips_are_glass(app, ctx, keep):
    combo = W.Combo()
    keep(combo)
    combo.set_items([("a", "Automatic"), ("b", "Speakers")], "a")
    picked = Spy(combo.activated)
    combo.showPopup()
    assert isinstance(combo.menu, SG.GlassMenu)
    acts = combo.menu.actions()
    assert [a.text() for a in acts] == ["Automatic", "Speakers"] and acts[0].isChecked()
    acts[1].trigger()
    assert combo.data() == "b" and picked.last == (1,)
    combo.hidePopup()
    tip = SG.GlassTip()
    keep(tip)
    tip.set_text("Start a conversation.")
    assert tip.width() > 2 * glass.shadow_margin()
    assert not W.render(tip).toImage().isNull()
    SG.install_glass_tooltips()
    assert SG._tip_filter is not None


def test_text_fields_have_a_lapis_caret(app):
    f = W.GlassLineEdit("abc")
    assert f.style().pixelMetric(SG.QStyle.PixelMetric.PM_TextCursorWidth, None, f) == 0, "Qt's caret is hidden"
    panel_edit = __import__("voxling.ui.panel", fromlist=["AskEdit"]).AskEdit()
    assert panel_edit.cursorWidth() == 0
    assert SG.selection_color(theme.LIGHT).alpha() < 255, "selection is a tint of lapis, not a block"


# --------------------------------------------------------------------------- design review: contrast, plain words, the orb


def test_transcript_text_is_never_painted_faded(app, keep, monkeypatch):
    """Older turns are readable or gone: no caption text is painted below 0.85 opacity."""
    view = L.CaptionsView()
    keep(view)
    for i in range(L.CaptionsView.KEEP):
        who = "you" if i % 2 else "voxling"
        view.add(who, f"Turn {i}: " + "a fairly long sentence that wraps over more than one line " * 2, True)
    view.add("you", "and one still being heard", False)
    view.resize(400, view.heightForWidth(400))
    plan = view.paint_plan()
    assert plan, "the newest turns are shown"
    assert plan[-1][0] is view.entries[-1]
    assert all(opacity >= L.CaptionsView.MIN_OPACITY for _e, _r, opacity, _a, _b in plan)
    assert len(plan) < len(view.entries), "what does not fit at the top is left out"
    for e, rect, _o, first, last in plan:
        layout = view._layout(e, rect.width() - (2 * view.BUBBLE_PAD[0] if e.who == "you" else 0))
        assert rect.y() + (view.BUBBLE_PAD[1] if e.who == "you" else 0) + layout.lineAt(first).y() >= -0.01, \
            "no text line is cut at the top"
        assert 0 <= first < last

    seen: list[float] = []

    class Recording(L.QPainter):
        def setOpacity(self, value):  # noqa: N802
            seen.append(float(value))
            super().setOpacity(value)

    monkeypatch.setattr(L, "QPainter", Recording)
    assert not W.render(view, 1.0).toImage().isNull()
    assert seen and min(seen) >= 0.85, min(seen)


def test_the_ask_placeholder_uses_the_readable_ink(app, ctx, keep):
    panel = Panel(ctx)
    keep(panel)
    from PySide6.QtGui import QPalette

    assert panel.edit.palette().color(QPalette.ColorRole.PlaceholderText) == SG.ink("muted")
    assert SG.ink_hex("muted") == theme.TEXT_MUTED_ON_GLASS["light"].lower()
    ctx.settings.theme = "dark"
    ctx.bridge.settingsChanged.emit()
    assert panel.edit.palette().color(QPalette.ColorRole.PlaceholderText).name() == \
        theme.TEXT_MUTED_ON_GLASS["dark"].lower()


def _luminance(c: QColor) -> float:
    def ch(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.redF()) + 0.7152 * ch(c.greenF()) + 0.0722 * ch(c.blueF())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_filled_controls_hold_white_text_at_every_point():
    white = QColor("#FFFFFF")
    for t in (theme.LIGHT, theme.DARK):
        for top, bottom in (SG.danger_fill(t),):
            assert _contrast(top, white) >= 4.5 and _contrast(bottom, white) >= 4.5, t.name
    top, bottom = SG.accent_fill(theme.LIGHT)
    assert _contrast(top, white) >= 4.5 and _contrast(bottom, white) >= 4.5
    top, bottom = SG.accent_fill(theme.DARK)
    ink = SG.ink("on-accent", theme.DARK)
    assert _contrast(top, ink) >= 4.5 and _contrast(bottom, ink) >= 4.5


OWNED_UI = ("widgets", "panel", "onboarding", "settings", "history", "tray", "demo_shell", "shell_glass", "shell_live")


def _user_strings(module_name: str) -> list[str]:
    """Every string literal in a module except docstrings (which no user reads)."""
    import ast
    import inspect

    module = __import__(f"voxling.ui.{module_name}", fromlist=["x"])
    tree = ast.parse(inspect.getsource(module))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings]


def test_modes_have_plain_names_everywhere_a_user_reads(app, ctx, keep):
    import re

    assert W.MODE_LABELS == {"dry-run": "Practice", "background": "In the background", "drive": "Use my mouse",
                             "guide": "Show me how"}
    assert W.MODE_ORDER == ("dry-run", "background", "drive", "guide"), "the stored values do not change"
    jargon = re.compile(r"\bDrive\b|\bDry[- ]?run\b|\bdry run\b|\bBackground\b(?! noise| skills)|Answered by|Models\b")  # "Background noise" is sound and "Background skills" jobs done directly, not the mode
    for name in OWNED_UI:
        for text in _user_strings(name):
            assert not jargon.search(text), f"{name}: {text!r}"

    # and what the windows actually show
    win = SettingsWindow(ctx)
    keep(win)
    assert [win.mode.itemText(i) for i in range(win.mode.count())] == list(W.MODE_LABELS.values())
    assert dict(PAGES)["models"] == "Your key"
    win.open_page("Your key")
    assert win.page() == "models"
    ob = Onboarding(ctx)
    keep(ob)
    assert {c.title for c in ob.mode_cards.values()} == {"In the background", "Practice", "Show me how"}
    shown = " ".join(w.text() for w in ob.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
                     and isinstance(w.text(), str))
    assert not jargon.search(shown) and "dry run" not in shown.lower()


def test_setup_shows_the_model_only_for_another_service(app, keep):
    ctx = AppContext(Settings(theme="light", disclosure_accepted=True, provider="gemini:gemini-4-hydrogen"),
                     MemSecrets(), Bridge())
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MODEL_STEP)
    assert ob.model.isHidden() and ob.model_label.isHidden(), "the recommended service needs no model choice"
    assert ob.provider.currentText() == "Google (recommended)"
    ob.provider.setCurrentIndex(ob.provider.findData("anthropic"))
    assert is_shown(ob.model) and is_shown(ob.model_label)


def test_history_never_shows_a_model_id(app, ctx, keep):
    make_runs()
    hist = HistoryWindow(ctx)
    keep(hist)
    from PySide6.QtWidgets import QLabel

    for row in range(hist.list.count()):
        hist.list.setCurrentRow(row)
        texts = " ".join(lab.text() for lab in hist.findChildren(QLabel))
        assert "claude-" not in texts and "gemini-" not in texts and "Answered by" not in texts


def test_tray_icon_is_the_orb_tinted_by_state(app):
    assert W.TRAY_STATES == ("idle", "listening", "busy", "attention", "error", "done")

    def body(state: str, size: int = 32) -> QColor:
        img = W.tray_icon(state, 0).pixmap(size, size).toImage()
        r = g = b = n = 0
        for y in range(size // 2, size - size // 4):  # the lower half, clear of the highlight dot
            for x in range(size // 3, size - size // 3):
                c = img.pixelColor(x, y)
                if c.alpha() > 240:
                    r, g, b, n = r + c.red(), g + c.green(), b + c.blue(), n + 1
        assert n > 0, state
        return QColor(r // n, g // n, b // n)

    for state in W.TRAY_STATES:
        for size in (16, 32):
            img = W.tray_icon(state, 0).pixmap(size, size).toImage()
            assert img.pixelColor(0, 0).alpha() == 0, "a round drop, not a tile"
            assert img.pixelColor(size // 2, size // 2).alpha() > 240, state
            # a highlight dot at the top left of the drop
            hx, hy = int(size * 0.5 - size * 0.44 * 0.36), int(size * 0.5 - size * 0.44 * 0.40)
            assert img.pixelColor(hx, hy).lightnessF() > img.pixelColor(size // 2, int(size * 0.7)).lightnessF()
            # a deep outline holds it on a light taskbar, a bright body on a dark one
            edge = img.pixelColor(size // 2, 1 if size == 16 else 1)
            assert _contrast(edge, QColor("#F3F3F3")) >= 3.0 or edge.alpha() < 128, (state, size)
            assert _contrast(body(state, 32), QColor("#1F1F1F")) >= 2.0, state

    red, green = body("error"), body("done")
    assert red.red() > red.green() + 40 and green.green() > green.red() + 40
    amber = body("attention")
    assert amber.red() > amber.blue() + 60 and amber.green() > amber.blue() + 30
    busy, listening = body("busy"), body("listening")
    for orange in (busy, listening):  # the orb's orange
        assert orange.red() > orange.green() + 60 and orange.green() > orange.blue(), orange.name()
    # Both are orange, so they carry the orb's marks: a ring of light (listening), the S swirl (busy).
    marks = {st: W.tray_icon(st, 0).pixmap(32, 32).toImage() for st in ("idle", "listening", "busy")}
    assert marks["listening"] != marks["busy"] and marks["listening"] != marks["idle"] and marks["busy"] != marks["idle"]
    idle = body("idle")
    assert max(idle.red(), idle.green(), idle.blue()) - min(idle.red(), idle.green(), idle.blue()) < \
        max(listening.red(), listening.green(), listening.blue()) - min(listening.red(), listening.green(), listening.blue()), \
        "idle is dimmed"
    assert W.tray_icon("busy", 0).pixmap(32, 32).toImage() != W.tray_icon("busy", 3).pixmap(32, 32).toImage()


def test_window_mark_is_the_glass_orb(app):
    light = SG.orb_pixmap(24, 1.0, dark=False)
    assert SG.orb_pixmap(24, 1.0, dark=False) is light, "cached per size, ratio and theme"
    assert SG.orb_pixmap(24, 1.0, dark=True) is not light
    assert SG.orb_pixmap(24, 1.25, dark=False).width() == 30
    img = light.toImage()
    assert img.pixelColor(0, 0).alpha() == 0 and img.pixelColor(12, 11).alpha() > 200
    frame = SG.orb_still_frame("idle")
    assert frame.radius > 0 and frame.opacity == 1.0


def test_live_button_shows_the_orb_only_while_a_conversation_is_on(app, ctx, keep):
    motion.set_preference("off")
    panel = Panel(ctx)
    keep(panel)
    live = panel.live
    live.resize(420, live.HEIGHT)
    W.render(live, 1.0)
    assert live.frames == 0, "no orb before a conversation"
    off = W.render(live, 1.0).toImage()
    ctx.bridge.liveState.emit("listening", "")
    ctx.bridge.liveUsage.emit({"seconds": 84, "silence_left_s": None})
    on = W.render(live, 1.0).toImage()
    assert live.frames >= 1 and on != off
    assert not live._tick.isActive(), "with motion off the orb is one still"
    assert live.end_pill_rect().right() <= live.width()
    # the same treatment in both themes: see-through glass, never a filled (or inverted) capsule
    for name in ("light", "dark"):
        ctx.settings.theme = name
        ctx.bridge.settingsChanged.emit()
        img = W.render(live, 1.0).toImage()
        mid = img.pixelColor(int(live.width() * 0.55), live.height() // 2 + 20)
        assert mid.alpha() < 160, (name, mid.name(), mid.alpha())
    ctx.bridge.liveState.emit("off", "")
    frames = live.frames
    W.render(live, 1.0)
    assert live.frames == frames and not live._tick.isActive(), "nothing animates once it ends"


def test_building_a_window_never_flashes_its_pieces_as_windows(app, ctx, keep):
    """A widget shown before it has a parent opens as a window of its own for a
    moment: a flash on screen, and slow (Settings took six seconds). Building
    any window must show nothing."""
    from PySide6.QtCore import QEvent, QObject
    from voxling.ui.history import HistoryWindow
    from voxling.ui.onboarding import Onboarding
    from voxling.ui.panel import Panel

    shown: list[str] = []

    class Spy(QObject):
        def eventFilter(self, o, e):  # noqa: N802
            if e.type() == QEvent.Type.Show and getattr(o, "isWindow", lambda: False)():
                shown.append(f"{type(o).__name__}({o.objectName()})")
            return False

    spy = Spy()
    app.installEventFilter(spy)
    try:
        for make in (SettingsWindow, Onboarding, HistoryWindow, Panel):
            shown.clear()
            keep(make(ctx))
            assert shown == [], f"{make.__name__} showed {shown} while being built"
    finally:
        app.removeEventFilter(spy)


def test_the_glass_tooltip_never_takes_the_mouse(app):
    """Its shadow margin reaches under the pointer: if it took the mouse, the
    widget under it would lose hover and the tip would blink on and off."""
    from voxling.ui.shell_glass import GlassTip

    tip = GlassTip()
    assert tip.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    tip.deleteLater()


def test_quitting_is_never_cancelled_by_an_open_window(app, ctx, keep):
    """Qt cancels a quit when a window refuses to close; glass windows refuse at first to play their
    leaving motion. While quitting they must close at once (the orb stayed after Quit)."""
    ctx.settings.motion = "on"
    win = SettingsWindow(ctx)
    keep(win)
    win.present()
    assert win.isVisible()
    assert not win.close() or not win.isVisible() or win._leaving, "normally it plays the leaving motion"
    win._leaving = False
    win.present()
    try:
        SG.set_quitting()
        assert win.close() is True and not win.isVisible(), "while quitting it closes at once"
    finally:
        SG._quitting = False


# --------------------------------------------------------------------------- the accent: the logo's orange


def test_the_accent_is_the_logo_orange_and_holds_its_contrast():
    def hue(c: QColor) -> float:
        return c.hsvHueF() * 360.0

    brand = QColor(theme.BRAND)
    assert 10.0 <= hue(brand) <= 22.0 and brand.red() == 254, "the orange of docs/assets/voxling-logo.png"
    white, black = QColor("#FFFFFF"), QColor(theme.DARK.accent_text)
    worst_light = QColor.fromRgbF(glass.TARGET_LUMA_LIGHT, glass.TARGET_LUMA_LIGHT, glass.TARGET_LUMA_LIGHT)
    worst_dark = QColor.fromRgbF(glass.TARGET_LUMA_DARK, glass.TARGET_LUMA_DARK, glass.TARGET_LUMA_DARK)
    for p in (theme.LIGHT, theme.DARK):
        for c in (QColor(p.accent), QColor(p.accent_hover), *SG.accent_fill(p), SG.ink("accent", p)):
            assert 8.0 <= hue(c) <= 24.0 and c.red() > c.green() > c.blue(), (p.name, c.name(), "orange, not lapis")
    # white words on the light fill, at every point of the gradient and under the resting sheen
    top, bottom = SG.accent_fill(theme.LIGHT)
    for t in [i / 10 for i in range(11)]:
        mixed = QColor.fromRgbF(top.redF() * (1 - t) + bottom.redF() * t, top.greenF() * (1 - t) + bottom.greenF() * t,
                                top.blueF() * (1 - t) + bottom.blueF() * t)
        assert _contrast(mixed, white) >= 4.5, t
        if t >= 0.28:  # where the words start, the sheen (64 white at the top, gone half way) still lies over it
            a = 64 / 255 * max(0.0, 1 - t / 0.5)
            lit = QColor.fromRgbF(mixed.redF() * (1 - a) + a, mixed.greenF() * (1 - a) + a, mixed.blueF() * (1 - a) + a)
            assert _contrast(lit, white) >= 4.5, ("sheen", t)
    assert _contrast(QColor(theme.LIGHT.accent), white) >= 4.5, "stylesheet primary"
    top, bottom = SG.accent_fill(theme.DARK)
    assert _contrast(top, black) >= 4.5 and _contrast(bottom, black) >= 4.5
    assert _contrast(QColor(theme.DARK.accent), black) >= 4.5
    # accent words on glass, and the focus ring (a 3:1 boundary) on the worst glass of each theme
    assert _contrast(SG.ink("accent", theme.LIGHT), worst_light) >= 4.5
    assert _contrast(SG.ink("accent", theme.DARK), worst_dark) >= 4.5
    assert _contrast(QColor(theme.LIGHT.accent), worst_light) >= 3.0
    assert _contrast(QColor(theme.DARK.accent), worst_dark) >= 3.0


def test_the_pill_and_the_ink_use_the_orange():
    from voxling.ui import overlay_paint as OP
    from voxling.ui import overlay_pill as PILL

    white = QColor("#FFFFFF")
    for state, hex_color in PILL.ALLOW_FILL.items():
        base = QColor(hex_color)
        top = base.lighter(112)  # glass.paint_inner's fill runs from this to the base
        assert _contrast(base, white) >= 4.5 and _contrast(top, white) >= 4.5, state
    assert OP.INK.name().upper() == theme.BRAND
    # a stroke reads on a white page and on a dark app; its pale core and dark under-stroke hold it over orange
    assert _contrast(OP.INK, white) >= 3.0 and _contrast(OP.INK, QColor("#1F1F1F")) >= 3.0
    assert _contrast(OP.INK_CORE, OP.INK) >= 2.0
    # the orb is the logo's orange as liquid light; amber ("wait") and red stay clear of it, and never by colour alone
    from voxling.ui.overlay_model import LABELLED_STATES, LOOKS, SIGNS

    brand_hue = QColor(theme.BRAND).hueF() * 360.0
    for state in ("off", "connecting", "listening", "hearing", "thinking", "speaking", "acting"):
        c0, c1 = (QColor(h) for h in theme.ORB_COLORS[state][:2])
        for c in (c0, c1):
            assert c.red() > c.green() > c.blue() and abs(c.hueF() * 360.0 - brand_hue) < 12.0, (state, c.name())
    rest_hue = QColor(theme.ORB_COLORS["listening"][0]).hueF() * 360.0
    for state in ("paused", "reconnecting"):
        assert QColor(theme.ORB_COLORS[state][0]).hueF() * 360.0 - rest_hue >= 20.0, state  # a clearly yellower amber
    assert SIGNS["paused"] == "pause" and SIGNS["error"] == "error" and LOOKS["paused"].slosh == 0.0
    assert LOOKS["reconnecting"].arc_gap > 0.0 and LOOKS["connecting"].arc_gap == 0.0
    assert set(LABELLED_STATES) == {"error", "paused", "reconnecting"}


def test_window_mark_is_the_orange_v(app, keep):
    mark = W.Mark(24)
    keep(mark)
    img = W.render(mark, 1.0).toImage()
    assert img.pixelColor(0, 0).alpha() == 0
    oranges = [img.pixelColor(x, y) for x in range(24) for y in range(24) if img.pixelColor(x, y).alpha() > 200]
    assert oranges and all(c.red() > c.blue() + 100 for c in oranges), "the mark is the logo's orange"
    assert W.mark_pixmap(24, 1.25).width() == 30


# --------------------------------------------------------------------------- muting the microphone


def test_conversation_settings_bind_the_mute_button_and_noise_filter(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    s = ctx.settings
    saved = Spy(ctx.bridge.settingsSaved)
    assert win.live_mute_button.isChecked() and s.live_mute_button
    assert win.mute_button_row.title_label.text() == "Mute button beside the orb"
    assert win.live_noise_filter.value() == "standard"
    assert win.noise_row.title_label.text() == "Background noise"
    win.live_mute_button.click()
    assert s.live_mute_button is False and len(saved) == 1
    win.live_noise_filter.set_value("strong", emit=True)
    assert s.live_noise_filter == "strong" and len(saved) == 2
    assert "speak a little louder or closer to the microphone" in win.noise_row.description_label.text()
    win.live_noise_filter.set_value("standard", emit=True)
    assert s.live_noise_filter == "standard" and win.noise_row.description_label.text().endswith(".")
    s.live_mute_button, s.live_noise_filter = True, "strong"
    before = len(saved)
    ctx.bridge.settingsChanged.emit()
    assert len(saved) == before, "re-reading does not save"
    assert win.live_mute_button.isChecked() and win.live_noise_filter.value() == "strong"
    assert win.live_noise_filter._options == [("standard", "Standard"), ("strong", "Strong filter")]


def test_tray_offers_mute_only_during_a_conversation(app, ctx, keep):
    tray = Tray(ctx)
    tray.start()
    keep(tray.panel)
    asked = Spy(ctx.bridge.muteToggleRequested)
    assert not tray.mute_action.isVisible()
    ctx.bridge.liveState.emit("listening", "")
    assert tray.mute_action.isVisible() and tray.mute_action.text() == "Mute microphone"
    tray.mute_action.trigger()
    assert len(asked) == 1 and tray.mute_action.text() == "Mute microphone", "the words wait for liveMuted"
    ctx.bridge.liveMuted.emit(True)
    assert tray.muted() and tray.mute_action.text() == "Unmute microphone"
    ctx.bridge.liveMuted.emit(False)
    assert tray.mute_action.text() == "Mute microphone"
    ctx.bridge.liveMuted.emit(True)
    ctx.bridge.liveState.emit("off", "")
    assert not tray.mute_action.isVisible() and not tray.muted(), "the end of the conversation clears it"
    assert tray.mute_action.text() == "Mute microphone"


def test_panel_mute_button_during_a_conversation(app, ctx, keep):
    motion.set_preference("off")
    panel = Panel(ctx)
    keep(panel)
    asked = Spy(ctx.bridge.muteToggleRequested)
    assert panel.mute_row.isHidden(), "no conversation, nothing to mute"
    ctx.bridge.liveState.emit("listening", "")
    assert is_shown(panel.mute_row) and panel.mute_button.text() == "Mute microphone"
    off = W.render(panel.mute_button, 1.0).toImage()
    panel.mute_button.click()
    assert len(asked) == 1
    ctx.bridge.liveMuted.emit(True)
    assert panel.is_muted() and panel.mute_button.text() == "Unmute microphone"
    assert panel.mute_button.accessibleName() == "Unmute microphone"
    assert panel.live.orb.muted, "the orb in the live button shows it too"
    assert W.render(panel.mute_button, 1.0).toImage() != off
    for name in ("light", "dark"):
        ctx.settings.theme = name
        ctx.bridge.settingsChanged.emit()
        assert not W.render(panel.mute_button, 1.25).toImage().isNull()
    ctx.bridge.liveState.emit("off", "")
    assert panel.mute_row.isHidden() and not panel.is_muted() and not panel.live.orb.muted
    assert panel.mute_button.text() == "Mute microphone"
    ctx.bridge.liveMuted.emit(True)
    assert not panel.is_muted(), "no conversation: nothing is muted"


def test_mute_button_mirrors_right_to_left(app, keep):
    from voxling.ui import i18n

    b = L.MuteButton()
    keep(b)
    b.resize(b.sizeHint())
    ltr = W.render(b, 1.0).toImage()
    b.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    rtl = W.render(b, 1.0).toImage()
    assert ltr != rtl, "right to left the microphone leads on the right"
    assert i18n.mirror_rect(QRect(0, 0, 10, 10), 100, True).x() == 90


def test_a_mode_change_after_settings_was_closed_reaches_no_deleted_widgets(app, ctx, monkeypatch):
    import sys

    import shiboken6

    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *exc: errors.append(exc[1]))
    win = SettingsWindow(ctx)
    ctx.settings.mode = "background"
    ctx.bridge.modeChanged.emit("background")  # open: the page follows the new mode
    assert win.conv_mode.currentData() == "background" and not errors
    win.close()
    shiboken6.delete(win)  # delete this window now, as Qt does once a closed window's deletion comes due
    ctx.settings.mode = "guide"
    ctx.bridge.modeChanged.emit("guide")  # closed and deleted: nothing may touch its widgets
    assert not errors, errors



def test_the_conversation_model_follows_the_provider(app, ctx, keep):
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("models")
    # Claude with no key that can hear: conversations run through Claude itself, and the line says what is missing.
    assert not win.live_model.isEnabled() and "can't start yet" in win.live_model_row.description_label.text()
    ctx.secrets.set("openai", "saved-openai-key")
    ctx.settings.provider = "openai:gpt-6.1-terra"
    win.refresh()
    assert win.live_model.isEnabled() and win.live_model.text().startswith("gpt-realtime")
    assert "OpenAI" in win.live_model_row.description_label.text()
    win.live_model.setText("gpt-realtime-2.1-mini")
    win.live_model.editingFinished.emit()
    assert ctx.settings.live_models == {"openai": "gpt-realtime-2.1-mini"} and ctx.settings.live_model == Settings().live_model
    win.open_page("conversation")
    assert win.live_voice.findData("marin") >= 0 and win.live_voice.findData("Kore") < 0
    ctx.settings.provider = "gemini:gemini-4-hydrogen"
    ctx.secrets.set("gemini", "saved-gemini-key")
    win.refresh()
    assert win.live_model.text() == Settings().live_model and win.live_voice.findData("Kore") >= 0
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    win.refresh()
    assert not win.live_model.isEnabled() and "on this PC" in win.live_model_row.description_label.text()


def test_the_conversation_page_says_how_claude_and_a_local_model_hear_and_speak(app, ctx, keep, monkeypatch):
    import voxling.voice.stt as stt

    monkeypatch.setattr(stt, "local_available", lambda: False)
    ctx.settings.provider = "anthropic:claude-opus-5-5"
    ctx.secrets.set("groq", "gsk_saved_groq_key_0123")
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("conversation")
    assert not win.live_hear_row.isHidden() and not win.live_speak_row.isHidden()
    note = win.talk_note.text()
    assert "Groq" in note and "Windows voices" in note and "slower" in note
    assert win.live_engine_row.isHidden(), "no Gemini or OpenAI key: nothing else could hold it"
    ctx.secrets.set("gemini", "saved-gemini-key")
    win.refresh()
    assert not win.live_engine_row.isHidden() and win.live_engine.findData("gemini") >= 0
    win.live_engine.setCurrentIndex(win.live_engine.findData("gemini"))
    assert ctx.settings.live_engine == "gemini" and win.live_hear_row.isHidden()
    assert "quickest" in win.talk_note.text()
    win.live_engine.setCurrentIndex(win.live_engine.findData("auto"))
    win.live_hear.setCurrentIndex(win.live_hear.findData("server"))
    assert ctx.settings.live_hear == "server" and not win.speech_url_row.isHidden()
    assert "can't start yet" in win.talk_note.text()
    win.speech_url.setText("http://localhost:8000/v1")
    win.speech_url.editingFinished.emit()
    assert ctx.settings.base_urls["speech"] == "http://localhost:8000/v1"
    ctx.settings.provider = "ollama:qwen3-vl:8b"
    win.live_speak.setCurrentIndex(win.live_speak.findData("server"))
    win.refresh()
    assert "Everything stays on this PC" in win.talk_note.text() and win.live_engine_row.isHidden()


def test_the_voice_page_follows_the_provider_and_keys(app, ctx, keep, monkeypatch):
    import voxling.voice.stt as stt

    monkeypatch.setattr(stt, "local_available", lambda: False)
    ctx.settings.provider = "gemini:gemini-4-hydrogen"
    ctx.secrets.set("gemini", "saved-gemini-key")
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("voice")
    specs = [win.stt.itemData(i) for i in range(win.stt.count())]
    assert any(s.startswith("gemini:") for s in specs) and not any(s.startswith(("openai:", "groq:")) for s in specs)
    assert "Gemini" in win.stt.itemText(0) and "Google Gemini hears you" in win.voice_lead.text()
    assert win.tts_engine.findData("openai") < 0
    ctx.secrets.set("openai", "saved-openai-key")
    ctx.settings.provider = "openai:gpt-6.1-terra"
    win.refresh()
    assert "OpenAI" in win.stt.itemText(0) and "OpenAI hears you" in win.voice_lead.text()
    assert win.tts_engine.findData("openai") >= 0


def test_the_voice_page_offers_a_saved_openrouter_key(app, ctx, keep, monkeypatch):
    import voxling.voice.stt as stt

    monkeypatch.setattr(stt, "local_available", lambda: False)
    ctx.settings.provider = "anthropic:claude-opus-5-5"
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("voice")
    assert win.stt.findData("openrouter:openai/whisper-large-v3") < 0, "no key is saved"
    assert "OpenRouter key" in win.stt_status.text.text()  # one of the keys to add
    ctx.secrets.set("openrouter", "sk-or-saved-openrouter-key")
    win.refresh()
    win.open_page("models")
    win.open_page("voice")
    assert "OpenRouter" in win.stt.itemText(0) and win.stt_status.text.text() == "Voice uses your OpenRouter key."
    row = win.stt.findData("openrouter:openai/whisper-large-v3")
    assert row > 0 and win.stt.itemText(row) == "OpenRouter (uses your OpenRouter key)"
    win.stt.setCurrentIndex(row)
    assert ctx.settings.stt == "openrouter:openai/whisper-large-v3"


# --------------------------------------------------------------------------- reading answers aloud


def _voice_page(ctx, keep, provider: str, **keys):
    ctx.settings.provider = provider
    for name, value in keys.items():
        ctx.secrets.set(name, value)
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("voice")
    return win


def _items(combo) -> list[tuple[str, str]]:
    return [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]


def test_the_speaking_card_says_what_it_is_for_with_gemini(app, ctx, keep):
    win = _voice_page(ctx, keep, "gemini:gemini-4-hydrogen", gemini="saved-gemini-key")
    assert win.tts_enabled_row.description_label.text() == (
        "For typed requests and hold-to-talk. In a conversation, Voxling uses the Google Gemini voice from the "
        "Conversation page.")
    assert is_shown(win.open_conversation_voice)
    assert win.tts_engine.data() == "match"  # never chosen: the conversation's voice
    assert _items(win.tts_engine)[:2] == [("match", "Same voice as conversations"),
                                          ("windows", "Windows voices (free, stay on this PC)")]
    assert win.tts_engine_row.description_label.text() == "Sends the answer's text to Google. Costs a little."
    assert win.tts_voice.itemData(1) == "Zephyr" and win.tts_voice_row.description_label.text() == (
        "Also the voice in conversations.")
    assert "roughly" in win.tts_rate_row.description_label.text()
    # One voice for both: picking it here is the conversation voice too.
    saved = Spy(ctx.bridge.settingsSaved)
    win.tts_voice.setCurrentIndex(win.tts_voice.findData("Kore"))
    assert ctx.settings.live_voice == "Kore" and win.live_voice.data() == "Kore" and len(saved) == 1
    assert ctx.settings.tts == "match"
    # And a voice picked on the Conversation page shows here.
    win.open_page("conversation")
    win.live_voice.setCurrentIndex(win.live_voice.findData("Puck"))
    win.open_page("voice")
    assert win.tts_voice.data() == "Puck"
    win.open_conversation_voice.click()
    assert win.page() == "conversation"


def test_the_speaking_card_with_openai(app, ctx, keep):
    win = _voice_page(ctx, keep, "openai:gpt-6.1-terra", openai="saved-openai-key")
    assert "uses the OpenAI voice from the Conversation page" in win.tts_enabled_row.description_label.text()
    assert is_shown(win.open_conversation_voice)
    assert _items(win.tts_engine) == [("match", "Same voice as conversations"),
                                      ("windows", "Windows voices (free, stay on this PC)"),
                                      ("openai", "OpenAI voices (use your OpenAI key)")]
    assert win.tts_engine_row.description_label.text() == "Sends the answer's text to OpenAI. Costs a little."
    assert "marin" in [win.tts_voice.itemData(i) for i in range(win.tts_voice.count())]
    assert win.tts_rate_row.description_label.isHidden()
    win.tts_engine.setCurrentIndex(win.tts_engine.findData("openai"))
    assert ctx.settings.tts == "openai:alloy" and win.tts_voice_row.description_label.isHidden()
    win.tts_engine.setCurrentIndex(win.tts_engine.findData("match"))
    assert ctx.settings.tts == "match"


def test_the_speaking_card_with_another_provider(app, ctx, keep):
    win = _voice_page(ctx, keep, "ollama:qwen3-vl:8b")
    assert win.tts_enabled_row.description_label.text() == "For typed requests and hold-to-talk."
    assert win.open_conversation_voice.isHidden()
    assert _items(win.tts_engine)[0] == ("match", "Same voice as conversations")
    assert "Windows voices read these answers" in win.tts_engine_row.description_label.text()
    assert _items(win.tts_voice)[0] == ("", "System default")  # the Windows voice reads, so its voices show
    win.tts_voice.setCurrentIndex(win.tts_voice.findData("voice-2"))
    assert ctx.settings.tts_voice == "voice-2" and ctx.settings.live_voice == ""


def test_the_speaking_card_without_the_conversation_key(app, ctx, keep):
    win = _voice_page(ctx, keep, "gemini:gemini-4-hydrogen")  # Gemini chosen, no key saved yet
    assert win.tts_engine_row.description_label.text() == "No Gemini key is saved, so Windows voices read the answers."


def test_an_explicit_windows_choice_is_kept(app, ctx, keep):
    ctx.settings.tts = "windows"
    saved = Spy(ctx.bridge.settingsSaved)
    win = _voice_page(ctx, keep, "gemini:gemini-4-hydrogen", gemini="saved-gemini-key")
    assert win.tts_engine.data() == "windows" and ctx.settings.tts == "windows" and len(saved) == 0
    assert win.tts_engine_row.description_label.isHidden()
    assert _items(win.tts_voice)[0] == ("", "System default")


class _FakeVoice:
    name = "fake"

    def __init__(self, *a, **kw):
        self.texts: list[str] = []

    def synth(self, text):
        from voxling.voice.tts import Audio

        self.texts.append(text)
        return Audio(b"\1\0" * 400, 16000, 1)


class _SilentPlayer:
    def __init__(self, *a, **kw):
        self.played = 0

    def play(self, pcm, rate, channels, cancelled):
        self.played += 1
        return True

    def halt(self):
        pass

    def close(self):
        pass


@pytest.mark.parametrize("fails", [False, True])
def test_test_voice_uses_the_chosen_engine(app, ctx, keep, monkeypatch, fails):
    from voxling.core.types import ProviderError
    from voxling.voice import tts

    spoken: list[tuple[str, str]] = []

    def gemini_synth(self, text):
        spoken.append((self.voice, text))
        if fails:
            raise ProviderError("Google is rate limiting this key.", status=429)
        return tts.Audio(b"\1\0" * 400, 24000, 1)

    windows = _FakeVoice()
    monkeypatch.setattr(tts, "SoundDevicePlayer", _SilentPlayer)  # never the speakers
    monkeypatch.setattr(tts, "WinRTSynth", lambda *a, **kw: windows)
    monkeypatch.setattr(tts, "SapiSpeaker", lambda *a, **kw: None)
    monkeypatch.setattr(tts.GeminiSynth, "synth", gemini_synth)
    monkeypatch.setattr(tts.GeminiSynth, "prewarm", lambda self: None)
    ctx.settings.live_voice = "Kore"
    win = _voice_page(ctx, keep, "gemini:gemini-4-hydrogen", gemini="saved-gemini-key")
    win.test_voice.click()
    assert win._tts.name == "gemini"
    note = win.voice_rows[-1].description_label
    # Waits without a nested event loop (QTest.qWait): that would run the deferred deletes earlier
    # tests left, which can crash. The speech threads need no events; the note's timer fires below.
    assert win._tts.wait_idle(5)
    assert spoken == [("Kore", "Hello. This is how Voxling sounds.")]
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and (not fails or "did not answer" not in note.text()):
        app.processEvents()
        time.sleep(0.02)
    if fails:
        assert windows.texts == ["Hello. This is how Voxling sounds."]
        assert note.text() == "Google Gemini did not answer, so a Windows voice spoke instead."
    else:
        assert windows.texts == []
        assert note.text() == "Says one short sentence."
    win._close_test_voice()
