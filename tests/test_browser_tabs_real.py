"""web.open with several pages and new tabs in a real browser, out of sight, checked in its real tab strip.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser (Chrome, Edge,
Brave) starts with a throwaway profile (Edge in InPrivate) on a hidden desktop (``voxling.bench.desktop``), showing
one local test page served from 127.0.0.1. Then, as the user's 20 Dec requests: "open these 3 websites" (one
web.open call with three more local pages), "open 2 tabs" (count), and "continue" (the same call again: nothing more
opens). The tab strip is read through UI Automation, as web.open reads it. No real site, no window of the user's, and
only the processes the test started are stopped. The inner run is this file run as a script on that desktop."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ENABLED = sys.platform == "win32" and os.environ.get("VOXLING_REAL_BROWSER_TESTS") == "1"
# Chromium counts a window on a desktop that is not the input desktop as covered (see test_webmail_real_dialog.py).
HIDDEN_DESKTOP_FLAGS = ("--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows")


def _browsers() -> list[tuple[str, str]]:
    if not ENABLED:
        return []
    from voxling.skills import browsers

    return [(b.key, b.exe) for b in browsers.installed() if b.key in ("chrome", "msedge", "brave") and b.exe
            and Path(b.exe).is_file()]


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_several_pages_and_new_tabs_open_in_one_call_and_show_in_the_tab_strip(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["VOXLING_HOME"] = str(tmp_path / "home")
    with HiddenDesktop(f"VoxlingTabsTest{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=150)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0, result
    assert result["first"] == 1, result  # the one page it started with
    pages = result["pages"]
    assert pages["ok"] and pages["verified"] is True and pages["launches"] == 1, result
    assert pages["new_tabs"] == 3 and pages["tabs_now"] == 4, result
    assert sum("Voxling Tab Test" in t for t in pages["titles"]) == 3, result
    tabs = result["tabs"]
    assert tabs["verified"] is True and tabs["new_tabs"] == 2 and tabs["tabs_now"] == 6, result
    # web.read's marks: the three pages' tabs, told from the one that was there before, and only those visited.
    assert result["marks"] == 3 and result["read"] == ["p1.html", "p2.html", "p3.html"], result
    assert result["not_visited"] >= 1 and result["front_again"], result
    again = result["again"]
    assert again["already_opened"] and again["launches"] == 0 and again["tabs_now"] == 6, result


# --------------------------------------------------------------------------- the inner run (hidden desktop)

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Voxling Tab Test {n}</title></head>
<body><h1>Test page {n}</h1><div role="tablist"><div role="tab">Not a browser tab</div></div></body></html>"""


def _serve(folder: Path) -> tuple[int, object]:
    import functools
    import http.server

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1], server


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop

    report: dict = {}

    def save() -> None:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    if not on_hidden_desktop():
        report["error"] = "not on the hidden desktop"
        save()
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-tabstest-"))
    site = tmp / "site"
    site.mkdir()
    for n in range(4):
        (site / f"p{n}.html").write_text(PAGE.format(n=n), encoding="utf-8")
    port, server = _serve(site)
    base = f"http://127.0.0.1:{port}"
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
               "--disable-sync", *HIDDEN_DESKTOP_FLAGS] + (["--inprivate"] if key == "msedge" else [])
    browser = subprocess.Popen([exe, *profile, "--new-window", f"{base}/p0.html"])
    try:
        from voxling.skills import browsers, web
        from voxling.skills.base import SkillContext

        launches: list[list[str]] = []

        def launch(b, links):
            # web.open's own command (tab_arguments), with this test's throwaway profile: the running browser
            # opens the addresses as new tabs of its window.
            program, *rest = web.tab_arguments(b, links)
            launches.append(rest)
            subprocess.Popen([program, *profile, *rest])
            return True, "Opened"

        me = browsers.Browser(key, browsers.label_of(key), exe)
        browsers.INSTALLED = lambda: [me]
        browsers.DEFAULT = lambda: key
        web.LAUNCH_TABS = launch
        browsers.LAUNCH = lambda b, url: launch(b, [url])
        first = None
        for _ in range(60):  # the browser starting
            first = web.TABS(key)
            if first and any("Voxling Tab Test 0" in t for t in first):
                break
            time.sleep(0.5)
        report["first"] = len(first or [])
        memory: dict = {}
        ctx = SkillContext(settings=None, home=tmp, opened_tabs=memory)

        def step(args: dict) -> dict:
            n = len(launches)
            result = web._open(args, ctx)
            return dict(ok=result.ok, verified=result.verified, summary=result.summary[:400],
                        launches=len(launches) - n, new_tabs=result.data.get("new_tabs"),
                        tabs_now=result.data.get("tabs_now"), titles=result.data.get("titles", []),
                        already_opened=result.data.get("already_opened", False))

        report["pages"] = step({"urls": [f"{base}/p{n}.html" for n in (1, 2, 3)]})
        from voxling.skills import web_read, web_tabs

        noted = next(e for e in memory.values() if e.get("tab_urls"))
        report["marks"] = len(noted["tab_marks"])
        for _ in range(60):  # the pages loading
            if sum("Voxling Tab Test" in t for t in web.TABS(key) or []) == 4:
                break
            time.sleep(0.5)
        with web_read.UIA() as uia:
            front = web_read.list_tabs(uia, web_tabs.Reach(web_tabs.NONE))
            reach = web_tabs.reach(memory, "", time.monotonic())
            listed = web_read.list_tabs(uia, reach)
            report["read"] = [t.url.rpartition("/")[2] for t in listed if t.seen and t.url and reach.ours(t.mark, t.url)]
            report["not_visited"] = sum(not t.seen for t in listed)
            after = web_read.list_tabs(uia, web_tabs.Reach(web_tabs.NONE))
            report["front_again"] = [t.title for t in front if t.front] == [t.title for t in after if t.front]
        report["tabs"] = step({"count": 2})
        report["again"] = step({"count": 2})  # "continue": everything is already open
        save()
        return 0
    except Exception as exc:  # noqa: BLE001 - reported to the outer test
        report["error"] = f"{type(exc).__name__}: {exc}"
        save()
        return 1
    finally:
        server.shutdown()
        browser.kill()
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True)


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
