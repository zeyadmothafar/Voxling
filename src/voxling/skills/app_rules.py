"""Which programs a skill call really works in, for the user's rules in Settings > Apps (``core.access``).

A call names what it acts on loosely ("", "#1234", a window's title, "the browser") or not at all. Judged by those
words, a blocked app was only refused when it was named. So each skill here says how to find the windows, the browser
or the file's own program it is about to use; ``judge_by`` does that in the skill's ``prepare`` step, off the event
loop and before the rules are asked, and the programs found travel in the arguments (``access.PROGRAMS``). The skill
itself runs knowing which programs were judged (``access.judged``), so a window that changed while a question was
open is not acted in.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from concurrent.futures import Future
from typing import Any, Callable, Iterable

from voxling.core import access

from .base import REGISTRY, SkillContext, SkillResult

log = logging.getLogger("voxling.skills.app_rules")

Finder = Callable[[dict[str, Any], SkillContext], Iterable[str]]

LOOK_UP_S = 2.0  # finding what "open <name>" means: it was looked up a moment ago, so this is quick

# Programs that only start another one (Slack, Discord and Teams are started by an "Update.exe").
_STARTERS = frozenset({"update", "launcher", "openwith", "rundll32"})


def judge_by(name: str, find: Finder) -> None:
    """Judge the registered skill ``name`` by the programs ``find`` gives (blocking; run in a thread). Finding none,
    or failing, leaves the judging to the words of the call."""
    skill: Any = REGISTRY[name]
    before, inner = skill.prepare_fn, skill.do

    async def prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
        if before is not None:
            args = await before(args, ctx)
            if isinstance(args, SkillResult):
                return args
        args = {k: v for k, v in args.items() if k != access.PROGRAMS}
        if access.current() is None:
            return args
        try:
            found = await asyncio.to_thread(lambda: list(find(args, ctx)))
        except Exception as exc:  # noqa: BLE001 - the words of the call are judged instead
            log.info("%s: its program could not be told (%s)", name, type(exc).__name__)
            return args
        args[access.PROGRAMS] = access.Programs(dict.fromkeys(filter(None, map(access.app_key, found))))
        return args

    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        found = args.get(access.PROGRAMS)
        with access.judged(found if isinstance(found, access.Programs) else None):
            return await inner({k: v for k, v in args.items() if k != access.PROGRAMS}, ctx)

    skill.prepare_fn, skill.do = prepare, do


def programs_of(shell: Any, hit: tuple[str, str, str] | None) -> list[str]:
    """The programs that opening ``hit`` (``resolve`` of a ``WindowsShell`` or an ``AppsBackend``: kind, value, name)
    starts or uses."""
    from voxling.core.safety import opens_remote

    from . import browsers, new_window

    if hit is None:
        return []
    kind, value, display = hit
    if kind == "path" and opens_remote(value):
        return []
    if kind == "folder" or kind == "path" and os.path.isdir(value):
        return ["explorer"]
    if kind == "url":
        return [browsers.default_key() or new_window._program_for("https", protocol=True)]
    if kind == "uri":
        scheme = value.partition(":")[0].lower()
        return [] if scheme in ("ms-settings", "shell") else [new_window._program_for(scheme, protocol=True)]
    if kind == "shortcut" and not hasattr(shell, "shortcut_target"):
        behind = getattr(shell, "program_of", None)
        started = {access.app_key(behind(kind, value))} if callable(behind) else set()
    else:
        started = set(new_window._programs(shell, kind, value))
    found = [p for p in started if p and p not in _STARTERS]
    if kind != "path":  # an app: its name too, for a Store app or one started by a starter ("Slack")
        a = access.current()
        named = access.app_in_text(display, a.known_apps() if a is not None else ())
        if named and named not in found:
            found.append(named)
    return found


def opened_by(shell: Any, target: str) -> list[str]:
    """The programs the typed command ``open <target>`` uses. A place on another computer is not looked at (that alone
    sends it the user's Windows sign-in, and the user has not said yes yet), and a slow look-up is given up: raises
    ``TimeoutError``."""
    from voxling.core.safety import opens_remote

    if opens_remote(target):
        return []
    found: Future[list[str]] = Future()

    def look() -> None:
        try:
            found.set_result(programs_of(shell, shell.resolve(target)))
        except Exception as exc:  # noqa: BLE001 - handed to the caller
            found.set_exception(exc)

    threading.Thread(target=look, name="voxling-open-rule", daemon=True).start()
    return found.result(LOOK_UP_S)


# --------------------------------------------------------------------------- browsers


def opens_in(args: dict[str, Any], ctx: SkillContext, host: str = "") -> list[str]:
    """The browser a web job opens its page in. None when the user is about to be asked which one."""
    from . import browsers

    named = str(args.get("browser") or "")
    site = browsers.signed_in_site(host)
    try:
        choice = browsers.choose(ctx.settings, named, signed_in=site[1] if site else "")
    except browsers.NotInstalled:
        return [browsers.known_key(named)]
    if choice.how == "ask":
        return []
    return [choice.browser.key if choice.browser is not None else browsers.default_key()]


def reads_in(front: bool = False) -> list[str]:
    """The browsers whose open pages a job looks through; ``front``: only the page in front counts, so that one. The
    blocked ones are left out (the job skips their windows), unless there is nothing else to read."""
    from . import browsers

    apps = [access.app_key(getattr(w, "app", "")) for w in browsers.WINDOWS()
            if str(getattr(w, "title", "") or "").strip()]
    apps = list(dict.fromkeys(a for a in apps if a in browsers.WINDOW_APPS))
    if front:
        return apps[:1]
    a = access.current()
    free = [app for app in apps if a is None or a.level(app) not in (access.BLOCK, access.HIDE)]
    return free or apps


# --------------------------------------------------------------------------- tabs left out unless named

_MAIL_HOST = re.compile(
    r"^(?:web|e|my)?mail\d*\.|^(?:owa|webmail\d*|roundcube|imap|correo|courriel)\.|(?:^|\.)(?:hotmail|gmail|fastmail|tutanota|"
    r"protonmail|gmx|mailbox|hushmail|mail)\.(?:com|net|org|de|me|ru)$|^app\.(?:tuta|hey)\.com$|^www\.icloud\.com$")
_VAULT_HOST = re.compile(
    r"(?:^|\.)(?:bitwarden|1password|lastpass|dashlane|keepersecurity|nordpass|roboform|enpass|passbolt|psono)"
    r"\.(?:com|eu|ca|io|net)$|^(?:vault|passwords|pass|vaultwarden)\.")
_BANK_HOST = re.compile(
    r"(?:^|\.)(?:[a-z0-9-]*(?:bank|banking|banque|banco|banca)|bank(?:of[a-z]+|inter|west)|chase|wellsfargo|citi|"
    r"citibank|hsbc|barclays|barclaycard|santander|natwest|lloyds|halifax|monzo|n26|bunq|ing|abnamro|bnpparibas|"
    r"creditagricole|societegenerale|caixabank|bbva|americanexpress|capitalone|discover|usaa|fidelity|schwab|"
    r"vanguard|robinhood|etrade|cibeg|nbe|alahli)\.(?:com?(?:\.[a-z]{2})?|[a-z]{2}|net|org|bank)$")
_NOT_A_BANK = re.compile(r"(?:^|\.)(?:worldbank|foodbank|databank|powerbank|wordbank)\.")


def vault_or_money_host(host: str) -> bool:
    """Is this a site of the user's own passwords or money? (The Mac paints such a page over in its pictures.)"""
    from voxling.core.allow_all import MONEY, url_category

    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    return bool(_VAULT_HOST.search(host) or _BANK_HOST.search(host) and not _NOT_A_BANK.search(host)
                or url_category(f"https://{host}/") == MONEY)


def private_host(host: str) -> bool:
    """Is this a site of the user's own mail, passwords or money, read only when the user names it?"""
    host = (host or "").lower().rstrip(".")
    return bool(host) and (bool(_MAIL_HOST.search(host)) or vault_or_money_host(host))
