"""An email's layout in real browsers: written, replaced, translated and turned right to left, read from the page.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser (Chrome, Edge, Brave)
opens a local page like Gmail's compose window with a throwaway profile, out of sight, on a window station of its own:
the user's screen, mouse, keyboard and clipboard are never touched. What the page then holds is read from the page
itself (its HTML and computed styles, through the browser's own debugging port), not through Voxling. No account,
nothing is sent, and only the processes the test started are stopped.

The browser's own writing-direction keys need a right-to-left keyboard language, which that station has not: they are
tested on a hidden desktop of the usual one, without the clipboard, where this PC has such a keyboard.

``python tests/test_webmail_layout_real.py measure 10`` counts how often each way of setting right to left holds."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_mail_layout import ARABIC, SIGNATURE, SIX, TRIP  # noqa: E402

ENABLED = sys.platform == "win32" and os.environ.get("VOXLING_REAL_BROWSER_TESTS") == "1"
KEYS = ("chrome", "msedge", "brave")
FLAGS = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--new-window", "--remote-debugging-port=0",
         "--window-size=1100,900", "--disable-features=CalculateNativeWinOcclusion",
         "--disable-backgrounding-occluded-windows")
PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Compose Mail - Gmail</title>
<style>#body{font-family:Arial,Helvetica,sans-serif;font-size:small;color:#222;width:700px;min-height:300px;
max-height:420px;overflow-y:auto}</style></head><body><div role="dialog" aria-label="New Message" style="width:760px">
<input aria-label="To recipients" role="combobox" type="text"><input aria-label="Subject" type="text">
<div role="textbox" aria-label="Message Body" aria-multiline="true" contenteditable="true" id="body" tabindex="1"></div>
<div role="button" tabindex="0" aria-label="Attach files" style="display:inline-block;width:20px;height:20px"></div>
</div></body></html>"""
ENGLISH = ("## Weekly summary\n\nHello Dana,\n\nHere are **six stories** from [the news page](https://example.com/news)."
           "\n\n" + "\n\n".join(f"### Story {n}: markets on 22 December\n\nThe S&P 500 rose 1.{n}% to 5,9{n}0 points. "
                                 + "Analysts expect calm trading until March. " * 4
                                 + f"\n\n1. Nasdaq: +0.{n}%\n2. Oil: $7{n}.40\n3. Gold: $2,6{n}5" for n in range(1, 7))
           + "\n\nBest regards,\nSam")
TABLE = ('<div style="text-align:center">Bring your passport</div><table border="1"><tbody><tr><td>Day 1</td>'
         '<td>Museum</td></tr></tbody></table>')


def _browsers() -> list[tuple[str, str]]:
    if not ENABLED:
        return []
    from voxling.skills import browsers

    return [(b.key, b.exe) for b in browsers.installed() if b.key in KEYS and b.exe and Path(b.exe).is_file()]


def _outside(out: Path, key: str, exe: str, mode: str, *, own: bool = True, timeout_s: float = 100) -> dict:
    from voxling.bench.desktop import HiddenDesktop

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "VOXLING_HOME": str(out.parent / "home"), "PYTHONUTF8": "1"}
    with HiddenDesktop(f"VoxlingLayout{os.getpid()}{key}{mode}", own_clipboard=own) as desk:
        code = desk.run([sys.executable, __file__, "inner", str(out), key, exe, mode], env=env, timeout_s=timeout_s)
    result = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {"error": "no report"}
    assert code == 0 and "error" not in result, result
    return result


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_an_email_keeps_its_layout_in_a_real_browser(tmp_path, key, exe):
    result = _outside(tmp_path / "result.json", key, exe, "layout")
    for name in ("new_arabic", "new_english", "replaced", "turned"):
        step = result[name]
        assert step["state"] == "ok" and step["page"] == "ok", (name, step)
        assert step["links"] == 2 and step["bold"] == 1 and step["signature"], (name, step)
        way = "ltr" if name == "new_english" else "rtl"
        assert set(step["sides"]) == {way} and step["direction"] in (way, ""), (name, step)
    assert result["again"] == ["ok", "same"]
    step = result["translated"]
    assert step["state"] == "ok" and step["left"] == 0 and step["direction"] == "rtl" and step["subject"] == "رحلتك", step
    assert step["lines"] == [["h", "خطة الرحلة"], ["p", "مرحبا دانا،"], ["p", "اقرئي الخطة وردي قبل الساعة 5."],
                             ["ul", "الرحلة الساعة 9:40"], ["ul", "الفندق: 3 ليال"], ["p", "أحضري جواز سفرك"],
                             ["p", "اليوم 1"], ["p", "المتحف"]], step
    assert step["links"] == 2 and step["signature"] and step["centred"] == 1 and step["cells"] == 2, step
    assert result["clipboard"] == ["text", "the text that was on the clipboard"]


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_the_browsers_own_direction_keys_turn_the_body_and_keep_everything(tmp_path, key, exe):
    result = _outside(tmp_path / "result.json", key, exe, "keys", own=False)
    if not result["rtl_keyboard"]:
        pytest.skip("Windows has no right-to-left keyboard language here")
    assert result["done"] and result["before"] == "ltr" and result["direction"] == "rtl" and result["back"] == "ltr", result
    assert result["same_lines"] and result["links"] == 2 and result["bold"] == 1, result


# --------------------------------------------------------------------------- inside, out of sight


def visible_by_style() -> None:
    """On a window station nobody sees, Windows calls no window visible: go by each window's own style there."""
    from voxling.skills import browsers, webmail
    from voxling.win import uia

    u = webmail._user32()

    def shown(hwnd) -> bool:
        return bool(u.GetWindowLongW(hwnd, -16) & 0x10000000)  # GWL_STYLE, WS_VISIBLE

    uia._Win32.is_visible = lambda self, hwnd: shown(hwnd)
    uia._Win32.is_cloaked = lambda self, hwnd: False
    u.IsWindowVisible = shown

    def windows():
        out = []
        for hwnd in sorted(webmail._top_windows_windows()):
            title = ctypes.create_unicode_buffer(300)
            u.GetWindowTextW(hwnd, title, 300)
            if webmail._class(hwnd) == "Chrome_WidgetWin_1" and title.value:
                out.append(SimpleNamespace(hwnd=hwnd, title=title.value,
                                           app=webmail._program_of(hwnd).removesuffix(".exe")))
        return out

    browsers.WINDOWS = windows


class Page:
    """The browser with the page open; ``js`` asks the page itself."""

    def __init__(self, key: str, exe: str) -> None:
        from websockets.sync.client import connect

        from voxling.skills import webmail

        self.tmp = Path(tempfile.mkdtemp(prefix="voxling-layout-"))
        page = self.tmp / "compose.html"
        page.write_text(PAGE, encoding="utf-8")
        self.browser = subprocess.Popen([exe, f"--user-data-dir={self.tmp / 'profile'}", *FLAGS,
                                         *(["--inprivate"] if key == "msedge" else []), page.as_uri()])
        port = self.tmp / "profile" / "DevToolsActivePort"
        self.hwnd, self.socket, self.count = 0, None, 0
        for _ in range(100):
            if self.socket is None and port.is_file() and port.read_text().strip():
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port.read_text().split()[0]}/json"))
                url = next((t["webSocketDebuggerUrl"] for t in tabs if t["url"].startswith("file:")), "")
                self.socket = connect(url, max_size=None) if url else None
            if self.socket is not None:
                with webmail.MAIL_UI() as ui:
                    found = webmail._compose_window(ui, "gmail", "")
                if found:
                    self.hwnd = found[0]
                    return
            time.sleep(0.2)
        raise RuntimeError("compose page not found")

    def js(self, code: str):
        self.count += 1
        self.socket.send(json.dumps({"id": self.count, "method": "Runtime.evaluate",
                                     "params": {"expression": code, "returnByValue": True}}))
        while True:
            answer = json.loads(self.socket.recv())
            if answer.get("id") == self.count:
                return answer["result"]["result"].get("value")

    def set(self, html: str) -> None:
        self.js("document.getElementById('body').innerHTML=" + json.dumps(html))
        time.sleep(0.2)

    def html(self) -> str:
        return self.js("document.getElementById('body').innerHTML")

    def sides(self) -> dict[str, int]:
        return self.js("[...document.querySelectorAll('#body h1,#body h2,#body h3,#body ul,#body ol,#body li,#body div')]"
                       ".filter(e=>e.innerText.trim()&&!e.closest('.gmail_signature')&&!e.matches("
                       "'.gmail_signature_prefix')).map(e=>getComputedStyle(e).direction)"
                       ".reduce((a,x)=>(a[x]=(a[x]||0)+1,a),{})")

    def close(self) -> None:
        if self.socket is not None:
            self.socket.close()
        self.browser.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + self.tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


def _layout(page: Page) -> dict:
    from voxling.core import mail_html, mail_markup
    from voxling.skills import webmail
    from voxling.win import input as vin

    report: dict = {}
    vin.clipboard_put("the text that was on the clipboard")
    words = {**ARABIC, "Bring your passport": "أحضري جواز سفرك", "Day 1": "اليوم 1", "Museum": "المتحف"}
    webmail._translated = lambda sources, ctx, language: [words.get(s) for s in sources]

    def seen(name: str, outcome: dict, direction: tuple, body: str = "") -> None:
        html = page.html()
        head, tail = mail_html.split_tail(mail_html.read(html))
        lines = mail_html.blocks(head)
        report[name] = {
            "state": outcome["state"], "direction": direction[0], "sides": page.sides(), "links": html.count("<a "),
            "bold": html.count("<b>"), "signature": "Sam Lee" in tail.text() and 'href="https://example.com' in
            mail_html.write(tail), "page": mail_markup.compare(lines, mail_markup.parse(body)) if body else "",
            "lines": [[b.kind, b.text] for b in lines if b.text], "left": outcome.get("left"),
            "subject": page.js("document.querySelector('[aria-label=Subject]').value"),
            "centred": html.count("center"), "cells": html.count("<td"), "seconds": round(time.time() - started, 1)}

    with webmail.MAIL_UI() as ui:
        hwnd = page.hwnd
        for name, body in (("new_english", ENGLISH), ("new_arabic", SIX)):
            page.set(SIGNATURE)
            started = time.time()
            out = webmail.write_new_body(ui, hwnd, body, body is SIX)
            seen(name, out, webmail.set_direction(ui, hwnd, "gmail", pasted=True, keep=out["kept"])
                 if body is SIX else ("", ""), body)
        page.set(mail_markup.to_html(mail_markup.parse(ENGLISH), False) + SIGNATURE)
        started = time.time()
        out = webmail.replace_body(ui, hwnd, SIX, True)
        seen("replaced", out, webmail.set_direction(ui, hwnd, "gmail", pasted=True, keep=out["kept"]), SIX)
        out = webmail.replace_body(ui, hwnd, SIX, True)
        report["again"] = [out["state"], out["how"]]
        page.set(mail_markup.to_html(mail_markup.parse(SIX), False) + SIGNATURE)
        started = time.time()
        seen("turned", {"state": "ok"}, webmail.set_direction(ui, hwnd, "gmail"), SIX)
        page.set(TRIP + TABLE + SIGNATURE)
        page.js("document.querySelector('[aria-label=Subject]').value='Your trip'")
        started = time.time()
        out = webmail.translate_body(ui, hwnd, None, "Arabic")
        webmail._set_field(ui, hwnd, webmail.SUBJECT_NAMES, out.get("subject") or "", "subject")
        seen("translated", out, webmail.set_direction(ui, hwnd, "gmail", pasted=True, keep=out.get("kept") or ()))
    report["clipboard"] = list(vin._clipboard_get_text())
    return report


def _rtl_keyboard() -> bool:
    u = ctypes.WinDLL("user32")
    found = (ctypes.c_void_p * 32)()
    n = u.GetKeyboardLayoutList(32, found)
    return any((int(x or 0) & 0x3FF) in (0x01, 0x0D, 0x20, 0x29) for x in found[:n])  # Arabic, Hebrew, Urdu, Persian


def _keys(page: Page, times: int = 1) -> dict:
    """Only the keys: this desktop shares the user's clipboard, so nothing here may copy or paste."""
    from voxling.core import mail_html
    from voxling.skills import webmail

    webmail._Clip.put = lambda *a, **k: pytest.fail("the clipboard was used")
    report: dict = {"rtl_keyboard": _rtl_keyboard(), "held": 0, "of": times, "seconds": []}
    if not report["rtl_keyboard"]:
        return report
    with webmail.MAIL_UI() as ui:
        for _ in range(times):
            page.set(TRIP + SIGNATURE)
            before = webmail.shown(ui, page.hwnd)
            lines = [b for b in mail_html.blocks(mail_html.read(page.html())) if b.text]
            report["before"] = webmail.body_side(ui, page.hwnd)
            started = time.time()
            report["done"] = webmail._turn_with_keys(ui, page.hwnd, True, before)
            report["direction"] = webmail._wait(lambda: webmail.body_side(ui, page.hwnd) == "rtl", 3.0) and "rtl"
            report["seconds"].append(round(time.time() - started, 1))
            html = page.html()
            report["same_lines"] = [b for b in mail_html.blocks(mail_html.read(html)) if b.text] == lines
            report.update(links=html.count("<a "), bold=html.count("<b>"))
            report["held"] += report["direction"] == "rtl" and report["same_lines"]
        webmail._turn_with_keys(ui, page.hwnd, False, webmail.shown(ui, page.hwnd))
        report["back"] = webmail._wait(lambda: webmail.body_side(ui, page.hwnd) == "ltr", 3.0) and "ltr"
    return report


def _paste_often(page: Page, times: int) -> dict:
    """The six-part Arabic body pasted over an English one, and the open one turned by its HTML, ``times`` times."""
    from voxling.core import mail_markup
    from voxling.skills import webmail

    counts = {"pasted right to left": 0, "turned by its HTML": 0, "of": times, "seconds": []}
    arabic_ltr = mail_markup.to_html(mail_markup.parse(SIX), False) + SIGNATURE
    with webmail.MAIL_UI() as ui:
        for _ in range(times):
            page.set(TRIP + SIGNATURE)
            started = time.time()
            out = webmail.replace_body(ui, page.hwnd, SIX, True)
            good = out["state"] == "ok" and webmail.body_side(ui, page.hwnd, out["kept"]) == "rtl"
            counts["seconds"].append(round(time.time() - started, 1))
            counts["pasted right to left"] += good and set(page.sides()) == {"rtl"}
            page.set(arabic_ltr)
            done, keep = webmail._turn_with_html(ui, page.hwnd, True, webmail.shown(ui, page.hwnd))
            counts["turned by its HTML"] += (done and webmail.body_side(ui, page.hwnd, keep) == "rtl"
                                             and set(page.sides()) == {"rtl"})
    return counts


def _inside(out: Path, key: str, exe: str, mode: str) -> int:
    import logging
    import traceback

    logging.basicConfig(filename=str(out.with_suffix(".log")), level=logging.INFO)
    what, _, times = mode.partition(":")
    if what in ("layout", "paste"):
        visible_by_style()
    page = None
    try:
        page = Page(key, exe)
        report = (_layout(page) if what == "layout" else _keys(page, int(times or 1)) if what == "keys"
                  else _paste_often(page, int(times)))
    except BaseException:  # noqa: BLE001 - reported to the outer run
        report = {"error": traceback.format_exc()}
    finally:
        if page is not None:
            page.close()
    out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if sys.argv[1] == "inner":
        sys.exit(_inside(Path(sys.argv[2]), *sys.argv[3:6]))
    ENABLED = True
    _mode = {"measure": ("paste", "keys")}.get(sys.argv[1], (sys.argv[1],))
    _only = sys.argv[3] if len(sys.argv) > 3 else ""
    for _key, _exe in _browsers():
        if _only and _key != _only:
            continue
        for _what in _mode:
            _dir = Path(tempfile.mkdtemp(prefix="voxling-layout-out-"))
            _m = f"{_what}:{sys.argv[2]}" if len(sys.argv) > 2 else _what
            print(_key, _what, json.dumps(_outside(_dir / "result.json", _key, _exe, _m, own=_what != "keys"),
                                          ensure_ascii=False), flush=True)
