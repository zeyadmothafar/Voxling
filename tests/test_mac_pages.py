"""No Safari, network, provider or Office installation is needed."""
import json
import subprocess
import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from voxling.mac import pages
from voxling.mac.actions import MacActionError

URL = "https://example.com/news"
OTHER = "https://example.org/"
URLS = (URL, OTHER)


@pytest.mark.parametrize("text", [
    "", "file:///Users/me", "http://example.com", URL + "?token=private",
    URL + "#secret", "https://a@b.com", URL + " " + URL, "not-a-url",
    " ".join(URL + str(i) for i in range(11)),
])
def test_rejects_invalid_page_lists(text):
    with pytest.raises(MacActionError):
        pages.page_urls(text)


def test_safari_response_must_match_approved_address(monkeypatch):
    def run(command, **kwargs):
        assert command[-1] == URL and URL not in command[-2] and not kwargs.get("shell")
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            dict(title="News", url=OTHER, text="private", cut=False)))
    monkeypatch.setattr(pages.subprocess, "run", run)
    with pytest.raises(MacActionError, match="matching"):
        pages._read(URL)


def test_export_writes_only_plain_text_and_keeps_partial_results(tmp_path, monkeypatch):
    def run(command, **kwargs):
        if command[-1] == OTHER:
            raise subprocess.TimeoutExpired(command, 8)
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            dict(title="../../<title>", url=URL, text="العربية\n<xml>&\0" + "a" * 48000, cut=False)))
    monkeypatch.setattr(pages.subprocess, "run", run)
    urls = pages.page_urls(URL + " https://example.org")
    assert urls == URLS
    report = pages.export_pages(urls, tmp_path, lambda: False)
    assert "Saved 1 of 2" in report and "timed out" in report and "shortened" in report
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
    def read(url):
        calls.append(url)
        return "title", "text", False
    monkeypatch.setattr(pages, "_read", read)
    report = pages.export_pages(URLS, tmp_path, lambda: bool(calls))
    assert calls == [OTHER] and "already exists" in report
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == b"keep"


def test_exclusive_create_even_when_another_app_saves_during_export(tmp_path, monkeypatch):
    path = tmp_path / "Voxling page 01.docx"
    def read(url):
        path.write_bytes(b"another app")
        return "title", "body", False
    monkeypatch.setattr(pages, "_read", read)
    report = pages.export_pages((URL,), tmp_path, lambda: False)
    assert "Saved 0 of 1" in report and path.read_bytes() == b"another app"
