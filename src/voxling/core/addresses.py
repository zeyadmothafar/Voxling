"""Does a web address take text out of this conversation?

Opening ``https://site.example/?d=<text>`` hands the text to that site. A page or an email the model reads can ask it
to do just that with something else it read. An address is fine when the user said it, when a search or a list of links
gave it, or when there is nothing in it to speak of; any other that carries much, or carries something that was read,
is asked about first (``question``). ``Trail`` is one conversation's record: what was read, and which addresses were
found. Kept in memory only, and never logged.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit

from .text import N_, fmt

MAX_READ = 400_000  # characters of what was read that are kept, the newest
MAX_FOUND = 5_000
QUERY_MAX = 60  # letters and digits of the user's own words not counted
PATH_MAX = 110
HOST_MAX = 30
SEARCH_MAX = 150

_WORD = re.compile(r"[^\W_]+")
_URL = re.compile(r"https?://[^\s<>\"'`|\\^{}]+", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")

# Search pages of well-known services, and the fields that hold only what is searched for: the same as web.search.
_SEARCHES: tuple[tuple[re.Pattern[str], re.Pattern[str], frozenset[str]], ...] = tuple(
    (re.compile(host), re.compile(path), frozenset(fields.split())) for host, path, fields in (
        (r"(?:www\.|news\.|scholar\.)?google\.[a-z.]{2,6}", r"/(?:search|scholar)", "q hl gl tbm udm num start"),
        (r"(?:www\.)?google\.[a-z.]{2,6}", r"/maps(?:/search|/dir|/place)?/?[^@?]*", "q query api origin destination hl"),
        (r"(?:www\.)?bing\.com", r"/(?:search|images/search|news/search)", "q setlang cc"),
        (r"(?:www\.)?duckduckgo\.com", r"/", "q ia kl"),
        (r"(?:www\.|m\.)?youtube\.com", r"/results", "search_query"),
        (r"(?:www\.|m\.)?youtube\.com", r"/watch", "v t"),
        (r"[a-z-]{2,12}\.wikipedia\.org", r"/(?:w/index\.php|wiki/[^?]*)", "search title"),
        (r"(?:www\.)?amazon\.[a-z.]{2,6}", r"/s", "k i"),
    ))

REASON = N_("You did not give this address and no search found it, and it carries text with it that goes to {host}: "
            "{address}")
REASON_READ = N_("This address carries text that Voxling read for you, and opening it sends that text to {host}: "
                 "{address}")


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _WORD.findall(text)


def _strings(value: Any, depth: int = 0) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif depth < 8 and isinstance(value, dict):
        for v in value.values():
            yield from _strings(v, depth + 1)
    elif depth < 8 and isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _strings(v, depth + 1)


def _parts(url: str) -> tuple[str, str, str, str] | None:
    """(host, path, query, fragment), decoded, of an address with or without https://."""
    text = str(url or "").strip().strip("\"'<>")
    if "://" not in text[:12]:
        text = "https://" + text
    try:
        p = urlsplit(text)
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    # Decoded twice: "%2541" is still a letter to the site.
    return host, unquote(unquote(p.path)), unquote_plus(unquote_plus(p.query)), unquote(unquote(p.fragment))


def _key(host: str, path: str) -> tuple[str, str]:
    return host.removeprefix("www."), path.rstrip("/")


class Trail:
    """What was read in one conversation, and the addresses that searches, link lists and pages gave."""

    def __init__(self) -> None:
        self._read: list[str] = []  # words joined by single spaces, one entry per text
        self._size = 0
        self._found: dict[tuple[str, str], set[str]] = {}
        self._made: set[tuple[str, str, frozenset[str]]] = set()  # the model's own: a result that repeats it is no source

    def note_text(self, *values: Any) -> None:
        for text in _strings(values):
            words = " ".join(_words(text))
            if not words:
                continue
            self._read.append(f" {words} ")
            self._size += len(words)
        while self._size > MAX_READ and len(self._read) > 1:
            self._size -= len(self._read.pop(0)) - 2

    def note_call(self, args: Any, out: Any, *, finds: bool) -> None:
        """One call's arguments and result. ``finds``: its result comes from the web or a mailbox, so the
        addresses in it were found there (a file or the clipboard can hold what the model itself wrote)."""
        for text in _strings(args):
            for url in _URL.findall(text) or ([text] if len(text) < 4096 and re.match(r"[\w.-]+\.\w+[/?#]", text) else []):
                p = _parts(url)
                if p is not None:
                    self._made.add((*_key(p[0], p[1]), frozenset(_words(p[2] + " " + p[3]))))
        result = {k: v for k, v in out.items() if k not in ("skill", "status", "risk")} if isinstance(out, dict) else out
        self.note_text(result)
        if finds:
            for text in _strings(result):
                for url in _URL.findall(text):
                    self._find(url.rstrip(".,;:!?)]"))

    def _find(self, url: str) -> None:
        p = _parts(url)
        if p is None or len(self._found) >= MAX_FOUND:
            return
        key, rest = _key(p[0], p[1]), frozenset(_words(p[2] + " " + p[3]))
        if (*key, rest) not in self._made:
            self._found.setdefault(key, set()).update(rest)

    def found(self, host: str, path: str, rest: str) -> bool:
        known = self._found.get(_key(host, path))
        return known is not None and set(_words(rest)) <= known

    def has_read(self, words: list[str], said: set[str], *, only_codes: bool = False) -> bool:
        """Do these words carry something that was read: a code, a number, an email address, or a run of words?"""
        def read(piece: str) -> bool:
            return any(f" {piece} " in text for text in self._read)

        for w in words:
            digits = sum(c.isdigit() for c in w)
            telling = digits == len(w) >= 4 and not _YEAR.fullmatch(w) or 0 < digits < len(w) and len(w) >= 6
            if telling and w not in said and read(w):
                return True
        if only_codes:
            return False
        joined = "".join(words)
        for i in range(len(words) - 2):
            run = words[i:i + 3]
            if sum(map(len, run)) >= 11 and not set(run) <= said and read(" ".join(run)):
                return True
        # Written together ("johnsmithstreet12") or cut elsewhere: any 20 letters in a row that were read.
        if len(joined) >= 20 and not set(words) <= said:
            closed = [t.replace(" ", "") for t in self._read]
            return any(joined[i:i + 20] in t for i in range(0, len(joined) - 19) for t in closed)
        return False


def _is_search(host: str, path: str, url: str) -> bool:
    for hosts, paths, fields in _SEARCHES:
        if hosts.fullmatch(host) and paths.fullmatch(path or "/"):
            query = parse_qsl(urlsplit(url if "://" in url[:12] else "https://" + url).query, keep_blank_values=True)
            return all(k in fields for k, _v in query) and len(path) + sum(len(v) for _k, v in query) <= SEARCH_MAX
    return False


def question(url: str, said: Iterable[str], trail: Trail | None = None) -> str:
    """Why to ask before opening or fetching ``url``, or "". ``said``: the user's own words for the request."""
    p = _parts(url)
    if p is None:
        return ""
    host, path, query, fragment = p
    trail = trail or Trail()
    if trail.found(host, path, query + " " + fragment):
        return ""
    known = {w for line in said for w in _words(line)}
    sub = " ".join(host.split(".")[:-2])  # "secret.evil.example" carries text in its name
    words = _words(f"{sub} {path} {query} {fragment}")
    if not words:
        return ""
    fields = {"host": host, "address": _shown(url)}
    search = _is_search(host, path, url)
    if trail.has_read(words, known, only_codes=search):
        return fmt(REASON_READ, **fields)
    if search:
        return ""

    def size(text: str) -> int:
        return sum(len(w) for w in _words(text) if w not in known)

    opaque = any(w not in known and (len(w) >= 24 or len(w) >= 12 and any(c.isdigit() for c in w)
                                     and any(c.isalpha() for c in w)) for w in words)
    if opaque or size(query + " " + fragment) > QUERY_MAX or size(path) > PATH_MAX or size(sub) > HOST_MAX:
        return fmt(REASON, **fields)
    return ""


def _shown(url: str, limit: int = 300) -> str:
    text = " ".join(str(url).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


__all__ = ["Trail", "question"]
