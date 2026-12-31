"""Web pages, searches and new emails in the user's browser and mail app.

Only ``http`` and ``https`` addresses are opened; every other scheme
(``file:``, ``javascript:``, ``ms-settings:``, ...) is refused. A new email is
only opened in the default mail app through ``mailto:`` with the fields filled
in; nothing is ever sent. When Windows has no mail app set for ``mailto:``, no
link is opened at all: Windows would show its "How do you want to open this?"
picker, and choosing in it is the user's call, not Voxling's.

Which browser a page opens in follows ``voxling.skills.browsers``: the one the
user named, else their "Browser for web tasks", else the Windows default; a
site that needs the user's own session asks when that is not clear.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import time
from collections import Counter
from typing import Any, Callable
from urllib.parse import quote, quote_plus, urlsplit

from voxling.core.text import N_, fmt, marked

from . import app_rules, browsers, mail_subject, web_tabs
from .base import REGISTRY, FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.web")

URL_MAX = 2048
MAILTO_MAX = 2000  # some mail apps and ShellExecute cut longer mailto links
QUERY_MAX = 500

# Search pages: {q} is the query, already encoded.
SEARCH_SITES: dict[str, tuple[str, str]] = {
    "web": ("the web", ""),  # the default engine, below
    "images": ("images", "https://www.google.com/search?tbm=isch&q={q}"),
    # A search engine's news results, whose links lead straight to the publishers. (Google News' own links only
    # forward through news.google.com, and a page behind one could not be read: 30 Dec 2026.)
    "news": ("news", "https://www.google.com/search?q={q}&tbm=nws"),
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
NEWS_ENGINES: dict[str, str] = {  # the same engine's news results
    "bing": "https://www.bing.com/news/search?q={q}",
    "duckduckgo": "https://duckduckgo.com/?q={q}&iar=news&ia=news",
}

_RUNNABLE_URL = re.compile(r"\.(?:exe|msi|bat|cmd|ps1|vbs|js|scr|reg|hta|jar|msix|appx|appinstaller)$", re.I)
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$", re.I)
_EMAIL = re.compile(r"^[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\]+$")


def _open_windows(url: str) -> tuple[bool, str]:
    from voxling.win.shell import WindowsShell

    result = WindowsShell(warm_index=False).open(url)
    return result.ok, result.detail


# Tests replace this; it is looked up at call time.
OPENER: Callable[[str], tuple[bool, str]] = _open_windows


class Refused(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class AskBrowser(Exception):
    """Nothing was opened: the user must say which browser (several are installed, none clearly signed in)."""

    def __init__(self, summary: str, error: str, options: list[str]):
        super().__init__(summary)
        self.summary, self.error, self.options = summary, error, options

    def result(self) -> SkillResult:
        return SkillResult(False, self.summary, {"ask_browser": True, "browsers": self.options}, self.error)


def _fail(message: str) -> SkillResult:
    return SkillResult(False, str(message), {}, message)


BROWSER_PARAMS: dict[str, Any] = {
    "browser": {"type": "string", "maxLength": 40,
                "description": 'Only a browser the user named, e.g. "Chrome" or "Edge". Leave it out otherwise.'},
    "remember": {"type": "boolean",
                 "description": "true when the user just told you which browser to use, to keep it for web tasks."},
}


def pick_browser(args: dict[str, Any], ctx: SkillContext, url: str, skill: str) -> browsers.Choice:
    """The browser for ``url`` (raises ``Refused`` or ``AskBrowser``); saves it when the user said which."""
    host = urlsplit(url).hostname or ""
    site = browsers.signed_in_site(host)
    try:
        choice = browsers.choose(ctx.settings, str(args.get("browser") or ""), signed_in=site[1] if site else "")
    except browsers.NotInstalled as exc:
        raise Refused(exc.message) from None
    if choice.how == "ask":
        summary, error = browsers.ask_text(skill, site[0] if site else host, choice.options)
        raise AskBrowser(summary, error, [b.label for b in choice.options])
    if args.get("remember") is True and choice.how == "named" and choice.browser is not None:
        choice.how = "named, " + browsers.remember(ctx.settings, choice.browser)
    return choice


def opened_in(choice: browsers.Choice | None) -> str:
    """" in Brave (the browser the user named)" for a result's summary; never silent about the browser."""
    if choice is None or choice.browser is None:
        return " in the default browser"
    text = f" in {choice.where()}"
    if choice.how.endswith("saved"):
        text += f"; {choice.browser.label} is now saved as the browser for web tasks"
    elif choice.how.endswith("session"):
        text += f"; {choice.browser.label} is used for web tasks until this private conversation ends"
    return text


def _skill(name: str, summary: str, params: dict[str, Any], fn, *, risk=None, describe=None) -> None:
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            result = await asyncio.to_thread(fn, args, ctx)
        except AskBrowser as exc:
            result = exc.result()
        except Refused as exc:
            result = _fail(exc.message)
        except Exception:
            log.exception("skill %s failed", name)
            result = _fail(N_("Something went wrong while opening that."))
        log.info("%s: ok=%s", name, result.ok)
        return result

    register(FunctionSkill(name, summary, params, do, describe, risk))


def stays_here(urls: list[str]) -> None:
    """Raise ``Refused`` for a page that is not on this PC while a private conversation is kept on this PC."""
    from voxling.core import private

    if private.local_only() and not all(private.on_this_pc(u) for u in urls):
        raise Refused(private.BLOCKED)


def _launch(url: str, what: str, choice: browsers.Choice | None = None) -> None:
    if urlsplit(url).scheme in ("http", "https"):
        stays_here([url])
    if choice is not None and choice.browser is not None:
        ok, detail = browsers.launch(choice.browser, url)
    else:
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
            raise Refused(fmt('Voxling only opens web pages (http or https), not "{scheme}:" addresses.', scheme=scheme))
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
        raise Refused(N_("Voxling will not open a web address with a user name or password in it."))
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


MAX_TABS = 20  # pages and new tabs in one call
TABS_WAIT_S = 8.0  # how long the new tabs may take to show in the tab strip
RESUME_S = 30 * 60  # a call for the same pages this soon in the conversation continues the earlier one

# A browser's own page for a new, empty tab (``WindowsShell.open_tabs`` accepts exactly these).
NEW_TAB = {"chrome": "chrome://newtab/", "chromium": "chrome://newtab/", "vivaldi": "chrome://newtab/",
           "msedge": "edge://newtab/", "brave": "brave://newtab/", "firefox": "about:newtab"}


def new_tab_page(browser: browsers.Browser | None) -> str:
    return NEW_TAB.get(browser.key if browser is not None else "", "about:blank")


def tab_arguments(browser: browsers.Browser, links: list[str]) -> list[str]:
    """The one command that opens ``links`` as new tabs: ``chrome.exe url1 url2 ...``. A running browser opens
    them in its window, in order (Chrome, Edge, Brave, Opera, Vivaldi and Firefox all take this form)."""
    return [browser.exe, *links]


def _launch_tabs_windows(browser: browsers.Browser, links: list[str]) -> tuple[bool, str]:
    from voxling.win.shell import WindowsShell

    program, *rest = tab_arguments(browser, links)
    result = WindowsShell(warm_index=False).open_tabs(program, rest)
    return result.ok, result.detail


def _tabs_windows(key: str) -> list[str] | None:
    """The names of every tab in the browser ``key``'s windows (its tab strips, through UI Automation); [] when
    it has no window, None when they cannot be read. Never logged: tab names are page titles."""
    return _strips(key, lambda uia, hwnd: uia.browser_tabs(hwnd))


def _tab_marks_windows(key: str) -> list[web_tabs.Mark] | None:
    """The same tabs by their own marks (window and runtime id), so the ones a job opens can be told from the user's."""
    return _strips(key, lambda uia, hwnd: [(hwnd, i) for i in uia.browser_tab_ids(hwnd) if i])


def _strips(key: str, read: Callable[[Any, int], list[Any]]) -> list[Any] | None:
    try:
        windows = [w for w in browsers.WINDOWS() if str(getattr(w, "app", "") or "").lower() == key]
    except Exception:  # noqa: BLE001
        return None
    if not windows:
        return []
    from voxling.win.uia import UIAElements

    names: list[Any] = []
    try:
        with UIAElements() as uia:
            for w in windows:
                names += read(uia, int(w.hwnd))
    except Exception:  # noqa: BLE001 - a window that does not answer: the count is unknown
        log.debug("could not read the tab strip", exc_info=True)
        return None
    return names


# Tests replace these; they are looked up at call time.
LAUNCH_TABS: Callable[[browsers.Browser, list[str]], tuple[bool, str]] = _launch_tabs_windows
TABS: Callable[[str], list[str] | None] = _tabs_windows
TAB_MARKS: Callable[[str], list[web_tabs.Mark] | None] = _tab_marks_windows
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic


def _links(args: dict[str, Any]) -> list[str]:
    raw: list[str] = []
    if isinstance(args.get("url"), str) and args["url"].strip():
        raw.append(args["url"])
    urls = args.get("urls")
    if isinstance(urls, str):
        urls = [urls]
    if isinstance(urls, list):
        raw += [str(u) for u in urls if str(u or "").strip()]
    return [normalize_url(u) for u in raw]


def _wanted(args: dict[str, Any]) -> tuple[list[str], int]:
    """(the pages to open, how many new empty tabs besides), or raise ``Refused``. ``count`` alone is that many
    new tabs; with pages, it adds empty tabs only beyond them."""
    links = _links(args)
    from voxling.core import guest_field

    if any(guest_field.link_guests(link) for link in links):
        # A calendar link that carries guests (Google Calendar's add=, Outlook's to=, Teams' attendees=) is a form with
        # those guests in it, one press from an invitation, and no guest card was ever shown for them.
        raise Refused(guest_field.LINK)
    count = args.get("count")
    n = count if isinstance(count, int) and not isinstance(count, bool) else 0
    if isinstance(count, str) and count.strip().isdigit():
        n = int(count.strip())
    blank = max(0, n - len(links))
    if not links and blank <= 0:
        raise Refused(N_("Say which web address to open, or how many new tabs."))
    if len(links) + blank > MAX_TABS:
        raise Refused(fmt("Voxling opens at most {n} tabs at a time.", n=MAX_TABS))
    return links, blank


def _open_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    try:
        links, _blank = _wanted(args)
        stays_here(links)
    except Refused as exc:
        return Risk("deny", exc.message, "network")
    if any(_RUNNABLE_URL.search(urlsplit(url).path) for url in links):
        return Risk("confirm", N_("This address downloads a program or script file."), "install")
    if any(is_local_address(urlsplit(url).hostname or "") for url in links):
        return Risk("confirm", N_("This address is on this PC or your local network (such as a router), so Voxling "
                                  "asks first."), "network", permission="local_network")
    return Risk.safe()


def _host(url: str) -> str:
    return (urlsplit(url).hostname or url).removeprefix("www.")


def _what(links: list[str], blank: int) -> str:
    parts = []
    if links:
        hosts = ", ".join(_host(u) for u in links[:8]) + (", ..." if len(links) > 8 else "")
        parts.append(_host(links[0]) if len(links) == 1 else f"{len(links)} pages ({hosts})")
    if blank:
        parts.append(f"{blank} new empty tab{'s' if blank != 1 else ''}")
    return " and ".join(parts)


# Chrome, Edge and Brave add the tab's memory use to its name ("Inbox - Memory usage - 78.1 MB"): not part of it.
_TAB_EXTRA = re.compile(r"\s+-\s+(?:high\s+)?memory usage\b.*$", re.I)


def tab_names(names: list[str] | None) -> list[str] | None:
    return None if names is None else [_TAB_EXTRA.sub("", str(n or "")).strip() for n in names]


def _new_names(after: list[str], before: list[str]) -> list[str]:
    """The tab names in ``after`` that ``before`` did not have (as many times as they are new)."""
    extra = Counter(after) - Counter(before)
    out = []
    for name in after:
        if extra[name] > 0:
            out.append(name)
            extra[name] -= 1
    return out


def _label(url: str) -> str:
    host = _host(url).lower()
    return host.split(".")[-2] if host.count(".") >= 1 else host


def _shows(name: str, url: str, links: list[str]) -> bool:
    """Does a tab name look like this page: its address, or its site's name ("YouTube" for youtube.com) when no
    other page asked for has that name too?"""
    low = (name or "").lower()
    if not low:
        return False
    if _host(url).lower() in low:
        return True
    label = _label(url)
    return len(label) >= 3 and label in low and sum(_label(u) == label for u in links) == 1


def _wait_for_tabs(key: str, before: list[str] | None, want: int) -> list[str] | None:
    """The tab strip once ``want`` more tabs show than ``before`` (or after ``TABS_WAIT_S``); None: unreadable."""
    if not key or before is None:
        return None
    deadline = CLOCK() + TABS_WAIT_S
    after = tab_names(TABS(key))
    while after is not None and len(after) - len(before) < want and CLOCK() < deadline:
        SLEEP(0.4)
        after = tab_names(TABS(key))
    return after


def _clip_names(names: list[str]) -> list[str]:
    return [(n[:60] + "...") if len(n) > 60 else n for n in names[:MAX_TABS]]


def _open_now(links: list[str], blank: int, choice: browsers.Choice) -> None:
    """Start the browser once with every page (a single page: as before), then once per new empty tab: Chrome,
    Edge and Brave open a new-tab page given twice in one command only once (seen on a hidden desktop, Dec 2026)."""
    browser = choice.browser

    def tabs(every: list[str]) -> None:
        assert browser is not None
        ok, detail = LAUNCH_TABS(browser, every)
        if not ok:
            raise Refused(fmt("Could not open {what}: {detail}", what=marked(N_("the pages")),
                              detail=detail or "unknown error"))

    if len(links) == 1:
        _launch(links[0], marked(N_("the page")), choice)
    elif links and browser is not None and browser.exe:
        tabs(links)
    else:  # Windows' default browser through the shell, one page at a time (no new empty tabs this way)
        for url in links:
            _launch(url, marked(N_("the page")), None)
    for i in range(blank):
        if i or links:
            SLEEP(0.15)
        tabs([new_tab_page(browser)])


def _shown(url: str) -> str:
    """Host and path, never the query (for the log and the receipt)."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    return _host(url) + (path[:69] + "…" if len(path) > 70 else path)


def _open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    links, blank = _wanted(args)
    stays_here(links)  # before a browser is chosen or asked about
    if links:
        log.info("web.open: %d page(s): %s%s", len(links), ", ".join(_shown(u) for u in links[:MAX_TABS]),
                 f" and {blank} new tab(s)" if blank else "")
    signed = next((u for u in links if browsers.signed_in_site(urlsplit(u).hostname or "")), "")
    choice = pick_browser(args, ctx, signed or (links[0] if links else ""), "web.open")
    browser = choice.browser
    if blank and (browser is None or not browser.exe):
        raise Refused(N_("Voxling could not tell which program your browser is, so it cannot open new empty tabs. "
                         "Say which browser to use."))
    key = browser.key if browser is not None else browsers.default_key()
    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else None
    mkey = (key, tuple(links), blank)
    earlier = memory.get(mkey) if memory is not None else None
    if (earlier is not None and earlier.get("launched") and args.get("again") is not True
            and CLOCK() - float(earlier.get("when", 0.0)) < RESUME_S):
        return _resume(earlier, links, blank, key, choice, ctx)
    before = tab_names(TABS(key)) if key else None
    if before is not None and key and not before and any(
            str(getattr(w, "app", "") or "").lower() == key for w in _browser_windows()):
        SLEEP(0.4)  # a browser builds its accessibility tree on the first question: ask again
        before = tab_names(TABS(key))
    entry: dict[str, Any] = {"launched": False, "when": CLOCK(), "before": before}
    if memory is not None:
        memory[mkey] = entry
    marks = _marks(key)
    _open_now(links, blank, choice)
    entry["launched"] = True
    result = _checked(links, blank, key, before, choice, entry)
    _note_tabs(entry, ctx, links, key, before, marks, want=len(links) + blank)
    return result


def _marks(key: str) -> list[web_tabs.Mark] | None:
    return TAB_MARKS(key) if key else None


def _note_tabs(entry: dict[str, Any], ctx: SkillContext, links: list[str], key: str, before: list[str] | None,
               marks: list[web_tabs.Mark] | None, *, want: int = 1, kind: str = web_tabs.PAGES) -> None:
    """Keep which tabs ``links`` were opened in: web.read visits those, never the user's own."""
    if links:
        new = web_tabs.new_marks(marks, _marks(key), want) if marks is not None else None
        web_tabs.note(entry, request=ctx.request, kind=kind, urls=links, names_before=before, marks=new,
                      when=time.monotonic())


def _browser_windows() -> list[Any]:
    try:
        return list(browsers.WINDOWS())
    except Exception:  # noqa: BLE001
        return []


def _checked(links: list[str], blank: int, key: str, before: list[str] | None, choice: browsers.Choice,
             entry: dict[str, Any], *, resumed: str = "") -> SkillResult:
    """Read the tab strip back and say what opened: verified when exactly that many new tabs show."""
    want = len(links) + blank
    after = _wait_for_tabs(key, before, want)
    what = _what(links, blank)
    data: dict[str, Any] = {"urls": links} if len(links) > 1 or blank else {"url": links[0]}
    if blank:
        data["new_empty_tabs"] = blank
    if choice.browser is not None:
        data["browser"] = choice.browser.label
    lead = f"{resumed}Opened {what}{opened_in(choice)}"
    if after is None or before is None:
        entry["verified"] = None
        return SkillResult(True, f"{lead}. Voxling could not read the browser's tabs to check them, so say it was "
                           "opened, not that it is showing.", data)
    new = _new_names(after, before)
    grew = len(after) - len(before)
    data.update(tabs_now=len(after), new_tabs=grew, titles=_clip_names(new))
    entry.update(after=after)
    label = choice.browser.label if choice.browser is not None else "the browser"
    if grew >= want:
        entry["verified"] = True
        extra = (f" (also {grew - want} more: the browser restored its earlier tabs as it started)"
                 if grew > want and not before else
                 f" (and {grew - want} more that something else opened)" if grew > want else "")
        return SkillResult(True, f"{lead}. Checked: the tab strip of {label} now shows {len(after)} tabs, {grew} new"
                           f"{extra}.", data, verified=True,
                           seen=f"{grew} new tab{'s' if grew != 1 else ''} in {label} ({len(after)} in all)")
    entry["verified"] = False
    shown = [u for u in links if any(_shows(n, u, links) for n in new)]
    missing = [u for u in links if u not in shown]
    data["not_seen"] = missing[:MAX_TABS]
    return SkillResult(
        True, f"{lead}, but only {max(grew, 0)} of {want} new tabs showed in the tab strip of {label} after "
        f"{int(TABS_WAIT_S)} s. Do not say they are all open. Calling web.open again with the same arguments opens only "
        "the ones still missing.", data, verified=False,
        seen=f"{max(grew, 0)} of {want} new tabs in {label}")


def _resume(earlier: dict[str, Any], links: list[str], blank: int, key: str,
            choice: browsers.Choice, ctx: SkillContext) -> SkillResult:
    """The same pages were already opened in this conversation (20 Dec: a stopped "open 5 tabs" and then
    "continue" gave 7). Open only what is not showing; when the tabs cannot be read, open nothing and say so."""
    before = earlier.get("before")
    now = tab_names(TABS(key)) if key else None
    want = len(links) + blank
    if earlier.get("tab_urls"):  # they are this request's tabs too
        earlier.update(tab_request=ctx.request, tab_when=time.monotonic())
    what = _what(links, blank)
    if before is None or now is None:
        return SkillResult(True, f"Not opened again: {what} {'was' if want == 1 else 'were'} already opened in this "
                           "conversation; Voxling could not read the browser's tabs to check them. Call web.open "
                           "with again: true only if the user wants a second copy.",
                           {"already_opened": True, "urls": links})
    new = _new_names(now, before)
    have = len(now) - len(before)
    if have >= want:
        earlier["verified"] = True
        return SkillResult(True, f"Not opened again: {what} {'was' if want == 1 else 'were'} already opened in this "
                           f"conversation and the tab strip shows them ({len(now)} tabs, {have} new since). Nothing "
                           "is missing. Call web.open with again: true only if the user wants a second copy.",
                           {"already_opened": True, "urls": links, "tabs_now": len(now),
                            "titles": _clip_names(new)}, verified=True, seen=f"{have} new tabs still open")
    missing = max(0, want - max(have, 0))
    open_blank = min(blank, missing)
    unseen = [u for u in links if not any(_shows(n, u, links) for n in new)]
    rest = unseen[-(missing - open_blank):] if missing - open_blank > 0 else []
    if not rest and not open_blank:  # every page still shows by name (some other tab was closed since)
        return SkillResult(True, f"Not opened again: {what} {'was' if want == 1 else 'were'} already opened in this "
                           "conversation and each still shows in the tab strip by name. Call web.open with again: "
                           "true only if the user wants a second copy.",
                           {"already_opened": True, "urls": links, "tabs_now": len(now), "titles": _clip_names(new)},
                           verified=True, seen="the pages still show in the tab strip")
    entry: dict[str, Any] = {"launched": False, "when": CLOCK(), "before": now}
    marks = _marks(key)
    _open_now(rest, open_blank, choice)
    entry["launched"] = True
    earlier.update(when=CLOCK())
    done = want - len(rest) - open_blank
    result = _checked(rest, open_blank, key, now, choice, entry,
                      resumed=f"Continued: {done} of {want} were already open, so only the rest was opened. ")
    _note_tabs(earlier, ctx, rest, key, before, marks, want=len(rest) + open_blank)
    return result


_skill(
    "web.open",
    "Open web pages or new empty tabs as new tabs in one go, and check the browser's tab strip: url for one page, "
    "urls for several, count for new empty tabs. In the browser the user named, else their browser for web tasks, "
    "else the Windows default. A repeat for the same pages opens only what is missing.",
    {"type": "object", "properties": {
        "url": {"type": "string", "minLength": 1, "maxLength": URL_MAX,
                "description": 'e.g. "https://example.com/page" or "example.com".'},
        "urls": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": URL_MAX},
                 "maxItems": MAX_TABS, "description": "Several pages, each in its own new tab."},
        "count": {"type": "integer", "minimum": 1, "maximum": MAX_TABS,
                  "description": "How many new empty tabs (\"open 5 tabs\")."},
        **BROWSER_PARAMS,
        "again": {"type": "boolean", "description": "true only when the user wants pages opened again that "
                                                    "this conversation already opened."}},
     "additionalProperties": False},
    _open,
    risk=_open_risk,
    describe=lambda a: _describe_open(a),
)


def _describe_open(a: dict[str, Any]) -> str:
    urls = [u for u in (a.get("urls") or []) if isinstance(u, str)] if isinstance(a.get("urls"), list) else []
    if a.get("url") and not urls and not a.get("count"):
        return f"Open {a.get('url')} in the browser."
    pages = len(urls) + (1 if a.get("url") else 0)
    if pages:
        every = ([str(a["url"])] if isinstance(a.get("url"), str) and a.get("url") else []) + urls
        shown = ", ".join(_shown(u if "://" in u else f"https://{u}") for u in every[:6])
        return f"Open {pages} page{'s' if pages != 1 else ''} in new browser tabs: {shown}{', ...' if pages > 6 else ''}."
    return f"Open {a.get('count')} new browser tabs."

# =========================================================================== web.calendar


GOOGLE_NOT_NAMED = N_("Voxling opens Google Calendar only when you name it or have it in front.")
GOOGLE_KEY = ("web.calendar",)  # in SkillContext.opened_tabs: this conversation opened a Google Calendar event


def _calendar(args: dict, ctx: SkillContext) -> SkillResult:
    from . import events
    from .calendar_event import event_link

    # Google Calendar only when the user named Google or Gmail, or has it in front: on 21 Dec it opened while the
    # Teams calendar was in front and the user had asked for "this calendar you see in front of you".
    try:
        front = events._front_calendar(events.FRONT())[0]
    except Exception:  # noqa: BLE001 - no window information
        front = ""
    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else {}
    ours = args.get("action") == "edit" and bool(memory.get(GOOGLE_KEY))  # fixing the event it opened earlier
    if front != "google" and not ours and not events.names_google(getattr(ctx, "request", "") or ""):
        other = f" The calendar in front is {events.LABELS.get(front, front)}." if front else ""
        return SkillResult(False, "Not opened: the user did not name Google Calendar or Gmail and it is not in front."
                           f"{other} For a new event use office.calendar_event (it uses the calendar in front or the "
                           "one named); otherwise ask the user which calendar.", {"reason": "google_not_named"},
                           error=GOOGLE_NOT_NAMED)
    try:
        url, data = event_link(args)
    except ValueError as exc:
        return SkillResult(False, f"{exc} Nothing was opened.")
    if len(url) > URL_MAX:
        raise Refused(N_("That web address is too long."))
    stays_here([url])  # the event's title and time are in the address
    choice = pick_browser(args, ctx, url, "web.calendar")
    _launch(url, marked(N_("the page")), choice)
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs[GOOGLE_KEY] = True
    when = f"{data['date']} at {data['start']} ({data['timezone']})"
    if choice.browser is not None:
        data = {**data, "browser": choice.browser.label}
    if data["action"] == "edit":
        return SkillResult(True, f"Opened Calendar day view{opened_in(choice)}. Find the existing event, open Edit, change its "
                           f"START to {when} and preserve its duration. Never create a copy. Nothing saved yet.", data)
    return SkillResult(True, f"Opened an unsaved Google Calendar editor for {when}{opened_in(choice)}. Verify date, start time and "
                       "zone before saving. Check the saved event on the calendar before reporting success.", data)


_skill(
    "web.calendar", "Open Google Calendar to create or edit an event.",
    {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["create", "edit"]},
        "date": {"type": "string"}, "start": {"type": "string"},
        "title": {"type": "string", "maxLength": 200},
        "duration": {"type": "integer", "minimum": 1, "maximum": 1440},
        "timezone": {"type": "string"}, **BROWSER_PARAMS},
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
        raise Refused(fmt('Voxling cannot search "{site}".', site=site))
    domain = (domain or "").strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
    if domain:
        if not _DOMAIN.match(domain):
            raise Refused(fmt('"{domain}" is not a website name.', domain=domain[:80]))
        query = f"site:{domain} {query}"
        site = "web"
    where, template = SEARCH_SITES[site]
    if site == "news":
        template = NEWS_ENGINES.get((engine or "").lower(), template)
    if site == "web":
        template = ENGINES.get((engine or "").lower(), ENGINES[DEFAULT_ENGINE])
        if domain:
            where = domain
    return template.format(q=quote_plus(query)), where


def _engine(ctx: SkillContext) -> str:
    return str(getattr(ctx.settings, "search_engine", "") or DEFAULT_ENGINE)


NO_RESULTS_TO_OPEN = N_("Voxling searched, but could not read the results to open the best one.")  # tr: why a step did not work


def _results_line(results: list[dict[str, Any]]) -> str:
    return " ".join(f'{r["n"]}. "{r["title"][:90]}" ({r["host"]})' for r in results)


SCROLL_WAIT_S = 6.0  # a page just opened: how long it may take to show before it is scrolled


def _opened_page(choice: browsers.Choice | None, page: dict[str, Any], *, how: str, data: dict[str, Any],
                 args: dict[str, Any], ctx: SkillContext, extra: str = "", seen: bool = False) -> SkillResult:
    """The result of a search that opened its best match (``page``); ``seen``: the browser showed it. With
    ``section`` in ``args`` that part of the page is read too (and scrolled to with ``scroll``)."""
    from . import web_read

    data.update(opened={"title": page["title"], "url": page["url"]}, url=page["url"])
    head = f'{how} "{page["title"]}" ({page["url"]}){opened_in(choice)}.{extra}'
    verified, saw = (True, "the browser shows the page") if seen else (None, "")
    wanted = " ".join(str(args.get("section") or "").split())[:120]
    if not wanted:
        return SkillResult(True, head + " If the user also asked what it says, call web.read now, in this same turn: "
                           "urls [this address], and section (the heading's words) with scroll true when they asked "
                           "to scroll there. Answer only from what it returns.", data, verified=verified, seen=saw)
    read = web_read.read_section(page["url"], wanted, scroll=args.get("scroll") is True, wait_s=SCROLL_WAIT_S, ctx=ctx)
    data["page"] = {k: v for k, v in read.items() if k in ("title", "url", "section", "text", "via", "why",
                                                          "sections", "scrolled", "not_scrolled")}
    if read.get("text"):
        tail = f' Its section "{read["section"]}" is in data.page.text: answer from it, never from memory.'
        if "scrolled" in read:
            tail += (f' The browser tab now shows that heading.' if read["scrolled"] else
                     f" The browser was not scrolled there ({read.get('not_scrolled')}): say so.")
        return SkillResult(True, head + tail, data, verified=verified, seen=saw)
    if read.get("sections"):
        tail = (f' It has no section about "{wanted}"; its sections: ' + "; ".join(read["sections"][:25])
                + ". Call web.read with urls [this address] and section set to the one the user means, or tell the "
                "user it is not there; never answer from memory.")
    else:
        tail = (f" Its text could not be read ({read.get('why') or 'unknown'}): call web.read with urls [this address]"
                ", or tell the user; never answer from memory.")
    return SkillResult(True, head + tail, data, verified=verified, seen=saw)


MARK_WAIT_S = 3.0  # how long the tab a search opens may take to show in the tab strip


def _launch_noted(url: str, what: str, choice: browsers.Choice | None, ctx: SkillContext, *,
                  kind: str = web_tabs.PAGES) -> None:
    """``_launch``, keeping which tab the page opened in (``_note_tabs``)."""
    key = choice.browser.key if choice is not None and choice.browser is not None else browsers.default_key()
    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else None
    before = tab_names(TABS(key)) if key and memory is not None else None
    marks = _marks(key) if memory is not None else None
    _launch(url, what, choice)
    if memory is None:
        return
    deadline = time.monotonic() + MARK_WAIT_S
    while marks is not None and len(_marks(key) or marks) <= len(marks) and time.monotonic() < deadline:
        SLEEP(0.2)
    entry: dict[str, Any] = {}
    _note_tabs(entry, ctx, [url], key, before, marks, kind=kind)
    memory[("web.search", url)] = entry


def _search(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from voxling.core import private

    from . import web_results

    if private.local_only():  # a search sends the words to a search engine
        return _fail(private.BLOCKED)
    query = " ".join(str(args.get("query") or "").split())
    site, domain = str(args.get("site") or "web"), str(args.get("domain") or "")
    url, where = search_url(query, site, domain, _engine(ctx))
    choice = pick_browser(args, ctx, url, "web.search")
    want_open = args.get("open") in ("first", "latest") or bool(args.get("nth"))
    # "the latest ..." in the search's own words is the same wish: the newest by date, not the engine's first.
    from . import web_page

    asked_latest = [w for w in query.split() if web_page.fold(w).strip(".,:;!?") in web_page._LATEST]
    latest = args.get("open") == "latest" or (want_open and not args.get("nth") and bool(asked_latest))
    nth = int(args.get("nth") or 1)
    data: dict[str, Any] = {"url": url, "site": site}
    if want_open and site == "youtube" and not domain:
        done = _youtube_open(args, ctx, query, choice, data, latest=latest, nth=nth)
        if done is not None:
            return done
    if want_open and site == "wikipedia" and not domain:
        lang = web_results.wikipedia_lang(query)
        article = web_results.ARTICLE(query, lang)
        if article.url:
            _launch_noted(article.url, marked(N_("the page")), choice, ctx)
            page = {"n": 1, "title": article.title, "url": article.url, "host": urlsplit(article.url).hostname}
            data.update(results=[page], source="wikipedia")
            note = (" It is a list of pages with that name: ask the user which one they mean, or read it."
                    if article.disambiguation else "")
            if article.disambiguation:
                data["disambiguation"] = True
            return _opened_page(choice, page, how="Wikipedia has the page; opened", data=data, extra=note,
                                args=args, ctx=ctx)
        url = url.replace("://en.wikipedia.org/", f"://{lang}.wikipedia.org/")  # its search opens an exact title
        data["url"] = url
        if article.missing:
            data["no_page_named"] = query
    _launch_noted(url, marked(N_("the search")), choice, ctx, kind=web_tabs.RESULTS)
    app = choice.browser.key if choice is not None and choice.browser is not None else ""
    only = domain.strip().lower().removeprefix("https://").removeprefix("http://").strip("/").removeprefix("www.")
    found = web_results.READ(url, site, only, app)
    shown = [r for r in found.results if r.get("kind") in (None, "video")] if site == "youtube" else found.results
    shown = [{**r, "n": i + 1} for i, r in enumerate(shown[:web_results.MAX_RESULTS])]
    data.update(results=shown, source=found.source or "none")
    if shown:
        from . import web_go

        web_go.note_candidates(ctx, shown, "web.search")
    searched = f'Searched {where} for "{query}"{opened_in(choice)}.'
    if found.went_to_page:
        return _opened_page(choice, found.results[0], data=data, seen=True, args=args, ctx=ctx,
                            how=f'Searched {where} for "{query}"; Wikipedia went straight to the page')
    if not found.results:
        data["results_read"] = False
        tell = (f" Voxling could not read its results: {found.why}. Never make up an address: look at the "
                "screen for them, or tell the user.")
        if want_open:
            return SkillResult(False, searched + tell + " Nothing else was opened.", data, NO_RESULTS_TO_OPEN)
        return SkillResult(True, searched + tell, data)
    if want_open:
        # Never a program or script download: web.open asks first for those, so this never opens one by itself.
        from . import web_go

        pages = [r for r in found.results if not _RUNNABLE_URL.search(urlsplit(r["url"]).path)]
        pick, why = web_results.choose_result(pages, query, site=site, nth=nth, latest=latest,
                                              said=" . ".join(_all_said(ctx)))
        if pick is None:
            if pages or not found.results:
                return SkillResult(False, f"{searched} Nothing was opened: {why}. Tell the user what it shows "
                                   f"({_results_line(shown)}) and ask.", data, NO_RESULTS_TO_OPEN)
            return SkillResult(False, f"{searched} Its top results are program downloads, so none was opened: tell "
                               f"the user what they are ({_results_line(found.results)}) and ask.", data,
                               NO_RESULTS_TO_OPEN)
        number = next((r["n"] for r in shown if r["url"] == pick["url"]), pick["n"])
        opened = web_go.open_checked(pick["url"], choice, ctx)
        data.update(why=why, checked=opened["ok"])
        if pick.get("kind") == "video":
            web_go.note_video(ctx, pick["url"], pick["title"])
        dated = f' It is dated "{pick["when"]}".' if pick.get("when") else ""
        if opened["ok"] is False:
            data.update(opened={"title": pick["title"], "url": pick["url"]})
            return SkillResult(False, f'{searched} Opened result {number}, "{pick["title"]}" ({pick["url"]}), but the '
                               "browser's tab in front shows another page, also after opening it a second time. Say "
                               "so; do not say it is open.", data, N_("Voxling opened it, but the browser shows another page."),
                               verified=False, seen="the tab in front shows another address")
        return _opened_page(choice, pick, data=data, args=args, ctx=ctx, seen=opened["ok"] is True, extra=dated + (
            web_go.summary_next(ctx) if pick.get("kind") == "video" else ""),
                            how=f'Searched {where} for "{query}" and opened result {number} in a new tab ({why}):')
    return SkillResult(True, f"{searched} Top results, in order (data.results has their addresses): "
                       f"{_results_line(shown)}. To open one, call web.open with its url from data.results; "
                       "to read it, web.read. Never another address.", data, verified=True,
                       seen="the results were read from the results page")


def _said_now(ctx: SkillContext | None) -> str:
    """The user's own words for what is asked now, "" when not known."""
    lines = [x for x in (getattr(ctx, "lines", ()) or ()) if str(x).strip()]
    return " ".join(str(lines[-1] if lines else getattr(ctx, "request", "") or "").split())


def _all_said(ctx: SkillContext | None) -> list[str]:
    """What the user said for this request, line by line; [] when not known."""
    lines = [str(x) for x in (getattr(ctx, "lines", ()) or ()) if str(x).strip()]
    whole = str(getattr(ctx, "request", "") or "").strip()
    return lines or ([whole] if whole else [])


def _says_first(request: str) -> bool:
    """Did the user say "the first video": the first one, whatever kind it is?"""
    from . import web_page

    return any(web_page._ORDINALS.get(w.strip(".,:;!?")) == 1 for w in web_page.fold(request).split())


def _youtube_open(args: dict[str, Any], ctx: SkillContext, query: str, choice: browsers.Choice | None,
                  data: dict[str, Any], *, latest: bool, nth: int) -> SkillResult | None:
    """Search YouTube and open the video asked for, in one go and one tab: the results are read from YouTube's own
    data (no advert, short, channel or playlist can be taken for a video, and each video's age is known) before
    anything is opened. None when YouTube does not hand its data out: the results page is then opened and read in
    the browser."""
    from . import web_go, web_page, youtube, youtube_kind

    started = time.perf_counter()
    if latest:  # the word "latest" is not something to search for
        query = " ".join(w for w in query.split() if web_page.fold(w).strip(".,:;!?") not in web_page._LATEST) or query
    # The kind of video asked for ("interview") decides the pick: this week's news about a person is not one (31 Dec 2026).
    request = _said_now(ctx)
    lines = _all_said(ctx)
    ask = youtube_kind.ask_of(query, request if latest else "", " . ".join(lines))
    if ask.from_request and ask.kind is not None:
        query = f"{query} {ask.kind.noun}"
        ask = youtube_kind.ask_of(query) or ask
    if not latest and not youtube_kind.asked_plainly(lines, ask.kind):
        ask = youtube_kind.Ask()  # "play Talk by ...", "play Trailer Park Boys": a name, so the first result, as asked
    judge = youtube_kind.Judge(ask, request, ctx if latest else None) if ask else None
    found = youtube.latest(query, judge=judge) if latest else youtube.results(query)
    videos = youtube._usable(found.cards)
    if not videos:
        log.info("web.search: YouTube's data gave no videos (%s); reading the results in the browser", found.why or "none")
        return None
    passed: dict[str, int] = {}
    for card in found.cards:
        label = "advert" if card.ad else {web_page.SHORT: "short", web_page.CHANNEL: "channel",
                                          web_page.PLAYLIST: "playlist"}.get(card.kind, "")
        if label:
            passed[label] = passed.get(label, 0) + 1
    skipped = ", ".join(f"{n} {what}{'s' if n != 1 else ''}" for what, n in passed.items())
    listed = [{**c.facts(i + 1), "host": "youtube.com"} for i, c in enumerate(videos[:web_results_max()])]
    data.update(results=listed, source="youtube", url=found.url, passed_over=skipped)
    if found.window:
        data["uploaded"] = found.window
    web_go.note_candidates(ctx, listed, "web.search")
    by_kind = False
    if latest:
        pick, why = youtube.newest(found.cards, query, judge)
        by_kind = judge is not None
        if by_kind and pick is not None:
            found.window = youtube.window_of(pick)
            data.pop("uploaded", None)
            if found.window:
                data["uploaded"] = found.window
        elif found.window:
            why += f", among the videos uploaded {found.window}"
    elif judge is not None and nth == 1 and not _says_first(request):
        # "Open an interview with ...": the first of that kind in YouTube's order; "the first video" stays the first.
        judge.add(videos[:youtube.LATEST_POOL])
        pick, by_kind = next((c for c in judge.ranked(newest=False)), videos[0]), True
        if judge.final(pick) >= youtube_kind.LIKELY:
            why = judge.why(pick, newest=False)
        else:  # none that shows it is one: YouTube's own first result
            pick = videos[0]
            why = (f"the first video in YouTube's results; its title does not show that it is the {ask.kind.noun} asked for, "
                   "so say only what it is")
    else:
        index = nth - 1 if nth > 0 else len(videos) + nth
        if not 0 <= index < len(videos):
            return SkillResult(False, f'Searched YouTube for "{query}": it lists only {len(videos)} videos, so there '
                               f"is no number {abs(nth)}. Nothing was opened. They are: {_results_line(listed)}.", data,
                               NO_RESULTS_TO_OPEN)
        pick = videos[index]
        why = "the first video in YouTube's results" if index == 0 else f"video number {index + 1} in YouTube's results"
    if pick is None:
        return None
    read_s = time.perf_counter() - started
    facts = youtube.facts(web_page.video_id(pick.url))
    facts_s = time.perf_counter() - started - read_s
    title = facts.title or pick.text
    opened = web_go.open_checked(pick.url, choice, ctx)
    web_go.note_video(ctx, pick.url, title, {**facts.as_data(), "trouble": facts.trouble()})
    data.update(opened={"title": title, "url": pick.url}, url=pick.url, why=why, checked=opened["ok"],
                video={**pick.facts(), **facts.as_data()})
    is_one = True
    if by_kind and judge is not None and ask.kind is not None:
        is_one = judge.final(pick) >= youtube_kind.LIKELY
        data["asked_kind"] = ask.kind.noun
        data["is_that_kind"] = is_one or (None if judge.final(pick) == youtube_kind.MAYBE else False)  # None: cannot be told
    log.info("web.search: YouTube: results %.2f s (%s), video facts %.2f s, opened and checked (%s) %.2f s",
             read_s, ", ".join(found.tried) or "all time", facts_s, opened["ok"], opened["took_s"])
    when = (f" It was published on {facts.published}" + (f' ("{pick.when}")' if pick.when else "") + "."
            if facts.published else (f' YouTube dates it "{pick.when}".' if pick.when else ""))
    by = f" by {facts.channel or pick.extra.get('channel')}" if (facts.channel or pick.extra.get("channel")) else ""
    head = (f'Searched YouTube for "{query}" and opened "{title[:100]}"{by} ({pick.url}) in a new tab'
            f"{opened_in(choice)}: {why}.{when}" + (f" Passed over: {skipped}." if skipped else ""))
    if by_kind and is_one and latest and ask.kind is not None and found.window != "this week":
        head += f' Say how old it is ("the newest {ask.kind.noun} I found is from ...").'
    if opened["ok"] is False:
        return SkillResult(False, head + " But the browser's tab in front shows another page, also after opening it a "
                           "second time. Say so; do not say it is open.", data,
                           N_("Voxling opened it, but the browser shows another page."), verified=False,
                           seen="the tab in front shows another address")
    trouble = facts.trouble()
    tail = (f" It can be played in the browser, but it cannot be summarised: {trouble}. Say so if a summary was asked."
            if trouble else web_go.summary_next(ctx))
    if opened["ok"] is None:
        return SkillResult(True, head + " Voxling could not read the browser's address to check it." + tail, data)
    return SkillResult(True, head + " The browser's tab shows the video." + tail, data, verified=True,
                       seen="the tab in front shows the video chosen")


def web_results_max() -> int:
    from . import web_results

    return web_results.MAX_RESULTS


_skill(
    "web.search",
    "Search and list the top results (title, address) in the user's browser; open \"first\" or \"latest\" also "
    "opens that result in the same call (\"the latest video of X on YouTube\", \"open the Wikipedia page for X\"): "
    "never an advert, on YouTube never a short or a channel, and the tab is checked. The web, images, news, YouTube, "
    "Google Maps, Wikipedia, Amazon, GitHub, Stack Overflow or Reddit, or the web limited to one website (domain).",
    {"type": "object", "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": QUERY_MAX,
                  "description": 'Only what to find: no "latest", "first" or "video" (open says those).'},
        "open": {"type": "string", "enum": ["first", "latest"],
                 "description": "first: also open the best result. latest: the newest by date. Returns its address "
                                "and date."},
        "nth": {"type": "integer", "minimum": 1, "maximum": 20, "description": "Open this result instead (3 = third)."},
        "section": {"type": "string", "maxLength": 120,
                    "description": 'With open: also read this part of the page, by its heading\'s words ("fall").'},
        "scroll": {"type": "boolean", "description": "With section: true only when the user asked to scroll there or "
                                                     "see it."},
        "site": {"type": "string", "enum": list(SEARCH_SITES), "default": "web"},
        "domain": {"type": "string", "maxLength": 253,
                   "description": 'Only results from this website, e.g. "bbc.co.uk" (uses the web search).'},
        **BROWSER_PARAMS,
    }, "required": ["query"], "additionalProperties": False},
    _search,
    describe=lambda a: f'Search {a.get("domain") or SEARCH_SITES.get(a.get("site") or "web", ("the web",))[0]} '
                       f'for "{a.get("query")}"' + (" and open the newest result" if a.get("open") == "latest" else
                                                    f" and open result {a.get('nth')}" if a.get("nth") else
                                                    " and open the best result" if a.get("open") else "")
                       + (f' (its section "{str(a.get("section"))[:60]}")' if a.get("section") else "") + ".",
)
REGISTRY["web.search"].timeout_s = 45.0  # type: ignore[attr-defined] - the results show, the page opens and is read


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


def _mailto_fits(args: dict[str, Any]) -> bool:
    try:
        return bool(mailto_url(args))
    except Refused:
        return False


NO_MAIL_APP = N_("Windows has no email app set for new emails, so Voxling opened nothing. Say which to use: Gmail or "
                 "Outlook on the web in your browser, or Outlook on this PC.")


def _has_mail_app() -> bool:
    """Is a mail app set for ``mailto:``? When Windows cannot say, the link is opened as before."""
    try:
        return bool(browsers.MAIL_HANDLER())
    except Exception:  # noqa: BLE001
        return True


def _email(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    given = mail_subject.missing(args, ctx)
    subject = given or str(args.get("subject") or "")
    if subject and (given or not mail_subject.from_user(subject, ctx)) and not any(c in subject for c in "\r\n"):
        # A link holds little: a subject the user did not say never makes the email too long to open.
        subject = mail_subject.fitting(subject, lambda s: _mailto_fits({**args, "subject": s}))
        args, given = {**args, "subject": subject}, subject if given else ""
    url = mailto_url(args)
    if not _has_mail_app():
        # Windows would show "How do you want to open this?": choosing an app there is the user's decision.
        return SkillResult(False, "Nothing was opened: Windows has no mail app set for new emails, so it would ask "
                           "which app to use. Never choose one in that picker. Ask the user which they mean: "
                           "web.mail_draft (Gmail or Outlook on the web) or office.outlook_draft (Outlook on this PC).",
                           {"mail_app": False}, NO_MAIL_APP)
    _launch(url, marked(N_("a new email")))
    to = _addresses(args.get("to"), "to")
    return SkillResult(True, "Opened a new email in the default mail app"
                       + (f" to {', '.join(to)}" if to else "") + "; it is not sent until the user sends it."
                       + (f' No subject was given, so Voxling took one from the text: "{given}".' if given else ""),
                       {"to": to})


_ADDRESS_LIST = {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 254}, "maxItems": 20}
# Who it is for: an address, or a name as it was said, which ``recipients`` looks up in the user's people list.
_TO_LIST = {**_ADDRESS_LIST, "description": "Addresses, or names as the user said them (\"Sara\"): Voxling takes a name's address from the user's people list. Never an address you made up."}

_skill(
    "web.email",
    "Open a new email in the default mail app with to, cc, bcc, subject and body filled in. Never sends it.",
    {"type": "object", "properties": {
        "to": _TO_LIST,
        "cc": _ADDRESS_LIST,
        "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300, "description": mail_subject.FIELD},
        "body": {"type": "string", "maxLength": 1500},
    }, "additionalProperties": False},
    _email,
    describe=lambda a: "Open a new email" + (f" to {', '.join(a['to'])}" if a.get("to") else "")
                       + (f' about "{a["subject"]}"' if a.get("subject") else "") + " (not sent).",
)


_OPEN_WORDS = ("first", "best", "top", "1", "true", "yes", "open")
_WIKI_WORDS = re.compile(r"\b(?:on |in |from )?(?:the )?(?:wikipedia|wiki)(?: (?:page|article|entry))?\b", re.I)


def _normalize_search(args: dict[str, Any]) -> dict[str, Any]:
    """Models often name the site as a domain ("youtube.com", "www.youtube.com/"): map it to the site key. ``open``
    given as true, 1 or "best" is "first"; "X Wikipedia" with open is a Wikipedia search for X."""
    if args.get("section") and args.get("open") is None:
        args["open"] = "first"  # a part of the page to read: the page must be opened
    for alias in ("which", "pick", "result", "position", "index", "number"):  # other names for the result to open
        if alias in args and "open" not in args and "nth" not in args:
            args["open"] = args.pop(alias)
        args.pop(alias, None)
    if isinstance(args.get("nth"), str):
        args["open"] = args.pop("nth") if "open" not in args else args.get("open")
        args.pop("nth", None) if isinstance(args.get("nth"), str) else None
    newest = [args.pop(k, None) for k in ("latest", "newest", "most_recent")]
    if any(v is True or str(v).strip().lower() in ("true", "yes", "1") for v in newest if v is not None):
        args["open"] = "latest"
    want = args.get("open")
    if want is not None:
        word = str(want).strip().lower()
        if want is True or word in _OPEN_WORDS:
            args["open"] = "first"
        elif want is False or word in ("", "false", "no", "none", "0"):
            args.pop("open")
        elif word != "latest":
            from . import web_page

            meant = web_page.parse_which(want)  # "latest", "newest", "آخر", "third", 3
            if meant.latest:
                args["open"] = "latest"
            elif meant.nth > 0:
                args["open"] = "first"
                if meant.nth > 1:
                    args.setdefault("nth", min(20, meant.nth))
            else:
                args["open"] = "first"
    if isinstance(args.get("nth"), float):
        args["nth"] = int(args["nth"])
    if args.get("nth") and "open" not in args:
        args["open"] = "first"
    if isinstance(args.get("nth"), int) and args["nth"] <= 1:
        args.pop("nth")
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
    query = args.get("query")
    if args.get("open") == "first" and args.get("site", "web") == "web" and not args.get("domain") \
            and isinstance(query, str) and _WIKI_WORDS.search(query):
        rest = " ".join(_WIKI_WORDS.sub(" ", query).split()).strip(" ,.-")
        if rest:
            args["site"], args["query"] = "wikipedia", rest
    return args


REGISTRY["web.search"].normalize = _normalize_search  # type: ignore[attr-defined]


# The user's rules (Settings > Apps) are for the browser that will open the page, not for the words of the call.
app_rules.judge_by("web.open", lambda args, ctx: app_rules.opens_in(args, ctx, next(
    (h for h in (urlsplit(u).hostname or "" for u in _links(args)) if browsers.signed_in_site(h)), "")))
app_rules.judge_by("web.calendar", lambda args, ctx: app_rules.opens_in(args, ctx, "calendar.google.com"))
app_rules.judge_by("web.search", app_rules.opens_in)
app_rules.judge_by("web.email", lambda args, ctx: app_rules.programs_of(None, ("uri", "mailto:", "")))

from . import recipients  # noqa: E402 - after the skill it serves is registered

recipients.serve("web.email")  # "email Sara": her address from the user's people list
