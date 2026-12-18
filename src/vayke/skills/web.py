"""Web pages, searches and new emails in the user's default apps.

Only ``http`` and ``https`` addresses are opened; every other scheme
(``file:``, ``javascript:``, ``ms-settings:``, ...) is refused. A new email is
only opened in the default mail app through ``mailto:`` with the fields filled
in; nothing is ever sent.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from typing import Any, Callable
from urllib.parse import quote, quote_plus, urlsplit

from vayke.core.text import N_, fmt, marked

from .base import REGISTRY, FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("vayke.skills.web")

URL_MAX = 2048
MAILTO_MAX = 2000  # some mail apps and ShellExecute cut longer mailto links
QUERY_MAX = 500

# Search pages: {q} is the query, already encoded.
SEARCH_SITES: dict[str, tuple[str, str]] = {
    "web": ("the web", ""),  # the default engine, below
    "images": ("images", "https://www.google.com/search?tbm=isch&q={q}"),
    "news": ("news", "https://news.google.com/search?q={q}"),
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query={q}"),
    "maps": ("Google Maps", "https://www.google.com/maps/search/?api=1&query={q}"),
    "wikipedia": ("Wikipedia", "https://en.wikipedia.org/w/index.php?search={q}"),
    "amazon": ("Amazon", "https://www.amazon.com/s?k={q}"),
    "github": ("GitHub", "https://github.com/search?q={q}"),
    "stackoverflow": ("Stack Overflow", "https://stackoverflow.com/search?q={q}"),
    "reddit": ("Reddit", "https://www.reddit.com/search/?q={q}"),
}
ENGINES: dict[str, str] = {
    "google": "https://www.google.com/search?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
    "duckduckgo": "https://duckduckgo.com/?q={q}",
}
DEFAULT_ENGINE = "google"

_RUNNABLE_URL = re.compile(r"\.(?:exe|msi|bat|cmd|ps1|vbs|js|scr|reg|hta|jar|msix|appx|appinstaller)$", re.I)
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$", re.I)
_EMAIL = re.compile(r"^[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\]+$")


def _open_windows(url: str) -> tuple[bool, str]:
    from vayke.win.shell import WindowsShell

    result = WindowsShell(warm_index=False).open(url)
    return result.ok, result.detail


# Tests replace this; it is looked up at call time.
OPENER: Callable[[str], tuple[bool, str]] = _open_windows


class Refused(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _fail(message: str) -> SkillResult:
    return SkillResult(False, str(message), {}, message)


def _skill(name: str, summary: str, params: dict[str, Any], fn, *, risk=None, describe=None) -> None:
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            result = await asyncio.to_thread(fn, args, ctx)
        except Refused as exc:
            result = _fail(exc.message)
        except Exception:
            log.exception("skill %s failed", name)
            result = _fail(N_("Something went wrong while opening that."))
        log.info("%s: ok=%s", name, result.ok)
        return result

    register(FunctionSkill(name, summary, params, do, describe, risk))


def _launch(url: str, what: str) -> None:
    ok, detail = OPENER(url)
    if not ok:
        raise Refused(fmt("Could not open {what}: {detail}", what=what, detail=detail or "unknown error"))


# =========================================================================== web.open


def normalize_url(raw: str) -> str:
    """An http(s) URL for ``raw`` ("example.com/x" gets https://), or raise ``Refused``."""
    text = (raw or "").strip().strip("\"'<>")
    if not text:
        raise Refused(N_("A web address is needed."))
    if len(text) > URL_MAX:
        raise Refused(N_("That web address is too long."))
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
        raise Refused(N_("A web address cannot contain spaces; search for it instead."))
    if any(c in text for c in '"<>`\\'):
        # The browser gets the address on its command line: a quote there could add its own options.
        raise Refused(N_("That web address contains characters a web address cannot have."))
    m = re.match(r"^([a-z][a-z0-9+.\-]*):", text, re.I)
    if m and not re.match(r"^[^:/]+:\d+(?:[/?#]|$)", text):  # "localhost:3000" is a host and port
        scheme = m.group(1).lower()
        if scheme not in ("http", "https"):
            raise Refused(fmt('Vayke only opens web pages (http or https), not "{scheme}:" addresses.', scheme=scheme))
        if not text.lower().startswith(scheme + "://"):
            raise Refused(N_("That is not a complete web address."))
    else:
        host = re.split(r"[/:?#]", text, 1)[0]
        local = host.lower() == "localhost" or re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host)
        if not (local or _DOMAIN.match(host)):
            raise Refused(fmt('"{text}" does not look like a web address.', text=text[:80]))
        text = ("http://" if local else "https://") + text
    try:
        parts = urlsplit(text)
        _ = parts.port  # accessing it validates the port number
    except ValueError:
        raise Refused(N_("That is not a complete web address.")) from None
    if not parts.hostname:
        raise Refused(N_("That is not a complete web address."))
    if parts.username or parts.password:
        raise Refused(N_("Vayke will not open a web address with a user name or password in it."))
    return text


_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".intranet", ".corp")


def is_local_address(host: str) -> bool:
    """Is ``host`` this PC or the local network (a router, a printer, a dev server)? Pure: no DNS.

    Pages there often act on a plain visit (a router's settings, a local app's API), so opening
    one is the user's decision, not a page's."""
    host = (host or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return True
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES) or "." not in host and ":" not in host:
        return True  # a single word is a name on the local network ("router", "nas")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
        if re.fullmatch(r"[0-9a-fx.]+", host) and not _DOMAIN.match(host):
            try:  # browsers read "127.1", "0x7f.1" and "2130706433" as addresses too
                ip = ipaddress.IPv4Address(socket.inet_aton(host))
            except (OSError, ValueError):
                return True  # numbers that are not a clear public address
    if ip is None:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


def _open_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    try:
        url = normalize_url(str(args.get("url") or ""))
    except Refused as exc:
        return Risk("deny", exc.message, "network")
    if _RUNNABLE_URL.search(urlsplit(url).path):
        return Risk("confirm", N_("This address downloads a program or script file."), "install")
    if is_local_address(urlsplit(url).hostname or ""):
        return Risk("confirm", N_("This address is on this PC or your local network (such as a router), so Vayke "
                                  "asks first."), "network")
    return Risk.safe()


def _open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    url = normalize_url(str(args.get("url") or ""))
    _launch(url, marked(N_("the page")))
    host = urlsplit(url).hostname or url
    return SkillResult(True, f"Opened {host} in the default browser.", {"url": url})


_skill(
    "web.open",
    "Open a web page (http or https address, or a bare domain like example.com) in the default browser.",
    {"type": "object", "properties": {
        "url": {"type": "string", "minLength": 1, "maxLength": URL_MAX,
                "description": 'e.g. "https://example.com/page" or "example.com".'}},
     "required": ["url"], "additionalProperties": False},
    _open,
    risk=_open_risk,
    describe=lambda a: f"Open {a.get('url')} in the browser.",
)


# =========================================================================== web.calendar


def _calendar(args: dict, ctx: SkillContext) -> SkillResult:
    from .calendar_event import event_link

    try:
        url, data = event_link(args)
    except ValueError as exc:
        return SkillResult(False, f"{exc} Nothing was opened.")
    if len(url) > URL_MAX:
        raise Refused(N_("That web address is too long."))
    _launch(url, marked(N_("the page")))
    when = f"{data['date']} at {data['start']} ({data['timezone']})"
    if data["action"] == "edit":
        return SkillResult(True, f"Opened Calendar day view. Find the existing event, open Edit, change its "
                           f"START to {when} and preserve its duration. Never create a copy. Nothing saved yet.", data)
    return SkillResult(True, f"Opened an unsaved Google Calendar editor for {when}. Verify date, start time and "
                       "zone before saving. Check the saved event on the calendar before reporting success.", data)


_skill(
    "web.calendar", "Open Google Calendar to create or edit an event.",
    {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["create", "edit"]},
        "date": {"type": "string"}, "start": {"type": "string"},
        "title": {"type": "string", "maxLength": 200},
        "duration": {"type": "integer", "minimum": 1, "maximum": 1440},
        "timezone": {"type": "string"}},
     "required": ["action", "date", "start"], "additionalProperties": False},
    _calendar, describe=lambda a: f"Open Google Calendar for {a.get('date')} at {a.get('start')}.",
)


# =========================================================================== web.search


def search_url(query: str, site: str = "web", domain: str = "", engine: str = DEFAULT_ENGINE) -> tuple[str, str]:
    """(url, where) for a search."""
    query = " ".join((query or "").split())
    if not query:
        raise Refused(N_("Say what to search for."))
    if len(query) > QUERY_MAX:
        raise Refused(N_("That search is too long."))
    if site not in SEARCH_SITES:
        raise Refused(fmt('Vayke cannot search "{site}".', site=site))
    domain = (domain or "").strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
    if domain:
        if not _DOMAIN.match(domain):
            raise Refused(fmt('"{domain}" is not a website name.', domain=domain[:80]))
        query = f"site:{domain} {query}"
        site = "web"
    where, template = SEARCH_SITES[site]
    if site == "web":
        template = ENGINES.get((engine or "").lower(), ENGINES[DEFAULT_ENGINE])
        if domain:
            where = domain
    return template.format(q=quote_plus(query)), where


def _engine(ctx: SkillContext) -> str:
    return str(getattr(ctx.settings, "search_engine", "") or DEFAULT_ENGINE)


def _search(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from vayke.core import private

    if private.local_only():  # a search sends the words to a search engine
        return _fail(private.BLOCKED)
    url, where = search_url(str(args.get("query") or ""), str(args.get("site") or "web"),
                            str(args.get("domain") or ""), _engine(ctx))
    _launch(url, marked(N_("the search")))
    return SkillResult(True, f'Searched {where} for "{args.get("query")}" in the default browser.',
                       {"url": url, "site": args.get("site") or "web"})


_skill(
    "web.search",
    "Search in the default browser: the web, images, news, YouTube, Google Maps, Wikipedia, Amazon, GitHub, Stack "
    "Overflow or Reddit, or the web limited to one website (domain).",
    {"type": "object", "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": QUERY_MAX},
        "site": {"type": "string", "enum": list(SEARCH_SITES), "default": "web"},
        "domain": {"type": "string", "maxLength": 253,
                   "description": 'Only results from this website, e.g. "bbc.co.uk" (uses the web search).'},
    }, "required": ["query"], "additionalProperties": False},
    _search,
    describe=lambda a: f'Search {a.get("domain") or SEARCH_SITES.get(a.get("site") or "web", ("the web",))[0]} '
                       f'for "{a.get("query")}".',
)


# =========================================================================== web.email


def _addresses(value: Any, field: str) -> list[str]:
    if value is None or value == "":
        return []
    items = value if isinstance(value, list) else re.split(r"[;,]", str(value))
    out = []
    for item in items:
        address = str(item).strip()
        if not address:
            continue
        if not _EMAIL.match(address):
            raise Refused(fmt('"{address}" in {field} is not an email address.', address=address[:80], field=field))
        out.append(address)
    return out


def mailto_url(args: dict[str, Any]) -> str:
    to = _addresses(args.get("to"), "to")
    fields = []
    for key in ("cc", "bcc"):
        addresses = _addresses(args.get(key), key)
        if addresses:
            fields.append(f"{key}=" + quote(",".join(addresses), safe="@,"))
    subject = str(args.get("subject") or "")
    body = str(args.get("body") or "")
    if any(c in subject for c in "\r\n"):
        raise Refused(N_("The subject cannot have line breaks."))
    if subject:
        fields.append("subject=" + quote(subject, safe=""))
    if body:
        fields.append("body=" + quote(body.replace("\r\n", "\n").replace("\n", "\r\n"), safe=""))
    url = "mailto:" + quote(",".join(to), safe="@,") + ("?" + "&".join(fields) if fields else "")
    if len(url) > MAILTO_MAX:
        raise Refused(N_("The email is too long to open this way; shorten the text, or use the office skills to draft "
                         "it in Outlook."))
    return url


def _email(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    url = mailto_url(args)
    _launch(url, marked(N_("a new email")))
    to = _addresses(args.get("to"), "to")
    return SkillResult(True, "Opened a new email in the default mail app"
                       + (f" to {', '.join(to)}" if to else "") + "; it is not sent until the user sends it.",
                       {"to": to})


_ADDRESS_LIST = {"type": "array", "items": {"type": "string", "minLength": 3, "maxLength": 254}, "maxItems": 20}

_skill(
    "web.email",
    "Open a new email in the default mail app with to, cc, bcc, subject and body filled in. Never sends it.",
    {"type": "object", "properties": {
        "to": _ADDRESS_LIST,
        "cc": _ADDRESS_LIST,
        "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300},
        "body": {"type": "string", "maxLength": 1500},
    }, "additionalProperties": False},
    _email,
    describe=lambda a: "Open a new email" + (f" to {', '.join(a['to'])}" if a.get("to") else "")
                       + (f' about "{a["subject"]}"' if a.get("subject") else "") + " (not sent).",
)


def _normalize_search(args: dict[str, Any]) -> dict[str, Any]:
    """Models often name the site as a domain ("youtube.com", "www.youtube.com/"): map it to the site key."""
    site = args.get("site")
    if isinstance(site, str):
        key = site.strip().lower().removeprefix("https://").removeprefix("http://").removeprefix("www.")
        key = key.split("/", 1)[0]
        key = {"google": "web", "bing": "web", "google.com": "web", "maps.google.com": "maps", "en.wikipedia.org": "wikipedia",
               "stackoverflow.com": "stackoverflow", "stack overflow": "stackoverflow"}.get(key, key)
        if key not in SEARCH_SITES and "." in key:
            key = key.rsplit(".", 1)[0].rsplit(".", 1)[-1]  # "youtube.com" -> "youtube", "amazon.co" -> "amazon"
        if key in SEARCH_SITES:
            args["site"] = key
        elif "." in site:
            args.pop("site", None)
            args.setdefault("domain", site.strip())  # any other website: search within it
    return args


REGISTRY["web.search"].normalize = _normalize_search  # type: ignore[attr-defined]
