"""What every picture of the Mac's screen has painted over before anything else gets it.

``MacCapture._snapshot`` is the only place in the Mac app that takes a picture of the screen, and it takes it through
``ScreenMask.around``. A new caller gets a painted picture without knowing about it. The words that name a secret
field, the lists of password managers and banking apps, the rule for bank and password sites and the painting itself
are the ones Windows uses (``core.secret_fields``, ``core.access``, ``skills.app_rules``, ``core.paint``).

Painted over
------------
* whole windows of password managers, banking and wallet apps, and of macOS's own password prompts, in front or
  behind, as far as other windows leave them visible;
* password fields, and text fields whose name, help, placeholder or identifier says password, PIN, code, card number
  or key, in every window that shows;
* the page of a bank, payment or password site, in a browser that tells Accessibility its address.

When the Mac cannot tell
------------------------
* Without the Accessibility permission nothing can be checked: **no picture is taken** (``MaskError``).
* A window that could not be read whole is painted over whole: the app did not answer, there was no time left, it tells
  Accessibility nothing about what is in it, or a browser's page is not there yet. When such a window covers the whole
  screen there is no picture, and the reason names the app.
* Firefox and the browsers made from it are painted over whole: on GitHub's Macs (tests/test_mac_real_screen.py) they
  told Accessibility wrong places for a while and left fields out.
* The windows are read before and after the picture. When something moved in between, the picture is taken again; when
  it still moves, the windows that changed are painted over whole.

What it cannot see: a secret in ordinary text, in an image or in a menu, and a field that does not say what it is.

Everything is in the desktop's logical points, as ``Frame.region`` is on a Mac, so a Retina screen and a second one
need no arithmetic here. Nothing a field holds is ever asked for.
"""
from __future__ import annotations

import glob
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ..core.access import BANKING_APPS, PASSWORD_MANAGERS, app_key, clip, subtract
from ..core.secret_fields import looks_secret
from ..core.text import N_, fmt
from ..core.types import Rect

READ_S = 1.0  # one look at all the windows; what is not read by then is painted over
AGAIN_S = 1.6  # a picture is taken again only when it started less than this ago (the caller waits 3 s)
FRESH_S = 1.5  # the look after one picture serves as the look before the next one for this long
_AX_TIMEOUT = 0.25
_MAX_NODES = 6000
_PAGE = 256
_CORNER = 26  # a window's corners are round: what is behind them shows
_MAX_PIECES = 96
_WARM_PAUSES = (0.1, 0.15, 0.25)  # a browser builds its page for Accessibility once somebody asks
_SETTLE_S = 0.1  # browsers tell Accessibility a little late where a field has scrolled to
_FIRST_PAGE_S = 0.25  # a browser asked for the first time tells about a frame in its page after the page itself
_PAGE_SIZE = (200, 100)  # a page smaller than this may be empty
_ALL_OF_IT = 0.9  # a window that hides this much of the screen and cannot be checked: no picture at all

PERMISSION = N_("Allow Voxling under Privacy & Security > Accessibility. It needs this to cover password fields before "
                "it takes a picture of the screen.")
PRIVATE_WINDOW = N_("This window belongs to a password manager or a banking app, so Voxling takes no picture of it.")
UNREAD_WINDOW = N_("Voxling could not check this window for password fields, so it takes no picture of it. "
                   "Try again or choose another window.")
UNREAD_SCREEN = N_("Voxling could not check the window of {app} for password fields. It covers the screen, so there is no "
                   "picture of the screen.")
_NO_LIST = N_("macOS could not list windows on the screen.")
#: for a model that gets such a picture
HIDDEN_NOTE = ("Voxling covers password fields, password managers, banking apps and windows it cannot check with plain "
               "dark grey. If the user asks about such an area, say that Voxling hides it on purpose.")

# Beside the lists of core.access: apps there are only on a Mac, by the name of the app file, the program or the window's
# owner, and the ones Apple names in the Mac's own language, by their identifier.
_MAC_PRIVATE = frozenset({
    "passwords", "keychain access", "strongbox", "macpass", "secrets", "keeper password manager", "elpass", "buttercup",
    "keeweb", "minimalist", "padloc", "passbolt", "proton pass", "nord pass",
    "quicken classic", "banktivity", "moneymoney", "moneywiz", "trezor suite", "ledger wallet", "bitcoin-qt",
    "bitcoin core", "sparrow", "wasabi wallet", "coinbase wallet", "binance", "metamask", "banking 4",
})
_PRIVATE_IDS = ("com.apple.passwords", "com.apple.keychainaccess", "com.1password.", "com.agilebits.onepassword",
                "com.bitwarden.", "com.dashlane.", "com.lastpass.", "org.keepassxc.")
# macOS's own questions for a password, a fingerprint or a code, and the lock screen.
_PROMPTS = frozenset({"securityagent", "loginwindow", "coreautha", "authenticationservicesagent", "akauthkituiservice",
                      "localauthenticationremoteservice", "autofillpanelservice"})
_PROMPT_IDS = ("com.apple.securityagent", "com.apple.loginwindow", "com.apple.localauthentication",
               "com.apple.authenticationservicescore", "com.apple.authkituiservice", "com.apple.safari.autofill")
# The Dock, the menu bar and the like: they lie over the whole screen and hold no field.
_SYSTEM_IDS = frozenset({"com.apple.dock", "com.apple.controlcenter", "com.apple.notificationcenterui",
                         "com.apple.systemuiserver", "com.apple.wallpaper.agent"})
_STAGE_ID = "com.apple.windowmanager"  # Stage Manager: its strip shows small pictures of other windows
_SETTINGS_ID = "com.apple.systempreferences"  # its Passwords page, before macOS had an app for it
_BROWSERS = frozenset({"safari", "safari technology preview", "google chrome", "google chrome canary", "chromium",
                       "microsoft edge", "brave browser", "opera", "vivaldi", "arc", "dia", "orion", "duckduckgo"})
# Any other browser, and an app that is a web page, is known by its files: the program that draws its pages.
_WEB_FILES = ("Contents/Frameworks/*Helper (Renderer).app", "Contents/Frameworks/*.framework/Versions/*/Helpers/*(Renderer).app",
              "Contents/Frameworks/Electron Framework.framework", "Contents/Frameworks/Chromium Embedded Framework.framework")
_FIREFOX_FILE = "Contents/MacOS/XUL"  # Firefox and everything made from it
_FIREFOX = frozenset({"firefox", "firefox developer edition", "firefox nightly", "zen", "zen browser", "tor browser",
                      "librewolf", "waterfox"})
_START_PAGE = "StartPageCollectionView"  # what Safari shows in place of a page; the name of a part of Safari itself
_WEB_APP = "app_mode_loader"  # a site that Chrome or Edge installed as an app
# Pages with no site of their own: a password manager in a browser's button or tab, and the browser's own passwords.
_VAULT_EXTENSIONS = frozenset({
    "nngceckbapebfimnlniiiahkandclblb", "jbkfoedolllekgbhcbcoahefnbanhhlh",  # Bitwarden
    "aeblfdkhhhdcdjpifhhbdiojplfjncoa", "dppgmdbiimibapkepcbdbmkaabgiofem",  # 1Password
    "hdokiejnpimakedhajhdlcegeplioahd", "bbcinlkgjjkejfdpemiealijmmooekmp",  # LastPass
    "fdjamakpfbbddfjaooikfcpapjohcfmg", "oboonakemofpalcgghocfoadofidjkkk",  # Dashlane, KeePassXC
    "eiaeiblijfjekdanodkjadfinkhbfgcd", "ghmbeldphafepmbegfdlkpapadhbakde",  # NordPass, Proton Pass
    "bfogiafebfohielmmehodmfbbebbbpei", "kmcfomidfpdkfieipokbalgegidffkal",  # Keeper, Enpass
    "pnlccmojcmeohlpggmfnbbiapkmbliob",  # RoboForm
})
_OWN_VAULT_PAGE = re.compile(r"password|wallet|logins|payment|autofill", re.IGNORECASE)
# A terminal's background may be see-through, which macOS does not say: what is behind it can show.
_SEE_THROUGH = frozenset({"terminal", "iterm", "iterm2", "ghostty", "kitty", "alacritty", "wezterm", "wezterm-gui", "warp",
                          "hyper", "tabby", "rio"})
_MENU_LAYERS = frozenset({101, 200})  # an open menu, a tooltip: no field in them, unless an app puts a window there
_STATUS_LAYERS = frozenset({24, 25})  # the menu bar and its icons...
_STATUS_HEIGHT = 44  # ...when they are no taller than this (a panel that hangs from an icon is)

_SECURE = frozenset({"AXSecureTextField", "AXPasswordField"})
_FIELDS = frozenset({"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"})
_LEAVES = frozenset({"AXStaticText", "AXImage", "AXButton", "AXCheckBox", "AXRadioButton", "AXScrollBar", "AXSplitter",
                     "AXValueIndicator", "AXListMarker", "AXTextField", "AXTextArea", "AXSearchField", "AXProgressIndicator",
                     "AXBusyIndicator", "AXColumn"})  # (a table's columns hold the cells its rows hold)
_BLANK_ROLES = frozenset({"AXGroup", "AXUnknown", "AXSplitGroup", "AXScrollArea", "AXLayoutArea", "AXScrollBar"})
_TITLE_BUTTONS = frozenset({"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"})
_PAGE_DIALOGS = frozenset({"AXApplicationDialog", "AXApplicationAlertDialog"})
_ROWS = frozenset({"AXTable", "AXOutline", "AXBrowser", "AXList"})
_ON_TOP = frozenset({"AXSheet", "AXPopover", "AXDrawer", "AXDialog", "AXWindow", "AXSystemDialog"})
_NOTHING_THERE = frozenset({-25205, -25208, -25212})  # not supported, not implemented, no value: an answer, not a failure
_GONE = -25202  # the control is no longer there: the window changed while it was read
_PAST_THE_END = -25201  # also what an empty list answers


class MaskError(RuntimeError):
    """What has to be painted over is not known, so there must be no picture."""


class _Unread(Exception):
    """The app did not say everything, or there was no time to ask."""


class _Changed(_Unread):
    """What was being read went away."""


@dataclass(frozen=True)
class Window:
    """One window on the screen, as macOS lists them (front first), in logical points."""

    number: int
    pid: int
    layer: int
    rect: Rect
    owner: str = ""
    title: str = ""
    solid: bool = True


@dataclass(frozen=True)
class Look:
    """What had to be painted over at one moment. ``windows``: (number, place, secret places, painted whole)."""

    paint: tuple[Rect, ...]
    windows: tuple[tuple[int, Rect, tuple[Rect, ...], bool], ...]
    t: float
    private: frozenset[int] = frozenset()

    def whole(self, number: int) -> bool:
        return all(whole for n, _, _, whole in self.windows if n == number)  # a window that is gone counts too

    def is_at(self, number: int, place: Rect) -> bool:
        return any(n == number and _near(rect, place) for n, rect, _, _ in self.windows)


@dataclass
class _App:
    names: frozenset[str]
    bundle_id: str = ""
    path: str = ""
    tops: list[tuple[Any, Rect]] | None = None  # its windows for Accessibility; None: not asked, or no answer
    asked: bool = False
    pages: bool = False  # what it shows is a web page
    walks: dict[int, Any] = field(default_factory=dict)


@dataclass
class _Walk:
    secret: list[Rect] = field(default_factory=list)
    on_top: list[Rect] = field(default_factory=list)  # sheets and popovers, which macOS lists as windows of their own
    content: int = 0
    pages: int = 0
    empty_page: bool = False  # one of its pages is not there yet


def accessibility_ready() -> bool:
    """May Voxling read other apps' windows? Never asks the user."""
    try:
        return bool(_ax().AXIsProcessTrusted())
    except Exception:  # noqa: BLE001 - not a Mac, or its frameworks are missing: nothing can be checked
        return False


def _ax():
    import ApplicationServices

    return ApplicationServices


def _on_screen() -> list[Window]:
    """The windows on the screen, front first, without Voxling's own (they are left out of every picture)."""
    import Quartz as cg

    options = cg.kCGWindowListOptionOnScreenOnly | cg.kCGWindowListExcludeDesktopElements
    rows = cg.CGWindowListCopyWindowInfo(options, cg.kCGNullWindowID)
    if rows is None:
        raise MaskError(_NO_LIST)
    found = []
    for row in rows:
        pid, alpha, bounds = row.get(cg.kCGWindowOwnerPID), row.get(cg.kCGWindowAlpha, 1), row.get(cg.kCGWindowBounds)
        if pid == os.getpid() or not alpha:
            continue
        if not pid or bounds is None:
            raise MaskError(_NO_LIST)
        rect = _whole_points(*(float(bounds[key]) for key in ("X", "Y", "Width", "Height")))
        if rect is not None:
            # A window that keeps itself out of pictures (sharing state 0) does not hide what is behind it in one.
            solid = alpha >= 0.99 and row.get(cg.kCGWindowSharingState, 1) != 0
            found.append(Window(int(row.get(cg.kCGWindowNumber) or 0), int(pid), int(row.get(cg.kCGWindowLayer) or 0),
                                rect, str(row.get(cg.kCGWindowOwnerName) or ""), str(row.get(cg.kCGWindowName) or ""),
                                solid))
    return found


def _app_of(window: Window) -> _App:
    """Who a window belongs to. The names of the app file and its program are the same in every language."""
    names, bundle_id, path = {window.owner}, "", ""
    import AppKit

    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(window.pid)
    if app is not None:
        names.add(str(app.localizedName() or ""))
        bundle_id = str(app.bundleIdentifier() or "").casefold()
        url, program = app.bundleURL(), app.executableURL()
        path = str(url.path() or "") if url is not None else ""
        names.add(os.path.basename(path.rstrip("/")))
        names.add(os.path.basename(str(program.path() or "")) if program is not None else "")
    return _App(_keys(names), bundle_id, path)


def _keys(names) -> frozenset[str]:
    """Every way a name may be written in the lists: "1Password 7 - Password Manager" is 1Password."""
    keys = set()
    for name in names:
        key = app_key(name).removesuffix(".app")
        for short in (key, key.split(" - ")[0]):
            bare = re.sub(r"\s*\d+(?:\.\d+)*$", "", short)
            keys.update((short, bare, short.replace(" ", ""), bare.replace(" ", "")))
    keys.discard("")
    return frozenset(keys)


def _private(window: Window, app: _App) -> bool:
    if any(key in PASSWORD_MANAGERS or key in BANKING_APPS or key in _MAC_PRIVATE or key in _PROMPTS for key in app.names):
        return True
    if app.bundle_id.startswith(_PRIVATE_IDS + _PROMPT_IDS):
        return True
    return app.bundle_id == _SETTINGS_ID and looks_secret(window.title)


def _fieldless(window: Window, app: _App, region: Rect) -> bool:
    """Part of macOS, the menu bar and its icons: neither read nor painted over."""
    if app.bundle_id == _STAGE_ID:
        return window.rect[2] > region[2] / 2  # what it lays under the windows; its strip is small and is painted over
    return (app.bundle_id in _SYSTEM_IDS or window.owner == "Window Server"
            or window.layer in _STATUS_LAYERS and window.rect[3] <= _STATUS_HEIGHT)


def _shows_pages(app: _App) -> bool:
    if app.names & _BROWSERS or _WEB_APP in app.names:
        return True
    return bool(app.path) and any(glob.glob(os.path.join(glob.escape(app.path), files)) for files in _WEB_FILES)


def _whole_points(x: float, y: float, width: float, height: float) -> Rect | None:
    """Rounded outwards; None for something with no size."""
    if not all(map(math.isfinite, (x, y, width, height))):
        raise MaskError(_NO_LIST)
    if width <= 0 or height <= 0:
        return None
    left, top = math.floor(x), math.floor(y)
    return left, top, math.ceil(x + width) - left, math.ceil(y + height) - top


def _near(a: Rect, b: Rect) -> bool:
    return all(abs(p - q) <= 2 for p, q in zip((a[0], a[1], a[0] + a[2], a[1] + a[3]),
                                               (b[0], b[1], b[0] + b[2], b[1] + b[3])))


def _showing(rects: list[Rect], covers: list[Rect]) -> list[Rect]:
    """The parts no window in front hides. Too many pieces: the rest is not cut, so more is painted, never less."""
    for cover in covers:
        pieces = [piece for rect in rects for piece in subtract(rect, cover)]
        if len(pieces) > _MAX_PIECES:
            break
        rects = pieces
    return rects


def _hides(rect: Rect) -> list[Rect]:
    """What a window with round corners surely hides: all of it but its corners."""
    x, y, width, height = rect
    if width <= 2 * _CORNER or height <= 2 * _CORNER:
        return []
    return [(x + _CORNER, y, width - 2 * _CORNER, height), (x, y + _CORNER, width, height - 2 * _CORNER)]


class _Reader:
    """Reads windows through Accessibility until the time is up."""

    def __init__(self, ax: Any, deadline: float, awake: set[int]) -> None:
        self.ax = ax
        self.deadline = deadline
        self.awake = awake  # the browsers that have shown a page to Accessibility: nothing to wait for any more
        self.left = _MAX_NODES

    # ---- one question to an app

    def _ask(self, element: Any) -> None:
        if self.left <= 0 or time.monotonic() >= self.deadline:
            raise _Unread
        self.left -= 1
        self.ax.AXUIElementSetMessagingTimeout(element, _AX_TIMEOUT)

    def value(self, element: Any, name: str) -> Any:
        """One attribute; None when the app says there is none, ``_Unread`` when it does not say."""
        status, value = self.ax.AXUIElementCopyAttributeValue(element, name, None)
        if status in _NOTHING_THERE:
            return None
        self._check(status)
        return value

    @staticmethod
    def _check(status: int) -> None:
        if status:
            raise _Changed if status == _GONE else _Unread

    def values(self, element: Any, names: tuple[str, ...]) -> list:
        status, values = self.ax.AXUIElementCopyMultipleAttributeValues(element, names, 0, None)
        self._check(status)
        if values is None or len(values) != len(names):
            raise _Unread
        return list(values)

    def _refused(self, value: Any) -> bool:
        """Among several attributes, one that failed comes back as a note of the error. "There is none" is no failure."""
        if value is None or isinstance(value, str):
            return False
        is_note, status = self.ax.AXValueGetValue(value, self.ax.kAXValueAXErrorType, None)
        return not is_note or status not in _NOTHING_THERE  # what cannot be told apart counts as a failure

    def children(self, element: Any, name: str = "AXChildren", *, first_page: bool = False) -> list:
        found: list = []
        while True:
            status, page = self.ax.AXUIElementCopyAttributeValues(element, name, len(found), _PAGE, None)
            if status in _NOTHING_THERE or status == _PAST_THE_END:
                return found
            self._check(status)
            page = list(page or ())
            found += page
            if len(page) < _PAGE or first_page:
                return found
            if time.monotonic() >= self.deadline:
                raise _Unread

    def rect(self, element: Any) -> Rect | None:
        """Its place in points; None when it has no size. ``_Unread`` when the app does not say where it is."""
        ax = self.ax
        position, size = self.value(element, "AXPosition"), self.value(element, "AXSize")
        if position is None or size is None:
            raise _Unread
        there, position = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
        sized, size = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if not (there and sized):
            raise _Unread
        try:
            return _whole_points(*position, *size)
        except MaskError:
            raise _Unread from None

    # ---- an app, a window

    def open(self, app: _App, pid: int) -> None:
        """Find the app's windows. ``app.tops`` stays None when it does not answer."""
        app.asked = True
        try:
            if app.names & _FIREFOX or app.path and os.path.exists(os.path.join(app.path, *_FIREFOX_FILE.split("/"))):
                return
            app.pages = _shows_pages(app)
            element = self.ax.AXUIElementCreateApplication(pid)
            self._ask(element)
            if app.pages:
                # Browsers and the apps built on them describe their page only once somebody asks. Electron waits for
                # this; an app that does not know it answers with an error, which changes nothing.
                self.value(element, "AXRole")
                self.ax.AXUIElementSetAttributeValue(element, "AXManualAccessibility", True)
            tops = []
            for top in self.children(element, "AXWindows"):
                self._ask(top)
                rect = self.rect(top)
                if rect is not None:
                    tops.append((top, rect))
            app.tops = tops
        except Exception:  # noqa: BLE001 - whatever went wrong, its windows are painted over
            app.tops = None

    def window(self, app: _App, index: int, pid: int) -> _Walk | None:
        """What is in one of the app's windows; None when that could not be read whole."""
        if index not in app.walks:
            app.walks[index] = None
            for _ in range(2):
                try:
                    app.walks[index] = self._window(app, app.tops[index][0], pid)
                except _Changed:
                    continue  # a page that changes all the time gets a second chance
                except Exception:  # noqa: BLE001 - whatever went wrong, the window is painted over
                    pass
                break
        return app.walks[index]

    def _window(self, app: _App, top: Any, pid: int) -> _Walk:
        # A window of a browser has to show a page, but for its dialogs.
        needs_page = app.pages and self.value(top, "AXSubrole") in (None, "AXStandardWindow")
        for pause in (*_WARM_PAUSES, None):
            try:
                walk = self._walk(top, app.pages)
            except _Unread:
                if not app.pages or time.monotonic() >= self.deadline:
                    raise
                walk = _Walk()  # a browser asked for the first time may not answer yet
            if walk.content and not walk.empty_page and (walk.pages or not needs_page):
                if walk.pages and pid not in self.awake:
                    while True:  # until it says the same twice
                        if time.monotonic() + _FIRST_PAGE_S >= self.deadline:
                            raise _Unread
                        time.sleep(_FIRST_PAGE_S)
                        first, walk = walk, self._walk(top, app.pages)
                        if (sorted(first.secret), first.pages) == (sorted(walk.secret), walk.pages):
                            break
                    self.awake.add(pid)
                return walk
            if not app.pages or pid in self.awake or pause is None or time.monotonic() + pause >= self.deadline:
                break
            time.sleep(pause)
        raise _Unread  # the page is not there yet, or the app tells nothing about its window

    def _walk(self, top: Any, browser: bool) -> _Walk:
        walk = _Walk()
        stack = [(child, 1, False) for child in self.children(top)]
        while stack:
            element, depth, on_page = stack.pop()
            self._ask(element)
            role, subrole, kids = self.values(element, ("AXRole", "AXSubrole", "AXChildren"))
            if not isinstance(role, str):
                raise _Unread
            if self._is_secret(element, role, subrole):
                self._add(walk.secret, element)
                walk.content += 1
                continue
            if role not in _BLANK_ROLES and subrole not in _TITLE_BUTTONS and (role != "AXStaticText" or depth > 1):
                walk.content += 1
            if role in _ON_TOP:
                self._add(walk.on_top, element)
            if role in _LEAVES:
                continue
            if browser and not on_page and role == "AXList" and self.value(element, "AXIdentifier") == _START_PAGE:
                walk.pages += 1
            kids = self._kids(element, role, kids, on_page)
            if role == "AXWebArea":
                inside, on_page = on_page, True
                address = str(self.value(element, "AXURL") or "")
                if browser and not address:
                    raise _Unread  # it could be any page
                if self._private_page(element, address):
                    self._add(walk.secret, element)
                    walk.pages += 1
                    continue
                walk.pages += bool(kids)
                if not kids and not inside and address != "about:blank":  # (an empty frame in a page is ordinary)
                    size = (self.rect(element) or (0, 0, 0, 0))[2:]
                    walk.empty_page |= size[0] > _PAGE_SIZE[0] and size[1] > _PAGE_SIZE[1]
                dialogs = self._only_dialogs(kids)
                if dialogs:
                    # Safari tells nothing about what a dialog of the page lies in front of, though it can be seen.
                    place = self.rect(element)
                    walk.secret += _showing([place], dialogs) if place is not None else []
                fields = self.search(element, "AXTextFieldSearchKey") if kids else None
                frames = self.search(element, "AXFrameSearchKey") if fields is not None else None
                if frames is not None:
                    # The browser named the page's text fields and the pages inside it: thousands of controls need no look.
                    walk.content += 1
                    for one in fields:
                        self._ask(one)
                        role, subrole = self.values(one, ("AXRole", "AXSubrole"))
                        if not isinstance(role, str):
                            raise _Unread
                        if self._is_secret(one, role, subrole):
                            self._add(walk.secret, one)
                    for frame in frames:
                        self._ask(frame)
                        address = str(self.value(frame, "AXURL") or "")
                        if address and self._private_page(frame, address):
                            self._add(walk.secret, frame)
                    continue
            stack += [(kid, depth + 1, on_page) for kid in kids]
        return walk

    def _is_secret(self, element: Any, role: str, subrole: Any) -> bool:
        if role in _FIELDS and not isinstance(subrole, str):
            subrole = self.value(element, "AXSubrole")  # none, or no answer? only a password field has to say so
        return role in _SECURE or subrole in _SECURE or role in _FIELDS and self._names_secret(element)

    def _only_dialogs(self, kids: list) -> list[Rect]:
        """The places of the dialogs when a page tells about nothing else."""
        places = []
        for kid in kids if len(kids) <= 3 else ():
            self._ask(kid)
            if self.value(kid, "AXSubrole") not in _PAGE_DIALOGS:
                return []
            self._add(places, kid)
        return places

    def search(self, page: Any, key: str) -> list | None:
        """Everything of one kind on a web page, in one question (as VoiceOver asks it). None: this browser has no such
        search, or did not answer, and the page has to be read control by control."""
        status, found = self.ax.AXUIElementCopyParameterizedAttributeValue(page, "AXUIElementsForSearchPredicate", {
            "AXSearchKey": key, "AXDirection": "AXDirectionNext", "AXResultsLimit": -1, "AXVisibleOnly": False}, None)
        return None if status or found is None else list(found)

    def _add(self, places: list[Rect], element: Any) -> None:
        rect = self.rect(element)
        if rect is not None:
            places.append(rect)

    def _kids(self, element: Any, role: str, kids: Any, on_page: bool) -> list:
        if isinstance(kids, (str, bytes)) or not hasattr(kids, "__len__"):
            return self.children(element)  # there are none, or it did not answer: this call says which
        kids = list(kids)
        if role in _ROWS and not on_page and len(kids) > _PAGE:
            # A mailbox of ten thousand rows: the ones in view are enough.
            for name in ("AXVisibleRows", "AXVisibleChildren"):
                seen = self.children(element, name)
                if seen:
                    return seen
        return kids

    def _names_secret(self, element: Any) -> bool:
        texts = self.values(element, ("AXTitle", "AXDescription", "AXHelp", "AXPlaceholderValue", "AXIdentifier",
                                      "AXDOMIdentifier"))
        title, description, help_text, placeholder, identifier, dom_id = texts
        if any(looks_secret(name, automation_id) for name, automation_id in (
                (title, identifier), (description, dom_id), (help_text, ""), (placeholder, ""))):
            return True
        if any(map(self._refused, texts)):
            raise _Unread
        # The words beside the field. Only those of a label are read, never what a field holds.
        caption = self.value(element, "AXTitleUIElement")
        if caption is None:
            return False
        self._ask(caption)
        return self.value(caption, "AXRole") == "AXStaticText" and looks_secret(self.value(caption, "AXValue"))

    def _private_page(self, element: Any, address: str) -> bool:
        from ..skills.app_rules import vault_or_money_host

        try:
            parts = urlsplit(address)
            scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
        except ValueError:
            return True  # an address nobody can read: the safe side
        if scheme in ("http", "https"):
            return vault_or_money_host(host)
        if scheme in ("", "file", "data", "blob"):
            return False
        if scheme.endswith("-extension"):
            title = str(self.value(element, "AXTitle") or self.value(element, "AXDescription") or "")
            return host in _VAULT_EXTENSIONS or looks_secret(title) or any(
                re.search(rf"\b{re.escape(name)}\b", title, re.IGNORECASE) for name in PASSWORD_MANAGERS.values())
        return bool(_OWN_VAULT_PAGE.search(address))  # chrome://password-manager, edge://wallet, about:logins


class ScreenMask:
    """What to paint over right now. One per ``MacCapture``, used by one thread at a time (its lock)."""

    def __init__(self) -> None:
        self._last: tuple[tuple, Look] | None = None
        self._awake: set[int] = set()

    def around(self, take: Callable[[], Any], region: Rect, only: tuple[int, int] | None = None) -> tuple[Any, Look]:
        """The picture ``take`` makes and what to paint over in it. ``only``: (process, window) of a picture of one
        window; else it is a picture of ``region`` of the desktop. Raises ``MaskError``: use no picture then."""
        began = time.monotonic()
        key = (region, only)
        before = self._last[1] if self._last is not None and self._last[0] == key else None
        self._last = None
        if before is None or began - before.t > FRESH_S:
            before = self.look(region, only)
        while True:
            picture = take()
            time.sleep(_SETTLE_S)
            after = self.look(region, only)
            if before.windows == after.windows:
                break
            if time.monotonic() - began >= AGAIN_S:
                after = _both(before, after)  # it keeps moving: nobody can say where a field was in the picture
                return picture, after
            before = after
        self._last = key, after
        return picture, after

    def look(self, region: Rect, only: tuple[int, int] | None = None) -> Look:
        began = time.monotonic()
        if not accessibility_ready():
            raise MaskError(PERMISSION)
        try:
            return self._look(_on_screen(), region, only, began)
        except MaskError:
            raise
        except Exception:  # noqa: BLE001 - anything unforeseen: no picture rather than an unpainted one
            raise MaskError(UNREAD_WINDOW if only else _NO_LIST) from None

    def _look(self, windows: list[Window], region: Rect, only: tuple[int, int] | None, began: float) -> Look:
        reader = _Reader(_ax(), began + READ_S, self._awake)
        apps: dict[int, _App] = {}
        paint: list[Rect] = []
        seen, private, covers = [], set(), []
        for window in windows:
            if only is not None and window.pid != only[0]:
                continue
            here = clip(window.rect, region)
            shown = _showing([here], covers) if here is not None else []
            if shown:
                app = apps.get(window.pid)
                if app is None:
                    app = apps[window.pid] = _app_of(window)
                if _private(window, app):
                    private.add(window.number)
                    whole, secret, is_known = True, (), False
                elif _fieldless(window, app, region):
                    whole, secret, is_known = None, (), False
                else:
                    whole, secret, is_known = self._read(reader, app, window)
                    if window.layer in _MENU_LAYERS and not is_known:
                        whole = None  # a menu or a tooltip, not a window that an app keeps in front of everything
                    elif whole and only is None and sum(w * h for _, _, w, h in _showing([here], covers)) >= (
                            _ALL_OF_IT * region[2] * region[3]):
                        raise MaskError(fmt(UNREAD_SCREEN, app=window.owner or window.title or "?"))
                if whole is not None:
                    seen.append((window.number, window.rect, secret, whole))
                    parts = [window.rect] if whole else [part for r in secret if (part := clip(r, window.rect))]
                    paint += _showing([part for r in parts if (part := clip(r, region))], covers)
                # Only a window Accessibility knows hides what is behind it: some apps keep an empty, see-through one
                # over the whole screen. Its corners are round. A window painted over whole needs no such care.
                if only is None and window.solid:
                    if whole:
                        covers.append(window.rect)
                    elif is_known and window.layer == 0 and not app.names & _SEE_THROUGH:
                        covers += _hides(window.rect)
            if only is not None and window.number == only[1]:
                break  # the windows in front of it are its own sheets; the ones behind are not in the picture
        return Look(tuple(paint), tuple(seen), began, frozenset(private))

    @staticmethod
    def _read(reader: _Reader, app: _App, window: Window) -> tuple[bool, tuple[Rect, ...], bool]:
        """(paint it whole, its secret places, Accessibility knows this very window)"""
        if not app.asked:
            reader.open(app, window.pid)
        if app.tops is None:
            return True, (), False
        same = [i for i, (_, rect) in enumerate(app.tops) if _near(rect, window.rect)]
        if same:
            walks = [reader.window(app, i, window.pid) for i in same]
            if None in walks:
                return True, (), True
            return False, tuple(sorted({r for walk in walks for r in walk.secret})), True
        # A sheet or a popover: Accessibility has it inside the window it belongs to.
        for i, (_, rect) in enumerate(app.tops):
            if clip(rect, window.rect) is None:
                continue
            walk = reader.window(app, i, window.pid)
            if walk is not None and any(_near(place, window.rect) for place in walk.on_top):
                return False, tuple(sorted(set(walk.secret))), False
        return True, (), False


def _both(before: Look, after: Look) -> Look:
    """What either look painted, and every window that is not the same in both, whole, wherever it was."""
    changed = set(before.windows) ^ set(after.windows)
    whole = {number for number, _, _, _ in changed}
    return Look(tuple(dict.fromkeys((*before.paint, *after.paint, *(rect for _, rect, _, _ in changed)))),
                tuple((n, rect, secret, painted or n in whole) for n, rect, secret, painted in after.windows),
                after.t, before.private | after.private)
