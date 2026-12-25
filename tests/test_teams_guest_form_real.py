"""The attendees box of the new Teams' event form in a real browser's accessibility tree, out of sight.

The real page (25 Dec 2026) lists no attendees field: a group called "Invite required attendees", its day and times on one
button, and no Send before a change. ``fixtures/teams_event_form.html`` is made like that. The skill's own steps run on it
with the real hands: type an address, make it a guest, find Send (never pressed), take the guest out, shut the form. Opt-in like
every test that starts a real browser (``VOXLING_REAL_BROWSER_TESTS=1``): a throwaway profile on a hidden desktop. The user's
Teams and browser are not touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "teams_event_form.html"
SAM, OLD = "sam@example.com", "old@example.com"
CASES = {"self": "box=self", "inner": "box=inner", "enter": "box=self&lists=0", "with a guest": f"box=self&guest={OLD}"}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_a_guest_goes_in_and_out_of_a_box_the_page_made_itself(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingGuestForm{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), exe], env=env, timeout_s=100)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] {json.dumps(result, indent=1)}")
    assert code == 0, result
    for name in CASES:
        got, others = result[name], [OLD] if name == "with a guest" else []
        assert got["form"] == ["right", "2027-01-08", "19:00"], (name, got)
        assert got["added"] is True and got["people"] == sorted([*others, SAM]) and got["left in the box"] == "", (name, got)
        assert got["sends"] == 2 and "Invoke" in got["its actions"] and "ExpandCollapse" not in got["its actions"], (name, got)
        assert got["button"] == "Send" and got["before"] == others and "SENT" not in got["title"], (name, got)
        # With somebody else in the box and no Remove it is never emptied: the form is left without saving instead.
        assert got["taken out"] is (not others) and got["people after"] == ([OLD, SAM] if others else []), (name, got)


def _inner(out: Path, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers, event_form
    from voxling.skills import teams_guests as tg

    report: dict = {}
    tmp = Path(tempfile.mkdtemp(prefix="voxling-guestform-"))
    started: list[subprocess.Popen] = []
    code = 2
    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        hands, start = tg.Hands(), datetime(2027, 1, 8, 19, 0)
        for name, query in CASES.items():
            known = {w.hwnd for w in browsers.WINDOWS()}
            started.append(subprocess.Popen([exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
                                             "--disable-sync", "--window-size=1000,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS,
                                             "--incognito", f"--app={PAGE.as_uri()}?{query}"]))
            window, end = None, time.monotonic() + 20
            while time.monotonic() < end:
                window = next((w for w in browsers.WINDOWS() if w.hwnd not in known and "Teams" in w.title), None)
                if window is not None and any(i.name == "Add title" for i in hands.page(window.hwnd).items):
                    break
                time.sleep(0.2)
            event = tg.Event(hands, window.hwnd, {"title": "dummy event", "day": "2027-01-08", "at": "19:00"}, False, None, seconds=25.0)
            got = report[name] = {}
            read = event_form.read(event.hands.fields(window.hwnd), start.date())
            got["form"] = ["right" if read.title_right("dummy event") else "", str(read.day), read.start]
            event.form_before = set()
            event.wake()
            got["before"] = list(event.pills)
            t = time.monotonic()
            try:
                got["added"] = event.add_guest(SAM)
                event.form.added = [SAM]
                send = event.until(event.button, tg.GUEST_S)
                got["button"], got["its actions"] = getattr(send, "name", ""), hands.patterns(send) if send is not None else []
                got["sends"] = sum(1 for i in event.read() if i.name == "Send")
                got["left in the box"], got["people"] = event.holds(event.box()), sorted(event.pills)
                got["taken out"] = event.take_out(SAM)
                event.box()
                got["people after"] = sorted(event.pills)
            except tg.ch.Stuck as exc:
                got["stuck"] = str(exc)
            got["seconds"] = round(time.monotonic() - t, 2)
            got["title"] = next((w.title for w in browsers.WINDOWS() if w.hwnd == window.hwnd), "")
        hands.close()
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
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2]))
