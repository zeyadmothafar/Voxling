"""The contract every background skill follows.

A skill does one well-defined job directly (Office through COM, files through
the file system, settings through Windows APIs), so the user sees the result
appear without Vayke clicking through windows. Skills never run arbitrary code
the model wrote, except the command-runner skill, which shows the exact
command and follows the user's command policy.

Rules for every skill:

* ``risk(args, ctx)`` is pure and fast. It says whether the call may run
  ("safe"), needs the user's yes ("confirm") or must not run ("deny"), with a
  plain reason the user reads. Deleting, sending, paying, changing security or
  network settings, installing, running commands and touching system folders
  are never "safe".
* ``run(args, ctx)`` does the work off the event loop (``asyncio.to_thread``
  for blocking calls), never shows a console window, never takes focus unless
  the skill is about focus, and returns a ``SkillResult`` with a short English
  summary for the model (the model words the reply to the user).
* Practice mode (``ctx.mode == "dry-run"``) never calls ``run``: the caller
  reports ``describe(args)``. "Show me how" (``guide``) never runs skills.
* Arguments are validated against ``params`` (JSON Schema, lower-case types)
  before ``risk`` and ``run`` see them.
* Paths: ``~`` and Windows known folders ("Desktop", "Documents",
  "Downloads", "Pictures", "Music", "Videos") are resolved by
  ``ctx.resolve_path``; relative paths are relative to the Documents folder.
* Nothing a skill logs may contain file contents, document text, typed text,
  window titles or command output. Counts, kinds and timings only.
"""
from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol

log = logging.getLogger("vayke.skills")

GROUPS: dict[str, str] = {  # group -> what it covers (for the model)
    "files": "Files and folders: create, read, write, copy, move, rename, delete to the Recycle Bin, search, zip.",
    "office": "Excel, Word, PowerPoint and Outlook through the apps themselves: workbooks, documents, slides, draft emails.",
    "system": "Windows settings and status: volume, brightness, dark mode, Wi-Fi, Bluetooth, power, notifications, "
              "battery, storage, network, opening Settings pages.",
    "apps": "Apps and windows: open, close, switch to, arrange, minimise, list running apps.",
    "media": "Media playback: play, pause, next, previous.",
    "clipboard": "The clipboard and screenshots.",
    "web": "Web pages and searches in the default browser.",
    "command": "Run a PowerShell or Command Prompt command, hidden, following the user's command policy.",
}


@dataclass
class Risk:
    level: str  # "safe" | "confirm" | "deny"
    reason: str = ""  # plain words for the user (wrap with N_()/fmt()); empty for "safe"
    kind: str = ""  # system | delete | send | files | command | network | install | privacy

    @staticmethod
    def safe() -> "Risk":
        return Risk("safe")


SAFE = Risk("safe")


@dataclass
class SkillResult:
    ok: bool
    summary: str  # one or two short English sentences for the model: what happened, or what went wrong
    data: dict[str, Any] = field(default_factory=dict)  # small structured facts (paths, counts, values); no secrets
    error: str = ""  # a plain sentence for the user when ok is False (wrap with N_()/fmt())

    def for_model(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "summary": self.summary}
        if self.data:
            out["data"] = self.data
        if self.error and not self.ok:
            out["error"] = str(self.error)
        return out


@dataclass
class SkillContext:
    settings: Any
    secrets: Any = None
    mode: str = "background"
    events: Any = None  # BrainEvents-like (notice, say); optional
    home: Path | None = None  # tests: a temporary folder standing in for the user's profile

    def known_folder(self, name: str) -> Path:
        base = self.home or Path(os.environ.get("USERPROFILE") or Path.home())
        return base / name

    def resolve_path(self, raw: str) -> Path:
        """``~``, known folder names and relative paths, as described in the module docstring."""
        text = (raw or "").strip().strip("\"'")
        if not text:
            raise ValueError("A path is needed.")
        base = self.home or Path(os.environ.get("USERPROFILE") or Path.home())
        if text.startswith("~"):
            return (base / text[1:].lstrip("\\/")).resolve()
        first, _, rest = text.replace("/", "\\").partition("\\")
        for known in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
            if first.lower() == known.lower():
                return (base / known / rest).resolve() if rest else (base / known).resolve()
        p = Path(text)
        if not p.is_absolute():
            p = base / "Documents" / p
        return p.resolve()


class Skill(Protocol):
    name: str  # "group.action", e.g. "office.excel_fill"
    group: str
    summary: str  # one line for the model: what it does and when to use it
    params: dict[str, Any]  # JSON Schema of the arguments
    # optional: ``timeout_s`` (float) overrides the runner's default time limit
    # optional: ``normalize(args) -> args`` fixes obvious near-misses ("youtube.com" -> "youtube") before checking

    def risk(self, args: dict[str, Any], ctx: SkillContext) -> Risk: ...

    def describe(self, args: dict[str, Any]) -> str:
        """What it would do, in one English sentence (Practice mode and confirmation pills)."""

    async def run(self, args: dict[str, Any], ctx: SkillContext) -> SkillResult: ...


@dataclass
class FunctionSkill:
    """A skill made from plain functions; most skills use this."""

    name: str
    summary: str
    params: dict[str, Any]
    do: Callable[[dict[str, Any], SkillContext], Awaitable[SkillResult]]
    describe_fn: Callable[[dict[str, Any]], str] | None = None
    risk_fn: Callable[[dict[str, Any], SkillContext], Risk] | None = None

    @property
    def group(self) -> str:
        return self.name.split(".", 1)[0]

    def risk(self, args: dict[str, Any], ctx: SkillContext) -> Risk:
        return self.risk_fn(args, ctx) if self.risk_fn else SAFE

    def describe(self, args: dict[str, Any]) -> str:
        return self.describe_fn(args) if self.describe_fn else f"{self.name} with {sorted(args)}"

    async def run(self, args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        return await self.do(args, ctx)


REGISTRY: dict[str, Skill] = {}


def register(skill: Skill) -> Skill:
    if skill.name in REGISTRY:
        raise ValueError(f"skill {skill.name!r} is registered twice")
    if skill.name.split(".", 1)[0] not in GROUPS:
        raise ValueError(f"skill {skill.name!r} is in an unknown group")
    REGISTRY[skill.name] = skill
    return skill


def get(name: str) -> Skill | None:
    return REGISTRY.get(name)


def groups() -> dict[str, list[Skill]]:
    out: dict[str, list[Skill]] = {}
    for s in REGISTRY.values():
        out.setdefault(s.group, []).append(s)
    return out


_loaded = False
_load_lock = threading.Lock()


def load_all() -> dict[str, Skill]:
    """Import every skill module in this package (each registers its skills). Thread-safe:
    a second caller waits until the first has finished loading."""
    global _loaded
    with _load_lock:
        if _loaded:
            return REGISTRY
        pkg = Path(__file__).parent
        for mod in pkgutil.iter_modules([str(pkg)]):
            if mod.name in ("base", "runner") or mod.name.startswith("_"):
                continue
            try:
                importlib.import_module(f"{__package__}.{mod.name}")
            except Exception:
                log.exception("skill module %s could not be loaded", mod.name)
        _loaded = True
    return REGISTRY
