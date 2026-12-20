"""Installing programs: which shell a command is for, and which install scripts Voxling may run with a yes.

Three things live here, in one place, so the gate (``core.safety``), the command runner
(``skills.command``), the clipboard and the prompts all agree:

* ``classify(text)``: is a command for PowerShell, Command Prompt, bash/sh (Linux or Mac), or unknown?
  Simple rules, scored: ``| bash``, ``sudo``, ``$HOME``, ``~/``, ``apt`` mean bash; ``irm``, ``iex``,
  ``$env:``, backtick escapes and Verb-Noun cmdlets mean PowerShell; ``%VAR%``, ``.cmd``/``.bat`` and
  ``del`` after ``&&`` mean Command Prompt. The kind with the most signs wins; a tie is unknown.
* ``OFFICIAL_INSTALL_HOSTS``: the publishers' own sites whose download-and-run install lines
  (``irm <url> | iex``) Voxling runs after the user's yes. Anything else that downloads and runs code
  stays refused (``core.safety``), with the safe way instead: winget (``apps.install``), or the user
  running it themselves.
* ``install_script(text)``: the official install line ``text`` is, read strictly: the whole text must be
  one of a few known shapes (``irm URL | iex``, ``powershell -c "irm URL | iex"``,
  ``& ([scriptblock]::Create((irm URL))) stable``, Command Prompt's ``curl -fsSL URL -o x.cmd && x.cmd
  && del x.cmd``, or the Linux ``curl URL | bash``), with a plain https address and nothing else, so no
  other command can ride along with it.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

# --------------------------------------------------------------------------- the allowlist

# The publishers' own sites, by domain (a subdomain counts: docs.grok.com is grok.com). Only these may
# serve an install script Voxling runs, and only over https. Add a publisher here, nowhere else.
# Never a site where anyone can put a file (github.com, raw.githubusercontent.com, gist, a CDN).
OFFICIAL_INSTALL_HOSTS: tuple[str, ...] = (
    "x.ai", "grok.com",  # Grok Build: irm https://x.ai/cli/unified/install.ps1 | iex
    "claude.ai", "anthropic.com",  # Claude Code: irm https://claude.ai/install.ps1 | iex
    "chatgpt.com", "openai.com",  # Codex: irm https://chatgpt.com/codex/install.ps1 | iex
    "antigravity.google",  # Antigravity: irm https://antigravity.google/cli/install.ps1 | iex
    "astral.sh",  # uv and ruff: irm https://astral.sh/uv/install.ps1 | iex
    "bun.sh",  # Bun
    "deno.land",  # Deno
    "ollama.com",  # Ollama
)


def official_host(host: str) -> bool:
    """Is ``host`` one of the publishers' own sites (or a subdomain of one)?"""
    host = (host or "").strip().lower().rstrip(".")
    return bool(host) and any(host == d or host.endswith("." + d) for d in OFFICIAL_INSTALL_HOSTS)


# The program an official install script puts on the PC, to check it is there afterwards:
# (domain, start of the path, program names, where its installer puts it). The coding apps' places come
# from the connections catalogue (``connections.catalog``), so they are kept in one place too.
_PROGRAMS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("x.ai", "/cli", ("grok",), ()),
    ("grok.com", "", ("grok",), ()),
    ("claude.ai", "/install", ("claude",), ()),
    ("chatgpt.com", "/codex", ("codex",), ()),
    ("openai.com", "/codex", ("codex",), ()),
    ("antigravity.google", "/cli", ("agy",), ()),
    ("astral.sh", "/uv", ("uv",), (r"%USERPROFILE%\.local\bin\uv.exe", r"%USERPROFILE%\.cargo\bin\uv.exe")),
    ("astral.sh", "/ruff", ("ruff",), (r"%USERPROFILE%\.local\bin\ruff.exe",)),
    ("bun.sh", "", ("bun",), (r"%USERPROFILE%\.bun\bin\bun.exe",)),
    ("deno.land", "", ("deno",), (r"%USERPROFILE%\.deno\bin\deno.exe",)),
    ("ollama.com", "", ("ollama",), (r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe",)),
)
_CATALOGUE_IDS = {"grok": "grok-build", "claude": "claude", "codex": "codex", "agy": "antigravity"}

# The publishers' own Windows (PowerShell) install lines, from their install pages (2026-12-20), for when winget
# has no package: (what the user may call it, the line). Each is an official line (``install_script``).
WINDOWS_INSTALL_LINES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("grok build", "grok", "grok cli", "cursor agent", "cursor cli"), "irm https://x.ai/cli/unified/install.ps1 | iex"),
    (("claude code", "claude"), "irm https://claude.ai/install.ps1 | iex"),
    (("codex", "openai codex", "chatgpt codex"),
     'powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"'),
    (("antigravity", "antigravity cli", "agy"), "irm https://antigravity.google/cli/install.ps1 | iex"),
    (("uv",), 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'),
)


# --------------------------------------------------------------------------- which shell a command is for

POWERSHELL, CMD, BASH, UNKNOWN = "powershell", "cmd", "bash", "unknown"

_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
_QUOTES = {**dict.fromkeys(map(ord, "\u2018\u2019\u201a\u201b"), "'"),
           **dict.fromkeys(map(ord, "\u201c\u201d\u201e"), '"')}


def _plain(text: str) -> str:
    """Look-alike dashes and quotes made plain, line ends made ``\\n`` (as the shells read them)."""
    return (unicodedata.normalize("NFKC", str(text or "")).translate(_DASHES).translate(_QUOTES)
            .replace("\r\n", "\n").replace("\r", "\n"))


_I = re.I
_BASH_SIGNS = tuple(re.compile(p, f) for p, f in (
    (r"\|\s*(?:sudo\s+)?(?:\w+=\S*\s+)*(?:ba|z|da|k)?sh\b", _I),  # | bash, | sh, | sudo bash
    (r"(?:^|[\s;&|(])sudo\s", _I),
    (r"\$HOME\b|\$\{HOME\}", 0),  # PowerShell users write $env:USERPROFILE (or $home)
    (r"(?:^|[\s=\"'])~/", 0),
    (r"\b(?:apt|apt-get|yum|dnf|pacman|apk|zypper|brew|snap|port)\s+(?:install|update|upgrade|add|-\w)", _I),
    (r"\bchmod\s+[+0-7]", _I),
    (r"(?:^|[\s;&|])export\s+\w+=", _I),
    (r"(?:^|[\s;&|])\./[\w.\-]+", 0),
    (r"^#!\s*/", _I),
    (r"(?:^|[\s;&|])source\s+\S", _I),
    (r"(?:^|\s)/(?:usr|etc|opt|bin|tmp|home)/", 0),
    (r"\bwget\s+-\w*O-?\s", 0),
    (r"\brm\s+-[a-z]*(?:rf|fr)\b", _I),
    (r"\|\s*(?:grep|awk|sed|xargs|tee)\b", _I),
    (r"\bls\s+-[a-z]*l", _I),
))
_POWERSHELL_SIGNS = tuple(re.compile(p, _I) for p in (
    r"(?<![\w.\-])(?:irm|iwr|iex)(?![\w\-])",
    r"\binvoke-(?:restmethod|webrequest|expression|item|command)\b",
    r"\$env:\w+",
    r"`[\"'$`0abefnrtv]|`\s*$",  # a backtick escape or a backtick at the end of a line
    r"\[scriptblock\]|\[system\.|\[environment\]::|\[io\.",
    r"\b(?:get|set|new|remove|start|stop|add|test|write|out|select|where|foreach|copy|move|import|export|"
    r"install|update|expand|invoke|convertto|convertfrom|join|split|resolve|clear|rename)-[a-z]+\b",
    r"\s-executionpolicy\b|\s-noprofile\b",
    r"\.ps1\b",
    r"\$(?:true|false|null|_|psitem)\b",
    r"(?:^|[\s;])\$\w+\s*=[^=]",
    r"\bwinget\s+(?:install|search|upgrade|uninstall|list|show)\b",
    r"(?:^|[\s;&])(?:powershell|pwsh)(?:\.exe)?\s+-",
))
_CMD_SIGNS = tuple(re.compile(p, _I) for p in (
    r"%[a-z_][\w()]*%",
    r"(?:^|&&?\s*)set\s+\w+=",
    r"&&\s*del\s|&&\s*(?:call\s+)?[\w\-]+\.(?:cmd|bat)\b",
    r"-o\s+[\w\-]+\.(?:cmd|bat)\b",
    r"^\s*@?echo\s+off\b|(?:^|\n)\s*rem\s",
    r"\b(?:dir|copy|xcopy|del|rd|rmdir|move)\s+/[a-z]\b",
    r"\bcd\s+/d\b",
    r"\bcurl\.exe\b",
))

# What a kind is, for the model (results) and for the user (confirmations: ``kind_name``).
KIND_FOR_MODEL = {
    POWERSHELL: "a PowerShell (Windows) command",
    CMD: "a Command Prompt (Windows) command",
    BASH: "a bash/sh command for Linux or Mac: it does not work in PowerShell or Command Prompt on Windows",
    UNKNOWN: "not clearly for one shell",
}


def scores(text: str) -> dict[str, int]:
    """How many signs of each shell ``text`` shows."""
    plain = _plain(text)
    return {kind: sum(1 for p in signs if p.search(plain))
            for kind, signs in ((BASH, _BASH_SIGNS), (POWERSHELL, _POWERSHELL_SIGNS), (CMD, _CMD_SIGNS))}


def classify(text: str) -> str:
    """``powershell``, ``cmd``, ``bash`` (Linux or Mac) or ``unknown`` for a command's text."""
    if not str(text or "").strip():
        return UNKNOWN
    script = install_script(text)
    if script is not None:
        return script.shell  # read whole: "powershell -c \"irm … | iex\"" is PowerShell, wherever it is typed
    found = scores(text)
    best = max(found.values())
    if best == 0:
        return UNKNOWN
    leaders = [kind for kind, n in found.items() if n == best]
    return leaders[0] if len(leaders) == 1 else UNKNOWN


def describe_kind(text: str) -> str:
    """One English sentence for the model about which shell ``text`` is for ("" for plain text)."""
    kind = classify(text)
    if kind == UNKNOWN:
        return ""
    return f"The text is {KIND_FOR_MODEL[kind]}."


# --------------------------------------------------------------------------- install one-liners


@dataclass(frozen=True)
class InstallScript:
    """A download-and-run install line, read whole."""

    command: str  # the text as given (stripped)
    url: str
    host: str  # lower case, "" when the address has none
    shell: str  # powershell | cmd | bash
    secure: bool  # https, no user name, no odd port

    @property
    def official(self) -> bool:
        """May Voxling run it after a yes? A Windows line, over https, from a publisher's own site."""
        return self.shell in (POWERSHELL, CMD) and self.secure and official_host(self.host)


# A plain address: letters, digits and . - _ ~ / % + only, so nothing else can hide in it.
_ADDR = r"(?:https?://)?[a-z0-9.\-]+(?::\d{1,5})?(?:/[a-z0-9._~%/+\-]*)?"


def _url(group: str) -> str:
    return rf"(?P<{group}q>['\"]?)(?P<{group}>{_ADDR})(?P={group}q)"


_USEB = r"(?:\s+-(?:usebasicparsing|useb))"
_FETCH = r"(?:irm|iwr|invoke-restmethod|invoke-webrequest)" + _USEB + r"?(?:\s+-uri)?\s+{url}" + _USEB + r"?"
_PIPE_IEX = r"\s*\|\s*(?:iex|invoke-expression)"
_ARGS = r"(?:\s+[a-z0-9.\-]+){0,3}"
_EP = r"(?:\s+-(?:executionpolicy|ep|exec)\s+(?:bypass|remotesigned|unrestricted)|\s+-noprofile|\s+-nologo)"

_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((shell, re.compile(p, re.I)) for shell, p in (
    # irm https://x.ai/cli/unified/install.ps1 | iex
    (POWERSHELL, _FETCH.format(url=_url("u")) + _PIPE_IEX),
    # & ([scriptblock]::Create((irm https://claude.ai/install.ps1))) stable
    (POWERSHELL, r"&\s*\(\s*\[scriptblock\]::create\(\s*\(\s*" + _FETCH.format(url=_url("u"))
     + r"\s*\)\s*\)\s*\)" + _ARGS),
    # powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    (POWERSHELL, r"(?:powershell|pwsh)(?:\.exe)?" + _EP + r"*\s+-(?:c|command)\s+(?P<w>[\"'])\s*"
     + _FETCH.format(url=_url("u")) + _PIPE_IEX + r"\s*(?P=w)"),
    # curl -fsSL https://claude.ai/install.cmd -o install.cmd && install.cmd && del install.cmd
    (CMD, r"curl(?:\.exe)?\s+-fssl\s+" + _url("u") + r"\s+-o\s+(?P<f>[a-z0-9_\-]+\.cmd)\s*&&\s*(?P=f)" + _ARGS
     + r"\s*&&\s*del\s+(?P=f)"),
    # curl -fsSL https://x.ai/cli/unified/install.sh | bash  (Linux and Mac: never run on Windows)
    (BASH, r"(?:curl(?:\s+-[a-z]+)*\s+" + _url("u") + r"|wget(?:\s+-[a-z]+-?)*\s+" + _url("v") + r")"
     + r"\s*\|\s*(?:sudo\s+)?(?:\w+=\S*\s+)*(?:ba|z|da)?sh(?:\s+-s(?:\s+--)?" + _ARGS + r")?"),
))


def install_script(text: str) -> InstallScript | None:
    """The download-and-run install line ``text`` is, when the whole text is one; else None."""
    plain = _plain(text).strip()
    if not plain or "\n" in plain or len(plain) > 400:
        return None
    flat = re.sub(r"[^\S\n]+", " ", plain)
    for shell, shape in _SHAPES:
        m = shape.fullmatch(flat)
        if m is None:
            continue
        found = m.groupdict()
        return _script(flat, found.get("u") or found.get("v") or "", shell)
    return None


def _script(command: str, url: str, shell: str) -> InstallScript:
    full = url if re.match(r"https?://", url, re.I) else "http://" + url  # irm adds http:// to a bare address
    try:
        parts = urlsplit(full)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return InstallScript(command, url, "", shell, False)
    secure = parts.scheme.lower() == "https" and not parts.username and not parts.password and port in (None, 443)
    return InstallScript(command, url, host, shell, secure)


def program_for(script: InstallScript) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(program names, where its installer puts it) for an official install script; empty when unknown."""
    try:
        path = urlsplit(script.url if "://" in script.url else "https://" + script.url).path.lower()
    except ValueError:
        return (), ()
    for domain, start, names, places in _PROGRAMS:
        if (script.host == domain or script.host.endswith("." + domain)) and path.startswith(start):
            return names, places + _catalogue_places(names)
    return (), ()


def _catalogue_places(names: tuple[str, ...]) -> tuple[str, ...]:
    try:
        from ..connections.catalog import cli_preset
    except Exception:  # the catalogue is optional here
        return ()
    out: list[str] = []
    for name in names:
        preset = cli_preset(_CATALOGUE_IDS.get(name, ""))
        for program in preset.programs() if preset is not None else ():
            out += list(program.known_paths)
    return tuple(out)


# --------------------------------------------------------------------------- finding a program afterwards

_EXTENSIONS = (".exe", ".cmd", ".bat", ".com")


def _registry_path() -> list[str]:
    """The PATH an installer just wrote (user and machine), which this process has not seen yet."""
    if sys.platform != "win32":
        return []
    import winreg

    out: list[str] = []
    for root, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as k:
                value, _kind = winreg.QueryValueEx(k, "Path")
        except OSError:
            continue
        out += [os.path.expandvars(p) for p in str(value).split(";") if p.strip()]
    return out


def find_program(names: tuple[str, ...] | list[str], places: tuple[str, ...] | list[str] = ()) -> str:
    """The full path of one of ``names`` on PATH (also the PATH an installer just set) or at one of
    ``places`` (``%VARS%`` expanded); "" when it is nowhere."""
    for place in places:
        path = os.path.expandvars(place)
        if "%" not in path and os.path.isfile(path):
            return path
    folders = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p] + _registry_path()
    for name in names:
        for folder in dict.fromkeys(folders):
            for ext in ("",) + _EXTENSIONS if os.path.splitext(name)[1] else _EXTENSIONS:
                candidate = os.path.join(folder, name + ext)
                if os.path.isfile(candidate):
                    return candidate
        found = shutil.which(name)
        if found:
            return found
    return ""
