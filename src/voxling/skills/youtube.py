"""YouTube's search results and videos, read from the data its own pages carry.

On 30 Dec 2026 "the latest interview with ..." opened the advert at the top of the results, and the summary of that
advert failed. A results page tells an advert from a video, a short from a video, and how old each video is, in the
data it is drawn from (``ytInitialData``); a watch page tells whether its video is public and when it was published
(``ytInitialPlayerResponse``). Both are read over HTTPS without signing in, so the video can be chosen before any tab
is opened. When YouTube answers with something else (a cookie question, a new layout), the caller reads the browser's
page instead (``web_page.cards``).

"Latest": YouTube no longer sorts a search by date. It still filters by upload date, so the newest is looked for in
this week's videos, then this month's, then this year's, and chosen by each video's own age. When a kind of video is
asked for (an interview, a review, a trailer), only one of that kind ends the search (``youtube_kind``): this week's
news about a person is not "the latest interview" with them.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Iterator
from urllib.parse import quote_plus, unquote

from voxling.core.text import N_, fmt

from . import web_page, web_read, youtube_kind
from .web_page import CHANNEL, PLAYLIST, SHORT, VIDEO, Card

log = logging.getLogger(__name__)

RESULTS = "https://www.youtube.com/results?search_query={q}"
WATCH = "https://www.youtube.com/watch?v={id}"
# YouTube's own filter codes (the ``sp`` of a results address): videos only, and videos uploaded in a window.
VIDEOS_ONLY = "EgIQAQ%3D%3D"
WINDOWS: tuple[tuple[str, str, float], ...] = (  # (name, code, days)
    ("this week", "EgQIAxAB", 7.0), ("this month", "EgQIBBAB", 31.0), ("this year", "EgQIBRAB", 366.0))
LATEST_POOL = 10  # of a window's results, in YouTube's own order of relevance, the newest is chosen among these
RELEVANT_MIN = 0.5  # the share of the search's words a title must hold to count as about it


def results_url(query: str, code: str = "") -> str:
    url = RESULTS.format(q=quote_plus(" ".join((query or "").split())))
    return f"{url}&sp={code}" if code else url


# =========================================================================== the data in a page


def page_data(html_text: str, name: str) -> dict[str, Any]:
    """The object a YouTube page assigns to ``name`` (``ytInitialData``, ``ytInitialPlayerResponse``), or {}."""
    for m in re.finditer(rf"(?:var\s+|window\[\"|window\.)?{name}(?:\"\])?\s*=\s*", html_text or ""):
        start = html_text.find("{", m.end() - 1, m.end() + 2)
        if start < 0:
            continue
        try:
            found, _end = json.JSONDecoder().raw_decode(html_text, start)
        except ValueError:
            continue
        if isinstance(found, dict):
            return found
    return {}


def _text(node: Any) -> str:
    """The words of one of YouTube's text nodes ({"simpleText"}, {"runs": [{"text"}]}, {"content"})."""
    if isinstance(node, str):
        return " ".join(node.split())
    if not isinstance(node, dict):
        return ""
    if isinstance(node.get("simpleText"), str):
        return " ".join(node["simpleText"].split())
    if isinstance(node.get("content"), str):
        return " ".join(node["content"].split())
    runs = node.get("runs")
    if isinstance(runs, list):
        return " ".join("".join(str(r.get("text") or "") for r in runs if isinstance(r, dict)).split())
    return ""


# Renderers that hold a paid placement: everything inside one is an advert.
_AD_KEYS = frozenset({
    "adSlotRenderer", "promotedVideoRenderer", "promotedSparklesWebRenderer", "promotedSparklesTextSearchRenderer",
    "searchPyvRenderer", "carouselAdRenderer", "inFeedAdLayoutRenderer", "statementBannerRenderer",
    "compactPromotedVideoRenderer", "bannerPromoRenderer", "adInfoRenderer", "linearAdSequenceRenderer",
    "squeezebackPlayerSidePanelAdLayoutRenderer", "videoMastheadAdV3Renderer", "brandVideoShelfRenderer",
    "brandVideoSingletonRenderer", "movingThumbnailAdRenderer", "shoppingCarouselRenderer"})
# Shelves beside the results: other people's searches, "people also watched", shorts.
_SHELF_KEYS = frozenset({"shelfRenderer", "horizontalCardListRenderer", "richShelfRenderer", "reelShelfRenderer",
                         "gridShelfViewModel", "verticalListRenderer", "horizontalListRenderer"})
_SKIP_KEYS = frozenset({"secondaryContents", "header", "topbar", "frameworkUpdates", "responseContext", "trackingParams",
                        "refinements", "subMenu", "thumbnail", "richThumbnail", "channelThumbnailSupportedRenderers",
                        "menu", "thumbnailOverlays", "detailedMetadataSnippets", "searchFilterGroupRenderer"})


def _video_card(node: dict[str, Any], order: int, today: date | None) -> Card | None:
    vid = str(node.get("videoId") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return None
    title = _text(node.get("title")) or _text(node.get("headline"))
    card = Card(title, WATCH.format(id=vid), VIDEO, order=order, host="youtube.com")
    when = _text(node.get("publishedTimeText"))
    badges = json.dumps(node.get("badges") or [])[:2000] + json.dumps(node.get("thumbnailOverlays") or [])[:3000]
    if "LIVE_NOW" in badges or '"style": "LIVE"' in badges:
        card.age_days, card.when = 0.0, "live now"
        card.extra["live"] = True
    elif node.get("upcomingEventData"):
        card.out = "upcoming"  # announced, not yet there to watch
    elif when:
        told = web_page.age_in(when, today)
        if told:
            card.age_days, card.when = told[0], when
    channel = _text(node.get("ownerText")) or _text(node.get("longBylineText")) or _text(node.get("shortBylineText"))
    # The channel's own short name ("@..."): often the one people say.
    handle = _find(node.get("ownerText") or node.get("longBylineText") or node.get("shortBylineText"), "canonicalBaseUrl")
    if handle.startswith("/@"):
        card.extra["handle"] = unquote(handle[2:])
    card.extra.update(channel=channel, length=_text(node.get("lengthText")), views=_text(node.get("viewCountText")))
    return card


def _lockup_card(node: dict[str, Any], order: int, today: date | None) -> Card | None:
    """YouTube's newer card (``lockupViewModel``): a video, a playlist or a mix, by its content type."""
    kind = str(node.get("contentType") or "")
    ident = str(node.get("contentId") or "")
    meta = (node.get("metadata") or {}).get("lockupMetadataViewModel") or {}
    title = _text(meta.get("title"))
    if "VIDEO" in kind and re.fullmatch(r"[A-Za-z0-9_-]{11}", ident):
        card = Card(title, WATCH.format(id=ident), VIDEO, order=order, host="youtube.com")
        for words in _strings(meta.get("metadata"), 12):
            told = web_page.age_in(words, today)
            if told and card.age_days is None:
                card.age_days, card.when = told[0], words
        return card
    if ident and ("PLAYLIST" in kind or "PODCAST" in kind or "ALBUM" in kind):
        return Card(title, f"https://www.youtube.com/playlist?list={ident}", PLAYLIST, order=order, host="youtube.com")
    return None


def _strings(node: Any, limit: int) -> Iterator[str]:
    """The short texts inside a node, in order."""
    stack, seen = [node], 0
    while stack and seen < limit:
        item = stack.pop(0)
        if isinstance(item, dict):
            words = _text(item)
            if words and len(words) <= 60:
                seen += 1
                yield words
            else:
                stack[0:0] = [v for v in item.values() if isinstance(v, (dict, list))]
        elif isinstance(item, list):
            stack[0:0] = [v for v in item if isinstance(v, (dict, list))]


def cards_in(data: dict[str, Any], *, today: date | None = None) -> list[Card]:
    """Every card of a results page's data, in the page's order: videos, with adverts, shorts, channels, playlists and
    the videos of side shelves marked as such (``Card.ad``, ``Card.kind``, ``Card.out``)."""
    out: list[Card] = []

    def walk(node: Any, ad: bool, shelf: str, depth: int) -> None:
        if depth > 40 or len(out) >= 400:
            return
        if isinstance(node, list):
            for item in node:
                walk(item, ad, shelf, depth + 1)
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if key in _SKIP_KEYS or not isinstance(value, (dict, list)):
                continue
            is_ad = ad or key in _AD_KEYS
            card: Card | None = None
            if isinstance(value, dict):
                if key in ("videoRenderer", "compactVideoRenderer", "gridVideoRenderer", "promotedVideoRenderer",
                           "compactPromotedVideoRenderer", "videoWithContextRenderer"):
                    card = _video_card(value, len(out), today)
                elif key in ("reelItemRenderer", "shortsLockupViewModel"):
                    vid = str(value.get("videoId") or "") or _find(value, "videoId")
                    title = _text(value.get("headline")) or _text((value.get("overlayMetadata") or {}).get("primaryText")) \
                        or str(value.get("accessibilityText") or "")
                    if vid:
                        card = Card(title, f"https://www.youtube.com/shorts/{vid}", SHORT, order=len(out),
                                    host="youtube.com")
                elif key == "channelRenderer":
                    base = _find(value, "canonicalBaseUrl") or (f"/channel/{value.get('channelId')}" if value.get("channelId") else "")
                    if base:
                        card = Card(_text(value.get("title")), "https://www.youtube.com" + base, CHANNEL, order=len(out),
                                    host="youtube.com")
                elif key in ("playlistRenderer", "radioRenderer", "compactPlaylistRenderer", "showRenderer"):
                    ident = str(value.get("playlistId") or "")
                    if ident:
                        card = Card(_text(value.get("title")), f"https://www.youtube.com/playlist?list={ident}", PLAYLIST,
                                    order=len(out), host="youtube.com")
                elif key == "lockupViewModel":
                    card = _lockup_card(value, len(out), today)
            if card is not None:
                if is_ad:
                    card.ad = "YouTube's own data marks it as an advert"
                elif shelf and card.kind == VIDEO and not card.out:
                    card.out = "shelf"
                    card.extra["shelf"] = shelf
                out.append(card)
                continue
            inner = shelf
            if key in _SHELF_KEYS and isinstance(value, dict) and not shelf:
                inner = _text(value.get("title")) or _text((value.get("header") or {}).get("title")) or "a shelf"
                if key in ("verticalListRenderer", "horizontalListRenderer"):
                    inner = shelf  # only a list inside a shelf, never one by itself
            walk(value, is_ad, inner, depth + 1)

    walk(data.get("contents") if isinstance(data.get("contents"), (dict, list)) else data, False, "", 0)
    seen: set[str] = set()
    unique: list[Card] = []
    for card in out:  # one card for each destination: an advert's copy of a video does not hide the video itself
        key = card.url + ("#ad" if card.ad else "")
        if key not in seen:
            seen.add(key)
            unique.append(card)
    return unique


def _find(node: Any, name: str, depth: int = 0) -> str:
    """The first string value named ``name`` inside a node."""
    if depth > 12:
        return ""
    if isinstance(node, dict):
        value = node.get(name)
        if isinstance(value, str) and value:
            return value
        for inner in node.values():
            found = _find(inner, name, depth + 1) if isinstance(inner, (dict, list)) else ""
            if found:
                return found
    elif isinstance(node, list):
        for inner in node:
            found = _find(inner, name, depth + 1) if isinstance(inner, (dict, list)) else ""
            if found:
                return found
    return ""


# =========================================================================== searching


@dataclass
class Results:
    """What a YouTube search holds: its cards in order, the address they were read from, and why none were."""

    cards: list[Card] = field(default_factory=list)
    url: str = ""
    why: str = ""
    window: str = ""  # the upload-date window they are from ("this week"); "" for all time
    tried: list[str] = field(default_factory=list)
    took_s: float = 0.0
    judge: Any = None  # a kind of video was asked for: how each video fits (``youtube_kind.Judge``)


def _fetch(url: str) -> str:
    client = web_read._client()
    try:
        _final, _ctype, body = web_read.fetch(client, url)
    finally:
        client.close()
    return body


def results(query: str, code: str = "", *, today: date | None = None) -> Results:
    """The cards of one results page, or ``why`` they could not be read."""
    url = results_url(query, code)
    started = time.perf_counter()
    try:
        body = FETCH(url)
    except web_read.FetchFailed as exc:
        return Results(url=url, why=exc.why, took_s=time.perf_counter() - started)
    except Exception:  # noqa: BLE001 - the browser's page is read instead
        log.debug("YouTube's results could not be fetched", exc_info=True)
        return Results(url=url, why=web_read.UNREACHABLE, took_s=time.perf_counter() - started)
    data = page_data(body, "ytInitialData")
    found = cards_in(data, today=today) if data else []
    why = "" if found else ("YouTube answered with a page that holds no results (it may be asking about cookies)"
                            if not data else "YouTube found nothing for these words")
    return Results(found, url, why, took_s=time.perf_counter() - started)


def _usable(found: list[Card]) -> list[Card]:
    return [c for c in found if c.kind == VIDEO and not c.ad and not c.out]


def latest(query: str, *, today: date | None = None, judge: Any = None) -> Results:
    """The newest videos about ``query``: the smallest upload-date window that holds one (this week, this month, this
    year, then all time). ``cards``: that window's results in YouTube's own order. With ``judge`` (a kind of video was
    asked for) a window counts only when it holds a video that surely is of that kind."""
    tried: list[str] = []
    last = Results()
    for name, code, _days in WINDOWS + (("all time", VIDEOS_ONLY, 0.0),):
        found = results(query, code, today=today)
        if judge is not None and judge.cards and not _usable(found.cards):
            tried.append(name)
            if found.why and "nothing for these words" not in found.why:
                break  # what the smaller windows held is all there is
            continue
        last = found
        tried.append(name)
        if judge is not None and judge.ask:
            last.judge = judge
            if judge.add(_usable(last.cards)):
                last.tried = tried
                return last
        elif _relevant(_usable(last.cards), query):
            last.window, last.tried = ("" if name == "all time" else name), tried
            return last
        if last.why and not last.cards and "nothing for these words" not in last.why:
            break  # YouTube is not answering with results: asking again changes nothing
    last.tried = tried
    return last


def _relevant(videos: list[Card], query: str) -> list[Card]:
    """The videos about the search's words among a window's first results; with none that say so in their title or
    channel, YouTube's own first five."""
    pool = videos[:LATEST_POOL]
    about = [c for c in pool if web_page.match_score(query, f"{c.text} {c.extra.get('channel') or ''}") >= RELEVANT_MIN]
    return about or pool[:5]


def window_of(card: Card) -> str:
    """The upload window a video's own age falls in ("this month"); "" when it is older or gives none."""
    return next((name for name, _code, days in WINDOWS if card.age_days is not None and card.age_days <= days), "")


def newest(found: list[Card], query: str, judge: Any = None) -> tuple[Card | None, str]:
    """(the newest video about ``query`` among ``found``, why it): by the age each result gives. With ``judge``: the
    newest of the kind asked for among everything it saw, else the closest video and that it is not one."""
    if judge is not None and judge.ask:
        ranked = judge.ranked()
        pick = ranked[0] if ranked else newest(found, query)[0]
        if pick is not None:
            return pick, judge.why(pick)
    pool = _relevant(_usable(found), query)
    if not pool:
        return None, "the results hold no video"
    dated = [c for c in pool if c.age_days is not None]
    if not dated:
        return pool[0], "YouTube gave no dates for these results, so this is its first video, not surely the newest"
    pick = min(dated, key=lambda c: (c.age_days, pool.index(c)))
    return pick, f'the newest of the {len(dated)} videos about it that YouTube lists ("{pick.when}")'


# =========================================================================== one video


# Why a video cannot be watched from outside, as the user is told (inside video.NOT_WATCHABLE).
PRIVATE = N_("it is private")
NEEDS_SIGN_IN = N_("YouTube asks for a sign-in to play it (age-restricted or members only)")
LIVE = N_("it is live or has not been shown yet")
UNLISTED = N_("it is unlisted (not a public video; adverts usually are)")
NO_PLAY = N_("YouTube cannot play it")
NO_PLAY_BECAUSE = N_("YouTube cannot play it ({reason})")


@dataclass
class Facts:
    """What a watch page says about its video. ``known`` False: the page could not be read (nothing is claimed)."""

    id: str = ""
    known: bool = False
    title: str = ""
    channel: str = ""
    published: str = ""  # YYYY-MM-DD
    seconds: int = 0
    unlisted: bool = False
    private: bool = False
    live: bool = False  # live now, or a premiere not yet shown
    playable: bool = True
    reason: str = ""  # YouTube's own words when it cannot be played
    needs_sign_in: bool = False

    @property
    def age_days(self) -> float | None:
        try:
            return float((date.today() - date.fromisoformat(self.published)).days) if self.published else None
        except ValueError:
            return None

    @property
    def watchable(self) -> bool:
        """Can a service that only sees public videos watch it?"""
        return not self.known or (self.playable and not (self.unlisted or self.private or self.live or self.needs_sign_in))

    def trouble(self) -> str:
        """In plain words, why it cannot be watched from outside; "" when it can (or nothing is known)."""
        if not self.known or self.watchable:
            return ""
        if self.private:
            return PRIVATE
        if self.needs_sign_in:
            return NEEDS_SIGN_IN
        if self.live:
            return LIVE
        if self.unlisted:
            return UNLISTED
        return fmt(NO_PLAY_BECAUSE, reason=self.reason[:80]) if self.reason else NO_PLAY

    def as_data(self) -> dict[str, Any]:
        out: dict[str, Any] = {"title": self.title, "channel": self.channel, "published": self.published}
        if self.seconds:
            out["minutes"] = round(self.seconds / 60, 1)
        if self.unlisted:
            out["unlisted"] = True
        if self.live:
            out["live"] = True
        return {k: v for k, v in out.items() if v}


def facts_in(html_text: str, vid: str = "") -> Facts:
    data = page_data(html_text, "ytInitialPlayerResponse")
    if not data:
        return Facts(vid)
    details = data.get("videoDetails") if isinstance(data.get("videoDetails"), dict) else {}
    micro = (data.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    status = data.get("playabilityStatus") if isinstance(data.get("playabilityStatus"), dict) else {}
    state = str(status.get("status") or "OK").upper()
    live = micro.get("liveBroadcastDetails") if isinstance(micro.get("liveBroadcastDetails"), dict) else {}
    out = Facts(str(details.get("videoId") or vid), True, " ".join(str(details.get("title") or "").split()),
                str(details.get("author") or micro.get("ownerChannelName") or ""))
    stamp = str(micro.get("publishDate") or micro.get("uploadDate") or "")
    try:
        out.published = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date().isoformat() if stamp else ""
    except ValueError:
        out.published = stamp[:10] if re.match(r"20\d\d-\d\d-\d\d", stamp) else ""
    try:
        out.seconds = int(details.get("lengthSeconds") or micro.get("lengthSeconds") or 0)
    except (TypeError, ValueError):
        out.seconds = 0
    out.unlisted = micro.get("isUnlisted") is True
    out.private = details.get("isPrivate") is True
    out.live = bool(live.get("isLiveNow")) or bool(details.get("isUpcoming")) or state == "LIVE_STREAM_OFFLINE"
    out.playable = state in ("OK", "LIVE_STREAM_OFFLINE")
    out.needs_sign_in = state == "LOGIN_REQUIRED"
    out.reason = " ".join(str(status.get("reason") or "").split())
    if not details and state == "OK":
        return Facts(vid)  # a page without the video's details says nothing either way
    return out


def facts(vid: str) -> Facts:
    """What YouTube's watch page says about a video (one fetch, a few tenths of a second). Never raises."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        return Facts(vid)
    started = time.perf_counter()
    try:
        body = FETCH(WATCH.format(id=vid))
    except Exception:  # noqa: BLE001 - nothing is known, and nothing is claimed
        log.debug("the watch page could not be fetched", exc_info=True)
        return Facts(vid)
    found = facts_in(body, vid)
    log.info("youtube: watch page read in %.2f s (known=%s, watchable=%s)", time.perf_counter() - started, found.known,
             found.watchable)
    return found


# Tests replace this; it is looked up at call time.
FETCH: Callable[[str], str] = _fetch
