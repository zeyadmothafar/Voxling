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
    "images": "Generate an image with a configured provider and save it on this PC.",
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


class AmbiguousFileName(ValueError):
    """More than one file in the active Explorer folder matches a bare name."""


@dataclass
class SkillContext:
    settings: Any
    secrets: Any = None
    mode: str = "background"
    events: Any = None  # BrainEvents-like (notice, say); optional
    home: Path | None = None  # tests: a temporary folder standing in for the user's profile
    extra_folders: list[Path] = field(default_factory=list)  # tests: stand-ins for folders open in Explorer
    active_folder: Path | None = None  # tests: the active Explorer tab's folder

    def known_folder(self, name: str) -> Path:
        """Desktop, Documents, ...: where Windows really keeps it (OneDrive can move them)."""
        if self.home is not None:
            return self.home / name
        real = _windows_known_folder(name)
        if real is not None:
            return real
        return Path(os.environ.get("USERPROFILE") or Path.home()) / name

    def find_existing(self, raw: str) -> Path:
        """Resolve a path or look up a bare name, with or without its extension.

        Prefer a unique match in the foreground Explorer folder. The usual Documents path,
        other known folders and other open folders provide the fallback.
        """
        text = (raw or "").strip().strip("\"'")
        path = self.resolve_path(raw)
        if any(sep in text for sep in ("\\", "/", ":")) or text.startswith("~"):
            return path
        known = text.lower() in ("desktop", "documents", "downloads", "pictures", "music", "videos")
        active = None if known else self.current_folder()
        if active is not None:
            exact, by_stem = self._match_file_name([active], text)
            if len(exact) == 1:
                return exact[0]
            if not exact and len(by_stem) == 1:
                return by_stem[0]
            if exact or by_stem:
                raise AmbiguousFileName(text)
        if path.exists():
            return path
        folders: list[Path] = []
        for name in ("Desktop", "Documents", "Downloads"):
            try:
                folders.append(self.known_folder(name))
            except OSError:
                continue
        try:
            folders.extend(self.open_folders())
        except Exception:  # noqa: BLE001 - Explorer not answering must not break a skill
            log.debug("reading File Explorer's folders failed")
        exact, by_stem = self._match_file_name(folders, text)
        if len(exact) == 1:
            return exact[0]
        if not exact and len(by_stem) == 1:
            return by_stem[0]
        return path

    @staticmethod
    def _match_file_name(folders: list[Path], text: str) -> tuple[list[Path], list[Path]]:
        want = text.lower()
        exact: list[Path] = []
        by_stem: list[Path] = []
        seen: set[str] = set()
        for base in folders:
            try:
                key = str(base.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                for entry in base.iterdir():
                    if entry.name.lower() == want:
                        exact.append(entry.resolve())
                    elif entry.stem.lower() == want and entry.is_file():
                        by_stem.append(entry.resolve())
            except OSError:
                continue
        return exact, by_stem

    def current_folder(self) -> Path | None:
        """The filesystem folder active in foreground Explorer, if there is one."""
        if self.home is not None:
            return self.active_folder
        from ..win.desktop_view import active_explorer_folder

        return active_explorer_folder()

    def open_folders(self) -> list[Path]:
        """Folders open in File Explorer (none in tests, where ``home`` stands in for the profile)."""
        if self.home is not None:
            return list(self.extra_folders)
        from ..win.desktop_view import explorer_folders

        return explorer_folders()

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
                folder = self.known_folder(known)
                return (folder / rest).resolve() if rest else folder.resolve()
        p = Path(text)
        if not p.is_absolute():
            p = self.known_folder("Documents") / p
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
    prepare_fn: Callable[[dict[str, Any], SkillContext], Awaitable[dict[str, Any] | SkillResult]] | None = None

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


# Windows' own idea of the user's folders (SHGetKnownFolderPath): OneDrive's folder backup moves
# Desktop and Documents to OneDrive, and other PCs move them to another drive.
_FOLDER_IDS = {
    "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "Pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "Music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "Videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}
_folder_cache: dict[str, Path | None] = {}


def _windows_known_folder(name: str) -> Path | None:
    if os.name != "nt" or name not in _FOLDER_IDS:
        return None
    if name in _folder_cache:
        return _folder_cache[name]
    found: Path | None = None
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                        ("d", ctypes.c_ubyte * 8)]

        guid = _GUID()
        ctypes.oledll.ole32.CLSIDFromString(_FOLDER_IDS[name], ctypes.byref(guid))
        out = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE,
                                                 ctypes.POINTER(ctypes.c_wchar_p)]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0 and out.value:
            found = Path(out.value)
        ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        log.debug("SHGetKnownFolderPath failed for %s", name, exc_info=True)
    _folder_cache[name] = found
    return found
