"""The email fixes of 24 Dec 2026 in real browsers, out of sight (``tests/test_mail_real_like.py`` has them on fakes).

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. A local compose page in each installed Chromium
browser, on a hidden desktop; the ``held`` and ``nocopy`` runs have a window station, and so a clipboard, of their own.
Two such runs must not go at once: stations without a name share one clipboard.

* ``held``: another program opens the clipboard whenever it changes and keeps it for 120 ms, as a clipboard manager
  does. Before the fix a Ctrl+C posted right after Voxling's own change of the clipboard put nothing on it (the page
  did get its copy event): "the open body could not be copied", five times of five.
* ``nocopy``: a page whose copy gives nothing. The email is made again from what the page shows.
* ``files``: an attach button that opens the file window for a click at its place only (a file input lies over it),
  not for a UI Automation press: "invoke ... nothing opened" twice, then "post_click ... opened it", as in the log.
  Six files go in through one file window, and the next time the posted click comes first.

    python tests/test_webmail_clipboard_real.py held|nocopy|files [browser]    prints the timings"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import threading
import time
from ctypes import wintypes as W
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_webmail_layout_real as real  # noqa: E402

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Compose Mail - Gmail</title>
<style>#body{font-family:Arial,Helvetica,sans-serif;font-size:small;width:700px;min-height:300px;max-height:420px;
overflow-y:auto}</style></head><body><div role="dialog" aria-label="New Message" style="width:760px">
<input aria-label="To recipients" role="combobox" type="text"><input aria-label="Subject" type="text">
<div role="textbox" aria-label="Message Body" aria-multiline="true" contenteditable="true" id="body" tabindex="1"></div>
<div id="chips"></div>
<div role="button" tabindex="0" aria-label="Attach files" id="attach"
 style="display:inline-block;position:relative;overflow:hidden;width:20px;height:20px;background:#888">
<input type="file" id="file" multiple tabindex="-1" aria-hidden="true"
 style="position:absolute;opacity:0;left:0;top:0;width:100%;height:100%"></div>
</div><script>
window.pressed = 0; window.windows = 0; window.copies = 0;
document.getElementById('attach').addEventListener('click', ()=>{ window.pressed++; });
document.getElementById('file').addEventListener('click', ()=>{ window.windows++; });
document.getElementById('file').addEventListener('change', ev=>{ for (const f of ev.target.files) {
  const d=document.createElement('div'); d.setAttribute('role','link'); d.tabIndex=0;
  d.setAttribute('aria-label','Attachment: '+f.name+'. Press enter to view the attachment'); d.textContent=f.name;
  document.getElementById('chips').appendChild(d); } ev.target.value=''; });
document.addEventListener('copy', ()=>{ window.copies++; });
</script></body></html>"""
BODY = "Hello **Dana**, see [the plan](https://example.com/plan).\n\n" + "\n\n".join(
    f"## Report {n}: harbour works\n\n" + "\n".join(
        f"- Point {k} of report {n}: the pier opens on 18 May and costs 7.{k} million, 3% under plan."
        for k in range(1, 6)) for n in range(1, 7))
SHAPE = "h6 p1 li30 blank0"


def _outside(out: Path, key: str, exe: str, mode: str) -> dict:
    from voxling.bench.desktop import HiddenDesktop

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "VOXLING_HOME": str(out.parent / "home"), "PYTHONUTF8": "1"}
    with HiddenDesktop(f"VoxlingClip{os.getpid()}{key}{mode}", own_clipboard=mode != "files") as desk:
        code = desk.run([sys.executable, __file__, "inner", str(out), key, exe, mode], env=env, timeout_s=240)
    result = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {"error": "no report"}
    assert code == 0 and "error" not in result, result
    return result


skip = pytest.mark.skipif(not real.ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
each = pytest.mark.parametrize("key, exe", real._browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])


@skip
@each
def test_an_email_is_changed_while_another_program_holds_the_clipboard(tmp_path, key, exe):
    result = _outside(tmp_path / "result.json", key, exe, "held")
    assert result["held"] > 0, "the other program did see the clipboard change"
    for run in result["runs"]:
        assert run["new"] == "ok" and run["pastes"] == 1, run
        assert run["translate"] == "ok" and not run["made_again"] and run["shape"] == SHAPE, run
        assert run["restore"] == "ok" and run["restored"] == SHAPE and run["english"], run
        assert run["restore_s"] <= 5.0, run
    assert result["clipboard"] == ["text", "the text that was on the clipboard"]


@skip
@each
def test_an_email_that_cannot_be_copied_is_made_again_from_the_page(tmp_path, key, exe):
    result = _outside(tmp_path / "result.json", key, exe, "nocopy")
    for run in result["runs"]:
        assert run["translate"] == "ok" and run["made_again"] and run["shape"] == SHAPE, run
        assert run["links"] == 1 and run["bold"] == 1, run
    assert result["clipboard"] == ["text", "the text that was on the clipboard"]


@skip
@each
def test_six_files_go_in_through_one_file_window_in_a_real_browser(tmp_path, key, exe):
    result = _outside(tmp_path / "result.json", key, exe, "files")
    first, one, again, alike = result["six"], result["one"], result["six_again"], result["alike"]
    assert first["ok"] and first["chips"] == 6 and first["windows"] == 1 and first["pressed"] == 3, first
    assert one["ok"] and one["chips"] == 1 and one["windows"] == 1 and one["pressed"] == 1, one
    assert again["ok"] and again["chips"] == 6 and again["windows"] == 1 and again["pressed"] == 1, again
    assert again["s"] <= 12.0 and one["s"] <= 8.0, (again, one)
    # Six names alike in their first 24 characters: the first by itself, then the other five through one file window,
    # each told by a chip with its whole name. (One at a time they took 25.7 s here on 24 Dec 2026.)
    assert alike["ok"] and alike["chips"] == 6 and alike["windows"] == 2 and alike["pressed"] == 2, alike
    assert alike["s"] <= 16.0, alike
    assert result["kept"] == {f"{key}|gmail|attach button": "post_click"}


# --------------------------------------------------------------------------- inside, out of sight


class Holder(threading.Thread):
    """A program that looks at the clipboard whenever it changes and keeps it open for ``hold_ms``."""

    def __init__(self, hold_ms: int) -> None:
        super().__init__(daemon=True)
        self.hold_ms, self.seen, self.ready = hold_ms, 0, threading.Event()

    def run(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        proc_t = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.CreateWindowExW.restype = W.HWND
        u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        u.OpenClipboard.argtypes = [W.HWND]

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", W.UINT), ("lpfnWndProc", proc_t), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                        ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH), ("lpszMenuName", W.LPCWSTR),
                        ("lpszClassName", W.LPCWSTR)]

        def proc(hwnd, msg, wparam, lparam):
            if msg == 0x031D:  # WM_CLIPBOARDUPDATE
                self.seen += 1
                if u.OpenClipboard(hwnd):
                    time.sleep(self.hold_ms / 1000)
                    u.CloseClipboard()
                return 0
            return u.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = proc_t(proc)
        cls = WNDCLASS()
        cls.lpfnWndProc = self._proc
        cls.lpszClassName = "VoxlingClipboardHolder"
        k.GetModuleHandleW.restype = W.HINSTANCE
        cls.hInstance = k.GetModuleHandleW(None)
        u.RegisterClassW(ctypes.byref(cls))
        hwnd = u.CreateWindowExW(0, cls.lpszClassName, "holder", 0, 0, 0, 0, 0, W.HWND(-3), None, cls.hInstance, None)
        u.AddClipboardFormatListener(hwnd)
        self.ready.set()
        msg = W.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))


def _bodies(page, held: int, runs: int = 2) -> dict:
    from voxling.skills import webmail
    from voxling.win import input as win_input

    holder = Holder(held)
    if held:
        holder.start()
        holder.ready.wait(5)
    win_input.clipboard_put("the text that was on the clipboard")
    time.sleep(0.5)
    webmail._translated = lambda sources, ctx, language: ["T " + s for s in sources]
    out = []
    with webmail.MAIL_UI() as ui:
        for _ in range(runs):
            page.set("<div><br></div>")
            webmail.forget_drafts()
            page.js("window.pastes=0;window.copies=0;window.counted||document.getElementById('body').addEventListener("
                    "'paste',()=>{window.pastes++});window.counted=1")
            if not held:
                page.js("window.nocopy||document.addEventListener('copy',e=>{e.preventDefault();"
                        "e.stopImmediatePropagation()},true);window.nocopy=1")
            run: dict = {}
            at = time.time()
            run["new"] = webmail.write_new_body(ui, page.hwnd, BODY, False, "gmail")["state"]
            run["new_s"], run["pastes"] = round(time.time() - at, 1), page.js("window.pastes")
            at = time.time()
            got = webmail.translate_body(ui, page.hwnd, None, "Testish", "gmail")
            run["translate"], run["translate_s"], run["made_again"] = got["state"], round(time.time() - at, 1), bool(got.get("made_again"))
            run["shape"] = webmail._counts(webmail.shown(ui, page.hwnd).lines)
            html = page.html()
            run["links"], run["bold"] = html.count("<a "), html.count("<b>") + html.count("<strong>")
            at = time.time()
            run["restore"] = webmail.restore_body(ui, page.hwnd, "gmail", "previous")["state"]
            run["restore_s"] = round(time.time() - at, 1)
            now = webmail.shown(ui, page.hwnd)
            run["restored"], run["english"] = webmail._counts(now.lines), now.lines[0].text.startswith("Hello Dana")
            out.append(run)
    return {"runs": out, "held": holder.seen, "clipboard": list(win_input._clipboard_get_text() or ())}


def _files(page, key: str) -> dict:
    from voxling.skills import office, webmail

    office.ATTACH_COM = lambda: None  # never ask the Office programs running on this PC about the files
    folder = Path(tempfile.mkdtemp(prefix="voxling-clip-files-"))
    report: dict = {}
    with webmail.MAIL_UI() as ui:
        for label, count in (("six", 6), ("one", 1), ("six_again", 6), ("alike", 6)):
            files = []
            for n in range(count):
                # The number comes early, so each name is its own within its first 24 characters; not in "alike".
                files.append(folder / (f"quarterly sales report 2026 part {n}.docx" if label == "alike" else
                                       f"{label} {n} report with a long name.docx"))
                files[-1].write_bytes(b"PK\x03\x04" + b"x" * 2000)
            if label != "alike":
                assert webmail.told_apart(files)[1] == [], label
            page.js("window.pressed=0;window.windows=0;document.getElementById('chips').innerHTML=''")
            time.sleep(0.5)
            at = time.time()
            result = webmail._attach_all(ui, page.hwnd, "gmail", files, app=key, loaded=True)
            report[label] = {"ok": result.ok, "s": round(time.time() - at, 1), "windows": page.js("window.windows"),
                             "chips": page.js("document.getElementById('chips').children.length"),
                             "pressed": page.js("window.pressed")}
    report["kept"] = json.loads(webmail._presses_path().read_text(encoding="utf-8"))
    return report


def _inside(out: Path, key: str, exe: str, mode: str) -> int:
    import logging
    import traceback

    logging.basicConfig(filename=str(out.with_suffix(".log")), level=logging.INFO, encoding="utf-8")
    real.PAGE = PAGE
    if mode != "files":
        real.visible_by_style()
    page = None
    try:
        page = real.Page(key, exe)
        report = _files(page, key) if mode == "files" else _bodies(page, 120 if mode == "held" else 0)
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
    real.ENABLED = True
    for _key, _exe in real._browsers():
        if len(sys.argv) > 2 and _key != sys.argv[2]:
            continue
        _dir = Path(tempfile.mkdtemp(prefix="voxling-clip-out-"))
        print(_key, sys.argv[1], json.dumps(_outside(_dir / "result.json", _key, _exe, sys.argv[1]), ensure_ascii=False),
              flush=True)
