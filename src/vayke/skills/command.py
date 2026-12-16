"""The command runner: one PowerShell or Command Prompt command, run hidden.

``command.run`` is the only skill that runs code the model wrote, so its risk
check is strict and its output never reaches the logs:

1. "deny" for anything Vayke's typed-command rules refuse (``safety._text_verdict``:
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

from vayke.core.safety import (
    _DELETE_COMMANDS,
    _DENY_REASONS,
    _PRECIOUS_TARGET,
    _REFUSALS,
    _SEGMENT,
    _flags,
    _shell_text,
    _text_verdict,
)
from vayke.core.text import N_, fmt, join, marked

from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("vayke.skills.command")

DEFAULT_TIMEOUT_S = 30
MAX_TIMEOUT_S = 120
OUTPUT_CAP = 8 * 1024  # bytes kept of stdout and of stderr
MAX_COMMAND_CHARS = 8000
SHOWN_CHARS = 300  # how much of the command a confirmation shows
SHELLS = ("powershell", "cmd")
_SHELL_NAMES = {"powershell": "PowerShell", "cmd": "Command Prompt"}

CREATE_NO_WINDOW = 0x08000000
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0

# --------------------------------------------------------------------------- deny rules (on top of safety's)

# Why a command is refused: the end of "Vayke will not run this because ...".
_EXTRA_REASONS: dict[str, str] = {
    "registry": N_("it looks like a command that changes system-wide settings in the registry"),  # tr: the end of "Vayke will not run this because {reason}."
    "persist": N_("it looks like a command that makes a program start on its own or creates a service"),  # tr: the end of "Vayke will not run this because {reason}."
    "credentials": N_("it looks like a command that reads saved passwords or other credentials"),  # tr: the end of "Vayke will not run this because {reason}."
    "logs": N_("it looks like a command that clears or turns off the Windows event logs"),  # tr: the end of "Vayke will not run this because {reason}."
    "encoded": N_("it runs hidden, encoded code"),  # tr: the end of "Vayke will not run this because {reason}."
}


def _words(alternatives: str) -> str:
    """Whole command words: "start" must not match inside "start-bitstransfer" or "x.start"."""
    return r"(?<![\w.\-])(?:" + alternatives + r")(?![\w\-])"


_LINE = r"[^\n]*"  # gaps stay inside one line, so every search is linear per line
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


def _pipeline_wipes(norm: str) -> bool:
    """``Get-ChildItem <drive, system or user folder> -Recurse | Remove-Item``."""
    for line in norm.split("\n"):
        pieces = [p.split() for p in line.split("|")]
        for i, tokens in enumerate(pieces):
            if not tokens or re.split(r"[\\/]", tokens[0])[-1] not in _LISTERS:
                continue
            args = tokens[1:]
            recursive = _flags(args)[0] or "/s" in args
            joined = " ".join(args)
            if not recursive or not (_PRECIOUS_TARGET.search(joined) or _USER_FOLDER.search(joined)):
                continue
            if any(later and re.split(r"[\\/]", later[0])[-1].removesuffix(".exe") in _DELETE_COMMANDS
                   for later in pieces[i + 1:]):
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

# PowerShell: verbs whose commands only read, and single commands and aliases that only read.
_PS_READ_VERBS = ("get-", "test-", "measure-", "select-", "format-")
_PS_READ_COMMANDS = frozenset({
    "where-object", "sort-object", "out-string", "convertto-json", "convertfrom-json", "convertto-csv",
    "resolve-path", "split-path", "join-path", "group-object", "compare-object", "write-output",
    "foreach-object",
    # aliases of the commands above
    "gci", "ls", "dir", "gc", "cat", "type", "gi", "gp", "gps", "ps", "gsv", "gl", "pwd", "gcm", "gm", "gal",
    "gdr", "gv", "gwmi", "gcim", "gjb", "select", "where", "?", "sort", "ft", "fl", "fw", "measure", "group",
    "diff", "echo", "write", "rvpa", "foreach", "%",
})
# Matched by a verb above, but not read-only (or not private).
_PS_NOT_READ = frozenset({
    "format-volume", "get-credential", "get-windowsupdatelog", "test-computersecurechannel", "get-clipboard",
})
_PS_FOREACH = frozenset({"foreach-object", "foreach", "%"})
_PS_FOREACH_PARAMS = frozenset({"-process", "-begin", "-end"})
# Parameters that make a read-only command do something else.
_PS_BANNED_PARAMS = ("-online", "-outfile", "-repair", "-membername", "-asjob")
# Methods that only compute a value.
_SAFE_METHODS = frozenset({
    "tostring", "trim", "trimstart", "trimend", "split", "replace", "toupper", "tolower", "substring", "contains",
    "startswith", "endswith", "indexof", "lastindexof", "padleft", "padright", "gettype", "equals", "compareto",
    "toshortdatestring", "tolongdatestring", "toshorttimestring", "tolongtimestring", "adddays", "addhours",
    "addminutes", "addseconds", "addmonths", "addyears", "tolocaltime", "touniversaltime", "toarray",
})
# Command Prompt and native programs that only read (with the argument rules below).
_NATIVE_READ = frozenset({
    "where", "ver", "whoami", "hostname", "ipconfig", "systeminfo", "tasklist", "ping", "tracert", "nslookup",
    "netstat", "findstr",
})
_CMD_READ = _NATIVE_READ | {"dir", "echo", "type"}
_CMD_SAFE_VARIABLES = ("userprofile", "username", "userdomain", "computername", "systemroot", "windir",
                       "systemdrive", "homedrive", "homepath", "temp", "tmp", "appdata", "localappdata",
                       "programdata", "programfiles", "public", "onedrive", "cd", "date", "time", "errorlevel")
_IPCONFIG_READ_ARGS = frozenset({"/all", "-all", "/displaydns", "-displaydns", "/?", "-?", "/allcompartments"})

_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
_QUOTES = {**dict.fromkeys(map(ord, "\u2018\u2019\u201a\u201b"), "'"), **dict.fromkeys(map(ord, "\u201c\u201d\u201e"), '"')}
_PS_SAFE_REDIRECT = re.compile(r"[1-6*]?>\s*&\s*[12]|[1-6*]?>\s*\$null\b", re.I)
_PS_SPLIT = re.compile(r"\$\(|@\(|&&|\|\||[;|(){}\n=]")
_METHOD_CALL = re.compile(r"\.\s*([a-z_]\w*)\s*\(")
_STATIC_CALL = re.compile(r"(\[[\w.]+\])?\s*::\s*\w+\s*\(")
_EXPRESSION_START = re.compile(r"^(?:\$|\d|'|\[|-|!|\.[a-z_])")
_OPERATOR = re.compile(r"^[-+*/%!,.]+$")


def _normalise(text: str) -> str:
    """Look-alike dashes and quotes made plain (PowerShell reads them as the plain ones)."""
    return unicodedata.normalize("NFKC", text).translate(_DASHES).translate(_QUOTES).replace("\r\n", "\n").replace("\r", "\n")


def _strip_ps_strings(text: str) -> str | None:
    """Quoted strings replaced by ``''``; None for anything the check cannot read with certainty."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = i + 1
            while True:
                j = text.find("'", j)
                if j < 0:
                    return None  # unterminated
                if j + 1 < n and text[j + 1] == "'":
                    j += 2  # '' is a quote inside the string
                    continue
                break
            out.append(" '' ")
            i = j + 1
        elif c == '"':
            j = i + 1
            while True:
                j = text.find('"', j)
                if j < 0:
                    return None
                if j + 1 < n and text[j + 1] == '"':
                    j += 2
                    continue
                break
            body = text[i + 1:j]
            if "$(" in body or "@(" in body or "${" in body:
                return None  # a subexpression inside a string runs commands
            out.append(" '' ")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _ps_command_ok(name: str, args: list[str]) -> bool:
    if any(ch in name for ch in "\\/:") or name in (".", "&"):
        return False  # a path, a drive, a scoped name, dot-sourcing or a call
    if name.endswith(".exe"):
        name = name[:-4]
        if name not in _NATIVE_READ:
            return False
        return _native_args_ok(name, args)
    if name in _PS_NOT_READ:
        return False
    if any(a.split(":", 1)[0] in _PS_BANNED_PARAMS for a in args):
        return False
    if name in _PS_FOREACH:
        return all(a in _PS_FOREACH_PARAMS for a in args)  # "% Kill" calls a method on every object
    if name in _PS_READ_COMMANDS or name.startswith(_PS_READ_VERBS):
        return True
    if name in _NATIVE_READ:
        return _native_args_ok(name, args)
    return False


def _native_args_ok(name: str, args: list[str]) -> bool:
    if name == "ipconfig":
        return all(a in _IPCONFIG_READ_ARGS for a in args)
    if name == "hostname":
        return not args  # with an argument it tries to rename the PC
    return True


def _ps_expression_ok(tokens: list[str]) -> bool:
    """An expression (``$_.CPU -gt 10``): values and operators only, no bare words."""
    for token in tokens:
        if _EXPRESSION_START.match(token) or _OPERATOR.match(token):
            continue
        return False
    return True


def ps_read_only(text: str) -> bool:
    """Is this whole PowerShell text read-only? Conservative: unsure means no."""
    norm = _normalise(text)
    if "`" in norm or "@'" in norm or '@"' in norm:
        return False  # escapes, line continuations and here-strings
    code = _strip_ps_strings(norm)
    if code is None:
        return False
    code = _PS_SAFE_REDIRECT.sub(" ", code).lower()
    if any(ch in code for ch in "#<>") or "${" in code:
        return False  # comments, redirection to files
    if any(ord(ch) > 126 or (ord(ch) < 32 and ch not in "\n\t") for ch in code):
        return False
    for m in _METHOD_CALL.finditer(code):
        if m.group(1) not in _SAFE_METHODS:
            return False
    for m in _STATIC_CALL.finditer(code):
        if (m.group(1) or "") not in ("[math]", "[system.math]"):
            return False
    if "@" in code.replace("@(", ""):
        return False  # splatting, hash tables
    if "&" in code.replace("&&", ""):
        return False  # the call operator
    for segment in _PS_SPLIT.split(code):
        tokens = segment.split()
        if not tokens:
            continue
        first = tokens[0]
        if _EXPRESSION_START.match(first) and first != "." and not first.startswith((".\\", "./", "..")):
            if not _ps_expression_ok(tokens[1:]):
                return False
            continue
        if not _ps_command_ok(first, tokens[1:]):
            return False
    return True


def cmd_read_only(text: str) -> bool:
    """Is this whole Command Prompt line read-only? Conservative: unsure means no."""
    norm = _normalise(text).strip()
    if not norm or "\n" in norm:
        return False
    # Quoted text is literal to cmd (separators inside it do nothing).
    parts = norm.split('"')
    if len(parts) % 2 == 0:
        return False  # unbalanced quotes
    code = " ".join(p if i % 2 == 0 else " x " for i, p in enumerate(parts)).lower()
    code = re.sub(r"(?<![^\s])[12]?>\s*(?:&\s*[12]|nul)(?=\s|$)", " ", code)
    if any(ch in code for ch in "^()<>!`"):
        return False
    # cmd re-reads the text after expanding %VARIABLES%, so a "&" inside one would start a command:
    # only well-known variables whose values are folders and names.
    if "%" in re.sub(r"%(?:" + "|".join(_CMD_SAFE_VARIABLES) + r")%", "", code):
        return False
    if any(ord(ch) > 126 or ord(ch) < 32 for ch in code):
        return False
    for segment in re.split(r"&&|\|\||[&|]", code):
        segment = segment.strip().lstrip("@").strip()
        if not segment:
            return False  # "a & & b", a trailing separator
        m = re.match(r"([^\s/]+)(.*)$", segment)
        if not m:
            return False
        name, rest = m.group(1), m.group(2)
        args = rest.replace("/", " /").split()
        if name.endswith(".exe"):
            name = name[:-4]
        if any(ch in name for ch in "\\:.") or name not in _CMD_READ:
            return False
        if not _native_args_ok(name, args):
            return False
    return True


# --------------------------------------------------------------------------- risk


def _shown(command: str) -> str:
    text = (command or "").strip()
    return text if len(text) <= SHOWN_CHARS else text[:SHOWN_CHARS].rstrip() + "\u2026"


def _shell_of(args: dict[str, Any]) -> str:
    shell = str(args.get("shell") or "powershell").strip().lower()
    return shell if shell in SHELLS else "powershell"


def _policy(ctx: SkillContext | None) -> str:
    policy = getattr(getattr(ctx, "settings", None), "command_policy", "ask")
    return policy if policy in ("ask", "quiet") else "ask"  # an unknown value never loosens anything


def command_risk(command: str, shell: str = "powershell", policy: str = "ask") -> Risk:
    """The risk of running ``command`` in ``shell`` under the user's command policy."""
    text = command or ""
    if not text.strip():
        return Risk("deny", N_("There is no command to run."), "command")
    if len(text) > MAX_COMMAND_CHARS:
        return Risk("deny", fmt("This command is longer than {limit} characters, so Vayke will not run it.",
                                limit=MAX_COMMAND_CHARS), "command")
    verdict = _text_verdict(text, "run")
    if verdict is not None and verdict.decision == "deny":
        return Risk("deny", verdict.reason, verdict.risk or "system")
    kind = _extra_denied(_shell_text(text))
    if kind:
        reason = _EXTRA_REASONS.get(kind) or _DENY_REASONS[kind]
        return Risk("deny", fmt(_REFUSALS["run"], reason=marked(reason)), "system")
    if policy == "quiet" and verdict is None:
        read_only = cmd_read_only(text) if shell == "cmd" else ps_read_only(text)
        if read_only:
            return SAFE
    if shell == "cmd":
        ask = fmt("Vayke will run this Command Prompt command: {command}", command=_shown(text))  # tr: {command} is the exact command
    else:
        ask = fmt("Vayke will run this PowerShell command: {command}", command=_shown(text))  # tr: {command} is the exact command
    if verdict is not None:  # a recursive delete: say so first
        ask = join(verdict.reason, ask)
    return Risk("confirm", ask, "command")


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    return command_risk(str(args.get("command") or ""), _shell_of(args), _policy(ctx))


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
    "$vaykeCommand=[Console]::In.ReadToEnd();"
    "$global:LASTEXITCODE=0;$Error.Clear();"
    "try{. ([scriptblock]::Create($vaykeCommand))}catch{[Console]::Error.WriteLine($_.ToString());exit 1};"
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
        super().__init__(name="vayke-command-pipe", daemon=True)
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


def run_command(command: str, shell: str, cwd: str, timeout_s: float) -> dict[str, Any]:
    """Run one command hidden. Blocking. Returns exit code, decoded output and flags."""
    target, stdin_bytes = build_invocation(command, shell)
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= _STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = _SW_HIDE
    t0 = time.monotonic()
    proc = subprocess.Popen(
        target,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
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

        threading.Thread(target=feed, name="vayke-command-stdin", daemon=True).start()
    timed_out = False
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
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
        "seconds": round(seconds, 2),
    }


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
                           error=fmt("This command is longer than {limit} characters, so Vayke will not run it.",
                                     limit=MAX_COMMAND_CHARS))
    refused = command_risk(command, shell, "ask")
    if refused.level == "deny":  # the caller checks risk first; this is a second lock on the same door
        return SkillResult(False, "Vayke's safety rules refuse this command.", error=refused.reason)
    if shell == "cmd" and ("\n" in command.strip() or "\r" in command.strip()):
        return SkillResult(False, "Command Prompt runs one line; use PowerShell for several lines.",
                           error=N_("Command Prompt runs one line at a time. Use PowerShell for several lines."))
    try:
        timeout = float(args.get("timeout_s") or DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    timeout = max(1.0, min(float(MAX_TIMEOUT_S), timeout))
    try:
        cwd = _working_folder(args, ctx)
    except ValueError:
        cwd = None
    if cwd is None or not cwd.is_dir():
        return SkillResult(False, "The working folder does not exist.",
                           error=N_("The folder to run the command in does not exist."))
    if sys.platform != "win32":
        return SkillResult(False, "Commands can only run on Windows.", error=N_("Commands can only run on Windows."))
    try:
        res = await asyncio.to_thread(run_command, command, shell, str(cwd), timeout)
    except OSError as exc:
        log.warning("the %s process could not start (error %s)", shell, getattr(exc, "winerror", None) or exc.errno)
        return SkillResult(False, f"{name} could not be started.",
                           error=fmt("Windows could not start {shell}.", shell=name))
    # Counts and timings only: never the command or what it printed.
    log.info("command ran: shell=%s exit=%s timed_out=%s %.2f s, %d/%d chars out/err", shell, res["exit_code"],
             res["timed_out"], res["seconds"], len(res["stdout"]), len(res["stderr"]))
    data = {"shell": shell, "cwd": str(cwd), **res}
    if res["timed_out"]:
        return SkillResult(False, f"The {name} command was stopped after {timeout:g} s because it took too long.", data,
                           error=fmt("The command took longer than {seconds} seconds, so Vayke stopped it.",
                                     seconds=f"{timeout:g}"))
    code = res["exit_code"]
    cut = " The output was cut short." if res["stdout_truncated"] or res["stderr_truncated"] else ""
    if code == 0:
        return SkillResult(True, f"The {name} command finished (exit code 0) in {res['seconds']:g} s.{cut}", data)
    return SkillResult(False, f"The {name} command ended with exit code {code}.{cut}", data,
                       error=fmt("The command ended with exit code {code}.", code=code))


register(FunctionSkill(
    name="command.run",
    summary=("Run one PowerShell (default) or Command Prompt command hidden, with a timeout, and get its exit code "
             "and output. Use only when no other skill does the job; the user sees the exact command and usually "
             "approves it first."),
    params={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The exact command. PowerShell may span several lines."},
            "shell": {"type": "string", "enum": list(SHELLS), "description": "powershell (default) or cmd."},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT_S,
                          "description": f"Seconds before it is stopped (default {DEFAULT_TIMEOUT_S})."},
            "cwd": {"type": "string", "description": "Folder to run in (default: Documents)."},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
    do=_run,
    describe_fn=_describe,
    risk_fn=_risk,
))
