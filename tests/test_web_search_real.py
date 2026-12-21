"""web.search's results and web.read's section and scroll in a real browser, out of sight.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser (Chrome, Edge,
Brave) starts with a throwaway profile (Edge in InPrivate) on a hidden desktop (``voxling.bench.desktop``), showing
pages served from 127.0.0.1: ``tests/fixtures/serp_google.html`` (a results page shaped like Google's) and a long copy
of ``tests/fixtures/wiki_article.html``. It checks what the browser itself gives through UI Automation: the results'
names and addresses (``web_results.results_from_links``), the article's headings with their levels, its section
from the page's text, and the scroll to that heading (a link under it goes from off the screen to on it). No real
site is opened or asked, no window of the user's is touched, and only the processes the test started are stopped.
The inner run is this file run as a script on that desktop.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers
from tests.test_web_links_real import _serve

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH = "https://www.google.com/search?q=Roman+Empire+Wikipedia"
FALL = "Fall in the West and survival in the East"


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_results_headings_section_and_scroll_in_a_real_browser(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = os.pathsep.join([str(root), str(root / "src")])
    env["VOXLING_HOME"] = str(tmp_path / "home")
    with HiddenDesktop(f"VoxlingSearchTest{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=180)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] {json.dumps({k: v for k, v in result.items() if k.endswith('_s')})}")
    assert code == 0, result
    assert result["results"][:6] == [
        ["Roman Empire - Wikipedia", "https://en.wikipedia.org/wiki/Roman_Empire"],
        ["Fall of the Western Roman Empire", "https://en.wikipedia.org/wiki/Fall_of_the_Western_Roman_Empire"],
        ["Roman Empire | Definition, History, Time Period, & Map | Britannica",
         "https://www.britannica.com/place/Roman-Empire"],
        ["Roman Empire: Rise & Fall, Map & Timeline", "https://www.history.com/topics/ancient-rome/roman-empire"],
        ["The Roman Empire, explained", "https://www.nationalgeographic.com/history/article/roman-empire"],
        ["The Roman Empire in 20 minutes", "https://www.youtube.com/watch?v=abc123XYZ00"]], result
    assert ["History", 2] in result["headings"] and [FALL, 3] in result["headings"], result
    assert result["section_heading"] == FALL, result
    # The browser's text keeps the line under the heading that names the main article ("Main article: ...").
    assert result["section"].startswith(("The western provinces broke apart", "Main article: Fall")), result
    assert "The western provinces broke apart during the fifth century" in result["section"], result
    assert "Ottoman army in 1453" in result["section"] and "At its largest" not in result["section"], result
    assert result["under_heading_offscreen_before"] is True, result
    assert result["scrolled"] == [True, ""] and result["under_heading_offscreen_after"] is False, result


# --------------------------------------------------------------------------- the inner run (hidden desktop)


def _long_article() -> str:
    """The article with enough text before the section that its heading starts well below the screen."""
    html = (FIXTURES / "wiki_article.html").read_text(encoding="utf-8")
    filler = "".join(f"<p>Filler paragraph {k}: the provinces paid taxes, the roads carried trade and soldiers, and "
                     f"the cities grew around their markets, baths and temples in year {k}.</p>" for k in range(60))
    return html.replace('<div class="mw-heading mw-heading3"><h3 id="Fall_in_the_West', filler +
                        '<div class="mw-heading mw-heading3"><h3 id="Fall_in_the_West', 1)


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop

    report: dict = {}

    def save() -> None:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    if not on_hidden_desktop():
        report["error"] = "not on the hidden desktop"
        save()
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-searchtest-"))
    site = tmp / "site"
    site.mkdir(parents=True)
    (site / "serp.html").write_text((FIXTURES / "serp_google.html").read_text(encoding="utf-8"), encoding="utf-8")
    (site / "article.html").write_text(_long_article(), encoding="utf-8")
    port, server = _serve(site)
    base = f"http://127.0.0.1:{port}"
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
               "--disable-sync", "--window-size=1400,1000", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS] + (
        ["--inprivate"] if key == "msedge" else [])
    browser = subprocess.Popen([exe, *profile, "--new-window", f"{base}/serp.html"])
    try:
        from voxling.skills import web, web_links, web_read, web_results
        from voxling.skills.base import load_all

        load_all()

        def wait_for(title: str) -> None:
            for _ in range(60):
                if any(title in t for t in (web.TABS(key) or [])):
                    break
                time.sleep(0.5)
            time.sleep(1.0)  # the page's layout

        wait_for("Roman Empire Wikipedia - Google Search")
        uia = web_read.UIA()
        try:
            t0 = time.perf_counter()
            page = web_links.from_browser(uia, only=key)
            found = web_results.results_from_links(page.links, SEARCH)
            report["results_s"] = round(time.perf_counter() - t0, 2)
            report["results"] = [[r["title"], r["url"]] for r in found]

            subprocess.Popen([exe, *profile, f"{base}/article.html"])
            wait_for("Roman Empire - Wikipedia")
            hwnd = next(int(w.hwnd) for w in web_read.WINDOWS()
                        if str(getattr(w, "app", "")).lower().removesuffix(".exe") == key
                        and "Roman Empire - Wikipedia" in str(getattr(w, "title", "")))

            def under_heading_offscreen() -> bool | None:
                rows = (uia.document_links(hwnd, 400) or {}).get("links") or []
                hit = next((r for r in rows if r[0] == "Fall of the Western Roman Empire"), None)
                return None if hit is None else bool(hit[3])

            t1 = time.perf_counter()
            headings = uia.document_headings(hwnd)
            report["headings_s"] = round(time.perf_counter() - t1, 2)
            report["headings"] = [list(h) for h in headings]
            text = uia.document_text(hwnd, 200_000)
            part = web_read.section_in_text(text, headings, "fall")
            report["section_heading"], report["section"] = part.heading, part.text
            report["under_heading_offscreen_before"] = under_heading_offscreen()
            t2 = time.perf_counter()
            report["scrolled"] = list(web_read.scroll_to(uia, [f"{base}/article.html"], FALL))
            report["scroll_s"] = round(time.perf_counter() - t2, 2)
            time.sleep(0.8)
            report["under_heading_offscreen_after"] = under_heading_offscreen()
        finally:
            uia.close()
        save()
        return 0
    except Exception as exc:  # noqa: BLE001 - reported to the outer test
        import traceback

        report["error"] = f"{type(exc).__name__}: {exc}"
        report["trace"] = traceback.format_exc()[-2000:]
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
