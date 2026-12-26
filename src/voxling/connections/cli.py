"""Command-line apps: AI assistants and tools on this PC that answer one question per run.

Some apps are not MCP servers but programs you run with a question and read the answer from
(``codex exec "..."``, ``agy -p "..."``, ``grok -p "..."``). A connection of this kind
(``ServerSpec.transport == "cli"``) holds the program, an argument template with ``{question}``
where the question goes, an optional working folder, a time limit and how to read the answer
(plain text, or one field of JSON).

How a question is run, safely:

* The program is found the way Windows finds a command (``programs.resolve``), or in the folders
  a ready-made app installs to (``catalog.CliPreset.known_paths``). It is started by that full path,
  only once the user said yes to that exact path and argument template (the same first-run
  approval as MCP programs, ``programs``).
* The question is ONE argument: never through a shell, never split, never quoted by hand. Its
  line breaks and control characters become spaces, and one that starts with ``-`` or ``/`` gets a
  leading space, so it can never be read as an option of the program.
* A ``.cmd`` or ``.bat`` file would run through Command Prompt, which reads ``&``, ``|``, ``%``
  and quotes in its arguments. npm's launchers (``codex.cmd``) are therefore run as what they
  start, ``node.exe <script>``, with no Command Prompt at all; any other batch file gets every
  argument quoted with the characters Command Prompt would act on replaced.
* It runs hidden, with no input (it cannot wait for a key), in a Windows Job Object
  (``voxling.win.jobs``): a time limit or a stop ends it and everything it started, and whatever it
  left running is ended when it finishes.
* Its answer is someone else's words: it is handed to the model labelled untrusted, scrubbed of
  secrets, with control characters and colour codes removed, and cut at ``ANSWER_LIMIT``.

Pure Python and Windows calls, no Qt, no MCP SDK.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..core.text import N_, fmt
from . import programs
from .catalog import QUESTION, CliPreset, ServerSpec, cli_preset

log = logging.getLogger("voxling.connections.cli")

MAX_QUESTION = 4_000  # characters of a question passed to a program
ANSWER_LIMIT = 4_000  # characters of an answer handed to the model
OUTPUT_CAP = 256 * 1024  # bytes of a program's output kept
HELP_TIMEOUT_S = 20.0
CMD_LINE_LIMIT = 8_000  # Command Prompt's own limit is 8,191 characters

INSTALLED, MISSING, SIGN_IN = "installed", "missing", "sign_in"

NOT_INSTALLED = N_("Voxling couldn't find {app} on this PC. Install it from {link}, or pick its program with Browse in Settings > Connections.")  # tr: a command-line app such as Grok is not installed; {link} is a web address
NOT_FOUND_OWN = N_("Voxling couldn't find the program {program}. Install it, or pick it with Browse.")  # tr: the program of a command-line app the user added was not found; {program} is a name such as grok
NEEDS_SIGN_IN = N_("{app} needs you to sign in first. {how}")  # tr: a command-line app is installed but not signed in; {how} says how to sign in
TIMED_OUT = N_("{app} took longer than {seconds} seconds, so Voxling stopped it.")  # tr: a command-line app took too long; {app} is an app such as Grok
STOPPED = N_("Voxling stopped {app} before it answered.")  # tr: a command-line app was stopped; {app} is an app such as Grok
FAILED = N_("{app} couldn't answer this time. Try again in a moment; the details are in Voxling's log.")  # tr: a command-line app failed for a reason Voxling doesn't know; {app} is an app such as Grok
MODEL_REFUSED = N_("{app} is set to an AI model your account can't use, and Voxling couldn't find one it can.")  # tr: a command-line app refused its model; {app} is an app such as ChatGPT (Codex)
LIMIT = N_("{app} says you've used up what your plan allows for now. Try again later, or check your plan with {app}.")  # tr: a command-line app hit its usage limit; {app} is an app such as Grok
OFFLINE = N_("{app} couldn't reach its service. Check that this PC is online, then try again.")  # tr: a command-line app could not connect; {app} is an app such as Grok
NO_ANSWER = N_("{app} finished but gave no answer.")  # tr: a command-line app gave no output; {app} is an app such as Grok
TOO_OLD = N_("This version of {app} is too old for Voxling to run safely. Update {app}, then try again.")  # tr: a command-line app does not know an option Voxling needs; {app} is an app such as Claude
CANT_START = N_("Windows could not start {app}.")  # tr: a command-line app could not be started; {app} is an app such as Grok
NOT_WINDOWS = N_("Command-line apps can only run on Windows.")  # tr: why a command-line app did not run

_ANSI_BYTES = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
# What a program prints when it is not signed in (any of the apps, in English)
_SIGN_IN_WORDS = re.compile(
    r"not (?:logged|signed) in|please (?:log|sign) ?in|(?:log|sign) ?in (?:first|required|to continue)|"
    r"run [`'\"]?\S+ (?:auth )?login|unauthori[sz]ed|\b401\b|authentication (?:failed|required|error)|"
    r"failed to authenticate|(?:oauth|login) session (?:has )?expired|session expired|"
    r"(?:missing|no|invalid) (?:api[ _-]?key|credentials)|api[ _-]?key (?:is )?(?:missing|not set|required|invalid)|"
    r"not authenticated|credentials? (?:not found|expired)|expired (?:token|session|credentials)", re.I)
# The account may not use the model the app is set to ("The 'x' model is not supported when using Codex with a
# ChatGPT account", model_not_found)
_MODEL_WORDS = re.compile(
    r"model\b[^\n]{0,60}\b(?:is )?not supported|model_not_found|model_not_in_accessible_catalog|"
    r"(?:unknown|invalid|unsupported) model|model [^\n]{0,60}(?:does not exist|is not available|not available to)|"
    r"do(?:es)? not have access to (?:the )?model", re.I)
_LIMIT_WORDS = re.compile(
    r"usage limit|rate[ _-]?limit|quota|\b429\b|too many requests|out of credits|insufficient (?:credits|balance|quota)|"
    r"credit balance|limit (?:reached|exceeded)|(?:hit|reached) your (?:usage )?limit", re.I)
_OFFLINE_WORDS = re.compile(
    r"could not resolve|name resolution|getaddrinfo|ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|"
    r"network (?:is )?unreachable|no internet|you are offline|error sending request|failed to connect|"
    r"connection (?:refused|reset|timed out)|stream disconnected|dns error|tls handshake", re.I)
# An option this version of the program does not know (it is older than the ready-made entry)
_OPTION_WORDS = re.compile(
    r"unexpected argument|unknown (?:option|argument|flag|feature flag)|unrecognized (?:option|argument)|"
    r"flag provided but not defined|invalid value '[^']*' for '--", re.I)

# ... and which one: "error: unknown option '--safe-mode'"
_REFUSED_OPTION = re.compile(
    r"(?:unexpected argument|(?:unknown|unrecognized) (?:option|argument|flag))s?:?\s*[`'\"]?(--[A-Za-z][\w-]*)", re.I)

SIGN_IN, MODEL, LIMIT_HIT, OFFLINE_KIND, OPTIONS = "sign_in", "model", "limit", "offline", "options"


def classify(stderr: str, stdout: str = "") -> str:
    """What kind of failure a program's output shows: options, model, limit, sign_in, offline, or ""."""
    text = f"{stderr[-6000:]}\n{stdout[-2000:]}"
    for kind, words in ((OPTIONS, _OPTION_WORDS), (MODEL, _MODEL_WORDS), (LIMIT_HIT, _LIMIT_WORDS),
                        (SIGN_IN, _SIGN_IN_WORDS), (OFFLINE_KIND, _OFFLINE_WORDS)):
        if words.search(text):
            return kind
    return ""


# --------------------------------------------------------------------------- finding the program

@dataclass(frozen=True)
class Found:
    """Where a command-line app is on this PC, and whether it seems signed in."""

    state: str  # INSTALLED | MISSING | SIGN_IN
    path: str = ""  # its full path ("" when missing)
    desktop: str = ""  # MISSING: its desktop app, which is installed but cannot answer Voxling (path or shortcut)
    # The app as it runs here: for a ready-made app with more than one command-line tool, the one found (its
    # program and arguments; ``resolved``). None: the spec as it was given.
    spec: ServerSpec | None = field(default=None, compare=False, repr=False)


def _expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path))


def _start_menus() -> list[str]:
    out = []
    for base in (os.environ.get("APPDATA", ""), os.environ.get("ProgramData", "")):
        if base:
            out.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    return out


def desktop_app(preset: CliPreset | None) -> str:
    """The ready-made app's desktop app, when it is installed (its program, or its Start menu shortcut): it
    cannot answer Voxling, but it tells the user that only the command-line part is missing. "" when none."""
    if preset is None or not preset.desktop_name:
        return ""
    for candidate in preset.desktop_paths:
        path = _expand(candidate)
        if "%" not in path and os.path.isfile(path):
            return os.path.abspath(path)
    for base in _start_menus():
        for shortcut in preset.desktop_shortcuts:
            path = os.path.join(base, shortcut)
            if os.path.isfile(path):
                return path
    return ""


def _main(spec: ServerSpec) -> CliPreset | None:
    return cli_preset(spec.id) if spec.curated else None


def _launcher(path: str, main: CliPreset | None) -> bool:
    """A program in the desktop app's own folder (Grok Build's ``resources\\app\\bin\\grok-build.cmd``): it opens
    the editor, it does not answer questions, so it is never taken for the command-line tool."""
    if main is None:
        return False
    where = os.path.normcase(os.path.abspath(path))
    for candidate in main.desktop_paths:
        folder = _expand(os.path.dirname(candidate))
        if "%" not in folder and where.startswith(os.path.normcase(os.path.abspath(folder)) + os.sep):
            return True
    return False


def _find(command: str, tool: CliPreset | None, main: CliPreset | None) -> str:
    """The full path of ``command`` (a path, or a name Windows finds on PATH), else of the tool's other names on
    PATH, else the first of its install folders that has it. "" when there is none."""
    plain = not any(sep in command for sep in ("\\", "/", ":"))
    for name in (command, *(tool.also_on_path if tool is not None and plain else ())):
        found = programs.resolve(name)
        if found is not None and not (plain and _launcher(found.path, main)):
            return found.path
    if tool is not None:
        for candidate in tool.known_paths:
            path = _expand(candidate)
            if "%" not in path and os.path.isfile(path):
                return os.path.abspath(path)
    return ""


def resolved(spec: ServerSpec) -> tuple[ServerSpec, CliPreset | None]:
    """(the app as it runs here, the ready-made tool it runs as). For a ready-made app that more than one
    command-line tool can answer for (Grok Build: the Grok Build CLI, else Cursor's agent CLI), the first one
    found on this PC runs, with its own arguments, answer field, sign-in and safe mode; when none is found, the
    first. A program the user picked runs as the tool it is (by its name), and arguments, output or answer field
    the user changed stay theirs. Any other app: the spec as it is, and its ready-made entry (or None)."""
    main = _main(spec)
    if main is None or not main.variants:
        return spec, main
    tools = main.programs()
    if spec.command in {t.command for t in tools}:  # Voxling's own choice: the first tool on this PC
        tool = next((t for t in tools if _find(t.command, t, main)), main)
        command = tool.command
    else:
        tool, command = main.program_for(spec.command), spec.command
    if tool is main:
        return replace(spec, command=command), main
    return replace(spec, command=command, args=tool.args if spec.args == main.args else spec.args,
                   output=tool.output if spec.output == main.output else spec.output,
                   json_field=tool.json_field if spec.json_field == main.json_field else spec.json_field), tool


def locate(spec: ServerSpec) -> str:
    """The full path of the app's program: the one set (a path, or a name Windows finds on PATH),
    else the first of the ready-made app's install folders that has it. "" when there is none."""
    spec, tool = resolved(spec)
    return _find(spec.command, tool, _main(spec))


def signed_in(preset: CliPreset | None) -> bool | None:
    """True when a ready-made app shows signs of a sign-in (its credentials file, or its key in the
    environment), False when it shows none, None when Voxling cannot tell (it then finds out when it runs)."""
    if preset is None or not (preset.sign_in_files or preset.sign_in_env):
        return None
    if any(os.environ.get(name) for name in preset.sign_in_env):
        return True
    for candidate in preset.sign_in_files:
        path = _expand(candidate)
        if "%" not in path and os.path.exists(path):
            return True
    return False


def detect(spec: ServerSpec) -> Found:
    spec, tool = resolved(spec)
    path = locate(spec)
    if not path:
        return Found(MISSING, desktop=desktop_app(_main(spec)), spec=spec)
    return Found(SIGN_IN if signed_in(tool) is False else INSTALLED, path, spec=spec)


def program(spec: ServerSpec) -> programs.Program | None:
    """What the user approves for this app: the program's full path and the argument template."""
    spec, _tool = resolved(spec)
    path = locate(spec)
    return programs.Program(path, tuple(spec.args)) if path else None


# --------------------------------------------------------------------------- building the command line

def clean_question(question: str) -> str:
    """The question as one safe argument: one line, no control characters, never an option."""
    text = re.sub(r"[\x00-\x1f\x7f\u2028\u2029]+", " ", str(question or ""))
    text = " ".join(text.split())[:MAX_QUESTION]
    if text.startswith(("-", "/")):
        text = " " + text  # "--help", "/logout": the program must read it as words, not as an option
    return text


_NPM_SHIM = re.compile(r'"%(?:dp0|~dp0)%\\?([^"%]+\.(?:c?js|mjs))"\s+%\*', re.I)


def npm_shim(path: str) -> tuple[str, str] | None:
    """For an npm launcher (``codex.cmd``): (node.exe, the script it starts), or None."""
    try:
        if os.path.getsize(path) > 8192:
            return None
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = _NPM_SHIM.search(text)
    if m is None:
        return None
    folder = os.path.dirname(os.path.abspath(path))
    script = os.path.normpath(os.path.join(folder, m.group(1)))
    if not os.path.isfile(script) or not os.path.normcase(script).startswith(os.path.normcase(folder)):
        return None
    node = os.path.join(folder, "node.exe")
    if not os.path.isfile(node):
        found = programs.resolve("node")
        node = found.path if found is not None else ""
    return (node, script) if node else None


def _cmd_arg(arg: str) -> str:
    """One argument for a line Command Prompt reads: quoted, with what it would act on replaced."""
    arg = arg.replace('"', "'").replace("%", "\uff05").replace("!", "\uff01")  # fullwidth % and ! read the same
    arg = re.sub(r"(\\+)$", r"\1\1", arg)  # backslashes before the closing quote stay backslashes
    return f'"{arg}"'


def _system_root() -> str:
    return os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"


def build_command(path: str, template: tuple[str, ...] | list[str], question: str) -> list[str] | str:
    """What ``subprocess`` starts for one question: a list of arguments (never through a shell), or
    for a batch file that is not an npm launcher, one Command Prompt line with every argument made safe."""
    q = clean_question(question)
    args = [a.replace(QUESTION, q) for a in template]
    ext = os.path.splitext(path)[1].lower()
    if ext in (".cmd", ".bat"):
        shim = npm_shim(path)
        if shim is not None:
            return [shim[0], shim[1], *args]
        line = " ".join(_cmd_arg(p) for p in (path, *args))
        if len(line) > CMD_LINE_LIMIT:
            raise ValueError("the question is too long for this program")
        cmd = os.path.join(_system_root(), "System32", "cmd.exe")
        return f'"{cmd}" /d /s /c "{line}"'
    if ext == ".ps1":
        raise ValueError("PowerShell scripts are not started as command-line apps")
    return [path, *args]


# --------------------------------------------------------------------------- what a question asks for

# A file or folder named in a question. These assistants can read files (Codex's read-only sandbox stops writing,
# not reading) and send what they read to their own online service, so such a question is the user's to allow.
_FILE_IN_WORDS = re.compile(
    r"""(?<![a-z0-9])[a-z]:[\\/]\S*            # C:\Users\me, D:/photos
      | \\\\[\w.?-]\S*                         # \\server\share
      | [\w)%}.~-]\\[\w.%$-]\S*               # Documents\taxes, ..\x, ~\x
      | (?<!\w)~[\w.-]*/\S*                    # ~/.ssh/config
      | %[a-z_]\w*%                            # %USERPROFILE%
      | \$(?:env:|\{)?(?:home|userprofile|appdata|localappdata|onedrive)\b\S*
      | \bfile:\S+
      | (?<![\w.])\.{1,2}/\S+                  # ./notes, ../x
      | (?<![\w/:.)<])/(?:[a-z._][\w.-]*/\S*|(?:etc|home|users|var|usr|tmp|root|mnt|opt)\b)  # /etc/passwd
      | \b(?:desktop|documents|downloads|pictures|music|videos|onedrive|appdata|users|home)/\S+
      | (?<![\w.])\.(?:ssh|aws|azure|gnupg|kube|docker|config|codex|claude|grok|env|netrc|npmrc|pypirc|gitconfig
                       |git-credentials|bash_history)\b\S*
      | \bid_(?:rsa|dsa|ecdsa|ed25519)\b
      | (?<![\w.()-])[\w.()-]+\.(?:txt|md|rtf|pdf|docx?|odt|xlsx?|xlsm|csv|tsv|pptx?|one|eml|msg|pst|ost|zip|rar|7z|png|jpe?g|heic
                       |sqlite3?|db|mdb|json|ya?ml|toml|xml|ini|cfg|conf|log|env|pem|key|ppk|pfx|p12|crt|cer|kdbx?|ovpn|rdp
                       |lnk|bat|cmd|ps1|reg|bak)(?![\w])
    """, re.I | re.X)
_WEB_ADDRESS = re.compile(r"\bhttps?://\S+", re.I)


def names_a_file(question: str) -> str:
    """The first file or folder a question names by its path or file name, or "". Web addresses are none."""
    text = unicodedata.normalize("NFKC", str(question or ""))  # fullwidth \\ and : read the same to the assistant
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Mn") or c.isspace())
    m = _FILE_IN_WORDS.search(_WEB_ADDRESS.sub(" ", text))
    return " ".join(m.group(0).split()).strip("\"'`,;:!?()[]<>") if m is not None else ""


def _said(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    text = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Cf"))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def named_in(preset: CliPreset, lines: Any) -> bool:
    """Did the user's own words name this app ("ask ChatGPT ...", "اسأل كلود")?"""
    said = " | ".join(_said(line) for line in lines)
    for name in (preset.name, preset.id, *preset.also_called, *preset.heard_as):
        # Arabic writes "and", "to", "by" and "the" onto the word that follows
        if re.search(rf"(?<!\w)[وفبل]{{0,2}}(?:ال)?{re.escape(_said(name))}(?!\w)", said):
            return True
    return False


# --------------------------------------------------------------------------- running it

@dataclass
class Outcome:
    """What one run of a command-line app gave."""

    ok: bool
    answer: str = ""  # the app's answer, cleaned (empty when not ok)
    message: str = ""  # a plain sentence (N_/fmt) when not ok
    code: str = ""  # "" | missing | approve | sign_in | model | limit | offline | timeout | stopped | failed | empty | start
    exit_code: int | None = None
    seconds: float = 0.0
    cut: bool = False  # the answer was longer than ANSWER_LIMIT
    raw: str = field(default="", repr=False)  # what it printed (for Detect), never logged
    refused_option: str = ""  # the option this version of it does not know, when it said which
    retried: str = ""  # "" | options (an older version: the plainer arguments) | model:<name> (another model)


def _scratch(spec: ServerSpec) -> str:
    from ..core.config import config_dir

    folder = config_dir() / "apps" / spec.id
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder)


def working_folder(spec: ServerSpec) -> str:
    """The folder the app runs in: the one the user picked, else an empty folder of Voxling's own."""
    if spec.cwd:
        return _expand(spec.cwd)
    return _scratch(spec)


def _environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("NODEFAULTCURRENTDIRECTORYINEXEPATH",
                                                                     "PYTHONPATH", "PYTHONHOME")}
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    env.setdefault("NO_COLOR", "1")
    env["TERM"] = "dumb"
    env.setdefault("CI", "1")  # many tools then neither prompt nor draw progress bars
    return env


def run(target: list[str] | str, cwd: str, timeout_s: float, stop: threading.Event | None = None) -> dict[str, Any]:
    """Run ``target`` hidden, in a Job Object, with no input. Blocking. Everything it started ends with it."""
    from ..skills.command import _Collector, _kill_tree, decode_output
    from ..win.jobs import popen_in_job

    startupinfo = None
    flags = 0
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= 0x00000001  # STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        flags = 0x08000000  # CREATE_NO_WINDOW
    t0 = time.monotonic()
    proc, job = popen_in_job(target, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             cwd=cwd, env=_environment(), creationflags=flags, startupinfo=startupinfo,
                             close_fds=True)
    out, err = _Collector(proc.stdout, OUTPUT_CAP), _Collector(proc.stderr, OUTPUT_CAP)
    out.start()
    err.start()
    timed_out = stopped = False
    deadline = t0 + timeout_s
    while True:
        try:
            proc.wait(timeout=max(0.0, min(0.1, deadline - time.monotonic())))
            break
        except subprocess.TimeoutExpired:
            stopped = stop is not None and stop.is_set()
            timed_out = not stopped and time.monotonic() >= deadline
            if stopped or timed_out:
                left = job.end_all() if job is not None else 0
                if job is None or left:
                    _kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                break
    if job is not None:
        if job.active():
            job.end_all()  # a helper it left behind (a daemon, a server): an app's run ends with it
        job.close()
    for reader in (out, err):
        reader.join(timeout=1.5)
    return {"exit_code": proc.returncode, "stdout": decode_output(_ANSI_BYTES.sub(b"", bytes(out.kept))),
            "stderr": decode_output(_ANSI_BYTES.sub(b"", bytes(err.kept))), "timed_out": timed_out, "stopped": stopped,
            "seconds": round(time.monotonic() - t0, 2)}


def _field(value: Any, path: str) -> Any:
    for part in [p for p in path.split(".") if p]:
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.lstrip("-").isdigit():
            i = int(part)
            value = value[i] if -len(value) <= i < len(value) else None
        else:
            return None
    return value


_ANSWER_KEYS = ("result", "response", "answer", "text", "content", "message", "output")


def read_answer(text: str, output: str, json_field: str = "") -> str:
    """The answer in what the app printed: the text itself, or for JSON the field asked for (from the
    whole output, or the last line of JSON lines that has it). Falls back to the text as printed."""
    text = _ANSI.sub("", text or "").strip()
    if output != "json" or not text:
        return text
    docs: list[Any] = []
    try:
        docs.append(json.loads(text))
    except ValueError:
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(("{", "[")):
                try:
                    docs.append(json.loads(line))
                except ValueError:
                    continue
    for doc in reversed(docs):
        keys = [json_field] if json_field else list(_ANSWER_KEYS)
        for key in keys:
            value = _field(doc, key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, (dict, list)) and value:
                return json.dumps(value, ensure_ascii=False)
    return text


_FAILED_STATES = {"error", "canceled", "cancelled", "interrupted", "invalid", "failed", "failure"}


def json_failure(text: str) -> str:
    """The error a program reported in its JSON answer (``{"type": "error", "message": …}``, a status that is
    not success), or "". Used only to tell success from failure, never shown as the answer."""
    text = _ANSI.sub("", text or "").strip()
    try:
        doc = json.loads(text)
    except ValueError:
        lines = [ln for ln in text.splitlines() if ln.strip().startswith("{")]
        try:
            doc = json.loads(lines[-1]) if lines else None
        except ValueError:
            doc = None
    if not isinstance(doc, dict):
        return ""
    status = str(doc.get("status", "") or "").lower()
    if str(doc.get("type", "")).lower() == "error" or status in _FAILED_STATES or doc.get("is_error") is True:
        found = doc.get("message") or doc.get("error") or (doc.get("result") if doc.get("is_error") is True else "")
        return str(found or status or "error")[:500]
    return ""


def clean_answer(text: str, limit: int = ANSWER_LIMIT) -> tuple[str, bool]:
    """(answer, cut): colour codes, control and hidden characters removed, secrets scrubbed, and cut at
    a line or sentence end before ``limit`` characters when it is longer."""
    from .policy import _clean

    text = _clean(_ANSI.sub("", text or "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    for mark in ("\n\n", "\n", ". ", "! ", "? "):
        at = head.rfind(mark)
        if at >= limit * 0.6:
            head = head[: at + len(mark.rstrip(" "))]
            break
    return head.rstrip() + " …", True


def looks_signed_out(stderr: str, stdout: str = "") -> bool:
    return bool(_SIGN_IN_WORDS.search(f"{stderr[-4000:]}\n{stdout[-1000:]}"))


def sign_in_how(spec: ServerSpec) -> str:
    preset = resolved(spec)[1]
    if preset is not None and preset.sign_in_hint:
        return preset.sign_in_hint
    return N_("Open the app once yourself and sign in, then try again.")  # tr: how to sign in to a command-line app the user added


def missing_message(spec: ServerSpec) -> str:
    preset = cli_preset(spec.id) if spec.curated else None
    if preset is not None:
        return fmt(NOT_INSTALLED, app=preset.name, link=preset.install_url)
    return fmt(NOT_FOUND_OWN, program=spec.command[:80])


def ask(spec: ServerSpec, question: str, approved_key: str | None, *, stop: threading.Event | None = None,
        timeout_s: float | None = None) -> Outcome:
    """Run the app once with ``question`` and read its answer. Blocking. Never raises for the app's own
    failures: the ``Outcome`` says what happened in a plain sentence.

    A ready-made app gets a few more runs, each for a failure that says how to fix it: an older version
    that does not know one of its options runs without that one (``droppable``) or once with the plainer
    ``fallback_args``, never without what keeps it to reading; and an account that may not use the model
    the app is set to runs once with a model from the app's own list."""
    app = spec.name
    spec, preset = resolved(spec)
    found = program(spec)
    if found is None:
        return Outcome(False, message=missing_message(spec), code="missing")
    if approved_key != found.key:
        return Outcome(False, message=fmt(N_("Voxling needs your yes before it runs {app} the first time. Press Try it in Settings > Connections."), app=app),  # tr: a command-line app was not approved yet; "Try it" is a button
                       code="approve")
    if sys.platform != "win32":
        return Outcome(False, message=NOT_WINDOWS, code="start")
    cwd = working_folder(spec)
    if not os.path.isdir(cwd):
        return Outcome(False, message=fmt(N_("The working folder of {app} does not exist: {folder}"), app=app,  # tr: {folder} is a path
                                          folder=cwd[:200]), code="start")
    template: tuple[str, ...] = tuple(found.args)
    own_arguments = preset is not None and template == tuple(preset.args)  # not changed by the user
    retried = ""
    tried: set[str] = set()
    limit = float(timeout_s or spec.timeout_s)
    started = time.monotonic()
    while True:
        outcome, kind = _ask_once(spec, found.path, template, question, cwd, limit, stop)
        outcome.retried = retried
        if outcome.ok or outcome.code in ("stopped", "timeout", "start") or preset is None:
            break
        left = limit - (time.monotonic() - started)
        if left < 5:
            break
        if kind == OPTIONS and OPTIONS not in tried and preset.fallback_args and template == tuple(preset.args):
            tried.add(OPTIONS)
            template, retried, limit = tuple(preset.fallback_args), OPTIONS, left
            log.info("cli %s: this version does not know an option; asking again with the plainer arguments", spec.id)
            continue
        if kind == OPTIONS and own_arguments and outcome.refused_option in preset.droppable and \
                outcome.refused_option in template:
            template = tuple(a for a in template if a != outcome.refused_option)
            retried, limit = OPTIONS, left
            log.info("cli %s: this version does not know %s; asking again without it", spec.id, outcome.refused_option)
            continue
        if kind == OPTIONS and own_arguments:
            outcome.message = fmt(TOO_OLD, app=app)
        if kind == MODEL and MODEL not in tried and preset.model_flag and preset.model_flag not in template:
            tried.add(MODEL)
            model = usable_model(preset)
            if model:
                template, retried, limit = with_model(template, preset.model_flag, model), f"model:{model}", left
                log.info("cli %s: the account may not use its model; asking again with %s", spec.id, model)
                continue
        break
    outcome.seconds = round(time.monotonic() - started, 2)
    return outcome


def _ask_once(spec: ServerSpec, path: str, template: tuple[str, ...], question: str, cwd: str, limit: float,
              stop: threading.Event | None) -> tuple[Outcome, str]:
    """One run: (what it gave, the kind of failure its output shows)."""
    app = spec.name
    try:
        target = build_command(path, template, question)
    except ValueError:
        return Outcome(False, message=fmt(CANT_START, app=app), code="start"), ""
    try:
        res = run(target, cwd, limit, stop)
    except OSError as exc:
        log.warning("cli %s: could not start (error %s)", spec.id, getattr(exc, "winerror", None) or exc.errno)
        return Outcome(False, message=fmt(CANT_START, app=app), code="start"), ""
    # Counts and timings only: never the question or the answer.
    log.info("cli %s: exit=%s timed_out=%s stopped=%s %.2f s, %d/%d chars out/err", spec.id, res["exit_code"],
             res["timed_out"], res["stopped"], res["seconds"], len(res["stdout"]), len(res["stderr"]))
    base = {"exit_code": res["exit_code"], "seconds": res["seconds"], "raw": res["stdout"]}
    if res["stopped"]:
        return Outcome(False, message=fmt(STOPPED, app=app), code="stopped", **base), ""
    if res["timed_out"]:
        return Outcome(False, message=fmt(TIMED_OUT, app=app, seconds=f"{limit:g}"), code="timeout", **base), ""
    failure = json_failure(res["stdout"]) if spec.output == "json" else ""
    if res["exit_code"] != 0 or failure:
        kind = classify(f"{res['stderr']}\n{failure}", res["stdout"])
        _log_failure(spec, res, kind, question)
        if kind == OPTIONS and (m := _REFUSED_OPTION.search(res["stderr"])):
            base["refused_option"] = m.group(1)
        return _failed(spec, kind, base), kind
    answer, cut = clean_answer(read_answer(res["stdout"], spec.output, spec.json_field))
    if not answer:
        kind = classify(res["stderr"])
        _log_failure(spec, res, kind or "empty", question)
        if kind:
            return _failed(spec, kind, base), kind
        return Outcome(False, message=fmt(NO_ANSWER, app=app), code="empty", **base), ""
    return Outcome(True, answer=answer, cut=cut, **base), ""


def _failed(spec: ServerSpec, kind: str, base: dict[str, Any]) -> Outcome:
    """A failed run in plain words: what kind of failure it was, and what the user can do."""
    app = spec.name
    if kind == SIGN_IN:
        return Outcome(False, message=fmt(NEEDS_SIGN_IN, app=app, how=sign_in_how(spec)), code="sign_in", **base)
    if kind == MODEL:
        return Outcome(False, message=fmt(MODEL_REFUSED, app=app), code="model", **base)
    if kind == LIMIT_HIT:
        return Outcome(False, message=fmt(LIMIT, app=app), code="limit", **base)
    if kind == OFFLINE_KIND:
        return Outcome(False, message=fmt(OFFLINE, app=app), code="offline", **base)
    return Outcome(False, message=fmt(FAILED, app=app), code="failed", **base)


def _log_failure(spec: ServerSpec, res: dict[str, Any], kind: str, question: str) -> None:
    """What the program said when it failed, for the log: secrets scrubbed, the question left out, cut short."""
    from ..core.redact import scrub

    said = res["stderr"].strip() or res["stdout"].strip()
    q = clean_question(question).strip()
    if len(q) >= 4:
        said = said.replace(q, "<the question>")
    said = scrub(_ANSI.sub("", said))[-1500:]
    log.warning("cli %s: failed (%s), exit %s; it said: %s", spec.id, kind or "unknown", res["exit_code"], said)


def with_model(template: tuple[str, ...], flag: str, model: str) -> tuple[str, ...]:
    """The arguments with ``flag model`` added: before ``--`` when there is one, else at the end."""
    args = list(template)
    at = args.index("--") if "--" in args else len(args)
    return tuple(args[:at] + [flag, model] + args[at:])


_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,63}")


def usable_model(preset: CliPreset) -> str:
    """The first model the app's own list (``models_files``) shows to the user, by its priority; "" when none.
    Only the list is read: never the app's settings or sign-in."""
    for candidate in preset.models_files:
        path = _expand(candidate)
        if "%" in path or not os.path.isfile(path):
            continue
        try:
            if os.path.getsize(path) > 8 * 1024 * 1024:
                continue
            doc = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        models = doc.get("models") if isinstance(doc, dict) else doc
        if not isinstance(models, list):
            continue
        shown = [m for m in models if isinstance(m, dict) and m.get("visibility", "list") == "list"
                 and isinstance(m.get("slug"), str) and _MODEL_NAME.fullmatch(m["slug"])]
        shown.sort(key=lambda m: m.get("priority") if isinstance(m.get("priority"), (int, float)) else 1e9)
        if shown:
            return shown[0]["slug"]
    return ""


# --------------------------------------------------------------------------- signing in

STATUS_TIMEOUT_S = 15.0


def sign_in_state(spec: ServerSpec, stop: threading.Event | None = None) -> bool | None:
    """Is the app signed in, by its own quick check (``status_args``, run hidden)? True or False, or None
    when there is no such check or it did not tell (an older version, a time-out). Blocking."""
    spec, preset = resolved(spec)
    path = locate(spec)
    if preset is None or not preset.status_args or not path or sys.platform != "win32":
        return None
    try:
        res = run(build_command(path, preset.status_args, ""), working_folder(spec), STATUS_TIMEOUT_S, stop)
    except (OSError, ValueError):
        return None
    if res["timed_out"] or res["stopped"]:
        return None
    try:
        doc = json.loads(res["stdout"])
    except ValueError:
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("loggedIn"), bool):
        return doc["loggedIn"]
    said = f"{res['stdout']}\n{res['stderr']}"
    if res["exit_code"] == 0:
        return not looks_signed_out(said)
    return None if _OPTION_WORDS.search(said) else False


def sign_in_command(spec: ServerSpec) -> str | None:
    """The Command Prompt line that runs the app's own sign-in in a window the user sees, and waits for a key
    once it ends, so its last words stay readable. None when the app has no sign-in command or is missing."""
    spec, preset = resolved(spec)
    path = locate(spec)
    if preset is None or not preset.login_args or not path:
        return None
    line = " ".join(_cmd_arg(p) for p in (path, *preset.login_args))
    cmd = os.path.join(_system_root(), "System32", "cmd.exe")
    return f'"{cmd}" /d /s /c "title Voxling & {line} & echo. & pause"'


def open_sign_in(spec: ServerSpec) -> subprocess.Popen | None:
    """Open a console window running the app's sign-in (``login_args``). The user signs in there, in their
    browser; Voxling never sees what they type. None when it could not be opened."""
    target = sign_in_command(spec)
    if target is None or sys.platform != "win32":
        return None
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    try:
        return subprocess.Popen(target, cwd=working_folder(spec), env=env,
                                creationflags=0x00000010)  # CREATE_NEW_CONSOLE: a window of its own
    except OSError as exc:
        log.warning("cli %s: the sign-in window did not open (error %s)", spec.id,
                    getattr(exc, "winerror", None) or exc.errno)
        return None


# --------------------------------------------------------------------------- Detect: suggesting the flags

@dataclass(frozen=True)
class Suggestion:
    """Arguments for asking a program one question, found in its ``--help``, and why."""

    args: tuple[str, ...]
    output: str = "text"
    why: str = ""  # the help line it was found in (the program's words, shortened)


# (pattern in the help text, the arguments it suggests). First match wins: the plainest ways first.
_HELP_RULES: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = (
    (re.compile(r"^\s*exec\b.*non-?interactive", re.I | re.M), ("exec", QUESTION)),
    (re.compile(r"(?:^|\s)-p\b[^\n]*--print\b|--print\b[^\n]*(?:non-?interactive|print the response|and exit)", re.I),
     ("-p", QUESTION)),
    (re.compile(r"(?:^|\s)-p\b[^\n]*--prompt\b|--prompt\b[^\n]*(?:non-?interactive|headless|single|and exit)", re.I),
     ("-p", QUESTION)),
    (re.compile(r"(?:^|\s)--prompt\b", re.I), ("--prompt", QUESTION)),
    (re.compile(r"(?:^|\s)--print\b", re.I), ("--print", QUESTION)),
    (re.compile(r"(?:^|\s)--(?:non-interactive|headless)\b", re.I), ("--non-interactive", QUESTION)),
    (re.compile(r"(?:^|\s)(?:-q\b[^\n]*)?--query\b", re.I), ("--query", QUESTION)),
    (re.compile(r"(?:^|\s)run\b[^\n]*(?:prompt|message|question)", re.I | re.M), ("run", QUESTION)),
)
_TEXT_OUTPUT = re.compile(r"--output-format\b[^\n]*\btext\b", re.I)


def suggest(help_text: str) -> Suggestion | None:
    """A modest guess at how to ask a program one question without it waiting for you, from its help."""
    text = _ANSI.sub("", help_text or "")[:40_000]
    for pattern, args in _HELP_RULES:
        m = pattern.search(text)
        if m is None:
            continue
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        line = " ".join(text[start: end if end != -1 else len(text)].split())[:160]
        extra: tuple[str, ...] = ()
        if args[0] != "exec" and _TEXT_OUTPUT.search(text):
            extra = ("--output-format", "text")
        if args[0] == "--non-interactive":
            flag = "--headless" if re.search(r"(?:^|\s)--headless\b", text) and \
                not re.search(r"(?:^|\s)--non-interactive\b", text) else "--non-interactive"
            args = (flag, QUESTION)
        return Suggestion(tuple(args[:-1]) + extra + (args[-1],), "text", line)
    return None


def read_help(path: str, cwd: str, stop: threading.Event | None = None) -> str:
    """``<program> --help`` as text (what it printed on both streams). Blocking."""
    res = run(build_command(path, ("--help",), ""), cwd, HELP_TIMEOUT_S, stop)
    return f"{res['stdout']}\n{res['stderr']}"


__all__ = ["Found", "Outcome", "Suggestion", "ask", "build_command", "classify", "clean_answer", "clean_question",
           "desktop_app", "detect", "locate", "resolved", "open_sign_in", "program", "read_answer", "read_help", "sign_in_command",
           "sign_in_state", "signed_in", "suggest", "usable_model", "with_model", "working_folder", "INSTALLED",
           "MISSING", "SIGN_IN"]
