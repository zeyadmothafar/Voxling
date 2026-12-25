"""Read article and search-result links from Safari's current accessibility document."""

from __future__ import annotations

import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from voxling.skills import browsers, web_links, web_results
from voxling.skills.web import is_local_address

from ..core.text import N_, fmt, fmt_n
from .actions import MacActionError
from .browser import BrowserError, BrowserRequest, MAX_TABS, browser_request_targets

_NUMBERS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
_NUMBERS.update(dict(zip("واحد اثنين ثلاثة أربعة خمسة ستة سبعة ثمانية تسعة عشرة".split(), range(1, 11))))
_COUNT = rf"(?P<count>\d{{1,2}}|{'|'.join(_NUMBERS)})"
_ENGLISH = r"(?:(?:from|on) (?:this|the current) (?:page|tab))?(?: ?in (?:new |separate )?(?:safari )?tabs?)?"
_ARABIC = r"(?: (?:في|من) (?:هذه الصفحة|الصفحة الحالية))?(?: في علامات تبويب (?:جديدة|منفصلة))?"
_STORY_COMMANDS = (
    rf"open (?:the )?(?:top |first )?{_COUNT} (?:news(?: stor(?:y|ies)| articles?| headlines?)?|stories|articles)"
    rf"(?: {_ENGLISH})?",
    rf"(?:افتح|إفتح) (?:أول |اول |أفضل |افضل |أهم |اهم )?{_COUNT} "
    rf"(?:أخبار|اخبار|الأخبار|الاخبار|خبر|أخبار الصفحة|اخبار الصفحة|مقالات|مقال|قصص إخبارية|قصص اخبارية){_ARABIC}",
)
_RESULT_COMMANDS = (
    rf"open (?:the )?(?:top |first )?{_COUNT} (?:search results?|results?)(?: {_ENGLISH})?",
    rf"(?:افتح|إفتح) (?:أول |اول |أفضل |افضل )?{_COUNT} (?:نتائج|نتيجة|نتائج البحث|نتيجة بحث){_ARABIC}",
)
_ARABIC_MARKS = dict.fromkeys([0x0640, *range(0x064B, 0x0653)])
_CONTROLS = frozenset({"Cc", "Cf", "Cs"})
_LANDMARKS = frozenset({
    "AXLandmarkNavigation", "AXLandmarkBanner", "AXLandmarkContentInfo", "AXLandmarkComplementary",
    "AXLandmarkSearch", "AXLandmarkForm",
})
_SKIP_ROLES = frozenset({
    "AXMenu", "AXMenuBar", "AXToolbar", "AXDialog", "AXSheet", "AXTextField", "AXTextArea", "AXSearchField",
})
_RESULT_PAGES = (
    ("google", {"/search", "/webhp"}, "q"),
    ("bing", {"/search"}, "q"),
    ("duckduckgo", {"/", "/html", "/lite"}, "q"),
    ("yahoo", {"/search"}, "p"),
)
_SCAN_SECONDS = 7.0
_MAX_NODES = 3500
_NO_PAGE = N_("Open the page you want to inspect in Safari and try again.")


def _match(text: str, commands: tuple[str, ...]) -> int | None:
    if len(text.splitlines()) != 1:
        return None
    command = " ".join(text.casefold().translate(_ARABIC_MARKS).split()).rstrip(".!?؟")
    for pattern in commands:
        match = re.fullmatch(pattern, command)
        if match:
            value = match["count"]
            count = int(value) if value.isdecimal() else _NUMBERS[value]
            return count if 1 <= count <= MAX_TABS else None
    return None


def match_stories(text: str) -> int | None:
    """Return the requested count for an explicit article-opening command."""
    return _match(text, _STORY_COMMANDS)


def match_search_results(text: str) -> int | None:
    """Return the requested count for an explicit search-results command."""
    return _match(text, _RESULT_COMMANDS)


@dataclass(frozen=True)
class Stories:
    """The first links of the page in front: news stories, or the results of a search."""

    count: int
    search: bool = False

    @property
    def title(self) -> str:
        if self.search:
            return fmt_n("Open {n} search result", "Open {n} search results", self.count)
        return fmt_n("Open {n} story from this page", "Open {n} stories from this page", self.count)

    def read(self) -> tuple[tuple[str, str], ...]:
        return _read(self.count, search=self.search)


def match_links(text: str) -> Stories | None:
    """An explicit request for stories or search results. Nothing is read yet."""
    stories = match_stories(text)
    if stories is not None:
        return Stories(stories)
    results = match_search_results(text)
    return None if results is None else Stories(results, search=True)


class _NativeSafari:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise MacActionError("Reading Safari links requires macOS.")
        import AppKit
        import HIServices

        if not HIServices.AXIsProcessTrusted():
            raise MacActionError(N_("Allow Voxling under Privacy & Security > Accessibility to read Safari links."))
        self.ax = HIServices
        running = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.Safari")
        safari = next((app for app in running if not app.isTerminated() and not app.isHidden()), None)
        if safari is None:
            raise MacActionError(_NO_PAGE)
        self.app = self.ax.AXUIElementCreateApplication(safari.processIdentifier())
        self.ax.AXUIElementSetMessagingTimeout(self.app, 0.4)

    def attribute(self, element, name: str):
        status, value = self.ax.AXUIElementCopyAttributeValue(element, name, None)
        return value if status == 0 else None

    def children(self, element, limit: int):
        status, values = self.ax.AXUIElementCopyAttributeValues(element, "AXChildren", 0, limit, None)
        return tuple(values) if status == 0 else ()

    def front_window(self):
        window = self.attribute(self.app, "AXFocusedWindow") or self.attribute(self.app, "AXMainWindow")
        if window is None or self.attribute(window, "AXMinimized"):
            raise MacActionError(_NO_PAGE)
        return window


def _elements(native, root, deadline: float, *, page_only: bool = False, limit: int = _MAX_NODES):
    """Walk accessible elements in document order, excluding browser and page navigation."""
    pending = [root]
    remaining = limit
    while pending and remaining:
        if time.monotonic() >= deadline:
            raise MacActionError(N_("Safari did not provide the page links in time. Try again after the page loads."))
        node = pending.pop()
        remaining -= 1
        role = native.attribute(node, "AXRole")
        if role is None or role in _SKIP_ROLES:
            continue
        if page_only and node is not root:
            if role == "AXWebArea" or role in _LANDMARKS:
                continue
            if role == "AXGroup" and native.attribute(node, "AXSubrole") in _LANDMARKS:
                continue
        yield node, role
        capacity = remaining - len(pending)
        if capacity > 0 and role not in {"AXLink", "AXStaticText", "AXImage", "AXButton"}:
            pending.extend(reversed(native.children(node, capacity)))


def _url(native, node) -> str:
    value = native.attribute(node, "AXURL")
    if hasattr(value, "absoluteString"):
        value = value.absoluteString()
    return value if isinstance(value, str) and len(value) <= 4096 else ""


def _public_web_page(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return bool(parts.scheme in {"https", "http"} and parts.hostname and not parts.username
                    and not is_local_address(parts.hostname) and not browsers.signed_in_site(parts.hostname))
    except ValueError:
        return False


def _safe_target(url: str) -> str:
    try:
        if not url.lower().startswith("https://") or not _public_web_page(url):
            return ""
        return browser_request_targets(BrowserRequest((url,)))[0] or ""
    except BrowserError:
        return ""


def _title(native, node, deadline: float) -> tuple[str, bool]:
    for attribute in ("AXTitle", "AXDescription"):
        value = native.attribute(node, attribute)
        if isinstance(value, str) and value.strip():
            return value, False
    parts: list[str] = []
    images: list[str] = []
    for child in native.children(node, 16):
        for desc, role in _elements(native, child, deadline, limit=16):
            if role == "AXStaticText":
                text = native.attribute(desc, "AXValue")
                if isinstance(text, str):
                    parts.append(text)
            elif role == "AXImage":
                text = native.attribute(desc, "AXDescription")
                if isinstance(text, str):
                    images.append(text)
    return " ".join(parts or images), bool(images and not parts)


def _link(native, node, index: int, deadline: float) -> web_links.Link | None:
    raw = _url(native, node)
    if not raw.lower().startswith(("https://", "http://")):
        return None
    try:
        target = _safe_target(web_links.clean_url(web_links.unwrap(raw)))
    except ValueError:
        return None
    if not target:
        return None
    title, image = _title(native, node, deadline)
    text = " ".join("".join(ch for ch in title[:2000] if unicodedata.category(ch) not in _CONTROLS).split())
    return web_links.Link(text[:web_links.TEXT_MAX], target, order=index, image=image)


def _is_search_page(url: str) -> bool:
    page = urlsplit(url)
    host = page.hostname or ""
    site = web_links.site_of(host)
    return any(
        site.split(".")[0] == engine
        and host in {site, f"www.{site}", f"search.{site}", f"html.{site}", f"lite.{site}"}
        and page.path.rstrip("/") in {path.rstrip("/") for path in paths}
        and any(value.strip() for value in parse_qs(page.query).get(key, []))
        for engine, paths, key in _RESULT_PAGES
    )


def read_stories(count: int) -> tuple[tuple[str, str], ...]:
    """(title, address) of the first news stories of the page in front. Raises when there are none."""
    return _read(count, search=False)


def read_front_page() -> tuple[str, str]:
    """(title, address) of the public page in front in Safari."""
    try:
        native = _NativeSafari()
        window = native.front_window()
        page = next((node for node, role in _elements(native, window, time.monotonic() + _SCAN_SECONDS, limit=200)
                     if role == "AXWebArea"), None)
        address = "" if page is None else _safe_target(_url(native, page))
        title = native.attribute(window, "AXTitle")
    except MacActionError:
        raise
    except Exception:
        raise MacActionError(N_("Voxling could not read the current Safari page through Accessibility.")) from None
    if not address:
        raise MacActionError(N_("Safari’s current tab does not show a public web page Voxling can read."))
    title = title if isinstance(title, str) else ""
    return " ".join("".join(ch for ch in title[:240] if unicodedata.category(ch) not in _CONTROLS).split()), address


def _read(count: int, *, search: bool) -> tuple[tuple[str, str], ...]:
    if type(count) is not int or not 1 <= count <= MAX_TABS:
        raise MacActionError(fmt("Choose between 1 and {n} Safari links.", n=MAX_TABS))
    try:
        native = _NativeSafari()
        deadline = time.monotonic() + _SCAN_SECONDS
        window = native.front_window()
        page = next((node for node, role in _elements(native, window, deadline, limit=200)
                     if role == "AXWebArea"), None)
        if page is None:
            raise MacActionError(_NO_PAGE)
        address = _url(native, page)
        if not _public_web_page(address):
            raise MacActionError(N_("Safari’s current tab does not show a public web page with readable links."))
        if search and not _is_search_page(address):
            raise MacActionError(N_("Open a Google, Bing, DuckDuckGo, or Yahoo search results page in Safari first."))
        links = []
        for node, role in _elements(native, page, deadline, page_only=True):
            if role == "AXLink":
                link = _link(native, node, len(links), deadline)
                if link is not None:
                    links.append(link)
        if native.front_window() != window or _url(native, page) != address:
            raise MacActionError(N_("Safari’s current page changed during the read. Review the request again."))
    except MacActionError:
        raise
    except Exception:
        raise MacActionError(N_("Voxling could not read the current Safari page through Accessibility.")) from None

    if search:
        results = web_results.results_from_links(links, address)
        choices = [(result["title"], result["url"]) for result in results]
    else:
        choices = [(link.text, link.url) for link in web_links.articles(links, address)]
    if not choices:
        raise MacActionError(N_("Voxling found no search results on this Safari page.") if search
                             else N_("Voxling found no news stories on this Safari page."))
    return tuple(choices[:count])
