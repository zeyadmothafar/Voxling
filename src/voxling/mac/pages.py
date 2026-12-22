"""Export only explicitly chosen, already-open Safari pages to new Word files."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .actions import MacActionError
from .browser import BrowserError, _web_url

MAX_PAGES = 10
MAX_CHARS = 48_000
READ_S = 8.0

# Run in the macOS automation process, never inside a web page. Pass the URL
# as data. Recheck the tab after reading in case it navigated or was closed.
_READ = """
function run(args) {
    const safari = Application("com.apple.Safari");
    if (!safari.running() || safari.windows.length === 0) return "{}";
    const win = safari.windows[0];
    const matches = win.tabs().filter(tab => tab.url() === args[0]);
    if (matches.length !== 1) return "{}";
    const tab = matches[0];
    if (tab.url() !== args[0]) return "{}";
    const title = tab.name() || "";
    const text = tab.text() || "";
    if (tab.url() !== args[0] || (tab.name() || "") !== title) return "{}";
    return JSON.stringify({url: args[0], title: title.slice(0, 240), text: text.slice(0, 48000), cut: text.length > 48000});
}
"""


class _NoAccess(MacActionError):
    """macOS refused Safari itself, so no other page can be read either."""


class _Stopped(Exception):
    """The user pressed Stop while a page was being read."""


def page_urls(text: str) -> tuple[str, ...]:
    items = text.split()
    if not 1 <= len(items) <= MAX_PAGES:
        raise MacActionError("Choose 1 to 10 open Safari pages.")
    if any(not s.lower().startswith("https://") or "?" in s or "#" in s for s in items):
        raise MacActionError("Use complete HTTPS addresses without query strings or fragments.")
    try:
        urls = tuple(_web_url(item) for item in items)
    except BrowserError as exc:
        raise MacActionError(str(exc)) from None
    if len(set(urls)) != len(urls):
        raise MacActionError("Provide each address only once.")
    return urls


def _ask_safari(url, cancelled) -> str:
    """The fixed script's answer. Stop, or a slow page, ends the script at once: it only reads."""
    proc = subprocess.Popen(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", _READ, url],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
    )
    deadline = time.monotonic() + READ_S
    try:
        while True:
            try:
                out, _ = proc.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                if cancelled():
                    raise _Stopped from None
                if time.monotonic() >= deadline:
                    raise MacActionError("Safari timed out.") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    if proc.returncode:
        raise _NoAccess("Check Safari access under Privacy & Security → Automation.")
    return out


def _read(url, cancelled=lambda: False):
    try:
        data = json.loads(_ask_safari(url, cancelled))
    except (ValueError, OSError):
        raise MacActionError("Could not read Safari.") from None
    if (not isinstance(data, dict) or data.get("url") != url
            or not isinstance(data.get("text"), str) or not data["text"].strip()
            or not isinstance(data.get("title"), str) or type(data.get("cut")) is not bool):
        raise MacActionError("Check for one matching, loaded page in the front Safari window.")
    return data["title"][:240], data["text"][:MAX_CHARS], data["cut"] or len(data["text"]) > MAX_CHARS


def _document(title, url, body):
    # A minimal OOXML document with plain text only. No fields, macros, or external links.
    def paragraph(line, style=""):
        safe = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", line))
        return (f'<w:p><w:r><w:rPr>{style}</w:rPr><w:t xml:space="preserve">{safe}</w:t>'
                '</w:r></w:p>')

    paragraphs = [paragraph(title or "Safari page", '<w:b/><w:sz w:val="32"/>'),
                  paragraph(url, '<w:color w:val="555555"/>'), paragraph("")]
    paragraphs.extend(paragraph(line) for line in body.splitlines())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as doc:
        doc.writestr("[Content_Types].xml",
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
                     'officedocument.wordprocessingml.document.main+xml"/></Types>')
        doc.writestr("_rels/.rels",
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                     'relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        doc.writestr("word/document.xml",
                     '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                     '<w:body>' + "".join(paragraphs) + '</w:body></w:document>')
    return buf.getvalue()


def _check_urls(urls: tuple[str, ...]) -> None:
    if (not isinstance(urls, tuple) or any(not isinstance(url, str) for url in urls)
            or page_urls(" ".join(urls)) != urls):
        raise MacActionError("Review the addresses again.")


def _write_new(path: Path, data: bytes) -> None:
    stream = path.open("xb")
    identity = None
    try:
        with stream:
            identity = os.fstat(stream.fileno())
            stream.write(data)
        if path.read_bytes() != data:  # saved means read back
            raise OSError("The saved document differs.")
    except OSError:
        # Remove an incomplete document only if it is still the one we created.
        try:
            if identity is not None and os.path.samestat(identity, path.lstat()):
                path.unlink()
        except OSError:
            pass
        raise


def export_pages(urls: tuple[str, ...], folder: Path, cancelled) -> str:
    _check_urls(urls)
    results = []
    saved = 0
    stopped = False
    for number, url in enumerate(urls, 1):
        if cancelled():
            stopped = True
            break
        name = f"Voxling page {number:02d}.docx"
        path = folder / name
        try:
            if path.exists() or path.is_symlink():
                raise FileExistsError
            title, text, cut = _read(url, cancelled)
            data = _document(title, url, text)
            if cancelled():
                raise _Stopped
            _write_new(path, data)
            saved += 1
            results.append(name + (" (shortened)" if cut else ""))
        except _Stopped:
            stopped = True
            break
        except FileExistsError:
            results.append(f"{number}. Skipped. {name} already exists.")
        except _NoAccess as exc:
            results.append(f"{number}. {exc}")
            break
        except MacActionError as exc:
            results.append(f"{number}. {exc}")
        except OSError:
            results.append(f"{number}. Could not save. Check folder access and free space.")
    heading = f"Saved {saved} of {len(urls)} in {folder}"
    if stopped:
        heading = "Stopped. " + heading
    if number_left := len(urls) - len(results):
        results.append(f"{number_left} not started or not finished. Nothing was saved for them.")
    return heading + "\n\n" + "\n".join(results)
