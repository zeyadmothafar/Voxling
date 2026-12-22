"""office.calendar_check against a real browser's accessibility tree, out of sight.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser starts with a
throwaway profile on a hidden desktop (``voxling.bench.desktop``), showing ``tests/fixtures/teams_calendar.html``: a
stand-in for Teams' calendar that opens at 08:00 and counts every click on an event. Teams is the same engine in a
window (WebView2). Nothing of the user's is touched and only the processes the test started are stopped. The inner run
is this file run as a script on that desktop.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = Path(__file__).parent / "fixtures" / "teams_calendar.html"
MORNING, LATE = "Budget|2026-12-22|09:00|10:00", "dummy event|2026-12-22|22:00|22:30"
FAR = "dummy event|2027-01-04|22:00|22:30"
CASES = {  # query, events, the day looked for, its time, the answer, saved a moment ago
    "in_view": ("", ["dummy event|2026-12-22|09:00|10:00"], "2026-12-22", "09:00", "found", False),
    "below": ("", [MORNING, LATE], "2026-12-22", "22:00", "found", True),
    "from_chat": ("&open=chat", [MORNING, LATE], "2026-12-22", "22:00", "found", False),
    "far_day": ("&open=chat", [FAR], "2027-01-04", "22:00", "found", False),
    "week": ("&view=week", [MORNING, FAR], "2027-01-04", "22:00", "found", False),
    "virtual": ("&virtual=1", [MORNING, LATE], "2026-12-22", "22:00", "found", False),
    "slow": ("&open=chat&delay=900", [MORNING, LATE], "2026-12-22", "22:00", "found", True),
    "absent": ("", [MORNING], "2026-12-22", "22:00", "absent", False),
    "other_time": ("", ["dummy event|2026-12-22|21:00|21:30"], "2026-12-22", "22:00", "other_time", False),
}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_the_event_is_found_wherever_the_calendar_is(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
           "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingCalTest{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=170)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps({k: (v.get("state"), v.get("s"), v.get("facts")) for k, v in result.items()
                                      if isinstance(v, dict)}))
    assert code == 0, result
    for name, case in CASES.items():
        got = result[name]
        assert got["state"] == case[4], (name, got)
        assert got["touched"] == "touched 0", (name, got)  # no event and no "new event" button was clicked
        if case[4] == "found":
            assert got["in_view"] and got["visible"], (name, got)


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers
    from voxling.skills import calendar_check as cc

    report: dict = {}
    code = 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-caltest-"))
    private = "--inprivate" if key == "msedge" else "--incognito"
    base = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1200,800", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS, private]
    started: list[subprocess.Popen] = []
    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        reader = cc.READER()
        for name, (query, events, day, at, _want, fresh) in CASES.items():
            known = {w.hwnd for w in browsers.WINDOWS()}
            url = PAGE.as_uri() + "?today=2026-12-22" + query + "".join("&event=" + quote(e) for e in events)
            started.append(subprocess.Popen([*base, "--app=" + url]))
            hwnd, end = 0, time.monotonic() + 20
            while not hwnd and time.monotonic() < end:
                time.sleep(0.2)
                hwnd = next((w.hwnd for w in browsers.WINDOWS() if w.hwnd not in known and "Teams" in w.title), 0)
            while time.monotonic() < end and not any(i.name == "Calendar" for i in reader.page(hwnd).items):
                time.sleep(0.2)  # the page's tree is made when it is first asked for
            t = time.perf_counter()
            got = cc.look(reader, hwnd, "dummy event", date.fromisoformat(day), at, fresh=fresh, today=date(2026, 12, 22))
            took = round(time.perf_counter() - t, 2)
            for _ in range(10):
                page = reader.page(hwnd)
                if page.items:
                    break
                time.sleep(0.2)
            seen = [i for i in page.items if got.match is not None and i.name == got.match.item.name]
            report[name] = {"state": got.state, "why": got.why, "s": took, "in_view": got.in_view, "facts": got.facts,
                            "visible": any(i.n not in page.offscreen for i in seen),
                            "touched": next((i.name for i in page.items if i.name.startswith("touched")), "")}
        reader.close()
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        report["error"] = repr(exc)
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
