"""Things on a web page are picked by the page's structure, never by a click on a picture.

On 30 Dec 2026 a spoken demo went wrong four times on web pages:

* "the latest interview with ... on YouTube" opened the advert at the top of the results;
* the summary of that advert failed with "the service is busy", and a later one with "summarize unknown";
* "open the first video" was clicked by picture and hit the browser's own tab, though the page had given its 126
  links in a tenth of a second;
* five news stories ended as four, because one link only forwarded through Google News and could not be read.

Everything here runs on fakes: a browser faked through UI Automation (``Nav``: each tab's page is its links, labels
and landmarks, as ``UIAElements.document_outline`` gives them), a faked YouTube (its own page data), a faked fetch and
a faked video service. No real browser, pointer, site, model or network. Names are made up; addresses are
example.com's, apart from the sites whose own link shapes are what is being told apart.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from tests.test_web_links import _show
from tests.test_web_search_results import Browser, run
from voxling.core.types import Element
from voxling.skills import video, web, web_go, web_links, web_page, web_read, web_results, youtube
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import check_args
from voxling.skills.web_page import ARTICLE, CHANNEL, PAGE, PLAYLIST, PRODUCT, RESULT, SHORT, VIDEO, Want

TODAY = date(2026, 12, 30)
YT = "https://www.youtube.com"
RESULTS = YT + "/results?search_query=sam+lee+interview"


def vid(n: int) -> str:
    return f"vid{n:02d}AAAAAA"[:11]


def watch(n: int, extra: str = "") -> str:
    return f"{YT}/watch?v={vid(n)}{extra}"


# =========================================================================== a page, as the browser gives it


class Outline:
    """Builds a page top to bottom: each card is a block of links and labels; blocks stand 70 px apart, the pieces of
    one block 4 px apart, as on a real results page."""

    def __init__(self, left: int = 100, right: int = 700) -> None:
        self.nodes: list[tuple] = []
        self.y = 100
        self.left, self.right = left, right

    def _row(self, role: str, text: str, url: str = "", height: int = 24, box: tuple | None = None) -> None:
        rect = box or (self.left, self.y, self.right, self.y + height)
        self.nodes.append((role, text, url, rect, False))
        if box is None:
            self.y += height + 4

    def card(self, title: str, url: str, *labels: str, before: tuple[str, ...] = (), also: tuple = ()) -> "Outline":
        for label in before:
            self._row("text", label, height=16)
        self._row("link", title, url)
        for text, address in also:  # other links of the same card (its channel, its thumbnail)
            self._row("link", text, address, height=16)
        for label in labels:
            self._row("text", label, height=16)
        self.y += 70
        return self

    def menu(self, role: str, *links: tuple[str, str]) -> "Outline":
        top = self.y
        for text, url in links:
            self._row("link", text, url, height=18)
        self.nodes.append((role, "", "", (self.left, top, self.right, self.y), False))
        self.y += 70
        return self

    def text(self, words: str) -> "Outline":
        self._row("text", words, height=16)
        self.y += 30
        return self


class Nav(Browser):
    """The fake browser, giving a page's outline too, and its buttons to press without a pointer."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.pressed: list[tuple[str, str]] = []
        self.land: dict[str, str] = {}  # address opened -> the address the tab then shows
        self.outlines = 0

    def launch(self, url: str) -> tuple[bool, str]:
        self.launched.append(url)
        page = dict(self.pages.get(url, {"name": "Untitled", "rows": []}))
        self.tabs.append({"url": self.land.get(url, url), **page})
        self.front = len(self.tabs) - 1
        return True, "Opened"

    def document_outline(self, hwnd: int, limit: int = 5000) -> dict:
        self.outlines += 1
        tab = self.tabs[self.front]
        return {"url": tab["url"], "nodes": list(tab.get("nodes") or [])[:limit]} if tab.get("nodes") else {}

    def page_items(self, hwnd: int, page_only: bool = False, limit: int = 4000) -> Any:
        return SimpleNamespace(items=list(self.tabs[self.front].get("controls") or []))

    def act(self, element: Element, action: str, text: str = "") -> Any:
        if isinstance(element.ref, int):
            return super().act(element, action)
        self.pressed.append((element.name, action))
        return SimpleNamespace(ok=True, via="uia-" + action, detail="", error="")


def show(monkeypatch, nodes: list[tuple], url: str, name: str = "A page", pages: dict | None = None,
         tabs: list[dict] | None = None, **tab: Any) -> Nav:
    first = {"name": name, "url": url, "nodes": nodes, "rows": [], **tab}
    browser = Nav(pages or {}, (tabs or []) + [first])
    browser.front = len(browser.tabs) - 1
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    return browser


def ctx(request: str = "open it") -> SkillContext:
    return SkillContext(settings=SimpleNamespace(), opened_tabs={}, request=request)


def cards_of(nodes: list[tuple], url: str) -> list[web_page.Card]:
    links, marks = web_links._from_outline(nodes)
    return web_page.cards(links, url, marks, today=TODAY)


def youtube_results() -> list[tuple]:
    """A YouTube results page as the browser shows it: an advert on top, a shorts shelf, a channel, a playlist, then
    the videos, each with its channel's link and its age."""
    page = Outline()
    page.menu("banner", ("Home", YT + "/"), ("Sign in", "https://accounts.google.com/ServiceLogin"))
    page.menu("nav", ("Shorts", YT + "/shorts/"), ("Subscriptions", YT + "/feed/subscriptions"))
    page.card("Learn interviewing in 30 days", watch(90), "Sponsored", "Example Academy",
              also=(("Example Academy", YT + "/@exampleacademy"),))
    page.card("Sam Lee in 30 seconds #shorts", YT + "/shorts/" + vid(80))
    page.card("Best moments #shorts", YT + "/shorts/" + vid(81))
    page.card("Sam Lee", YT + "/@samlee", "1.2M subscribers")
    page.card("Sam Lee: every interview", watch(70, "&list=PLexample123"), "Playlist")
    page.card("Sam Lee interview: the long conversation", watch(1), "2 months ago", "410K views",
              also=(("The Long Talk", YT + "/@thelongtalk"),))
    page.card("An evening with Sam Lee (full interview)", watch(2), "3 days ago",
              also=(("City Stage", YT + "/@citystage"),))
    page.card("Sam Lee on writing, interview part 2", watch(3), "1 year ago",
              also=(("Book Hour", YT + "/@bookhour"),))
    page.card("Sam Lee answers questions", watch(4), "5 weeks ago", also=(("Q and A", YT + "/@qanda"),))
    page.menu("footer", ("About", YT + "/about"), ("Terms", YT + "/t/terms"))
    return page.nodes


# =========================================================================== telling a page's parts apart


def test_on_youtube_the_first_video_is_the_first_real_video_not_the_advert_above_it():
    found = cards_of(youtube_results(), RESULTS)
    choice = web_page.choose(found, Want(nth=1, kind=VIDEO), RESULTS)
    assert choice.card.url == watch(1) and choice.n == 1 and choice.of == 4
    assert [c.url for c in choice.listed] == [watch(1), watch(2), watch(3), watch(4)]
    # What it passed over is said: the advert, the two shorts, the channel and the playlist, never the menus.
    passed = {why: sum(1 for _c, w in choice.passed if w == why) for _c, why in choice.passed}
    assert passed == {"advert": 1, "short": 2, "channel": 1, "playlist": 1}
    assert "passed over: 1 advert, 2 shorts, 1 channel, 1 playlist" in choice.why
    advert = next(c for c in found if c.url == watch(90))
    assert advert.kind == VIDEO and advert.ad == 'the page labels it "Sponsored"'


def test_a_videos_own_channel_link_is_part_of_its_card_not_a_channel():
    found = cards_of(youtube_results(), RESULTS)
    by_url = {c.url: c for c in found}
    assert by_url[YT + "/@thelongtalk"].out == "byline" and by_url[YT + "/@samlee"].out == ""
    assert by_url[YT + "/@samlee"].kind == CHANNEL
    assert web_page.choose(found, Want(nth=1, kind=CHANNEL), RESULTS).card.url == YT + "/@samlee"
    assert web_page.choose(found, Want(nth=1, kind=PLAYLIST), RESULTS).card.url == watch(70, "&list=PLexample123")
    assert web_page.choose(found, Want(nth=2, kind=SHORT), RESULTS).card.url == YT + "/shorts/" + vid(81)


def test_latest_is_the_newest_by_the_date_the_page_gives_and_says_that_date():
    found = cards_of(youtube_results(), RESULTS)
    choice = web_page.choose(found, Want(latest=True, kind=VIDEO), RESULTS)
    assert choice.card.url == watch(2) and choice.card.when == "3 days ago" and choice.card.age_days == 3.0
    assert 'the newest of the 4 dated videos on the page ("3 days ago")' in choice.why
    ages = {c.url: c.age_days for c in choice.listed}
    assert ages == {watch(1): pytest.approx(60.8), watch(2): 3.0, watch(3): 365.25, watch(4): 35.0}
    # The advert is never the newest, whatever date stands by it.
    page = Outline().card("Buy now", watch(90), "Sponsored", "1 hour ago").card("A talk", watch(1), "2 days ago")
    assert web_page.choose(cards_of(page.nodes, RESULTS), Want(latest=True), RESULTS).card.url == watch(1)


def test_latest_without_any_date_says_it_is_only_the_first():
    page = Outline().card("A talk", watch(1)).card("Another talk", watch(2))
    choice = web_page.choose(cards_of(page.nodes, RESULTS), Want(latest=True, kind=VIDEO), RESULTS)
    assert choice.card.url == watch(1) and "gives no dates" in choice.why and "not surely the newest" in choice.why


@pytest.mark.parametrize("words, nth, latest, kind, text", [
    ("first", 1, False, "any", ""), ("the first video", 1, False, VIDEO, ""), ("1st", 1, False, "any", ""),
    ("the third video", 3, False, VIDEO, ""), ("third result", 3, False, RESULT, ""), ("3", 3, False, "any", ""),
    ("number 4", 4, False, "any", ""), ("last", -1, False, "any", ""), ("the last one", -1, False, "any", ""),
    ("latest", 0, True, "any", ""), ("the newest article", 0, True, ARTICLE, ""),
    ("the one about the budget", 0, False, "any", "budget"), ("latest video about tax", 0, True, VIDEO, "tax"),
    # Arabic: with and without the article, feminine forms, spoken forms, Arabic-Indic digits.
    ("الأول", 1, False, "any", ""), ("أول فيديو", 1, False, VIDEO, ""), ("الفيديو الأول", 1, False, VIDEO, ""),
    ("الثاني", 2, False, "any", ""), ("التاني", 2, False, "any", ""), ("الثالث", 3, False, "any", ""),
    ("النتيجة الثالثة", 3, False, RESULT, ""), ("٣", 3, False, "any", ""), ("رقم ٥", 5, False, "any", ""),
    ("الفيديو الأخير", -1, False, VIDEO, ""), ("آخر فيديو", 0, True, VIDEO, ""), ("أحدث خبر", 0, True, ARTICLE, ""),
    ("الخبر عن الميزانية", 0, False, ARTICLE, "الميزانيه"),
    # Spanish, French, Dutch.
    ("el segundo vídeo", 2, False, VIDEO, ""), ("la troisième", 3, False, "any", ""), ("de eerste", 1, False, "any", ""),
    ("le dernier article", -1, False, ARTICLE, ""), ("nieuwste", 0, True, "any", ""),
])
def test_which_one_in_the_users_own_words(words, nth, latest, kind, text):
    want = web_page.parse_which(words)
    assert (want.nth, want.latest, want.kind, want.text) == (nth, latest, kind, text)


@pytest.mark.parametrize("which, url", [("third", watch(3)), ("الثالث", watch(3)), ("last", watch(4)),
                                        ("٢", watch(2)), ("the one about writing", watch(3))])
def test_ordinals_count_only_real_videos(which, url):
    found = cards_of(youtube_results(), RESULTS)
    assert web_page.choose(found, web_page.want_from({"which": which, "kind": VIDEO}), RESULTS).card.url == url


def test_asking_past_the_end_or_for_what_is_not_there_picks_nothing():
    found = cards_of(youtube_results(), RESULTS)
    none = web_page.choose(found, Want(nth=9, kind=VIDEO), RESULTS)
    assert none.card is None and "only 4 videos" in none.why and "no number 9" in none.why
    missing = web_page.choose(found, Want(text="quarterly earnings", kind=VIDEO), RESULTS)
    assert missing.card is None and 'no video on the page is about "quarterly earnings"' in missing.why


@pytest.mark.parametrize("label, ad", [
    ("Sponsored", True), ("Ad", True), ("Ad ·", True), ("Promoted", True), ("إعلان", True), ("مُموَّل", True),
    ("Anuncio", True), ("Sponsorisé", True), ("Gesponsord", True), ("Anzeige", True), ("Advertisement", True),
    ("Advanced", False), ("Add to cart", False), ("Adele", False), ("3 days ago", False), ("New", False),
    ("Sponsored by nobody at all, a long sentence", False),
])
def test_a_label_that_says_advert_in_five_languages(label, ad):
    assert web_page.says_ad(label) is ad


@pytest.mark.parametrize("url, ad", [
    ("https://www.googleadservices.com/pagead/aclk?sa=L&adurl=https://shop.example.com/", True),
    ("https://www.google.com/aclk?sa=l&adurl=https://shop.example.com/kettle", True),
    ("https://ad.doubleclick.net/ddm/clk/1;2;3", True),
    ("https://shop.example.com/sspa/click?url=%2Fkettle", True),
    ("https://shop.example.com/product/kettle-1001?sp_atk=abc", True),
    ("https://shop.example.com/product/kettle-1001", False),
    ("https://daily.example.com/world/a-story-about-adverts-and-their-makers-2026", False),
])
def test_an_address_through_an_advert_server_is_an_advert(url, ad):
    assert web_page.ad_address(url) is ad


def google_results() -> tuple[list[tuple], str]:
    url = "https://www.google.com/search?q=electric+kettle+review"
    page = Outline()
    page.menu("nav", ("Images", "https://www.google.com/search?q=electric+kettle+review&udm=2"),
              ("News", "https://www.google.com/search?q=electric+kettle+review&tbm=nws"))
    page.text("Sponsored")
    page.card("Kettles on sale today - Example Shop", "https://www.google.com/aclk?sa=l&adurl=https://shop.example.com/sale")
    page.card("Buy the Boilmaster 3000", "https://kettles.example.net/boilmaster", before=("Sponsored",))
    page.card("The best electric kettles, tested - Example Reviews",
              "https://reviews.example.org/kitchen/best-electric-kettles-tested-2026", "28 Dec 2026")
    page.card("Electric kettle - Wikipedia", "https://en.wikipedia.org/wiki/Electric_kettle")
    page.card("Kettle buying guide", "https://www.google.com/url?q=https://guide.example.com/kettles&sa=U")
    page.menu("footer", ("Privacy", "https://policies.google.com/privacy"), ("Help", "https://support.google.com/"))
    return page.nodes, url


def test_on_a_search_page_sponsored_blocks_are_never_results():
    nodes, url = google_results()
    found = cards_of(nodes, url)
    choice = web_page.choose(found, Want(nth=1), url)
    assert choice.kind == RESULT and choice.card.url == "https://reviews.example.org/kitchen/best-electric-kettles-tested-2026"
    assert [c.host for c in choice.listed] == ["reviews.example.org", "en.wikipedia.org", "guide.example.com"]
    assert sum(1 for _c, why in choice.passed if why == "advert") == 2
    # web.search's own list of results leaves them out too, and knows the dated one's age.
    links, marks = web_links._from_outline(nodes)
    listed = web_results.results_from_links(links, url, marks=marks)
    assert [r["host"] for r in listed] == ["reviews.example.org", "en.wikipedia.org", "guide.example.com"]
    assert listed[0]["when"] == "28 dec 2026" or listed[0]["when"] == "28 Dec 2026"


def test_adverts_in_a_pages_html_are_told_by_their_block_their_rel_and_their_label():
    html = """<html><body><main>
      <div class="ad-slot"><a href="https://kettles.example.net/boilmaster">Buy the Boilmaster 3000 today</a></div>
      <div class="card"><span>Sponsored</span><a href="/product/steel-kettle-2002">Steel kettle with a wooden handle</a></div>
      <div class="card"><a rel="sponsored nofollow" href="/product/glass-kettle-2003">Glass kettle, one litre</a></div>
      <div class="card"><a href="/product/blue-kettle-1001">Blue kettle for two cups</a><span>New</span></div>
      <div class="card"><a href="/product/red-kettle-1002">Red kettle for the whole family</a></div>
    </main></body></html>"""
    base = "https://shop.example.com/kettles"
    links = web_links.html_links(html, base)
    assert {l.url.rsplit("/", 1)[-1]: l.ad for l in links} == {
        "boilmaster": "block", "steel-kettle-2002": "label", "glass-kettle-2003": "block",
        "blue-kettle-1001": "", "red-kettle-1002": ""}
    choice = web_page.choose(web_page.cards(links, base), Want(nth=1), base)
    assert choice.kind == PRODUCT and choice.card.url == base.rsplit("/", 1)[0] + "/product/blue-kettle-1001"
    assert len(choice.listed) == 2


def shop_listing() -> tuple[list[tuple], str]:
    """A shop's grid, three to a row, with promoted items among the products."""
    url = "https://shop.example.com/kettles?page=1"
    nodes: list[tuple] = [("nav", "", "", (0, 0, 1200, 80), False),
                          ("link", "Basket", "https://shop.example.com/basket", (1000, 20, 1100, 50), False)]
    items = [("Boilmaster 3000 (promoted)", "/product/boilmaster-9001", "Sponsored"),
             ("Blue kettle for two cups", "/product/blue-kettle-1001", ""),
             ("Red kettle for the whole family", "/product/red-kettle-1002", ""),
             ("Steel kettle with a wooden handle", "/product/steel-kettle-1003", ""),
             ("Travel kettle", "/sspa/click?url=%2Fproduct%2Ftravel-kettle-9002", ""),
             ("Glass kettle, one litre", "/product/glass-kettle-1004", "")]
    for i, (title, path, label) in enumerate(items):
        left, top = 100 + 350 * (i % 3), 120 + 300 * (i // 3)
        nodes.append(("link", title, "https://shop.example.com" + path, (left, top, left + 300, top + 200), False))
        if label:
            nodes.append(("text", label, "", (left, top + 204, left + 100, top + 220), False))
    nodes.append(("link", "Next", "https://shop.example.com/kettles?page=2", (500, 800, 560, 830), False))
    return nodes, url


def test_in_a_shop_grid_promoted_items_are_passed_over_and_rows_are_read_in_order():
    nodes, url = shop_listing()
    found = cards_of(nodes, url)
    choice = web_page.choose(found, Want(nth=1), url)
    assert choice.kind == PRODUCT
    assert [c.text for c in choice.listed] == ["Blue kettle for two cups", "Red kettle for the whole family",
                                               "Steel kettle with a wooden handle", "Glass kettle, one litre"]
    assert web_page.choose(found, Want(nth=3), url).card.text == "Steel kettle with a wooden handle"
    assert web_page.choose(found, Want(text="glass"), url).card.url.endswith("/product/glass-kettle-1004")
    assert web_page.choose(found, Want(nth=-1), url).card.text == "Glass kettle, one litre"


def news_index() -> tuple[list[tuple], str]:
    url = "https://daily.example.com/"
    page = Outline()
    page.menu("nav", ("World", url + "world/"), ("Sport", url + "sport/"), ("Sign in", url + "account/login"))
    page.card("Storm closes the northern port for a second day", url + "world/storm-closes-the-northern-port-20261230",
              "2 hours ago")
    page.card("City council passes the budget after a long night", url + "politics/council-passes-the-budget-20261229",
              "Yesterday")
    page.card("A message from our partners", "https://partner.example.net/offers/winter-deals-for-everyone-2026",
              before=("Paid content",))
    page.card("Team wins the cup in the last minute of the final", url + "sport/team-wins-the-cup-20261228", "28 Dec 2026")
    page.card("Why the old bridge will stay closed until spring", url + "2026/12/20/why-the-old-bridge-stays-closed")
    page.menu("footer", ("Contact", url + "contact"), ("Privacy", url + "privacy"))
    return page.nodes, url


def test_on_a_news_site_the_top_story_is_a_story_and_the_newest_is_by_its_date():
    nodes, url = news_index()
    found = cards_of(nodes, url)
    top = web_page.choose(found, Want(nth=1), url)
    assert top.kind == ARTICLE and top.card.text.startswith("Storm closes") and top.of == 4
    assert web_page.choose(found, Want(text="the budget"), url).card.text.startswith("City council")
    assert web_page.choose(found, Want(nth=3), url).card.text.startswith("Team wins")  # the partner's is not counted
    ages = [c.age_days for c in top.listed]
    assert ages[0] == pytest.approx(2 / 24) and ages[1:] == [1.0, 2.0, 10.0]  # the last one from its address
    assert web_page.choose(found, Want(latest=True), url).card.text.startswith("Storm closes")
    # A link in the page's menu is not content, unless the user names it.
    assert all(c.out == "menu" for c in found if c.text in ("World", "Sport", "Sign in", "Contact", "Privacy"))
    named = web_go._with_menus(found, Want(text="Sport", kind=PAGE))
    assert web_page.choose(named, Want(text="Sport", kind=PAGE), url).card.url == url + "sport/"


def arabic_page() -> tuple[list[tuple], str]:
    """An Arabic news page laid out right to left: three stories in a row, the first at the right."""
    url = "https://akhbar.example.com/"
    stories = [("مجلس المدينة يقر الميزانية الجديدة بعد جلسة طويلة", "siyasa/majlis-almadina-yuqir-almizaniya-20261230", "قبل ساعتين"),
               ("عاصفة تغلق الميناء الشمالي لليوم الثاني", "alam/asifa-tughliq-almina-alshamali-20261229", "قبل يومين"),
               ("الفريق يفوز بالكأس في الدقيقة الأخيرة", "riyada/alfariq-yafuz-bilkas-20261228", "قبل 3 أيام"),
               ("لماذا سيبقى الجسر القديم مغلقا حتى الربيع", "mahalli/limadha-sayabqa-aljisr-mughlaqan-20261220", "قبل أسبوع")]
    nodes: list[tuple] = [("nav", "", "", (0, 0, 1200, 80), False),
                          ("link", "الرئيسية", url, (1000, 20, 1100, 50), False)]
    nodes.append(("text", "إعلان", "", (840, 96, 900, 112), False))
    nodes.append(("link", "عروض الشتاء من شريكنا", "https://partner.example.net/offers/urud-alshita-2026",
                  (800, 116, 1100, 316), False))
    for i, (title, path, when) in enumerate(stories):
        right = 1100 - 350 * (i % 3)
        top = 420 + 300 * (i // 3)
        nodes.append(("link", title, url + path, (right - 300, top, right, top + 200), False))
        nodes.append(("text", when, "", (right - 120, top + 204, right, top + 220), False))
    return nodes, url


def test_on_an_arabic_page_the_first_is_at_the_right_and_arabic_labels_and_dates_are_read():
    nodes, url = arabic_page()
    found = cards_of(nodes, url)
    rows = web_page._rows([c for c in found if c.sized and c.kind == ARTICLE])
    assert web_page.right_to_left(rows)
    choice = web_page.choose(found, web_page.want_from({"which": "الأول"}), url)
    assert choice.kind == ARTICLE and choice.card.text.startswith("مجلس المدينة") and choice.of == 4
    assert web_page.choose(found, web_page.want_from({"which": "الثالث"}), url).card.text.startswith("الفريق يفوز")
    assert web_page.choose(found, web_page.want_from({"which": "الخبر عن الميناء"}), url).card.text.startswith("عاصفة")
    assert [c.age_days for c in choice.listed] == [pytest.approx(2 / 24), 2.0, 3.0, 7.0]
    assert web_page.choose(found, web_page.want_from({"which": "أحدث خبر"}), url).card.when == "قبل ساعتين"
    partner = next(c for c in found if "partner.example.net" in c.url)
    assert partner.ad == 'the page labels it "إعلان"'
    # The same four stories laid out left to right are read from the left.
    mirrored = [(r, t, u, (1200 - b[2], b[1], 1200 - b[0], b[3]), o) for r, t, u, b, o in nodes]
    again = web_page.choose(cards_of(mirrored, url), Want(nth=1), url)
    assert again.card.text.startswith("مجلس المدينة")


@pytest.mark.parametrize("text, days", [
    ("3 days ago", 3.0), ("1 day ago", 1.0), ("21h ago", 0.875), ("1mo ago", 30.4), ("2 weeks ago", 14.0),
    ("Streamed 5 hours ago", 5 / 24), ("an hour ago", 1 / 24), ("yesterday", 1.0), ("Today", 0.0),
    ("قبل 3 أيام", 3.0), ("قبل يومين", 2.0), ("منذ أسبوع", 7.0), ("قبل ساعة", 1 / 24), ("أمس", 1.0),
    ("hace 2 horas", 2 / 24), ("il y a 3 jours", 3.0), ("3 dagen geleden", 3.0),
    ("28 Dec 2026", 2.0), ("December 28, 2026", 2.0), ("2026-12-25", 5.0), ("28 décembre 2026", 2.0),
])
def test_an_age_in_the_pages_own_words(text, days):
    assert web_page.age_in(text, TODAY)[0] == pytest.approx(days)


@pytest.mark.parametrize("text", ["15 minutes", "Best laptops of 2026", "5 months of testing", "in 3 days",
                                  "410K views", "12:44", "1 February 2031"])
def test_what_is_not_an_age(text):
    assert web_page.age_in(text, TODAY) is None


@pytest.mark.parametrize("url, kind", [
    (watch(1), VIDEO), (watch(1, "&pp=ygUE&t=12s"), VIDEO), ("https://youtu.be/" + vid(1), VIDEO),
    (YT + "/shorts/" + vid(1), SHORT), (YT + "/@somebody", CHANNEL), (YT + "/channel/UCabc", CHANNEL),
    (YT + "/playlist?list=PL1", PLAYLIST), (watch(1, "&list=PL1"), PLAYLIST), (YT + "/feed/trending", PAGE),
    ("https://vimeo.com/123456789", VIDEO), ("https://shop.example.com/product/kettle-1001", PRODUCT),
    ("https://www.amazon.com/Some-Kettle/dp/B000000001", PRODUCT),
    ("https://daily.example.com/world/storm-closes-the-northern-port-20261230", ARTICLE),
    ("https://daily.example.com/", PAGE), ("https://daily.example.com/world/", PAGE),
])
def test_what_a_link_leads_to_by_its_address(url, kind):
    assert web_page.kind_of(url) == kind


# =========================================================================== web.pick


def test_pick_opens_the_first_video_by_its_address_and_checks_the_tab(monkeypatch):
    # The trap of 30 Dec: the browser's own tabs are named like videos. Only the page's document is read, and
    # nothing is clicked: no tab of the strip is selected, the video is opened by its address.
    trap = [{"name": "First video - YouTube", "url": watch(55), "rows": []},
            {"name": "Sam Lee interview - YouTube", "url": watch(56), "rows": []}]
    browser = show(monkeypatch, youtube_results(), RESULTS, "sam lee interview - YouTube", tabs=trap)
    c = ctx()
    got = run("web.pick", {"which": "first video"}, c)
    assert got.ok and got.verified is True, got.summary
    assert browser.launched == [watch(1)] and browser.selected == [] and browser.pressed == []
    assert got.data["chosen"]["url"] == watch(1) and got.data["chosen"]["n"] == 1 and got.data["checked"] is True
    assert "the first video on the page (passed over: 1 advert, 2 shorts, 1 channel, 1 playlist)" in got.summary
    assert 'It is dated "2 months ago".' in got.summary and "The browser's tab shows it." in got.summary
    assert "web.video_summary with no url" in got.summary
    assert web_go.noted_video(c)["id"] == vid(1)  # the summary that follows takes this video


@pytest.mark.parametrize("args, opened", [
    ({"which": "الثالث", "kind": "video"}, watch(3)), ({"nth": 2}, watch(2)), ({"latest": True}, watch(2)),
    ({"which": "latest video"}, watch(2)), ({"text": "answers questions"}, watch(4)), ({"nth": -1}, watch(4)),
    ({"which": "the playlist", "kind": "playlist"}, watch(70, "&list=PLexample123")),
])
def test_pick_by_number_date_or_words(monkeypatch, args, opened):
    browser = show(monkeypatch, youtube_results(), RESULTS)
    got = run("web.pick", args, ctx())
    assert got.ok and browser.launched == [opened], got.summary


def test_pick_lists_what_the_page_holds_without_opening_anything(monkeypatch):
    browser = show(monkeypatch, youtube_results(), RESULTS)
    got = run("web.pick", {"action": "list", "kind": "video"}, ctx())
    assert got.ok and got.read_only and browser.launched == []
    assert [i["url"] for i in got.data["items"]] == [watch(1), watch(2), watch(3), watch(4)]
    assert got.data["items"][1]["when"] == "3 days ago" and got.data["on_page"] == 4
    newest = run("web.pick", {"action": "list", "latest": True}, ctx())
    assert [i["url"] for i in newest.data["items"]][:2] == [watch(2), watch(4)]


def test_pick_says_so_when_nothing_fits_and_opens_nothing(monkeypatch):
    browser = show(monkeypatch, youtube_results(), RESULTS)
    got = run("web.pick", {"nth": 9, "kind": "video"}, ctx())
    assert not got.ok and got.error == web_go.NOTHING_FITS and browser.launched == []
    assert "only 4 videos" in got.summary and '1. "Sam Lee interview: the long conversation"' in got.summary


def test_after_opening_the_tab_must_show_the_page_chosen_one_repair_then_the_truth(monkeypatch):
    browser = show(monkeypatch, youtube_results(), RESULTS)
    browser.land[watch(1)] = watch(90)  # the browser ends on another video, both times
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(web_go, "CLOCK", lambda: next(clock) * 1.0)
    got = run("web.pick", {"which": "first video"}, ctx())
    assert not got.ok and got.error == web_go.NOT_SHOWN and got.verified is False
    assert browser.launched == [watch(1), watch(1)]  # one repair, no more
    assert "shows" in got.summary and "do not say it is open" in got.summary


def test_a_tab_that_shows_the_page_only_on_the_second_try_is_fine(monkeypatch):
    browser = show(monkeypatch, youtube_results(), RESULTS)
    first = browser.launch
    seen: list[str] = []

    def flaky(url: str):
        seen.append(url)
        browser.land = {watch(1): watch(90)} if len(seen) == 1 else {}
        return first(url)

    monkeypatch.setattr(web, "OPENER", flaky)
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(web_go, "CLOCK", lambda: next(clock) * 1.0)
    got = run("web.pick", {"which": "first video"}, ctx())
    assert got.ok and got.verified is True and seen == [watch(1), watch(1)]


@pytest.mark.parametrize("shown, wanted, same", [
    (watch(1, "&t=3s"), watch(1), "same"), ("https://youtu.be/" + vid(1), watch(1), "same"), (watch(2), watch(1), ""),
    (RESULTS, watch(1), ""), ("https://daily.example.com/a-story/", "https://daily.example.com/a-story?utm_source=x", "same"),
    ("https://daily.example.com/world/a-story-moved", "https://daily.example.com/a-story", "moved"),
    ("https://daily.example.com/world/a-story", "https://news.google.com/read/CBMiAU_yqLabc?hl=en", "moved"),
    ("https://other.example.net/", "https://daily.example.org/a-story", ""), ("", watch(1), ""),
])
def test_the_same_page_the_same_video_or_where_a_forwarding_link_led(shown, wanted, same):
    assert web_go.same_page(shown, wanted) == same


def test_pick_goes_to_the_next_page_by_the_lists_own_link(monkeypatch):
    nodes, url = shop_listing()
    browser = show(monkeypatch, nodes, url)
    got = run("web.pick", {"action": "next_page"}, ctx())
    assert got.ok and got.verified is True and browser.launched == ["https://shop.example.com/kettles?page=2"]
    assert got.data["page"] == 2
    # Without a link named "Next": the same list with its page number one higher.
    numbered = [n for n in nodes if n[1] != "Next"] + [
        ("link", "2", "https://shop.example.com/kettles?page=2", (500, 800, 520, 830), False),
        ("link", "3", "https://shop.example.com/kettles?page=3", (530, 800, 550, 830), False)]
    links, _marks = web_links._from_outline(numbered)
    assert web_page.next_page(links, url).url.endswith("page=2")
    assert web_page.next_page(links, "https://shop.example.com/kettles?page=2").url.endswith("page=3")
    assert web_page.next_page(links, "https://shop.example.com/kettles?page=3", back=True).url.endswith("page=2")
    # A page with no next page says so and opens nothing.
    alone = show(monkeypatch, youtube_results(), RESULTS)
    none = run("web.pick", {"action": "next_page"}, ctx())
    assert not none.ok and none.error == web_go.NO_NEXT_PAGE and alone.launched == []


def test_pick_never_opens_a_download_and_never_a_page_of_this_pc(monkeypatch):
    page = Outline().card("Download the installer for Windows", "https://tools.example.com/get/setup.exe")
    browser = show(monkeypatch, page.nodes, "https://tools.example.com/get")
    got = run("web.pick", {"which": "first", "kind": "page"}, ctx())
    assert not got.ok and browser.launched == [] and "downloads a program" in got.summary


@pytest.mark.parametrize("html, template, how", [
    ('<script type="application/ld+json">{"@type":"WebSite","potentialAction":{"@type":"SearchAction",'
     '"target":"https://daily.example.com/search?q={search_term_string}"}}</script>',
     "https://daily.example.com/search?q={q}", "the search its pages declare"),
    ('<script type="application/ld+json">[{"@graph":[{"@type":"WebSite","potentialAction":[{"@type":"SearchAction",'
     '"target":{"@type":"EntryPoint","urlTemplate":"/find/{query}"}}]}]}]</script>',
     "https://daily.example.com/find/{q}", "the search its pages declare"),
    ('<form role="search" action="/suche"><input type="hidden" name="lang" value="en"><input type="search" name="term">'
     '</form>', "https://daily.example.com/suche?term={q}&lang=en", "its search form"),
    ('<form action="/login" method="post"><input type="text" name="q"></form>', "", ""),
    ('<form action="https://tracker.example.net/s"><input type="search" name="q"></form>', "", ""),
    ("<p>No search here</p>", "", ""),
])
def test_a_sites_own_search_from_what_its_page_declares(html, template, how):
    assert web_go.search_template(html, "https://daily.example.com/world/") == (template, how)


def test_a_sites_search_description_is_read(monkeypatch):
    html = '<link rel="search" type="application/opensearchdescription+xml" href="/opensearch.xml" title="Daily">'
    described = ('<OpenSearchDescription><Url type="text/html" template="https://daily.example.com/s?w={searchTerms}'
                 '&amp;src={referrer:source?}"/></OpenSearchDescription>')
    asked: list[str] = []

    def fetch(url: str) -> str:
        asked.append(url)
        return described

    assert web_go.search_template(html, "https://daily.example.com/", fetch) == (
        "https://daily.example.com/s?w={q}", "its search description")
    assert asked == ["https://daily.example.com/opensearch.xml"]


def test_pick_searches_the_site_in_front_with_its_own_search(monkeypatch):
    nodes, url = news_index()
    browser = show(monkeypatch, nodes, url)
    page = ('<script type="application/ld+json">{"@type":"WebSite","potentialAction":{"@type":"SearchAction",'
            '"target":"https://daily.example.com/search?q={search_term_string}"}}</script>')
    monkeypatch.setattr(web_go, "FETCH", lambda address: page)
    got = run("web.pick", {"action": "search", "query": "port strike"}, ctx())
    assert got.ok and browser.launched == ["https://daily.example.com/search?q=port+strike"]
    assert got.data["how"] == "the search its pages declare" and got.verified is True
    # A site that declares none: the web search limited to that site, and it says so.
    monkeypatch.setattr(web_go, "FETCH", lambda address: "<p>nothing</p>")
    browser.launched.clear()
    browser.front = 0
    limited = run("web.pick", {"action": "search", "query": "port strike"}, ctx())
    assert limited.ok and browser.launched == ["https://www.google.com/search?q=site%3Aexample.com+port+strike"]
    assert "declares no search of its own" in limited.summary
    # YouTube's own search is known without asking its page.
    show(monkeypatch, youtube_results(), RESULTS)
    assert web_go._known_search("www.youtube.com") == "https://www.youtube.com/results?search_query={q}"


@pytest.mark.usefixtures("press_and_type_on")
def test_the_press_of_pick_is_the_press_of_web_press_and_has_no_rule_of_its_own(monkeypatch):
    """What may be pressed without a question is decided in one place (tests/test_web_act.py holds those cases):
    this action only hands its call over, before the question and after it."""
    import asyncio

    from voxling.skills import web_act
    from voxling.skills.base import SkillResult

    calls: list[tuple] = []

    def plan(call: dict, context: Any) -> dict:
        calls.append(("plan", dict(call)))
        return {**call, web_act.PLAN: {"class": "pay", "name": "Buy now", "site": "shop.example.com"}}

    def press(call: dict, context: Any) -> SkillResult:
        calls.append(("press", dict(call)))
        return SkillResult(True, "Pressed.", data={"class": "pay"})
    monkeypatch.setattr(web_act, "_plan_press", plan)
    monkeypatch.setattr(web_act, "_press", press)
    skill = REGISTRY["web.pick"]
    sent = {"action": "press", "text": "  Buy   now ", "nth": 2, web_act.PLAN: {"class": "expand"}}  # a made-up plan
    prepared = asyncio.run(skill.prepare_fn(sent, ctx()))
    assert calls == [("plan", {"text": "Buy now", "nth": 2})]  # the plan a model sent went nowhere
    assert prepared[web_act.PLAN]["class"] == "pay" and prepared["action"] == "press"
    risk = skill.risk(prepared, ctx())
    assert risk.level == "confirm" and risk.kind == "pay" and "Buy now" in str(risk.reason)
    got = asyncio.run(skill.run(prepared, ctx()))  # as the runner calls it, after the question
    assert got.ok and calls[-1] == ("press", {"text": "Buy now", "nth": 2, web_act.PLAN: prepared[web_act.PLAN]})
    nothing = run("web.pick", {"action": "press"}, ctx())
    assert not nothing.ok and nothing.error == web_go.NO_SUCH_CONTROL and len(calls) == 2
    # every other action of web.pick stays as it was: read at once, nothing to ask
    listed = asyncio.run(skill.prepare_fn({"action": "list", web_act.PLAN: {"class": "expand"}}, ctx()))  # (the app's rules may add the programs it works in, a private item: not a plan)
    assert {k: v for k, v in listed.items() if k != "_programs"} == {"action": "list"}
    assert skill.risk({"action": "list"}, ctx()).level == "safe" and skill.risk({"which": "first"}, ctx()).level == "safe"
    for gone in ("_MOVES", "_CHANGES", "_PRESS_ROLES"):  # the lists this action once judged a press by
        assert not hasattr(web_go, gone)


@pytest.mark.parametrize("switch, handed_to", [("press_and_type_off", "screen_job"), ("press_and_type_on", "web.press")])
def test_pick_opens_no_address_that_acts(monkeypatch, request, switch, handed_to):
    request.getfixturevalue(switch)  # the refusal is the same either way; only whom it names differs
    nodes = [("link", "Blue kettle for two cups", "https://shop.example.com/product/blue-kettle-1001", (100, 120, 400, 320), False),
             ("link", "Red kettle for the whole family", "https://shop.example.com/cart/add?item=1002", (450, 120, 750, 320), False),
             ("link", "Steel kettle with a wooden handle", "https://shop.example.com/buy-again/1003", (800, 120, 1100, 320), False),
             ("link", "Next", "https://shop.example.com/kettles/logout.php?page=2", (500, 800, 560, 830), False)]
    browser = show(monkeypatch, nodes, "https://shop.example.com/kettles?page=1")
    first = run("web.pick", {"which": "first"}, ctx())
    assert first.ok and browser.launched == ["https://shop.example.com/product/blue-kettle-1001"]
    for call in ({"text": "red kettle"}, {"text": "steel kettle"}, {"action": "next_page"}):
        browser.front = 0
        got = run("web.pick", call, ctx())
        assert not got.ok and handed_to in got.summary and "only opens pages" in got.summary, call
        assert ("web.press" in got.summary) == (handed_to == "web.press")  # no skill is named that does not exist
    assert len(browser.launched) == 1


def test_a_page_drawn_as_one_picture_is_said_to_need_the_screen(monkeypatch):
    browser = show(monkeypatch, [("text", "Loading", "", (0, 0, 10, 10), False)], "https://www.figma.com/file/abc")
    browser.tabs[browser.front]["nodes"] = []
    browser.tabs[browser.front]["text"] = ""
    monkeypatch.setattr(web_links, "from_web", lambda url, local_ok=(): web_links.Page(url, why=web_read.REFUSED))
    got = run("web.pick", {"which": "first"}, ctx())
    assert not got.ok and browser.launched == [] and got.error == web_go.NOT_BY_STRUCTURE
    assert "drawn as one picture" in got.summary and "Use screen_job for this page." in got.summary


@pytest.mark.parametrize("sent, got", [
    ({"action": "click", "item": "first video", "foo": True}, {"action": "open", "which": "first video"}),
    ({"position": "third", "type": "videos"}, {"nth": 3, "kind": "video"}),
    ({"index": "الثالث"}, {"nth": 3}), ({"which": 2}, {"nth": 2}), ({"nth": "latest"}, {"latest": True}),
    ({"n": 4.0, "kind": "story"}, {"nth": 4, "kind": "article"}), ({"action": "next"}, {"action": "next_page"}),
    ({"query": "port strike"}, {"query": "port strike", "action": "search"}),
    ({"kind": "banana", "which": "first"}, {"which": "first"}), ({"newest": "true"}, {"latest": True}),
    ({"action": "summarize", "which": "first"}, {"which": "first"}),
])
def test_whatever_a_model_sends_to_pick_becomes_a_valid_call(sent, got):
    skill = REGISTRY["web.pick"]
    args = skill.normalize(dict(sent))
    assert args == got
    assert check_args(skill.params, args)[1] == ""


# =========================================================================== YouTube's own data


def yt_video(n: int, title: str, when: str, channel: str = "A channel", **more: Any) -> dict:
    node = {"videoId": vid(n), "title": {"runs": [{"text": title}]}, "ownerText": {"runs": [{"text": channel}]},
            "lengthText": {"simpleText": "41:07"}, "viewCountText": {"simpleText": "10K views"}, **more}
    if when:
        node["publishedTimeText"] = {"simpleText": when}
    return {"videoRenderer": node}


def yt_page(*items: dict) -> str:
    data = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {"contents": [
        {"itemSectionRenderer": {"contents": list(items)}}]}}}}}
    return "<html><body><script>var ytInitialData = " + json.dumps(data) + ";</script></body></html>"


def yt_watch(n: int, title: str, published: str = "2026-12-27T09:00:00-08:00", **over: Any) -> str:
    data = {"playabilityStatus": {"status": over.pop("status", "OK"), "reason": over.pop("reason", "")},
            "videoDetails": {"videoId": vid(n), "title": title, "author": "City Stage", "lengthSeconds": "2467",
                             "isPrivate": over.pop("private", False)},
            "microformat": {"playerMicroformatRenderer": {"publishDate": published,
                                                          "isUnlisted": over.pop("unlisted", False), **over}}}
    return "<html><script>var ytInitialPlayerResponse = " + json.dumps(data) + ";</script></html>"


AD = {"adSlotRenderer": {"fulfillmentContent": {"fulfilledLayout": {"inFeedAdLayoutRenderer": {"renderingContent": {
    "promotedVideoRenderer": {"videoId": vid(90), "title": {"simpleText": "Learn interviewing in 30 days"}}}}}}}}
SHORTS = {"gridShelfViewModel": {"contents": [
    {"shortsLockupViewModel": {"onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": vid(80)}}},
                               "overlayMetadata": {"primaryText": {"content": "Sam Lee in 30 seconds"}}}},
    {"shortsLockupViewModel": {"onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": vid(81)}}},
                               "overlayMetadata": {"primaryText": {"content": "Best moments"}}}}]}}
CHANNEL_CARD = {"channelRenderer": {"channelId": "UCsamlee", "title": {"simpleText": "Sam Lee"},
                                    "navigationEndpoint": {"browseEndpoint": {"canonicalBaseUrl": "/@samlee"}}}}
PLAYLIST_CARD = {"lockupViewModel": {"contentType": "LOCKUP_CONTENT_TYPE_PLAYLIST", "contentId": "PLexample123",
                                     "metadata": {"lockupMetadataViewModel": {"title": {"content": "Every interview"}}}}}
SHELF = {"shelfRenderer": {"title": {"simpleText": "People also watched"}, "content": {"verticalListRenderer": {
    "items": [yt_video(60, "Something else entirely", "1 hour ago")]}}}}


def test_youtubes_own_data_tells_adverts_shorts_channels_playlists_and_shelves_from_videos():
    html = yt_page(AD, SHORTS, CHANNEL_CARD, PLAYLIST_CARD, SHELF,
                   yt_video(1, "Sam Lee interview: the long conversation", "2 months ago", "The Long Talk"),
                   yt_video(2, "An evening with Sam Lee (full interview)", "3 days ago", "City Stage"),
                   yt_video(5, "Sam Lee live right now", "", badges=[{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_LIVE_NOW"}}]),
                   yt_video(6, "Premiere tomorrow: Sam Lee", "", upcomingEventData={"startTime": "1"}))
    found = youtube.cards_in(youtube.page_data(html, "ytInitialData"), today=TODAY)
    kinds = [(c.kind, bool(c.ad), c.out) for c in found]
    assert kinds == [(VIDEO, True, ""), (SHORT, False, ""), (SHORT, False, ""), (CHANNEL, False, ""),
                     (PLAYLIST, False, ""), (VIDEO, False, "shelf"), (VIDEO, False, ""), (VIDEO, False, ""),
                     (VIDEO, False, ""), (VIDEO, False, "upcoming")]
    usable = youtube._usable(found)
    assert [c.url for c in usable] == [watch(1), watch(2), watch(5)]
    assert usable[1].when == "3 days ago" and usable[1].extra["channel"] == "City Stage"
    assert usable[2].age_days == 0.0 and usable[2].when == "live now"
    assert youtube.page_data("<html>Before you continue to YouTube</html>", "ytInitialData") == {}


def fake_youtube(monkeypatch, pages: dict[str, str]) -> list[str]:
    asked: list[str] = []

    def fetch(url: str) -> str:
        asked.append(url)
        for key, body in pages.items():
            if key in url:
                return body
        raise web_read.FetchFailed(web_read.NOT_FOUND)

    monkeypatch.setattr(youtube, "FETCH", fetch)
    return asked


def test_latest_on_youtube_is_looked_for_in_this_week_then_this_month(monkeypatch):
    month = yt_page(AD, yt_video(1, "Sam Lee interview: the long conversation", "3 weeks ago"),
                    yt_video(2, "An evening with Sam Lee (full interview)", "9 days ago"),
                    yt_video(7, "Cooking pasta at home", "8 days ago", "Kitchen"))
    asked = fake_youtube(monkeypatch, {"sp=EgQIAxAB": yt_page(), "sp=EgQIBBAB": month})
    found = youtube.latest("Sam Lee interview", today=TODAY)
    assert found.window == "this month" and found.tried == ["this week", "this month"] and len(asked) == 2
    pick, why = youtube.newest(found.cards, "Sam Lee interview")
    # The newest ABOUT it: the cooking video is newer, and not about Sam Lee.
    assert pick.url == watch(2) and 'the newest of the 2 videos about it that YouTube lists ("9 days ago")' == why


def test_search_on_youtube_opens_the_latest_video_in_one_call_and_one_tab(monkeypatch):
    week = yt_page(AD, SHORTS, CHANNEL_CARD,
                   yt_video(1, "Sam Lee interview: the long conversation", "6 days ago", "The Long Talk"),
                   yt_video(2, "An evening with Sam Lee (full interview)", "3 days ago", "City Stage"))
    asked = fake_youtube(monkeypatch, {"sp=EgQIAxAB": week, "watch?v=" + vid(2): yt_watch(2, "An evening with Sam Lee (full interview)")})
    browser = Nav({})
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    c = ctx("find the latest interview with sam lee on youtube and summarise it")
    got = run("web.search", {"query": "latest Sam Lee interview", "site": "youtube.com", "open": "first"}, c)
    assert got.ok and got.verified is True, got.summary
    assert browser.launched == [watch(2)]  # the video itself: never the advert, and no results tab first
    assert "search_query=Sam+Lee+interview&sp=EgQIAxAB" in asked[0]  # "latest" is not searched for as a word
    assert got.data["opened"]["url"] == watch(2) and got.data["uploaded"] == "this week"
    assert got.data["passed_over"] == "1 advert, 2 shorts, 1 channel"
    assert 'It was published on 2026-12-27 ("3 days ago").' in got.summary and "by City Stage" in got.summary
    assert "web.video_summary with no url" in got.summary
    assert web_go.noted_video(c)["id"] == vid(2)
    assert [r["url"] for r in got.data["results"]] == [watch(1), watch(2)]


def test_search_on_youtube_opens_the_first_or_the_third_real_video(monkeypatch):
    page = yt_page(AD, SHORTS, yt_video(1, "One", "1 year ago"), CHANNEL_CARD, yt_video(2, "Two", "2 days ago"),
                   PLAYLIST_CARD, yt_video(3, "Three", "5 months ago"))
    fake_youtube(monkeypatch, {"results?search_query=cats": page})
    browser = Nav({})
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    first = run("web.search", {"query": "cats", "site": "youtube", "open": True}, ctx())
    assert first.ok and browser.launched == [watch(1)] and "the first video in YouTube's results" in first.summary
    third = run("web.search", {"query": "cats", "site": "youtube", "open": "third"}, ctx())
    assert third.ok and browser.launched[-1] == watch(3) and "video number 3" in third.summary
    none = run("web.search", {"query": "cats", "site": "youtube", "nth": 7}, ctx())
    assert not none.ok and "only 3 videos" in none.summary and len(browser.launched) == 2


def test_a_browser_that_gives_no_labels_still_does_not_get_the_advert(monkeypatch):
    # Without the page's labels (a browser that will not give its outline) "Sponsored" cannot be read. YouTube's own
    # list for the same search holds no adverts: a video above all of that list, and not in it, is taken for one.
    browser = show(monkeypatch, youtube_results(), RESULTS)
    monkeypatch.setattr(browser, "document_outline", lambda hwnd, limit=0: (_ for _ in ()).throw(OSError("no outline")))
    browser.tabs[browser.front]["rows"] = [(text, url, box, off) for role, text, url, box, off in youtube_results()
                                           if role == "link"]
    listed = yt_page(yt_video(1, "Sam Lee interview: the long conversation", "2 months ago"),
                     yt_video(2, "An evening with Sam Lee (full interview)", "3 days ago"),
                     yt_video(3, "Sam Lee on writing, interview part 2", "1 year ago"),
                     yt_video(4, "Sam Lee answers questions", "5 weeks ago"))
    asked = fake_youtube(monkeypatch, {"results?search_query=sam+lee+interview": listed})
    got = run("web.pick", {"which": "first video"}, ctx())
    assert got.ok and browser.launched == [watch(1)], got.summary
    assert len(asked) == 1 and "passed over: 1 advert" in got.summary
    # Without the network too, nothing is claimed: the page's own order is all there is.
    fake_youtube(monkeypatch, {})
    browser.launched.clear()
    browser.front = 0
    blind = run("web.pick", {"action": "list", "kind": "video"}, ctx())
    assert blind.ok and [i["url"] for i in blind.data["items"]][0] == watch(90)


def test_when_youtube_hands_out_no_data_the_results_page_is_read_in_the_browser(monkeypatch):
    # The cookie question, a new layout, no network: the browser's own page is read by its structure instead.
    url = YT + "/results?search_query=sam+lee+interview"
    browser = Nav({url: {"name": "sam lee interview - YouTube", "nodes": youtube_results(), "rows": []}})
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    monkeypatch.setattr(web_results, "READ", web_results._read_results)
    c = ctx()
    got = run("web.search", {"query": "sam lee interview", "site": "youtube", "open": "latest"}, c)
    assert got.ok, got.summary
    assert browser.launched == [url, watch(2)] and got.data["opened"]["url"] == watch(2)
    assert [r["url"] for r in got.data["results"]] == [watch(1), watch(2), watch(3), watch(4)]
    assert 'It is dated "3 days ago".' in got.summary
    first = run("web.search", {"query": "sam lee interview", "site": "youtube", "open": "first"}, ctx())
    assert first.ok and browser.launched[-1] == watch(1)  # not the advert that stands first on the page


def test_a_plain_web_search_with_open_skips_the_sponsored_results_and_checks_the_tab(monkeypatch):
    nodes, _url = google_results()
    url = "https://www.google.com/search?q=electric+kettle+review"
    browser = Nav({url: {"name": "electric kettle review - Google Search", "nodes": nodes, "rows": []}})
    _show(monkeypatch, browser)
    monkeypatch.setattr(web, "OPENER", browser.launch)
    monkeypatch.setattr(web_results, "READ", web_results._read_results)
    got = run("web.search", {"query": "electric kettle review", "open": "first"}, ctx())
    assert got.ok and got.verified is True
    assert browser.launched == [url, "https://reviews.example.org/kitchen/best-electric-kettles-tested-2026"]
    assert [r["host"] for r in got.data["results"]] == ["reviews.example.org", "en.wikipedia.org", "guide.example.com"]


@pytest.mark.parametrize("sent, open_, nth", [
    ({"open": "latest"}, "latest", None), ({"open": 3}, "first", 3), ({"open": "third"}, "first", 3),
    ({"latest": True}, "latest", None), ({"open": True}, "first", None), ({"nth": "2"}, "first", 2),
    ({"open": "آخر"}, "latest", None), ({"open": "newest video"}, "latest", None), ({"which": "الثالث"}, "first", 3),
    ({"open": "best"}, "first", None), ({"open": False}, None, None),
])
def test_whatever_a_model_sends_as_open_becomes_a_valid_search(sent, open_, nth):
    skill = REGISTRY["web.search"]
    args = skill.normalize({"query": "cats", **sent})
    assert args.get("open") == open_ and args.get("nth") == nth
    assert check_args(skill.params, args)[1] == ""


def test_what_a_watch_page_says_about_its_video():
    fine = youtube.facts_in(yt_watch(2, "An evening"), vid(2))
    assert fine.known and fine.watchable and fine.published == "2026-12-27" and fine.seconds == 2467
    assert fine.trouble() == "" and fine.as_data()["minutes"] == 41.1
    assert "unlisted" in youtube.facts_in(yt_watch(3, "An advert", unlisted=True)).trouble()
    assert youtube.facts_in(yt_watch(3, "Mine", private=True)).trouble() == "it is private"
    assert "sign-in" in youtube.facts_in(yt_watch(3, "Adults", status="LOGIN_REQUIRED")).trouble()
    live = youtube.facts_in(yt_watch(3, "Live", liveBroadcastDetails={"isLiveNow": True}))
    assert live.trouble() == "it is live or has not been shown yet"
    assert "cannot play it (This video is unavailable)" in youtube.facts_in(
        yt_watch(3, "Gone", status="ERROR", reason="This video is unavailable")).trouble()
    unknown = youtube.facts_in("<html>consent</html>", vid(3))
    assert not unknown.known and unknown.watchable and unknown.trouble() == ""  # nothing known, nothing claimed


# =========================================================================== news links and five of five


def test_an_older_google_news_link_gives_its_publishers_address_and_a_newer_one_stays():
    old = "https://news.google.com/read/CBMiK2h0dHBzOi8vZXhhbXBsZS5jb20vYS1sb25nLXN0b3J5LTEyMzQ1?hl=en-US"
    assert web_links.news_target(old) == "https://example.com/a-long-story-12345"
    new = "https://news.google.com/read/CBMiWkFVX3lxTE5fbmV3X2tpbmRfb2ZfaWRfdGhhdF9ob2xkc19ub19hZGRyZXNz?hl=en"
    assert web_links.news_target(new) == new
    assert web_links.news_target("https://daily.example.com/read/abcdefghijklmnopqrstu") == \
        "https://daily.example.com/read/abcdefghijklmnopqrstu"


def test_a_news_search_asks_the_search_engines_news_results_whose_links_are_the_publishers():
    url, where = web.search_url("port strike", "news")
    assert url == "https://www.google.com/search?q=port+strike&tbm=nws" and where == "news"
    assert web.search_url("port strike", "news", engine="bing")[0] == "https://www.bing.com/news/search?q=port+strike"
    page = Outline()
    page.card("Port strike enters its second week - The Daily", "https://daily.example.com/world/port-strike-second-week-20261230",
              "2 hours ago")
    page.card("What the port strike means for prices", "https://www.google.com/url?q=https://ledger.example.org/economy/"
              "port-strike-and-prices-20261229&sa=U", "1 day ago")
    page.card("Old style link", "https://news.google.com/read/CBMiK2h0dHBzOi8vZXhhbXBsZS5jb20vYS1sb25nLXN0b3J5LTEyMzQ1")
    links, marks = web_links._from_outline(page.nodes)
    got = web_results.results_from_links(links, url, "news", marks=marks)
    assert [r["url"] for r in got] == ["https://daily.example.com/world/port-strike-second-week-20261230",
                                       "https://ledger.example.org/economy/port-strike-and-prices-20261229",
                                       "https://example.com/a-long-story-12345"]
    assert got[0]["age_days"] == pytest.approx(0.08) and got[1]["when"] == "1 day ago"


STORY = "<html><head><title>{t}</title></head><body><article><h1>{t}</h1>" + "<p>" + ("The port stayed closed. " * 30) + "</p></article></body></html>"


def fake_pages(monkeypatch, pages: dict[str, Any]) -> list[str]:
    asked: list[str] = []

    def fetch(client: Any, url: str, *, local_ok: Any = ()) -> tuple[str, str, str]:
        asked.append(url)
        body = pages.get(url)
        if isinstance(body, Exception):
            raise body
        if body is None:
            raise web_read.FetchFailed(web_read.NOT_FOUND, 404, fallback=False)
        return url, "text/html", body

    monkeypatch.setattr(web_read, "fetch", fetch)
    monkeypatch.setattr(web_read, "_client", lambda allow=(): SimpleNamespace(close=lambda: None))
    return asked


def test_five_stories_asked_and_one_unreadable_the_next_result_takes_its_place(monkeypatch):
    urls = [f"https://daily.example.com/world/story-number-{i}-about-the-port-2026123{i}" for i in range(8)]
    pages = {u: STORY.format(t=f"Story number {i}") for i, u in enumerate(urls)}
    pages[urls[2]] = web_read.FetchFailed(web_read.REFUSED, 403)  # the third cannot be read
    pages[urls[5]] = "<html><body><p>Sign in to read.</p></body></html>"  # nor can the first spare one
    asked = fake_pages(monkeypatch, pages)
    c = ctx("summarise five news stories about the port")
    web_go.note_candidates(c, [{"url": u, "title": f"Story number {i}"} for i, u in enumerate(urls)], "web.search")
    got = run("web.read", {"urls": urls[:5]}, c)
    assert got.ok and got.data["read"] == 5 and got.data["not_read"] == 0, got.summary
    texts = [p["title"] for p in got.data["pages"]]
    assert texts == ["Story number 0", "Story number 1", "Story number 6", "Story number 3", "Story number 4"]
    third = got.data["pages"][2]
    assert third["n"] == 3 and third["replaces"] == {"url": urls[2], "why": web_read.REFUSED, "title": "Story number 2"}
    assert got.data["replaced"] == [{"n": 3, "instead_of": "Story number 2", "why": web_read.REFUSED,
                                     "title": "Story number 6", "url": urls[6]}]
    assert 'Page 3 is not the one asked for: "Story number 2" could not be read' in got.summary
    assert 'read in its place: "Story number 6"' in got.summary and "Tell the user which were replaced" in got.summary
    assert len(asked) == 5 + 3  # bounded: 2 x 1 missing + 1 more tries, never the whole list


def test_a_page_asked_for_by_itself_or_not_from_a_list_is_never_replaced(monkeypatch):
    urls = [f"https://daily.example.com/world/story-number-{i}-about-the-port-2026123{i}" for i in range(4)]
    pages = {u: STORY.format(t=f"Story number {i}") for i, u in enumerate(urls)}
    pages[urls[0]] = web_read.FetchFailed(web_read.REFUSED, 403)
    fake_pages(monkeypatch, pages)
    c = ctx()
    web_go.note_candidates(c, [{"url": u, "title": "x"} for u in urls], "web.search")
    alone = run("web.read", {"urls": urls[:1]}, c)
    assert not alone.ok and "replaced" not in alone.data
    other = "https://other.example.net/a-page-the-user-named-themselves-2026"
    pages[other] = web_read.FetchFailed(web_read.REFUSED, 403)
    named = run("web.read", {"urls": [other, urls[1]]}, c)
    assert named.data["read"] == 1 and "replaced" not in named.data
    # Another request's list is not this request's.
    later = SkillContext(settings=SimpleNamespace(), opened_tabs=c.opened_tabs, request="something else")
    assert web_go.noted_candidates(later) == []


def test_a_jobs_tab_that_a_forwarding_link_moved_to_its_publisher_is_still_the_jobs():
    from voxling.skills import web_tabs

    mark = ("chrome", 7)
    entry = {"tab_urls": ["https://news.google.com/read/CBMiAU_yqLabc"], "tab_marks": frozenset({mark}),
             "tab_kind": web_tabs.PAGES, "tab_names_before": [], "tab_request": "r", "tab_when": 0.0}
    reach = web_tabs.Reach(web_tabs.JOB, [entry])
    reach.look([mark])
    assert reach.ours(mark, "https://daily.example.com/world/a-story")  # the publisher's page it led to
    other = dict(entry, tab_urls=["https://daily.example.com/a"])
    strict = web_tabs.Reach(web_tabs.JOB, [other])
    strict.look([mark])
    assert not strict.ours(mark, "https://unrelated.example.net/x")  # any other link: only its own site


# =========================================================================== the video summary

KEY = "mock-gemini-api-key"
VOXLING_KEY = "vox_" + "Test0000" * 5


def answer(text: str = "Sam Lee talks about writing.") -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": text}]},
                                                     "finishReason": "STOP"}],
                                     "usageMetadata": {"totalTokenCount": 5040}})


def busy() -> httpx.Response:
    return httpx.Response(503, json={"error": {"code": "voxling_busy", "message": "busy"}})


@pytest.fixture
def summary(monkeypatch):
    """Runs web.video_summary on fakes: the replies of the video service in order, what YouTube says about the video,
    and the window in front (none, unless given)."""
    def install(*replies: Any, facts: Any = None, front: str = "", key: str = KEY):
        calls: list[httpx.Request] = []
        queue = list(replies)

        def handle(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        monkeypatch.setattr(video, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        monkeypatch.setattr(video, "FACTS", lambda vid_: facts if facts is not None else youtube.Facts(vid_))
        window = SimpleNamespace(hwnd=4242, pid=7, app="chrome", title="A page") if front else None
        monkeypatch.setattr(video, "FOREGROUND", lambda: window)
        monkeypatch.setattr(video, "ELEMENTS", lambda hwnd: [Element(1, "field", name="Address and search bar", value=front)])
        monkeypatch.setattr(video, "WINDOWS", lambda: [])
        monkeypatch.setattr(video.access, "usable", lambda windows: list(windows))
        c = SkillContext(settings=SimpleNamespace(provider="gemini:x"), secrets={"gemini": key}, opened_tabs={},
                         request="open the first video and summarise it")
        return c, calls

    return install


def sent_video(request: httpx.Request) -> str:
    return json.dumps(json.loads(request.content))


def test_the_summary_takes_the_video_this_job_just_opened_whatever_tab_is_in_front(summary):
    c, calls = summary(answer(), front="daily.example.com/world/a-story")
    web_go.note_video(c, watch(2), "An evening with Sam Lee")
    got = run("web.video_summary", {}, c)
    assert got.ok and got.data["url"] == watch(2), got.summary
    assert vid(2) in sent_video(calls[0])
    # Also when the results page it came from is still in front.
    c2, calls2 = summary(answer(), front="youtube.com/results?search_query=sam+lee")
    web_go.note_video(c2, watch(2), "An evening with Sam Lee")
    assert run("web.video_summary", {"language": "Arabic"}, c2).ok and vid(2) in sent_video(calls2[0])


def test_with_a_list_of_videos_in_front_and_none_opened_it_says_what_to_do_next(summary):
    c, calls = summary(answer(), front="youtube.com/results?search_query=sam+lee")
    got = run("web.video_summary", {}, c)
    assert not got.ok and got.error == video.RESULTS_IN_FRONT and calls == []
    assert "web.pick" in got.summary and "Never click it with act" in got.summary
    assert got.data == {"reason": "results_in_front"}


def test_a_video_opened_in_an_earlier_request_is_used_only_when_no_video_is_in_front(summary):
    c, calls = summary(answer(), front=f"youtube.com/watch?v={vid(9)}")
    web_go.note_video(c, watch(2), "Earlier")
    c.request = "summarise this video"  # a new request: the video in front is the one meant
    assert run("web.video_summary", {}, c).data["url"] == watch(9)
    c3, calls3 = summary(answer(), front="daily.example.com/")
    web_go.note_video(c3, watch(2), "Earlier")
    c3.request = "now summarise it"
    assert run("web.video_summary", {}, c3).data["url"] == watch(2)


@pytest.mark.parametrize("sent, kept", [
    ({"summarize": True}, {}), ({"action": "summarize", "video": "this"}, {}), ({"url": "the first video"}, {}),
    ({"url": YT + "/results?search_query=x"}, {}), ({"link": watch(2)}, {"url": watch(2)}),
    ({"video_url": "youtu.be/" + vid(2), "lang": "Arabic"}, {"url": "youtu.be/" + vid(2), "language": "Arabic"}),
    ({"focus": "summarize"}, {}), ({"focus": "  the recipe   steps "}, {"focus": "the recipe steps"}),
    ({"prompt": "key points", "mode": "fast", "n": 3}, {"focus": "key points"}), ({"url": None, "language": 5}, {}),
    ({"url": "https://example.com/watch?v=" + vid(2)}, {"url": "https://example.com/watch?v=" + vid(2)}),
])
def test_whatever_a_model_sends_to_the_summary_becomes_a_valid_call(sent, kept):
    skill = REGISTRY["web.video_summary"]
    args = skill.normalize(dict(sent))
    assert args == kept
    assert check_args(skill.params, args)[1] == ""  # never again "invalid: summarize unknown"


def told(name: str, args: dict[str, Any], c: SkillContext) -> tuple[Any, list[str]]:
    """The skill's result, and the lines it reported while it worked."""
    from voxling.skills import progress

    lines: list[str] = []

    async def go() -> Any:
        with progress.listening(lines.append):
            return await REGISTRY[name].run(args, c)

    return asyncio.run(go()), lines


@pytest.mark.parametrize("seconds, says", [
    (150, ("2-minute", "half a minute")), (20 * 60, ("20-minute", "up to a minute")),
    (90 * 60, ("90-minute", "a minute or two")), (0, ("a minute or two",))])
def test_before_the_video_is_sent_the_user_is_told_it_is_watched_and_how_long_that_takes(summary, seconds, says):
    c, calls = summary(answer(), facts=youtube.Facts(vid(2), known=True, title="Sam Lee's secret garden", seconds=seconds),
                       front=f"youtube.com/watch?v={vid(2)}")
    got, lines = told("web.video_summary", {}, c)
    assert got.ok and len(calls) == 1 and len(lines) == 1
    assert lines[0].startswith("Watching the") and all(x in lines[0] for x in says)
    assert len(lines[0]) <= 120 and "secret garden" not in lines[0]  # never the user's data


def test_the_line_comes_before_the_call_and_again_while_it_lasts(summary, monkeypatch):
    c, _ = summary(answer(), front=f"youtube.com/watch?v={vid(2)}")
    from voxling.skills import progress

    lines: list[str] = []
    before: list[int] = []

    async def slow(*a: Any, **k: Any) -> tuple[str, str, dict[str, int]]:
        before.append(len(lines))
        await asyncio.sleep(0.35)
        return "Sam Lee talks about writing.", "m", {}

    monkeypatch.setattr(video, "summarize", slow)
    monkeypatch.setattr(video, "STILL_EVERY_S", 0.1)

    async def go() -> Any:
        with progress.listening(lines.append):
            got = await REGISTRY["web.video_summary"].run({}, c)
        n = len(lines)
        await asyncio.sleep(0.25)
        assert len(lines) == n  # nothing more once it is done
        return got

    assert asyncio.run(go()).ok and before == [1]
    assert len(lines) >= 3 and all(x.startswith("Still watching") for x in lines[1:])


def test_a_slow_youtube_page_does_not_keep_the_user_waiting_for_a_word(summary, monkeypatch):
    c, _ = summary(answer(), front=f"youtube.com/watch?v={vid(2)}")

    def slow(v: str) -> Any:
        time.sleep(0.3)
        return youtube.Facts(v, known=True, seconds=600)

    monkeypatch.setattr(video, "FACTS", slow)
    monkeypatch.setattr(video, "FACTS_QUIET_S", 0.05)
    got, lines = told("web.video_summary", {}, c)
    assert got.ok and len(lines) == 2 and "10-minute" in lines[1] and "minute" in lines[0]


@pytest.mark.parametrize("seconds, frames", [(0, None), (240, None), (300, None), (600, 300), (3600, 300), (3 * 3600, 300)])
def test_gemini_looks_at_no_more_than_so_many_pictures_however_long_the_video(summary, seconds, frames):
    c, calls = summary(answer(), facts=youtube.Facts(vid(2), known=True, seconds=seconds),
                       front=f"youtube.com/watch?v={vid(2)}")
    assert run("web.video_summary", {}, c).ok
    meta = json.loads(calls[0].content)["contents"][0]["parts"][0].get("videoMetadata")
    if frames is None:
        assert meta is None  # Google's own default: one a second
    else:
        assert set(meta) == {"fps"} and 0 < meta["fps"] <= 1 and meta["fps"] * seconds == pytest.approx(frames, rel=0.01)


def test_a_long_video_refused_as_too_long_is_still_tried_once_more_with_fewer_pictures(summary):
    long = httpx.Response(400, json={"error": {"code": 400, "message": "The input token count exceeds the maximum.",
                                               "status": "INVALID_ARGUMENT"}})
    c, calls = summary(long, answer(), facts=youtube.Facts(vid(2), known=True, seconds=1200),
                       front=f"youtube.com/watch?v={vid(2)}")
    assert run("web.video_summary", {}, c).ok and len(calls) == 2
    rates = [json.loads(x.content)["contents"][0]["parts"][0]["videoMetadata"]["fps"] for x in calls]
    assert rates == [0.25, video._SLOW_FPS]


FULL = ["open the latest interview with sam lee, put it in full screen and summarise it",
        "open de video op volledig scherm en vat hem samen", "abre el video en pantalla completa y resúmelo",
        "ouvre la vidéo en plein écran et résume-la", "افتح الفيديو في ملء الشاشة ولخصه"]


@pytest.mark.parametrize("request_", FULL)
def test_full_screen_comes_before_the_summary_when_both_are_asked(request_):
    c = SkillContext(settings=None, secrets={}, request=request_)
    said = web_go.summary_next(c)
    assert said.index("full screen") < said.index("web.video_summary") and "before any summary" in said
    assert "full screen" in web_go.full_screen_left(c)


@pytest.mark.parametrize("said", [
    "شغل الفيديو شاشة كاملة ولخصه", "حط الفيديو على الشاشة الكاملة", "افتحه بالشاشة الكاملة", "ملء الشاشة", "لخصه وحطه فل سكرين",
    "full screen please, and summarise it", "i want it full screen", "note the main points and put it in full screen",
    "zet hem op volledig scherm en vat hem samen", "ponlo en pantalla completa", "mets-le en plein écran"])
def test_full_screen_in_the_usual_words(said):
    assert web_go.wants_full_screen(SkillContext(settings=None, secrets={}, request=said, lines=[said]))


@pytest.mark.parametrize("said", [
    "exit full screen and summarise", "don't put it full screen, just summarise", "summarise it without full screen", "leave full screen",
    "full screen off and summarise it", "niet op volledig scherm, vat het samen", "sal de pantalla completa y resume", "no lo pongas en pantalla completa",
    "ne le mets pas en plein écran", "quitte le plein écran et résume", "بدون شاشة كاملة، بس لخصه", "اطلع من الشاشة الكاملة ولخصه",
    "لا تحطه شاشة كاملة", "متحطوش فل سكرين", "ما بدي شاشة كاملة", "مش شاشة كاملة", "بلاش ملء الشاشة", "سكّر الشاشة الكاملة", "رجعه من الشاشة الكاملة", "ماتحطه شاشة كاملة",
    "undo the full screen", "disable full screen", "take full screen off", "go back from full screen", "get out of full screen and summarise",
    "zet volledig scherm uit", "terug uit volledig scherm", "desactiva la pantalla completa", "désactive le plein écran", "n'utilise pas le plein écran",
    # Left to the model: what the "no" belongs to is not guessed.
    "no, full screen please", "don't stop, put it full screen", "it is still not in full screen", "exit the menu and go full screen",
    "full screen, but the last time you did not, so now do"])
def test_full_screen_that_is_not_wanted(said):
    c = SkillContext(settings=None, secrets={}, request=said, lines=[said])
    assert "full screen" not in web_go.summary_next(c) and web_go.full_screen_left(c) == ""


def test_full_screen_of_an_earlier_line_is_not_asked_again():
    lines = ["open the video of sam lee in full screen", "now summarise the one of dana olm"]
    assert not web_go.wants_full_screen(SkillContext(settings=None, secrets={}, request=" ".join(lines), lines=lines))


@pytest.mark.parametrize("request_", ["open the latest interview with sam lee and summarise it", "", "maximise the window"])
def test_nothing_is_said_about_full_screen_when_it_was_not_asked(request_):
    c = SkillContext(settings=None, secrets={}, request=request_)
    assert "full screen" not in web_go.summary_next(c) and web_go.full_screen_left(c) == ""


def test_a_video_that_is_not_public_is_not_sent_and_the_reason_is_said(summary):
    facts = youtube.facts_in(yt_watch(90, "Learn interviewing in 30 days", unlisted=True), vid(90))
    c, calls = summary(answer(), facts=facts, front=f"youtube.com/watch?v={vid(90)}", key=VOXLING_KEY)
    got = run("web.video_summary", {}, c)
    assert not got.ok and calls == []  # nothing sent, nothing counted
    assert "it is unlisted" in got.error and "Only public YouTube videos" in got.error
    assert "nothing was sent or counted" in got.summary and got.data["reason"] == "not_public"


def test_a_busy_service_is_asked_once_more_with_a_key_of_ones_own_and_then_works(summary):
    overloaded = httpx.Response(503, json={"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}})
    c, calls = summary(overloaded, answer(), front=f"youtube.com/watch?v={vid(2)}")
    got = run("web.video_summary", {}, c)
    assert got.ok and len(calls) == 2 and "Sam Lee talks about writing." in got.summary


def test_with_a_voxling_key_a_busy_service_is_not_asked_twice_and_the_message_says_what_to_do(summary):
    c, calls = summary(busy(), answer(), front=f"youtube.com/watch?v={vid(2)}", key=VOXLING_KEY)
    got = run("web.video_summary", {}, c)
    assert not got.ok and len(calls) == 1  # asking again could count twice in the person's month
    assert got.error.startswith("Voxling's service is busy right now.")
    assert "Gemini" not in got.error and "Gemini" not in got.summary and "Google" not in got.summary
    assert "Do not call this again now by yourself" in got.summary and "ask again in a minute" in got.summary
    assert "it may be the video itself" in got.summary  # YouTube could not be asked whether it is public
    known = youtube.facts_in(yt_watch(2, "An evening"), vid(2))
    c2, _calls = summary(busy(), facts=known, front=f"youtube.com/watch?v={vid(2)}", key=VOXLING_KEY)
    assert "it may be the video itself" not in run("web.video_summary", {}, c2).summary


def test_two_busy_answers_in_a_row_end_honestly(summary):
    overloaded = httpx.Response(503, json={"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}})
    c, calls = summary(overloaded, front=f"youtube.com/watch?v={vid(2)}")
    got = run("web.video_summary", {}, c)
    assert not got.ok and len(calls) == 2 and got.error == video.SERVICE and "(2 tries)" in got.summary


# =========================================================================== what the model is told


def test_the_model_is_steered_to_these_skills_and_away_from_clicking_by_picture():
    from voxling.brain import prompt
    from voxling.brain.live import topics
    from voxling.brain.live.prompt import system_instruction
    from voxling.skills.runner import catalogue

    registry = load_all()
    listing = catalogue(registry)
    assert "web.pick(which?, action?, …): Open a thing on the web page…" in listing.splitlines()
    live = system_instruction("background", "en", listing)
    assert topics.ON_A_PAGE in live
    for on_a_page in (topics.ON_A_PAGE_OPEN_AND_SCROLL, topics.ON_A_PAGE_ALL):  # pressing and typing off, and on
        assert "with act or a screen job" in on_a_page and "an advert or a browser tab" in on_a_page
        assert "web.pick" in on_a_page and 'open \\"first\\" or \\"latest\\"'.replace("\\", "") in on_a_page
        assert "To scroll: web.scroll." in on_a_page
        assert len(on_a_page.encode()) <= 414  # re-read on every reply: keep it short (346, + 64 for part 2)
    for skills in (prompt._SKILLS_OPEN_AND_SCROLL, prompt._SKILLS_ALL):
        assert "A thing ON a web page is chosen by the page's structure, never by a click" in skills
        assert "web.scroll (amount" in skills
    summary = registry["web.pick"].summary
    assert "never by a click" in summary and "not act click" in summary
    assert "latest" in registry["web.search"].summary and "never an advert" in registry["web.search"].summary
    assert registry["web.pick"].risk({"which": "first"}, ctx()).level == "safe"


def test_the_video_summary_still_asks_first_exactly_as_before():
    # Its question belongs to the "always allow" work: nothing here may change it.
    risk = REGISTRY["web.video_summary"].risk({}, SkillContext(settings=SimpleNamespace(provider="gemini:x"),
                                                               secrets={"gemini": KEY}))
    assert (risk.level, risk.kind, risk.reason) == ("confirm", "network", video.ASK_GEMINI)
    ours = REGISTRY["web.video_summary"].risk({}, SkillContext(settings=SimpleNamespace(provider="gemini:x"),
                                                               secrets={"gemini": VOXLING_KEY}))
    assert (ours.level, ours.kind, ours.reason) == ("confirm", "network", video.ASK_VOXLING)
