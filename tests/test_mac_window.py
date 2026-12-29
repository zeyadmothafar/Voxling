"""The Mac window as someone meets it: the first steps, the conversation, the card with Yes and No, what helps when
something went wrong, and one language at a time."""
from __future__ import annotations

import os
import string
import time
from types import SimpleNamespace

import pytest
from tests.mac_window import away
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QMessageBox

from voxling.core import service
from voxling.core.config import Settings
from voxling.core.text import fmt
from voxling.core.types import ProviderError
from voxling.mac import jobs, theme, window
from voxling.mac.labels import EXAMPLES, LANGUAGES, OWN, own, shown
from voxling.ui import i18n
from voxling.ui.theme import load_fonts

YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
OURS = "vox_" + "a" * 40


class Store(dict):
    """Keychain, without a Mac."""

    def has(self, name):
        return name in self

    def set(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


@pytest.fixture
def make(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(window, "save_settings", lambda settings: None)
    monkeypatch.setattr(window, "microphone_status", lambda: "unknown")
    for name in ("screen_allowed", "request_screen_access", "accessibility_ready", "request_accessibility"):
        monkeypatch.setattr(window, name, lambda: False)
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda url: pytest.fail(f"opened {url.toString()}"))
    monkeypatch.setattr(jobs, "perform_action", lambda _: pytest.fail("Unexpected local action"))
    made = []

    def build(keys=("gemini",), settings=None):
        w = window.Window(settings)
        w.store = Store((name, "fake") for name in keys)
        w.show()
        w.use_saved_plan()
        app.processEvents()
        made.append(w)
        return w

    yield build
    i18n.set_language("en")
    for w in made:
        away(w)


def until(true):
    end = time.monotonic() + 5
    while not true() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.003)
    assert true()


def buttons(w):
    return {b.text(): b for b in w.findChildren(QAbstractButton) if b.isVisible() and b.text()}


def answering(w, act):
    """Do ``act`` once the card asks."""
    QTimer.singleShot(0, w, act)


# ---- the words


def test_every_own_sentence_is_whole_in_every_language():
    for english, said in OWN.items():
        fields = {name for _, name, _, _ in string.Formatter().parse(english) if name}
        assert set(said) == set(LANGUAGES) - {"en"}, english
        for code, text in said.items():
            assert text.strip() and {n for _, n, _, _ in string.Formatter().parse(text) if n} == fields, (code, english)
            assert not any("\u0600" <= c <= "\u06ff" for c in text) or code == "ar"
        assert english not in i18n.load_catalogue("ar"), f"in the shared catalogue already: {english}"


def test_an_error_and_its_hint_that_lost_their_marks_are_both_translated():
    message = "The connection to Voxling's service was lost."
    whole = " ".join((message, "Check your internet connection, then try again."))
    i18n.set_language("ar")
    try:
        said = shown(whole)
        assert not any(c.isascii() and c.isalpha() for c in said) and said.endswith("أخرى.")
        assert shown("Listening…") == i18n.tr("Listening") + "…"
        assert shown("Words nobody translated") == "Words nobody translated"
    finally:
        i18n.set_language("en")


@pytest.mark.parametrize("language", ["ar", "es", "fr", "nl"])
def test_no_english_is_left_in_another_language(make, language, monkeypatch):
    w = make((), Settings(ui_language=language))
    known = set(OWN) | set(i18n.load_catalogue(language))

    def check(where):
        QApplication.processEvents()
        for item in [*w.findChildren(QLabel), *w.findChildren(QAbstractButton), *w.findChildren(theme.Words)]:
            if item.isVisible():
                text = item.toPlainText() if isinstance(item, theme.Words) else item.text()
                assert text not in known or shown(text) == text, (where, text)

    for step in ("start", "voxling", "own", "permissions"):
        w.setup.go(step)
        check(step)
    w.setup.finished.emit()
    for i in range(w.mode.count()):
        w.mode.setCurrentIndex(i)
        check(w.mode.currentData())
    w.mode.setCurrentIndex(0)
    monkeypatch.setattr(theme.Card, "exec", lambda card: (card.show(), check("card"), card.hide(), NO)[-1])
    w.input.setText(EXAMPLES[language][0])
    check("a command")
    w._submit()
    for status in window.TROUBLE:
        w._say(status)
        check(status)
    w._say(fmt("Add a {service} key.", service="Gemini"))
    check("no key")
    assert w.layoutDirection() == (Qt.LayoutDirection.RightToLeft if language == "ar" else Qt.LayoutDirection.LeftToRight)


def test_what_was_said_follows_the_language(make):
    w = make()
    w.response.ask("What is this?")
    w._say("Done", "No matching local command. Nothing was sent or run.")
    w.language.setCurrentIndex(w.language.findText("العربية"))
    assert w.response.toPlainText() == i18n.tr("No matching local command. Nothing was sent or run.") != \
        "No matching local command. Nothing was sent or run."
    assert w.status.text() == i18n.tr("Done")
    w.response.setPlainText("Done")  # a model's own words stay as they are
    w.response.retranslate()
    assert w.response.toPlainText() == "Done"


# ---- the card


def test_only_a_press_on_yes_is_a_yes(make):
    w = make()
    ways = {
        "yes": (lambda: w.card._yes.click(), True),
        "no": (lambda: w.card._no.click(), False),
        "return": (lambda: QTest.keyClick(QApplication.focusWidget() or w.card, Qt.Key.Key_Return), False),
        "esc": (lambda: QTest.keyClick(w.card, Qt.Key.Key_Escape), False),
        "stop": (lambda: w.stop_button.click(), False),
    }
    for name, (act, approved) in ways.items():
        seen = []

        def look_and_act(act=act):
            seen.append((w.card.isVisible(), w.card.defaultButton() is w.card.button(NO), w.input.isEnabled(),
                         w.talk.isEnabled(), w.face.state, w.stop_button.isEnabled()))
            act()

        answering(w, look_and_act)
        assert w._confirm("Local action", "Open Notes on this Mac?") is approved, name
        assert seen == [(True, True, False, False, "waiting", True)]
        assert w.card.isHidden() and w.input.isEnabled() and w._review_box is None
        assert approved or w.status.text() == "Cancelled"


def test_closing_the_window_is_a_no(make):
    w = make()
    answering(w, w.close)
    assert w._confirm("Local action", "Open Notes on this Mac?") is False
    assert not w.isVisible()


def test_long_details_are_all_there(make):
    w = make()
    lines = "\n".join(f"{i}. https://news.example/{i}" for i in range(1, 60))
    said = []
    answering(w, lambda: (said.append((w.card.informativeText(), w.card.height() < w.height())), w.card.reject()))
    w._confirm("Review Safari tabs", "Open them?", lines, "Expand details to review the exact addresses.")
    assert said == [(lines, True)]


# ---- the conversation


def test_both_sides_of_a_conversation_are_kept(make):
    w = make()
    assert w.hero.isVisible() and not w.response.isVisible()
    w.job = SimpleNamespace(stopped=False, stop=lambda: None, wait=lambda: None)
    w._live = True
    w._busy(True)
    states = []
    for kind, text in (("status", "Listening…"), ("heard", "What is"), ("heard", "What is this?"),
                       ("final_input", "What is this?"), ("status", "Speaking…"), ("line", "0"), ("reply", "A map"),
                       ("reply", "A map."), ("status", "Listening…"), ("heard", "Thanks"), ("final_input", "Thanks"), ("line", "1"),
                       ("reply", "You're welcome.")):
        w._event(kind, text)
        states.append(w.face.state)
    turns = [(t.kind, t.words.toPlainText()) for t in w.response._turns]
    assert turns == [("you", "What is this?"), ("voxling", "A map."), ("you", "Thanks"), ("voxling", "You're welcome.")]
    assert states[:7] == ["listening", "hearing", "hearing", "processing", "speaking", "speaking", "speaking"]
    assert w.response.isVisible() and not w.hero.isVisible() and w.stop_button.isVisible() and not w.talk.isVisible()
    w.job = None
    w._busy(False)
    assert w.talk.isVisible() and not w.stop_button.isVisible()
    w.response.forget.click()
    assert w.hero.isVisible() and w.response.is_empty()


def test_a_secret_typed_by_mistake_is_not_repeated(make, monkeypatch):
    w = make()
    monkeypatch.setattr(window, "scrub", lambda text: text.replace("secret-key", "[hidden]"))
    w.input.setText("What is secret-key for?")
    w.submit.click()
    assert [t.words.toPlainText() for t in w.response._turns][0] == "What is [hidden] for?"
    assert w.job is None and "private" in w.status.text()


@pytest.mark.parametrize("between", [("status", "Listening…"), ("heard", "hm"), ("final_input", "hm")])
def test_a_reply_is_written_once_whatever_comes_between_its_words(make, between):
    """The first Mac run: every spoken answer stood there twice, once cut short."""
    w = make()
    w.job = SimpleNamespace(stopped=False, stop=lambda: None, wait=lambda: None, wait_for_user=lambda value: None)
    w._live = True
    for kind, text in (("heard", "Where is it?"), ("final_input", "Where is it?"), ("line", "0"), ("reply", "It is"), between,
                       ("reply", "It is in the Dock.")):
        w._event(kind, text)
    assert [t.words.toPlainText() for t in w.response._turns if t.kind == "voxling"] == ["It is in the Dock."]
    w.job = None


def test_words_that_were_voxlings_own_voice_are_taken_back(make):
    w = make()
    w.job = SimpleNamespace(stopped=False, stop=lambda: None, wait=lambda: None)
    w._live = True
    for kind, text in (("line", "0"), ("reply", "Shall I open it now?"), ("heard", "Shall I"), ("unheard", "")):
        w._event(kind, text)
    assert [(t.kind, t.words.toPlainText()) for t in w.response._turns] == [("voxling", "Shall I open it now?")]
    w.job = None


def test_a_written_answer_shows_bold_words_lists_and_code(make):
    w = make()
    w.response.setMarkdown("Press **Save**:\n\n- one\n- `two`\n\n![x](file:///etc/hosts) <b>raw</b>")
    text = w.response.toPlainText()
    assert "Press Save:" in text and "**" not in text and "`" not in text and "- one" not in text and "<b>raw</b>" in text
    words = w.response._reply.words
    words.selectAll()
    assert "font-weight" in words.toHtml() and "<img" not in words.toHtml()
    w.response.setPlainText("5 * 3 * 2 = 30")  # plain again: nothing is read as Markdown
    assert w.response.toPlainText() == "5 * 3 * 2 = 30"


def test_send_never_changes_and_a_command_says_when_voxling_asks(make):
    w = make()
    names = set()
    for text, local, asks in (("", False, False), ("What is this?", False, False), ("Open Notes", True, False),
                              ("New note", True, True)):
        w.input.setText(text)
        names.add((w.submit.text(), w.submit.accessibleName()))
        assert w.asks.isVisible() is asks and w.submit.isEnabled() is bool(text)
        assert (w.where.name == "lock") is local and ("stays on your Mac" in w.notice.text()) is local
    assert names == {("", "Send")}


# ---- what helps


@pytest.mark.parametrize("text, fixes", [
    ("Google rejected the key. Check the key.", ["Check the key", "Try again"]),
    ("Check your internet connection, then try again.", ["Try again"]),
    ("The microphone is unavailable. Check System Settings > Sound > Input and try again.", ["Open System Settings", "Try again"]),
])
def test_an_error_offers_what_helps(make, text, fixes):
    w = make()
    done = []
    w._again = lambda: done.append(1)
    w._say(window.FAILED, text)
    assert w.response.toPlainText() == text
    assert [item.text() for _name, item in w.response._reply.actions] == fixes
    assert not w.status.isVisible() and w.resting.isVisible()
    w._again = None  # the button does what it was made for
    buttons(w)["Try again"].click()
    assert done == [1]


def test_a_refused_microphone_leads_to_its_own_page(make, monkeypatch):
    w = make()
    opened = []
    monkeypatch.setattr(window, "microphone_status", lambda: "denied")
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    w.talk.click()
    buttons(w)["Open System Settings"].click()
    assert opened == [window.SYSTEM_PAGES["microphone"]] and opened[0].endswith("Privacy_Microphone")


def test_a_picture_is_not_sent_again_without_being_chosen(make, monkeypatch):
    w = make()
    monkeypatch.setattr(window, "Request", lambda *a, **k: pytest.fail("sent"))
    w._refill("What is on this?")
    assert w.input.text() == "What is on this?" and not w.share.isChecked() and w.attachment is None


# ---- the first time


def test_someone_new_is_led_through_the_first_steps(make, monkeypatch):
    settings = Settings(ui_language="en")
    w = make((), settings)
    assert w.pages.currentWidget() is w.setup and w.setup.step == "start"
    asked = []
    monkeypatch.setattr(service, "check_key", lambda key: asked.append(key) or "It works. Your plan is Plus.")
    buttons(w.setup)  # the choices are buttons with their own words inside
    w.setup.go("voxling")
    w.setup.field.setText(f" {OURS} ")
    w.setup.check.click()
    until(lambda: w.setup.step == "permissions")
    assert asked == [OURS] and w.store == {"voxling": OURS} and w.provider.currentData() == "voxling"
    assert "It works. Your plan is Plus." in [x.text() for x in w.setup.findChildren(QLabel) if x.isVisible()]
    assert not settings.onboarded
    w.setup.finish.click()
    assert settings.onboarded and w.pages.currentIndex() == 0 and w.talk.isVisible() and not w.add_key.isVisible()


def test_the_first_steps_can_wait(make):
    settings = Settings(ui_language="en")
    w = make((), settings)
    buttons(w)["Not now"].click()
    w.setup.finish.click()
    assert settings.onboarded and w.store == {} and w.add_key.isVisible() and not w.talk.isVisible()
    w.input.setText("What is this?")
    w.submit.click()
    assert w.job is None and w.status.text() == "Add a Gemini key."
    w.response._reply.actions[0][1].click()
    assert w.pages.currentWidget() is w.setup


@pytest.mark.parametrize("keys, settings", [(("openai",), Settings(ui_language="en")), ((), Settings(ui_language="en", onboarded=True)),
                                            ((), None)])
def test_nobody_else_sees_the_first_steps(make, keys, settings):
    w = make(keys, settings)
    assert w.pages.currentIndex() == 0
    assert not keys or w.provider.currentData() == "openai"


def test_a_wrong_key_is_not_kept_and_a_network_fault_does_not_lose_it(make, monkeypatch):
    w = make((), Settings(ui_language="en"))
    answers = [(False, "Google rejected the key. Check the key."), OSError("offline")]

    def check(code, key, settings):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(window, "check_own_key", check)
    w.setup.go("own")
    w.setup.field.setText("AIza" + "a" * 35)
    for said in ("did not accept this key", "could not be checked"):
        w.setup.check.click()
        until(lambda: w.setup.check.isEnabled())
        assert said in w.setup.message.text() and w.store == {}
    w.setup.anyway.click()
    assert w.store == {"gemini": "AIza" + "a" * 35} and w.setup.step == "permissions"


def test_a_key_goes_to_nobody_but_its_own_service(make, monkeypatch):
    w = make((), Settings(ui_language="en"))
    sent = []
    monkeypatch.setattr(window, "check_own_key", lambda code, key, settings: sent.append(code) or (True, "ok"))
    monkeypatch.setattr(service, "check_key", lambda key: sent.append("voxling") or "It works.")
    w.setup.go("own")
    w.setup.field.setText(OURS)
    w.setup.check.click()
    until(lambda: w.setup.step == "permissions")
    w.setup.go("own")
    w.setup.code = "gemini"
    w.setup.field.setText("sk-proj-" + "a" * 60)
    w.setup.check.click()
    until(lambda: w.setup.step == "permissions")
    assert sent == ["voxling", "openai"] and set(w.store) == {"voxling", "openai"}


def test_a_check_that_was_left_keeps_nothing(make, monkeypatch):
    w = make((), Settings(ui_language="en"))
    monkeypatch.setattr(service, "check_key", lambda key: (_ for _ in ()).throw(ProviderError("no")))
    w.setup.go("voxling")
    token = w.setup._asking
    w.setup.back.click()
    w.setup._answer(token, True, "It works.", True)
    assert w.store == {} and w.setup.step == "start"


def test_permissions_are_asked_one_by_one_and_only_after_a_press(make, monkeypatch):
    w = make((), Settings(ui_language="en"))
    asked = []
    monkeypatch.setattr(window, "request_microphone", lambda done: asked.append("microphone") or done(True))
    monkeypatch.setattr(window, "request_screen_access", lambda: asked.append("screen"))
    monkeypatch.setattr(window, "request_accessibility", lambda: asked.append("accessibility"))
    w.setup.go("permissions")
    QApplication.processEvents()
    assert asked == [] and not w.setup.reopen.isVisible()
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")
    for name in ("microphone", "screen", "accessibility"):
        w.setup._rows[name].press.click()
    QApplication.processEvents()
    assert asked == ["microphone", "screen", "accessibility"]
    assert w.setup._rows["microphone"].on.isVisible() and w.setup.reopen.isVisible()  # macOS wants Voxling started again
    assert w.setup._rows["screen"].press.text() == own("Open System Settings")


# ---- how it looks


def test_text_is_readable_in_both_schemes_and_sized_in_pixels(make):
    def light(value):
        parts = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in parts)
        return .2126 * r + .7152 * g + .0722 * b

    def contrast(a, b):
        high, low = sorted((light(a), light(b)), reverse=True)
        return (high + .05) / (low + .05)

    for ink in (theme.LIGHT_LOOK, theme.DARK_LOOK):
        for ground in (ink.top, ink.bottom, ink.panel, ink.raised, ink.hover):
            for words in (ink.text, ink.muted):
                assert contrast(words, ground) >= 4.5, (words, ground)
        assert contrast(ink.text, ink.mine) >= 4.5
        for words in (ink.ok, ink.warn, ink.danger, ink.accent):
            assert contrast(words, ink.panel) >= 4.5 and contrast(words, ink.top) >= 4.5
        for shade in (*ink.fill, *ink.fill_hover):
            assert contrast(ink.on_fill, shade) >= 4.5
        for shade in (*ink.stop, *ink.stop_hover):
            assert contrast("#FFFFFF", shade) >= 4.5
        assert "pt;" not in theme._stylesheet(ink)


@pytest.mark.parametrize("language", list(LANGUAGES))
def test_the_words_fit_in_the_smallest_window(make, language):
    app = QApplication.instance()
    before = app.font()
    font = QFont("Tajawal")  # the one typeface that is there on every computer that runs the tests
    assert load_fonts()
    app.setFont(font)
    try:
        _fits(make, language)
    finally:
        app.setFont(before)


def _fits(make, language):
    w = make((), Settings(ui_language=language, onboarded=True))
    w.resize(1, 1)
    QApplication.processEvents()
    assert w.width() <= 720 and w.height() <= 700
    for item in (*w.examples, w.talk, w.share, w.mode, w.provider, w.pictures, w.keys, w.settings, w.documents, w.apps):
        if item.isVisible():
            assert item.width() >= item.sizeHint().width(), (language, item.text() if hasattr(item, "text") else item)


@pytest.mark.parametrize("text", ["![!](x)[b](url)", "![a](https://example.com/p.png)", "![[a]](https://example.com/p.png)", "![a\\]](https://example.com/p.png)",
                                  "[![a](b)](https://example.com/p.png)", "![r][1]\n\n[1]: https://example.com/p.png", "!\u200b[a](https://example.com/p)",
                                  "![x\ny](https://example.com/p.png)"])
def test_an_answer_never_fetches_a_picture(make, text):
    w = make()
    w.response.setMarkdown(f"Before {text} after")
    words = w.response._reply.words
    assert "<img" not in words.document().toHtml() and words.loadResource(2, "https://example.com/p.png") is None
    assert "Before" in words.toPlainText() and "after" in words.toPlainText()
