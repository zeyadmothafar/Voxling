"""``web.links``: the links of a web page, in the order they appear on the screen.

On 21 Dec 2026 the user asked "open the six news at the top of this page, each in its own tab, summarise each, a
Word document each" on Yahoo News. No skill listed a page's links, so the model made five addresses up; none of
them opened a real article. This skill lists the links the page really has, so an article is never guessed.

Where the links come from:

1. **The browser** (Chrome, Edge, Brave, Firefox, Opera, Vivaldi), through UI Automation: every Hyperlink element
   of the page's Document, with its visible text, its address (the Value pattern) and its box on the screen. The
   page in front is read, or the open tab the user named (``tab``: words of its title or address), which is
   selected for the read and then put back. Nothing is clicked, scrolled or typed.
2. **The page's HTML**, when the browser gives no addresses (or ``url`` names a page that is not open): fetched like
   ``web.read`` fetches, and its ``<a>`` elements read in document order, without the page's navigation, header,
   footer, sidebars, forms and menus.

Order: top to bottom, then left to right, in rows (``uia.reading_order``): a row of five stories reads 1 to 5, and
the big story above them comes first. A story linked twice (by its picture and by its headline) is one link, at the
place it first shows, with the headline's words.

``kind: "articles"`` keeps only links that look like a news story: a headline of a few words (not "More", "Sign in",
a section name, a comment count or a source's name), an address shaped like an article (not a home page, section,
tag, author, video, sign-in or share page, not an advert), on the page's own site or a known news site, or any site
when the page is a news aggregator (Yahoo, MSN, Google News, Ground News, a browser's news feed). A link that goes
through a redirect (``google.com/url?q=``, ``r.search.yahoo.com/.../RU=``) is listed with the address it leads to.

A page that shows a check instead of its stories ("verify you are human", a cookie choice, a sign-in) is told apart from
a page without links (``wall_of``). Voxling never does such a check itself: the user is asked to do it in the open tab
and to say "continue", and the job goes on from there (23 Dec 2026: Reuters showed its check, and all the user heard was
that no stories were found).

Privacy: read-only; the page's host and path and the number of links are logged, never a link's text.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from voxling.core import access
from voxling.core.text import N_

from . import app_rules, web_read
from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .web import Refused, is_local_address, normalize_url, stays_here

log = logging.getLogger("voxling.skills.web_links")

MAX_LINKS = 60  # listed in one call
DEFAULT_ALL = 40
DEFAULT_ARTICLES = 10
UIA_LIMIT = 1500  # Hyperlink elements read from a page (a news front page has 300 to 800)
OUTLINE_LIMIT = 6000  # links, labels and buttons read for a page's outline
TEXT_MAX = 200

NO_PAGE = N_("No web page is open in a browser. Open the page first, or say its address.")  # tr: why a step did not work
NO_TAB = N_("No open browser tab matches that. Say the tab's title or the page's address.")  # tr: why a step did not work
NO_LINKS = N_("Voxling found no links on that page.")  # tr: why a step did not work
NO_ARTICLES = N_("Voxling found no news stories among the links on that page.")  # tr: why a step did not work

# What stands between Voxling and the page, and what the user is asked. Only they can do it.
WALLS = {
    "human": N_('This site wants to check that you are human. Please do the check in the open tab, then say "continue".'),  # tr: said aloud when a website shows a captcha instead of its page
    "cookies": N_('This site asks about cookies first. Please choose in the open tab, then say "continue".'),  # tr: said aloud when a website shows a cookie question instead of its page
    "signin": N_('This site wants you to sign in first. Please do that in the open tab, then say "continue".'),  # tr: said aloud when a website shows a sign-in page
    "blocked": N_('This site doesn\'t show its page yet. If the open tab shows a check or a question, please answer it, then say "continue".'),  # tr: said aloud when a website shows nothing Voxling can read
}
WALL_TEXT = 6000  # characters of the page read to tell a check from a page without stories


# =========================================================================== one link


@dataclass
class Link:
    text: str
    url: str
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, right, bottom on the screen; zero: not known
    offscreen: bool = False
    order: int = 0  # where the browser (or the HTML) lists it
    area: str = "main"  # "nav" for a menu, header, footer or sidebar (HTML only)
    image: bool = False  # its words are a picture's description (HTML only)
    via: str = ""  # the redirect address it was given as, when it was unwrapped
    texts: list[str] = field(default_factory=list)
    ad: str = ""  # the page's HTML puts it in a block it marks as an advert (HTML only)
    path: tuple[int, ...] = field(default=(), repr=False, compare=False)  # the elements it sits in (HTML only)

    @property
    def sized(self) -> bool:
        return self.rect[2] > self.rect[0] and self.rect[3] > self.rect[1]

    @property
    def area_px(self) -> int:
        return max(0, self.rect[2] - self.rect[0]) * max(0, self.rect[3] - self.rect[1])


# =========================================================================== addresses

_WRAP_KEYS = ("url", "u", "q", "dest", "destination", "target", "redirect", "redirect_url", "to", "link", "href",
              "goto", "out", "r", "uddg")
_TRACKING = re.compile(r"^(?:utm_\w+|ref|ref_src|ref_url|referrer|guccounter|guce_\w+|ncid|cmpid|cmp|ocid|fbclid|gclid|"
                       r"dclid|msclkid|mc_cid|mc_eid|src|smid|smtyp|partner|taid|cvid|ei|sr_share|soc_src|soc_trk|"
                       r"tracking|trk|yptr|_ga|_gl|igshid|spm|share|from|via|at_\w+|xtor|ito|icid|intcmp|traffic_source)$",
                       re.I)


def unwrap(url: str) -> str:
    """The address a redirect link leads to: ``google.com/url?q=X``, ``r.search.yahoo.com/.../RU=X/RK=...``,
    ``l.facebook.com/l.php?u=X``, ``news.google.com/...?url=X``: X. Any other address is given back as it is."""
    for _ in range(3):
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        inner = ""
        m = re.search(r"/RU=([^/]+)/R[KS]=", parts.path)  # Yahoo's click tracker
        if m:
            inner = unquote(m.group(1))
        elif host.endswith("bing.com") and parts.path.startswith("/ck/"):
            inner = _bing_target(parts.query)
        else:
            for key, value in parse_qsl(parts.query, keep_blank_values=False):
                if key.lower() in _WRAP_KEYS and re.match(r"^https?(?::|%3A)//", value, re.I):
                    inner = unquote(value) if value.lower().startswith("http%3a") else value
                    break
        if not inner or not re.match(r"^https?://", inner, re.I) or (urlsplit(inner).hostname or "").lower() == host \
                and urlsplit(inner).path == parts.path:
            return url
        url = inner
    return url


def news_target(url: str) -> str:
    """The publisher's address inside a Google News link (``news.google.com/read/<id>``, ``/articles/<id>``,
    ``/rss/articles/<id>``) whose id still holds it (the older kind); the link itself for the newer kind, whose id
    only Google can resolve, and for any other address."""
    import base64
    import binascii

    parts = urlsplit(url or "")
    if (parts.hostname or "").lower() != "news.google.com":
        return url
    m = re.match(r"^/(?:rss/)?(?:read|articles|stories)/([A-Za-z0-9_\-]{16,})", parts.path)
    if not m:
        return url
    raw = m.group(1)
    try:
        blob = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (binascii.Error, ValueError):
        return url
    found = re.search(rb"https?://[\x21-\x7e]{8,2000}", blob)
    if not found:
        return url
    inner = found.group(0).decode("ascii", "replace")
    inner = re.split(r"[\x00-\x20\"<>\\^`{|}]", inner)[0]
    host = (urlsplit(inner).hostname or "").lower()
    if not host or "." not in host or host.endswith("google.com") or is_local_address(host):
        return url
    return inner


def _bing_target(query: str) -> str:
    """Where Bing's click tracker (``bing.com/ck/a?...&u=a1<base64 of the address>``) leads; "" when unknown."""
    import base64
    import binascii

    for key, value in parse_qsl(query):
        if key == "u" and value.startswith("a1"):
            raw = value[2:]
            try:
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, ValueError):
                return ""
    return ""


def page_key(url: str) -> str:
    """One key for one article: no ``www.``, no fragment, no trailing slash, no tracking parameters."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("amp.")
    path = re.sub(r"/amp/?$|\.amp$", "", parts.path.rstrip("/")) or "/"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)))
    return f"{host}{path}" + (f"?{query}" if query else "")


def clean_url(url: str) -> str:
    """The address without its fragment and tracking parameters (what is opened and read)."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def site_of(host: str) -> str:
    """The site a host belongs to: ``news.yahoo.com`` -> ``yahoo.com``, ``www.bbc.co.uk`` -> ``bbc.co.uk``."""
    labels = (host or "").lower().strip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "ac", "gov", "edu",
                                                                       "ne", "or", "go", "gob", "nic"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


short_address = web_read.short_address


# =========================================================================== is it a news story?

# Sites that list other sites' stories: any site's article may be one of their headlines.
AGGREGATORS = ("news.yahoo.com", "yahoo.com", "msn.com", "news.google.com", "ground.news", "newsnow.co.uk",
               "newsnow.com", "flipboard.com", "smartnews.com", "news.ycombinator.com", "allsides.com",
               "drudgereport.com", "memeorandum.com", "inkl.com", "newsbreak.com", "apple.news", "feedly.com",
               "reddit.com", "techmeme.com", "upday.com", "particle.news", "news.bing.com", "bing.com",
               "news.brave.com", "search.brave.com", "duckduckgo.com", "ground.news", "theweek.com")
KNOWN_NEWS = frozenset({
    "nytimes.com", "washingtonpost.com", "wsj.com", "usatoday.com", "latimes.com", "sfchronicle.com", "sfgate.com",
    "chicagotribune.com", "bostonglobe.com", "nypost.com", "newsweek.com", "time.com", "theatlantic.com",
    "politico.com", "politico.eu", "thehill.com", "axios.com", "npr.org", "pbs.org", "apnews.com", "reuters.com",
    "bloomberg.com", "cnbc.com", "cnn.com", "foxnews.com", "foxbusiness.com", "nbcnews.com", "cbsnews.com",
    "abcnews.go.com", "go.com", "msnbc.com", "businessinsider.com", "insider.com", "forbes.com", "fortune.com",
    "marketwatch.com", "barrons.com", "ft.com", "economist.com", "theguardian.com", "bbc.co.uk", "bbc.com",
    "independent.co.uk", "telegraph.co.uk", "thetimes.co.uk", "dailymail.co.uk", "mirror.co.uk", "sky.com",
    "news.sky.com", "standard.co.uk", "aljazeera.com", "aljazeera.net", "dw.com", "france24.com", "euronews.com",
    "lemonde.fr", "lefigaro.fr", "liberation.fr", "leparisien.fr", "20minutes.fr", "francetvinfo.fr", "rfi.fr",
    "elpais.com", "elmundo.es", "abc.es", "lavanguardia.com", "20minutos.es", "rtve.es", "clarin.com",
    "infobae.com", "nos.nl", "nu.nl", "volkskrant.nl", "nrc.nl", "telegraaf.nl", "ad.nl", "rtl.nl", "vrt.be",
    "hln.be", "standaard.be", "spiegel.de", "zeit.de", "faz.net", "sueddeutsche.de", "tagesschau.de",
    "corriere.it", "repubblica.it", "ansa.it", "cbc.ca", "ctvnews.ca", "globalnews.ca", "theglobeandmail.com",
    "abc.net.au", "smh.com.au", "news.com.au", "nzherald.co.nz", "scmp.com", "japantimes.co.jp",
    "timesofindia.indiatimes.com", "indiatimes.com", "hindustantimes.com", "ndtv.com", "thehindu.com",
    "arabnews.com", "alarabiya.net", "aawsat.com", "ahram.org.eg", "youm7.com", "skynewsarabia.com",
    "independentarabia.com", "theverge.com", "techcrunch.com", "arstechnica.com", "wired.com", "engadget.com",
    "vox.com", "slate.com", "salon.com", "huffpost.com", "thedailybeast.com", "rollingstone.com", "variety.com",
    "hollywoodreporter.com", "espn.com", "cbssports.com", "si.com", "theathletic.com", "nature.com",
    "scientificamerican.com", "newscientist.com", "semafor.com", "theintercept.com", "propublica.org",
    "yahoo.com", "msn.com", "upi.com", "voanews.com", "rferl.org", "kyivindependent.com", "haaretz.com",
    "timesofisrael.com", "jpost.com", "straitstimes.com", "channelnewsasia.com", "theweek.com", "qz.com",
    "mercurynews.com", "seattletimes.com", "dallasnews.com", "houstonchronicle.com", "miamiherald.com",
    "ajc.com", "denverpost.com", "startribune.com", "inquirer.com", "nj.com", "detroitnews.com", "freep.com",
})
_BROWSER_FEED = re.compile(r"^(?:chrome|edge|brave|opera|vivaldi|about):", re.I)  # a new-tab page's news feed

_NOT_HOSTS = re.compile(
    r"(?:^|\.)(?:doubleclick\.net|googleadservices\.com|googlesyndication\.com|adservice\.google\.\w+|"
    r"taboola\.com|outbrain\.com|criteo\.\w+|amazon-adsystem\.com|adnxs\.com|beap\.gemini\.yahoo\.com|"
    r"ads\.\w+\.\w+|adclick\.\w+|clickserve\.\w+|zemanta\.com|revcontent\.com|mgid\.com|"
    r"facebook\.com|fb\.com|twitter\.com|x\.com|t\.co|instagram\.com|linkedin\.com|pinterest\.\w+|whatsapp\.com|"
    r"wa\.me|telegram\.me|t\.me|tiktok\.com|threads\.net|bsky\.app|youtube\.com|youtu\.be|vimeo\.com|"
    r"dailymotion\.com|twitch\.tv|apps\.apple\.com|play\.google\.com|accounts\.google\.com|login\.\w+\.\w+|"
    r"login\.yahoo\.com|help\.yahoo\.com|guce\.yahoo\.com|consent\.\w+\.\w+|mail\.\w+\.\w+)$", re.I)
_NOT_PATH = re.compile(
    r"(?:^|/)(?:videos?|watch|live-?tv|tv|podcasts?|audio|tags?|topics?|categor(?:y|ies)|sections?|authors?|"
    r"writers?|people|profiles?|users?|search|login|log-in|signin|sign-in|signup|sign-up|register|account|"
    r"my-?account|subscribe|subscriptions?|newsletters?|comments?|about|about-us|contact|contact-us|privacy|"
    r"privacy-policy|terms|terms-of-service|cookies?|help|faq|settings|preferences|feedback|advertis\w*|ads|"
    r"sponsored|shop|store|deals|coupons|games|horoscopes?|weather-forecast|jobs|careers|rss|feeds?|sitemap|"
    r"newsroom|press|apps?|download|events|tickets|obituaries|archive|archives|corrections)(?:/|$|\.)", re.I)
_ARTICLE_FILE = re.compile(r"\.(?:s?html?|php|aspx?|cms)$", re.I)
_SLUG = re.compile(r"[a-z\u00c0-\u024f\u0600-\u06ff0-9]+(?:[-_][a-z\u00c0-\u024f\u0600-\u06ff0-9]+){2,}", re.I)
_LONG_ID = re.compile(r"\d{5,}|[A-Za-z0-9_\-]{24,}")
_NOT_TEXT = re.compile(
    r"^(?:more(?: \w+)?|see (?:all|more)\b.*|view (?:all|more)\b.*|read more\b.*|show more\b.*|load more\b.*|"
    r"(?:more|all|latest|top) (?:news|stories|headlines|articles)\b.*|sign (?:in|up|out)\b.*|log ?(?:in|out)\b.*|"
    r"subscribe\b.*|newsletters?\b.*|skip to\b.*|back to top|home(?: ?page)?|menu|next|previous|prev|close|"
    r"comments?\b.*|\d[\d.,]*\s*[km]?\s*(?:comments?|reactions?|replies)?|share\b.*|watch\b.*|video\b.*|"
    r"play(?: video)?|listen\b.*|live\b|advert\w*\b.*|ad|ads\b.*|sponsored\b.*|promoted\b.*|"
    r"(?:privacy|cookie|terms)\b.*|about(?: us)?|contact(?: us)?|help|feedback|settings|search\b.*|"
    r"follow us\b.*|download the app\b.*|get the app\b.*|open in app\b.*|"
    r"المزيد|اقرأ المزيد|تسجيل الدخول|اشترك.*|فيديو.*|"
    r"más(?: \w+)?|ver más\b.*|iniciar sesión\b.*|suscr[ií]bete\b.*|"
    r"plus(?: \w+)?|voir plus\b.*|lire la suite\b.*|se connecter\b.*|s'abonner\b.*|"
    r"meer(?: \w+)?|lees meer\b.*|inloggen\b.*|abonneren\b.*)$", re.I)


def _words(text: str) -> int:
    return len(re.findall(r"[^\W_]+", text))


def headline_like(text: str) -> bool:
    """A story's headline: a few words (not a menu entry, a section name, a count or a source's name)."""
    text = " ".join((text or "").split())
    if not text or _NOT_TEXT.match(text):
        return False
    words = _words(text)
    return 4 <= words <= 60 or (words >= 2 and len(text) >= 28)


def article_address(url: str, page_url: str = "") -> bool:
    """An address shaped like a story: not a home page, section, tag, author, video, sign-in or share page, and
    not an advert's."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or _NOT_HOSTS.search(host):
        return False
    if page_url and page_key(url) == page_key(page_url):
        return False  # the page itself
    path = unquote(parts.path or "/")
    segments = [s for s in path.split("/") if s]
    if not segments:
        return bool(re.search(r"(?:^|&)(?:id|p|article|story|a)=\w{4,}", parts.query))
    if _NOT_PATH.search(path):
        return False
    last = segments[-1]
    if _SLUG.search(path) or _LONG_ID.search(path) or _ARTICLE_FILE.search(last):
        return True
    return len(segments) >= 3 and len(last) >= 12


def _aggregator(page_url: str) -> bool:
    if not page_url or _BROWSER_FEED.match(page_url):
        return True  # a browser's own new-tab page: its news feed links to every site
    host = (urlsplit(page_url).hostname or "").lower()
    return any(host == a or host.endswith("." + a) for a in AGGREGATORS)


def _allowed_host(url: str, page_url: str, aggregator: bool) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if aggregator or not page_url:
        return True
    page_host = (urlsplit(page_url).hostname or "").lower()
    if site_of(host) == site_of(page_host):
        return True
    return host in KNOWN_NEWS or site_of(host) in KNOWN_NEWS


def articles(links: list[Link], page_url: str = "") -> list[Link]:
    """The links that are news stories, one per story (see the module docstring), in the order given."""
    aggregator = _aggregator(page_url)
    groups: dict[str, list[Link]] = {}
    order: list[str] = []
    for link in links:
        if link.area == "nav" or not link.url:
            continue
        if not article_address(link.url, page_url) or not _allowed_host(link.url, page_url, aggregator):
            continue
        key = page_key(link.url)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(link)
    out: list[Link] = []
    for key in order:
        same = groups[key]
        heads = [l for l in same if headline_like(l.text)]
        if not heads:
            continue
        # The headline's words: a text link over a picture's description, then the smaller box (a picture is big).
        best = min(heads, key=lambda l: (l.image, l.area_px if l.sized else 0, -len(l.text)))
        first = same[0]
        out.append(Link(best.text, first.url, first.rect, first.offscreen, first.order, first.area, best.image,
                        first.via, [l.text for l in same if l.text]))
    return out


def unique(links: list[Link]) -> list[Link]:
    """Every address once (its first place), keeping the longest words any of its links have."""
    seen: dict[str, Link] = {}
    out: list[Link] = []
    for link in links:
        key = page_key(link.url) if link.url else f"#{link.order}"
        have = seen.get(key)
        if have is None:
            seen[key] = link
            out.append(link)
        elif len(link.text) > len(have.text) and not link.image:
            have.text = link.text
    return out


# =========================================================================== order on the screen


def screen_order(links: list[Link]) -> list[Link]:
    """Top to bottom, then left to right, in rows. Links without a box (hidden menus) keep their order, last."""
    from voxling.win.uia import reading_order

    boxed = [l for l in links if l.sized]
    rest = [l for l in links if not l.sized]
    ordered = reading_order(boxed, lambda l: (l.rect[0], l.rect[1], l.rect[2] - l.rect[0], l.rect[3] - l.rect[1]))
    return ordered + sorted(rest, key=lambda l: l.order)


# =========================================================================== links from the page's HTML

_NAV_TAGS = frozenset({"nav", "header", "footer", "aside", "form", "menu", "dialog", "select", "button"})
_NAV_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary", "search", "menu", "menubar",
                        "toolbar", "dialog", "form"})
_HIDE_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_NAV_NAME = re.compile(r"(?:^|[\s_\-])(?:nav|navbar|navigation|menu|footer|masthead|sidebar|breadcrumbs?|share|"
                       r"sharing|social|subnav|mega-?menu|site-?header|global-?header|promo|advert\w*|ad-?slot|"
                       r"sponsor\w*|cookie\w*|consent|newsletter|signup|login|outbrain|taboola|trending-?topics)"
                       r"(?:$|[\s_\-])", re.I)


# A block the page itself marks as paid for: by its class or id, a data-ad attribute, or a label on it.
_AD_NAME = re.compile(r"(?:^|[\s_\-])(?:ads?|advert\w*|ad-?slot|ad-?unit|ad-?container|adsbygoogle|sponsor\w*|promoted|"
                      r"paid-?content|native-?ad|dfp|outbrain|taboola|commercial-unit\w*|pla-unit\w*)(?:$|[\s_\-])", re.I)
_AD_ATTRS = ("data-ad", "data-ad-slot", "data-ad-client", "data-adunit", "data-text-ad", "data-sponsored",
             "data-is-sponsored", "data-promoted")
_AD_SAID = re.compile(r"^\W*(?:sponsored|ad|ads|advertisement|promoted|إعلان|مُموَّل|ممول|anuncio|patrocinado|sponsorisé|"
                      r"annonce|gesponsord|advertentie|anzeige)\W*$", re.I)


def _marks_ad(tag: str, a: dict[str, str]) -> bool:
    names = f"{a.get('class', '')} {a.get('id', '')}"
    if _AD_NAME.search(names) or any(k in a for k in _AD_ATTRS):
        return True
    if "sponsored" in a.get("rel", "").lower().split():
        return True
    return bool(_AD_SAID.match(a.get("aria-label", "")))


class _Anchors(HTMLParser):
    """The ``<a href>`` elements of a page, in document order, with their words (a picture's alt text when it has
    no other) and whether they sit in a menu, header, footer or sidebar."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.stack: list[tuple[str, bool, bool, bool]] = []  # (tag, nav, hidden, advert)
        self.nav = 0
        self.hidden = 0
        self.ads = 0
        self.serial = 0
        self.path: list[int] = []  # the open elements, by number
        self.labels: list[tuple[int, ...]] = []  # where a label such as "Sponsored" stands
        self.links: list[Link] = []
        self.open: Link | None = None
        self.parts: list[str] = []
        self.alts: list[str] = []
        self.label = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "base" and a.get("href") and not self.links:
            self.base = urljoin(self.base, a["href"])
            return
        if tag == "img":
            if self.open is not None and a.get("alt"):
                self.alts.append(a["alt"])
            return
        if tag in web_read._VOID:
            return
        names = f"{a.get('class', '')} {a.get('id', '')}"
        nav = tag in _NAV_TAGS or a.get("role", "").lower() in _NAV_ROLES or bool(_NAV_NAME.search(names))
        hidden = tag in _HIDE_TAGS or "hidden" in a or a.get("aria-hidden", "").lower() == "true" \
            or "display:none" in a.get("style", "").replace(" ", "").lower()
        advert = _marks_ad(tag, a)
        self.stack.append((tag, nav, hidden, advert))
        self.nav += nav
        self.hidden += hidden
        self.ads += advert
        self.serial += 1
        self.path.append(self.serial)
        if tag == "a" and self.open is None and not self.hidden:
            href = a.get("href", "").strip()
            if href and not href.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
                self.open = Link("", urljoin(self.base, href), order=len(self.links),
                                 area="nav" if self.nav else "main", ad="block" if self.ads else "",
                                 path=tuple(self.path))
                self.parts, self.alts = [], []
                self.label = a.get("aria-label") or a.get("title") or ""

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not any(entry[0] == tag for entry in self.stack):
            return
        while self.stack:
            top, nav, hidden, advert = self.stack.pop()
            self.nav -= nav
            self.hidden -= hidden
            self.ads -= advert
            if self.path:
                self.path.pop()
            if top == "a" and self.open is not None:
                self._close_link()
            if top == tag:
                break

    def _close_link(self) -> None:
        link = self.open
        self.open = None
        if link is None:
            return
        text = " ".join(" ".join(self.parts).split())
        if not text:
            text = " ".join(" ".join(self.alts).split()) or " ".join(self.label.split())
            link.image = bool(self.alts) and not self.label
        link.text = text[:TEXT_MAX]
        self.links.append(link)

    def handle_data(self, data: str) -> None:
        if self.hidden:
            return
        if self.open is not None:
            self.parts.append(data)
        elif len(data) <= 40 and _AD_SAID.match(data.strip()):
            self.labels.append(tuple(self.path))

    def label_adverts(self) -> None:
        """A label such as "Sponsored" outside any link marks the card it stands in: the smallest element around it
        that holds links, when those lead to at most three places (a card, never a whole list)."""
        for where in self.labels:
            for depth in range(len(where), max(0, len(where) - 5), -1):
                box = where[depth - 1]
                inside = [l for l in self.links if box in l.path]
                if not inside:
                    continue
                if len({page_key(l.url) for l in inside}) <= 3:
                    for l in inside:
                        l.ad = l.ad or "label"
                break

    def close(self) -> None:
        super().close()
        if self.open is not None:
            self._close_link()


def html_links(html_text: str, base: str) -> list[Link]:
    """The links of a page's HTML, in document order (see ``_Anchors``)."""
    reader = _Anchors(base)
    try:
        reader.feed(html_text)
        reader.close()
    except Exception:  # noqa: BLE001 - a broken page: the links read before the break
        log.debug("the page's HTML could not be read to the end", exc_info=True)
    reader.label_adverts()
    out = []
    for link in reader.links:
        if urlsplit(link.url).scheme in ("http", "https"):
            out.append(link)
    return out


# =========================================================================== reading a page


@dataclass
class Page:
    url: str = ""
    title: str = ""
    browser: str = ""
    links: list[Link] = field(default_factory=list)
    source: str = ""  # "browser" | "web"
    why: str = ""  # why there are no links
    text: str = ""  # what the page says, read only when it has few links (``wall_of``)
    refused: bool = False  # the browser shows no links, and the site refused to be read without it
    marks: list[Any] = field(default_factory=list)  # ``web_page.Mark``: labels and landmarks (``outline`` reads)
    hwnd: int = 0  # the browser window it was read from


# --------------------------------------------------------------------------- a check instead of the page

_HUMAN_URL = re.compile(r"captcha|challenges\.cloudflare|/cdn-cgi/challenge|google\.[a-z.]+/sorry|_incapsula_|perfdrive\.com|/px/|"
                        r"distil_r_|/(?:robot|human)[-_]?(?:check|verif)", re.I)
_HUMAN_TITLE = re.compile(
    r"^\W*(?:just a moment|attention required|one more step|are you (?:a )?(?:human|robot)|robot check|bot (?:check|verification)|"
    r"human verification|verify(?:ing)? (?:that )?you(?:'re| are)|security (?:check|verification)|checking your browser|"
    r"pardon our interruption|access (?:to this page has been )?denied|(?<!re)captcha|un momento|un instant|een moment|"
    r"eres humano|etes vous humain|لحظ[ةه]|تحقق)", re.I)
_HUMAN = re.compile(
    r"(?:verify|verifying|confirm|prove|make sure|check(?:ing)?|sure) (?:that |if )?(?:it is actually )?you(?: a|')?re? (?:not )?(?:a |an )?(?:real )?(?:human|robot|bot|person)|"
    r"it is actually you we are dealing with|are you (?:a )?(?:human|robot)|not a (?:robot|bot)\b|unusual (?:traffic|activity)|press (?:and|&) hold|"
    r"(?:slide|swipe|drag)[\w ]{0,20} to (?:complete|verify|secure|continue)|complete (?:the|this|a) (?:security check|captcha|puzzle|challenge)|"
    r"checking (?:your browser|if the site connection is secure)|review(?:ing)? the security of your connection|"
    r"enable js and disable any ad ?blocker|enable javascript and cookies to continue|verification required|(?<!re)captcha|"
    r"(?:eres|que eres) (?:un )?(?:ser )?humano|no soy un robot|trafico inusual|verificacion de seguridad|"
    r"(?:etes|que vous etes) (?:un )?(?:etre )?humain|pas un robot|trafic (?:exceptionnel|inhabituel)|verification de securite|"
    r"(?:je|u) een (?:mens|robot)|geen robot|ongebruikelijk verkeer|beveiligingscontrole|"
    r"انك (?:انسان|بشر|لست)|لست (?:برنامج )?روبوت|انا لست روبوت|حرك[ةه] مرور غير|نشاط غير (?:معتاد|عادي)", re.I)
_COOKIE_URL = re.compile(r"//(?:consent|guce|cmp|privacy-?mgmt)\.|/(?:consent|collectconsent|cookiewall|cookie-?consent)\b", re.I)
_COOKIES = re.compile(
    r"(?:accept|reject|agree to|decline|allow) all|accept (?:the )?cookies|(?:we|our partners)[^.]{0,60} use[^.]{0,30} cookies|before you continue|"
    r"cookie (?:settings|preferences|consent)|(?:aceptar|rechazar) (?:todo|todas)|(?:utilizamos|usamos) cookies|"
    r"(?:tout|tous) (?:accepter|refuser)|utilis(?:ons|ent) des cookies|continuer sans accepter|alles (?:accepteren|weigeren|afwijzen)|"
    r"gebruiken[^.]{0,30} cookies|cookies (?:accepteren|weigeren)|(?:قبول|رفض) (?:ال)?(?:كل|جميع)|ملفات تعريف الارتباط", re.I)
_SIGNIN_URL = re.compile(r"//(?:login|signin|accounts?|auth|sso|id)\.|/(?:login|log-in|signin|sign-in|sign_in|sso|account/(?:begin|login))\b", re.I)
_SIGNIN = re.compile(
    r"(?:sign|log) in to (?:continue|read|view|see|access)|please (?:sign|log) in|you (?:need|have) to (?:be )?(?:sign|log)(?:ged)? ?in|"
    r"(?:subscribe|register) to (?:continue|read)|create (?:a |an |your )?(?:free )?account to|"
    r"inicia(?:r)? sesion para|identificate para|(?:connectez|identifiez) vous (?:pour|afin)|log in om|(?:meld je aan|aanmelden|inloggen) om|"
    r"(?:سجل|تسجيل) (?:ال)?دخول (?:ل|حتي|كي|من اجل)", re.I)


def wall_of(url: str, title: str, text: str, links: int) -> str:
    """What the page shows instead of itself: "human" (a check that the visitor is no robot), "cookies", "signin", or ""
    for a page like any other. ``links``: how many it has: a page full of them, with a cookie line at its foot or
    "Sign in" at its top, is no wall."""
    from ..core.save_place import fold  # one spelling per letter, no accents

    said = " ".join(fold(text)[:WALL_TEXT].split())
    name = fold(title)
    if links <= 25 and (_HUMAN_URL.search(url) or _HUMAN_TITLE.search(name) or (len(said) < 2500 and _HUMAN.search(said))):
        return "human"
    if links <= 25 and _COOKIE_URL.search(url) or (links <= 15 and len(said) < 5000 and _COOKIES.search(said)):
        return "cookies"
    if links <= 25 and _SIGNIN_URL.search(url) or (links <= 15 and _SIGNIN.search(said)):
        return "signin"
    return ""


def wall_result(wall: str, page: Page, before: str = "") -> SkillResult:
    """Nothing was read because of a check only the user can do: they are asked to, and the same call goes on after."""
    question = WALLS[wall]
    where = short_address(page.url) or "the page"
    summary = (f"Not done: {where} shows no stories yet. {before}Tell the user exactly this, in their language: {question} "
               "Never do such a check for them, and never click, type or wait on it yourself. When they say it is done, "
               "call this again with the same arguments: nothing they have said before is asked again.")
    log.info("web.links: %s shows a check instead of the page (%s): asking the user", where, wall)
    return SkillResult(False, summary, {"links": [], "wall": wall, "ask_user": True, "question": question,
                                        "page_url": page.url, "page": short_address(page.url)},
                       error=question, read_only=True)


def _said_by(uia: Any, hwnd: int) -> str:
    read = getattr(uia, "document_text", None)
    if not callable(read):
        return ""
    try:
        return str(read(hwnd, WALL_TEXT) or "")
    except Exception:  # noqa: BLE001 - the page has no readable text
        log.debug("the page's text could not be read", exc_info=True)
        return ""


def wall_in_front() -> tuple[str, Page]:
    """(what the browser tab in front shows instead of its page, the page) (blocking): for a job whose tabs could
    not be read."""
    if not _browser_windows():
        return "", Page(why=NO_PAGE)
    uia = web_read.UIA()
    try:
        page = from_browser(uia)
    finally:
        try:
            uia.close()
        except Exception:  # noqa: BLE001
            pass
    return wall_of(page.url, page.title, page.text, len(page.links)), page


def _from_uia_rows(rows: list[Any]) -> list[Link]:
    links: list[Link] = []
    for i, row in enumerate(rows):
        try:
            text, url, rect, offscreen = row[0], row[1], row[2], row[3]
        except (TypeError, IndexError):
            continue
        url = str(url or "").strip()
        if url and not re.match(r"^https?://", url, re.I):
            url = ""  # "javascript:", a bare fragment, a browser page
        links.append(Link(" ".join(str(text or "").split())[:TEXT_MAX], url,
                          tuple(int(v) for v in rect) if rect else (0, 0, 0, 0), bool(offscreen), i))
    return links


def _browser_windows(only: str = "") -> list[Any]:
    """The browser windows, front first (``only``: that browser's, e.g. "chrome"). A window without a title is one
    of the browser's own helper windows (Chrome has two on a fresh desktop), never a page."""
    out = []
    for w in access.usable(web_read.WINDOWS()):
        app = str(getattr(w, "app", "") or "").lower().removesuffix(".exe")
        if app in web_read.BROWSER_APPS and str(getattr(w, "title", "") or "").strip() and app == (only or app):
            out.append((w, app))
    return out


def _match_tab(wanted: str, name: str) -> float:
    a = set(re.findall(r"[^\W_]{2,}", wanted.casefold()))
    b = set(re.findall(r"[^\W_]{2,}", name.casefold()))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a)


def _from_outline(nodes: list[Any]) -> tuple[list[Link], list[Any]]:
    """(links, marks) of a page's outline (``UIAElements.document_outline``): one order for both."""
    from .web_page import Mark

    links: list[Link] = []
    marks: list[Any] = []
    for i, node in enumerate(nodes):
        try:
            role, text, url, rect, offscreen = node[0], node[1], node[2], node[3], node[4]
        except (TypeError, IndexError):
            continue
        box = tuple(int(v) for v in rect) if rect else (0, 0, 0, 0)
        words = " ".join(str(text or "").split())[:TEXT_MAX]
        if role == "link":
            url = str(url or "").strip()
            if url and not re.match(r"^https?://", url, re.I):
                url = ""
            links.append(Link(words, url, box, bool(offscreen), i))  # type: ignore[arg-type]
        elif words or role in ("nav", "main", "banner", "footer", "aside", "search"):
            marks.append(Mark(str(role), words, box, i))  # type: ignore[arg-type]
    return links, marks


def from_browser(uia: Any, tab: str = "", only: str = "", outline: bool = False) -> Page:
    """The links of the page in front of the frontmost browser window, or of the open tab ``tab`` names
    (``only``: in that browser's windows, e.g. "chrome"). ``outline``: also the labels and landmarks beside them
    (``Page.marks``), for telling the page's parts apart (``web_page``)."""
    windows = _browser_windows(only)
    if not windows:
        return Page(why=NO_PAGE)
    target = None  # (window, app, tab element or None, the element to select again afterwards)
    if tab:
        best = 0.0
        for w, app in windows:
            elements = web_read._elements(uia, int(getattr(w, "hwnd", 0) or 0))
            strip = [e for e in elements if getattr(e, "role", "") == "tab" and str(getattr(e, "name", "") or "")]
            shown = web_read._address(elements)
            title = str(getattr(w, "title", "") or "").casefold()
            front = next((e for e in strip if web_read._tab_name(str(e.name)).casefold()
                          and title.startswith(web_read._tab_name(str(e.name)).casefold())), None)
            for e in strip:
                name = web_read._tab_name(str(e.name))
                score = _match_tab(tab, name)
                if e is front and shown and tab.casefold().strip() in shown.casefold():
                    score = max(score, 1.0)
                if score > best:
                    best, target = score, (w, app, e if e is not front else None, front)
        if target is None or best < 0.5:
            return Page(why=NO_TAB)
    else:
        w, app = windows[0]
        target = (w, app, None, None)
    w, app, select, back = target
    hwnd = int(getattr(w, "hwnd", 0) or 0)
    moved = False
    title = str(getattr(w, "title", "") or "")
    try:
        if select is not None:
            if not web_read._select(uia, select):
                return Page(why=NO_TAB)
            moved = True
            title = web_read._tab_name(str(select.name))
            time.sleep(web_read.TAB_WAIT_S)
        marks: list[Any] = []
        whole = getattr(uia, "document_outline", None) if outline else None
        try:
            found = (whole(hwnd, OUTLINE_LIMIT) or {}) if callable(whole) else {}
        except Exception:  # noqa: BLE001 - a browser that does not give its outline still gives its links
            log.info("the page's outline could not be read; its links are read instead", exc_info=True)
            found = {}
        if found.get("nodes"):
            rows, marks = _from_outline(list(found["nodes"]))
        else:
            found = uia.document_links(hwnd, UIA_LIMIT) or {}
            rows = _from_uia_rows(list(found.get("rows") or found.get("links") or []))
        page_url = web_read.tab_url(str(found.get("url") or "")) or str(found.get("url") or "")
        if not page_url:
            page_url = web_read.tab_url(web_read._address(web_read._elements(uia, hwnd, 200)))
        text = _said_by(uia, hwnd) if len(rows) <= 25 else ""
    finally:
        if moved and back is not None:
            web_read._select(uia, back)
    title = re.sub(r"\s+-\s+(?:Google Chrome|Microsoft\u200b? Edge|Brave|Mozilla Firefox|Opera|Vivaldi)$", "", title)
    return Page(page_url, web_read._tab_name(title), web_read.BROWSER_APPS[app], rows, "browser", text=text, marks=marks,
                hwnd=hwnd)


def from_web(url: str, *, local_ok: Iterable[str] = ()) -> Page:
    """The links of a page fetched over HTTPS (``web_read.fetch``: redirects followed, never to this PC). ``local_ok``:
    the local hosts the user named (``web_read.local_hosts``)."""
    allowed = frozenset(local_ok)
    client = web_read._client(allow=allowed)
    try:
        final, ctype, body = web_read.fetch(client, url, local_ok=allowed)
    except web_read.FetchFailed as exc:
        return Page(url, why=exc.why, source="web")
    finally:
        client.close()
    if "html" not in ctype and "xml" not in ctype and ctype:
        return Page(final, why=web_read.NOT_A_PAGE, source="web")
    found = web_read.readable(body)
    return Page(final, found.title, "", html_links(body, final), "web", text=str(getattr(found, "text", "") or "")[:WALL_TEXT])


def pick(links: list[Link], page_url: str, kind: str, start: int, count: int) -> list[Link]:
    """The links asked for, in screen order (``kind`` "articles": stories only)."""
    for link in links:
        if link.url:
            real = unwrap(link.url)
            if real != link.url:
                link.via, link.url = link.url, real
            link.url = clean_url(link.url)
    ordered = screen_order(links)
    chosen = articles(ordered, page_url) if kind == "articles" else unique([l for l in ordered if l.url])
    return chosen[max(0, start - 1): max(0, start - 1) + count]


# =========================================================================== web.links


def _count(args: dict[str, Any], kind: str) -> int:
    try:
        n = int(args.get("count") or (DEFAULT_ARTICLES if kind == "articles" else DEFAULT_ALL))
    except (TypeError, ValueError):
        n = DEFAULT_ALL
    return max(1, min(MAX_LINKS, n))


def _start(args: dict[str, Any]) -> int:
    try:
        return max(1, int(args.get("start") or 1))
    except (TypeError, ValueError):
        return 1


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    raw = str(args.get("url") or "").strip()
    if not raw:
        return Risk.safe()
    try:
        url = normalize_url(raw)
        stays_here([url])
    except Refused as exc:
        return Risk("deny", exc.message, "network")
    if is_local_address(urlsplit(url).hostname or ""):
        return Risk("confirm", N_("This address is on this PC or your local network (such as a router), so "
                                  "Voxling asks first."), "network", permission="local_network")
    return Risk.safe()


def read_links(args: dict[str, Any]) -> tuple[Page, list[Link]]:
    """(the page, the links asked for) for ``args`` (blocking): the browser first, the page's HTML when the
    browser gives no addresses."""
    kind = "articles" if str(args.get("kind") or "").lower() in ("articles", "article", "news", "stories") else "all"
    count, start = _count(args, kind), _start(args)
    raw = str(args.get("url") or "").strip()
    page = Page()
    if raw:
        url = normalize_url(raw)
        page = from_web(url, local_ok=web_read.local_hosts([url]))
    elif not _browser_windows():
        page = Page(why=NO_PAGE)
    else:
        uia = web_read.UIA()
        try:
            page = from_browser(uia, str(args.get("tab") or "").strip())
        finally:
            try:
                uia.close()
            except Exception:  # noqa: BLE001
                pass
        addressed = sum(1 for l in page.links if l.url)
        if not page.why and addressed == 0 and page.url and not _BROWSER_FEED.match(page.url):
            # The browser gave the links without their addresses (or none): read the page's own HTML.
            fetched = from_web(page.url, local_ok=web_read.local_hosts([page.url]))
            if fetched.links:
                fetched.title = fetched.title or page.title
                fetched.browser = page.browser
                page = fetched
            else:
                page.refused = not page.links and fetched.why in (web_read.REFUSED, web_read.BUSY)
    chosen = pick(page.links, page.url, kind, start, count) if page.links else []
    return page, chosen


def _summary(page: Page, chosen: list[Link], kind: str, count: int, start: int, total: int) -> str:
    what = "news stories" if kind == "articles" else "links"
    where = short_address(page.url) or "the page"
    if not chosen:
        return (f"Found no {what} on {where}" + (f" from number {start}" if start > 1 else "")
                + ". Do not make up addresses: ask the user which page, or read it with look.")
    head = (f"Found {len(chosen)} {what} on {where}"
            + (f" (numbers {start} to {start + len(chosen) - 1})" if start > 1 else "")
            + f", in the order they appear on the screen ({'browser' if page.source == 'browser' else 'page HTML'}).")
    if len(chosen) < count:
        head += f" Only {len(chosen)} of the {count} asked for were found; tell the user."
    lines = [f"{i + start}. {l.text[:110]} ({urlsplit(l.url).hostname or ''})" for i, l in enumerate(chosen)]
    return (head + " " + " ".join(lines) + " Use exactly these addresses (data.links), never others: web.open "
            "urls for tabs, web.read urls to read them.")


def _links(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    started = time.perf_counter()
    kind = "articles" if str(args.get("kind") or "").lower() in ("articles", "article", "news", "stories") else "all"
    count, start = _count(args, kind), _start(args)
    page, chosen = read_links(args)
    took = time.perf_counter() - started
    log.info("web.links: %d %s of %d link(s) on %s (%s), %.2f s", len(chosen), kind, len(page.links),
             short_address(page.url) or "no page", page.source or "-", took)
    wall = "" if start > 1 or page.why in (NO_PAGE, NO_TAB) else (
        wall_of(page.url, page.title, page.text, len(page.links)) or ("blocked" if page.refused else ""))
    if not chosen or (wall == "human" and len(page.links) <= 10):  # such a page may link to its own help and privacy page
        if wall and page.browser:
            return wall_result(wall, page)
        if wall or page.why == web_read.REFUSED:  # fetched only: there is no tab yet in which the user could do it
            return SkillResult(False, f"Not done: {short_address(page.url)} does not let itself be read this way. Open it "
                               "in the browser with web.open, then call this again without url; if the page then shows a "
                               "check, the user is asked to do it.", {"links": [], "page": short_address(page.url)},
                               error=NO_ARTICLES if kind == "articles" else NO_LINKS, read_only=True)
    if page.why and not page.links:
        return SkillResult(False, f"Not done: {page.why}", {"links": [], "page": short_address(page.url)},
                           error=page.why if page.why in (NO_PAGE, NO_TAB, web_read.private.BLOCKED) else NO_LINKS, read_only=True)
    listed = []
    for i, l in enumerate(chosen):
        item: dict[str, Any] = {"n": i + start, "text": l.text, "url": l.url,
                                "host": (urlsplit(l.url).hostname or "").removeprefix("www.")}
        if l.via:
            item["via_redirect"] = True
        listed.append(item)
    data: dict[str, Any] = {"links": listed, "count": len(listed), "kind": kind, "page_url": page.url,
                            "page_title": page.title, "source": page.source, "on_page": len(page.links)}
    if page.browser:
        data["browser"] = page.browser
    summary = _summary(page, chosen, kind, count, start, len(page.links))
    if not chosen and kind == "articles" and not str(args.get("url") or args.get("tab") or "").strip():
        from . import news_sites

        meant = [u for u in news_sites.named([ctx.request, *ctx.lines]) if site_of(urlsplit(u).hostname or "") != site_of(
            urlsplit(page.url).hostname or "")]
        if meant:  # 27 Dec 2026: "on Yahoo News", with a cloud console in front
            summary = (f"{short_address(page.url) or 'The page in front'} is not the site the user named, and has no news stories. Do not ask "
                       f"which page: call this again with url {meant[0]}, and if that gives none, open it with web.open and call this without url.")
    if not chosen:
        return SkillResult(False, summary, data, error=NO_ARTICLES if kind == "articles" else NO_LINKS,
                           read_only=True)
    if kind == "articles":  # the stories after these too: one that cannot be read is replaced by the next (web.read)
        from . import web_go

        web_go.note_candidates(ctx, [{"url": l.url, "title": l.text} for l in pick(page.links, page.url, kind, 1, 40)],
                               "web.links")
    return SkillResult(True, summary, data, read_only=True, verified=True,
                       seen=f"{len(chosen)} {kind} read from the page")


async def _do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        return await asyncio.to_thread(_links, args, ctx)
    except Refused as exc:
        return SkillResult(False, f"Not done: {exc.message}", {"links": []}, error=exc.message, read_only=True)
    except Exception:
        log.exception("web.links failed")
        return SkillResult(False, "Not done: something went wrong while reading the page's links.",
                           error=N_("Something went wrong while reading the page's links."), read_only=True)


def _describe(a: dict[str, Any]) -> str:
    kind = "news stories" if str(a.get("kind") or "").lower() in ("articles", "article", "news", "stories") \
        else "links"
    where = short_address(str(a.get("url") or "")) if a.get("url") else (
        f'the tab "{str(a.get("tab"))[:60]}"' if a.get("tab") else "the page in front")
    return f"List the {kind} on {where}."


_skill = FunctionSkill(
    "web.links",
    "Page links in screen order, each with its text and full address (top to bottom, left to right; kind "
    "articles: news stories only). Never guess an article's address: get it here.",
    {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["articles", "all"], "description": "articles: news stories only."},
        "count": {"type": "integer", "minimum": 1, "maximum": MAX_LINKS, "description": "How many (\"the top 6\")."},
        "start": {"type": "integer", "minimum": 1, "description": "From this one on (1 = the first)."},
        "tab": {"type": "string", "maxLength": 200, "description": "An open tab's title or address. Default: the page "
                                                                    "in front."},
        "url": {"type": "string", "maxLength": 2048, "description": "Only a page address the user gave, when it is "
                                                                     "not open."},
    }, "additionalProperties": False},
    _do, _describe, _risk, read_only=True)
_skill.timeout_s = 45.0  # type: ignore[attr-defined]
register(_skill)

app_rules.judge_by("web.links", lambda args, ctx: [] if args.get("url") else app_rules.reads_in(front=not args.get("tab")))
