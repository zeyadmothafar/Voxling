"""Deleting, moving and renaming an event in a real browser's accessibility tree, out of sight.

Opt-in like ``test_calendar_check_real.py`` (``VOXLING_REAL_BROWSER_TESTS=1``), with the same throwaway profile on a
hidden desktop and the same stand-in page, here with ``act=1``: an event's card, menu, page, dialog, and a name that opens
for editing on a second click. The whole skill runs as in the app, question and check included. Teams' window is the same
engine; the user's Teams, Outlook and browser are not touched. The inner run is this file run as a script.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "teams_calendar.html"
LATE, NEXT, OTHER = "dummy event|2026-12-22|22:00|22:30", "dummy event|2026-12-23|22:00|22:30", "Budget|2026-12-22|09:00|10:00"
LEFT = "left Budget 2026-12-22 9:00 AM-10:00 AM | told 0"
DELETE = {"action": "delete", "when": "today at 10 pm"}
CASES = {  # query, events, [(what the user says, the call)], questions asked, what is left on the page
    "card": ("", [OTHER, LATE], [("Delete the dummy event today at 10 pm", DELETE)], 1, LEFT),
    "menu": ("&delete=menu", [OTHER, LATE], [("Delete the dummy event today at 10 pm", DELETE)], 1, LEFT),
    "page": ("&delete=page", [OTHER, LATE], [("Delete the dummy event today at 10 pm", DELETE)], 1, LEFT),
    "series": ("&series=1", [OTHER, LATE, NEXT], [("Delete the dummy event today at 10 pm", DELETE),
                                                  ("all of them", DELETE)], 0, LEFT),
    "late_guests": ("&guests=late", [OTHER, LATE], [("Delete the dummy event today at 10 pm", DELETE)], 1,
                    "left Budget 2026-12-22 9:00 AM-10:00 AM; dummy event 2026-12-22 10:00 PM-10:30 PM | told 0"),
    "guests": ("&guests=mine", [OTHER, LATE], [("Delete the dummy event today at 10 pm", DELETE)], 1,
               LEFT.replace("told 0", "told 1")),
    "move": ("", [OTHER, LATE], [("Move the dummy event to tomorrow at 9 am", {
        "action": "change", "when": "today at 10 pm", "new_when": "tomorrow at 9 am", "new_title": "lunch"})], 0,
        "left Budget 2026-12-22 9:00 AM-10:00 AM; lunch 2026-12-23 9:00 AM-9:30 AM | told 0"),
}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_an_event_is_deleted_or_moved_in_a_real_page(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
           "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingCalChange{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=170)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps(result, indent=1))
    assert code == 0, result
    for name, case in CASES.items():
        got = result[name]
        assert got["left"] == case[4] and got["asked"] == case[3], (name, got)
        assert got["status"] == ("asking" if name == "late_guests" else "done"), (name, got)
        assert name == "late_guests" or got["verified"] is True, (name, got)


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.core.config import Settings
    from voxling.skills import browsers, events, office
    from voxling.skills import calendar_check as cc
    from voxling.skills.base import load_all
    from voxling.skills.runner import DraftTracker, SkillRunner

    report: dict = {}
    code = 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-calchange-"))
    private = "--inprivate" if key == "msedge" else "--incognito"
    base = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS, private]
    started: list[subprocess.Popen] = []
    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        load_all()
        events.NOW = lambda: datetime(2026, 12, 22, 8, 27)
        office.OUTLOOK_DESKTOP = lambda: False
        listed, reader = browsers.WINDOWS, cc.READER()
        for name, (query, made, says, _asked, _left) in CASES.items():
            known = {w.hwnd for w in listed()}
            url = PAGE.as_uri() + "?act=1&today=2026-12-22" + query + "".join("&event=" + quote(e) for e in made)
            started.append(subprocess.Popen([*base, "--app=" + url]))
            window, end = None, time.monotonic() + 20
            while window is None and time.monotonic() < end:
                time.sleep(0.2)
                window = next((w for w in listed() if w.hwnd not in known and "Teams" in w.title), None)
            browsers.WINDOWS = lambda w=window: [w]
            events.FRONT = lambda w=window: w
            while time.monotonic() < end and not any(i.name == "Calendar" for i in reader.page(window.hwnd).items):
                time.sleep(0.2)
            asked: list[str] = []

            async def confirm(request, asked=asked):
                asked.append(str(request["title"]))
                return True

            runner = SkillRunner(Settings())
            t = time.perf_counter()
            for words, call in says:
                runner.drafts = DraftTracker(words)
                got = asyncio.run(runner.call(events.NAME, {"title": "dummy event", **call}, mode="background",
                                              confirm=confirm))
            took, left = round(time.perf_counter() - t, 2), ""
            for _ in range(15):
                left = next((i.name for i in reader.page(window.hwnd).items if i.name.startswith("left ")), "")
                if left:
                    break
                time.sleep(0.2)
            report[name] = {"status": got["status"], "verified": got.get("verified"), "s": took, "asked": len(asked),
                            "left": left, "summary": got["summary"][:300]}
        reader.close()
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        import traceback

        report["error"] = traceback.format_exc()[-1500:] or repr(exc)
    finally:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        for p in started:
            p.kill()
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)
    return code


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
