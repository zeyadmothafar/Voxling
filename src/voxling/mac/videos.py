"""One video on YouTube, chosen from the data YouTube's own search page carries, and opened by its own address.

The search and the choice are the ones Windows has (``skills.youtube``): a plain fetch without signing in, where adverts,
shorts, channels and playlists are marked as such, and "latest" goes by the date. Only the address of a video on youtube.com
ever comes out of here. Nothing is clicked, and the results page is never opened.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from PySide6.QtCore import QDate, QLocale

from ..core import names as N
from ..core.text import join
from ..ui import i18n
from .actions import MacActionError
from .browser import BrowserRequest
from .labels import own

MAX_QUERY = 200
_WATCH = re.compile(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}")


@dataclass(frozen=True)
class Found:
    """The video that was chosen."""

    url: str
    title: str
    channel: str = ""
    when: str = ""  # the day it came out, or YouTube's own words for its age
    dated: bool = True  # False: "latest" was asked for and YouTube gave no dates

    @property
    def request(self) -> BrowserRequest:
        return BrowserRequest((self.url,))

    @property
    def shown(self) -> str:
        return f"“{self.title}” ({self.when})" if self.when else f"“{self.title}”"

    @property
    def details(self) -> str:
        lines = [self.channel, self.url] if self.channel else [self.url]
        if not self.dated:
            lines.append(own("YouTube gave no dates, so there may be a newer one."))
        return join(*lines, sep="\n")


@dataclass(frozen=True)
class Video:
    query: str
    latest: bool = False

    def named_by(self, said: str) -> bool:
        """Are the words to search for the user's own, in either script? Others are asked about before they go to YouTube."""
        return all(N.stands_in(word, said) for word in N.words(self.query))

    @property
    def question(self) -> str:
        """Asked before the search, when the words are not the user's own."""
        if self.latest:
            return own("Search YouTube for “{query}” and open the newest video in Safari?", query=self.query)
        return own("Search YouTube for “{query}” and open the best match in Safari?", query=self.query)

    def ask(self, found: Found) -> str:
        if self.latest and found.dated:
            return own("The newest video YouTube lists for “{query}” is {video}. Open it in Safari?", query=self.query, video=found.shown)
        return own("Open {video} on YouTube in Safari?", video=found.shown)

    def find(self) -> Found:
        """Search YouTube and choose. Opens nothing."""
        from ..skills import web_page, youtube

        results = youtube.latest(self.query) if self.latest else youtube.results(self.query)
        videos = youtube._usable(results.cards)
        if not videos:
            if results.cards or "nothing for these words" in results.why:
                raise MacActionError(own("YouTube lists no video for “{query}”. Nothing was opened.", query=self.query))
            raise MacActionError(own("Voxling could not read YouTube’s results, so nothing was opened."))
        card = youtube.newest(results.cards, self.query)[0] if self.latest else videos[0]
        if card is None or not _WATCH.fullmatch(card.url):
            raise MacActionError(own("Voxling could not read YouTube’s results, so nothing was opened."))
        facts = youtube.facts(web_page.video_id(card.url))
        return Found(card.url, _plain(facts.title or card.text) or "YouTube", _plain(facts.channel or card.extra.get("channel") or ""),
                     _day(facts.published) or _plain(card.when), not self.latest or card.age_days is not None)


def make_video(query: str, latest: bool) -> Video:
    """The search an assistant asked for. "Latest" is no word to search for: it says which one."""
    from ..skills import web_page

    query = " ".join(query.split())
    if len(query) > MAX_QUERY or any(unicodedata.category(c).startswith("C") for c in query):
        raise MacActionError("query is too long or holds hidden characters.")
    kept = [word for word in query.split() if web_page.fold(word).strip(".,:;!?") not in web_page._LATEST]
    if not kept:
        raise MacActionError("query is missing: say what the video is about.")
    return Video(" ".join(kept), latest or len(kept) < len(query.split()))


def opened(found: Found, result: str) -> str:
    """What is said once Safari shows the video."""
    return join(own("Opened {video} on YouTube.", video=found.shown), result)


def _plain(text: str) -> str:
    """Words from YouTube, for one line: nothing that hides or turns the text around it."""
    return " ".join("".join(" " if unicodedata.category(c).startswith("C") else c for c in str(text)).split())[:160]


def _day(iso: str) -> str:
    day = QDate.fromString(iso or "", "yyyy-MM-dd")
    return QLocale(i18n.current()).toString(day, "d MMMM yyyy") if day.isValid() else ""
