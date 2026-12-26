"""Calendar drafts, Safari links, jobs of several steps and Office files, from the Mac window's own field.

Every one passes the same approval step. No model, calendar, Safari or Office app is involved: what would reach
macOS is replaced and only recorded.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from tests.mac_window import away
from voxling.brain.live import job_worker
from voxling.core import config, safe_file, spending
from voxling.core.types import Usage
from voxling.mac import calendar_event, features, jobs, options, window
from voxling.mac.actions import MacAction, MacActionError
from voxling.mac.browser import BrowserRequest, BrowserResult
from voxling.mac.stories import Stories
from voxling.ui import i18n

NOW = datetime(2026, 12, 21, 10, 0)  # a Monday
OFF = SimpleNamespace(spend_limit_day=0, spend_limit_month=0)


@pytest.fixture
def panel(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(calendar_event, "_now", lambda: NOW)
    w = window.Window()
    w.store = SimpleNamespace(get=lambda name: "fake-" + name)
    w.show()
    app.processEvents()
    yield w
    i18n.set_language("en")
    away(w)


@pytest.fixture
def ran(monkeypatch):
    """What would have reached macOS, in order."""
    calls = []
    monkeypatch.setattr(jobs, "perform_action", lambda a: calls.append(str(a.title)) or "macOS took the request.")
    monkeypatch.setattr(jobs, "is_open", lambda a: True)
    monkeypatch.setattr(jobs, "perform_event", lambda e: calls.append(e) or "Opened the draft.")
    monkeypatch.setattr(jobs, "open_browser_tabs",
                        lambda r: calls.append(r.targets) or BrowserResult(len(r.targets), len(r.targets), (), "Tabs."))
    return calls


@pytest.fixture
def asked(monkeypatch):
    """The words a Mac shows in every approval dialog (never its title); ``answers`` are given in turn, then Yes."""
    seen = SimpleNamespace(texts=[], answers=[])

    def answer(box):
        seen.texts.append("\n".join(filter(None, (box.text(), box.informativeText(), box.detailedText()))))
        assert box.defaultButton() is box.button(QMessageBox.No)
        reply = seen.answers.pop(0) if seen.answers else True
        return QMessageBox.Yes if (reply() if callable(reply) else reply) else QMessageBox.No

    monkeypatch.setattr(QMessageBox, "exec", answer)
    return seen


def finish(w):
    end = time.monotonic() + 5
    while w.job and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.003)
    assert w.job is None


def submit(w, mode, text):
    w.mode.setCurrentIndex(w.mode.findData(mode))
    w.input.setText(text)
    w.submit.click()
    finish(w)


def offline(w, monkeypatch):
    monkeypatch.setattr(w, "_begin", lambda *_: pytest.fail("A local request went online"))


# --------------------------------------------------------------------------- calendar drafts


def test_a_calendar_draft_shows_the_exact_day_and_waits_for_a_yes(panel, monkeypatch, ran, asked):
    offline(panel, monkeypatch)
    asked.answers = [False]
    text = "schedule an event tomorrow at 4pm called Review"
    submit(panel, "Assistant", text)
    assert not ran and panel.status.text() == "Cancelled"
    assert "Review" in asked.texts[0] and "Tuesday 22 December 2026, 16:00" in asked.texts[0]
    submit(panel, "Assistant", text)
    assert [e.subject for e in ran] == ["Review"]
    assert panel.status.text() == "Check the app"  # a draft is never called done


def test_practice_shows_the_draft_and_makes_none(panel, ran, asked):
    submit(panel, "Practice", "schedule an event tomorrow at 4pm called Review")
    assert "22 December 2026" in panel.response.toPlainText() and "Nothing opened or saved." in panel.response.toPlainText()
    assert not ran and not asked.texts


@pytest.mark.parametrize("words", ["schedule an event called Review", "schedule an event next week called Review",
                                   "schedule an event yesterday at 4pm called Review"])
def test_an_unclear_day_is_asked_about_in_plain_words(panel, monkeypatch, ran, asked, words):
    offline(panel, monkeypatch)
    submit(panel, "Assistant", words)
    said = panel.response.toPlainText()
    assert said and "ask the user" not in said.lower()
    assert not ran and not asked.texts and panel.status.text() == "Check your request"


def test_a_guessed_hour_is_pointed_out(monkeypatch):
    monkeypatch.setattr(calendar_event, "_now", lambda: NOW)
    plan = calendar_event.match_event("schedule an event tomorrow at 4 called Review")
    assert any("morning or afternoon" in line for line in plan.schedule)


# --------------------------------------------------------------------------- stories and search results


def test_links_are_shown_with_their_titles_before_they_open(panel, monkeypatch, asked):
    opened = []
    found = (("First story", "https://news.example/1"), ("Second story", "https://news.example/2"))
    monkeypatch.setattr(Stories, "read", lambda self: found)
    monkeypatch.setattr(features, "open_browser_tabs",
                        lambda r, p=None: opened.append(r.targets) or BrowserResult(2, 2, (), "Opened."))
    offline(panel, monkeypatch)
    submit(panel, "Assistant", "open the top 3 news stories")
    finish(panel)
    assert "First story" in asked.texts[0] and "https://news.example/2" in asked.texts[0]
    assert "found 2 of 3" in asked.texts[0]
    assert opened == [("https://news.example/1", "https://news.example/2")] and panel.status.text() == "Verified"


def test_practice_does_not_read_safari(panel, monkeypatch):
    monkeypatch.setattr(Stories, "read", lambda self: pytest.fail("Safari was read in Practice"))
    submit(panel, "Practice", "open 3 search results")
    assert "Nothing was read or opened." in panel.response.toPlainText()


# --------------------------------------------------------------------------- jobs of several steps


def test_each_step_waits_for_its_own_yes(panel, monkeypatch, ran, asked):
    offline(panel, monkeypatch)
    submit(panel, "Assistant", "open Notes then open Calculator")
    assert ran == ["Open Notes", "Open Calculator"] and len(asked.texts) == 2
    assert "Step 1 of 2" in asked.texts[0] and "Notes" in asked.texts[0] and "Calculator" not in asked.texts[0]
    assert panel.status.text() == "Done" and "All 2 steps are done and checked." in panel.response.toPlainText()


def test_a_no_ends_the_job_and_says_how_far_it_came(panel, ran, asked):
    asked.answers = [True, False]
    submit(panel, "Assistant", "open Notes then open Calculator then open Safari")
    assert ran == ["Open Notes"] and len(asked.texts) == 2
    assert panel.status.text() == "Job stopped" and "Stopped after 1 of 3 steps" in panel.response.toPlainText()


def test_a_step_that_failed_ends_the_job(panel, monkeypatch, asked, ran):
    def refuse(action):
        raise MacActionError("Notes is unavailable on this Mac.")

    monkeypatch.setattr(jobs, "perform_action", refuse)
    submit(panel, "Assistant", "open Notes then open Calculator")
    assert len(asked.texts) == 1 and panel.status.text() == "Job stopped"
    assert "Notes is unavailable" in panel.response.toPlainText()


def test_an_unchecked_step_is_never_called_done(panel, monkeypatch, ran, asked):
    monkeypatch.setattr(jobs, "is_open", lambda a: False)
    submit(panel, "Assistant", "open Notes then open Calculator")
    assert panel.status.text() == "Check the app" and "could not check" in panel.response.toPlainText()


def test_stop_during_a_step_keeps_its_result_and_starts_no_other(panel, monkeypatch, ran, asked):
    def slow(action):
        ran.append(str(action.title))
        end = time.monotonic() + 3
        while not panel._cancel.is_set() and time.monotonic() < end:
            time.sleep(.003)
        return "macOS took the request."

    monkeypatch.setattr(jobs, "perform_action", slow)
    panel.input.setText("open Notes then open Calculator")
    panel.submit.click()
    end = time.monotonic() + 3
    while not ran and time.monotonic() < end:
        time.sleep(.003)
    panel.stop()
    finish(panel)
    assert ran == ["Open Notes"] and len(asked.texts) == 1
    assert "Stopped after 1 of 2 steps" in panel.response.toPlainText()


def test_stop_in_the_approval_dialog_is_a_no(panel, ran, asked):
    asked.answers = [lambda: panel.stop() or False]
    submit(panel, "Assistant", "open Notes then open Calculator")
    assert not ran and "Stopped after 0 of 2 steps" in panel.response.toPlainText()


def test_a_chain_with_an_unknown_part_runs_nothing(panel, monkeypatch, ran, asked):
    offline(panel, monkeypatch)
    submit(panel, "Assistant", "open Notes then write a poem")
    assert not ran and not asked.texts and "nothing ran" in panel.response.toPlainText()


# --------------------------------------------------------------------------- a plan from the planning model


class Planner:
    """The planning model: one scripted answer per call."""

    model = "gemini-4-hydrogen"

    def __init__(self, *answers):
        self.answers, self.seen, self.closed = list(answers), [], False

    async def next(self, system, tools, contents):
        self.seen.append((system, [t.name for t in tools], contents))
        calls = self.answers.pop(0)
        return {"parts": [{"functionCall": {"name": n, "args": a}} for n, a in calls]}, Usage(100, 20)

    async def aclose(self):
        self.closed = True


def propose(*steps):
    return "propose", {"steps": list(steps)}


OK, NOT_OK = ("finish", {"ok": True, "summary": "x"}), ("finish", {"ok": False, "summary": "x"})


def plan(text, model, cancelled=lambda: False, limits=OFF):
    return asyncio.run(jobs.prepare_plan(text, "gemini", "fake-key", limits, cancelled, make_model=lambda key: model))


def test_the_model_only_writes_steps_and_code_checks_each_one():
    model = Planner([propose("open Notes", "open https://example.com"), OK])
    made = plan("open my notes and example.com please", model)
    assert made.steps == (MacAction.NOTES, BrowserRequest(("https://example.com/",)))
    assert model.closed and "user approves each step" in model.seen[0][0]


@pytest.mark.parametrize("steps", [
    ["open Terminal"], ["delete my files"], ["open https://evil.example"], ["open Notes", "open notes"], [], "open Notes",
    ["open Notes"] * 9, [{"run": "x"}],
])
def test_steps_outside_the_list_are_refused(steps):
    with pytest.raises(MacActionError, match="nothing ran"):
        plan("open my notes", Planner([("propose", {"steps": steps})], [NOT_OK]))


def test_a_plan_the_model_calls_incomplete_is_not_offered():
    with pytest.raises(MacActionError, match="every part"):
        plan("open notes and write my essay", Planner([propose("open Notes"), NOT_OK]))


def test_an_unclear_day_in_a_plan_is_the_users_question(monkeypatch):
    monkeypatch.setattr(calendar_event, "_now", lambda: NOW)
    with pytest.raises(jobs.EventQuestion):
        plan("plan a review", Planner([propose('schedule an event in Apple Calendar called "Review"')], [NOT_OK]))


def test_a_key_in_the_job_and_a_reached_limit_send_nothing():
    model = Planner([propose("open Notes"), OK])
    with pytest.raises(MacActionError, match="private"):
        plan("open notes with api_key=123456789abcdef", model)
    spending.record("task", "test", .5)
    with pytest.raises(MacActionError):
        plan("open notes", model, limits=SimpleNamespace(spend_limit_day=.1, spend_limit_month=0))
    assert not model.seen


def test_stop_ends_a_request_that_hangs():
    class Hangs(Planner):
        async def next(self, *args):
            await asyncio.sleep(30)

    started = time.monotonic()
    with pytest.raises(MacActionError, match="Stopped"):
        plan("open notes", Hangs(), cancelled=lambda: time.monotonic() - started > .2)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("status, words", [(429, "no free use left"), (401, "did not accept"), (500, "Google")])
def test_a_refused_key_is_explained(status, words):
    class Refuses(Planner):
        async def next(self, *args):
            raise job_worker.WorkerError(f"Google refused the request ({status}).")

    with pytest.raises(MacActionError, match=words) as caught:
        plan("open notes", Refuses())
    assert "Nothing ran" in str(caught.value)


def test_a_planned_job_asks_before_every_step(panel, monkeypatch, ran, asked):
    sent = []

    async def prepare(text, provider, key, limits, cancelled):
        sent.append((text, provider, key))
        return jobs.Plan((MacAction.NOTES, MacAction.SAFARI))

    monkeypatch.setattr(features, "prepare_plan", prepare)
    asked.answers = [True, False]
    submit(panel, "Plan a job", "get me ready to take notes from the web")
    assert sent == [("get me ready to take notes from the web", "gemini", "fake-gemini")]
    assert ran == ["Open Notes"] and len(asked.texts) == 2


def test_plan_mode_needs_no_model_for_known_commands(panel, monkeypatch, ran, asked):
    monkeypatch.setattr(features, "prepare_plan", lambda *a: pytest.fail("A known command went to the model"))
    submit(panel, "Plan a job", "open Notes then open Safari")
    assert ran == ["Open Notes", "Open Safari"]


# --------------------------------------------------------------------------- a spoken yes


def voice(panel, monkeypatch):
    panel.job = SimpleNamespace(stopped=False, stop=lambda: setattr(panel.job, "stopped", True))
    panel._live, panel._error = True, False
    panel._heard = panel._reply = ""
    monkeypatch.setattr(panel, "shutdown", lambda: None)


@pytest.mark.parametrize("answer, ends", [("yes", True), ("Yes please.", True), ("نعم", True), ("oui", True), ("no", False),
                                          ("yes but wait", False), ("what does it do?", False), ("okay so", False)])
def test_only_a_plain_yes_opens_the_review(panel, monkeypatch, ran, answer, ends):
    voice(panel, monkeypatch)
    try:
        panel._event("heard", "Open Notes")
        panel._event("final_input", "Open Notes")
        assert panel.voice_action.isVisible()
        panel._event("reply", "I can offer that for review.")
        panel._event("heard", answer)
        panel._event("final_input", answer)
        assert panel.job.stopped is ends and (panel._review is MacAction.NOTES) is ends
        assert not ran  # the review dialog still has to be answered
    finally:
        panel.job = panel._review = None


def test_a_yes_later_in_the_talk_is_no_answer(panel, monkeypatch):
    voice(panel, monkeypatch)
    try:
        for line in ("Open Notes", "what is the weather like", "yes"):
            panel._event("heard", line)
            panel._event("final_input", line)
        assert not panel.job.stopped
        panel._event("reply", "Open Calculator")  # a model's words are never a request
        assert panel._proposal is None
    finally:
        panel.job = None


# --------------------------------------------------------------------------- documents, keys, settings, languages


def test_documents_open_from_the_window_and_offer_no_ai(panel, monkeypatch):
    shown = []
    monkeypatch.setattr(QDialog, "exec", lambda dialog: shown.append([b.text() for b in dialog.findChildren(window.QPushButton)]) or 0)
    panel.documents.click()
    assert shown == [["Open file…", "Export Word copy…", "Close"]]


def test_a_word_copy_is_new_checked_and_leaves_the_original(tmp_path):
    from voxling.mac import documents, pages

    source = tmp_path / "source.docx"
    source.write_bytes(pages._document("Title", "https://example.com/", "First line\nSecond line"))
    before = source.read_bytes()
    preview = documents.read_document(source)
    assert "Second line" in preview.text
    copy = documents.export_word(preview, tmp_path / "copy.docx", "A new line")
    assert "A new line" in documents.read_document(copy).text
    with pytest.raises(documents.DocumentError, match="exists"):
        documents.export_word(preview, copy, "Another")
    assert source.read_bytes() == before


@pytest.mark.parametrize("key, odd", [("AIza" + "a" * 35, False), ("AQ." + "b" * 40, False), ("hello", True)])
def test_both_kinds_of_google_key_are_known_and_any_key_can_be_saved(panel, monkeypatch, key, odd):
    kept = {}
    panel.store = SimpleNamespace(get=kept.get, set=kept.__setitem__)

    def fill(dialog):
        texts = [x.text() for x in dialog.findChildren(window.QLabel)]
        assert any("AIza" in t and "AQ." in t for t in texts) and any("free key" in t for t in texts)
        dialog.findChild(window.QLineEdit).setText(key)
        assert any("does not look like" in x.text() for x in dialog.findChildren(window.QLabel)) is odd
        next(b for b in dialog.findChildren(window.QPushButton) if b.text() == "Save").click()

    monkeypatch.setattr(QDialog, "exec", fill)
    panel._key_dialog("gemini")
    assert kept == {"gemini": key} and panel.status.text() == "Key saved in Keychain"


def test_a_key_that_is_not_switched_on_yet_is_explained(panel):
    panel.store = SimpleNamespace(get=lambda name: "AQ." + "b" * 40)
    refusal = "Google rejected the key (UNAUTHENTICATED)."
    assert panel._explained(refusal) == refusal
    panel._new_key = ("gemini", time.monotonic())
    assert "still switching this key on" in panel._explained(refusal)
    assert "leaked" in panel._explained("Google rejected the key (it was leaked).")


@pytest.mark.skipif(sys.platform == "darwin", reason="the Windows setup is not part of the Mac app")
def test_the_money_words_are_the_windows_setups():
    from voxling.ui import onboarding

    assert window.GOOGLE_MONEY == onboarding.GOOGLE_MONEY


def test_language_and_limits_are_kept(monkeypatch):
    QApplication.instance() or QApplication([])
    w = window.Window(config.load_settings())
    try:
        w.language.setCurrentIndex(w.language.findData("French"))
        w.options.daily.setValue(2.5)
        kept = config.load_settings()
        assert kept.ui_language == "fr" and kept.spend_limit_day == 2.5
    finally:
        away(w)
    again = window.Window(config.load_settings())
    try:
        assert again.language.currentData() == "French" and again.options.daily.value() == 2.5
        assert again.keys.text() == i18n.tr("API key") != "API key"
    finally:
        i18n.set_language("en")
        away(again)


def test_a_damaged_settings_file_comes_back_and_is_told(panel):
    kept = config.Settings(ui_language="nl", spend_limit_month=7)
    config.save_settings(kept)
    config.settings_path().write_bytes(b"\0" * 200)
    safe_file.take_events()
    assert config.load_settings().spend_limit_month == 7
    panel.tell_saved_files()
    assert "restored your settings" in panel.response.toPlainText()


def test_dialects_are_the_ones_the_prompt_knows():
    from voxling.brain.live.prompt import ARABIC_DIALECTS

    assert options.DIALECTS.keys() - {"match"} == ARABIC_DIALECTS.keys()


def test_every_example_is_a_command_the_mac_knows():
    from voxling.mac.actions import match_action
    from voxling.mac.labels import EXAMPLES, LANGUAGES

    assert EXAMPLES.keys() == LANGUAGES.keys() == set(i18n.SUPPORTED)
    assert all(match_action(text) for texts in EXAMPLES.values() for text in texts)


def test_the_voice_that_asks_on_windows_leaves_a_mac_to_the_click(monkeypatch, caplog):
    """No voice of Windows on a Mac: the shared code says so quietly, and only a click can answer then."""
    import asyncio
    import sys

    from voxling.brain.live.app_voice import AppVoice
    from voxling.controller import Controller
    from voxling.voice import tts

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(tts, "_voices_cache", None)
    settings = SimpleNamespace(tts_voice="", tts_rate=1.0)
    question = [("en", "Permission needed: Run ipconfig.", "Shall I?")]
    assert Controller._app_voice(SimpleNamespace(settings=settings)) is None
    assert tts.installed_voices() == []
    assert asyncio.run(AppVoice(settings).render(question)) is None and not caplog.records
    monkeypatch.setattr(tts, "_voices_cache", [tts.Voice("v1", "A voice", "en-US")])  # even with a list from elsewhere
    assert asyncio.run(AppVoice(settings).render(question)) is None
