"""Mac integration boundaries exercised with no real devices, accounts, or foreground apps."""
import asyncio
import io
import os
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from tests.mac_window import away
from voxling.connections.catalog import curated
from voxling.connections.policy import ToolFacts
from voxling.core import config, spending
from voxling.mac import connections, features, guide, jobs, window, work
from voxling.mac.attachments import prepare_image
from voxling.mac.control import TargetApp
from voxling.mac.find import FindResult
from voxling.ui import i18n
from voxling.ui.i18n import tr


@pytest.fixture
def panel(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    w = window.Window()
    w.store = SimpleNamespace(get=lambda name: "fake-" + name)
    w.show()
    app.processEvents()
    yield w
    i18n.set_language("en")
    away(w)


def finish(w):
    end = time.monotonic() + 4
    while w.job and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.005)
    assert w.job is None


def submit(w, mode, text):
    w.mode.setCurrentText(mode)
    w.input.setText(text)
    w.submit.click()
    finish(w)


def test_practice_does_not_use_keychain_or_launch_apps(panel, monkeypatch):
    panel.store = object()
    monkeypatch.setattr(jobs, "perform_action", lambda _: pytest.fail("Execution in Practice"))
    for text in ("new Excel workbook", "open Notes", "anything else"):
        submit(panel, "Practice", text)
        assert panel.status.text() == "Practice"
        assert not panel.share.isEnabled() and not panel.talk.isEnabled()
        assert panel.job is None


def test_a_note_is_saved_only_after_a_yes_and_an_empty_file_opens_at_once(panel, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "perform_action", lambda a: calls.append(a.title) or "Created")
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.No)
    submit(panel, "Assistant", "new note")
    assert not calls
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.Yes)
    submit(panel, "Assistant", "new note")
    assert len(calls) == 1 and panel.response.toPlainText() == "Created"
    monkeypatch.setattr(window.Card, "exec", lambda *args: pytest.fail("an empty document is not asked about"))
    submit(panel, "Assistant", "new Excel workbook")
    assert len(calls) == 2


@pytest.mark.parametrize("change", ["same", "moved", "ocr", "cancelled", "takeover"])
def test_review_rechecks_target_and_never_clicks_ocr(panel, monkeypatch, change):
    target = TargetApp(345, "com.example.app", "Example", 46)
    result = FindResult((100, 200), "Library", True, "accessibility", target.pid)
    clicks = []
    lookups = []
    panel.native = SimpleNamespace(previous_app=lambda: target,
                                   click=lambda *args, **kwargs: clicks.append(args))

    def search(label, *, pid, exact):
        lookups.append((label, pid, exact))
        if change == "ocr":
            return replace(result, actionable=False, source="ocr")
        if len(lookups) == 2:
            if change == "moved":
                return replace(result, point=(201, 200))
            if change == "takeover":
                panel._cancel.set()
        return result

    monkeypatch.setattr(features, "find_on_screen", search)
    monkeypatch.setattr(window.Card, "exec", lambda _: QMessageBox.No if change == "cancelled" else QMessageBox.Yes)
    submit(panel, "Control", "Library")
    assert clicks == ([(target, 100, 200)] if change == "same" else [])
    assert lookups == [("Library", target.pid, True)] * (1 if change in {"ocr", "cancelled"} else 2)


def test_local_find_marks_without_click(panel, monkeypatch):
    panel.store = object()
    panel.native = object()
    monkeypatch.setattr(features, "find_on_screen", lambda *a, **kw: FindResult((4, 4), "Settings", False, "ocr"))
    submit(panel, "Find on screen", "settings")
    assert panel.marker.isVisible()
    assert panel.response.toPlainText() == "Settings"
    panel.stop()
    assert not panel.marker.isVisible()


def test_typed_provider_context_and_image_are_one_shot(panel, monkeypatch):
    sent = []

    async def ask(key, question, frame, **kwargs):
        sent.append((key, frame, kwargs))
        return guide.Answer("Done")

    monkeypatch.setattr(work, "ask", ask)
    panel.provider.setCurrentText("OpenAI")
    panel.language.setCurrentIndex(panel.language.findData("Arabic"))
    assert panel.layoutDirection() == Qt.RightToLeft
    panel.options.context.setText("Keep replies short")
    panel.options.include.setChecked(True)
    image = io.BytesIO()
    Image.new("RGB", (1800, 900)).save(image, "JPEG", exif=b"Exif\0\0private")
    frame = prepare_image(image.getvalue())
    assert frame.width == 1600 and b"private" not in frame.jpeg
    panel._attach(lambda _: frame)
    assert not panel.share.isEnabled() and not panel.talk.isEnabled()
    submit(panel, "Assistant", "Explain this")
    assert sent[0][0:2] == ("fake-openai", None)
    assert callable(sent[0][2].pop("use")) and sent[0][2].pop("past") == ()
    assert sent[0][2] == dict(provider="openai", language="Arabic", attachment=frame, context="Keep replies short")
    assert panel.attachment is None and panel.share.isEnabled() and panel.talk.isEnabled()
    assert not panel.options.include.isChecked()
    submit(panel, "Assistant", "What else?")
    assert sent[1][2]["attachment"] is None and not sent[1][2]["context"]


def test_generation_requires_approval_and_manual_save(panel, monkeypatch, tmp_path):
    png = io.BytesIO()
    Image.new("RGB", (4, 4)).save(png, "PNG")
    monkeypatch.setattr(features, "generate_image", lambda key, prompt, **kwargs: png.getvalue())
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.No)
    submit(panel, "Create image", "mountain")
    assert panel.generated is None
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.Yes)
    submit(panel, "Create image", "mountain")
    dest = tmp_path / "result.png"
    assert not dest.exists() and panel.save_image.isVisible()
    monkeypatch.setattr(features.QFileDialog, "getSaveFileName", lambda *a: (str(dest), ""))
    panel.save_image.click()
    assert dest.read_bytes() == png.getvalue()


def test_limit_blocks_new_request_before_keychain_and_allows_practice(panel):
    panel.options.daily.setValue(.03)
    spending.record("task", "test", .04)
    panel.store = object()
    submit(panel, "Assistant", "what now?")
    assert "estimate" in panel.status.text()
    submit(panel, "Practice", "open Notes")
    assert "Notes" in panel.response.toPlainText()


def test_mac_data_directory_and_override(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("VOXLING_HOME", raising=False)
    assert config.data_dir() == tmp_path / "Library/Application Support/Voxling/data"
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "isolated"))
    assert config.data_dir() == tmp_path / "isolated/data"


def test_mcp_is_limited_to_reviewed_curated_read_tools():
    tool = ToolFacts("github", "GitHub", "list_issues", read_only=True)
    assert connections.readable(tool)
    for changed in (replace(tool, read_only=None), replace(tool, name="create_token"),
                    replace(tool, destructive=True), replace(tool, server="custom")):
        assert not connections.readable(changed)
    for name in ("issue_read", "pull_request_read", "get_me"):
        assert connections.readable(replace(tool, name=name)), name
        assert not connections.readable(replace(tool, name=name, read_only=None if name != "get_me" else False)), name
    for name in ("issue_write", "get_settings", "read_and_delete", "list_and_send", "check_and_refund_order", "fetch_password",
                 "sub_issue_write", "execute_query"):  # whatever the app says about them
        assert not connections.readable(replace(tool, name=name)), name
    calls = []

    async def call(*args, expected_tool):
        assert expected_tool == tool
        calls.append(args)
        return dict(content=[{"type": "text", "text": "Open Notes"}], is_error=False, structured=None)

    manager = SimpleNamespace(spec=curated, status=lambda _: SimpleNamespace(state=connections.CONNECTED),
                              connected_tools=lambda: [tool], call=call)
    assert asyncio.run(connections.reviewed_read(manager, tool, {})) == "Open Notes"
    manager.connected_tools = lambda: [replace(tool, read_only=False)]
    with pytest.raises(ValueError):
        asyncio.run(connections.reviewed_read(manager, tool, {}))
    assert len(calls) == 1


@pytest.mark.parametrize("invalid", ["[]", "true", "{", '{"bad":NaN}', "x" * 5000])
def test_mcp_rejects_invalid_arguments(invalid):
    with pytest.raises(ValueError):
        connections.parse_arguments(invalid)



@pytest.mark.parametrize("language", ["English", "Arabic", "French", "Spanish", "Dutch"])
def test_language_switch_preserves_mode_and_local_examples(panel, language):
    panel.language.setCurrentIndex(panel.language.findData(language))
    assert panel.mode.currentData() == "Assistant"
    for sample in panel.examples:
        sample.click()
        assert panel.input.text() == sample.text()
        assert jobs.match_action(sample.text()) is not None
    panel.mode.setCurrentIndex(1)
    panel.input.setText("new note")
    panel.submit.click()
    assert tr(jobs.match_action("new note").title) in panel.response.toPlainText()
    assert (tr("Nothing opened or saved.") == "Nothing opened or saved.") is (language == "English")


def test_unknown_local_command_stays_offline(panel, monkeypatch):
    def fail(*args):
        pytest.fail("Local command went online")
    monkeypatch.setattr(panel, "_begin", fail)
    submit(panel, "Local apps", "What is my schedule?")
    assert "Nothing was sent" in panel.response.toPlainText()
    assert not panel.talk.isEnabled()


def test_reviewed_safari_batch_continues_only_missing_panel(panel, monkeypatch):
    from voxling.mac.browser import BrowserResult
    calls = []

    def run(req, previous=None):
        targets = features.browser_request_targets(req, previous)
        calls.append(targets)
        if not previous:
            return BrowserResult(1, 2, targets[1:], "Verified one tab.", True)
        return BrowserResult(1, 1, (), "Verified remaining tab.")

    monkeypatch.setattr(features, "open_browser_tabs", run)
    monkeypatch.setattr(window.Card, "exec", lambda _: QMessageBox.No)
    submit(panel, "Practice", "open 2 tabs")
    submit(panel, "Assistant", "open 2 tabs")
    assert not calls
    monkeypatch.setattr(window.Card, "exec", lambda _: QMessageBox.Yes)
    submit(panel, "Assistant", "open https://one.example https://two.example")
    assert panel.status.text() == "Check Safari"
    submit(panel, "Assistant", "continue")
    assert panel.status.text() == "Verified"
    assert calls == [("https://one.example/", "https://two.example/"), ("https://two.example/",)]


def test_safari_refusals_are_local(panel, monkeypatch):
    monkeypatch.setattr(panel, "_begin", lambda *_: pytest.fail("Browser text went online"))
    for text in ("open 999 tabs", "open https://name:pass@example.org", "continue opening Safari tabs"):
        submit(panel, "Assistant", text)
        assert panel.status.text() == "Check Safari request"


def test_selected_provider_is_used_for_voice(panel, monkeypatch):
    from voxling.mac import live
    calls = []

    class FakeVoice:
        def __init__(self, **kwargs):
            calls.append((kwargs["provider"], kwargs["key"]))

        async def run(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(live, "LiveGuide", FakeVoice)
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")
    panel.provider.setCurrentText("OpenAI")
    assert "Gemini" not in panel.notice.text()
    panel.talk.click()
    finish(panel)
    assert calls == [("openai", "fake-openai")]


def test_scope_and_key_for_image_generation(panel, monkeypatch):
    calls = []
    monkeypatch.setattr(window.Card, "exec", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(features, "generate_image",
                        lambda key, prompt, **kwargs: calls.append((key, kwargs)) or b"image")
    panel.mode.setCurrentText("Create image")
    panel.provider.setCurrentText("OpenAI")
    panel.ratio.setCurrentText("16:9")
    submit(panel, "Create image", "mountains")
    assert calls == [("fake-openai", {"provider": "openai", "ratio": "16:9"})]


def test_ledger_read_errors_block_only_paid_calls(panel, monkeypatch):
    panel.options.monthly.setValue(2)

    def unreadable(*args, **kwargs):
        raise spending.LedgerUnreadable("unreadable")

    monkeypatch.setattr(spending.ledger(), "spent", unreadable)
    panel.store = object()
    submit(panel, "Assistant", "help")
    assert "Cannot verify" in panel.status.text()
    submit(panel, "Practice", "open Notes")
    assert "Notes" in panel.response.toPlainText()


def test_detected_secret_never_goes_to_cloud(panel):
    panel.store = object()
    submit(panel, "Assistant", "Please explain api_key=123456789abcdef")
    assert "private" in panel.status.text()


def test_safari_export_requires_explicit_approval_and_never_uses_ai(panel, monkeypatch, tmp_path):
    calls = []
    panel.store = object()
    monkeypatch.setattr(panel, "_begin", lambda *_: pytest.fail("Unexpected AI request"))
    monkeypatch.setattr(features, "export_pages",
                        lambda urls, folder, stop: calls.append((urls, folder, stop())) or "Saved 1 of 1")
    monkeypatch.setattr(features.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    monkeypatch.setattr(window.Card, "exec", lambda *_: QMessageBox.No)
    submit(panel, "Safari to Word", "https://example.com")
    assert not calls and not panel.share.isEnabled() and not panel.talk.isEnabled()
    monkeypatch.setattr(window.Card, "exec", lambda *_: QMessageBox.Yes)
    submit(panel, "Safari to Word", "https://example.com?token=private")
    assert not calls
    submit(panel, "Safari to Word", "https://example.com")
    assert calls == [(("https://example.com/",), tmp_path, False)]
    assert panel.response.toPlainText() == "Saved 1 of 1"


def test_stop_during_an_export_still_says_what_was_saved(panel, monkeypatch, tmp_path):
    started = []

    def export(urls, folder, cancelled):
        started.append(urls)
        end = time.monotonic() + 3
        while not cancelled() and time.monotonic() < end:
            time.sleep(.005)
        return "Stopped. Saved 1 of 2"

    monkeypatch.setattr(features, "export_pages", export)
    monkeypatch.setattr(features.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    monkeypatch.setattr(window.Card, "exec", lambda *_: QMessageBox.Yes)
    panel.mode.setCurrentText("Safari to Word")
    panel.input.setText("https://example.com https://example.org")
    panel.submit.click()
    end = time.monotonic() + 3
    while not started and time.monotonic() < end:
        QApplication.processEvents()
    panel.stop()
    finish(panel)
    QApplication.processEvents()
    assert panel.response.toPlainText() == "Stopped. Saved 1 of 2"
    assert panel.status.text() == "Export results"
