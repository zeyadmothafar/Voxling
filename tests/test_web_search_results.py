"""web.search returns its results and can open the best one; web.read reads one section and can scroll to it.

On 21 Dec 2026 "open the Wikipedia page for the Roman Empire, scroll down to the section about its fall and tell me
what it says" stalled: web.search returned only the search address, the model may not guess an address, so it never
opened the article. These tests use saved result pages shaped like Google's and Bing's, a Wikipedia-shaped article,
a browser faked through UI Automation (``tests.test_web_links.FakeBrowser``) and a faked fetch: no real browser, site
or network.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_web_links import FakeBrowser, _show
from voxling.skills import web, web_links, web_read, web_results
from voxling.skills.base import REGISTRY, SkillContext
from voxling.skills.runner import check_args

FIXTURES = Path(__file__).parent / "fixtures"
GOOGLE = "https://www.google.com/search?q=Roman+Empire+Wikipedia"
BING = "https://www.bing.com/search?q=Roman+Empire+Wikipedia"
ARTICLE = "https://en.wikipedia.org/wiki/Roman_Empire"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def rows_of(html: str, base: str) -> list[tuple]:
    """A page's links as UI Automation gives them (name, address, box, offscreen): the browser names a link by all
    the words inside it, as ``html_links`` joins them."""
    return [(l.text, l.url, (100, 200 + 30 * i, 700, 220 + 30 * i), False)
            for i, l in enumerate(web_links.html_links(html, base))]


def run(name: str, args: dict[str, Any], ctx: SkillContext | None = None):
    skill = REGISTRY[name]
    args = skill.normalize(dict(args)) if getattr(skill, "normalize", None) else dict(args)
    return asyncio.run(skill.run(args, ctx or SkillContext(settings=SimpleNamespace())))


class Browser(FakeBrowser):
    """FakeBrowser that opens what Voxling launches as a new tab in front, and knows a page's headings."""

    def __init__(self, pages: dict[str, dict[str, Any]], tabs: list[dict[str, Any]] | None = None) -> None:
        super().__init__(tabs or [{"name": "New Tab", "url": "chrome://newtab/", "rows": []}])
        self.pages = pages  # address -> {"name", "url" (where it lands), "rows", "text", "headings"}
        self.scrolled: list[str] = []
        self.launched: list[str] = []

    def launch(self, url: str) -> tuple[bool, str]:
        self.launched.append(url)
        page = self.pages.get(url, {"name": "Untitled", "url": url, "rows": []})
        self.tabs.append({"url": url, **page})
        self.front = len(self.tabs) - 1
        return True, "Opened"

    def document_headings(self, hwnd: int, limit: int = 300) -> list[tuple[str, int]]:
        return list(self.tabs[self.front].get("headings") or [])

    def scroll_to_heading(self, hwnd: int, text: str) -> bool:
        if text in [h for h, _ in self.tabs[self.front].get("headings") or []]:
            self.scrolled.append(text)
            return True
        return False


@pytest.fixture
def browser(monkeypatch) -> Browser:
    google_rows = rows_of(fixture("serp_google.html"), GOOGLE)
    b = Browser({GOOGLE: {"name": "Roman Empire Wikipedia - Google Search", "rows": google_rows}})
    _show(monkeypatch, b)
    monkeypatch.setattr(web, "OPENER", b.launch)
    monkeypatch.setattr(web_results, "READ", web_results._read_results)  # the real reading, on the fake browser
    return b


# =========================================================================== which links are results


def test_google_results_in_order_with_real_addresses_and_clean_titles():
    links = web_links.html_links(fixture("serp_google.html"), GOOGLE)
    got = web_results.results_from_links(links, GOOGLE)
    assert [(r["n"], r["title"], r["url"]) for r in got] == [
        (1, "Roman Empire - Wikipedia", ARTICLE),
        (2, "Fall of the Western Roman Empire", "https://en.wikipedia.org/wiki/Fall_of_the_Western_Roman_Empire"),
        (3, "Roman Empire | Definition, History, Time Period, & Map | Britannica",
         "https://www.britannica.com/place/Roman-Empire"),
        (4, "Roman Empire: Rise & Fall, Map & Timeline", "https://www.history.com/topics/ancient-rome/roman-empire"),
        (5, "The Roman Empire, explained", "https://www.nationalgeographic.com/history/article/roman-empire"),
        (6, "The Roman Empire in 20 minutes", "https://www.youtube.com/watch?v=abc123XYZ00"),
    ]
    hosts = {r["host"] for r in got}
    # Never Google's own pages, its translate link, its advert's click tracker or the advertiser behind it.
    assert not any("google" in h for h in hosts) and "history-tours.example.com" not in hosts
    assert all(r["url"].startswith("https://") for r in got)


def test_bing_results_through_its_click_tracker_with_the_title_not_the_site_line():
    links = web_links.html_links(fixture("serp_bing.html"), BING)
    got = web_results.results_from_links(links, BING)
    assert [(r["title"], r["url"]) for r in got] == [
        ("Roman Empire", ARTICLE),
        ("Roman Empire - World History Encyclopedia", "https://www.worldhistory.org/Roman_Empire/"),
        ("Roman Empire", "https://www.britannica.com/place/Roman-Empire"),
    ]  # the advert (bing.com/aclk), Bing's menus and Microsoft's privacy and terms pages are left out


def test_redirect_links_of_every_engine_lead_to_the_page():
    assert web_links.unwrap("https://www.google.com/url?q=https://example.org/a&sa=U") == "https://example.org/a"
    assert web_links.unwrap("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fb&rut=x") == \
        "https://example.org/b"
    assert web_links.unwrap("https://www.bing.com/ck/a?!&&p=1&u=a1aHR0cHM6Ly9leGFtcGxlLm9yZy9j&ntb=1") == \
        "https://example.org/c"
    assert web_links.unwrap("https://www.bing.com/ck/a?p=1&u=a1%%%") == "https://www.bing.com/ck/a?p=1&u=a1%%%"


def test_another_site_of_the_engine_is_a_result_and_its_own_pages_are_not():
    own = web_results._engine_own
    assert own("www.google.com", "www.google.com") and own("accounts.google.com", "www.google.com")
    assert own("www.google.com.sa", "www.google.com") and own("policies.google.com", "www.google.com")
    assert not own("drive.google.com", "www.google.com")  # "open Google Drive" must still find it
    assert own("go.microsoft.com", "www.bing.com") and not own("support.microsoft.com", "www.bing.com")
    assert not own("en.wikipedia.org", "www.google.com")


def test_a_search_within_one_website_keeps_only_that_site():
    links = web_links.html_links(fixture("serp_google.html"), GOOGLE)
    got = web_results.results_from_links(links, GOOGLE, domain="britannica.com")
    assert [r["host"] for r in got] == ["britannica.com"]


def test_a_sites_own_search_page_keeps_its_result_pages():
    base = "https://en.wikipedia.org/w/index.php?search=mercury"
    links = [web_links.Link("Main page", "https://en.wikipedia.org/wiki/Main_Page", order=0),
             web_links.Link("Random article", "https://en.wikipedia.org/wiki/Special:Random", order=1),
             web_links.Link("Mercury (planet)", "https://en.wikipedia.org/wiki/Mercury_(planet)", order=2),
             web_links.Link("Mercury (element)", "https://en.wikipedia.org/wiki/Mercury_(element)", order=3),
             web_links.Link("Privacy policy", "https://foundation.wikimedia.org/wiki/Privacy_policy", order=4)]
    got = web_results.results_from_links(links, base, site="wikipedia")
    assert [r["title"] for r in got] == ["Mercury (planet)", "Mercury (element)"]


def test_the_best_match_is_the_site_the_query_names_else_the_first():
    results = [{"n": 1, "title": "A", "url": "https://www.britannica.com/x", "host": "britannica.com"},
               {"n": 2, "title": "B", "url": ARTICLE, "host": "en.wikipedia.org"}]
    assert web_results.best(results, "Roman Empire Wikipedia")["n"] == 2
    assert web_results.best(results, "Roman Empire")["n"] == 1
    assert web_results.best([], "x") is None


# =========================================================================== web.search in the browser


def test_a_search_lists_the_results_the_browser_shows(browser):
    out = run("web.search", {"query": "Roman Empire Wikipedia"})
    assert out.ok and out.verified is True, out.summary
    assert browser.launched == [GOOGLE]  # the search only: nothing else was opened
    results = out.data["results"]
    assert results[0] == {"n": 1, "title": "Roman Empire - Wikipedia", "url": ARTICLE, "host": "en.wikipedia.org"}
    assert len(results) == 6 and out.data["source"] == "browser"
    assert '1. "Roman Empire - Wikipedia" (en.wikipedia.org)' in out.summary
    assert "web.open with its url from data.results" in out.summary and "Never another address" in out.summary
    assert browser.reads >= 2  # read again until the page has finished showing them


def test_open_first_opens_the_best_result_and_returns_its_address(browser):
    search = GOOGLE.replace("+Wikipedia", "")
    browser.pages[search] = {"name": "Roman Empire - Google Search", "rows": browser.pages[GOOGLE]["rows"],
                             "url": search}
    out = run("web.search", {"query": "Roman Empire", "open": "first", "site": "web"})
    assert out.ok, out.summary
    assert browser.launched == [search, ARTICLE]  # the search, then its best result in a new tab
    assert out.data["opened"] == {"title": "Roman Empire - Wikipedia", "url": ARTICLE} and out.data["url"] == ARTICLE
    assert "call web.read now, in this same turn: urls [this address], and section" in out.summary


def test_open_first_never_opens_a_program_download(monkeypatch, browser):
    search = "https://www.google.com/search?q=some+tool"
    rows = [("Some Tool setup some.example https://some.example › setup.exe", "https://some.example/setup.exe",
             (100, 200, 700, 220), False),
            ("Some Tool - official site some.example", "https://some.example/", (100, 260, 700, 280), False)]
    browser.pages[search] = {"name": "some tool - Google Search", "rows": rows}
    out = run("web.search", {"query": "some tool", "open": "first"})
    assert out.ok and browser.launched == [search, "https://some.example/"]
    browser.pages[search]["rows"] = rows[:1]
    only = run("web.search", {"query": "some tool", "open": "first"})
    assert not only.ok and "program downloads, so none was opened" in only.summary
    assert browser.launched[-1] == search  # the setup file was not opened


def test_open_true_or_best_means_first_and_x_wikipedia_is_a_wikipedia_search():
    norm = REGISTRY["web.search"].normalize
    assert norm({"query": "x", "open": True})["open"] == "first"
    assert norm({"query": "x", "open": "best"})["open"] == "first"
    assert "open" not in norm({"query": "x", "open": False})
    assert norm({"query": "Roman Empire Wikipedia", "open": True}) == \
        {"query": "Roman Empire", "open": "first", "site": "wikipedia"}
    assert norm({"query": "the Wikipedia page for the Roman Empire", "open": "first"})["query"] == \
        "for the Roman Empire"
    assert norm({"query": "Roman Empire Wikipedia"}) == {"query": "Roman Empire Wikipedia"}  # a plain search stays
    params = REGISTRY["web.search"].params
    assert not check_args(params, {"query": "x", "open": "first"})[1]
    assert check_args(params, {"query": "x", "open": "second"})[1]


def test_results_that_cannot_be_read_are_said_plainly_and_nothing_is_made_up(monkeypatch, browser):
    monkeypatch.setattr(web_results, "WAIT_S", 0.0)
    search = "https://www.google.com/search?q=fall+of+rome"
    browser.pages[search] = {"name": "fall of rome - Google Search", "rows": []}  # a consent page, a CAPTCHA
    out = run("web.search", {"query": "fall of rome"})
    assert out.ok and out.data["results"] == [] and out.data["results_read"] is False
    assert "could not read its results" in out.summary and "Never make up an address" in out.summary
    opened = run("web.search", {"query": "fall of rome", "open": "first"})
    assert not opened.ok and opened.error == web.NO_RESULTS_TO_OPEN and "Nothing else was opened" in opened.summary
    assert browser.launched == [search, search]  # the searches only: no page was guessed


def test_no_browser_window_to_read(monkeypatch, browser):
    monkeypatch.setattr(web_read, "WINDOWS", lambda: [])
    out = run("web.search", {"query": "Roman Empire Wikipedia"})
    assert out.ok and out.data["results"] == [] and web_results.NO_BROWSER in out.summary


def test_a_tab_that_still_shows_another_search_is_not_read(monkeypatch, browser):
    monkeypatch.setattr(web_results, "WAIT_S", 0.0)
    browser.pages[GOOGLE]["url"] = "https://www.google.com/search?q=something+else"
    out = run("web.search", {"query": "Roman Empire Wikipedia"})
    assert out.data["results"] == [] and web_results.NOT_SHOWN in out.summary


def test_pictures_and_maps_have_no_list():
    found = web_results._read_results("https://www.google.com/maps/search/?api=1&query=x", "maps", "", "")
    assert found.results == [] and found.why == web_results.NOT_A_LIST


# =========================================================================== Wikipedia


def test_open_the_wikipedia_page_for_x_opens_the_article_wikipedia_confirmed(monkeypatch, browser):
    asked = []

    def article(query, lang):
        asked.append((query, lang))
        return web_results.Article(ARTICLE, "Roman Empire")

    monkeypatch.setattr(web_results, "ARTICLE", article)
    out = run("web.search", {"query": "Roman Empire", "site": "wikipedia", "open": "first"})
    assert out.ok and asked == [("Roman Empire", "en")]
    assert browser.launched == [ARTICLE]  # the article itself, no search page
    assert out.data["opened"]["url"] == ARTICLE and out.data["source"] == "wikipedia"
    assert out.summary.startswith('Wikipedia has the page; opened "Roman Empire" (https://en.wikipedia.org/wiki/')


def test_a_missing_wikipedia_page_falls_back_to_its_search_and_opens_the_best_result(monkeypatch, browser):
    monkeypatch.setattr(web_results, "ARTICLE",
                        lambda q, lang: web_results.Article(missing=True, why=web_read.NOT_FOUND))
    search = "https://en.wikipedia.org/w/index.php?search=Roman+Empyre"
    rows = [("Main page", "https://en.wikipedia.org/wiki/Main_Page", (10, 10, 90, 30), False),
            ("Roman Empire", ARTICLE, (100, 300, 400, 320), False),
            ("Holy Roman Empire", "https://en.wikipedia.org/wiki/Holy_Roman_Empire", (100, 360, 400, 380), False)]
    browser.pages[search] = {"name": "Search results for Roman Empyre - Wikipedia",
                             "url": "https://en.wikipedia.org/w/index.php?search=Roman+Empyre&title=Special%3ASearch",
                             "rows": rows}
    out = run("web.search", {"query": "Roman Empyre", "site": "wikipedia", "open": "first"})
    assert out.ok, out.summary
    assert browser.launched == [search, ARTICLE] and out.data["no_page_named"] == "Roman Empyre"
    assert out.data["opened"]["url"] == ARTICLE


def test_wikipedia_refusing_a_check_opens_its_search_which_goes_straight_to_the_article(monkeypatch, browser):
    monkeypatch.setattr(web_results, "ARTICLE", lambda q, lang: web_results.Article(why=web_read.BUSY))
    search = "https://en.wikipedia.org/w/index.php?search=Roman+Empire"
    browser.pages[search] = {"name": "Roman Empire - Wikipedia", "url": ARTICLE, "rows": [("History", ARTICLE +
                                                                                            "#History", (0, 0, 9, 9),
                                                                                            False)]}
    out = run("web.search", {"query": "Roman Empire", "site": "wikipedia", "open": "first"})
    assert out.ok and out.verified is True, out.summary
    assert browser.launched == [search]  # opened once: the search went to the article
    assert out.data["opened"] == {"title": "Roman Empire", "url": ARTICLE}
    assert "went straight to the page" in out.summary


def test_an_article_left_in_front_before_the_search_is_not_taken_for_its_result(monkeypatch):
    shows = web_results._shows_search
    search = "https://en.wikipedia.org/w/index.php?search=Roman+Empire"
    assert shows(ARTICLE, search)
    assert not shows("https://en.wikipedia.org/wiki/Bread", search)
    assert not shows(ARTICLE, GOOGLE)


class _Fetch:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers, self.asked = answers, []

    def __call__(self, client, url, *, local_ok=()):
        self.asked.append(url)
        answer = self.answers.get(url)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            raise web_read.FetchFailed(web_read.NOT_FOUND, 404, fallback=False)
        return answer


def test_a_wikipedia_article_exists_when_wikipedia_serves_it_under_its_real_address(monkeypatch):
    fetch = _Fetch({"https://en.wikipedia.org/wiki/Roman_empire": (
        "https://en.wikipedia.org/wiki/Roman_empire", "text/html", fixture("wiki_article.html"))})
    monkeypatch.setattr(web_read, "fetch", fetch)
    found = web_results._fetch_article("roman empire", "en")
    assert (found.url, found.title, found.disambiguation) == (ARTICLE, "Roman Empire", False)
    # The page is kept a moment: web.read of it straight after does not ask Wikipedia again.
    assert web_read._recent(ARTICLE)[0] == ARTICLE
    missing = web_results._fetch_article("Roman Empyre", "en")
    assert missing.missing and not missing.url
    monkeypatch.setattr(web_read, "fetch", _Fetch({"https://en.wikipedia.org/wiki/X": web_read.FetchFailed(
        web_read.BUSY, 429)}))
    busy = web_results._fetch_article("x", "en")
    assert not busy.url and not busy.missing and busy.why == web_read.BUSY


def test_a_disambiguation_page_is_said(monkeypatch):
    html = fixture("wiki_article.html").replace("<body", '<body><div id="disambigbox"></div', 1)
    monkeypatch.setattr(web_read, "fetch", _Fetch({"https://en.wikipedia.org/wiki/Mercury": (
        "https://en.wikipedia.org/wiki/Mercury", "text/html", html.replace("Roman_Empire\">", "Mercury\">"))}))
    assert web_results._fetch_article("mercury", "en").disambiguation
    # A real article links to its disambiguation page ("For other uses, see ..."): that does not make it one.
    article = fixture("wiki_article.html").replace(
        "<p>The Roman Empire was", '<div class="hatnote">For other uses, see <a class="mw-disambig" '
        'href="/wiki/Roman_Empire_(disambiguation)">Roman Empire (disambiguation)</a>.</div><p>The Roman Empire was', 1)
    monkeypatch.setattr(web_read, "fetch", _Fetch({"https://en.wikipedia.org/wiki/Roman_Empire": (
        ARTICLE, "text/html", article)}))
    assert not web_results._fetch_article("Roman Empire", "en").disambiguation


def test_article_addresses():
    assert web_results.article_address("roman empire") == "https://en.wikipedia.org/wiki/Roman_empire"
    assert web_results.article_address("Fall of Rome (book)") == "https://en.wikipedia.org/wiki/Fall_of_Rome_(book)"
    assert web_results.wikipedia_lang("الإمبراطورية الرومانية") == "ar" and web_results.wikipedia_lang("Rome") == "en"
    url = web_results.article_address("الإمبراطورية الرومانية", "ar")
    assert urlsplit(url).hostname == "ar.wikipedia.org" and url.startswith("https://ar.wikipedia.org/wiki/%D8")


def test_private_mode_still_sends_nothing(monkeypatch):
    from voxling.core import private

    monkeypatch.setattr(private, "local_only", lambda: True)
    out = run("web.search", {"query": "Roman Empire", "site": "wikipedia", "open": "first"})
    assert not out.ok


# =========================================================================== web.read: one section


def test_the_section_under_the_heading_the_user_named():
    html = fixture("wiki_article.html")
    for wanted in ("fall", "the section about its fall", "Fall of the Western Roman Empire", "FALL"):
        part = web_read.section_of(html, wanted)
        assert part.heading == "Fall in the West and survival in the East", wanted
    part = web_read.section_of(html, "fall")
    assert part.text.startswith("The western provinces broke apart during the fifth century")
    assert "The eastern empire" in part.text and "until the city fell to an Ottoman army in 1453" in part.text
    assert "[2]" not in part.text and "[edit]" not in part.text and "edit" not in part.text.split()
    assert "At its largest" not in part.text  # the next section of the same level is not in it
    assert "Civil wars ended the Republic" not in part.text
    assert web_read.section_of(html, "history").text.startswith("Transition from Republic to Empire")


def test_no_such_section_gives_the_headings_instead():
    part = web_read.section_of(fixture("wiki_article.html"), "economy")
    assert part.heading == "" and part.text == ""
    assert part.headings == ["Roman Empire", "History", "Transition from Republic to Empire",
                             "Fall in the West and survival in the East", "The eastern empire", "Geography"]


def test_web_read_section_answers_from_the_page(monkeypatch):
    fetch = _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))})
    monkeypatch.setattr(web_read, "fetch", fetch)
    out = run("web.read", {"urls": [ARTICLE], "section": "fall"})
    assert out.ok and out.read_only, out.summary
    page = out.data["pages"][0]
    assert page["section"] == "Fall in the West and survival in the East" and page["via"] == "web"
    assert page["text"].startswith("The western provinces") and page["title"] == "Roman Empire"
    assert "hold only the text under that heading" in out.summary and "scrolled" not in out.data
    assert REGISTRY["web.read"].describe({"urls": [ARTICLE], "section": "fall"}) == \
        'Read 1 web page (the section "fall"): en.wikipedia.org/wiki/Roman_Empire.'


def test_web_read_uses_the_copy_web_search_just_fetched(monkeypatch):
    web_read.remember_page("https://en.wikipedia.org/wiki/Roman_empire", ARTICLE, "text/html",
                           fixture("wiki_article.html"))
    monkeypatch.setattr(web_read, "fetch", lambda *a, **k: pytest.fail("Wikipedia was asked again"))
    out = run("web.read", {"urls": [ARTICLE], "section": "fall"})
    assert out.ok and out.data["pages"][0]["section"].startswith("Fall in the West")


def test_web_read_section_that_is_not_there_lists_the_sections(monkeypatch):
    monkeypatch.setattr(web_read, "fetch", _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))}))
    out = run("web.read", {"urls": [ARTICLE], "section": "economy"})
    assert not out.ok and out.error == web_read.NO_SECTION
    assert 'no section about "economy"' in out.summary
    assert "Its sections: Roman Empire; History; Transition from Republic to Empire;" in out.summary
    assert "never answer from memory" in out.summary
    assert out.data["pages"][0]["sections"][3] == "Fall in the West and survival in the East"


def test_a_missing_page_is_not_found(monkeypatch):
    monkeypatch.setattr(web_read, "fetch", _Fetch({}))
    out = run("web.read", {"urls": ["https://en.wikipedia.org/wiki/Roman_Empyre"], "section": "fall"})
    assert not out.ok and out.data["pages"][0]["why"] == web_read.NOT_FOUND


BROWSER_TEXT = """Roman Empire
Contents
History
Fall in the West and survival in the East
Geography
Roman Empire
From Wikipedia, the free encyclopedia
The Roman Empire was the state ruled by emperors from Rome after the end of the Republic.
History
[edit]
Transition from Republic to Empire
Civil wars ended the Republic, and the first emperor took power with the support of the army.
Fall in the West and survival in the East
[edit]
The western provinces broke apart during the fifth century, as the army could no longer hold the frontiers.[2]
Most historians date the end of the western empire to 476.
Geography
At its largest the empire reached from Britain to Egypt.
"""
HEADINGS = [("Roman Empire", 1), ("History", 2), ("Transition from Republic to Empire", 3),
            ("Fall in the West and survival in the East", 3), ("Geography", 2)]


def test_a_section_from_the_browser_skips_the_table_of_contents():
    part = web_read.section_in_text(BROWSER_TEXT, HEADINGS, "fall")
    assert part.heading == "Fall in the West and survival in the East"
    assert part.text == ("The western provinces broke apart during the fifth century, as the army could no longer "
                         "hold the frontiers.\n\nMost historians date the end of the western empire to 476.")
    assert web_read.section_in_text(BROWSER_TEXT, HEADINGS, "economy").headings[-1] == "Geography"


def test_a_page_wikipedia_will_not_serve_is_read_from_its_open_tab_by_section(monkeypatch):
    monkeypatch.setattr(web_read, "fetch", _Fetch({ARTICLE: web_read.FetchFailed(web_read.BUSY, 429)}))
    b = Browser({}, tabs=[{"name": "Roman Empire - Wikipedia", "url": ARTICLE, "rows": [], "text": BROWSER_TEXT,
                           "headings": HEADINGS}])
    _show(monkeypatch, b)
    out = run("web.read", {"urls": [ARTICLE], "section": "fall", "scroll": True})
    assert out.ok, out.summary
    page = out.data["pages"][0]
    assert page["via"] == "browser" and page["section"] == "Fall in the West and survival in the East"
    assert page["text"].startswith("The western provinces broke apart")
    assert out.data["scrolled"] is True and b.scrolled == ["Fall in the West and survival in the East"]
    assert 'tab now shows the heading "Fall in the West and survival in the East"' in out.summary


def test_scroll_only_when_asked_and_only_the_tab_in_front(monkeypatch):
    monkeypatch.setattr(web_read, "fetch", _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))}))
    b = Browser({}, tabs=[{"name": "Roman Empire - Wikipedia", "url": ARTICLE, "rows": [], "headings": HEADINGS}])
    _show(monkeypatch, b)
    out = run("web.read", {"urls": [ARTICLE], "section": "fall"})
    assert out.ok and "scrolled" not in out.data and b.scrolled == []
    scrolled = run("web.read", {"urls": [ARTICLE], "section": "fall", "scroll": True})
    assert scrolled.data["scrolled"] is True and b.scrolled == ["Fall in the West and survival in the East"]
    # Another page in front: never brought forward, never scrolled; the answer still comes from the text.
    b.tabs.append({"name": "Mail", "url": "https://example.org/inbox", "rows": []})
    b.front = 1
    behind = run("web.read", {"urls": [ARTICLE], "section": "fall", "scroll": True})
    assert behind.ok and behind.data["scrolled"] is False and b.front == 1
    assert "not the tab in front" in behind.data["not_scrolled"] and "answer from the text" in behind.summary


# =========================================================================== the whole request, one call each


def test_open_the_wikipedia_page_then_read_and_show_the_section(monkeypatch, browser):
    """The user's request: web.search (open first) opens the real article, web.read reads its section and scrolls."""
    fetch = _Fetch({"https://en.wikipedia.org/wiki/Roman_Empire": (ARTICLE, "text/html", fixture("wiki_article.html"))})
    monkeypatch.setattr(web_read, "fetch", fetch)
    monkeypatch.setattr(web_results, "ARTICLE", web_results._fetch_article)
    browser.pages[ARTICLE] = {"name": "Roman Empire - Wikipedia", "headings": HEADINGS, "rows": []}
    args = REGISTRY["web.search"].normalize({"query": "Roman Empire Wikipedia", "open": True})
    found = run("web.search", args)
    assert found.ok and browser.launched == [ARTICLE]
    url = found.data["opened"]["url"]
    read = run("web.read", {"urls": [url], "section": "fall", "scroll": True})
    assert read.ok and read.data["pages"][0]["text"].startswith("The western provinces broke apart")
    assert read.data["scrolled"] is True and fetch.asked == ["https://en.wikipedia.org/wiki/Roman_Empire"]


def test_one_call_opens_the_page_reads_its_section_and_scrolls_there(monkeypatch, browser):
    """Live tends to end its turn right after a page opens (probe, 21 Dec): with section the search reads it too."""
    fetch = _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))})
    monkeypatch.setattr(web_read, "fetch", fetch)
    monkeypatch.setattr(web_results, "ARTICLE", web_results._fetch_article)
    browser.pages[ARTICLE] = {"name": "Roman Empire - Wikipedia", "headings": HEADINGS, "rows": []}
    args = {"query": "Roman Empire", "site": "wikipedia", "section": "fall", "scroll": True}
    assert REGISTRY["web.search"].normalize(dict(args))["open"] == "first"  # a section to read: open it
    assert REGISTRY["web.search"].describe({**args, "open": "first"}) == \
        'Search Wikipedia for "Roman Empire" and open the best result (its section "fall").'
    out = run("web.search", args)
    assert out.ok and browser.launched == [ARTICLE], out.summary
    page = out.data["page"]
    assert page["section"] == "Fall in the West and survival in the East" and page["scrolled"] is True
    assert page["text"].startswith("The western provinces broke apart during the fifth century")
    assert 'Its section "Fall in the West and survival in the East" is in data.page.text' in out.summary
    assert "now shows that heading" in out.summary and fetch.asked == [ARTICLE]  # fetched once, read from that copy
    assert browser.scrolled == ["Fall in the West and survival in the East"]


def test_one_call_on_the_web_and_a_section_that_is_not_there(monkeypatch, browser):
    monkeypatch.setattr(web_read, "fetch", _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))}))
    search = GOOGLE.replace("+Wikipedia", "")
    browser.pages[search] = {"name": "Roman Empire - Google Search", "rows": browser.pages[GOOGLE]["rows"]}
    out = run("web.search", {"query": "Roman Empire", "open": "first", "site": "web", "section": "economy"})
    assert out.ok and browser.launched == [search, ARTICLE] and "scrolled" not in out.data["page"]
    assert 'It has no section about "economy"; its sections: Roman Empire; History;' in out.summary
    assert "never answer from memory" in out.summary and "text" not in out.data["page"]


def test_a_page_that_shows_late_is_scrolled_once_it_shows(monkeypatch, browser):
    monkeypatch.setattr(web_read, "fetch", _Fetch({ARTICLE: (ARTICLE, "text/html", fixture("wiki_article.html"))}))
    browser.tabs = [{"name": "New Tab", "url": "chrome://newtab/", "rows": []}]
    calls = {"n": 0}
    real = web_read._front_window_showing

    def late(uia, url):
        calls["n"] += 1
        if calls["n"] == 1:  # the tab has not switched to the page yet
            return 0
        browser.tabs.append({"name": "Roman Empire - Wikipedia", "url": ARTICLE, "headings": HEADINGS, "rows": []})
        browser.front = len(browser.tabs) - 1
        return real(uia, url)

    monkeypatch.setattr(web_read, "_front_window_showing", late)
    monkeypatch.setattr(web_read.time, "sleep", lambda s: None)
    page = web_read.read_section(ARTICLE, "fall", scroll=True, wait_s=5.0)
    assert page["scrolled"] is True and browser.scrolled == ["Fall in the West and survival in the East"]
    monkeypatch.setattr(web_read, "_front_window_showing", lambda uia, url: 0)
    gone = web_read.read_section(ARTICLE, "fall", scroll=True, wait_s=0.0)
    assert gone["scrolled"] is False and gone["not_scrolled"] == "the page is not the tab in front in the browser"


# =========================================================================== what the model is told


def test_the_catalogue_shows_open_and_nothing_else_moved():
    import copy

    from voxling.skills.base import load_all
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) == CATALOGUE_BUDGET  # exact
    line = next(l for l in text.splitlines() if l.startswith("web.search("))
    assert line == "web.search(query, open?, …): Search and list the top…"
    before = dict(registry)
    old = copy.copy(registry["web.search"])
    old.summary = ("Search in the user's browser: the web, images, news, YouTube, Google Maps, Wikipedia, Amazon, "
                   "GitHub, Stack Overflow or Reddit, or the web limited to one website (domain).")
    old.params = copy.deepcopy(old.params)
    for name in ("open", "section", "scroll"):
        old.params["properties"].pop(name)
    before["web.search"] = old
    was = catalogue(before, budget=CATALOGUE_BUDGET - 3).splitlines()
    assert [l for l in text.splitlines() if l != line] == [l for l in was if not l.startswith("web.search(")]


@pytest.mark.parametrize("which", ["planner", "live"])
def test_both_prompts_say_search_with_open_and_read_a_section(which):
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt
    from voxling.brain.live import topics

    text = (prompt.system_prompt("background", "pixels", "", skills="x") if which == "planner"
            else live_prompt.system_instruction("background", skills="x"))
    flat = " ".join(text.split())
    assert ("(\"open the Wikipedia page for X\", \"the official site of Y\"): one web.search with open \"first\", "
            "plus section (its heading's words) and scroll true when the user also asked about one part of it; a "
            "plain web.search lists its results' addresses") in flat
    rules = flat if which == "planner" else " ".join(topics.RULES["web"].split())
    assert "web.read with section (its heading's words), and scroll true when the user asked to scroll there" in rules


def test_the_search_url_and_its_query_still_match():
    url, where = web.search_url("Roman Empire", "wikipedia")
    assert parse_qs(urlsplit(url).query)["search"] == ["Roman Empire"] and where == "Wikipedia"
    assert web_results._query_of(url) == "roman empire"
