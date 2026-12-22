"""First start and help later: the setup window's steps and their edge cases,
the key and microphone helpers, "What can I say?", tips, the first success,
and the plain-word fixes in the doctor.

Everything runs on Qt's offscreen platform against a temporary VOXLING_HOME and
an in-memory secret store. No microphone is opened (the check gets a fake
recorder), nothing is spoken, no browser opens and no real key is used.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

from voxling.core.config import Settings
from voxling.ui import first_run as FR
from voxling.ui import i18n, motion
from voxling.ui import widgets as W
from voxling.ui.bridge import AppContext, Bridge
from voxling.ui.help_window import EXAMPLE_GROUPS, FIRST_THINGS, TIPS, ExamplesWindow, TipBook
from voxling.ui.onboarding import (
    ACTING_STEP,
    DISCLOSURE_STEP,
    LANGUAGE_STEP,
    MEMORY_STEP,
    MODEL_STEP,
    STEP_NAMES,
    TRY_STEP,
    VOICE_STEP,
    WELCOME_STEP,
    Onboarding,
)

GOOGLE_KEY = "AIza" + "S" * 35
NEW_GOOGLE_KEY = "AQ." + "example-not-a-real-key-" + "0" * 24
CLAUDE = "anthropic:claude-opus-5-5"


class MemSecrets:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str):
        return self.items.get(name)

    def set(self, name: str, value: str) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)


class Spy:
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
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests open windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A throwaway VOXLING_HOME, English, no motion, and links that only remember."""
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    opened: list[str] = []
    monkeypatch.setattr(W, "open_url", lambda url: opened.append(url) or True)
    monkeypatch.setattr(W, "mic_status_safe", lambda: (True, "Microphone: Test microphone"))
    monkeypatch.setattr(W, "list_voices_safe", lambda: [])
    monkeypatch.setattr(motion, "_system_animations", lambda: False)
    monkeypatch.setattr(motion, "_preference", "system")
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    monkeypatch.delenv(i18n.PSEUDO_ENV, raising=False)
    i18n.set_language("en")
    yield opened
    i18n.set_language("en")


# Windows these tests made, closed but never destroyed: on Qt's offscreen platform,
# deleting a glass window that was once shown crashes the process (also before
# this file existed), so they stay until the tests end.
_CLOSED: list = []


@pytest.fixture
def keep(app):
    """Close every window a test made (and keep it, see ``_CLOSED``)."""
    made: list = []
    yield made.append
    for w in made:
        try:
            w.close()
            w.hide()
        except RuntimeError:
            pass
        _CLOSED.append(w)
    app.processEvents()


def wait_ms(ms: int) -> None:
    """Let timers and queued signals run for ``ms``. Not ``QTest.qWait``: that also
    deletes windows other tests left for deletion, which crashes the offscreen platform."""
    app = QApplication.instance()
    end = time.monotonic() + ms / 1000.0
    while True:
        app.processEvents()
        if time.monotonic() >= end:
            break
        time.sleep(0.005)


def first_run_ctx(**settings) -> AppContext:
    s = Settings(theme="light", **settings)
    return AppContext(s, MemSecrets(), Bridge())


def onboarded_ctx(**settings) -> AppContext:
    return first_run_ctx(onboarded=True, disclosure_accepted=True, **settings)


def is_shown(widget) -> bool:
    return not widget.isHidden()


# --------------------------------------------------------------------------- keys on the clipboard


@pytest.mark.parametrize("text,vendor,ok", [
    (GOOGLE_KEY, "gemini", True),
    ("  " + GOOGLE_KEY + "\n", "gemini", True),  # copied with a line end
    (GOOGLE_KEY[:-1], "gemini", False),  # cut short
    (GOOGLE_KEY + "x", "gemini", False),
    ("Here is my key " + GOOGLE_KEY, "gemini", False),  # a sentence is never a key
    (NEW_GOOGLE_KEY, "gemini", True),  # an authorization key, the kind AI Studio makes now
    ("Here is my key " + NEW_GOOGLE_KEY, "gemini", False),
    ("AQ. is how it starts", "gemini", False),
    (NEW_GOOGLE_KEY, "openai", False),
    (GOOGLE_KEY, "openai", False),
    ("sk-" + "a" * 40, "openai", True),
    ("sk-ant-" + "a" * 40, "anthropic", True),
    ("sk-ant-" + "a" * 40, "openai", False),
    ("gsk_" + "a" * 40, "groq", True),
    ("", "gemini", False),
    (None, "gemini", False),
    (GOOGLE_KEY, "ollama", False),  # no key at all there
])
def test_looks_like_key(text, vendor, ok):
    assert FR.looks_like_key(text, vendor) is ok


# --------------------------------------------------------------------------- why a key test failed


@pytest.mark.parametrize("message,problem", [
    ("Google rejected the key. The key was rejected. Check it in Settings > Your key.", "key"),
    ("Anthropic did not accept this key.", "key"),
    ("OpenAI rejected the key (Incorrect API key provided).", "key"),
    ("Google is rate limiting requests, or the account is out of credit.", "billing"),
    ("OpenAI says the account is out of credit. The account is out of credit. Check billing with the provider.",
     "billing"),
    ("Google did not accept the request (User location is not supported for the API use.).", "region"),
    ("Google does not offer this in your country yet. Pick another service in Settings > Your key.", "region"),
    ("Google did not accept the request (Gemini API free tier is not available in your country. Please enable "
     "billing on your project in Google AI Studio.).", "billing"),
    ("Google needs billing turned on for this key here.", "billing"),
    ("Could not reach Google. No connection. Check your internet connection and try again.", "network"),
    ("The provider did not answer in time.", "network"),
    ("No answer yet. Check your internet connection and try again.", "network"),
    ("The check could not run (KeyError).", "other"),
    ("", "other"),
])
def test_key_problem(message, problem):
    assert FR.key_problem(message) == problem


def test_key_help_is_plain_and_has_a_way_on():
    for problem in FR.KEY_PROBLEMS:
        message, hint = FR.key_help(problem, "Google", "gemini")
        assert message and hint and "{" not in message
        for bad in (" API", "token", "quota", "HTTP", "40"):
            assert bad not in message + hint, (problem, bad)
    hint = FR.key_help("key", "Google", "gemini")[1]
    assert "AIza" not in hint and "AQ" not in hint, "Google makes two kinds of keys: no first letters to look for"
    assert "minute" in hint, "a key made just now can need a minute"
    assert "AIza" not in FR.key_help("key", "OpenAI", "openai")[1]


def test_google_says_plainly_when_it_is_not_offered_here():
    from voxling.brain.providers.gemini_provider import GeminiProvider

    p = GeminiProvider.__new__(GeminiProvider)
    p.label, p.model = "Google", "gemini-4-hydrogen"
    err = p._status_error(400, b'{"error": {"message": "User location is not supported for the API use.", '
                               b'"status": "FAILED_PRECONDITION"}}', {})
    assert getattr(err, "code", "") == "unsupported_location"
    assert FR.key_problem(f"{err} {err.hint}") == "region"
    err = p._status_error(400, b'{"error": {"message": "Gemini API free tier is not available in your country. '
                               b'Please enable billing on your project in Google AI Studio."}}', {})
    assert getattr(err, "code", "") == "billing_required" and err.status == 402
    assert FR.key_problem(f"{err} {err.hint}") == "billing"


# --------------------------------------------------------------------------- the microphone check


class FakeRecorder:
    def __init__(self, levels=(), start_error=None, stop_error=None):
        self.levels, self.start_error, self.stop_error = list(levels), start_error, stop_error
        self.started = self.stopped = False

    def start(self, on_level=None):
        if self.start_error is not None:
            raise self.start_error
        self.started = True
        for lv in self.levels:
            on_level(lv)

    def stop(self):
        self.stopped = True
        if self.stop_error is not None:
            raise self.stop_error
        return b"", 16000


def run_check(rec=None, available=(True, "Microphone: Test")) -> tuple[FR.MicCheck, list, list]:
    check = FR.MicCheck(recorder=lambda: rec, available=lambda: available)
    check.SECONDS = 0.2
    levels, done = [], []
    check.level.connect(levels.append)
    check.finished.connect(lambda outcome, sentence: done.append((outcome, sentence)))
    check.run()
    return check, levels, done


def test_mic_check_hears_a_voice_and_closes_the_microphone(app):
    rec = FakeRecorder(levels=[0.1, 0.5, 0.6, 0.7, 0.8, 0.6])
    check, levels, done = run_check(rec)
    assert done == [("heard", "")] and rec.started and rec.stopped
    assert levels[:2] == [0.1, 0.5] and not check.running()


def test_mic_check_says_when_it_heard_nothing(app):
    rec = FakeRecorder(levels=[0.05, 0.1, 0.02])
    _check, _levels, done = run_check(rec)
    assert done == [("quiet", "")] and rec.stopped


def test_mic_check_without_a_microphone_never_opens_one(app):
    from voxling.voice.mic import NO_MIC

    rec = FakeRecorder()
    _check, _levels, done = run_check(rec, available=(False, NO_MIC))
    assert done == [("no-mic", NO_MIC)] and not rec.started


def test_mic_check_when_windows_blocks_the_microphone(app):
    from voxling.voice.mic import MIC_BLOCKED, MIC_SILENT, NO_MIC, MicError

    _check, _levels, done = run_check(FakeRecorder(start_error=MicError(MIC_BLOCKED)))
    assert done == [("blocked", MIC_BLOCKED)]
    _check, _levels, done = run_check(FakeRecorder(start_error=MicError(NO_MIC)))
    assert done == [("no-mic", NO_MIC)]
    _check, _levels, done = run_check(FakeRecorder(levels=[0.0], stop_error=MicError(MIC_SILENT)))
    assert done == [("blocked", MIC_SILENT)], "only silence: blocked by privacy settings, or muted"


def test_mic_check_can_be_cancelled_and_never_crashes(app):
    check = FR.MicCheck(recorder=lambda: FakeRecorder(levels=[0.1]), available=lambda: (True, ""))
    check.SECONDS = 5
    done = []
    check.finished.connect(lambda o, s: done.append(o))
    check.cancel()
    check.run()
    assert done == ["cancelled"]

    def boom():
        raise RuntimeError("no audio")

    check = FR.MicCheck(recorder=boom, available=lambda: (True, ""))
    check.finished.connect(lambda o, s: done.append(o))
    check.run()
    assert done[-1] == "error" and not check.running()


def test_mic_check_runs_off_the_ui_thread(app):
    check = FR.MicCheck(recorder=lambda: FakeRecorder(levels=[0.05]), available=lambda: (True, ""))
    check.SECONDS = 0.4
    done = []
    check.finished.connect(lambda o, s: done.append(o))
    check.start()
    assert check.running()
    check.start()  # a second click while it listens does nothing
    deadline = time.monotonic() + 3
    while (not done or check.running()) and time.monotonic() < deadline:
        wait_ms(20)
    wait_ms(50)
    assert done == ["quiet"]


# --------------------------------------------------------------------------- setup: the steps


def test_setup_has_eight_steps_language_first():
    assert STEP_NAMES == ("language", "welcome", "disclosure", "model", "voice", "acting", "memory", "try")
    assert (LANGUAGE_STEP, WELCOME_STEP, DISCLOSURE_STEP, MODEL_STEP, VOICE_STEP, ACTING_STEP, MEMORY_STEP,
            TRY_STEP) == tuple(range(8))


def test_language_step_offers_every_language(app, keep, monkeypatch):
    ctx = first_run_ctx()
    applied = []
    monkeypatch.setattr(i18n, "apply_settings", lambda s: applied.append(s.ui_language) or True)
    ob = Onboarding(ctx)
    keep(ob)
    saved = Spy(ctx.bridge.settingsSaved)
    assert ob.step_name() == "language" and ob.next.text() == "Next" and ob.next.isEnabled()
    assert set(ob.language_cards) == {"system", "en", "ar", "es", "fr", "nl"}
    assert ob.language_cards["system"].isChecked() and ob.language() == "system"
    assert ob.language_cards["system"].description == "Now: English"
    ob.language_cards["fr"].click()
    assert ctx.settings.ui_language == "fr" and applied == ["fr"] and len(saved) == 1
    ob.language_cards["fr"].click()
    assert applied == ["fr"], "the same language again changes nothing"
    ob.next.click()
    assert ob.step_name() == "welcome"


def test_welcome_offers_a_practice_run_and_comes_back(app, keep):
    ctx = first_run_ctx()
    ob = Onboarding(ctx)
    keep(ob)
    ob.show()
    ob.go_next()
    assert ob.step_name() == "welcome" and ob.next.text() == "Get started" and is_shown(ob.back)
    demo = Spy(ctx.bridge.demoRequested)
    ob.demo_button.click()
    assert len(demo) == 1 and ob.is_practicing()
    assert not ob.isVisible(), "setup steps aside while the orb plays the practice run"
    assert ob.practice_status.state == "busy"
    ctx.bridge.taskChanged.emit({"id": "t-1", "state": "running", "steps": []})
    assert ob.is_practicing(), "still playing"
    ctx.bridge.taskChanged.emit({"id": "t-1", "state": "done", "steps": []})
    wait_ms(1100)
    assert not ob.is_practicing() and ob.isVisible(), "back where it was when the run ends"
    assert ob.practice_status.state == "ok" and "Nothing on your PC changed" in ob.practice_status.text.text()
    assert ob.step_name() == "welcome"
    # A task that ends later, not a practice run, does not bring it back
    ob.close()
    ctx.bridge.taskChanged.emit({"id": "t-2", "state": "done", "steps": []})
    wait_ms(1100)
    assert not ob.isVisible()


def test_a_practice_run_that_never_reports_back_still_returns(app, keep):
    ctx = first_run_ctx()
    ob = Onboarding(ctx)
    keep(ob)
    ob._practice_timer.setInterval(50)
    ob.practice()
    wait_ms(200)
    assert not ob.is_practicing() and ob.isVisible()


def test_model_step_leads_with_googles_steps(app, keep, home):
    ctx = first_run_ctx(disclosure_accepted=True)
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MODEL_STEP) and ob.vendor() == "gemini"
    page = ob.model_page.inner
    assert page.title_label.text() == "Connect Voxling to Google"
    assert "free" in page.lead_label.text()
    assert is_shown(ob.google_steps) and ob.others.isHidden() and not ob.others_open()
    assert ob.key.get_key.isHidden(), "Google has its own button; no second link"
    ob.open_studio.click()
    assert home[-1] == FR.GOOGLE_KEY_URL
    # Other options: the service list, behind a link
    assert ob.other_link.text() == "Other options"
    ob.other_link.click()
    assert is_shown(ob.others) and ob.other_link.text() == "Hide other options"
    ob.other_link.click()
    assert ob.others.isHidden()
    # Another service keeps its choices in view and offers the way back to Google
    ob.other_link.click()
    ob.provider.setCurrentIndex(ob.provider.findData("openai"))
    assert ob.vendor() == "openai" and ob.google_steps.isHidden() and is_shown(ob.others)
    assert page.title_label.text() == "Your key" and ob.other_link.text() == "Use Google instead"
    assert is_shown(ob.key.get_key), "other services keep their Get a key link"
    ob.other_link.click()
    assert ob.vendor() == "gemini" and ob.others.isHidden() and is_shown(ob.google_steps)
    # Trying without a key
    ob.demo_link.click()
    assert ctx.settings.provider == "demo:" and page.title_label.text() == "Try Voxling without a key"
    assert ob.others.isHidden() and ob.next.isEnabled() and ob.other_link.text() == "Use Google instead"


def test_model_step_once_a_google_key_is_saved(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True)
    ctx.secrets.set("gemini", GOOGLE_KEY)
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MODEL_STEP)
    assert ob.google_steps.isHidden() and ob.next.isEnabled()
    assert "is saved" in ob.model_page.inner.lead_label.text()


def test_footer_links_show_only_on_the_key_step(app, keep):
    ob = Onboarding(first_run_ctx(disclosure_accepted=True))
    keep(ob)
    for i, name in enumerate(STEP_NAMES):
        ob._show_step(i)
        assert ob.footer_links.isHidden() is (name != "model"), name


@pytest.mark.parametrize("message,problem,action,expect", [
    ("Google rejected the key.", "key", "Open Google AI Studio", "url"),
    ("Google is rate limiting requests, or the account is out of credit.", "billing", "Open Google AI Studio", "url"),
    ("Google does not offer this in your country yet.", "region", "Show other options", "others"),
    ("Could not reach Google. No connection.", "network", "Test again", "test"),
    ("The check could not run (KeyError).", "other", "Test again", "test"),
])
def test_a_failed_key_test_says_what_to_do(app, keep, home, message, problem, action, expect):
    ctx = first_run_ctx(disclosure_accepted=True)
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(MODEL_STEP)
    asked = Spy(ctx.bridge.keyCheckRequested)
    ob.key.edit.setText(GOOGLE_KEY)
    ob.key.test.click()
    assert asked.last == ("gemini", ob.model.text(), GOOGLE_KEY)
    ctx.bridge.keyCheckResult.emit("gemini", False, message)
    assert ob.key_problem() == problem and is_shown(ob.key_help)
    assert ob.key_help.action.text() == action
    assert ctx.secrets.get("gemini") is None, "a key that failed is not saved by the test"
    if problem != "other":
        assert ob.key.result.state == "", "the plain note says it; the service's own words are not repeated"
    else:
        assert ob.key.result.state == "error"
    ob.key_help.action.click()
    if expect == "url":
        assert home[-1] == FR.GOOGLE_KEY_URL
    elif expect == "others":
        assert is_shown(ob.others)
    else:
        assert len(asked) == 2 and ob.key.is_testing()
    # typing again clears the note
    ob.key.edit.setText(GOOGLE_KEY + "")
    ob.key.edit.setText("AIza")
    assert ob.key_help.isHidden() and ob.key_problem() == ""


def test_a_working_key_is_saved_only_to_the_secret_store(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True)
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(MODEL_STEP)
    ob.key.edit.setText(GOOGLE_KEY)
    ob.key.test.click()
    ctx.bridge.keyCheckResult.emit("gemini", True, "Google is ready with gemini-4-hydrogen.")
    assert ob.key.result.text.text() == "It works. Voxling is connected to Google."
    assert ctx.secrets.get("gemini") == GOOGLE_KEY and ob.key.edit.text() == ""
    assert GOOGLE_KEY not in json.dumps(asdict(ctx.settings))
    assert ob.google_steps.isHidden() and ob.next.isEnabled()
    # a late answer for another service changes nothing
    ctx.bridge.keyCheckResult.emit("openai", False, "OpenAI rejected the key.")
    assert ob.key_help.isHidden()


def test_a_key_on_the_clipboard_is_offered_and_tested(app, keep):
    clip = QGuiApplication.clipboard()
    ctx = first_run_ctx(disclosure_accepted=True)
    ob = Onboarding(ctx)
    keep(ob)
    clip.setText("not a key at all")
    ob.go_to(MODEL_STEP)
    assert ob.clip_notice.isHidden(), "ordinary text is never offered"
    clip.setText(GOOGLE_KEY)
    assert ob.check_clipboard() is True and is_shown(ob.clip_notice)
    assert GOOGLE_KEY not in ob.clip_notice.message_label.text() + ob.clip_notice.hint_label.text(), "never shown"
    asked = Spy(ctx.bridge.keyCheckRequested)
    ob.clip_notice.action.click()
    assert ob.clip_notice.isHidden() and ob.key.typed_key() == GOOGLE_KEY
    assert asked.last[2] == GOOGLE_KEY and ob.key.is_testing(), "pasting starts the test straight away"
    ctx.bridge.keyCheckResult.emit("gemini", True, "Google is ready.")
    assert ctx.secrets.get("gemini") == GOOGLE_KEY
    assert ob.check_clipboard() is False, "a saved key is not offered again"
    clip.setText("")


def test_a_dismissed_clipboard_offer_stays_away(app, keep):
    clip = QGuiApplication.clipboard()
    clip.setText(GOOGLE_KEY)
    ob = Onboarding(first_run_ctx(disclosure_accepted=True))
    keep(ob)
    ob.go_to(MODEL_STEP)
    assert is_shown(ob.clip_notice)
    ob.clip_notice.close_button.click()
    assert ob.check_clipboard() is False and ob.clip_notice.isHidden()
    ob._show_step(VOICE_STEP)
    assert ob.check_clipboard() is False, "only on the key step"
    clip.setText("sk-" + "a" * 40)
    ob._show_step(MODEL_STEP)
    assert ob.clip_notice.isHidden(), "an OpenAI key is not offered for Google"
    clip.setText("")


class _SyncCheck(FR.MicCheck):
    """Runs the check in the test's own thread."""

    def start(self) -> None:
        self.run()


def sound_step(ctx, rec=None, available=(True, "Microphone: Test")) -> Onboarding:
    ob = Onboarding(ctx)
    check = _SyncCheck(ob, recorder=lambda: rec, available=lambda: available)
    check.SECONDS = 0.1
    check.level.connect(ob.meter.push)
    check.finished.connect(ob._on_mic_done)
    ob.mic_check = check
    ob.go_to(VOICE_STEP)
    return ob


def test_sound_step_hears_you(app, keep):
    ob = sound_step(first_run_ctx(disclosure_accepted=True, provider="demo:"),
                    FakeRecorder(levels=[0.5, 0.6, 0.7, 0.8, 0.9]))
    keep(ob)
    assert ob.step_name() == "voice" and ob.mic_status.state == "ok", "the microphone found, nothing opened yet"
    ob.mic_button.click()
    assert ob.mic_status.state == "ok" and ob.mic_status.text.text() == "Voxling can hear you."
    assert max(ob.meter.levels()) > 0.5 and ob.mic_fix.isHidden()
    assert ob.mic_button.text() == "Check again" and not ob.mic_button.busy


@pytest.mark.parametrize("rec,available,state,url", [
    (FakeRecorder(levels=[0.01, 0.02]), (True, ""), "warn", FR.SOUND_SETTINGS_URL),
    (FakeRecorder(), (False, "No microphone was found."), "error", FR.SOUND_SETTINGS_URL),
    ("blocked", (True, ""), "error", FR.MIC_PRIVACY_URL),
])
def test_sound_step_has_a_fix_for_each_problem(app, keep, home, rec, available, state, url):
    if rec == "blocked":
        from voxling.voice.mic import MIC_BLOCKED, MicError

        rec = FakeRecorder(start_error=MicError(MIC_BLOCKED))
    ob = sound_step(first_run_ctx(disclosure_accepted=True, provider="demo:"), rec, available)
    keep(ob)
    ob.start_mic_check()
    assert ob.mic_status.state == state and is_shown(ob.mic_fix)
    ob.mic_fix.click()
    assert home[-1] == url


def test_sound_step_closes_the_microphone_when_left(app, keep):
    ob = Onboarding(first_run_ctx(disclosure_accepted=True, provider="demo:"))
    keep(ob)
    ob.go_to(VOICE_STEP)
    cancelled = []
    ob.mic_check.running = lambda: True  # type: ignore[method-assign]
    ob.mic_check.cancel = lambda: cancelled.append(1)  # type: ignore[method-assign]
    ob.go_next()
    assert cancelled == [1] and ob.step_name() == "acting"


def test_sound_step_never_opens_the_microphone_by_itself(app, keep, monkeypatch):
    opened = []
    monkeypatch.setattr(FR, "_default_recorder", lambda: opened.append(1))
    ob = Onboarding(first_run_ctx(disclosure_accepted=True, provider="demo:"))
    keep(ob)
    ob.go_to(VOICE_STEP)
    ob.refresh()
    wait_ms(50)
    assert opened == [] and not ob.mic_check.running()


def test_sound_step_plays_a_test_sentence(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(VOICE_STEP)
    said = Spy(ctx.bridge.speakTestRequested)
    ob.speak_test.click()
    assert said.last == ("Hello. This is how Voxling sounds.",)


def test_acting_step_offers_three_ways_to_start_and_two_permissions(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(ACTING_STEP)
    assert ob.pages[ACTING_STEP].inner.title_label.text() == "How should Voxling start?"
    assert list(ob.mode_cards) == ["background", "dry-run", "guide"]
    assert ob.mode_cards["background"].badge == "Recommended" and ob.selected_mode() == "background"
    assert [c.badge for c in ob.mode_cards.values()][1:] == ["", ""], "one suggestion only"
    assert [c.description for c in ob.mode_cards.values()] == [
        "Does it for you, and asks before risky steps.",
        "Shows what it would do and changes nothing.",
        "Points the way, and you click.",
    ]
    assert not ob.mouse.isChecked() and not ob.camera.isChecked()
    for row in (ob.mouse_row, ob.camera_row):
        assert row.description_label.text(), "one sentence on what it means for privacy"
    ob.mode_cards["guide"].click()
    ob.go_next()
    ob.finish()
    assert ctx.settings.mode == "guide" and ctx.settings.drive_allowed is False and ctx.settings.onboarded


def test_choices_on_how_voxling_helps_survive_a_settings_echo(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ctx.bridge.settingsSaved.connect(ctx.bridge.settingsChanged)  # the real controller echoes every save
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(ACTING_STEP)
    ob.camera.click()
    ob.mode_cards["guide"].click()
    ob.go_next()
    assert ctx.settings.camera_allowed is True
    ob.back.click()
    assert ob.camera.isChecked() and ob.selected_mode() == "guide", "going back shows what was chosen"
    ob.go_next()
    assert ctx.settings.camera_allowed is True
    ob.restart()
    assert ob.step_name() == "language" and not ob.camera.isChecked(), "a fresh tour starts from the saved choice"


def test_ready_step_teaches_talking_stopping_and_first_things(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    ob.show()
    assert ob.go_to(TRY_STEP) and ob.next.text() == "Finish"
    assert "Ctrl+Win" in ob.talk_how.text() and is_shown(ob.talk_caps)
    assert [b.text() for b in ob.first_things] == list(FIRST_THINGS)
    assert is_shown(ob.demo_ready), "without a key it says what that means"
    examples = Spy(ctx.bridge.showExamplesRequested)
    ob.more_link.click()
    assert len(examples) == 1
    asked, panel = Spy(ctx.bridge.askTextRequested), Spy(ctx.bridge.showPanelRequested)
    ob.first_things[1].click()
    assert asked.last == ("Open Notepad and write a shopping list",) and len(panel) == 0
    assert ctx.settings.onboarded is True and not ob.isVisible()


def test_ready_step_with_push_to_talk(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:", interaction="push", hotkey_talk="")
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(TRY_STEP)
    assert ob.talk_caps.isHidden() and "Hold the shortcut" in ob.talk_how.text()


@pytest.mark.parametrize("lang", ["ar", "en"])
def test_every_step_renders_at_100_and_150_percent(app, keep, lang):
    i18n.set_language(lang)
    ob = Onboarding(first_run_ctx(disclosure_accepted=True))
    keep(ob)
    for i in range(len(STEP_NAMES)):
        ob._show_step(i)
        for dpr in (1.0, 1.5):
            image = W.render(ob, dpr).toImage()
            assert not image.isNull() and image.width() >= int(ob.width() * dpr) - 1


def test_arabic_setup_runs_right_to_left(app, keep):
    i18n.set_language("ar")
    ob = Onboarding(first_run_ctx(disclosure_accepted=True))
    keep(ob)
    ob.resize(ob.size())
    W.settle_layouts(ob)
    wait_ms(10)
    assert ob.isRightToLeft()

    def x(w: QWidget) -> float:
        return w.mapTo(ob, QPoint(0, 0)).x() + w.width() / 2

    cards = ob.language_cards
    assert x(cards["system"]) > x(cards["en"]), "the first card is on the right"
    assert cards["ar"].title == "العربية"
    assert ob.next.text() == i18n.tr("Next") != "Next"


# --------------------------------------------------------------------------- "What can I say?"


def test_examples_window_lists_kinds_and_puts_one_in_the_box(app, keep):
    ctx = onboarded_ctx()
    win = ExamplesWindow(ctx)
    keep(win)
    win.show()
    assert len(win.buttons) == sum(len(t) for _h, t in EXAMPLE_GROUPS) >= 12
    assert set(FIRST_THINGS) <= {b.text() for b in win.buttons}, "setup's suggestions are in the list too"
    assert "Ctrl+Win" in win.how.text()
    picked = Spy(win.picked)
    win.buttons[0].click()
    assert picked.last == (win.buttons[0].text(),) and not win.isVisible()


def test_what_can_i_say_explains_the_signs_on_the_orb(app, keep):
    from voxling.ui.help_window import BADGE_LINES, BadgeIcon

    ctx = onboarded_ctx()
    win = ExamplesWindow(ctx)
    keep(win)
    win.show()
    assert [k for k, _ in BADGE_LINES] == ["allow_all", "private", "camera"]
    assert [lab.text() for lab in win.badge_lines] == [
        "Allow everything is on: Voxling acts without asking. Money and passwords still ask.",
        "Private conversation: nothing is saved.",
        "Voxling can see your camera.",
    ]
    icons = win.findChildren(BadgeIcon)
    assert sorted(i.kind for i in icons) == ["allow_all", "camera", "private"]
    img = icons[0].grab().toImage()
    assert img.pixelColor(icons[0].width() // 2, 3).alpha() > 0, "the badge is drawn as the orb draws it"


def test_tray_menu_and_panel_open_what_can_i_say(app, keep):
    from voxling.ui.tray import Tray

    ctx = onboarded_ctx()
    tray = Tray(ctx)
    tray.start()
    try:
        tray.examples_action.trigger()
        win = tray.examples_window
        assert isinstance(win, ExamplesWindow) and win.isVisible()
        win.buttons[2].click()
        assert tray.panel.edit.text() == win.buttons[2].text(), "the chosen one waits in the ask box, not sent"
        tray.panel.more_examples.click()
        assert tray.examples_window.isVisible()
        ctx.bridge.askTextRequested.emit("What's on my screen?")
        assert tray.panel.edit.text() == "What's on my screen?"
    finally:
        for w in tray.windows():
            keep(w)
        tray.stop()


def test_settings_help_card(app, keep):
    from voxling.ui.settings import SettingsWindow

    ctx = onboarded_ctx()
    win = SettingsWindow(ctx)
    keep(win)
    win.open_page("general")
    tour, examples = Spy(ctx.bridge.showOnboardingRequested), Spy(ctx.bridge.showExamplesRequested)
    win.tour.click()
    win.examples.click()
    assert len(tour) == 1 and len(examples) == 1
    assert win.tour.text() == "Show me around again" and win.welcome_again.text() == "Show me around again"
    assert win.tips.isChecked()
    win.tips.click()
    assert ctx.settings.tips is False


def test_history_empty_state_points_to_ideas(app, keep):
    from voxling.ui.history import HistoryWindow

    ctx = onboarded_ctx()
    hist = HistoryWindow(ctx)
    keep(hist)
    assert hist.pages.currentIndex() == 1 and is_shown(hist.empty_ideas)
    examples = Spy(ctx.bridge.showExamplesRequested)
    hist.empty_ideas.click()
    assert len(examples) == 1
    ctx.settings.history_enabled = False
    hist.reload()
    assert hist.empty_ideas.isHidden(), "with history off the button leads to Settings instead"


# --------------------------------------------------------------------------- tips and the first success


def test_tip_book_shows_each_tip_once_and_never_two_close_together():
    book = TipBook()
    assert book.due("conversation", now=100.0)
    book.shown("conversation", now=100.0)
    assert not book.due("conversation", now=10_000.0), "once only"
    assert not book.due("confirm", now=150.0), "not right after another"
    assert book.due("confirm", now=100.0 + 181)
    assert not book.due("not-a-tip")
    again = TipBook()
    assert again.seen("conversation"), "remembered across starts"
    assert W.load_ui_state()["tips_seen"] == ["conversation"]
    off = TipBook(enabled=False)
    assert not off.due("confirm")
    assert all(text.strip() for text in TIPS.values())


def test_panel_tips_follow_what_happens(app, keep):
    from voxling.ui.panel import Panel

    ctx = onboarded_ctx()
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.liveState.emit("listening", "")
    assert panel.help_kind() == "conversation"
    ctx.bridge.liveState.emit("off", "")
    assert panel.help_kind() == "conversation", "no reply heard: nothing to celebrate"
    panel.tips._last = 0.0  # pretend a while has passed
    ctx.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Click Send"})
    assert panel.help_kind() == "confirm"
    panel._help_notice.close_button.click()
    assert panel.help_kind() == ""
    ctx.bridge.confirmRequested.emit({"id": "c-2", "kind": "risk", "title": "Click Send"})
    assert panel.help_kind() == "", "a tip shows once"


def test_tips_wait_for_setup_and_can_be_turned_off(app, keep):
    from voxling.ui.panel import Panel

    ctx = first_run_ctx()
    panel = Panel(ctx)
    keep(panel)
    assert panel.show_tip("conversation") is False, "not during setup"
    ctx2 = onboarded_ctx(tips=False)
    panel2 = Panel(ctx2)
    keep(panel2)
    assert panel2.show_tip("conversation") is False


def test_first_finished_task_is_celebrated_once(app, keep):
    from voxling.ui.panel import Panel

    ctx = onboarded_ctx()
    panel = Panel(ctx)
    keep(panel)
    examples = Spy(ctx.bridge.showExamplesRequested)
    ctx.bridge.taskChanged.emit({"id": "t-1", "title": "Open Notepad", "state": "done", "steps": [], "mode": "background",
                                 "summary": "Done.", "started": time.time()})
    assert panel.help_kind() == "first-success"
    panel._help_notice.action.click()
    assert len(examples) == 1 and panel.help_kind() == ""
    ctx.bridge.taskChanged.emit({"id": "t-2", "title": "Again", "state": "done", "steps": [], "mode": "background",
                                 "summary": "Done.", "started": time.time()})
    assert panel.help_kind() == "", "only the first"
    panel2 = Panel(ctx)
    keep(panel2)
    assert panel2.celebrate_first_success() is False, "remembered across starts"


def test_first_answered_conversation_counts_as_a_success(app, keep):
    from voxling.ui.panel import Panel

    ctx = onboarded_ctx(tips=False)
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.liveState.emit("listening", "")
    ctx.bridge.caption.emit("you", "What's on my screen?", True)
    ctx.bridge.caption.emit("voxling", "A spreadsheet with your expenses.", True)
    assert panel.help_kind() == ""
    ctx.bridge.liveState.emit("off", "")
    assert panel.help_kind() == "first-success"


def test_the_setup_practice_run_is_not_the_first_success(app, keep):
    from voxling.ui.panel import Panel

    ctx = first_run_ctx()
    panel = Panel(ctx)
    keep(panel)
    ctx.bridge.taskChanged.emit({"id": "t-1", "title": "Show me how Voxling works", "state": "done", "steps": [],
                                 "mode": "dry-run", "summary": "", "started": time.time()})
    assert panel.help_kind() == ""


def test_panel_suggests_the_same_first_things_as_setup(app, keep):
    from voxling.ui.panel import EXAMPLES, Panel

    assert EXAMPLES == FIRST_THINGS
    panel = Panel(onboarded_ctx())
    keep(panel)
    assert [b.text() for b in panel.example_buttons] == list(FIRST_THINGS) and is_shown(panel.more_examples)


# --------------------------------------------------------------------------- the speaker check, the doctor


def test_controller_speaks_the_test_sentence_even_with_spoken_replies_off():
    from voxling.controller import Controller

    said = []

    class TTS:
        def stop(self):
            said.append("stop")

        def speak(self, text):
            said.append(text)

    fake = type("C", (), {})()
    fake.tts = TTS()
    fake.settings = Settings(tts_enabled=False)
    Controller.on_speak_test(fake, "Hello.")
    assert said == ["stop", "Hello."]
    Controller.on_speak_test(fake, "   ")
    fake.tts = None
    Controller.on_speak_test(fake, "Hello.")
    assert said == ["stop", "Hello."]


def test_doctor_fixes_are_plain_and_point_somewhere():
    from voxling import doctor

    assert doctor.GOOGLE_KEY_URL in doctor.key_fix("gemini") and "Settings > Your key" in doctor.key_fix("gemini")
    assert "Start the program" in doctor.key_fix("ollama")
    assert "Settings > Your key" in doctor.key_fix("openai")
    assert "Finish setting up" in doctor.SETUP_FIX and "voxling" in doctor.SETUP_FIX
    from voxling.app import MISSING_PARTS

    text = MISSING_PARTS.format(part="PySide6")
    assert "pip install -e ." in text and "Repair" in text and "--doctor" in text


# --------------------------------------------------------------------------- setup: how Voxling starts, and memory
# Audit findings M5, M6 and M9: setup, Settings and the README agree. Voxling starts
# In the background (asking before risky steps); setup offers Practice and Show me
# how beside it, and asks once whether the AI may use saved preferences and recent
# conversations (yes to start). An install that already finished setup is not asked.


def _plain(text: str) -> str:
    """Without the invisible marks that keep the folder name left to right and on one line."""
    return "".join(ch for ch in text if ch not in "\u2060\u2066\u2067\u2068\u2069")


def test_the_folder_name_stays_left_to_right_and_whole():
    assert _plain(W.DATA_FOLDER) == "%LOCALAPPDATA%\\Voxling"
    assert W.DATA_FOLDER.startswith("\u2066") and W.DATA_FOLDER.endswith("\u2069")


def test_defaults_stay_background_and_memory_on():
    s = Settings()
    assert s.mode == "background" and s.memory_cloud is True and s.onboarded is False


@pytest.mark.parametrize("mode", ["background", "dry-run", "guide"])
def test_the_start_choice_is_saved_as_the_mode(app, keep, mode):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(ACTING_STEP)
    ob.mode_cards[mode].click()
    selected = Spy(ctx.bridge.modeSelected)
    assert ob.go_to(TRY_STEP)
    ob.next.click()  # Finish
    assert ctx.settings.mode == mode and selected.last == (mode,) and ctx.settings.onboarded


def test_memory_step_asks_once_with_yes_preselected(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.go_to(MEMORY_STEP) and ob.step_name() == "memory"
    page = ob.pages[MEMORY_STEP].inner
    question = page.title_label.text() + " " + page.lead_label.text()
    assert question == ("Let Voxling use your saved preferences and recent conversations in its answers? They stay "
                        "on this PC; only the parts that matter go to the AI model with your request.")
    assert ob.memory_yes.isChecked() and ob.memory_yes.badge == "Recommended" and not ob.memory_no.badge
    assert ob.memory_choice() is True and ob.next.isEnabled()
    assert "%LOCALAPPDATA%\\Voxling" in _plain(ob.history_where), "says where history is kept"
    shown = _plain(" ".join(w.text() for w in page.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
                            and isinstance(w.text(), str)))
    assert "%LOCALAPPDATA%\\Voxling" in shown and "Settings > Privacy" in shown and "clear it" in shown
    opened = Spy(ctx.bridge.showSettingsRequested)
    ob.privacy_link.click()
    assert opened.last == ("privacy",), "a link to where it changes later"


def test_memory_no_turns_memory_cloud_off_and_yes_on(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ctx.bridge.settingsSaved.connect(ctx.bridge.settingsChanged)  # the real controller echoes every save
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(MEMORY_STEP)
    ob.memory_no.click()
    assert ctx.settings.memory_cloud is False and ob.memory_no.isChecked(), "No survives the settings echo"
    ob.next.click()
    assert ob.step_name() == "try" and ctx.settings.memory_cloud is False
    ob.back.click()
    assert ob.memory_no.isChecked(), "going back shows what was chosen"
    ob.memory_yes.click()
    ob.go_to(TRY_STEP)
    ob.next.click()
    assert ctx.settings.memory_cloud is True and ctx.settings.onboarded


def test_finishing_setup_saves_mode_and_memory_together(app, keep):
    ctx = first_run_ctx(disclosure_accepted=True, provider="demo:")
    ob = Onboarding(ctx)
    keep(ob)
    ob.go_to(ACTING_STEP)
    ob.mode_cards["dry-run"].click()
    ob.go_to(MEMORY_STEP)
    ob.memory_no.click()
    ob.go_to(TRY_STEP)
    ob.first_things[0].click()  # finishing from a first request saves the same
    assert (ctx.settings.mode, ctx.settings.memory_cloud, ctx.settings.onboarded) == ("dry-run", False, True)


def test_setup_again_keeps_a_mode_it_does_not_offer(app, keep):
    """"Show me around again" with Use my mouse on: no card is ticked, and the mode
    stays unless another is picked (or the mouse is turned off)."""
    ctx = onboarded_ctx(mode="drive", drive_allowed=True, drive_fallback="always", memory_cloud=False)
    ob = Onboarding(ctx)
    keep(ob)
    assert ob.selected_mode() == "drive" and not any(c.isChecked() for c in ob.mode_cards.values())
    assert ob.mouse.isChecked() and ob.memory_no.isChecked(), "setup shows the saved answers"
    ob.go_to(TRY_STEP)
    ob.next.click()
    assert ctx.settings.mode == "drive" and ctx.settings.memory_cloud is False
    ob.restart()
    ob.go_to(ACTING_STEP)
    ob.mouse.click()
    assert ob.selected_mode() == "background" and ob.mode_cards["background"].isChecked()
    ob.mode_cards["guide"].click()
    assert ob.selected_mode() == "guide"


def test_an_existing_settings_file_is_not_asked_again(app, keep, tmp_path):
    """An install that finished setup before the memory question existed keeps its
    answers, and setup does not open again by itself."""
    from voxling.core.config import load_settings, settings_path
    from voxling.ui.tray import Tray

    path = settings_path()
    path.write_text(json.dumps({"onboarded": True, "disclosure_accepted": True, "mode": "guide",
                                "provider": "demo:", "theme": "light", "settings_version": 3}), encoding="utf-8")
    s = load_settings()
    assert s.onboarded is True and s.mode == "guide" and s.memory_cloud is True, "no memory answer: the default"
    path.write_text(json.dumps({"onboarded": True, "memory_cloud": False, "provider": "demo:"}), encoding="utf-8")
    s = load_settings()
    assert s.onboarded is True and s.memory_cloud is False, "an earlier No stays No"
    tray = Tray(AppContext(s, MemSecrets(), Bridge()))
    tray.start()
    try:
        assert tray.onboarding is None, "setup does not open for an install that finished it"
        assert s.memory_cloud is False
    finally:
        for w in tray.windows():
            keep(w)
        tray.stop()


def test_settings_says_where_history_is_kept(app, keep):
    from voxling.ui.settings import SettingsWindow

    win = SettingsWindow(onboarded_ctx())
    keep(win)
    win.open_page("privacy")
    shown = _plain(" ".join(w.text() for w in win.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
                            and isinstance(w.text(), str)))
    assert "%LOCALAPPDATA%\\Voxling" in shown and "ordinary files" in shown
    assert "Turn this off to stop saving" in shown and "Clear history" in shown


def test_readme_says_voxling_starts_in_the_background():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    flat = " ".join(readme.split())
    assert "Start in **Practice**" not in flat and "Start in Practice" not in flat
    assert "It starts **In the background**" in flat and "asks before risky steps" in flat
    assert "pick **Practice** during setup or any time" in flat
    assert "| **In the background** (default) |" in readme, "the mode table leads with the default"
    assert "**How should Voxling start?**" in flat and "**Your preferences.**" in flat
    assert "`%LOCALAPPDATA%\\Voxling\\`" in flat and "Clear history" in flat
