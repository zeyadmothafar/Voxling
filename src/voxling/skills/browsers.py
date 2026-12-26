"""The user's web browsers: which are installed, which is the Windows default, and which one a web job uses.

The rule, which the web skills follow and never bend:

1. The browser the user named ("open Gmail in Chrome").
2. Otherwise the one saved as Settings > General > "Browser for web tasks" (``Settings.web_browser``).
3. Otherwise the Windows default browser.

A job that needs the user's signed-in session (Gmail, Outlook on the web, Google Calendar, Drive) does
not go to the default browser on trust when several are installed: a browser window already showing
that site settles it; when none does, the skill opens nothing and the model asks the user once, offering
the installed browsers. The answer is saved as "Browser for web tasks" (in a private conversation it
lasts only until that conversation ends, and is never written). Voxling never switches browsers on its own.

Installed browsers come from ``SOFTWARE\\Clients\\StartMenuInternet`` (the list Windows itself offers),
the default from the ``https`` URL association's ``UserChoice``. Every Windows call goes through a
module-level hook that tests replace: no test reads the real registry, starts a browser or saves the
real settings file.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from voxling.core.text import N_, fmt, marked

log = logging.getLogger("voxling.skills.browsers")


@dataclass(frozen=True)
class Browser:
    key: str  # "chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "chromium", or the program's own name
    label: str  # what people call it: "Google Chrome"
    exe: str = ""  # the full path of its program ("" for a stand-in)


# key -> (label, names people say, ProgId prefixes of its URL association)
KNOWN: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "chrome": ("Google Chrome", ("chrome", "google chrome", "google", "كروم", "جوجل كروم", "غوغل كروم"),
               ("ChromeHTML",)),
    "msedge": ("Microsoft Edge", ("edge", "microsoft edge", "msedge", "ايدج", "إيدج", "مايكروسوفت ايدج"),
               ("MSEdgeHTM", "MSEdgeBHTML", "MSEdgeDHTML", "MSEdgeSHTML")),
    "brave": ("Brave", ("brave", "brave browser", "بريف", "بريڤ"), ("BraveHTML", "BraveBHTML", "BraveDHTML",
                                                                     "BraveSSHTM")),
    "firefox": ("Firefox", ("firefox", "mozilla firefox", "mozilla", "فايرفوكس", "فاير فوكس", "فيرفوكس"),
                ("FirefoxURL", "FirefoxHTML")),
    "opera": ("Opera", ("opera", "opera gx", "اوبرا", "أوبرا"), ("OperaStable", "Opera GXStable", "OperaGXStable")),
    "vivaldi": ("Vivaldi", ("vivaldi", "فيفالدي"), ("VivaldiHTM", "VivaldiURL")),
    "chromium": ("Chromium", ("chromium",), ("ChromiumHTM",)),
}
# Program names (without .exe) that run a browser window, for window lists and UI Automation.
WINDOW_APPS = frozenset({"chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "chromium", "arc"})
_SKIP = frozenset({"iexplore"})  # Internet Explorer is listed by Windows but opens nothing useful now

# Sites where the job needs the user's signed-in session, with the window titles that show them open.
SIGNED_IN_SITES: dict[str, tuple[str, str]] = {
    "mail.google.com": ("Gmail", r"\bgmail\b|\binbox\b"),
    "calendar.google.com": ("Google Calendar", r"google (?:calendar|agenda)|\bcalendar\b|تقويم google"),
    "docs.google.com": ("Google Docs", r"google (?:docs|sheets|slides|forms)"),
    "drive.google.com": ("Google Drive", r"google drive|my drive"),
    "outlook.office.com": ("Outlook on the web", r"\boutlook\b"),
    "outlook.office365.com": ("Outlook on the web", r"\boutlook\b"),
    "outlook.live.com": ("Outlook on the web", r"\boutlook\b"),
    "teams.microsoft.com": ("Microsoft Teams", r"\bteams\b"),
}


def signed_in_site(host: str) -> tuple[str, str] | None:
    """(site name, window-title pattern) when ``host`` is a site that needs the user's own session."""
    return SIGNED_IN_SITES.get((host or "").lower().rstrip("."))


# --------------------------------------------------------------------------- Windows


def _key_for_exe(exe: str, subkey: str = "") -> str:
    base = os.path.basename(exe).lower().removesuffix(".exe")
    low = (exe + " " + subkey).lower()
    if base in KNOWN:
        return base if not (base == "chrome" and "chromium" in low) else "chromium"
    if "opera" in low:
        return "opera"
    if base == "launcher" and "vivaldi" in low:
        return "vivaldi"
    return re.sub(r"[^a-z0-9]+", "", base) or ""


def key_for_progid(progid: str) -> str:
    """'BraveHTML' -> 'brave'; '' when it is no browser Voxling knows."""
    p = (progid or "").strip().lower()
    for key, (_label, _names, prefixes) in KNOWN.items():
        if any(p.startswith(prefix.lower()) for prefix in prefixes):
            return key
    return ""


def _command_exe(command: str) -> str:
    command = (command or "").strip()
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    m = re.match(r"(.+?\.exe)\b", command, re.I)
    return m.group(1) if m else command.split(" ", 1)[0]


def _installed_windows() -> list[Browser]:
    if sys.platform != "win32":
        return []
    import winreg

    found: dict[str, Browser] = {}
    places = ((winreg.HKEY_CURRENT_USER, r"SOFTWARE\Clients\StartMenuInternet"),
              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Clients\StartMenuInternet"),
              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Clients\StartMenuInternet"))
    for hive, path in places:
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root, sub) as key:
                        try:
                            display = str(winreg.QueryValue(key, None) or "")
                        except OSError:
                            display = ""
                        command = str(winreg.QueryValue(key, r"shell\open\command") or "")
                except OSError:
                    continue
                exe = os.path.expandvars(_command_exe(command))
                if not exe or not os.path.isfile(exe):
                    continue
                k = _key_for_exe(exe, sub)
                if not k or k in _SKIP or k in found:
                    continue
                label = KNOWN[k][0] if k in KNOWN else (display or sub)[:60]
                found[k] = Browser(k, label, exe)
    order = list(KNOWN)
    return sorted(found.values(), key=lambda b: (order.index(b.key) if b.key in order else len(order), b.label))


def _user_choice(scheme: str) -> str:
    if sys.platform != "win32":
        return ""
    import winreg

    path = rf"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{scheme}\UserChoice"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return str(winreg.QueryValueEx(key, "ProgId")[0] or "")
    except OSError:
        return ""


def _default_windows() -> str:
    for scheme in ("https", "http"):
        progid = _user_choice(scheme)
        if progid:
            return key_for_progid(progid)
    return ""


def _mail_handler_windows() -> str:
    """The ProgId Windows opens ``mailto:`` links with, or "" when the user never chose one (Windows then
    shows its "How do you want to open this?" picker instead of a new email)."""
    return _user_choice("mailto")


def _windows_windows() -> list[Any]:
    """Visible top-level windows, front first, each with ``hwnd``, ``app`` and ``title`` (never logged)."""
    from voxling.win.shell import WindowsShell

    return [w for w in WindowsShell(warm_index=False).layers() if not getattr(w, "own", False)]


def _launch_windows(browser: Browser | None, url: str) -> tuple[bool, str]:
    from voxling.win.shell import WindowsShell

    shell = WindowsShell(warm_index=False)
    result = shell.open(url) if browser is None or not browser.exe else shell.open_in(browser.exe, url)
    return result.ok, result.detail


def _save_settings(settings: Any) -> None:
    from voxling.core.config import Settings, save_settings
    from voxling.core.service import own_settings

    if isinstance(own_settings(settings), Settings):
        save_settings(settings)


# Tests replace these; they are looked up at call time.
INSTALLED: Callable[[], list[Browser]] = _installed_windows
DEFAULT: Callable[[], str] = _default_windows
MAIL_HANDLER: Callable[[], str] = _mail_handler_windows
WINDOWS: Callable[[], list[Any]] = _windows_windows
LAUNCH: Callable[[Browser | None, str], tuple[bool, str]] = _launch_windows
SAVE: Callable[[Any], None] = _save_settings

# A choice made in a private conversation: kept only until it ends, never written to the settings.
_session_choice = ""


def installed() -> list[Browser]:
    try:
        return list(INSTALLED())
    except Exception:  # noqa: BLE001 - the registry can always be odd
        log.debug("could not list the installed browsers", exc_info=True)
        return []


def default_key() -> str:
    try:
        return str(DEFAULT() or "")
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- choosing


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").casefold()).split())


def match(name: str, browsers: Iterable[Browser]) -> Browser | None:
    """The installed browser ``name`` means ("chrome", "Google Chrome", "edge", "بريف"), or None."""
    want = _plain(name).removesuffix(" browser").strip()
    if not want:
        return None
    browsers = list(browsers)
    for b in browsers:
        names = {_plain(b.key), _plain(b.label)} | {_plain(n) for n in KNOWN.get(b.key, ("", (), ()))[1]}
        if want in names:
            return b
    for b in browsers:  # "the brave one", "google chrome browser"
        if _plain(b.label) and (_plain(b.label) in want or want in _plain(b.label)):
            return b
    return None


def known_key(name: str) -> str:
    """The key of a browser Voxling knows by ``name``, installed or not ("" when it is none)."""
    want = _plain(name).removesuffix(" browser").strip()
    for key, (label, names, _p) in KNOWN.items():
        if want in {_plain(key), _plain(label)} | {_plain(n) for n in names}:
            return key
    return ""


def label_of(key: str, browsers: Iterable[Browser] = ()) -> str:
    for b in browsers:
        if b.key == key:
            return b.label
    return KNOWN[key][0] if key in KNOWN else key


def saved_key(settings: Any) -> str:
    return _session_choice or str(getattr(settings, "web_browser", "") or "")


@dataclass
class Choice:
    browser: Browser | None  # None: Windows' default through the shell (or "ask")
    how: str  # named | saved | open | default | only | allowed (the others are blocked) | ask
    options: list[Browser] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.browser.label if self.browser else ""

    def where(self) -> str:
        """For the model: in which browser, and why (so a choice is never silent)."""
        if self.browser is None:
            return "the default browser"
        why = {"named": "the browser the user named", "saved": "the user's browser for web tasks",
               "open": "it already shows this site", "default": "the Windows default browser",
               "only": "the only browser installed"}.get(self.how, "")
        return f"{self.browser.label}" + (f" ({why})" if why else "")


class NotInstalled(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def choose(settings: Any, named: str = "", *, signed_in: str = "") -> Choice:
    """Which browser a web job uses. ``signed_in``: a title pattern of the site when the job needs the
    user's own session there ("" when it does not). Raises ``NotInstalled`` for a named browser that is not
    installed."""
    browsers = installed()
    if named and named.strip():
        b = match(named, browsers)
        if b is None:
            names = ", ".join(x.label for x in browsers) or marked(N_("none found"))
            raise NotInstalled(fmt('"{name}" is not a browser installed on this PC. Installed: {names}.',
                                   name=named.strip()[:40], names=names))
        return Choice(b, "named", browsers)
    saved = saved_key(settings)
    if saved:
        b = next((x for x in browsers if x.key == saved), None)
        if b is not None:
            return Choice(b, "saved", browsers)
    dkey = default_key()
    default = next((x for x in browsers if x.key == dkey), None)
    if not signed_in:
        return Choice(default, "default", browsers)
    if len(browsers) <= 1:
        return Choice(browsers[0] if browsers else default, "only", browsers)
    from voxling.core import access

    a = access.current()  # a browser the user blocked is neither picked nor offered
    browsers = [x for x in browsers if a is None or a.level(x.key) not in (access.BLOCK, access.HIDE)] or browsers
    if len(browsers) == 1:
        return Choice(browsers[0], "allowed", browsers)
    try:
        pattern = re.compile(signed_in, re.I)
        showing = {str(getattr(w, "app", "") or "").lower() for w in access.usable(WINDOWS())
                   if pattern.search(str(getattr(w, "title", "") or ""))}
    except Exception:  # noqa: BLE001 - no window list: ask
        showing = set()
    open_in = [x for x in browsers if x.key in showing]
    if len(open_in) == 1:
        return Choice(open_in[0], "open", browsers)
    return Choice(None, "ask", browsers)


def ask_text(skill: str, site: str, options: list[Browser]) -> tuple[str, str]:
    """(summary for the model, sentence for the user) when the browser must be asked for."""
    names = ", ".join(b.label for b in options)
    summary = (f"Nothing was opened. Several browsers are installed ({names}) and it is not clear which one is "
               f"signed in to {site}. Ask the user which browser to use, offering these, then call {skill} again "
               "with browser set to their answer and remember=true. Never pick one yourself and never click a "
               "browser in a Windows chooser.")
    return summary, fmt("Which browser are you signed in to {site} with? Installed: {names}.", site=marked(site),
                        names=names)


def remember(settings: Any, browser: Browser) -> str:
    """Save ``browser`` as the browser for web tasks. "saved", or "session" in a private conversation."""
    global _session_choice
    from voxling.core import private

    if private.active():
        _session_choice = browser.key
        private.on_end(forget_session_choice)
        return "session"
    _session_choice = ""
    try:
        setattr(settings, "web_browser", browser.key)
    except Exception:  # noqa: BLE001 - a settings stand-in that takes no attributes
        return "session"
    try:
        SAVE(settings)
    except Exception:  # noqa: BLE001 - it still holds until Voxling closes
        log.warning("could not save the browser for web tasks", exc_info=True)
        return "session"
    return "saved"


def forget_session_choice() -> None:
    global _session_choice
    _session_choice = ""


def launch(browser: Browser | None, url: str) -> tuple[bool, str]:
    from voxling.core import private

    if private.local_only() and not private.on_this_pc(url):  # its address may hold an email or an event
        return False, private.BLOCKED
    return LAUNCH(browser, url)
