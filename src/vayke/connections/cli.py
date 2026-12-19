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
  (``vayke.win.jobs``): a time limit or a stop ends it and everything it started, and whatever it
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.text import N_, fmt
from . import programs
from .catalog import QUESTION, CliPreset, ServerSpec, cli_preset

log = logging.getLogger("vayke.connections.cli")

MAX_QUESTION = 4_000  # characters of a question passed to a program
ANSWER_LIMIT = 4_000  # characters of an answer handed to the model
OUTPUT_CAP = 256 * 1024  # bytes of a program's output kept
HELP_TIMEOUT_S = 20.0
CMD_LINE_LIMIT = 8_000  # Command Prompt's own limit is 8,191 characters

INSTALLED, MISSING, SIGN_IN = "installed", "missing", "sign_in"

NOT_INSTALLED = N_("Vayke couldn't find {app} on this PC. Install it from {link}, or pick its program with Browse in Settings > Connections.")  # tr: a command-line app such as Grok is not installed; {link} is a web address
NOT_FOUND_OWN = N_("Vayke couldn't find the program {program}. Install it, or pick it with Browse.")  # tr: the program of a command-line app the user added was not found; {program} is a name such as grok
NEEDS_SIGN_IN = N_("{app} needs you to sign in first. {how}")  # tr: a command-line app is installed but not signed in; {how} says how to sign in
TIMED_OUT = N_("{app} took longer than {seconds} seconds, so Vayke stopped it.")  # tr: a command-line app took too long; {app} is an app such as Grok
STOPPED = N_("Vayke stopped {app} before it answered.")  # tr: a command-line app was stopped; {app} is an app such as Grok
FAILED = N_("{app} ended with an error (exit code {code}).")  # tr: a command-line app failed; {app} is an app such as Grok, {code} a number
NO_ANSWER = N_("{app} finished but printed no answer.")  # tr: a command-line app gave no output; {app} is an app such as Grok
CANT_START = N_("Windows could not start {app}.")  # tr: a command-line app could not be started; {app} is an app such as Grok
NOT_WINDOWS = N_("Command-line apps can only run on Windows.")  # tr: why a command-line app did not run

_ANSI_BYTES = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
# What a program prints when it is not signed in (any of the apps, in English)
_SIGN_IN_WORDS = re.compile(
    r"not (?:logged|signed) in|please (?:log|sign) ?in|(?:log|sign) ?in (?:first|required|to continue)|"
    r"run [`'\"]?\S+ login|unauthori[sz]ed|\b401\b|authentication (?:failed|required|error)|"
    r"(?:missing|no|invalid) (?:api[ _-]?key|credentials)|api[ _-]?key (?:is )?(?:missing|not set|required|invalid)|"
    r"not authenticated|credentials? (?:not found|expired)|expired (?:token|session|credentials)", re.I)


# --------------------------------------------------------------------------- finding the program

@dataclass(frozen=True)
class Found:
    """Where a command-line app is on this PC, and whether it seems signed in."""

    state: str  # INSTALLED | MISSING | SIGN_IN
    path: str = ""  # its full path ("" when missing)


def _expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path))


def locate(spec: ServerSpec) -> str:
    """The full path of the app's program: the one set (a path, or a name Windows finds on PATH),
    else the first of the ready-made app's install folders that has it. "" when there is none."""
    found = programs.resolve(spec.command)
    if found is not None:
        return found.path
    preset = cli_preset(spec.id) if spec.curated else None
    if preset is not None:
        for candidate in preset.known_paths:
            path = _expand(candidate)
            if "%" not in path and os.path.isfile(path):
                return os.path.abspath(path)
    return ""


def signed_in(preset: CliPreset | None) -> bool | None:
    """True when a ready-made app shows signs of a sign-in (its credentials file, or its key in the
    environment), False when it shows none, None when Vayke cannot tell (it then finds out when it runs)."""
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
    path = locate(spec)
    if not path:
        return Found(MISSING)
    preset = cli_preset(spec.id) if spec.curated else None
    return Found(SIGN_IN if signed_in(preset) is False else INSTALLED, path)


def program(spec: ServerSpec) -> programs.Program | None:
    """What the user approves for this app: the program's full path and the argument template."""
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


# --------------------------------------------------------------------------- running it

@dataclass
class Outcome:
    """What one run of a command-line app gave."""

    ok: bool
    answer: str = ""  # the app's answer, cleaned (empty when not ok)
    message: str = ""  # a plain sentence (N_/fmt) when not ok
    code: str = ""  # "" | missing | approve | sign_in | timeout | stopped | failed | empty | start
    exit_code: int | None = None
    seconds: float = 0.0
    cut: bool = False  # the answer was longer than ANSWER_LIMIT
    raw: str = field(default="", repr=False)  # what it printed (for Detect), never logged


def _scratch(spec: ServerSpec) -> str:
    from ..core.config import config_dir

    folder = config_dir() / "apps" / spec.id
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder)


def working_folder(spec: ServerSpec) -> str:
    """The folder the app runs in: the one the user picked, else an empty folder of Vayke's own."""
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
        return str(doc.get("message") or doc.get("error") or status or "error")[:500]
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
    preset = cli_preset(spec.id) if spec.curated else None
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
    failures: the ``Outcome`` says what happened in a plain sentence."""
    app = spec.name
    found = program(spec)
    if found is None:
        return Outcome(False, message=missing_message(spec), code="missing")
    if approved_key != found.key:
        return Outcome(False, message=fmt(N_("Vayke needs your yes before it runs {app} the first time. Press Try it in Settings > Connections."), app=app),  # tr: a command-line app was not approved yet; "Try it" is a button
                       code="approve")
    if sys.platform != "win32":
        return Outcome(False, message=NOT_WINDOWS, code="start")
    cwd = working_folder(spec)
    if not os.path.isdir(cwd):
        return Outcome(False, message=fmt(N_("The working folder of {app} does not exist: {folder}"), app=app,  # tr: {folder} is a path
                                          folder=cwd[:200]), code="start")
    try:
        target = build_command(found.path, found.args, question)
    except ValueError:
        return Outcome(False, message=fmt(CANT_START, app=app), code="start")
    limit = float(timeout_s or spec.timeout_s)
    try:
        res = run(target, cwd, limit, stop)
    except OSError as exc:
        log.warning("cli %s: could not start (error %s)", spec.id, getattr(exc, "winerror", None) or exc.errno)
        return Outcome(False, message=fmt(CANT_START, app=app), code="start")
    # Counts and timings only: never the question or the answer.
    log.info("cli %s: exit=%s timed_out=%s stopped=%s %.2f s, %d/%d chars out/err", spec.id, res["exit_code"],
             res["timed_out"], res["stopped"], res["seconds"], len(res["stdout"]), len(res["stderr"]))
    base = {"exit_code": res["exit_code"], "seconds": res["seconds"], "raw": res["stdout"]}
    if res["stopped"]:
        return Outcome(False, message=fmt(STOPPED, app=app), code="stopped", **base)
    if res["timed_out"]:
        return Outcome(False, message=fmt(TIMED_OUT, app=app, seconds=f"{limit:g}"), code="timeout", **base)
    if res["exit_code"] != 0:
        if looks_signed_out(res["stderr"], res["stdout"]):
            return Outcome(False, message=fmt(NEEDS_SIGN_IN, app=app, how=sign_in_how(spec)), code="sign_in", **base)
        return Outcome(False, message=fmt(FAILED, app=app, code=res["exit_code"]), code="failed", **base)
    failure = json_failure(res["stdout"]) if spec.output == "json" else ""
    if failure:
        if looks_signed_out(failure, res["stderr"]):
            return Outcome(False, message=fmt(NEEDS_SIGN_IN, app=app, how=sign_in_how(spec)), code="sign_in", **base)
        return Outcome(False, message=fmt(FAILED, app=app, code=res["exit_code"]), code="failed", **base)
    answer, cut = clean_answer(read_answer(res["stdout"], spec.output, spec.json_field))
    if not answer:
        if looks_signed_out(res["stderr"]):
            return Outcome(False, message=fmt(NEEDS_SIGN_IN, app=app, how=sign_in_how(spec)), code="sign_in", **base)
        return Outcome(False, message=fmt(NO_ANSWER, app=app), code="empty", **base)
    return Outcome(True, answer=answer, cut=cut, **base)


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


__all__ = ["Found", "Outcome", "Suggestion", "ask", "build_command", "clean_answer", "clean_question", "detect",
           "locate", "program", "read_answer", "read_help", "signed_in", "suggest", "working_folder", "INSTALLED",
           "MISSING", "SIGN_IN"]
