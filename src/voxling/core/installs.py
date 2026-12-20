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
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from typing import Any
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
    whole: bool = True  # the whole text is one known install shape (``install_script``); False: found inside more

    @property
    def official(self) -> bool:
        """May Voxling run it after a yes? A Windows line on its own, over https, from a publisher's own site."""
        return self.whole and self.shell in (POWERSHELL, CMD) and self.secure and official_host(self.host)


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
    # iex (irm https://x.ai/cli/unified/install.ps1), the same line written the other way round
    (POWERSHELL, r"(?:iex|invoke-expression)\s*\(\s*" + _FETCH.format(url=_url("u")) + r"\s*\)"),
    (POWERSHELL, r"(?:iex|invoke-expression)\s*\(\s*\(\s*" + _FETCH.format(url=_url("u")) + r"\s*\)\s*\)"),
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


# Download-and-run inside a longer text (``downloaded_script``): something that fetches, something that runs what
# came down, and a web address. Chocolatey's line is one (20 Dec 2026: "Set-ExecutionPolicy Bypass …; iex
# ((New-Object System.Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1'))").
_FETCH_SIGN = re.compile(r"(?<![\w\-])(?:irm|iwr|curl|wget|invoke-restmethod|invoke-webrequest|start-bitstransfer)"
                         r"(?![\w\-])|\.download(?:string|file|data)(?:async)?\b|net\.webclient\b", re.I)
_RUN_SIGN = re.compile(r"(?<![\w\-])(?:iex|invoke-expression)(?![\w\-])|scriptblock\]::create\b"
                       r"|\|\s*(?:sudo\s+)?(?:\w+=\S*\s+)*(?:(?:ba|z|da|k)?sh|cmd|powershell|pwsh)\b", re.I)
_BASH_RUN = re.compile(r"\|\s*(?:sudo\s+)?(?:\w+=\S*\s+)*(?:ba|z|da|k)?sh\b", re.I)
_WEB_ADDRESS = re.compile(r"https?://[^\s'\"`()|;,<>]+", re.I)


def downloaded_script(text: str) -> InstallScript | None:
    """The script ``text`` downloads and runs, read loosely: ``install_script`` when the whole text is one known
    install line (``whole`` True), else the first web address of a text that fetches and runs what came down
    (``whole`` False, so never ``official``: another command rides along). None when it does neither."""
    script = install_script(text)
    if script is not None:
        return script
    plain = _plain(text)
    if not (_FETCH_SIGN.search(plain) and _RUN_SIGN.search(plain)):
        return None
    address = _WEB_ADDRESS.search(plain)
    if address is None:
        return None
    url = address.group(0).rstrip(".")
    shell = BASH if _BASH_RUN.search(plain) and not re.search(r"(?<![\w\-])(?:iex|invoke-expression)(?![\w\-])",
                                                             plain, re.I) else POWERSHELL
    found = _script(" ".join(plain.split()), url, shell)
    return InstallScript(found.command, found.url, found.host, found.shell, found.secure, whole=False)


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


# The PATH kept in the registry, which new programs start with (``HKCU\\Environment`` and the machine's). An
# installer writes it there; Voxling's own process, and every terminal already open, keep the PATH they started
# with (20 Dec 2026: "grok" was not found in a PowerShell Voxling opened right after the install).
_USER_ENV = "Environment"
_MACHINE_ENV = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def _read_registry_path(scope: str) -> str:
    """The raw Path value of ``scope`` ("user" or "machine"), "" when there is none. Read-only."""
    if sys.platform != "win32":
        return ""
    import winreg

    root, key = ((winreg.HKEY_CURRENT_USER, _USER_ENV) if scope == "user"
                 else (winreg.HKEY_LOCAL_MACHINE, _MACHINE_ENV))
    try:
        with winreg.OpenKey(root, key) as k:
            value, _kind = winreg.QueryValueEx(k, "Path")
    except OSError:
        return ""
    return str(value or "")


def registry_path(scopes: tuple[str, ...] = ("machine", "user")) -> list[str]:
    """The folders of the PATH in the registry (machine first, then user, as Windows joins them), ``%VARS%``
    expanded, each once."""
    out: list[str] = []
    for scope in scopes:
        out += [os.path.expandvars(p.strip()) for p in _read_registry_path(scope).split(";") if p.strip()]
    return list(dict.fromkeys(out))


def _registry_path() -> list[str]:
    """The PATH an installer just wrote (user and machine), which this process has not seen yet."""
    return registry_path(("user", "machine"))


def _same_folder(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a.rstrip("\\/") or a)) == os.path.normcase(os.path.normpath(b.rstrip("\\/") or b))


def on_saved_path(program: str) -> bool:
    """Is the folder of ``program`` on the user's or the machine's PATH in the registry (what a new window gets)?"""
    folder = os.path.dirname(program or "")
    return bool(folder) and any(_same_folder(folder, p) for p in registry_path())


def refresh_process_path() -> list[str]:
    """Add the registry PATH's folders that Voxling's own PATH lacks to it, so the commands and windows Voxling
    starts from now on find a program just installed. Nothing is removed. The folders added."""
    current = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    added = [p for p in registry_path() if not any(_same_folder(p, c) for c in current)]
    if added:
        os.environ["PATH"] = os.pathsep.join(current + added)
    return added


_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002
BROADCAST_TIMEOUT_MS = 2000


def _send_setting_change() -> bool:
    """``SendMessageTimeout(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment")``: Explorer, and so every window
    started from the Start menu or File Explorer from now on, reads the new PATH. Changes no setting itself."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR, wintypes.UINT, wintypes.UINT,
                     ctypes.POINTER(ctypes.c_size_t))
    send.restype = ctypes.c_size_t
    result = ctypes.c_size_t(0)
    return bool(send(_HWND_BROADCAST, _WM_SETTINGCHANGE, 0, "Environment", _SMTO_ABORTIFHUNG, BROADCAST_TIMEOUT_MS,
                     ctypes.byref(result)))


def path_after_install() -> list[str]:
    """After an install: the folders it added to PATH (in the registry) that Voxling's own PATH did not have. When
    there are any, Voxling's PATH gets them and every window is told the environment changed (``WM_SETTINGCHANGE``).
    Never raises."""
    try:
        added = refresh_process_path()
    except Exception:  # noqa: BLE001 - a PATH that cannot be read changes nothing
        return []
    if added:
        try:
            _send_setting_change()
        except Exception:  # noqa: BLE001 - the windows Voxling starts still find it
            pass
    return added


# --------------------------------------------------------------------------- is it really installed?

VERSION_TIMEOUT_S = 10.0
_VERSION = re.compile(r"\b\d+(?:\.\d+){1,3}(?:[-+][0-9a-z.\-]+)?\b", re.I)


def _run_hidden(args: list[str], timeout: float) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    done = subprocess.run(args, capture_output=True, timeout=timeout, env=env, creationflags=flags,
                          stdin=subprocess.DEVNULL, cwd=os.path.expanduser("~"))
    out = (done.stdout or b"") + b"\n" + (done.stderr or b"")
    return done.returncode, out.decode("utf-8", "replace")


def program_version(program: str, timeout: float = VERSION_TIMEOUT_S) -> str:
    """What ``<program> --version`` says, started by its full path, hidden ("2.0.25"); "" when it does not start or
    answer. Only reads."""
    if not program or not os.path.isfile(program):
        return ""
    args = [program, "--version"]
    if os.path.splitext(program)[1].lower() in (".cmd", ".bat"):
        args = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"), "/d", "/c",
                program, "--version"]
    try:
        code, out = _run_hidden(args, timeout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    found = _VERSION.search(out)
    if found:
        return found.group(0)
    first = next((line.strip() for line in out.splitlines() if line.strip()), "")
    return first[:60] if code == 0 else ""


@dataclass(frozen=True)
class InstallCheck:
    """What is on the PC after an install, by evidence, not the installer's exit code."""

    name: str  # for the user: "Grok Build"
    command: str  # what is typed to start it: "grok"
    path: str = ""  # its full path, "" when it is nowhere
    version: str = ""  # what --version said, "" when it did not answer
    saved_path: bool = False  # its folder is on the user's or the machine's PATH (what new windows get)
    signed_in: bool | None = None  # by its sign-in files (connections catalogue); None when unknown
    connection: str = ""  # its entry in the connections catalogue ("grok-build"), for connections.setup

    @property
    def present(self) -> bool:
        return bool(self.path)

    @property
    def runs(self) -> bool:
        return bool(self.path and self.version)


def _preset_for(names: tuple[str, ...] | list[str]) -> Any:
    try:
        from ..connections.catalog import cli_preset
    except Exception:  # the catalogue is optional here
        return None
    for name in names:
        preset = cli_preset(_CATALOGUE_IDS.get(name, ""))
        if preset is not None:
            return preset
    return None


def signed_in(preset: Any) -> bool | None:
    """Is the app signed in, by its own files or environment (``CliPreset.sign_in_files``)? Read-only; None when
    the catalogue does not say how to tell."""
    if preset is None or not (getattr(preset, "sign_in_files", ()) or getattr(preset, "sign_in_env", ())):
        return None
    for place in preset.sign_in_files:
        path = os.path.expandvars(place)
        if "%" not in path and os.path.isfile(path):
            return True
    return any(os.environ.get(name) for name in preset.sign_in_env)


def install_name(script: InstallScript) -> str:
    """What an official install script installs, by name for the user ("Grok Build"); its site when unknown."""
    names, _places = program_for(script)
    preset = _preset_for(names)
    return str(getattr(preset, "name", "") or (names[0] if names else script.host))


def check_install(names: tuple[str, ...] | list[str], places: tuple[str, ...] | list[str] = (),
                  found: str | None = None) -> InstallCheck:
    """Is one of ``names`` installed: where it is (its installer's folder, the registry PATH, this process's PATH),
    what ``--version`` says when it is started by that full path, whether new windows will find it, and whether it
    is signed in. ``found``: the path already looked up. Only reads; never raises for a missing program."""
    names = tuple(names)
    preset = _preset_for(names)
    path = find_program(names, places) if found is None else found
    return InstallCheck(
        name=str(getattr(preset, "name", "") or (names[0] if names else "the program")),
        command=names[0] if names else "",
        path=path,
        version=program_version(path) if path else "",
        saved_path=on_saved_path(path) if path else False,
        signed_in=signed_in(preset) if path else None,
        connection=str(getattr(preset, "id", "") or ""),
    )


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
