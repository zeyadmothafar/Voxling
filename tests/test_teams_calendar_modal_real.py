"""What holds a look in a real browser: the boxes a page draws over itself (the third review, 25 Dec 2026).

The review opened sixteen kinds of box over a page in Chrome and asked the look whether anything was open: for a plain
box with only OK, one that says ``aria-modal`` and has no role, a group and a form with Cancel and Reschedule or Apply,
a box with "Rester / Quitter", a popover, a list box, a status and an alert, it said no, and the Calendar button behind
them was pressed. Here each of them is opened in the installed Chromium browsers, on a hidden desktop: the look must
say that something is open, and a press of the Calendar button behind it must be held (the page says whether its
button was pressed). And nothing may be said to be open over the page as it is.

Opt-in, as every test that starts a real browser: ``VOXLING_REAL_BROWSER_TESTS=1``. A page of its own, a throwaway
profile, nothing of the user's.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

FIXTURE = Path(__file__).parent / "fixtures" / "calendar_boxes.html"
# Nothing is open in the first three: the page as it is, the same message in a free corner (over nothing), and a menu
# bar of one item, which the page lists last (as the real Teams' Calendar view may: 25 Dec 2026, held with nothing open).
FREE = ("none", "beside", "menubar")
KINDS = (*FREE, "plainok", "ariamodal", "group", "form", "french", "popover", "listbox", "status", "alert", "dialog", "modal")
TODAY = date(2026, 12, 24)


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_a_box_over_the_page_holds_the_look_and_the_page_as_it_is_does_not(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingBoxes{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=240)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps({k: (v if not isinstance(v, dict) else {a: b for a, b in v.items() if a not in ('tail', 'box')})
                                      for k, v in result.items()}))
    print(f"[{key}] boxes " + json.dumps({k: v.get("box") for k, v in result.items() if isinstance(v, dict) and v.get("box")}))
    assert code == 0 and "error" not in result, result
    assert result["posted"] == {}, result["posted"]  # no mouse message, in any of it
    for kind in FREE:
        free = result[kind]
        assert free["modal"] == "" and free["pressed"] is True and free["hit"] is not False, (kind, free)  # it is pressed
    assert result["beside"]["box"]["shape"] == "answers" and result["menubar"]["box"].get("why_not", "one item") == "one item", result
    for kind in KINDS[len(FREE):]:
        got = result[kind]
        assert got["modal"] in ("dialog", "question", "box"), (kind, got)
        # ... and nothing behind it was pressed (a true modal dialog takes the page behind it out of the tree: no button)
        assert got["pressed"] is False and (got.get("held") == got["modal"] if got["button"] else "hit" not in got), (kind, got)


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers
    from voxling.skills import calendar_check as cc

    report: dict = {}
    if not on_hidden_desktop():
        out.write_text(json.dumps({"error": "not on the hidden desktop"}), encoding="utf-8")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-boxes-"))
    page = tmp / "boxes.html"
    shutil.copyfile(FIXTURE, page)
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
               "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS] + (["--inprivate"] if key == "msedge" else [])
    started: list = []
    reader = cc.READER()
    code = 0

    def window(title: str, seconds: float = 30.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for w in browsers.WINDOWS():
                if (getattr(w, "title", "") or "").startswith(title):
                    return w
            time.sleep(0.2)
        return None

    try:
        for kind in KINDS:
            started.append(subprocess.Popen([exe, *profile, f"--app={page.as_uri()}?k={kind}"]))
            win = window(f"Voxling Boxes {kind}")
            if win is None:
                report[kind] = {"error": "no window"}
                code = 1
                continue
            time.sleep(1.2)  # the page draws its box a moment after its title
            looker = cc._Looker(reader, win.hwnd, "x", TODAY, "", page_only=False, seconds=8.0, fresh=False, today=TODAY, stop=None)
            looker.read()
            one: dict = {"modal": looker.modal(), "items": len(looker.page.items), "box": cc.box_found(looker.page, TODAY),
                         "tail": [(i.role, len(i.name.split())) for i in looker.page.items[-6:]]}
            button = next((i for i in looker.page.items if i.role == "button" and i.name == "Calendar"), None)
            one["button"] = button is not None
            if button is not None:
                try:
                    one["hit"] = looker.hit(button, "press")
                except cc._Held as held:
                    one["held"] = held.kind
            time.sleep(0.6)
            one["pressed"] = window(f"Voxling Boxes {kind} PRESSED", 0.5) is not None
            report[kind] = one
        report["posted"] = dict(cc.POSTED)
    except Exception as exc:  # noqa: BLE001 - the report says what it was
        report["error"], code = f"{type(exc).__name__}: {exc}"[:300], 1
    finally:
        out.write_text(json.dumps(report), encoding="utf-8")
        for proc in started:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=20)
            except Exception:  # noqa: BLE001
                pass
        try:
            reader.close()
        except Exception:  # noqa: BLE001
            pass
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)
        time.sleep(1.0)
        shutil.rmtree(tmp, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
