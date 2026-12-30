"""The six news at the top of a page: their real links, six tabs, six reads, six Word documents.

The user's case (2026-12-21, ``voxling.log`` 07:55-07:58): on Yahoo News, "open those six news at the top, each in a
separate tab, summarise each, a Word document each". No skill listed a page's links, so the model read three pages,
made one document, then opened five addresses it had made up (none read). Nothing told it that six were asked and
one was made.

Now ``web.links`` lists a page's links in screen order (``kind`` articles: news stories only, one per story),
``web.articles_to_docs`` does the job in two calls (find, open, read; then the model's summaries into Word), and the
runner's count check says "6 asked, 1 made". All fakes: the page is ``tests/fixtures/news_front.html`` (shaped like
Yahoo News) served from 127.0.0.1 or given as UI Automation rows; no browser starts, no real site is asked, Word is
the fake Word of ``test_skills_office``. ``tests/test_web_links_real.py`` reads the same page in a real browser.
"""
from __future__ import annotations

import asyncio
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_articles_to_docs import article, word_docs  # noqa: F401
from tests.test_excel_to_word import WordDoc  # noqa: F401
from tests.test_skills_office import com, ctx  # noqa: F401
from voxling.brain.live import done_claim
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.session import _step_line
from voxling.core.types import Element
from voxling.skills import browsers, chains, office, web, web_links, web_read, web_tabs
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import ASKING, DONE, DraftTracker, SkillRunner, items_asked

load_all()

FRONT = (Path(__file__).parent / "fixtures" / "news_front.html").read_text(encoding="utf-8")
CHROME = browsers.Browser("chrome", "Google Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
HERO = "Senate passes sweeping health bill in a late bipartisan deal"
ROW = ["Highway patrol officer, 23, killed after a car strikes him on the freeway",
       "Test agents went off-task and ignored instructions. Then they did more",
       "Doctor fired after giving patients drugs as part of a study",
       "One ambassador has already been fired, and another is next",
       "The little-known lever used to reshape law and medical schools"]
TOP6 = [HERO, *ROW]
REQUEST = ("Open those six news at the top of this page, each in a separate tab, summarise each one, and put each "
           "summary in its own Word document.")


# =========================================================================== the page as a browser shows it


def screen_rows(base: str, story: Any = None) -> list[tuple[str, str, tuple[int, int, int, int], bool]]:
    """The fixture page's links as Chrome's UI Automation lists them: in the HTML's order (the cards c3, c1, c2,
    c5, c4), each with its box on the screen (CSS shows the cards c1 to c5). ``story(i)`` gives the address of the
    i-th story in screen order (default: the fixture's own addresses)."""
    yahoo = "https://news.yahoo.com"
    own = [f"{yahoo}/news/senate-passes-sweeping-health-bill-in-late-deal-101.html",
           "https://www.sfchronicle.com/bayarea/article/highway-officer-killed-on-freeway-2001.php",
           "https://www.businessinsider.com/test-agents-went-off-task-and-ignored-instructions-2026-12",
           "https://www.nbcnews.com/health/doctor-fired-after-giving-patients-drugs-in-a-study-rcna3003",
           "https://www.cbsnews.com/news/one-ambassador-already-fired-and-another-is-next/",
           "https://www.latimes.com/politics/story/2026-12-20/the-little-known-lever-used-to-reshape-law"]
    url = (lambda i: own[i]) if story is None else story
    top = 100  # the page starts under the browser's toolbar
    rows: list[tuple[str, str, tuple[int, int, int, int], bool]] = []
    for i, name in enumerate(["Home", "News", "Finance", "Sports", "Sign in", "Search"]):
        rows.append((name, f"{base}/{name.lower()}/", (20 + 80 * i, top + 20, 80 + 80 * i, top + 40), False))
    rows.append(("A senator speaks during a committee hearing", url(0) + "?ncid=hero", (20, top + 80, 740, top + 480),
                 False))
    rows.append((HERO, url(0), (770, top + 140, 1170, top + 300), False))
    rows.append(("Politico", f"{base}/publisher/politico", (770, top + 380, 830, top + 400), False))
    rows.append(("5.9K", url(0) + "#comments", (850, top + 380, 890, top + 400), False))
    alts = ["A young officer in uniform", "Two robots", "A hospital building", "A woman at a podium",
            "A university hall"]
    for slot in (3, 1, 2, 5, 4):  # the HTML's order; slot is the place on the screen
        x = 20 + 238 * (slot - 1)
        rows.append((alts[slot - 1], url(slot), (x, top + 520, x + 220, top + 644), False))
        rows.append((ROW[slot - 1], url(slot), (x, top + 656, x + 220, top + 722), False))
        rows.append(("Source name", f"{base}/publisher/{slot}", (x, top + 730, x + 90, top + 750), False))
        rows.append((str(80 + slot), f"{base}/comments/{slot}", (x + 120, top + 730, x + 150, top + 750), False))
    rows.append(("Sponsored: the warmest winter boots you will ever own", "https://beap.gemini.yahoo.com/mbclk?bv=1",
                 (20, top + 800, 600, top + 820), False))
    rows.append(("Watch the moment the storm hits the coast this morning",
                 f"{base}/video/watch-the-moment-the-storm-hits-the-coast-3001.html", (20, top + 840, 600, top + 860),
                 False))
    rows.append(("More", f"{base}/news/", (200, top + 900, 240, top + 920), True))
    rows.append(("City council approves the new river bridge plan after a long debate",
                 f"{base}/news/city-council-approves-new-river-bridge-plan-4001.html", (20, top + 940, 600, top + 960),
                 True))
    rows.append(("Schools close early as the first heavy snow arrives in the region",
                 f"{base}/news/schools-close-early-as-snow-arrives-4002.html", (20, top + 970, 600, top + 990), True))
    rows.append(("Terms", f"{base}/terms", (20, top + 1100, 60, top + 1120), True))
    rows.append(("Hidden menu entry about the many sections of this site", f"{base}/sections/all", (0, 0, 0, 0),
                 True))
    return rows


class FakeBrowser:
    """One Chrome window: its tab strip and address bar, and each tab's page (its address and its link rows)."""

    def __init__(self, tabs: list[dict[str, Any]], front: int = 0) -> None:
        self.tabs = tabs  # {"name", "url", "rows"}
        self.front = front
        self.selected: list[int] = []
        self.closed = False
        self.reads = 0

    def snapshot(self, frame: Any, hwnd: int, limit: int = 160) -> Any:
        shown = self.tabs[self.front]["url"].removeprefix("https://").removeprefix("http://")
        elements = [Element(1, "field", name="Address and search bar", value=shown)]
        elements += [Element(i + 2, "tab", name=t["name"], ref=i) for i, t in enumerate(self.tabs)]
        return SimpleNamespace(elements=elements)

    def act(self, element: Element, action: str) -> Any:
        if action != "select":
            return SimpleNamespace(ok=False)
        self.front = element.ref
        self.selected.append(element.ref)
        return SimpleNamespace(ok=True)

    def document_links(self, hwnd: int, limit: int = 800) -> dict:
        self.reads += 1
        tab = self.tabs[self.front]
        return {"url": tab["url"], "links": list(tab.get("rows") or [])[:limit]}

    def document_text(self, hwnd: int, max_chars: int) -> str:
        return str(self.tabs[self.front].get("text") or "")[:max_chars]

    def close(self) -> None:
        self.closed = True


def _show(monkeypatch, browser: FakeBrowser) -> None:
    def windows():
        title = browser.tabs[browser.front]["name"] + " - Google Chrome"
        return [SimpleNamespace(hwnd=21, app="chrome", title=title)]

    monkeypatch.setattr(web_read, "WINDOWS", windows)
    monkeypatch.setattr(web_read, "UIA", lambda: browser)
    monkeypatch.setattr(web_read, "TAB_WAIT_S", 0.0)


def links(**args: Any) -> Any:
    return web_links._links(args, SkillContext(settings=None))


# =========================================================================== order and the article filter


def test_the_top_six_stories_in_screen_order_one_per_story(monkeypatch):
    browser = FakeBrowser([{"name": "Yahoo News", "url": "https://news.yahoo.com/", "rows": screen_rows(
        "https://news.yahoo.com")}])
    _show(monkeypatch, browser)
    out = links(kind="articles", count=6)
    assert out.ok and out.read_only and out.data["source"] == "browser", out.summary
    got = out.data["links"]
    assert [l["text"] for l in got] == TOP6  # the hero, then the row left to right (not the HTML's c3, c1, ...)
    assert [l["n"] for l in got] == [1, 2, 3, 4, 5, 6]
    assert got[0]["url"] == "https://news.yahoo.com/news/senate-passes-sweeping-health-bill-in-late-deal-101.html"
    assert got[0]["host"] == "news.yahoo.com" and got[1]["host"] == "sfchronicle.com"  # an aggregator: other sites
    assert "?ncid" not in got[0]["url"] and "#" not in got[0]["url"]  # the picture's tracking link is the same story
    assert browser.closed and out.data["browser"] == "Chrome"
    assert "never others" in out.summary and "1. Senate passes" in out.summary


def test_menus_comments_sources_adverts_videos_and_more_are_not_stories(monkeypatch):
    browser = FakeBrowser([{"name": "Yahoo News", "url": "https://news.yahoo.com/", "rows": screen_rows(
        "https://news.yahoo.com")}])
    _show(monkeypatch, browser)
    every = links(kind="articles", count=20).data["links"]
    texts = [l["text"] for l in every]
    assert texts[:6] == TOP6
    assert texts[6:] == ["City council approves the new river bridge plan after a long debate",
                         "Schools close early as the first heavy snow arrives in the region"]  # "More news", later
    for bad in ("Home", "Sign in", "Politico", "5.9K", "Source name", "More", "Terms"):
        assert bad not in texts
    assert not any("Sponsored" in t or "storm" in t or "sections" in t for t in texts)
    # count and start: the next three after the first four
    nxt = links(kind="articles", count=3, start=5).data["links"]
    assert [l["text"] for l in nxt] == [ROW[3], ROW[4], "City council approves the new river bridge plan after a "
                                                        "long debate"]
    assert [l["n"] for l in nxt] == [5, 6, 7]


def test_all_links_keep_the_menus_once_each_in_screen_order(monkeypatch):
    browser = FakeBrowser([{"name": "Yahoo News", "url": "https://news.yahoo.com/", "rows": screen_rows(
        "https://news.yahoo.com")}])
    _show(monkeypatch, browser)
    out = links(count=60)
    texts = [l["text"] for l in out.data["links"]]
    assert texts[:6] == ["Home", "News", "Finance", "Sports", "Sign in", "Search"]
    assert texts.count(HERO) == 1 and "A senator speaks during a committee hearing" not in texts  # one per address
    assert texts[-1] == "Hidden menu entry about the many sections of this site"  # no box on the screen: last


def test_on_a_news_site_only_its_own_and_known_news_sites_count():
    page = "https://www.example-daily.com/"
    rows = [Link("A long headline about the city budget and its many delays", page + "politics/city-budget-delays-77"),
            Link("A partner site's story that is not about this site at all", "https://partner-shop.example/deals-of-"
                 "the-day-for-everyone"),
            Link("Reuters: markets rise after the central bank holds its rate", "https://www.reuters.com/markets/"
                 "markets-rise-after-bank-holds-2026-12-21/")]
    kept = [l.text for l in web_links.articles(rows, page)]
    assert kept == ["A long headline about the city budget and its many delays",
                    "Reuters: markets rise after the central bank holds its rate"]
    # The same links on an aggregator: every site may be a headline.
    assert len(web_links.articles(rows, "https://news.google.com/home")) == 3
    assert len(web_links.articles(rows, "brave://newtab/")) == 3  # a browser's own news feed


def Link(text: str, url: str, **kw: Any) -> web_links.Link:
    return web_links.Link(text, url, **kw)


@pytest.mark.parametrize("url, real", [
    ("https://www.google.com/url?q=https://www.reuters.com/world/story-a-b-2026/&sa=U&ved=x",
     "https://www.reuters.com/world/story-a-b-2026/"),
    ("https://r.search.yahoo.com/_ylt=Aw/RV=2/RE=17/RO=10/RU=https%3a%2f%2fwww.bbc.com%2fnews%2fworld-67123456/RK=2/RS=x",
     "https://www.bbc.com/news/world-67123456"),
    ("https://l.facebook.com/l.php?u=https%3A%2F%2Fapnews.com%2Farticle%2Fstorm-coast-abc123&h=x",
     "https://apnews.com/article/storm-coast-abc123"),
    ("https://news.google.com/read/CBMiK2h0dHBzOi8vZXhhbXBsZS5jb20vYS1sb25nLXN0b3J5LTEyMzQ1?hl=en-US",
     "https://news.google.com/read/CBMiK2h0dHBzOi8vZXhhbXBsZS5jb20vYS1sb25nLXN0b3J5LTEyMzQ1?hl=en-US"),
    ("https://www.nbcnews.com/politics/a-b-c-rcna1", "https://www.nbcnews.com/politics/a-b-c-rcna1"),
])
def test_redirect_links_are_listed_with_where_they_lead(url, real):
    assert web_links.unwrap(url) == real


def test_a_redirect_link_is_listed_with_its_real_address_and_marked(monkeypatch):
    wrapped = "https://www.google.com/url?q=https://www.reuters.com/world/markets-rise-after-bank-holds-2026-12-21/&sa=U"
    browser = FakeBrowser([{"name": "Results", "url": "https://news.google.com/topics/x", "rows": [
        ("Markets rise after the central bank holds its rate steady", wrapped, (20, 100, 600, 130), False)]}])
    _show(monkeypatch, browser)
    got = links(kind="articles").data["links"]
    assert got == [{"n": 1, "text": "Markets rise after the central bank holds its rate steady",
                    "url": "https://www.reuters.com/world/markets-rise-after-bank-holds-2026-12-21/",
                    "host": "reuters.com", "via_redirect": True}]


@pytest.mark.parametrize("text, ok", [
    (HERO, True), ("Politico", False), ("San Francisco Chronicle", False), ("5.9K", False), ("125 comments", False),
    ("More", False), ("More news", False), ("See all", False), ("Sign in", False), ("Watch video", False),
    ("Sponsored: shoes", False), ("A woman at a podium", True), ("مجلس الشيوخ يقر قانون الصحة الشامل", True),
    ("Lire la suite", False), ("Ver más", False), ("المزيد", False),
])
def test_what_looks_like_a_headline(text, ok):
    assert web_links.headline_like(text) is ok


@pytest.mark.parametrize("url, ok", [
    ("https://news.yahoo.com/news/senate-passes-sweeping-health-bill-101.html", True),
    ("https://www.bbc.com/news/world-67123456", True),
    ("https://www.latimes.com/politics/story/2026-12-20/the-lever", True),
    ("https://news.yahoo.com/", False), ("https://news.yahoo.com/politics/", False),
    ("https://news.yahoo.com/video/watch-the-storm-hit-the-coast-3001.html", False),
    ("https://www.youtube.com/watch?v=abcdefghijk", False), ("https://twitter.com/intent/tweet?url=x", False),
    ("https://www.cnn.com/profiles/jane-doe-profile-page", False), ("https://login.yahoo.com/account/create-a-b", False),
    ("https://www.nytimes.com/section/world-news-and-more", False), ("mailto:a@b.co", False),
    ("https://beap.gemini.yahoo.com/mbclk?bv=1.0.0&es=abc-def-ghi", False),
])
def test_what_looks_like_an_article_address(url, ok):
    assert web_links.article_address(url) is ok


def test_a_named_tab_is_read_and_the_users_tab_goes_back(monkeypatch):
    browser = FakeBrowser([{"name": "Inbox - Mail", "url": "https://mail.example.com/", "rows": []},
                           {"name": "Yahoo News", "url": "https://news.yahoo.com/",
                            "rows": screen_rows("https://news.yahoo.com")}], front=0)
    _show(monkeypatch, browser)
    out = links(kind="articles", count=2, tab="yahoo news")
    assert [l["text"] for l in out.data["links"]] == TOP6[:2]
    assert browser.selected == [1, 0] and browser.front == 0  # selected for the read, then put back
    none = links(kind="articles", tab="the weather page")
    assert not none.ok and none.error == web_links.NO_TAB


def test_no_browser_window_says_so_and_never_opens_ui_automation(monkeypatch):
    monkeypatch.setattr(web_read, "WINDOWS", lambda: [])
    monkeypatch.setattr(web_read, "UIA", lambda: pytest.fail("no browser: nothing to read"))
    out = links(kind="articles")
    assert not out.ok and out.error == web_links.NO_PAGE and "Not done" in out.summary


def test_no_stories_says_so_without_making_any_up(monkeypatch):
    browser = FakeBrowser([{"name": "Settings", "url": "https://example.com/settings", "rows": [
        ("Home", "https://example.com/", (0, 0, 50, 20), False)]}])
    _show(monkeypatch, browser)
    out = links(kind="articles")
    assert not out.ok and out.error == web_links.NO_ARTICLES and "Do not make up addresses" in out.summary


# =========================================================================== the page's HTML, when the browser has no addresses


class Site(BaseHTTPRequestHandler):
    hits: list[str] = []

    def log_message(self, *a: Any) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append(self.path)
        path = self.path.split("?", 1)[0]
        m = re.match(r"^/news/story-(\d+)-", path)
        if path == "/front":
            self._send(FRONT)
        elif m:
            self._send(article(int(m.group(1))))
        elif path == "/go":
            self._send('<html><head><meta http-equiv="refresh" content="0;url=/news/story-7-moved.html"></head>'
                       "<body>Redirecting</body></html>")
        elif path == "/refuse":
            self.send_response(403)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def _send(self, text: str) -> None:
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_links_without_addresses_are_read_from_the_pages_html(site, monkeypatch):
    rows = [(text, "", rect, off) for text, _u, rect, off in screen_rows(site)]
    browser = FakeBrowser([{"name": "Test News Front Page", "url": f"{site}/front", "rows": rows}])
    _show(monkeypatch, browser)
    out = links(kind="articles", count=6)
    assert out.ok and out.data["source"] == "web", out.summary
    texts = [l["text"] for l in out.data["links"]]
    # The HTML has no layout: its own order (the cards c3, c1, c2, c5, c4), still one per story, no menus.
    assert texts == [HERO, ROW[2], ROW[0], ROW[1], ROW[4], ROW[3]]
    assert out.data["links"][0]["url"] == f"{site}/news/senate-passes-sweeping-health-bill-in-late-deal-101.html"
    assert "page HTML" in out.summary


def test_html_links_skip_menus_and_keep_a_pictures_words_only_when_it_has_no_other():
    found = web_links.html_links(FRONT, "https://news.yahoo.com/")
    nav = [l.text for l in found if l.area == "nav"]
    assert nav == ["Home", "News", "Finance", "Sports", "Sign in", "Search",
                   "Sponsored: the warmest winter boots you will ever own", "Terms", "Privacy", "About our ads"]
    pic = next(l for l in found if l.text == "A senator speaks during a committee hearing")
    assert pic.image and pic.url.endswith("101.html?ncid=hero")


def test_a_page_address_the_user_gave_is_fetched_and_a_local_one_asks_first(site):
    out = links(kind="articles", count=3, url=f"{site}/front")
    assert out.ok and [l["text"] for l in out.data["links"]] == [HERO, ROW[2], ROW[0]]
    assert web_links._risk({"url": f"{site}/front"}, SkillContext(settings=None)).level == "confirm"
    assert web_links._risk({"url": "https://news.yahoo.com/"}, SkillContext(settings=None)).level == "safe"
    assert web_links._risk({}, SkillContext(settings=None)).level == "safe"


# =========================================================================== web.read: headlines, refreshes, addresses in the log


def test_a_story_whose_tab_shows_another_address_is_read_from_that_tab_by_its_headline(site, monkeypatch):
    text = "\n".join(f"Line {k} of the story the browser shows after the redirect, in full sentences." for k in range(8))
    browser = FakeBrowser([{"name": "Front", "url": f"{site}/front", "rows": []},
                           {"name": "Doctor fired after giving patients drugs as part of a study - NBC News",
                            "url": "https://www.nbcnews.com/health/the-final-address-rcna3003", "text": text}])
    _show(monkeypatch, browser)
    monkeypatch.setattr(web_read, "is_local_address", lambda host: False)
    token = web_read.HINTS.set({f"{site}/refuse": ROW[2]})
    try:
        alone = web_read._read({"urls": [f"{site}/refuse"]}, SkillContext(settings=None))
        assert not alone.ok and browser.selected == []  # nothing says Voxling opened that tab: it is left alone
        memory: dict = {"opened": {}}
        web_tabs.note(memory["opened"], request="", kind=web_tabs.PAGES, urls=[f"{site}/refuse"], names_before=["Front"],
                      marks=None, when=time.monotonic())
        out = web_read._read({"urls": [f"{site}/refuse"]}, SkillContext(settings=None, opened_tabs=memory))
    finally:
        web_read.HINTS.reset(token)
    page = out.data["pages"][0]
    assert out.ok and page["via"] == "browser" and "Line 7 of the story" in page["text"]
    assert page["headline"] == ROW[2]


def test_a_page_that_only_refreshes_onward_is_followed(site):
    out = web_read._read({"urls": [f"{site}/go"]}, SkillContext(settings=None))
    page = out.data["pages"][0]
    assert out.ok and page["url"].endswith("/news/story-7-moved.html") and "story 7" in page["text"]


def test_a_page_not_read_is_named_by_its_headline(site):
    token = web_read.HINTS.set({f"{site}/missing": "A story that is not there any more today"})
    try:
        out = web_read._read({"urls": [f"{site}/news/story-1-a.html", f"{site}/missing"]}, SkillContext(settings=None))
    finally:
        web_read.HINTS.reset(token)
    assert out.ok and out.data["read"] == 1
    assert '"A story that is not there any more today"' in out.summary and "never pretend" in out.summary


def test_the_log_and_the_receipt_name_host_and_path_never_the_query(site, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="voxling.skills.web_read"):
        web_read._read({"urls": [f"{site}/news/story-2-b.html?token=SECRET123"]}, SkillContext(settings=None))
    lines = [r.getMessage() for r in caplog.records]
    assert any("127.0.0.1/news/story-2-b.html read (web)" in l for l in lines), lines
    assert not any("SECRET123" in l for l in lines)
    said = REGISTRY["web.read"].describe({"urls": ["https://news.yahoo.com/a-b-c.html?guccounter=1&x=SECRET"]})
    assert said == "Read 1 web page: news.yahoo.com/a-b-c.html."
    said = REGISTRY["web.open"].describe({"urls": ["https://news.yahoo.com/a-b.html?q=SECRET", "example.com/x"]})
    assert said == "Open 2 pages in new browser tabs: news.yahoo.com/a-b.html, example.com/x."


def test_web_open_logs_each_address_without_its_query(monkeypatch, caplog):
    import logging

    from tests.test_browser_tabs import FakeStrip

    strip = FakeStrip(["News"])
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [CHROME])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "chrome")
    monkeypatch.setattr(web, "LAUNCH_TABS", strip.launch)
    monkeypatch.setattr(web, "TABS", strip.read)
    with caplog.at_level(logging.INFO, logger="voxling.skills.web"):
        out = asyncio.run(REGISTRY["web.open"].run({"urls": ["https://www.bbc.com/news/world-1?at_medium=SECRET",
                                                             "https://apnews.com/article/x-y-z"]},
                                                   SkillContext(settings=SimpleNamespace(), opened_tabs={})))
    assert out.ok
    lines = [r.getMessage() for r in caplog.records]
    assert any("web.open: 2 page(s): bbc.com/news/world-1, apnews.com/article/x-y-z" in l for l in lines), lines
    assert not any("SECRET" in l for l in lines)


# =========================================================================== "6 asked, 1 made"


@pytest.mark.parametrize("text, asked", [
    (REQUEST, {"tabs": 6, "documents": 6, "summaries": 6}),
    ("I said six Word documents", {"documents": 6}),
    ("open 5 tabs", {"tabs": 5}),
    ("summarise these three articles", {"stories": 3}),
    ("افتح ستة أخبار كل واحد في تبويب منفصل ولخص كل واحد في مستند وورد", {"tabs": 6, "documents": 6,
                                                                        "summaries": 6}),
    ("abre cinco noticias, cada una en una pestaña", {"tabs": 5}),
    ("ouvre six articles, chacun dans un onglet, un document Word pour chacun", {"tabs": 6, "documents": 6}),
    ("open zes nieuwsberichten, elk in een eigen tabblad", {"tabs": 6}),
    ("open the page", {}), ("make two charts", {}), ("put it in a Word document", {}),
])
def test_how_many_things_a_request_asks_for(text, asked):
    assert items_asked(text) == asked


@pytest.fixture
def runner(tmp_path, monkeypatch):
    from voxling.core.config import Settings

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "voxling"))
    (tmp_path / "Documents").mkdir(exist_ok=True)
    r = SkillRunner(Settings())
    r.home = tmp_path
    return r


def call(r: SkillRunner, name: str, **args: Any) -> dict:
    return asyncio.run(r.call(name, args, mode="background", confirm=_yes))


async def _yes(request: dict) -> bool:
    return True  # the local test site is on this PC: web.open and web.read ask first


def summary_docs(n: int) -> list[dict[str, Any]]:
    return [{"title": f"Summary {i}: {TOP6[i - 1][:40]}", "paragraphs": [{"text": f"What story {i} says."}]}
            for i in range(1, n + 1)]


def test_one_document_of_six_says_six_asked_one_made_and_the_rest_completes_it(com, runner, word_docs):
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    one = call(runner, "office.word_many", documents=summary_docs(1))
    assert one["status"] == DONE and one["count_short"] is True
    assert one["count_check"].startswith("6 Word documents asked, 1 made so far in this request: 5 still missing.")
    assert "never say all 6 are done" in one["summary"]
    six = call(runner, "office.word_many", documents=summary_docs(6))
    assert six["status"] == DONE and "count_short" not in six
    assert six["count_check"] == "6 Word documents asked, 6 made: that count is complete."
    # "I said six Word documents" is a new request: the six already made count (made_before), none is made again.
    runner.drafts = DraftTracker("I said six Word documents")
    again = call(runner, "office.word_many", documents=summary_docs(6))
    assert again["data"]["made_before"] == 6 and "complete" in again["count_check"]


def test_no_count_note_when_nothing_was_counted():
    r = SkillRunner(None)
    r.drafts = DraftTracker("open the page")
    out = {"skill": "web.open", "status": DONE, "summary": "Opened.", "data": {"url": "https://a.example/x"}}
    r._count_note("web.open", out)
    assert "count_check" not in out and out["summary"] == "Opened."
    r.drafts = DraftTracker("open 3 tabs")
    r._count_note("web.open", out)
    assert out["count_short"] is True and out["count_check"].startswith("3 tabs asked, 1 made")


def test_the_request_check_and_the_done_claim_get_the_numbers():
    result = {"ok": True, "skill": "office.word_many", "status": "done", "verified": True,
              "summary": "Made 1 Word document, each saved and read back: C:\\x\\Summary.docx. Count: 6 Word "
                         "documents asked, 1 made so far in this request: 5 still missing.",
              "count_check": "6 Word documents asked, 1 made so far in this request: 5 still missing.",
              "count_short": True}
    line = _step_line(LiveEvent("tool_call", name="skill", args={"name": "office.word_many"}), result)
    assert line.startswith("skill office.word_many: ok, verified. Made 1 Word document")
    assert line.endswith("[6 Word documents asked, 1 made so far in this request: 5 still missing.]")
    note = done_claim.correction(done_claim.SHORT, result["count_check"])
    assert note.startswith("[Voxling] Not all of it is done: 6 Word documents asked, 1 made")
    assert "how many are missing" in note


def test_a_done_claim_after_six_asked_one_made_is_corrected_at_once():
    from tests.test_install_flow import _texts
    from tests.test_live_session import make, run, until

    async def main():
        h = make()
        await h.session.start()
        s = h.session
        s._note_step_state("skill", {"ok": True, "skill": "office.word_many", "status": "done", "verified": True,
                                     "summary": "Made 1 Word document.", "count_short": True,
                                     "count_check": "6 Word documents asked, 1 made so far in this request."})
        assert s._claim_state == done_claim.SHORT
        h.backend.push(LiveEvent("transcript_out", text="Done! Your summaries are in Word.", final=True))
        await until(lambda: _texts(h, "Not all of it is done"))
        assert "6 Word documents asked, 1 made" in _texts(h, "Not all of it is done")[0]
        await h.session.stop()

    run(main())


# =========================================================================== the whole job: 6 links, 6 tabs, 6 reads, 6 documents


def story_url(site: str, i: int) -> str:
    return f"{site}/news/story-{i}-about-the-{chains.safe_name(TOP6[i][:20]).lower().replace(' ', '-')}.html"


@pytest.fixture
def browser_and_strip(site, monkeypatch):
    from tests.test_browser_tabs import FakeStrip

    browser = FakeBrowser([{"name": "Test News", "url": f"{site}/front",
                            "rows": screen_rows(site, lambda i: story_url(site, i))}])
    _show(monkeypatch, browser)
    strip = FakeStrip(["Test News"])
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [CHROME])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "chrome")
    monkeypatch.setattr(web, "LAUNCH_TABS", strip.launch)
    monkeypatch.setattr(web, "TABS", strip.read)
    return browser, strip


def test_six_stories_six_tabs_six_reads_six_documents(com, runner, word_docs, site, browser_and_strip, tmp_path):
    browser, strip = browser_and_strip
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    Site.hits.clear()
    started = time.perf_counter()
    first = call(runner, "web.articles_to_docs", count=6)
    found_s = time.perf_counter() - started
    assert first["status"] == DONE and first["ok"], first["summary"]
    data = first["data"]
    assert data["done"] == ["web.links", "web.open", "web.read"]
    assert [l["text"] for l in data["links"]] == TOP6
    assert strip.launches == [[story_url(site, i) for i in range(6)]]  # the exact links, in order, one command
    assert data["tabs_verified"] is True and data["read"] == 6 and "not_read" not in data
    assert [p["headline"] for p in data["pages"]] == TOP6
    assert all(f"story {i}" in p["text"] for i, p in enumerate(data["pages"]))
    assert "Nothing is in Word yet" in first["summary"] and "count 6" in first["summary"]
    assert "6 tabs asked, 6 made" in first["count_check"] and "6 pages read to summarise asked, 6 made" in \
        first["count_check"] and "count_short" not in first
    assert com.running.get(office.WORD) is None  # nothing in Word before the summaries
    # The model writes one summary per page, then the second call.
    docs = [{"title": f"Summary: {p['headline']}", "paragraphs": [{"text": p["text"].split("\n\n")[0][:200]}]}
            for p in data["pages"]]
    t1 = time.perf_counter()
    second = call(runner, "web.articles_to_docs", count=6, documents=docs)
    write_s = time.perf_counter() - t1
    total = time.perf_counter() - started
    assert second["status"] == DONE and second["verified"] is True, second["summary"]
    made = second["data"]
    assert made["asked"] == 6 and made["made"] == 6 and len(made["paths"]) == 6
    assert all(Path(p).is_file() for p in made["paths"])
    assert [Path(p).parent for p in made["paths"]] == [tmp_path / "Documents" / "Voxling"] * 6
    assert "Checked: all 6 documents asked for exist, each read back." in second["summary"]
    assert second["count_check"] == "6 Word documents asked, 6 made: that count is complete."
    assert com.running.get(office.WORD) is None  # each is written as its file: Word is not started for them
    assert len(strip.launches) == 1  # the second call opened nothing
    print(f"\n[timing] 6 stories: web.links + web.open + web.read {found_s:.2f} s; office.word_many of 6 "
          f"(fake Word) {write_s:.2f} s; together {total:.2f} s")
    assert total < 15.0


def test_continue_after_a_stop_uses_the_stories_found_before_not_the_story_in_front(
        com, runner, word_docs, site, browser_and_strip):
    browser, strip = browser_and_strip
    runner.drafts = DraftTracker(REQUEST)
    first = call(runner, "web.articles_to_docs", count=6)
    assert first["ok"] and browser.reads == 1
    # A story's tab is in front now ("continue" in a new request).
    browser.tabs.append({"name": TOP6[5], "url": story_url(site, 5), "rows": [
        ("Related: a different story that is not on the front page at all", f"{site}/news/story-9-other.html",
         (0, 900, 500, 920), False)]})
    browser.front = 1
    runner.drafts = DraftTracker("continue")
    again = call(runner, "web.articles_to_docs", count=6)
    assert again["ok"] and browser.reads == 1  # no second read of the links
    assert [l["text"] for l in again["data"]["links"]] == TOP6
    assert again["data"]["done"][0] == "web.links" and len(strip.launches) == 1  # web.open: all still open


def test_a_story_that_cannot_be_read_is_named_and_the_count_says_five_of_six(
        com, runner, word_docs, site, monkeypatch, browser_and_strip):
    browser, strip = browser_and_strip
    rows = browser.tabs[0]["rows"]
    browser.tabs[0]["rows"] = [(t, f"{site}/news/gone-for-good-story-99.html" if u == story_url(site, 3) else u, r, o)
                               for t, u, r, o in rows]
    runner.drafts = DraftTracker(REQUEST + " Save them in my Voxling folder.")
    first = call(runner, "web.articles_to_docs", count=6)
    assert first["ok"] and first["data"]["read"] == 5
    assert first["data"]["not_read"][0]["headline"] == TOP6[3]
    assert f'"{TOP6[3]}"' in first["summary"] and "by headline" in first["summary"]
    assert first["count_short"] is True and "6 pages read to summarise asked, 5 made" in first["count_check"]
    docs = [{"title": f"Summary: {p['headline']}", "paragraphs": [{"text": "A summary."}]} for p in
            first["data"]["pages"]]
    second = call(runner, "web.articles_to_docs", count=6, documents=docs)
    assert second["ok"] and second["verified"] is False and second["data"]["missing"] == 1
    assert "6 documents were asked for and 5 exist: 1 is missing" in second["summary"]
    assert TOP6[3] in second["summary"] and second["count_short"] is True


def test_the_save_place_is_asked_once_then_the_documents_are_made(com, runner, word_docs, site, browser_and_strip):
    runner.drafts = DraftTracker(REQUEST)
    first = call(runner, "web.articles_to_docs", count=6)
    docs = [{"title": f"Summary {i}", "paragraphs": [{"text": "x"}]} for i in range(6)]
    asking = call(runner, "web.articles_to_docs", count=6, documents=docs)
    assert asking["status"] == ASKING and asking["data"]["needs_place"] is True, asking
    assert "call web.articles_to_docs again with the same arguments" in asking["summary"]
    assert runner.drafts.save.hear("your Voxling folder")
    done = call(runner, "web.articles_to_docs", count=6, documents=docs)
    assert done["status"] == DONE and done["data"]["made"] == 6


def test_no_stories_stops_before_opening_anything(runner, site, monkeypatch):
    browser = FakeBrowser([{"name": "Empty", "url": f"{site}/empty", "rows": [
        ("Home", f"{site}/", (0, 0, 40, 20), False)]}])
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "LAUNCH_TABS", lambda b, links: pytest.fail("nothing to open"))
    runner.drafts = DraftTracker(REQUEST)
    out = call(runner, "web.articles_to_docs", count=6)
    assert not out["ok"] and out["data"]["failed_step"] == "web.links"
    assert "Never make up an article's address" in out["summary"]


# =========================================================================== the catalogue and the prompts


def test_the_catalogue_lists_both_and_nothing_else_was_shortened():
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) <= CATALOGUE_BUDGET
    new = [l for l in text.splitlines() if l.startswith(("web.links(", "web.articles_to_docs("))]
    assert len(new) == 2
    # raised by exactly the new lines (and later by the summary and language arguments of two whole-job skills,
    # + 3: web.search's line with open, tests/test_web_search_results.py;
    # + 4: office.excel_chart's series and separate, tests/test_separate_charts.py;
    # + 69: office.calendar_event's line, tests/test_calendar_events.py;
    # + 60: office.word_rewrite's line, tests/test_word_rewrite.py;
    # + 75: office.calendar_check's line, tests/test_calendar_events.py;
    # + 11: images.generate's for_deck, tests/test_deck_pictures.py;
    # + 64: web.pick's line, tests/test_web_navigation.py;
    # + 190: the lines of web.scroll, web.press and web.type, tests/test_web_act.py)
    later = 2 * len(", summary?, language?") + 3 + 4 + 69 + 60 + 75 + len(", for_deck?") + 64 + 190
    # (web.press and web.type have their room only while they are switched on: voxling/core/features.py)
    from voxling.skills.runner import CATALOGUE_BUDGET_ALL

    assert CATALOGUE_BUDGET_ALL == 7_408 + later + sum(len(l.encode()) + 1 for l in new)
    without = catalogue({k: v for k, v in registry.items() if k not in ("web.links", "web.articles_to_docs")},
                        budget=7_408 + later)
    assert [l for l in text.splitlines() if l not in new] == without.splitlines()


def test_the_new_skills_are_read_only_and_strict():
    for name in ("web.links", "web.articles_to_docs"):
        skill = REGISTRY[name]
        assert skill.read_only and skill.params["additionalProperties"] is False
        assert skill.risk({}, SkillContext(settings=None)).level == "safe"
        assert skill.describe({}).endswith(".")


@pytest.mark.parametrize("which", ["planner", "live"])
def test_both_prompts_say_never_guess_an_address(which):
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt

    text = (prompt.system_prompt("background", "pixels", "", skills="x") if which == "planner"
            else live_prompt.system_instruction("background", skills="x"))
    flat = " ".join(text.split())
    if which == "live":
        # The live instruction keeps a short rule; the full one comes with the web topic (brain.live.topics).
        from voxling.brain.live import topics

        assert "Never make up or guess a page's or an article's address" in flat
        assert "web.articles_to_docs" in flat and "web.links" in flat
        flat = " ".join(topics.RULES["web"].split())
        assert "get their addresses with web.links first (kind articles, count)" in flat
    else:
        assert ("get their addresses with web.links first (kind articles, count): never make up or guess an "
                "article's address") in flat
    assert "web.articles_to_docs with count" in flat
    assert ("open it with web.open and call web.read again with the same urls, then tell the user which ones failed, by "
            "headline") in flat
    assert "count_check" in flat and "never say all of them are done" in flat


def test_only_a_page_that_only_sends_the_browser_on_is_followed():
    go = web_read.onward
    assert go('<meta http-equiv="refresh" content="0;url=/news/x.html">', "http://a.example/go") == \
        "http://a.example/news/x.html"
    assert go('<html><script>window.location.replace("https://b.example/story-1");</script></html>',
              "https://a.example/go") == "https://b.example/story-1"
    assert go('<script>if (x) { window.location.href = "https://b.example/feed" }</script>', "https://a.example/") == ""
    assert go('<meta http-equiv="refresh" content="300;url=/x">', "https://a.example/") == ""  # a page that reloads
    big = "<p>x</p>" * 10_000 + '<script>location.replace("https://b.example/y")</script>'
    assert go(big, "https://a.example/") == ""


def test_a_public_page_never_refreshes_onward_to_this_pc(monkeypatch):
    calls: list[tuple[str, frozenset]] = []

    def fetch(client, url, *, local_ok=()):
        calls.append((url, frozenset(local_ok)))
        if len(calls) == 1:
            return url, "text/html", '<meta http-equiv="refresh" content="0;url=http://192.168.1.1/admin">'
        raise web_read.FetchFailed(web_read.LOCAL_REDIRECT, fallback=False)

    monkeypatch.setattr(web_read, "fetch", fetch)
    allowed = frozenset({"192.168.1.1"})  # even a local host the user named: never reached from a public page
    with pytest.raises(web_read.FetchFailed):
        web_read._fetch_page(None, "https://public.example/go", local_ok=allowed)
    assert calls == [("https://public.example/go", allowed), ("http://192.168.1.1/admin", frozenset())]
