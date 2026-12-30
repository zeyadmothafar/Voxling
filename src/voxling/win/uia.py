"""UI Automation: the numbered element table and pointer-free element actions.

``UIAElements`` implements ``voxling.core.types.ElementsBackend`` on top of the
Windows UI Automation client API (``comtypes`` + UIAutomationCore). Nothing
here moves the pointer or presses a key.

How it works
------------
* One dedicated thread owns a multithreaded COM apartment and a
  ``CUIAutomation8`` object. Public methods are blocking, callable from any
  thread, and run on that thread one at a time. Every call has a time budget.
  If the thread is stuck inside a provider that never answers, the caller gets
  a clear error and a fresh thread takes over.
* ``snapshot`` walks the window breadth-first with a cache request: one
  cross-process call fetches a node's children with all their properties. The
  walk is bounded by a node cap and a deadline, skips offscreen subtrees and
  whatever is scrolled out of its container, and does not look inside
  controls whose children cannot matter (a named button, a collapsed tree
  item, a password field). Windows that sit on top of the target and belong to
  it (an open menu, a combo box list, a modal dialog) are walked too, so the
  model sees what its last action opened.
* Field values are read in a second pass, only for fields that made it into
  the table and never for password fields: a password value never enters this
  process, not even into the COM cache.
* ``act`` calls a control pattern on a short-lived helper thread and waits a
  bounded time. A handler that does not return (it opened a modal dialog, say)
  is reported as "done, the app is still busy with it", not as a hang or a
  failure.
* A pattern call that raises after the app had it is neither done nor refused:
  the press may have worked (``ActionResult.sent``). It is never tried a second
  way in the same call; the caller looks at the result first.

Observed provider behaviour (Windows 10 22H2)
---------------------------------------------
* Chromium (Chrome, Edge, Electron, WebView2) builds its web content tree only
  after an accessibility client has shown up. The first walk of such a window
  finds the browser's own toolbar and little else; the page is there a few
  hundred milliseconds later. ``snapshot`` notices a visible renderer window
  with no document content and waits briefly (rate limited per window).
  A Chromium window that is fully covered by another window exposes no web
  content at all (its renderer is hidden); that is correct, not an error.
* Explorer and classic Win32 controls reach UI Automation through the MSAA
  bridge and cost 2-4 ms per element, against about 0.2 ms for Chromium or Qt.
  Explorer's navigation tree is most of an Explorer snapshot.
* ``Invoke`` returns at once in Qt, classic Win32 buttons and Chromium (they
  queue the click), even when the click opens a modal dialog. ``Toggle``,
  ``Select`` and ``SetValue`` often run the app's handler inside the call. If
  that handler opens a modal dialog, UI Automation cannot reach anything on
  that thread until the dialog is closed, not even the dialog: snapshots then
  come back empty with a reason, and actions return ``needs_drive``.
* Classic Win32 list boxes and combo boxes change their selection silently
  when asked through UI Automation. ``act`` posts the notification a click
  would have sent and closes the drop-down, so the app reacts as usual.
  On their rows the Invoke pattern is the double-click, and Windows carries
  it out with a synthesized mouse click (the window came to the foreground
  when this was tried). ``act`` never uses it there: "invoke" selects the row,
  and opening it is ``needs_drive``.
* A classic button takes the focus inside its own app when it is pressed.
  That brings its window to the front only if that app is allowed to take the
  foreground at that moment (for example, it was just started by the app the
  person is using).
* A press can work and still raise (new Teams, 23 Dec 2026: 0x80131509 while an
  event was being deleted, and the event was gone): the control may go away
  while its own handler runs.
* Qt offers the Value pattern on every control, so ``set_value`` is only
  listed for roles that hold a value, and is checked by reading back. In an
  open Qt combo box, selecting a row highlights it but does not choose it;
  that needs the keyboard.
"""
from __future__ import annotations

import collections
import ctypes
import logging
import os
import queue
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from voxling.core.types import ELEMENT_ACTIONS, ActionResult, Element, ElementTable, Frame, Rect, WindowInfo

log = logging.getLogger("voxling.uia")

__all__ = ["UIAElements", "clean_name", "reading_order", "role_for"]

# --------------------------------------------------------------------------- budgets

SOFT_BUDGET_S = 0.30  # what a typical snapshot should cost
HARD_BUDGET_S = 1.50  # the walk stops here and returns what it has
NODE_CAP = 4000  # nodes looked at per snapshot
VALUE_CAP = 80  # field values read per snapshot
MAX_POPUPS = 4  # owned windows (menus, dialogs) walked besides the target
ACT_WAIT_S = 1.5  # how long an action may block before it counts as "app is busy"
PRESS_PATTERNS = ("Invoke", "LegacyIAccessible", "Toggle", "SelectionItem", "ExpandCollapse")  # ``press_by``
PARTS_BUDGET_S = 4.0  # ``parts_of``: so long the parents of a page's things are walked; the rest is "cannot tell"
VALUE_WAITS = (0.05, 0.1, 0.15, 0.0)  # pauses between the readings of a field after its value was set
CONNECTION_TIMEOUT_MS = 1000  # UIA: finding a provider
TRANSACTION_TIMEOUT_MS = 1200  # UIA: one call into a provider
QUEUE_WAIT_S = 8.0  # waiting for other callers' work to finish
MAX_ZOMBIE_WORKERS = 4
MAX_BLOCKED_ACTIONS = 6
RAISED_S = 60.0  # how long a press that raised is remembered (``_act_invoke``)
WARM_RETRY_S = 30.0  # how often a thin Chromium window is given time to build its tree
NAME_MAX = 80
VALUE_MAX = 200
TEXT_RAW_MAX = 160  # static text longer than this is body copy, not a label
RECT_TOLERANCE = 6  # px of drift is_current forgives
GRID_ITEMS = 8  # items listed per data grid or table in the window (a spreadsheet has thousands)
# Items listed per list or tree in the window; the focused and selected ones come on top. Higher than
# for grids: a file list's or the desktop's items are what people ask for by name, and a name found in
# the table resolves at once, while one left out needs the slower look at the picture.
LIST_ITEMS = 30
BEYOND_LOOKED_AT = 200  # the same without words: what else the window has out of view
NAMED_LOOKED_AT = 60  # controls ``named`` looks at of those whose names hold a word
NOTCH_PX = 100  # how far a page goes for one notch of the wheel

# --------------------------------------------------------------------------- control types and roles

CT_BUTTON, CT_CALENDAR, CT_CHECKBOX, CT_COMBOBOX, CT_EDIT = 50000, 50001, 50002, 50003, 50004
CT_HYPERLINK, CT_IMAGE, CT_LISTITEM, CT_LIST, CT_MENU = 50005, 50006, 50007, 50008, 50009
CT_MENUBAR, CT_MENUITEM, CT_PROGRESSBAR, CT_RADIO, CT_SCROLLBAR = 50010, 50011, 50012, 50013, 50014
CT_SLIDER, CT_SPINNER, CT_STATUSBAR, CT_TAB, CT_TABITEM = 50015, 50016, 50017, 50018, 50019
CT_TEXT, CT_TOOLBAR, CT_TOOLTIP, CT_TREE, CT_TREEITEM = 50020, 50021, 50022, 50023, 50024
CT_CUSTOM, CT_GROUP, CT_THUMB, CT_DATAGRID, CT_DATAITEM = 50025, 50026, 50027, 50028, 50029
CT_DOCUMENT, CT_SPLITBUTTON, CT_WINDOW, CT_PANE, CT_HEADER = 50030, 50031, 50032, 50033, 50034
CT_HEADERITEM, CT_TABLE, CT_TITLEBAR, CT_SEPARATOR, CT_SEMANTICZOOM, CT_APPBAR = 50035, 50036, 50037, 50038, 50039, 50040

_ROLE_BY_TYPE: dict[int, str] = {
    CT_BUTTON: "button", CT_SPLITBUTTON: "button",
    CT_CHECKBOX: "checkbox", CT_COMBOBOX: "combobox", CT_EDIT: "field", CT_HYPERLINK: "link",
    CT_IMAGE: "image", CT_LISTITEM: "row", CT_TREEITEM: "row", CT_DATAITEM: "row",
    CT_LIST: "list", CT_DATAGRID: "list", CT_TABLE: "list", CT_TREE: "tree",
    CT_MENU: "menu", CT_MENUBAR: "menu", CT_MENUITEM: "menuitem", CT_RADIO: "radio",
    CT_SLIDER: "slider", CT_SPINNER: "slider", CT_TABITEM: "tab", CT_TEXT: "text",
    CT_TOOLBAR: "toolbar", CT_APPBAR: "toolbar", CT_DOCUMENT: "document", CT_WINDOW: "window",
    CT_HEADERITEM: "cell",
}
# What a web page says a part of itself is (its ARIA role), where the control type alone does not say it.
# The parts of a page that hold what a form holds (``parts``): what is filled in or chosen inside one is sent by
# the controls of that part.
_PART_KINDS = {"form": "form", "search": "search", "dialog": "dialog", "alertdialog": "dialog",
               "navigation": "navigation", "complementary": "complementary", "banner": "banner",
               "contentinfo": "contentinfo", "main": "main", "region": "region"}
_ARIA_STATES = frozenset({"checked", "expanded", "haspopup", "pressed", "selected", "disabled", "hidden", "readonly"})
_PAGE_PART = {"dialog": "dialog", "alertdialog": "dialog", "search": "search", "form": "form", "menu": "menu",
              "listbox": "list", "banner": "group", "navigation": "group"}

# What ``face`` counts: the controls a person acts on, and what a web page makes of a dialog (a window inside it).
_FACE_TYPES = frozenset({CT_BUTTON, CT_SPLITBUTTON, CT_HYPERLINK, CT_MENUITEM, CT_EDIT, CT_COMBOBOX, CT_CHECKBOX, CT_RADIO,
                         CT_TABITEM, CT_MENU, CT_WINDOW})

# What ``document_outline`` reads of a web page: its links, the labels beside them, and what can be pressed.
# What a click presses by itself: found inside another control at the point of a click, it is what gets pressed.
PRESSED_INSIDE = frozenset({"button", "link", "checkbox", "radio", "tab", "menuitem"})
_OUTLINE_ROLES: dict[int, str] = {CT_HYPERLINK: "link", CT_TEXT: "text", CT_BUTTON: "button", CT_SPLITBUTTON: "button",
                                  CT_MENUITEM: "menuitem", CT_TABITEM: "tab", CT_EDIT: "field", CT_COMBOBOX: "field"}
_OUTLINE_TYPES = tuple(_OUTLINE_ROLES)
# UI Automation's landmark types (UIA_*LandmarkTypeId); a page's header, footer and sidebar are "custom" ones that
# say what they are in words.
_LANDMARKS: dict[int, str] = {80002: "main", 80003: "nav", 80004: "search"}
_LANDMARK_WORDS = (("banner", "banner"), ("content info", "footer"), ("contentinfo", "footer"), ("footer", "footer"),
                   ("complementary", "aside"), ("navigation", "nav"), ("main", "main"), ("search", "search"))

# Never listed and never entered.
_SKIP_TYPES = frozenset({CT_SCROLLBAR, CT_THUMB, CT_SEPARATOR, CT_TOOLTIP, CT_PROGRESSBAR})
# Controls a person acts on directly.
_INTERACTIVE_ROLES = frozenset(
    {"button", "field", "link", "tab", "menuitem", "checkbox", "radio", "combobox", "slider", "row", "cell"}
)
# Their children only repeat the label, so they are entered only to find a missing name.
_ENTER_ONLY_UNNAMED = frozenset(
    {CT_BUTTON, CT_SPLITBUTTON, CT_CHECKBOX, CT_RADIO, CT_HYPERLINK, CT_HEADERITEM, CT_SLIDER, CT_SPINNER}
)
_NEVER_ENTER = frozenset({CT_TEXT, CT_IMAGE, CT_EDIT})

# Text boxes that hold a secret without saying so to UI Automation: a password shown with an "eye"
# button, a PIN, a one-time or card security code, a card number, an API key. Matched on the field's
# name, help text (often its placeholder) and automation id, in English, Arabic, Spanish, French and
# Dutch. Such a field is treated like a password box: never read, painted over in every picture of the
# screen, and typing into it asks first. Bare words that also mean something harmless ("clave" is a
# keyword, "code postal" a postcode) are left out on purpose.
_SECRET_LATIN = (
    # English
    r"pass ?words?|passcodes?|passphrases?|pwd|pin|pins|pin (?:code|number)s?|otp|one[- ]time (?:code|password)s?|"
    r"(?:security|verification|authentication|confirmation|access|2fa|mfa|sms) codes?|cvv2?|cvc2?|csc|"
    r"(?:credit |debit )?card (?:numbers?|no\.?)|card security codes?|"
    r"api[ _-]?keys?|secret(?: key)?s?|client secrets?|access keys?|private keys?|"
    # Spanish
    r"contrase[nñ]as?|clave de acceso|clave secreta|c[oó]digo (?:de )?(?:verificaci[oó]n|seguridad|acceso|confirmaci[oó]n)|"
    r"c[oó]digo pin|n[uú]mero de (?:la )?tarjeta|"
    # French
    r"mots? de passe|code (?:secret|confidentiel|pin|d'acc[eè]s|de (?:v[ée]rification|s[ée]curit[ée]|confirmation))|"
    r"num[ée]ro de (?:la )?carte|cryptogrammes?|"
    # Dutch
    r"wachtwoord(?:en)?|pincode|toegangscode|verificatiecode|beveiligingscode|bevestigingscode|inlogcode|"
    r"kaartnummer"
)
_SECRET_NAME = re.compile(r"\b(?:" + _SECRET_LATIN + r")\b", re.IGNORECASE)
# Arabic words take the article and prefixes (ال، ب، ل، و) on the word itself, so no word boundaries.
_SECRET_ARABIC = re.compile(
    "كلمة (?:ال)?(?:مرور|سر)|كلمات (?:ال)?مرور|(?:ال)?(?:رمز|رقم|كود) (?:ال)?سري|"
    "(?:ال)?(?:رمز|كود) (?:ال)?(?:تحقق|تأكيد|أمان|حماية|دخول)|رقم (?:ال)?تعريف (?:ال)?شخصي|"
    "(?:ال)?رقم (?:ال)?بطاقة|رقم (?:ال)?(?:pin|PIN)|رمز (?:ال)?(?:pin|PIN)"
)
_SECRET_ID_PARTS = ("password", "passwd", "passcode", "passphrase", "pincode", "apikey", "api_key", "secret", "cvv",
                    "cardnumber", "card_number", "card-number", "securitycode", "verificationcode")
_ID_TOKENS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def looks_secret(name: object, automation_id: object = "", help_text: object = "") -> bool:
    """True when a text box's name, automation id or help text says it holds a password, PIN, code,
    card number or key."""
    for text in (name, help_text):
        if isinstance(text, str) and text:
            text = text[:200]
            if _SECRET_NAME.search(text) or _SECRET_ARABIC.search(text):
                return True
    if isinstance(automation_id, str) and automation_id:
        low = automation_id[:200].lower()
        if any(part in low for part in _SECRET_ID_PARTS):
            return True
        # "pinInput", "otp-code", "card_cvc": the id's words, as a name would say them
        words = " ".join(_ID_TOKENS.findall(automation_id[:200]))
        return bool(words and _SECRET_NAME.search(words))
    return False


def secret_field(control_type: int, is_password: object, name: object = "", automation_id: object = "",
                 help_text: object = "") -> bool:
    """Is this control a secret: UI Automation says it is a password box (a revealed password in Chrome
    or Edge still is one), or it is a text box whose name, id or help text says so (a PIN box, a code
    box, a card number, a password Firefox shows as plain text)."""
    return bool(is_password) or (control_type == CT_EDIT and looks_secret(name, automation_id, help_text))


# Containers that clip what is inside them.
_CLIP_TYPES = frozenset({CT_LIST, CT_TREE, CT_DATAGRID, CT_TABLE, CT_DOCUMENT})
# Containers whose items could fill the whole table: per container only a few items are listed,
# so the rest of the window (toolbars, a ribbon, a name box, menus, tabs) still gets in.
# Open popups (a drop-down list, a menu) are not capped: their items are what the user just opened.
_CAP_ITEMS: dict[int, int] = {CT_DATAGRID: GRID_ITEMS, CT_TABLE: GRID_ITEMS, CT_LIST: LIST_ITEMS, CT_TREE: LIST_ITEMS}
_CAP_WORDS: dict[int, str] = {CT_DATAGRID: "grid", CT_TABLE: "table", CT_LIST: "list", CT_TREE: "tree"}
# Roles whose Value pattern holds something worth showing or setting.
_VALUE_ROLES = frozenset({"field", "combobox", "document", "slider"})
# Frameworks whose list rows only contain read-only column text.
_FLAT_ROW_FRAMEWORKS = frozenset({"Win32", "DirectUI", "WinForm"})
# Unnamed controls of these roles get their name from a label next to them.
_LABELLED_ROLES = frozenset({"field", "combobox", "slider"})


def role_for(control_type: int) -> str:
    """UIA control type id -> one of ``types.ROLES``."""
    return _ROLE_BY_TYPE.get(control_type, "group")


# Pattern flags kept with every element.
F_INVOKE, F_TOGGLE, F_SELECT, F_EXPAND, F_VALUE, F_RANGE = 1, 2, 4, 8, 16, 32
F_SCROLL, F_SCROLLITEM, F_TEXT, F_READONLY, F_CLASSIC, F_BRIDGED = 64, 128, 256, 512, 1024, 2048
F_TRANSFORM = 4096  # the Transform pattern: the element can be moved or resized without the pointer

# Priorities when the table is over its limit (lower is kept first).
TIER_FOCUS, TIER_ACTIVE, TIER_UNNAMED, TIER_DISABLED, TIER_TEXT, TIER_CONTEXT = 0, 1, 2, 3, 4, 5


def _page_first(cands: Any) -> Any:
    """The order of what is kept when a window has more than the limit, and of whose value is read first: the page's
    document, then by tier. A browser's document reads as its page's address, and that address is how the gate tells
    a calendar's page (``core.guest_field``): on a page with hundreds of controls it must not be the one left out.
    Only the page's own document, the largest one: the frames inside a page are documents too, and twenty of them
    put first would take the places and the value readings of twenty buttons and fields."""
    docs = [c for c in cands if c.role == "document"]
    page = max(docs, key=lambda c: (c.vis[2] * c.vis[3], -c.order)) if docs else None
    return lambda cand: (cand is not page, cand.tier, cand.order)


def _cut(kept: list, limit: int) -> list:
    """The ``limit`` controls that are listed of more: the page's document, then by tier (``_page_first``)."""
    return sorted(kept, key=_page_first(kept))[:limit]


def _value_order(ordered: list) -> list:
    """The order in which values are read while there is time for them: the page's document first."""
    return sorted(ordered, key=_page_first(ordered))

# --------------------------------------------------------------------------- pure helpers

_WS = re.compile(r"\s+")
# Control characters, zero-width and bidi marks, the object replacement
# character and private-use glyphs (icon fonts) say nothing to a model.
_JUNK = re.compile(
    "[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁠-⁩﻿￼-"
    "\U000f0000-\U0010ffff]"
)
_ID_WORDS = re.compile(r"^[A-Za-z][A-Za-z _\-.]{2,39}$")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def clean_name(text: Any, limit: int = NAME_MAX) -> str:
    """Collapse whitespace, drop invisible and icon-font characters, cut to ``limit``."""
    if not text or not isinstance(text, str):
        return ""
    s = _WS.sub(" ", text)
    s = _JUNK.sub("", s)
    s = _WS.sub(" ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _clean_value(text: Any) -> str:
    if text is None:
        return ""
    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    s = _JUNK.sub("", s.replace("\n", "\u0001")).replace("\u0001", "\n") if "\n" in s else _JUNK.sub("", s)
    if len(s) > VALUE_MAX:
        s = s[: VALUE_MAX - 1] + "…"
    return s


def _name_from_id(automation_id: str) -> str:
    """A readable hint from an automation id such as ``btnClose`` (last resort)."""
    if not automation_id or not _ID_WORDS.match(automation_id):
        return ""
    words = _CAMEL.sub(" ", automation_id.replace("_", " ").replace("-", " ").replace(".", " "))
    return clean_name(words)


def _cap(sentence: str) -> str:
    """Upper-case the first letter and leave the rest (names keep their case)."""
    return sentence[:1].upper() + sentence[1:]


def _intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Intersection of two (left, top, right, bottom) rectangles."""
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def reading_order(items: list[Any], rect_of: Callable[[Any], Rect]) -> list[Any]:
    """Top-to-bottom, then left-to-right, in rows.

    Things whose vertical centres line up count as one row even when their
    heights differ (a label, a field and a button on one line), so the list
    reads the way the window does.
    """
    bands: list[list[Any]] = []  # [centre y, height, top, members]
    for item in sorted(items, key=lambda it: (rect_of(it)[1], rect_of(it)[0])):
        x, y, w, h = rect_of(item)
        cy = y + h / 2.0
        placed = False
        for band in reversed(bands[-8:]):
            low, high = min(h, band[1]), max(h, band[1])
            if high > 3 * low:
                continue  # a tall panel is not on the same line as a button beside it
            tol = max(4.0, min(28.0, 0.5 * low))
            if abs(cy - band[0]) <= tol:
                band[3].append(item)
                placed = True
                break
        if not placed:
            bands.append([cy, h, y, [item]])
    out: list[Any] = []
    for band in sorted(bands, key=lambda b: b[2]):
        out.extend(sorted(band[3], key=lambda it: rect_of(it)[0]))
    return out


# --------------------------------------------------------------------------- errors

_E_ACCESSDENIED = 0x80070005
_UIA_E_ELEMENTNOTENABLED = 0x80040200
_UIA_E_TIMEOUT = 0x80131505
# Raised by the call itself, these say that the app did not carry it out. Anything else raised there (0x80131509,
# UIA_E_INVALIDOPERATION, or a control that has gone) leaves open whether it did.
_REFUSED_HRESULTS = frozenset({
    _UIA_E_ELEMENTNOTENABLED, _E_ACCESSDENIED,
    0x80040204,  # UIA_E_NOTSUPPORTED
    0x80004001,  # E_NOTIMPL
    0x80020003,  # DISP_E_MEMBERNOTFOUND
    0x80010001,  # RPC_E_CALL_REJECTED
    0x8001010A,  # RPC_E_SERVERCALL_RETRYLATER
})
_STALE_HRESULTS = frozenset(
    {
        0x80040201,  # UIA_E_ELEMENTNOTAVAILABLE
        0x80010108,  # RPC_E_DISCONNECTED
        0x80010007,  # RPC_E_SERVER_DIED
        0x80010012,  # RPC_E_SERVER_DIED_DNE
        0x800706BA,  # RPC_S_SERVER_UNAVAILABLE
        0x800706BE,  # RPC_S_CALL_FAILED
        0x800401FD,  # CO_E_OBJNOTCONNECTED
        0x80070578,  # ERROR_INVALID_WINDOW_HANDLE
        0x80070006,  # E_HANDLE
    }
)


_BLOCKED_TEXT = (
    "The app is still busy with the last action; a dialog it opened may be waiting for an answer. "
    "Its controls cannot be read until then."
)


class UIAError(RuntimeError):
    """UI Automation could not answer in time (the message is safe to show)."""


class _Busy(UIAError):
    pass


def _hresult(exc: BaseException) -> int:
    hr = getattr(exc, "hresult", None)  # comtypes.COMError
    if hr is None:
        hr = getattr(exc, "winerror", None)  # OSError from a ctypes HRESULT function
    if hr is None and getattr(exc, "args", None):
        hr = exc.args[0] if isinstance(exc.args[0], int) else None
    return (hr or 0) & 0xFFFFFFFF


# --------------------------------------------------------------------------- Win32


class _Win32:
    """The handful of user32 / kernel32 / dwmapi calls this module needs."""

    GW_OWNER = 4
    SMTO_ABORTIFHUNG = 0x0002
    ERROR_ACCESS_DENIED = 5

    def __init__(self) -> None:
        from ctypes import wintypes as wt

        self.wt = wt
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.u, self.k = u, k

        def fn(dll: Any, name: str, restype: Any, *argtypes: Any) -> Any:
            f = getattr(dll, name)
            f.restype = restype
            f.argtypes = list(argtypes)
            return f

        self.EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self._GetForegroundWindow = fn(u, "GetForegroundWindow", wt.HWND)
        self._IsWindow = fn(u, "IsWindow", wt.BOOL, wt.HWND)
        self._IsWindowVisible = fn(u, "IsWindowVisible", wt.BOOL, wt.HWND)
        self._IsWindowEnabled = fn(u, "IsWindowEnabled", wt.BOOL, wt.HWND)
        self._IsIconic = fn(u, "IsIconic", wt.BOOL, wt.HWND)
        self._GetWindowThreadProcessId = fn(u, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
        self._GetWindowTextW = fn(u, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
        self._GetClassNameW = fn(u, "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
        self._GetWindowRect = fn(u, "GetWindowRect", wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
        self._GetWindow = fn(u, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
        self._GetAncestor = fn(u, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        self._EnumWindows = fn(u, "EnumWindows", wt.BOOL, self.EnumProc, wt.LPARAM)
        self._EnumChildWindows = fn(u, "EnumChildWindows", wt.BOOL, wt.HWND, self.EnumProc, wt.LPARAM)
        self._FindWindowExW = fn(u, "FindWindowExW", wt.HWND, wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
        self._SendMessageTimeoutW = fn(
            u, "SendMessageTimeoutW", ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        )
        self._GetSystemMetrics = fn(u, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
        # 32-bit Python's user32 has no GetWindowLongPtrW (it is a macro there): GetWindowLongW.
        self._GetWindowLongPtrW = fn(u, "GetWindowLongPtrW" if hasattr(u, "GetWindowLongPtrW") else "GetWindowLongW",
                                     ctypes.c_ssize_t, wt.HWND, ctypes.c_int)
        self._GetParent = fn(u, "GetParent", wt.HWND, wt.HWND)
        self._GetDlgCtrlID = fn(u, "GetDlgCtrlID", ctypes.c_int, wt.HWND)
        self._PostMessageW = fn(u, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self._OpenProcess = fn(k, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self._CloseHandle = fn(k, "CloseHandle", wt.BOOL, wt.HANDLE)
        self._QueryFullProcessImageNameW = fn(
            k, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
        )
        try:
            self._SetProcessDpiAwarenessContext = fn(u, "SetProcessDpiAwarenessContext", wt.BOOL, ctypes.c_void_p)
            self._SetThreadDpiAwarenessContext = fn(u, "SetThreadDpiAwarenessContext", ctypes.c_void_p, ctypes.c_void_p)
        except AttributeError:  # before Windows 10 1703
            self._SetProcessDpiAwarenessContext = None
            self._SetThreadDpiAwarenessContext = None
        try:
            d = ctypes.WinDLL("dwmapi", use_last_error=True)
            self._DwmGetWindowAttribute = fn(
                d, "DwmGetWindowAttribute", ctypes.c_long, wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD
            )
        except (OSError, AttributeError):
            self._DwmGetWindowAttribute = None

    # -- DPI

    def dpi_aware_process(self) -> None:
        """Per-monitor v2 for the process; harmless when it is already set."""
        if self._SetProcessDpiAwarenessContext is not None:
            self._SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

    def dpi_aware_thread(self) -> None:
        """UIA answers in the calling thread's coordinate space: make it physical px."""
        if self._SetThreadDpiAwarenessContext is not None:
            self._SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))

    # -- windows

    def foreground(self) -> int:
        return int(self._GetForegroundWindow() or 0)

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd) and bool(self._IsWindow(hwnd))

    def is_visible(self, hwnd: int) -> bool:
        return bool(self._IsWindowVisible(hwnd))

    def is_enabled(self, hwnd: int) -> bool:
        return bool(self._IsWindowEnabled(hwnd))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self._IsIconic(hwnd))

    def pid(self, hwnd: int) -> int:
        pid = self.wt.DWORD(0)
        self._GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def thread(self, hwnd: int) -> int:
        return int(self._GetWindowThreadProcessId(hwnd, None))

    def title(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        self._GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def class_name(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._GetClassNameW(hwnd, buf, 256)
        return buf.value

    def rect(self, hwnd: int) -> Rect:
        """The window's visible frame in screen px (without the invisible resize border)."""
        r = self.wt.RECT()
        if self._DwmGetWindowAttribute is not None:
            hr = self._DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r))  # EXTENDED_FRAME_BOUNDS
            if hr == 0 and r.right > r.left and r.bottom > r.top:
                return (r.left, r.top, r.right - r.left, r.bottom - r.top)
        if self._GetWindowRect(hwnd, ctypes.byref(r)):
            return (r.left, r.top, r.right - r.left, r.bottom - r.top)
        return (0, 0, 0, 0)

    def root(self, hwnd: int) -> int:
        return int(self._GetAncestor(hwnd, 2) or 0)  # GA_ROOT

    def is_cloaked(self, hwnd: int) -> bool:
        """Hidden by the system: on another virtual desktop, or a suspended store app."""
        if self._DwmGetWindowAttribute is None:
            return False
        value = self.wt.DWORD(0)
        hr = self._DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value))  # DWMWA_CLOAKED
        return hr == 0 and value.value != 0

    def has_caption(self, hwnd: int) -> bool:
        return (self._GetWindowLongPtrW(hwnd, -16) & 0x00C00000) == 0x00C00000  # WS_CAPTION

    def owner(self, hwnd: int) -> int:
        return int(self._GetWindow(hwnd, self.GW_OWNER) or 0)

    def virtual_screen(self) -> tuple[int, int, int, int]:
        """(left, top, right, bottom) of all displays together."""
        x, y = self._GetSystemMetrics(76), self._GetSystemMetrics(77)
        return (x, y, x + self._GetSystemMetrics(78), y + self._GetSystemMetrics(79))

    def exe_name(self, pid: int) -> str:
        if not pid:
            return ""
        handle = self._OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = self.wt.DWORD(1024)
            if not self._QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            base = os.path.basename(buf.value)
            return (base[:-4] if base.lower().endswith(".exe") else base).lower()
        finally:
            self._CloseHandle(handle)

    def responsive(self, hwnd: int, timeout_ms: int = 300) -> bool:
        """Does the window's thread answer messages? (False for a hung app.)"""
        result = ctypes.c_size_t(0)
        ctypes.set_last_error(0)
        ok = self._SendMessageTimeoutW(hwnd, 0, 0, 0, self.SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
        if ok:
            return True
        # A window of a more privileged process refuses the message; that is not a hang.
        return ctypes.get_last_error() == self.ERROR_ACCESS_DENIED

    def notify_selection(self, control: int, class_name: str) -> None:
        """Post the "selection changed" notification of a classic combo box or list box.

        Posted, not sent, so a busy app cannot hold us up.
        """
        parent = int(self._GetParent(control) or 0)
        if not parent:
            return
        ident = self._GetDlgCtrlID(control) & 0xFFFF
        wm_command = 0x0111
        if class_name == "ComboBox":
            self._PostMessageW(parent, wm_command, (9 << 16) | ident, control)  # CBN_SELENDOK
            self._PostMessageW(parent, wm_command, (1 << 16) | ident, control)  # CBN_SELCHANGE
        elif class_name == "ListBox":
            self._PostMessageW(parent, wm_command, (1 << 16) | ident, control)  # LBN_SELCHANGE

    def children(self, hwnd: int, limit: int = 2000) -> list[int]:
        """Every descendant window of ``hwnd`` (EnumChildWindows), at most ``limit``."""
        found: list[int] = []

        def visit(child: int, _lparam: int) -> bool:
            found.append(int(child))
            return len(found) < limit

        self._EnumChildWindows(hwnd, self.EnumProc(visit), 0)
        return found

    def style(self, hwnd: int) -> int:
        return int(self._GetWindowLongPtrW(hwnd, -16)) & 0xFFFFFFFF  # GWL_STYLE

    def password_char(self, hwnd: int) -> int:
        """EM_GETPASSWORDCHAR of an edit control (0: it shows what is typed, or it did not answer)."""
        result = ctypes.c_size_t(0)
        if not self._SendMessageTimeoutW(hwnd, 0x00D2, 0, 0, self.SMTO_ABORTIFHUNG, 100, ctypes.byref(result)):
            return 0
        return int(result.value)

    def previous_sibling(self, hwnd: int) -> int:
        return int(self._GetWindow(hwnd, 3) or 0)  # GW_HWNDPREV: a dialog's label comes before its box

    def child_with_class(self, hwnd: int, class_name: str, *, visible_only: bool = True) -> int:
        found: list[int] = []

        def visit(child: int, _lparam: int) -> bool:
            if self.class_name(child) == class_name and (not visible_only or self.is_visible(child)):
                found.append(int(child))
                return False
            return True

        self._EnumChildWindows(hwnd, self.EnumProc(visit), 0)
        return found[0] if found else 0

    def window_info(self, hwnd: int) -> WindowInfo:
        pid = self.pid(hwnd)
        app = self.exe_name(pid)
        if app == "applicationframehost":
            # A store app: the frame belongs to the host, the content to the app.
            core = int(self._FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None) or 0)
            if core:
                app = self.exe_name(self.pid(core)) or app
        return WindowInfo(hwnd=int(hwnd), pid=pid, app=app, title=self.title(hwnd), rect=self.rect(hwnd))

    def owned_popups(self, hwnd: int, limit: int = MAX_POPUPS) -> list[int]:
        """Visible top-level windows that sit on top of ``hwnd`` and belong to it.

        An open menu, a combo box list, a modal dialog: topmost first. Windows
        owned by ``hwnd`` count, and so do caption-less popups made by the same
        UI thread near it (Qt and classic menus are not owned by their window).
        When ``hwnd`` is disabled, a captioned window of the same thread above
        it is the modal dialog that blocks it, owned or not.
        """
        thread = self.thread(hwnd)
        blocked = not self.is_enabled(hwnd)
        tx, ty, tw, th = self.rect(hwnd)
        near = (tx - 400, ty - 400, tx + tw + 400, ty + th + 400)
        found: list[int] = []

        def visit(top: int, _lparam: int) -> bool:
            top = int(top)
            if top == hwnd:
                return False  # everything further down is underneath the window
            if not self.is_visible(top) or self.is_iconic(top):
                return True
            cls = self.class_name(top)
            if cls in ("SysShadow", "tooltips_class32", "IME", "MSCTFIME UI"):
                return True
            owned = False
            cursor, hops = top, 0
            while cursor and hops < 8:
                cursor = self.owner(cursor)
                hops += 1
                if cursor == hwnd:
                    owned = True
                    break
            x, y, w, h = self.rect(top)
            if w <= 0 or h <= 0:
                return True
            if not owned and self.thread(top) == thread:
                style = self._GetWindowLongPtrW(top, -16) & 0xFFFFFFFF
                ex_style = self._GetWindowLongPtrW(top, -20) & 0xFFFFFFFF
                captioned = (style & 0x00C00000) == 0x00C00000  # WS_CAPTION
                popup = bool(style & 0x80000000) and not captioned  # WS_POPUP
                click_through = bool(ex_style & 0x00000020)  # WS_EX_TRANSPARENT
                owned = (
                    (popup or (blocked and captioned and self.is_enabled(top)))
                    and not click_through
                    and _intersect((x, y, x + w, y + h), near) is not None
                )
            if owned:
                found.append(top)
            return len(found) < limit

        self._EnumWindows(self.EnumProc(visit), 0)
        return found


_win32_singleton: _Win32 | None = None
_win32_lock = threading.Lock()


def _w32() -> _Win32:
    global _win32_singleton
    if sys.platform != "win32":
        raise RuntimeError("UI Automation is only available on Windows.")
    with _win32_lock:
        if _win32_singleton is None:
            _win32_singleton = _Win32()
        return _win32_singleton


# --------------------------------------------------------------------------- COM context (one per worker thread)

_PROPERTIES = (
    "ControlType", "Name", "AutomationId", "BoundingRectangle", "IsEnabled", "IsOffscreen", "IsPassword",
    "HasKeyboardFocus", "IsKeyboardFocusable", "HelpText", "FrameworkId", "LabeledBy", "NativeWindowHandle",
    "IsInvokePatternAvailable", "IsTogglePatternAvailable", "IsSelectionItemPatternAvailable",
    "IsExpandCollapsePatternAvailable", "IsValuePatternAvailable", "IsRangeValuePatternAvailable",
    "IsScrollPatternAvailable", "IsScrollItemPatternAvailable", "IsTextPatternAvailable",
    "ToggleToggleState", "ExpandCollapseExpandCollapseState", "SelectionItemIsSelected", "ValueIsReadOnly",
    "RangeValueIsReadOnly", "ScrollVerticallyScrollable", "ScrollHorizontallyScrollable",
    "IsTransformPatternAvailable",
)
# Deliberately not cached:
# * ValueValue: a password value would be copied into this process (see the module docstring).
# * IsLegacyIAccessiblePatternAvailable and LegacyIAccessibleDefaultAction: on controls behind the
#   MSAA bridge (Explorer, classic Win32) the two cost a fifth of the whole snapshot, and they say
#   little: the bridge already turns a default action into the Invoke pattern. The legacy default
#   action is still tried when acting.


class _Ctx:
    """The automation object, cache requests and ids for one COM thread."""

    def __init__(self) -> None:
        import comtypes
        import comtypes.client

        self.COMError = comtypes.COMError
        U = comtypes.client.GetModule("UIAutomationCore.dll")
        self.U = U
        self.auto: Any = None
        self.has_timeouts = False
        for cls_name, iface_name in (("CUIAutomation8", "IUIAutomation2"), ("CUIAutomation", "IUIAutomation")):
            cls, iface = getattr(U, cls_name, None), getattr(U, iface_name, None)
            if cls is None or iface is None:
                continue
            try:
                self.auto = comtypes.client.CreateObject(cls, interface=iface)
                self.has_timeouts = iface_name == "IUIAutomation2"
                break
            except (OSError, comtypes.COMError):
                continue
        if self.auto is None:
            raise UIAError("UI Automation is not available on this PC.")
        if self.has_timeouts:
            try:
                self.auto.ConnectionTimeout = CONNECTION_TIMEOUT_MS
                self.auto.TransactionTimeout = TRANSACTION_TIMEOUT_MS
                # Pattern calls must not pull keyboard focus to the element.
                self.auto.AutoSetFocus = False
            except (OSError, comtypes.COMError, AttributeError):
                log.debug("could not set UI Automation timeouts")
        self.pid: dict[str, int] = {}
        for name in _PROPERTIES + ("ValueValue", "RangeValueValue"):
            self.pid[name] = int(getattr(U, "UIA_%sPropertyId" % name))
        # Read only for the few grids a snapshot lists, never cached for every element.
        self.pid["GridRowCount"] = int(getattr(U, "UIA_GridRowCountPropertyId", 30062))
        self.pid["GridColumnCount"] = int(getattr(U, "UIA_GridColumnCountPropertyId", 30063))
        self.req_children = self._request(_PROPERTIES, U.TreeScope_Element | U.TreeScope_Children)
        self.req_element = self._request(_PROPERTIES, U.TreeScope_Element)
        self.req_probe = self._request(("BoundingRectangle", "IsEnabled", "IsOffscreen"), U.TreeScope_Element)
        self.req_parent = self._request(
            ("ControlType", "NativeWindowHandle", "IsScrollPatternAvailable", "ScrollVerticallyScrollable",
             "ScrollHorizontallyScrollable"),
            U.TreeScope_Element,
        )
        self.walker = self.auto.ControlViewWalker

    def answers_quickly(self, hwnd: int) -> bool:
        """False when the window's provider does not answer within a quarter of a second.

        The UI Automation timeouts are process-wide, so they are shortened for
        this one call and put back.
        """
        if not self.has_timeouts:
            return True
        try:
            self.auto.ConnectionTimeout = 250
            self.auto.TransactionTimeout = 250
            try:
                self.auto.ElementFromHandle(hwnd)
                return True
            except self.COMError as exc:
                return _hresult(exc) != _UIA_E_TIMEOUT
            except OSError:
                return True
        finally:
            try:
                self.auto.ConnectionTimeout = CONNECTION_TIMEOUT_MS
                self.auto.TransactionTimeout = TRANSACTION_TIMEOUT_MS
            except (self.COMError, OSError):
                pass

    def _request(self, names: tuple[str, ...], scope: int) -> Any:
        req = self.auto.CreateCacheRequest()
        for name in names:
            req.AddProperty(self.pid.get(name) or int(getattr(self.U, "UIA_%sPropertyId" % name)))
        req.TreeScope = scope
        req.TreeFilter = self.auto.ControlViewCondition
        return req

    def pattern(self, element: Any, name: str) -> Any:
        """A control pattern interface of a live element, or None when it has none."""
        unknown = element.GetCurrentPattern(int(getattr(self.U, "UIA_%sPatternId" % name)))
        if not unknown:
            return None
        return unknown.QueryInterface(getattr(self.U, "IUIAutomation%sPattern" % name))


def line_side(left: float, right: float, lines: list[tuple]) -> str:
    """"rtl" when every text line that is shorter than its box sits against the box's right edge, "ltr" when
    against the left, "mixed" when both, "" when no line tells (none, or all fill the box)."""
    width = right - left
    if width <= 0:
        return ""
    # One line can come as several rectangles (a number inside right-to-left text is its own run): pieces that sit
    # on the same line are joined first, so each line is judged as a whole.
    merged: list[list[float]] = []
    for line in lines:
        x, y, w, h = (float(v) for v in line[:4])
        if w <= 0 or h <= 0:
            continue
        for m in merged:
            if abs((m[1] + m[3] / 2) - (y + h / 2)) < max(2.0, min(m[3], h) / 2):
                end = max(m[0] + m[2], x + w)
                m[0] = min(m[0], x)
                m[2] = end - m[0]
                break
        else:
            merged.append([x, y, w, h])
    seen: set[str] = set()
    for line in merged:
        x, _y, w, _h = line
        if w <= 0 or w > width * 0.85:
            continue  # an empty line, or one that fills the box, sits on both sides
        gap_left, gap_right = x - left, right - (x + w)
        seen.add("rtl" if gap_right < gap_left else "ltr")
    return seen.pop() if len(seen) == 1 else ("mixed" if seen else "")


class _Ref:
    """What ``Element.ref`` holds: the live COM element and what the snapshot knew."""

    __slots__ = ("el", "hwnd", "raw", "flags", "role", "name", "secure", "sent", "used")

    def __init__(self, el: Any, hwnd: int, raw: Rect, flags: int, role: str, name: str, secure: bool) -> None:
        self.el = el  # IUIAutomationElement
        self.hwnd = hwnd  # the top-level window it lives in
        self.raw = raw  # unclipped screen rect at snapshot time
        self.flags = flags
        self.role = role
        self.name = name
        self.secure = secure
        self.sent = False  # the app was given the last action: whatever is raised after that, it may have worked
        self.used = ""  # the pattern the last action on it went to ("Invoke", "ExpandCollapse", ...)

    def __repr__(self) -> str:  # never show anything about the element
        return "<uia element>"


class _Cand:
    """A node that may end up in the table."""

    __slots__ = (
        "el", "ct", "role", "name", "named", "raw", "vis", "enabled", "focused", "secure", "actions", "state",
        "flags", "automation_id", "help", "tier", "group", "hwnd", "anc", "order", "transparent", "kids", "value",
        "labelled", "box", "box_only",
    )

    def __init__(self) -> None:
        self.el: Any = None
        self.ct = 0
        self.role = "group"
        self.name = ""
        self.named = False  # had a real Name
        self.raw: Rect = (0, 0, 0, 0)
        self.vis: Rect = (0, 0, 0, 0)
        self.enabled = True
        self.focused = False
        self.secure = False
        self.actions: frozenset[str] = frozenset()
        self.state = ""
        self.flags = 0
        self.automation_id = ""
        self.help = ""
        self.tier = TIER_ACTIVE
        self.group = 0  # 0 = an owned popup, 1 = the target window
        self.hwnd = 0
        self.anc: _Cand | None = None  # nearest interactive ancestor in the table
        self.order = 0
        self.transparent = False  # a container: texts inside are not its label
        self.kids: list[_Cand] = []  # label text found inside an unnamed control
        self.value: str | None = None
        self.labelled = False
        self.box: _Box | None = None  # set on a grid, table, list or tree whose items are capped
        self.box_only = False  # listed only to carry the box's description


class _Box:
    """How many items of one grid, table, list or tree have been listed, and how many were left out."""

    __slots__ = ("cap", "listed", "skipped")

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.listed = 0
        self.skipped = 0


class _WalkState:
    __slots__ = ("deadline", "nodes", "calls", "cands", "partial", "live_docs", "errors", "order", "hidden")

    def __init__(self, deadline: float, hidden: bool = False) -> None:
        self.deadline = deadline
        self.hidden = hidden  # also what is scrolled out of view (``named``)
        self.nodes = 0
        self.calls = 0
        self.cands: list[_Cand] = []
        self.partial = ""
        self.live_docs = 0
        self.errors = 0
        self.order = 0


class _Job:
    __slots__ = ("fn", "started", "done", "result", "error", "cancelled")

    def __init__(self, fn: Callable[[_Ctx], Any]) -> None:
        self.fn = fn
        self.started = threading.Event()
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self.cancelled = False


# Making the automation object failed with a COMError at start-up now and then (24 Dec 2026: the first reading of a
# conversation), and the next call, on a new thread, worked. It is tried again on the same thread first. On a PC where
# it fails every time, each call would pay those tries again: after a start that failed for good, the next starts
# within ``START_QUIET_S`` get one try.
START_TRIES = 3
START_PAUSES_S = (0.15, 0.4)
START_QUIET_S = 30.0
_start_failed_at = 0.0  # monotonic; 0.0: the last start worked, or none was tried


def _start_ctx() -> "_Ctx":
    """The automation object for this thread: up to ``START_TRIES`` tries, 0.55 s of pauses at the most."""
    global _start_failed_at
    tries = 1 if _start_failed_at and time.monotonic() - _start_failed_at < START_QUIET_S else START_TRIES
    for attempt in range(tries):
        try:
            ctx = _Ctx()
            _start_failed_at = 0.0
            return ctx
        except UIAError:
            raise  # not on this PC: trying again changes nothing
        except Exception as exc:  # noqa: BLE001 - a COMError or OSError from Windows
            if attempt + 1 >= tries:
                _start_failed_at = time.monotonic()
                raise
            log.info("UI Automation did not start (%s); trying again (%d of %d)", type(exc).__name__, attempt + 2,
                     tries)
            time.sleep(START_PAUSES_S[min(attempt, len(START_PAUSES_S) - 1)])
    raise UIAError("UI Automation is not available on this PC.")  # not reached


class _Worker:
    def __init__(self, serial: int) -> None:
        self.q: "queue.Queue[_Job | None]" = queue.Queue()
        self.ready = threading.Event()
        self.init_error: BaseException | None = None
        self.abandoned = False
        self.stuck = False
        self.thread = threading.Thread(target=self._run, name="voxling-uia-%d" % serial, daemon=True)

    def _run(self) -> None:
        ctx: _Ctx | None = None
        com_ready = False
        try:
            try:
                _init_com_thread()
                com_ready = True
                ctx = _start_ctx()
            except BaseException as exc:  # noqa: BLE001 - reported to the caller
                self.init_error = exc
                return
            finally:
                self.ready.set()
            while True:
                job = self.q.get()
                if job is None:
                    break
                if job.cancelled:
                    continue
                job.started.set()
                try:
                    job.result = job.fn(ctx)
                except BaseException as exc:  # noqa: BLE001 - handed to the caller
                    job.error = exc
                job.fn = None  # type: ignore[assignment]
                job.done.set()
                self.stuck = False
                if self.abandoned:
                    break
        finally:
            ctx = None
            if com_ready:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:  # noqa: BLE001
                    pass


def _init_com_thread() -> None:
    """Join the multithreaded apartment on the calling thread."""
    w32 = _w32()
    w32.dpi_aware_process()
    w32.dpi_aware_thread()
    import comtypes

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError as exc:
        if _hresult(exc) != 0x80010106:  # RPC_E_CHANGED_MODE
            raise
        # comtypes puts the thread that imports it first into a single-threaded
        # apartment, and that was this thread just now. Leave it and join the MTA.
        comtypes.CoUninitialize()
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    _keep_mta_alive()


_mta_cookie: Any = None


def _keep_mta_alive() -> None:
    """Keep the multithreaded apartment for the life of the process.

    Elements from old snapshots are released whenever the garbage collector
    gets to them, on whatever thread; the apartment must still be there.
    """
    global _mta_cookie
    if _mta_cookie is not None:
        return
    cookie = ctypes.c_void_p()
    try:
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoIncrementMTAUsage.restype = ctypes.c_long
        ole32.CoIncrementMTAUsage.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoIncrementMTAUsage(ctypes.byref(cookie))
    except (OSError, AttributeError):
        pass
    _mta_cookie = cookie


# --------------------------------------------------------------------------- secret fields, quickly

# What the quick read asks for: no value, no pattern, just enough to tell a secret field and where it is.
_SECRET_PROPERTIES = ("ControlType", "Name", "AutomationId", "HelpText", "IsPassword", "BoundingRectangle",
                      "IsOffscreen")


class SecretScan:
    """What ``UIAElements.secret_areas`` found in one window: the screen rects of its secret fields,
    how many text-entry controls it has, and whether its content could be read at all (``ready`` is
    False for a Chromium window whose web content UI Automation has not built yet)."""

    __slots__ = ("rects", "fields", "ready")

    def __init__(self, rects: list[Rect], fields: int, ready: bool = True) -> None:
        self.rects = rects
        self.fields = fields
        self.ready = ready

    def __repr__(self) -> str:  # positions and counts only: never anything an element says
        return "SecretScan(%d secret of %d fields%s)" % (len(self.rects), self.fields, "" if self.ready else ", not ready")


def _secret_tools(ctx: _Ctx) -> tuple[Any, Any]:
    """(condition, cache request) for the quick read, made once per COM thread."""
    tools = getattr(ctx, "_secret_tools", None)
    if tools is None:
        U, auto = ctx.U, ctx.auto
        cond = auto.CreateOrCondition(
            auto.CreatePropertyCondition(ctx.pid["IsPassword"], True),
            auto.CreateOrCondition(
                auto.CreatePropertyCondition(ctx.pid["ControlType"], CT_EDIT),
                auto.CreatePropertyCondition(ctx.pid["ControlType"], CT_DOCUMENT)))
        req = auto.CreateCacheRequest()
        for name in _SECRET_PROPERTIES:
            req.AddProperty(ctx.pid[name])
        req.TreeScope = U.TreeScope_Element
        tools = (cond, req)
        ctx._secret_tools = tools  # type: ignore[attr-defined]
    return tools


# Classic Win32 controls reach UI Automation through the MSAA bridge at 2-4 ms per element, so a dialog
# with a few hundred controls takes most of a second to search. When every child window of the window
# is a classic control, the window manager already knows the answer: a password box is an edit control
# with ES_PASSWORD (or a password character), and its name is the label just before it.
_CLASSIC_EDIT = ("Edit", "RichEdit", "RICHEDIT", "WindowsForms10.EDIT", "WindowsForms10.RichEdit")
_CLASSIC_OTHER = (
    "Button", "Static", "ComboBox", "ComboBoxEx32", "ComboLBox", "ListBox", "SysListView32", "SysTreeView32",
    "SysHeader32", "SysTabControl32", "ToolbarWindow32", "ReBarWindow32", "msctls_", "SysLink",
    "SysDateTimePick32", "SysMonthCal32", "SysIPAddress32", "ScrollBar", "#32770", "SysAnimate32", "SysPager",
    "tooltips_class32", "WindowsForms10.BUTTON", "WindowsForms10.STATIC", "WindowsForms10.COMBOBOX",
    "WindowsForms10.LISTBOX", "WindowsForms10.SysListView32", "WindowsForms10.SysTreeView32",
    "WindowsForms10.Window", "WindowsForms10.SysTabControl32", "WindowsForms10.msctls_",
    "WindowsForms10.SCROLLBAR",
)
ES_PASSWORD = 0x0020


def _classic_secrets(w32: _Win32, hwnd: int) -> SecretScan | None:
    """The secret fields of a window made only of classic Win32 controls, from the window manager alone;
    None when anything in it is drawn by another toolkit (a browser, XAML, WPF, Qt, DirectUI, an unknown
    class) and UI Automation has to be asked."""
    kids = w32.children(hwnd)
    if not kids:
        return None  # nothing but the window itself: whatever it draws, only UI Automation can tell
    edits: list[int] = []
    for kid in kids:
        cls = w32.class_name(kid)
        if cls.startswith(_CLASSIC_EDIT):
            edits.append(kid)
        elif not cls.startswith(_CLASSIC_OTHER):
            return None
    rects: list[Rect] = []
    for edit in edits:
        if not w32.is_visible(edit):
            continue
        secret = bool(w32.style(edit) & ES_PASSWORD) or w32.password_char(edit) != 0
        if not secret:
            label = w32.previous_sibling(edit)
            secret = bool(label) and w32.class_name(label).startswith(("Static", "Button", "WindowsForms10.STATIC")) \
                and looks_secret(w32.title(label))
        if secret:
            x, y, w, h = w32.rect(edit)
            if w > 0 and h > 0:
                rects.append((x, y, w, h))
    return SecretScan(rects, len(edits), True)


_SECRET_WARM_PAUSES = (0.1, 0.15, 0.25)  # after switching a Chromium window's web content on, read again


def _scan_secrets(ctx: _Ctx, hwnd: int) -> SecretScan:
    """One window and the popups on top of it: every password box, and every text box whose name, id or
    help text says it holds a secret. Raises when the window cannot be read (UIAError, COMError)."""
    w32 = _w32()
    if not hwnd or not w32.is_window(hwnd):
        raise UIAError("There is no window to read.")
    if not w32.responsive(hwnd, 150):
        raise UIAError("The app is not responding.")
    tops = [hwnd]
    try:
        tops += w32.owned_popups(hwnd)
    except OSError:
        pass
    rects, fields, docs = _scan_tops(ctx, w32, tops)
    # Chromium builds its web content tree only once an accessibility client shows up: until then a
    # browser window has a renderer and no document, and a login form on the page would go unseen.
    renderer = w32.child_with_class(hwnd, "Chrome_RenderWidgetHostHWND") if docs == 0 else 0
    if renderer:
        # Ask for it, as the element snapshot does, and read again: a window that just opened (VS Code,
        # a browser) is then readable on this read, not only once something else has asked.
        warmed = getattr(ctx, "_secret_warmed", None)
        if warmed is None:
            warmed = ctx._secret_warmed = {}  # type: ignore[attr-defined]
        now = time.monotonic()
        if now - warmed.get(hwnd, 0.0) > WARM_RETRY_S:
            warmed[hwnd] = now
            if len(warmed) > 64:
                for h in [h for h in warmed if not w32.is_window(h)]:
                    warmed.pop(h, None)
            try:
                ctx.auto.ElementFromHandle(renderer)  # the request that switches it on
            except (ctx.COMError, OSError):
                pass
            for pause in _SECRET_WARM_PAUSES:
                time.sleep(pause)
                rects, fields, docs = _scan_tops(ctx, w32, tops)
                if docs:
                    break
    return SecretScan(rects, fields, docs > 0 or not renderer)


def _scan_tops(ctx: _Ctx, w32: Any, tops: list[int]) -> tuple[list[Rect], int, int]:
    """(secret rects, text-entry controls, web documents) of these top-level windows."""
    cond, req = _secret_tools(ctx)
    rects: list[Rect] = []
    fields = docs = 0
    for top in tops:
        classic = _classic_secrets(w32, top)
        if classic is not None:
            rects += classic.rects
            fields += classic.fields
            continue
        root = ctx.auto.ElementFromHandle(top)
        if not root:
            continue
        found = root.FindAllBuildCache(ctx.U.TreeScope_Subtree, cond, req)
        for i in range(found.Length if found else 0):
            c = found.GetElement(i)
            ct = int(c.CachedControlType)
            if ct == CT_DOCUMENT:
                docs += 1
                if not c.CachedIsPassword:
                    continue
            else:
                fields += 1
            if not secret_field(ct, c.CachedIsPassword, c.CachedName, c.CachedAutomationId, c.CachedHelpText):
                continue
            if c.CachedIsOffscreen:
                continue  # scrolled away: painting where it would be covers something else
            r = c.CachedBoundingRectangle
            if r.right > r.left and r.bottom > r.top:
                rects.append((int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)))
    return rects, fields, docs


# --------------------------------------------------------------------------- the backend


PAGE_NAME_MAX = 400  # characters of a name ``page_items`` keeps (an entry's title, times, day and place)
_INVISIBLE_MARKS = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")  # direction marks


@dataclass
class PageItems:
    """What ``UIAElements.page_items`` read: every named element, in view or not."""

    items: list[Element] = field(default_factory=list)
    offscreen: set[int] = field(default_factory=set)  # ``n`` of the items that are not in view
    scrollers: list[Element] = field(default_factory=list)  # containers that scroll up and down
    cut: bool = False  # there was more than the limit: some of it was not read
    error: str = ""  # why nothing could be read ("" when it could)
    url: str = ""  # the page's own address, in a browser window (never logged)
    view: Rect = (0, 0, 0, 0)  # the box the page shows in, on the screen (left, top, width, height); zeros: not known
    secure: int = 0  # how many password boxes it has (none of them is ever among the items, named or not)
    unnamed: int = 0  # how many fields and list boxes it has that have no name (never among the items either)

    def __repr__(self) -> str:  # counts only: never anything the window says
        return f"PageItems({len(self.items)} items, {len(self.offscreen)} out of view, {len(self.scrollers)} scroll)"


class UIAElements:
    """``ElementsBackend`` on Windows UI Automation. Thread-safe; call ``close()`` at exit."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._worker: _Worker | None = None
        self._zombies: list[_Worker] = []
        self._serial = 0
        self._closed = False
        self._blocked_actions = 0
        # (window, role, name, place) -> (pattern, when) of a press that raised: a caller that presses the same control
        # again has looked and seen nothing happen, so the other ways come first then.
        self._raised: dict[tuple, tuple[str, float]] = {}
        self._warm: dict[int, float] = {}
        self._suspect: dict[int, float] = {}  # pid -> when one of our actions was left blocked inside it
        self._timed_out = False
        #: How the last action that raised ended (a number of Windows'; 0: it did not raise).
        self.last_hresult: int = 0
        #: Why the last snapshot came back empty or partial ("" when it was fine).
        self.last_error: str = ""
        #: Counts and timings of the last snapshot (no element content).
        self.last_stats: dict[str, Any] = {}
        self._secret_local = threading.local()  # the quick secret read's COM context, per calling thread

    def __enter__(self) -> "UIAElements":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ public API

    def snapshot(self, frame: Frame | None, hwnd: int | None = None, *, limit: int = 160) -> ElementTable:
        """Number the elements of a window (``None`` = the foreground window).

        Never raises for a window that cannot be read: the table is empty and
        ``last_error`` says why in one sentence.
        """
        seq = frame.seq if frame is not None else 0
        try:
            return self._submit(lambda ctx: self._snapshot(ctx, frame, hwnd, limit), HARD_BUDGET_S * 2 + 2.0)
        except UIAError as exc:
            self.last_error = str(exc)
            self.last_stats = {"error": str(exc)}
            log.warning("snapshot failed: %s", exc)
            return ElementTable(frame_seq=seq)
        except Exception as exc:  # noqa: BLE001 - a bug here must not take the agent loop down
            if sys.platform != "win32":
                raise
            self.last_error = "Reading the window failed unexpectedly."
            self.last_stats = {"error": self.last_error}
            log.error("snapshot failed unexpectedly: %s", type(exc).__name__, exc_info=True)
            return ElementTable(frame_seq=seq)

    def act(self, element: Element, action: str, text: str = "") -> ActionResult:
        """Carry out one of ``ELEMENT_ACTIONS`` on an element, without the pointer.

        ``text`` by action:

        * ``set_value``: the text to put in the field (a number for a slider).
        * ``invoke``: usually empty. ``"open"`` asks for the double-click action
          on a row of a classic list (see ``_act_invoke``).
        * ``toggle``: empty flips it; ``"on"`` / ``"off"`` asks for that state.
        * ``expand``: empty flips it; ``"expand"`` / ``"collapse"`` asks for one.
        * ``scroll``: empty brings the element into view; ``"up"``, ``"down"``,
          ``"left"``, ``"right"`` scroll the element (or the nearest container
          that scrolls) by a page, ``"down 3"`` by three wheel notches,
          ``"top"`` / ``"bottom"`` all the way.

        ``needs_drive`` means the control has no way to do this without the
        real pointer or keyboard. A call that the app does not return from in
        about 1.5 s comes back ``ok`` with "still busy" in ``detail``. ``sent``
        on a failure means that the app had the action when it raised, so it may
        have worked: look at the result before saying so or doing it again.
        """
        if action not in ELEMENT_ACTIONS:
            return ActionResult(False, error="bad_command", detail="Unknown element action.")
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return ActionResult(False, error="stale_element", detail="That element is no longer on screen.")
        try:
            ref.sent = False
            return self._submit(lambda ctx: self._act(ctx, element, ref, action, text), ACT_WAIT_S * 2 + 3.0)
        except UIAError as exc:
            return ActionResult(False, error="failed", detail=str(exc), sent=ref.sent)
        except Exception as exc:  # noqa: BLE001 - a bug here must not take the agent loop down
            log.error("element action failed unexpectedly: %s", type(exc).__name__, exc_info=True)
            return ActionResult(False, error="failed", detail="The action failed unexpectedly.", sent=ref.sent)

    def press_by(self, element: Element, pattern: str, text: str = "") -> ActionResult:
        """Press ``element`` by exactly ONE of its own patterns, and no other: "Invoke", "LegacyIAccessible" (its
        default action), "Toggle" (``text`` "on" / "off" asks for that state), "SelectionItem" or "ExpandCollapse"
        (opens what is closed, closes what is open; nothing is sent to a control that says it has nothing to
        expand). Where ``act(…, "invoke")`` goes on to the next pattern when one refuses, this never does: a page
        that carried the first one out and then gave an error would be pressed twice, which undoes a menu or a
        box. ``used`` and ``last_hresult`` say afterwards what the call went to and how it ended."""
        ref = getattr(element, "ref", None)
        if pattern not in PRESS_PATTERNS:
            return ActionResult(False, error="bad_command", detail="Unknown pattern.")
        if not isinstance(ref, _Ref):
            return ActionResult(False, error="stale_element", detail="That element is no longer on screen.")
        try:
            ref.sent, ref.used, self.last_hresult = False, "", 0
            return self._submit(lambda ctx: self._act(ctx, element, ref, "by:" + pattern, text), ACT_WAIT_S * 2 + 3.0)
        except UIAError as exc:
            return ActionResult(False, error="failed", detail=str(exc), sent=ref.sent)
        except Exception as exc:  # noqa: BLE001 - a bug here must not take the agent loop down
            log.error("element press failed unexpectedly: %s", type(exc).__name__, exc_info=True)
            return ActionResult(False, error="failed", detail="The action failed unexpectedly.", sent=ref.sent)

    def is_current(self, element: Element) -> bool:
        """Is the element still on screen, enabled or disabled as it was, and where its snapshot saw it?

        A few pixels of drift are forgiven. ``False`` whenever that cannot be
        established (the window closed, the app is not answering).
        """
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return False
        try:
            return bool(self._submit(lambda ctx: self._is_current(ctx, element, ref), 3.0))
        except Exception:  # noqa: BLE001 - "cannot tell" is "not current"
            return False

    def rect_now(self, element: Element) -> tuple[int, int, int, int] | None:
        """Where this very element is on the screen now, asked of the element itself and not of a new reading of
        its window: after a scroll, or when a page moved, it is the same control by construction, never "the one
        of that name". None: it is gone (a list drew its rows anew), or it cannot be told."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return None

        def ask(ctx: _Ctx) -> tuple[int, int, int, int]:
            r = ref.el.CurrentBoundingRectangle
            return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))

        try:
            rect = self._submit(ask, 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return None
        return rect if rect[2] > 0 and rect[3] > 0 else None

    def on_top(self, element: Element, x: int, y: int, then: Callable[[], Any] | None = None,
               strict: bool = False) -> bool:
        """Is ``element`` what UI Automation finds at screen point ``(x, y)``: the element itself, or something
        inside it? ``strict``: something inside it that a click presses by itself (a button in a card that is one
        link) is not the element: a click there would press that other control. So is anything inside it that
        says it takes a press of its own, whatever its kind and whatever it is called.

        For a click that is sent to a place: it must land on the control and on nothing else. Something else there
        (a menu, a card or a dialog over the control, another window) is ``False``, and so is whatever cannot be
        established. One ``True`` proves nothing for a web page: a Chromium page answers from the tree it has, which
        knows of no cover that is not in it, asks its page in the background, and gives the page's own answer only
        from the next question on (for any point inside what the page found). A busy page answers late. So a caller
        that needs the page's own answer asks at a point beside the control first, sees that answer given for the
        control's point too, and only then believes a ``True`` (``calendar_check.WindowReader.proved``).

        ``then``: called at once when the answer is ``True``, on the thread that asked and before anything else is
        done with the answer, for a caller that acts on it and must not let it grow older.
        """
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return False

        def ask(ctx: _Ctx) -> bool:
            ok = self._on_top(ctx, ref, int(x), int(y), strict)
            if ok and then is not None:
                then()
            return ok

        try:
            return bool(self._submit(ask, 3.0))
        except Exception:  # noqa: BLE001 - "cannot tell" is "not on top"
            return False

    def face(self, hwnd: int, *, page_only: bool = False) -> tuple[list[tuple[str, str]], list[tuple[int, int, int, int]]] | None:
        """What a click sent to window ``hwnd`` must not find changed, in one question to the app: (its controls in view
        as (kind, name): buttons, links, fields, the items of an open menu; where a dialog is open in it (in the page,
        for a browser: its own bars are none), as screen
        rectangles). None when that cannot be established. ``page_only``: in the web page alone.

        A dialog is told by what it says it is (a web page's ``dialog`` or ``alertdialog``, an element UI Automation
        calls a dialog), never by what its buttons are called. Reads only.
        """
        try:
            return self._submit(lambda ctx: self._face(ctx, int(hwnd), page_only), 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return None

    def beside(self, element: Element, limit: int = 8) -> list[tuple[int, int]]:
        """Screen points near a control that lie in what the control is in (its parent, or the parent of that) and in
        no other part of it: bare ground beside the control, the nearest first. ``[]`` when none can be established.

        For asking a web page what is "at a point" (``on_top``): what the page finds at such a point is something
        the control's own place is inside of, and never the control. Reads only.
        """
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return []
        try:
            return self._submit(lambda ctx: self._beside(ctx, ref, int(limit)), 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return []

    def kin(self, element: Element, limit: int = 3) -> list[Element]:
        """What wraps ``element`` at its own place, and what it wraps there: its parents and its children in the raw
        tree whose rectangle is the control's own within a few pixels, the nearest first, up to ``limit``. A web
        page often draws one button as a box in a box, and only one of them takes an action. ``[]`` when none.

        Reads only. Each comes back as an ``Element`` that ``act`` takes; never a field, never a password's.
        """
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return []
        try:
            return self._submit(lambda ctx: self._kin(ctx, ref, int(limit)), 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return []

    @staticmethod
    def _kin(ctx: _Ctx, ref: _Ref, limit: int) -> list[Element]:
        out: list[Element] = []
        try:
            r = ref.el.CurrentBoundingRectangle
            box = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            if box[2] <= box[0] or box[3] <= box[1]:
                return []
            slack = max(6, min(box[2] - box[0], box[3] - box[1]) // 5)

            def same(el: Any) -> tuple[int, int, int, int] | None:
                k = el.CurrentBoundingRectangle
                got = (int(k.left), int(k.top), int(k.right), int(k.bottom))
                return got if all(abs(a - b) <= slack for a, b in zip(got, box)) else None

            def add(el: Any, got: tuple[int, int, int, int]) -> None:
                ct = el.CurrentControlType
                if el.CurrentIsPassword or ct in (CT_EDIT, CT_DOCUMENT) or ct in _SKIP_TYPES:
                    return
                role = _ROLE_BY_TYPE.get(ct, "group")
                rect = (got[0], got[1], got[2] - got[0], got[3] - got[1])
                name = _WS.sub(" ", str(el.CurrentName or "")).strip()[:NAME_MAX]
                out.append(Element(len(out) + 1, role, name, enabled=bool(el.CurrentIsEnabled), rect=rect, screen_rect=rect,
                                   ref=_Ref(el, ref.hwnd, rect, 0, role, name, False)))

            walker = ctx.auto.RawViewWalker
            cursor = walker.GetParentElement(ref.el)
            for _ in range(2):
                got = same(cursor) if cursor else None
                if got is None:
                    break
                add(cursor, got)
                cursor = walker.GetParentElement(cursor)
            cursor = ref.el
            for _ in range(2):
                found = cursor.FindAll(ctx.U.TreeScope_Children, ctx.auto.RawViewCondition)
                nxt = None
                for i in range(min(int(found.Length if found else 0), 8)):
                    child = found.GetElement(i)
                    got = same(child)
                    if got is not None:
                        add(child, got)
                        nxt = child
                        break
                if nxt is None:
                    break
                cursor = nxt
        except (ctx.COMError, OSError, ValueError):
            pass
        return out[:limit]

    def switched(self, element: Element) -> str:
        """"on" or "off" where the control says so itself (its Toggle state, or whether it is selected), "" where it
        says nothing or can not be asked. Reads only."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return ""

        def read(ctx: _Ctx) -> str:
            try:
                p = ctx.pattern(ref.el, "Toggle")
                if p is not None:
                    return "on" if int(p.CurrentToggleState) == 1 else "off"
                p = ctx.pattern(ref.el, "SelectionItem")
                if p is not None:
                    return "on" if bool(p.CurrentIsSelected) else "off"
            except (ctx.COMError, OSError, ValueError):
                pass
            return ""

        try:
            return str(self._submit(read, 2.0) or "")
        except Exception:  # noqa: BLE001 - "cannot tell"
            return ""

    def patterns(self, element: Element) -> list[str]:
        """Which of its own actions ``element`` lists now: of "Invoke", "Toggle", "SelectionItem", "ExpandCollapse"
        and "LegacyIAccessible". Reads only; ``[]`` when that cannot be established."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return []

        def read(ctx: _Ctx) -> list[str]:
            out = []
            for name in ("Invoke", "Toggle", "SelectionItem", "ExpandCollapse", "LegacyIAccessible"):
                try:
                    if ctx.pattern(ref.el, name) is not None:
                        out.append(name)
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    continue
            return out

        try:
            return self._submit(read, 3.0)
        except Exception:  # noqa: BLE001
            return []

    def used(self, element: Element) -> str:
        """The pattern the last ``act`` on this element went to ("Invoke", "LegacyIAccessible", "Toggle",
        "SelectionItem", "ExpandCollapse", "Value"); "" when none did."""
        ref = getattr(element, "ref", None)
        return str(getattr(ref, "used", "") or "") if isinstance(ref, _Ref) else ""

    def states(self, element: Element) -> dict[str, str]:
        """What the control says of itself now, each only where it has that pattern: ``toggle`` ("on", "off",
        "mixed"), ``expanded`` ("closed", "open", "partly", "leaf") and ``selected`` ("on", "off"). Reads only;
        ``{}`` when it says nothing or cannot be asked."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return {}

        def read(ctx: _Ctx) -> dict[str, str]:
            out: dict[str, str] = {}
            for key, pattern, get in (
                    ("toggle", "Toggle", lambda p: {0: "off", 1: "on", 2: "mixed"}.get(int(p.CurrentToggleState), "")),
                    ("expanded", "ExpandCollapse", lambda p: {0: "closed", 1: "open", 2: "partly", 3: "leaf"}.get(
                        int(p.CurrentExpandCollapseState), "")),
                    ("selected", "SelectionItem", lambda p: "on" if bool(p.CurrentIsSelected) else "off")):
                try:
                    p = ctx.pattern(ref.el, pattern)
                    if p is not None:
                        value = get(p)
                        if value:
                            out[key] = value
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    continue
            return out

        try:
            return dict(self._submit(read, 3.0) or {})
        except Exception:  # noqa: BLE001 - "cannot tell"
            return {}

    def facts(self, element: Element) -> dict[str, Any]:
        """What kind of control this is, for finding out why an action did nothing: numbers, yes/no and the
        browser's own short words only, never a name or a value of the page. ``control_type`` (UI Automation's
        number), ``patterns`` (which of its own actions it lists), ``aria_role`` and ``aria`` (the listed state
        words the page gave it: checked, expanded, haspopup, pressed, selected, disabled, hidden, readonly),
        ``default_action`` (the browser's word for what a press does), ``focusable``, ``focused``, ``enabled``,
        ``offscreen``, ``width``, ``height``, ``read_only`` (a field). Reads only; ``{}`` when it is gone."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return {}

        def word(value: Any, limit: int = 24) -> str:
            text = str(value or "").strip().lower()
            return text if re.fullmatch(r"[a-z][a-z \-]{0,%d}" % (limit - 1), text) else ""

        def read(ctx: _Ctx) -> dict[str, Any]:
            el = ref.el
            out: dict[str, Any] = {"patterns": []}
            for name in ("Invoke", "Toggle", "SelectionItem", "ExpandCollapse", "LegacyIAccessible", "Value", "Text",
                         "ScrollItem"):
                try:
                    if ctx.pattern(el, name) is not None:
                        out["patterns"].append(name)
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    continue
            for key, get in (
                    ("control_type", lambda: int(el.CurrentControlType)),
                    ("aria_role", lambda: word(el.CurrentAriaRole)),
                    ("focusable", lambda: bool(el.CurrentIsKeyboardFocusable)),
                    ("focused", lambda: bool(el.CurrentHasKeyboardFocus)),
                    ("enabled", lambda: bool(el.CurrentIsEnabled)),
                    ("offscreen", lambda: bool(el.CurrentIsOffscreen))):
                try:
                    out[key] = get()
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    continue
            try:
                kept = {}
                for pair in str(el.CurrentAriaProperties or "").split(";"):
                    key, _, value = pair.partition("=")
                    if key.strip().lower() in _ARIA_STATES and word(value, 12):
                        kept[key.strip().lower()] = word(value, 12)
                out["aria"] = kept
            except (ctx.COMError, OSError, ValueError, AttributeError):
                pass
            try:
                r = el.CurrentBoundingRectangle
                out["width"], out["height"] = int(r.right - r.left), int(r.bottom - r.top)
            except (ctx.COMError, OSError, ValueError, AttributeError):
                pass
            try:
                legacy = ctx.pattern(el, "LegacyIAccessible")
                if legacy is not None:
                    out["default_action"] = word(legacy.CurrentDefaultAction)
            except (ctx.COMError, OSError, ValueError, AttributeError):
                pass
            try:
                value = ctx.pattern(el, "Value")
                if value is not None and not bool(el.CurrentIsPassword):
                    out["read_only"] = bool(value.CurrentIsReadOnly)
            except (ctx.COMError, OSError, ValueError, AttributeError):
                pass
            return out

        try:
            return dict(self._submit(read, 3.0) or {})
        except Exception:  # noqa: BLE001 - "cannot tell"
            return {}

    def parts_of(self, elements: list[Element], limit: int = 40) -> list[list[tuple[str, tuple]] | None]:
        """For each element of a web page, the parts of the page it is inside of, the nearest first: (kind, key) of
        every parent that the page marks as a form, a search, a dialog or a landmark (navigation, complementary,
        banner, contentinfo, main, region), up to the page itself. ``key`` is the same for the same part. ``[]``:
        it is in no such part. None: that cannot be established (a parent could not be read, or the page was not
        reached within ``limit`` parents), which is not "in no part". Reads only; no name is given.

        Things that stand together (the options of one group) are read once: what a parent is inside of is kept
        for the next element that has the same parent."""
        refs = [getattr(e, "ref", None) for e in elements]
        try:
            return list(self._submit(lambda ctx: self._parts_of(ctx, refs, int(limit)), PARTS_BUDGET_S + 3.0))
        except Exception:  # noqa: BLE001 - "cannot tell"
            return [None for _ in elements]

    @staticmethod
    def _parts_of(ctx: _Ctx, refs: list[Any], limit: int) -> list[list[tuple[str, tuple]] | None]:
        walker = ctx.auto.RawViewWalker
        known: dict[tuple, list[tuple[str, tuple]] | None] = {}  # a parent's key -> the parts from it upwards
        deadline = time.monotonic() + PARTS_BUDGET_S

        def of(ref: Any) -> list[tuple[str, tuple]] | None:
            if getattr(ref, "el", None) is None:
                return None
            seen: list[tuple[tuple, tuple[str, tuple] | None]] = []  # (a parent's key, the part it is, if one)
            found: list[tuple[str, tuple]] | None = None
            try:
                cursor = walker.GetParentElement(ref.el)
                for _ in range(max(1, min(int(limit), 80))):
                    if not cursor or time.monotonic() > deadline:
                        break  # the walk left the tree before it reached the page, or ran out of time
                    key = tuple(cursor.GetRuntimeId() or ())
                    if not key:
                        break
                    if key in known:
                        found = known[key]
                        break
                    if int(cursor.CurrentControlType) == CT_DOCUMENT:
                        found = []
                        break
                    kind = _PART_KINDS.get(str(cursor.CurrentAriaRole or "").strip().lower(), "")
                    seen.append((key, (kind, key) if kind else None))
                    cursor = walker.GetParentElement(cursor)
            except (ctx.COMError, OSError, ValueError, AttributeError):
                found = None
            if found is None:
                for key, _part in seen:
                    known[key] = None
                return None
            above = list(found)
            for key, part in reversed(seen):  # from the page downwards
                if part is not None:
                    above = [part] + above
                known[key] = list(above)
            return list(above)

        return [of(ref) for ref in refs]

    def key_names(self, element: Element) -> dict[str, str]:
        """The keys the element itself says it takes: {"accelerator": "Ctrl+4", "access": "Alt+C"}, each only where
        the app gives one. Reads only; ``{}`` when it gives none or that cannot be established."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return {}

        def read(ctx: _Ctx) -> dict[str, str]:
            out: dict[str, str] = {}
            for key, name in (("accelerator", "CurrentAcceleratorKey"), ("access", "CurrentAccessKey")):
                try:
                    text = _WS.sub(" ", str(getattr(ref.el, name) or "")).strip()[:24]
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    continue
                if text:
                    out[key] = text
            return out

        try:
            return dict(self._submit(read, 3.0) or {})
        except Exception:  # noqa: BLE001
            return {}

    def has_focus(self, element: Element) -> bool | None:
        """Is the keyboard focus on this very element now (the same element, not one like it)? None when that cannot
        be established. Reads only.

        Two readings, and either says yes: the element that has the focus on this desktop is this one; or the element
        says of itself that it has the keyboard focus, which a web page's control says when it is the focused one of
        its page while another window is in front (a key that is posted to the page's window goes to that one)."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return None

        def read(ctx: _Ctx) -> bool | None:
            known = False
            try:
                el = ctx.auto.GetFocusedElement()
                known = True
                if el and ctx.auto.CompareElements(el, ref.el):
                    return True
            except (ctx.COMError, OSError, ValueError):
                pass
            try:
                return bool(ref.el.CurrentHasKeyboardFocus)
            except (ctx.COMError, OSError, ValueError, AttributeError):
                return False if known else None

        try:
            return self._submit(read, 3.0)
        except Exception:  # noqa: BLE001
            return None

    def key_window(self, element: Element) -> int:
        """The window of the element's own program that takes its keys: the nearest thing around it that has a window
        handle of its own, inside the element's top-level window. 0 when there is none. Reads only."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return 0

        def read(ctx: _Ctx) -> int:
            w32 = _w32()
            try:
                walker = ctx.auto.RawViewWalker
                cursor = ref.el
                for _ in range(40):
                    handle = int(cursor.CurrentNativeWindowHandle or 0)
                    if handle:
                        return handle if w32.root(handle) == ref.hwnd else 0
                    cursor = walker.GetParentElement(cursor)
                    if not cursor:
                        break
            except (ctx.COMError, OSError, ValueError):
                pass
            return 0

        try:
            return int(self._submit(read, 3.0) or 0)
        except Exception:  # noqa: BLE001
            return 0

    def parents(self, element: Element, limit: int = 6, page: bool = False) -> list[tuple[str, str]] | None:
        """What ``element`` is inside of, the nearest first: (role, name) of up to ``limit`` of its parents in the raw
        tree, as far as the app tells them. ``[]`` when that cannot be established.

        ``page``: for a control of a web page. The walk stops below the page itself, so the page's title and the
        window's are never among them; a part the page marks as a dialog, a search or a form has that role; and
        what cannot be established is ``None``, which is not "it sits in nothing".

        Reads only. For telling what a control belongs to (an event's own box, a day's column) where its place on
        the screen does not say. The names are for the caller's own judging, in memory: never log them. Nothing of
        a password field is given.
        """
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return None if page else []
        try:
            return list(self._submit(lambda ctx: self._parents(ctx, ref, max(0, min(int(limit), 12)), bool(page)), 3.0))
        except Exception:  # noqa: BLE001 - "cannot tell" is "none known"
            return None if page else []

    def common_parent(self, a: Element, b: Element, limit: int = 6) -> dict[str, Any] | None:
        """The nearest part of a web page that holds both ``a`` and ``b``, looked for up to ``limit`` parents above
        each and never as far as the page itself: ``key`` (the same for the same part), ``up`` (how many parents
        above ``a``), ``role``, ``name`` and ``rect`` (on the screen). None when they share none, or it cannot be
        established. Reads only."""
        ra, rb = getattr(a, "ref", None), getattr(b, "ref", None)
        if not isinstance(ra, _Ref) or not isinstance(rb, _Ref):
            return None
        try:
            return self._submit(lambda ctx: self._common_parent(ctx, ra, rb, max(1, min(int(limit), 12))), 3.0)
        except Exception:  # noqa: BLE001
            return None

    def belongs_to(self, element: Element, holder: Element, limit: int = 8) -> bool:
        """Is ``element`` inside ``holder``, or inside what ``holder`` says it controls (the list of options a
        page's list box opens, which a page may keep elsewhere in itself)? False for whatever cannot be
        established. Reads only."""
        ref, top = getattr(element, "ref", None), getattr(holder, "ref", None)
        if not isinstance(ref, _Ref) or not isinstance(top, _Ref):
            return False
        try:
            return bool(self._submit(lambda ctx: self._belongs_to(ctx, ref, top, max(1, min(int(limit), 16))), 3.0))
        except Exception:  # noqa: BLE001
            return False

    def keys_reach(self, element: Element, hwnd: int) -> bool:
        """Would a key posted to the browser window ``hwnd`` go to ``element``? Stricter than ``has_focus``: with the
        browser in front, the element that has the focus on this desktop must be this very one (a page's field goes
        on saying it has the focus while the user's cursor is in the address bar). With another window in front,
        the element must say it has the keyboard focus and nothing else in that window may say so too. False for
        whatever cannot be established. Reads only."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref) or not hwnd:
            return False
        try:
            return bool(self._submit(lambda ctx: self._keys_reach(ctx, ref, int(hwnd)), 3.0))
        except Exception:  # noqa: BLE001
            return False

    def inside(self, element: Element, limit: int = 60) -> list[dict[str, Any]]:
        """``element`` itself and what is in it, in the raw tree's order, things without a name included (``page_items``
        lists none of those). Each: ``element``; ``up``, the row of what it is in (-1 for the first); ``takes``, whether
        it says that text can be typed in it (an edit box, or a part of a web page that can be edited); ``focusable``;
        ``focused``; ``kinds``, the patterns it lists. ``[]`` when it is gone or cannot be read.

        Reads only. For a box that a page made itself: the page lists a named group, and what in it takes text has no
        name. The names are for the caller's own judging: never log them. Nothing of a password field is given."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return []
        try:
            return list(self._submit(lambda ctx: self._inside(ctx, ref, max(1, min(int(limit), 200))), 3.0))
        except Exception:  # noqa: BLE001 - "cannot tell"
            return []

    @staticmethod
    def _inside(ctx: _Ctx, ref: _Ref, limit: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        gone = (ctx.COMError, OSError, ValueError, AttributeError)

        def add(el: Any, up: int, depth: int) -> None:
            if len(out) >= limit or depth > 10:
                return
            try:
                ct = el.CurrentControlType
                if el.CurrentIsPassword or ct in _SKIP_TYPES:
                    return
                r = el.CurrentBoundingRectangle
                rect = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
                role = _ROLE_BY_TYPE.get(ct, "group")
                name = _WS.sub(" ", "".join(c for c in str(el.CurrentName or "") if c not in _INVISIBLE_MARKS)).strip()[:PAGE_NAME_MAX]
                enabled, focusable, focused = (bool(el.CurrentIsEnabled), bool(el.CurrentIsKeyboardFocusable),
                                               bool(el.CurrentHasKeyboardFocus))
            except gone:
                return
            kinds, takes = [], ct == CT_EDIT
            for kind in ("Value", "Text", "TextEdit", "Invoke", "ExpandCollapse", "SelectionItem"):
                try:
                    got = ctx.pattern(el, kind)
                    if got is None:
                        continue
                    if kind == "Value":
                        kind = "Value, read only" if got.CurrentIsReadOnly else "Value"
                except gone:
                    continue
                kinds.append(kind)
            # (Each run of text in an editable part of a page lists TextEdit too: only what can have the focus takes keys.)
            takes = enabled and focusable and (takes or "Value" in kinds or "TextEdit" in kinds) and "Value, read only" not in kinds
            out.append({"element": Element(len(out) + 1, role, name, enabled=enabled, focused=focused, rect=rect, screen_rect=rect,
                                           ref=_Ref(el, ref.hwnd, rect, 0, role, name, False)),
                        "up": up, "takes": takes, "focusable": focusable, "focused": focused, "kinds": kinds})
            me = len(out) - 1
            try:
                found = el.FindAll(ctx.U.TreeScope_Children, ctx.auto.RawViewCondition)
                children = [found.GetElement(i) for i in range(min(int(found.Length if found else 0), limit))]
            except gone:
                return
            for child in children:
                add(child, me, depth + 1)

        add(ref.el, -1, 0)
        return out

    def is_selected(self, element: Element) -> bool | None:
        """Is this radio button (or tab, or row) the chosen one now? None when it does not say."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return None

        def read(ctx: _Ctx) -> bool | None:
            pattern = ctx.pattern(ref.el, "SelectionItem")
            return None if pattern is None else bool(pattern.CurrentIsSelected)

        try:
            return self._submit(read, 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return None

    def text_direction(self, element: Element) -> str:
        """Which side an element's text lines sit on: "rtl" (against the right edge, as right-to-left or right
        aligned text does), "ltr", "mixed", or "" when it can't be told (no Text pattern, the lines fill the
        box, the window closed).

        Read from where the lines are, not from the Text pattern's direction attributes: Chromium reports
        those as left to right even for ``dir="rtl"`` text (seen in Chrome, Edge and Brave, Dec 2026)."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return ""
        try:
            return str(self._submit(lambda ctx: self._text_direction(ctx, ref), 3.0) or "")
        except Exception:  # noqa: BLE001 - "cannot tell"
            return ""

    def _text_direction(self, ctx: _Ctx, ref: _Ref) -> str:
        text = ctx.pattern(ref.el, "Text")
        if text is None:
            return ""
        box = ref.el.CurrentBoundingRectangle
        left, right = float(box.left), float(box.right)
        rects = list(text.DocumentRange.GetBoundingRectangles() or ())
        return line_side(left, right, [tuple(rects[i:i + 4]) for i in range(0, len(rects) - 3, 4)])

    def full_text(self, element: Element, limit: int = 20000) -> str | None:
        """All of a field's text (a snapshot keeps only its first ``VALUE_MAX`` characters): its Text pattern, else
        its Value. None for a password box or when it can't be read. Line breaks are kept."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref) or ref.secure:
            return None
        try:
            return self._submit(lambda ctx: self._full_text(ctx, ref, limit), 3.0)
        except Exception:  # noqa: BLE001 - "cannot read"
            return None

    def _full_text(self, ctx: _Ctx, ref: _Ref, limit: int) -> str | None:
        try:
            if bool(ref.el.CurrentIsPassword):
                return None
        except (ctx.COMError, OSError, ValueError):
            return None
        text = ctx.pattern(ref.el, "Text")
        raw = None
        if text is not None:
            raw = text.DocumentRange.GetText(int(limit))
        if raw is None:
            value = ctx.pattern(ref.el, "Value")
            raw = value.CurrentValue if value is not None else None
        if raw is None:
            return None
        return _JUNK.sub("", str(raw).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\u0001")
                         ).replace("\u0001", "\n")[:limit]

    def select_text(self, element: Element) -> bool:
        """Select all of an element's text through its Text pattern (no keyboard, no pointer)."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return False
        try:
            return bool(self._submit(lambda ctx: self._select_text(ctx, ref), 3.0))
        except Exception:  # noqa: BLE001
            return False

    def _select_text(self, ctx: _Ctx, ref: _Ref) -> bool:
        text = ctx.pattern(ref.el, "Text")
        if text is None:
            return False
        try:
            ref.el.SetFocus()
        except (ctx.COMError, OSError):
            pass
        text.DocumentRange.Select()
        return True

    def focused_element(self, frame: Frame | None, hwnd: int | None = None) -> Element | None:
        """The element with keyboard focus, if it is inside ``hwnd`` (``None`` = foreground).

        Same field rules as ``snapshot``; ``n`` is 0 because it is not part of a table.
        """
        try:
            return self._submit(lambda ctx: self._focused(ctx, frame, hwnd), 3.0)
        except UIAError:
            return None
        except Exception as exc:  # noqa: BLE001
            if sys.platform != "win32":
                raise
            log.error("focused element lookup failed unexpectedly: %s", type(exc).__name__, exc_info=True)
            return None

    def named(self, frame: Frame, hwnd: int, words: Sequence[str], limit: int = 8) -> list[tuple[Element, bool]]:
        """The window's controls whose names hold one of ``words``, those with the most first, wherever they are:
        (the control, is it out of view). For a thing a job names that a snapshot leaves out: it is scrolled out of view, or past the items
        listed of a long list. Without ``words``: the controls out of view, those that come after what shows first.
        Never a password field. Empty when nothing is found or the window can't be read."""
        try:
            return self._submit(lambda ctx: self._named(ctx, frame, int(hwnd), words, limit), 1.5)
        except Exception as exc:  # noqa: BLE001 - not known: the snapshot is what there is
            log.info("could not look for a control by its name (%s)", type(exc).__name__)
            return []

    def _named(self, ctx: _Ctx, frame: Frame, hwnd: int, words: Sequence[str], limit: int) -> list[tuple[Element, bool]]:
        w32 = _w32()
        if not w32.is_window(hwnd) or w32.pid(hwnd) == os.getpid() or not w32.responsive(hwnd) \
                or self._still_blocked(ctx, hwnd):
            return []
        auto, any_case_part = ctx.auto, 1 | 2  # PropertyConditionFlags: IgnoreCase, MatchSubstring (Windows 10, 1809)
        cond = None
        for word in words:
            one = auto.CreatePropertyConditionEx(ctx.pid["Name"], word, any_case_part)
            cond = one if cond is None else auto.CreateOrCondition(cond, one)
        if cond is None:
            cond = auto.CreateNotCondition(auto.CreatePropertyCondition(ctx.pid["Name"], ""))
        found = auto.ElementFromHandle(hwnd).FindAllBuildCache(ctx.U.TreeScope_Descendants, cond, ctx.req_element)
        whole = (-(1 << 20), -(1 << 20), 1 << 20, 1 << 20)
        state = _WalkState(time.perf_counter() + 0.4, hidden=True)
        els = [found.GetElement(i) for i in range(min(found.Length if found else 0, NODE_CAP))]
        if not words:
            els = _beyond(els)
        parts = [w.lower() for w in words]
        # A word that every row has ("report") must not crowd out the one row that has the others too.
        hits = [sum(p in str(el.CachedName or "").lower() for p in parts) for el in els]
        for i in sorted(range(len(els)), key=lambda i: (-hits[i], i))[:NAMED_LOOKED_AT if words else BEYOND_LOOKED_AT]:
            self._walk(ctx, _OnlyChild(els[i]), hwnd, 1, whole, state, descend=False)
        state.cands = [c for c in state.cands if c.role in _INTERACTIVE_ROLES and c.name and not c.secure and c.enabled]
        most = {c.name: sum(p in c.name.lower() for p in parts) for c in state.cands}
        state.cands = sorted(state.cands, key=lambda c: (-most[c.name], c.order))[:limit]
        table = self._build(ctx, state, [], frame, WindowInfo(hwnd=hwnd), limit, time.perf_counter() + 0.3)
        fx, fy, fw, fh = frame.region
        out = []
        if not words:  # in the page's own order: the table's goes by places, which not every app gives
            at = {c.name: i for i, c in reversed(list(enumerate(state.cands)))}
            table.elements.sort(key=lambda e: at.get(e.name, len(at)))
        for e in table.elements:
            shows = _intersect((e.screen_rect[0], e.screen_rect[1], e.screen_rect[0] + e.screen_rect[2],
                                e.screen_rect[1] + e.screen_rect[3]), (fx, fy, fx + fw, fy + fh))
            out.append((e, shows is None or bool(e.ref.el.CachedIsOffscreen)))
        return sorted(out, key=lambda o: -most.get(o[0].name, 0))

    def browser_tabs(self, hwnd: int, *, budget_s: float = 4.0) -> list[str]:
        """The names of the tabs in browser window ``hwnd``'s own tab strip, in order (a tab's name is its page's
        title, or its address while it loads). The page itself is never entered, so tabs a web page draws are
        not counted. Raises ``UIAError`` when the window cannot be read."""
        return self._submit(lambda ctx: [str(t.CachedName or "") for t in self._browser_tabs(ctx, int(hwnd))], budget_s)

    def browser_tab_ids(self, hwnd: int, *, budget_s: float = 4.0) -> list[tuple[int, ...]]:
        """Each tab's own id in browser window ``hwnd``'s tab strip, in order (its runtime id: the same as long as the
        tab is open, whatever page it shows). No tab is selected and no page is entered. Raises ``UIAError`` when the
        window cannot be read."""
        return self._submit(lambda ctx: [tuple(t.GetRuntimeId() or ()) for t in self._browser_tabs(ctx, int(hwnd))],
                            budget_s)

    def element_id(self, element: Element) -> tuple[int, ...]:
        """An element's runtime id, as ``browser_tab_ids`` gives a tab's; () when it can't be read."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return ()
        try:
            return tuple(self._submit(lambda ctx: ref.el.GetRuntimeId(), 3.0) or ())
        except Exception:  # noqa: BLE001 - "cannot tell"
            return ()

    @staticmethod
    def _browser_tabs(ctx: _Ctx, hwnd: int, limit: int = 3000) -> list[Any]:
        from collections import deque

        req = getattr(ctx, "_req_tabs", None)
        if req is None:
            req = ctx._request(("ControlType", "Name"), ctx.U.TreeScope_Element)
            ctx._req_tabs = req  # type: ignore[attr-defined]
        root = ctx.auto.ElementFromHandle(hwnd)
        if not root:
            raise UIAError("The browser window is gone.")
        walker = ctx.walker
        tabs: list[Any] = []
        queue, seen = deque([root]), 0
        while queue and seen < limit:
            child = walker.GetFirstChildElementBuildCache(queue.popleft(), req)
            while child and seen < limit:
                seen += 1
                ct = int(child.CachedControlType)
                if ct == CT_TABITEM:
                    tabs.append(child)
                elif ct != CT_DOCUMENT:  # a page: its own tabs are not the browser's
                    queue.append(child)
                child = walker.GetNextSiblingElementBuildCache(child, req)
        return tabs

    def browser_tab_front(self, hwnd: int, *, budget_s: float = 4.0) -> tuple[int, int]:
        """(which tab of browser window ``hwnd`` is in front, how many tabs it has): the place in the window's own tab
        strip, from 0, of the one tab that says it is selected; -1 when none says so, or more than one. No name is
        read, and the page is never entered. Read-only. Raises ``UIAError`` when the window cannot be read."""
        return self._submit(lambda ctx: self._browser_tab_front(ctx, int(hwnd)), budget_s)

    @staticmethod
    def _browser_tab_front(ctx: _Ctx, hwnd: int, limit: int = 3000) -> tuple[int, int]:
        from collections import deque

        req = getattr(ctx, "_req_tab_front", None)
        if req is None:
            req = ctx._request(("ControlType",), ctx.U.TreeScope_Element)
            ctx._req_tab_front = req  # type: ignore[attr-defined]
        root = ctx.auto.ElementFromHandle(hwnd)
        if not root:
            raise UIAError("The browser window is gone.")
        walker = ctx.walker
        chosen: list[int] = []
        queue, seen, tabs = deque([root]), 0, 0
        while queue and seen < limit:
            child = walker.GetFirstChildElementBuildCache(queue.popleft(), req)
            while child and seen < limit:
                seen += 1
                ct = int(child.CachedControlType)
                if ct == CT_TABITEM:
                    try:
                        pattern = ctx.pattern(child, "SelectionItem")
                        if pattern is not None and bool(pattern.CurrentIsSelected):
                            chosen.append(tabs)
                    except (ctx.COMError, OSError, ValueError):
                        pass
                    tabs += 1
                elif ct != CT_DOCUMENT:  # a page: its own tabs are not the browser's
                    queue.append(child)
                child = walker.GetNextSiblingElementBuildCache(child, req)
        return (chosen[0] if len(chosen) == 1 else -1), tabs

    def focus_terminal(self, hwnd: int | None = None) -> str:
        """Why the control with keyboard focus in ``hwnd`` (``None`` = foreground) is a terminal's input, or "".

        Read-only and quick: the window's class, then the focused control and up to 16 parents (class, name,
        control type, ARIA role), judged by ``core.safety.terminal_reason``. That finds the terminals built into
        other apps, which the window alone does not show: xterm.js in VS Code, Cursor, Grok Build, the Claude app,
        Hyper or Tabby (its ``xterm-helper-textarea``), an ``aria-roledescription`` of "terminal", a panel
        named "Terminal". "" when focus is in another program or it can't be read."""
        try:
            return str(self._submit(lambda ctx: self._focus_terminal(ctx, hwnd), 3.0) or "")
        except Exception:  # noqa: BLE001 - "cannot tell" is "no sign"; the window's app still counts
            return ""

    def _focus_terminal(self, ctx: _Ctx, hwnd: int | None) -> str:
        from voxling.core.safety import terminal_reason

        w32 = _w32()
        hwnd = int(hwnd or 0) or w32.foreground()
        if not hwnd or not w32.is_window(hwnd):
            return ""
        if terminal_reason((), w32.class_name(hwnd)):
            return "window"
        try:
            el = ctx.auto.GetFocusedElement()
            if not el or int(el.CurrentProcessId) != w32.pid(hwnd):
                return ""
            return terminal_reason(self._terminal_nodes(ctx, el, hwnd))
        except (ctx.COMError, OSError, ValueError):
            return ""

    @staticmethod
    def _terminal_nodes(ctx: _Ctx, el: Any, hwnd: int, depth: int = 16) -> list[dict]:
        """An element and up to ``depth`` - 1 parents, as ``terminal_reason`` reads them, up to the window."""
        walker = ctx.auto.RawViewWalker
        nodes: list[dict] = []
        cursor = el
        for _ in range(depth):
            node: dict[str, str] = {}
            for key, prop in (("class", "CurrentClassName"), ("name", "CurrentName"),
                              ("type", "CurrentLocalizedControlType"), ("role", "CurrentAriaRole")):
                try:
                    node[key] = str(getattr(cursor, prop) or "")[:200]
                except (ctx.COMError, OSError, ValueError, AttributeError):
                    node[key] = ""
            nodes.append(node)
            try:
                if int(cursor.CurrentNativeWindowHandle or 0) == hwnd:
                    break  # the window itself: nothing above it is in this app
            except (ctx.COMError, OSError, ValueError):
                pass
            cursor = walker.GetParentElement(cursor)
            if not cursor:
                break
        return nodes

    def secret_areas(self, hwnd: int) -> SecretScan:
        """Blocking: where a window (and the popups on top of it) has secret fields, for painting them over
        in pictures of the screen (``voxling.win.secret_mask``). One cross-process search for text boxes
        and password boxes, with no values read. It runs on the calling thread, which joins the COM
        apartment the first time: ``SecretMask`` calls it from its own thread, so it never waits behind
        a snapshot. Raises ``UIAError`` (or a COM error) when the window cannot be read."""
        ctx = getattr(self._secret_local, "ctx", None)
        if ctx is None:
            _init_com_thread()
            ctx = _Ctx()
            self._secret_local.ctx = ctx
        return _scan_secrets(ctx, int(hwnd))

    def document_text(self, hwnd: int, max_chars: int = 200_000) -> str:
        """The text of the page (or other document) window ``hwnd`` shows, through the Text pattern of its first
        Document element: what a browser already has on the screen, read without a key press, a selection or the
        clipboard. "" when the window has no readable document (a covered Chromium window exposes none)."""
        try:
            return str(self._submit(lambda ctx: self._document_text(ctx, int(hwnd), int(max_chars)),
                                    HARD_BUDGET_S * 2 + 2.0) or "")
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("document text: %s", exc)
            return ""

    @staticmethod
    def _find_document(ctx: _Ctx, hwnd: int) -> Any:
        """The first Document element of window ``hwnd``, or None. Chromium builds its page tree only once an
        accessibility client has asked its renderer window: that is asked first, then the tree is searched a few
        times while it is built."""
        U = ctx.U
        root = ctx.auto.ElementFromHandle(hwnd)
        if not root:
            return None
        cond = ctx.auto.CreatePropertyCondition(U.UIA_ControlTypePropertyId, U.UIA_DocumentControlTypeId)
        doc = root.FindFirst(U.TreeScope_Descendants, cond)
        if doc:
            return doc
        try:
            renderer = _w32().child_with_class(hwnd, "Chrome_RenderWidgetHostHWND")
            if renderer:
                ctx.auto.ElementFromHandle(renderer)  # the request that switches it on
        except (ctx.COMError, OSError):
            pass
        for pause in (0.15, 0.25, 0.35, 0.5):
            time.sleep(pause)
            doc = root.FindFirst(U.TreeScope_Descendants, cond)
            if doc:
                return doc
        return None

    @staticmethod
    def _document_text(ctx: _Ctx, hwnd: int, max_chars: int) -> str:
        doc = UIAElements._find_document(ctx, hwnd)
        if not doc:
            return ""
        pattern = ctx.pattern(doc, "Text")
        if pattern is None:
            return ""
        return str(pattern.DocumentRange.GetText(max_chars) or "")

    def document_links(self, hwnd: int, limit: int = 800) -> dict[str, Any]:
        """The links of the page window ``hwnd`` shows (its first Document element): ``{"url": the page's
        address, "links": [(text, address, (left, top, right, bottom), offscreen), ...]}``, in the order the
        browser lists them. A link's address is its Value pattern's value (Chrome, Edge, Brave and Firefox give
        the full address there; "" when it has none). Nothing is clicked, focused or scrolled."""
        try:
            return dict(self._submit(lambda ctx: self._document_links(ctx, int(hwnd), int(limit)),
                                     HARD_BUDGET_S * 3 + 3.0) or {})
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("document links: %s", exc)
            return {}

    @staticmethod
    def _document_links(ctx: _Ctx, hwnd: int, limit: int) -> dict[str, Any]:
        U = ctx.U
        doc = UIAElements._find_document(ctx, hwnd)
        if not doc:
            return {}
        page = ""
        try:
            page = str(doc.GetCurrentPropertyValue(ctx.pid["ValueValue"]) or "")
        except (ctx.COMError, OSError, ValueError):
            pass
        req = getattr(ctx, "_req_links", None)
        if req is None:
            req = ctx._request(("Name", "BoundingRectangle", "ValueValue", "IsOffscreen"), U.TreeScope_Element)
            ctx._req_links = req  # type: ignore[attr-defined]
        link = ctx.auto.CreatePropertyCondition(U.UIA_ControlTypePropertyId, U.UIA_HyperlinkControlTypeId)
        found = doc.FindAllBuildCache(U.TreeScope_Descendants, link, req)
        links: list[tuple[str, str, tuple[int, int, int, int], bool]] = []
        for i in range(min(int(found.Length if found else 0), limit)):
            try:
                el = found.GetElement(i)
                r = el.CachedBoundingRectangle
                value = el.GetCachedPropertyValue(ctx.pid["ValueValue"])
                links.append((_WS.sub(" ", str(el.CachedName or "")).strip()[:300],
                              str(value or "").strip()[:2048],
                              (int(r.left), int(r.top), int(r.right), int(r.bottom)), bool(el.CachedIsOffscreen)))
            except (ctx.COMError, OSError, ValueError):
                continue
        return {"url": page, "links": links}

    def document_outline(self, hwnd: int, limit: int = 5000) -> dict[str, Any]:
        """The page window ``hwnd`` shows, as the pieces a person tells its parts by, in the page's own order:
        ``{"url": the page's address, "nodes": [(role, text, address, (left, top, right, bottom), offscreen), ...]}``.
        Roles: "link" (with its address), "text" (a label such as "Sponsored" or "3 days ago"), "button", "menuitem",
        "tab", "field", and the page's landmarks "nav", "main", "banner", "footer", "aside" and "search" (their box is
        the part of the page they hold). Nothing is clicked, focused or scrolled, and no field's value is read."""
        try:
            return dict(self._submit(lambda ctx: self._document_outline(ctx, int(hwnd), int(limit)),
                                     HARD_BUDGET_S * 3 + 3.0) or {})
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("document outline: %s", exc)
            return {}

    @staticmethod
    def _document_outline(ctx: _Ctx, hwnd: int, limit: int) -> dict[str, Any]:
        U, auto = ctx.U, ctx.auto
        doc = UIAElements._find_document(ctx, hwnd)
        if not doc:
            return {}
        page = ""
        try:
            page = str(doc.GetCurrentPropertyValue(ctx.pid["ValueValue"]) or "")
        except (ctx.COMError, OSError, ValueError):
            pass
        landmark_id = int(getattr(U, "UIA_LandmarkTypePropertyId", 30157))
        said_id = int(getattr(U, "UIA_LocalizedLandmarkTypePropertyId", 30158))
        req = getattr(ctx, "_req_outline", None)
        if req is None:
            req = ctx._request(("ControlType", "Name", "BoundingRectangle", "ValueValue", "IsOffscreen", "IsPassword"),
                               U.TreeScope_Element)
            for extra in (landmark_id, said_id):
                try:
                    req.AddProperty(extra)
                except (ctx.COMError, OSError, ValueError):
                    pass
            ctx._req_outline = req  # type: ignore[attr-defined]
        cond = None
        for ct in _OUTLINE_TYPES:
            one = auto.CreatePropertyCondition(ctx.pid["ControlType"], ct)
            cond = one if cond is None else auto.CreateOrCondition(cond, one)
        try:  # a landmark is a group like any other but for this property
            marked = auto.CreateNotCondition(auto.CreatePropertyCondition(landmark_id, 0))
            found = doc.FindAllBuildCache(U.TreeScope_Descendants, auto.CreateOrCondition(cond, marked), req)
        except (ctx.COMError, OSError, ValueError):
            found = doc.FindAllBuildCache(U.TreeScope_Descendants, cond, req)
        nodes: list[tuple[str, str, str, tuple[int, int, int, int], bool]] = []
        for i in range(min(int(found.Length if found else 0), limit)):
            try:
                el = found.GetElement(i)
                ct = el.CachedControlType
                if el.CachedIsPassword:
                    continue
                role = _OUTLINE_ROLES.get(ct, "")
                try:
                    kind = int(el.GetCachedPropertyValue(landmark_id) or 0)
                except (ctx.COMError, OSError, ValueError, TypeError):
                    kind = 0
                if kind:
                    said = ""
                    try:
                        said = str(el.GetCachedPropertyValue(said_id) or "").casefold()
                    except (ctx.COMError, OSError, ValueError, TypeError):
                        pass
                    role = _LANDMARKS.get(kind) or next((r for word, r in _LANDMARK_WORDS if word in said), "") or role
                if not role:
                    continue
                r = el.CachedBoundingRectangle
                value = el.GetCachedPropertyValue(ctx.pid["ValueValue"]) if role == "link" else ""
                nodes.append((role, _WS.sub(" ", str(el.CachedName or "")).strip()[:300], str(value or "").strip()[:2048],
                              (int(r.left), int(r.top), int(r.right), int(r.bottom)), bool(el.CachedIsOffscreen)))
            except (ctx.COMError, OSError, ValueError):
                continue
        return {"url": page, "nodes": nodes}

    def page_items(self, hwnd: int, *, page_only: bool = False, limit: int = 4000) -> "PageItems":
        """Everything window ``hwnd`` names, **whether or not it is in view**: a snapshot leaves out whatever is
        scrolled out of its container (and cuts names to ``NAME_MAX``), so it can never tell "not here" from "further
        down". Names only, whole (up to ``PAGE_NAME_MAX``): never a value, and nothing of a password field.
        ``page_only``: only the web page of a browser window, not the browser's own tabs and buttons.
        Nothing is clicked, focused or scrolled. The elements work with ``act``."""
        try:
            return self._submit(lambda ctx: self._page_items(ctx, int(hwnd), page_only, int(limit)),
                                HARD_BUDGET_S * 3 + 3.0)
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("page items: %s", exc)
            return PageItems(error=str(exc))
        except Exception as exc:  # noqa: BLE001 - a window that went away, no UI Automation
            log.info("page items failed (%s)", type(exc).__name__)
            return PageItems(error="Reading the window failed.")

    @staticmethod
    def _page_items(ctx: _Ctx, hwnd: int, page_only: bool, limit: int) -> "PageItems":
        U, auto = ctx.U, ctx.auto
        w32 = _w32()
        if not w32.is_window(hwnd) or w32.is_iconic(hwnd) or not w32.is_visible(hwnd):
            return PageItems(error="The window is closed or minimised.")
        if not w32.responsive(hwnd):
            return PageItems(error="The app is not responding.")
        doc = UIAElements._find_document(ctx, hwnd)  # also wakes a Chromium page's tree
        if page_only and not doc:
            return PageItems(error="The window shows no page that can be read.")
        root = doc if page_only else auto.ElementFromHandle(hwnd)
        req = getattr(ctx, "_req_items", None)
        if req is None:
            req = ctx._request(("ControlType", "Name", "AutomationId", "BoundingRectangle", "IsEnabled", "IsOffscreen",
                                "IsPassword", "ScrollVerticallyScrollable"), U.TreeScope_Element)
            ctx._req_items = req  # type: ignore[attr-defined]
        named = auto.CreateNotCondition(auto.CreatePropertyCondition(ctx.pid["Name"], ""))
        scrolls = auto.CreatePropertyCondition(ctx.pid["ScrollVerticallyScrollable"], True)
        wanted = auto.CreateOrCondition(named, scrolls)
        try:  # a password box and a field with no name are counted, so that a caller knows the page has them
            for prop, value in (("IsPassword", True), ("ControlType", CT_EDIT),
                                ("ControlType", CT_COMBOBOX)):
                wanted = auto.CreateOrCondition(wanted, auto.CreatePropertyCondition(ctx.pid[prop], value))
        except (ctx.COMError, OSError, ValueError, AttributeError, KeyError):
            wanted = auto.CreateOrCondition(named, scrolls)
        found = root.FindAllBuildCache(U.TreeScope_Descendants, wanted, req)
        total = int(found.Length if found else 0)
        out = PageItems(cut=total > limit)
        if doc:
            try:
                out.url = str(doc.GetCurrentPropertyValue(ctx.pid["ValueValue"]) or "")[:2048]
            except (ctx.COMError, OSError, ValueError):
                pass
            try:
                box = doc.CurrentBoundingRectangle
                out.view = (int(box.left), int(box.top), int(box.right - box.left), int(box.bottom - box.top))
            except (ctx.COMError, OSError, ValueError):
                pass
        for i in range(min(total, limit)):
            try:
                el = found.GetElement(i)
                ct = el.CachedControlType
                if el.CachedIsPassword:
                    out.secure += 1
                    continue
                if ct in _SKIP_TYPES:
                    continue
                r = el.CachedBoundingRectangle
                rect = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
                name = _WS.sub(" ", "".join(c for c in str(el.CachedName or "")
                                            if c not in _INVISIBLE_MARKS)).strip()[:PAGE_NAME_MAX]
                role = _ROLE_BY_TYPE.get(ct, "group")
                if not name and role in ("field", "combobox"):
                    out.unnamed += 1
                can_scroll = bool(el.GetCachedPropertyValue(ctx.pid["ScrollVerticallyScrollable"]))
                enabled, offscreen = bool(el.CachedIsEnabled), bool(el.CachedIsOffscreen)
                aid = str(el.CachedAutomationId or "")
            except (ctx.COMError, OSError, ValueError):
                continue
            item = Element(len(out.items) + 1, role, name, enabled=enabled, rect=rect, screen_rect=rect,
                           automation_id=aid,
                           ref=_Ref(el, hwnd, rect, F_SCROLL if can_scroll else 0, role, name[:NAME_MAX], False))
            if can_scroll:
                out.scrollers.append(item)
            if name:
                out.items.append(item)
                if offscreen:
                    out.offscreen.add(item.n)
        return out

    def scroll_percent(self, element: Element, percent: float | None = None) -> tuple[float, float] | None:
        """Scroll a container (``PageItems.scrollers``) so its view starts at ``percent`` of the way down (None: leave
        it), through its Scroll pattern: no wheel, no key, no pointer. (where it is now in percent, how much of the
        content shows in percent), or None when it can't be scrolled this way."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref):
            return None
        try:
            return self._submit(lambda ctx: self._scroll_percent(ctx, ref, percent), 3.0)
        except Exception:  # noqa: BLE001 - "cannot"
            return None

    @staticmethod
    def _scroll_percent(ctx: _Ctx, ref: _Ref, percent: float | None) -> tuple[float, float] | None:
        pattern = ctx.pattern(ref.el, "Scroll")
        if pattern is None or not pattern.CurrentVerticallyScrollable:
            return None
        if percent is not None:
            pattern.SetScrollPercent(-1.0, max(0.0, min(100.0, float(percent))))
        return float(pattern.CurrentVerticalScrollPercent), float(pattern.CurrentVerticalViewSize)

    def page_scroll(self, hwnd: int, percent: float | None = None, pages: float = 0.0) -> dict[str, Any]:
        """Scroll the page window ``hwnd`` shows, up and down, through the page's own Scroll pattern: no wheel, no key,
        no pointer, and in one step however far it goes. ``percent``: to that place (0 the top, 100 the bottom);
        else ``pages``: that many screens down (negative: up); neither: only read where it is.

        ``{"was": percent before, "at": percent now, "view": how much of the page shows in percent, "inner": True
        when what scrolls is a box inside the page (an app that keeps its page in one), "rect": that box on the
        screen}``; ``{"fits": True}`` when the page says it has nothing to scroll; ``{}`` when it has no such
        pattern (the caller then uses keys or the wheel)."""
        try:
            return dict(self._submit(lambda ctx: self._page_scroll(ctx, int(hwnd), percent, float(pages)),
                                     HARD_BUDGET_S * 2 + 3.0) or {})
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("page scroll: %s", exc)
            return {}
        except Exception as exc:  # noqa: BLE001 - a window that went away
            log.info("page scroll failed (%s)", type(exc).__name__)
            return {}

    @staticmethod
    def _page_scroll(ctx: _Ctx, hwnd: int, percent: float | None, pages: float) -> dict[str, Any]:
        U = ctx.U
        doc = UIAElements._find_document(ctx, hwnd)
        if not doc:
            return {}

        def scrolls(el: Any) -> Any:
            try:
                pattern = ctx.pattern(el, "Scroll")
                return pattern if pattern is not None and pattern.CurrentVerticallyScrollable else None
            except (ctx.COMError, OSError, ValueError):
                return None

        def box(el: Any) -> tuple[int, int, int, int]:
            r = el.CurrentBoundingRectangle
            return int(r.left), int(r.top), int(r.right), int(r.bottom)

        target, pattern = doc, scrolls(doc)
        known = pattern is not None
        if pattern is None:
            try:  # the page keeps what scrolls in a box of its own: the largest one, when it is most of the page
                known = ctx.pattern(doc, "Scroll") is not None
                whole = box(doc)
                found = doc.FindAll(U.TreeScope_Descendants,
                                    ctx.auto.CreatePropertyCondition(ctx.pid["ScrollVerticallyScrollable"], True))
                best = 0.0
                for i in range(min(int(found.Length if found else 0), 40)):
                    el = found.GetElement(i)
                    r = box(el)
                    area = float(max(0, r[2] - r[0]) * max(0, r[3] - r[1]))
                    if area > best and scrolls(el) is not None:
                        best, target = area, el
                full = float(max(1, whole[2] - whole[0]) * max(1, whole[3] - whole[1]))
                pattern = scrolls(target) if best >= 0.4 * full else None
            except (ctx.COMError, OSError, ValueError):
                pattern = None
        if pattern is None:
            return {"fits": True} if known else {}
        try:
            was = float(pattern.CurrentVerticalScrollPercent)
            view = float(pattern.CurrentVerticalViewSize)
            at = was
            if percent is not None or pages:
                if percent is not None:
                    to = float(percent)
                else:  # a screen is ``view`` percent of the page, and 100 percent of the way is all but one screen
                    to = was + pages * view * 100.0 / max(1.0, 100.0 - view)
                to = max(0.0, min(100.0, to))
                pattern.SetScrollPercent(-1.0, to)
                last = None
                for pause in (0.02, 0.04, 0.06, 0.1, 0.15):  # a page that glides there says so while it does
                    time.sleep(pause)
                    at = float(pattern.CurrentVerticalScrollPercent)
                    if at == last and (at != was or abs(to - was) < 0.01):
                        break
                    last = at
            return {"was": was, "at": at, "view": float(pattern.CurrentVerticalViewSize) or view,
                    "inner": target is not doc, "rect": box(target)}
        except (ctx.COMError, OSError, ValueError):
            return {}

    def value_of(self, element: Element) -> str | None:
        """What a field (``page_items``) holds now, through its Value pattern: for reading back what was just put
        there. None when it does not say, and always for a password box, whose value is never read."""
        ref = getattr(element, "ref", None)
        if not isinstance(ref, _Ref) or ref.secure:
            return None

        def read(ctx: _Ctx) -> str | None:
            try:
                if bool(ref.el.CurrentIsPassword):
                    return None
                p = ctx.pattern(ref.el, "Value")
                return None if p is None else str(p.CurrentValue or "")[:VALUE_MAX]
            except (ctx.COMError, OSError, ValueError, AttributeError):
                return None

        try:
            return self._submit(read, 3.0)
        except Exception:  # noqa: BLE001 - "cannot tell"
            return None

    def document_headings(self, hwnd: int, limit: int = 300) -> list[tuple[str, int]]:
        """The headings of the page window ``hwnd`` shows, in page order: ``[(text, level 1-9), ...]`` (the
        HeadingLevel property Chrome, Edge, Brave and Firefox give their h1-h6). [] when none can be read."""
        try:
            return list(self._submit(lambda ctx: self._document_headings(ctx, int(hwnd), int(limit))[0],
                                     HARD_BUDGET_S * 3 + 3.0) or [])
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("document headings: %s", exc)
            return []

    def scroll_to_heading(self, hwnd: int, text: str) -> bool:
        """Scroll the page window ``hwnd`` shows so its heading ``text`` is in view (the heading's ScrollItem
        pattern: no click, key or mouse wheel). False when no such heading can be scrolled to."""
        try:
            return bool(self._submit(lambda ctx: self._scroll_to_heading(ctx, int(hwnd), str(text)),
                                     HARD_BUDGET_S * 3 + 3.0))
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("scroll to heading: %s", exc)
            return False

    def heading_place(self, hwnd: int, text: str) -> tuple[int, int, int, int] | None:
        """Where the heading ``text`` of the page window ``hwnd`` shows stands on the screen now: (left, top, width,
        height), which may lie outside the window when the heading is not in view. Reads only. None when there is
        no such heading or its place cannot be read."""
        try:
            return self._submit(lambda ctx: self._heading_place(ctx, int(hwnd), str(text)), HARD_BUDGET_S * 3 + 3.0)
        except UIAError as exc:
            self.last_error = str(exc)
            log.info("heading place: %s", exc)
            return None

    @staticmethod
    def _document_headings(ctx: _Ctx, hwnd: int, limit: int) -> tuple[list[tuple[str, int]], list[Any]]:
        U = ctx.U
        doc = UIAElements._find_document(ctx, hwnd)
        if not doc:
            return [], []
        level_id = int(getattr(U, "UIA_HeadingLevelPropertyId", 30173))
        none = int(getattr(U, "HeadingLevel_None", 80050))
        req = getattr(ctx, "_req_headings", None)
        if req is None:
            req = ctx.auto.CreateCacheRequest()
            req.AddProperty(ctx.pid["Name"])
            req.AddProperty(level_id)
            req.TreeScope = U.TreeScope_Element
            ctx._req_headings = req  # type: ignore[attr-defined]
        cond = ctx.auto.CreateNotCondition(ctx.auto.CreatePropertyCondition(level_id, none))
        found = doc.FindAllBuildCache(U.TreeScope_Descendants, cond, req)
        out: list[tuple[str, int]] = []
        elements: list[Any] = []
        for i in range(min(int(found.Length if found else 0), limit)):
            try:
                el = found.GetElement(i)
                level = int(el.GetCachedPropertyValue(level_id) or none) - none
                name = _WS.sub(" ", str(el.CachedName or "")).strip()
            except (ctx.COMError, OSError, ValueError, TypeError):
                continue
            if name and 1 <= level <= 9:
                out.append((name[:300], level))
                elements.append(el)
        return out, elements

    @staticmethod
    def _heading_element(ctx: _Ctx, hwnd: int, text: str) -> Any:
        """The page's heading with this text, or None."""
        want = _WS.sub(" ", text).strip().casefold()
        if not want:
            return None
        names, elements = UIAElements._document_headings(ctx, hwnd, 600)
        at = next((i for i, (name, _level) in enumerate(names) if name.casefold() == want), -1)
        if at < 0:  # a heading whose text the page shows with a little more ("History[edit]")
            at = next((i for i, (name, _level) in enumerate(names) if name.casefold().startswith(want)), -1)
        return elements[at] if at >= 0 else None

    @staticmethod
    def _heading_place(ctx: _Ctx, hwnd: int, text: str) -> tuple[int, int, int, int] | None:
        el = UIAElements._heading_element(ctx, hwnd, text)
        if el is None:
            return None
        try:
            r = el.CurrentBoundingRectangle
            rect = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
        except (ctx.COMError, OSError, ValueError, TypeError, AttributeError):
            return None
        return rect if rect[2] > 0 and rect[3] > 0 else None

    @staticmethod
    def _scroll_to_heading(ctx: _Ctx, hwnd: int, text: str) -> bool:
        el = UIAElements._heading_element(ctx, hwnd, text)
        if el is None:
            return False
        try:
            item = ctx.pattern(el, "ScrollItem")
            if item is None:
                return False
            item.ScrollIntoView()
            return True
        except (ctx.COMError, OSError, ValueError):
            return False

    def close(self) -> None:
        """Stop the COM thread. Elements from earlier snapshots become unusable."""
        with self._lock:
            self._closed = True
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.q.put(None)
            worker.thread.join(timeout=2.0)

    # ------------------------------------------------------------------ the COM thread

    def _ensure_worker(self) -> _Worker:
        _w32()  # raises a clear error off Windows
        with self._lock:
            if self._closed:
                raise UIAError("UI Automation has been shut down.")
            worker = self._worker
            if worker is None or not worker.thread.is_alive():
                self._serial += 1
                worker = _Worker(self._serial)
                self._worker = worker
                worker.thread.start()
        if not worker.ready.wait(30.0):
            raise UIAError("UI Automation did not start.")
        if worker.init_error is not None:
            with self._lock:
                if self._worker is worker:
                    self._worker = None
            raise UIAError("UI Automation could not start: %s" % type(worker.init_error).__name__)
        return worker

    def _submit(self, fn: Callable[[_Ctx], Any], budget_s: float) -> Any:
        worker = self._ensure_worker()
        if worker.stuck:
            raise _Busy("An app is not responding to accessibility requests. Try again in a moment.")
        job = _Job(fn)
        worker.q.put(job)
        if not job.started.wait(QUEUE_WAIT_S):
            job.cancelled = True
            raise _Busy("Accessibility is busy with another request. Try again in a moment.")
        if not job.done.wait(budget_s):
            self._abandon(worker)
            raise UIAError("The app did not answer in time. It may not be responding.")
        if job.error is not None:
            if isinstance(job.error, UIAError):
                raise job.error
            if isinstance(job.error, (OSError, getattr(sys.modules.get("comtypes"), "COMError", OSError))):
                log.warning("UI Automation call failed: hresult %08x", _hresult(job.error))
                raise UIAError("The app's accessibility interface returned an error.")
            raise job.error
        return job.result

    def _abandon(self, worker: _Worker) -> None:
        """The thread is stuck inside a provider: let callers move on with a new one."""
        with self._lock:
            self._zombies = [z for z in self._zombies if z.thread.is_alive()]
            if self._worker is not worker:
                return
            if len(self._zombies) >= MAX_ZOMBIE_WORKERS:
                worker.stuck = True  # cleared by the thread itself when it comes back
                return
            worker.abandoned = True
            self._zombies.append(worker)
            self._serial += 1
            fresh = _Worker(self._serial)
            self._worker = fresh
            while True:  # hand queued work to the new thread
                try:
                    pending = worker.q.get_nowait()
                except queue.Empty:
                    break
                if pending is not None:
                    fresh.q.put(pending)
            worker.q.put(None)
            fresh.thread.start()
        log.warning("UI Automation thread replaced after a call ran out of time")

    def _bounded(self, fn: Callable[[], Any], wait_s: float = ACT_WAIT_S) -> tuple[str, Any]:
        """Run a provider call on a helper thread: ("ok", result) | ("error", exc) | ("timeout", None)."""
        with self._lock:
            if self._blocked_actions >= MAX_BLOCKED_ACTIONS:
                return "error", _Busy("The app is still busy with earlier actions.")
            self._blocked_actions += 1
        box: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            initialised = False
            try:
                _init_com_thread()
                initialised = True
                box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                box["error"] = exc
            finally:
                done.set()
                with self._lock:
                    self._blocked_actions -= 1
                if initialised:
                    try:
                        import comtypes

                        comtypes.CoUninitialize()
                    except Exception:  # noqa: BLE001
                        pass

        threading.Thread(target=run, name="voxling-uia-act", daemon=True).start()
        if not done.wait(wait_s):
            return "timeout", None
        if "error" in box:
            return "error", box["error"]
        return "ok", box.get("result")

    def _still_blocked(self, ctx: _Ctx, hwnd: int) -> bool:
        """Is the app still inside the handler of an earlier action of ours?

        While a provider sits in a handler (typically a modal dialog it opened
        from there), UI Automation cannot reach anything on that thread, not
        even the dialog. Asking costs a quarter of a second, so it is only
        asked after an action was left blocked.
        """
        pid = _w32().pid(hwnd)
        if pid not in self._suspect:
            return False
        if ctx.answers_quickly(hwnd):
            del self._suspect[pid]
            return False
        return True

    # ------------------------------------------------------------------ snapshot

    def _empty(self, frame: Frame | None, info: WindowInfo | None, why: str) -> ElementTable:
        self.last_error = why
        self.last_stats = {"error": why, "elements": 0}
        return ElementTable(window=info, frame_seq=frame.seq if frame is not None else 0)

    def _snapshot(self, ctx: _Ctx, frame: Frame | None, hwnd: int | None, limit: int) -> ElementTable:
        t0 = time.perf_counter()
        w32 = _w32()
        hwnd = int(hwnd or 0) or w32.foreground()
        if not hwnd or not w32.is_window(hwnd):
            return self._empty(frame, None, "There is no window to read.")
        info = w32.window_info(hwnd)
        if info.pid == os.getpid():
            return self._empty(frame, info, "Voxling does not act on its own windows.")
        if w32.is_iconic(hwnd):
            return self._empty(frame, info, "The window is minimised.")
        if not w32.is_visible(hwnd) or w32.is_cloaked(hwnd):
            return self._empty(frame, info, "The window is not on screen (hidden, on another desktop, or suspended).")
        if not w32.responsive(hwnd):
            return self._empty(frame, info, "%s is not responding." % (info.app or "The app"))
        if self._still_blocked(ctx, hwnd):
            return self._empty(frame, info, _BLOCKED_TEXT)

        deadline = t0 + HARD_BUDGET_S
        state, popups, problem = self._walk_all(ctx, hwnd, frame, deadline)
        warmed = False
        if not problem and state.live_docs == 0 and time.perf_counter() - t0 < 0.5:
            # Chromium builds its page tree only after a client has asked once.
            last = self._warm.get(hwnd, 0.0)
            if t0 - last > WARM_RETRY_S:
                renderer = w32.child_with_class(hwnd, "Chrome_RenderWidgetHostHWND")
                if renderer:
                    self._warm[hwnd] = t0
                    if len(self._warm) > 64:
                        self._warm = {h: t for h, t in self._warm.items() if w32.is_window(h)}
                    warmed = True
                    try:
                        ctx.auto.ElementFromHandle(renderer)  # the request that switches it on
                    except (ctx.COMError, OSError):
                        pass
                    for pause in (0.12, 0.2, 0.3):
                        time.sleep(pause)
                        again, popups2, problem2 = self._walk_all(ctx, hwnd, frame, deadline)
                        if not problem2 and again.nodes >= state.nodes:
                            state, popups = again, popups2
                        if state.live_docs or time.perf_counter() > deadline - 0.4:
                            break
        if problem and not state.cands:
            return self._empty(frame, info, problem)

        table = self._build(ctx, state, popups, frame, info, limit, deadline + 0.3)
        elapsed = time.perf_counter() - t0
        self.last_error = problem or (
            "The window has more controls than could be read in time." if state.partial else ""
        )
        self.last_stats = {
            "ms": round(elapsed * 1000.0, 1),
            "nodes": state.nodes,
            "calls": state.calls,
            "candidates": len(state.cands),
            "elements": len(table.elements),
            "popups": len(popups),
            "truncated": table.truncated,
            "partial": state.partial,
            "warmed": warmed,
            "errors": state.errors,
        }
        if elapsed > SOFT_BUDGET_S * 2:
            log.info("slow snapshot: %s", self.last_stats)
        return table

    def _walk_all(self, ctx: _Ctx, hwnd: int, frame: Frame | None, deadline: float) -> tuple[_WalkState, list[int], str]:
        """Walk the owned popups, then the window. Returns (state, popup hwnds, problem)."""
        w32 = _w32()
        state = _WalkState(deadline)
        if frame is not None:
            fx, fy, fw, fh = frame.region
            clip = (fx, fy, fx + fw, fy + fh)
        else:
            clip = w32.virtual_screen()
        popups = w32.owned_popups(hwnd)
        walked: list[int] = []
        for popup in popups:
            if not w32.responsive(popup, 200):
                continue
            try:
                root = ctx.auto.ElementFromHandleBuildCache(popup, ctx.req_children)
                state.calls += 1
            except (ctx.COMError, OSError) as exc:
                state.errors += 1
                if _hresult(exc) == _UIA_E_TIMEOUT:
                    return state, walked, "The app is not responding to accessibility requests."
                continue
            walked.append(popup)
            self._root_candidate(ctx, root, popup, clip, state)
            self._walk(ctx, root, popup, 0, clip, state)
        problem = ""
        try:
            root = ctx.auto.ElementFromHandleBuildCache(hwnd, ctx.req_children)
            state.calls += 1
        except (ctx.COMError, OSError) as exc:
            hr = _hresult(exc)
            log.warning("could not read window: hresult %08x", hr)
            if hr == _UIA_E_TIMEOUT:
                problem = "The app is not responding to accessibility requests."
            elif hr == _E_ACCESSDENIED:
                problem = "Windows blocked access to this window. It may be running as administrator."
            elif hr in _STALE_HRESULTS:
                problem = "The window has closed."
            else:
                problem = "This window does not expose its controls."
            return state, walked, problem
        self._walk(ctx, root, hwnd, 1, clip, state)
        return state, walked, problem

    def _root_candidate(self, ctx: _Ctx, root: Any, hwnd: int, clip: tuple[int, int, int, int],
                        state: _WalkState) -> _Cand | None:
        """A dialog or menu on top of the window is listed itself, so the model knows it is open."""
        try:
            ct = root.CachedControlType
            r = root.CachedBoundingRectangle
            name = clean_name(root.CachedName)
        except (ctx.COMError, OSError):
            return None
        vis = _intersect((r.left, r.top, r.right, r.bottom), clip)
        if vis is None:
            return None
        w32 = _w32()
        if ct != CT_MENU:
            if not w32.has_caption(hwnd):
                return None  # a bare drop-down list: its rows speak for themselves
            name = name or clean_name(w32.title(hwnd))
        cand = _Cand()
        cand.el, cand.ct, cand.hwnd, cand.group = root, ct, hwnd, 0
        cand.role = "menu" if ct == CT_MENU else "window"
        cand.name = name
        cand.named = bool(cand.name)
        cand.raw = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        cand.vis = (vis[0], vis[1], vis[2] - vis[0], vis[3] - vis[1])
        cand.tier = TIER_FOCUS
        cand.transparent = True
        state.order += 1
        cand.order = state.order
        state.cands.append(cand)
        return cand

    def _walk(self, ctx: _Ctx, root: Any, hwnd: int, group: int, clip0: tuple[int, int, int, int],
              state: _WalkState, descend: bool = True) -> None:
        """Breadth-first over the control view; ``root`` already has its children cached.

        ``descend=False`` judges the root's children only.
        """
        COMError = ctx.COMError
        P = ctx.pid
        p_inv, p_tog, p_sel = P["IsInvokePatternAvailable"], P["IsTogglePatternAvailable"], P["IsSelectionItemPatternAvailable"]
        p_exp, p_val, p_rng = P["IsExpandCollapsePatternAvailable"], P["IsValuePatternAvailable"], P["IsRangeValuePatternAvailable"]
        p_scr, p_sci = P["IsScrollPatternAvailable"], P["IsScrollItemPatternAvailable"]
        p_txt, p_tstate, p_estate = P["IsTextPatternAvailable"], P["ToggleToggleState"], P["ExpandCollapseExpandCollapseState"]
        p_issel, p_ro, p_rro = P["SelectionItemIsSelected"], P["ValueIsReadOnly"], P["RangeValueIsReadOnly"]
        p_vs, p_hs = P["ScrollVerticallyScrollable"], P["ScrollHorizontallyScrollable"]
        p_tfm = P["IsTransformPatternAvailable"]
        req = ctx.req_children
        cands = state.cands
        perf = time.perf_counter
        # (element with cached children, clip, nearest listed ancestor, its control type, its framework,
        #  the capped container it is inside)
        pending: collections.deque[
            tuple[Any, tuple[int, int, int, int], _Cand | None, int, str, _Box | None]
        ] = collections.deque()
        pending.append((root, clip0, None, 0, "", None))

        while pending:
            if state.nodes >= NODE_CAP:
                state.partial = "nodes"
                break
            if perf() > state.deadline:
                state.partial = "time"
                break
            parent, clip, anc, parent_ct, parent_framework, box = pending.popleft()
            try:
                children = parent.GetCachedChildren()
                count = children.Length if children else 0
            except (COMError, OSError):
                state.errors += 1
                continue
            for index in range(count):
                state.nodes += 1
                try:
                    c = children.GetElement(index)
                    ct = c.CachedControlType
                    if ct in _SKIP_TYPES or (c.CachedIsOffscreen and not state.hidden):
                        continue
                    if parent_ct == CT_COMBOBOX and ct == CT_BUTTON:
                        continue  # the drop-down arrow: the combo box itself opens and closes
                    r = c.CachedBoundingRectangle
                    left, top, right, bottom = r.left, r.top, r.right, r.bottom
                    sized = right > left and bottom > top
                    vis = None
                    if sized:
                        vis = _intersect((left, top, right, bottom), clip)
                        if vis is None:
                            continue  # scrolled out of its container, or off this screen

                    role = _ROLE_BY_TYPE.get(ct, "group")
                    cand: _Cand | None = None
                    enter = descend
                    raw_name: Any = None
                    child_clip = clip
                    child_box = box
                    secure = secret_field(ct, c.CachedIsPassword, c.CachedName, c.CachedAutomationId,
                                          c.CachedHelpText)

                    if secure:
                        # A password field: listed, never read, nothing inside it listed.
                        cand = _Cand()
                        cand.role = "field"
                        cand.secure = True
                        flags = 0
                        if c.GetCachedPropertyValue(p_val):
                            flags |= F_VALUE
                            if c.GetCachedPropertyValue(p_ro):
                                flags |= F_READONLY
                        cand.flags = flags
                        acts = set()
                        if flags & F_VALUE and not flags & F_READONLY:
                            acts.add("set_value")
                        if c.CachedIsKeyboardFocusable:
                            acts.update(("focus", "invoke"))  # pressing a field focuses it
                        cand.actions = frozenset(acts)
                        enter = False
                    elif role == "text" or role == "image":
                        enter = False
                        raw_name = c.CachedName or ""
                        if raw_name and sized and len(raw_name) <= TEXT_RAW_MAX:
                            cand = _Cand()
                            cand.role = role
                            cand.tier = TIER_TEXT if role == "text" else TIER_CONTEXT
                    elif role in _INTERACTIVE_ROLES:
                        cand = _Cand()
                        cand.role = role
                        flags = 0
                        acts = set()
                        states: list[str] = []
                        if c.GetCachedPropertyValue(p_inv):
                            flags |= F_INVOKE
                        if c.GetCachedPropertyValue(p_tog):
                            flags |= F_TOGGLE
                            acts.add("toggle")
                            if role != "radio":
                                ts = c.GetCachedPropertyValue(p_tstate)
                                states.append("checked" if ts == 1 else "mixed" if ts == 2 else "unchecked")
                        if c.GetCachedPropertyValue(p_sel):
                            flags |= F_SELECT
                            acts.add("select")
                            if c.GetCachedPropertyValue(p_issel):
                                states.append("selected")
                        expand_state = 3
                        if c.GetCachedPropertyValue(p_exp):
                            expand_state = c.GetCachedPropertyValue(p_estate)
                            if not isinstance(expand_state, int):
                                expand_state = 3
                            if expand_state != 3:  # not a leaf
                                flags |= F_EXPAND
                                acts.add("expand")
                                states.append("collapsed" if expand_state == 0 else "expanded")
                        framework = ""
                        if role == "row":
                            # The items of a Win32 list box carry no framework of their own.
                            framework = c.CachedFrameworkId or parent_framework
                            if framework in _FLAT_ROW_FRAMEWORKS:
                                flags |= F_CLASSIC  # see _act_invoke: a click selects, it does not open
                                if framework == "Win32":
                                    flags |= F_BRIDGED  # and Invoke would be a real double-click
                        # Only for roles that hold a value: Qt offers the Value pattern on every
                        # control, and on an Explorer row "set value" would rename the file.
                        if role in _VALUE_ROLES or ct == CT_DATAITEM:
                            if c.GetCachedPropertyValue(p_val):
                                flags |= F_VALUE
                                if c.GetCachedPropertyValue(p_ro):
                                    flags |= F_READONLY
                                else:
                                    acts.add("set_value")
                            if role == "slider" and c.GetCachedPropertyValue(p_rng):
                                flags |= F_RANGE
                                if not c.GetCachedPropertyValue(p_rro):
                                    acts.add("set_value")
                            if role == "field" and c.GetCachedPropertyValue(p_txt):
                                flags |= F_TEXT
                        if c.GetCachedPropertyValue(p_sci):
                            flags |= F_SCROLLITEM
                            acts.add("scroll")
                        if role != "window" and c.GetCachedPropertyValue(p_tfm):
                            # An object inside the window that can be moved or resized exactly (a chart,
                            # a shape, a pane); whether it really can is asked when acting.
                            flags |= F_TRANSFORM
                            acts.update(("move_to", "resize"))
                        if c.CachedIsKeyboardFocusable:
                            acts.add("focus")
                        # "invoke" is listed whenever act() has a way to press the control: the Invoke
                        # pattern, the fallback for its role, or (buttons, links, menu items) the
                        # legacy default action, which is only looked up when acting.
                        if (
                            flags & (F_INVOKE | F_TOGGLE | F_SELECT | F_EXPAND)
                            or role in ("button", "link", "menuitem")
                            or (role == "field" and "focus" in acts)
                        ):
                            acts.add("invoke")
                        cand.flags = flags
                        cand.actions = frozenset(acts)
                        cand.state = ", ".join(states)
                        raw_name = c.CachedName or ""
                        if role == "row" and not raw_name and not flags & (F_INVOKE | F_SELECT | F_EXPAND | F_TOGGLE):
                            # A structural list item (an <li> around other content): look inside instead.
                            cand = None
                        # Decide whether anything inside is worth a cross-process call.
                        if ct in _NEVER_ENTER:
                            enter = False
                        elif ct in _ENTER_ONLY_UNNAMED:
                            enter = not raw_name
                        elif ct == CT_COMBOBOX or ct == CT_MENUITEM:
                            enter = expand_state in (1, 2) or (not flags & F_EXPAND and not raw_name) or (
                                ct == CT_COMBOBOX and not flags & F_EXPAND
                            )
                        elif ct == CT_TREEITEM:
                            enter = expand_state in (1, 2) or not c.GetCachedPropertyValue(p_exp)
                        elif ct == CT_LISTITEM or ct == CT_DATAITEM:
                            if raw_name:
                                enter = not flags & F_CLASSIC
                    else:
                        # A container. Listed only when it can be clicked, scrolled or typed into.
                        flags = 0
                        acts = set()
                        scrollable = False
                        if c.GetCachedPropertyValue(p_scr):
                            scrollable = bool(c.GetCachedPropertyValue(p_vs) or c.GetCachedPropertyValue(p_hs))
                        if sized and (scrollable or ct in _CLIP_TYPES) and vis is not None:
                            child_clip = vis
                        if scrollable:
                            flags |= F_SCROLL
                            acts.add("scroll")
                        clickable = False
                        if ct == CT_CUSTOM or ct == CT_GROUP or ct == CT_PANE:
                            # A plain box that can be pressed (a clickable <div>, a custom control).
                            if c.GetCachedPropertyValue(p_inv):
                                flags |= F_INVOKE
                                clickable = True
                        elif ct == CT_MENUBAR and c.CachedAutomationId == "SystemMenuBar":
                            enter = False  # the window's own system menu
                        editable = False
                        if ct == CT_DOCUMENT and c.GetCachedPropertyValue(p_val):
                            flags |= F_VALUE
                            if c.GetCachedPropertyValue(p_ro):
                                flags |= F_READONLY
                            else:
                                editable = True
                        if ct == CT_DOCUMENT and c.GetCachedPropertyValue(p_txt):
                            flags |= F_TEXT
                        capped = group == 1 and ct in _CAP_ITEMS and descend
                        if capped:
                            child_box = _Box(_CAP_ITEMS[ct])
                        if sized and (clickable or scrollable or editable or capped or ct == CT_DOCUMENT
                                      or ct == CT_WINDOW):
                            focusable = bool(c.CachedIsKeyboardFocusable)
                            if clickable or scrollable or editable or focusable or capped or c.CachedName:
                                cand = _Cand()
                                if capped:
                                    cand.box = child_box
                                    cand.box_only = not (clickable or scrollable or editable)
                                if clickable:
                                    acts.add("invoke")
                                    cand.role = "button"  # the role is all the model sees of what a thing can do
                                    cand.tier = TIER_ACTIVE
                                else:
                                    cand.role = role
                                    cand.transparent = True
                                    cand.tier = (TIER_ACTIVE if editable or capped else TIER_UNNAMED if scrollable
                                                 else TIER_CONTEXT)
                                if editable:
                                    acts.add("set_value")
                                if focusable:
                                    acts.add("focus")
                                cand.flags = flags
                                cand.actions = frozenset(acts)

                    if box is not None:
                        # Inside a capped grid, table, list or tree: a few items, plus the focused or
                        # selected one; the rest is neither listed nor entered.
                        counts = cand is not None and cand.role != "text" and cand.role != "image" and (
                            sized and vis is not None and vis[2] - vis[0] >= 3 and vis[3] - vis[1] >= 3)
                        if box.listed >= box.cap:
                            special = bool(c.CachedHasKeyboardFocus) or (
                                cand is not None and bool(cand.flags & F_SELECT) and "selected" in cand.state)
                            if not special:
                                if counts:
                                    box.skipped += 1
                                cand = None
                                enter = False
                        elif counts:
                            box.listed += 1

                    if cand is not None:
                        if not sized and state.hidden and c.CachedIsOffscreen:
                            vis = (0, 0, 0, 0)  # a XAML app (Settings) gives no place for what is scrolled out of view
                        elif not sized or vis is None or vis[2] - vis[0] < 3 or vis[3] - vis[1] < 3:
                            vis = None
                        if vis is None:
                            cand = None  # nothing, or a sliver, of it shows
                        else:
                            if raw_name is None:
                                raw_name = c.CachedName
                            name = clean_name(raw_name)
                            if name and cand.role in _LABELLED_ROLES:
                                name = name.rstrip(":").rstrip()  # "Name:" is the label's punctuation
                            cand.el, cand.ct, cand.hwnd, cand.group = c, ct, hwnd, group
                            cand.name = name
                            cand.named = bool(name)
                            cand.raw = (left, top, right - left, bottom - top)
                            cand.vis = (vis[0], vis[1], vis[2] - vis[0], vis[3] - vis[1])
                            cand.anc = anc
                            if cand.role != "text" and cand.role != "image":
                                cand.enabled = bool(c.CachedIsEnabled)
                                cand.focused = bool(c.CachedHasKeyboardFocus)
                                cand.automation_id = c.CachedAutomationId or ""
                                if not name:
                                    cand.help = clean_name(c.CachedHelpText)
                            state.order += 1
                            cand.order = state.order
                            cands.append(cand)

                    if enter and descend:
                        if perf() > state.deadline:
                            state.partial = "time"
                            continue
                        try:
                            fetched = c.BuildUpdatedCache(req)
                            state.calls += 1
                        except (COMError, OSError) as exc:
                            state.errors += 1
                            if _hresult(exc) == _UIA_E_TIMEOUT:
                                state.partial = "timeout"  # part of the window is not answering
                                state.deadline = min(state.deadline, perf() + 0.2)
                            continue
                        if ct == CT_DOCUMENT:
                            kids = fetched.GetCachedChildren()
                            if kids and kids.Length:
                                state.live_docs += 1
                        next_anc = anc
                        if cand is not None and not cand.transparent:
                            next_anc = cand
                        pending.append((fetched, child_clip, next_anc, ct, c.CachedFrameworkId or parent_framework,
                                        child_box))
                except (COMError, OSError):
                    state.errors += 1
                    continue

    # -- from candidates to the table

    def _build(self, ctx: _Ctx, state: _WalkState, popups: list[int], frame: Frame | None, info: WindowInfo,
               limit: int, value_deadline: float) -> ElementTable:
        w32 = _w32()
        cands = state.cands

        # 1. Text inside a control is that control's label, not a thing of its own.
        dropped: set[int] = set()
        boxes = (CT_CUSTOM, CT_GROUP, CT_PANE)
        for cand in cands:
            if cand.role not in ("text", "image") or cand.anc is None:
                continue
            anc = cand.anc
            if not anc.named:
                anc.kids.append(cand)
            elif anc.ct not in boxes or cand.name.lower() in anc.name.lower():
                dropped.add(id(cand))  # it only repeats the control's own name
        for cand in cands:
            if cand.kids and not cand.named:
                texts = [k for k in cand.kids if k.role == "text"] or cand.kids
                if cand.ct in boxes and len(texts) > 3:
                    continue  # a big clickable area: its texts stand for themselves
                used = texts[:3]
                joined = clean_name(" ".join(k.name for k in used))
                if joined:
                    cand.name = joined
                    # A small control's texts are its label; a big one's remaining texts stay listed.
                    for kid in (cand.kids if len(texts) <= 4 else used):
                        dropped.add(id(kid))
        live = [c for c in cands if id(c) not in dropped]

        # 2. Names for what is still unnamed: help text, the labelling element, a label beside it, the id.
        lookups = 0
        texts = [c for c in live if c.role == "text"]
        for cand in live:
            if cand.name or cand.role in ("text", "image"):
                continue
            if cand.help:
                cand.name = cand.help
                continue
            if cand.role in _LABELLED_ROLES or cand.role in ("checkbox", "radio"):
                if lookups < 24 and time.perf_counter() < value_deadline:
                    lookups += 1
                    cand.name = self._labelled_by(ctx, cand.el)
                if not cand.name and cand.role in _LABELLED_ROLES:
                    cand.name = _label_beside(cand, texts)
                    cand.labelled = bool(cand.name)
            if not cand.name:
                cand.name = _name_from_id(cand.automation_id)

        # 2b. A capped grid, table, list or tree says how big it is and that items were left out.
        boxed: list[_Cand] = []
        for cand in live:
            if cand.box is None:
                boxed.append(cand)
                continue
            described = self._describe_box(ctx, cand, value_deadline)
            if cand.box_only and not described:
                continue  # nothing to scroll, press or name, and nothing left out: it says nothing
            boxed.append(cand)
        live = boxed

        # 3. Drop what says nothing, what is listed twice, and what a popup covers.
        popup_rects = [w32.rect(p) for p in popups]
        window_enabled = {info.hwnd: w32.is_enabled(info.hwnd)}
        seen: set[tuple[str, str, Rect]] = set()
        kept: list[_Cand] = []
        for cand in live:
            if not cand.name:
                if cand.transparent and cand.flags & F_SCROLL:
                    pass  # something to scroll needs no name
                elif cand.role == "menu" and cand.group == 0:
                    pass  # an open menu
                elif cand.role in ("text", "image", "row", "window", "group") or cand.tier == TIER_CONTEXT:
                    continue
                elif cand.role == "button" and cand.ct in boxes:
                    continue  # a clickable box with no label: the model could not tell what it is
            key = (cand.role, cand.name, cand.vis if cand.vis[2] else cand.order)  # without a place: each its own
            if key in seen:
                continue
            seen.add(key)
            if cand.group == 1 and popup_rects:
                cx, cy = cand.vis[0] + cand.vis[2] // 2, cand.vis[1] + cand.vis[3] // 2
                if any(px <= cx < px + pw and py <= cy < py + ph for px, py, pw, ph in popup_rects):
                    continue
            if cand.hwnd not in window_enabled:
                window_enabled[cand.hwnd] = w32.is_enabled(cand.hwnd)
            if not window_enabled[cand.hwnd] and cand.role not in ("text", "image"):
                cand.enabled = False  # the window is blocked by a modal dialog
            if cand.role not in ("text", "image") and not cand.transparent or cand.tier == TIER_ACTIVE:
                if cand.focused:
                    cand.tier = TIER_FOCUS
                elif not cand.enabled:
                    cand.tier = TIER_DISABLED
                elif not cand.name:
                    cand.tier = TIER_UNNAMED
                elif cand.group == 0:
                    cand.tier = TIER_FOCUS
                else:
                    cand.tier = TIER_ACTIVE
            elif cand.group == 0 and cand.role == "text":
                cand.tier = TIER_ACTIVE  # what a dialog says matters as much as its buttons
            kept.append(cand)

        # 4. Over the limit: enabled controls first, then the rest, then text.
        limit = max(1, int(limit))
        truncated = bool(state.partial)
        if len(kept) > limit:
            kept = _cut(kept, limit)
            truncated = True

        # 5. Reading order: popups (they are on top), then the window.
        ordered: list[_Cand] = []
        for popup in popups:
            mine = [c for c in kept if c.group == 0 and c.hwnd == popup]
            # The popup itself first ("window: Save changes?"), then what is in it.
            ordered += [c for c in mine if c.transparent and c.tier == TIER_FOCUS]
            ordered += reading_order([c for c in mine if not (c.transparent and c.tier == TIER_FOCUS)], lambda c: c.vis)
        ordered += reading_order([c for c in kept if c.group == 1], lambda c: c.vis)

        # 6. Values, only for what is listed and never for password fields.
        reads = 0
        for cand in _value_order(ordered):
            if cand.secure or not cand.flags & (F_VALUE | F_RANGE | F_TEXT):
                continue
            if reads >= VALUE_CAP or time.perf_counter() > value_deadline:
                break
            reads += 1
            cand.value = self._read_value(ctx, cand)
        state.calls += reads + lookups

        elements: list[Element] = []
        for number, cand in enumerate(ordered, start=1):
            value: str | None
            if cand.secure:
                value = None
            elif cand.value is not None and (cand.value or not cand.state):
                value = cand.value
                if cand.value and "expanded" in cand.state:
                    value = "%s, expanded" % cand.value
            else:
                value = cand.state or None
            if frame is not None:
                fx, fy, fw, fh = frame.rect_from_screen(cand.vis)
                rect = (fx, fy, max(1, fw), max(1, fh))
            else:
                rect = cand.vis
            elements.append(
                Element(
                    n=number,
                    role=cand.role,
                    name=cand.name,
                    value=value,
                    enabled=cand.enabled,
                    focused=cand.focused,
                    rect=rect,
                    screen_rect=cand.vis,
                    actions=cand.actions,
                    secure=cand.secure,
                    automation_id=cand.automation_id,
                    ref=_Ref(cand.el, cand.hwnd, cand.raw, cand.flags, cand.role, cand.name, cand.secure),
                )
            )
        return ElementTable(
            elements=elements, window=info, frame_seq=frame.seq if frame is not None else 0, truncated=truncated,
            scrolls=any(c.flags & F_SCROLL for c in cands),
        )

    def _describe_box(self, ctx: _Ctx, cand: _Cand, deadline: float) -> bool:
        """Put "grid, 1048576 rows, 16384 columns, 8 shown, more not listed" in the state of a capped container.

        True when there is something to say (a size from the Grid pattern, or items left out).
        """
        box = cand.box
        assert box is not None
        parts = [_CAP_WORDS.get(cand.ct, cand.role)]
        sized = False
        if cand.ct in (CT_DATAGRID, CT_TABLE) or box.skipped:
            if time.perf_counter() < deadline:
                for key, word in (("GridRowCount", "rows"), ("GridColumnCount", "columns")):
                    try:
                        count = cand.el.GetCurrentPropertyValue(ctx.pid[key])
                    except (ctx.COMError, OSError, ValueError):
                        break
                    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                        parts.append("%d %s" % (count, word))
                        sized = True
        if box.skipped:
            parts.append("%d shown, more not listed" % box.listed)
        if not sized and not box.skipped:
            return False
        cand.state = ", ".join(parts)
        return True

    def _labelled_by(self, ctx: _Ctx, el: Any) -> str:
        try:
            label = el.CachedLabeledBy
            if not label:
                return ""
            try:
                return clean_name(label.CachedName)
            except (ctx.COMError, OSError):
                return clean_name(label.CurrentName)
        except (ctx.COMError, OSError, ValueError):
            return ""

    def _read_value(self, ctx: _Ctx, cand: _Cand) -> str | None:
        """The current value of a listed, non-secure field (one cross-process call)."""
        el = cand.el
        try:
            if cand.flags & F_RANGE and not cand.flags & F_VALUE:
                number = el.GetCurrentPropertyValue(ctx.pid["RangeValueValue"])
                return "%g" % number if isinstance(number, (int, float)) else None
            if cand.flags & F_VALUE:
                text = el.GetCurrentPropertyValue(ctx.pid["ValueValue"])
                if isinstance(text, str) and (text or not cand.flags & F_TEXT):
                    return _clean_value(text)
            if cand.flags & F_TEXT:
                pattern = ctx.pattern(el, "Text")
                if pattern is not None:
                    return _clean_value(pattern.DocumentRange.GetText(VALUE_MAX))
        except (ctx.COMError, OSError, ValueError):
            return None
        return None

    # ------------------------------------------------------------------ is_current / focus

    def _live(self, ctx: _Ctx, ref: _Ref) -> tuple[Rect, bool, bool]:
        """Uncached (rect, enabled, offscreen) of an element; raises COMError when it is gone."""
        fresh = ref.el.BuildUpdatedCache(ctx.req_probe)
        r = fresh.CachedBoundingRectangle
        return (
            (r.left, r.top, r.right - r.left, r.bottom - r.top),
            bool(fresh.CachedIsEnabled),
            bool(fresh.CachedIsOffscreen),
        )

    def _is_current(self, ctx: _Ctx, element: Element, ref: _Ref) -> bool:
        w32 = _w32()
        if not w32.is_window(ref.hwnd) or not w32.is_visible(ref.hwnd) or w32.is_iconic(ref.hwnd):
            return False
        if not w32.responsive(ref.hwnd) or self._still_blocked(ctx, ref.hwnd):
            return False
        try:
            rect, enabled, offscreen = self._live(ctx, ref)
        except (ctx.COMError, OSError):
            return False
        if offscreen or rect[2] <= 0 or rect[3] <= 0:
            return False
        if ref.role not in ("text", "image") and (enabled and w32.is_enabled(ref.hwnd)) != element.enabled:
            return False
        return all(abs(a - b) <= RECT_TOLERANCE for a, b in zip(rect, ref.raw))

    @staticmethod
    def _on_top(ctx: _Ctx, ref: _Ref, x: int, y: int, strict: bool = False) -> bool:
        try:
            cursor = ctx.auto.ElementFromPoint(ctx.U.tagPOINT(x, y))
            walker = ctx.auto.RawViewWalker
            for _ in range(24):  # the control itself, or one of the few things inside it
                if not cursor:
                    return False
                if ctx.auto.CompareElements(cursor, ref.el):
                    return True
                if strict and (_ROLE_BY_TYPE.get(cursor.CurrentControlType, "") in PRESSED_INSIDE
                               or UIAElements._presses_itself(ctx, cursor)):
                    # Another control lies at the point, inside this one: the click would press it, whatever it is
                    # called and whatever kind it says it is. Only the element itself is the element (second
                    # review, 31 Dec 2026: a button in a card with the card's own name was pressed, and so was an
                    # inner group or picture that takes a press of its own).
                    return False
                cursor = walker.GetParentElement(cursor)
        except (ctx.COMError, OSError, ValueError):
            return False
        return False

    @staticmethod
    def _presses_itself(ctx: _Ctx, el: Any) -> bool:
        """Does this element say it takes a press of its own (it can be invoked, toggled or opened), whatever kind
        it is? Words and pictures inside a link say no: a click on them is the link's."""
        for name in ("IsInvokePatternAvailable", "IsTogglePatternAvailable", "IsExpandCollapsePatternAvailable"):
            try:
                if bool(el.GetCurrentPropertyValue(ctx.pid[name])):
                    return True
            except (ctx.COMError, OSError, ValueError, KeyError):
                continue
        return False

    @staticmethod
    def _in_a_page(ctx: _Ctx, el: Any) -> bool:
        """Is this element of a Chromium window part of a page, and not of the browser's own frame? A browser calls
        its own bars "dialogs" too (25 Dec 2026: an info bar under Brave's address bar is an alert dialog to Windows,
        and nothing that is open over the page). In an app that is no Chromium there is no such frame: True."""
        try:
            if str(el.CurrentFrameworkId or "") != "Chrome":
                return True
            walker = ctx.auto.RawViewWalker
            node = el
            for _ in range(80):
                node = walker.GetParentElement(node)
                if not node:
                    return False
                if int(node.CurrentControlType) == CT_DOCUMENT:
                    return True
        except (ctx.COMError, OSError, ValueError):
            pass
        return True  # what cannot be established is a dialog

    @staticmethod
    def _face(ctx: _Ctx, hwnd: int, page_only: bool) -> tuple[list[tuple[str, str]], list[tuple[int, int, int, int]]] | None:
        U, auto = ctx.U, ctx.auto
        w32 = _w32()
        if not w32.is_window(hwnd) or w32.is_iconic(hwnd) or not w32.is_visible(hwnd):
            return None
        try:
            doc = UIAElements._find_document(ctx, hwnd) if page_only else None
            if page_only and not doc:
                return None
            root = doc if page_only else auto.ElementFromHandle(hwnd)
            kind, aria = ctx.pid["ControlType"], int(getattr(U, "UIA_AriaRolePropertyId", 30101))
            is_dialog = int(getattr(U, "UIA_IsDialogPropertyId", 30174))
            # What UI Automation itself calls modal: the window pattern's IsModal, and ``aria-modal`` where a page's
            # says it and the browser hands it on (in the element's ARIA properties, as "modal=true").
            is_modal = int(getattr(U, "UIA_WindowIsModalPropertyId", 30077))
            aria_more = int(getattr(U, "UIA_AriaPropertiesPropertyId", 30102))
            cond = None
            for prop, value in [(kind, ct) for ct in _FACE_TYPES] + [(aria, "dialog"), (aria, "alertdialog"), (is_dialog, True),
                                                                      (is_modal, True), (aria_more, "modal=true")]:
                try:
                    if prop == aria_more:  # anywhere in that text (PropertyConditionFlags_MatchSubstring, 2)
                        one = auto.CreatePropertyConditionEx(prop, value, 2)
                    else:
                        one = auto.CreatePropertyCondition(prop, value)
                except (ctx.COMError, OSError, ValueError, AttributeError):  # a property this Windows does not know
                    continue
                cond = one if cond is None else auto.CreateOrCondition(cond, one)
            req = auto.CreateCacheRequest()
            for prop in (kind, ctx.pid["Name"], ctx.pid["IsOffscreen"], ctx.pid["BoundingRectangle"], aria):
                req.AddProperty(prop)
            known = []
            for prop in (is_dialog, is_modal):
                try:
                    req.AddProperty(prop)
                    known.append(prop)
                except (ctx.COMError, OSError, ValueError):
                    pass
            req.TreeScope = U.TreeScope_Element
            found = root.FindAllBuildCache(U.TreeScope_Descendants, cond, req)
            controls: list[tuple[str, str]] = []
            dialogs: list[tuple[int, int, int, int]] = []
            for i in range(min(int(found.Length if found else 0), 4000)):
                try:
                    el = found.GetElement(i)
                    if el.CachedIsOffscreen:
                        continue
                    ct = int(el.CachedControlType)
                    r = el.CachedBoundingRectangle
                    rect = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
                    role = str(el.GetCachedPropertyValue(aria) or "")
                    name = _WS.sub(" ", str(el.CachedName or "")).strip()[:PAGE_NAME_MAX]
                    says = any(el.GetCachedPropertyValue(prop) is True for prop in known)
                except (ctx.COMError, OSError, ValueError):
                    continue
                if rect[2] <= 0 or rect[3] <= 0:
                    continue
                if says or ct not in _FACE_TYPES or role in ("dialog", "alertdialog") or (ct == CT_WINDOW and role):
                    if rect[2] >= 40 and rect[3] >= 30 and (page_only or UIAElements._in_a_page(ctx, el)):
                        dialogs.append(rect)
                    continue
                if ct != CT_WINDOW:
                    controls.append((_ROLE_BY_TYPE.get(ct, "group"), name))
            return controls, dialogs
        except (ctx.COMError, OSError, ValueError, KeyError):
            return None

    @staticmethod
    def _beside(ctx: _Ctx, ref: _Ref, limit: int) -> list[tuple[int, int]]:
        try:
            r = ref.el.CurrentBoundingRectangle
            x, y, w, h = int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)
            if w <= 0 or h <= 0:
                return []
            cx, cy = x + w // 2, y + h // 2
            around = [(px, py) for d in (3, 8, 16, 32, 64, 128) for px, py in (
                (x - d, cy), (x + w - 1 + d, cy), (cx, y - d), (cx, y + h - 1 + d),
                (x - d, y - d), (x + w - 1 + d, y - d), (x - d, y + h - 1 + d), (x + w - 1 + d, y + h - 1 + d))]
            walker = ctx.auto.RawViewWalker
            out: list[tuple[int, int]] = []
            node = ref.el
            for _ in range(4):
                parent = walker.GetParentElement(node)
                if not parent:
                    break
                pr = parent.CurrentBoundingRectangle
                if not (pr.left <= cx < pr.right and pr.top <= cy < pr.bottom):
                    node = parent  # the control hangs out of it: what a page finds there need not hold the control
                    continue
                found = parent.FindAll(ctx.U.TreeScope_Children, ctx.auto.RawViewCondition)
                kids = []
                for i in range(min(int(found.Length if found else 0), 300)):
                    k = found.GetElement(i).CurrentBoundingRectangle
                    kids.append((k.left, k.top, k.right, k.bottom))
                for px, py in around:
                    if pr.left < px < pr.right - 1 and pr.top < py < pr.bottom - 1 and (px, py) not in out \
                            and not any(a <= px < c and b <= py < d for a, b, c, d in kids):
                        out.append((px, py))
                        if len(out) >= limit:
                            return out
                node = parent
            return out
        except (ctx.COMError, OSError, ValueError):
            return []

    @staticmethod
    def _parents(ctx: _Ctx, ref: _Ref, limit: int, page: bool = False) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        try:
            walker = ctx.auto.RawViewWalker
            cursor = walker.GetParentElement(ref.el)
            for _ in range(limit):
                if not cursor:
                    break
                try:
                    kind = int(cursor.CurrentControlType)
                    if page and kind == CT_DOCUMENT:
                        break  # the page itself: its title, and the window's, are not what the control sits in
                    role = _ROLE_BY_TYPE.get(kind, "group")
                    if page:
                        role = _PAGE_PART.get(str(cursor.CurrentAriaRole or "").strip().lower(), role)
                    name = "" if cursor.CurrentIsPassword else _WS.sub(" ", str(cursor.CurrentName or "")).strip()[:PAGE_NAME_MAX]
                except (ctx.COMError, OSError, ValueError):
                    role, name = "group", ""
                out.append((role, name))
                cursor = walker.GetParentElement(cursor)
        except (ctx.COMError, OSError, ValueError):
            if page:
                raise  # for a web page "could not be read" is not "it sits in nothing"
        return out

    @staticmethod
    def _common_parent(ctx: _Ctx, a: _Ref, b: _Ref, limit: int) -> dict[str, Any] | None:
        """The nearest thing both elements are inside of, below the page itself: its key, role, name and place."""
        try:
            walker = ctx.auto.RawViewWalker

            def chain(ref: _Ref) -> list[Any]:
                found: list[Any] = []
                cursor = walker.GetParentElement(ref.el)
                while cursor and len(found) < limit:
                    if int(cursor.CurrentControlType) == CT_DOCUMENT:
                        break
                    found.append(cursor)
                    cursor = walker.GetParentElement(cursor)
                return found

            others = chain(b)
            for up, mine in enumerate(chain(a)):
                if any(ctx.auto.CompareElements(mine, other) for other in others):
                    r = mine.CurrentBoundingRectangle
                    return {"key": tuple(mine.GetRuntimeId() or ()), "up": up,
                            "role": _PAGE_PART.get(str(mine.CurrentAriaRole or "").strip().lower(),
                                                   _ROLE_BY_TYPE.get(int(mine.CurrentControlType), "group")),
                            "name": _WS.sub(" ", str(mine.CurrentName or "")).strip()[:PAGE_NAME_MAX],
                            "rect": (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))}
        except (ctx.COMError, OSError, ValueError, AttributeError):
            return None
        return None

    @staticmethod
    def _belongs_to(ctx: _Ctx, ref: _Ref, holder: _Ref, limit: int) -> bool:
        try:
            owners = [holder.el]
            try:
                said = holder.el.CurrentControllerFor  # the list a page's list box says it opens
                owners += [said.GetElement(i) for i in range(min(int(said.Length if said else 0), 4))]
            except (ctx.COMError, OSError, ValueError, AttributeError):
                pass
            walker = ctx.auto.RawViewWalker
            cursor = walker.GetParentElement(ref.el)
            for _ in range(limit):
                if not cursor or int(cursor.CurrentControlType) == CT_DOCUMENT:
                    return False
                if any(ctx.auto.CompareElements(cursor, owner) for owner in owners):
                    return True
                cursor = walker.GetParentElement(cursor)
        except (ctx.COMError, OSError, ValueError, AttributeError):
            return False
        return False

    @staticmethod
    def _keys_reach(ctx: _Ctx, ref: _Ref, hwnd: int) -> bool:
        w32 = _w32()
        try:
            if w32.foreground() == int(hwnd):
                # The browser is in front: what has the focus on this desktop is known, and it is this or it is not
                # (the address bar the user clicked into is not this, whatever the page's field says of itself).
                el = ctx.auto.GetFocusedElement()
                return bool(el) and bool(ctx.auto.CompareElements(el, ref.el))
            if not bool(ref.el.CurrentHasKeyboardFocus):
                return False
            cond = ctx.auto.CreatePropertyCondition(
                int(getattr(ctx.U, "UIA_HasKeyboardFocusPropertyId", 30008)), True)
            found = ctx.auto.ElementFromHandle(hwnd).FindAll(ctx.U.TreeScope_Descendants, cond)
            for i in range(min(int(found.Length if found else 0), 16)):
                if not ctx.auto.CompareElements(found.GetElement(i), ref.el):
                    return False  # something else in that window says it has the keys too: it may get them
            return True
        except (ctx.COMError, OSError, ValueError, AttributeError):
            return False

    def _focused(self, ctx: _Ctx, frame: Frame | None, hwnd: int | None) -> Element | None:
        w32 = _w32()
        hwnd = int(hwnd or 0) or w32.foreground()
        if not hwnd or not w32.is_window(hwnd) or w32.pid(hwnd) == os.getpid():
            return None
        try:
            el = ctx.auto.GetFocusedElementBuildCache(ctx.req_element)
            if not el:
                return None
            # Which top-level window is it in?
            cursor, top = el, 0
            for _ in range(40):
                handle = int(cursor.CachedNativeWindowHandle or 0)
                if handle:
                    top = w32.root(handle)
                    break
                cursor = ctx.walker.GetParentElementBuildCache(cursor, ctx.req_parent)
                if not cursor:
                    break
            if not top:
                return None
            if top != hwnd and top not in w32.owned_popups(hwnd):
                return None
            # Run it through the same rules as a snapshot, as an only child.
            if frame is not None:
                fx, fy, fw, fh = frame.region
                clip = (fx, fy, fx + fw, fy + fh)
            else:
                clip = w32.virtual_screen()
            state = _WalkState(time.perf_counter() + 0.5)
            self._walk(ctx, _OnlyChild(el), top, 1, clip, state, descend=False)
            mine = [c for c in state.cands if c.el is el]
            if not mine:
                return None
            cand = mine[0]
            state.cands = [cand]
            cand.anc = None
            info = WindowInfo(hwnd=hwnd)
            table = self._build(ctx, state, [], frame, info, 1, time.perf_counter() + 0.5)
            if not table.elements:
                return None
            found = table.elements[0]
            found.n = 0
            return found
        except (ctx.COMError, OSError, ValueError):
            return None

    # ------------------------------------------------------------------ act

    def _act(self, ctx: _Ctx, element: Element, ref: _Ref, action: str, text: str) -> ActionResult:
        w32 = _w32()
        label = ('"%s"' % ref.name) if ref.name else "the %s" % ref.role
        if not w32.is_window(ref.hwnd):
            return ActionResult(False, error="stale_element", detail="The window has closed.")
        if not w32.responsive(ref.hwnd):
            return ActionResult(False, error="failed", detail="The app is not responding.")
        if self._still_blocked(ctx, ref.hwnd):
            return ActionResult(
                False, error="needs_drive",
                detail="The app is still busy with the last action; a dialog may be waiting for an answer.",
            )
        try:
            _rect, enabled, _offscreen = self._live(ctx, ref)
        except (ctx.COMError, OSError) as exc:
            return self._failure(exc, label)
        self._timed_out = False
        result = self._dispatch(ctx, ref, action, text, label, enabled)
        if self._timed_out:
            self._suspect[w32.pid(ref.hwnd)] = time.monotonic()
            if len(self._suspect) > 32:
                self._suspect.pop(next(iter(self._suspect)))
        return result

    def _dispatch(self, ctx: _Ctx, ref: _Ref, action: str, text: str, label: str, enabled: bool) -> ActionResult:
        w32 = _w32()
        if action != "scroll":
            if not enabled:
                return ActionResult(False, error="element_disabled", detail="%s is disabled." % _cap(label))
            if not w32.is_enabled(ref.hwnd):
                return ActionResult(
                    False, error="element_disabled", detail="The window is blocked by a dialog that is open."
                )

        if action.startswith("by:"):
            return self._act_by(ctx, ref, label, action[3:], text)
        if action == "invoke":
            return self._act_invoke(ctx, ref, label, text)
        if action == "toggle":
            return self._act_toggle(ctx, ref, label, text)
        if action == "select":
            result = self._run(ctx, ref, "SelectionItem", lambda p: p.Select(), "uia-select", "Selected %s." % label,
                               "%s cannot be selected without the pointer." % _cap(label))
            if result.ok:
                self._announce_selection(ctx, ref)
            return result
        if action == "expand":
            return self._act_expand(ctx, ref, label, text)
        if action == "focus":
            return self._finish(self._bounded(lambda: ref.el.SetFocus()), "uia-focus", "Moved focus to %s." % label,
                                label)
        if action == "set_value":
            return self._act_set_value(ctx, ref, label, text)
        if action in ("move_to", "resize"):
            return self._act_transform(ctx, ref, label, action, text)
        return self._act_scroll(ctx, ref, label, text)

    def _act_transform(self, ctx: _Ctx, ref: _Ref, label: str, action: str, text: str) -> ActionResult:
        """Move (``text`` = the new centre "X Y" in screen px) or resize (``text`` = "W H" in px) an element
        through the Transform pattern: exact, and no pointer. ``needs_drive`` when it cannot."""
        try:
            a, b = (float(v) for v in text.replace(",", " ").split()[:2])
        except ValueError:
            return ActionResult(False, error="bad_command", detail="Moving or resizing needs two numbers.")

        def work() -> Any:
            p = ctx.pattern(ref.el, "Transform")
            if p is None:
                return False
            if action == "move_to":
                if not p.CurrentCanMove:
                    return "fixed"
                r = ref.el.CurrentBoundingRectangle
                w, h = r.right - r.left, r.bottom - r.top
                ref.sent = True
                p.Move(a - w / 2, b - h / 2)
            else:
                if not p.CurrentCanResize:
                    return "fixed"
                ref.sent = True
                p.Resize(max(1.0, a), max(1.0, b))
            return True

        outcome = self._bounded(work)
        if outcome in (("ok", False), ("ok", "fixed")):
            verb = "moved" if action == "move_to" else "resized"
            return ActionResult(False, error="needs_drive", detail="%s cannot be %s without the pointer." % (_cap(label), verb))
        done = ("Moved %s." if action == "move_to" else "Resized %s.") % label
        return self._finish(outcome, "uia-transform", done, label, ref.sent)

    def _failure(self, exc: BaseException, label: str, sent: bool = False) -> ActionResult:
        """``sent``: the app had the action already. Then only a clear refusal says that nothing happened."""
        if isinstance(exc, UIAError):
            return ActionResult(False, error="failed", detail=str(exc))
        hr = _hresult(exc)
        self.last_hresult = hr
        if sent and hr not in _REFUSED_HRESULTS:
            log.info("element action raised after it was sent: hresult %08x", hr)
            return ActionResult(False, error="failed", sent=True, detail=(
                "The app gave an error on %s, but it may have worked. Look at the result before doing it again." % label))
        if hr in _STALE_HRESULTS:
            return ActionResult(False, error="stale_element", detail="%s is no longer on screen." % _cap(label))
        if hr == _UIA_E_ELEMENTNOTENABLED:
            return ActionResult(False, error="element_disabled", detail="%s is disabled." % _cap(label))
        if hr == _UIA_E_TIMEOUT:
            return ActionResult(False, error="failed", detail="The app did not answer in time.")
        if hr == _E_ACCESSDENIED:
            return ActionResult(
                False, error="failed", detail="Windows blocked the action. The app may be running as administrator."
            )
        log.info("element action failed: hresult %08x", hr)
        return ActionResult(False, error="failed", detail="The app refused the action on %s." % label)

    def _finish(self, outcome: tuple[str, Any], via: str, done: str, label: str, sent: bool = False) -> ActionResult:
        """Turn a bounded call's outcome into a result (``None`` result = pattern missing)."""
        kind, payload = outcome
        if kind == "timeout" or (kind == "error" and _hresult(payload) == _UIA_E_TIMEOUT
                                 and not isinstance(payload, UIAError)):
            # The request was delivered; the app is inside its handler (often a modal dialog).
            self._timed_out = True
            return ActionResult(True, via=via, detail=done.rstrip(".") + "; the app is still busy with it.")
        if kind == "error":
            return self._failure(payload, label, sent)
        return ActionResult(True, via=via, detail=done)

    def _run(self, ctx: _Ctx, ref: _Ref, pattern: str, call: Callable[[Any], Any], via: str, done: str,
             missing: str) -> ActionResult:
        """Call one pattern method; ``needs_drive`` when the element has no such pattern."""
        ref.sent = False

        def work() -> bool:
            p = ctx.pattern(ref.el, pattern)
            if p is None:
                return False
            ref.sent = True
            ref.used = pattern
            call(p)
            return True

        outcome = self._bounded(work)
        if outcome == ("ok", False):
            return ActionResult(False, error="needs_drive", detail=missing)
        return self._finish(outcome, via, done, ('"%s"' % ref.name) if ref.name else "the %s" % ref.role, ref.sent)

    def _act_by(self, ctx: _Ctx, ref: _Ref, label: str, pattern: str, text: str) -> ActionResult:
        """One pattern, one call (``press_by``)."""
        missing = "%s does not offer that action." % _cap(label)
        if pattern == "Toggle":
            return self._act_toggle(ctx, ref, label, text)
        if pattern == "ExpandCollapse":
            return self._act_expand(ctx, ref, label, "")
        if pattern == "SelectionItem":
            result = self._run(ctx, ref, pattern, lambda p: p.Select(), "uia-select", "Selected %s." % label, missing)
            if result.ok:
                self._announce_selection(ctx, ref)
            return result
        if pattern == "LegacyIAccessible":
            return self._run(ctx, ref, pattern, lambda p: p.DoDefaultAction(), "uia-invoke", "Pressed %s." % label,
                             missing)
        return self._run(ctx, ref, "Invoke", lambda p: p.Invoke(), "uia-invoke", "Pressed %s." % label, missing)

    def _act_invoke(self, ctx: _Ctx, ref: _Ref, label: str, text: str = "") -> ActionResult:
        """Do what a click on the control does.

        The Invoke pattern first, then the way that fits the role (toggle a
        check box, select a tab, open a combo box, focus a field), then the
        legacy default action. A way that raised after the app had it ends the
        call: the next way would press the control a second time.

        One exception: rows of classic lists (Win32, Explorer, WinForms). There
        Invoke is the double-click ("open this file"), while a click only
        selects. So those rows are selected, unless ``text`` is "open". On
        Win32 list controls Windows carries out Invoke with a synthesized mouse
        double-click, which is not ours to cause in the background: opening
        such a row is ``needs_drive``.
        """
        role = ref.role
        invoke = ("Invoke", lambda p: p.Invoke(), "uia-invoke", "Pressed %s." % label)
        legacy = ("LegacyIAccessible", lambda p: p.DoDefaultAction(), "uia-invoke", "Pressed %s." % label)
        toggle = ("Toggle", lambda p: p.Toggle(), "uia-toggle", "Toggled %s." % label)
        select = ("SelectionItem", lambda p: p.Select(), "uia-select", "Selected %s." % label)
        expand = ("ExpandCollapse", _flip_expand, "uia-expand", "Opened %s." % label)
        wants_open = text.strip().lower() in ("open", "activate", "double")
        closed = False  # True: only the listed steps, no other pattern is tried
        if role == "row" and ref.flags & F_CLASSIC:
            if wants_open and ref.flags & F_BRIDGED:
                return ActionResult(
                    False, error="needs_drive", detail="Opening %s takes a real double-click." % label
                )
            if wants_open:
                steps = [invoke, legacy]
            elif ref.flags & F_BRIDGED:
                steps, closed = [select, expand], True
            elif ref.flags & F_SELECT:
                steps = [select, expand, invoke, legacy]
            else:
                steps = [invoke, expand, legacy]
        elif role == "checkbox":
            steps = [invoke, toggle, legacy]
        elif role in ("tab", "radio", "row", "cell"):
            steps = [invoke, select, expand, legacy] if role == "row" else [invoke, select, legacy]
        elif role in ("combobox", "menuitem"):
            steps = [invoke, expand, legacy]
        elif role in ("field", "document"):
            result = self._run(ctx, ref, "Invoke", invoke[1], "uia-invoke", invoke[3], "")
            if result.error != "needs_drive":
                return result
            return self._finish(self._bounded(lambda: ref.el.SetFocus()), "uia-focus", "Moved focus to %s." % label,
                                label)
        else:
            steps = [invoke, legacy]
        for extra in (toggle, select, expand):
            if extra not in steps and not closed:
                steps.append(extra)
        key = (ref.hwnd, role, ref.name, ref.raw)
        raised, when = self._raised.pop(key, ("", 0.0))
        if time.monotonic() - when < RAISED_S and not (role == "row" and ref.flags & F_CLASSIC):  # there Invoke opens it
            steps.sort(key=lambda step: step[0] == raised)  # that way comes last now; the others keep their order
        last: ActionResult | None = None
        for pattern, call, via, done in steps:
            result = self._run(ctx, ref, pattern, call, via, done, "")
            if result.ok and via == "uia-select":
                self._announce_selection(ctx, ref)
            if result.sent:
                if len(self._raised) > 32:
                    self._raised.clear()
                self._raised[key] = pattern, time.monotonic()
            if result.ok or result.sent or result.error in ("stale_element", "element_disabled"):
                return result
            if result.error != "needs_drive":
                last = result  # the pattern exists but refused: try the next way
        if last is not None:
            return last
        return ActionResult(
            False, error="needs_drive", detail="%s has no accessible action; it needs a real click." % _cap(label)
        )

    def _act_toggle(self, ctx: _Ctx, ref: _Ref, label: str, text: str) -> ActionResult:
        want = text.strip().lower()
        target = 1 if want in ("on", "checked", "check", "true", "yes") else 0 if want in (
            "off", "unchecked", "uncheck", "false", "no") else None

        def work() -> Any:
            p = ctx.pattern(ref.el, "Toggle")
            if p is None:
                return False
            ref.used = "Toggle"
            if target is not None:
                for _ in range(3):  # a three-state box may need two steps
                    if p.CurrentToggleState == target:
                        return True
                    ref.sent = True
                    p.Toggle()
                return p.CurrentToggleState == target or "wrong"
            ref.sent = True
            p.Toggle()
            return True

        outcome = self._bounded(work)
        if outcome == ("ok", False):
            return ActionResult(
                False, error="needs_drive", detail="%s cannot be toggled without the pointer." % _cap(label)
            )
        if outcome == ("ok", "wrong"):
            return ActionResult(False, error="failed", detail="%s did not change to the state asked for." % _cap(label))
        return self._finish(outcome, "uia-toggle", "Toggled %s." % label, label, ref.sent)

    def _act_expand(self, ctx: _Ctx, ref: _Ref, label: str, text: str) -> ActionResult:
        want = text.strip().lower()

        def work() -> Any:
            p = ctx.pattern(ref.el, "ExpandCollapse")
            if p is None:
                return False
            state = p.CurrentExpandCollapseState
            if state == 3:
                return "leaf"
            ref.sent = True
            ref.used = "ExpandCollapse"
            if want in ("expand", "open", "expanded"):
                if state == 0:
                    p.Expand()
            elif want in ("collapse", "close", "collapsed"):
                if state != 0:
                    p.Collapse()
            elif state == 0:
                p.Expand()
            else:
                p.Collapse()
            return True

        outcome = self._bounded(work)
        if outcome == ("ok", False):
            return ActionResult(
                False, error="needs_drive", detail="%s cannot be opened without the pointer." % _cap(label)
            )
        if outcome == ("ok", "leaf"):
            return ActionResult(False, error="failed", detail="%s has nothing to expand." % _cap(label))
        return self._finish(outcome, "uia-expand", "Expanded or collapsed %s." % label, label, ref.sent)

    def _act_set_value(self, ctx: _Ctx, ref: _Ref, label: str, text: str) -> ActionResult:
        needs_drive = ActionResult(
            False, error="needs_drive",
            detail="%s does not take text directly; it has to be typed with the keyboard." % _cap(label),
        )
        if ref.role not in _VALUE_ROLES and not ref.flags & F_VALUE:
            return needs_drive
        secure = ref.secure

        def work() -> Any:
            nonlocal secure
            if ref.flags & F_RANGE and not ref.flags & F_VALUE:
                rng = ctx.pattern(ref.el, "RangeValue")
                if rng is None:
                    return "missing"
                if rng.CurrentIsReadOnly:
                    return "readonly"
                try:
                    number = float(text.strip().replace(",", "."))
                except ValueError:
                    return "nan"
                number = max(rng.CurrentMinimum, min(rng.CurrentMaximum, number))
                ref.sent = True
                rng.SetValue(number)
                return "ok"
            p = ctx.pattern(ref.el, "Value")
            if p is None:
                return "missing"
            if p.CurrentIsReadOnly:
                return "readonly"
            before = None
            if not secure:
                try:  # it may have become a password box since the snapshot
                    secure = bool(ref.el.CurrentIsPassword)
                except (ctx.COMError, OSError, ValueError):
                    secure = True  # cannot tell: do not read it
            if not secure:  # a password is never read, before or after
                try:
                    before = p.CurrentValue
                except (ctx.COMError, OSError):
                    before = None
            ref.sent = True
            ref.used = "Value"
            p.SetValue(text)
            if secure or before is None:
                return "ok"
            if before == text:
                return "ok"
            # A web page takes the value a moment after the call returns (its tree is brought up to date from
            # another process): read it a few times before saying the field ignored it. Saying so too early made
            # the caller type the same text a second way.
            for pause in VALUE_WAITS:
                try:
                    now = p.CurrentValue
                except (ctx.COMError, OSError):
                    return "ok"
                if now == text or now != before:
                    return "ok"  # taken as typed, or taken and reformatted
                if pause:
                    time.sleep(pause)
            return "ignored"

        outcome = self._bounded(work)
        if outcome[0] == "ok":
            verdict = outcome[1]
            if verdict == "missing":
                return needs_drive
            if verdict == "readonly":
                return ActionResult(False, error="element_disabled", detail="%s is read-only." % _cap(label))
            if verdict == "nan":
                return ActionResult(False, error="bad_command", detail="%s needs a number." % _cap(label))
            if verdict == "ignored":
                return ActionResult(
                    False, error="needs_drive",
                    detail="%s did not accept the text; it has to be typed with the keyboard." % _cap(label),
                )
        result = self._finish(outcome, "uia-value", "Set %s." % label, label, ref.sent)
        if result.ok and ref.role == "combobox":
            self._announce_selection(ctx, ref)
        return result

    def _announce_selection(self, ctx: _Ctx, ref: _Ref) -> None:
        """Finish a selection in a classic Win32 list box or combo box.

        Asked through UI Automation, these controls change their selection
        silently: the app only reacts to the notification the control sends
        for a real click, and a combo box's list stays open. So the list is
        closed and the notification posted. Other frameworks do this themselves.
        """
        if self._timed_out:
            return
        w32 = _w32()
        try:
            cursor = ref.el
            from_dropdown = False
            for _ in range(4):
                handle = int(cursor.CachedNativeWindowHandle or 0)
                if handle:
                    cls = w32.class_name(handle)
                    if cls == "ComboBox" or cls == "ListBox":
                        if cls == "ComboBox" and from_dropdown:
                            combo = cursor

                            def close() -> None:
                                pattern = ctx.pattern(combo, "ExpandCollapse")
                                if pattern is not None and pattern.CurrentExpandCollapseState != 0:
                                    pattern.Collapse()

                            self._bounded(close, 1.0)
                        w32.notify_selection(handle, cls)
                        return
                    if cls != "ComboLBox":
                        return  # some other kind of control: it looks after itself
                    from_dropdown = True
                cursor = ctx.walker.GetParentElementBuildCache(cursor, ctx.req_parent)
                if not cursor:
                    return
        except (ctx.COMError, OSError, ValueError):
            return

    def _act_scroll(self, ctx: _Ctx, ref: _Ref, label: str, text: str) -> ActionResult:
        words = text.strip().lower().split()
        direction = next((w for w in words if w in ("up", "down", "left", "right", "top", "bottom", "home", "end")), "")
        notches = next((int(w) for w in words if w.isdigit()), 0)

        def work() -> Any:
            if not direction:
                item = ctx.pattern(ref.el, "ScrollItem")
                if item is not None:
                    item.ScrollIntoView()
                    return "shown"
            target = ref.el
            pattern = ctx.pattern(target, "Scroll") if ref.flags & F_SCROLL else None
            hops = 0
            while pattern is None and hops < 16:  # the nearest container that scrolls
                hops += 1
                target = ctx.walker.GetParentElementBuildCache(target, ctx.req_parent)
                if not target:
                    break
                if target.GetCachedPropertyValue(ctx.pid["IsScrollPatternAvailable"]):
                    pattern = ctx.pattern(target, "Scroll")
            if pattern is None:
                return "missing"
            move = direction or "down"
            none, large_back, small_back, large_fwd, small_fwd = 2, 0, 1, 3, 4
            if move in ("top", "home"):
                pattern.SetScrollPercent(-1.0, 0.0)
            elif move in ("bottom", "end"):
                pattern.SetScrollPercent(-1.0, 100.0)
            else:
                vertical = move in ("up", "down")
                forward = move in ("down", "right")
                if notches and _scroll_exactly(pattern, target, vertical, notches if forward else -notches):
                    return "scrolled"
                if notches:
                    step = small_fwd if forward else small_back
                    for _ in range(min(notches, 20) * 3):  # a wheel notch is about three lines
                        pattern.Scroll(none if vertical else step, step if vertical else none)
                else:
                    step = large_fwd if forward else large_back  # one page
                    pattern.Scroll(none if vertical else step, step if vertical else none)
            return "scrolled"

        outcome = self._bounded(work)
        if outcome == ("ok", "missing"):
            return ActionResult(
                False, error="needs_drive", detail="Nothing around %s scrolls without the mouse wheel." % label
            )
        if outcome == ("ok", "shown"):
            done = "Brought %s into view." % label
        elif direction in ("top", "home", "bottom", "end"):
            done = "Scrolled to the %s." % ("top" if direction in ("top", "home") else "bottom")
        else:
            done = "Scrolled %s." % (direction or "down")
        return self._finish(outcome, "uia-scroll", done, label)


def _beyond(els: list[Any]) -> list[Any]:
    """The controls of a window that are out of view: first those after the last one that shows, then those before."""
    kinds = [_ROLE_BY_TYPE.get(el.CachedControlType, "") in _INTERACTIVE_ROLES for el in els]
    last = max((i for i, el in enumerate(els) if kinds[i] and not el.CachedIsOffscreen), default=-1)
    out = [i for i, el in enumerate(els) if kinds[i] and el.CachedIsOffscreen]
    return [els[i] for i in sorted(out, key=lambda i: (i < last, i))]


def _scroll_exactly(pattern: Any, el: Any, vertical: bool, notches: int) -> bool:
    """Scroll a Chromium or XAML page (Settings, store apps) by ``notches`` of the wheel, to a place worked out
    beforehand. Its small steps glide, and one that comes while the last one still glides replaces it: of 15 sent for
    5 notches two were left, 80 px instead of 500 (measured in Chrome, 27 Dec 2026), 40 to 80 px in a XAML page. False: not such a
    page, or it does not say where it is."""
    try:
        if str(el.CurrentFrameworkId or "") not in ("Chrome", "XAML"):
            return False
        r = el.CurrentBoundingRectangle
        shown = float(r.bottom - r.top if vertical else r.right - r.left)
        share = float(pattern.CurrentVerticalViewSize if vertical else pattern.CurrentHorizontalViewSize)
        at = float(pattern.CurrentVerticalScrollPercent if vertical else pattern.CurrentHorizontalScrollPercent)
        if shown <= 0 or not 0 < share < 100 or at < 0:
            return False
    except Exception:  # noqa: BLE001 - it does not say: small steps, as before
        return False
    beyond = shown * 100.0 / share - shown  # px that can be scrolled
    to = max(0.0, min(100.0, at + notches * NOTCH_PX * 100.0 / beyond))
    pattern.SetScrollPercent(-1.0 if vertical else to, to if vertical else -1.0)
    return True


def _flip_expand(pattern: Any) -> None:
    if pattern.CurrentExpandCollapseState == 0:
        pattern.Expand()
    else:
        pattern.Collapse()


class _OnlyChild:
    """Lets the tree walk judge a single element as if it were a parent's only child."""

    def __init__(self, el: Any) -> None:
        self._el = el

    def GetCachedChildren(self) -> "_OnlyChild":  # noqa: N802 - mirrors the COM name
        return self

    @property
    def Length(self) -> int:  # noqa: N802
        return 1

    def GetElement(self, _index: int) -> Any:  # noqa: N802
        return self._el

    def __bool__(self) -> bool:
        return True


def _label_beside(cand: _Cand, texts: list[_Cand]) -> str:
    """The static text just left of, or just above, an unnamed field."""
    x, y, w, h = cand.vis
    best_name, best_cost = "", 1e9
    for text in texts:
        tx, ty, tw, th = text.vis
        if not text.name or text.anc is not None:
            continue
        # To the left, on the same line.
        gap = x - (tx + tw)
        overlap = min(y + h, ty + th) - max(y, ty)
        if -4 <= gap <= 320 and overlap >= 0.5 * min(h, th):
            cost = max(0, gap)
            if cost < best_cost:
                best_name, best_cost = text.name, cost
            continue
        # Directly above, left edges close.
        gap = y - (ty + th)
        if -2 <= gap <= 36 and abs(tx - x) <= 48 and tx < x + w and tx + tw > x - 48:
            cost = 40 + max(0, gap) * 4 + abs(tx - x)
            if cost < best_cost:
                best_name, best_cost = text.name, cost
    return best_name.rstrip(":").strip() if best_name else ""
