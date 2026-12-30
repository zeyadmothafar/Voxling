"""Files and folders: list, find, read, write, copy, move, rename, delete to the
Recycle Bin, zip, unzip, open, show in Explorer, properties, and sorting the
desktop icons (``voxling.win.desktop_view``).

Where a path may be touched:

* The user's own profile (``ctx.home``, else ``%USERPROFILE%``) and other
  drives' ordinary folders: normal rules.
* Protected areas: the Windows folder, Program Files, ProgramData, the root of
  a drive, other users' profiles, and ``AppData`` (other apps' data; Temp
  excepted). Reads there ask first ("confirm", kind "privacy", which the
  setting "Ask before risky actions" never skips); writes, moves and deletes
  there are refused. Voxling's own settings and data, network shares, device
  paths and NTFS streams are refused for everything (``SkillContext.resolve_path``).
* Key and password stores (``.kdbx``, ``.pem``, ``id_rsa``, ``.env``, ...) and
  everything inside browser-profile and credential folders: never read, never
  written; zipping or copying one by name asks first, and zipping or copying a
  folder leaves them (and links) out.
* Creating, renaming to or opening a program or script file asks first with
  kind "command", like running a command.

Deleting always goes to the Recycle Bin, never for good; overwriting moves the
old file to the Recycle Bin first. Results carry counts and paths, never file
contents in logs (``files.read`` returns text to the model in ``data`` only).
"""
from __future__ import annotations

import asyncio
import ctypes
import fnmatch
import logging
import os
import re
import shutil
import stat
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from voxling.core.safety import RUNNABLE_EXTENSIONS
from voxling.core.text import N_, fmt, fmt_n, join, marked
from voxling.core.ziplimit import SUPPORTED as ZIP_SUPPORTED, ZipLimitError, iter_member

from .base import (AmbiguousFileName, FunctionSkill, Risk, SkillContext, SkillResult, UnsafePath, is_voxling_data,
                   register, voxling_folders)
from . import app_rules
from .undo import stamp, step

log = logging.getLogger("voxling.skills.files")

# --------------------------------------------------------------------------- limits

LIST_LIMIT_MAX = 500
LIST_SCAN_MAX = 20_000  # entries read from one folder before giving up on sorting all of them
FIND_LIMIT_MAX = 200
FIND_TIME_MAX_S = 30.0
FIND_SCAN_MAX = 200_000  # files and folders looked at by one search
FIND_TEXT_FILE_MAX = 2 * 1024 * 1024  # content search skips larger files
READ_MAX_BYTES = 20 * 1024
WRITE_MAX_CHARS = 1_000_000
MANY_ITEMS = 50  # moving or deleting more than this asks first
COUNT_CAP = 10_000  # risk() stops counting here
COUNT_TIME_S = 0.25  # and after this long
ZIP_MAX_FILES = 20_000
ZIP_MAX_BYTES = 4 * 1024 ** 3
PATHS_MAX = 100
_clock = time.monotonic  # tests replace it to run out a search's time

KNOWN_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")

# File types that run code when opened (safety's list plus a few shell formats).
RUNNABLE = frozenset(RUNNABLE_EXTENSIONS) | {
    "msc", "appref-ms", "url", "settingcontent-ms", "application", "gadget", "inf", "ws", "xll", "diagcab",
    "library-ms", "search-ms", "scf", "chm",
}

# Key and password stores: never read or written.
SECRET_EXTENSIONS = frozenset({
    "kdbx", "kdb", "pem", "key", "pfx", "p12", "ppk", "jks", "keystore", "keychain", "gpg", "pgp", "agilekeychain",
    "opvault", "1pif", "psafe3", "ovpn", "rdp", "kwallet", "cer", "crt", "der", "p7b", "asc", "sig", "token",
})
SECRET_NAMES = frozenset({
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk", "identity",
    ".env", ".netrc", "_netrc", ".pgpass", ".git-credentials", ".npmrc", ".pypirc", ".dockercfg", "credentials",
    "credentials.json", "credentials.db", "access_tokens.db", "wallet.dat", "login data", "login data for account",
    "cookies", "web data", "key3.db", "key4.db", "logins.json", "cert9.db", "signons.sqlite", "local state",
    "authorized_keys", "known_hosts", "secrets.json", "secrets.yaml", "secrets.yml", "htpasswd", ".htpasswd",
    "shadow", "sam", "system", "security", "ntuser.dat",
})
_SECRET_NAME_RE = re.compile(r"^\.env(\..+)?$|^id_[a-z0-9_]+$|\.env$", re.I)
_PUBLIC_KEY_RE = re.compile(r"\.pub$", re.I)
# Folders whose contents are credentials or browser profiles (matched as a run of path parts).
SECRET_FOLDERS: tuple[tuple[str, ...], ...] = (
    (".ssh",), (".gnupg",), (".aws",), (".azure",), (".kube",), (".docker",), (".password-store",),
    ("google", "chrome", "user data"), ("google", "chrome beta", "user data"), ("chromium", "user data"),
    ("microsoft", "edge", "user data"), ("bravesoftware",), ("vivaldi", "user data"), ("opera software",),
    ("mozilla", "firefox"), ("thunderbird", "profiles"), ("yandex", "yandexbrowser"),
    ("microsoft", "credentials"), ("microsoft", "protect"), ("microsoft", "vault"), ("microsoft", "crypto"),
    ("microsoft", "systemcertificates"), ("1password",), ("bitwarden",), ("keepass",), ("keepassxc",),
    ("dashlane",), ("lastpass",), ("nordpass",), ("enpass",), ("gnupg",), ("putty",),
    ("telegram desktop", "tdata"), ("discord", "local storage"),
)

# Document and media types that are not text: refused by files.read with a hint.
BINARY_EXTENSIONS = frozenset({
    "doc", "docx", "docm", "xls", "xlsx", "xlsm", "xlsb", "ppt", "pptx", "pptm", "odt", "ods", "odp", "pdf",
    "rtf", "epub", "png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp", "heic", "ico", "svgz", "psd",
    "mp3", "wav", "flac", "ogg", "m4a", "aac", "wma", "mp4", "mkv", "avi", "mov", "wmv", "webm",
    "zip", "7z", "rar", "gz", "tgz", "bz2", "xz", "tar", "cab", "iso", "img", "vhd", "vhdx",
    "exe", "dll", "sys", "msi", "msp", "com", "scr", "ocx", "lib", "obj", "o", "so", "dylib", "class", "jar",
    "pyc", "pyd", "db", "sqlite", "sqlite3", "mdb", "accdb", "pst", "ost", "bin", "dat", "lnk", "woff", "woff2",
    "ttf", "otf", "eot",
})

_SKIP_DIRS = frozenset({"node_modules", ".git", ".hg", ".svn", "__pycache__", "$recycle.bin",
                        "system volume information", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache"})
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_SYSTEM = 0x4
_FILE_ATTRIBUTE_READONLY = 0x1
_INVALID_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                             *(f"lpt{i}" for i in range(1, 10))})


# --------------------------------------------------------------------------- errors


class Refused(Exception):
    """A plain sentence for the user: why the skill did not (fully) do its job."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _fail(message: str, data: dict[str, Any] | None = None) -> SkillResult:
    return SkillResult(False, str(message), data or {}, message)


# --------------------------------------------------------------------------- read-backs (the completion contract)
# After a change, a skill looks at the file system again and says what it saw (``SkillResult.verified``
# and ``seen``): names and counts only, never file contents. A read-back that cannot run leaves the result
# unverified; it never fails the skill.


def _read_back(check: Callable[..., tuple[bool, str]], *args: Any) -> tuple[bool | None, str]:
    try:
        return check(*args)
    except Exception as exc:
        log.info("read-back %s failed (%s)", getattr(check, "__name__", "?"), type(exc).__name__)
        return None, ""


def _verified(result: SkillResult, check: Callable[..., tuple[bool, str]], *args: Any) -> SkillResult:
    result.verified, result.seen = _read_back(check, *args)
    return result


# --------------------------------------------------------------------------- undo (voxling.skills.undo)


def _undoable(result: SkillResult, steps: list[dict[str, Any]]) -> SkillResult:
    """Attach how to put the change back; never to a change its own read-back did not see."""
    if result.ok and result.verified is not False and steps:
        result.undo = steps
    return result


def _stamps(paths: list[Path]) -> list[list[int] | None]:
    out: list[list[int] | None] = []
    for p in paths:
        try:
            out.append(stamp(p))
        except OSError:
            out.append(None)
    return out


def _chunks(items: list[str], n: int) -> list[list[str]]:
    return [items[i:i + n] for i in range(0, len(items), n)] or [[]]


def _missing_folders(folder: Path) -> list[str]:
    """``folder`` and its parents that do not exist yet, innermost first (what a mkdir would create)."""
    out: list[str] = []
    p = folder
    while not p.exists() and p.parent != p and len(out) < 20:
        out.append(str(p))
        p = p.parent
    return out


def _created_undo(paths: list[Path], replaced: list[Path], since: float, made: list[str]) -> list[dict[str, Any]]:
    """New items go to the Recycle Bin while unchanged; what they replaced comes back; new folders go."""
    steps: list[dict[str, Any]] = []
    for part in _chunks([str(p) for p in paths], PATHS_MAX):
        if part:
            stamps = _stamps([Path(x) for x in part])
            steps.append(step("undo.recycle_created", paths=part, stamps=stamps))
    if replaced:
        steps.append(step("undo.restore_recycled", paths=[str(p) for p in replaced], since=since, until=time.time()))
    if made:
        steps.append(step("undo.remove_folder", paths=made))
    return steps


def _placed_check(pairs: list[tuple[Path, Path]], moving: bool) -> tuple[bool, str]:
    """Copy and move: every item is in the target folder (and, for a move, gone from where it was)."""
    folder = pairs[0][1].parent
    missing = [dst for src, dst in pairs if not os.path.lexists(dst)
               or (src.is_file() and not moving and dst.stat().st_size != src.stat().st_size)]
    if missing:
        return False, f'"{missing[0].name}" is not (fully) in "{folder}" ({len(missing)} of {len(pairs)} missing)'
    if moving:
        left = [src for src, _dst in pairs if os.path.lexists(src)]
        if left:
            return False, f'"{left[0].name}" is still in "{left[0].parent}" ({len(left)} of {len(pairs)} left)'
    if len(pairs) == 1:
        src, dst = pairs[0]
        return True, f'"{dst.name}" is now in "{folder}"' + (f', no longer in "{src.parent}"' if moving else "")
    return True, f'all {len(pairs)} items are now in "{folder}"' + (", none left where they were" if moving else "")


def _renamed_check(old: Path, target: Path) -> tuple[bool, str]:
    if _key(old) == _key(target):  # a change of case only: the folder listing shows the new spelling
        named = target.name in os.listdir(target.parent)
    else:
        named = os.path.lexists(target) and not os.path.lexists(old)
    if not named:
        return False, f'"{target.parent}" does not hold "{target.name}" in place of "{old.name}"'
    return True, f'"{target.name}" is now in "{target.parent}" and "{old.name}" is gone'


def _folder_check(path: Path) -> tuple[bool, str]:
    if path.is_dir():
        return True, f'the folder "{path}" exists'
    return False, f'there is no folder "{path}"'


def _size_check(path: Path, expected: int, at_least: bool = False) -> tuple[bool, str]:
    if not path.is_file():
        return False, f'there is no file "{path}"'
    size = path.stat().st_size
    if size < expected if at_least else size != expected:
        return False, f'"{path.name}" holds {size} bytes, not the {expected} expected'
    return True, f'"{path.name}" exists in "{path.parent}" with {size} bytes'


def _gone_check(paths: list[Path]) -> tuple[bool, str]:
    still = [p for p in paths if os.path.lexists(p)]
    if still:
        return False, f'"{still[0].name}" is still in "{still[0].parent}"'
    if len(paths) == 1:
        return True, f'"{paths[0].name}" is no longer in "{paths[0].parent}"'
    return True, f"none of the {len(paths)} items is still where it was"


def _zip_check(target: Path, files: int) -> tuple[bool, str]:
    if not target.is_file() or not zipfile.is_zipfile(target):
        return False, f'there is no readable zip file "{target}"'
    with zipfile.ZipFile(target) as zf:
        held = sum(1 for i in zf.infolist() if not i.is_dir())
    if held != files:
        return False, f'"{target.name}" holds {held} files, not {files}'
    return True, f'"{target.name}" exists in "{target.parent}" and holds {held} files'


def _extracted_check(folder: Path, targets: list[Path]) -> tuple[bool, str]:
    missing = [t for t in targets if not t.is_file()]
    if missing:
        return False, f'{len(missing)} of the {len(targets)} files are not in "{folder}"'
    return True, f'all {len(targets)} files are now in "{folder}"'


_PROFILE_PATH = re.compile(r"^([A-Za-z]:)\\users\\([^\\]+)(?:\\(.*))?$", re.IGNORECASE)


def _not_found(path: Path, message: str) -> str:
    """``message``, unless ``path`` is in a user profile this PC does not have ("C:\\Users\\Sam\\Downloads\\x.xlsx"
    when the user's profile has another name: the live model guesses the name from how the user calls
    themselves). Then the model is told so, and how to name the user's own folder, so its next call works
    instead of searching or listing "another user's folder" (which asks the user first)."""
    m = _PROFILE_PATH.match(str(path))
    if m is None:
        return message
    profile = f"{m.group(1)}\\Users\\{m.group(2)}"
    try:
        if Path(profile).exists():
            return message
    except OSError:
        return message
    first, _, tail = (m.group(3) or "").partition("\\")
    known = next((k for k in KNOWN_FOLDERS if k.lower() == first.lower()), None)
    example = (known + ("\\" + tail if tail else "")) if known else "Downloads\\" + (path.name or "")
    return fmt('Could not find "{path}": there is no user folder "{profile}" on this PC. Use the user\'s own '
               'folder instead, such as "{example}".', path=str(path), profile=profile, example=example)


def _os_error(exc: OSError, path: Path | None = None) -> str:
    name = str(path) if path is not None else (exc.filename or "the file")
    if isinstance(exc, FileNotFoundError):
        return _not_found(Path(name), fmt('Could not find "{path}".', path=name))
    if isinstance(exc, PermissionError):
        return fmt('Windows did not allow access to "{path}". It may be open in another app or protected.', path=name)
    if isinstance(exc, FileExistsError):
        return fmt('"{path}" already exists.', path=name)
    reason = (exc.strerror or str(exc)).strip().rstrip(".")
    return fmt('Windows could not use "{path}": {reason}.', path=name, reason=reason)


# --------------------------------------------------------------------------- paths and areas


def _home(ctx: SkillContext) -> Path:
    return Path(ctx.home or os.environ.get("USERPROFILE") or Path.home()).resolve()


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _within(path: Path, root: Path | str) -> bool:
    p, r = _key(path), _key(root)
    if p == r:
        return True
    return p.startswith(r.rstrip("\\/") + os.sep)


def _system_roots() -> list[str]:
    env = os.environ
    drive = env.get("SystemDrive", "C:")
    roots = [env.get("SystemRoot"), env.get("WINDIR"), drive + "\\Windows",
             env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("ProgramW6432"),
             drive + "\\Program Files", drive + "\\Program Files (x86)",
             env.get("ProgramData"), env.get("ALLUSERSPROFILE"), drive + "\\ProgramData"]
    return [r for r in dict.fromkeys(roots) if r]


def _users_root() -> Path:
    profile = os.environ.get("USERPROFILE")
    if profile:
        return Path(profile).resolve().parent
    return Path(os.environ.get("SystemDrive", "C:") + "\\Users")


def _within_key(p: str, r: str) -> bool:
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


class _Areas:
    """``area`` with the user's folder resolved once (and the Windows and Users folders worked out
    on first need), so a search does not ask the disk again for every folder it enters."""

    def __init__(self, ctx: SkillContext):
        self.home = _key(_home(ctx))
        self._roots: list[str] | None = None
        self._users: str | None = None

    def of(self, path: Path | str) -> str:
        k = _key(path)
        if _within_key(k, self.home):
            rel = k[len(self.home):].lstrip("\\/")
            parts = [p for p in re.split(r"[\\/]", rel) if p]
            if parts and parts[0] == "appdata":
                if len(parts) >= 3 and parts[1] == "local" and parts[2] == "temp":
                    return ""
                return "appdata"
            return ""
        p = Path(path)
        if p.parent == p:
            return "root"
        if self._roots is None:
            self._roots = [_key(r) for r in _system_roots()]
        for root in self._roots:
            if _within_key(k, root):
                return "system"
        if self._users is None:
            self._users = _key(_users_root())
        if _within_key(k, self._users):
            return "user"
        if _key(p.parent) == _key(p.anchor):
            return "root"  # an item directly in the top of a drive
        return ""


def area(path: Path, ctx: SkillContext) -> str:
    """Which protected area ``path`` is in: ``""`` (none), ``"root"`` (the top of a drive or an
    item directly in it), ``"system"``, ``"user"`` (another user's profile, or the Users folder)
    or ``"appdata"``."""
    return _Areas(ctx).of(path)


def _parts(path: Path) -> list[str]:
    return [p.lower() for p in path.parts]


def in_secret_folder(path: Path) -> bool:
    if is_voxling_data(path):
        return True  # settings, history and memory: only Voxling itself reads them
    parts = _parts(path)
    for run in SECRET_FOLDERS:
        n = len(run)
        for i in range(len(parts) - n + 1):
            if tuple(parts[i:i + n]) == run:
                return True
    return False


class _SecretGuard:
    """``in_secret_folder`` for a folder whose parent is already known not to be one (a search only
    enters folders that passed): only a run of SECRET_FOLDERS ending at this name, or Voxling's own
    data starting exactly here, can make it secret. Same answers, without rechecking every part."""

    def __init__(self) -> None:
        self.runs: dict[str, list[tuple[str, ...]]] = {}
        for run in SECRET_FOLDERS:
            self.runs.setdefault(run[-1], []).append(run[:-1])
        # (whole folder, parent key, normcase name) of Voxling's settings and data
        self.voxling = [(whole, _key(p.parent), os.path.normcase(p.name)) for p, whole in voxling_folders()]

    def child(self, parent_parts: tuple[str, ...], parent: str, name: str) -> bool:
        lname = name.lower()
        for before in self.runs.get(lname, ()):
            n = len(before)
            if not n or (len(parent_parts) >= n and parent_parts[-n:] == before):
                return True
        if self.voxling:
            cname = os.path.normcase(name)
            pkey = None
            for whole, parent_key, rname in self.voxling:
                if whole and cname != rname:
                    continue
                if pkey is None:
                    pkey = _key(parent)
                # a whole folder: the child is inside it only if it is the folder itself (the parent is not)
                if pkey == parent_key and (cname == rname if whole else cname.startswith(rname)):
                    return True
        return False


def is_secret_file(path: Path) -> bool:
    """Protect credentials, browser profiles and personal memory from general file skills."""
    name = path.name.lower()
    if name.startswith(("voxling-memory.json", "vayke-memory.json")):  # and under the app's old name
        return True
    if not _PUBLIC_KEY_RE.search(name):
        ext = name.rsplit(".", 1)[-1] if "." in name.lstrip(".") else ""
        if ext in SECRET_EXTENSIONS or name in SECRET_NAMES or _SECRET_NAME_RE.search(name):
            return True
    return in_secret_folder(path)


def is_runnable(path: Path) -> bool:
    name = path.name.lower().rstrip(". ")
    return "." in name and name.rsplit(".", 1)[-1] in RUNNABLE


def _is_home_or_known(path: Path, ctx: SkillContext) -> bool:
    home = _home(ctx)
    k = _key(path)
    if k == _key(home) or any(k == _key(home / name) for name in KNOWN_FOLDERS):
        return True
    for name in KNOWN_FOLDERS:  # OneDrive and other PCs move them out of the profile
        try:
            if k == _key(ctx.known_folder(name)):
                return True
        except OSError:
            continue
    return False


_AREA_NAMES = {
    "root": N_("the top of a drive"),  # tr: completes "... is in {area}"
    "system": N_("a Windows or program folder"),  # tr: completes "... is in {area}"
    "user": N_("another user's folder"),  # tr: completes "... is in {area}"
    "appdata": N_("another app's data folder (AppData)"),  # tr: completes "... is in {area}"
}


def _area_label(kind: str) -> str:
    return marked(_AREA_NAMES[kind])


def _resolve(ctx: SkillContext, raw: Any) -> Path:
    try:
        return ctx.resolve_path(str(raw or ""))
    except UnsafePath as exc:
        raise Refused(exc.message) from None
    except ValueError:
        raise Refused(N_("A path is needed.")) from None
    except OSError as exc:
        raise Refused(fmt('"{path}" is not a valid path.', path=str(raw))) from exc


def _existing(ctx: SkillContext, raw: Any) -> Path:
    """Also find bare names in Explorer and known folders."""
    try:
        return ctx.find_existing(str(raw or ""))
    except AmbiguousFileName:
        message = N_("More than one file in the current File Explorer folder matches that name. Give a full path.")
        raise Refused(message) from None
    except UnsafePath as exc:
        raise Refused(exc.message) from None
    except ValueError:
        raise Refused(N_("A path is needed.")) from None
    except OSError as exc:
        raise Refused(fmt('"{path}" is not a valid path.', path=str(raw))) from exc


def _prepare_existing(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    # The risk check and the operation must use the same resolved file.
    return {**args, "path": str(_existing(ctx, args.get("path")))}


def _paths(ctx: SkillContext, raws: Any) -> list[Path]:
    if isinstance(raws, str):
        raws = [raws]
    raws = list(raws or [])
    if not raws:
        raise Refused(N_("At least one path is needed."))
    if len(raws) > PATHS_MAX:
        raise Refused(fmt("At most {n} paths can be given at once.", n=PATHS_MAX))
    out: list[Path] = []
    for raw in raws:
        p = _resolve(ctx, raw)
        if all(_key(p) != _key(q) for q in out):
            out.append(p)
    return out


# ---- risk building blocks (pure apart from quick stats)


def _deny_write(path: Path, ctx: SkillContext) -> Risk | None:
    kind = area(path, ctx)
    if kind:
        return Risk("deny", fmt('Voxling will not change "{path}" because it is in {area}.', path=str(path),
                                area=_area_label(kind)), "system")
    if is_secret_file(path):
        return Risk("deny", fmt('Voxling will not change "{path}" because it looks like a key or password store.',
                                path=str(path)), "privacy")
    return None


def _deny_remove(path: Path, ctx: SkillContext) -> Risk | None:
    denied = _deny_write(path, ctx)
    if denied:
        return denied
    if _is_home_or_known(path, ctx):
        return Risk("deny", fmt('Voxling will not move, rename or delete "{path}" itself.', path=str(path)), "system")
    return None


def _confirm_list(path: Path, ctx: SkillContext) -> Risk | None:
    kind = area(path, ctx)
    if kind:
        return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before looking through it.',
                                   path=str(path), area=_area_label(kind)), "privacy")
    return None


def _guarded(fn: Callable[[dict[str, Any], SkillContext], Risk]) -> Callable[[dict[str, Any], SkillContext], Risk]:
    """A risk function that turns a bad path into a refusal instead of an exception."""

    def risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
        try:
            return fn(args, ctx)
        except Refused as exc:
            return Risk("deny", exc.message, "files")
        except Exception:
            log.exception("checking the risk of a files skill failed")
            # no skippable kind: a call nobody could check must never run unasked
            return Risk("confirm", N_("Voxling could not check these files first, so it asks."), permission="unclear")

    return risk


def count_items(paths: Iterable[Path], cap: int = COUNT_CAP, time_s: float = COUNT_TIME_S) -> tuple[int, bool]:
    """Files and folders in ``paths`` (each path and everything inside it). ``(count, capped)``."""
    deadline = time.monotonic() + time_s
    n = 0
    stack: list[str] = []
    for p in paths:
        n += 1
        if p.is_dir() and not p.is_symlink():
            stack.append(str(p))
    while stack:
        if n >= cap or time.monotonic() > deadline:
            return n, True
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    n += 1
                    if n >= cap:
                        return n, True
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        pass
        except OSError:
            continue
    return n, False


def _count_text(n: int, capped: bool) -> str:
    return f"more than {n}" if capped else str(n)


# --------------------------------------------------------------------------- injectable Windows calls


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


_FO_DELETE = 0x0003
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_FOF_WANTNUKEWARNING = 0x4000
_DRIVE_FIXED = 3


def recycle_windows(paths: list[Path]) -> None:
    """Move ``paths`` to the Recycle Bin with SHFileOperationW (FOF_ALLOWUNDO, no progress or error UI).

    Refuses drives without a Recycle Bin (network, removable). FOF_WANTNUKEWARNING
    stays on: if Windows would still delete something for good (an item larger
    than the Recycle Bin), it asks the user instead of doing it silently.
    """
    if sys.platform != "win32":
        raise Refused(N_("The Recycle Bin is only available on Windows."))
    if not paths:
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    k32.GetDriveTypeW.restype = ctypes.c_uint
    for p in paths:
        if not p.is_absolute() or str(p).startswith("\\\\"):
            raise Refused(fmt('"{path}" is on a network location without a Recycle Bin, so Voxling will not delete it.',
                              path=str(p)))
        if k32.GetDriveTypeW(p.anchor) != _DRIVE_FIXED:
            raise Refused(fmt('"{path}" is on a drive without a Recycle Bin, so Voxling will not delete it.',
                              path=str(p)))
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    buf = "\0".join(str(p) for p in paths) + "\0\0"
    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = _FO_DELETE
    op.pFrom = buf
    op.pTo = None
    op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI | _FOF_WANTNUKEWARNING
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise Refused(fmt("Windows could not move the items to the Recycle Bin (error {code}).", code=f"0x{rc:X}"))
    if op.fAnyOperationsAborted:
        raise Refused(N_("Moving the items to the Recycle Bin was cancelled."))


def _open_windows(path: Path) -> tuple[bool, str]:
    from voxling.win.shell import WindowsShell

    result = WindowsShell(warm_index=False).open(str(path))
    return result.ok, result.detail


def _explorer_folders(timeout_s: float) -> list[Path]:
    from voxling.win.desktop_view import explorer_folders

    return explorer_folders(timeout_s)


def _same_folder(a: Path, b: Path) -> bool:
    if _key(a) == _key(b):
        return True
    try:
        return os.path.samefile(a, b)  # a link, a short name, a mapped drive
    except (OSError, ValueError):
        return False


def folder_is_shown(path: Path | str) -> bool:
    """Does a File Explorer window show this very folder now? Another folder of the same name does not count."""
    return any(_same_folder(Path(path), shown) for shown in FOLDERS_SHOWN(3.0))


def _folder_shown_check(path: Path) -> tuple[bool | None, str]:
    """Windows answers "opened" before File Explorer has its window: look until it shows the folder. Not seen in time
    proves nothing (a slow PC, another file manager), so that is None and never "it did not open"."""
    until = time.monotonic() + FOLDER_SHOWN_S
    while True:
        if folder_is_shown(path):
            return True, f'a File Explorer window shows the folder "{path.name or path}"'
        if time.monotonic() >= until:
            return None, ""
        time.sleep(0.15)


def _deck_in_front(path: Path, timeout: float = 8.0) -> bool:
    """ShellExecute can return several seconds before PowerPoint creates a window."""
    from .apps import backend

    def matches(window) -> bool:
        if not window or window.app.casefold() not in {"powerpnt", "soffice", "soffice.bin"}:
            return False
        title = window.title.casefold().strip()
        return any(title == name or title.startswith((name + " - ", name + " – ", name + " ["))
                   for name in (path.name.casefold(), path.stem.casefold()))

    try:
        windows = backend()
        until = time.monotonic() + timeout
        while True:
            if matches(windows.foreground()):
                return True
            hits = [w for w in windows.windows() if matches(w)]
            if len(hits) == 1:
                return windows.activate(hits[0].hwnd) and matches(windows.foreground())
            if time.monotonic() >= until:
                return False
            time.sleep(0.2)
    except Exception as exc:
        log.info("presentation window check failed (%s)", type(exc).__name__)
        return False  # a display check must never trigger a second launch


def _reveal_windows(path: Path) -> None:
    """Open the containing folder in Explorer with ``path`` selected (SHOpenFolderAndSelectItems)."""
    if sys.platform != "win32":
        raise Refused(N_("Showing a file in Explorer needs Windows."))
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    hr_init = ole32.CoInitializeEx(None, 0x2)
    try:
        pidl = shell32.ILCreateFromPathW(str(path))
        if not pidl:
            raise Refused(_not_found(path, fmt('Could not find "{path}".', path=str(path))))
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        finally:
            shell32.ILFree(pidl)
        if hr != 0:
            raise Refused(fmt("Explorer could not show the file (error {code}).", code=f"0x{hr & 0xFFFFFFFF:08X}"))
    finally:
        if hr_init in (0, 1):
            ole32.CoUninitialize()


# Tests replace these; they are looked up at call time.
RECYCLER: Callable[[list[Path]], None] = recycle_windows
OPENER: Callable[[Path], tuple[bool, str]] = _open_windows
FOLDERS_SHOWN: Callable[[float], list[Path]] = _explorer_folders  # the folders open in File Explorer windows
FOLDER_SHOWN_S = 4.0  # how long a folder's window may take to show, before it stays unconfirmed
REVEALER: Callable[[Path], None] = _reveal_windows


def recycle(paths: list[Path]) -> None:
    """Move ``paths`` to the Recycle Bin through the current ``RECYCLER``."""
    if paths:
        RECYCLER(list(paths))


# --------------------------------------------------------------------------- small helpers


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _size_text(n: int) -> str:
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} bytes" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} bytes"


def _hidden(entry_or_path: Any, st: os.stat_result) -> bool:
    return _hidden_name(entry_or_path.name, st)


def _hidden_name(name: str, st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return name.startswith(".") or bool(attrs & (_FILE_ATTRIBUTE_HIDDEN | _FILE_ATTRIBUTE_SYSTEM))


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_link(st: os.stat_result) -> bool:
    """A symbolic link or a junction (from a stat that did not follow links)."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _left_out(path: Path) -> bool:
    """What zipping or copying a folder leaves out: keys and passwords, Voxling's data, and links
    (a link inside a folder can lead to a private folder elsewhere)."""
    if is_secret_file(path):
        return True
    try:
        return _is_link(path.lstat())
    except OSError:
        return True


def _ext(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


def _name_ext(name: str) -> str:
    """``_ext`` of a bare name, without building a Path (``Path.suffix``'s rule)."""
    i = name.rfind(".")
    return name[i + 1:].lower() if 0 < i < len(name) - 1 else ""


def _check_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", ".."):
        raise Refused(N_("A new name is needed."))
    if _INVALID_NAME.search(name):
        raise Refused(fmt('"{name}" cannot be a file name: names cannot contain \\ / : * ? " < > |.', name=name))
    if name.endswith((".", " ")):
        raise Refused(fmt('"{name}" cannot be a file name: it cannot end with a dot or a space.', name=name))
    if name.split(".", 1)[0].lower() in _RESERVED_NAMES:
        raise Refused(fmt('"{name}" is a name Windows keeps for itself.', name=name))
    if len(name) > 255:
        raise Refused(N_("That name is too long."))
    return name


def _decode(raw: bytes) -> tuple[str, str] | None:
    """(text, encoding) for text bytes, None for binary."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        enc = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-16-be"
        body = raw[2:]
        return body[: len(body) - len(body) % 2].decode(enc, errors="replace"), enc
    sample = raw[:8192]
    if b"\x00" in sample:
        return None
    controls = sum(1 for b in sample if b < 9 or 13 < b < 32 and b != 27)
    if sample and controls / len(sample) > 0.05:
        return None
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError as exc:
        if exc.start >= len(raw) - 4:  # cut in the middle of a character at the end of the sample
            return raw[: exc.start].decode("utf-8"), "utf-8"
        return raw.decode("cp1252", errors="replace"), "cp1252"


def _encoding_of(path: Path) -> str:
    with open(path, "rb") as f:
        head = f.read(4)
    if head.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if head.startswith(b"\xfe\xff"):
        return "utf-16-be"
    return "utf-8"


def _skill(name: str, summary: str, params: dict[str, Any], *, risk: Callable | None = None,
           describe: Callable[[dict[str, Any]], str] | None = None,
           prepare: Callable[[dict[str, Any], SkillContext], dict[str, Any]] | None = None):
    """Register a blocking ``fn(args, ctx) -> SkillResult`` as a skill run off the event loop."""

    def wrap(fn: Callable[[dict[str, Any], SkillContext], SkillResult]):
        async def work(job: Callable, args: dict[str, Any], ctx: SkillContext):
            try:
                return await asyncio.to_thread(job, args, ctx)
            except Refused as exc:
                return _fail(exc.message)
            except OSError as exc:
                return _fail(_os_error(exc))
            except Exception:  # never let a bug escape as a crash; the log has the details
                log.exception("skill %s failed", name)
                return _fail(N_("Something went wrong while working with the files."))

        async def prepare_args(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
            return await work(prepare, args, ctx)

        async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
            started = time.perf_counter()
            result = await work(fn, args, ctx)
            log.info("%s: ok=%s verified=%s in %.2f s", name, result.ok, result.verified,
                     time.perf_counter() - started)
            return result

        register(FunctionSkill(name, summary, params, do, describe, _guarded(risk) if risk else None,
                               prepare_fn=prepare_args if prepare is not None else None))
        return fn

    return wrap


def _obj(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


_PATH_HELP = ('A full path, or a path starting with Desktop, Documents, Downloads, Pictures, Music, Videos or ~ '
              '(e.g. "Downloads\\report.pdf"); other relative paths are inside Documents.')
_PATH = {"type": "string", "minLength": 1, "maxLength": 1024, "description": _PATH_HELP}
_PATHS = {"type": "array", "items": _PATH, "minItems": 1, "maxItems": PATHS_MAX,
          "description": "Files or folders. " + _PATH_HELP}


def _describe_path(args: dict[str, Any], key: str = "path") -> str:
    return str(args.get(key) or "")


def _describe_paths(args: dict[str, Any]) -> str:
    paths = list(args.get("paths") or [])
    return ", ".join(str(p) for p in paths[:3]) + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")


# =========================================================================== files.list


_SECRET_FOLDER_ERROR = N_("Voxling cannot look through a folder used to store passwords or credentials.")


def _list_risk(args, ctx):
    folder = _resolve(ctx, args.get("path"))
    if in_secret_folder(folder):
        return Risk("deny", _SECRET_FOLDER_ERROR, "privacy")
    return _confirm_list(folder, ctx) or Risk.safe()


@_skill(
    "files.list",
    "List what is in a folder: names, file or folder, sizes and modified times (newest first, largest first or by name).",
    _obj({
        "path": _PATH,
        "sort": {"type": "string", "enum": ["name", "modified", "size"], "default": "name"},
        "limit": {"type": "integer", "minimum": 1, "maximum": LIST_LIMIT_MAX, "default": 100},
        "include_hidden": {"type": "boolean", "default": False},
    }, ["path"]),
    risk=_list_risk,
    describe=lambda a: f"List the folder {_describe_path(a)}.",
)
def list_folder(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    folder = _resolve(ctx, args.get("path"))
    if in_secret_folder(folder):
        raise Refused(_SECRET_FOLDER_ERROR)
    if not folder.exists():
        raise Refused(_not_found(folder, fmt('Could not find the folder "{path}".', path=str(folder))))
    if not folder.is_dir():
        raise Refused(fmt('"{path}" is a file, not a folder.', path=str(folder)))
    limit = max(1, min(int(args.get("limit") or 100), LIST_LIMIT_MAX))
    sort = args.get("sort") or "name"
    include_hidden = bool(args.get("include_hidden"))
    items: list[dict[str, Any]] = []
    total = hidden = 0
    scan_capped = False
    with os.scandir(folder) as it:
        for entry in it:
            if total >= LIST_SCAN_MAX:
                scan_capped = True
                break
            try:
                st = entry.stat(follow_symlinks=False)
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not include_hidden and _hidden(entry, st):
                hidden += 1
                continue
            total += 1
            item: dict[str, Any] = {"name": entry.name, "kind": "folder" if is_dir else "file",
                                    "modified": _iso(st.st_mtime)}
            if not is_dir:
                item["size"] = int(st.st_size)
            item["_m"] = st.st_mtime
            items.append(item)
    if sort == "modified":
        items.sort(key=lambda i: -i["_m"])
    elif sort == "size":
        items.sort(key=lambda i: (i["kind"] != "file", -i.get("size", 0), i["name"].lower()))
    else:
        items.sort(key=lambda i: (i["kind"] != "folder", i["name"].lower()))
    shown = items[:limit]
    for i in shown:
        i.pop("_m", None)
    folders = sum(1 for i in items if i["kind"] == "folder")
    summary = (f'"{folder}" has {len(items)} items ({folders} folders, {len(items) - folders} files)'
               + (f"; showing {len(shown)}" if len(shown) < len(items) else "")
               + (f"; {hidden} hidden items not shown" if hidden else "") + ".")
    if scan_capped:
        summary += f" The folder has more than {LIST_SCAN_MAX} items; only the first ones were read."
    return SkillResult(True, summary, {"path": str(folder), "total": len(items), "shown": len(shown),
                                       "hidden": hidden, "items": shown, "complete": not scan_capped})


# =========================================================================== files.find


def _find_root(args: dict[str, Any], ctx: SkillContext) -> Path:
    folder = args.get("folder")
    if not folder and args.get("scope") == "current_folder":
        folder = ctx.current_folder()
        if folder is None:
            raise Refused(N_("Open the folder you want to search in File Explorer and bring it to the front."))
    return _resolve(ctx, folder or "~")


def _prepare_find(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    if args.get("scope") != "current_folder":
        return args
    if args.get("folder"):
        raise Refused(N_("Choose the current File Explorer folder or give a folder path."))
    return {**args, "folder": str(_find_root(args, ctx))}


def _find_risk(args, ctx):
    root = _find_root(args, ctx)
    if in_secret_folder(root):
        return Risk("deny", N_("Voxling cannot search a folder used to store passwords or credentials."), "privacy")
    return _confirm_list(root, ctx) or Risk.safe()


def _name_matcher(pattern: str) -> Callable[[str], bool]:
    pattern = (pattern or "").strip().lower()
    if not pattern:
        return lambda _name: True
    if any(c in pattern for c in "*?["):
        return lambda name: fnmatch.fnmatchcase(name.lower(), pattern)
    return lambda name: pattern in name.lower()


def _file_contains(path: Path, needle: str, size: int, st: os.stat_result | None = None) -> bool:
    if size > FIND_TEXT_FILE_MAX or _ext(path) in BINARY_EXTENSIONS or is_secret_file(path):
        return False
    if st is not None and (not stat.S_ISREG(st.st_mode) or _is_link(st)):
        return False  # a link named notes.txt may lead to a key file the name check never saw
    try:
        with open(path, "rb") as f:
            raw = f.read(FIND_TEXT_FILE_MAX)
    except OSError:
        return False
    decoded = _decode(raw)
    return decoded is not None and needle in decoded[0].casefold()


def _describe_find(args: dict[str, Any]) -> str:
    scope = "the current File Explorer folder" if args.get("scope") else "your user folder"
    folder = args.get("folder") or scope
    conditions = []
    if args.get("name"):
        conditions.append(f'names like "{args["name"]}"')
    if args.get("extensions"):
        conditions.append("file types " + ", ".join(args["extensions"]))
    if args.get("text"):
        conditions.append(f'files containing "{args["text"]}"')
    return f"Search {folder} for {' and '.join(conditions) or 'matches'}."


# Where a name or extension search looks first. The index answers in well under a second on a typical PC;
# the known folders catch a file saved seconds ago that the index has not taken in yet; the walk of the
# whole folder runs only when both find nothing (or, with the index down, after the known folders).
# The Mac image provider also uses these shared file helpers. The Windows
# search backend is deliberately absent from the Mac application bundle.
if sys.platform == "win32":
    from voxling.win import search_index
    SEARCH_INDEX: Callable[..., list[str] | None] = search_index.query
    INDEX_ROWS_MAX = search_index.TOP_MAX
else:
    def SEARCH_INDEX(*args, **kwargs) -> None:
        return None

    INDEX_ROWS_MAX = 1000
INDEX_TIME_S = 1.0  # the index gives up after this long, and the search walks instead
# Rows asked for, newest first. The index also holds clutter the rules refuse (.git, node_modules, dot
# folders): on a developer's PC most of the newest 200 rows for "report" were refused, while 1,000 rows
# still took only ~0.4 s. A full page with fewer than `limit` kept means "maybe more": the walk runs too.
FIND_KNOWN_DEPTH = 2  # the known folders' own items and two levels of subfolders
FIND_KNOWN_SCAN_MAX = 20_000  # items the known-folder stage looks at, in all
FIND_KNOWN_TIME_S = 1.5
# Once the list is full, the search goes on counting (nothing more is listed) for at most this long, so the
# total is often true even without count. Cut short, the total is a floor: "at least N". With count (a "how
# many" question) it always walks, counting until the search's own time limit: the index can miss whole
# folders (on a real PC it knew 179 of the 244 PDFs in Downloads). The index still lists the newest first
# and keeps a walk cut short from reporting less than the index already knows.
FIND_COUNT_TIME_S = 1.0


def _known_search_folders(ctx: SkillContext) -> list[Path]:
    """Desktop, Documents, Downloads, OneDrive, Pictures and Voxling's save folder: where new files land."""
    folders: list[Path] = []
    for name in ("Desktop", "Documents", "Downloads"):
        folders.append(ctx.known_folder(name))
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(var):
            folders.append(Path(os.environ[var]))
    folders.append(Path(ctx.home or os.environ.get("USERPROFILE") or Path.home()) / "OneDrive")
    folders.append(ctx.known_folder("Pictures"))
    try:
        from voxling.core import save_place

        folders.append(save_place.default_folder(ctx.settings, ctx))
    except Exception:  # noqa: BLE001 - the others still help
        log.debug("files.find: no save folder", exc_info=True)
    return folders


class _Find:
    """One files.find search: the same rules for every entry, whichever stage found it."""

    def __init__(self, root: Path, ctx: SkillContext, *, kind: str, extensions: set[str], name_pattern: str,
                 text: str, since: float | None, include_hidden: bool, limit: int, current_only: bool,
                 deadline: float, count_all: bool = False):
        self.ctx = ctx
        self.root = str(root)
        self.root_parts = tuple(p.lower() for p in root.parts)
        self.root_keys = tuple(os.path.normcase(p) for p in root.parts)
        self.kind, self.extensions, self.text = kind, extensions, text
        self.needle = text.casefold()
        self.matches_name = _name_matcher(name_pattern)
        self.since, self.include_hidden, self.limit = since, include_hidden, limit
        self.current_only, self.deadline, self.count_all = current_only, deadline, count_all
        self.files_only = kind == "file" or bool(text) or bool(extensions)
        self.areas = _Areas(ctx)
        self.guard = _SecretGuard()
        self.root_area = self.areas.of(self.root)
        self.scanned = 0
        self.stopped = ""
        self.seen: set[str] = set()
        self._dir_ok: dict[str, bool] = {}
        self.index_whole = False  # the index answered, and its answer is not cut short
        self.index_full = False  # the index sent a full page: it may know more than it sent
        self.total = 0  # distinct matches seen by every stage, listed or not
        self.counting = False  # the list is full: matches are only counted now
        self.count_until = 0.0
        self.count_cut = False  # counting stopped before the search was done: total is a floor

    # ----------------------------------------------------------------- the rules

    def _enter(self, name: str, parent_parts: tuple[str, ...], parent: str, path: str) -> bool:
        """May the search go into (and report) this folder? Its parent already passed."""
        if name.lower() in _SKIP_DIRS or self.guard.child(parent_parts, parent, name):
            return False
        # do not wander from the user's files into AppData or system folders
        return not (not self.root_area and self.areas.of(path))

    def _wanted(self, name: str, st: os.stat_result, is_dir: bool) -> bool:
        """Kind, extension, name and age: the entry is a match (the text check comes after)."""
        if is_dir:
            if self.files_only:
                return False
        elif self.kind == "folder":
            return False
        elif self.extensions and (not stat.S_ISREG(st.st_mode) or _name_ext(name) not in self.extensions
                                  or name.startswith("~$")):
            return False
        if not self.matches_name(name):
            return False
        return self.since is None or st.st_mtime >= self.since

    def _item(self, path: str, st: os.stat_result, is_dir: bool) -> tuple[float, dict[str, Any]] | None:
        key = os.path.normcase(path)
        if key in self.seen:
            return None
        self.seen.add(key)
        self.total += 1
        item: dict[str, Any] = {"path": path, "kind": "folder" if is_dir else "file", "modified": _iso(st.st_mtime)}
        if not is_dir:
            item["size"] = int(st.st_size)
        return st.st_mtime, item

    def _reach(self, path: str) -> tuple[tuple[str, ...], str, str, os.stat_result] | None:
        """Could the walk have reached ``path`` from the root, folder by folder, under the same rules?
        Returns the parent's lower-case parts, the parent, the name and the item's own (link-free) stat."""
        parts = Path(os.path.normpath(path)).parts
        n = len(self.root_keys)
        if len(parts) <= n or tuple(os.path.normcase(p) for p in parts[:n]) != self.root_keys:
            return None  # not under the folder searched
        cur, cur_parts = self.root, self.root_parts
        for name in parts[n:-1]:
            child = os.path.join(cur, name)
            key = os.path.normcase(child)
            ok = self._dir_ok.get(key)
            if ok is None:
                try:
                    st = os.lstat(child)
                except OSError:
                    st = None
                ok = (st is not None and stat.S_ISDIR(st.st_mode)
                      and (self.include_hidden or not _hidden_name(name, st))
                      and self._enter(name, cur_parts, cur, child))
                self._dir_ok[key] = ok
            if not ok:
                return None
            cur, cur_parts = child, cur_parts + (name.lower(),)
        name = parts[-1]
        try:
            st = os.lstat(os.path.join(cur, name))  # also: is it still there?
        except OSError:
            return None
        if not self.include_hidden and _hidden_name(name, st):
            return None
        return cur_parts, cur, name, st

    # ----------------------------------------------------------------- stage 1: the Windows Search index

    def from_index(self, name_pattern: str) -> tuple[list[tuple[float, dict[str, Any]]] | None, int]:
        """Matches the index knows, each checked as the walk would; None when the index cannot answer."""
        remaining = self.deadline - _clock()
        if remaining <= 0:
            return None, 0
        top = INDEX_ROWS_MAX
        try:
            rows = SEARCH_INDEX(self.root, name=name_pattern, extensions=sorted(self.extensions), since=self.since,
                                top=top, timeout=min(INDEX_TIME_S, remaining))
        except Exception:  # noqa: BLE001 - the index is only a shortcut
            log.info("files.find: the search index failed", exc_info=True)
            rows = None
        if rows is None:
            return None, 0
        found: list[tuple[float, dict[str, Any]]] = []
        for raw in rows:
            reached = self._reach(str(raw))
            if reached is None:
                continue
            parent_parts, parent, name, st = reached
            path = os.path.join(parent, name)
            is_dir = stat.S_ISDIR(st.st_mode)
            if is_dir and not self._enter(name, parent_parts, parent, path):
                continue
            if not self._wanted(name, st, is_dir) or in_secret_folder(Path(path)):
                continue
            item = self._item(path, st, is_dir)
            if item is not None:
                found.append(item)
        # the whole answer, unless the page was full and too few rows passed the rules
        self.index_full = len(rows) >= top
        self.index_whole = not self.index_full or len(found) >= self.limit
        return found, len(rows)

    # ----------------------------------------------------------------- stages 2 and 3: looking at the folders

    def known_starts(self, folders: list[Path]) -> list[tuple[str, tuple[str, ...]]]:
        """The known folders inside the folder searched (or the folder itself when none is), reachable
        under the walk's rules."""
        starts: list[tuple[str, tuple[str, ...]]] = []
        keys: set[str] = set()
        root_key = _key(self.root)
        for folder in folders:
            try:
                folder = Path(os.path.normpath(str(folder)))
            except (TypeError, ValueError):
                continue
            key = _key(folder)
            if key in keys or not _within_key(key, root_key):
                continue
            keys.add(key)
            if key == root_key:
                starts.append((self.root, self.root_parts))
                continue
            reached = self._reach(str(folder))
            if reached is None:
                continue
            parent_parts, parent, name, st = reached
            path = os.path.join(parent, name)
            if stat.S_ISDIR(st.st_mode) and self._enter(name, parent_parts, parent, path):
                starts.append((path, parent_parts + (name.lower(),)))
        return starts if keys else [(self.root, self.root_parts)]  # the root lies inside a known folder

    def start_counting(self) -> None:
        """The list is full: from now on matches are counted, not listed, for at most FIND_COUNT_TIME_S
        (with count: until the search's own time limit)."""
        if not self.counting:
            self.counting = True
            self.count_until = self.deadline if self.count_all else min(self.deadline, _clock() + FIND_COUNT_TIME_S)

    def _name_rejects(self, name: str) -> bool:
        """A file whose name alone rules it out (``_wanted``'s name checks), so its details are not read."""
        if self.kind == "folder":
            return True
        if self.extensions and (_name_ext(name) not in self.extensions or name.startswith("~$")):
            return True
        return not self.matches_name(name)

    def _count_over(self, now: float) -> bool:
        if self.scanned >= FIND_SCAN_MAX or now > self.count_until:
            self.stopped, self.count_cut = "limit", True
            return True
        return False

    def scan(self, starts: list[tuple[str, tuple[str, ...]]], sink: list[tuple[float, dict[str, Any]]], *,
             max_depth: int | None = None, until: float | None = None, scan_max: int | None = None,
             stop_at_limit: bool = True) -> None:
        """Walk ``starts`` depth first, folders in name order, as files.find always has."""
        stack = [(path, parts, 0) for path, parts in reversed(starts)]
        own_scanned = 0
        while stack and not self.stopped:
            folder, parts, depth = stack.pop()
            try:
                it = os.scandir(folder)
            except OSError:
                if self.current_only:
                    raise
                continue
            descend = not self.current_only and (max_depth is None or depth < max_depth)
            halted = False
            with it:
                subfolders = []
                for entry in it:
                    self.scanned += 1
                    own_scanned += 1
                    if self.scanned >= FIND_SCAN_MAX and not self.counting:
                        self.stopped = "scan"
                        break
                    now = _clock()
                    if self.counting:
                        if self._count_over(now):
                            break
                    elif now > self.deadline:
                        self.stopped = "time"
                        break
                    if (until is not None and now > until) or (scan_max is not None and own_scanned > scan_max):
                        halted = True
                        break
                    name = entry.name
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if not is_dir and self._name_rejects(name):
                            continue  # cannot match: most files end here, without reading their details
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not self.include_hidden and _hidden_name(name, st):
                        continue
                    if is_dir:
                        path = entry.path
                        if not self._enter(name, parts, folder, path):
                            continue
                        if descend:
                            subfolders.append((name.lower(), path))
                    if not self._wanted(name, st, is_dir):
                        continue
                    if self.text and not _file_contains(Path(entry.path), self.needle, st.st_size, st):
                        continue
                    item = self._item(entry.path, st, is_dir)  # counted in self.total
                    if item is None or self.counting:
                        continue
                    sink.append(item)
                    if stop_at_limit and len(sink) >= self.limit:
                        self.start_counting()  # the list is full; count the rest
                subfolders.sort(key=lambda s: s[0])
                stack.extend((path, parts + (lname,), depth + 1) for lname, path in reversed(subfolders))
            if halted:
                return
            if self.stopped:
                continue
            if self.counting:
                self._count_over(_clock())
            elif _clock() > self.deadline:
                self.stopped = "time"


@_skill(
    "files.find",
    "Find files or folders by name, extension or file text. Search a folder and its subfolders or only the current "
    "folder in File Explorer. Give only what you need; extensions is a list: [\"pdf\"].",
    _obj({
        "folder": {**_PATH, "description": "Where to search (default: the user's folder ~). " + _PATH_HELP},
        "scope": {"type": "string", "enum": ["current_folder"],
                  "description": "Search only the active File Explorer folder. Omit folder when using this."},
        "name": {"type": "string", "maxLength": 200,
                 "description": 'The file name: a wildcard pattern ("*.xlsx", "report*") or a part of the name '
                                '(case ignored). For words inside the file, use text.'},
        "extensions": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 16},
                       "minItems": 1, "maxItems": 20,
                       "description": 'A list, even for one: match files with any of these extensions, for '
                                      'example ["pdf"] or ["pptx", "ppt"].'},
        "text": {"type": "string", "minLength": 2, "maxLength": 200,
                 "description": "Text the file must contain (case ignored; text files up to 2 MB only)."},
        "kind": {"type": "string", "enum": ["any", "file", "folder"], "default": "any"},
        "modified_within_days": {"type": "integer", "minimum": 1, "maximum": 3650},
        "limit": {"type": "integer", "minimum": 1, "maximum": FIND_LIMIT_MAX, "default": 50},
        "time_limit_s": {"type": "number", "minimum": 1, "maximum": FIND_TIME_MAX_S, "default": 10},
        "include_hidden": {"type": "boolean", "default": False},
        "count": {"type": "boolean", "default": False,
                  "description": 'True for "how many" questions: look in every folder (the search index can '
                                 "miss some) so data.total is the true number. Slower on a big folder."},
    }, []),
    risk=_find_risk, describe=_describe_find, prepare=_prepare_find,
)
def find(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    root = _find_root(args, ctx)
    current_only = args.get("scope") == "current_folder"
    name_pattern = str(args.get("name") or "").strip()
    text = str(args.get("text") or "").strip()
    extensions = {ext.strip().lower().lstrip(".") for ext in args.get("extensions") or []} - {""}
    if not name_pattern and not text and not extensions:
        raise Refused(N_("Give a name pattern, file extensions or text to look for."))
    if in_secret_folder(root):
        raise Refused(N_("Voxling cannot search a folder used to store passwords or credentials."))
    if not root.is_dir():
        raise Refused(_not_found(root, fmt('Could not find the folder "{path}".', path=str(root))))
    kind = args.get("kind") or "any"
    if text and kind == "folder":
        raise Refused(N_("Folders do not contain text; search for files instead."))
    if extensions and kind == "folder":
        raise Refused(N_("Search for files when filtering by extension."))
    limit = max(1, min(int(args.get("limit") or 50), FIND_LIMIT_MAX))
    time_limit = max(1.0, min(float(args.get("time_limit_s") or 10), FIND_TIME_MAX_S))
    since = time.time() - int(args["modified_within_days"]) * 86400 if args.get("modified_within_days") else None
    count_all = args.get("count") is True
    search = _Find(root, ctx, kind=kind, extensions=extensions, name_pattern=name_pattern, text=text, since=since,
                   include_hidden=bool(args.get("include_hidden")), limit=limit, current_only=current_only,
                   deadline=_clock() + time_limit, count_all=count_all)
    timing: list[str] = []
    found: list[tuple[float, dict[str, Any]]] = []
    source = "walk"
    index_answered = False
    if not text and not current_only:
        t = time.perf_counter()
        from_index, rows = search.from_index(name_pattern)
        index_answered = from_index is not None and search.index_whole
        state = "answered" if index_answered else "no answer" if from_index is None else "cut short"
        timing.append(f"index {state}: {rows} rows, {len(from_index or [])} kept, "
                      f"{(time.perf_counter() - t) * 1000:.0f} ms")
        t = time.perf_counter()
        known: list[tuple[float, dict[str, Any]]] = []
        if not search.stopped and not count_all:  # with count the walk looks everywhere anyway
            search.scan(search.known_starts(_known_search_folders(ctx)), known, max_depth=FIND_KNOWN_DEPTH,
                        until=_clock() + FIND_KNOWN_TIME_S, scan_max=FIND_KNOWN_SCAN_MAX, stop_at_limit=False)
        timing.append(f"known folders: {len(known)} found, {(time.perf_counter() - t) * 1000:.0f} ms")
        found = sorted((from_index or []) + known, key=lambda f: f[0], reverse=True)  # newest first
        found = found[:limit]  # search.total still counts every one
        if found:
            source = "index" if from_index else "folders"
    # The whole walk: when the index and the known folders found nothing, or after the known folders when
    # the index could not answer (it may simply be off) or its page was cut short, and always for text, the
    # current folder and count. With the list full it only counts: briefly, or with count to the time limit.
    # Not after an index answer with less than a full page: that stays fast, and its total is a floor.
    walked = False
    listing = not found or not index_answered
    counting = count_all or (len(found) >= limit and not (index_answered and not search.index_full))
    if not search.stopped and (listing or counting):
        t = time.perf_counter()
        before = len(found)
        if before >= limit:
            search.start_counting()  # nothing more to list: count only
        else:
            source = "walk"
        search.scan([(search.root, search.root_parts)], found)
        walked = True
        timing.append(f"walk: {len(found) - before} found, {(time.perf_counter() - t) * 1000:.0f} ms")
    if len(found) >= limit and not search.stopped:
        search.stopped = "limit"
    results = [item for _mtime, item in found]
    stopped = search.stopped
    total = max(search.total, len(results))
    # Only a walk that reached its end saw every match: the index can miss whole folders.
    exact = walked and not search.count_cut and stopped not in ("time", "scan")
    floor = not exact and (bool(stopped) or search.count_cut)  # cut short: there are more
    log.info("files.find: answered by the %s (%s); %d items looked at, %d matches (total %s%d), stopped: %s",
             source, "; ".join(timing), search.scanned, len(results), "" if exact else "at least ", total,
             stopped or "no")
    what = f'"{name_pattern}"' if name_pattern else ""
    if text:
        what = (what + " containing " if what else "files containing ") + f'"{text}"'
    if extensions:
        what += (" with " if what else "") + "extensions " + ", ".join(sorted(extensions))
    where = (f'"{root}" (this folder only, not its subfolders)' if current_only
             else f'"{root}" and its subfolders')
    summary = (f"Found {'at least ' if floor else ''}{total} match{'es' if total != 1 else ''} for {what} "
               f"in {where}")
    if stopped == "limit":
        summary += f"; listed {len(results)} (the limit of {limit})"
        summary += ", and stopped counting before the end, so there may be more." if search.count_cut else "."
    else:
        summary += {"time": f"; stopped after {time_limit:g} seconds, so there may be more.",
                    "scan": f"; stopped after looking at {FIND_SCAN_MAX} items, so there may be more."}.get(
            stopped, ".")
    if floor:
        summary += f' Say "at least {total}", never just {total}.'
        if not count_all:
            summary += " For the exact number, call files.find again with count true."
    complete = not stopped or (stopped == "limit" and not current_only)
    return SkillResult(True, summary, {"folder": str(root), "matches": results, "count": len(results),
                                       "total": total, "total_exact": exact, "subfolders": not current_only,
                                       "scanned": search.scanned, "complete": complete,
                                       "stopped": stopped, "source": source})


# =========================================================================== document scope

# Office files a document skill reads without Office (files.read hands them to these readers).
DOCUMENT_READERS = ("docx", "docm", "xlsx", "xlsm", "pptx", "pptm")
# Folder names too general to count as the user naming a file's folder ("the documents on my desktop").
_GENERAL_FOLDERS = frozenset({*(k.casefold() for k in KNOWN_FOLDERS), "onedrive", "users", "public", "home",
                              "my documents", "desktop", "documents", "downloads"})


def _words(text: str) -> str:
    return " ".join(str(text or "").casefold().replace("’", "'").replace("_", " ").replace("-", " ").split())


def in_scope(path: Path, ctx: SkillContext) -> bool:
    """A file a document skill may read or change without asking: one Voxling made in this conversation, or one the
    user's request names: its name (with or without the extension) or the folder it is in (not a general one like
    Desktop). On 21 Dec Live opened files in a private folder on the Desktop that the user never named."""
    norm = os.path.normcase
    try:
        target = norm(str(path.resolve()))
    except (OSError, ValueError):
        target = norm(str(path))
    for made in getattr(ctx, "made", ()) or ():
        try:
            if made and norm(str(Path(made).resolve())) == target:
                return True
        except (OSError, ValueError):
            continue
    request = _words(getattr(ctx, "request", "") or "")
    if not request:
        return False
    names = [_words(path.stem), _words(path.name)]
    names += [_words(parent.name) for parent in list(path.parents)[:3]
              if parent.name and parent.name.casefold() not in _GENERAL_FOLDERS
              and _words(parent.name) not in _GENERAL_FOLDERS]
    for name in names:
        if len(name) >= 3 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", request):
            return True
    return False


def scope_risk(paths: Iterable[Any], ctx: SkillContext, doing: str) -> Risk | None:
    """``confirm`` ("privacy": never skipped) for the first file outside ``in_scope``; None when all are in it.
    ``doing``: "read" or "change"."""
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            p = ctx.find_existing(raw)
        except (ValueError, OSError):
            continue  # the run says what is wrong with it
        if not in_scope(p, ctx):
            reason = (fmt('"{name}" is not a file you named or Voxling made, so Voxling asks before reading it.',
                          name=p.name) if doing == "read" else
                      fmt('"{name}" is not a file you named or Voxling made, so Voxling asks before changing it.',
                          name=p.name))
            return Risk("confirm", reason, "privacy")
    return None


def document_text(path: Path) -> tuple[str, str]:
    """(text, kind) of a .docx, .xlsx or .pptx file, read without Office by the document readers."""
    from . import office, xlsx_text

    ext = _ext(path)
    if ext in ("docx", "docm"):
        lines = []
        for block in office.docx_blocks(path):
            if "table" in block:
                lines.extend(" | ".join(row) for row in block["table"])
            else:
                lines.append(str(block.get("text") or ""))
        return "\n".join(lines), "Word document"
    if ext in ("xlsx", "xlsm"):
        return xlsx_text.read(path)["text"], "Excel workbook"
    slides, total = office.pptx_slides(path)
    parts = []
    for slide in slides:
        part = [f"Slide {slide.get('number')}: {slide.get('title') or ''}".rstrip(), str(slide.get("text") or "")]
        if slide.get("notes"):
            part.append(f"Notes: {slide['notes']}")
        parts.append("\n".join(x for x in part if x))
    text = "\n\n".join(parts)
    if total > len(slides):
        text += f"\n[{total - len(slides)} more slides: read them with office.ppt_read]"
    return text, "PowerPoint presentation"


# =========================================================================== files.read


def _read_risk(args, ctx):
    path = _resolve(ctx, args.get("path"))
    if is_secret_file(path):
        return Risk("deny", fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                                path=str(path)), "privacy")
    kind = area(path, ctx)
    if kind:
        return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before reading it.', path=str(path),
                                   area=_area_label(kind)), "privacy")
    if _ext(path) in DOCUMENT_READERS:
        return scope_risk([str(args.get("path") or "")], ctx, "read") or Risk.safe()
    return Risk.safe()


@_skill(
    "files.read",
    "Read a text file (txt, md, csv, json, code, logs...) or the text of a .docx, .xlsx or .pptx: returns its first "
    "20 KB of text. Not for PDF or images, and never for key or password files.",
    _obj({"path": _PATH,
          "max_chars": {"type": "integer", "minimum": 100, "maximum": READ_MAX_BYTES, "default": READ_MAX_BYTES}},
         ["path"]),
    risk=_read_risk, prepare=_prepare_existing,
    describe=lambda a: f"Read the text of {_describe_path(a)}.",
)
def read_file(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _existing(ctx, args.get("path"))
    if is_secret_file(path):
        raise Refused(fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                          path=str(path)))
    if not path.exists():
        raise Refused(_not_found(path, fmt('Could not find "{path}".', path=str(path))))
    if path.is_dir():
        raise Refused(fmt('"{path}" is a folder; list it instead of reading it.', path=str(path)))
    ext = _ext(path)
    max_chars = max(100, min(int(args.get("max_chars") or READ_MAX_BYTES), READ_MAX_BYTES))
    if ext in DOCUMENT_READERS:  # 21 Dec: "not a text file" for the Word documents Voxling had just made
        from .office import OfficeError

        try:
            text, kind = document_text(path)
        except OfficeError as exc:
            raise Refused(exc.message) from None
        except (OSError, ValueError, zipfile.BadZipFile):
            raise Refused(fmt('"{name}" could not be read; it may be damaged or protected with a password.',
                              name=path.name)) from None
        size = path.stat().st_size
        truncated = len(text) > max_chars
        text = text[:max_chars]
        summary = f'Read {len(text)} characters of text from the {kind} "{path.name}"'
        summary += ", only the start (truncated)." if truncated else "."
        return SkillResult(True, summary, {"path": str(path), "text": text, "truncated": truncated, "size": size,
                                           "kind": kind})
    if ext in BINARY_EXTENSIONS:
        raise Refused(fmt('"{name}" is not a text file ({ext}), so Voxling cannot read it as text.', name=path.name,
                          ext=ext.upper()))
    size = path.stat().st_size
    with open(path, "rb") as f:
        raw = f.read(READ_MAX_BYTES + 4)
    decoded = _decode(raw)
    if decoded is None:
        raise Refused(fmt('"{name}" is not a text file, so Voxling cannot read it as text.', name=path.name))
    text, encoding = decoded
    text = text.replace("\r\n", "\n")
    truncated = size > READ_MAX_BYTES or len(text) > max_chars
    text = text[:max_chars]
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    summary = f'Read {len(text)} characters ({lines} lines) from "{path.name}"'
    summary += f"; the file is {_size_text(size)}, so only the start was read." if truncated else "."
    return SkillResult(True, summary, {"path": str(path), "text": text, "truncated": truncated, "size": size,
                                       "encoding": encoding})


# =========================================================================== files.write / append


def _write_risk(args, ctx):
    path = _resolve(ctx, args.get("path"))  # the very file write_file creates, not a look-alike elsewhere
    denied = _deny_write(path, ctx)
    if denied:
        return denied
    if is_runnable(path):
        return Risk("confirm", fmt('"{name}" is a program or script file type; opening it later would run it.',
                                   name=path.name), "command")
    if args.get("overwrite") and path.is_file():
        return Risk("confirm", fmt('This replaces the existing file "{path}" (the old one goes to the Recycle Bin).',
                                   path=str(path)), "files", permission="overwrite")
    return Risk.safe()


@_skill(
    "files.write",
    "Create a text file with the given text. Fails if the file exists unless overwrite is true (the old file then "
    "goes to the Recycle Bin).",
    _obj({"path": _PATH,
          "text": {"type": "string", "maxLength": WRITE_MAX_CHARS},
          "overwrite": {"type": "boolean", "default": False}}, ["path", "text"]),
    risk=_write_risk,
    describe=lambda a: (f"{'Overwrite' if a.get('overwrite') else 'Create'} the text file {_describe_path(a)} "
                        f"with {len(str(a.get('text') or ''))} characters."),
)
def write_file(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _resolve(ctx, args.get("path"))
    denied = _deny_write(path, ctx)
    if denied:
        raise Refused(denied.reason)
    text = str(args.get("text") or "")
    if len(text) > WRITE_MAX_CHARS:
        raise Refused(fmt("The text is too long (more than {n} characters).", n=WRITE_MAX_CHARS))
    if path.is_dir():
        raise Refused(fmt('"{path}" is a folder.', path=str(path)))
    replaced = False
    since = time.time()
    if path.exists():
        if not args.get("overwrite"):
            raise Refused(fmt('"{path}" already exists. Ask to overwrite it, or pick another name.', path=str(path)))
        recycle([path])
        replaced = True
    made = _missing_folders(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8", newline="") as f:
        f.write(text)
    verb = "Replaced" if replaced else "Created"
    result = _verified(SkillResult(True, f'{verb} "{path}" ({len(text)} characters).',
                                   {"path": str(path), "chars": len(text), "replaced": replaced}),
                       _size_check, path, len(text.encode("utf-8")))
    return _undoable(result, _created_undo([path], [path] if replaced else [], since, made))


# =========================================================================== files.write_code
# Code for an editor goes to a file first and is then opened in the editor. Typing it into the editor
# key by key gets mangled (auto-indent, closing brackets typed twice, autocomplete), and saving it
# then needs the Save As dialog; a file written here is exact, and the editor opens it saved.

VSCODE_NAMES = frozenset({"vs code", "vscode", "visual studio code", "code", "vs-code", "visual studio code editor"})
# Tried in order when no editor is named: the first one installed opens the file.
DEFAULT_EDITORS = ("Visual Studio Code", "Notepad++", "Notepad")
EDITOR_WAIT_S = 6.0  # how long write_code looks for the editor window showing the file


def default_save_folder(ctx: SkillContext) -> Path:
    """Where a file the user names without a folder is saved: today the Documents folder. The one place
    for a "save to" choice to plug in (files.write_code; other relative paths follow ``resolve_path``)."""
    return ctx.known_folder("Documents")


def _code_path(ctx: SkillContext, raw: Any) -> Path:
    text = str(raw or "").strip().strip("\"'")
    if text and not any(sep in text for sep in ("\\", "/", ":")) and not text.startswith("~") \
            and text.lower() not in (k.lower() for k in KNOWN_FOLDERS):
        text = str(default_save_folder(ctx) / text)  # a bare name: the default save folder
    return _resolve(ctx, text)


def vscode_program(which: Callable[[str], str | None] | None = None) -> str:
    """Code.exe behind the ``code`` command on PATH ("" when there is none). The command is a batch
    file that hands its arguments to Code.exe; Voxling starts Code.exe itself, so a path is never
    parsed by cmd.exe."""
    found = (which or shutil.which)("code") or ""
    if not found:
        return ""
    cli = Path(found)
    if cli.name.lower() == "code.exe":
        return str(cli)
    exe = cli.parent.parent / "Code.exe"  # <install>\bin\code.cmd -> <install>\Code.exe
    return str(exe) if exe.is_file() else ""


def editor_launch(editor: str, path: Path, which: Callable[[str], str | None] | None = None) -> tuple[list[str], str]:
    """(the command line Voxling runs, the editor's name) for opening ``path`` in ``editor`` with the
    ``code`` command; ([], name) when the editor is opened through the installed-apps index instead."""
    name = (editor or "").strip().lower()
    if name in VSCODE_NAMES:
        program = vscode_program(which)
        if program:
            return [program, str(path)], "Visual Studio Code"
        return [], "Visual Studio Code"
    return [], (editor or "").strip()


def _open_in_editor(path: Path, editor: str, ctx: SkillContext) -> tuple[bool, str, str]:
    """Open ``path`` in ``editor`` (the first installed of ``DEFAULT_EDITORS`` when empty). Returns
    (opened, the editor's name, why not)."""
    from . import apps

    names = [editor] if editor.strip() else list(DEFAULT_EDITORS)
    why = ""
    for name in names:
        command, display = editor_launch(name, path)
        if command:
            try:
                apps.backend().open_with("exe", command[0], command[1])
                log.info("write_code: opened with the code command")
                return True, display, ""
            except (OSError, ValueError) as exc:
                log.info("write_code: the code command failed (%s); trying the app", type(exc).__name__)
        result = apps._open_with({"path": str(path), "app": display or name}, ctx)
        if result.ok:
            return True, str(result.data.get("app") or display or name), ""
        why = result.error or result.summary
        if editor.strip():
            break
    return False, editor.strip() or DEFAULT_EDITORS[0], why


def _editor_shows(path: Path, timeout: float = EDITOR_WAIT_S) -> bool:
    """Whether a window titled with the file's name is open (editors put it first in the title)."""
    from . import apps

    name = path.name.casefold()
    until = time.monotonic() + timeout
    try:
        b = apps.backend()
        while True:
            if any(name in (w.title or "").casefold() for w in b.windows()):
                return True
            if time.monotonic() >= until:
                return False
            time.sleep(0.25)
    except Exception as exc:  # a display check never fails the skill
        log.info("editor window check failed (%s)", type(exc).__name__)
        return False


EDITOR_OPENER: Callable[[Path, str, SkillContext], tuple[bool, str, str]] = _open_in_editor
EDITOR_SHOWS: Callable[[Path], bool] = _editor_shows


def _write_code_risk(args, ctx):
    from .apps import is_system_tool_name

    editor = str(args.get("editor") or "").strip()
    if editor and is_system_tool_name(editor):
        return Risk("deny", fmt('"{name}" is not a code editor.', name=editor[:40]), "command")
    return _write_risk({**args, "path": str(_code_path(ctx, args.get("path")))}, ctx)


@_skill(
    "files.write_code",
    "Write code or any text file (HTML, CSS, JavaScript, Python, JSON...) exactly as given, then open it in a "
    "code editor: the one named (VS Code, Notepad++, Notepad...), or VS Code when installed. Use it whenever the "
    "user asks to write or create code in an editor; never type code into an editor or use its Save As dialog. "
    "A bare file name goes in the Documents folder. Fails if the file exists unless overwrite is true.",
    _obj({"path": {**_PATH, "description": 'The file, with its extension, e.g. "landing.html" or '
                                           '"Desktop\\site\\index.html". ' + _PATH_HELP},
          "text": {"type": "string", "maxLength": WRITE_MAX_CHARS, "description": "The whole file, exactly."},
          "editor": {"type": "string", "maxLength": 80,
                     "description": "The editor the user named (e.g. \"VS Code\", \"Notepad++\"); empty: VS Code "
                                    "if installed, otherwise Notepad++ or Notepad."},
          "overwrite": {"type": "boolean", "default": False}}, ["path", "text"]),
    risk=_write_code_risk,
    describe=lambda a: (f"Write {len(str(a.get('text') or ''))} characters to {_describe_path(a)} and open it in "
                        f"{str(a.get('editor') or '').strip() or 'a code editor'}."),
)
def write_code(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _code_path(ctx, args.get("path"))
    written = write_file({**args, "path": str(path)}, ctx)
    if not written.ok:
        return written
    editor = str(args.get("editor") or "").strip()
    opened, display, why = EDITOR_OPENER(path, editor, ctx)
    data = {**written.data, "editor": display, "opened": opened}
    if not opened:
        written.summary = (f'{written.summary} The file is saved, but {display} could not open it'
                           f'{": " + why if why else "."} Tell the user where the file is.')
        written.data = data
        return written
    shown = EDITOR_SHOWS(path)
    data["editor_shows_file"] = shown
    written.data = data
    written.summary = (f'{written.summary} Opened it in {display}.' if shown else
                       f'{written.summary} Asked {display} to open it; its window was not seen yet. Do not open '
                       f'it again: look at the screen if you need to confirm.')
    return written


def _append_risk(args, ctx):
    path = _resolve(ctx, args.get("path"))
    denied = _deny_write(path, ctx)
    if denied:
        return denied
    if is_runnable(path):
        return Risk("confirm", fmt('"{name}" is a program or script file type; opening it later would run it.',
                                   name=path.name), "command")
    return Risk.safe()


@_skill(
    "files.append",
    "Add text to the end of a text file (created if missing); starts on a new line unless new_line is false.",
    _obj({"path": _PATH,
          "text": {"type": "string", "minLength": 1, "maxLength": WRITE_MAX_CHARS},
          "new_line": {"type": "boolean", "default": True}}, ["path", "text"]),
    risk=_append_risk,
    describe=lambda a: f"Add {len(str(a.get('text') or ''))} characters to the end of {_describe_path(a)}.",
)
def append_file(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _resolve(ctx, args.get("path"))
    denied = _deny_write(path, ctx)
    if denied:
        raise Refused(denied.reason)
    text = str(args.get("text") or "")
    if path.is_dir():
        raise Refused(fmt('"{path}" is a folder.', path=str(path)))
    created = not path.exists()
    before = 0 if created else path.stat().st_size
    made = _missing_folders(path.parent) if created else []
    if created:
        path.parent.mkdir(parents=True, exist_ok=True)
        encoding = "utf-8"
    else:
        if _ext(path) in BINARY_EXTENSIONS:
            raise Refused(fmt('"{name}" is not a text file, so Voxling will not add text to it.', name=path.name))
        with open(path, "rb") as f:
            head = f.read(8192)
            size = f.seek(0, os.SEEK_END)
            if size:
                f.seek(max(0, size - 2))
                tail = f.read()
            else:
                tail = b""
        if _decode(head) is None:
            raise Refused(fmt('"{name}" is not a text file, so Voxling will not add text to it.', name=path.name))
        encoding = _encoding_of(path)
        ends_with_newline = tail.endswith(b"\n") or tail.endswith(b"\n\x00") or tail.endswith(b"\x00\n")
        if args.get("new_line", True) and size and not ends_with_newline and not text.startswith(("\n", "\r")):
            text = "\r\n" + text
    with open(path, "a", encoding=encoding, newline="") as f:
        f.write(text)
    # Every character takes at least one byte in these encodings: the file grew by at least that much.
    result = _verified(SkillResult(True, f'{"Created" if created else "Added to"} "{path}" ({len(text)} characters '
                                   'added).', {"path": str(path), "chars": len(text), "created": created}),
                       _size_check, path, before + len(text), True)
    if created:
        return _undoable(result, _created_undo([path], [], 0.0, made))
    return _undoable(result, [step("undo.truncate", path=str(path), size=before, expect=stamp(path))])


# =========================================================================== files.create_folder


def _mkdir_risk(args, ctx):
    return _deny_write(_resolve(ctx, args.get("path")), ctx) or Risk.safe()


@_skill(
    "files.create_folder",
    "Create a folder (and any missing parent folders). Does nothing if it already exists.",
    _obj({"path": _PATH}, ["path"]),
    risk=_mkdir_risk,
    describe=lambda a: f"Create the folder {_describe_path(a)}.",
)
def create_folder(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _resolve(ctx, args.get("path"))
    denied = _deny_write(path, ctx)
    if denied:
        raise Refused(denied.reason)
    if path.is_file():
        raise Refused(fmt('"{path}" is already a file.', path=str(path)))
    if path.is_dir():
        return _verified(SkillResult(True, f'The folder "{path}" already exists.', {"path": str(path),
                                                                                  "created": False}),
                         _folder_check, path)
    made = _missing_folders(path)
    path.mkdir(parents=True)
    result = _verified(SkillResult(True, f'Created the folder "{path}".', {"path": str(path), "created": True}),
                       _folder_check, path)
    return _undoable(result, [step("undo.remove_folder", paths=made)] if made else [])


# =========================================================================== files.copy / move


def _targets(sources: list[Path], folder: Path) -> list[tuple[Path, Path]]:
    return [(src, folder / src.name) for src in sources]


def _transfer_risk(args, ctx, *, moving: bool) -> Risk:
    sources = _paths(ctx, args.get("paths"))
    folder = _resolve(ctx, args.get("to_folder"))
    denied = _deny_write(folder, ctx)
    if denied:
        return denied
    for src in sources:
        if moving:
            denied = _deny_remove(src, ctx)
            if denied:
                return denied
    if moving:
        n, capped = count_items(sources, cap=COUNT_CAP)
        if n > MANY_ITEMS:
            return Risk("confirm", fmt("This moves {count} files and folders.", count=_count_text(n, capped)), "files",
                        permission="overwrite")
    secret = next((s for s in sources if is_secret_file(s)), None)
    if secret is not None:
        return Risk("confirm", fmt('"{name}" looks like a key or password store.', name=secret.name), "privacy")
    if not moving:
        for src in sources:
            kind = area(src, ctx)
            if kind:
                return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before copying from it.',
                                           path=str(src), area=_area_label(kind)), "privacy")
    if args.get("overwrite"):
        clashes = [dst for _src, dst in _targets(sources, folder) if dst.exists()]
        if clashes:
            return Risk("confirm", fmt_n('This replaces {n} item in "{folder}" (the old one goes to the Recycle Bin).',
                                         'This replaces {n} items in "{folder}" (the old ones go to the Recycle Bin).',
                                         len(clashes), folder=str(folder)), "files", permission="overwrite")
    return Risk.safe()


def _check_transfer(sources: list[Path], folder: Path, ctx: SkillContext, *, moving: bool,
                    overwrite: bool) -> list[tuple[Path, Path]]:
    denied = _deny_write(folder, ctx)
    if denied:
        raise Refused(denied.reason)
    if folder.exists() and not folder.is_dir():
        raise Refused(fmt('"{path}" is a file, not a folder.', path=str(folder)))
    pairs = _targets(sources, folder)
    names: set[str] = set()
    for src, dst in pairs:
        if moving:
            denied = _deny_remove(src, ctx)
            if denied:
                raise Refused(denied.reason)
        if not src.exists():
            raise Refused(_not_found(src, fmt('Could not find "{path}".', path=str(src))))
        if _key(dst.name) in names:
            raise Refused(fmt('Two of the items are called "{name}".', name=src.name))
        names.add(_key(dst.name))
        if src.is_dir() and _within(folder, src):
            raise Refused(fmt('Cannot put the folder "{path}" inside itself.', path=str(src)))
        if _key(src) == _key(dst):
            raise Refused(fmt('"{path}" is already in that folder.', path=str(src)))
    clashes = [dst for _src, dst in pairs if dst.exists()]
    if clashes and not overwrite:
        raise Refused(fmt_n('{n} item with the same name is already in "{folder}". Ask to overwrite, or pick another '
                            'folder.',
                            '{n} items with the same names are already in "{folder}". Ask to overwrite, or pick '
                            'another folder.', len(clashes), folder=str(folder)))
    return pairs


def _copy_one(src: Path, dst: Path, skipped: list[int] | None = None) -> int:
    if src.is_dir():
        n = 0

        def counting_copy(s, d, *, follow_symlinks=True):
            nonlocal n
            n += 1
            return shutil.copy2(s, d, follow_symlinks=follow_symlinks)

        def leave_out(folder: str, names: list[str]) -> set[str]:
            out = {name for name in names if _left_out(Path(folder) / name)}
            if skipped is not None:
                skipped[0] += len(out)
            return out

        shutil.copytree(src, dst, copy_function=counting_copy, symlinks=True, ignore=leave_out)
        return n
    shutil.copy2(src, dst)
    return 1


@_skill(
    "files.copy",
    "Copy files or folders into a folder (created if missing). Existing items with the same name are only replaced "
    "when overwrite is true.",
    _obj({"paths": _PATHS, "to_folder": {**_PATH, "description": "The folder to copy into. " + _PATH_HELP},
          "overwrite": {"type": "boolean", "default": False}}, ["paths", "to_folder"]),
    risk=lambda a, c: _transfer_risk(a, c, moving=False),
    describe=lambda a: f"Copy {_describe_paths(a)} to {a.get('to_folder')}.",
)
def copy(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    sources = _paths(ctx, args.get("paths"))
    folder = _resolve(ctx, args.get("to_folder"))
    pairs = _check_transfer(sources, folder, ctx, moving=False, overwrite=bool(args.get("overwrite")))
    made = _missing_folders(folder)
    folder.mkdir(parents=True, exist_ok=True)
    replaced = [dst for _src, dst in pairs if dst.exists()]
    since = time.time()
    recycle(replaced)
    files = 0
    skipped = [0]
    done: list[str] = []
    for src, dst in pairs:
        files += _copy_one(src, dst, skipped)
        done.append(str(dst))
    summary = f'Copied {len(pairs)} item{"s" if len(pairs) != 1 else ""} ({files} files) to "{folder}".'
    if replaced:
        summary += f" {len(replaced)} old item{'s' if len(replaced) != 1 else ''} went to the Recycle Bin."
    data = {"to_folder": str(folder), "items": len(pairs), "files": files, "replaced": len(replaced),
            "paths": done[:20]}
    if skipped[0]:
        summary += f" Left out {skipped[0]} key, password or link item(s) inside the folders."
        data["left_out"] = skipped[0]
    result = _verified(SkillResult(True, summary, data), _placed_check, pairs, False)
    return _undoable(result, _created_undo([dst for _src, dst in pairs], replaced, since, made))


@_skill(
    "files.move",
    "Move files or folders into another folder (created if missing). Existing items with the same name are only "
    "replaced when overwrite is true.",
    _obj({"paths": _PATHS, "to_folder": {**_PATH, "description": "The folder to move into. " + _PATH_HELP},
          "overwrite": {"type": "boolean", "default": False}}, ["paths", "to_folder"]),
    risk=lambda a, c: _transfer_risk(a, c, moving=True),
    describe=lambda a: f"Move {_describe_paths(a)} to {a.get('to_folder')}.",
)
def move(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    sources = _paths(ctx, args.get("paths"))
    folder = _resolve(ctx, args.get("to_folder"))
    pairs = _check_transfer(sources, folder, ctx, moving=True, overwrite=bool(args.get("overwrite")))
    made = _missing_folders(folder)
    folder.mkdir(parents=True, exist_ok=True)
    replaced = [dst for _src, dst in pairs if dst.exists()]
    since = time.time()
    recycle(replaced)
    done: list[str] = []
    for src, dst in pairs:
        shutil.move(str(src), str(dst))
        done.append(str(dst))
    summary = f'Moved {len(pairs)} item{"s" if len(pairs) != 1 else ""} to "{folder}".'
    if replaced:
        summary += f" {len(replaced)} old item{'s' if len(replaced) != 1 else ''} went to the Recycle Bin."
    result = _verified(SkillResult(True, summary, {"to_folder": str(folder), "items": len(pairs),
                                                   "replaced": len(replaced), "paths": done[:20]}),
                       _placed_check, pairs, True)
    back: dict[str, list[str]] = {}  # each item back to the folder it came from
    for src, dst in pairs:
        back.setdefault(str(src.parent), []).append(str(dst))
    steps = [step("files.move", paths=part, to_folder=parent)
             for parent, items in back.items() for part in _chunks(items, PATHS_MAX)]
    if replaced:
        steps.append(step("undo.restore_recycled", paths=[str(p) for p in replaced], since=since, until=time.time()))
    if made:
        steps.append(step("undo.remove_folder", paths=made))
    return _undoable(result, steps)


# =========================================================================== files.rename


def _rename_risk(args, ctx):
    path = _resolve(ctx, args.get("path"))
    denied = _deny_remove(path, ctx)
    if denied:
        return denied
    new_name = str(args.get("new_name") or "").strip()
    if new_name and is_secret_file(path.with_name(new_name)):
        return Risk("deny", fmt('Voxling will not name a file "{name}" because that is how key or password stores are '
                                'named.', name=new_name), "privacy")
    if new_name and is_runnable(path.with_name(new_name)) and not is_runnable(path):
        return Risk("confirm", fmt('"{name}" is a program or script file type; opening it would run it.',
                                   name=new_name), "command")
    return Risk.safe()


@_skill(
    "files.rename",
    "Rename a file or folder in place (new_name is just the name, e.g. \"Budget 2026.xlsx\"). Never replaces another "
    "item.",
    _obj({"path": _PATH,
          "new_name": {"type": "string", "minLength": 1, "maxLength": 255,
                       "description": "The new name only, with the extension for files; no folders."}},
         ["path", "new_name"]),
    risk=_rename_risk,
    describe=lambda a: f'Rename {_describe_path(a)} to "{a.get("new_name")}".',
)
def rename(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _resolve(ctx, args.get("path"))
    denied = _deny_remove(path, ctx)
    if denied:
        raise Refused(denied.reason)
    new_name = _check_name(str(args.get("new_name") or ""))
    if not path.exists():
        raise Refused(_not_found(path, fmt('Could not find "{path}".', path=str(path))))
    target = path.with_name(new_name)
    if target.name == path.name:
        return SkillResult(True, f'"{path.name}" already has that name.', {"path": str(path)}, verified=True,
                           seen=f'"{path.name}" is in "{path.parent}" with that name')
    if target.exists() and _key(target) != _key(path):
        raise Refused(fmt('"{name}" already exists in that folder.', name=new_name))
    path.rename(target)
    result = _verified(SkillResult(True, f'Renamed "{path.name}" to "{new_name}".',
                                   {"old_path": str(path), "path": str(target)}),
                       _renamed_check, path, target)
    return _undoable(result, [step("files.rename", path=str(target), new_name=path.name)])


# =========================================================================== files.delete


def _delete_risk(args, ctx):
    paths = _paths(ctx, args.get("paths"))
    for p in paths:
        denied = _deny_remove(p, ctx)
        if denied:
            return denied
    n, capped = count_items([p for p in paths if p.exists()])
    if len(paths) == 1 and n <= 1:
        reason = fmt('This moves "{name}" to the Recycle Bin.', name=paths[0].name or str(paths[0]))
    elif n == len(paths):
        reason = fmt("This moves {n} items to the Recycle Bin.", n=len(paths))
    else:
        reason = fmt("This moves {n} items ({total} files and folders in all) to the Recycle Bin.", n=len(paths),
                     total=_count_text(n, capped))
    return Risk("confirm", reason, "delete")


@_skill(
    "files.delete",
    "Delete files or folders by moving them to the Recycle Bin (never deletes for good; they can be restored).",
    _obj({"paths": _PATHS}, ["paths"]),
    risk=_delete_risk,
    describe=lambda a: f"Move {_describe_paths(a)} to the Recycle Bin.",
)
def delete(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    paths = _paths(ctx, args.get("paths"))
    for p in paths:
        denied = _deny_remove(p, ctx)
        if denied:
            raise Refused(denied.reason)
    missing = [p for p in paths if not os.path.lexists(p)]
    if missing:
        raise Refused(_not_found(missing[0], fmt('Could not find "{path}".', path=str(missing[0]))))
    n, capped = count_items(paths, cap=1_000_000, time_s=5.0)
    since = time.time()
    recycle(paths)
    still = [p for p in paths if os.path.lexists(p)]
    if still:
        raise Refused(fmt_n("{n} item could not be moved to the Recycle Bin.",
                            "{n} items could not be moved to the Recycle Bin.", len(still)))
    summary = (f"Moved {len(paths)} item{'s' if len(paths) != 1 else ''} "
               f"({_count_text(n, capped)} files and folders in all) to the Recycle Bin.")
    result = _verified(SkillResult(True, summary, {"items": len(paths), "total": n,
                                                   "paths": [str(p) for p in paths[:20]]}),
                       _gone_check, paths)
    return _undoable(result, [step("undo.restore_recycled", paths=[str(p) for p in paths], since=since, until=time.time())])


# =========================================================================== files.zip / unzip


def _zip_target(sources: list[Path], raw: Any, ctx: SkillContext) -> Path:
    if raw:
        target = _resolve(ctx, raw)
    else:
        first = sources[0]
        base = first.name if first.is_dir() or not first.suffix else first.stem
        target = first.parent / f"{base or 'Archive'}.zip"
    if target.suffix.lower() != ".zip":
        target = target.with_name(target.name + ".zip")
    return target


def _zip_risk(args, ctx):
    sources = _paths(ctx, args.get("paths"))
    target = _zip_target(sources, args.get("to"), ctx)
    denied = _deny_write(target, ctx)
    if denied:
        return denied
    secret = next((s for s in sources if is_secret_file(s) or in_secret_folder(s)), None)
    if secret is not None:
        return Risk("confirm", fmt('"{name}" looks like a key or password store.', name=secret.name), "privacy")
    for src in sources:
        kind = area(src, ctx)
        if kind:
            return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before copying from it.',
                                       path=str(src), area=_area_label(kind)), "privacy")
    if args.get("overwrite") and target.exists():
        return Risk("confirm", fmt('This replaces the existing file "{path}" (the old one goes to the Recycle Bin).',
                                   path=str(target)), "files", permission="overwrite")
    return Risk.safe()


@_skill(
    "files.zip",
    "Compress files and/or folders into a .zip file (default: next to the first item, named after it).",
    _obj({"paths": _PATHS,
          "to": {**_PATH, "description": "The .zip file to create (optional). " + _PATH_HELP},
          "overwrite": {"type": "boolean", "default": False}}, ["paths"]),
    risk=_zip_risk,
    describe=lambda a: f"Zip {_describe_paths(a)}" + (f" into {a['to']}." if a.get("to") else "."),
)
def make_zip(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    sources = _paths(ctx, args.get("paths"))
    for src in sources:
        if not src.exists():
            raise Refused(_not_found(src, fmt('Could not find "{path}".', path=str(src))))
    target = _zip_target(sources, args.get("to"), ctx)
    denied = _deny_write(target, ctx)
    if denied:
        raise Refused(denied.reason)
    if target.exists() and not args.get("overwrite"):
        raise Refused(fmt('"{path}" already exists. Ask to overwrite it, or pick another name.', path=str(target)))
    # Collect first, so limits are checked before anything is written.
    partial = target.with_name(target.name + ".partial")
    entries: list[tuple[Path, str]] = []
    total = 0
    left_out = 0
    for src in sources:
        base = src.parent
        if base == src:
            raise Refused(fmt('Voxling will not zip a whole drive ("{path}").', path=str(src)))
        if src.is_dir():
            entries.append((src, src.relative_to(base).as_posix() + "/"))
            for folder, dirs, files in os.walk(src):
                kept = sorted(d for d in dirs if not _left_out(Path(folder) / d))
                left_out += len(dirs) - len(kept)
                dirs[:] = kept  # os.walk follows junctions; never walk into a link or a private folder
                for d in dirs:
                    full = Path(folder) / d
                    entries.append((full, full.relative_to(base).as_posix() + "/"))
                for name in sorted(files):
                    full = Path(folder) / name
                    if _key(full) in (_key(target), _key(partial)):
                        continue
                    if _left_out(full):
                        left_out += 1
                        continue
                    try:
                        total += full.stat().st_size
                    except OSError:
                        continue
                    entries.append((full, full.relative_to(base).as_posix()))
                    if len(entries) > ZIP_MAX_FILES:
                        raise Refused(fmt("There are more than {n} files to zip; zip smaller parts.",
                                          n=ZIP_MAX_FILES))
        else:
            total += src.stat().st_size
            entries.append((src, src.name))
        if total > ZIP_MAX_BYTES:
            raise Refused(N_("The files are larger than 4 GB together; zip smaller parts."))
    arcnames = [a for _p, a in entries]
    if len(set(a.lower() for a in arcnames)) != len(arcnames):
        raise Refused(N_("Two of the items have the same name, so they cannot go into one zip file."))
    made = _missing_folders(target.parent)
    target.parent.mkdir(parents=True, exist_ok=True)
    files = 0
    since = time.time()
    replaced = target.exists()
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for full, arcname in entries:
                if arcname.endswith("/"):
                    zf.writestr(zipfile.ZipInfo(arcname), b"")
                else:
                    zf.write(full, arcname)
                    files += 1
        if target.exists():
            recycle([target])
        os.replace(partial, target)
    finally:
        if partial.exists():
            partial.unlink()
    size = target.stat().st_size
    summary = f'Zipped {files} files into "{target}" ({_size_text(size)}).'
    data = {"path": str(target), "files": files, "bytes_in": total, "size": size}
    if left_out:
        summary += f" Left out {left_out} key, password or link item(s) inside the folders."
        data["left_out"] = left_out
    result = _verified(SkillResult(True, summary, data), _zip_check, target, files)
    return _undoable(result, _created_undo([target], [target] if replaced else [], since, made))


def _unzip_target(src: Path, raw: Any, ctx: SkillContext) -> Path:
    return _resolve(ctx, raw) if raw else src.with_suffix("") if src.suffix else src.with_name(src.name + " files")


def _unzip_source_risk(src: Path, ctx: SkillContext) -> Risk | None:
    """Extracting a zip reads it: a key store's backup is refused and protected folders ask, as for files.read."""
    if is_secret_file(src):
        return Risk("deny", fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                                path=str(src)), "privacy")
    kind = area(src, ctx)
    if kind:
        return Risk("confirm", fmt('"{path}" is in {area}, so Voxling asks before reading it.', path=str(src),
                                   area=_area_label(kind)), "privacy")
    return None


def _unzip_risk(args, ctx):
    src = _resolve(ctx, args.get("path"))
    source = _unzip_source_risk(src, ctx)
    if source is not None and source.level == "deny":
        return source
    folder = _unzip_target(src, args.get("to_folder"), ctx)
    denied = _deny_write(folder, ctx)
    if denied:
        return denied
    if args.get("overwrite") and folder.exists():
        replaced = Risk("confirm", fmt('Files in "{path}" with the same names are replaced (the old ones go to the '
                                       'Recycle Bin).', path=str(folder)), "files", permission="overwrite")
        if source is not None:
            return Risk("confirm", join(source.reason, replaced.reason), source.kind,
                        permission=source.permission)  # the first question's kind: both are asked every time
        return replaced
    return source or Risk.safe()


def _zone_of(path: Path) -> bytes:
    """The zip's "came from the internet" mark (Zone.Identifier), so extracted programs keep it."""
    if sys.platform != "win32":
        return b""
    try:
        with open(str(path) + ":Zone.Identifier", "rb") as f:
            return f.read(4096)
    except OSError:
        return b""


def _mark_zone(path: Path, zone: bytes) -> None:
    # Explorer does the same when it extracts: Windows then warns before an extracted program runs.
    try:
        with open(str(path) + ":Zone.Identifier", "wb") as f:
            f.write(zone)
    except OSError:
        log.debug("could not keep the download mark on an extracted file")


def safe_member_target(folder: Path, name: str) -> Path | None:
    """Where a zip member goes inside ``folder``, or None if its name would escape it (zip-slip)."""
    clean = name.replace("\\", "/")
    if not clean or clean.startswith("/") or re.match(r"^[a-zA-Z]:", clean) or ":" in clean:
        return None
    parts = [p for p in clean.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(_INVALID_NAME.search(p) or p.endswith((" ", ".")) for p in parts):
        return None
    if any(p.split(".", 1)[0].rstrip(" ").lower() in _RESERVED_NAMES for p in parts):
        return None  # "CON" or "nul.txt" would open a device, not create a file
    target = folder.joinpath(*parts).resolve()
    if not _within(target, folder.resolve()) or _key(target) == _key(folder.resolve()):
        return None
    return target


@_skill(
    "files.unzip",
    "Extract a .zip file into a folder (default: a folder next to it with the zip's name). Refuses archives with "
    "unsafe paths.",
    _obj({"path": _PATH,
          "to_folder": {**_PATH, "description": "Where to extract (optional). " + _PATH_HELP},
          "overwrite": {"type": "boolean", "default": False}}, ["path"]),
    risk=_unzip_risk,
    describe=lambda a: f"Extract {_describe_path(a)}" + (f" into {a['to_folder']}." if a.get("to_folder") else "."),
)
def unzip(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    src = _resolve(ctx, args.get("path"))
    if not src.is_file():
        raise Refused(_not_found(src, fmt('Could not find the zip file "{path}".', path=str(src))))
    if is_secret_file(src):  # again here: the risk check may have been skipped
        raise Refused(fmt('Voxling will not read "{path}" because it looks like a key or password store.',
                          path=str(src)))
    folder = _unzip_target(src, args.get("to_folder"), ctx)
    denied = _deny_write(folder, ctx)
    if denied:
        raise Refused(denied.reason)
    if folder.exists() and not folder.is_dir():
        raise Refused(fmt('"{path}" is a file, not a folder.', path=str(folder)))
    if not zipfile.is_zipfile(src):
        raise Refused(fmt('"{name}" is not a zip file Voxling can open.', name=src.name))
    with zipfile.ZipFile(src) as zf:
        infos = zf.infolist()
        if len(infos) > ZIP_MAX_FILES:
            raise Refused(fmt("The zip file has more than {n} items, so Voxling will not extract it.", n=ZIP_MAX_FILES))
        if sum(i.file_size for i in infos) > ZIP_MAX_BYTES:
            raise Refused(N_("The zip file would take more than 4 GB once extracted, so Voxling will not extract it."))
        plan: list[tuple[zipfile.ZipInfo, Path]] = []
        for info in infos:
            target = safe_member_target(folder, info.filename)
            if target is None:
                raise Refused(fmt('The zip file contains an unsafe path ("{name}") that would land outside the '
                                  'folder, so Voxling extracted nothing.', name=info.filename[:120]))
            if info.flag_bits & 0x1:
                raise Refused(N_("The zip file is password protected; Voxling cannot extract it."))
            if info.compress_type not in ZIP_SUPPORTED:  # stored, deflate, bzip2, lzma: each read with a cap
                raise Refused(N_("The zip file uses a kind of compression Voxling cannot extract."))
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise Refused(fmt('The zip file contains a link ("{name}"), so Voxling extracted nothing.',
                                  name=info.filename[:120]))
            plan.append((info, target))
        clashes = [t for i, t in plan if not i.is_dir() and t.exists()]
        if clashes and not args.get("overwrite"):
            raise Refused(fmt_n('{n} file is already in "{folder}". Ask to overwrite, or pick another folder.',
                                '{n} files are already in "{folder}". Ask to overwrite, or pick another folder.',
                                len(clashes), folder=str(folder)))
        if any(t.is_dir() for i, t in plan if not i.is_dir()):
            raise Refused(N_("A file in the zip has the same name as a folder that is already there."))
        new_folder = _missing_folders(folder)
        recycle(clashes)
        folder.mkdir(parents=True, exist_ok=True)
        zone = _zone_of(src)
        files = 0
        for info, target in plan:
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            # Never more than a member's header size (a larger stream fails), decompressed a little at
            # a time: a forged BZIP2 or LZMA member cannot fill the memory, and the 4 GB check above
            # holds even for a zip whose header lies.
            try:
                with open(target, "wb") as fout:
                    for block in iter_member(zf, info):
                        fout.write(block)
            except ZipLimitError:
                raise Refused(fmt('"{name}" in the zip file is damaged or larger than it says, so Voxling stopped '
                                  'extracting.', name=info.filename[:120])) from None
            if zone:
                _mark_zone(target, zone)
            files += 1
    summary = f'Extracted {files} files into "{folder}".'
    if clashes:
        summary += f" {len(clashes)} old file{'s' if len(clashes) != 1 else ''} went to the Recycle Bin."
    result = _verified(SkillResult(True, summary, {"folder": str(folder), "files": files,
                                                   "replaced": len(clashes)}),
                       _extracted_check, folder, [t for i, t in plan if not i.is_dir()])
    if new_folder:  # extracted into a new folder: it goes to the Recycle Bin while unchanged
        return _undoable(result, _created_undo([folder], [], 0.0, new_folder[1:]))
    return result  # files mixed into a folder that was there: not put back


# =========================================================================== files.open / reveal / properties


def _open_risk(args, ctx):
    path = _resolve(ctx, args.get("path"))
    if is_runnable(path) and not path.is_dir():
        return Risk("confirm", fmt('"{name}" is a program or script file, and opening it runs it.', name=path.name),
                    "command")
    if is_secret_file(path) and not path.is_dir():
        return Risk("confirm", fmt('"{name}" looks like a key or password store.', name=path.name), "privacy")
    return Risk.safe()


@_skill(
    "files.open",
    "Open a file in its default app, or a folder in File Explorer.",
    _obj({"path": {**_PATH, "description": "A full path or a bare name, with or without its extension. "
                                          "Bare names are checked in the current File Explorer folder first. "
                                          + _PATH_HELP}}, ["path"]),
    risk=_open_risk, prepare=_prepare_existing,
    describe=lambda a: f"Open {_describe_path(a)}.",
)
def open_path(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _existing(ctx, args.get("path"))
    if not path.exists():
        raise Refused(_not_found(path, fmt('Could not find "{path}". Search for it with files.find.', path=str(path))))
    ok, detail = OPENER(path)
    if not ok:
        raise Refused(fmt('Could not open "{name}": {detail}', name=path.name, detail=detail or "unknown error"))
    kind = "folder" if path.is_dir() else "file"
    data = {"path": str(path), "kind": kind, "next": "Use this full path for the next step of the request."}
    if kind == "file" and path.suffix.lower() in {".pptx", ".pptm", ".ppt", ".pps", ".ppsx", ".ppsm", ".odp"}:
        data["foreground"] = _deck_in_front(path)
        log.info("presentation opened: foreground verified=%s", data["foreground"])
        if not data["foreground"]:
            # Not "verified False": the deck may well be open behind another window, and a failure here
            # would invite a second launch. It stays unconfirmed, so the model looks at the screen.
            return SkillResult(True, "Windows accepted the open request. The presentation window could not be "
                               "verified in front. Tell the user and do not open it again.", data)
        return SkillResult(True, f'Opened the {kind} "{path.name or path}".', data, verified=True,
                           seen=f'the presentation "{path.name}" is in front')
    if kind == "folder":
        return _verified(SkillResult(True, f'Opened the {kind} "{path.name or path}".', data), _folder_shown_check, path)
    return SkillResult(True, f'Opened the {kind} "{path.name or path}".', data)


@_skill(
    "files.reveal",
    "Show a file or folder in File Explorer with it selected (\"show me where it is\").",
    _obj({"path": _PATH}, ["path"]),
    describe=lambda a: f"Show {_describe_path(a)} in File Explorer.",
)
def reveal(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _existing(ctx, args.get("path"))
    if not path.exists():
        raise Refused(_not_found(path, fmt('Could not find "{path}".', path=str(path))))
    REVEALER(path)
    return SkillResult(True, f'Showed "{path.name or path}" in File Explorer.', {"path": str(path)})


def _folder_totals(folder: Path, time_s: float = 2.0, cap: int = 200_000) -> tuple[int, int, int, bool]:
    """(bytes, files, folders, complete) inside ``folder``."""
    deadline = time.monotonic() + time_s
    size = files = folders = seen = 0
    stack = [str(folder)]
    while stack:
        if time.monotonic() > deadline or seen > cap:
            return size, files, folders, False
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    seen += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            folders += 1
                            stack.append(entry.path)
                        else:
                            files += 1
                            size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            continue
    return size, files, folders, True


@_skill(
    "files.properties",
    "Get a file's or folder's details: size (folder sizes add up their contents), created and modified dates, type, "
    "read-only and hidden.",
    _obj({"path": _PATH}, ["path"]),
    describe=lambda a: f"Look up the details of {_describe_path(a)}.",
)
def properties(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    path = _existing(ctx, args.get("path"))
    if not os.path.lexists(path):
        raise Refused(_not_found(path, fmt('Could not find "{path}".', path=str(path))))
    st = path.stat()
    attrs = getattr(st, "st_file_attributes", 0)
    is_dir = path.is_dir()
    data: dict[str, Any] = {
        "path": str(path),
        "name": path.name or str(path),
        "kind": "folder" if is_dir else "file",
        "created": _iso(getattr(st, "st_birthtime", st.st_ctime)),
        "modified": _iso(st.st_mtime),
        "accessed": _iso(st.st_atime),
        "read_only": bool(attrs & _FILE_ATTRIBUTE_READONLY) or not os.access(path, os.W_OK),
        "hidden": bool(attrs & _FILE_ATTRIBUTE_HIDDEN) or path.name.startswith("."),
    }
    if is_dir:
        size, files, folders, complete = _folder_totals(path)
        data.update(size=size, files=files, folders=folders, complete=complete)
        summary = (f'"{data["name"]}" is a folder with {files} files and {folders} folders, '
                   f"{'' if complete else 'at least '}{_size_text(size)}; modified {data['modified']}.")
    else:
        data.update(size=int(st.st_size), type=_ext(path) or "file", runnable=is_runnable(path))
        summary = (f'"{data["name"]}" is a {data["type"].upper()} file of {_size_text(st.st_size)}; '
                   f"modified {data['modified']}.")
    return SkillResult(True, summary, data)


# =========================================================================== files.sort_desktop


def _sort_desktop_windows(by: str, descending: bool) -> dict[str, Any]:
    from voxling.win.desktop_view import DesktopViewError, sort_desktop

    try:
        return sort_desktop(by, descending)
    except DesktopViewError as exc:
        raise Refused(exc.message) from None


DESKTOP_SORTER: Callable[[str, bool], dict[str, Any]] = _sort_desktop_windows  # tests replace it

_DESKTOP_SORTS = ("name", "date_modified", "size", "type")
_DESKTOP_SORT_SENTENCES = {
    ("name", False): N_("Sort the desktop icons by name."),
    ("name", True): N_("Sort the desktop icons by name, from Z to A."),
    ("date_modified", False): N_("Sort the desktop icons by date modified, oldest first."),
    ("date_modified", True): N_("Sort the desktop icons by date modified, newest first."),
    ("size", False): N_("Sort the desktop icons by size, smallest first."),
    ("size", True): N_("Sort the desktop icons by size, largest first."),
    ("type", False): N_("Sort the desktop icons by type."),
    ("type", True): N_("Sort the desktop icons by type, from Z to A."),
}
_DESKTOP_SORT_ORDER = {  # (by, descending) -> how the model can say it
    ("name", False): "by name, A to Z", ("name", True): "by name, Z to A",
    ("date_modified", False): "by date modified, oldest first", ("date_modified", True): "by date modified, newest first",
    ("size", False): "by size, smallest first", ("size", True): "by size, largest first",
    ("type", False): "by type, A to Z", ("type", True): "by type, Z to A",
}


def _desktop_sort_choice(args: dict[str, Any]) -> tuple[str, bool]:
    return str(args.get("by") or "name"), bool(args.get("descending", False))


@_skill(
    "files.sort_desktop",
    "Sort the desktop icons by name, date modified, size or type (like right-click > Sort by on the desktop). "
    "Use this instead of clicking the desktop's menu.",
    _obj({
        "by": {"type": "string", "enum": list(_DESKTOP_SORTS), "default": "name"},
        "descending": {"type": "boolean", "default": False,
                       "description": "true for Z to A, newest first or largest first."},
    }, []),
    describe=lambda a: _DESKTOP_SORT_SENTENCES.get(_desktop_sort_choice(a), _DESKTOP_SORT_SENTENCES[("name", False)]),
)
def sort_desktop(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from voxling.win.desktop_view import NOT_IN_ORDER, NOT_MOVED

    by, descending = _desktop_sort_choice(args)
    if by not in _DESKTOP_SORTS:
        raise Refused(N_("The desktop icons can be sorted by name, date modified, size or type."))
    state = DESKTOP_SORTER(by, descending)
    items = int(state.get("items") or 0)
    moved = int(state.get("moved") or 0)
    arranged = bool(state.get("arranged"))
    order = _DESKTOP_SORT_ORDER[(by, descending)]
    data = {"by": by, "descending": descending, "items": items, "moved": moved, "arranged": arranged,
            "already_in_order": bool(state.get("already_in_order")), "compared": int(state.get("compared") or 0),
            "method": state.get("method"), "auto_arrange": bool(state.get("auto_arrange")),
            "align_to_grid": bool(state.get("align_to_grid"))}
    if items == 0:
        return SkillResult(True, "There are no icons on the desktop to sort.", data, verified=True,
                           seen="the desktop has no icons")
    icons = f"{items} desktop icon{'' if items == 1 else 's'}"
    if not arranged:  # the icons' places do not show the order: say so, never "done"
        if moved == 0:
            summary = f"Windows recorded the sort {order}, but none of the {icons} moved, so they are not sorted."
            return SkillResult(False, summary, data, NOT_MOVED)
        summary = (f"{moved} of the {icons} moved, but their places do not show the order {order}, "
                   "so they may not be sorted.")
        return SkillResult(False, summary, data, NOT_IN_ORDER)
    if moved == 0:
        summary = f"Sorted the {icons} {order}; they were already in that order, so none moved."
    else:
        summary = f"Sorted the {icons} {order}; {moved} moved."
    if state.get("method") == "auto_arrange" and not state.get("auto_arrange"):
        summary += " Auto arrange was turned on for a moment to lay them out, then set back to off."
    # ``arranged`` is desktop_view's own read-back: the icons' places, read after the sort, show the order.
    result = SkillResult(True, summary, data, verified=True, seen=f"the {icons} sit in order {order} ({moved} moved)")
    before = state.get("positions_before")
    if moved and isinstance(before, list) and before:
        result.undo = [step("undo.desktop_icons", positions=before, sort=list(state.get("sort_before") or []))]
    return result


# --------------------------------------------------------------------------- the user's rules (Settings > Apps)


def _program_for_file(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    path = _resolve(ctx, args.get("path"))
    from voxling.win.shell import WindowsShell

    return app_rules.programs_of(WindowsShell(warm_index=False), ("path", str(path), path.name))


app_rules.judge_by("files.open", _program_for_file)
app_rules.judge_by("files.reveal", lambda args, ctx: ["explorer"])
