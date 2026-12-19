"""web.mail_attach against a real browser and the real Windows Open dialog, out of sight.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser (Chrome,
Edge, Brave) opens a local mock of Gmail's compose window (also one whose scripts are late, as Gmail's are) with a throwaway profile (Edge in InPrivate, so it
never signs in), on a hidden desktop (``voxling.bench.desktop``): nothing shows on the screen and the real mouse
and keyboard are never used. No Gmail account, nothing is sent, and only the processes the test started are
stopped. The inner run is this file run as a script on that desktop."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

MOCK = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Compose Mail - Gmail</title></head><body>
<div role="dialog" aria-label="New Message">
  <input aria-label="To recipients" role="combobox" type="text">
  <input aria-label="Subject" type="text">
  <div role="textbox" aria-label="Message Body" contenteditable="true">Here is the deck.</div>
  <div id="chips"></div>
  <div role="button" tabindex="0" aria-label="Send (Ctrl-Enter)">Send</div>
  <div role="button" tabindex="0" aria-label="Attach files" id="attach"
       style="display:inline-block;width:20px;height:20px;background:#888"></div>
  <input type="file" id="file" multiple style="display:none">
</div>
<script>
// MODE "plain": the paperclip works at once. MODE "late": like Gmail, the paperclip shows before the page's
// scripts are ready (READY_MS); a press before then is kept and replayed once they are (as Gmail's event
// replay does), but by then the press's user activation (about 5 s) is over: the browser opens no file window.
const MODE = '__MODE__', READY_MS = 9000, loaded = performance.now();
let queued = false;
function choose() { document.getElementById('file').click(); }
document.getElementById('attach').addEventListener('click', () => {
  if (MODE !== 'late' || performance.now() - loaded >= READY_MS) { choose(); return; }
  if (!queued) { queued = true; setTimeout(choose, READY_MS - (performance.now() - loaded)); }
});
document.getElementById('file').addEventListener('change', (ev) => {
  for (const f of ev.target.files) setTimeout(() => {
    const d = document.createElement('div');
    d.setAttribute('role', 'link'); d.tabIndex = 0;
    d.setAttribute('aria-label', 'Attachment: ' + f.name + '. Press enter to view the attachment');
    d.textContent = f.name;
    document.getElementById('chips').appendChild(d);
  }, 500);
});
</script></body></html>"""

ENABLED = sys.platform == "win32" and os.environ.get("VOXLING_REAL_BROWSER_TESTS") == "1"


def _browsers() -> list[tuple[str, str]]:
    if not ENABLED:
        return []
    from voxling.skills import browsers

    return [(b.key, b.exe) for b in browsers.installed() if b.key in ("chrome", "msedge", "brave") and b.exe
            and Path(b.exe).is_file()]


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("mode", ["plain", "late", "posted", "locked", "locked_read"])
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_attach_through_the_real_open_dialog(tmp_path, key, exe, mode):
    """plain: the paperclip works at once. late: a press before the page's scripts are ready opens nothing
    (the user's 14:05 Gmail failure: one press, then no_dialog); the second press opens the file window.
    posted: the click posted as window messages (no real input) opens the file window by itself.
    locked: another program holds the file with no sharing at all: the file window says it is in use; Voxling closes
    that message and the window and, as no copy can be read either, says so (file_in_use), leaving nothing open.
    locked_read: the file is held the way an open Office document is (others may read it): it is attached, as
    the file itself or as a copy."""
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["VOXLING_HOME"] = str(tmp_path / "home")
    with HiddenDesktop(f"VoxlingMailTest{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe, mode], env=env, timeout_s=150)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0, result
    if mode == "posted":
        assert result["posted_opened"] and not result["dialogs_left"], result
        return
    if mode == "locked":
        assert not result["ok"] and result["reason"] == "file_in_use", result
        assert result["chips"] == 0 and not result["dialogs_left"] and not result["popups_left"], result
        return
    assert result["ok"] and result["verified"] is True, result
    assert result["chips"] == 1 and not result["dialogs_left"], result


# --------------------------------------------------------------------------- the inner run (hidden desktop)


def _inner(out: Path, key: str, exe: str, mode: str = "plain") -> int:
    from voxling.bench.desktop import on_hidden_desktop

    report: dict = {}

    def save() -> None:
        out.write_text(json.dumps(report), encoding="utf-8")

    if not on_hidden_desktop():
        report["error"] = "not on the hidden desktop"
        save()
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-mailtest-"))
    page = tmp / "compose.html"
    page.write_text(MOCK.replace("__MODE__", "late" if mode == "late" else "plain"), encoding="utf-8")
    deck = tmp / "Deck One.pptx"
    deck.write_bytes(b"PK\x03\x04" + b"x" * 2000)
    args = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--new-window"] + (["--inprivate"] if key == "msedge" else []) + [page.as_uri()]
    browser = subprocess.Popen(args)
    try:
        from voxling.skills import webmail
        from voxling.skills.base import SkillContext

        found = None
        for _ in range(80):  # the page loading
            with webmail.MAIL_UI() as ui:
                found = webmail._compose_window(ui, "gmail", key)
            if found:
                break
            time.sleep(0.5)
        report["compose_found"] = bool(found)
        if mode == "posted":
            hwnd = found[0]
            with webmail.MAIL_UI() as ui:
                control, = webmail.attach_controls(ui.elements(hwnd), "gmail")
                report["posted"] = ui.post_click(hwnd, control)
                dialogs = webmail._wait(lambda: ui.file_dialogs(hwnd), 10.0)
                report["posted_opened"] = bool(dialogs)
                for d in dialogs or []:
                    ui.cancel_dialog(d)
                webmail._wait(lambda: not ui.file_dialogs(hwnd), 8.0)
                report["dialogs_left"] = len(ui.file_dialogs(hwnd))
            save()
            return 0
        ctx = SkillContext(settings=None, home=tmp)
        lock = _lock(deck, share_read=mode == "locked_read") if mode.startswith("locked") else None
        try:
            result = webmail._mail_attach({"attachments": [str(deck)], "service": "gmail"}, ctx)
        finally:
            if lock is not None:
                lock()
        report.update(ok=result.ok, verified=result.verified, reason=result.data.get("reason", ""),
                      copy="attached a copy" in result.summary, summary=result.summary[:400])
        report["popups_left"] = sum(len(webmail._popups_windows(d)) for d in webmail._top_windows_windows())
        with webmail.MAIL_UI() as ui:
            hwnd = found[0] if found else 0
            report["chips"] = webmail.chip_count(ui.elements(hwnd), deck.name) if hwnd else -1
            report["dialogs_left"] = len(ui.file_dialogs(hwnd)) if hwnd else 0
        save()
        return 0
    except Exception as exc:  # noqa: BLE001 - reported to the outer test
        report["error"] = f"{type(exc).__name__}: {exc}"
        save()
        return 1
    finally:
        browser.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True)


def _lock(path: Path, share_read: bool):
    """Hold ``path`` open as another program would: no sharing at all, or (``share_read``) letting others read
    it, as Office does with an open document. Returns the function that lets it go."""
    import ctypes
    from ctypes import wintypes as W

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = W.HANDLE
    k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k.CloseHandle.argtypes = [W.HANDLE]
    # GENERIC_READ | GENERIC_WRITE; FILE_SHARE_READ or nothing; OPEN_EXISTING
    handle = k.CreateFileW(str(path), 0xC0000000, 1 if share_read else 0, None, 3, 0x80, None)
    return lambda: k.CloseHandle(handle)


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "plain"))
