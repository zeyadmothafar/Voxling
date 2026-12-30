"""The Mac app's log file and the report a tester can copy: what helps to find a fault, and nothing personal."""
from __future__ import annotations

import logging
import sys
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from tests.mac_window import away
from voxling.mac import PREVIEW, app, logs, window
from voxling.ui import i18n

KEY = "vox_" + "b" * 40


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = logging.getLogger("voxling")
    before = list(root.handlers), root.level, sys.excepthook, threading.excepthook
    monkeypatch.setattr(logs.Path, "home", classmethod(lambda cls: tmp_path))
    logs.recent.lines.clear()
    yield tmp_path
    for handler in set(root.handlers) - set(before[0]):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(before[1])
    sys.excepthook, threading.excepthook = before[2:]
    logs.recent.lines.clear()


def test_the_log_is_where_a_mac_keeps_logs_and_holds_no_key(home):
    logs.start()
    log = logging.getLogger("voxling.mac.test")
    log.warning("the service said %s", f"bad key {KEY}")
    try:
        raise ValueError(KEY)
    except ValueError:
        sys.excepthook(*sys.exc_info())
    text = (home / "Library" / "Logs" / "Voxling" / "voxling.log").read_text("utf-8")
    assert f"Mac preview {PREVIEW}" in text and "the service said" in text and "ValueError" in text and "the app goes on" in text
    assert KEY not in text


def test_the_report_says_versions_and_permissions_and_nothing_that_was_said(home):
    logs.start()
    logging.getLogger("voxling.mac.test").warning("%s failed after %d tries", "my private words", 3)
    report = logs.diagnostics("voxling")
    for line in (f"Mac preview {PREVIEW}", "macOS", "Microphone:", "Screen Recording:", "Accessibility:", "Input Monitoring:", "[text] failed after 3 tries"):
        assert line in report
    assert "private words" not in report and str(home) not in report


def test_a_disk_that_can_not_be_written_to_does_not_stop_the_app(home, monkeypatch):
    monkeypatch.setattr(logs.logging.handlers, "RotatingFileHandler", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    logs.start()


def test_the_checks_write_no_log(home, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(logs, "start", lambda: pytest.fail("a check began the log"))
    monkeypatch.setattr(window, "KeychainStore", lambda: object())
    assert app.main(["--smoke-test"]) == 0


def test_settings_has_both_buttons(home, monkeypatch):
    QApplication.instance() or QApplication([])
    ran = []
    monkeypatch.setattr(logs.subprocess, "run", lambda args, **kwargs: ran.append(args) or SimpleNamespace(returncode=0, stdout=""))
    w = window.Window()
    try:
        press = {b.text(): b for b in w.options.findChildren(QPushButton)}
        press["Copy diagnostics"].click()
        assert f"Mac preview {PREVIEW}" in QApplication.clipboard().text() and "nothing you said" in w.options.message.text()
        ran.clear()
        logs.path().parent.mkdir(parents=True)
        logs.path().write_text("x")
        press["Show log in Finder"].click()
        assert ran == [["/usr/bin/open", "-R", str(logs.path())]]
    finally:
        QApplication.clipboard().clear()
        away(w)


def test_no_request_and_no_words_reach_the_log(home, monkeypatch, caplog):
    """Which tool, how long and how it ended: never the arguments."""
    from voxling.mac.calls import Call, Calls

    QApplication.instance() or QApplication([])
    w = window.Window()
    try:
        calls, answers = Calls(w), []
        with caplog.at_level(logging.INFO, logger="voxling"):
            calls.take(Call("1", "email_draft", {"to": "sam@example.com", "text": "secret plan"}, answers.append))
            calls.take(Call("2", "made up tool", {}, answers.append))
        assert "tool email_draft: refused" in caplog.text and "tool unknown: refused" in caplog.text
        assert "secret" not in caplog.text and "sam@" not in caplog.text and "made up" not in caplog.text
        assert [answer["ok"] for answer in answers] == [False, False]
    finally:
        away(w)


@pytest.mark.parametrize("language", ["English", "Arabic", "French", "Spanish", "Dutch"])
def test_settings_fit_on_a_small_macbook(home, language):
    app_ = QApplication.instance() or QApplication([])
    w = window.Window()
    try:
        w.language.setCurrentIndex(w.language.findData(language))
        w.options.show()
        app_.processEvents()
        assert w.options.layout().totalHeightForWidth(640) <= 800
    finally:
        w.options.hide()
        i18n.set_language("en")
        away(w)


def lines(home):
    for handler in logging.getLogger("voxling").handlers:
        handler.flush()
    return logs.path().read_text("utf-8")


def test_the_log_holds_no_text_that_may_be_somebodys_words(home):
    """The lines come from code the Mac shares with Windows, so the Mac's file decides what it keeps."""
    shared = logging.getLogger("voxling.brain.live.job_worker")
    before = list(logging.getLogger("voxling").handlers)
    logs.start()
    try:
        shared.warning("worker: the service said %s", "invalid_request_error 429: 'meet Sara at the clinic'")
        shared.info("device %s, %d ms", "Sara's AirPods", 40)
        try:
            try:
                raise ValueError("clinic at noon")
            except ValueError as inner:
                raise RuntimeError("Sara: rate_limit_exceeded") from inner
        except RuntimeError:
            shared.warning("it failed", exc_info=True)
        text = lines(home)
    finally:
        for handler in [h for h in logging.getLogger("voxling").handlers if h not in before]:
            logging.getLogger("voxling").removeHandler(handler)
            handler.close()
    assert "Sara" not in text and "clinic" not in text and "AirPods" not in text
    assert "device [text], 40 ms" in text and "RuntimeError (rate_limit_exceeded)" in text and "ValueError (no code)" in text
    assert "test_mac_logs.py" in text  # where it happened stays
    assert "Sara" not in logs.diagnostics() and "clinic" not in logs.diagnostics()


def test_what_the_service_answered_is_logged_by_its_codes():
    assert logs.codes("Error 429 rate_limit_exceeded: the words 'my secret plan 2026'") == "429 rate_limit_exceeded"
    assert logs.codes("nothing to see") == "no code"
