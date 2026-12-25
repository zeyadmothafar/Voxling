"""Which tab of a real browser window is in front (``UIAElements.browser_tab_front``), on a hidden desktop.

The check against the real Teams writes it for every look it makes in a browser (the first real run there, 24 Dec
2026, could not say whether a look had read the tab that saved the event or the one beside it). Opt-in, as every test
that starts a real browser: ``VOXLING_REAL_BROWSER_TESTS=1``. Pages of its own, a throwaway profile, nothing of the
user's.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Voxling Front Tab {n}</title></head>
<body><h1>Page {n}</h1><div role="tablist"><div role="tab" aria-selected="true">Not a browser tab</div></div></body></html>"""


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_the_tab_in_front_is_told_by_its_place_in_the_tab_strip(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingFrontTab{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=120)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] {json.dumps(result)}")
    assert code == 0, result
    assert result["one"] == [0, 1], result  # one tab, in front
    assert result["two"] == [1, 2], result  # a second one opened in front of it; the page's own "tab" is not counted
    assert result["three"] == [2, 3], result


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.skills import browsers
    from voxling.skills import calendar_change as ch

    report: dict = {}
    if not on_hidden_desktop():
        out.write_text(json.dumps({"error": "not on the hidden desktop"}), encoding="utf-8")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-fronttab-"))
    pages = []
    for n in range(3):
        page = tmp / f"p{n}.html"
        page.write_text(PAGE.format(n=n), encoding="utf-8")
        pages.append(page.as_uri())
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
               *HIDDEN_DESKTOP_FLAGS] + (["--inprivate"] if key == "msedge" else [])
    started = [subprocess.Popen([exe, *profile, "--new-window", pages[0]])]
    hands = ch.Hands()
    uia = hands.uia
    code = 0
    try:
        def front(title: str) -> list[int] | None:
            end = time.monotonic() + 30
            while time.monotonic() < end:
                for w in browsers.WINDOWS():
                    if title in (getattr(w, "title", "") or ""):
                        time.sleep(0.5)  # the strip is drawn a moment after the title is
                        return list(uia.browser_tab_front(w.hwnd))
                time.sleep(0.3)
            return None

        report["one"] = front("Voxling Front Tab 0")
        started.append(subprocess.Popen([exe, *profile, pages[1]]))  # the running browser opens it as a new tab
        report["two"] = front("Voxling Front Tab 1")
        started.append(subprocess.Popen([exe, *profile, pages[2]]))
        report["three"] = front("Voxling Front Tab 2")
    except Exception as exc:  # noqa: BLE001 - the report says what it was
        report["error"], code = f"{type(exc).__name__}: {exc}"[:300], 1
    finally:
        out.write_text(json.dumps(report), encoding="utf-8")
        for proc in started:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=20)
            except Exception:  # noqa: BLE001
                pass
        hands.close()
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
