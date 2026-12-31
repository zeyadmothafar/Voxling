"""web.pick: one thing on a web page, chosen by the page's own structure and opened by its address.

On 30 Dec 2026, with a YouTube results page in front, "open the first video" was done with a click by picture: the
click landed on the browser's own tab. The page had already given its 126 links, each with its address, in a tenth of
a second. This skill never looks at pixels and never moves the pointer:

* It reads the page in front (or the tab named) as links, labels and landmarks (``web_links.from_browser`` with its
  outline; the page's HTML when the browser gives no addresses), so only what the page's document holds can be chosen:
  never a browser tab, a bookmark or a toolbar button.
* ``web_page.choose`` picks the first, the third, the last, the newest by date or the one about some words, passing
  over adverts, shorts shelves, channels, playlists, menus and footers.
* The choice is opened by its address in a new tab, and the tab is read back: the address it shows must be the one
  chosen (the same video, for a video). One repair, then the truth.
* ``next_page`` follows the list's own "next" link; ``search`` uses the site's own search (the address its pages
  declare for one); ``press`` presses a control that only moves about the page ("Show more", a tab, a menu), through
  UI Automation.

What structure cannot do is said, not tried: a page drawn on a canvas (maps, games, design tools), a sign-in or a
payment, and a button that changes something are left to the on-screen worker and its own questions.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from html import unescape
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlsplit

from voxling.core import features
from voxling.core.text import N_, marked

from . import app_rules, web_links, web_page, web_read, web_tabs
from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, register
from .web import (BROWSER_PARAMS, SEARCH_SITES, AskBrowser, Refused, _RUNNABLE_URL, _launch_noted, is_local_address,
                  normalize_url, pick_browser, stays_here)
from .web_page import ANY, PAGE, VIDEO, Card, Choice, Want

log = logging.getLogger(__name__)

LIST_MAX = 12  # things listed in one answer
VERIFY_S = 6.0  # how long the tab just opened may take to show its address
VERIFY_POLL_S = 0.3
SEARCH_FORM_BYTES = 600_000

NOTHING_FITS = N_("Voxling found nothing like that on the page.")  # tr: why a step did not work
NO_NEXT_PAGE = N_("Voxling found no next page on this page.")  # tr: why a step did not work
NOT_SHOWN = N_("Voxling opened it, but the browser shows another page.")  # tr: why a step did not work
NO_SITE_SEARCH = N_("Voxling found no search on this site.")  # tr: why a step did not work
NOT_BY_STRUCTURE = N_("That cannot be done from the page's structure; Voxling has to work on the screen for it.")  # tr: why a step did not work
NO_SUCH_CONTROL = N_("Voxling found no such button or tab on the page.")  # tr: why a step did not work

VIDEO_KEY = ("web.video",)  # in SkillContext.opened_tabs: the video this conversation opened last
CANDIDATES_KEY = ("web.candidates",)  # ... and the list it was chosen from, for a replacement that cannot be read


# =========================================================================== what this conversation opened


def note_video(ctx: SkillContext | None, url: str, title: str = "", facts: dict[str, Any] | None = None) -> None:
    """Keep the video just opened: ``web.video_summary`` summarises it even when another tab is in front."""
    memory = getattr(ctx, "opened_tabs", None)
    if isinstance(memory, dict) and web_page.video_id(url):
        memory[VIDEO_KEY] = {"url": url, "id": web_page.video_id(url), "title": title, "when": time.monotonic(),
                             "request": getattr(ctx, "request", "") or "", "facts": dict(facts or {})}


def noted_video(ctx: SkillContext | None) -> dict[str, Any]:
    memory = getattr(ctx, "opened_tabs", None)
    found = memory.get(VIDEO_KEY) if isinstance(memory, dict) else None
    return dict(found) if isinstance(found, dict) else {}


_FULL_SCREEN = re.compile(r"full[\s-]?screen|(?:volledige?|heel|hele|vol)\s?scherm|schermvullend|pantalla\s+completa|"
                          r"plein\s+[ée]cran|(?:ملء|ملئ|بملء|كامل)\s+(?:ال)?شاش[ةه]|شاش[ةه]\s+(?:ال)?كامل[ةه]|ف[ـو]?ل\s?سكرين", re.I)
# "Exit full screen", "don't put it full screen", "zonder volledig scherm": before it, or right after it.
_NOT_FULL = re.compile(
    r"(?<!\w)(?:not?|never|without|don['’]?t|do\s+not|doesn['’]?t|needn['’]?t|exit\w*|leav(?:e|ing)|quit|close|stop|escape|out\s+of|"
    r"turn\s+off|cancel|niet|geen|zonder|verlaat|sluit|stop|uit|sin|sal|salir|salga|quita|cierra|deja|pas|sans|ne|quittez?|quitter|sors|"
    r"sortez|sortir|enl[èe]ve|لا|بدون|بلا|دون|مش|مو|ما|غير|اخرج|أخرج|اطلع|إطلع|سكر|سكّر|اغلق|أغلق|الغ|ألغ|الغي|وقف|اوقف|أوقف)(?!\w)", re.I)
_NOT_AFTER = re.compile(r"^\s*(?:mode\s+)?(?:off|niet|no|uit|isn['’]?t\s+needed|not\s+needed)(?!\w)", re.I)
_IS_NOT_YET = re.compile(r"(?:\b(?:is|it['’]s|its)\s+(?:still\s+)?not|\bisn['’]?t)(?=\s+(?:\w+\s+){0,2}full)", re.I)  # so they want it
_CLAUSE = re.compile(r"[,.;:!?؟،؛]+|\s+(?:and|but|then|just|en(?!\s+(?:plein|pantalla))|maar|dan|y|pero|et|mais|puis|بس|لكن|ثم)\s+", re.I)


def wants_full_screen(ctx: SkillContext | None) -> bool:
    """Does the user, in the last thing they said, want the video in full screen too? "Exit full screen" and "not full
    screen" do not; nor does a wish of an earlier line, which was for the video of then."""
    lines = [str(x) for x in (getattr(ctx, "lines", ()) or ()) if str(x).strip()]
    said = _IS_NOT_YET.sub(" ", lines[-1] if lines else str(getattr(ctx, "request", "") or ""))
    for clause in _CLAUSE.split(said):
        for m in _FULL_SCREEN.finditer(clause):
            if not _NOT_FULL.search(" ".join(clause[:m.start()].split()[-5:])) and not _NOT_AFTER.match(clause[m.end():]):
                return True
    return False


def summary_next(ctx: SkillContext | None) -> str:
    """What comes after a video was opened, for a request that also wants it summarised. A summary takes up to a
    minute or two: full screen, when it was asked for, comes first, so that the user watches the video meanwhile
    (31 Dec 2026)."""
    if wants_full_screen(ctx):
        return (" The user also asked for full screen: do that NOW, before any summary, with a screen job (\"put the "
                "YouTube video in full screen\"), so that they watch it while the summary is made. Then, to summarise "
                "it, call web.video_summary with no url: it takes this video.")
    return " To summarise it call web.video_summary with no url: it takes this video."


def full_screen_left(ctx: SkillContext | None) -> str:
    """After a summary: the full screen that was asked for, should it not have been done yet."""
    return ("\n(The user also asked for full screen. If the video is not in full screen yet, do that now.)"
            if wants_full_screen(ctx) else "")


def note_candidates(ctx: SkillContext | None, items: list[dict[str, Any]], source: str) -> None:
    """Keep a list just found (results, stories), in order: when one of them cannot be read, ``web.read`` takes the
    next from here instead of ending one short."""
    memory = getattr(ctx, "opened_tabs", None)
    if not isinstance(memory, dict):
        return
    kept = [{"url": str(i.get("url") or ""), "title": str(i.get("title") or i.get("text") or "")[:200]}
            for i in items if i.get("url")]
    earlier = memory.get(CANDIDATES_KEY)
    request = getattr(ctx, "request", "") or ""
    if isinstance(earlier, dict) and earlier.get("request") == request:
        have = {web_links.page_key(c["url"]) for c in earlier.get("items") or []}
        kept = list(earlier.get("items") or []) + [c for c in kept if web_links.page_key(c["url"]) not in have]
    memory[CANDIDATES_KEY] = {"items": kept[:60], "request": request, "source": source, "when": time.monotonic()}


def noted_candidates(ctx: SkillContext | None) -> list[dict[str, Any]]:
    memory = getattr(ctx, "opened_tabs", None)
    found = memory.get(CANDIDATES_KEY) if isinstance(memory, dict) else None
    if not isinstance(found, dict) or found.get("request") != (getattr(ctx, "request", "") or ""):
        return []
    return [dict(c) for c in found.get("items") or []]


# =========================================================================== reading the page


def read_page(args: dict[str, Any]) -> web_links.Page:
    """The page to choose on: the address given, else the tab named, else the page in front; with its outline."""
    raw = str(args.get("url") or "").strip()
    if raw:
        url = normalize_url(raw)
        return web_links.from_web(url, local_ok=web_read.local_hosts([url]))
    if not web_links._browser_windows():
        return web_links.Page(why=web_links.NO_PAGE)
    uia = web_read.UIA()
    try:
        page = web_links.from_browser(uia, str(args.get("tab") or "").strip(), outline=True)
    finally:
        _close(uia)
    if not page.why and page.url and not any(l.url for l in page.links) and not web_links._BROWSER_FEED.match(page.url):
        fetched = web_links.from_web(page.url, local_ok=web_read.local_hosts([page.url]))
        if fetched.links:
            fetched.title, fetched.browser, fetched.hwnd = fetched.title or page.title, page.browser, page.hwnd
            return fetched
    return page


def _close(uia: Any) -> None:
    try:
        uia.close()
    except Exception:  # noqa: BLE001
        pass


def page_cards(page: web_links.Page) -> list[Card]:
    found = web_page.cards(page.links, page.url, page.marks)
    _not_in_youtubes_list(found, page.url)
    return found


NOT_LISTED = "it stands above the results and YouTube's own list for this search does not have it"


def _not_in_youtubes_list(found: list[Card], page_url: str) -> None:
    """A second net on a YouTube results page, for an advert the page does not label in words (or a browser that gives
    no labels): YouTube's own data for the same search holds no adverts, so a video that stands above every video of
    that list, and is not in it, is taken for one. Needs the network; without it nothing changes."""
    parts = urlsplit(page_url)
    if not web_page.is_youtube(parts.hostname or "") or not parts.path.startswith("/results"):
        return
    videos = [c for c in found if c.kind == VIDEO and not c.out]
    if len(videos) < 2:
        return
    from urllib.parse import parse_qs

    from . import youtube

    asked = parse_qs(parts.query)
    query = (asked.get("search_query") or [""])[0]
    if not query:
        return
    listed = youtube.results(query, (asked.get("sp") or [""])[0])
    known = {web_page.video_id(c.url) for c in listed.cards if c.kind == VIDEO and not c.ad}
    if len(known) < 3:
        return
    first = next((i for i, c in enumerate(videos) if web_page.video_id(c.url) in known), None)
    for card in videos[:first or 0]:
        card.ad = card.ad or NOT_LISTED


def _with_menus(found: list[Card], want: Want) -> list[Card]:
    """A link the user names by its words may be in the page's menu ("open Sports"): asked for, so allowed."""
    if want.kind == PAGE and want.text and not (want.nth or want.latest):
        for card in found:
            if card.out == "menu" and web_page.match_score(want.text, card.text) >= web_page.MATCH_MIN:
                card.out = ""
    return found


# =========================================================================== opening and checking


def shown_address(app: str = "") -> str | None:
    """The address the browser's tab in front shows ("" when it cannot be read; None when no browser window is
    there to read)."""
    windows = web_links._browser_windows(app) or web_links._browser_windows()
    if not windows:
        return None
    hwnd = int(getattr(windows[0][0], "hwnd", 0) or 0)
    uia = web_read.UIA()
    try:
        found = uia.document_links(hwnd, 1) or {}
        shown = web_read.tab_url(str(found.get("url") or "")) or str(found.get("url") or "")
        return shown or web_read.tab_url(web_read._address(web_read._elements(uia, hwnd, 200)))
    except Exception:  # noqa: BLE001 - not readable: nothing is claimed
        log.debug("the tab's address could not be read", exc_info=True)
        return ""
    finally:
        _close(uia)


# Addresses that only send the browser on: the page that shows is the publisher's, at another address.
_FORWARDERS = web_tabs.FORWARDERS


def same_page(shown: str, wanted: str) -> str:
    """"same" when the tab shows the page asked for (the same video, for a video), "moved" when it shows another page
    of the same site or the page a forwarding link leads to, "" when it shows something else."""
    if not shown or not wanted:
        return ""
    vid = web_page.video_id(wanted)
    if vid:
        return "same" if web_page.video_id(shown) == vid else ""
    if web_links.page_key(shown) == web_links.page_key(wanted):
        return "same"
    a, b = urlsplit(shown), urlsplit(wanted)
    host_a, host_b = (a.hostname or "").lower(), (b.hostname or "").lower()
    if web_links.site_of(host_a) == web_links.site_of(host_b):
        return "same" if a.path.rstrip("/") == b.path.rstrip("/") else "moved"
    if _FORWARDERS.search(host_b) and a.scheme in ("http", "https") and not _FORWARDERS.search(host_a):
        return "moved"
    return ""


def check_opened(url: str, app: str = "", wait_s: float = VERIFY_S) -> tuple[bool | None, str]:
    """(does the tab in front show ``url``, the address it shows). None: the browser's address could not be read."""
    deadline = CLOCK() + wait_s
    shown = ""
    while True:
        now = shown_address(app)
        if now is None:
            return None, ""
        shown = now
        if same_page(shown, url):
            return True, shown
        if CLOCK() >= deadline:
            break
        SLEEP(VERIFY_POLL_S)
    return (False, shown) if shown else (None, "")


def open_checked(url: str, choice: Any, ctx: SkillContext, *, what: str = "") -> dict[str, Any]:
    """Open ``url`` in a new tab and read the tab back. One repair: when the browser shows another page, it is opened
    once more. ``{"ok": True | False | None, "shown": address, "landed": address when it moved, "repaired": bool}``."""
    app = choice.browser.key if choice is not None and getattr(choice, "browser", None) is not None else ""
    started = time.perf_counter()
    _launch_noted(url, what or marked(N_("the page")), choice, ctx)
    ok, shown = check_opened(url, app)
    repaired = False
    if ok is False:
        repaired = True
        log.info("web.pick: the browser shows another page after opening; opening it once more")
        _launch_noted(url, what or marked(N_("the page")), choice, ctx)
        ok, shown = check_opened(url, app)
    out: dict[str, Any] = {"ok": ok, "shown": shown, "repaired": repaired,
                           "took_s": round(time.perf_counter() - started, 2)}
    if ok and same_page(shown, url) == "moved":
        out["landed"] = web_links.clean_url(shown)
    return out


def _browser_for(args: dict[str, Any], ctx: SkillContext, url: str, page: web_links.Page | None = None) -> tuple[Any, str]:
    """(the browser to open ``url`` in, " in Chrome"): the one the user named, else the one showing the page."""
    named = dict(args)
    same = ""
    if not str(args.get("browser") or "").strip() and page is not None and page.browser:
        named["browser"], same = page.browser, page.browser
    try:
        choice = pick_browser(named, ctx, url, "web.pick")
    except (Refused, AskBrowser):
        if not same:
            raise
        choice, same = pick_browser(args, ctx, url, "web.pick"), ""
    label = same or (choice.browser.label if getattr(choice, "browser", None) is not None else "the default browser")
    return choice, f" in {label}"


def _may_open(url: str) -> str:
    """Why this address is not opened without a question ("" when it may be)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "it has no web address"
    if _RUNNABLE_URL.search(parts.path):
        return "its link downloads a program or script (web.open asks the user first for those)"
    if is_local_address(parts.hostname):
        return "its link leads to this PC or the local network (web.open asks the user first for those)"
    try:
        stays_here([url])
    except Refused as exc:
        return str(exc.message)
    return ""


# =========================================================================== the answers


def _listing(cards: list[Card], start: int = 1) -> list[dict[str, Any]]:
    return [c.facts(i + start) for i, c in enumerate(cards)]


def _line(items: list[dict[str, Any]]) -> str:
    return " ".join(f'{i["n"]}. "{str(i["title"])[:80]}"' + (f' ({i["when"]})' if i.get("when") else "") for i in items)


def _fail(summary: str, error: str, data: dict[str, Any] | None = None, *, read_only: bool = True) -> SkillResult:
    return SkillResult(False, summary, data or {}, error=error, read_only=read_only)


def _page_trouble(page: web_links.Page) -> SkillResult | None:
    if page.why and not page.links:
        return _fail(f"Not done: {page.why}", page.why if page.why in (web_links.NO_PAGE, web_links.NO_TAB) else NOTHING_FITS,
                     {"page": web_read.short_address(page.url)})
    wall = web_links.wall_of(page.url, page.title, page.text, len(page.links))
    if wall and page.browser and len(page.links) <= 10:
        return web_links.wall_result(wall, page)
    return None


_CANVAS_HOSTS = re.compile(r"(?:^|\.)(?:figma\.com|canva\.com|miro\.com|excalidraw\.com|photopea\.com|tldraw\.com|"
                           r"earth\.google\.com|docs\.google\.com|sheets\.google\.com|slides\.google\.com)$", re.I)


def _not_structural(page: web_links.Page, found: list[Card]) -> str:
    """Why this page cannot be worked from its structure ("" when it can): it gives almost no links, or it is an
    app drawn on a canvas."""
    host = (urlsplit(page.url).hostname or "").lower()
    if _CANVAS_HOSTS.search(host) or (host.endswith("google.com") and urlsplit(page.url).path.startswith("/maps")):
        return "this page is an app drawn as one picture (a canvas), which has no links or items to choose by structure"
    if page.source == "browser" and not page.links:
        return "the browser gives no links for this page (it may be drawn as one picture, or still loading)"
    return ""


def _choose(args: dict[str, Any]) -> tuple[web_links.Page, list[Card], Want, Choice]:
    page = read_page(args)
    want = web_page.want_from(args)
    found = _with_menus(page_cards(page), want) if page.links else []
    return page, found, want, web_page.choose(found, want, page.url)


def _do_list(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    page, found, want, choice = _choose(args)
    trouble = _page_trouble(page)
    if trouble is not None:
        return trouble
    where = web_read.short_address(page.url) or "the page"
    if not choice.listed:
        why = _not_structural(page, found)
        return _fail(f"Found no {web_page._plural(choice.kind)} on {where}" + (f": {why}. Use screen_job for this page."
                     if why else ". Do not make up addresses: say so, or list kind \"link\"."),
                     NOT_BY_STRUCTURE if why else NOTHING_FITS, {"page_url": page.url, "items": []})
    pool = choice.listed
    if want.text:
        pool = [c for c in pool if web_page.match_score(want.text, c.text) >= web_page.MATCH_MIN]
    if want.latest:
        pool = sorted(pool, key=lambda c: (c.age_days is None, c.age_days or 0.0))
    count = max(1, min(LIST_MAX, int(args.get("count") or LIST_MAX)))
    items = _listing(pool[:count])
    note_candidates(ctx, items, "web.pick")
    passed = choice.passed_line()
    data = {"items": items, "count": len(items), "kind": choice.kind, "page_url": page.url, "page_title": page.title,
            "on_page": len(choice.listed), "passed_over": passed, "source": page.source}
    if not items:
        return _fail(f'No {choice.kind} on {where} is about "{want.text[:60]}". It has {len(choice.listed)}: '
                     f"{_line(_listing(choice.listed[:6]))}", NOTHING_FITS, data)
    return SkillResult(True, f"{where} shows {len(choice.listed)} {web_page._plural(choice.kind)}"
                       + (f" (not counted: {passed})" if passed else "") + f"; the first {len(items)}"
                       + (", newest first" if want.latest else ", in the page's order") + f": {_line(items)}. "
                       "Their addresses are in data.items: to open one call web.pick with nth or text, never another "
                       "address.", data, read_only=True, verified=True, seen=f"{len(items)} read from the page")


def _acts(url: str) -> str:
    """Why this address is not opened here ("" when it is only a page): the address itself names an action (sign
    out, delete, buy again, a download). Opening it would do that, with no question; ``web.press`` asks first."""
    from . import web_safe

    found = web_safe.address_class(url)
    if found is None:
        return ""
    how = ("Call web.press with the link's words: it asks the user first" if features.WEB_PRESS_AND_TYPE else
           "If the user wants that done, use screen_job for it: it asks the user first")
    return f"its address does more than open a page (it {found.does}), and this skill only opens pages. {how}"


def _do_open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    started = time.perf_counter()
    page, found, want, choice = _choose(args)
    trouble = _page_trouble(page)
    if trouble is not None:
        return trouble
    where = web_read.short_address(page.url) or "the page"
    read_s = time.perf_counter() - started
    data: dict[str, Any] = {"page_url": page.url, "kind": choice.kind, "on_page": choice.of,
                            "passed_over": choice.passed_line()}
    if choice.card is None:
        why = _not_structural(page, found)
        if why:
            return _fail(f"Not opened: {why}. Use screen_job for this page.", NOT_BY_STRUCTURE, data)
        shown = _listing(choice.listed[:6])
        data["items"] = shown
        return _fail(f"Not opened: {choice.why} ({where})." + (f" It shows: {_line(shown)}. Ask the user which, or "
                     "call again with nth." if shown else " Nothing was clicked."), NOTHING_FITS, data)
    card = choice.card
    blocked = _may_open(card.url) or _acts(card.url)
    if blocked:
        return _fail(f'Not opened: "{card.text[:80]}" was chosen ({choice.why}), but {blocked}.', NOTHING_FITS,
                     {**data, "chosen": card.facts(choice.n)})
    browser, in_browser = _browser_for(args, ctx, card.url, page)
    opened = open_checked(card.url, browser, ctx)
    facts = card.facts(choice.n)
    data.update(chosen=facts, why=choice.why, url=card.url, opened={"title": card.text, "url": card.url},
                checked=opened["ok"], read_s=round(read_s, 2), open_s=opened["took_s"])
    if opened.get("landed"):
        data["landed"] = opened["landed"]
    note_candidates(ctx, _listing(choice.listed[:20]), "web.pick")
    if card.kind == VIDEO:
        note_video(ctx, card.url, card.text)
    log.info("web.pick: %s %d of %d chosen in %.2f s, opened and checked (%s) in %.2f s", choice.kind, choice.n,
             choice.of, read_s, opened["ok"], opened["took_s"])
    said = f' It is dated "{card.when}".' if card.when else ""
    head = f'Opened "{card.text[:100]}" ({card.url}) in a new tab{in_browser}: {choice.why}.{said}'
    if opened["ok"] is False:
        return SkillResult(False, f"{head} But the browser's tab in front shows "
                           f"{web_read.short_address(opened['shown']) or 'another page'} instead, also after opening "
                           "it a second time. Say so; do not say it is open.", data, error=NOT_SHOWN, verified=False,
                           seen="the tab in front shows another address")
    if opened["ok"] is None:
        return SkillResult(True, head + " Voxling could not read the browser's address to check it, so say it was "
                           "opened, not that it shows.", data)
    after = ""
    if card.kind == VIDEO:
        after = summary_next(ctx)
    elif opened.get("landed"):
        after = f" The link led on to {web_read.short_address(opened['landed'])}."
    return SkillResult(True, head + " The browser's tab shows it." + after, data, verified=True,
                       seen="the tab in front shows the page chosen")


def _do_next(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    page = read_page(args)
    trouble = _page_trouble(page)
    if trouble is not None:
        return trouble
    back = str(args.get("action") or "") == "previous_page"
    link = web_page.next_page([l for l in page.links if l.url], page.url, back=back)
    which = "previous" if back else "next"
    where = web_read.short_address(page.url) or "the page"
    if link is None:
        return _fail(f"Not done: {where} has no link to a {which} page that Voxling can tell by its words or its "
                     "address (the list may load more as it is scrolled: use scroll, or screen_job).", NO_NEXT_PAGE,
                     {"page_url": page.url})
    url = web_links.clean_url(web_links.unwrap(link.url))
    blocked = _may_open(url) or _acts(url)
    if blocked:
        return _fail(f"Not opened: {blocked}.", NO_NEXT_PAGE, {"page_url": page.url})
    browser, in_browser = _browser_for(args, ctx, url, page)
    opened = open_checked(url, browser, ctx)
    data = {"page_url": page.url, "url": url, "checked": opened["ok"], "page": web_page._page_number(url)}
    head = f"Opened the {which} page of the list ({url}) in a new tab{in_browser}"
    if opened["ok"] is False:
        return SkillResult(False, f"{head}, but the tab in front shows another page. Say so.", data, error=NOT_SHOWN,
                           verified=False, seen="the tab in front shows another address")
    return SkillResult(True, f"{head}. " + ("The browser's tab shows it. " if opened["ok"] else "")
                       + "Call web.pick again to choose on it.", data, verified=True if opened["ok"] else None,
                       seen="the tab in front shows the next page" if opened["ok"] else "")


# =========================================================================== a site's own search

_LD = re.compile(r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.I | re.S)
_OPENSEARCH = re.compile(r"<link[^>]+type=[\"']application/opensearchdescription\+xml[\"'][^>]*>", re.I)
_HREF = re.compile(r"href=[\"']([^\"']+)[\"']", re.I)
_OS_URL = re.compile(r"<Url[^>]+type=[\"']text/html[\"'][^>]*template=[\"']([^\"']+)[\"']|"
                     r"<Url[^>]+template=[\"']([^\"']+)[\"'][^>]*type=[\"']text/html[\"']", re.I)
_FORM = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.I | re.S)
_INPUT = re.compile(r"<input\b([^>]*)>", re.I)
_ATTR = re.compile(r"([a-zA-Z\-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))")
_SEARCH_NAMES = ("q", "s", "query", "search", "k", "keyword", "keywords", "term", "text", "search_query", "p", "w")


def _attrs(raw: str) -> dict[str, str]:
    return {m.group(1).lower(): unescape(m.group(2) or m.group(3) or m.group(4) or "") for m in _ATTR.finditer(raw)}


def _ld_targets(node: Any, depth: int = 0) -> list[str]:
    if depth > 8:
        return []
    out: list[str] = []
    if isinstance(node, list):
        for item in node:
            out += _ld_targets(item, depth + 1)
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "SearchAction" or (isinstance(kind, list) and "SearchAction" in kind):
            target = node.get("target")
            if isinstance(target, dict):
                target = target.get("urlTemplate") or target.get("url")
            if isinstance(target, list):
                target = next((t if isinstance(t, str) else (t or {}).get("urlTemplate") for t in target), "")
            if isinstance(target, str):
                out.append(target)
        for value in node.values():
            if isinstance(value, (dict, list)):
                out += _ld_targets(value, depth + 1)
    return out


def search_template(html_text: str, base: str, fetch: Callable[[str], str] | None = None) -> tuple[str, str]:
    """(an address with ``{q}`` where the words go, how it was found) for a site's own search, from what its page
    declares: a SearchAction in its data, its OpenSearch description, or its search form. ("", "") when it has none."""
    head = (html_text or "")[:SEARCH_FORM_BYTES]
    site = web_links.site_of((urlsplit(base).hostname or "").lower())

    def own(url: str) -> bool:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and web_links.site_of((parts.hostname or "").lower()) == site

    for block in _LD.findall(head):
        try:
            data = json.loads(unescape(block.strip()))
        except ValueError:
            continue
        for target in _ld_targets(data):
            url = urljoin(base, target)
            filled = re.sub(r"\{[^{}]*\}", "{q}", url, count=1)
            if "{q}" in filled and own(filled):
                return filled, "the search its pages declare"
    link = _OPENSEARCH.search(head)
    if link and fetch is not None:
        href = _HREF.search(link.group(0))
        if href and own(urljoin(base, unescape(href.group(1)))):
            try:
                described = fetch(urljoin(base, unescape(href.group(1))))
            except Exception:  # noqa: BLE001 - the form is tried next
                described = ""
            m = _OS_URL.search(described or "")
            if m:
                url = urljoin(base, unescape(m.group(1) or m.group(2)))
                filled = re.sub(r"\{searchTerms\??\}", "{q}", url)
                filled = re.sub(r"[?&][^=&]+=\{[^{}]*\?\}", "", filled)  # optional fields left out
                if "{q}" in filled and "{" not in filled.replace("{q}", "") and own(filled):
                    return filled, "its search description"
    for raw, inner in _FORM.findall(head):
        form = _attrs(raw)
        if form.get("method", "get").lower() != "get":
            continue
        fields = [_attrs(i) for i in _INPUT.findall(inner)]
        box = next((f for f in fields if f.get("name") and (f.get("type", "text").lower() == "search"
                                                            or f.get("name", "").lower() in _SEARCH_NAMES)
                    and f.get("type", "text").lower() in ("search", "text")), None)
        role = f"{form.get('role', '')} {form.get('class', '')} {form.get('id', '')} {form.get('action', '')}".lower()
        if box is None or (box.get("type", "text").lower() != "search" and "search" not in role and box["name"].lower()
                           not in ("q", "s", "query", "search")):
            continue
        action = urljoin(base, form.get("action") or base)
        if not own(action):
            continue
        hidden = "".join(f"&{quote_plus(f['name'])}={quote_plus(f.get('value', ''))}" for f in fields
                         if f.get("type", "").lower() == "hidden" and f.get("name") and len(f.get("value", "")) <= 60)
        joiner = "&" if "?" in action else "?"
        return f"{action}{joiner}{quote_plus(box['name'])}={{q}}{hidden}", "its search form"
    return "", ""


def _known_search(host: str) -> str:
    """The search address of a site Voxling already knows (``web.SEARCH_SITES``), with {q}."""
    site = web_links.site_of(host)
    for key, (_name, template) in SEARCH_SITES.items():
        if key in ("web", "images", "news", "maps"):
            continue
        if web_links.site_of((urlsplit(template).hostname or "").lower()) == site:
            return template
    return ""


def _fetch_text(url: str) -> str:
    client = web_read._client()
    try:
        return web_read.fetch(client, url)[2]
    finally:
        client.close()


def _do_search(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from voxling.core import private

    from .web import DEFAULT_ENGINE, search_url

    query = " ".join(str(args.get("query") or args.get("text") or "").split())
    if not query:
        raise Refused(N_("Say what to search for."))
    if private.local_only():
        return _fail(f"Not done: {private.BLOCKED}", private.BLOCKED, read_only=False)
    raw = str(args.get("url") or "").strip()
    page = web_links.Page(url=normalize_url(raw)) if raw else read_page({"tab": args.get("tab")})
    if not page.url or urlsplit(page.url).scheme not in ("http", "https"):
        return _fail("Not done: no web page is in front to search on. Give the site as url, or use web.search.",
                     web_links.NO_PAGE)
    host = (urlsplit(page.url).hostname or "").lower()
    site = web_links.site_of(host)
    template, how = _known_search(host), "the site's own search"
    if not template:
        try:
            body = FETCH(page.url)
        except Exception:  # noqa: BLE001 - the web search limited to the site is used instead
            body = ""
        if not body and urlsplit(page.url).path not in ("", "/"):
            try:
                body = FETCH(f"https://{host}/")
            except Exception:  # noqa: BLE001
                body = ""
        template, how = search_template(body, page.url, FETCH)
    if template:
        url = template.replace("{q}", quote_plus(query))
    else:
        engine = str(getattr(ctx.settings, "search_engine", "") or DEFAULT_ENGINE)
        url, _where = search_url(query, "web", site, engine)
        how = f"the web search limited to {site} (the site declares no search of its own)"
    blocked = _may_open(url)
    if blocked:
        return _fail(f"Not opened: {blocked}.", NO_SITE_SEARCH, read_only=False)
    browser, in_browser = _browser_for(args, ctx, url, page if page.browser else None)
    _launch_noted(url, marked(N_("the search")), browser, ctx, kind=web_tabs.RESULTS)
    ok, shown = check_opened(url, browser.browser.key if getattr(browser, "browser", None) is not None else "")
    data = {"url": url, "site": site, "query": query, "how": how, "checked": ok}
    return SkillResult(True, f'Searched {site} for "{query}" with {how}, in a new tab{in_browser} ({url}). '
                       + ("The browser's tab shows it. " if ok else "")
                       + "To open one of its results call web.pick (which: \"first\", a number, or words).", data,
                       verified=True if ok else None, seen="the tab in front shows the search" if ok else "")


# =========================================================================== pressing: web.press does it

# ``web.pick`` with action "press" has no judgement of its own: it is ``web.press``, with the same classification,
# the same question and the same check after the yes (``web_act``). One way to press a control of a page, not two.


def _press_call(args: dict[str, Any]) -> dict[str, Any]:
    """This call's press as the call ``web.press`` gets for it."""
    from . import web_act

    out: dict[str, Any] = {}
    wanted = " ".join(str(args.get("text") or args.get("which") or "").split())[:200]
    if wanted:
        out["text"] = wanted
    nth = args.get("nth")
    if isinstance(nth, int) and not isinstance(nth, bool) and nth:
        out["nth"] = nth
    if isinstance(args.get(web_act.PLAN), dict):
        out[web_act.PLAN] = args[web_act.PLAN]
    return out


def _pressing(args: dict[str, Any]) -> bool:
    return str(args.get("action") or "open") == "press"


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    """Before any question: for a press, the page is read and the control found and judged, as ``web.press`` does."""
    from . import web_act

    args = {k: v for k, v in args.items() if k != web_act.PLAN}  # a plan is only ever made here
    if not _pressing(args) or not web_act.switched_on():
        return args  # (a press that is not switched on reads nothing: ``_do_press`` hands it over)
    call = _press_call(args)
    if not call.get("text"):
        return _fail("Not done: say which control, by its words (text).", NO_SUCH_CONTROL, read_only=False)
    try:
        planned = await asyncio.to_thread(web_act._plan_press, call, ctx)
    except Exception:
        log.exception("reading the page before a press failed")
        return SkillResult(False, "Not done: something went wrong while reading the page.",
                           error=N_("Something went wrong while reading the page."))
    if isinstance(planned, SkillResult):
        return planned
    return {**args, web_act.PLAN: planned[web_act.PLAN]}


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    if not _pressing(args):
        return SAFE
    from . import web_act

    if not web_act.switched_on():
        return SAFE  # nothing is pressed, so there is nothing to ask about
    return web_act._risk(_press_call(args), ctx)


def _do_press(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from . import web_act

    if not web_act.switched_on():
        return web_act.not_switched_on()  # this skill presses nothing: the on-screen worker does, with its questions
    call = _press_call(args)
    if not call.get("text"):
        return _fail("Not done: say which control, by its words (text).", NO_SUCH_CONTROL, read_only=False)
    return web_act._press(call, ctx)  # without a plan (called around the runner) it presses only what is harmless


# =========================================================================== the skill


def _pick(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    action = str(args.get("action") or "open")
    if action == "list":
        return _do_list(args, ctx)
    if action in ("next_page", "previous_page"):
        return _do_next(args, ctx)
    if action == "search":
        return _do_search(args, ctx)
    if action == "press":
        return _do_press(args, ctx)
    return _do_open(args, ctx)


async def _do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        return await asyncio.to_thread(_pick, args, ctx)
    except AskBrowser as exc:
        return exc.result()
    except Refused as exc:
        return SkillResult(False, f"Not done: {exc.message}", error=exc.message)
    except Exception:
        log.exception("web.pick failed")
        return SkillResult(False, "Not done: something went wrong while reading the page.",
                           error=N_("Something went wrong while reading the page."))


_ACTIONS = ("open", "list", "next_page", "previous_page", "search", "press")
_ACTION_WORDS = {"click": "open", "go": "open", "play": "open", "watch": "open", "select": "open", "choose": "open",
                 "show": "list", "read": "list", "links": "list", "items": "list", "next": "next_page",
                 "more": "next_page", "nextpage": "next_page", "previous": "previous_page", "prev": "previous_page",
                 "back": "previous_page", "find": "search", "query": "search", "tap": "press", "push": "press"}
_KEYS = ("action", "which", "nth", "latest", "text", "kind", "query", "count", "tab", "url", "browser", "remember")


def _normalize(args: dict[str, Any]) -> dict[str, Any]:
    """Whatever a model sends becomes a valid call: other names for the same fields, a number given as words, an
    action given as a verb, and fields this skill does not have are dropped (never an "unknown argument")."""
    for alias, key in (("item", "which"), ("target", "which"), ("pick", "which"), ("position", "nth"), ("index", "nth"),
                       ("number", "nth"), ("n", "nth"), ("ordinal", "nth"), ("about", "text"), ("title", "text"),
                       ("name", "text"), ("label", "text"), ("contains", "text"), ("type", "kind"), ("newest", "latest"),
                       ("most_recent", "latest"), ("search", "query"), ("q", "query"), ("page", "tab"), ("site", "url"),
                       ("limit", "count"), ("link", "url")):
        if alias in args and key not in args:
            args[key] = args.pop(alias)
    action = str(args.get("action") or "").strip().lower().replace(" ", "_").replace("-", "_")
    action = _ACTION_WORDS.get(action.replace("_", ""), action)
    if action in _ACTIONS:
        args["action"] = action
    else:
        args.pop("action", None)
        if args.get("query") and not any(args.get(k) for k in ("which", "nth", "text", "latest")):
            args["action"] = "search"
    nth = args.get("nth")
    if isinstance(nth, str):
        parsed = web_page.parse_which(nth)
        if parsed.nth:
            args["nth"] = parsed.nth
        else:
            args.pop("nth")
            if parsed.latest:
                args["latest"] = True
            elif "which" not in args:
                args["which"] = nth
    elif isinstance(nth, float):
        args["nth"] = int(nth)
    if isinstance(args.get("latest"), str):
        args["latest"] = args["latest"].strip().lower() in ("true", "yes", "1", "latest", "newest")
    if isinstance(args.get("which"), (int, float)) and not isinstance(args.get("which"), bool):
        args.setdefault("nth", int(args.pop("which")))
    kind = args.get("kind")
    if isinstance(kind, str):
        key = web_page.fold(kind)
        key = {"link": PAGE, "links": PAGE, "story": "article", "news": "article", "item": "product"}.get(
            key, web_page._KIND_WORDS.get(key, key))
        if key in web_page.KINDS or key == ANY:
            args["kind"] = key
        else:
            args.pop("kind")
    for key in [k for k in args if k not in _KEYS]:
        args.pop(key)
    for key in ("which", "text", "query", "tab", "url"):
        if key in args and not isinstance(args[key], str):
            args[key] = str(args[key])
    return args


def _describe(a: dict[str, Any]) -> str:
    where = web_read.short_address(str(a.get("url") or "")) if a.get("url") else (
        f'the tab "{str(a.get("tab"))[:60]}"' if a.get("tab") else "the page in front")
    action = str(a.get("action") or "open")
    which = str(a.get("which") or a.get("text") or ("the newest" if a.get("latest") else
                                                     (f"number {a.get('nth')}" if a.get("nth") else "the first")))[:60]
    kind = str(a.get("kind") or "item")
    if action == "list":
        return f"List the {kind}s on {where}."
    if action in ("next_page", "previous_page"):
        return f"Open the {'next' if action == 'next_page' else 'previous'} page of the list on {where}."
    if action == "search":
        return f'Search {where} for "{str(a.get("query") or "")[:60]}".'
    if action == "press":
        return f'Press "{which}" on {where}.'
    return f"Open {which} ({kind}) on {where} in a new tab."


_skill = FunctionSkill(
    "web.pick",
    "Open a thing on the web page in front (or tab) by the page's structure, never by a click: the first, third, "
    "last or latest video, story, product, result or link, or the one about some words; or list them, go to the "
    "next page, search the site. Skips adverts, shorts, channels and menus, and checks the tab it opened. Use "
    "this, not act click, to open anything on a web page.",
    {"type": "object", "properties": {
        "which": {"type": "string", "maxLength": 200,
                  "description": 'The user\'s own words for it, any language: "first video", "الثالث", "latest", '
                                 '"the one about the budget".'},
        "action": {"type": "string", "enum": list(_ACTIONS),
                   "description": "open (default): in a new tab. list: what the page holds. search: the site's own "
                                  "search for query."},
        "nth": {"type": "integer", "minimum": -1, "maximum": 200, "description": "1 = first, 3 = third, -1 = last."},
        "latest": {"type": "boolean", "description": "true: the newest by the date the page gives."},
        "text": {"type": "string", "maxLength": 200, "description": "Words its title holds."},
        "kind": {"type": "string", "enum": [*web_page.KINDS, ANY],
                 "description": "video, article, product, result, channel, playlist, short, page (any link). "
                                "Default: what the page mainly holds."},
        "query": {"type": "string", "maxLength": 200, "description": "With action search: what to search for."},
        "count": {"type": "integer", "minimum": 1, "maximum": LIST_MAX, "description": "With list: how many."},
        "tab": {"type": "string", "maxLength": 200, "description": "An open tab's title or address. Default: the "
                                                                    "page in front."},
        "url": {"type": "string", "maxLength": 2048, "description": "Only a page address the user gave, when it is "
                                                                     "not open."},
        **BROWSER_PARAMS,
    }, "additionalProperties": False},
    _do, _describe, _risk, prepare_fn=_prepare)
_skill.timeout_s = 45.0  # type: ignore[attr-defined]
_skill.normalize = _normalize  # type: ignore[attr-defined]
register(_skill)

app_rules.judge_by("web.pick", lambda args, ctx: [] if args.get("url") else app_rules.reads_in(front=not args.get("tab")))

_SAYS = (_skill.summary, str(_skill.params["properties"]["action"]["description"]))


def say_press(on: bool) -> None:
    """What this skill says of itself: with pressing switched on (``core.features``) it names its "press" action,
    which is ``web.press``; off, it does not offer one (a call that asks for it anyway is handed to the screen)."""
    summary, action = _SAYS
    if on:
        summary = summary.replace("search the site. Skips", "search the site, press More or a tab. Skips")
        action += " press: the same as web.press (text: the control's words)."
    _skill.summary = summary
    _skill.params["properties"]["action"]["description"] = action


say_press(bool(features.WEB_PRESS_AND_TYPE))

# Tests replace these; they are looked up at call time.
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
FETCH: Callable[[str], str] = _fetch_text
