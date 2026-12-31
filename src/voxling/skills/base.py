"""The contract every background skill follows.

A skill does one well-defined job directly (Office through COM, files through
the file system, settings through Windows APIs), so the user sees the result
appear without Voxling clicking through windows. Skills never run arbitrary code
the model wrote, except the command-runner skill, which shows the exact
command and follows the user's command policy.

Rules for every skill:

* ``risk(args, ctx)`` is pure and fast. It says whether the call may run
  ("safe"), needs the user's yes ("confirm") or must not run ("deny"), with a
  plain reason the user reads. Deleting, sending, paying, changing security or
  network settings, installing, running commands and touching system folders
  are never "safe". Every "confirm" has a permission kind (``Risk.permission``,
  ``core.standing``): only a kind marked not sensitive there can be allowed
  for good, and a skill may return such a kind only when the cost or the AI
  service is its one reason to ask (a question that is also about anything
  else names the sensitive kind).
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
  It is the one place every skill path passes, so it also refuses
  (``UnsafePath``) device and ``\\\\?\\`` paths, network shares, NTFS streams,
  reserved device names (CON, NUL, COM1...) and Voxling's own settings and data.
* Nothing a skill logs may contain file contents, document text, typed text,
  window titles or command output. Counts, kinds and timings only.
"""
from __future__ import annotations

import ctypes
import importlib
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Awaitable, Callable, Protocol

from voxling.core.text import fmt

log = logging.getLogger("voxling.skills")

KNOWN_FOLDER_NAMES = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")

GROUPS: dict[str, str] = {  # group -> what it covers (for the model)
    "files": "Files and folders: create, read, write, copy, move, rename, delete to the Recycle Bin, search, zip.",
    "office": "Excel, Word, PowerPoint and Outlook through the apps themselves: workbooks, documents, slides, draft emails.",
    "images": "Generate an image with a configured provider and save it on this PC.",
    "draw": "Draw a picture from simple shapes, save it as a PNG and show it in Paint.",
    "system": "Windows settings and status: volume, brightness, dark mode, Wi-Fi, Bluetooth, power, notifications, "
              "battery, storage, network, opening Settings pages.",
    "apps": "Apps and windows: open, close, switch to, arrange, minimise, list running apps.",
    "media": "Media playback: play, pause, next, previous.",
    "clipboard": "The clipboard and screenshots.",
    "web": "Web pages, searches, YouTube and web mail in the user's browser.",
    "command": "Run a PowerShell or Command Prompt command, hidden, following the user's command policy.",
    "voxling": "Voxling's own Settings window, at a page.",
    "connections": "Set up Voxling's connections to AI apps on this PC and to online apps.",
}


@dataclass
class Risk:
    level: str  # "safe" | "confirm" | "deny"
    reason: str = ""  # plain words for the user (wrap with N_()/fmt()); empty for "safe"
    # system | delete | send | files | command | network | install | privacy | power | quit. Turning off
    # "Ask before risky actions" skips only "files" and "system" (runner.SKIPPABLE_KINDS): anything
    # that runs code, ends work unsaved or reaches private areas must use another kind.
    kind: str = ""
    # The question in the fewest true words, for the voice that asks it (``brain.live.app_voice``): "Run ipconfig." The
    # card shows ``reason``. "" where the title and the reason are read out.
    spoken: str = ""
    # The permission kind of a question (``core.standing.KINDS``): what a yes to it is a yes to, and whether the user
    # may allow it for good. "" takes the kind the risk kind stands for (``standing.FROM_RISK_KIND``: delete, send,
    # command, install, privacy, power, quit); "files", "system" and "network" say too little, so a question of
    # those names its kind here. Anything without one is "unclear", which always asks.
    permission: str = ""
    # For a kind the user may allow for good: the service it goes to ("voxling", or "key:<provider>": allowing it
    # for one does not allow it for another) and how many units this call takes (images, videos), for the bound.
    scope: str = ""
    size: int = 1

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
    # The completion contract (``voxling.brain.evidence``). A skill that changes something says whether it read
    # the change back afterwards: True, it looked and saw it (``seen`` says what); False, it looked and the
    # change is not there (the runner reports the call as failed); None, it did not look. Read-only skills
    # leave it None.
    verified: bool | None = None
    seen: str = ""  # what the read-back saw, in short English for the model ("B2 now reads 42"); no secrets
    # How to reverse this change exactly (``voxling.brain.undo``): the skill calls that put things back, in the
    # order they run, each ``{"skill": name, "args": {...}}``. None: it cannot be undone (or changed nothing).
    # Never sent to the model and never written to the history: it may hold paths and window handles.
    undo: list[dict[str, Any]] | None = None
    # This call changed nothing (a command that only reads): its output is the answer, so it needs no
    # read-back even when the skill can change things on other calls (``command.run``).
    read_only: bool = False

    def for_model(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "summary": self.summary}
        if self.data:
            out["data"] = self.data
        if self.error and not self.ok:
            out["error"] = str(self.error)
        if self.verified is not None:
            out["verified"] = self.verified
        if self.seen:
            out["seen"] = self.seen
        if self.read_only:
            out["read_only"] = True
        return out


class AmbiguousFileName(ValueError):
    """More than one file in the active Explorer folder matches a bare name."""


class UnsafePath(ValueError):
    """A path no skill may touch; ``message`` is a plain sentence for the user."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\", "\\??\\")
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$", "clock$",
                             *(f"com{c}" for c in "0123456789¹²³"),
                             *(f"lpt{c}" for c in "0123456789¹²³")})


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _inside(path: Path | str, root: Path | str) -> bool:
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def voxling_folders() -> list[tuple[Path, bool]]:
    """Voxling's own settings and data: ``(path, whole_folder)``. Worked out without creating them.

    With VOXLING_HOME (tests, portable use) the settings sit loose in that folder, so only the
    files themselves are guarded there; the data folder is guarded whole either way.
    """
    from ..core.config import APP_NAME, LEGACY_APP_NAMES, home_env, local_root, roaming_root

    override = home_env()
    if override:
        home = Path(override)
        return [(home / "data", True), (home / "settings.json", False), (home / "ui_state.json", False),
                (home / "connections.json", False), (home / "apps", True)]
    # The folders of the app's old names (Vayke, Amrak) too: one left behind by the move still holds the data.
    names = (APP_NAME, *LEGACY_APP_NAMES)
    return [(roaming_root() / n, True) for n in names] + [(local_root() / n, True) for n in names]


def is_voxling_data(path: Path) -> bool:
    """Is ``path`` Voxling's settings, history, memory or logs (never for a skill to read or change)?"""
    for root, whole in voxling_folders():
        if whole and _inside(path, root):
            return True
        # settings.json.tmp and other siblings written next to the settings file count too
        if not whole and _norm(path.parent) == _norm(root.parent) and \
                os.path.normcase(path.name).startswith(os.path.normcase(root.name)):
            return True
    return False


def _redirected_share(text: str) -> bool:
    """A network path inside a known folder Windows itself keeps on a share (folder redirection)."""
    for name in _FOLDER_IDS:
        real = _windows_known_folder(name)
        if real is not None and str(real).startswith("\\\\") and _inside(text, real):
            return True
    return False


def check_path(path: Path | str, *, allow_share: bool = False) -> None:
    """Raise ``UnsafePath`` for a path no skill may touch. Pure string checks: never touches the disk."""
    text = str(path).replace("/", "\\")
    if text.startswith(_DEVICE_PREFIXES):
        raise UnsafePath(fmt('"{path}" is a device path, which Voxling does not use.', path=str(path)))
    if text.startswith("\\\\") and not (allow_share and _redirected_share(text)):
        # Even looking at a share makes Windows sign in to that server, so refuse before any disk call.
        raise UnsafePath(fmt('"{path}" is on a network share, which Voxling does not use.', path=str(path)))
    drive = PureWindowsPath(text).drive
    if ":" in text[len(drive):]:
        raise UnsafePath(fmt('"{path}" is not a valid path: a colon may only follow the drive letter.',
                             path=str(path)))
    for part in PureWindowsPath(text).parts[1 if drive else 0:]:
        stem = part.rstrip(". ").split(".", 1)[0].rstrip(" ").lower()
        if stem in _RESERVED_NAMES:
            raise UnsafePath(fmt('"{name}" is a name Windows keeps for devices, so Voxling will not use it.',
                                 name=part))
    if is_voxling_data(Path(text)):
        raise UnsafePath(fmt("\"{path}\" holds Voxling's own settings and history, which its skills do not touch.",
                             path=str(path)))


@dataclass
class SkillContext:
    settings: Any
    secrets: Any = None
    mode: str = "background"
    events: Any = None  # BrainEvents-like (notice, say); optional
    home: Path | None = None  # tests: a temporary folder standing in for the user's profile
    extra_folders: list[Path] = field(default_factory=list)  # tests: stand-ins for folders open in Explorer
    active_folder: Path | None = None  # tests: the active Explorer tab's folder
    made: tuple[str, ...] = ()  # full paths of the files Voxling made in this conversation (the runner's record)
    # The web pages and tabs web.open opened in this conversation (the runner's record, changed in place): a
    # "continue" opens only what is missing.
    opened_tabs: dict | None = None
    # The user's request as heard (casefolded; the runner's record), "" when not known: a calendar the words name,
    # and the files a document skill may touch without asking (the ones the request names).
    request: str = ""
    lines: tuple[str, ...] = ()  # the same request line by line, the newest last: what the user asks for now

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

    def _match_file_name(self, folders: list[Path], text: str) -> tuple[list[Path], list[Path]]:
        want = text.lower()
        exact: list[Path] = []
        by_stem: list[Path] = []
        seen: set[str] = set()
        for base in folders:
            try:
                check_path(base, allow_share=self.home is None)  # an Explorer window may show a share
            except UnsafePath:
                continue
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
        # a link in a folder can lead anywhere: its target passes the same checks as a typed path
        for found in (exact, by_stem):
            for p in found:
                check_path(p, allow_share=self.home is None)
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
        """``~``, known folder names and relative paths, as described in the module docstring.

        Raises ``UnsafePath`` (a ValueError) for paths no skill may touch, checked on the text
        before anything reaches the disk and again on the result (links can lead elsewhere)."""
        text = (raw or "").strip().strip("\"'")
        if not text:
            raise ValueError("A path is needed.")
        check_path(text, allow_share=self.home is None)
        base = self.home or Path(os.environ.get("USERPROFILE") or Path.home())
        if text.startswith("~"):
            joined = base / text[1:].lstrip("\\/")
        else:
            first, _, rest = text.replace("/", "\\").partition("\\")
            known = next((k for k in KNOWN_FOLDER_NAMES if first.lower() == k.lower()), None)
            if known is not None:
                folder = self.known_folder(known)
                joined = folder / rest if rest else folder
            else:
                # "D:" and "D:notes" mean the drive's root, not the folder D: last had open
                joined = Path(re.sub(r"^([A-Za-z]:)(?![\\/])", r"\1\\", text))
                if not joined.is_absolute():
                    joined = self.known_folder("Documents") / joined
        check_path(joined, allow_share=self.home is None)
        resolved = joined.resolve()
        check_path(resolved, allow_share=self.home is None)
        return resolved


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
    read_only: bool = False  # it changes nothing, so it needs no read-back (see also brain.evidence.READ_ONLY_SKILLS)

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


# Every skill module, by name. A fixed list, not a scan of this folder: inside a packaged build
# (PyInstaller, Nuitka) the modules sit in an archive, where pkgutil.iter_modules finds nothing and
# every background skill would silently vanish. tests/test_packaging.py keeps it equal to the folder.
SKILL_MODULES: tuple[str, ...] = (
    "apps", "calendar_check", "calendar_event", "chains", "clipboard", "command", "connect", "draw", "events", "files", "images",
    "media", "office", "office_model", "system", "video", "web", "web_act", "web_go", "web_links", "web_read", "webmail", "winget",
    "word_rewrite",
)
NOT_SKILL_MODULES: tuple[str, ...] = ("app_rules", "base", "browsers", "calendar_change", "chart_layout", "chart_wishes", "deck_wishes", "docx_write",
                                     "counted", "drawn", "end_state", "event_form", "event_words", "google_calendar", "guests",
                                     "mail_subject", "mail_translate", "news_sites",
                                     "new_window", "one_each", "poster", "progress", "recipients", "runner", "spoken_address", "summarize", "teams_guests", "teams_move", "undo",
                                     "web_page", "web_results", "web_safe", "web_tabs", "when", "xlsx_text", "youtube", "youtube_kind")  # the machinery, not skills

_loaded = False
_load_lock = threading.Lock()


def load_all() -> dict[str, Skill]:
    """Import every skill module in this package (each registers its skills). Thread-safe:
    a second caller waits until the first has finished loading."""
    global _loaded
    with _load_lock:
        if _loaded:
            return REGISTRY
        for name in SKILL_MODULES:
            try:
                importlib.import_module(f"{__package__}.{name}")
            except Exception:
                log.exception("skill module %s could not be loaded", name)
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
_folder_lock = threading.Lock()


class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


_known_folder_api: tuple[Any, Any, Any] | None = None


def _folder_api() -> tuple[Any, Any, Any]:
    """Private DLL handles with their own prototypes: ``ctypes.windll`` is shared by every module,
    so setting argtypes there races other threads and other code."""
    global _known_folder_api
    if _known_folder_api is None:
        from ctypes import wintypes

        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        get = shell32.SHGetKnownFolderPath
        get.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        get.restype = ctypes.c_long
        parse = ole32.CLSIDFromString
        parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_GUID)]
        parse.restype = ctypes.c_long
        free = ole32.CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = None
        _known_folder_api = (get, parse, free)
    return _known_folder_api


def _windows_known_folder(name: str) -> Path | None:
    if os.name != "nt" or name not in _FOLDER_IDS:
        return None
    with _folder_lock:
        if name in _folder_cache:
            return _folder_cache[name]
        try:
            get, parse, free = _folder_api()
            guid = _GUID()
            if parse(_FOLDER_IDS[name], ctypes.byref(guid)) != 0:
                return None
            out = ctypes.c_wchar_p()
            try:
                found = Path(out.value) if get(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0 and out.value \
                    else None
            finally:
                free(ctypes.cast(out, ctypes.c_void_p))
        except Exception:
            log.debug("SHGetKnownFolderPath failed for %s", name, exc_info=True)
            return None  # not cached: a passing failure must not hide the folder for good
        _folder_cache[name] = found
        return found
