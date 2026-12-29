"""The apps that are installed on this Mac, and which one a name means.

A name comes from the user or from a model. It is only ever compared with the names of the app bundles found in the folders
where a Mac keeps its apps. What opens is the bundle that was found: no part of the name becomes a path or a command.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
import plistlib
import re
import time
import unicodedata

from ..core.text import fmt
from . import actions
from .actions import MacAction, MacActionError, one_line

LOOK_S = 5.0  # the folders are read again after this: words that are being typed ask at every letter
MAX_NAME = 80
_UNSAFE = re.compile(r"""[/\\:;|$`<>"*?~{}\[\]=%#^@]|&&|\.\.|^[-.]|\$\(""")
_MAKERS = frozenset({"apple", "microsoft", "google", "adobe", "mozilla"})
_SMALL = frozenset({"the", "app", "application", "for", "mac", "macos", "desktop", "us", "com"})
_OPEN = re.compile(r"(?:open(?:\s+the)?|ouvre|ouvrir|abre|abrir|افتح|إفتح)\s+(.+?)[.!?؟]*", re.I)
_LISTED = {**{bundle_id: action for action, (bundle_id, _path) in actions._SYSTEM_APPS.items()},
           **{bundle_id: action for action, bundle_id in actions._REGISTERED_APPS.items()}}
# An app that is only a script around somebody's commands (Script Editor, Automator) runs them when it opens. An installer or a
# remover may begin its work, and Apple's Migration Assistant closes every other app.
_SCRIPTS = ("Contents/document.wflow", "Contents/Resources/Scripts/main.scpt", "Contents/Resources/Scripts/main.scptd",
            "Contents/Resources/Scripts/main.js", "Contents/Resources/script")
_CHANGES = re.compile(r"\b(?:un|de|re)?install(?:er)?\b|\bremover?\b", re.I)
_WORKS_AT_ONCE = frozenset({"com.apple.MigrateAssistant"})
APPS = {action.value: action for action in _LISTED.values()}


@dataclass(frozen=True)
class InstalledApp:
    """One app bundle that was found on this Mac."""

    value: str  # its name in the folder, as Finder shows it
    path: str
    bundle_id: str
    names: tuple[str, ...] = field(default=(), compare=False)  # what the bundle calls itself
    acts: bool = field(default=False, compare=False)  # it may do something as soon as it opens: the user is asked first

    uses_automation = False

    @property
    def title(self) -> str:
        return fmt("Open {name}", name=self.value)


class NotInstalled(MacActionError):
    pass


# --------------------------------------------------------------------------- what is installed


def _roots() -> tuple[Path, ...]:
    """The first one wins when two folders hold an app of the same name, so nothing can take the place of the Mac's own."""
    return Path("/System/Applications"), Path("/Applications"), Path.home() / "Applications"


@lru_cache(maxsize=2000)
def _read(path: str, _changed: int) -> InstalledApp | None:
    bundle = Path(path)
    for place in ("Contents/Info.plist", "WrappedBundle/Info.plist"):  # the second: an iPhone or iPad app
        try:
            info = plistlib.loads((bundle / place).read_bytes())
        except Exception:
            continue
        bundle_id = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
        if not isinstance(bundle_id, str) or not bundle_id or not info.get("CFBundleExecutable"):
            return None
        names = tuple(name for key in ("CFBundleDisplayName", "CFBundleName")
                      if isinstance(name := info.get(key), str) and name.strip())
        return InstalledApp(bundle.stem, path, bundle_id, names, _acts(bundle, info, names))
    return None


def _acts(bundle: Path, info: dict, names: tuple[str, ...]) -> bool:
    """Whether opening it can be more than a window: seen from the bundle, so an app that hides it is not found out."""
    program = str(info["CFBundleExecutable"])
    if program.casefold().endswith(("applet", "droplet", "application stub")) or info["CFBundleIdentifier"] in _WORKS_AT_ONCE:
        return True
    if any(_CHANGES.search(name) for name in (bundle.stem, *names)) or any((bundle / part).exists() for part in _SCRIPTS):
        return True
    try:
        with open(bundle / "Contents" / "MacOS" / Path(program).name, "rb") as file:
            return file.read(2) == b"#!"
    except OSError:
        return False


def _look(path: Path, read=_read) -> InstalledApp | None:
    if len(path.stem) > MAX_NAME or any(unicodedata.category(c).startswith("C") for c in path.stem):
        return None  # a name that can't be shown as it is
    try:
        return read(str(path), path.stat().st_mtime_ns) if path.is_dir() else None
    except OSError:
        return None


def _entries(folder: Path) -> list[Path]:
    try:
        return sorted((each for each in folder.iterdir() if not each.name.startswith(".")), key=lambda each: each.name)
    except OSError:
        return []


_seen: tuple[float, tuple, tuple[InstalledApp, ...]] | None = None


def installed() -> tuple[InstalledApp, ...]:
    """The apps in the Mac's app folders and one folder deeper, such as Utilities."""
    global _seen
    roots, now = _roots(), time.monotonic()
    if _seen is not None and _seen[1] == roots and now - _seen[0] < LOOK_S:
        return _seen[2]
    found = []
    for root in roots:
        entries = _entries(root)
        inner = [each for each in entries if each.suffix != ".app" and not each.is_symlink() and each.is_dir()]
        for path in [*entries, *(each for folder in inner for each in _entries(folder))]:
            if path.suffix == ".app" and (app := _look(path)) is not None:
                found.append(app)
    _seen = now, roots, tuple(found)
    return _seen[2]


# --------------------------------------------------------------------------- which one a name means


def _tokens(name: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", name).casefold() if not unicodedata.combining(c))
    return "".join(c if c.isalnum() or c == "+" else " " for c in plain).split()


def _key(name: str) -> str:
    return "".join(_tokens(name))


def _loosely(asked: str, app: InstalledApp) -> bool:
    """ "Word" is Microsoft Word, "Apple TV" is TV and "Photoshop" is Adobe Photoshop 2026. A maker the user named has to be
    the app's: "Google Calendar" is not Apple's Calendar."""
    wanted = _tokens(asked)
    core = [word for word in wanted if word not in _SMALL and word not in _MAKERS]
    for name in (app.value, *app.names):
        has = _tokens(name)
        if any(word in _MAKERS and word not in has and word not in app.bundle_id.casefold().split(".") for word in wanted):
            continue
        rest = [word for word in has if word not in _SMALL and word not in _MAKERS]
        if core and "".join(core) in ("".join(rest), "".join(word for word in rest if not word.isdigit())):
            return True
    return False


def _one(found: list[InstalledApp]) -> InstalledApp | None:
    """The only app among these, or None. Several of one name are the same app to the user: the first folder wins."""
    if len({app.value.casefold() for app in found}) > 1:
        names = ", ".join(dict.fromkeys(app.value for app in found[:6]))
        raise MacActionError(f"Several installed apps match: {names}. Ask the user which one they mean, then call this tool "
                             "again with that name.")
    return found[0] if found else None


def _similar(asked: str, apps: tuple[InstalledApp, ...]) -> list[str]:
    words, key = set(_tokens(asked)) - _SMALL - _MAKERS, _key(asked)
    close = []
    for app in apps:
        has = set(_tokens(app.value)) - _SMALL - _MAKERS
        if words & has or SequenceMatcher(None, key, _key(app.value)).ratio() >= .75:
            close.append(app.value)
    return list(dict.fromkeys(close))[:5]


def _checked(name: str) -> str:
    name = " ".join(name.split()).removesuffix(".app")
    if not name or len(name) > MAX_NAME or _UNSAFE.search(name) or any(unicodedata.category(c).startswith("C") for c in name):
        raise MacActionError("app must be only the name of an app, not a path, an address or a command. Nothing was opened.")
    return name


def find(name: str) -> MacAction | InstalledApp:
    """The app that ``name`` means. Raises the reason for the model when there is none, or more than one."""
    name = _checked(name)
    folded, key = name.casefold(), _key(name)
    for known, action in APPS.items():
        if folded == known.casefold():
            return action
    apps = installed()
    for matches in (
        lambda app: app.value.casefold() == folded,
        lambda app: key and _key(app.value) == key,
        lambda app: key and any(_key(each) == key for each in app.names),
    ):
        if (app := _one([each for each in apps if matches(each)])) is not None:
            return _LISTED.get(app.bundle_id, app)
    action = actions._TARGETS.get(folded.translate(actions._ARABIC_MARKS))
    if action in _LISTED.values():
        return action
    if (app := _one([each for each in apps if _loosely(name, each)])) is not None:
        return _LISTED.get(app.bundle_id, app)
    close = _similar(name, apps)
    raise NotInstalled("No app with that name is installed on this Mac. Nothing was opened." + (
        f" Installed apps with a similar name: {', '.join(close)}. Ask the user whether they mean one of them." if close else ""))


def match_app(text: str) -> MacAction | InstalledApp | None:
    """The app in a typed "open ...", when one installed app is clearly meant. Everything else is the assistant's."""
    found = _OPEN.fullmatch(one_line(text))
    if found is None:
        return None
    try:
        return find(found[1])
    except MacActionError:
        return None


# --------------------------------------------------------------------------- opening it


def open_installed(app: InstalledApp) -> str:
    """Open the bundle that was found, if it still is the same app."""
    now = _look(Path(app.path), _read.__wrapped__)  # from the bundle itself, not from what was read before
    if now is None or now.bundle_id != app.bundle_id:
        raise MacActionError(fmt("{name} is unavailable on this Mac.", name=app.value))
    try:
        from AppKit import NSWorkspace
        from Foundation import NSURL

        taken = NSWorkspace.sharedWorkspace().openURL_(NSURL.fileURLWithPath_(app.path))
    except ImportError:
        raise MacActionError("Install PyObjC AppKit to use Mac actions.") from None
    except Exception:
        taken = False
    if not taken:
        raise MacActionError(fmt("Could not open {name}.", name=app.value))
    return fmt("macOS accepted the request to open {name}.", name=app.value)
