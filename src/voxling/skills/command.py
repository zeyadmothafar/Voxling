"""The command runner: one PowerShell or Command Prompt command, run hidden.

``command.run`` is the only skill that runs code the model wrote, so its risk
check is strict and its output never reaches the logs:

1. "deny" for anything Voxling's typed-command rules refuse (``safety._text_verdict``:
   wiping or formatting disks, recursive deletes of drive roots and system
   folders, encoded PowerShell, download-and-run, turning off Windows security,
   adding users, changing the execution policy, shutting down), plus the rules
   below that only matter for a command runner: registry edits under HKLM,
   scheduled tasks, services and autostart entries, reading saved credentials,
   clearing the event logs, recursive deletes of the user's own folders.
2. "safe" only when the user's command policy is "quiet" and the whole command
   is read-only (an allowlist of commands, no redirection to files, nothing
   piped or chained into anything else, no method calls, no script blocks that
   run other commands). The parser is conservative: unsure means not read-only.
3. "confirm" (kind "command") for everything else; the reason shows the exact
   command, so the user approves what will run.

The process never shows a window (``CREATE_NO_WINDOW``), runs with a timeout,
starts in the user's Documents folder unless told otherwise, and has stdout
and stderr captured and capped. PowerShell gets the command text on stdin and
runs it as one script block, so quotes are never re-interpreted by an argument
parser; Command Prompt gets the documented ``cmd /d /s /c "<command>"`` line,
where only the outer quotes are removed and the rest is read as typed.
"""
from __future__ import annotations

import asyncio
import codecs
import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from voxling.core.installs import (BASH, KIND_FOR_MODEL, InstallCheck, InstallScript, check_install, classify, find_program,
                                   install_script, path_after_install, program_for)
from voxling.core.safety import (
    _DELETE_COMMANDS,
    _DENY_REASONS,
    _PRECIOUS_TARGET,
    _REFUSALS,
    _SEGMENT,
    INSTALL_ALTERNATIVE,
    _denied_kind,
    _flags,
    _shell_text,
    _text_verdict,
    download_refusal,
    install_ask,
    install_refusal,
)
from voxling.core.text import N_, fmt, join, marked
from voxling.win.jobs import keep_until_quit, popen_in_job

from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, UnsafePath, register

log = logging.getLogger("voxling.skills.command")

DEFAULT_TIMEOUT_S = 30
MAX_TIMEOUT_S = 120
INSTALL_TIMEOUT_S = 300  # an official install script downloads a whole program: it gets this long
OUTPUT_CAP = 8 * 1024  # bytes kept of stdout and of stderr
MAX_COMMAND_CHARS = 8000
SHOWN_CHARS = 300  # how much of the command a confirmation shows
SHELLS = ("powershell", "cmd")
_SHELL_NAMES = {"powershell": "PowerShell", "cmd": "Command Prompt"}

CREATE_NO_WINDOW = 0x08000000
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0

# --------------------------------------------------------------------------- deny rules (on top of safety's)

# Why a command is refused: the end of "Voxling will not run this because ...".
_EXTRA_REASONS: dict[str, str] = {
    "registry": N_("it looks like a command that changes system-wide settings in the registry"),  # tr: the end of "Voxling will not run this because {reason}."
    "persist": N_("it looks like a command that makes a program start on its own or creates a service"),  # tr: the end of "Voxling will not run this because {reason}."
    "logs": N_("it looks like a command that clears or turns off the Windows event logs"),  # tr: the end of "Voxling will not run this because {reason}."
    "encoded": N_("it runs hidden, encoded code"),  # tr: the end of "Voxling will not run this because {reason}."
}


def _words(alternatives: str) -> str:
    """Whole command words: "start" must not match inside "start-bitstransfer" or "x.start"."""
    return r"(?<![\w.\-])(?:" + alternatives + r")(?![\w\-])"


_LINE = r"[^\n]*"  # gaps stay inside one line, so every search is linear per line
_FETCHERS = r"(?:\b(?:irm|iwr|invoke-restmethod|invoke-webrequest|curl|wget)\b|\.download(?:string|data|file))"
_EXTRA_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(pattern)) for kind, pattern in (
        # credentials
        ("credentials", r"\bmimikatz\b|\bsekurlsa\b|\blsadump\b|\bntdsutil\b|\bout-minidump\b|\bminidump\b"
                        r"|ntds\.dit\b|\bkey=clear\b|\blogin data\b|protecteddata\]?::unprotect\b|\bvaultcmd\b"
                        r"|\\config\\(?:sam|security)\b"),
        ("credentials", r"\b(?:procdump(?:64)?|createdump|rundll32)\b" + _LINE + r"\blsass\b"),
        ("credentials", r"\blsass\b" + _LINE + r"(?:\bdump\b|\.dmp\b|\s-ma\b)"),
        ("credentials", r"\breg(?:\.exe)?\s+(?:save|export|copy)\s+\\*hk(?:lm|ey_local_machine)\\+(?:sam|security|system)\b"),
        # event logs
        ("logs", r"\bwevtutil(?:\.exe)?\s+(?:cl|clear-log|sl|set-log)\b|\b(?:clear|remove|limit)-eventlog\b"
                 r"|\bclear-winevent\b|\\winevt\\logs\b|\bfsutil(?:\.exe)?\s+usn\s+deletejournal\b"),
        ("logs", r"\bauditpol\b" + _LINE + r"(?:/(?:clear|remove)\b|:disable\b)"),
        # scheduled tasks, services, autostart
        ("persist", r"\bschtasks(?:\.exe)?\b" + _LINE + r"\s/(?:create|change)\b"),
        ("persist", r"\b(?:register|set)-scheduledtask\b|\bnew-service\b|\bremove-service\b"
                    r"|\bset-service\b" + _LINE + r"-startuptype\b|\bat(?:\.exe)?\s+\d{1,2}:\d{2}\b"
                    r"|\bwmic\b" + _LINE + r"\bservice\b" + _LINE + r"\bcreate\b"),
        ("persist", r"\bsc(?:\.exe)?\s+(?:\\\\\S+\s+)?(?:create|config|delete|failure|sdset)\b"),
        # registry: importing a file may write anywhere
        ("registry", r"\bregedit(?:\.exe)?\s+[/-]s\b|\breg(?:\.exe)?\s+(?:import|restore|load)\b|\bregini\b"),
        # security tools the typed-command rules do not cover
        ("security", r"\bset-netfirewallprofile\b" + _LINE + r"-enabled\s*:?\s*(?:false|0|\$false)\b"
                     r"|\b(?:stop|suspend|set)-service\b" + _LINE
                     + r"\b(?:windefend|wdnissvc|sense|mpssvc|securityhealthservice|wscsvc|bfe)\b"
                     r"|\b(?:uninstall|remove|disable)-window(?:sfeature|soptionalfeature)\b" + _LINE + r"defender"
                     r"|\bdisable-computerrestore\b"
                     r"|\b(?:taskkill|stop-process|kill|spps)\b" + _LINE + r"\b(?:msmpeng|mpcmdrun|securityhealth\w*)\b"),
        # encoded code, whoever runs it
        ("encoded", r"-encodedcommand\b"),
        ("encoded", r"\bfrombase64string\b" + _LINE
                    + r"(?:\b(?:iex|invoke-expression|invoke-command|icm)\b|scriptblock\]::create\b)"),
        ("encoded", r"(?:\b(?:iex|invoke-expression)\b|scriptblock\]::create\b)" + _LINE + r"\bfrombase64string\b"),
        # & ([scriptblock]::Create((irm <url>))) runs what came down without iex (an official one is read first)
        ("download", r"scriptblock\]::create\b" + _LINE + _FETCHERS),
        ("download", _FETCHERS + _LINE + r"scriptblock\]::create\b"),
    )
)

# Machine-wide registry hives, and what writes to the registry.
_HKLM = re.compile(r"\bhk(?:lm|cr):|\bhkey_(?:local_machine|classes_root|users)\b|\bhk(?:lm|cr|u)\\"
                   r"|registry::hk(?:lm|cr|u)\b|registry\]::(?:localmachine|classesroot|users)\b"
                   r"|registrykey\]::openbasekey\b|registryhive\]?::localmachine\b")
_REG_WRITE = re.compile(
    r"\breg(?:\.exe)?\s+(?:add|delete|import|load|unload|restore|copy)\b"
    r"|\b(?:set|new|remove|rename|clear|copy|move)-item(?:property)?\b"
    r"|(?:^|[\s;|(])(?:sp|si|ni|ri|rp|rni|cpi|mi|cpp|mp|clp|del|rm|erase|rd|rmdir|ren|md|mkdir|copy|move|cp|mv)\s"
    r"|\.(?:setvalue|createsubkey|deletesubkey|deletesubkeytree|deletevalue)\s*\("
)
# Autostart places, and what writes files or registry values there.
_AUTOSTART = re.compile(r"\bcurrentversion\\+run(?:once|services(?:once)?)?\b|\\start menu\\programs\\startup\b"
                        r"|\bshell:(?:common )?startup\b|\bwinlogon\\+(?:shell|userinit)\b")
_FILE_WRITE = re.compile(_REG_WRITE.pattern + r"|>|\b(?:out-file|set-content|add-content|xcopy|robocopy)\b")

# Download, then run what came down.
_DOWNLOADS = re.compile(_words(r"start-bitstransfer|bitsadmin|invoke-webrequest|iwr|invoke-restmethod|irm|curl|wget"
                               r"|certutil") + r"|\.download(?:file|string|data)(?:async)?\b|net\.webclient\b")
_EXECUTES = re.compile(
    _words(r"start-process|saps|start|invoke-item|ii|msiexec|rundll32|regsvr32|mshta|wscript|cscript|cmd|powershell"
           r"|pwsh|iex|invoke-expression|invoke-command|icm|add-appxpackage")
    + r"|&\s*(?:\$|\.|[a-z]:|\\)|\.(?:exe|msi|msix|appx|appinstaller|bat|cmd|ps1|vbs|vbe|hta|scr|jse|wsf)\b"
)

# The user's own folders, as a whole (a recursive delete of one of these is refused).
_USER_FOLDER = re.compile(
    r"(?:^|\s)(?:~|\$home|\$env:userprofile|%userprofile%|[a-z]:[\\/]users[\\/][^\\/\s*]+)[\\/]"
    r"(?:desktop|documents|downloads|pictures|music|videos|onedrive[^\\/\s]*|appdata|favorites|contacts)"
    r"[\\/]?\*?(?=\s|$)"
)
_LISTERS = frozenset({"get-childitem", "gci", "ls", "dir"})


def _deletes_user_folder(norm: str) -> bool:
    """A recursive delete whose target is one of the user's own folders as a whole."""
    for segment in _SEGMENT.split(norm):
        tokens = segment.split()
        names = [re.split(r"[\\/]", t)[-1].removesuffix(".exe") for t in tokens]
        first = next((i for i, name in enumerate(names) if name in _DELETE_COMMANDS), -1)
        if first < 0:
            continue
        args = tokens[first + 1:]
        recursive, _forced, slash_s = _flags(args)
        if (recursive or slash_s) and _USER_FOLDER.search(" ".join(args)):
            return True
    return False


_DELETE_METHOD = re.compile(r"\.delete\s*\(")


def _pipeline_deletes(later: list[str]) -> tuple[bool, bool]:
    """(deletes, recursively) for the commands after a lister in a pipeline: a delete command
    anywhere in them, also inside ``ForEach-Object { Remove-Item $_ }`` or ``% { $_.Delete() }``."""
    deletes = recursive = False
    for piece in later:
        tokens = [t for t in re.split(r"[\s{}();]+", piece) if t]
        names = [re.split(r"[\\/]", t)[-1].removesuffix(".exe") for t in tokens]
        if any(name in _DELETE_COMMANDS for name in names) or _DELETE_METHOD.search(piece):
            deletes = True
            recursive = recursive or _flags(tokens)[0] or "/s" in tokens or bool(_DELETE_METHOD.search(piece))
    return deletes, recursive


def _pipeline_wipes(norm: str) -> bool:
    """``Get-ChildItem <drive, system or user folder> -Recurse | Remove-Item``, also with the delete
    inside a ``ForEach-Object`` script block."""
    for line in norm.split("\n"):
        raw_pieces = line.split("|")
        pieces = [p.split() for p in raw_pieces]
        for i, tokens in enumerate(pieces):
            if not tokens or re.split(r"[\\/]", tokens[0])[-1] not in _LISTERS:
                continue
            args = tokens[1:]
            joined = " ".join(args)
            if not (_PRECIOUS_TARGET.search(joined) or _USER_FOLDER.search(joined)):
                continue
            deletes, deletes_recursively = _pipeline_deletes(raw_pieces[i + 1:])
            if deletes and (_flags(args)[0] or "/s" in args or deletes_recursively):
                return True
    return False


def _extra_denied(norm: str) -> str:
    """The kind of the first command-runner deny rule the normalised text breaks, or ``""``."""
    for kind, pattern in _EXTRA_RULES:
        if pattern.search(norm):
            return kind
    if _HKLM.search(norm) and _REG_WRITE.search(norm):
        return "registry"
    if _AUTOSTART.search(norm) and _FILE_WRITE.search(norm):
        return "persist"
    if _DOWNLOADS.search(norm) and _EXECUTES.search(norm):
        return "download"
    if _deletes_user_folder(norm) or _pipeline_wipes(norm):
        return "erase"
    return ""


# --------------------------------------------------------------------------- read-only commands
#
# Quiet mode runs these without asking, so the grammar is small on purpose: simple pipelines of
# allow-listed commands whose arguments are plain words, numbers, paths and literal strings. No
# variables, script blocks, sub-expressions, method or type calls, assignments or redirection to
# files; anything else asks. Whole command names, never "every Get-*": some Get- commands read
# secrets (Get-Content, Get-Clipboard, Get-BitLockerVolume) or reach other computers.

_PS_QUIET = frozenset({
    # what is on this PC
    "get-date", "get-location", "gl", "pwd", "get-childitem", "gci", "ls", "dir", "get-item", "gi",
    "get-process", "gps", "ps", "get-service", "gsv", "get-computerinfo", "get-volume",
    "get-disk", "get-partition", "get-physicaldisk", "get-psdrive", "gdr", "get-uptime", "get-timezone",
    "get-culture", "get-uiculture", "get-host", "get-hotfix", "get-netadapter", "get-netipaddress",
    "get-netipconfiguration", "get-netconnectionprofile", "get-printer", "get-ciminstance", "gcim",
    "get-wmiobject", "gwmi", "get-command", "gcm", "get-member", "gm", "get-alias", "gal",
    "test-path", "test-connection", "resolve-path", "rvpa", "split-path", "join-path",
    # shaping what an earlier command gave
    "where-object", "where", "?", "select-object", "select", "sort-object", "sort", "group-object", "group",
    "measure-object", "measure", "compare-object", "diff", "format-table", "ft", "format-list", "fl",
    "format-wide", "fw", "out-string", "convertto-json", "convertto-csv", "write-output", "echo", "write",
})
# Read-only, and still asked about in quiet mode: the values in the registry (HKCU:\Environment holds the user's
# environment variables, where API keys live) and what programs were started with (their command lines and environment,
# where passwords and tokens are passed). "cim_..." are the classes above Win32_Process and Win32_Environment.
_NOT_QUIET = re.compile(r"(?<![\w-])(?:hk(?:cu|lm|cr|u|cc|ey_\w+)|registry)\b|\bwin32_(?:process|startupcommand)\b|"
                        r"\bcim_\w+|commandline|startinfo|environment", re.I)
_PROCESS_AS_JSON = re.compile(r"\b(?:get-process|gps|ps)\b.*\bconvertto-json\b", re.I | re.S)  # its StartInfo goes along
# Parameters that make a read-only command do something else or reach another computer. PowerShell
# accepts any unambiguous start of a name ("-Onl" is -Online), so a start of one of these counts too.
_PS_BANNED_PARAMS = ("-online", "-outfile", "-outvariable", "-repair", "-membername", "-asjob", "-computername",
                     "-cn", "-cimsession", "-session", "-pssession", "-credential")
# Command Prompt and native programs that only read (with the argument rules below). findstr only
# searches text piped in; Select-String is in no list: files piped from Get-ChildItem make it read them.
_NATIVE_READ = frozenset({
    "where", "whoami", "hostname", "ipconfig", "systeminfo", "tasklist", "ping", "tracert", "nslookup", "netstat",
    "findstr",
})
_CMD_READ = _NATIVE_READ | {"dir", "echo", "ver"}
_CMD_SAFE_VARIABLES = ("userprofile", "username", "userdomain", "computername", "systemroot", "windir",
                       "systemdrive", "homedrive", "homepath", "temp", "tmp", "appdata", "localappdata",
                       "programdata", "programfiles", "public", "onedrive", "date", "time", "errorlevel")
# No "cd": %CD% is the working folder, which the caller chooses, and a folder name may hold "& x &".
_IPCONFIG_READ_ARGS = frozenset({"/all", "-all", "/displaydns", "-displaydns", "/?", "-?", "/allcompartments"})
_REMOTE_SWITCHES = frozenset({"/s", "/u", "/p", "-s", "-u", "-p"})  # tasklist and systeminfo asking another computer

_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
_QUOTES = {**dict.fromkeys(map(ord, "\u2018\u2019\u201a\u201b"), "'"), **dict.fromkeys(map(ord, "\u201c\u201d\u201e"), '"')}
# Characters that start code PowerShell runs or a redirection: variables, sub-expressions, script
# blocks, types, splatting, calls, assignments, comments and files.
_PS_CODE_CHARS = frozenset("$@&()[]{}=<>#`")
# A network share (Windows signs in to the server just by looking) or a drive of secrets.
# "::" is a provider-qualified path (Environment::, Variable::) and Win32_Environment lists the
# environment variables, where API keys often live.
_UNSAFE_WORD = re.compile(r"\\\\|//|(?<![\w-])(?:env|variable|function|alias|wsman)\s*:|::|\bwin32_environment\b",
                          re.I)


def _names_secret(words: list[str]) -> bool:
    """Does any argument name a key, a password store or a credentials folder (~\\.ssh, id_rsa)?"""
    from .files import is_secret_file

    for word in words:
        word = word.strip().strip("'\"")
        if not word:
            continue
        # "/x" is a path in PowerShell and a switch to a native program, and a switch may carry a
        # value (-Path:~\.ssh, /c:id_rsa): the word and its value are both checked.
        candidates = [word]
        if word[0] in "-/" and ":" in word:
            candidates.append(word.split(":", 1)[1])
        for candidate in candidates:
            try:
                if candidate and is_secret_file(Path(candidate)):
                    return True
            except (ValueError, OSError):
                return True
    return False


def _normalise(text: str) -> str:
    """Look-alike dashes and quotes made plain (PowerShell reads them as the plain ones)."""
    return unicodedata.normalize("NFKC", text).translate(_DASHES).translate(_QUOTES).replace("\r\n", "\n").replace("\r", "\n")


def _split_ps_strings(text: str) -> tuple[str, list[str]] | None:
    """(code with each quoted string as ``'<n>'``, its index in the strings' contents); None when
    unsure (an unterminated string, or a double-quoted one that expands variables or escapes)."""
    out: list[str] = []
    literals: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while True:
                j = text.find(c, j)
                if j < 0:
                    return None  # unterminated
                if j + 1 < n and text[j + 1] == c:
                    j += 2  # a doubled quote is a quote inside the string
                    continue
                break
            body = text[i + 1:j]
            if c == '"' and ("$" in body or "`" in body):
                return None  # "...$x..." and "...$(...)..." run code inside the string
            out.append(f"'{len(literals)}'")
            literals.append(body)
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out), literals


def _bans_param(token: str, banned: tuple[str, ...]) -> bool:
    name = token.split(":", 1)[0]
    return len(name) >= 2 and any(b.startswith(name) for b in banned)


_PS_LITERAL = re.compile(r"'(\d+)'")


def _ps_command_ok(name: str, args: list[str], piped: bool, literals: list[str] | None = None,
                   also: frozenset[str] = frozenset()) -> bool:
    if any(ch in name for ch in "\\/:") or name in (".", "&"):
        return False  # a path, a drive, a scoped name, dot-sourcing or a call
    native = name.removesuffix(".exe")
    if native in _NATIVE_READ and (name.endswith(".exe") or name not in _PS_QUIET):
        # A native program gets a quoted string's contents: "/s" is a switch to it.
        given = [_PS_LITERAL.sub(lambda m: (literals or [])[int(m.group(1))].lower()
                                 if int(m.group(1)) < len(literals or []) else m.group(0), a) for a in args]
        return _native_args_ok(native, given, piped)
    if name not in _PS_QUIET and name not in also:
        return False
    return not any(a == "--%" or (a.startswith("-") and _bans_param(a, _PS_BANNED_PARAMS)) for a in args)


def _native_args_ok(name: str, args: list[str], piped: bool = False) -> bool:
    if name == "ipconfig":
        return all(a in _IPCONFIG_READ_ARGS for a in args)
    if name == "hostname":
        return not args  # with an argument it tries to rename the PC
    if name in ("tasklist", "systeminfo"):
        return not any(re.split(r"[:=]", a.strip().strip('"'), maxsplit=1)[0] in _REMOTE_SWITCHES for a in args)
    if name == "findstr":
        return _findstr_ok(args, piped)
    return True


def _findstr_ok(args: list[str], piped: bool) -> bool:
    """findstr only searching what is piped in: no file names, no switches that read files."""
    if not piped:
        return False  # given a file name, it reads the file
    others = 0
    explicit = False  # /c:"text" gives the search text, so every other word is a file name
    for arg in args:
        arg = arg.strip().strip('"')
        if len(arg) > 1 and arg[0] in "/-":
            letters = arg[1:].split(":", 1)[0]
            if any(ch in letters for ch in "fgd"):
                return False  # /f: /g: /d: (also -g:, /rg:) read file lists, search texts and folders
            explicit = explicit or "c" in letters
        else:
            others += 1
    return others <= (0 if explicit else 1)


def ps_read_only(text: str, also: frozenset[str] = frozenset()) -> bool:
    """Is this whole PowerShell text simple and read-only? Conservative: unsure means no.

    ``also``: more command names that only read, on top of the quiet list (``answers_only``)."""
    norm = _normalise(text)
    split = _split_ps_strings(norm)
    if split is None:
        return False
    code, literals = split
    code = code.lower()
    if any(ch in _PS_CODE_CHARS for ch in code) or "::" in code:
        return False
    if any(ord(ch) > 126 or (ord(ch) < 32 and ch not in "\n\t") for ch in code):
        return False
    if any(_UNSAFE_WORD.search(s) for s in literals) or _UNSAFE_WORD.search(code):
        return False
    words: list[str] = list(literals)
    for statement in re.split(r"[;\n]", code):
        if not statement.strip():
            continue
        for index, segment in enumerate(statement.split("|")):
            tokens = segment.split()
            if not tokens or not _ps_command_ok(tokens[0], tokens[1:], index > 0, literals, also):
                return False
            words += [t for t in tokens[1:] if not _PS_LITERAL.fullmatch(t)]
    return not _names_secret(words)


def cmd_read_only(text: str, also: frozenset[str] = frozenset()) -> bool:
    """Is this whole Command Prompt line simple and read-only? Conservative: unsure means no.

    ``also``: more command names that only read, on top of the quiet list (``answers_only``)."""
    norm = (text or "").strip()
    # cmd reads the line exactly as typed: a curly or fullwidth quote is no quote to it, so
    # nothing is made plain here, and any character outside printable ASCII means no.
    if not norm or any(ord(ch) > 126 or ord(ch) < 32 for ch in norm):
        return False
    low = norm.lower()
    # cmd expands %VARIABLES% everywhere, inside quotes too, and re-reads the result: a "&" in one
    # would start a command. Only well-known variables whose values are folders and names.
    if "%" in re.sub(r"%(?:" + "|".join(_CMD_SAFE_VARIABLES) + r")%", "", low):
        return False
    # "2>nul" is the only redirection, matched on the line as typed: a quote right after it
    # (>nul"x.bat") makes cmd write a file, so it is not stripped and the ">" refuses the line.
    low = re.sub(r"(?<![^\s])[12]?>\s*nul(?=\s|$)", " ", low)
    parts = low.split('"')
    if len(parts) % 2 == 0:
        return False  # unbalanced quotes
    if any(_UNSAFE_WORD.search(p) for p in parts):
        return False
    # Quoted text is literal to cmd (separators inside it do nothing).
    code = " ".join(p if i % 2 == 0 else " x " for i, p in enumerate(parts))
    if any(ch in code for ch in "^()<>!`"):
        return False
    # The same line with each quoted piece as a marker, so a program's arguments are what it gets.
    marked_code = "".join(p if i % 2 == 0 else f"\x01{i}\x01" for i, p in enumerate(parts))
    pieces = re.split(r"(&&|\|\||[&|])", marked_code)
    words: list[str] = []
    for index in range(0, len(pieces), 2):
        segment = pieces[index].strip().lstrip("@").strip()
        if not segment:
            return False  # "a & & b", a trailing separator
        m = re.match(r"([^\s/]+)(.*)$", segment)
        if not m:
            return False
        name, rest = m.group(1), m.group(2)
        args = [re.sub(r"\x01(\d+)\x01", lambda q: parts[int(q.group(1))], a) for a in rest.replace("/", " /").split()]
        if name.endswith(".exe"):
            name = name[:-4]
        if any(ch in name for ch in "\\:.\x01") or (name not in _CMD_READ and name not in also):
            return False
        if not _native_args_ok(name, args, piped=index > 0 and pieces[index - 1] == "|"):
            return False
        words += args
    return not _names_secret(words)


# Commands that only read files: never quiet (a file may hold anything), but they change nothing, so a
# command made of them answers a question instead of making a change (``answers_only``). Secret files are
# still refused by the parsers (``_names_secret``), which only makes such a command "unsure".
_PS_READS_FILES = frozenset({"get-content", "gc", "cat", "type", "get-filehash", "select-string", "sls",
                             "get-itemproperty", "gp"})
_CMD_READS_FILES = frozenset({"type", "tree", "vol"})


def answers_only(command: str, shell: str) -> bool:
    """Does ``command`` change nothing by its nature (``Get-*`` readers, ``dir``, ``type``, ``where``,
    ``ipconfig``, ``systeminfo``)? Then its output is its result: "done" means "answered", and no read-back
    is needed (``brain.evidence``). Decided by the same conservative parsers as quiet mode, with the file
    readers added: anything they are unsure of may change something, and is not confirmed by exit code 0."""
    if not (command or "").strip() or len(command) > MAX_COMMAND_CHARS:
        return False
    if shell == "cmd":
        return cmd_read_only(command, _CMD_READS_FILES)
    return ps_read_only(command, _PS_READS_FILES)


# --------------------------------------------------------------------------- risk


def _shown(command: str) -> str:
    text = (command or "").strip()
    return text if len(text) <= SHOWN_CHARS else text[:SHOWN_CHARS].rstrip() + "\u2026"


def _shell_of(args: dict[str, Any]) -> str:
    """The shell to run in: the one asked for, except that an install line runs in the shell it is written
    for (Command Prompt's ``curl … -o install.cmd && install.cmd`` fails in PowerShell, ``irm | iex`` in cmd)."""
    script = install_script(str(args.get("command") or ""))
    if script is not None and script.shell in SHELLS:
        return script.shell
    shell = str(args.get("shell") or "powershell").strip().lower()
    return shell if shell in SHELLS else "powershell"


def _policy(ctx: SkillContext | None) -> str:
    policy = getattr(getattr(ctx, "settings", None), "command_policy", "ask")
    return policy if policy in ("ask", "quiet") else "ask"  # an unknown value never loosens anything


# PowerShell carries a line on with a backtick or a pipe at its end: the deny rules read one line
# at a time, so they also see the lines joined.
_CONTINUATION = re.compile(r"`[^\S\n]*\n|(\|)[^\S\n]*\n")


def _joined(text: str) -> str:
    return _CONTINUATION.sub(lambda m: "| " if m.group(1) else " ", _normalise(text))


def _one_line(text: str) -> str:
    """Every line joined: PowerShell reads ``Stop-Service -Name (<newline>'WinDefend'<newline>)`` and
    a decode on one line with ``iex`` on the next as one command, so the deny rules do too."""
    return re.sub(r"\s*\n\s*", " ", _joined(text))


# winget changing what is installed, with its short forms (add, update, remove, rm): apps.install does that.
_WINGET_CHANGE = re.compile(r"(?:^|[\s;&|(`'\"])(?:[\w:\\.%$-]*[\\/])?winget(?:\.exe)?['\"]?\s+"
                            r"(?:install|add|upgrade|update|uninstall|remove|rm|import)\b", re.I)
USE_APPS_INSTALL = N_("Installing, updating or removing a program goes through apps.install, not a winget command: it "
                      "finds the exact package id with winget's search and shows its publisher before you say yes.")  # tr: why Voxling does not run a "winget install" command; keep "apps.install" and "winget"


# Commands that ask another computer or a website: refused in "On this PC only". A program not named here may go
# online too, which is one reason why every command that is not plainly read-only is shown to the user first.
_ONLINE = re.compile("|".join((
    _FETCHERS,
    _words(r"(?:ping|tracert|pathping|nslookup|telnet|ftp|sftp|scp|ssh|bitsadmin|winget|choco|scoop|npx|uvx)(?:\.exe)?|"
           r"start-bitstransfer|test-connection|test-netconnection|tnc|resolve-dnsname|send-mailmessage|"
           r"new-webserviceproxy|invoke-command|enter-pssession|new-pssession|update-help"),
    r"\b(?:install|update|find|save)-(?:module|script|package|psresource)\b",
    r"\bnet\.(?:webclient|sockets|http|webrequest|networkinformation|dns)\b",
    r"\bgit(?:\.exe)?\s+(?:[^\n|;&]*\s)?(?:clone|pull|push|fetch|ls-remote)\b",
    r"\b(?:pip3?|npm|pnpm|yarn|uv|cargo|conda|dotnet|gem|go|ollama|docker)(?:\.exe)?\s+(?:[^\n|;&]*\s)?"
    r"(?:install|add|update|upgrade|download|get|pull|push|publish|search|restore)\b",
    r"\b(?:https?|ftps?)://",
    r"(?<![\w:\\])\\\\[\w.\-]+\\",  # a network share
)), re.I)
_HOST = re.compile(r"(?:https?://)?(?:\[[0-9a-f:]+\]|[\w-]+(?:\.[\w-]+)+|\blocalhost\b)", re.I)


def goes_online(command: str) -> bool:
    """``command`` asks another computer (ping, nslookup, a download); not when every address in it is this PC's
    own ("curl http://localhost:8000/health")."""
    from voxling.core.private import on_this_pc

    text = _one_line(command or "")
    if not _ONLINE.search(text):
        return False
    hosts = [h for h in _HOST.findall(text) if not h.lower().endswith(".exe")]
    return not hosts or not all(on_this_pc(h if "://" in h else f"http://{h}") for h in hosts)


def command_risk(command: str, shell: str = "powershell", policy: str = "ask") -> Risk:
    """The risk of running ``command`` in ``shell`` under the user's command policy."""
    from voxling.core import private

    text = command or ""
    if not text.strip():
        return Risk("deny", N_("There is no command to run."), "command")
    if private.local_only() and goes_online(text):
        return Risk("deny", private.BLOCKED, "network")
    if len(text) > MAX_COMMAND_CHARS:
        return Risk("deny", fmt("This command is longer than {limit} characters, so Voxling will not run it.",
                                limit=MAX_COMMAND_CHARS), "command")
    if _WINGET_CHANGE.search(_one_line(text)):
        # A guessed id ran once ("winget install xai.grok"; the real one is xAI.GrokBuild): apps.install searches.
        return Risk("deny", USE_APPS_INSTALL, "install")
    script = install_script(text)
    if script is not None:
        # A download-and-run install line, read whole (``core.installs``): a publisher's own site asks,
        # anything else is refused with the safe way to do it instead.
        if script.official:
            return Risk("confirm", install_ask(script), "command")
        return Risk("deny", install_refusal(script), "system")
    refusal = download_refusal(text)
    if refusal:  # download-and-run inside a longer command: the same reason as typing it into a terminal
        return Risk("deny", refusal, "system")
    verdict = None
    for candidate in dict.fromkeys((text, _joined(text), _one_line(text))):
        found = _text_verdict(candidate, "run")
        if found is not None and found.decision == "deny":
            reason = found.reason
            if _denied_kind(_shell_text(candidate)) == "download":
                reason = join(reason, INSTALL_ALTERNATIVE)
            return Risk("deny", reason, found.risk or "system")
        verdict = verdict or found
        kind = _extra_denied(_shell_text(candidate))
        if kind:
            reason = _EXTRA_REASONS.get(kind) or _DENY_REASONS[kind]
            refusal = fmt(_REFUSALS["run"], reason=marked(reason))
            return Risk("deny", join(refusal, INSTALL_ALTERNATIVE) if kind == "download" else refusal, "system")
    if policy == "quiet" and verdict is None:
        read_only = cmd_read_only(text) if shell == "cmd" else ps_read_only(text)
        if read_only and not _NOT_QUIET.search(_normalise(text)) and not _PROCESS_AS_JSON.search(_normalise(text)):
            return SAFE
    ask = _ask(text, shell)
    if verdict is not None:  # a recursive delete: say so first
        ask = join(verdict.reason, ask)
    return Risk("confirm", ask, "command", verdict.reason if verdict is not None else "")


def _ask(text: str, shell: str) -> str:
    """The question for the user: the exact command (its start, when it is long)."""
    if shell == "cmd":
        ask = fmt("Voxling will run this Command Prompt command: {command}", command=_shown(text))  # tr: {command} is the exact command
    else:
        ask = fmt("Voxling will run this PowerShell command: {command}", command=_shown(text))  # tr: {command} is the exact command
    if len(text.strip()) > SHOWN_CHARS:  # said first, where a short confirmation still shows it
        ask = join(fmt("This command is long ({count} characters), so only its start is shown.",
                       count=len(text.strip())), ask)
    if classify(text) == BASH:
        ask = join(ask, N_("It looks like a Linux or Mac (bash) command, so it may not work on Windows."))
    return ask


_CMD_SPECIAL = frozenset("&|<>^%!()")


def _cwd_risk(args: dict[str, Any], ctx: SkillContext) -> tuple[Risk | None, Path | None]:
    """``(refusal or None, the folder)`` for the ``cwd`` asked for; ``(None, None)`` when none was."""
    raw = str(args.get("cwd") or "").strip()
    if not raw:
        return None, None
    try:
        cwd = ctx.resolve_path(raw)
    except UnsafePath as exc:
        return Risk("deny", exc.message, "command"), None
    except (ValueError, OSError):
        return Risk("deny", N_("The folder to run the command in does not exist."), "command"), None
    from .files import in_secret_folder

    if in_secret_folder(cwd):
        return Risk("deny", N_("Voxling will not run commands in a folder of passwords, keys or its own data."),
                    "command"), cwd
    if _shell_of(args) == "cmd" and any(ch in _CMD_SPECIAL for ch in str(cwd)):
        # %CD% and anything that reads the folder name would hand cmd an "&" or a "|" to run
        return Risk("deny", N_("Voxling will not run a Command Prompt command in a folder whose name has "
                               "any of & | < > ^ % ! ( ). Use PowerShell there."), "command"), cwd
    if _AUTOSTART.search(str(cwd).lower() + "\\"):
        # a file a command writes here starts with Windows (the deny rules only see the command's text)
        return Risk("deny", fmt(_REFUSALS["run"], reason=marked(_EXTRA_REASONS["persist"])), "command"), cwd
    return None, cwd


CHECK_REFUSED = N_("Voxling runs a check after a command only when the check just reads (such as Test-Path or "
                   "Get-ChildItem), so it will not run this one.")  # tr: why a step did not work


def _check_of(args: dict[str, Any]) -> str:
    return str(args.get("check") or "").strip()


def check_risk(check: str, shell: str, policy: str) -> Risk | None:
    """The risk of the read-back ``check`` (None when there is none): it must only read, so it is refused
    otherwise; in quiet mode it runs quietly only when it is a quiet command itself."""
    if not check:
        return None
    if not answers_only(check, shell):
        return Risk("deny", CHECK_REFUSED, "command")
    risk = command_risk(check, shell, policy)
    if risk.level == "deny":
        return risk
    return SAFE if risk.level == "safe" else Risk("confirm", "", "command")


def _with_check(risk: Risk, args: dict[str, Any], policy: str) -> Risk:
    """``risk`` of the command, with its read-back check: a check that changes things is refused, and the
    question shows the check too."""
    checked = check_risk(_check_of(args), _shell_of(args), policy)
    if checked is None or risk.level == "deny":
        return risk
    if checked.level == "deny":
        return checked
    then = fmt("Then it runs this check, which only reads: {check}", check=_shown(_check_of(args)))  # tr: {check} is the exact command
    if risk.level == "safe" and checked.level == "safe":
        return risk
    reason = risk.reason if risk.level != "safe" else _ask(str(args.get("command") or ""), _shell_of(args))
    return Risk("confirm", join(reason, then), "command", risk.spoken)


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    refused, cwd = _cwd_risk(args, ctx)
    if refused is not None:
        return refused
    risk = _with_check(command_risk(str(args.get("command") or ""), _shell_of(args), _policy(ctx)), args, _policy(ctx))
    if risk.level == "deny":
        return risk
    run = fmt("Run {command}.", command=_shown(str(args.get("command") or "")))  # tr: said aloud, and then "Shall I?"; {command} is the exact command
    run = join(run, risk.spoken) if risk.spoken else run  # a recursive delete: that too is said
    if cwd is None:
        return Risk(risk.level, risk.reason, risk.kind, run, permission="run") if risk.level == "confirm" else risk
    from .files import area

    if risk.level == "safe" and not area(cwd, ctx):
        return risk  # quiet mode: a read-only command in an ordinary folder
    if risk.level == "safe":  # in a system or another app's folder even a quiet command asks
        risk = _with_check(Risk("confirm", _ask(str(args.get("command") or ""), _shell_of(args)), "command"),
                           args, "ask")
    where = fmt("It runs in the folder {folder}.", folder=str(cwd))
    return Risk(risk.level, join(risk.reason, where), risk.kind, join(run, where), permission="run")


def _describe(args: dict[str, Any]) -> str:
    command = _shown(str(args.get("command") or ""))
    if _shell_of(args) == "cmd":
        return fmt("Run this Command Prompt command, hidden: {command}", command=command)
    return fmt("Run this PowerShell command, hidden: {command}", command=command)


# --------------------------------------------------------------------------- running

# Reads the command from stdin as UTF-8 and runs it as one script block, so the text is never
# re-parsed as command-line arguments. No double quotes here: the line survives any quoting.
_PS_BOOTSTRAP = (
    "$ProgressPreference='SilentlyContinue';"
    "[Console]::InputEncoding=[Text.UTF8Encoding]::new($false);"
    "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
    "$OutputEncoding=[Text.UTF8Encoding]::new($false);"
    "$voxlingCommand=[Console]::In.ReadToEnd();"
    "$global:LASTEXITCODE=0;$Error.Clear();"
    "try{. ([scriptblock]::Create($voxlingCommand))}catch{[Console]::Error.WriteLine($_.ToString());exit 1};"
    "if($global:LASTEXITCODE){exit $global:LASTEXITCODE};if($Error.Count){exit 1};exit 0"
)


def _system_root() -> str:
    return os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"


def _powershell_exe() -> str:
    path = os.path.join(_system_root(), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(path):
        return path
    return shutil.which("powershell.exe") or "powershell.exe"


def _cmd_exe() -> str:
    path = os.path.join(_system_root(), "System32", "cmd.exe")
    return path if os.path.isfile(path) else (shutil.which("cmd.exe") or "cmd.exe")


def build_invocation(command: str, shell: str) -> tuple[list[str] | str, bytes | None]:
    """(what to start, bytes for stdin). PowerShell: an argument list and the command on stdin.
    Command Prompt: the documented ``cmd /d /s /c "<command>"`` line (``/s`` removes only the
    outer quotes; the command is read exactly as typed)."""
    if shell == "cmd":
        return f'"{_cmd_exe()}" /d /s /c "{command}"', None
    argv = [_powershell_exe(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-Command", _PS_BOOTSTRAP]
    return argv, command.encode("utf-8")


class _Collector(threading.Thread):
    """Reads a pipe to the end, keeping the first ``cap`` bytes."""

    def __init__(self, stream, cap: int) -> None:
        super().__init__(name="voxling-command-pipe", daemon=True)
        self.stream, self.cap = stream, cap
        self.kept = bytearray()
        self.total = 0

    def run(self) -> None:
        try:
            while True:
                chunk = self.stream.read1(4096) if hasattr(self.stream, "read1") else self.stream.read(4096)
                if not chunk:
                    break
                self.total += len(chunk)
                room = self.cap - len(self.kept)
                if room > 0:
                    self.kept += chunk[:room]
        except (OSError, ValueError):
            pass


def _oem_codec() -> str:
    if sys.platform == "win32":
        try:
            return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
        except Exception:
            pass
    return "cp437"


def decode_output(data: bytes) -> str:
    """Bytes from a console program as text: UTF-8 when it is, else the OEM code page; never raises."""
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8):]
    try:
        # Not final: a character cut in half by the cap is dropped, not an error.
        text = codecs.getincrementaldecoder("utf-8")().decode(data, final=False)
    except UnicodeDecodeError:
        try:
            text = data.decode(_oem_codec(), errors="replace")
        except LookupError:
            text = data.decode("latin-1")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    return text.rstrip().lstrip("\n")


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        subprocess.run([os.path.join(_system_root(), "System32", "taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=CREATE_NO_WINDOW, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _child_environment() -> dict[str, str]:
    # Command Prompt otherwise looks for "whoami" or "ping" in the working folder first, so a
    # whoami.bat sitting in Downloads would run instead of Windows' own program. Set once, whatever
    # its case already was: two names that differ only in case make PowerShell's Start-Process fail
    # ("Item has already been added").
    env = {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return env


def run_command(command: str, shell: str, cwd: str, timeout_s: float,
                stop: threading.Event | None = None) -> dict[str, Any]:
    """Run one command hidden. Blocking. Returns exit code, decoded output and flags.

    ``stop`` set (Esc twice, the call given up) ends the command and everything it started.

    The command runs in a Windows Job Object (``voxling.win.jobs``): a timeout or a stop ends every
    program in it, including ones started detached or whose parent already exited, and makes sure
    the job is empty (``Job.end_all``); ``still_running`` counts any that would not end. Programs
    still running after a command that finished on its own are settled by ``settle_leftovers``: a
    visible window or a program started on purpose stays (``left_open``) until Voxling quits, when
    Windows closes the job and ends it; hidden leftovers are closed (``closed_background``).
    Without a job (logged), ``taskkill /T`` is the fallback."""
    target, stdin_bytes = build_invocation(command, shell)
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= _STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = _SW_HIDE
    t0 = time.monotonic()
    proc, job = popen_in_job(
        target,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_child_environment(),
        creationflags=CREATE_NO_WINDOW,
        startupinfo=startupinfo,
        close_fds=True,
    )
    out, err = _Collector(proc.stdout, OUTPUT_CAP), _Collector(proc.stderr, OUTPUT_CAP)
    out.start()
    err.start()
    if stdin_bytes is not None and proc.stdin is not None:
        def feed() -> None:
            try:
                proc.stdin.write(stdin_bytes)
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        threading.Thread(target=feed, name="voxling-command-stdin", daemon=True).start()
    timed_out = stopped = False
    still_running = 0
    deadline = t0 + timeout_s
    while True:
        try:
            proc.wait(timeout=max(0.0, min(0.1, deadline - time.monotonic())))
            break
        except subprocess.TimeoutExpired:
            stopped = stop is not None and stop.is_set()
            timed_out = not stopped and time.monotonic() >= deadline
            if stopped or timed_out:
                # Everything the command started must end, not only its own tree: the job is ended, asked
                # until it is empty, and what is left is ended by id (``Job.end_all``).
                if job is not None:
                    still_running = job.end_all()
                if job is None or still_running:
                    _kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                break
    extra: dict[str, int] = {"still_running": still_running} if still_running else {}
    if job is not None:
        if stopped or timed_out:
            job.close()
        else:
            extra = settle_leftovers(job, command, shell)  # before the pipes: a closed program lets them go
    # A program the command started may keep the pipes open: wait a moment, not for ever.
    for reader in (out, err):
        reader.join(timeout=1.5)
    seconds = time.monotonic() - t0
    return {
        "exit_code": proc.returncode,
        "stdout": decode_output(bytes(out.kept)),
        "stderr": decode_output(bytes(err.kept)),
        "stdout_truncated": out.total > len(out.kept),
        "stderr_truncated": err.total > len(err.kept),
        "timed_out": timed_out,
        "stopped": stopped,
        "seconds": round(seconds, 2),
        **extra,
    }


WINDOW_WAIT_S = 1.5  # how long a program a finished command left may take to show its window

# Words that start a program on purpose: PowerShell's Start-Process (saps, start), Command Prompt's start
# (also start /b), and opening a file or folder in its app (Invoke-Item, ii).
_STARTS_PROGRAM = re.compile(_words(r"start-process|saps|start|invoke-item|ii"))


def starts_program(command: str) -> bool:
    """Was ``command`` clearly meant to start a program (one that may keep running after it, even hidden)?"""
    return bool(_STARTS_PROGRAM.search(_normalise(command or "").lower()))


def settle_leftovers(job: Any, command: str, shell: str) -> dict[str, int]:
    """Decide what happens to programs still running in ``job`` after its command finished on its own.

    The rule (audit M3):

    * A window the user can see (the command opened Notepad or a browser on purpose): left running, and the
      receipt says "Left open". Its helpers stay with it (a browser's hidden processes are part of it).
    * A program the command clearly started on purpose (``Start-Process``, ``start``, ``start /b``,
      ``Invoke-Item``): left running too, even hidden (a server it was asked to start).
    * Anything else is a hidden background program the command left behind (a helper, a daemon of a tool):
      it is closed now, with the whole job, and only the model hears about it.

    A program a window is expected from gets ``WINDOW_WAIT_S`` to show one. Kept programs still end when
    Voxling quits: their job stays open until then (``keep_until_quit``), and Windows ends it when Voxling's
    handle closes, which is the safety net of v0.1.1. Returns ``left_open``, ``closed_background`` and
    ``still_running`` counts (only those above 0)."""
    if job.active() == 0:
        job.close()
        return {}
    if not starts_program(command):
        deadline = time.monotonic() + WINDOW_WAIT_S
        while not job.has_visible_window():
            if job.active() == 0:
                job.close()
                return {}
            if time.monotonic() >= deadline:
                before = job.active()
                left = job.end_all()
                job.close()
                log.info("a finished command left %d hidden programs running; closed them (%d would not end)",
                         before, left)
                out = {"closed_background": max(0, before - left), "still_running": left}
                return {k: v for k, v in out.items() if v}
            time.sleep(0.1)
    count = job.active()
    keep_until_quit(job)  # "Start-Process notepad" keeps Notepad open, until Voxling quits
    return {"left_open": count} if count else {}


def _working_folder(args: dict[str, Any], ctx: SkillContext) -> Path:
    raw = str(args.get("cwd") or "").strip()
    if raw:
        return ctx.resolve_path(raw)
    documents = ctx.known_folder("Documents")
    if documents.is_dir():
        return documents
    return documents.parent


async def _run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    command = str(args.get("command") or "")
    shell = _shell_of(args)
    name = _SHELL_NAMES[shell]
    if not command.strip():
        return SkillResult(False, "No command was given.", error=N_("There is no command to run."))
    if len(command) > MAX_COMMAND_CHARS:
        return SkillResult(False, "The command is too long.",
                           error=fmt("This command is longer than {limit} characters, so Voxling will not run it.",
                                     limit=MAX_COMMAND_CHARS))
    refused = command_risk(command, shell, "ask")
    if refused.level == "deny":  # the caller checks risk first; this is a second lock on the same door
        return SkillResult(False, "Voxling's safety rules refuse this command.", error=refused.reason)
    check, expect = _check_of(args), str(args.get("expect") or "").strip()
    checked = check_risk(check, shell, "ask")
    if checked is not None and checked.level == "deny":
        return SkillResult(False, "The check must be a command that only reads (Test-Path, Get-ChildItem, "
                           "Get-Content, dir, type); nothing ran.", error=checked.reason)
    if shell == "cmd" and ("\n" in command.strip() or "\r" in command.strip()):
        return SkillResult(False, "Command Prompt runs one line; use PowerShell for several lines.",
                           error=N_("Command Prompt runs one line at a time. Use PowerShell for several lines."))
    try:
        timeout = float(args.get("timeout_s") or DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    timeout = max(1.0, min(float(MAX_TIMEOUT_S), timeout))
    script = install_script(command)
    if script is not None and script.official:
        timeout = float(INSTALL_TIMEOUT_S)  # it downloads a whole program
    refused, _folder = _cwd_risk(args, ctx)
    if refused is not None and refused.level == "deny":  # again here: the risk check may have been skipped
        return SkillResult(False, "Voxling will not run a command in that folder.", error=refused.reason)
    try:
        cwd = _working_folder(args, ctx)
    except ValueError:
        cwd = None
    if cwd is None or not cwd.is_dir():
        return SkillResult(False, "The working folder does not exist.",
                           error=N_("The folder to run the command in does not exist."))
    if sys.platform != "win32":
        return SkillResult(False, "Commands can only run on Windows.", error=N_("Commands can only run on Windows."))
    stop = threading.Event()
    try:
        res = await asyncio.to_thread(run_command, command, shell, str(cwd), timeout, stop)
    except asyncio.CancelledError:
        stop.set()  # the thread lives on after a cancel: tell it to end the process tree now
        raise
    except OSError as exc:
        log.warning("the %s process could not start (error %s)", shell, getattr(exc, "winerror", None) or exc.errno)
        return SkillResult(False, f"{name} could not be started.",
                           error=fmt("Windows could not start {shell}.", shell=name))
    # Counts and timings only: never the command or what it printed.
    log.info("command ran: shell=%s exit=%s timed_out=%s stopped=%s %.2f s, %d/%d chars out/err", shell,
             res["exit_code"], res["timed_out"], res.get("stopped"), res["seconds"], len(res["stdout"]),
             len(res["stderr"]))
    data = {"shell": shell, "cwd": str(cwd), "kind": classify(command), **res}
    left = _running_note(res)
    if script is not None and script.official and not res.get("stopped"):
        return _installed(script, timeout, data, res)
    if res.get("stopped"):
        return SkillResult(False, f"The {name} command was stopped before it finished.{left}", data,
                           error=N_("The command was stopped before it finished."))
    if res["timed_out"]:
        return SkillResult(False, f"The {name} command was stopped after {timeout:g} s because it took too long.{left}",
                           data,
                           error=fmt("The command took longer than {seconds} seconds, so Voxling stopped it.",
                                     seconds=f"{timeout:g}"))
    code = res["exit_code"]
    cut = " The output was cut short." if res["stdout_truncated"] or res["stderr_truncated"] else ""
    if code != 0:
        return SkillResult(False, f"The {name} command ended with exit code {code}.{cut}{_running_note(res)}", data,
                           error=fmt("The command ended with exit code {code}.", code=code))
    finished = f"The {name} command finished (exit code 0) in {res['seconds']:g} s.{cut}{_running_note(res)}"
    if classify(command) == BASH:
        finished += f" Note: the command is {KIND_FOR_MODEL[BASH]}."
    if answers_only(command, shell):
        # It changes nothing by its nature: its output is the answer, and "done" means "answered".
        return SkillResult(True, f"{finished} It only reads, so its output is the answer.", data, read_only=True)
    if not check:
        # Exit code 0 is the command's own report that it finished, not a sign the change happened: the run
        # stays "finished, not confirmed" (the runner adds data.unconfirmed) until a check confirms it.
        return SkillResult(True, f"{finished} The exit code does not prove the change happened.", data)
    return await _read_back(finished, data, check, expect, shell, str(cwd), timeout, stop)


CHECK_TIMEOUT_S = 20

# PowerShell runs hidden with -NonInteractive: an installer that asks a question fails with this.
_NEEDS_ANSWER = re.compile(r"noninteractive|read and prompt functionality is not available", re.I)


def _installed(script: InstallScript, timeout: float, data: dict[str, Any], res: dict[str, Any]) -> SkillResult:
    """The result of an official install script, by evidence, not by its exit code: is the program on disk (where
    its installer puts it, on the registry PATH, on this process's PATH), does ``<program> --version`` answer when
    started by its full path, will a new window find it, and is it signed in. An installer whose last step needed a
    sign-in ends with exit code 1 although the program is there (20 Dec 2026: Grok Build 2.0.25 was installed and
    the run said "failed")."""
    names, places = program_for(script)
    found = find_program(names, places) if names else ""
    check = check_install(names, places, found=found) if names else InstallCheck("the program", "")
    data["installed_from"] = script.host
    added = path_after_install()  # its new PATH, for Voxling's own commands and every window opened from now on
    if added:
        data["path_added"] = added
    if found:
        data["program"] = found
        data["version"] = check.version
        data["on_path"] = check.saved_path
        if check.signed_in is not None:
            data["signed_in"] = check.signed_in
        if check.connection:
            data["connection"] = check.connection
    program = names[0] if names else "the program"
    there = "there" if found else "not there"
    code = res["exit_code"]
    if res["timed_out"] and not check.runs:
        return SkillResult(False, f"The installer ran longer than {timeout:g} s, so Voxling stopped it; "
                           f"{program} is {there}.", data,
                           error=fmt("The installer took longer than {seconds} seconds, so Voxling stopped it.",
                                     seconds=f"{timeout:g}"))
    if _NEEDS_ANSWER.search(str(res.get("stderr") or "")) and not check.runs:
        return SkillResult(False, "The installer wanted to ask the user something, which a hidden run cannot "
                           "answer. Offer to open PowerShell and paste the same command there (the user approves "
                           "it), or the user can run it themselves.", data,
                           error=N_("The installer wanted to ask you something, which Voxling cannot answer for "
                                    "you in the background."))
    if not names:
        if code != 0:
            return SkillResult(False, f"The install failed: the installer ended with exit code {code}; its output is "
                               "in data.stdout and data.stderr.", data,
                               error=fmt("The installer ended with exit code {code}.", code=code))
        return SkillResult(True, f"The installer from {script.host} finished (exit code 0). Voxling does not know "
                           "which program it installs, so it could not check.", data)
    if check.runs:
        return SkillResult(True, _installed_summary(check, code, res, bool(added)), data, verified=True,
                           seen=f"{check.command} {check.version} at {check.path}")
    if found and code == 0:
        # On disk where its installer puts it, but it did not answer --version: there, not proven to start.
        return SkillResult(True, f"The installer from {script.host} finished and {program} is installed at {found}, "
                           f"but it did not answer {program} --version, so Voxling could not check that it starts. "
                           + _path_words(check, bool(added)), data, verified=True, seen=f"{program} is at {found}")
    if found:
        return SkillResult(False, f"The install failed: the installer ended with exit code {code}, and {program} is "
                           f"on disk at {found} but does not start (it did not answer --version). Its output is in "
                           "data.stdout and data.stderr. Tell the user exactly that; never say it is installed.", data,
                           error=fmt("The installer ended with exit code {code}.", code=code))
    if code != 0:
        return SkillResult(False, f"The install failed: the installer ended with exit code {code}, and {program} is "
                           "not on this PC (not where its installer puts it, not on PATH). Its output is in "
                           "data.stdout and data.stderr. Tell the user exactly that; never say it is installed.", data,
                           error=fmt("The installer ended with exit code {code}.", code=code))
    return SkillResult(True, f"The installer from {script.host} finished (exit code 0), but {program} is not on "
                       "PATH or where its installer puts it, so it is not installed as far as Voxling can see.",
                       data, verified=False, seen=f"no {program} on PATH")


def _path_words(check: InstallCheck, refreshed: bool) -> str:
    """What the model tells the user about starting it by name: which windows find it now."""
    if not check.saved_path:
        return (f"Its folder is not on PATH, so typing {check.command} in a terminal does not find it; it starts by "
                f"its full path, {check.path}.")
    told = " Voxling told Windows about the new PATH." if refreshed else ""
    return (f"Its folder is on PATH.{told} Tell the user plainly: open a new PowerShell from the Start menu and type "
            f"{check.command}; a terminal inside another app (VS Code, the Claude app) keeps its old settings until "
            f"that app restarts. Or offer to run {check.command} for them (Voxling's own commands find it now).")


def _installed_summary(check: InstallCheck, code: int, res: dict[str, Any], refreshed: bool) -> str:
    """The true state, for the model to say: installed (and its version), needs a sign-in, where it starts."""
    head = f"{check.name} is installed (version {check.version}) at {check.path}."
    if code != 0 or res.get("timed_out"):
        ended = (f"the installer ran longer than allowed and was stopped" if res.get("timed_out")
                 else f"the installer ended with exit code {code}")
        head += (f" Although {ended}, the program is there and answers {check.command} --version, so the install "
                 "itself worked.")
        if check.signed_in is False:
            head += " Its last step most likely needed a sign-in, which a hidden run cannot do."
    sign = ""
    if check.signed_in is False:
        offer = (f" Offer to set up the {check.name} connection with connections.setup (app {check.connection}), "
                 "which signs them in." if check.connection else "")
        sign = (f" It is not signed in yet. Tell the user: \"{check.name} is installed (version {check.version}); it "
                f"now needs you to sign in.\"{offer}")
    return f"{head}{sign} {_path_words(check, refreshed)}"


def _programs(n: int) -> str:
    return f"{n} program{'s' if n != 1 else ''} it started"


def _running_note(res: dict[str, Any]) -> str:
    """What the command left running, for the model (the receipt says the same, ``brain.receipt``)."""
    parts = []
    if res.get("left_open"):
        n = int(res["left_open"])
        parts.append(f"It left {_programs(n)} open, as asked or with a window the user can see; "
                     f"{'it closes' if n == 1 else 'they close'} when Voxling quits.")
    if res.get("closed_background"):
        n = int(res["closed_background"])
        parts.append(f"Voxling closed {n} hidden program{'s' if n != 1 else ''} it left running in the background.")
    if res.get("still_running"):
        n = int(res["still_running"])
        parts.append(f"{_programs(n)} {'is' if n == 1 else 'are'} still running: Voxling could not end "
                     f"{'it' if n == 1 else 'them'}.")
    return "".join(" " + p for p in parts)


async def _read_back(finished: str, data: dict[str, Any], check: str, expect: str, shell: str, cwd: str,
                     timeout: float, stop: threading.Event) -> SkillResult:
    """Run the read-only ``check`` after a command that may have changed something.

    The change counts as read back (``verified``) only when the check exits 0 and its output contains
    ``expect``; when it does not, the change is not there (the runner reports the call as failed). A check
    with no ``expect`` gives its output, but proves nothing on its own."""
    try:
        res = await asyncio.to_thread(run_command, check, shell, cwd, min(timeout, CHECK_TIMEOUT_S), stop)
    except asyncio.CancelledError:
        stop.set()
        raise
    except OSError:
        return SkillResult(True, f"{finished} The check could not start, so the change is not confirmed.", data)
    data["check"] = {k: res.get(k) for k in ("exit_code", "stdout", "stderr", "timed_out", "stopped")}
    if res.get("stopped") or res.get("timed_out"):
        return SkillResult(True, f"{finished} The check did not finish, so the change is not confirmed.", data)
    if not expect:
        return SkillResult(True, f"{finished} The check's output is in data.check; it proves nothing by itself, "
                           "so the change is not confirmed.", data)
    shown = expect[:80]
    seen_it = res.get("exit_code") == 0 and expect.casefold() in str(res.get("stdout") or "").casefold()
    if seen_it:
        return SkillResult(True, f"{finished} The check afterwards showed {shown!r}, so the change is there.", data,
                           verified=True, seen=f"the check printed {shown!r}")
    why = (f"ended with exit code {res.get('exit_code')}" if res.get("exit_code") != 0
           else f"did not show {shown!r}")
    return SkillResult(True, f"{finished} But the check afterwards {why}.", data, verified=False,
                       seen=f"the check {why}")


_SKILL = FunctionSkill(
    name="command.run",
    summary=("Run one PowerShell (default) or Command Prompt command hidden, with a timeout, and get its exit code "
             "and output. Use only when no other skill does the job; the user sees the exact command and usually "
             "approves it first. Exit code 0 does not prove a change happened: give check (a command that only "
             "reads) and expect (text it prints when the change is there) to read it back. A command that only "
             "reads (Get-*, dir, type, ipconfig) needs no check: its output is the answer."),
    params={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The exact command. PowerShell may span several lines."},
            "shell": {"type": "string", "enum": list(SHELLS), "description": "powershell (default) or cmd."},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT_S,
                          "description": f"Seconds before it is stopped (default {DEFAULT_TIMEOUT_S})."},
            "cwd": {"type": "string", "description": "Folder to run in (default: Documents)."},
            "check": {"type": "string", "description": (
                "A command that only reads, run right after a command that changes something, to read the "
                "change back (for example Test-Path, Get-ChildItem, Get-Content, Get-ItemProperty).")},
            "expect": {"type": "string", "description": "Text the check prints when the change is there."},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
    do=_run,
    describe_fn=_describe,
    risk_fn=_risk,
)
# The runner's own limit (60 s by default) must outlast the command's: the command stops itself
# (and its children) at timeout_s; the runner giving up first would leave it running unseen.
_SKILL.timeout_s = INSTALL_TIMEOUT_S + 15
register(_SKILL)
