"""No Safari, network, provider or Office installation is needed."""
import json
import subprocess
import zipfile
from xml.etree import ElementTree

import pytest

from voxling.mac import pages
from voxling.mac.actions import MacActionError

URL = "https://example.com/news"
OTHER = "https://example.org/"
URLS = (URL, OTHER)


class Safari:
    """Stands in for osascript: ``answer`` is a dict, a return code, or None for a page that never answers."""

    def __init__(self, monkeypatch, answer):
        self.answer, self.killed, self.commands = answer, 0, []
        monkeypatch.setattr(pages.subprocess, "Popen", self)

    def __call__(self, command, **kwargs):
        assert not kwargs.get("shell") and kwargs["stdin"] is subprocess.DEVNULL
        self.commands.append(command)
        self.now = self.answer(command[-1])
        self.returncode = None
        return self

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def communicate(self, timeout=None):
        if self.now is None and self.returncode is None:
            raise subprocess.TimeoutExpired("osascript", timeout)
        if self.returncode is None:
            self.returncode = self.now if isinstance(self.now, int) else 0
        return ("" if self.now is None or isinstance(self.now, int) else json.dumps(self.now)), ""


@pytest.mark.parametrize("text", [
    "", "file:///Users/me", "http://example.com", URL + "?token=private",
    URL + "#secret", "https://a@b.com", URL + " " + URL, "not-a-url",
    " ".join(URL + str(i) for i in range(11)),
])
def test_rejects_invalid_page_lists(text):
    with pytest.raises(MacActionError):
        pages.page_urls(text)


def test_safari_response_must_match_approved_address(monkeypatch):
    safari = Safari(monkeypatch, lambda url: dict(title="News", url=OTHER, text="private", cut=False))
    with pytest.raises(MacActionError, match="matching"):
        pages._read(URL)
    command, = safari.commands
    assert command[-1] == URL and URL not in command[-2]


def test_only_the_one_matching_tab_is_read_and_no_tab_is_switched():
    script = pages._READ
    assert "currentTab" not in script and "activate" not in script and "doJavaScript" not in script
    chosen = script.index("if (matches.length !== 1) return")  # two tabs with the address, or none: nothing is read
    for read in (".name()", ".text()"):
        assert script.index(read) > chosen, read


def test_export_writes_only_plain_text_and_keeps_partial_results(tmp_path, monkeypatch):
    safari = Safari(monkeypatch, lambda url: None if url == OTHER else dict(
        title="../../<title>", url=URL, text="العربية\n<xml>&\0" + "a" * 48000, cut=False))
    monkeypatch.setattr(pages, "READ_S", 0)
    urls = pages.page_urls(URL + " https://example.org")
    assert urls == URLS
    report = pages.export_pages(urls, tmp_path, lambda: False)
    assert "Saved 1 of 2" in report and "timed out" in report and "shortened" in report
    assert safari.killed == 1
    path, = tmp_path.iterdir()
    assert path.name == "Voxling page 01.docx"
    with zipfile.ZipFile(path) as doc:
        assert set(doc.namelist()) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
        assert doc.testzip() is None
        for name in doc.namelist():
            ElementTree.fromstring(doc.read(name))
        content = "".join(ElementTree.fromstring(doc.read("word/document.xml")).itertext())
        assert URL in content and "../../<title>" in content and "العربية<xml>&" in content


def test_existing_documents_skipped_before_read_and_stop_prevents_save(tmp_path, monkeypatch):
    path = tmp_path / "Voxling page 01.docx"
    path.write_bytes(b"keep")
    calls = []
    def read(url, cancelled):
        calls.append(url)
        return "title", "text", False
    monkeypatch.setattr(pages, "_read", read)
    report = pages.export_pages(URLS, tmp_path, lambda: bool(calls))
    assert calls == [OTHER] and "already exists" in report
    assert report.startswith("Stopped. Saved 0 of 2") and "1 not started or not finished" in report
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == b"keep"


def test_exclusive_create_even_when_another_app_saves_during_export(tmp_path, monkeypatch):
    path = tmp_path / "Voxling page 01.docx"
    def read(url, cancelled):
        path.write_bytes(b"another app")
        return "title", "body", False
    monkeypatch.setattr(pages, "_read", read)
    report = pages.export_pages((URL,), tmp_path, lambda: False)
    assert "Saved 0 of 1" in report and path.read_bytes() == b"another app"


def test_stop_ends_a_page_that_is_being_read_and_keeps_what_was_saved(tmp_path, monkeypatch):
    safari = Safari(monkeypatch, lambda url: None if url == OTHER else dict(
        title="News", url=URL, text="body", cut=False))
    report = pages.export_pages(URLS, tmp_path, lambda: len(safari.commands) == 2)
    assert safari.killed == 1
    assert report.startswith("Stopped. Saved 1 of 2")
    assert [p.name for p in tmp_path.iterdir()] == ["Voxling page 01.docx"]


def test_refused_automation_is_said_once(tmp_path, monkeypatch):
    safari = Safari(monkeypatch, lambda url: 1)
    report = pages.export_pages(URLS, tmp_path, lambda: False)
    assert len(safari.commands) == 1 and report.count("Automation") == 1
    assert not list(tmp_path.iterdir())


def test_a_document_that_does_not_read_back_is_not_reported_as_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "_read", lambda url, cancelled: ("title", "body", False))
    monkeypatch.setattr(pages.Path, "read_bytes", lambda self: b"cut short")
    report = pages.export_pages((URL,), tmp_path, lambda: False)
    assert "Saved 0 of 1" in report and "Could not save" in report
    assert not list(tmp_path.iterdir())
