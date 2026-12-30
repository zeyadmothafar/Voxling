"""What is on a web page, told apart by the page's own structure, and which of it the user means.

On 30 Dec 2026 the user asked for "the latest interview with ..." on YouTube. ``web.search`` opened the first link
shaped like a video, which was an advert at the top of the results; then, asked for "the first video" on the page in
front, the model clicked by picture and hit the browser's own tab. Nothing here looks at pixels:

* **Cards.** A page's links (``web_links.Link``: words, address, box, place in the page) are grouped into cards: one
  per destination, with the pieces of text that belong to it (``Mark``: a label such as "Sponsored", an age such as
  "3 days ago", a landmark such as the page's menu).
* **Kinds.** A card's kind comes from its address: a video (YouTube: a watch link), a short, a channel, a playlist,
  an article, a product, a search result, or a plain page.
* **Never chosen unless asked for:** an advert (by its address, by a label in its card, or by the block the page's
  HTML puts it in), a shorts shelf, a channel or a playlist when a video was asked for, and the page's menus, header
  and footer.
* **Which one** (``Want``): the n-th ("first", "third", "الثالث", "٣"), the last, the newest by the date the page
  gives ("latest", "آخر"), or the one whose words match ("the one about ...").

``choose`` returns the card, why it was chosen and what was passed over, so a skill can say so.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable
from urllib.parse import parse_qs, unquote, urlsplit

from . import web_links
from .web_links import Link

VIDEO, SHORT, CHANNEL, PLAYLIST, ARTICLE, PRODUCT, RESULT, PAGE = (
    "video", "short", "channel", "playlist", "article", "product", "result", "page")
KINDS = (VIDEO, SHORT, CHANNEL, PLAYLIST, ARTICLE, PRODUCT, RESULT, PAGE)
ANY = "any"


def fold(text: Any) -> str:
    """Lower case, no accents or Arabic marks, one form of each Arabic letter, Western digits."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\u0640", "")
    text = text.translate(str.maketrans("أإآٱىةؤئ٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "اااايهوي01234567890123456789"))
    return " ".join(text.split())


# =========================================================================== marks: text that is not a link


@dataclass
class Mark:
    """A piece of the page that is not a link: a label, a heading, or a landmark (the page's menu, header, footer)."""

    role: str  # "text" | "heading" | "nav" | "main" | "group" | "button" | ...
    text: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, right, bottom; zeros: not known
    order: int = 0  # its place among the page's links and marks

    @property
    def sized(self) -> bool:
        return self.rect[2] > self.rect[0] and self.rect[3] > self.rect[1]


LANDMARKS_OUT = frozenset({"nav", "banner", "footer", "aside", "search"})  # never the page's own content


# =========================================================================== adverts

# Click trackers and advert servers: a link that goes through one is an advert whatever it says.
_AD_HOSTS = re.compile(
    r"(?:^|\.)(?:doubleclick\.net|googleadservices\.com|googlesyndication\.com|adservice\.google\.[a-z.]+|"
    r"taboola\.com|outbrain\.com|criteo\.[a-z.]+|amazon-adsystem\.com|adnxs\.com|beap\.gemini\.yahoo\.com|"
    r"zemanta\.com|revcontent\.com|mgid\.com|adsrvr\.org|adform\.net|rubiconproject\.com|pubmatic\.com|"
    r"ads\.[\w\-]+\.[a-z.]+|adclick\.[\w\-]+\.[a-z.]+|clickserve\.[\w\-]+\.[a-z.]+)$", re.I)
_AD_PATH = re.compile(
    r"/aclk(?:[/?]|$)|/pagead/|/sspa/click|/gp/slredirect/|/adclick|/ads?/click|/sponsored(?:[/?_\-]|$)|"
    r"[?&](?:adurl|ad_id|adgroupid|sp_atk|sp_csd|sponsored|is_sponsored|promoted|ad_type|adtype)=", re.I)
# A label that says a card is paid for, as a whole label or at the start of a link's words.
_AD_WORDS = (
    "sponsored", "ad", "ads", "advert", "advertisement", "advertising", "promoted", "promotion", "paid",
    "paid content", "paid post", "partner content", "sponsored content", "sponsored post", "sponsored link",
    "sponsored links", "sponsored result", "sponsored results", "featured ad",
    "اعلان", "اعلانات", "ممول", "مموله", "اعلان ممول", "برعايه", "محتوي ممول", "مروج", "دعايه",
    "anuncio", "anuncios", "patrocinado", "patrocinada", "publicidad", "promocionado", "contenido patrocinado",
    "sponsorise", "sponsorisee", "annonce", "annonces", "publicite", "contenu sponsorise",
    "gesponsord", "advertentie", "advertenties", "reclame", "gesponsorde inhoud",
    "anzeige", "anzeigen", "gesponsert", "werbung",
)
_AD_LABEL = re.compile(r"^(?:" + "|".join(sorted(map(re.escape, _AD_WORDS), key=len, reverse=True)) + r")$")
_AD_START = re.compile(r"^(?:sponsored|promoted|advertisement|ad|اعلان|ممول|anuncio|patrocinado|sponsorise|annonce|"
                       r"gesponsord|advertentie|anzeige)\s*[:·•|\-–—]\s*\S")


def _label(text: str) -> str:
    """A label's words alone: no dots, bullets or brackets around them."""
    return " ".join(re.sub(r"[^\w\s]+", " ", fold(text)).split())


def says_ad(text: str) -> bool:
    """Is this piece of text, as a whole, the label of an advert ("Sponsored", "Ad", "إعلان", "Anuncio")?"""
    label = _label(text)
    return bool(label) and len(label) <= 24 and bool(_AD_LABEL.match(label))


def ad_address(url: str) -> bool:
    """Does the address go through an advert server or a click tracker?"""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    return bool(host) and bool(_AD_HOSTS.search(host) or _AD_PATH.search(parts.path + ("?" + parts.query if parts.query else "")))


# =========================================================================== kinds

_YT_HOSTS = ("youtube.com", "youtube-nocookie.com", "youtu.be")
_VIDEO_SITES = re.compile(r"(?:^|\.)(?:vimeo\.com|dailymotion\.com|twitch\.tv|rumble\.com|ted\.com|bilibili\.com)$", re.I)
_VIDEO_PATH = re.compile(r"^/(?:\d{6,}$|video/|videos/|watch(?:/|$)|talks/|v/)", re.I)
_PRODUCT_PATH = re.compile(r"/(?:dp|gp/product|itm|listing|product|products|item|p|ip|pd)/[^/]+|[-_/]p[-_]?\d{4,}(?:\.html?)?$|"
                           r"/[^/]+-i\.\d+\.\d+$", re.I)
_SHOP_SITES = re.compile(r"(?:^|\.)(?:amazon\.[a-z.]+|ebay\.[a-z.]+|etsy\.com|aliexpress\.[a-z.]+|walmart\.com|noon\.com|"
                         r"bol\.com|zalando\.[a-z.]+|ikea\.com|bestbuy\.com|target\.com|jumia\.[a-z.]+|temu\.com)$", re.I)
_ENGINES = re.compile(r"(?:^|\.)(?:google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com|search\.brave\.com|"
                      r"ecosia\.org|startpage\.com|yandex\.[a-z.]+)$", re.I)


def is_youtube(host: str) -> bool:
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in _YT_HOSTS)


def video_id(url: str) -> str:
    """The id of the YouTube video an address plays; "" for any other address."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if not is_youtube(host):
        return ""
    segments = [s for s in parts.path.split("/") if s]
    found = ""
    if host.endswith("youtu.be"):
        found = segments[0] if segments else ""
    elif segments[:1] == ["watch"]:
        found = (parse_qs(parts.query).get("v") or [""])[0]
    elif len(segments) >= 2 and segments[0] in ("shorts", "live", "embed", "v"):
        found = segments[1]
    return found if re.fullmatch(r"[A-Za-z0-9_-]{11}", found) else ""


def kind_of(url: str, page_url: str = "") -> str:
    """What a link leads to, from its address alone."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    path = unquote(parts.path or "/")
    if is_youtube(host):
        segments = [s for s in path.split("/") if s]
        first = segments[0].lower() if segments else ""
        if first == "shorts":
            return SHORT if len(segments) > 1 else PAGE  # /shorts alone is the menu's link to all of them
        if first == "playlist":
            return PLAYLIST
        if first.startswith("@") or first in ("channel", "c", "user"):
            return CHANNEL
        if video_id(url):
            listed = (parse_qs(parts.query).get("list") or [""])[0]
            inside = (parse_qs(urlsplit(page_url).query).get("list") or [""])[0] if page_url else ""
            # A watch link that carries a playlist, on a page that is not that playlist: the playlist's card.
            return PLAYLIST if listed and listed != inside else VIDEO
        return PAGE
    if _VIDEO_SITES.search(host) and _VIDEO_PATH.search(path):
        return VIDEO
    if _SHOP_SITES.search(host):
        return PRODUCT if _PRODUCT_PATH.search(path) else PAGE
    if web_links.article_address(url, page_url):
        if re.search(r"/(?:product|products|item|itm|listing)/[^/]+", path, re.I):
            return PRODUCT
        return ARTICLE
    if re.search(r"/(?:product|products|item|itm|listing)/[^/]+", path, re.I):
        return PRODUCT
    if re.search(r"(?:^|/)(?:videos?|watch)/[^/]+", path, re.I):
        return VIDEO
    return PAGE


def is_search_page(page_url: str) -> bool:
    """A search engine's results: every link that leaves the engine is a result."""
    parts = urlsplit(page_url or "")
    host = (parts.hostname or "").lower()
    return bool(_ENGINES.search(host)) and bool(re.search(r"(?:^|&)(?:q|p|query|text)=", parts.query))


# =========================================================================== dates and ages

_UNITS_DAYS = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1.0, "week": 7.0, "month": 30.4,
               "year": 365.25}
_UNIT_WORDS: dict[str, str] = {}
for _unit, _names in {
    "second": "s sec secs second seconds ثانيه ثواني ثوان segundo segundos seconde secondes seconden",
    "minute": "m min mins minute minutes دقيقه دقائق دقايق minuto minutos minuut minuten",
    "hour": "h hr hrs hour hours ساعه ساعات hora horas heure heures uur uren",
    "day": "d day days يوم ايام dia dias jour jours dag dagen",
    "week": "w wk wks week weeks اسبوع اسابيع semana semanas semaine semaines weken",
    "month": "mo mos month months شهر اشهر شهور mes meses mois maand maanden",
    "year": "y yr yrs year years سنه سنوات سنين عام اعوام ano anos an ans jaar jaren",
}.items():
    for _name in _names.split():
        _UNIT_WORDS[_name] = _unit
_UNIT_RE = "|".join(sorted(map(re.escape, _UNIT_WORDS), key=len, reverse=True))
_ONE = r"(?:an?|one|un|une|una|een|\d+)"
_AGO = re.compile(
    rf"(?<![\w.])(?:(?P<n1>{_ONE})\s*(?P<u1>{_UNIT_RE})\s+(?:ago|geleden)"
    rf"|(?:hace|il y a|قبل|منذ|من)\s+(?P<n2>{_ONE})?\s*(?P<u2>{_UNIT_RE}))(?![\w])")
_DUAL = {"ساعتين": ("hour", 2), "يومين": ("day", 2), "اسبوعين": ("week", 2), "شهرين": ("month", 2),
         "سنتين": ("year", 2), "عامين": ("year", 2), "دقيقتين": ("minute", 2)}
_DUAL_RE = re.compile(r"(?:قبل|منذ|من)\s+(" + "|".join(_DUAL) + r")(?!\w)")
_TODAY = re.compile(r"(?<!\w)(?:just now|today|moments ago|الان|اليوم|hoy|aujourd'hui|vandaag|zojuist)(?!\w)")
_YESTERDAY = re.compile(r"(?<!\w)(?:yesterday|امس|البارحه|ayer|hier|gisteren)(?!\w)")
_MONTHS = {m: i + 1 for i, names in enumerate((
    "jan january enero janvier januari يناير", "feb february febrero fevrier februari فبراير",
    "mar march marzo mars maart مارس", "apr april abril avril ابريل", "may mayo mai mei مايو",
    "jun june junio juin juni يونيو", "jul july julio juillet juli يوليو", "aug august agosto aout augustus اغسطس",
    "sep sept september septiembre septembre سبتمبر", "oct october octubre octobre oktober اكتوبر",
    "nov november noviembre novembre نوفمبر", "dec december diciembre decembre ديسمبر")) for m in names.split()}
_MONTH_RE = "|".join(sorted(map(re.escape, _MONTHS), key=len, reverse=True))
_ISO = re.compile(r"(?<!\d)(20\d\d)[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_DMY = re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:de\s+)?({_MONTH_RE})\.?,?\s+(?:de\s+)?(20\d\d)(?!\d)")
_MDY = re.compile(rf"(?<!\w)({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)(?!\d)")
_URL_DATE = re.compile(r"/(20\d\d)/(\d{1,2})/(\d{1,2})(?:/|$)|/(20\d\d)-(\d{2})-(\d{2})(?:[/\-]|$)")


def _number(word: str | None) -> float:
    return float(word) if word and word.isdigit() else 1.0


def age_in(text: str, today: date | None = None) -> tuple[float, str] | None:
    """(how many days old, the words that say so) for a text that tells when: "3 days ago", "قبل يومين",
    "hace 2 horas", "28 Dec 2026". None when it tells no time."""
    said = fold(text)
    if not said:
        return None
    today = today or date.today()
    m = _DUAL_RE.search(said)
    if m:
        unit, n = _DUAL[m.group(1)]
        return n * _UNITS_DAYS[unit], m.group(0)
    m = _AGO.search(said)
    if m:
        unit = _UNIT_WORDS[m.group("u1") or m.group("u2")]
        return _number(m.group("n1") or m.group("n2")) * _UNITS_DAYS[unit], m.group(0).strip()
    for pattern, order in ((_ISO, "ymd"), (_DMY, "dmy"), (_MDY, "mdy")):
        m = pattern.search(said)
        if not m:
            continue
        a, b, c = m.groups()
        try:
            when = (date(int(a), int(b), int(c)) if order == "ymd" else
                    date(int(c), _MONTHS[b], int(a)) if order == "dmy" else date(int(c), _MONTHS[a], int(b)))
        except (ValueError, KeyError):
            continue
        if when <= today + timedelta(days=1):
            return max(0.0, float((today - when).days)), m.group(0)
    if _TODAY.search(said):
        return 0.0, _TODAY.search(said).group(0)  # type: ignore[union-attr]
    if _YESTERDAY.search(said):
        return 1.0, _YESTERDAY.search(said).group(0)  # type: ignore[union-attr]
    return None


def age_of_address(url: str, today: date | None = None) -> float | None:
    """How many days old a page is by the date in its address (``/2026/12/28/``), or None."""
    m = _URL_DATE.search(urlsplit(url or "").path)
    if not m:
        return None
    y, mo, d = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
    try:
        when = date(int(y), int(mo), int(d))
    except ValueError:
        return None
    today = today or date.today()
    return float((today - when).days) if when <= today + timedelta(days=1) else None


# =========================================================================== cards


@dataclass
class Card:
    """One thing on the page: where it leads, its words, and what the page says about it."""

    text: str
    url: str
    kind: str = PAGE
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    order: int = 0
    ad: str = ""  # why it is an advert ("" when it is not)
    out: str = ""  # why it is not the page's own content: "menu" (a menu, header or footer)
    age_days: float | None = None
    when: str = ""  # the page's own words for its date ("3 days ago")
    host: str = ""
    extra: dict[str, Any] = field(default_factory=dict)  # what a site's own data adds (length, channel)

    @property
    def sized(self) -> bool:
        return self.rect[2] > self.rect[0] and self.rect[3] > self.rect[1]

    def facts(self, n: int = 0) -> dict[str, Any]:
        out: dict[str, Any] = {"title": self.text, "url": self.url, "host": self.host, "kind": self.kind}
        if n:
            out = {"n": n, **out}
        if self.when:
            out["when"] = self.when
        if self.age_days is not None:
            out["age_days"] = round(self.age_days, 2)
        out.update({k: v for k, v in self.extra.items() if v})
        return out


def _gap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """How far apart two boxes are: 0 when they touch or overlap; across counts a quarter of up and down."""
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    return dy + dx / 4


def _union(rects: Iterable[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    rects = [r for r in rects if r[2] > r[0] and r[3] > r[1]]
    if not rects:
        return (0, 0, 0, 0)
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def _inside(inner: tuple[int, int, int, int], outer: tuple[int, int, int, int]) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


_PRIMARY = frozenset({VIDEO, SHORT, PLAYLIST, ARTICLE, PRODUCT, RESULT})
_NOT_A_TITLE = web_links._NOT_TEXT
NEAR_PX = 90  # a label this close to a card (in the page's own pixels) is part of it


def cards(links: list[Link], page_url: str = "", marks: Iterable[Mark] = (), *, today: date | None = None) -> list[Card]:
    """The page's cards, in the order they appear on the screen (``web_links.screen_order``): one per destination, each
    with its kind, whether it is an advert or part of the page's menus, and its age when the page says it."""
    marks = list(marks)
    search = is_search_page(page_url)
    page_host = (urlsplit(page_url).hostname or "").lower()
    page_site = web_links.site_of(page_host)
    engine = re.sub(r"^www\.", "", page_host).split(".")[0] if search else ""
    # The landmarks: a link inside the page's menu, header, footer or sidebar is not content; with a "main" landmark,
    # neither is one outside it.
    outside = [m for m in marks if m.role in LANDMARKS_OUT and m.sized]
    mains = [m for m in marks if m.role == "main" and m.sized]
    groups: dict[str, list[Link]] = {}
    order: list[str] = []
    for link in sorted(links, key=lambda l: l.order):
        if not link.url:
            continue
        real = web_links.unwrap(link.url)
        url = web_links.clean_url(real)
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        if real != link.url and not link.via:
            link.via = link.url
        key = "v:" + video_id(url) if video_id(url) and kind_of(url, page_url) != PLAYLIST else web_links.page_key(url)
        link.url = url
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(link)
    out: list[Card] = []
    for key in order:
        same = groups[key]
        first = same[0]
        host = (urlsplit(first.url).hostname or "").lower()
        kind = kind_of(first.url, page_url)
        if search and kind == PAGE or (search and kind in (ARTICLE, PRODUCT)):
            if web_links.site_of(host).split(".")[0] != engine and not web_links.is_local_address(host):
                kind = RESULT if kind == PAGE else kind
        worded = [l for l in same if l.text and not _NOT_A_TITLE.match(" ".join(l.text.split()))]
        best = min(worded, key=lambda l: (l.image, -len(l.text))) if worded else None
        text = best.text if best is not None else next((l.text for l in same if l.text), "")
        sized = [l for l in same if l.sized]
        anchor = min(sized, key=lambda l: (l.rect[1], l.rect[0])) if sized else first
        card = Card(text, first.url, kind, _union(l.rect for l in same) if sized else (0, 0, 0, 0), first.order,
                    host=host.removeprefix("www."))
        card.extra = {}
        # Adverts by address (the link as given, and where it leads) and by the link's own words.
        if any(ad_address(l.via or "") or ad_address(l.url) for l in same) or any(getattr(l, "ad", "") for l in same):
            card.ad = "its link goes through an advert server" if not any(getattr(l, "ad", "") for l in same) \
                else "the page marks its block as an advert"
        elif any(_AD_START.match(fold(l.text)) or says_ad(l.text) for l in same if l.text):
            card.ad = "its own words say it is an advert"
        if all(l.area == "nav" for l in same):
            card.out = "menu"
        elif anchor.sized:
            if any(_inside(anchor.rect, m.rect) for m in outside) or (mains and not any(_inside(anchor.rect, m.rect) for m in mains)):
                card.out = "menu"
        if not card.out and kind in (PAGE, CHANNEL) and (not text or _NOT_A_TITLE.match(" ".join(text.split()))):
            card.out = "menu"
        for l in same:  # a link's own words may tell its age ("... 3 days ago")
            told = age_in(l.text, today) if l.text else None
            if told and card.age_days is None:
                card.age_days, card.when = told
        if card.age_days is None:
            by_address = age_of_address(first.url, today)
            if by_address is not None:
                card.age_days = by_address
        out.append(card)
    _bylines(out)
    _attach(out, marks, today)
    return _screen_order(out)


def _attach(found: list[Card], marks: list[Mark], today: date | None) -> None:
    """Give each label to its card: the card before or after it in the page (the two it can belong to), the nearer
    one on the screen. A label that says "advert" makes its card one; a label that tells a time gives it its age."""
    mains = [c for c in found if c.kind in _PRIMARY and not c.out]
    if not mains:
        return
    by_order = sorted(mains, key=lambda c: c.order)
    for mark in marks:
        if mark.role in LANDMARKS_OUT or mark.role == "main" or not mark.text:
            continue
        is_ad = says_ad(mark.text)
        told = None if is_ad else (age_in(mark.text, today) if len(mark.text) <= 60 else None)
        if not is_ad and not told:
            continue
        before = next((c for c in reversed(by_order) if c.order < mark.order), None)
        after = next((c for c in by_order if c.order > mark.order), None)
        pick: Card | None = None
        if mark.sized:
            near = [(c, _gap(mark.rect, c.rect)) for c in (before, after) if c is not None and c.sized]
            near = [(c, g) for c, g in near if g <= NEAR_PX]
            if near:
                pick = min(near, key=lambda cg: cg[1])[0]
            elif not any(c is not None and c.sized for c in (before, after)):
                pick = before or after
        else:
            pick = before or after
        if pick is None:
            continue
        if is_ad:
            pick.ad = pick.ad or f'the page labels it "{mark.text.strip()[:30]}"'
        elif told and pick.age_days is None:
            pick.age_days, pick.when = told[0], mark.text.strip()[:40]


def _rows(boxed: list[Card]) -> list[list[Card]]:
    """Cards whose vertical centres line up are one row (as ``win.uia.reading_order`` does it)."""
    bands: list[list[Any]] = []  # [centre y, height, top, members]
    for card in sorted(boxed, key=lambda c: (c.rect[1], c.rect[0])):
        h = card.rect[3] - card.rect[1]
        cy = card.rect[1] + h / 2.0
        for band in reversed(bands[-8:]):
            low, high = min(h, band[1]), max(h, band[1])
            if high <= 3 * low and abs(cy - band[0]) <= max(4.0, min(28.0, 0.5 * low)):
                band[3].append(card)
                break
        else:
            bands.append([cy, h, card.rect[1], [card]])
    return [band[3] for band in sorted(bands, key=lambda b: b[2])]


def right_to_left(rows: list[list[Card]]) -> bool:
    """Is the page laid out right to left? Told by the page itself, not by its language: within a row, the cards
    that come first in the page's own order stand to the right."""
    ltr = rtl = 0
    for row in rows:
        in_page = sorted(row, key=lambda c: c.order)
        for a, b in zip(in_page, in_page[1:]):
            if b.rect[0] > a.rect[0]:
                ltr += 1
            elif b.rect[0] < a.rect[0]:
                rtl += 1
    return rtl > ltr


def _screen_order(found: list[Card]) -> list[Card]:
    """Top to bottom, row by row; within a row from the side the page starts at (the right, on an Arabic page).
    Cards without a box keep the page's own order, last."""
    boxed = [c for c in found if c.sized]
    rest = [c for c in found if not c.sized]
    if not boxed:
        return sorted(rest, key=lambda c: c.order)
    rows = _rows(boxed)
    rtl = right_to_left(rows)
    ordered = [c for row in rows for c in sorted(row, key=lambda c: -c.rect[2] if rtl else c.rect[0])]
    return ordered + sorted(rest, key=lambda c: c.order)


BYLINE_PX = 60


def _bylines(found: list[Card]) -> None:
    """A video's card also links to its channel: that link is part of the video's card, not a channel of its own."""
    last: Card | None = None
    for card in sorted(found, key=lambda c: c.order):
        if card.kind in (VIDEO, SHORT, PLAYLIST):
            last = card
        elif card.kind == CHANNEL and last is not None and not card.out:
            near = _gap(card.rect, last.rect) <= BYLINE_PX if card.sized and last.sized else card.order - last.order <= 6
            if near:
                card.out = "byline"


# =========================================================================== which one the user means


@dataclass
class Want:
    """Which thing on the page: the ``nth`` (1 = first, -1 = last), the newest (``latest``), the one whose words match
    ``text``; of ``kind`` (``ANY``: whatever the page mainly holds)."""

    nth: int = 0
    latest: bool = False
    text: str = ""
    kind: str = ANY

    @property
    def given(self) -> bool:
        return bool(self.nth or self.latest or self.text)


_ORDINALS: dict[str, int] = {}
for _n, _names in {
    1: "first 1st top primero primera primer premier premiere eerste الاول اول الاولي اولي",
    2: "second 2nd segundo segunda deuxieme tweede الثاني ثاني الثانيه ثانيه التاني تاني التانيه تانيه",
    3: "third 3rd tercero tercera tercer troisieme derde الثالث ثالث الثالثه ثالثه التالت تالت التالته تالته",
    4: "fourth 4th cuarto cuarta quatrieme vierde الرابع رابع الرابعه رابعه",
    5: "fifth 5th quinto quinta cinquieme vijfde الخامس خامس الخامسه خامسه",
    6: "sixth 6th sexto sexta sixieme zesde السادس سادس السادسه سادسه",
    7: "seventh 7th septimo septima septieme zevende السابع سابع السابعه سابعه",
    8: "eighth 8th octavo octava huitieme achtste الثامن ثامن الثامنه ثامنه التامن تامن",
    9: "ninth 9th noveno novena neuvieme negende التاسع تاسع التاسعه تاسعه",
    10: "tenth 10th decimo decima dixieme tiende العاشر عاشر العاشره عاشره",
    -1: "last bottom ultimo ultima dernier derniere laatste الاخير الاخيره اخير الاخيرة",
}.items():
    for _name in _names.split():
        _ORDINALS[_name] = _n
_LATEST = frozenset("latest newest recent اخر احدث الاحدث reciente recientes recent recente nieuwste".split())
_KIND_WORDS: dict[str, str] = {}
for _kind, _names in {
    VIDEO: "video videos clip clips فيديو الفيديو فيديوهات مقطع المقطع vídeo vídeos vidéo vidéos",
    SHORT: "short shorts شورت شورتس",
    CHANNEL: "channel channels قناه القناه canal chaîne chaine kanaal",
    PLAYLIST: "playlist playlists قائمه القائمه",
    ARTICLE: "article articles story stories news headline headlines post خبر الخبر اخبار مقال المقال مقاله المقاله "
             "noticia noticias artículo articulo nouvelle actualité actualite artikel bericht nieuws",
    PRODUCT: "product products item items listing منتج المنتج منتجات سلعه producto produit",
    RESULT: "result results نتيجه النتيجه نتائج resultado resultados résultat resultat resultaat",
    PAGE: "link links page رابط الرابط روابط صفحه enlace lien",
}.items():
    for _name in _names.split():
        _KIND_WORDS[fold(_name)] = _kind
_STOP = frozenset((
    "the a an one ones that this these those it its of on in at to for from with by and or about regarding is are "
    "open click show play go me my please number no nr item thing which page screen here there result results "
    "most more than up down "
    "ال هذا هذه هاي اللي الذي التي في علي عن من الي مع و او رقم لي افتح شغل اضغط الشاشه الصفحه موجود الموجود "
    "el la los las un una uno de del en que y o sobre abre abrir numero resultado "
    "le les une des du sur et ou ouvre ouvrir numero "
    "de het een op in van en of over open nummer").split())


def parse_which(words: Any) -> Want:
    """What a few words pick: "first", "the third video", "الثالث", "٣", "latest", "the one about the budget"."""
    want = Want()
    if isinstance(words, bool) or words is None:
        return want
    if isinstance(words, (int, float)):
        want.nth = int(words)
        return want
    said = _label(str(words))
    rest: list[str] = []
    tokens = said.split()
    for i, token in enumerate(tokens):
        bare = token[2:] if token.startswith("ال") and token[2:] in _ORDINALS else token
        if token.isdigit() and not want.nth and 1 <= int(token) <= 200 and len(tokens) <= 4:
            want.nth = int(token)
        elif (token in _ORDINALS or bare in _ORDINALS) and not want.nth and not want.latest:
            want.nth = _ORDINALS.get(token) or _ORDINALS[bare]
        elif token in _LATEST and not want.nth:
            want.latest = True
        elif token in _KIND_WORDS and want.kind == ANY:
            want.kind = _KIND_WORDS[token]
        elif token in _KIND_WORDS or token in _STOP:
            continue
        else:
            rest.append(token)
    want.text = " ".join(rest)
    return want


def want_from(args: dict[str, Any]) -> Want:
    """The ``Want`` of a skill call: ``which`` in the user's words, or the exact fields (``nth``, ``latest``, ``text``,
    ``kind``), which win."""
    want = parse_which(args.get("which"))
    nth = args.get("nth")
    if isinstance(nth, str):
        nth = parse_which(nth).nth
    if isinstance(nth, (int, float)) and not isinstance(nth, bool) and int(nth) != 0:
        want.nth, want.latest = int(nth), False
    if args.get("latest") is True:
        want.latest, want.nth = True, 0
    text = " ".join(str(args.get("text") or "").split())
    if text:
        inner = parse_which(text)
        want.text = inner.text or want.text
        if not want.given or (not want.nth and not want.latest):
            want.nth, want.latest = want.nth or inner.nth, want.latest or inner.latest
        if want.kind == ANY:
            want.kind = inner.kind
    kind = fold(args.get("kind") or "")
    if kind:
        want.kind = kind if kind in KINDS or kind == ANY else _KIND_WORDS.get(kind, want.kind)
    return want


def _tokens(text: str) -> list[str]:
    return [t for t in _label(text).split() if t not in _STOP and len(t) > 1]


def match_score(wanted: str, text: str) -> float:
    """How much of ``wanted`` a card's words hold: 1.0 for every word, 0 for none. A long word also matches the word
    it starts ("budget" in "budgets"); an Arabic word with or without its article."""
    want = _tokens(wanted)
    have = set(_tokens(text))
    if not want or not have:
        return 0.0
    bare = {h[2:] if h.startswith("ال") and len(h) > 4 else h for h in have}
    hit = 0
    for w in want:
        w0 = w[2:] if w.startswith("ال") and len(w) > 4 else w
        if w in have or w0 in bare or (len(w0) >= 4 and any(h.startswith(w0) or (len(h) >= 4 and w0.startswith(h)) for h in bare)):
            hit += 1
    return hit / len(want)


@dataclass
class Choice:
    """What ``choose`` picked (``card`` None: nothing fits), why, and what it passed over."""

    card: Card | None = None
    why: str = ""
    n: int = 0  # its place among the things of its kind on the page (1 = first)
    of: int = 0  # how many such things the page holds
    kind: str = ANY
    passed: list[tuple[Card, str]] = field(default_factory=list)  # (what was not chosen, why not)
    listed: list[Card] = field(default_factory=list)  # the things of that kind, in order

    def passed_line(self, limit: int = 4) -> str:
        counts: dict[str, int] = {}
        for _card, why in self.passed:
            counts[why] = counts.get(why, 0) + 1
        return ", ".join(f"{n} {why}{'s' if n != 1 else ''}" for why, n in list(counts.items())[:limit])


MATCH_MIN = 0.6
_ALLOWED = {
    VIDEO: {VIDEO},
    SHORT: {SHORT},
    CHANNEL: {CHANNEL},
    PLAYLIST: {PLAYLIST},
    ARTICLE: {ARTICLE},
    PRODUCT: {PRODUCT},
    RESULT: {RESULT, ARTICLE, PRODUCT, VIDEO},
    PAGE: {PAGE, RESULT, ARTICLE, PRODUCT, VIDEO, CHANNEL, PLAYLIST},
}


def main_kind(found: list[Card], page_url: str = "") -> str:
    """What a page mainly holds, when the user named no kind: videos on a video site, results on a search page, else
    whichever of stories, products and videos it has most of."""
    host = (urlsplit(page_url).hostname or "").lower()
    if is_youtube(host):
        return VIDEO
    if is_search_page(page_url):
        return RESULT
    clean = [c for c in found if not c.ad and not c.out]
    counts = {k: sum(1 for c in clean if c.kind == k) for k in (ARTICLE, PRODUCT, VIDEO)}
    top = max(counts, key=lambda k: counts[k])
    return top if counts[top] >= 2 else PAGE


def choose(found: list[Card], want: Want, page_url: str = "") -> Choice:
    """The card ``want`` means among ``found`` (in screen order). Adverts, the page's menus and other kinds are never
    counted: "the first video" is the first real video, whatever stands above it."""
    kind = want.kind if want.kind != ANY else main_kind(found, page_url)
    allowed = _ALLOWED.get(kind, {kind})
    choice = Choice(kind=kind)
    for card in found:
        if card.ad:  # an advert is never chosen, whatever it leads to
            if not card.out:
                choice.passed.append((card, "advert"))
            continue
        if card.kind not in allowed:
            if card.kind in (SHORT, CHANNEL, PLAYLIST) and kind in (VIDEO, RESULT) and not card.out:
                choice.passed.append((card, {SHORT: "short", CHANNEL: "channel", PLAYLIST: "playlist"}[card.kind]))
            continue
        if card.out:
            continue
        if kind == PAGE and (not card.text or _NOT_A_TITLE.match(" ".join(card.text.split()))):
            continue
        choice.listed.append(card)
    choice.of = len(choice.listed)
    pool = choice.listed
    if not pool:
        choice.why = f"the page shows no {_plural(kind)}"
        return choice
    if want.text:
        scored = [(match_score(want.text, c.text), c) for c in pool]
        best = max(s for s, _c in scored)
        if best < MATCH_MIN:
            choice.why = f'no {kind} on the page is about "{want.text[:60]}"'
            return choice
        pool = [c for s, c in scored if s >= max(MATCH_MIN, best - 0.01)] if not (want.nth or want.latest) else \
            [c for s, c in scored if s >= MATCH_MIN]
    if want.latest:
        dated = [c for c in pool if c.age_days is not None]
        if not dated:
            choice.card = pool[0]
            choice.why = (f"the page gives no dates, so this is the first {kind}"
                          + (" that matches" if want.text else "") + ", not surely the newest")
        else:
            choice.card = min(dated, key=lambda c: (c.age_days, choice.listed.index(c)))
            said = f' ("{choice.card.when}")' if choice.card.when else ""
            choice.why = (f"the newest of the {len(dated)} dated {_plural(kind)}"
                          + (f' about "{want.text[:60]}"' if want.text else "") + f" on the page{said}")
    elif want.nth:
        index = want.nth - 1 if want.nth > 0 else len(pool) + want.nth
        if not 0 <= index < len(pool):
            choice.why = (f"the page shows only {len(pool)} {_plural(kind) if len(pool) != 1 else kind}"
                          + (f' about "{want.text[:60]}"' if want.text else "") + f", so there is no number {abs(want.nth)}")
            return choice
        choice.card = pool[index]
        place = "last" if want.nth < 0 else _ordinal(want.nth)
        choice.why = f"the {place} {kind}" + (f' about "{want.text[:60]}"' if want.text else "") + " on the page"
    else:
        choice.card = pool[0]
        choice.why = (f'the {kind} whose words match "{want.text[:60]}"' if want.text else f"the first {kind} on the page")
    choice.n = choice.listed.index(choice.card) + 1
    # Passed over: only what stands before the choice on the page (what a plain "first one" would have hit).
    place = {id(c): i for i, c in enumerate(found)}
    choice.passed = [(c, why) for c, why in choice.passed if place.get(id(c), 0) < place.get(id(choice.card), 0)]
    skipped = choice.passed_line()
    if skipped:
        choice.why += f" (passed over: {skipped})"
    return choice


def _ordinal(n: int) -> str:
    return {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth",
            9: "ninth", 10: "tenth"}.get(n, f"number {n}")


def _plural(kind: str) -> str:
    return {VIDEO: "videos", SHORT: "shorts", CHANNEL: "channels", PLAYLIST: "playlists", ARTICLE: "news stories",
            PRODUCT: "products", RESULT: "results", PAGE: "links"}.get(kind, kind + "s")


# =========================================================================== the next page of a list

_NEXT_TEXT = re.compile(r"^(?:next(?: page)?|next ›|next »|›|»|>|→|more results|show more results|older(?: posts)?|"
                        r"التالي|الصفحه التاليه|التاليه|المزيد من النتاىج|siguiente|pagina siguiente|suivant|page suivante|"
                        r"volgende|volgende pagina|weiter)$")
_PREV_TEXT = re.compile(r"^(?:prev|previous(?: page)?|‹|«|<|←|newer(?: posts)?|السابق|الصفحه السابقه|anterior|precedent|"
                        r"vorige|zuruck)$")


def next_page(links: list[Link], page_url: str, back: bool = False) -> Link | None:
    """The link to the next page of the list the page shows (``back``: the one before): by its words ("Next", "›",
    "التالي"), else by its address (the same page with its page number one higher)."""
    pattern = _PREV_TEXT if back else _NEXT_TEXT
    page = urlsplit(page_url)
    same_site = [l for l in links if l.url and web_links.site_of((urlsplit(l.url).hostname or "").lower())
                 == web_links.site_of((page.hostname or "").lower())]
    for link in same_site:
        if pattern.match(_label(link.text) or fold(link.text)) or pattern.match(fold(link.text)):
            return link
    here = _page_number(page_url)
    wanted = here - 1 if back else here + 1
    if wanted < 1:
        return None
    for link in same_site:
        parts = urlsplit(link.url)
        if parts.path.rstrip("/") == page.path.rstrip("/") or _path_page(parts.path) is not None:
            if _page_number(link.url, default=0) == wanted and _same_list(link.url, page_url):
                return link
    return None


def _path_page(path: str) -> int | None:
    m = re.search(r"/(?:page|p)/(\d{1,4})/?$", path)
    return int(m.group(1)) if m else None


def _page_number(url: str, default: int = 1) -> int:
    parts = urlsplit(url)
    by_path = _path_page(parts.path)
    if by_path is not None:
        return by_path
    query = parse_qs(parts.query)
    for key in ("page", "p", "pg", "paged", "pagenum", "pageno"):
        value = (query.get(key) or [""])[0]
        if value.isdigit():
            return int(value)
    for key in ("start", "first", "offset", "b", "s"):  # a count of results: ten or so a page
        value = (query.get(key) or [""])[0]
        if value.isdigit():
            return int(value) // 10 + 1 if int(value) >= 10 else (2 if int(value) > 1 else 1)
    return default


def _same_list(a: str, b: str) -> bool:
    """The same list but for its page number (the same search words)."""
    pa, pb = urlsplit(a), urlsplit(b)
    strip = lambda p: re.sub(r"/(?:page|p)/\d{1,4}/?$", "", p.path).rstrip("/")  # noqa: E731
    words = ("q", "query", "search_query", "k", "search", "text")
    qa = {k: v for k, v in parse_qs(pa.query).items() if k in words}
    qb = {k: v for k, v in parse_qs(pb.query).items() if k in words}
    return strip(pa) == strip(pb) and qa == qb
