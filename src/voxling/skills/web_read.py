"""``web.read``: the main text of several web pages in one call.

Pages are given as addresses (``urls``) or as "the tabs" (``tabs``): the ones this job opened. Each page comes
back as its title, its site (host) and its main text, cleaned of menus, adverts, cookie banners and comments,
capped at ``page_chars`` (about 8,000 characters; ``cut`` says when it was shortened). A job such as "summarise
these five articles" is one call here instead of select-all, copy and a clipboard question for every page.

How a page is read:

1. **Fetched** over HTTPS with a normal browser's user agent (three at a time, ``FETCH_TIMEOUT_S`` each), and its
   readable text taken from the HTML (``readable``): the article's ``articleBody`` when the page publishes one,
   else the paragraphs of its ``<article>`` or ``<main>``, without navigation, headers, footers, sidebars, share
   bars, related links, forms and comments.
2. **From the browser**, when the fetch is refused (401, 403, 429), lands on a sign-in or consent page (too little
   text) or cannot reach the site, and the page is open in a tab: the text the browser already shows, through
   the page's UI Automation document (Text pattern). No key is pressed and nothing is copied, and the site is
   not asked again. A refused page that is not open in a tab is reported as not read; it is never retried.

Which tabs may be looked at is decided first (``web_tabs.Reach``): the ones this conversation opened, or the user's
own when their words are about their open tabs ("summarise my open tabs"), or the tab in front ("this page"). No other
tab is selected or read, also when a page given by its address could not be fetched. A tab of the job that shows
something else by now is left alone, and the result says so.

Tabs are listed through UI Automation (``list_tabs``): the tab strip's names, and each such tab's address from the
address bar (a tab that is not in front is selected for a moment, then the tab that was in front is selected
again); before a tab's text is read, the address bar must still show that address. The browser's own pages (new
tab, settings) are left out, and so are mail, calendar and other signed-in sites (``browsers.SIGNED_IN_SITES``) and
pages on this PC or the local network: those are read only when named.

A page that sends the browser on with a ``<meta http-equiv="refresh">`` or a one-line script
(``location.replace(...)``, as news aggregators' "read" links do) is followed there, like an HTTP redirect.

One part of a page (``section``: "fall" for "the section about its fall") is the text under the heading whose words
match best, down to the next heading of the same or a higher level (``section_of``; from the browser, the page's
text split at the headings UI Automation lists). No heading that matches: the page's headings come back instead, so
the model can ask or pick, and never answers from memory. ``scroll`` also scrolls the browser's tab in front to that
heading when it shows the page (the heading's ScrollItem pattern: no click, key or wheel), best-effort.

When a page is read for a link of ``web.links`` (``HINTS``: its headline), the headline is in the result, a page that
could not be fetched is read from the open tab that shows that headline even when the tab's address is not the
link's (the link went through a redirect), and a page that was not read is named by its headline.

Privacy: the pages stay on this PC except the text the model gets in the result. The log has each page's host and
path (never the query, a title or any text), so a failed read can be traced.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Iterable
from urllib.parse import urljoin, urlsplit

from voxling.core import access, net_guard, private
from voxling.core.text import N_

from . import app_rules, browsers, web_tabs
from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .web import Refused, is_local_address, normalize_url, stays_here

log = logging.getLogger("voxling.skills.web_read")

MAX_PAGES = 10
PAGE_CHARS = 8_000  # each page's text, by default
PAGE_CHARS_MIN, PAGE_CHARS_MAX = 1_000, 12_000
TOTAL_CHARS = 48_000  # every page's text together, so a long list still fits the model's context
FETCH_TIMEOUT_S = 12.0
CONNECT_TIMEOUT_S = 6.0
PARALLEL = 3  # pages fetched at the same time
MAX_BYTES = 4_000_000  # of one page's HTML
MAX_REDIRECTS = 6
MIN_TEXT = 200  # less readable text than this: a sign-in, consent or empty page
TAB_WAIT_S = 0.15  # after selecting a tab, before its address bar is read
TAB_SHOWS_S = 1.0  # how long a selected tab may take to show its address before its text is read
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
    "Accept-Language": "en-US,en;q=0.9",
}

# Why a page was not read (the model says it in the user's language).
REFUSED = "the site refused automatic reading"
BUSY = "the site asked to slow down (too many requests)"
NOT_FOUND = "the page was not found"
SITE_ERROR = "the site had an error"
TOO_SLOW = "the site took too long to answer"
UNREACHABLE = "Voxling could not reach the site"
TOO_LITTLE = "the page had almost no text (it may need a sign-in or a cookie choice)"
NOT_A_PAGE = "it is not a web page Voxling can read (a PDF, a picture or a download)"
LOCAL_REDIRECT = "it sent Voxling to an address on this PC or the local network"
LOCAL_NAME = ("its name leads to an address on this PC or the local network, so Voxling did not open it; only a "
              "local address the user gives themselves is read")

NOTHING_TO_READ = N_("Say which pages to read: their addresses, or the tabs that are open.")  # tr: why a step did not work
NO_TABS = N_("No browser tabs with web pages are open.")  # tr: why a step did not work
NO_JOB_TABS = N_("Voxling reads only the tabs it opened for this. To have it read yours, say \"my open tabs\".")  # tr: why a step did not work
NONE_READ = N_("Voxling could not read any of those pages.")  # tr: why a step did not work
NO_SECTION = N_("That page has no section by that name.")  # tr: why a step did not work

# While a whole job reads the links web.links found: each address's headline (``read_pages``).
HINTS: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("voxling_web_read_hints", default=None)


def short_address(url: str) -> str:
    """Host and path, never the query or fragment (for logs and receipts): ``news.yahoo.com/senate-passes...``."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").removeprefix("www.")
    path = parts.path.rstrip("/")
    if len(path) > 70:
        path = path[:69] + "…"
    return f"{host}{path}" if host else str(url or "")[:40]


# =========================================================================== reading HTML

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "embed",
                        "nav", "footer", "aside", "form", "button", "select", "textarea", "label", "header",
                        "figure", "dialog", "menu", "math", "video", "audio", "picture", "map"})
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                   "track", "wbr"})
_BLOCKS = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "td", "th", "dd", "dt",
                     "div", "section", "article", "main", "tr", "table", "ul", "ol", "dl", "figcaption", "body",
                     "address", "details", "summary", "center"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_SELF_CLOSING = frozenset({"p", "li", "td", "th", "tr", "dt", "dd", "option"})  # a second one closes the first
_JUNK_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary", "search", "dialog", "alertdialog",
                         "menu", "menubar", "toolbar", "form"})
_JUNK_NAME = re.compile(
    r"(?:^|[\s_\-])(?:comments?|commentlist|discussion|nav|navbar|navigation|menu|footer|header|masthead|sidebar|"
    r"aside|share|sharing|social|related|recommend(?:ed|ations?)?|promo(?:tion)?s?|advert\w*|ads?|ad-?slot|"
    r"sponsor\w*|cookies?|consent|gdpr|subscribe|subscription|newsletter|signup|sign-up|login|banner|breadcrumbs?|"
    r"popup|modal|overlay|outbrain|taboola|disqus|toolbar|most-?read|trending|more-?stories|paywall|skip-?link|"
    r"visually-?hidden|sr-only|screen-?reader-?text)(?:$|[\s_\-])", re.I)
_JUNK_LINE = re.compile(
    r"^(?:advertisement|advertising|ad|sponsored(?: content)?|share(?: this(?: article| story)?)?|"
    r"(?:read|see|show|load) more|related(?: articles| stories)?|subscribe\b.*|sign (?:up|in)\b.*|log ?in\b.*|"
    r"cookies?\b.*|accept(?: all)?(?: cookies)?|reject(?: all)?|©.*|\(c\) .*|copyright\b.*|"
    r"all rights reserved.*|follow us\b.*|skip to (?:main )?content|loading\W*|menu|close|search|"
    r"back to top|print|email|comments?(?: \(\d+\))?|\d+ comments?)$", re.I)
_SENTENCE_END = re.compile(r"[.!?:;\"'”’)\]…»。؟]$")
_SPACE = re.compile(r"\s+")


@dataclass
class _Block:
    text: str
    tag: str
    area: str  # article | main | body
    link_chars: int


@dataclass
class Readable:
    """What ``readable`` found in a page's HTML."""

    title: str = ""
    site: str = ""
    text: str = ""
    paragraphs: int = 0


class _Reader(HTMLParser):
    """Text blocks of a page, with where each sits (article, main, body) and how much of it is links."""

    def __init__(self, strict: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.strict = strict  # class and id names like "sidebar" or "share" hide their element
        self.stack: list[tuple[str, bool, str]] = []  # (tag, skipped, "article" | "main" | "")
        self.skipping = 0
        self.article = 0
        self.main = 0
        self.links = 0
        self.buf: list[str] = []
        self.buf_links = 0
        self.blocks: list[_Block] = []
        self.block_tag = "div"
        self.title_parts: list[str] = []
        self.in_title = False
        self.h1 = ""
        self.h1_open = False
        self.h1_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.ld_open = False
        self.ld_parts: list[str] = []
        self.ld: list[str] = []

    # -------------------------------------------------------------- structure

    def _area(self) -> str:
        return "article" if self.article else "main" if self.main else "body"

    def flush(self) -> None:
        text = _SPACE.sub(" ", "".join(self.buf)).strip()
        if text:
            self.blocks.append(_Block(text, self.block_tag, self._area(), self.buf_links))
        self.buf, self.buf_links = [], 0

    def _skip(self, tag: str, a: dict[str, str]) -> bool:
        if "hidden" in a or a.get("aria-hidden", "").lower() == "true":
            return True
        style = a.get("style", "").replace(" ", "").lower()
        if "display:none" in style or "visibility:hidden" in style:
            return True
        if tag == "header" and self.article:
            return False  # the article's own header: its headline
        if tag in _SKIP_TAGS:
            return True
        if a.get("role", "").lower() in _JUNK_ROLES:
            return True
        if not self.strict or tag in ("article", "main", "body", "html", "p", "h1", "h2", "h3"):
            return False  # an article's own class ("article-header-share" aside) never hides the article
        names = f"{a.get('class', '')} {a.get('id', '')}"
        return bool(names.strip()) and bool(_JUNK_NAME.search(names))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:title", "og:site_name", "twitter:title", "application-name") and a.get("content"):
                self.meta.setdefault(key, a["content"])
            return
        if tag == "script":
            a = {k.lower(): (v or "") for k, v in attrs}
            if "ld+json" in a.get("type", "").lower():
                self.ld_open, self.ld_parts = True, []
        if tag == "title" and not self.stack_has("svg"):
            self.in_title = True
        if tag == "br":
            if not self.skipping:
                self.buf.append(" ")
            return
        if tag in _VOID:
            return
        if tag in _SELF_CLOSING and self.stack and self.stack[-1][0] == tag:
            self._close(tag)
        a = {k.lower(): (v or "") for k, v in attrs}
        skip = self._skip(tag, a)
        if tag in _BLOCKS and not self.skipping:
            self.flush()
            self.block_tag = tag
        role = a.get("role", "").lower()
        kind = "article" if tag == "article" or role == "article" else "main" if tag == "main" or role == "main" \
            else ""
        self.stack.append((tag, skip, kind))
        if skip:
            self.skipping += 1
        if kind == "article":
            self.article += 1
        elif kind == "main":
            self.main += 1
        if tag == "a":
            self.links += 1
        elif tag == "h1" and not self.h1 and not self.skipping:
            self.h1_open, self.h1_parts = True, []

    def stack_has(self, tag: str) -> bool:
        return any(t == tag for t, _s, _k in self.stack)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _VOID or tag == "meta":
            self.handle_starttag(tag, attrs)
        # <div/> and the like: nothing inside, nothing to do

    def _close(self, tag: str) -> None:
        while self.stack:
            top, skip, kind = self.stack.pop()
            if top in _BLOCKS and not self.skipping:
                self.flush()
            if skip:
                self.skipping -= 1
            if kind == "article":
                self.article -= 1
            elif kind == "main":
                self.main -= 1
            if top == "a":
                self.links -= 1
            elif top == "h1" and self.h1_open:
                self.h1_open = False
                self.h1 = _SPACE.sub(" ", "".join(self.h1_parts)).strip()
            if top == tag:
                break
            if top in _BLOCKS and not self.skipping:
                self.block_tag = "div"
        if tag in _BLOCKS and not self.skipping:
            self.flush()
            self.block_tag = "div"

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "script" and self.ld_open:
            self.ld_open = False
            self.ld.append("".join(self.ld_parts))
        if tag == "title":
            self.in_title = False
        if tag in _VOID:
            return
        if self.stack_has(tag):
            self._close(tag)

    def handle_data(self, data: str) -> None:
        if self.ld_open:
            self.ld_parts.append(data)
            return
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.skipping:
            return
        self.buf.append(data)
        if self.links:
            self.buf_links += len(data.strip())
        if self.h1_open:
            self.h1_parts.append(data)

    def close(self) -> None:
        super().close()
        self._close("\0")  # whatever is still open
        self.flush()


def _ld_article(raw: list[str]) -> tuple[str, str]:
    """(headline, articleBody) of the page's JSON-LD article, when it publishes one."""
    best = ("", "")

    def walk(node: Any, depth: int = 0) -> None:
        nonlocal best
        if depth > 6:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, depth + 1)
        elif isinstance(node, dict):
            body = node.get("articleBody")
            if isinstance(body, str) and len(body) > len(best[1]):
                head = node.get("headline") or node.get("name") or ""
                best = (str(head) if isinstance(head, str) else "", body)
            for key in ("@graph", "mainEntity", "mainEntityOfPage", "hasPart"):
                if key in node:
                    walk(node[key], depth + 1)

    for text in raw:
        try:
            walk(json.loads(text.strip()))
        except (ValueError, TypeError, RecursionError):
            continue
    return best


def _keep(block: _Block) -> bool:
    text = block.text
    if len(text) < 2 or _JUNK_LINE.match(text):
        return False
    if block.link_chars and block.link_chars / max(1, len(text)) > 0.5:
        return False  # a list of links: menus, "related", tags
    if block.tag in _HEADINGS:
        return len(text) <= 300
    if len(text) < 40 and not _SENTENCE_END.search(text) and block.tag not in ("p", "blockquote", "pre"):
        return False  # a label, a date line or a button's words
    return True


def _clean_title(title: str, site: str) -> str:
    title = _SPACE.sub(" ", title or "").strip()
    if site and title.casefold().endswith(site.casefold()) and len(title) > len(site) + 3:
        title = re.sub(r"\s*[|\-–—:·]\s*$", "", title[: -len(site)]).strip()
    return title


def readable(html_text: str) -> Readable:
    """The title and main text of a page's HTML (see the module docstring). A page whose wrapper's class names
    look like a sidebar or a menu ("layout-with-sidebar") is read again without looking at class names."""
    found = _readable(html_text, strict=True)
    if len(found.text) < MIN_TEXT:
        loose = _readable(html_text, strict=False)
        if len(loose.text) > len(found.text):
            return loose
    return found


def _readable(html_text: str, *, strict: bool) -> Readable:
    reader = _Reader(strict)
    try:
        reader.feed(html_text)
        reader.close()
    except Exception:  # noqa: BLE001 - a broken page: whatever was read before the break
        log.debug("the page's HTML could not be read to the end", exc_info=True)
        reader.flush()
    blocks = reader.blocks
    sizes = {"article": 0, "main": 0, "body": 0}
    for b in blocks:
        sizes[b.area] += len(b.text)
    if sizes["article"] >= 300:
        chosen = [b for b in blocks if b.area == "article"]
    elif sizes["main"] >= 300:
        chosen = [b for b in blocks if b.area in ("main", "article")]
    else:
        chosen = blocks
    seen: set[str] = set()
    paragraphs: list[str] = []
    for b in chosen:
        if not _keep(b) or b.text in seen:
            continue
        seen.add(b.text)
        paragraphs.append(b.text)
    # A heading left at the end, with nothing under it, belongs to whatever comes after the article.
    while paragraphs and len(paragraphs[-1]) < 120 and not _SENTENCE_END.search(paragraphs[-1]):
        paragraphs.pop()
    text = "\n\n".join(paragraphs)
    headline, body = _ld_article(reader.ld)
    if body:
        body_paras = [p for p in (_SPACE.sub(" ", x).strip() for x in re.split(r"\n\s*\n|\r?\n", body)) if p]
        body_text = "\n\n".join(body_paras)
        if len(body_text) >= max(MIN_TEXT, 0.6 * len(text)):
            text, paragraphs = body_text, body_paras
    site = reader.meta.get("og:site_name") or reader.meta.get("application-name") or ""
    title = (reader.meta.get("og:title") or headline or reader.h1 or reader.meta.get("twitter:title")
             or "".join(reader.title_parts))
    return Readable(_clean_title(title, site), _SPACE.sub(" ", site).strip(), text, len(paragraphs))


# =========================================================================== one section of a page

_SECTION_STOP = frozenset({"the", "a", "an", "of", "and", "its", "it", "his", "her", "their", "about", "on", "in",
                           "to", "for", "section", "part", "chapter", "heading", "page", "article", "what", "says",
                           "el", "la", "los", "las", "de", "del", "sobre", "le", "les", "des", "du", "het", "een",
                           "van", "over", "عن", "قسم", "جزء", "في", "من"})
_EDIT_MARK = re.compile(r"^\[\s*(?:edit|edit source|modifier|editar|bewerken|تعديل)\s*\]$", re.I)
_NOTE_MARK = re.compile(r"\s*\[(?:\d{1,3}|[a-z]|note \d+|citation needed|nb \d+)\]", re.I)


@dataclass
class Section:
    """What ``section_of`` found: the heading it matched and the text under it ("" when no heading matched)."""

    heading: str = ""
    text: str = ""
    headings: list[str] = field(default_factory=list)  # every heading of the page, for "which one?"


def _section_words(text: str) -> list[str]:
    words = [w for w in re.findall(r"[^\W_]+", (text or "").casefold()) if w not in _SECTION_STOP]
    return words or re.findall(r"[^\W_]+", (text or "").casefold())


def _same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    stem = min(len(a), len(b), 5)
    return a[:stem] == b[:stem]  # "falls" and "fall", "declining" and "decline"


def match_heading(wanted: str, headings: list[str], title: str = "") -> int:
    """The index of the heading ``wanted`` names (its words, e.g. "fall" or "the section about its fall"), -1 for
    none: the most of its words, then the fewest other words, then the first. Words of the page's ``title`` count
    half ("Fall of the Western Roman Empire" on the page "Roman Empire" is about the fall, not the whole page)."""
    want = _section_words(wanted)
    if not want:
        return -1
    common = set(_section_words(title)) if title else set()
    weight = {w: 0.5 if any(_same_word(w, c) for c in common) else 1.0 for w in want}
    total = sum(weight.values())
    best, score = -1, (0.0, 0.0)
    for i, heading in enumerate(headings):
        have = _section_words(heading)
        if not have:
            continue
        hits = sum(weight[w] for w in want if any(_same_word(w, h) for h in have))
        s = (hits / total, -len(have))
        if hits and s > score:
            best, score = i, s
    return best if score[0] >= 0.5 else -1


def _tidy_section(lines: list[str]) -> str:
    out = []
    for line in lines:
        line = _NOTE_MARK.sub("", line).strip()
        if line and not _EDIT_MARK.match(line):
            out.append(line)
    return "\n\n".join(out)


def section_of(html_text: str, wanted: str) -> Section:
    """The part of a page under the heading ``wanted`` names, down to the next heading of the same or a higher
    level (its subsections included, each under its own heading line)."""
    reader = _Reader(True)
    try:
        reader.feed(html_text)
        reader.close()
    except Exception:  # noqa: BLE001 - a broken page: the blocks read before the break
        reader.flush()
    blocks = reader.blocks
    if sum(len(b.text) for b in blocks if b.area != "body") >= 300:
        blocks = [b for b in blocks if b.area != "body"]  # the article itself, not the menus around it
    heads = [i for i, b in enumerate(blocks) if b.tag in _HEADINGS and len(b.text) <= 300]
    names = [blocks[i].text for i in heads]
    found = Section(headings=list(dict.fromkeys(names)))
    title = next((blocks[i].text for i in heads if blocks[i].tag == "h1"), "")
    if any(blocks[i].tag != "h1" for i in heads):  # the page's own title is not one of its sections
        heads = [i for i in heads if blocks[i].tag != "h1"]
        names = [blocks[i].text for i in heads]
    at = match_heading(wanted, names, title)
    if at < 0:
        return found
    start = heads[at]
    level = int(blocks[start].tag[1])
    lines: list[str] = []
    for b in blocks[start + 1:]:
        if b.tag in _HEADINGS and int(b.tag[1]) <= level:
            break
        if b.tag in _HEADINGS or _keep(b):
            lines.append(b.text)
    found.heading, found.text = blocks[start].text, _tidy_section(lines)
    return found


def section_in_text(text: str, headings: list[tuple[str, int]], wanted: str) -> Section:
    """The same from a browser's view of the page: its text (``document_text``) and its headings
    (``document_headings``): the lines from the heading ``wanted`` names to the next one of the same or a higher
    level."""
    names = [h for h, _level in headings]
    found = Section(headings=list(dict.fromkeys(names)))
    title = next((h for h, level in headings if level == 1), "")
    pool = [(i, h) for i, (h, level) in enumerate(headings) if level != 1] or list(enumerate(names))
    at = match_heading(wanted, [h for _i, h in pool], title)
    if at < 0:
        return found
    heading, level = headings[pool[at][0]]
    lines = [_SPACE.sub(" ", raw).strip() for raw in re.split(r"\r\n|\r|\n|\u2029|\u2028", text or "")]
    levels = {h.casefold(): lv for h, lv in headings}

    def level_of(line: str) -> int:
        key = line.casefold()
        if key in levels:
            return levels[key]
        return next((lv for h, lv in levels.items() if key.startswith(h) and len(key) <= len(h) + 12), 0)

    # The heading's words can also stand in a table of contents: the place with the most text under it counts.
    body: list[str] = []
    for i, line in enumerate(lines):
        if level_of(line) == 0 or not (line.casefold() == heading.casefold() or
                                       line.casefold().startswith(heading.casefold())):
            continue
        under: list[str] = []
        for nxt in lines[i + 1:]:
            lv = level_of(nxt)
            if lv and lv <= level:
                break
            under.append(nxt)
        if sum(len(u) for u in under) > sum(len(b) for b in body):
            body = under
    if not body:
        return found
    found.heading, found.text = heading, _tidy_section([l for l in body if len(l) >= 2])
    return found


def plain_text(text: str) -> str:
    """Text a browser shows (its UI Automation document), tidied: one paragraph per line, without the short
    lines that are menus and buttons."""
    lines: list[str] = []
    seen: set[str] = set()
    for raw in re.split(r"\r\n|\r|\n|\u2029|\u2028", text or ""):
        line = _SPACE.sub(" ", raw.replace("\ufffc", " ")).strip()
        if len(line) < 3 or _JUNK_LINE.match(line):
            continue
        if len(line) < 25 and not _SENTENCE_END.search(line):
            continue
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return "\n\n".join(lines)


def cap(text: str, limit: int) -> tuple[str, bool]:
    """``text`` cut to at most ``limit`` characters at a paragraph (or sentence) end; True when it was cut."""
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    for mark in ("\n\n", ". ", "? ", "! ", "\n", " "):
        at = head.rfind(mark)
        if at >= limit * 0.6:
            return head[: at + (1 if mark.strip() else 0)].rstrip(), True
    return head.rstrip(), True


# =========================================================================== fetching


class FetchFailed(Exception):
    def __init__(self, why: str, status: int = 0, fallback: bool = True) -> None:
        super().__init__(why)
        self.why, self.status, self.fallback = why, status, fallback


def _charset(content_type: str, head: bytes) -> str:
    m = re.search(r"charset=[\"']?([\w\-:.]+)", content_type or "", re.I)
    if not m:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-:.]+)", head[:4096], re.I)
        if m:
            return m.group(1).decode("ascii", "ignore") or "utf-8"
        return "utf-8"
    return m.group(1)


def _local_ip(address: str) -> bool:
    """For the pinned transport: is an address a name resolved to on this PC or the local network?"""
    return is_local_address(address) or net_guard.tunnels_local(address)


def _client(allow: Iterable[str] = ()) -> Any:
    """The client every page is fetched with. Its transport resolves each host before each request (every
    redirect hop), refuses a name that leads to this PC or the local network, and connects to exactly the address
    it checked (``core.net_guard``). ``allow``: local hosts the user named and was asked about."""
    import httpx

    transport = net_guard.PinnedTransport(allow=allow, local=_local_ip)
    return httpx.Client(timeout=httpx.Timeout(FETCH_TIMEOUT_S, connect=CONNECT_TIMEOUT_S), headers=HEADERS,
                        follow_redirects=False, transport=transport, trust_env=False)


def local_hosts(urls: Iterable[str]) -> frozenset[str]:
    """The hosts of ``urls`` that are on this PC or the local network by their name or address: the ones the
    risk check asked the user about before reading."""
    hosts = ((urlsplit(u).hostname or "").lower() for u in urls)
    return frozenset(h for h in hosts if h and is_local_address(h))


def fetch(client: Any, url: str, *, local_ok: Iterable[str] = ()) -> tuple[str, str, str]:
    """(final url, content type, text) of a page, or raise ``FetchFailed``. Redirects are followed by hand so a
    public page can never send Voxling to an address on this PC or the local network. ``local_ok``: the local
    hosts the user named (``local_hosts``); every other host must be public by name and by what it resolves to
    (the client's transport checks that and pins the connection)."""
    import httpx

    allowed = frozenset(str(h).lower() for h in local_ok) if not isinstance(local_ok, bool) else frozenset()
    started = time.monotonic()
    for _hop in range(MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise FetchFailed(NOT_A_PAGE, fallback=False)
        if private.local_only() and not private.on_this_pc(url):  # an open tab is still read from the browser
            raise FetchFailed(private.BLOCKED)
        if is_local_address(parts.hostname) and parts.hostname.lower() not in allowed:
            raise FetchFailed(LOCAL_REDIRECT, fallback=False)
        try:
            with client.stream("GET", url) as r:
                code = r.status_code
                if code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                if code in (401, 403, 451):
                    raise FetchFailed(REFUSED, code)
                if code == 429:
                    raise FetchFailed(BUSY, code)
                if code in (404, 410):
                    raise FetchFailed(NOT_FOUND, code, fallback=False)
                if code >= 500:
                    raise FetchFailed(SITE_ERROR, code)
                if code >= 300:
                    raise FetchFailed(f"the site answered {code}", code)
                ctype = r.headers.get("content-type", "").lower()
                if ctype and not any(k in ctype for k in ("html", "xml", "text/plain")):
                    raise FetchFailed(NOT_A_PAGE, code, fallback=False)
                body = bytearray()
                for chunk in r.iter_bytes():
                    body.extend(chunk)
                    if len(body) >= MAX_BYTES:
                        break
                    if time.monotonic() - started > FETCH_TIMEOUT_S * 1.5:
                        raise FetchFailed(TOO_SLOW)
                raw = bytes(body)
                try:
                    text = raw.decode(_charset(ctype, raw), errors="replace")
                except LookupError:  # an unknown charset name
                    text = raw.decode("utf-8", errors="replace")
                return url, ctype, text
        except FetchFailed:
            raise
        except net_guard.LocalAddress:
            log.info("web.read: %s resolves to a local address; not read", parts.hostname)
            raise FetchFailed(LOCAL_NAME if _hop == 0 else LOCAL_REDIRECT, fallback=False) from None
        except httpx.TimeoutException:
            raise FetchFailed(TOO_SLOW) from None
        except (httpx.HTTPError, OSError, ValueError):
            raise FetchFailed(UNREACHABLE) from None
    raise FetchFailed(UNREACHABLE)


# =========================================================================== the browser's tabs


BROWSER_APPS = {"chrome": "Chrome", "msedge": "Edge", "brave": "Brave", "opera": "Opera", "firefox": "Firefox",
                "vivaldi": "Vivaldi", "chromium": "Chromium"}
_ADDRESS_NAME = re.compile(r"address|url|location|search with|enter address|omnibox|عنوان|شريط", re.I)
_BROWSER_PAGE = re.compile(r"^(?:chrome|edge|brave|opera|vivaldi|about|file|view-source|chrome-extension|"
                           r"moz-extension|devtools|data|javascript|blob):", re.I)


@dataclass
class OpenTab:
    """One open tab: its window, its name in the tab strip and its address ("" when unknown)."""

    hwnd: int
    browser: str
    title: str
    url: str = ""
    front: bool = False  # the tab in front in its window
    element: Any = field(default=None, repr=False)
    back: Any = field(default=None, repr=False)  # the tab that was in front in its window, to select again
    mark: web_tabs.Mark | None = None  # which tab it is, whatever page it shows (None: unknown)
    seen: bool = True  # its address was looked at (False: not one this job may visit)


def _uia() -> Any:
    from voxling.win.uia import UIAElements

    return UIAElements()


# Tests replace these; they are looked up at call time.
UIA: Callable[[], Any] = _uia


def _windows() -> list[Any]:
    return list(browsers.WINDOWS())


WINDOWS: Callable[[], list[Any]] = _windows


def _elements(uia: Any, hwnd: int, limit: int = 400) -> list[Any]:
    try:
        return list(uia.snapshot(None, hwnd, limit=limit).elements)
    except Exception:  # noqa: BLE001 - a window that cannot be read has no tabs to read
        log.debug("a browser window could not be read", exc_info=True)
        return []


def _address(elements: Iterable[Any]) -> str:
    """The address bar's text: the first field named like one, else the first field with a value."""
    fields = [e for e in elements if getattr(e, "role", "") in ("field", "combobox", "edit")
              and isinstance(getattr(e, "value", None), str) and e.value.strip() and not getattr(e, "secure", False)]
    named = [e for e in fields if _ADDRESS_NAME.search(str(getattr(e, "name", "") or ""))]
    for e in (named or fields)[:1]:
        return str(e.value).strip()
    return ""


def tab_url(shown: str) -> str:
    """The address a browser shows ("example.com/news/1", without https://) as a full one; "" for the browser's
    own pages and anything else that is not a web address."""
    text = (shown or "").strip()
    if not text or _BROWSER_PAGE.match(text):
        return ""
    try:
        return normalize_url(text)
    except Refused:
        return ""


def _tab_name(title: str) -> str:
    """A tab strip name without what browsers add ("- Audio playing", "Memory usage - 120 MB")."""
    name = re.split(r"\s+-\s+(?:audio playing|playing audio|camera|microphone|memory usage|this tab is)\b", title,
                    flags=re.I)[0]
    return _SPACE.sub(" ", name).strip()


def own_tabs(uia: Any, hwnd: int, elements: Iterable[Any]) -> list[Any]:
    """The browser's own tabs among what a window shows. A page may have tabs of its own ("Reviews", "Approve"):
    those are controls of the page, and choosing one changes the page, so they are never taken for a tab of the
    browser. Told apart by the ids of the tab strip (``browser_tab_ids``); a reader that cannot give them, or
    whose ids fit none of the tabs seen, leaves the list as it is (a browser window always has a tab of its own)."""
    strip = [e for e in elements if getattr(e, "role", "") == "tab" and str(getattr(e, "name", "") or "").strip()]
    ids_of, id_of = getattr(uia, "browser_tab_ids", None), getattr(uia, "element_id", None)
    if not strip or not callable(ids_of) or not callable(id_of):
        return strip
    try:
        ids = {tuple(i) for i in ids_of(int(hwnd)) if i}
        if not ids:
            return strip
        return [e for e in strip if tuple(id_of(e) or ()) in ids] or strip
    except Exception:  # noqa: BLE001 - a strip that cannot be read leaves the list as it is
        log.debug("the browser's tab strip could not be read", exc_info=True)
        return strip


def _select(uia: Any, element: Any) -> bool:
    for action in ("select", "invoke"):
        try:
            if uia.act(element, action).ok:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _mark(uia: Any, hwnd: int, element: Any) -> web_tabs.Mark | None:
    read = getattr(uia, "element_id", None)
    found = tuple(read(element) or ()) if callable(read) else ()
    return (hwnd, found) if found else None


def _front_place(uia: Any, hwnd: int, count: int) -> int:
    """Which of a window's ``count`` tabs says it is in front, for a window whose title names none of them; -1: unknown."""
    try:
        place, tabs = uia.browser_tab_front(hwnd)
        return place if tabs == count else -1
    except Exception:  # noqa: BLE001 - it can't be told
        return -1


def list_tabs(uia: Any, reach: web_tabs.Reach | None = None) -> list[OpenTab]:
    """Every tab of every browser window, with its address. Selecting a tab that is not in front is the only way
    UI Automation shows its address; the tab that was in front is selected again afterwards. With ``reach``, only the
    tabs it allows are selected: every other one but the tab in front has no address and ``seen`` False."""
    strips: list[tuple[list[OpenTab], str]] = []
    for w in access.usable(WINDOWS()):
        app = str(getattr(w, "app", "") or "").lower().removesuffix(".exe")
        if app not in BROWSER_APPS:
            continue
        hwnd = int(getattr(w, "hwnd", 0) or 0)
        elements = _elements(uia, hwnd)
        strip = own_tabs(uia, hwnd, elements)
        if not strip:
            continue
        shown = _address(elements)
        title = str(getattr(w, "title", "") or "").casefold()
        front_i = -1
        best = 0
        for i, e in enumerate(strip):  # the tab in front: the longest tab name the window title starts with
            name = _tab_name(str(e.name)).casefold()
            if name and title.startswith(name) and len(name) > best:
                front_i, best = i, len(name)
        if front_i < 0 and reach is not None:
            front_i = _front_place(uia, hwnd, len(strip))
        window_tabs = []
        for i, e in enumerate(strip):
            window_tabs.append(OpenTab(hwnd, BROWSER_APPS[app], _tab_name(str(e.name)), "", i == front_i, e,
                                       mark=_mark(uia, hwnd, e)))
        if front_i >= 0:
            window_tabs[front_i].url = tab_url(shown)
        strips.append((window_tabs, shown))
        if reach is not None and reach.how == web_tabs.FRONT:
            break  # the browser window in front is the one that is meant
    if reach is not None:
        reach.look(t.mark for window_tabs, _shown in strips for t in window_tabs)
    tabs: list[OpenTab] = []
    for window_tabs, shown in strips:
        hwnd = window_tabs[0].hwnd
        moved = False
        for t in window_tabs:
            if t.front:
                continue
            if reach is not None and not reach.visits(t.mark, t.title):
                t.seen = False
                continue
            if not _select(uia, t.element):
                continue
            moved = True
            time.sleep(TAB_WAIT_S)
            t.url = tab_url(_address(_elements(uia, hwnd, 200)))
        back = next((t for t in window_tabs if t.front), None)
        if back is None and moved:
            back = next((t for t in window_tabs if t.url and t.url == tab_url(shown)), None)
        if moved and back is not None:  # put the user's tab back in front
            _select(uia, back.element)
            time.sleep(TAB_WAIT_S)
        for t in window_tabs:
            t.back = back.element if back is not None and back is not t else None
        tabs.extend(window_tabs)
    return tabs


def _shows_it(uia: Any, tab: OpenTab) -> bool:
    """Does the window show ``tab``'s page now? The user may have switched tabs since it was listed, and a selected tab
    takes a moment: another page's text is never taken for this one's."""
    deadline = time.monotonic() + TAB_SHOWS_S
    while not _same_page(tab_url(_address(_elements(uia, tab.hwnd, 200))), tab.url):
        if time.monotonic() >= deadline:
            log.info("web.read: a tab no longer shows its page; not read")
            return False
        time.sleep(TAB_WAIT_S or 0.05)
    return True


def _tab_text(uia: Any, tab: OpenTab, limit: int) -> str:
    """The text the browser shows for ``tab``: selected for the read when it is not in front, then put back."""
    moved = False
    if not tab.front:
        if tab.element is None or not _select(uia, tab.element):
            return ""
        time.sleep(TAB_WAIT_S)
        moved = True
    try:
        return str(uia.document_text(tab.hwnd, limit * 4) or "") if _shows_it(uia, tab) else ""
    except Exception:  # noqa: BLE001
        log.debug("the tab's text could not be read", exc_info=True)
        return ""
    finally:
        if moved and tab.back is not None:
            _select(uia, tab.back)


_same_page = web_tabs.same_page


def _skipped_tab(tab: OpenTab) -> str:
    """Why an open tab is not read unless named: "" when it is read."""
    host = urlsplit(tab.url).hostname or ""
    if not tab.url:
        return "browser"
    if browsers.signed_in_site(host) or app_rules.private_host(host):
        return "private"
    if is_local_address(host):
        return "local"
    return ""


# =========================================================================== web.read


@dataclass
class _Item:
    n: int
    url: str
    tab: OpenTab | None = None
    page: dict[str, Any] = field(default_factory=dict)
    fallback: bool = False  # the fetch failed in a way the browser's own copy can make up for


_REFRESH = re.compile(r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]*content=[\"']?\s*(\d{0,2})\s*;?\s*url\s*=\s*"
                      r"[\"']?([^\"'>\s]+)", re.I)
_SCRIPT_GO = re.compile(r"<script[^>]*>\s*(?:window\.|document\.|top\.)?location(?:\.href)?\s*"
                        r"(?:=|\.replace\(|\.assign\()\s*[\"'](https?://[^\"'\s]+)[\"']\s*\)?\s*;?\s*</script>", re.I)
INTERSTITIAL_MAX = 60_000  # bytes of HTML: a page that only sends the browser on is small


def onward(html_text: str, url: str) -> str:
    """Where a page that only sends the browser on goes (a meta refresh, or a script setting ``location``), when
    it has almost no text of its own; "" for every other page."""
    head = html_text[:20000]
    m = _REFRESH.search(head)
    if m and int(m.group(1) or 0) <= 10:
        found = m.group(2)
    else:
        # A script whose whole job is to send the browser on, in a small page (never a line inside a big app's code)
        m = _SCRIPT_GO.search(head) if len(html_text) < INTERSTITIAL_MAX else None
        if not m:
            return ""
        found = m.group(1)
    target = urljoin(url, found.replace("&amp;", "&"))
    if urlsplit(target).scheme not in ("http", "https") or target == url:
        return ""
    return target


# Pages fetched a moment ago by another skill (web.search confirms a Wikipedia article by fetching it): a read of
# the same address straight after uses that copy instead of asking the site again (Wikipedia answers a quick
# second request with "too many requests").
RECENT_S = 300.0
_RECENT: dict[str, tuple[float, str, str, str]] = {}


def remember_page(url: str, final: str, ctype: str, body: str) -> None:
    """Keep a page just fetched for ``RECENT_S`` (the last two only), under both its addresses."""
    now = time.monotonic()
    for key in [k for k, v in _RECENT.items() if now - v[0] > RECENT_S]:
        _RECENT.pop(key, None)
    while len({v[1] for v in _RECENT.values()}) >= 2:
        oldest = min(_RECENT.values(), key=lambda v: v[0])[1]
        for key in [k for k, v in _RECENT.items() if v[1] == oldest]:
            _RECENT.pop(key, None)
    for key in {url, final}:
        _RECENT[key] = (now, final, ctype, body)


def _recent(url: str) -> tuple[str, str, str] | None:
    hit = _RECENT.get(url)
    if hit is None or time.monotonic() - hit[0] > RECENT_S:
        return None
    return hit[1], hit[2], hit[3]


def _fetch_page(client: Any, url: str, local_ok: Iterable[str]) -> tuple[str, str, str]:
    """``fetch``, then once more where a refresh or a script sends the browser: never from a public page to this PC
    or the local network."""
    kept = _recent(url)
    if kept is not None:
        return kept
    final, ctype, body = fetch(client, url, local_ok=local_ok)
    if "html" in ctype or not ctype:
        target = onward(body, final)
        if target and len(readable(body).text) < MIN_TEXT:
            onward_ok = local_ok if is_local_address(urlsplit(final).hostname or "") else frozenset()
            return fetch(client, target, local_ok=onward_ok)
    return final, ctype, body


def _read_one(client: Any, item: _Item, limit: int, local_ok: Iterable[str], section: str = "") -> None:
    host = (urlsplit(item.url).hostname or "").lower()
    try:
        final, ctype, body = _fetch_page(client, item.url, local_ok=local_ok)
    except FetchFailed as exc:
        item.page = {"n": item.n, "url": item.url, "host": host, "ok": False, "why": exc.why}
        if exc.status:
            item.page["status"] = exc.status
        item.fallback = exc.fallback
        return
    if "html" in ctype or "xml" in ctype or not ctype:
        found = readable(body)
        title, site, text = found.title, found.site, found.text
        if section and len(text) >= MIN_TEXT:
            part = section_of(body, section)
            item.page = {"n": item.n, "url": final, "host": (urlsplit(final).hostname or host).lower(),
                         "title": title, "via": "web"}
            if site:
                item.page["site"] = site
            _put_section(item.page, part, section)
            return
    else:
        title, site, text = "", "", plain_text(body)
    if len(text) < MIN_TEXT:
        item.page = {"n": item.n, "url": item.url, "host": host, "ok": False, "why": TOO_LITTLE}
        item.fallback = True
        return
    item.page = {"n": item.n, "url": final, "host": (urlsplit(final).hostname or host).lower(), "title": title,
                 "text": text, "via": "web"}
    if site:
        item.page["site"] = site


def _put_section(page: dict[str, Any], part: Section, wanted: str) -> None:
    """A page's result for one section: its text, or why not and the page's headings."""
    if part.heading and part.text:
        page.update(section=part.heading, text=part.text)
        return
    page.update(ok=False, why=f'the page has no section about "{wanted[:80]}"' if not part.heading
                else f'the section "{part.heading}" has no text', sections=part.headings[:40])
    page.pop("text", None)


def _from_browser(uia: Any, item: _Item, limit: int, section: str = "") -> bool:
    if item.tab is None:
        return False
    raw = _tab_text(uia, item.tab, limit if not section else max(limit, 60_000))
    text = plain_text(raw)
    if len(text) < MIN_TEXT:
        return False
    host = (urlsplit(item.url).hostname or "").lower()
    item.page = {"n": item.n, "url": item.url, "host": host, "title": item.tab.title, "text": text,
                 "via": "browser"}
    if section:
        headings: list[tuple[str, int]] = []
        if item.tab.front:  # the headings of the page in front (a tab behind it is not read that way)
            try:
                headings = list(uia.document_headings(item.tab.hwnd) or [])
            except Exception:  # noqa: BLE001
                log.debug("the page's headings could not be read", exc_info=True)
        _put_section(item.page, section_in_text(raw, headings, section), section)
    return True


def _tab_by_headline(tabs: list[OpenTab], headline: str, claimed: set[int]) -> OpenTab | None:
    """The open tab whose title is mostly the headline's words (a page title adds its site's name)."""
    want = set(re.findall(r"[^\W_]{3,}", headline.casefold()))
    best, score = None, 0.0
    for t in tabs:
        if id(t) in claimed:
            continue
        have = set(re.findall(r"[^\W_]{3,}", t.title.casefold()))
        if not want or not have:
            continue
        s = len(want & have) / len(want)
        if s > score:
            best, score = t, s
    return best if score >= 0.6 else None


def read_pages(urls: list[str], tabs: list[OpenTab] | None = None, *, page_chars: int = PAGE_CHARS,
               local_ok: Iterable[str] = (), uia: Any = None, section: str = "",
               ctx: SkillContext | None = None) -> list[dict[str, Any]]:
    """Read every page (blocking): ``urls`` (each may be "" when ``tabs`` gives the address), ``tabs`` the open
    tab of each one, when known. Pages that could not be fetched are read from their tab when there is one
    (``uia`` is opened then, unless given): one this conversation (``ctx``) opened, or the tab in front.
    ``section``: only the part under that heading (``section_of``)."""
    items = [_Item(i + 1, u, tabs[i] if tabs and i < len(tabs) else None) for i, u in enumerate(urls)]
    allowed = frozenset() if isinstance(local_ok, bool) else frozenset(local_ok)
    client = _client(allowed)
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(PARALLEL, len(items))), thread_name_prefix="web-read") as pool:
            list(pool.map(lambda it: _read_one(client, it, page_chars, allowed, section), items))
    finally:
        client.close()
    hints = dict(HINTS.get() or {})
    if ctx is not None:  # the titles a search or a list of this request gave its results: a tab that a forwarding
        from . import web_go  # link (Google News) moved to its publisher is known by its headline

        for found in web_go.noted_candidates(ctx):
            hints.setdefault(found["url"], found["title"])
    claimed: set[int] = {id(t) for t in tabs or [] if t is not None}
    pending = [it for it in items if not it.page.get("text") and it.fallback]
    if pending:
        own = uia is None
        lister = None
        try:
            for it in pending:
                if it.tab is None:  # a page given by its address: is it open in a tab?
                    if lister is None:
                        lister = uia if uia is not None else UIA()
                        uia = lister
                        open_tabs = [t for t in list_tabs(lister, _reach_for(ctx, [
                            p.url for p in pending if p.tab is None], hints)) if t.seen]
                    it.tab = next((t for t in open_tabs if _same_page(t.url, it.url)), None)
                    if it.tab is None and hints.get(it.url):
                        # A link that went through a redirect shows another address in its tab: its headline.
                        it.tab = _tab_by_headline(open_tabs, hints[it.url], claimed)
                    if it.tab is None:
                        continue
                    claimed.add(id(it.tab))
                if uia is None:
                    uia = UIA()
                if _from_browser(uia, it, page_chars, section):
                    log.info("web.read: page %d read from the browser's tab", it.n)
        finally:
            if own and uia is not None:
                try:
                    uia.close()
                except Exception:  # noqa: BLE001
                    pass
    for it in items:
        if hints.get(it.url) and (not it.page.get("text") or (HINTS.get() or {}).get(it.url)):
            it.page["headline"] = hints[it.url]
        if it.page.get("text"):
            log.info("web.read: page %d %s read (%s)", it.n, short_address(it.page.get("url") or it.url),
                     it.page.get("via"))
        else:
            log.info("web.read: page %d %s not read: %s", it.n, short_address(it.url), it.page.get("why"))
    # Every page gets its share of the total, up to its own cap.
    done = [it for it in items if it.page.get("text")]
    share = max(PAGE_CHARS_MIN, min(page_chars, TOTAL_CHARS // max(1, len(done))))
    for it in done:
        text, was_cut = cap(it.page["text"], share)
        it.page["chars"] = len(text)
        if was_cut:
            it.page["cut"] = True
            it.page["chars_total"] = len(it.page["text"])
        it.page["text"] = text
    return [it.page for it in items]


REPLACE_MAX = 4  # other results read in place of ones that could not be, in one call


def replace_unread(pages: list[dict[str, Any]], asked: list[str], ctx: SkillContext | None, *,
                   page_chars: int = PAGE_CHARS) -> list[dict[str, Any]]:
    """When some of several pages could not be read, and they came from a list this request found (a search's results,
    a page's stories), read the next ones of that list in their place, so "five summaries" does not end as four. At
    most ``REPLACE_MAX`` more pages are tried. Changes ``pages`` in place; returns what was replaced:
    ``[{"n", "instead_of", "why", "title", "url"}]``. A page the user named by itself is never replaced."""
    from . import web_go, web_links

    missing = [i for i, p in enumerate(pages) if not p.get("text") and not p.get("sections")]
    if not missing or len(pages) < 2 or len(asked) != len(pages):
        return []
    found = web_go.noted_candidates(ctx)
    known = {web_links.page_key(c["url"]) for c in found}
    if not known or any(web_links.page_key(asked[i]) not in known for i in missing):
        return []
    taken = {web_links.page_key(u) for u in asked} | {web_links.page_key(p["url"]) for p in pages if p.get("url")}
    spare = [c for c in found if web_links.page_key(c["url"]) not in taken]
    spare = spare[:min(2 * len(missing) + 1, REPLACE_MAX)]
    if not spare:
        return []
    try:
        for c in spare:
            stays_here([c["url"]])
    except Refused:
        return []
    read = read_pages([c["url"] for c in spare], page_chars=page_chars, ctx=ctx)
    good = [(c, p) for c, p in zip(spare, read) if p.get("text")]
    replaced: list[dict[str, Any]] = []
    for i, (c, new) in zip(missing, good):
        old = pages[i]
        new["replaces"] = {"url": asked[i], "why": old.get("why") or "it could not be read"}
        if old.get("headline"):
            new["replaces"]["title"] = old["headline"]
        new.setdefault("headline", c["title"])
        pages[i] = new
        replaced.append({"n": i + 1, "instead_of": old.get("headline") or short_address(asked[i]),
                         "why": new["replaces"]["why"], "title": new.get("title") or c["title"], "url": new.get("url")})
    log.info("web.read: %d page(s) could not be read; %d of %d other result(s) tried were read in their place",
             len(missing), len(replaced), len(spare))
    return replaced


def _reach_for(ctx: SkillContext | None, urls: list[str], hints: dict[str, str]) -> web_tabs.Reach:
    return web_tabs.reach_for(getattr(ctx, "opened_tabs", None), getattr(ctx, "request", "") or "", time.monotonic(),
                              urls, hints)


def _urls(args: dict[str, Any]) -> list[str]:
    raw = args.get("urls")
    if isinstance(raw, str):
        raw = [u for u in re.split(r"[\s,]+", raw) if u]
    if not raw and isinstance(args.get("url"), str):
        raw = [args["url"]]
    out: list[str] = []
    for u in raw if isinstance(raw, list) else []:
        text = str(u or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    for raw in _urls(args):
        try:
            url = normalize_url(raw)
            stays_here([url])
        except Refused as exc:
            return Risk("deny", exc.message, "network")
        if is_local_address(urlsplit(url).hostname or ""):
            return Risk("confirm", N_("This address is on this PC or your local network (such as a router), so "
                                      "Voxling asks first."), "network", permission="local_network")
    return Risk.safe()


def _not_matched(n: int) -> str:
    return (f" {n} page{'s' if n != 1 else ''} opened for this could not be matched to an open tab (closed, or it shows "
            "another page now), so no tab was read for it: read it by its address (urls), or tell the user.") if n else ""


def _summary(pages: list[dict[str, Any]], skipped: list[dict[str, Any]], listed_only: bool) -> str:
    good = [p for p in pages if p.get("text")]
    bad = [p for p in pages if not p.get("text")]
    if listed_only:
        return (f"{len(pages)} tab{'s are' if len(pages) != 1 else ' is'} open (data.tabs: title and address). "
                "Nothing was read: call web.read with the addresses (urls) of the ones the user means.")
    parts = [f"Read {len(good)} of {len(pages)} page{'s' if len(pages) != 1 else ''}."]
    for p in bad:
        named = f"\"{p['headline']}\", " if p.get("headline") else ""
        parts.append(f"Page {p['n']} ({named}{p.get('host') or 'no address'}) was not read: {p.get('why')}.")
        if p.get("sections"):
            parts.append("Its sections: " + "; ".join(p["sections"][:25]) + ". Call web.read again with section "
                         "set to the one the user means, or tell the user it is not there; never answer from "
                         "memory.")
    if bad and good:
        parts.append("Tell the user which pages were not read (by headline or site), never pretend they were.")
    if any(p.get("why") in (REFUSED, BUSY, TOO_LITTLE) and p.get("via") != "browser" for p in bad):
        parts.append("A page its site would not hand out can be read from its tab: open it with web.open, then call "
                     "web.read again with the same urls.")
    if any(p.get("via") == "browser" for p in good):
        parts.append("Pages with via browser were read from the open tab, since the site did not let Voxling fetch "
                     "them.")
    if any(p.get("cut") for p in good):
        parts.append("Pages with cut true are only their first part.")
    if skipped:
        parts.append(f"{len(skipped)} open tab{'s were' if len(skipped) != 1 else ' was'} left out (mail, calendar, "
                     "bank or password sites, this PC or the browser's own pages); they are read only when the user names them.")
    if any(p.get("section") for p in good):
        parts.append("Pages with section hold only the text under that heading: answer from it.")
    if good:
        parts.append("Each page's title, host and text is in data.pages. Write what the user asked from them; for "
                     "one document per page, call office.word_many once with every document.")
    return " ".join(parts)


def _section_arg(args: dict[str, Any]) -> str:
    raw = args.get("section")
    return " ".join(str(raw).split())[:120] if isinstance(raw, str) else ""


def _front_window_showing(uia: Any, url: str) -> int:
    """The window (hwnd) of the frontmost browser window whose tab in front shows ``url``; 0 for none. Only the
    window in front is looked at: a page behind other tabs is never brought forward."""
    for w in WINDOWS():
        app = str(getattr(w, "app", "") or "").lower().removesuffix(".exe")
        if app not in BROWSER_APPS or not str(getattr(w, "title", "") or "").strip():
            continue
        if not access.usable([w]):
            return 0
        hwnd = int(getattr(w, "hwnd", 0) or 0)
        shown = tab_url(_address(_elements(uia, hwnd, 200)))
        return hwnd if _same_page(shown, url) else 0
    return 0


def scroll_to(uia: Any, urls: list[str], heading: str, wait_s: float = 0.0) -> tuple[bool, str]:
    """Best-effort: scroll the browser tab in front, when it shows one of ``urls``, to ``heading``; ``wait_s``: how
    long a page opened a moment ago may take to show. (done, why not)."""
    deadline = time.monotonic() + wait_s
    why = "the page is not the tab in front in the browser"
    while True:
        try:
            hwnd = next((h for h in (_front_window_showing(uia, u) for u in urls if u) if h), 0)
            if hwnd:
                if uia.scroll_to_heading(hwnd, heading):
                    return True, ""
                why = "the browser did not scroll to that heading"
        except Exception:  # noqa: BLE001
            log.debug("could not scroll to the heading", exc_info=True)
            why = "the browser did not scroll to that heading"
        if time.monotonic() >= deadline:
            return False, why
        time.sleep(0.4)


def read_section(url: str, section: str, *, scroll: bool = False, wait_s: float = 0.0,
                 ctx: SkillContext | None = None) -> dict[str, Any]:
    """One page's ``section`` (blocking), for a skill that just opened the page (``web.search`` with open): the
    page's result as ``web.read`` gives it, with ``scrolled`` / ``not_scrolled`` when ``scroll``."""
    page = read_pages([url], section=section, ctx=ctx)[0]
    if scroll and page.get("section"):
        uia = UIA()
        try:
            done, why = scroll_to(uia, [page.get("url") or "", url], str(page["section"]), wait_s)
        finally:
            try:
                uia.close()
            except Exception:  # noqa: BLE001
                pass
        page["scrolled"] = done
        if why:
            page["not_scrolled"] = why
    return page


def _no_job_tabs(lost: int = 0) -> SkillResult:
    return SkillResult(False, "Not done: " + ("" if lost else "no tab was opened for this request. ")
                       + "The user's own tabs were not looked at: that is only for a request about their open tabs. Read a "
                       "page by its address (urls), or, if they do mean the tabs they have open, ask them." + _not_matched(lost),
                       {"pages": []} | ({"not_matched": lost} if lost else {}), error=NO_JOB_TABS, read_only=True)


def _read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    started = time.perf_counter()
    try:
        page_chars = int(args.get("page_chars") or PAGE_CHARS)
    except (TypeError, ValueError):
        page_chars = PAGE_CHARS
    page_chars = max(PAGE_CHARS_MIN, min(PAGE_CHARS_MAX, page_chars))
    raw = _urls(args)
    section = _section_arg(args)
    want_tabs = args.get("tabs") is True or (args.get("list_tabs") is True)
    if not raw and not want_tabs:
        return SkillResult(False, "Not done: give urls (the pages' addresses) or tabs true (the tabs this job opened).",
                           {"pages": []}, error=NOTHING_TO_READ, read_only=True)
    urls: list[str] = []
    tabs: list[OpenTab] | None = None
    skipped: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    uia = None
    lost = 0  # pages this job opened whose tab was not found
    try:
        bad: dict[int, dict[str, Any]] = {}
        if raw:
            for i, u in enumerate(raw[:MAX_PAGES]):
                try:
                    url = normalize_url(u)
                    if "news.google.com" in url:  # an older Google News link holds its publisher's address
                        from . import web_links

                        url = web_links.news_target(url)
                    stays_here([url])
                    urls.append(url)
                except Refused as exc:
                    bad[i] = {"n": 0, "url": str(u)[:200], "host": "", "ok": False, "why": exc.message}
        else:
            now = time.monotonic()
            reach = web_tabs.reach(ctx.opened_tabs, ctx.request, now)
            if reach.how == web_tabs.NONE:
                log.info("web.read: no tab was opened for this, and the request is not about the user's own")
                return _no_job_tabs()
            uia = UIA()
            every = list_tabs(uia, None if reach.how == web_tabs.ALL else reach)
            if reach.how == web_tabs.JOB:
                found = [t for t in every if t.seen and t.url and reach.ours(t.mark, t.url)]
                lost = max(0, reach.pages - len(found))
                log.info("web.read: %d of the %d tab(s) are this job's; the others were not looked at", len(found), len(every))
                if not found:
                    return _no_job_tabs(lost)
            else:
                found = every if reach.how == web_tabs.ALL else [t for t in every if t.front][:1]
                web_tabs.note_listed(ctx.opened_tabs, ctx.request, now, (
                    (t.url, t.mark) for t in found if not _skipped_tab(t)))
            usable: list[OpenTab] = []
            for t in found:
                why = _skipped_tab(t)
                if why:
                    skipped.append({"title": t.title, "why": why})
                elif not any(_same_page(t.url, o.url) for o in usable):
                    usable.append(t)
            if args.get("list_tabs") is True:
                listing = [{"n": i + 1, "title": t.title, "url": t.url, "browser": t.browser}
                           for i, t in enumerate(usable[:30])]
                return SkillResult(True, _summary(listing, skipped, True) + _not_matched(lost), {
                    "tabs": listing, "left_out": len(skipped), **({"not_matched": lost} if lost else {})},
                                   read_only=True)
            if not usable:
                return SkillResult(False, "Not done: no open tab shows a web page Voxling may read"
                                   + (" (mail, calendar, bank, password and this PC's own pages are left out unless named)." if skipped
                                      else "."), {"pages": [], "left_out": len(skipped)}, error=NO_TABS,
                                   read_only=True)
            usable = usable[:MAX_PAGES]
            urls = [t.url for t in usable]
            tabs = usable
        # A local address the model named was already asked about (the risk check): only those hosts may be local.
        local_ok = local_hosts(urls) if raw else frozenset()
        read = read_pages(urls, tabs, page_chars=page_chars, local_ok=local_ok, uia=uia,
                          section=section, ctx=ctx) if urls else []
        for i in range(len(read) + len(bad)):
            pages.append(bad[i] if i in bad else read.pop(0))
    finally:
        if uia is not None:
            try:
                uia.close()
            except Exception:  # noqa: BLE001
                pass
    replaced: list[dict[str, Any]] = []
    if raw and not bad and not section and len(urls) == len(pages):
        try:
            replaced = replace_unread(pages, urls, ctx, page_chars=page_chars)
        except Exception:  # noqa: BLE001 - what was read stays as it is
            log.exception("web.read: the next results could not be read in place of the unread ones")
    for i, p in enumerate(pages):
        p["n"] = i + 1
    scrolled: dict[str, Any] = {}
    shown = next((p for p in pages if p.get("section")), None)
    if args.get("scroll") is True and shown is not None:
        own = UIA()
        try:
            done, why = scroll_to(own, [shown.get("url") or "", *urls], str(shown["section"]))
        finally:
            try:
                own.close()
            except Exception:  # noqa: BLE001
                pass
        scrolled = {"scrolled": done} | ({"not_scrolled": why} if why else {})
        log.info("web.read: scrolled to the section: %s", done)
    good = sum(1 for p in pages if p.get("text"))
    took = time.perf_counter() - started
    log.info("web.read: %d of %d page(s) read (%d from the browser), %d tab(s) left out, %.2f s", good, len(pages),
             sum(1 for p in pages if p.get("via") == "browser"), len(skipped), took)
    data: dict[str, Any] = {"pages": pages, "read": good, "not_read": len(pages) - good}
    if skipped:
        data["left_out"] = len(skipped)
    if lost:
        data["not_matched"] = lost
    if len(raw) > MAX_PAGES:
        data["more"] = f"Only the first {MAX_PAGES} addresses were read; call again for the rest."
    data.update(scrolled)
    summary = _summary(pages, skipped, False) + _not_matched(lost)
    if replaced:
        data["replaced"] = replaced
        summary += " " + " ".join(
            f'Page {r["n"]} is not the one asked for: "{r["instead_of"]}" could not be read ({r["why"]}), so the next '
            f'result was read in its place: "{str(r["title"])[:90]}".' for r in replaced) + (
            " Tell the user which were replaced and by what; the count asked for is complete with them.")
    if scrolled:
        summary += (f' The browser tab now shows the heading "{shown["section"]}".' if scrolled["scrolled"] else
                    f" The browser was not scrolled there ({scrolled['not_scrolled']}): say so, and answer from "
                    "the text.")
    if not good:
        if any(p.get("why") == private.BLOCKED for p in pages):
            return SkillResult(False, summary, data, error=private.BLOCKED, read_only=True)
        if section and any(p.get("sections") for p in pages):
            return SkillResult(False, summary, data, error=NO_SECTION, read_only=True)
        return SkillResult(False, summary, data, error=NONE_READ, read_only=True)
    return SkillResult(True, summary, data, read_only=True)


async def _do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        return await asyncio.to_thread(_read, args, ctx)
    except Exception:
        log.exception("web.read failed")
        return SkillResult(False, "Not done: something went wrong while reading the pages.",
                           error=N_("Something went wrong while reading the pages."), read_only=True)


def _describe(a: dict[str, Any]) -> str:
    urls = _urls(a)
    n = len(urls)
    if a.get("list_tabs"):
        return "List the open browser tabs."
    if n:
        shown = ", ".join(short_address(u if "://" in u else f"https://{u}") for u in urls[:6])
        part = f' (the section "{_section_arg(a)[:60]}")' if _section_arg(a) else ""
        return f"Read {n} web page{'s' if n != 1 else ''}{part}: {shown}{', ...' if n > 6 else ''}."
    return "Read the pages Voxling opened in the browser's tabs, or yours if you asked for them."


_skill = FunctionSkill(
    "web.read",
    "Read the main text of several web pages in one call: urls (their addresses) or tabs true (the tabs "
    "this job opened). Returns each page's title, site and article text without menus or adverts. Never select "
    "and copy a page.",
    {"type": "object", "properties": {
        "urls": {"type": "array", "maxItems": MAX_PAGES, "items": {"type": "string", "minLength": 1, "maxLength": 2048},
                 "description": "The pages' addresses."},
        "tabs": {"type": "boolean", "description": "true: read the tabs this job opened; the user's own only when their "
                                                   "request is about their open tabs."},
        "list_tabs": {"type": "boolean", "description": "true: only list those tabs (title and address)."},
        "page_chars": {"type": "integer", "minimum": PAGE_CHARS_MIN, "maximum": PAGE_CHARS_MAX,
                       "description": f"Most characters of each page (default {PAGE_CHARS})."},
        "section": {"type": "string", "maxLength": 120,
                    "description": 'Only the part under this heading: its words, e.g. "fall".'},
        "scroll": {"type": "boolean", "description": "true only when the user asked to scroll to it or see it: the "
                                                     "browser tab in front also scrolls to that heading."},
    }, "additionalProperties": False},
    _do, _describe, _risk, read_only=True)
_skill.timeout_s = 90.0  # type: ignore[attr-defined] - ten pages, three at a time, and the tabs' addresses
register(_skill)


# The user's rules (Settings > Apps): reading the open tabs works in the browsers that hold them. A page read by its
# address needs no browser; if its site refuses, only a browser that needs no question is looked through.
app_rules.judge_by("web.read", lambda args, ctx: [] if _urls(args) else app_rules.reads_in())
