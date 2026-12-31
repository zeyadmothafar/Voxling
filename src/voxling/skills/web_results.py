"""What ``web.search`` found: the results the search page shows, and the page to open for "open the best match".

On 21 Dec 2026 the user asked "open the Wikipedia page for the Roman Empire, scroll down to the section about its
fall and tell me what it says". ``web.search`` opened Google's results and returned only the search address, the
model may not guess a page's address, so it had no way to open the article and gave up. Now a search returns its
top results (title, real address, host), and ``open: "first"`` opens the best one in the same call.

Where the results come from:

1. **The results page the browser shows**, through UI Automation (``web_links.from_browser``): the page's links in
   the browser's (document) order, read when the browser's tab in front shows the search that was just opened (its
   host and its query). Search engines do not answer a program's own request with results (Google needs
   JavaScript, DuckDuckGo asks for a CAPTCHA, Bing answers with unrelated pages), so the page the user sees is the
   only reliable source. Nothing is clicked, scrolled or typed. Links to the search engine itself (its menus, more
   searches, pictures, maps, adverts through its click tracker) are left out; a link through a redirect is given
   with the address it leads to (``web_links.unwrap``).
2. **Wikipedia's own page**, for ``site: "wikipedia"`` with ``open``: ``https://<lang>.wikipedia.org/wiki/<Title>``
   is fetched (``web_read.fetch``, with the net guard) and opened only when it exists (its canonical address).
   When Wikipedia cannot be asked (a refusal or "too many requests"), its search page is opened in the browser
   instead, which goes straight to the article when one has that title; the article (or the results) is then read
   from the browser as above.

No result is ever made up: when none can be read, the result says so.

Privacy: the query is never logged; the log has the engine's host, how many results and how long it took.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from . import web_links, web_read

log = logging.getLogger("voxling.skills.web_results")

MAX_RESULTS = 8
YOUTUBE_RESULTS = 30  # of a YouTube results page: its shorts, channels and playlists are listed among the videos
WAIT_S = 10.0  # how long the results page may take to show in the browser
POLL_S = 0.5

# Why no results were read (the model says it in the user's language).
NO_BROWSER = "no browser window showing the search could be read"
NOT_SHOWN = "the results page did not show in the browser in time"
NONE_FOUND = "the results page showed no results"
NOT_A_LIST = "this kind of search shows its results as pictures or places on the screen, not as a list"

# Hosts that are never a result: the engines' adverts, caches and pictures.
_NEVER = re.compile(r"(?:^|\.)(?:gstatic\.com|googleusercontent\.com|googleadservices\.com|googlesyndication\.com|"
                    r"doubleclick\.net|bing\.net|duck\.ai|spreadprivacy\.com)$", re.I)
# The engine's own pages (its search, menus, sign-in, help, privacy): the engine's site itself and these names on
# it. Another of its sites is a result ("drive.google.com" for "Google Drive").
_ENGINE_OWN = frozenset({"www", "accounts", "support", "policies", "maps", "translate", "consent", "ogs", "lens",
                         "images", "news", "video", "videos", "webcache", "myactivity", "adservice", "login",
                         "account", "go", "help", "privacy", "html", "lite", "search", "r", "l", "t", "cc"})
_ENGINE_SITES = {"google": ("google",), "bing": ("bing", "microsoft", "live"), "duckduckgo": ("duckduckgo",),
                 "yahoo": ("yahoo",)}
# On a site's own search page: which of its links are results.
_RESULT_PATHS: dict[str, re.Pattern[str]] = {
    "youtube": re.compile(r"^/(?:watch$|shorts/|playlist$|@[^/]+/?$|channel/)"),
    "wikipedia": re.compile(r"^/wiki/(?!Main_Page$)[^:]+$"),
    "github": re.compile(r"^/(?!(?:search|topics|features|about|pricing|login|signup|marketplace|explore|settings|"
                         r"orgs|sponsors|collections|trending|enterprise|team|security|site|contact|issues|pulls|"
                         r"notifications|codespaces|customer-stories|readme|resources|solutions)/)[^/]+/[^/]+/?$"),
    "stackoverflow": re.compile(r"^/questions/\d+"),
    "reddit": re.compile(r"^/r/[^/]+/comments/"),
    "amazon": re.compile(r"/(?:dp|gp/product)/"),
    "news": re.compile(r"^/(?:read|articles|stories)/"),
}
_NOT_RESULT_TEXT = re.compile(r"^(?:translate this page|cached|similar|more results from\b.*|images for\b.*|"
                              r"videos?\b|see (?:more|all)\b.*|view (?:all|more)\b.*|next|previous|feedback|"
                              r"sign in|log in|privacy|terms|settings|help|all|images|news|maps|shopping|more|"
                              r"tools|\d+)$", re.I)
_CITE = re.compile(r"\s+(?:https?://\S+|(?:www\.)?[\w\-]+(?:\.[\w\-]+)+)\s*(?:›.*)?$|\s+https?://.*$|\s+›.*$")
_SITE_WORDS = frozenset({"wikipedia", "youtube", "imdb", "reddit", "github", "amazon", "linkedin", "facebook",
                         "instagram", "twitter", "britannica", "stackoverflow", "quora", "tripadvisor", "spotify"})


@dataclass
class Found:
    """What a search found: its results (``n``, ``title``, ``url``, ``host``), where they were read and why none
    were."""

    results: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""  # "browser" | "wikipedia"
    why: str = ""
    page_url: str = ""  # the page the browser showed (Wikipedia's search can go straight to the article)
    went_to_page: bool = False  # the search itself opened the page (Wikipedia's exact title)


# =========================================================================== which links are results


def _label(host: str) -> str:
    """The name part of a site: ``en.wikipedia.org`` -> ``wikipedia``, ``www.bbc.co.uk`` -> ``bbc``."""
    return web_links.site_of(host).split(".")[0]


def result_title(text: str, host: str) -> str:
    """A result's title from its link's words: Google's link also holds the site's name and its address
    ("Roman Empire - Wikipedia Wikipedia https://en.wikipedia.org › wiki › Roman_Empire")."""
    text = " ".join((text or "").split())
    cut = _CITE.sub("", text).strip() or text
    words = cut.split()
    label = _label(host)
    for k in (3, 2, 1):  # the site's name shown after the title ("... | Britannica Britannica")
        if len(words) > k and re.sub(r"[^a-z0-9]", "", "".join(words[-k:]).casefold()) == label:
            cut = " ".join(words[:-k]).rstrip(" -|·–—:")
            break
    else:  # the site's name and who posted it ("... YouTube · History Channel")
        m = None
        for m in re.finditer(r"\s(\S+)\s+·\s", cut):
            pass
        if m is not None and re.sub(r"[^a-z0-9]", "", m.group(1).casefold()) == label \
                and len(cut) - m.start() <= 60:
            cut = cut[: m.start()].rstrip(" -|·–—:")
    return cut[:200]


def results_from_links(links: list[web_links.Link], search_url: str, site: str = "web",
                       domain: str = "", marks: Any = (), limit: int = 0) -> list[dict[str, Any]]:
    """The results among a search page's links, in the page's order, each address once (with its best words). Never
    an advert: a link through an advert server, one in a block the page marks as paid, or one the page labels
    "Sponsored" (``marks``: the page's labels, ``web_links.Page.marks``). Each result says what it is (``kind``) and,
    where the page gives it, how old it is (``when``, ``age_days``)."""
    from dataclasses import replace

    from . import web_page

    search_host = (urlsplit(search_url).hostname or "").lower()
    pattern = _RESULT_PATHS.get(site) if site not in ("web", "") and not domain else None
    if site == "news" and search_host != "news.google.com":
        pattern = None  # a search engine's news results lead straight to their publishers
    cards = {web_links.page_key(c.url): c for c in web_page.cards([replace(l) for l in links], search_url, marks)}
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for link in sorted(links, key=lambda l: l.order):
        if not link.url or link.ad or web_page.ad_address(link.url):
            continue
        url = web_links.clean_url(web_links.news_target(web_links.unwrap(link.url)))
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host or web_page.ad_address(url):
            continue
        card = cards.get(web_links.page_key(url))
        if card is not None and (card.ad or card.out == "menu"):  # an advert, or a link of the page's own menus
            continue
        if pattern is not None:  # a site's own search: its result pages only
            if web_links.site_of(host) != web_links.site_of(search_host) or not pattern.search(unquote(parts.path)):
                continue
        else:
            if _NEVER.search(host) or _engine_own(host, search_host) or web_read.is_local_address(host):
                continue
            if domain and not (host == domain or host.endswith("." + domain)):
                continue
        title = result_title(link.text, host)
        if len(title) < 2 or _NOT_RESULT_TEXT.match(title):
            continue
        key = web_links.page_key(url)
        if key not in groups:
            groups[key] = {"title": title, "url": url, "host": host.removeprefix("www.")}
            if card is not None:
                if card.kind not in (web_page.PAGE, web_page.RESULT):
                    groups[key]["kind"] = card.kind
                if card.when:
                    groups[key]["when"] = card.when
                if card.age_days is not None:
                    groups[key]["age_days"] = round(card.age_days, 2)
            order.append(key)
        elif len(title) > len(groups[key]["title"]) and not title.startswith(groups[key]["title"] + " "):
            groups[key]["title"] = title  # Bing lists the site's name first, then the title
    return [{"n": i + 1, **groups[k]} for i, k in enumerate(order[:limit or MAX_RESULTS])]


def _engine_own(host: str, search_host: str) -> bool:
    """Is ``host`` one of the search engine's own pages (not a result)?"""
    engine = _label(search_host)
    sites = _ENGINE_SITES.get(engine, (engine,))
    if _label(host) not in sites:
        return False
    first = host.split(".")[0]
    if _label(host) != engine:  # Bing's links to Microsoft's privacy, terms and sign-in pages
        return first in ("go", "login", "account", "privacy")
    return host.count(".") <= 1 or web_links.site_of(host) == host or first in _ENGINE_OWN


def best(results: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    """The result to open for "open the best match": the first whose site the query names ("... Wikipedia",
    "... on IMDb"), else the first."""
    words = set(re.findall(r"[^\W_]+", (query or "").casefold()))
    for r in results:
        if _label(r.get("host") or "") in words:
            return r
    return results[0] if results else None


def _latest_of_kind(pool: list[dict[str, Any]], query: str, said: str = "") -> tuple[dict[str, Any], str] | None:
    """"The latest interview with ...", from a results page read in the browser: the newest video that is one by its
    title, else the closest one and that it is not. None when no kind of video was asked for."""
    from . import web_page, youtube_kind

    ask = youtube_kind.ask_of(query, said=said)
    if not ask:
        return None
    judge = youtube_kind.Judge(ask)
    by_url = {str(r.get("url")): r for r in pool}
    cards = []
    for r in pool:
        age = r.get("age_days")
        cards.append(web_page.Card(str(r.get("title") or ""), str(r.get("url")), web_page.VIDEO, order=len(cards),
                                   age_days=float(age) if isinstance(age, (int, float)) else None,
                                   when=str(r.get("when") or ""),
                                   extra={k: r[k] for k in ("channel", "length", "live") if r.get(k)}))
    judge.add(cards)
    pick = next(iter(judge.ranked()), cards[0])
    return by_url[pick.url], judge.why(pick)


def choose_result(results: list[dict[str, Any]], query: str, *, site: str = "web", nth: int = 1,
                  latest: bool = False, said: str = "") -> tuple[dict[str, Any] | None, str]:
    """(the result to open, why it) for "open the first / the third / the latest": on YouTube only a video counts
    (never a short, a channel or a playlist); "latest" is the newest by the age the page gives each result."""
    pool = [r for r in results if r.get("kind") == "video"] if site == "youtube" else list(results)
    what = "video" if site == "youtube" else "result"
    if not pool:
        return None, f"the results hold no {what}"
    if latest and site == "youtube":
        by_kind = _latest_of_kind(pool, query, said)
        if by_kind is not None:
            return by_kind
    if latest:
        dated = [r for r in pool if isinstance(r.get("age_days"), (int, float))]
        if not dated:
            return pool[0], f"the page gives no dates, so this is its first {what}, not surely the newest"
        pick = min(dated, key=lambda r: (r["age_days"], pool.index(r)))
        return pick, f'the newest of the {len(dated)} dated {what}s on the page ("{pick.get("when") or ""}")'
    if nth and nth != 1:
        index = nth - 1 if nth > 0 else len(pool) + nth
        if not 0 <= index < len(pool):
            return None, f"the page shows only {len(pool)} {what}{'s' if len(pool) != 1 else ''}"
        return pool[index], f"{what} number {index + 1} on the page"
    pick = best(pool, query)
    return pick, (f"the first {what} on the page" if pick is pool[0] else "the result from the site the search names")


# =========================================================================== reading the results page


def _query_of(url: str) -> str:
    for key, value in parse_qsl(urlsplit(url).query):
        if key in ("q", "search_query", "search", "k", "query", "p"):
            return " ".join(value.casefold().split())
    return ""


def _shows_search(page_url: str, search_url: str) -> bool:
    """Does the browser's page show the search just opened (its site, and its words when the address has them)?
    Wikipedia's search may have gone straight to an article: that counts too."""
    page, want = urlsplit(page_url), urlsplit(search_url)
    if _label(page.hostname or "") != _label(want.hostname or ""):
        return False
    wanted = _query_of(search_url)
    shown = _query_of(page_url)
    if wanted and shown:
        return shown == wanted
    if not (wanted and "wikipedia" in (want.hostname or "") and page.path.startswith("/wiki/")):
        return False
    # Its search went to an article: one named like the query (not another article that was in front before).
    return web_read.match_heading(wanted, [unquote(page.path[6:]).replace("_", " ")]) == 0


def _read_browser(search_url: str, site: str, domain: str, app: str) -> Found:
    """Wait for the browser's tab in front to show the search, then read its results."""
    if not web_links._browser_windows(app):
        return Found(why=NO_BROWSER)
    deadline = CLOCK() + WAIT_S
    seen: list[dict[str, Any]] = []
    page = None
    uia = web_read.UIA()
    try:
        while True:
            page = web_links.from_browser(uia, only=app, outline=True)
            if page.url and _shows_search(page.url, search_url):
                wiki = "wikipedia" in (urlsplit(page.url).hostname or "")
                path = urlsplit(page.url).path
                if wiki and path.startswith("/wiki/") and ":" not in unquote(path):
                    title = re.sub(r"\s+-\s+Wikipedia$", "", page.title or "").strip()
                    url = web_links.clean_url(page.url)
                    return Found([{"n": 1, "title": title or unquote(path[6:]).replace("_", " "), "url": url,
                                   "host": (urlsplit(url).hostname or "")}], "browser", page_url=url,
                                 went_to_page=True)
                found = results_from_links(page.links, search_url, site, domain, page.marks,
                                           limit=YOUTUBE_RESULTS if site == "youtube" else 0)
                if found and len(found) <= len(seen):
                    break  # the same as a moment ago: the page has finished showing them
                seen = found or seen
            if CLOCK() >= deadline:
                break
            SLEEP(POLL_S)
    finally:
        try:
            uia.close()
        except Exception:  # noqa: BLE001
            pass
    if seen:
        return Found(seen, "browser", page_url=page.url if page else "")
    if page is None or not page.url or not _shows_search(page.url, search_url):
        return Found(why=NOT_SHOWN)
    return Found(why=NONE_FOUND, page_url=page.url)


def _read_results(search_url: str, site: str, domain: str, app: str) -> Found:
    if site in ("images", "maps"):
        return Found(why=NOT_A_LIST)
    started = time.perf_counter()
    try:
        found = _read_browser(search_url, site, domain, app)
    except Exception:  # noqa: BLE001
        log.exception("search results could not be read")
        found = Found(why=NO_BROWSER)
    log.info("web.search: %d result(s) read on %s (%s), %.2f s", len(found.results),
             (urlsplit(search_url).hostname or "?"), found.source or found.why, time.perf_counter() - started)
    return found


# =========================================================================== Wikipedia


@dataclass
class Article:
    url: str = ""  # its real (canonical) address; "" when it does not exist or could not be checked
    title: str = ""
    missing: bool = False  # Wikipedia said there is no such page
    disambiguation: bool = False  # a list of pages with that name
    why: str = ""


_CANONICAL = re.compile(r"<link[^>]+rel=[\"']canonical[\"'][^>]*href=[\"']([^\"']+)[\"']", re.I)
_TITLE = re.compile(r"<title>(.*?)</title>", re.I | re.S)


def wikipedia_lang(query: str) -> str:
    """The Wikipedia to ask: Arabic for a query in Arabic script, else English."""
    return "ar" if re.search(r"[\u0600-\u06ff]", query or "") else "en"


def article_address(query: str, lang: str = "en") -> str:
    """``https://<lang>.wikipedia.org/wiki/<Title>`` for a query that names an article ("roman empire")."""
    title = " ".join((query or "").split()).strip(" .")
    title = title[:1].upper() + title[1:]
    return f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="_(),'-.~")


def _fetch_article(query: str, lang: str) -> Article:
    url = article_address(query, lang)
    client = web_read._client()
    try:
        final, ctype, body = web_read.fetch(client, url)
    except web_read.FetchFailed as exc:
        return Article(missing=exc.why == web_read.NOT_FOUND, why=exc.why)
    finally:
        client.close()
    m = _CANONICAL.search(body[:200_000])
    real = m.group(1).replace("&amp;", "&") if m else final
    host = (urlsplit(real).hostname or "").lower()
    if not host.endswith("wikipedia.org") or not urlsplit(real).path.startswith("/wiki/"):
        return Article(why="Wikipedia answered with another page")
    t = _TITLE.search(body[:200_000])
    title = re.sub(r"\s+[-–—]\s+(?:Wikipedia|ويكيبيديا).*$", "", " ".join(t.group(1).split()) if t else "").strip()
    head = body[:400_000]
    # Its own box or category ("mw-disambig" alone is only a link to one, as in "For other uses, see ...").
    disamb = 'id="disambigbox"' in head or '"Disambiguation pages"' in head or '"All disambiguation pages"' in head
    web_read.remember_page(url, real, ctype, body)  # web.read of the same page straight after uses this copy
    return Article(real, title or unquote(urlsplit(real).path[6:]).replace("_", " "), disambiguation=disamb)


# Tests replace these; they are looked up at call time.
READ: Callable[[str, str, str, str], Found] = _read_results
ARTICLE: Callable[[str, str], Article] = _fetch_article
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
