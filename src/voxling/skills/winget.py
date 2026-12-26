"""Installing, updating and removing programs with winget, the Windows Package Manager.

``apps.install`` is how Voxling installs a program for "install VLC" or "set up uv": winget is signed by
Microsoft and installs from its own catalogue (the ``winget`` source) or the Microsoft Store (``msstore``).

1. Preparing (read-only, no question): ``winget search`` finds the package (or ``winget show`` for an id
   the model already has), ``winget show`` gives its publisher, and ``winget list`` says whether it is
   already installed. Several close matches come back as a short list for the user to pick from; none,
   a plain "not found" (with the publisher's own Windows install line for the apps Voxling knows,
   ``core.installs``).
2. One question: the package's name, publisher, id and source, and that saying yes accepts the package's
   licence (``--accept-package-agreements``). Windows may still ask for administrator permission (UAC);
   Voxling never answers that and never goes around it.
3. Installing silently, then reading it back with ``winget list``: the program is there (or, for an
   uninstall, gone; for an upgrade, without an update waiting).

``WINGET()`` makes the winget runner; tests replace it with a fake. Nothing logged here holds output.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Any

from voxling.core import private
from voxling.core.installs import path_after_install
from voxling.core.text import N_, fmt, join, marked

from .base import FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.winget")

LOOKUP_TIMEOUT_S = 60
INSTALL_TIMEOUT_S = 900  # a big program (an IDE, an office suite) takes minutes to download and install
ACTIONS = ("install", "upgrade", "uninstall")
SOURCES = ("winget", "msstore")
MAX_CHOICES = 6
CREATE_NO_WINDOW = 0x08000000
_COMMON = ("--accept-source-agreements", "--disable-interactivity")
_AGREE = ("--accept-package-agreements",)

# winget's own exit codes (HRESULTs, read as signed 32-bit numbers).
NO_PACKAGE_FOUND = -1978335212  # 0x8A150014
NO_UPDATE = -1978335189  # 0x8A15002B: nothing newer to install
ALREADY_INSTALLED = -1978335135  # 0x8A150061
CANCELLED = (1223, -2147023673)  # ERROR_CANCELLED, 0x800704C7: the user said no to Windows' administrator question

NOT_A_NAME = N_("That is not the name of a program: a name can't begin with a dash.")  # tr: why Voxling cannot install a program
WINGET_MISSING = N_("winget, the Windows Package Manager, is not on this PC. Install \"App Installer\" from the "
                    "Microsoft Store, then try again.")  # tr: why Voxling cannot install a program; keep "winget" and "App Installer"
_NEEDS_ADMIN = N_("Windows asked for administrator permission to install this, and it was not given, so nothing "
                  "was installed. Only you can give that permission; Voxling never does.")  # tr: why an install did not happen


# --------------------------------------------------------------------------- running winget


class Winget:
    """Runs winget hidden and returns (exit code, output). Blocking."""

    def path(self) -> str:
        found = shutil.which("winget")
        if found:
            return found
        alias = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe")
        return alias if os.path.exists(alias) else ""

    def available(self) -> bool:
        return sys.platform == "win32" and bool(self.path())

    def run(self, args: list[str], timeout: float) -> tuple[int, str]:
        exe = self.path()
        if not exe:
            raise FileNotFoundError("winget")
        proc = subprocess.Popen([exe, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW, close_fds=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"),
                            "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=10)
            proc.kill()
            out, _ = proc.communicate()
            raise TimeoutError(_text(out)) from None
        code = proc.returncode
        if code is not None and code > 0x7FFFFFFF:
            code -= 1 << 32  # Windows gives the HRESULT unsigned
        return int(code or 0), _text(out)


def WINGET() -> Any:  # noqa: N802 - a replaceable factory
    return Winget()


def _text(data: bytes | None) -> str:
    from .command import decode_output

    text = decode_output(data or b"")
    # winget draws a spinner and progress bars with \r and block characters: keep only the real lines
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line and not re.fullmatch(r"[-\\|/]|[\u2580-\u259f].*", line))


# --------------------------------------------------------------------------- reading winget's tables


@dataclass
class Package:
    name: str
    id: str
    version: str = ""
    source: str = ""
    publisher: str = ""
    available: str = ""  # winget list: a newer version waiting
    match: str = ""  # winget search: why it matched ("Moniker: vlc"); not shown

    def shown(self) -> dict[str, str]:
        return {k: v for k, v in asdict(self).items() if v and k != "match"}




def parse_table(text: str, kind: str = "search") -> list[Package]:
    """The rows of ``winget search`` (Name, Id, Version, [Match], Source) or ``winget list`` (Name, Id, Version,
    [Available], Source).

    Columns are cut where the header's words start (the header is in the user's language); a cut id
    ("Foo.Ba…") is left out, since installing it by that id would fail."""
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        if re.fullmatch(r"-{10,}", lines[i + 1].strip()) and len(lines[i].split()) >= 3:
            header = lines[i]
            break
    else:
        return []
    starts = [m.start() for m in re.finditer(r"\S+", header)]
    rows: list[Package] = []
    for line in lines[i + 2:]:
        if not line.strip() or len(line) < starts[1]:
            continue
        cells = [line[a:b].strip() for a, b in zip(starts, starts[1:] + [len(line) + 1])]
        cells += [""] * (len(starts) - len(cells))
        name, pid, version = cells[0], cells[1], cells[2]
        if not pid or " " in pid or pid.endswith("\u2026"):
            continue
        source = cells[-1] if len(cells) >= 4 and cells[-1].casefold() in SOURCES else ""
        extra = cells[3] if len(cells) >= 5 or (len(cells) == 4 and not source) else ""
        rows.append(Package(name, pid, version, source, available=extra if kind == "list" else "",
                            match=extra if kind == "search" else ""))
    return rows


def _field(text: str, *labels: str) -> str:
    for label in labels:
        m = re.search(rf"^\s*{label}\s*:\s*(.+)$", text, re.I | re.M)
        if m:
            return m.group(1).strip()
    return ""


def _known_line(name: str) -> str:
    """The publisher's own Windows install line for an app Voxling knows, for when winget does not have it."""
    from voxling.core.installs import WINDOWS_INSTALL_LINES

    key = " ".join(re.sub(r"[^\w]+", " ", name.casefold()).split())
    for words, line in WINDOWS_INSTALL_LINES:
        if any(w == key or w in key.split() or key.startswith(w + " ") for w in words):
            return line
    return ""


# --------------------------------------------------------------------------- preparing


def _action(args: dict[str, Any]) -> str:
    action = str(args.get("action") or "install").strip().lower()
    return action if action in ACTIONS else "install"


async def _winget(w: Any, args: list[str], timeout: float = LOOKUP_TIMEOUT_S) -> tuple[int, str]:
    return await asyncio.to_thread(w.run, args, timeout)


async def _show(w: Any, pid: str, source: str = "") -> Package | None:
    args = ["show", "--id", pid, "--exact", *(["--source", source] if source else []), *_COMMON]
    code, out = await _winget(w, args)
    if code != 0:
        return None
    found = re.search(r"^\S.*?\s\[(?P<id>[^\]\s]+)\]\s*$", out, re.M)  # "Found uv [astral-sh.uv]"
    name = re.sub(r"^\S+\s+", "", found.group(0)).rsplit(" [", 1)[0].strip() if found else pid
    return Package(name or pid, found.group("id") if found else pid,
                   _field(out, "Version", "Versión", "Versie"), source,
                   _field(out, "Publisher", "Herausgeber", "Éditeur", "Editor", "Uitgever", "الناشر"))


async def _installed(w: Any, pid: str) -> Package | None:
    code, out = await _winget(w, ["list", "--id", pid, "--exact", *_COMMON])
    if code != 0:
        return None
    return next((p for p in parse_table(out, "list") if p.id.casefold() == pid.casefold()), None)


def _pick(rows: list[Package], query: str) -> Package | list[Package] | None:
    """The one package ``query`` means, the close matches to choose from, or None for nothing."""
    if not rows:
        return None
    q = query.casefold().strip()
    exact = [p for p in rows if q in (p.id.casefold(), p.name.casefold(), p.id.casefold().rsplit(".", 1)[-1])
             or p.match.casefold() in (f"moniker: {q}", f"command: {q}")]
    if len(exact) > 1:
        exact = [p for p in exact if p.source.casefold() != "msstore"] or exact
    if len(exact) == 1:
        return exact[0]
    if len(rows) == 1:
        return rows[0]
    return (exact or rows)[:MAX_CHOICES]


def _answer(summary: str, data: dict[str, Any] | None = None, ok: bool = True, error: str = "",
            verified: bool | None = None, seen: str = "") -> dict[str, Any]:
    """A finished answer from preparing (nothing to ask about): the step returns it as it is."""
    return {"ok": ok, "summary": summary, "data": data or {}, "error": error, "verified": verified, "seen": seen}


def _kept_here() -> SkillResult | None:
    """winget asks online stores for every search, install and update: none of it in "On this PC only"."""
    if not private.local_only():
        return None
    return SkillResult(False, private.BLOCKED, error=private.BLOCKED)


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    refused = _kept_here()
    if refused is not None:
        return refused
    action = _action(args)
    query = str(args.get("id") or args.get("name") or "").strip()
    if not query:
        return SkillResult(False, "Say which program (name, or id from an earlier result).",
                           error=N_("Say which program to install."))
    if _is_switch(query):
        return SkillResult(False, "A program's name or id can't begin with a dash: winget would read it as one of its "
                           "own options. Give the name alone.", error=NOT_A_NAME)
    w = WINGET()
    if not w.available():
        return SkillResult(False, "winget is not on this PC, so nothing can be installed this way. The user can "
                           "install App Installer from the Microsoft Store.", error=WINGET_MISSING)
    out = dict(args)
    try:
        if action == "install":
            package = await _find(w, args, query)
        else:
            package = await _find_installed(w, args, query, action)
    except (TimeoutError, OSError) as exc:
        log.info("winget lookup failed (%s)", type(exc).__name__)
        return SkillResult(False, "winget did not answer in time; nothing was changed.",
                           error=N_("winget did not answer in time, so nothing was changed."))
    if isinstance(package, SkillResult):
        return package
    if isinstance(package, dict):  # an answer with no question: already installed, a list to choose from
        out["_answer"] = package
        return out
    out["_package"] = package.shown()
    return out


def _is_switch(query: str) -> bool:
    """Would winget read this name or id as one of its options ("--manifest", "-q")? No package begins with a dash."""
    return query.lstrip("\"' ")[:1] in ("-", "\u2013", "\u2014", "\u2212")


async def _find(w: Any, args: dict[str, Any], query: str) -> Package | SkillResult | dict[str, Any]:
    source = str(args.get("source") or "").strip().lower()
    source = source if source in SOURCES else ""
    if args.get("id"):
        package = await _show(w, query, source)
        if package is None:
            return _not_found(query)
    else:
        code, text = await _winget(w, ["search", query, *(["--source", source] if source else []), *_COMMON])
        picked = _pick(parse_table(text) if code == 0 else [], query)
        if picked is None:
            return _not_found(query)
        if isinstance(picked, list):
            choices = [p.shown() for p in picked]
            listed = "; ".join(f"{p.name} ({p.id}, {p.source or 'winget'})" for p in picked)
            return _answer(f"winget has several packages for {query!r}: {listed}. Ask the user which one they "
                           "mean (by name), then call apps.install again with its id.", {"choices": choices},
                           ok=True)
        package = await _show(w, picked.id, picked.source) or picked
        package.source = package.source or picked.source
    have = await _installed(w, package.id)
    if have is not None:
        newer = f"; version {have.available} is available (apps.install action upgrade)" if have.available else ""
        return _answer(f"{package.name} ({package.id}) is already installed, version {have.version or '?'}{newer}.",
                       {"package": package.shown(), "installed": have.shown()}, verified=True,
                       seen=f"winget list shows {package.id}")
    return package


async def _find_installed(w: Any, args: dict[str, Any], query: str, action: str) -> Package | SkillResult | dict:
    if args.get("id"):
        have = await _installed(w, query)
    else:
        code, text = await _winget(w, ["list", query, *_COMMON])
        picked = _pick(parse_table(text, "list") if code == 0 else [], query)
        if isinstance(picked, list):
            listed = "; ".join(f"{p.name} ({p.id})" for p in picked)
            return _answer(f"Several installed programs match {query!r}: {listed}. Ask the user which one, then "
                           f"call apps.install again with action {action} and its id.",
                           {"choices": [p.shown() for p in picked]})
        have = picked
    if have is None:
        return SkillResult(False, f"winget does not list {query!r} as installed, so there is nothing to {action}.",
                           error=fmt('"{name}" is not installed, as far as winget can tell.', name=query))
    if action == "upgrade" and not have.available:
        return _answer(f"{have.name} ({have.id}) is installed, version {have.version or '?'}, and winget has no "
                       "newer version.", {"installed": have.shown()}, verified=True,
                       seen="winget lists no newer version")
    shown = await _show(w, have.id)
    if shown is not None:
        have.publisher = shown.publisher
        have.source = have.source or shown.source
    return have


def _not_found(query: str) -> SkillResult:
    line = _known_line(query)
    if line:
        return SkillResult(False, f"winget has no package for {query!r}. Its publisher's own Windows install "
                           f"command is: {line} . Offer to run it with command.run (the user sees it and approves "
                           "it); never use a Linux (bash) command.", {"windows_install_command": line},
                           error=fmt('winget has no package called "{name}".', name=query))
    return SkillResult(False, f"winget has no package for {query!r}. Try another name, or the program's own website "
                       "(say which; never a bash command on Windows).",
                       error=fmt('winget has no package called "{name}".', name=query))


# --------------------------------------------------------------------------- the question


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    if args.get("_answer"):
        return Risk.safe()
    p = args.get("_package") or {}
    name = str(p.get("name") or args.get("name") or args.get("id") or "")
    pid = str(p.get("id") or args.get("id") or "")
    publisher = str(p.get("publisher") or "") or marked(N_("a publisher winget does not name"))  # tr: stands for the company that makes a program, when winget does not say
    source = str(p.get("source") or "winget")
    action = _action(args)
    if action == "uninstall":
        return Risk("confirm", fmt("Voxling will uninstall {name} by {publisher} ({id}) with winget.",
                                   name=name, publisher=publisher, id=pid), "install",
                    fmt("Uninstall {name} by {publisher}.", name=name, publisher=publisher))  # tr: {name} is a program, {publisher} the company that makes it, {id} winget's id for it
    if action == "upgrade":
        reason = fmt("Voxling will update {name} by {publisher} ({id}, from {source}) to its newest version with "
                     "winget, the Windows Package Manager. Saying yes also accepts the package's licence terms.",
                     name=name, publisher=publisher, id=pid, source=source)  # tr: {name} is a program, {publisher} the company that makes it, {id} winget's id for it, {source} is winget or msstore
        spoken = fmt("Update {name} by {publisher}, and accept its licence.", name=name, publisher=publisher)  # tr: said aloud, and then "Shall I?"; {name} is a program, {publisher} the company that makes it
    else:
        reason = fmt("Voxling will install {name} by {publisher} ({id}, from {source}) with winget, the Windows "
                     "Package Manager. Saying yes also accepts the package's licence terms.",
                     name=name, publisher=publisher, id=pid, source=source)  # tr: {name} is a program, {publisher} the company that makes it, {id} winget's id for it, {source} is winget or msstore
        spoken = fmt("Install {name} by {publisher}, and accept its licence.", name=name, publisher=publisher)  # tr: said aloud, and then "Shall I?"; {name} is a program, {publisher} the company that makes it
    return Risk("confirm", join(reason, N_("Windows may ask for administrator permission; only you can give it.")),
                "install", spoken)


def _describe(args: dict[str, Any]) -> str:
    p = args.get("_package") or {}
    what = str(p.get("name") or args.get("name") or args.get("id") or "a program")
    verb = {"install": "Install", "upgrade": "Update", "uninstall": "Uninstall"}[_action(args)]
    return f"{verb} {what} with winget."


# --------------------------------------------------------------------------- doing it


def _failure(action: str, code: int, out: str, name: str) -> SkillResult:
    low = out.casefold()
    data = {"exit_code": code, "output": out[-1500:]}
    if code in CANCELLED or "cancelled" in low or "canceled" in low:
        return SkillResult(False, f"Windows asked for administrator permission to {action} {name} and it was not "
                           "given (or the installer was cancelled), so nothing changed.", data, error=_NEEDS_ADMIN)
    if "administrator" in low or "elevat" in low:
        return SkillResult(False, f"{name} needs administrator permission to {action}, which was not given. The "
                           "user can run winget from an administrator terminal themselves.", data, error=_NEEDS_ADMIN)
    if code == NO_PACKAGE_FOUND:
        return SkillResult(False, f"winget could not find {name} any more.", data,
                           error=fmt('winget has no package called "{name}".', name=name))
    return SkillResult(False, f"winget could not {action} {name} (exit code {code}); the end of its output is in "
                       "data.output. Say so plainly.", data,
                       error=fmt("winget could not do it (exit code {code}).", code=code))


async def _do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    answer = args.get("_answer")
    if answer:
        return SkillResult(bool(answer.get("ok", True)), str(answer.get("summary") or ""), dict(answer.get("data") or {}),
                           str(answer.get("error") or ""), answer.get("verified"), str(answer.get("seen") or ""))
    refused = _kept_here()
    if refused is not None:
        return refused
    p = args.get("_package")
    if not p:
        prepared = await _prepare(args, ctx)  # called without the runner (a chain, a test)
        if isinstance(prepared, SkillResult):
            return prepared
        if prepared.get("_answer") or not prepared.get("_package"):
            return await _do(prepared, ctx)
        p = prepared["_package"]
    action = _action(args)
    pid, name = str(p.get("id") or ""), str(p.get("name") or p.get("id") or "")
    source = str(p.get("source") or "")
    if not pid or _is_switch(pid):
        return SkillResult(False, "winget gave no id that can be used, so nothing was changed.", error=NOT_A_NAME)
    w = WINGET()
    if not w.available():
        return SkillResult(False, "winget is not on this PC.", error=WINGET_MISSING)
    exact = ["--id", pid, "--exact", *(["--source", source] if source and action != "uninstall" else [])]
    if action == "uninstall":
        command = ["uninstall", *exact, "--silent", *_COMMON]
    else:
        command = [action, *exact, "--silent", *_AGREE, *_COMMON]
    log.info("winget %s started", action)
    try:
        code, out = await _winget(w, command, INSTALL_TIMEOUT_S)
    except TimeoutError:
        return SkillResult(False, f"winget took longer than {INSTALL_TIMEOUT_S // 60} minutes, so Voxling stopped it; "
                           f"{name} may be only partly {action}ed.", {"id": pid},
                           error=fmt("It took longer than {minutes} minutes, so Voxling stopped it.",
                                     minutes=INSTALL_TIMEOUT_S // 60))
    except OSError:
        return SkillResult(False, "winget could not be started.", error=WINGET_MISSING)
    log.info("winget %s ended with exit code %s", action, code)
    if code not in (0, NO_UPDATE, ALREADY_INSTALLED):
        return _failure(action, code, out, name)
    # The read-back: what winget lists now.
    try:
        have = await _installed(w, pid)
    except (TimeoutError, OSError):
        have = None
        checked = False
    else:
        checked = True
    data: dict[str, Any] = {"id": pid, "name": name, "exit_code": code}
    if have is not None:
        data["installed"] = have.shown()
    if action == "uninstall":
        if not checked:
            return SkillResult(True, f"winget uninstalled {name}; Voxling could not check it afterwards.", data)
        if have is None:
            return SkillResult(True, f"Uninstalled {name} ({pid}); winget no longer lists it.", data,
                               verified=True, seen=f"winget list has no {pid}")
        return SkillResult(True, f"winget finished, but it still lists {name} ({pid}) as installed.", data,
                           verified=False, seen=f"winget list still shows {pid}")
    if not checked:
        return SkillResult(True, f"winget finished the {action} of {name}; Voxling could not check it afterwards.",
                           data)
    if have is None:
        return SkillResult(True, f"winget finished, but {name} ({pid}) is not listed as installed.", data,
                           verified=False, seen=f"winget list has no {pid}")
    if action == "upgrade" and have.available:
        return SkillResult(True, f"winget finished, but {name} still has version {have.available} waiting.", data,
                           verified=False, seen=f"winget list shows {have.available} available")
    done = "Updated" if action == "upgrade" else "Installed"
    where = "It is in the Start menu (or on PATH for a command-line tool; a new terminal may be needed)."
    added = path_after_install()  # a command-line tool's new PATH: Voxling's own commands and new windows find it
    if added:
        data["path_added"] = added
        where = ("It is in the Start menu, or on PATH for a command-line tool: Voxling told Windows about the new "
                 "PATH, so a new PowerShell opened from the Start menu finds it, and so do the commands Voxling runs. "
                 "A terminal inside another app (VS Code, the Claude app) keeps its old settings until that app "
                 "restarts.")
    return SkillResult(True, f"{done} {name} ({pid}), version {have.version or '?'}. {where}", data,
                       verified=True, seen=f"winget list shows {pid} {have.version}".strip())


_SKILL = FunctionSkill(
    name="apps.install",
    summary=("Install, update or uninstall a program with winget (Windows Package Manager): finds it, the user "
             "approves name and publisher once, then it installs silently and checks."),
    params={
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 120, "description": "The program, e.g. VLC."},
            "action": {"type": "string", "enum": list(ACTIONS), "description": "install (default), upgrade or uninstall."},
            "id": {"type": "string", "maxLength": 200, "description": "winget id from an earlier result."},
            "source": {"type": "string", "enum": list(SOURCES)},
        },
        "additionalProperties": False,
    },
    do=_do,
    describe_fn=_describe,
    risk_fn=_risk,
    prepare_fn=_prepare,
)
_SKILL.timeout_s = INSTALL_TIMEOUT_S + 30
register(_SKILL)
