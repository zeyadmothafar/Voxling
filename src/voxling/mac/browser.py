"""Review and open a bounded batch of tabs through Safari's Apple Events."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re
import subprocess
from urllib.parse import urlsplit

from ..core.text import N_, fmt, fmt_n, join
from .actions import match_action


MAX_TABS = 20
_MAX_URL = 2048
_MAX_COMMAND = MAX_TABS * (_MAX_URL + 8) + 80
_TAB_COMMAND = re.compile(
    r"open\s+(?P<count>[+-]?\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:new\s+)?(?:empty\s+|blank\s+)?(?:browser\s+|safari\s+)?tabs?"
    r"(?:\s+in\s+safari)?[.!]?", re.I | re.ASCII,
)
_TAB_PREFIX = re.compile(
    r"open\s+(?:(?:[+-]?\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+)?"
    r"(?:(?:new|empty|blank|browser|safari)\s+)*tabs?\b", re.I | re.ASCII,
)
_URL_COMMAND = re.compile(
    r"open\s+(?:(?:these|the\s+following)\s+)?"
    r"(?:(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+)?"
    r"(?:urls?|websites?|links?|pages?)\b\s*:?\s*", re.I | re.ASCII,
)
_DIRECT_URL = re.compile(
    r"open\s+(?P<targets>(?:[a-z][a-z0-9+.-]*://|//|"
    r"(?:https?|ftp|file|javascript|data|about|blob|mailto|tel|chrome|safari):|"
    r"(?:[a-z0-9-]+\.)+[a-z0-9-]+\b).*)",
    re.I | re.ASCII | re.S,
)
_RESUME = re.compile(r"continue(?:\s+opening\s+(?:(?:the|remaining|safari)\s+)*tabs)?[.!]?", re.I)
_NUMBER_WORDS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
_SEPARATOR = re.compile(r"\s*,\s+(?:and\s+)?|,(?=https?://)|\s+and\s+|\s+", re.I | re.ASCII)
_URL_CHARACTERS = re.compile(r"[a-zA-Z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")
_AUTHORITY = re.compile(r"(?:\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::[0-9]{1,5})?")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_REPLY = re.compile(r"(ok|ready|uncertain)\|([0-9]{1,2})\|(-?[0-9]{1,8})")


class BrowserError(RuntimeError):
    """A browser request error whose message is safe to show."""


@dataclass(frozen=True)
class BrowserRequest:
    targets: tuple[str | None, ...] = ()
    is_resume: bool = False

    @property
    def title(self) -> str:
        if self.is_resume:
            return N_("Continue opening Safari tabs")
        return fmt_n("Open {n} tab in Safari", "Open {n} tabs in Safari", len(self.targets))


@dataclass(frozen=True)
class BrowserResult:
    checked: int
    requested: int
    remaining: tuple[str | None, ...]
    summary: str
    can_resume: bool = False

    @property
    def verified(self) -> bool:
        return self.requested > 0 and self.checked == self.requested


def _bounded_count(raw: str) -> int:
    count = _NUMBER_WORDS.get(raw.lower())
    if count is None:
        # Strip leading zeroes before conversion, even when pasted input is very long.
        digits = raw.lstrip("+").lstrip("0")
        count = int(digits or "0") if len(digits) <= 2 else 0
    if not 1 <= count <= MAX_TABS:
        raise BrowserError(fmt("Choose between 1 and {n} Safari tabs.", n=MAX_TABS))
    return count


def _web_url(raw: str) -> str:
    invalid = N_("Use complete HTTPS web addresses, such as https://example.com.")
    if len(raw) > _MAX_URL or not _URL_CHARACTERS.fullmatch(raw):
        raise BrowserError(invalid)
    if re.search(r"%(?![a-fA-F0-9]{2})", raw):
        raise BrowserError(invalid)
    explicit = raw.lower().startswith("https://")
    if not explicit and not re.match(r"(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+\b", raw):
        raise BrowserError(invalid)
    supplied = raw if explicit else "https://" + raw
    try:
        parts = urlsplit(supplied)
        if not _AUTHORITY.fullmatch(parts.netloc):
            raise ValueError()
        host = parts.hostname
        port = parts.port
        if not host or port == 0:
            raise ValueError()
        if ":" in host:
            host = f"[{ipaddress.IPv6Address(host)}]"
        elif len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")):
            raise ValueError()
        authority = host if port in (None, 443) else f"{host}:{port}"
    except ValueError:
        raise BrowserError(invalid) from None
    suffix = supplied[8 + len(parts.netloc):]
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return "https://" + authority + suffix


def match_browser_request(text: str) -> BrowserRequest | None:
    """Recognize exact tab counts, pasted addresses, and explicit continuation."""
    text = text.strip()
    if _RESUME.fullmatch(text):
        return BrowserRequest(is_resume=True)
    if not text.lower().startswith("open") or match_action(text) is not None:
        return None
    count_match = _TAB_COMMAND.fullmatch(text)
    if count_match:
        return BrowserRequest((None,) * _bounded_count(count_match["count"]))
    if re.fullmatch(r"open\s+(?:a\s+)?(?:new\s+)?(?:empty\s+|blank\s+)?(?:safari\s+)?tab"
                    r"(?:\s+in\s+safari)?[.!]?", text, re.I | re.ASCII):
        return BrowserRequest((None,))
    if _TAB_PREFIX.match(text):
        raise BrowserError(N_("Type a tab count, such as “Open 5 tabs”."))
    list_match = _URL_COMMAND.match(text)
    direct_match = _DIRECT_URL.fullmatch(text)
    if not list_match and not direct_match:
        return None
    if len(text) > _MAX_COMMAND:
        raise BrowserError(fmt("Choose up to {n} Safari tabs with shorter addresses.", n=MAX_TABS))
    if list_match:
        addresses = text[list_match.end():]
        expected = _bounded_count(list_match["count"]) if list_match["count"] else None
    else:
        addresses = direct_match["targets"]
        expected = None
    addresses = re.sub(r"(?m)^\s*(?:[-*]|\d+[.)])[ \t]+", "", addresses)
    targets = _SEPARATOR.split(addresses.strip(), maxsplit=MAX_TABS)
    if not addresses.strip():
        raise BrowserError(N_("Paste the web addresses you want to open in Safari."))
    if len(targets) > MAX_TABS:
        raise BrowserError(fmt("Choose up to {n} Safari tabs.", n=MAX_TABS))
    if expected is not None and len(targets) != expected:
        raise BrowserError(fmt("Provide {n} web addresses for this Safari request.", n=expected))
    return BrowserRequest(tuple(_web_url(address) for address in targets))


def browser_request_targets(
    request: BrowserRequest, previous: BrowserResult | None = None,
) -> tuple[str | None, ...]:
    """Return the exact tab targets to use both for review and native execution."""
    if request.is_resume:
        if previous is None or not previous.can_resume:
            raise BrowserError(N_("There are no Safari tabs ready to continue."))
        targets = previous.remaining
    else:
        targets = request.targets
    if not 1 <= len(targets) <= MAX_TABS:
        raise BrowserError(fmt("Choose between 1 and {n} Safari tabs.", n=MAX_TABS))
    return tuple(None if target is None else _web_url(target) for target in targets)


# osascript gives the targets to the run handler as data. The script never reads
# page content or evaluates source supplied by a user. Only the fixed status,
# verified count and Apple Event error number are returned to Python.
_OPEN_TABS = """
on run targets
    set checkedCount to 0
    set targetWindowID to missing value
    set deadline to (current date) + 20
    try
        tell application id "com.apple.Safari"
            with timeout of 5 seconds
                activate
                if (count of windows) > 0 then set targetWindowID to id of front window
            end timeout
        end tell
    on error number errorCode
        return "ready|0|" & errorCode
    end try

    repeat with targetValue in targets
        if (current date) > deadline then return "ready|" & checkedCount & "|-1712"
        set targetURL to contents of targetValue
        set mutationStarted to false
        try
            tell application id "com.apple.Safari"
                with timeout of 5 seconds
                    if targetWindowID is missing value then
                        set mutationStarted to true
                        make new document with properties {URL:targetURL}
                        set targetWindowID to id of front window
                        set targetWindow to window id targetWindowID
                        set newTab to first tab of targetWindow
                        set expectedCount to 1
                    else
                        set targetWindow to window id targetWindowID
                        set expectedCount to (count of tabs of targetWindow) + 1
                        set mutationStarted to true
                        set newTab to make new tab at end of tabs of targetWindow with properties {URL:targetURL}
                    end if
                end timeout
            end tell
            repeat 5 times
                tell application id "com.apple.Safari"
                    with timeout of 3 seconds
                        set observedCount to count of tabs of targetWindow
                        set observedURL to URL of newTab
                    end timeout
                end tell
                if observedCount is expectedCount then
                    considering case
                        if observedURL is targetURL then exit repeat
                    end considering
                    if targetURL is "about:blank" and observedURL is missing value then exit repeat
                end if
                delay 0.1
            end repeat
            if observedCount is not expectedCount then return "uncertain|" & checkedCount & "|0"
            considering case
                if observedURL is not targetURL then
                    if not (targetURL is "about:blank" and observedURL is missing value) then
                        return "uncertain|" & checkedCount & "|0"
                    end if
                end if
            end considering
            set checkedCount to checkedCount + 1
        on error number errorCode
            if mutationStarted then return "uncertain|" & checkedCount & "|" & errorCode
            return "ready|" & checkedCount & "|" & errorCode
        end try
    end repeat
    return "ok|" & checkedCount & "|0"
end run
""".strip()


def open_browser_tabs(request: BrowserRequest, previous: BrowserResult | None = None) -> BrowserResult:
    targets = browser_request_targets(request, previous)
    try:
        reply = subprocess.run(
            ["/usr/bin/osascript", "-e", _OPEN_TABS, *(target or "about:blank" for target in targets)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=38,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _browser_result(targets, "uncertain", 0, -1712)
    except OSError:
        return _browser_result(targets, "ready", 0, 1)
    result = _REPLY.fullmatch(reply.stdout.strip()) if reply.returncode == 0 else None
    if result:
        state, count, code = result.groups()
        checked = int(count)
        if (state == "ok" and checked == len(targets) and code == "0") or (
            state != "ok" and checked < len(targets)
        ):
            return _browser_result(targets, state, checked, int(code))
    return _browser_result(targets, "uncertain", 0, 0)


def _browser_result(
    targets: tuple[str | None, ...], state: str, checked: int, code: int,
) -> BrowserResult:
    requested = len(targets)
    if state == "ok":
        return BrowserResult(checked, requested, (), fmt_n("Opened and checked {n} Safari tab.",
                                                           "Opened and checked {n} Safari tabs.", requested))

    summary = fmt("Checked {done} of {n} requested Safari tabs.", done=checked, n=requested)
    if state == "uncertain":
        hint = N_("Safari may have opened more tabs. Look at its tab bar before trying again.")
    elif code in {-1743, -1744}:
        hint = N_("Allow Automation for Safari in System Settings under Privacy & Security.")
    elif code == 1:
        hint = N_("Could not start macOS Automation.")
    else:
        hint = N_("Type “continue” to review the remaining tabs.")
    return BrowserResult(checked, requested, targets[checked:], join(summary, hint), state == "ready")
