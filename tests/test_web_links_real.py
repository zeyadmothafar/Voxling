"""web.links and web.articles_to_docs in a real browser, out of sight: the order on the screen and the story filter.

Opt-in (it starts browsers): set ``VOXLING_REAL_BROWSER_TESTS=1``. Each installed Chromium browser (Chrome, Edge,
Brave) starts with a throwaway profile (Edge in InPrivate) on a hidden desktop (``voxling.bench.desktop``), showing
``tests/fixtures/news_front.html`` served from 127.0.0.1: a page shaped like Yahoo News whose five cards are in a
different order in the HTML than on the screen. The page's links are read through UI Automation as web.links reads
them, then "the top six stories, each in a tab" runs the first call of web.articles_to_docs on a copy of the page
whose stories are all on 127.0.0.1 (six real new tabs, six local reads). No real site is opened or asked, no window of
the user's is touched, and only the processes the test started are stopped. The inner run is this file run as a
script on that desktop.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

FIXTURE = Path(__file__).parent / "fixtures" / "news_front.html"
TOP6 = ["Senate passes sweeping health bill in a late bipartisan deal",
        "Highway patrol officer, 23, killed after a car strikes him on the freeway",
        "Test agents went off-task and ignored instructions. Then they did more",
        "Doctor fired after giving patients drugs as part of a study",
        "One ambassador has already been fired, and another is next",
        "The little-known lever used to reshape law and medical schools"]


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_the_top_six_stories_in_screen_order_in_a_real_browser(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = os.pathsep.join([str(root), str(root / "src")])
    env["VOXLING_HOME"] = str(tmp_path / "home")
    with HiddenDesktop(f"VoxlingLinksTest{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=180)
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] {json.dumps({k: v for k, v in result.items() if k.endswith('_s')})}")
    assert code == 0, result
    assert result["source"] == "browser", result
    assert result["articles"] == TOP6, result  # the screen's order, not the HTML's (cards c3, c1, c2, c5, c4)
    assert result["more"] == TOP6 + ["City council approves the new river bridge plan after a long debate",
                                     "Schools close early as the first heavy snow arrives in the region"], result
    assert result["all_first"] == ["Home", "News", "Finance", "Sports", "Sign in", "Search"], result
    assert result["hero_once"] is True and result["addresses"] is True, result
    job = result["job"]
    assert job["ok"] and job["done"] == ["web.links", "web.open", "web.read"], result
    assert job["links"] == TOP6 and job["read"] == 6 and job["tabs_verified"] is True, result
    assert job["tabs_now"] == 7, result  # the front page and the six stories


# --------------------------------------------------------------------------- the inner run (hidden desktop)


def _serve(folder: Path) -> tuple[int, object]:
    import functools
    import http.server

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1], server


def _local_copy(html: str) -> tuple[str, list[str]]:
    """The front page with every story on this test's own server (/news/<slug>.html), and the story files."""
    slugs: list[str] = []

    def local(m: re.Match) -> str:
        path, _, fragment = m.group(2).partition("#")
        slug = re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")[-60:]
        if slug not in slugs:
            slugs.append(slug)
        return f'href="/news/{slug}.html' + (f"#{fragment}" if fragment else "") + '"'

    return re.sub(r'href="(https://www\.[a-z]+\.com)(/[^"]+)"', local, html), slugs


STORY = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title} | Test News</title></head><body>
<main><article><h1>{title}</h1>{body}</article></main></body></html>"""


def _inner(out: Path, key: str, exe: str) -> int:
    from voxling.bench.desktop import on_hidden_desktop

    report: dict = {}

    def save() -> None:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    if not on_hidden_desktop():
        report["error"] = "not on the hidden desktop"
        save()
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-linkstest-"))
    site = tmp / "site"
    (site / "news").mkdir(parents=True)
    front = FIXTURE.read_text(encoding="utf-8")
    (site / "front.html").write_text(front, encoding="utf-8")
    local, slugs = _local_copy(front)
    (site / "local.html").write_text(local, encoding="utf-8")
    for path in set(re.findall(r'href="(/news/[^"#?]+\.html)', local)):
        title = path.rsplit("/", 1)[-1].removesuffix(".html").replace("-", " ").capitalize()
        body = "".join(f"<p>Paragraph {k} of the story about {title.lower()}: the town heard new details about the "
                       f"plan, its cost and its timing on day {k}.</p>" for k in range(1, 7))
        (site / path.lstrip("/")).write_text(STORY.format(title=title, body=body), encoding="utf-8")
    port, server = _serve(site)
    base = f"http://127.0.0.1:{port}"
    profile = [f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check",
               "--disable-sync", "--window-size=1400,1000", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS] + (
        ["--inprivate"] if key == "msedge" else [])
    browser = subprocess.Popen([exe, *profile, "--new-window", f"{base}/front.html"])
    try:
        import asyncio

        from voxling.core.config import Settings
        from voxling.skills import browsers, web, web_links
        from voxling.skills.base import load_all
        from voxling.skills.runner import DraftTracker, SkillRunner

        load_all()
        me = browsers.Browser(key, browsers.label_of(key), exe)
        browsers.INSTALLED = lambda: [me]
        browsers.DEFAULT = lambda: key

        def launch(b, links):
            program, *rest = web.tab_arguments(b, links)
            subprocess.Popen([program, *profile, *rest])
            return True, "Opened"

        web.LAUNCH_TABS = launch
        browsers.LAUNCH = lambda b, url: launch(b, [url])
        for _ in range(60):  # the browser starting
            names = web.TABS(key) or []
            if any("Test News Front Page" in t for t in names):
                break
            time.sleep(0.5)
        time.sleep(1.0)  # the page's layout

        t0 = time.perf_counter()
        page, chosen = web_links.read_links({"kind": "articles", "count": 6})
        report["links_s"] = round(time.perf_counter() - t0, 2)
        report["source"] = page.source
        report["on_page"] = len(page.links)
        report["articles"] = [l.text for l in chosen]
        report["addresses"] = all(l.url.startswith("http") for l in chosen)
        _p, more = web_links.read_links({"kind": "articles", "count": 20})
        report["more"] = [l.text for l in more]
        _p, every = web_links.read_links({"count": 60})
        report["all_first"] = [l.text for l in every[:6]]
        report["hero_once"] = sum(1 for l in every if l.text == TOP6[0]) == 1

        # The whole first call on the all-local copy: six real tabs, six local reads.
        subprocess.Popen([exe, *profile, f"{base}/local.html"])
        for _ in range(40):
            if any(t.startswith("Test News Front Page") for t in (web.TABS(key) or [])[-1:]):
                break
            time.sleep(0.5)
        time.sleep(1.0)
        runner = SkillRunner(Settings())
        runner.home = tmp
        runner.drafts = DraftTracker("Open the six news at the top, each in its own tab, a Word document each.")

        async def yes(request: dict) -> bool:
            return True  # 127.0.0.1: web.open and web.read ask first

        t1 = time.perf_counter()
        res = asyncio.run(runner.call("web.articles_to_docs", {"count": 6}, mode="background", confirm=yes))
        report["job_s"] = round(time.perf_counter() - t1, 2)
        data = res.get("data") or {}
        report["job"] = {"ok": res.get("ok"), "summary": str(res.get("summary"))[:600], "done": data.get("done"),
                         "links": [l.get("text") for l in data.get("links") or []], "read": data.get("read"),
                         "tabs_verified": data.get("tabs_verified"), "count_check": res.get("count_check"),
                         "tabs_now": len(web.TABS(key) or []) - 1}  # the first front page is still open too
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
