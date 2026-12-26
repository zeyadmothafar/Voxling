"""Where Voxling may look and where it may act.

Two limits the user sets, kept in one ``Access`` object for the whole app run:

* **Sharing one window.** ``share(window)`` narrows what Voxling sees to that
  window (and its own menus and dialogs): every screen picture is masked to
  its visible part (``keep_rects``), the UI Automation tree of any other window
  reads as empty (``sees``), and acting outside it is refused (``judge_*``).
  When the window closes or is minimised no picture goes out at all
  (``SharedWindowGone``). ``unshare()`` widens it back to the whole screen.
  The choice lasts until the user widens it or Voxling closes.
* **Per-app permissions** (Settings > Apps, ``settings.app_permissions``):
  ``allow`` (the default), ``ask`` (confirm before any action in it), ``block``
  (no action in it) and ``hide`` (blocked, and masked out of every picture and
  UI Automation read). Password managers and banking apps start at ``ask``.

``judge_command`` and ``judge_skill`` are the one place every action path
asks: the safety gate calls the first for each acting command line (the act
tool, quick commands, the planner, the screen worker), and the skill runner the
second for each background skill (office.do and every skill that targets an
app's window). A refusal names the setting that caused it.

Pure Python: what is on the screen comes from ``layers``, a callable giving the
visible top-level windows front to back (``voxling.win.shell.WindowsShell.layers``
on Windows, a list in tests).
"""
from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

from .text import N_, fmt, marked
from .types import Rect, Verdict, WindowInfo

ALLOW, ASK, BLOCK, HIDE = "allow", "ask", "block", "hide"
LEVELS: tuple[str, ...] = (ALLOW, ASK, BLOCK, HIDE)

# Password managers and banking apps (executable names, lower case, without ".exe"): "Ask first" until
# the user says otherwise. The password managers match the folders skills/files.py keeps away from.
PASSWORD_MANAGERS: dict[str, str] = {
    "keepass": "KeePass", "keepassxc": "KeePassXC", "1password": "1Password", "bitwarden": "Bitwarden",
    "dashlane": "Dashlane", "lastpass": "LastPass", "nordpass": "NordPass", "enpass": "Enpass",
    "roboform": "RoboForm", "keeper": "Keeper", "keeperpasswordmanager": "Keeper", "protonpass": "Proton Pass",
    "pwsafe": "Password Safe", "passwordsafe": "Password Safe", "stickypassword": "Sticky Password",
    "kaspersky password manager": "Kaspersky Password Manager", "avira password manager": "Avira Password Manager",
    "authy": "Authy", "authy desktop": "Authy",
}
BANKING_APPS: dict[str, str] = {
    "quicken": "Quicken", "qw": "Quicken", "moneydance": "Moneydance", "gnucash": "GnuCash",
    "starmoney": "StarMoney", "banking4": "Banking4", "jameica": "Hibiscus", "msmoney": "Microsoft Money",
    "moneyspire": "Moneyspire", "moneymanagerex": "Money Manager Ex", "homebank": "HomeBank",
    "wiso mein geld": "WISO Mein Geld", "meingeld": "WISO Mein Geld", "mint": "Mint", "ynab": "YNAB",
    "paypal": "PayPal", "revolut": "Revolut", "wise": "Wise", "exodus": "Exodus", "ledger live": "Ledger Live",
    "ledgerlive": "Ledger Live", "electrum": "Electrum",
}
DEFAULT_LEVELS: dict[str, str] = {app: ASK for app in (*PASSWORD_MANAGERS, *BANKING_APPS)}

# Friendly names for common apps; anything else shows its program name with a capital letter.
KNOWN_NAMES: dict[str, str] = {
    "excel": "Excel", "winword": "Word", "powerpnt": "PowerPoint", "outlook": "Outlook", "olk": "Outlook",
    "onenote": "OneNote", "msedge": "Microsoft Edge", "chrome": "Google Chrome", "firefox": "Firefox",
    "brave": "Brave", "opera": "Opera", "explorer": "File Explorer", "notepad": "Notepad", "mspaint": "Paint",
    "teams": "Microsoft Teams", "ms-teams": "Microsoft Teams", "slack": "Slack", "discord": "Discord",
    "whatsapp": "WhatsApp", "telegram": "Telegram", "spotify": "Spotify", "code": "Visual Studio Code",
    "systemsettings": "Settings", "calculatorapp": "Calculator", "calc": "Calculator", "acrobat": "Adobe Acrobat",
    "acrord32": "Adobe Acrobat Reader", "zoom": "Zoom", "thunderbird": "Thunderbird", "vlc": "VLC",
    **PASSWORD_MANAGERS, **BANKING_APPS,
}
# What people call an app -> its program name ("only look at Word" -> winword).
_ALIASES: dict[str, str] = {
    "word": "winword", "microsoft word": "winword", "powerpoint": "powerpnt", "microsoft powerpoint": "powerpnt",
    "microsoft excel": "excel", "edge": "msedge", "microsoft edge": "msedge", "google chrome": "chrome",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer", "paint": "mspaint",
    "teams": "ms-teams", "vs code": "code", "visual studio code": "code", "settings": "systemsettings",
    "calculator": "calculatorapp", "outlook": "outlook",
    # in the other languages Voxling speaks
    "اكسل": "excel", "إكسل": "excel", "الاكسل": "excel", "وورد": "winword", "الوورد": "winword",
    "باوربوينت": "powerpnt", "بوربوينت": "powerpnt", "اوتلوك": "outlook", "كروم": "chrome", "المتصفح": "msedge",
    "explorador de archivos": "explorer", "explorateur de fichiers": "explorer", "verkenner": "explorer",
    "bloc de notas": "notepad", "bloc-notes": "notepad", "kladblok": "notepad",
}
# Office skills' "app" argument -> program name.
_OFFICE_APPS = {"excel": "excel", "word": "winword", "powerpoint": "powerpnt", "outlook": "outlook"}
BROWSERS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "iexplore"})

SETTING = N_("Settings > Apps")  # tr: where the per-app permissions are; used inside sentences


class SharedWindowGone(RuntimeError):
    """The shared window is closed or minimised: no picture of the screen may go out.

    Subclasses ``CaptureError`` where the capture backend is loaded (``voxling.win.scoped``); here it is
    plain so the core stays free of Windows code. ``repeated`` is True when the last grab failed the
    same way (log once per spell)."""

    def __init__(self, message: str, repeated: bool = False, minimised: bool = False) -> None:
        super().__init__(message)
        self.repeated = repeated
        self.minimised = minimised


@dataclass(frozen=True)
class Layer:
    """One visible top-level window, as the z-order lists it (front first). Screen px."""

    hwnd: int
    rect: Rect
    pid: int = 0
    app: str = ""
    title: str = ""
    owner: int = 0  # the window that owns it at the top of the owner chain (0: none)
    popup: bool = False  # a caption-less popup (a menu, a drop-down list, a tooltip)
    own: bool = False  # one of Voxling's windows (already left out of every capture Voxling makes)
    minimised: bool = False


# --------------------------------------------------------------------------- names


def app_key(name: Any) -> str:
    """The program name rules are kept under: "C:\\x\\EXCEL.EXE" -> "excel"."""
    text = str(name or "").strip().strip("\"'").replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    text = text.removesuffix(".exe").strip()
    return " ".join(text.split())[:60]


def display_name(app: str, title: str = "") -> str:
    """How an app is shown to the user: "winword" -> "Word"."""
    key = app_key(app)
    if key in KNOWN_NAMES:
        return KNOWN_NAMES[key]
    # "Book1 - Some App": the part after the last dash is usually the app's own name.
    tail = (title or "").rsplit(" - ", 1)[-1].strip() if " - " in (title or "") else ""
    if tail and 1 < len(tail) <= 40 and tail.casefold().replace(" ", "") == key.replace(" ", ""):
        return tail
    return key[:1].upper() + key[1:] if key else ""


def _words(text: str) -> str:
    return " " + " ".join(re.sub(r"[^\w+.-]+", " ", (text or "").casefold()).split()) + " "


def app_in_text(text: Any, known: Iterable[str] = ()) -> str:
    """The program a short phrase names ("the Excel window", "Microsoft Word", "keepassxc.exe"), or ""."""
    words = _words(str(text or ""))
    key = app_key(text)
    if key in _ALIASES:
        return _ALIASES[key]
    if key and (key in KNOWN_NAMES or key in known):
        return key
    best = ""
    candidates = {**{a: a for a in KNOWN_NAMES}, **{a: a for a in known}, **_ALIASES,
                  **{KNOWN_NAMES[a].casefold(): a for a in KNOWN_NAMES}}
    for phrase, app in candidates.items():
        if phrase and f" {phrase} " in words and len(phrase) > len(best):
            best = phrase
    return candidates.get(best, "") if best else ""


# --------------------------------------------------------------------------- geometry


def clip(rect: Rect, area: Rect) -> Rect | None:
    x, y = max(rect[0], area[0]), max(rect[1], area[1])
    x2, y2 = min(rect[0] + rect[2], area[0] + area[2]), min(rect[1] + rect[3], area[1] + area[3])
    return (x, y, x2 - x, y2 - y) if x2 > x and y2 > y else None


def subtract(rect: Rect, cut: Rect) -> list[Rect]:
    """``rect`` without ``cut``: up to four rectangles."""
    inter = clip(rect, cut)
    if inter is None:
        return [rect]
    x, y, w, h = rect
    ix, iy, iw, ih = inter
    out = []
    if iy > y:
        out.append((x, y, w, iy - y))  # above
    if iy + ih < y + h:
        out.append((x, iy + ih, w, y + h - iy - ih))  # below
    if ix > x:
        out.append((x, iy, ix - x, ih))  # left
    if ix + iw < x + w:
        out.append((ix + iw, iy, x + w - ix - iw, ih))  # right
    return out


def subtract_all(rects: list[Rect], cuts: Iterable[Rect]) -> list[Rect]:
    for cut in cuts:
        rects = [piece for r in rects for piece in subtract(r, cut)]
    return rects


def contains(rects: Iterable[Rect], x: int, y: int) -> bool:
    return any(r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3] for r in rects)


# --------------------------------------------------------------------------- the policy

_WINDOW_VERBS = frozenset({"click", "double", "drag", "scroll", "focus", "type", "press", "hold", "release"})
_POINT_VERBS = frozenset({"click", "double", "drag", "scroll", "focus"})


@dataclass(frozen=True)
class Shared:
    """The window the user shares, as it was when they chose it."""

    hwnd: int
    pid: int
    app: str
    title: str
    name: str  # what the user is shown: "Excel"


class Access:
    """The user's limits on seeing and acting. Thread-safe; one per app run (``current()``)."""

    def __init__(self, settings: Any = None, *, layers: Callable[[], list[Layer]] | None = None,
                 window: Callable[[int], Layer | None] | None = None,
                 opens: Callable[[str], list[str]] | None = None) -> None:
        self.settings = settings
        self._opens = opens  # what "open <target>" names -> the programs that would really open it
        self._layers = layers  # () -> visible top-level windows, front first
        self._window = window  # hwnd -> its Layer (minimised ones too), or None when it is gone
        self._lock = threading.RLock()
        self._shared: Shared | None = None
        self._listeners: list[Callable[[dict], None]] = []
        self._gone_since: float | None = None  # the shared window has been closed or minimised since then
        self._used_listeners: list[Callable[[str, str], None]] = []

    # ---- wiring

    def attach(self, *, layers: Callable[[], list[Layer]] | None = None,
               window: Callable[[int], Layer | None] | None = None,
               opens: Callable[[str], list[str]] | None = None) -> None:
        if opens is not None:
            self._opens = opens
        if layers is not None:
            self._layers = layers
        if window is not None:
            self._window = window

    def subscribe(self, listener: Callable[[dict], None]) -> None:
        """``listener(state())`` after every change of what is shared (any thread)."""
        self._listeners.append(listener)

    def on_used(self, listener: Callable[[str, str], None]) -> None:
        """``listener(app, name)`` the first time Voxling acts in an app it had not listed yet."""
        self._used_listeners.append(listener)

    # ---- sharing

    @property
    def shared(self) -> Shared | None:
        return self._shared

    def state(self) -> dict:
        s = self._shared
        if s is None:
            return {"shared": False}
        return {"shared": True, "hwnd": s.hwnd, "app": s.app, "name": s.name, "title": s.title,
                "gone": self._gone_since is not None}

    def share(self, window: WindowInfo | Layer | None) -> str:
        """Share only this window. Returns "" when done, else why not (a sentence for the user)."""
        if window is None or not getattr(window, "hwnd", 0):
            return N_("There is no window in front to share.")
        if getattr(window, "own", False):
            return N_("That is one of Voxling's own windows. Click the window you want to share first.")
        app = app_key(getattr(window, "app", ""))
        name = display_name(app, getattr(window, "title", ""))
        if self.level(app) == HIDE:
            return fmt('{app} is hidden from Voxling in {setting}, so it cannot be shared.', app=name,
                       setting=marked(SETTING))
        with self._lock:
            self._shared = Shared(int(window.hwnd), int(getattr(window, "pid", 0) or 0), app,
                                  str(getattr(window, "title", "") or ""), name)
            self._gone_since = None
        self._changed()
        return ""

    def unshare(self) -> bool:
        """Share the whole screen again. False when it already was."""
        with self._lock:
            if self._shared is None:
                return False
            self._shared = None
            self._gone_since = None
        self._changed()
        return True

    def _changed(self) -> None:
        state = self.state()
        for listener in list(self._listeners):
            try:
                listener(state)
            except Exception:  # noqa: BLE001 - a listener must never break the caller
                pass

    def shared_layer(self) -> Layer | None:
        """The shared window now (its current place), or None when it is closed or minimised."""
        s = self._shared
        if s is None:
            return None
        layer = None
        if self._window is not None:
            try:
                layer = self._window(s.hwnd)
            except Exception:  # noqa: BLE001
                layer = None
        elif self._layers is not None:
            layer = next((l for l in self._safe_layers() if l.hwnd == s.hwnd), None)
        if layer is not None and layer.pid and s.pid and layer.pid != s.pid:
            layer = None  # the handle was reused by another program
        gone = layer is None or layer.minimised or layer.rect[2] <= 0 or layer.rect[3] <= 0
        with self._lock:
            was = self._gone_since is not None
            if gone and not was:
                self._gone_since = time.monotonic()
            elif not gone and was:
                self._gone_since = None
        if gone != was:
            self._changed()
        return None if gone else layer

    def check_shared(self) -> Layer | None:
        """The shared window, or raises ``SharedWindowGone``; None when nothing is limited to a window."""
        s = self._shared
        if s is None:
            return None
        repeated = self._gone_since is not None
        layer = self.shared_layer()
        if layer is None:
            minimised = False
            if self._window is not None:
                try:
                    raw = self._window(s.hwnd)
                    minimised = raw is not None and raw.minimised
                except Exception:  # noqa: BLE001
                    pass
            if minimised:
                msg = fmt("{app} is minimised, so Voxling is not sending any picture of the screen.", app=s.name)
            else:
                msg = fmt("{app} was closed, so Voxling is not sending any picture of the screen.", app=s.name)
            raise SharedWindowGone(msg, repeated=repeated, minimised=minimised)
        return layer

    def in_scope(self, layer: Layer | WindowInfo | None) -> bool:
        """Is this window part of what is shared (the window itself, its dialogs and menus)?"""
        s = self._shared
        if s is None:
            return True
        if layer is None:
            return False
        hwnd = int(getattr(layer, "hwnd", 0) or 0)
        if hwnd == s.hwnd:
            return True
        owner = int(getattr(layer, "owner", 0) or 0)
        if owner and owner == s.hwnd:
            return True
        pid = int(getattr(layer, "pid", 0) or 0)
        return bool(s.pid and pid == s.pid and getattr(layer, "popup", False))

    # ---- the per-app levels

    def rules(self) -> dict[str, str]:
        raw = getattr(self.settings, "app_permissions", None) or {}
        return {app_key(k): v for k, v in raw.items() if v in LEVELS} if isinstance(raw, dict) else {}

    def level(self, app: Any) -> str:
        key = app_key(app)
        if not key:
            return ALLOW
        rule = self.rules().get(key)
        return rule or DEFAULT_LEVELS.get(key, ALLOW)

    def hidden_apps(self) -> set[str]:
        return {a for a, v in self.rules().items() if v == HIDE}

    def known_apps(self) -> dict[str, str]:
        """Apps to list in Settings > Apps: the ones Voxling has used and the ones with a setting."""
        used = getattr(self.settings, "apps_used", None) or {}
        out = {app_key(k): str(v) for k, v in used.items()} if isinstance(used, dict) else {}
        for app in self.rules():
            out.setdefault(app, display_name(app))
        return out

    def note_used(self, app: Any, title: str = "") -> None:
        """Remember that Voxling acted in ``app`` (Settings > Apps lists it). Not in a private conversation:
        the list is saved with the settings, and would say what the conversation was about."""
        from . import private

        key = app_key(app)
        s = self.settings
        if not key or s is None or private.active():
            return
        used = getattr(s, "apps_used", None)
        if not isinstance(used, dict) or key in used:
            return
        if len(used) >= 200:
            return
        name = display_name(key, title)
        used[key] = name
        for listener in list(self._used_listeners):
            try:
                listener(key, name)
            except Exception:  # noqa: BLE001
                pass

    # ---- what Voxling may see

    def _safe_layers(self) -> list[Layer]:
        if self._layers is None:
            return []
        try:
            return list(self._layers())
        except Exception:  # noqa: BLE001 - no window list: nothing to hide but the shared window's outside
            return []

    def limited(self) -> bool:
        """Is anything masked at all? (Cheap: no window list is read.)"""
        return self._shared is not None or bool(self.hidden_apps())

    def keep_rects(self, area: Rect) -> list[Rect] | None:
        """The parts of ``area`` (screen px) a picture may show; None when all of it may.

        Sharing one window: its visible part, with its own menus and dialogs, minus every other window
        in front of it. Hidden apps: their windows are cut out wherever they are. Raises
        ``SharedWindowGone`` while the shared window is closed or minimised."""
        hidden = self.hidden_apps()
        shared = self.check_shared()
        if shared is None and not hidden:
            return None
        layers = self._safe_layers()
        if shared is None:
            keep = [area]
        else:
            keep = []
            cover: list[Rect] = []
            if not any(l.hwnd == shared.hwnd for l in layers):
                layers = layers + [shared]  # a window list without it: still show the window itself
            for layer in layers:
                if layer.own or layer.minimised:
                    continue  # Voxling's own windows are left out of every capture Voxling makes already
                if self.in_scope(layer):
                    piece = clip(layer.rect, area)
                    if piece is not None:
                        keep.extend(subtract_all([piece], cover))
                    if layer.hwnd == shared.hwnd:
                        break  # everything further back is behind the shared window
                else:
                    cover.append(layer.rect)
        if hidden:
            keep = subtract_all(keep, [l.rect for l in layers if app_key(l.app) in hidden and not l.own])
        return [r for r in keep if r[2] > 0 and r[3] > 0]

    def sees(self, window: Layer | WindowInfo | None) -> bool:
        """May Voxling read this window's UI Automation tree?"""
        if window is None:
            return self._shared is None
        if self.level(getattr(window, "app", "")) == HIDE:
            return False
        return self.in_scope(window)

    # ---- what Voxling may do: the one check every action path makes

    def _app_verdict(self, app: str, title: str = "") -> Verdict | None:
        key = app_key(app)
        if not key:
            return None
        level = self.level(key)
        name = display_name(key, title)
        if level in (BLOCK, HIDE):
            return Verdict("deny", fmt('{app} is set to "Blocked" in {setting}, so Voxling does not act in it.',
                                       app=name, setting=marked(SETTING)), "app")
        if level == ASK:
            return Verdict("confirm", fmt('{app} is set to "Ask first" in {setting}.', app=name, setting=marked(SETTING)),
                           "app")
        return None

    def refusal(self, app: Any, title: str = "") -> str:
        """Why a skill may not act in ``app``'s window right now ("" when it may): the app is blocked or hidden, or it
        asks first and is not one of the apps this call was judged for (another window came to the front)."""
        verdict = self._app_verdict(str(app or ""), title)
        if verdict is None:
            return ""
        known = _judged.get()
        if verdict.decision == "confirm" and (known is None or app_key(app) in known):
            return ""
        return verdict.reason

    def usable(self, window: Any) -> bool:
        """May a skill read and use this window (a browser's, say) without asking anything more?"""
        return self.sees(window) and not self.refusal(getattr(window, "app", ""))

    def _outside(self) -> Verdict:
        s = self._shared
        name = s.name if s is not None else ""
        return Verdict("deny", fmt("Voxling is sharing only {app}, so it does not click or type outside it. "
                                   "Say \"share the whole screen\" to widen it.", app=name), "share")

    def _gone_verdict(self) -> Verdict:
        s = self._shared
        return Verdict("deny", fmt("{app} is closed or minimised, and Voxling is sharing only that window, so it "
                                   "does not act. Open it again, or share the whole screen.",
                                   app=s.name if s else ""), "share")

    def judge_command(self, verb: str, *, window: WindowInfo | None = None, point: tuple[int, int] | None = None,
                      target: WindowInfo | None = None, text: str = "") -> Verdict | None:
        """The verdict for one acting command line, or None when these limits have nothing to say.

        ``window`` is where the keyboard goes (the window in front), ``point`` the screen point a pointer
        verb lands on and ``target`` the window under that point; ``text`` the target of ``open``."""
        if verb == "open":
            return self._judge_open(text)
        if verb not in _WINDOW_VERBS:
            return None
        shared = self._shared
        lands = target if (point is not None and target is not None) else window
        if shared is not None:
            try:
                layer = self.check_shared()
            except SharedWindowGone:
                return self._gone_verdict()
            if point is not None and verb in _POINT_VERBS | {"hold", "release"}:
                try:
                    keep = self.keep_rects(layer.rect if layer else (0, 0, 0, 0))
                except SharedWindowGone:
                    return self._gone_verdict()
                if keep is not None and not contains(keep, int(point[0]), int(point[1])):
                    return self._outside()
            if lands is not None and not self.in_scope(lands):
                return self._outside()
        if lands is None:
            return None
        verdict = self._app_verdict(getattr(lands, "app", ""), getattr(lands, "title", ""))
        if verdict is None or verdict.decision != "deny":
            self.note_used(getattr(lands, "app", ""), getattr(lands, "title", ""))
        return verdict

    def _judge_open(self, target: str) -> Verdict | None:
        shared = self._shared
        app = app_in_text(target, self.known_apps())
        real: list[str] = []
        if self._opens is not None:
            try:
                real = [a for a in map(app_key, self._opens(target)) if a]
            except Exception:  # noqa: BLE001 - the words are judged instead
                real = []
        if shared is not None and (app != shared.app or (real and shared.app not in real)):
            return Verdict("deny", fmt("Voxling is sharing only {app}, so it does not open other things. "
                                       "Say \"share the whole screen\" to widen it.", app=shared.name), "share")
        verdicts = [v for v in map(self._app_verdict, real or [app]) if v is not None]
        return next((v for v in verdicts if v.decision == "deny"), verdicts[0] if verdicts else None)

    def judge_skill(self, name: str, args: Any) -> Verdict | None:
        """The verdict for one background skill call (``office.do``, ``apps.close``, ...), or None."""
        args = args if isinstance(args, dict) else {}
        kind, apps = skill_targets(name, args, self.known_apps())
        # The programs found for this call (``skills.app_rules``) count, not the words it was given.
        found = args.get(PROGRAMS)
        real = [a for a in map(app_key, found) if a] if isinstance(found, Programs) else []
        shared = self._shared
        if shared is not None and kind != "none":
            if kind == "screen" or not apps or any(a != shared.app for a in (*apps, *real)):
                return Verdict("deny", fmt("Voxling is sharing only {app}, so it does not work in other windows. "
                                           "Say \"share the whole screen\" to widen it.", app=shared.name), "share")
        worst: Verdict | None = None
        for app in real or apps:
            verdict = self._app_verdict(app)
            if verdict is None:
                self.note_used(app)
                continue
            if verdict.decision == "deny":
                return verdict
            self.note_used(app)
            worst = worst or verdict
        return worst


# --------------------------------------------------------------------------- skills -> apps

PROGRAMS = "_programs"  # in a skill call's prepared arguments: the programs it will really work in


class Programs(tuple):
    """What ``PROGRAMS`` holds: a type of its own, so a model's argument of that name counts for nothing."""


_judged: ContextVar[frozenset[str] | None] = ContextVar("voxling_apps_judged", default=None)


@contextmanager
def judged(programs: Iterable[str] | None) -> Iterator[None]:
    """While a skill runs: the programs its call was judged for (None: it was judged by its words only)."""
    token = _judged.set(None if programs is None else frozenset(map(app_key, programs)))
    try:
        yield
    finally:
        _judged.reset(token)


# Skills whose work happens in some window Voxling cannot name (a file opened with its default app, a
# browser page, the desktop): refused while one window is shared.
_SCREEN_SKILLS = frozenset({
    "apps.show_desktop", "apps.snap_side_by_side", "files.open", "files.reveal", "web.open", "web.email",
    "web.calendar", "web.search", "web.video_summary", "web.video_time", "web.mail_draft", "web.mail_attach",
    "web.mail_read", "system.open_settings",
    "clipboard.screenshot", "apps.front", "apps.list",
})


# Whole-job skills (``skills.chains``): they act only through their steps, each a skill call judged on its own,
# so the chain itself has no window ("Ask first" asks once per step, as for the single skills, not once more).
_CHAIN_SKILLS = frozenset({"files.find_and_read", "office.excel_to_word", "web.mail_with_files"})


def skill_targets(name: str, args: dict, known: Iterable[str] = ()) -> tuple[str, list[str]]:
    """(kind, apps) for a skill call. kind: "app" (acts in these apps' windows), "screen" (acts in or
    shows some other window) or "none" (no window: files, settings, media, connections)."""
    name = str(name or "")
    if name in _CHAIN_SKILLS or name == "apps.install":  # installing (winget) acts in no window
        return "none", []
    group, _, op = name.partition(".")
    apps: list[str] = []

    def add(value: Any) -> None:
        app = app_in_text(value, known)
        if app and app not in apps:
            apps.append(app)

    if group == "office":
        if op.startswith("excel"):
            apps.append("excel")
        elif op.startswith("word"):
            apps.append("winword")
        elif op.startswith("ppt"):
            apps.append("powerpnt")
        elif op.startswith("outlook"):
            apps.append("outlook")
        elif op == "calendar_event" and isinstance(args.get("_plan"), dict) and args["_plan"].get("exe"):
            apps.append(app_key(args["_plan"]["exe"]))  # deleting or changing: the window the event was found in
        elif op == "calendar_check" and args.get("app") in (None, "", "auto", "teams"):
            apps.append("ms-teams")  # it reads that window; another calendar is judged again when it is found
        else:
            app = _OFFICE_APPS.get(str(args.get("app", "")).casefold(), "")
            if app:
                apps.append(app)
        return ("app" if apps else "screen"), apps
    if group == "apps":
        for key in ("target", "name", "app", "left", "right"):
            if args.get(key):
                add(args[key])
        if name in _SCREEN_SKILLS:
            return "screen", apps
        if name == "apps.open_file_with" and not apps:
            return "screen", apps
        return ("app" if apps else "screen"), apps
    if name in ("draw.picture", "images.generate") and args.get("open_in"):
        add(args["open_in"])
        return ("app" if apps else "screen"), apps
    if name in _SCREEN_SKILLS or name.startswith("web."):
        return "screen", apps
    return "none", apps


# --------------------------------------------------------------------------- sharing by voice or text

_SHARE_ONLY = {
    "en": r"(?:only|just)\s+(?:look\s+at|see|watch|share|use)\s+(?P<a>.+)|share\s+only\s+(?P<b>.+)"
          r"|look\s+only\s+at\s+(?P<c>.+)",
    "ar": r"(?:انظر|شوف|ركز|اقتصر)\s+(?:فقط|بس)\s+(?:على|الى|إلى)\s+(?P<a>.+)|(?:شارك|اعرض)\s+(?:فقط|بس)\s+(?P<b>.+)",
    "es": r"(?:mira|ve|comparte)\s+solo\s+(?:a\s+|en\s+)?(?P<a>.+)|solo\s+(?:mira|comparte)\s+(?P<b>.+)",
    "fr": r"(?:regarde|partage)\s+(?:seulement|uniquement)\s+(?P<a>.+)|ne\s+regarde\s+que\s+(?P<b>.+)",
    "nl": r"(?:kijk|deel)\s+alleen\s+(?:naar\s+)?(?P<a>.+)|alleen\s+(?:naar\s+)?(?P<b>.+?)\s+kijken",
}
_SHARE_ALL = {
    "en": r"(?:share|look\s+at|see)\s+(?:the\s+)?(?:whole|entire|full)\s+screen(?:\s+again)?"
          r"|(?:stop\s+sharing\s+only|share\s+everything|look\s+at\s+everything)(?:\s+again)?",
    "ar": r"(?:شارك|انظر\s+إلى|انظر\s+الى|شوف)\s+(?:الشاشة\s+كلها|كل\s+الشاشة|الشاشة\s+كاملة)",
    "es": r"(?:comparte|mira)\s+(?:toda\s+la\s+pantalla|la\s+pantalla\s+completa|todo)",
    "fr": r"(?:partage|regarde)\s+(?:tout\s+l'?\s*[ée]cran|l'?\s*[ée]cran\s+entier|tout)",
    "nl": r"(?:deel|kijk\s+naar)\s+(?:het\s+)?(?:hele|volledige)\s+scherm|(?:deel|kijk\s+naar)\s+alles",
}
_THIS_WINDOW = re.compile(r"^(?:this|the|that)?\s*(?:window|app|one)?\s*(?:in\s+front)?$|^(?:هذه|هذا)?\s*(?:النافذة)?$"
                          r"|^(?:esta|cette|deze|dit)\s*(?:ventana|fenêtre|fenetre|venster)?$", re.I)
_TRAIL = re.compile(r"[\s.!?؟]+$")
MAX_NAME_WORDS = 5
_MORE = re.compile(r"(?:^|\s)(?:and|then|y|luego|et|puis|en|dan|und|ثم|و)(?:\s|$)|[,;:]")
_LEAD = re.compile(r"^(?:please|could you|can you|(?:voxling|vayke),?|من فضلك|por favor|s'il te plaît|alsjeblieft)\s+", re.I)


def match_share(text: str) -> tuple[str, str] | None:
    """("window", who) for "only look at Excel" ("" = the window in front), ("screen", "") for "share the
    whole screen again", None for anything else. The whole request has to be the command."""
    t = _TRAIL.sub("", " ".join(str(text or "").split()))
    t = _LEAD.sub("", t)
    t = _TRAIL.sub("", t).strip()
    if not t or len(t) > 80:
        return None
    low = t.casefold()
    for pattern in _SHARE_ALL.values():
        if re.fullmatch(pattern, low):
            return "screen", ""
    for pattern in _SHARE_ONLY.values():
        m = re.fullmatch(pattern, low)
        if m:
            who = next((g for g in m.groups() if g), "").strip()
            who = re.sub(r"^(?:the|el|la|le|l'|de|het)\s+", "", who).strip()
            if len(who.split()) > MAX_NAME_WORDS or _MORE.search(who):
                return None  # "only look at Excel and make a chart": a request for the model, not a setting
            if _THIS_WINDOW.fullmatch(who):
                return "window", ""
            return "window", who
    return None


def pick_window(who: str, layers: list[Layer], known: Iterable[str] = ()) -> Layer | None:
    """The visible window a phrase names ("Excel", "the budget spreadsheet"): by app first, then title."""
    want = app_in_text(who, known)
    candidates = [l for l in layers if not l.own and not l.minimised and not l.popup and l.rect[2] > 0]
    if want:
        hit = next((l for l in candidates if app_key(l.app) == want), None)
        if hit is not None:
            return hit
    phrase = " ".join(who.casefold().split())
    if not phrase:
        return None
    for l in candidates:
        if phrase in l.title.casefold() or phrase == app_key(l.app):
            return l
    return None


# --------------------------------------------------------------------------- the app run's Access

_current: Access | None = None


def current() -> Access | None:
    """The app run's ``Access`` (None in tests and tools that never installed one)."""
    return _current


def usable(windows: Iterable[Any]) -> list[Any]:
    """The windows a skill may read and use: none of an app that is blocked, hidden, or still to be asked about."""
    a = _current
    return [w for w in windows if a is None or a.usable(w)]


def install(access: Access | None) -> None:
    global _current
    _current = access


def with_level(rules: dict[str, str], app: str, level: str) -> dict[str, str]:
    """A copy of ``rules`` with ``app`` at ``level`` (the default level is not stored)."""
    out = dict(rules)
    key = app_key(app)
    if level == DEFAULT_LEVELS.get(key, ALLOW):
        out.pop(key, None)
    else:
        out[key] = level
    return out


__all__ = [
    "ALLOW", "ASK", "BLOCK", "HIDE", "LEVELS", "DEFAULT_LEVELS", "PASSWORD_MANAGERS", "BANKING_APPS", "Access",
    "Layer", "Shared", "SharedWindowGone", "app_key", "display_name", "app_in_text", "match_share", "pick_window",
    "skill_targets", "current", "install", "with_level", "PROGRAMS", "Programs", "judged", "usable",
]
