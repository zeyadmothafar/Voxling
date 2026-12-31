"""Scrolling, pressing and typing on a web page by the page's structure: ``web.scroll``, ``web.press``, ``web.type``.

``web.pick`` opens what a page links to. These three do the rest of what a person does on a page, without a picture
of it and without a model stepping through it:

* **web.scroll** moves the page in ONE step however far it goes: a little, half a screen, a screen, to the top, the
  bottom or the middle, to the part that holds some words, on through a list that loads more, or inside a panel of
  the page that scrolls by itself. It uses the quickest dependable way the browser gives: the page's own Scroll
  pattern (``UIAElements.page_scroll``: one call, any distance), else Page Down, End and Home posted to that browser
  window only, else wheel messages posted to it. It then checks that the place really changed (or says the page is
  at its end) and says what is in view now, so the next step needs no picture.
* **web.press** presses a control of the page: a button, tab, checkbox, radio, menu item, list box or link, found by
  its words, its kind, its number among those that fit, or the item it belongs to ("the Add button of the second
  product"). ONE action of the control's own is used, chosen by what the control is (``_way``: what opens for a
  menu or a part that opens, toggle for a checkbox, select for a radio button or a tab, else invoke), and when
  that one fails no other is tried: a page that had carried it out would be pressed twice. A click at its centre,
  posted to the browser window only, is for a control that offers no action at all. Afterwards the page is read
  again: its address, its title, the control's state and whether it says it is open, a box that opened or closed,
  what it lists. When none of that changed, the answer says so.
* **web.type** puts text into a field found by its label or purpose, or chooses an option of a list box, and sends
  it when asked.

Only the web page is ever read (``page_only``): the browser's own tabs, toolbar and bookmarks are not among the
things these skills can find, so they can never be pressed by them.

Safety: these skills work in the user's own, signed-in browser, so the rule is short (``web_safe``): navigating
and reading run at once, anything that changes something asks. Scrolling, opening a link that only opens a page,
"Show more", a menu, a tab, the next page of a list, a sort order, and typing into the site's own search box run
without a question, on a page that is known, not protected, and holds nothing filled in or chosen that the press
could send. What a press could send follows the parts the page itself marks (``_may_send``): a field, a ticked box
or a chosen option does not count when it sits in a panel the control is not in (a navigation or side panel, the
head, the foot, a dialog, the site's search), or when the control is inside a form, a search or a dialog of its
own and the thing is inside another; it counts everywhere else, on a page that marks no parts, and wherever the browser
cannot say. Everything else
asks, in the app's own voice: every checkbox, radio button, slider and list choice, every value typed into another
field, every press on a cookie notice, "Close", "Cancel", "Play" and whatever cannot be placed. The page is read and
the control found in the skill's ``prepare`` step, so the question names the site, the control, which of several it
is, and what a form holds. After a yes the page is read once more: another window, another address (what follows
its "#" too), a control that is no longer the same one in the same place between the same lines, or a form that
holds anything else at all, and nothing is pressed. A click is sent only where the page itself says the control is
what is at that point, and never while a modifier key is held down. Passwords, codes, card and identity numbers are
never typed, and a key goes to a field only when that field is known to have the keys. In private mode set to this
PC only, nothing is pressed or typed on a page that is not on this PC.

What cannot be done from structure is said in the result, with the hand-over to ``screen_job``: a page drawn as
one picture, a frame the browser does not expose, a sign-in wall. Every stop of a press or of a typed value also
carries one word of Voxling's own for where it stopped (``data["stopped"]``), so a result explains itself without
any text of the page; while ``TRACE`` is on (the real-browser check only) it carries what was measured as well.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import math
import re
import secrets
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from voxling.core import features, private
from voxling.core.text import N_, fmt, join

from . import app_rules, web_links, web_page, web_read, web_safe
from .base import REGISTRY, SAFE, FunctionSkill, Risk, SkillContext, SkillResult, register
from .web_page import _label

log = logging.getLogger("voxling.skills.web_act")

PLAN = "_plan"  # in prepared arguments: what was found on the page before any question (plain values)
SCREEN = 0.9  # of the page's height: one "page" of scrolling keeps a little of what was in view
AMOUNTS = {"little": 0.33, "half": 0.5, "page": SCREEN}
MOVED = 0.05  # percent of the way: less than this is "did not move"
LOAD_WAIT_S = 1.6  # how long a list may take to load more once its end is reached
ROUNDS_MAX = 10  # "keep going": the most ends of a list reached in one call
FIND_ROUNDS = 8  # "to the part about X" on a page that loads as it goes: the most loads looked through
BOUND_S = 20.0  # no scroll call works longer than this
CHANGE_WAITS = (0.12, 0.25, 0.4, 0.6, 0.9)  # looks at the page after a press, until something changed (2.3 s)
SUBMIT_WAITS = (0.25, 0.4, 0.6, 0.9, 1.2, 1.5)  # ... and after a form was sent (4.9 s)
IN_VIEW = 8  # things named in "in view now"
OF_REACH = 30  # "the Add button of the one about tea": how many things of the page may stand between the two
FIELDS_READ = 40  # how many of a page's fields are asked what they hold
FILLED_MAX = 4  # how many filled fields a question names (it says how many more there are)
BESIDE = 3  # how many lines on each side of a control are part of what makes it THAT control
BANNER_SHARE = 0.85  # of the page's view: a part of the page larger than this is the page, not a cookie banner

NOTHING_CHANGED = N_("Voxling pressed it, but nothing on the page changed.")  # tr: why a step did not work
NO_SCROLL = N_("Voxling could not scroll this page.")  # tr: why a step did not work
NO_PANEL = N_("Voxling found no such scrolling part on the page.")  # tr: why a step did not work
NO_FIELD = N_("Voxling found no such field on the page.")  # tr: why a step did not work
NOT_TYPED = N_("Voxling could not put the text into that field.")  # tr: why a step did not work
SECRET = N_("Voxling does not type passwords, codes or card numbers. Please type that yourself.")  # tr: why a step was not done
BANNER_ONLY_ASKED = N_("Voxling closes a cookie banner only when you ask it to.")  # tr: why a step was not done
NO_REFUSAL = N_("Voxling found no cookie banner with a choice to refuse.")  # tr: why a step did not work
PAGE_CHANGED = N_("The page changed while Voxling waited, so nothing was pressed.")  # tr: why a step was not done
DISABLED = N_("That control cannot be used on the page right now.")  # tr: why a step did not work
NEEDS_YES = N_("Voxling does not do that.")
COVERED = N_("Something on the page covers that control, so Voxling did not click it.")  # tr: why a step was not done
KEY_WAIT_S = 1.2  # so long a key that is held gets to be let go of, before a click or a key is given up
KEY_HELD = N_("A Ctrl, Shift, Alt or Windows key is held down, so Voxling did not click or press Enter.")  # tr: why a step was not done

FOCUS_WAITS = (0.1, 0.15, 0.25, 0.4)  # looks at whether a field has the keys, after it was given the focus (0.9 s)
VALUE_READS = (0.1, 0.2, 0.3)  # pauses between the readings of a field after text went into it
TRACE = False  # True (the real check sets it): a press and a typed value also say what was measured, in ``trace``

# How a control is pressed: by ONE of its own patterns, the first of these that it offers. What only opens or
# closes a part of the page (a menu, "Show more") is opened by the pattern that says so; a page gives such a
# control no Invoke at all.
_BY_ROLE = {"checkbox": ("Toggle", "Invoke", "LegacyIAccessible"),
            "radio": ("SelectionItem", "Invoke", "LegacyIAccessible"),
            "tab": ("SelectionItem", "Invoke", "LegacyIAccessible"),
            "row": ("SelectionItem", "Invoke", "LegacyIAccessible"),
            "combobox": ("ExpandCollapse", "Invoke", "LegacyIAccessible")}
_OPENS = ("ExpandCollapse", "Toggle", "Invoke", "LegacyIAccessible")
_PRESSES = ("Invoke", "Toggle", "ExpandCollapse", "LegacyIAccessible")
_OPENING = frozenset({"expand", "menu"})  # classes of a press that only opens or closes a part of the page
_ACTION = {"Invoke": "invoke", "LegacyIAccessible": "default", "Toggle": "toggle", "SelectionItem": "select",
           "ExpandCollapse": "expand"}

# Which of what a page holds a press could send (``_may_send``).
_PANELS = frozenset({"navigation", "complementary", "banner", "contentinfo", "dialog", "search"})
_HOLDERS = frozenset({"form", "search", "dialog"})

PRESS_ROLES = ("button", "tab", "checkbox", "radio", "menuitem", "link", "combobox", "row")
FIELD_ROLES = ("field", "combobox", "slider")
KIND_ROLES: dict[str, tuple[str, ...]] = {
    "button": ("button",), "tab": ("tab",), "checkbox": ("checkbox",), "radio": ("radio",), "menuitem": ("menuitem",),
    "link": ("link",), "option": ("row", "radio", "menuitem"), "list": ("combobox",)}


# =========================================================================== the machine


class Hands:
    """Everything these skills read from and do to the real browser window, in one place: tests put a made-up page
    here. Nothing in it uses the real pointer or the real keyboard: a click and a key are window messages posted to
    the browser's own window, which no other window gets."""

    def __init__(self) -> None:
        self._uia: Any = None

    @property
    def uia(self) -> Any:
        if self._uia is None:
            self._uia = web_read.UIA()
        return self._uia

    def close(self) -> None:
        if self._uia is not None:
            try:
                self._uia.close()
            except Exception:  # noqa: BLE001
                pass
            self._uia = None

    def window(self) -> tuple[int, str, str] | None:
        """(hwnd, app, title) of the browser window in front; None when there is none."""
        windows = web_links._browser_windows()
        if not windows:
            return None
        w, app = windows[0]
        return int(getattr(w, "hwnd", 0) or 0), app, str(getattr(w, "title", "") or "")

    def read(self, hwnd: int) -> Any:
        return self.uia.page_items(hwnd, page_only=True)

    def links(self, hwnd: int) -> list[tuple]:
        return list((self.uia.document_links(hwnd, 2000) or {}).get("links") or [])

    def cards(self) -> list[Any]:
        from . import web_go

        return web_go.page_cards(web_go.read_page({}))

    def headings(self, hwnd: int) -> list[tuple[str, int]]:
        return list(self.uia.document_headings(hwnd) or [])

    def to_heading(self, hwnd: int, text: str) -> bool:
        return bool(self.uia.scroll_to_heading(hwnd, text))

    def heading_place(self, hwnd: int, text: str) -> tuple[int, int, int, int] | None:
        """Where that heading itself stands on the screen now (it may be outside the window); None: cannot tell."""
        got = self.uia.heading_place(hwnd, text)
        return tuple(int(v) for v in got) if got else None  # type: ignore[return-value]

    def scroll(self, hwnd: int, percent: float | None = None, pages: float = 0.0) -> dict[str, Any]:
        return dict(self.uia.page_scroll(hwnd, percent, pages) or {})

    def panel(self, item: Any, percent: float | None = None) -> tuple[float, float] | None:
        return self.uia.scroll_percent(item, percent)

    def show(self, item: Any) -> bool:
        return bool(getattr(self.uia.act(item, "scroll"), "ok", False))

    def act(self, item: Any, action: str, text: str = "") -> Any:
        return self.uia.act(item, action, text)

    def state(self, item: Any) -> str:
        return str(self.uia.switched(item) or "")

    def patterns(self, item: Any) -> list[str]:
        return list(self.uia.patterns(item) or [])

    def press(self, item: Any, pattern: str, state: str = "") -> Any:
        """One press by exactly ONE of the control's own patterns: no other is tried when it fails (a page that
        carried it out and then gave an error would be pressed twice, which shuts a menu it had just opened)."""
        return self.uia.press_by(item, pattern, state)

    def went(self, item: Any) -> tuple[str, int]:
        """After a press or a typed value: (the pattern it went to, how it ended when it raised: a number of
        Windows', 0 when it did not raise)."""
        return str(self.uia.used(item) or ""), int(getattr(self.uia, "last_hresult", 0) or 0)

    def states(self, item: Any) -> dict[str, str]:
        """What the control says of itself: ``toggle``, ``expanded``, ``selected``, each only where it has one."""
        return dict(self.uia.states(item) or {})

    def facts(self, item: Any) -> dict[str, Any]:
        """What kind of control it is, in numbers and the browser's own short words (never a name or a value)."""
        return dict(self.uia.facts(item) or {})

    def parts(self, items: list[Any]) -> list[Any]:
        """For each thing, the parts of the page it is inside of, nearest first: (kind, key) of every form, search,
        dialog and landmark above it. ``[]``: in none. None: it cannot be told."""
        return list(self.uia.parts_of(list(items)))

    def parents(self, item: Any) -> list[tuple[str, str]] | None:
        """(role, name) of what the control sits in, the nearest first, below the page itself (the page's title and
        the window's are never among them). None when that could not be read, which is not "it sits in nothing"."""
        got = self.uia.parents(item, 8, page=True)
        return None if got is None else list(got)

    def holder(self, a: Any, b: Any) -> dict[str, Any] | None:
        """The nearest part of the page that holds both items (its ``key``, ``up``, ``rect``); None when they share
        none below the page itself."""
        return self.uia.common_parent(a, b, 6)

    def owns(self, holder: Any, item: Any) -> bool:
        """Is ``item`` inside ``holder``, or inside the list ``holder`` says it opens?"""
        return bool(self.uia.belongs_to(item, holder))

    def value(self, item: Any) -> str | None:
        return self.uia.value_of(item)

    def reaches(self, hwnd: int, item: Any) -> bool:
        """Would a key posted to the browser's window go to this very field? (Not when the user's cursor is in the
        address bar, whatever the page's field says of itself.)"""
        return bool(self.uia.keys_reach(item, hwnd))

    def place(self, item: Any) -> tuple[int, int, int, int] | None:
        """Where this very control is on the screen now, by its own answer (not by a new reading of the page: after
        a scroll or a move it is the same control, never "the one of that name"). None: it is gone."""
        return self.uia.rect_now(item)

    def on_top(self, item: Any, x: int, y: int, seconds: float = 1.2) -> bool:
        """Has the page itself said that this control is what is at that point? A page answers a first question
        from the tree it has, which knows of no cover, and gives its own answer only from the next question on: so
        a point beside the control is asked about first, and only a yes that comes after the page's own answer for
        that other point counts, twice in a row. False when it is covered, when the page gave no answer, and when
        what is there is another control inside this one that a click presses by itself (a button in a card that
        is one link)."""
        def ask(item: Any, x: int, y: int) -> bool:
            return bool(self.uia.on_top(item, x, y, strict=True))

        rx, ry, rw, rh = item.screen_rect
        beside = [(x, ry - 6), (x, ry + rh + 5), (rx - 4, y), (rx + rw + 5, y)]
        end = time.monotonic() + seconds
        tries = 0
        while time.monotonic() < end:
            ask(item, *beside[tries % len(beside)])
            tries += 1
            time.sleep(0.04)
            if ask(item, x, y):
                continue  # not the page's own answer for this point yet
            run, until = 0, min(end, time.monotonic() + 0.3)
            while time.monotonic() < until:
                time.sleep(0.004)
                run = run + 1 if ask(item, x, y) else 0
                if run >= 2:
                    return True
        return False

    def focus_role(self, hwnd: int) -> str:
        """The role of what has the keyboard focus in that window: "document" for the page itself; "" when it cannot
        be told, or the focus is in another window."""
        try:
            found = self.uia.focused_element(None, hwnd)
        except Exception:  # noqa: BLE001
            return ""
        return str(getattr(found, "role", "") or "")

    def held(self) -> bool:
        """Is a Ctrl, Shift, Alt or Windows key held down? A click or a key posted meanwhile would be read with it
        (a Ctrl-click opens a link in another tab, a Shift-click chooses a range, Ctrl with Page Down goes to
        another tab, Ctrl with the wheel changes the page's size). A key the user is just letting go of (the one
        they talk with) gets a moment. True when it cannot be told."""
        if sys.platform != "win32":
            return False
        try:
            from . import webmail

            u = webmail._user32()
            until = time.monotonic() + KEY_WAIT_S
            while any(int(u.GetAsyncKeyState(vk)) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
                if time.monotonic() >= until:
                    return True
                time.sleep(0.05)
            return False
        except Exception:  # noqa: BLE001 - not known is not "none is held"
            return True

    def click(self, hwnd: int, x: int, y: int) -> bool:
        from . import webmail

        if self.held():  # a Ctrl-click or a Shift-click is another press than the one that was judged
            return False
        return bool(webmail._post_click_windows(hwnd, int(x), int(y)))

    def keys(self, hwnd: int, key: str, times: int = 1) -> bool:
        """Page Down, Page Up, End, Home or Enter, posted to the browser window: no real keyboard."""
        from . import webmail

        vk, extended = {"pagedown": (0x22, True), "pageup": (0x21, True), "end": (0x23, True), "home": (0x24, True),
                        "enter": (0x0D, False)}[key]
        if self.held():  # with Ctrl held, Page Down is "the next tab" and Enter is another Enter
            return False
        messages = []
        for _ in range(max(1, min(int(times), 30))):
            messages += [(webmail.WM_KEYDOWN, vk, webmail._key_lparam(vk, False, extended=extended)),
                         (webmail.WM_KEYUP, vk, webmail._key_lparam(vk, True, extended=extended))]
        return bool(webmail._post_keys_windows(hwnd, messages, ()))

    def wheel(self, hwnd: int, x: int, y: int, notches: int) -> bool:
        """Wheel notches (negative: down) posted to the browser window at a place on its page: the real pointer
        does not move and no other window gets them."""
        if sys.platform != "win32" or not notches or self.held():  # with Ctrl held the wheel changes the page's size
            return False
        from . import webmail

        u = webmail._user32()
        step = 120 if notches > 0 else -120
        lparam = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
        sent = True
        for _ in range(min(abs(int(notches)), 60)):
            sent = bool(u.PostMessageW(hwnd, 0x020A, (step & 0xFFFF) << 16, lparam)) and sent
            time.sleep(0.01)
        return sent

    def write(self, hwnd: int, text: str, over: bool) -> bool:
        """Type ``text`` into the field that has the focus in that window, as characters posted to the window
        (``over``: what it holds is selected first, so the text takes its place)."""
        from . import webmail

        if over:
            if not webmail._post_ctrl_key_windows(hwnd, "a"):
                return False
            time.sleep(0.12)
        data = text.encode("utf-16-le")
        chars = [(0x0102, int.from_bytes(data[i:i + 2], "little"), 1) for i in range(0, len(data), 2)]
        return bool(chars) and bool(webmail._post_keys_windows(hwnd, chars, ()))


HANDS: Callable[[], Any] = Hands
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic


# =========================================================================== reading the page


@dataclass
class Live:
    """The page in front, as it was just read."""

    hwnd: int = 0
    app: str = ""
    title: str = ""
    url: str = ""
    items: list[Any] = field(default_factory=list)
    off: set[int] = field(default_factory=set)
    scrollers: list[Any] = field(default_factory=list)
    view: tuple[int, int, int, int] = (0, 0, 0, 0)
    error: str = ""
    secure: int = 0  # how many password boxes the page has (never among its items)
    unnamed: int = 0  # how many fields it has that have no name (never among its items either)
    cut: bool = False  # the page holds more than was read

    def shown(self, item: Any, box: tuple[int, int, int, int] | None = None) -> bool:
        """Is this item in view now (inside ``box``, or the page's own box)?"""
        if getattr(item, "n", 0) in self.off:
            return False
        x, y, w, h = getattr(item, "screen_rect", (0, 0, 0, 0))
        if w <= 0 or h <= 0:
            return False
        vx, vy, vw, vh = box or self.view
        if vw <= 0 or vh <= 0:
            return True
        return x < vx + vw and x + w > vx and y < vy + vh and y + h > vy

    @property
    def site(self) -> str:
        host = (urlsplit(self.url).hostname or "").removeprefix("www.")
        return host or "this page"


def _read(hands: Any, win: tuple[int, str, str] | None = None) -> Live:
    win = win or hands.window()
    if win is None:
        return Live(error=web_links.NO_PAGE)
    hwnd, app, title = win
    got = hands.read(hwnd)
    return Live(hwnd, app, title, str(getattr(got, "url", "") or ""), list(getattr(got, "items", None) or []),
                set(getattr(got, "offscreen", None) or ()), list(getattr(got, "scrollers", None) or []),
                tuple(getattr(got, "view", None) or (0, 0, 0, 0)), str(getattr(got, "error", "") or ""),
                int(getattr(got, "secure", 0) or 0), int(getattr(got, "unnamed", 0) or 0),
                bool(getattr(got, "cut", False)))


def _fail(summary: str, error: str, data: dict[str, Any] | None = None, code: str = "") -> SkillResult:
    """A step that stopped. ``code``: the one word for where it stopped (``data["stopped"]``): every stop of a
    press and of a typed value has one, so that a result says why by itself, without any text of the page."""
    data = dict(data or {})
    if code:
        data["stopped"] = code
        log.info("web: a step stopped: %s", code)
    return SkillResult(False, summary, data, error=error)


def _where_it_broke() -> dict[str, Any]:
    """For a step that raised: the kind of error and the place in Voxling's own code. No value, no text."""
    kind, _value, tb = sys.exc_info()
    at = ""
    while tb is not None:
        code = tb.tb_frame.f_code
        if "/voxling/" in code.co_filename.replace("\\", "/"):
            stem = code.co_filename.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".py")
            at = f"{stem}.{code.co_name}:{tb.tb_lineno}"
        tb = tb.tb_next
    return {"stopped": "error", "error_type": getattr(kind, "__name__", "") or "", "error_at": at}


def _trouble(live: Live) -> SkillResult | None:
    """Why this page cannot be worked from its structure, as a result; None when it can."""
    if live.error == web_links.NO_PAGE:
        return _fail(f"Not done: {web_links.NO_PAGE}", web_links.NO_PAGE, code="no_page")
    from . import web_go

    if not live.items:
        return _fail("Not done: the browser gives nothing of this page to work with (it may be drawn as one picture, "
                     "sit in a frame the browser does not expose, or still be loading). Nothing was touched. Use "
                     "screen_job for this page.", web_go.NOT_BY_STRUCTURE, {"page": web_read.short_address(live.url)},
                     code="page_gives_nothing")
    wall = web_links.wall_of(live.url, live.title, "", len([i for i in live.items if i.role == "link"]))
    if wall in ("human", "signin"):  # (a cookie question is no wall here: web.press cookies answers it when asked)
        question = web_links.WALLS[wall]
        return SkillResult(False, f"Not done: {web_read.short_address(live.url) or 'the page'} shows a "
                           f"{'check that the visitor is no robot' if wall == 'human' else 'sign-in'} instead of "
                           f"itself, which only the user does. Nothing was touched. Tell the user exactly this, in "
                           f"their language: {question}", {"page": web_read.short_address(live.url), "wall": wall,
                                                            "ask_user": True, "question": question,
                                                            "stopped": "wall"}, error=question)
    return None


def in_view(live: Live, limit: int = IN_VIEW, box: tuple[int, int, int, int] | None = None) -> list[str]:
    """What the page shows now, in a few of its own words: the tallest lines first (a page's headings), then the
    rest in the page's order."""
    seen: set[str] = set()
    rows: list[tuple[int, int, str]] = []
    for at, item in enumerate(live.items):
        if item.role not in ("text", "link", "button", "tab") or not live.shown(item, box):
            continue
        label = _label(item.name)
        if len(label) < 3 or label in seen:
            continue
        seen.add(label)
        rows.append((int(item.screen_rect[3]), at, " ".join(str(item.name).split())[:70]))
    texts = [r for r in rows if live.items[r[1]].role == "text" and r[0] >= 22]
    tall = sorted(sorted(texts, key=lambda r: -r[0])[:3], key=lambda r: r[1])
    rest = [r for r in rows if r not in tall]
    return [r[2] for r in (tall + rest)[:limit]]


def _view_words(names: list[str]) -> str:
    return (" In view now: " + "; ".join(f'"{n}"' for n in names) + ".") if names else ""


def _signature(live: Live) -> str:
    """What is in view, as a digest: it changes when the page moved, even where the page does not say how far."""
    h = hashlib.sha1()
    for item in live.items:
        if live.shown(item):
            h.update(f"{item.role}|{item.name}|{item.screen_rect[1] // 8}\n".encode("utf-8", "replace"))
    return h.hexdigest()


# =========================================================================== scrolling

_PLACES = {
    "top": ("top", "start", "beginning", "up top", "أعلى", "الأعلى", "البداية", "بداية", "فوق", "arriba", "inicio",
            "principio", "haut", "début", "boven", "bovenaan", "begin"),
    "bottom": ("bottom", "end", "very end", "أسفل", "الأسفل", "النهاية", "نهاية", "الآخر", "تحت", "abajo", "final",
               "fin", "bas", "onder", "onderaan", "einde", "beneden"),
    "middle": ("middle", "halfway", "half way", "centre", "center", "المنتصف", "منتصف", "الوسط", "وسط", "mitad",
               "medio", "centro", "milieu", "moitié", "midden", "halverwege"),
}
_PLACE_OF = {_label(word): place for place, words in _PLACES.items() for word in words}
_FILLER = frozenset(_label(w) for w in (
    "the", "to", "of", "page", "this", "very", "part", "section", "about", "on", "where", "it", "says", "until", "you",
    "see", "heading", "titled", "called", "paragraph", "that", "a", "an", "in", "at", "go", "scroll", "down", "up",
    "الصفحة", "صفحة", "إلى", "الى", "الجزء", "القسم", "عن", "حتى", "ترى", "في", "من", "الخاص", "بعنوان",
    "la", "el", "los", "las", "de", "del", "página", "parte", "sección", "sobre", "hasta", "que", "veas", "donde", "dice",
    "le", "les", "du", "des", "partie", "sur", "jusqu", "à", "où", "voir", "tu", "vois",
    "het", "een", "pagina", "deel", "gedeelte", "over", "tot", "je", "ziet", "waar", "staat"))
_DOWN = frozenset(_label(w) for w in ("down", "downward", "downwards", "أسفل", "للأسفل", "لتحت", "تحت", "abajo",
                                      "bas", "omlaag", "beneden", "naar beneden"))
_UP = frozenset(_label(w) for w in ("up", "upward", "upwards", "أعلى", "للأعلى", "لفوق", "فوق", "arriba", "haut",
                                    "omhoog", "boven", "naar boven"))


def _place(words: Any) -> tuple[str, str]:
    """(a place: "top" | "bottom" | "middle" | "", the words to look for on the page instead)."""
    tokens = [t for t in _label(str(words or "")).split()]
    if not tokens:
        return "", ""
    whole = " ".join(tokens)
    if whole in _PLACE_OF:
        return _PLACE_OF[whole], ""
    # Arabic joins "with", "to", "and" to the word and its article: "بالأسعار" is "the prices".
    tokens = [("ال" + t[2:] if t.startswith("لل") and len(t) > 4 else t[1:] if t[:3] in ("بال", "وال", "كال", "فال")
               and len(t) > 5 else t) for t in tokens]
    kept = [t for t in tokens if t not in _FILLER]
    if kept and " ".join(kept) in _PLACE_OF:
        return _PLACE_OF[" ".join(kept)], ""
    if len(kept) == 1 and kept[0] in _PLACE_OF and len(tokens) <= 4:
        return _PLACE_OF[kept[0]], ""
    return "", " ".join(kept) or whole


def _percent(value: float) -> int:
    return int(round(max(0.0, min(100.0, value))))


def _where(at: float, view: float) -> str:
    if view >= 99.5:
        return "the whole page shows"
    if at <= 0.5:
        return "at the top"
    if at >= 99.5:
        return "at the bottom"
    return f"{_percent(at)}% of the way down"


def _scroll(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    hands = HANDS()
    started = time.perf_counter()
    try:
        win = hands.window()
        if win is None:
            return _fail(f"Not done: {web_links.NO_PAGE}", web_links.NO_PAGE)
        if args.get("panel"):
            out = _scroll_panel(hands, win, args)
        else:
            place, words = _place(args.get("to"))
            if words:
                out = _scroll_to_words(hands, win, words)
            elif args.get("keep_going") and not place:
                out = _keep_going(hands, win, int(args.get("times") or 3))
            else:
                up = str(args.get("direction") or "down") == "up"
                amount = str(args.get("amount") or "page")
                pages = AMOUNTS.get(amount) or (SCREEN * max(1, min(int(amount), 20)) if amount.isdigit() else SCREEN)
                target = {"top": 0.0, "bottom": 100.0, "middle": 50.0}.get(place)
                out = _move(hands, win, target, -pages if up else pages, place, amount)
    finally:
        hands.close()
    took = round(time.perf_counter() - started, 2)
    out.data["took_s"] = took
    log.info("web.scroll: %s in %.2f s (%s)", "done" if out.ok else "not done", took, out.data.get("via") or "-")
    return out


def _keys_for(target: float | None, pages: float) -> tuple[str, int] | None:
    if target is not None:
        return ("home", 1) if target <= 0 else (("end", 1) if target >= 100 else None)
    if abs(pages) < 0.75:
        return None  # less than a screen: the wheel
    return ("pagedown" if pages > 0 else "pageup"), max(1, int(round(abs(pages) / SCREEN)))


def _move(hands: Any, win: tuple[int, str, str], target: float | None, pages: float, place: str,
          amount: str) -> SkillResult:
    """One move of the page, by the quickest way that works, and what is in view after it."""
    hwnd = win[0]
    down = target >= 50.0 if target is not None else pages > 0
    got = hands.scroll(hwnd, target, 0.0 if target is not None else pages)
    asked = (f"to the {place}" if place else
             f"{'down' if pages > 0 else 'up'} " + ({"little": "a little", "half": "half a screen",
                                                      "page": "one screen"}.get(amount) or f"{amount} screens"))
    if got.get("fits"):
        live = _read(hands, win)
        return SkillResult(True, "Nothing to scroll: the whole page already shows." + _view_words(in_view(live)),
                           {"moved": False, "fits": True, "via": "pattern", "in_view": in_view(live)}, verified=True,
                           seen="the page says all of it is in view")
    if "at" in got:
        was, at, view = float(got["was"]), float(got["at"]), float(got.get("view") or 0.0)
        data = {"from": _percent(was), "to": _percent(at), "shown_percent": _percent(view), "via": "pattern",
                "inner": bool(got.get("inner"))}
        if abs(at - was) >= MOVED:
            live = _read(hands, win)
            names = in_view(live)
            end = at >= 99.5 or at <= 0.5
            return SkillResult(
                True, f"Scrolled {asked}: the page went from {_percent(was)}% to {_percent(at)}% of the way down"
                + (f" and is now {_where(at, view)}" if end else "") + "." + _view_words(names),
                {**data, "moved": True, "at_end": at >= 99.5, "at_top": at <= 0.5, "in_view": names}, verified=True,
                seen=f"the page's place changed from {_percent(was)}% to {_percent(at)}%")
        if (down and at >= 99.5) or (not down and at <= 0.5) or (target is not None and abs(target - at) < 1.0):
            live = _read(hands, win)
            names = in_view(live)
            return SkillResult(True, f"Not moved: the page is already {_where(at, view)}." + _view_words(names),
                               {**data, "moved": False, "at_end": at >= 99.5, "at_top": at <= 0.5, "in_view": names},
                               verified=True, seen=f"the page says it is {_where(at, view)}")
    # The page does not say where it is, or did not move when told: keys, then the wheel, each checked by what shows.
    before = _read(hands, win)
    problem = _trouble(before)
    if problem is not None:
        return problem
    mark = _signature(before)
    tried: list[str] = []
    keys = _keys_for(target, pages)
    if keys is not None and _page_keys(hands, hwnd, keys[0], keys[1]):
        tried.append("keys")
        after = _settled(hands, win, mark)
        if _signature(after) != mark:
            return _moved_unmeasured(after, asked, "keys")
    if target is None or target in (0.0, 100.0):
        vx, vy, vw, vh = before.view
        point = _wheel_point(before)
        if point is not None:
            tried.append("wheel")
            notches = 60 if target is not None else max(1, int(round(abs(pages) * vh / 100.0)))
            if hands.wheel(hwnd, point[0], point[1], notches if not down else -notches):
                after = _settled(hands, win, mark)
                if _signature(after) != mark:
                    return _moved_unmeasured(after, asked, "wheel")
    names = in_view(before)
    return _fail(f"Not scrolled {asked}: what the page shows did not change (tried: "
                 f"{', '.join(['its own scrolling'] + tried)}). It may already be at that end, or it scrolls in a way "
                 "its structure does not give. Use screen_job if it must move." + _view_words(names), NO_SCROLL,
                 {"moved": False, "via": "", "in_view": names})


def _page_keys(hands: Any, hwnd: int, key: str, times: int = 1) -> bool:
    """A scrolling key (Page Down, Page Up, End, Home) posted to the browser's window: the ONE way such a key is
    sent. Only when what has the keys is known and is the page itself: in a field these keys move the cursor, on a
    slider or in a list they change what is chosen, and when the focus cannot be told (the browser is not in front,
    or the cursor is in its address bar) nobody knows where they would go."""
    if hands.focus_role(hwnd) != "document":
        return False
    return bool(hands.keys(hwnd, key, times))


def _to_end(hands: Any, win: tuple[int, str, str], live: Live) -> str:
    """Send the page to its end where it does not say where it is: by the End key where that is safe, else by the
    wheel over the page. How ("keys", "wheel"), or ""."""
    if _page_keys(hands, win[0], "end"):
        return "keys"
    point = _wheel_point(live)
    if point is not None and hands.wheel(win[0], point[0], point[1], -60):
        return "wheel"
    return ""


# Things of a page that take the wheel for themselves: over a map (a picture) it changes the size, over a number
# box or a slider it changes the value, over a list or a frame it scrolls that and not the page.
_TAKES_THE_WHEEL = frozenset({"field", "combobox", "slider", "list", "tree", "row", "cell", "menu", "menuitem",
                              "image", "document", "window"})


def _wheel_point(live: Live) -> tuple[int, int] | None:
    """Where on the page the wheel may be turned: a point of the page's own box that lies over none of the things
    that take the wheel for themselves. The middle first, then four points around it; None when every one of them
    lies over such a thing (then the wheel is not used at all)."""
    vx, vy, vw, vh = live.view
    if vw <= 0 or vh <= 0:
        return None
    takers = [item.screen_rect for item in live.items if item.role in _TAKES_THE_WHEEL and live.shown(item)]
    # A part that scrolls by itself takes the wheel whatever it is called (a map is a "group" to the browser, and a
    # list may have no name, so it is not among the page's named things); one as large as the page is the page.
    for part in live.scrollers:
        x, y, w, h = part.screen_rect
        if 0 < w * h < BANNER_SHARE * vw * vh and x < vx + vw and x + w > vx and y < vy + vh and y + h > vy:
            takers.append(part.screen_rect)
    for fx, fy in ((0.5, 0.5), (0.5, 0.25), (0.5, 0.75), (0.25, 0.5), (0.75, 0.5)):
        px, py = vx + int(vw * fx), vy + int(vh * fy)
        if not any(x <= px < x + w and y <= py < y + h for x, y, w, h in takers):
            return px, py
    return None


def _settled(hands: Any, win: tuple[int, str, str], mark: str) -> Live:
    live = _read(hands, win)
    for pause in (0.15, 0.25, 0.4):
        if _signature(live) != mark:
            break
        SLEEP(pause)
        live = _read(hands, win)
    return live


def _moved_unmeasured(after: Live, asked: str, via: str) -> SkillResult:
    names = in_view(after)
    return SkillResult(True, f"Scrolled {asked} (with {via} sent to the browser's window only): what the page shows "
                       "changed. This page does not say how far down it is." + _view_words(names),
                       {"moved": True, "via": via, "in_view": names}, verified=True,
                       seen="what the page shows changed")


def _find_words(live: Live, words: str, headings: list[str]) -> Any:
    """The item of the page that holds ``words``: a heading first, then the shortest line that has them all."""
    heads = {_label(h) for h in headings}
    best: tuple | None = None
    for at, item in enumerate(live.items):
        if not str(item.name).strip():
            continue
        score = _holds(words, item.name)
        if not score:
            continue
        key = (0 if _label(item.name) in heads else 1, -score, 0 if item.role == "text" else 1, len(str(item.name)),
               at)
        if best is None or key < best[0]:
            best = (key, item)
    return best[1] if best else None


def _same(live: Live, item: Any) -> Any:
    """The same item in a fresh reading: the one of its role and words nearest its old place in the page's order."""
    label, role = _label(item.name), item.role
    found = [(abs(i.n - item.n), i) for i in live.items if i.role == role and _label(i.name) == label]
    return min(found, key=lambda t: t[0])[1] if found else None


def _bring(hands: Any, win: tuple[int, str, str], live: Live, item: Any, heading: bool) -> tuple[Live, Any, str]:
    """Bring ``item`` into view: (the page read again, the item there or None, how)."""
    hwnd = win[0]
    how = ""
    if heading and hands.to_heading(hwnd, " ".join(str(item.name).split())):
        how = "its heading"
    elif hands.show(item):
        how = "the item itself"
    now = _read(hands, win) if how else live
    there = _same(now, item) if how else item
    if there is not None and now.shown(there):
        return now, there, how
    vx, vy, vw, vh = live.view
    base = there if there is not None else item
    if vh > 0 and base.screen_rect[3] > 0:  # where it stands says how far the page has to go
        pages = (base.screen_rect[1] - (vy + 0.15 * vh)) / float(vh)
        if "at" in hands.scroll(hwnd, None, pages):
            now = _read(hands, win)
            there = _same(now, item)
            if there is not None and now.shown(there):
                return now, there, "its place on the page"
    return now, None, how


def _heading_for(words: str, headings: list[str]) -> str:
    """The heading that holds ``words``: as one phrase before in any order, then the shortest, then the first."""
    best: tuple | None = None
    for at, heading in enumerate(headings):
        score = _holds(words, heading)
        if score and (best is None or (-score, len(heading), at) < best[0]):
            best = ((-score, len(heading), at), heading)
    return best[1] if best else ""


def _in_the_view(place: tuple[int, int, int, int] | None, view: tuple[int, int, int, int]) -> bool | None:
    """Does a thing that stands at ``place`` show in the page's box: its middle line inside it? None: cannot tell."""
    if not place or place[2] <= 0 or place[3] <= 0 or view[2] <= 0 or view[3] <= 0:
        return None
    x, y, w, h = place
    vx, vy, vw, vh = view
    return vy <= y + h / 2.0 < vy + vh and x < vx + vw and x + w > vx


def _to_its_heading(hands: Any, win: tuple[int, str, str], live: Live, head: str, loads: int) -> SkillResult | None:
    """Scroll to the heading ``head`` and say so only by where the heading ITSELF stands. A line of a contents list
    with the same words (it is in view at the top of many pages, or always) says nothing about the part: this is
    what made "scroll to History" answer "already in view" at the top of a long article. None: the heading's own
    place cannot be read, and the caller goes by the page's items as before."""
    hwnd = win[0]
    place = hands.heading_place(hwnd, head)
    shows = _in_the_view(place, live.view)
    if shows is None:
        return None
    start = hands.scroll(hwnd)
    was = {"from": _percent(float(start["at"]))} if "at" in start else {}
    if shows and not loads:
        names = in_view(live)
        return SkillResult(True, f'"{head[:80]}" (a heading) is already in view; the page was not moved.'
                           + _view_words(names), {"found": True, "moved": False, "heading": True, "in_view": names,
                                                  **was}, verified=True, seen="its heading is in view")
    how, now = "", live
    if hands.to_heading(hwnd, head):
        how, now = "its heading", _read(hands, win)
        place = hands.heading_place(hwnd, head)
    if not (how and _in_the_view(place, now.view)) and place and live.view[3] > 0:
        # its own "scroll into view" did not bring it: where it stands says how far the page has to go
        pages = (place[1] - (now.view[1] + 0.15 * now.view[3])) / float(now.view[3])
        if "at" in hands.scroll(hwnd, None, pages):
            how, now = "its place on the page", _read(hands, win)
            place = hands.heading_place(hwnd, head)
    names = in_view(now)
    if not (how and _in_the_view(place, now.view)):
        return _fail(f'Found the heading "{head[:80]}" on the page, but could not bring it into view from the page\'s '
                     "structure. Use screen_job to scroll to it." + _view_words(names), NO_SCROLL,
                     {"found": True, "moved": False, "heading": True, "in_view": names, **was})
    where = hands.scroll(hwnd)
    return SkillResult(
        True, f'Scrolled to "{head[:80]}" (a heading)'
        + (f", after the page loaded more {loads} time{'s' if loads != 1 else ''}" if loads else "")
        + (f": the page is {_where(float(where['at']), float(where.get('view') or 0))}" if "at" in where else "")
        + "." + _view_words(names),
        {"found": True, "moved": True, "via": how, "heading": True, "loaded_more": loads, "in_view": names, **was,
         **({"to": _percent(float(where["at"]))} if "at" in where else {})}, verified=True,
        seen="its heading is in view now")


def _scroll_to_words(hands: Any, win: tuple[int, str, str], words: str) -> SkillResult:
    hwnd = win[0]
    started = CLOCK()
    live = _read(hands, win)
    problem = _trouble(live)
    if problem is not None:
        return problem
    headings = [h for h, _level in hands.headings(hwnd)]
    loads = 0
    item = _find_words(live, words, headings)
    start = hands.scroll(hwnd) if item is None else {}
    while item is None and not _heading_for(words, headings) and loads < FIND_ROUNDS and CLOCK() - started < BOUND_S:
        # Not on the page as it is loaded: go to its end, where a page that loads as it goes brings more.
        count = len(live.items)
        place = hands.scroll(hwnd, 100.0)
        if "at" not in place and not _to_end(hands, win, live):
            break
        if not _grew(hands, win, count, place):
            break
        loads += 1
        live = _read(hands, win)
        headings = [h for h, _level in hands.headings(hwnd)]
        item = _find_words(live, words, headings)
    from . import web_go

    head = _heading_for(words, headings)
    if head:  # a heading has the words: the part is where the heading itself is
        by_heading = _to_its_heading(hands, win, live, head, loads)
        if by_heading is not None:
            return by_heading
    if item is None:
        if not loads and "at" in start:  # the page was taken to its end to look: put back where the user had it
            hands.scroll(hwnd, float(start["at"]))
            live = _read(hands, win)
        where = hands.scroll(hwnd)
        names = in_view(live)
        return _fail(f'Not found: nothing on this page holds "{words[:80]}"'
                     + (f", also after it loaded more {loads} time{'s' if loads != 1 else ''}" if loads else "")
                     + (". The page is now " + _where(float(where["at"]), float(where.get("view") or 0)) if "at" in where
                        else "") + "." + _view_words(names) + " Ask the user for the words the page uses, or read it "
                     "with web.read.", web_go.NOTHING_FITS, {"found": False, "loaded_more": loads, "in_view": names})
    is_heading = _label(item.name) in {_label(h) for h in headings}
    if live.shown(item) and not loads:
        names = in_view(live)
        return SkillResult(True, f'"{str(item.name)[:80]}" is already in view; the page was not moved.'
                           + _view_words(names), {"found": True, "moved": False, "in_view": names}, verified=True,
                           seen="it is in view")
    now, there, how = _bring(hands, win, live, item, is_heading)
    names = in_view(now)
    if there is None:
        return _fail(f'Found "{str(item.name)[:80]}" on the page, but could not bring it into view from the page\'s '
                     "structure. Use screen_job to scroll to it." + _view_words(names), NO_SCROLL,
                     {"found": True, "moved": False, "in_view": names})
    where = hands.scroll(hwnd)
    return SkillResult(
        True, f'Scrolled to "{str(there.name)[:80]}"' + (" (a heading)" if is_heading else "")
        + (f", after the page loaded more {loads} time{'s' if loads != 1 else ''}" if loads else "")
        + (f": the page is {_where(float(where['at']), float(where.get('view') or 0))}" if "at" in where else "")
        + "." + _view_words(names),
        {"found": True, "moved": True, "via": how, "loaded_more": loads, "in_view": names,
         **({"to": _percent(float(where["at"]))} if "at" in where else {})}, verified=True, seen="it is in view now")


def _grew(hands: Any, win: tuple[int, str, str], count: int, place: dict[str, Any]) -> bool:
    """Did the page load more after its end was reached? Asked of the page's own scrolling where it has one (the
    end is no longer the end, or less of the page shows), else told by how much the page lists."""
    hwnd = win[0]
    waited = 0.0
    measured = "at" in place
    for pause in ((0.2, 0.2, 0.3, 0.4, 0.5) if measured else (0.5, 0.5, 0.6)):
        SLEEP(pause)
        waited += pause
        if measured:
            now = hands.scroll(hwnd)
            if "at" in now and (float(now["at"]) < 99.0 or float(now.get("view") or 0) < float(place.get("view") or 0) - 0.01):
                return True
        elif len(_read(hands, win).items) > count:
            return True
        if waited >= LOAD_WAIT_S:
            break
    return measured and len(_read(hands, win).items) > count


def _keep_going(hands: Any, win: tuple[int, str, str], times: int) -> SkillResult:
    hwnd = win[0]
    started = CLOCK()
    live = _read(hands, win)
    problem = _trouble(live)
    if problem is not None:
        return problem
    rounds = max(1, min(int(times or 3), ROUNDS_MAX))
    first = len(live.items)
    loads = ends = 0
    stopped = "the limit of this call"
    via = ""
    for _ in range(rounds):
        if CLOCK() - started >= BOUND_S:
            stopped = "time"
            break
        count = len(live.items)
        place = hands.scroll(hwnd, 100.0)
        via = "pattern" if "at" in place or place.get("fits") else _to_end(hands, win, live)
        if place.get("fits") or not via:
            stopped = "the page has nothing more to scroll"
            break
        ends += 1
        if not _grew(hands, win, count, place):
            stopped = "the list stopped loading more"
            break
        loads += 1
        live = _read(hands, win)
    if not loads and ends:
        live = _read(hands, win)
    names = in_view(live)
    now = len(live.items)
    more = stopped in ("the limit of this call", "time")
    return SkillResult(
        True, f"Went to the end of the list {ends} time{'s' if ends != 1 else ''}; it loaded more {loads} "
        f"time{'s' if loads != 1 else ''} (the page listed {first} things, now {now}). Stopped because: {stopped}."
        + (" There may be more: call again with keep_going to go on." if more else " This is the end of it.")
        + _view_words(names),
        {"loaded_more": loads, "ends_reached": ends, "things_before": first, "things_now": now, "stopped": stopped,
         "may_have_more": more, "via": via, "moved": ends > 0, "in_view": names}, verified=True if ends else None,
        seen=f"the page lists {now} things where it listed {first}" if loads else "the page's end was reached")


def _box(item: Any) -> tuple[int, int, int, int]:
    return tuple(getattr(item, "screen_rect", (0, 0, 0, 0)))  # type: ignore[return-value]


def _inside_box(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ow > 0 and oh > 0 and ix >= ox - 2 and iy >= oy - 2 and ix + iw <= ox + ow + 2 and iy + ih <= oy + oh + 2


def _scroll_panel(hands: Any, win: tuple[int, str, str], args: dict[str, Any]) -> SkillResult:
    """Scroll a part of the page that scrolls by itself: the one named, or the one that holds the words given."""
    from . import web_go

    live = _read(hands, win)
    problem = _trouble(live)
    if problem is not None:
        return problem
    wanted = " ".join(str(args.get("panel") or "").split())
    panels = [p for p in live.scrollers if _box(p)[2] > 0 and _box(p)[3] > 0]
    if not panels:
        return _fail("Not scrolled: this page has no part that scrolls by itself (only the page does). Call "
                     "web.scroll without panel.", NO_PANEL, {"panels": 0})
    named = [p for p in panels if str(p.name).strip() and _holds(wanted, p.name)]
    chosen = named[0] if named else None
    if chosen is None:  # the smallest scrolling part that holds an item with those words
        holders = []
        for item in live.items:
            if _holds(wanted, item.name):
                holders += [p for p in panels if _inside_box(_box(p), _box(item))]
        if holders:
            chosen = min(holders, key=lambda p: _box(p)[2] * _box(p)[3])
    if chosen is None and len(panels) == 1:
        chosen = panels[0]
    if chosen is None:
        names = ", ".join(f'"{str(p.name)[:40]}"' for p in panels if str(p.name).strip())
        return _fail(f'Not scrolled: {len(panels)} parts of this page scroll by themselves and none is named or holds '
                     f'"{wanted[:60]}"' + (f" (named ones: {names})" if names else "") + ". Say a word that part "
                     "shows.", NO_PANEL, {"panels": len(panels)})
    read = hands.panel(chosen)
    if read is None:
        return _fail("Not scrolled: that part of the page does not scroll from the page's structure. Use screen_job "
                     "for it.", web_go.NOT_BY_STRUCTURE, {"panels": len(panels)})
    was, view = float(read[0]), float(read[1])
    place, _words = _place(args.get("to"))
    up = str(args.get("direction") or "down") == "up"
    amount = str(args.get("amount") or "page")
    pages = AMOUNTS.get(amount) or (SCREEN * max(1, min(int(amount), 20)) if amount.isdigit() else SCREEN)
    target = {"top": 0.0, "bottom": 100.0, "middle": 50.0}.get(place)
    if target is None:
        target = max(0.0, min(100.0, was + (-pages if up else pages) * view * 100.0 / max(1.0, 100.0 - view)))
    after = hands.panel(chosen, target)
    at = float(after[0]) if after is not None else was
    now = _read(hands, win)
    names = in_view(now, box=_box(chosen))
    label = f'the part "{str(chosen.name)[:40]}"' if str(chosen.name).strip() else "that part of the page"
    data = {"from": _percent(was), "to": _percent(at), "via": "pattern", "panel": True, "in_view": names}
    if abs(at - was) < MOVED:
        return SkillResult(True, f"Not moved: {label} is already {_where(at, view)}." + _view_words(names),
                           {**data, "moved": False}, verified=True, seen=f"that part says it is {_where(at, view)}")
    return SkillResult(True, f"Scrolled {label} from {_percent(was)}% to {_percent(at)}% of the way down (the page "
                       "itself did not move)." + _view_words(names), {**data, "moved": True}, verified=True,
                       seen=f"that part's place changed from {_percent(was)}% to {_percent(at)}%")


# =========================================================================== finding a control


def _bare(token: str) -> str:
    return token[2:] if token.startswith("ال") and len(token) > 4 else token


def _holds(wanted: str, name: str) -> float:
    """Do the words of ``name`` hold the words asked for? 1.0: as one phrase; 0.9: every one of them, in any order;
    0: not all. Numbers count as words ("Post 18" is not "Post 8"); a long word also matches the word it starts
    ("price" in "prices"); an Arabic word with or without its article."""
    said, label = _label(wanted), _label(name)
    if not said or not label:
        return 0.0
    if re.search(r"(?<!\w)" + re.escape(said) + r"(?!\w)", label):
        return 1.0
    have = {_bare(t) for t in label.split()}
    for token in (_bare(t) for t in said.split()):
        if token in have:
            continue
        if len(token) >= 4 and not token.isdigit() and any(
                h.startswith(token) or (len(h) >= 4 and token.startswith(h)) for h in have if not h.isdigit()):
            continue
        return 0.0
    return 0.9


def _fits(wanted: str, name: str) -> float:
    """How well a control's words fit the words asked for: 1 the same words (in any of the five languages), 0.9
    every word of them, 0 otherwise."""
    said, label = _label(wanted), _label(name)
    if not said or not label:
        return 0.0
    if said == label:
        return 1.0
    if web_safe.same_control(said, label):
        return 0.95
    return 0.9 if _holds(wanted, name) else 0.0


def _card_of(hands: Any, live: Live, want: web_page.Want) -> tuple[int, list[int]]:
    """The item of the page the words name ("the second product", "the one about tea"), as (the place of its link
    in the page's order, the places of the links of every item of its kind); (-1, []) when the page's items cannot
    be told from its structure."""
    try:
        cards = [c for c in hands.cards() if not c.ad and not c.out]
    except Exception:  # noqa: BLE001 - the page's items could not be read: the controls themselves decide
        log.info("web.press: the page's items could not be read", exc_info=True)
        return -1, []
    choice = web_page.choose(cards, want, live.url)
    if choice.card is None and want.kind != web_page.ANY:  # "product" where the page does not say what its items are
        choice = web_page.choose(cards, dataclasses.replace(want, kind=web_page.ANY), live.url)
    if choice.card is None:
        return -1, []
    anchors: list[int] = []
    chosen_at = -1
    for card in [c for c in cards if c.kind == choice.card.kind]:
        label = _label(card.text)
        at = next((n for n, i in enumerate(live.items) if i.role == "link" and _label(i.name) == label
                   and n not in anchors), -1)
        if at < 0:
            continue
        anchors.append(at)
        if card is choice.card:
            chosen_at = at
    return (chosen_at, sorted(anchors)) if chosen_at >= 0 else (-1, [])


def _belongs(at: int, anchors: list[int]) -> int:
    """The item a control at place ``at`` belongs to: the one whose link stands before it in the page's own order
    (the first item for what stands before them all)."""
    before = [a for a in anchors if a <= at]
    return before[-1] if before else anchors[0]


def _of_item(hands: Any, live: Live, words: str, fit: list[tuple]) -> tuple[list[tuple], str]:
    """Among the controls that fit, those of the item ``words`` name: (them, why none).

    The page's own items decide where they can be told (part 1's cards: each control belongs to the item whose
    link stands before it). Where they cannot, the controls themselves do: "the second" is the second such control,
    and "the one about tea" is the control that follows the line with those words most closely."""
    want = web_page.parse_which(words)
    chosen, anchors = _card_of(hands, live, want)
    if chosen >= 0:
        mine = [t for t in fit if _belongs(t[1], anchors) == chosen]
        return mine, "" if mine else "that item has no such control"
    ordered = sorted(fit, key=lambda t: t[1])
    if want.nth and not want.text:
        index = want.nth - 1 if want.nth > 0 else len(ordered) + want.nth
        if 0 <= index < len(ordered):
            return [ordered[index]], ""
        return [], f"only {len(ordered)} such controls are on the page, so there is no number {abs(want.nth)}"
    if want.text:
        marks = [at for at, i in enumerate(live.items)
                 if i.role in ("text", "link") and _holds(want.text, i.name)]
        best: tuple | None = None
        for mark in marks:
            for entry in ordered:
                gap = entry[1] - mark if entry[1] >= mark else (mark - entry[1]) + OF_REACH
                if gap <= 2 * OF_REACH and (best is None or gap < best[0]):
                    best = (gap, entry)
        if best is not None and best[0] <= OF_REACH + 3:
            return [best[1]], ""
        return [], f'nothing on the page near such a control holds "{want.text[:60]}"'
    return [], "which item was not understood"


@dataclass
class Found:
    item: Any = None
    at: int = -1  # its place in the page's order
    count: int = 0  # how many controls fit
    why: str = ""  # why none was taken
    near: list[str] = field(default_factory=list)
    note: str = ""


def _find_control(hands: Any, live: Live, args: dict[str, Any]) -> Found:
    wanted = " ".join(str(args.get("text") or "").split())
    roles = KIND_ROLES.get(str(args.get("kind") or ""), PRESS_ROLES)
    pool = [(at, i) for at, i in enumerate(live.items) if i.role in roles and str(i.name).strip()]
    scored = [(1.0 if not wanted else _fits(wanted, i.name), at, i) for at, i in pool]
    fit = [(s, at, i) for s, at, i in scored if s >= 0.9]
    close = [i for s, _at, i in sorted(scored, key=lambda t: -t[0]) if 0.0 < s < 0.9]
    out = Found(near=[" ".join(str(i.name).split())[:40] for i in (close or [i for _s, _at, i in scored])[:5]])
    if not fit:
        out.why = "none"
        return out
    of = " ".join(str(args.get("of") or "").split())
    if of:
        fit, why = _of_item(hands, live, of, fit)
        if not fit:
            out.why = why
            return out
    best = max(s for s, _at, _i in fit)
    fit = sorted([t for t in fit if t[0] == best] or fit, key=lambda t: t[1])
    out.count = len(fit)
    nth = int(args.get("nth") or 0)
    if nth:
        index = nth - 1 if nth > 0 else len(fit) + nth
        if not 0 <= index < len(fit):
            out.why = f"only {len(fit)} fit, so there is no number {abs(nth)}"
            return out
        _s, out.at, out.item = fit[index]
        return out
    shown = [t for t in fit if live.shown(t[2])]
    _s, out.at, out.item = (shown or fit)[0]
    if len(fit) > 1:
        out.note = (f" {len(fit)} controls on the page fit; this is the first "
                    f"{'in view' if shown else 'in the page'} (nth or of picks another).")
    return out


def _near(live: Live, at: int) -> str:
    """The words that stand just before a control in the page's order (the name of the product a button belongs
    to): with its own words and how many such controls there are, what makes it THAT control."""
    for item in reversed(live.items[max(0, at - 12):max(0, at)]):
        if item.role in ("text", "link") and len(_label(item.name)) >= 3:
            return _label(item.name)[:80]
    return ""


def _link_address(hands: Any, live: Live, item: Any) -> str:
    """The address of this very link, as the page gives it: the one link with these words at this place. "" when
    the page gives none there, and when two links with these words stand so close that which of them the address
    belongs to cannot be told. Another link's address is never borrowed, however alike the two read."""
    label = _label(item.name)

    def here(rect: Any, other: Any) -> bool:
        x, y = tuple(other.screen_rect)[:2]
        return abs(rect[0] - x) <= 3 and abs(rect[1] - y) <= 3

    given = [(str(address or ""), rect) for text, address, rect, _off in hands.links(live.hwnd)
             if _label(text) == label and here(rect, item)]
    if len(given) != 1:
        return ""
    address, rect = given[0]
    twins = [i for i in live.items if i.role == "link" and _label(i.name) == label and here(rect, i)]
    return address if len(twins) == 1 and twins[0] is item else ""


_SALT = secrets.token_bytes(16)  # a digest of what a form holds says nothing to anyone who reads a log


def _digest(lines: list[str]) -> str:
    return hashlib.blake2b("\n".join(lines).encode("utf-8", "replace"), key=_SALT, digest_size=16).hexdigest()


@dataclass
class Around:
    """What else the page holds, for judging a press or a typed value."""

    fields: list[tuple[str, str]] = field(default_factory=list)  # (label, id) of every field and list box
    form: int = 0  # how many things take an answer: fields that are not the search box, lists, radios, checkboxes
    filled: list[tuple[str, str]] = field(default_factory=list)  # (label, what it holds): the first few, for a question
    more: int = 0  # how many more fields and lists hold something than ``filled`` names
    state: str = ""  # why the page holds form state that this press could send ("" when it holds none)
    elsewhere: int = 0  # how many things hold something in a part of the page this press does not send
    digest: str = ""  # of ALL the page's form holds, in full: every text, every tick, every choice
    search: bool = False  # the page has a search box of its own
    typed: bool = False  # what this press could send holds typed text (or a field that cannot be read)
    address: str = ""  # a link's own address, as the page gives it for that very link ("" when it gives none)


def _may_send(control: Any, thing: Any) -> bool:
    """Could a press of a control send what a thing of the page holds? Each is given as the parts of the page it is
    inside of (``Hands.parts``: forms, searches, dialogs, and the page's navigation, side, head and foot panels).

    Yes, unless the page's own structure says no: the thing stands in a panel (a navigation or side panel, the
    page's head or foot, a dialog, a search) that the control is not in; or the control stands in a form, a search
    or a dialog of its own and the thing stands in another one. Whatever cannot be told is yes; so is a thing that
    stands in no form at all (a page may tie it to any form); and so is a page that marks no parts: there any
    button may send anything."""
    if control is None or thing is None:
        return True
    inside = {key for _kind, key in control}
    if any(kind in _PANELS and key not in inside for kind, key in thing):
        return False
    own = {key for kind, key in control if kind in _HOLDERS}
    theirs = {key for kind, key in thing if kind in _HOLDERS}
    if own and theirs and not own & theirs:
        return False
    return True


def _around(hands: Any, live: Live, but: Any = None, control: Any = None, own: bool = False) -> Around:
    """Read what the page's form holds. ``but``: the field being typed into, whose own text is not counted.

    Form state is: a field that holds text, or whose text cannot be read; a list with a choice; a ticked box; a
    chosen option; a field without a name; and anything left unread because the page has more than is read.

    Without ``control`` all of the page counts (any button of a page may send what the page holds). With the
    ``control`` that is to be pressed, only what that press could send counts (``_may_send``): a default choice in
    a side panel, or what another form holds, is not sent by a button that stands elsewhere. What the page holds
    as a whole is still in ``digest``, ``filled`` and ``more``.

    ``own`` (the on-screen worker's question, which is ADDED to every check that step has anyway): only what
    stands in the control's own form, search or dialog counts. A sort list or a ticked filter somewhere on a
    listing page is not what "Show more" or the page's menu sends; and what cannot be told adds no question."""
    out = Around()
    held: list[str] = []
    reads = holding = 0
    whys: list[tuple[Any, str]] = []  # (the thing that holds it, or None for the page as a whole; why)
    takers: list[Any] = []  # the things that take an answer
    searches: set[int] = set()  # the site's own search boxes

    if live.cut:
        whys.append((None, "the page has more on it than Voxling reads"))
    if live.unnamed:
        whys.append((None, "the page has a field without a name"))
    for item in live.items:
        role = str(item.role)
        if role in ("field", "combobox"):
            ident = str(getattr(item, "automation_id", "") or "")
            out.fields.append((str(item.name), ident))
            if web_safe.search_field(item.name, ident, live.url):
                out.search = True
                searches.add(id(item))
            else:
                takers.append(item)
            if item is but:
                continue
            reads += 1
            if reads > FIELDS_READ:
                whys.append((None, "the page has more fields than Voxling reads"))
                continue
            text = hands.value(item)
            if text is None:
                whys.append((item, "what a field holds cannot be read"))
                held.append(f"{role}|{item.name}|?")
            elif str(text).strip():
                whys.append((item, "a field holds text" if role == "field" else "a list has a choice"))
                held.append(f"{role}|{item.name}|{text}")
                holding += 1
                if len(out.filled) < FILLED_MAX:
                    out.filled.append((web_safe.shown(item.name, 40), web_safe.shown(text, 40)))
        elif role in ("radio", "checkbox"):
            takers.append(item)
            reads += 1
            if reads > FIELDS_READ:
                whys.append((None, "the page has more boxes than Voxling reads"))
                continue
            is_now = str(hands.state(item) or "")
            if is_now != "off":
                whys.append((item, ("a box is ticked" if role == "checkbox" else "an option is chosen")
                             if is_now == "on" else "whether a box is ticked cannot be read"))
                held.append(f"{role}|{item.name}|{is_now or '?'}")
        elif role == "slider":
            takers.append(item)
    sent = lambda thing: True  # noqa: E731 - the whole page counts
    whole = True  # what is true of the page as a whole (more on it than is read, a field without a name) counts
    if own:
        sent, whole = (lambda thing: False), False  # noqa: E731 - until the control's own form is known
    if control is not None and (own or takers or any(thing is not None for thing, _why in whys)):
        things = list({id(t): t for t in [w[0] for w in whys if w[0] is not None] + takers}.values())
        try:
            got = list(hands.parts([control] + things))
        except Exception:  # noqa: BLE001 - what cannot be read is not known, and then all of it counts
            log.info("web: the parts of the page could not be read", exc_info=True)
            got = []
        if len(got) == len(things) + 1:
            where = {id(t): p for t, p in zip(things, got[1:])}
            if own:
                mine = {key for kind, key in (got[0] or ()) if kind in _HOLDERS}
                whole = bool(mine)
                sent = lambda thing: any(kind in _HOLDERS and key in mine  # noqa: E731
                                         for kind, key in (where.get(id(thing)) or ()))
            else:
                sent = lambda thing: _may_send(got[0], where.get(id(thing)))  # noqa: E731
    # (For the on-screen worker's added question, the words in the site's own search box are no form that is
    # sent: running the search is what its button is for, and asking "send this?" there is asking about a search.)
    counted = [why for thing, why in whys
               if (whole if thing is None else sent(thing) and not (own and id(thing) in searches))]
    out.state = counted[0] if counted else ""
    out.typed = any(why in ("a field holds text", "what a field holds cannot be read") for why in counted)
    out.elsewhere = len(whys) - len(counted)
    out.form = sum(1 for thing in takers if sent(thing))
    out.more = holding - len(out.filled)
    out.digest = _digest(held) if held or whys else ""
    return out


def _classify(hands: Any, live: Live, item: Any, own: bool = False) -> tuple[web_safe.Verdict, Around]:
    """The class of a press of ``item``: from the control's own words and kind, what it sits in, the page it is on
    and what the page's form holds (``own``: only the control's own form, see ``_around``). Whatever cannot be
    read is not known, which asks."""
    role = str(item.role)
    try:
        # Only a button or a tab can run without a question, so only for those is it read what the press could
        # send; for everything else the whole page counts, which costs nothing to read.
        around = _around(hands, live, control=item if role in ("button", "tab") else None, own=own)
        parents = hands.parents(item)
        address = _link_address(hands, live, item) if role == "link" else ""
    except Exception:  # noqa: BLE001 - what cannot be read is not known: the strict answer
        log.info("web.press: the control's surroundings could not be read", exc_info=True)
        return web_safe.Verdict(web_safe.UNKNOWN, "its surroundings could not be read"), Around()
    verdict = web_safe.classify_press(role, item.name, address=address, parents=parents, page_url=live.url,
                                      fields=around.fields, form=around.form, state=around.state,
                                      secure=live.secure)
    around.address = address
    return verdict, around


def _banner_part(hands: Any, live: Live, item: Any, about: list[Any]) -> tuple[Any, int]:
    """The cookie notice this control stands in: (a key that is the same for the same part, how many steps above
    the control it is), or (None, 0) when it stands in none.

    A cookie notice is ONE part of the page, smaller than the page's view, that holds the control, a line with the
    word "cookie" in it, and beside the control a choice to accept or to choose which cookies. Standing near such a
    line on the screen is not standing with it, the name of a part says nothing, and neither do the control's own
    words."""
    _vx, _vy, vw, vh = live.view
    if vw <= 0 or vh <= 0:
        return None, 0
    _x, y, _w, h = item.screen_rect
    middle = y + h / 2.0

    def near(things: list[Any], limit: int) -> list[Any]:
        return sorted((t for t in things if t is not item),
                      key=lambda t: abs((t.screen_rect[1] + t.screen_rect[3] / 2.0) - middle))[:limit]

    best: tuple[Any, int] | None = None
    for line in near(about, 4):
        try:
            part = hands.holder(item, line)
        except Exception:  # noqa: BLE001
            part = None
        if not part:
            continue
        _px, _py, pw, ph = tuple(part.get("rect") or (0, 0, 0, 0))
        if pw <= 0 or ph <= 0 or pw * ph > BANNER_SHARE * vw * vh:
            continue  # that is the page, or most of it: not a notice
        up = int(part.get("up") or 0)
        if best is None or up < best[1]:
            best = (("part", tuple(part.get("key") or ())), up)
    if best is None:
        return None, 0
    if web_safe.notice_choice(item.name) and web_safe.refusal_rank(item.name) < 0:
        return best  # it is itself the notice's choice to accept, or to choose which
    others = [i for i in live.items if i.role in ("button", "link") and live.shown(i)
              and web_safe.notice_choice(i.name) and web_safe.refusal_rank(i.name) < 0]
    for other in near(others, 8):
        try:
            shared = hands.holder(item, other)
        except Exception:  # noqa: BLE001
            shared = None
        if shared and int(shared.get("up") or 0) <= best[1]:
            return best  # the other choice stands inside the same part
    return None, 0


def _banner_choice(hands: Any, live: Live, accept: bool) -> tuple[Any, str]:
    """The control of the page's cookie notice to press: (it, why none). A choice counts only when its own words
    are a cookie choice (a refusal; with ``accept`` an acceptance) AND it stands in the notice (``_banner_part``).
    The most private one is taken. Whatever is found, pressing it asks the user first."""
    about = [i for i in live.items if web_safe.COOKIE_WORDS.search(_label(i.name))]
    if not about:
        return None, "the page shows nothing about cookies"
    found: list[tuple[int, int, int, Any]] = []
    for order, item in enumerate(live.items):
        if item.role not in ("button", "link") or not str(item.name).strip() or not live.shown(item):
            continue
        refusal = web_safe.refusal_rank(item.name)
        rank = (0 if refusal < 0 and web_safe.ACCEPTS.search(_label(item.name)) else -1) if accept else refusal
        if rank < 0:
            continue
        key, up = _banner_part(hands, live, item, about)
        if key is not None:
            found.append((rank, up, order, item))
    if not found:
        return None, ("the page's cookie notice shows no accept button" if accept else
                      "no cookie notice on the page offers a refusal on its face (only to accept, or to open its "
                      "settings)")
    return min(found, key=lambda f: f[:3])[3], ""


# =========================================================================== pressing

# What a form holds, for the text of a question: kept here, in memory, and never in a step's arguments (which are
# logged and kept in History). A plan carries only the key, and a keyed digest of ALL the form holds.
_HELD: dict[str, dict[str, Any]] = {}


def _keep(around: Around) -> str:
    while len(_HELD) >= 24:
        _HELD.pop(next(iter(_HELD)))
    token = secrets.token_hex(8)
    _HELD[token] = {"filled": [tuple(pair) for pair in around.filled[:FILLED_MAX]], "more": max(0, int(around.more))}
    return token


def _held(plan: Any) -> dict[str, Any]:
    return dict(_HELD.get(str(plan.get("held") or ""), {})) if isinstance(plan, dict) else {}


def _fragment(url: Any) -> str:
    """What follows the "#" of an address, as a digest: an app that keeps its pages there shows another page when
    it changes ("#/product/tea" to "#/product/gold-bar")."""
    try:
        fragment = urlsplit(str(url or "")).fragment
    except ValueError:
        fragment = "?"
    return _digest([fragment]) if fragment else ""


def _beside(hands: Any, live: Live, at: int) -> str:
    """A digest of what stands around a control: the lines on both sides of it and the heading of its part of the
    page. With its own words and its place, what makes it THAT control: the same button under another product's
    name, or above another price, is not the one a question was about."""
    if at < 0:
        return ""

    def lines(items: Any) -> list[str]:
        out = []
        for item in items:
            if item.role in ("text", "link", "heading", "image") and str(item.name).strip():
                out.append(" ".join(str(item.name).split())[:160])
                if len(out) >= BESIDE:
                    break
        return out

    try:
        headings = {_label(text) for text, _level in hands.headings(live.hwnd)}
    except Exception:  # noqa: BLE001 - the lines beside it still say which control it is
        headings = set()
    section = next((_label(i.name) for i in reversed(live.items[:at]) if _label(i.name) in headings), "")
    return _digest(["before"] + lines(reversed(live.items[:at])) + ["after"] + lines(live.items[at + 1:])
                   + ["under", section])


def _where_it_is(hands: Any, live: Live, item: Any, at: int) -> dict[str, Any]:
    """What makes this THE control, on THE page, in THE window: stored before a question, compared after the yes."""
    return {"hwnd": int(live.hwnd or 0), "page": web_links.page_key(live.url), "frag": _fragment(live.url),
            "rect": [int(v) for v in tuple(getattr(item, "screen_rect", (0, 0, 0, 0)))[:4]],
            "beside": _beside(hands, live, at)}


def _moved_away(live: Live, plan: dict[str, Any]) -> str:
    """Why this is no longer the window and the page the plan was made on ("" when it is)."""
    if int(plan.get("hwnd") or 0) != int(live.hwnd or 0):
        return "another browser window is in front now"
    if str(plan.get("page") or "") != web_links.page_key(live.url) or str(plan.get("frag") or "") != _fragment(live.url):
        return "the page in front has another address now"
    return ""


def _same_place(item: Any, plan: dict[str, Any]) -> bool:
    was = list(plan.get("rect") or [])
    now = [int(v) for v in tuple(getattr(item, "screen_rect", (0, 0, 0, 0)))[:4]]
    return len(was) == 4 and all(abs(int(a) - b) <= 2 for a, b in zip(was, now))


def _off_this_pc(live: Live) -> bool:
    """In private mode set to this PC only: is the page in front one of an online service? Pressing or typing there
    sends something to it."""
    try:
        return bool(private.local_only()) and not private.on_this_pc(live.url)
    except Exception:  # noqa: BLE001 - not known is not "on this PC"
        return True


def _private_refusal() -> SkillResult:
    return _fail(f"Not done: {private.BLOCKED} The page in front is not on this PC, so nothing was pressed or typed "
                 "on it.", private.BLOCKED, code="private_mode")


def _in_notice(hands: Any, live: Live, item: Any) -> bool:
    """Does this button or link stand in the page's cookie notice?"""
    if item.role not in ("button", "link"):
        return False
    about = [i for i in live.items if web_safe.COOKIE_WORDS.search(_label(i.name))]
    try:
        return bool(about) and _banner_part(hands, live, item, about)[0] is not None
    except Exception:  # noqa: BLE001
        return False


def _locate(hands: Any, live: Live, args: dict[str, Any], ctx: SkillContext) -> tuple[Found, web_safe.Verdict, Around] | SkillResult:
    """Find the control a call names and give it its class. Used before a question and again after its yes."""
    from . import web_go

    cookies = str(args.get("cookies") or "")
    if cookies:
        request = str(getattr(ctx, "request", "") or "")
        accept = cookies == "accept"
        if request and not web_safe.asked(web_safe.ASKED_ABOUT_BANNER, request):
            return _fail("Not done: a cookie banner is closed only when the user asks for it, and their request "
                         "does not mention it. Nothing was pressed.", BANNER_ONLY_ASKED, code="banner_not_asked_for")
        if accept and request and not web_safe.asked(web_safe.ASKED_TO_ACCEPT, request):
            return _fail('Not done: the user did not say to accept. Call again with cookies "reject", which '
                         "takes the banner's most private choice.", BANNER_ONLY_ASKED, code="accept_not_said")
        item, why = _banner_choice(hands, live, accept)
        if item is None:
            return _fail(f"Not done: {why}. Nothing was pressed. Tell the user what the banner offers, or use "
                         "screen_job.", NO_REFUSAL, code="no_banner_choice")
        around = _around(hands, live)
        if accept:
            verdict = web_safe.Verdict(web_safe.TERMS, "it accepts what the cookie notice asks")
        else:
            verdict = web_safe.Verdict(web_safe.BANNER, "the most private choice the page's cookie notice offers")
        if item.role == "link":  # a link of a notice is a link: where it leads is judged as any link's is
            leads = web_safe.link_leads(_link_address(hands, live, item), live.url)
            if not leads.cls.harmless and not accept:
                verdict = leads
        return Found(item, next(n for n, i in enumerate(live.items) if i is item), 1), verdict, around
    if not (args.get("text") or args.get("kind")):
        return _fail("Not done: say which control, by its words (text) or its kind and number (kind, nth).",
                     web_go.NO_SUCH_CONTROL, code="no_control_named")
    found = _find_control(hands, live, args)
    if found.item is None:
        wanted = web_safe.shown(args.get("text") or args.get("kind") or "", 60)
        if found.why == "none":
            near = ", ".join(f'"{web_safe.shown(n, 40)}"' for n in found.near)
            return _fail(f'Not pressed: the page has no control like "{wanted}"'
                         + (f" (nearest: {near})" if near else "") + ". Only the page was searched, never "
                         "the browser's own tabs or toolbar. Nothing was pressed. If it is drawn as a picture, "
                         "use screen_job.", web_go.NO_SUCH_CONTROL, {"near": found.near}, code="control_not_found")
        return _fail(f'Not pressed: {found.why}. Nothing was pressed.', web_go.NO_SUCH_CONTROL,
                     code="control_not_picked")
    verdict, around = _classify(hands, live, found.item)
    if (verdict.cls.harmless or verdict.cls in (web_safe.CHANGE, web_safe.UNKNOWN)) and _in_notice(hands, live, found.item):
        # Standing in the cookie notice never makes a press harmless: it makes it a choice of that notice.
        verdict = web_safe.Verdict(web_safe.BANNER, "it stands in the page's cookie notice")
    return found, verdict, around


def switched_on() -> bool:
    return bool(features.WEB_PRESS_AND_TYPE)


def not_switched_on(what: str = "pressed") -> SkillResult:
    """The answer to a press or a typed value while that part is not switched on: nothing is read or touched, and
    the step goes to the on-screen worker, which asks its own questions."""
    from . import web_go

    return _fail(f"Not {what}: Voxling does not press or type on a web page from the page's structure in this "
                 "version. Use screen_job for this step: it works on the screen and asks the user first where it "
                 "has to. Nothing was touched.", web_go.NOT_BY_STRUCTURE, code="not_switched_on")


def _plan_press(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    if not switched_on():
        return not_switched_on()
    hands = HANDS()
    try:
        live = _read(hands)
        problem = _trouble(live)
        if problem is not None:
            return problem
        if _off_this_pc(live):
            return _private_refusal()
        located = _locate(hands, live, args, ctx)
        if isinstance(located, SkillResult):
            return located
        found, verdict, around = located
        item = found.item
        if not getattr(item, "enabled", True):
            return _fail(f'Not pressed: "{web_safe.shown(item.name)}" is disabled on the page right now (greyed '
                         "out). Something else may have to be chosen or filled in first.", DISABLED, code="disabled")
        label = _label(item.name)
        alike = [i for i in live.items if i.role in PRESS_ROLES and _label(i.name) == label]
        plan = {"class": verdict.cls.id, "area": verdict.cls.area, "name": web_safe.shown(item.name, 80),
                "role": str(item.role), "site": web_safe.shown(live.site, 60), "why": verdict.why, "label": label,
                "note": found.note, "count": found.count, "near": _near(live, found.at), "of": len(alike),
                "nth": 1 + next((n for n, i in enumerate(alike) if i is item), 0), "digest": around.digest,
                **_where_it_is(hands, live, item, found.at)}
        if around.filled and not verdict.cls.harmless:
            plan["held"] = _keep(around)
        return {**args, PLAN: plan}
    finally:
        hands.close()


def _class_of(plan: Any) -> web_safe.PressClass:
    return web_safe.CLASSES.get(str(plan.get("class") or ""), web_safe.UNKNOWN) if isinstance(plan, dict) \
        else web_safe.UNKNOWN


def _question(args: dict[str, Any], plan: dict[str, Any], cls: web_safe.PressClass, values: bool) -> Any:
    """The words of a question: the site, the control, which one of several it is, and what a form holds. Words
    that come from the page are shown as one line without quotation marks of their own (``web_safe.shown``), so
    they cannot end the question's own and add a sentence to it. ``values``: with what the form's fields hold
    (the card); without, their labels only (what is said aloud)."""
    name = web_safe.shown(plan.get("name"), 80)
    site = web_safe.shown(plan.get("site"), 60) or "this page"
    if plan.get("option"):
        parts = [fmt(cls.reason if cls not in (web_safe.FORM, web_safe.DETAILS, web_safe.FILL) else
                     web_safe.UNKNOWN.reason, name=web_safe.shown(args.get("text"), 80), site=site),
                 fmt(web_safe.IN_LIST, field=name)]
    elif plan.get("typing"):
        template = web_safe.FORM.reason if args.get("submit") else web_safe.FILL.reason
        parts = [fmt(template, text=web_safe.shown(args.get("text"), 80), name=name, site=site)]
    else:
        template = web_safe.PRESS_FORM if cls in (web_safe.FORM, web_safe.DETAILS, web_safe.FILL) else cls.reason
        parts = [fmt(template, name=name, site=site)]
        count = int(plan.get("of") or 0)
        if count > 1:
            near = web_safe.shown(plan.get("near"), 60)
            parts.append(fmt(web_safe.WHICH, n=int(plan.get("nth") or 1), count=count, near=near) if near else
                         fmt(web_safe.WHICH_PLAIN, n=int(plan.get("nth") or 1), count=count))
    held = _held(plan)
    if held.get("filled"):
        fields = ", ".join(f'{label} "{value}"' if values else label for label, value in held["filled"])
        more = int(held.get("more") or 0)
        parts.append(fmt(web_safe.HOLDS_MORE, fields=fields, n=more) if more > 0 else
                     fmt(web_safe.HOLDS, fields=fields))
    return parts[0] if len(parts) == 1 else join(*parts)


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    """Harmless classes run at once. Every other class asks: with a permission kind that can never be allowed for
    good, and with a question kind the app asks in its own voice (pay, install, credentials, privacy), so that a
    spoken yes counts only after the app itself said what will happen. Whatever goes wrong here asks too, in that
    same voice."""
    try:
        plan = args.get(PLAN)
        cls = _class_of(plan)
        if cls.harmless:
            return SAFE
        plan = plan if isinstance(plan, dict) else {}
        spoken = _question(args, plan, cls, False) if _held(plan).get("filled") else ""
        return Risk("confirm", _question(args, plan, cls, True), cls.kind or web_safe.WEB, spoken=spoken,
                    permission=cls.permission)
    except Exception:  # noqa: BLE001 - a question that cannot be worded is still asked, never skipped
        log.exception("web: the question for a step on a page could not be worded")
        return Risk("confirm", fmt(web_safe.UNKNOWN.reason, name="?", site="this page"), web_safe.WEB,
                    permission=web_safe.UNKNOWN.permission)


def _says(hands: Any, item: Any) -> dict[str, str]:
    """What the control says of itself now (``Hands.states``); ``{}`` where it says nothing or cannot be asked."""
    try:
        return dict(hands.states(item) or {})
    except Exception:  # noqa: BLE001 - "cannot tell"
        return {}


def _mark(hands: Any, live: Live, item: Any) -> dict[str, Any]:
    """What is compared before and after a press."""
    names = hashlib.sha1("\n".join(f"{i.role}|{i.name}" for i in live.items).encode("utf-8", "replace")).hexdigest()
    place = hands.scroll(live.hwnd) if live.hwnd else {}
    return {"url": live.url, "title": live.title, "count": len(live.items), "names": names,
            "boxes": sum(1 for i in live.items if i.role in ("window", "dialog")),
            "state": hands.state(item) if item is not None else "", "there": item is not None,
            "says": _says(hands, item) if item is not None else {},
            "place": _percent(float(place["at"])) if "at" in place else -1, "view": _signature(live),
            "shown": sum(1 for i in live.items if live.shown(i))}


_OPEN_WORDS = {"open": "open", "closed": "closed", "partly": "partly open"}


def _changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What is different on the page, in words. A press shows in what the page lists, and also in what the
    control says of itself: a menu whose lines were on the page all along only flips from closed to open."""
    out = []
    if after["url"] != before["url"]:
        out.append("the page's address is now " + web_read.short_address(after["url"]))
    if after["title"] != before["title"] and after["title"]:
        out.append(f'the window\'s title is now "{after["title"][:60]}"')
    both = before["there"] and after["there"]
    if both and after["state"] != before["state"] and after["state"]:
        out.append(f"the control is now {after['state']}")
    was, now = before.get("says") or {}, after.get("says") or {}
    if both and now.get("expanded") != was.get("expanded") and now.get("expanded") in _OPEN_WORDS:
        out.append(f"the control now says it is {_OPEN_WORDS[now['expanded']]}")
    if after["boxes"] != before["boxes"]:
        out.append("a box opened on the page" if after["boxes"] > before["boxes"] else "a box closed on the page")
    if after["count"] != before["count"]:
        more = after["count"] - before["count"]
        out.append(f"the page shows {abs(more)} {'more' if more > 0 else 'fewer'} things")
    elif after["names"] != before["names"]:
        out.append("what the page lists changed")
    if before["there"] and not after["there"] and not out:
        out.append("the control is gone from the page")
    if not out and after["place"] != before["place"] and after["place"] >= 0:
        out.append(f"the page moved to {after['place']}% of the way down")
    if not out and after["view"] != before["view"]:
        out.append("what is in view changed")
    return out


def _measured(hands: Any, live: Live, mark: dict[str, Any]) -> dict[str, Any]:
    """A mark as numbers and kinds, for a result that explains itself (``TRACE``): no text of the page."""
    kinds: dict[str, int] = {}
    for item in live.items:
        kinds[str(item.role)] = kinds.get(str(item.role), 0) + 1
    try:
        focus = str(hands.focus_role(live.hwnd) or "")
    except Exception:  # noqa: BLE001
        focus = ""
    return {"things": mark["count"], "in_view": mark["shown"], "boxes": mark["boxes"], "by_kind": kinds,
            "control_there": mark["there"], "control_state": mark["state"], "control_says": dict(mark["says"]),
            "place": mark["place"], "focus_on": focus, "cut": bool(live.cut)}


def _differs(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Which of the compared things are different, as their keys (``TRACE``)."""
    return [key for key in ("url", "title", "state", "says", "boxes", "count", "names", "there", "place", "view",
                            "shown") if before.get(key) != after.get(key)]


def _watch(hands: Any, win: tuple[int, str, str], before: dict[str, Any], item: Any,
           waits: tuple[float, ...], trace: dict[str, Any] | None = None) -> tuple[Live, list[str]]:
    """Look at the page until something changed, or the waits ran out."""
    live = Live()
    mark = before
    looks = 0
    changed: list[str] = []
    for pause in waits:
        SLEEP(pause)
        now = hands.window() or win
        live = _read(hands, now)
        there = _same(live, item) if item is not None else None
        mark = _mark(hands, live, there)
        looks += 1
        changed = _changes(before, mark)
        if changed:
            break
    if trace is not None:
        trace.update(looks=looks, after=_measured(hands, live, mark), differs=_differs(before, mark))
    return live, changed


def _way(role: str, cls_id: str, offered: list[str], says: dict[str, str]) -> str:
    """The ONE pattern a control is pressed by ("" when it offers none): its kind's own first; for a control that
    only opens or closes a part of the page, the pattern that opens; never the one for opening on a control that
    says it has nothing to open."""
    order = _BY_ROLE.get(role) or (_OPENS if cls_id in _OPENING else _PRESSES)
    for pattern in order:
        if pattern not in offered or (pattern == "ExpandCollapse" and says.get("expanded") == "leaf"):
            continue
        return pattern
    return ""


def _press_once(hands: Any, item: Any, cls_id: str = "", state: str = "",
                trace: dict[str, Any] | None = None) -> tuple[bool | None, str, str]:
    """Press ``item`` by ONE pattern of its own: (sent, how, why not). ``sent`` is None when it offers none (then
    nothing was sent at all). A pattern that failed is never followed by another one: the page may have carried it
    out before it gave the error, and a second press would undo it."""
    role = str(item.role)
    try:
        offered = [str(p) for p in hands.patterns(item) or []]
    except Exception:  # noqa: BLE001 - what it offers is not known: nothing is pressed by a guess
        offered = []
    says = _says(hands, item)
    pattern = _way(role, cls_id, offered, says)
    if trace is not None:
        trace.update(offered=sorted(offered), says_before=dict(says), chosen=pattern)
        try:
            trace["control"] = hands.facts(item)
        except Exception:  # noqa: BLE001
            trace["control"] = {}
    if not pattern:
        return None, "", "it offers no action of its own"
    done = hands.press(item, pattern, state if pattern == "Toggle" else "")
    ok, sent = bool(getattr(done, "ok", False)), bool(getattr(done, "sent", False))
    if trace is not None:
        try:
            used, ended = hands.went(item)
        except Exception:  # noqa: BLE001
            used, ended = "", 0
        trace.update(used=used, ok=ok, sent_before_error=sent and not ok, error=str(getattr(done, "error", "") or ""),
                     ended="%08x" % ended if ended else "")
    if ok or sent:
        return True, f"its own {_ACTION[pattern]} action", ""
    return False, "", str(getattr(done, "detail", "") or getattr(done, "error", "") or "its own action failed")


def _do_press_item(hands: Any, win: tuple[int, str, str], live: Live, item: Any, state: str = "",
                   cls_id: str = "", trace: dict[str, Any] | None = None) -> tuple[bool, str, str, str]:
    """Press ``item`` the way it offers: (sent, how, why not, what stopped a click: "", "covered" or "held").
    ``state``: "on" or "off" for a box that is to end that way (its own action is asked for that state, so a press
    that comes twice cannot flip it back)."""
    sent, how, why = _press_once(hands, item, cls_id, state, trace)
    if sent is not None:
        # It has an action of its own. When that failed (disabled, gone, refused) it is never pressed a second
        # way, which could press it twice.
        return bool(sent), how, why, ""
    # No action of its own: a click at its centre, posted to the browser's window only (the pointer stays put).
    there = item
    if not live.shown(item):
        hands.show(item)
        SLEEP(0.15)
        live = _read(hands, win)
        there = _same(live, item)
    if there is None or not live.shown(there):
        return False, "", why + "; and it could not be brought into view for a click", ""
    x, y, w, h = there.screen_rect
    cx, cy = x + w // 2, y + h // 2
    # A click goes to whatever is at that point. The page is asked what is there first: when it is not this
    # control (a banner or a box lies over it), no click is sent.
    if not hands.on_top(there, cx, cy):
        return False, "", "something else is at its place on the page (it is covered, or the page did not say)", "covered"
    # A click sent while Ctrl, Shift or Alt is held is another press (a new tab, a download, a range): none is sent.
    if hands.held():
        return False, "", "a Ctrl, Shift, Alt or Windows key is held down", "held"
    if trace is not None:
        trace["chosen"] = "click"
    if hands.click(win[0], cx, cy):
        return True, "a click at its centre, sent to the browser's window only", "", ""
    return False, "", why + "; and a click could not be sent to the browser's window", ""


def _press(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from . import web_go

    if not switched_on():
        return not_switched_on()
    plan = args.get(PLAN)
    if not isinstance(plan, dict):
        planned = _plan_press(dict(args), ctx)
        if isinstance(planned, SkillResult):
            return planned
        plan = planned[PLAN]
        if not _class_of(plan).harmless:  # called around the runner: there was nobody to ask
            return _fail(f'Not pressed: "{plan["name"][:60]}" {_class_of(plan).does}, which needs the user\'s yes.',
                         NEEDS_YES, {"class": plan["class"]}, code="needs_yes")
    cls = _class_of(plan)
    started = time.perf_counter()
    trace: dict[str, Any] | None = {} if TRACE else None
    hands = HANDS()
    try:
        win = hands.window()
        live = _read(hands, win)
        problem = _trouble(live)
        if problem is not None:
            return problem
        # The page is read again: what is pressed is what was asked about, on the page and in the window it was
        # asked about, or nothing is pressed.
        if _off_this_pc(live):
            return _private_refusal()
        away = _moved_away(live, plan)
        if away:
            return _fail(f"Not pressed: {away} than when Voxling looked, so this is not the page the step was for. "
                         "Nothing was pressed. Call again to look at the page as it is now.", PAGE_CHANGED,
                         {"class": cls.id}, code="page_moved_away")
        located = _locate(hands, live, args, ctx)
        found, verdict, around = located if not isinstance(located, SkillResult) else (
            Found(), web_safe.Verdict(web_safe.UNKNOWN), Around())
        item = found.item
        same = item is not None and _label(item.name) == plan.get("label") and verdict.cls.id == cls.id
        if same and not cls.harmless:
            # A question was open meanwhile. The yes was for THAT control and for ALL the form held then: one
            # with the same words in another place, under another name or above another price (the next
            # product's button, after the list changed) is not it, and neither is a form that holds anything else.
            same = (found.count == plan.get("count") and _near(live, found.at) == plan.get("near")
                    and _same_place(item, plan) and around.digest == str(plan.get("digest") or "")
                    and _beside(hands, live, found.at) == str(plan.get("beside") or ""))
        if not same:
            return _fail("Not pressed: the page changed while Voxling waited, and the control is no longer the same. "
                         "Nothing was pressed. Call again to look at the page as it is now.", PAGE_CHANGED,
                         {"class": cls.id}, code="control_changed")
        name, role = str(plan["name"]), str(plan["role"])
        data: dict[str, Any] = {"control": name, "role": role, "class": cls.id, "why_class": plan.get("why", "")}
        if trace is not None:
            data["trace"] = trace
            trace["form_state"] = {"counts": bool(around.state), "elsewhere": around.elsewhere, "take_an_answer": around.form}
        wanted = str(args.get("state") or "")
        if wanted in ("on", "off") and role in ("checkbox", "radio", "tab", "button"):
            is_now = hands.state(item)
            if is_now == wanted:
                return SkillResult(True, f'Not pressed: the {role} "{name[:60]}" is already {wanted}.',
                                   {**data, "state": is_now, "pressed": False}, verified=True,
                                   seen=f"it says it is {wanted}")
        before = _mark(hands, live, item)
        if trace is not None:
            trace["before"] = _measured(hands, live, before)
        sent, how, why, stopped = _do_press_item(hands, win, live, item, wanted if role == "checkbox" else "",
                                                 cls.id, trace)
        if not sent:
            if stopped == "held":
                return _fail(f'Not pressed: the {role} "{name[:60]}" has no action of its own, and {why}, so a click '
                             "would not be the plain click that was meant. No click was sent. Call again when no "
                             "key is held.", KEY_HELD, data, code="key_held")
            if stopped == "covered":
                return _fail(f'Not pressed: the {role} "{name[:60]}" has no action of its own, and {why}. No click '
                             "was sent, so nothing else was pressed in its place. Close what covers it first, or use "
                             "screen_job.", COVERED, data, code="covered")
            return _fail(f'Not pressed: the {role} "{name[:60]}" did not take a press from the page\'s structure '
                         f"({why}). Use screen_job for it.", web_go.NOT_BY_STRUCTURE, data, code="press_not_taken")
        now, changed = _watch(hands, win, before, item, CHANGE_WAITS, trace)
        took = round(time.perf_counter() - started, 2)
        data.update(via=how, took_s=took, changed=changed, pressed=True, page=web_read.short_address(now.url))
        log.info("web.press: a %s of class %s, %s, %d change(s) seen, %.2f s", role, cls.id, how, len(changed), took)
        if not changed:
            data["stopped"] = "nothing_changed"
            return SkillResult(False, f'Pressed the {role} "{name[:60]}" ({how}), but nothing on the page changed in '
                               "2 seconds: not its address, its title, the control's state, a box, or what the page "
                               "lists. Say so; do not say it worked. It may need the pointer (screen_job), or it did "
                               "something the page does not show.", data, error=NOTHING_CHANGED, verified=False,
                               seen="nothing on the page changed")
        names = in_view(now)
        data["in_view"] = names
        if wanted in ("on", "off"):
            there = _same(now, item)
            is_now = hands.state(there) if there is not None else ""
            data["state"] = is_now
            if is_now and is_now != wanted:
                data["stopped"] = "state_not_as_asked"
                return SkillResult(False, f'Pressed the {role} "{name[:60]}", but it says it is {is_now}, not '
                                   f"{wanted}.", data, error=NOTHING_CHANGED, verified=False, seen=f"it is {is_now}")
        return SkillResult(True, f'Pressed the {role} "{name[:60]}" on {plan.get("site") or "the page"} ({how}; it '
                           f"{cls.does}). Then: {'; '.join(changed)}." + str(plan.get("note") or "")
                           + _view_words(names), data, verified=True, seen="; ".join(changed))
    finally:
        hands.close()


# =========================================================================== typing


_FIELD_WORDS = frozenset(_label(w) for w in (
    "the", "a", "field", "box", "input", "text", "textbox", "bar", "area", "حقل", "مربع", "خانة", "campo", "el", "la",
    "de", "del", "casilla", "le", "champ", "zone", "du", "het", "veld", "vak", "invoerveld"))


def _find_field(hands: Any, live: Live, wanted: str) -> tuple[Any, list[str]]:
    """The field ``wanted`` names, by its label or what it is for: (it, the fields the page has)."""
    fields = [i for i in live.items if i.role in FIELD_ROLES and str(i.name).strip()]
    names = [" ".join(str(i.name).split())[:40] for i in fields][:8]
    asked = web_safe.purposes(wanted)
    words = " ".join(t for t in _label(wanted).split() if t not in _FIELD_WORDS) or wanted
    scored: list[tuple[float, int, int, Any]] = []
    for at, item in enumerate(fields):
        score = max(_fits(words, item.name), _fits(wanted, item.name))
        if score >= 0.9:
            score += 1.0  # by its own words: before any field found only by what it is for, or by where it stands
        about = web_safe.purposes(item.name) | web_safe.purposes(web_safe.id_text(getattr(item, "automation_id", "")))
        if score < 0.9 and asked and asked & about:
            score = 0.95
        if score < 0.9 and "search" in asked and any("search" in web_safe.purposes(n) or r == "search"
                                                     for r, n in hands.parents(item) or ()):
            score = 0.92  # found by where it stands; that alone never makes it "the site's own search" (_searching)
        if score >= 0.9:
            scored.append((-score, 0 if live.shown(item) else 1, at, item))
    return (min(scored, key=lambda t: t[:3])[3] if scored else None), names


def _searching(item: Any, live: Live) -> bool:
    """Is this field the site's own search box? Only its OWN label says so, and only when that label is wholly
    search words (the site's own name among them). Where it stands on the page, what its id says, and what the
    user called it, do not."""
    return str(item.role) != "slider" and web_safe.search_field(item.name, getattr(item, "automation_id", ""), live.url)


def _is_list(item: Any, args: dict[str, Any], live: Live) -> bool:
    """Does this call choose an option of a list box (and not type into a search box that is one)?"""
    return str(item.role) == "combobox" and not args.get("submit") and not _searching(item, live)


def _type_verdict(hands: Any, live: Live, item: Any, args: dict[str, Any],
                  ctx: SkillContext) -> tuple[web_safe.Verdict, Around]:
    """The class of what this call does to the field: filling it, choosing in a list, or sending it."""
    text = str(args.get("text") or "")
    ident = str(getattr(item, "automation_id", "") or "")
    around = _around(hands, live, but=item)
    if _is_list(item, args, live):
        # The option is judged by its own words, as a press of it would be. Choosing one always asks.
        return web_safe.classify_option(item.name, text, page_url=live.url, fields=around.fields,
                                        secure=live.secure), around
    named = web_safe.site_named(getattr(ctx, "request", ""), live.url)
    judge = web_safe.classify_submit if args.get("submit") else web_safe.classify_fill
    verdict = judge(item.name, text, automation_id=ident, searching=_searching(item, live), page_url=live.url,
                    fields=around.fields, named=named, secure=live.secure)
    if str(item.role) == "slider" and verdict.cls is web_safe.FILL:
        verdict = web_safe.Verdict(web_safe.CHANGE, "moving a slider changes what the page is set to")
    return verdict, around


def _in_a_row(live: Live, item: Any) -> bool:
    """Is this field one of a row of short fields of the same shape (the boxes of a code, one sign in each)?"""
    x, y, w, h = tuple(item.screen_rect)[:4]
    if w <= 0 or w > 90:
        return False
    row = [i for i in live.items if i.role == "field" and abs(i.screen_rect[1] - y) <= 6
           and abs(i.screen_rect[2] - w) <= 2 and abs(i.screen_rect[3] - h) <= 2]
    return len(row) >= 3


def _never_typed(item: Any, text: str, live: Live) -> str:
    """Why Voxling never types this into this field ("" when it may)."""
    ident = str(getattr(item, "automation_id", "") or "")
    if web_safe.secret_field(item.name, ident) or getattr(item, "secure", False):
        return "that field holds a password, a code, or a card, account or identity number"
    return web_safe.short_secret(item.name, ident, text, searching=_searching(item, live),
                                 in_a_row=_in_a_row(live, item))


def _plan_type(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    if not switched_on():
        return not_switched_on("typed")
    wanted = " ".join(str(args.get("field") or "").split())
    text = str(args.get("text") or "")
    if not wanted:
        return _fail('Not typed: say which field, by its label or what it is for (field: "search box").', NO_FIELD,
                     code="no_field_named")
    if web_safe.secret_field(wanted) or web_safe.secret_text(text):
        return _fail("Not typed: Voxling never types a password, a code, or a card, account or identity number. "
                     "Tell the user to type that themselves; nothing was touched.", SECRET, {"secret": True},
                     code="secret")
    hands = HANDS()
    try:
        live = _read(hands)
        problem = _trouble(live)
        if problem is not None:
            return problem
        if _off_this_pc(live):
            return _private_refusal()
        item, names = _find_field(hands, live, wanted)
        if item is None:
            listed = ", ".join(f'"{web_safe.shown(n, 40)}"' for n in names)
            return _fail(f'Not typed: the page has no field like "{web_safe.shown(wanted)}"'
                         + (f" (its fields: {listed})" if listed else " (it lists no fields; a password box is never "
                            "listed)") + ". Nothing was typed.", NO_FIELD,
                         {"fields": names, "fields_on_the_page": len(names)}, code="field_not_found")
        never = _never_typed(item, text, live)
        if never:
            return _fail(f"Not typed: {never}, which Voxling never types. Tell the user to type it themselves; "
                         "nothing was touched.", SECRET, {"secret": True}, code="secret")
        if not getattr(item, "enabled", True):
            return _fail(f'Not typed: the field "{web_safe.shown(item.name)}" is disabled on the page right now.',
                         DISABLED, code="disabled")
        verdict, around = _type_verdict(hands, live, item, args, ctx)
        at = next((n for n, i in enumerate(live.items) if i is item), -1)
        plan = {"class": verdict.cls.id, "area": verdict.cls.area, "name": web_safe.shown(item.name, 80),
                "role": str(item.role), "site": web_safe.shown(live.site, 60), "why": verdict.why,
                "label": _label(item.name), "search": _searching(item, live), "typing": True,
                "option": _is_list(item, args, live), "digest": around.digest if args.get("submit") else "",
                **_where_it_is(hands, live, item, at)}
        if around.filled and not verdict.cls.harmless and args.get("submit"):
            plan["held"] = _keep(around)  # what else the form holds goes with it
        return {**args, PLAN: plan}
    finally:
        hands.close()


def _choose_option(hands: Any, win: tuple[int, str, str], live: Live, item: Any, option: str,
                   cls: web_safe.PressClass, fields: list[tuple[str, str]]) -> tuple[bool, str, str]:
    """Choose ``option`` in a list box: (done, what it shows now, how; or why not).

    Only an option of THAT list is ever taken: one inside the list box, or inside the list it says it opens. A row,
    a menu item or a radio button anywhere else on the page that happens to read the same is not its option. And
    the option the list really has is judged again by its own words: when that is another kind of step than the
    one that was looked at (and asked about), it is not chosen."""
    done = hands.act(item, "set_value", option)
    if getattr(done, "ok", False):
        now = hands.value(item)
        if now is None or _fits(option, now) >= 0.9:
            return True, now or option, "its own value"
    opened = hands.act(item, "expand", "expand")
    if not (getattr(opened, "ok", False) or getattr(opened, "sent", False)):
        return False, "", ""
    SLEEP(0.3)
    now = _read(hands, win)
    options = [i for i in now.items if i.role in ("row", "menuitem", "radio") and _fits(option, i.name) >= 0.9
               and hands.owns(item, i)]
    options.sort(key=lambda i: (-_fits(option, i.name), 0 if now.shown(i) else 1, len(str(i.name))))
    if not options:
        hands.act(item, "expand", "collapse")  # close it again
        return False, "", "no such option"
    if web_safe.classify_option(item.name, options[0].name, page_url=now.url, fields=fields,
                                secure=now.secure).cls.id != cls.id:
        hands.act(item, "expand", "collapse")
        return False, "", "another kind"
    picked = hands.act(options[0], "select")
    if not (getattr(picked, "ok", False) or getattr(picked, "sent", False)):
        picked = hands.act(options[0], "invoke")
    ok = bool(getattr(picked, "ok", False) or getattr(picked, "sent", False))
    return ok, " ".join(str(options[0].name).split())[:80] if ok else "", "its list"


def _typed(text: Any) -> str:
    """The text as it is typed: one line. A line break, a tab and every other control character become a space (a
    tab posted to a page moves to the next field, and Enter would send it)."""
    return "".join(" " if unicodedata.category(c) == "Cc" else c for c in str(text or ""))


def _has_the_keys(hands: Any, hwnd: int, item: Any) -> bool:
    """Does this very field get the keys of the browser's window? A page gives a field the focus a moment after
    it was asked to, so it is looked at a few times before the answer is no."""
    for pause in FOCUS_WAITS:
        SLEEP(pause)
        if hands.reaches(hwnd, item):
            return True
    return False


def _read_back(hands: Any, item: Any, text: str) -> str | None:
    """What the field holds once the text went in (None: it does not let itself be read). A page shows a new
    value a moment after it took it, so a value that is not the text yet is read again a few times."""
    holds = hands.value(item)
    for pause in VALUE_READS:
        if holds is None or _label(holds) == _label(text):
            break
        SLEEP(pause)
        holds = hands.value(item)
    return holds


def _the_field_again(hands: Any, win: Any, args: dict[str, Any], plan: dict[str, Any], text: str, ctx: SkillContext,
                     cls: web_safe.PressClass) -> tuple[Live, Any] | None:
    """The same field on the page as it is now, or None. A site's search box is often put anew the moment it takes
    the focus (the one that offers suggestions takes the plain one's place): the element that was typed into is
    gone then, and the keys go to its successor. Only for a search that runs without a question, and only a field
    with the same label, of the same kind of step, on the same page, that holds the text that was typed."""
    live = _read(hands, win)
    if _trouble(live) is not None or _off_this_pc(live) or _moved_away(live, plan):
        return None
    item, _names = _find_field(hands, live, str(args.get("field") or ""))
    if item is None or _label(item.name) != plan.get("label") or _never_typed(item, text, live):
        return None
    verdict, _around_it = _type_verdict(hands, live, item, args, ctx)
    if verdict.cls.id != cls.id or not verdict.cls.harmless:
        return None
    holds = hands.value(item)
    if holds is None or _label(holds) != _label(text):
        return None  # it did not keep the text, or does not say: Enter there would send something else
    return live, item


def _type(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    if not switched_on():
        return not_switched_on("typed")
    plan = args.get(PLAN)
    if not isinstance(plan, dict):
        planned = _plan_type(dict(args), ctx)
        if isinstance(planned, SkillResult):
            return planned
        plan = planned[PLAN]
        if not _class_of(plan).harmless:
            return _fail("Not typed: this needs the user's yes.", NEEDS_YES, {"class": plan["class"]},
                         code="needs_yes")
    cls = _class_of(plan)
    text = _typed(args.get("text"))
    started = time.perf_counter()
    trace: dict[str, Any] | None = {} if TRACE else None
    hands = HANDS()
    try:
        win = hands.window()
        live = _read(hands, win)
        problem = _trouble(live)
        if problem is not None:
            return problem
        if _off_this_pc(live):
            return _private_refusal()
        away = _moved_away(live, plan)
        if away:
            return _fail(f"Not typed: {away} than when Voxling looked, so this is not the page the step was for. "
                         "Nothing was typed or sent.", PAGE_CHANGED, {"class": cls.id}, code="page_moved_away")
        item, _names = _find_field(hands, live, str(args.get("field") or ""))
        if item is None or _label(item.name) != plan.get("label") or _never_typed(item, text, live):
            return _fail("Not typed: the page changed while Voxling waited, and the field is no longer the same. "
                         "Nothing was typed.", PAGE_CHANGED, {"class": cls.id}, code="field_changed")
        verdict, around = _type_verdict(hands, live, item, args, ctx)
        same = verdict.cls.id == cls.id and not web_safe.secret_text(text)
        if same and not cls.harmless:  # a question was open meanwhile: the yes was for that field and ALL that form
            at = next((n for n, i in enumerate(live.items) if i is item), -1)
            same = (_same_place(item, plan) and _beside(hands, live, at) == str(plan.get("beside") or "")
                    and (around.digest if args.get("submit") else "") == str(plan.get("digest") or ""))
        if not same:
            return _fail("Not typed: the page changed while Voxling waited, and this is no longer the same kind of "
                         "step. Nothing was typed.", PAGE_CHANGED, {"class": cls.id}, code="kind_of_step_changed")
        searching = _searching(item, live)
        name = str(plan["name"])
        data: dict[str, Any] = {"field": name, "class": cls.id}
        hwnd = win[0] if win else 0
        if trace is not None:
            data["trace"] = trace
            trace.update(kind=str(item.role), judged_a_search_box=searching, form_state_elsewhere=around.elsewhere)
            try:
                trace["control"] = hands.facts(item)
            except Exception:  # noqa: BLE001
                trace["control"] = {}
        if _is_list(item, args, live):
            before = _mark(hands, live, item)
            done, shows, how = _choose_option(hands, win, live, item, text, cls, around.fields)
            if not done:
                why = {"no such option": f'has no option of its own like "{web_safe.shown(text, 40)}" (a row '
                                         "elsewhere on the page is not its option)",
                       "another kind": "has such an option, but choosing it is another kind of step than the one "
                                       "that was looked at"}.get(how, "did not open from the page's structure")
                return _fail(f'Not chosen: the list "{name[:60]}" {why}. Nothing was chosen. Use web.press on the '
                             "list to see its options, or screen_job.", NOT_TYPED, data, code="option_not_chosen")
            _now, changed = _watch(hands, win, before, item, CHANGE_WAITS[:3])
            data.update(chosen=shows, via=how, took_s=round(time.perf_counter() - started, 2), changed=changed)
            return SkillResult(True, f'Chose "{shows[:60]}" in the list "{name[:60]}" ({how}).'
                               + (f" Then: {'; '.join(changed)}." if changed else ""), data, verified=True,
                               seen=f"the list shows {shows[:60]}")
        how, stop = "", ""
        done = hands.act(item, "set_value", text)
        if trace is not None:
            used, ended = "", 0
            try:
                used, ended = hands.went(item)
            except Exception:  # noqa: BLE001
                pass
            trace["value"] = {"ok": bool(getattr(done, "ok", False)), "error": str(getattr(done, "error", "") or ""),
                              "used": used, "ended": "%08x" % ended if ended else ""}
        if getattr(done, "ok", False):
            how = "the field's own value"
        else:  # a field that follows only what is typed in it: characters posted to the browser's window
            # (which of the two it was the page does not say apart: it has no value of its own to set, or it has
            # one and did not take the text)
            stop = "value_not_taken"
            focused = hands.act(item, "focus")
            reached = _has_the_keys(hands, hwnd, item)
            wrote = bool(reached and hands.write(hwnd, text, bool(hands.value(item))))
            if trace is not None:
                trace["keys"] = {"focus_ok": bool(getattr(focused, "ok", False)), "reached_the_field": reached,
                                 "sent": wrote}
            if wrote:
                how, stop = "characters sent to the browser's window only", ""
                SLEEP(0.15)
            else:
                stop = "focus_did_not_reach_the_field" if not reached else "keys_not_sent"
        holds = _read_back(hands, item, text) if how else None
        if trace is not None and how:
            trace["read_back"] = "not readable" if holds is None else "same" if _label(holds) == _label(text) else "differs"
        if not how or (holds is not None and _label(holds) != _label(text)):
            return _fail(f'Not typed: the field "{name[:60]}" did not take the text from the page\'s structure'
                         + (" (it holds something else now)" if how else {
                             "focus_did_not_reach_the_field": " (it has no value to set, and it did not take the "
                                                              "keys of the browser's window)",
                             "keys_not_sent": " (it has no value to set, and the keys could not be sent)"}.get(stop, ""))
                         + ". Use screen_job to type it.", NOT_TYPED, data, code=stop or "read_back_differs")
        data.update(via=how, typed=True, read_back=holds is not None)
        proof = "the field now holds the text" if holds is not None else ""
        log.info("web.type: class %s, the text went in by %s", cls.id, how)
        if not args.get("submit"):
            data["took_s"] = round(time.perf_counter() - started, 2)
            return SkillResult(True, f'Typed into the field "{name[:60]}" ({how}); nothing was sent. '
                               + ("The field was read back and holds the text." if holds is not None else
                                  "The field does not let its text be read back.")
                               + " To send it call web.type again with submit true, or press the form's button with "
                               "web.press.", data, verified=True if holds is not None else None, seen=proof)
        # Sending: Enter in that very field, which has to have the keys; else the search's own button beside it.
        before = _mark(hands, live, None)
        hands.act(item, "focus")
        sent = ""
        if hands.held():  # Enter with Ctrl, Shift or Alt held is another key than the one that was meant
            data["stopped"] = "key_held"
            return SkillResult(False, f'Typed into "{name[:60]}", but did not send it: a Ctrl, Shift, Alt or Windows '
                               "key is held down, so Enter would not be a plain Enter. Call again with submit true "
                               "when no key is held.", data, error=KEY_HELD, verified=False,
                               seen="the text is in the field, not sent")
        reached = _has_the_keys(hands, hwnd, item)
        anew = False
        if not reached and cls.harmless:
            # The field may have been put anew when it took the focus: the same field is looked for on the page
            # as it is now, and it is that one that gets the keys.
            again = _the_field_again(hands, win, args, plan, text, ctx, cls)
            if again is not None and not hands.held():
                live, item = again
                anew = True
                reached = hands.reaches(hwnd, item)
                if not reached:
                    hands.act(item, "focus")
                    reached = _has_the_keys(hands, hwnd, item)
        # Enter, and the button, send what the field holds NOW: where the field that was read back no longer holds
        # the text, or is gone, they would send something else, and nothing is sent.
        still = holds is None or _label(hands.value(item) or "") == _label(text)
        if still and reached and hands.keys(hwnd, "enter"):
            sent = "Enter in the field"
        elif still and searching:
            x, y, w, _h = item.screen_rect
            near = [i for i in live.items if i.role == "button" and live.shown(i)
                    and web_safe.search_button(i.role, i.name, live.url)]
            near.sort(key=lambda i: math.hypot(i.screen_rect[0] - (x + w), i.screen_rect[1] - y))
            if near and _press_once(hands, near[0])[0]:
                sent = "the search button beside it"
        if trace is not None:
            trace["send"] = {"field_has_the_keys": reached, "field_found_anew": anew, "still_holds_the_text": still,
                             "by": sent}
        if not sent:
            data["stopped"] = "not_sent"
            return SkillResult(False, f'Typed into "{name[:60]}", but could not send it: the keys of the browser\'s '
                               "window do not go to that field (it did not take the focus, or the cursor is in the "
                               "browser's address bar), and no search button stands beside it. Use web.press on the "
                               "form's button.", data, error=NOT_TYPED, verified=False,
                               seen="the text is in the field, not sent")
        now, changed = _watch(hands, win, before, None, SUBMIT_WAITS, trace)
        took = round(time.perf_counter() - started, 2)
        names = in_view(now)
        data.update(sent=sent, changed=changed, took_s=took, page=web_read.short_address(now.url), in_view=names)
        log.info("web.type: class %s, %s, sent by %s, %d change(s) seen, %.2f s", cls.id, how, sent, len(changed), took)
        if not changed:
            data["stopped"] = "nothing_changed"
            return SkillResult(False, f'Typed into "{name[:60]}" and sent it ({sent}), but nothing on the page '
                               "changed in 5 seconds. Say so; do not say it worked.", data, error=NOTHING_CHANGED,
                               verified=False, seen="nothing on the page changed")
        return SkillResult(True, f'Typed into "{name[:60]}" on {plan.get("site") or "the page"} and sent it ({sent}; '
                           f"it {cls.does}). Then: {'; '.join(changed)}." + _view_words(names)
                           + (" To choose a result use web.pick." if searching else ""), data,
                           verified=True, seen="; ".join(changed))
    finally:
        hands.close()


def _risk_type(args: dict[str, Any], ctx: SkillContext) -> Risk:
    return _risk(args, ctx)


# =========================================================================== the skills


def _threaded(work: Callable[[dict[str, Any], SkillContext], Any], name: str, failed: str):
    async def run(args: dict[str, Any], ctx: SkillContext) -> Any:
        try:
            return await asyncio.to_thread(work, args, ctx)
        except Exception:
            log.exception("%s failed", name)
            return SkillResult(False, f"Not done: something went wrong while working on the page. {failed}",
                               _where_it_broke(), error=N_("Something went wrong while reading the page."))
    return run


def _words_to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return web_page.parse_which(str(value or "")).nth or default


def _strip(args: dict[str, Any], keys: tuple[str, ...], aliases: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    for alias, key in aliases:
        if alias in args and key not in args:
            args[key] = args.pop(alias)
    for key in [k for k in args if k not in keys]:
        args.pop(key)
    return args


def _normalize_scroll(args: dict[str, Any]) -> dict[str, Any]:
    """Whatever a model sends becomes a valid call (never an "unknown argument")."""
    args = _strip(args, ("direction", "amount", "to", "keep_going", "times", "panel"), (
        ("dir", "direction"), ("by", "amount"), ("how_much", "amount"), ("pages", "amount"), ("target", "to"),
        ("text", "to"), ("until", "to"), ("find", "to"), ("section", "to"), ("position", "to"), ("more", "keep_going"),
        ("load_more", "keep_going"), ("continue", "keep_going"), ("rounds", "times"), ("count", "times"),
        ("in", "panel"), ("inside", "panel"), ("container", "panel")))
    direction = _label(str(args.get("direction") or ""))
    if direction in _PLACE_OF and not args.get("to"):
        args["to"] = _PLACE_OF[direction]
        args.pop("direction", None)
    elif direction:
        args["direction"] = "up" if direction in _UP else "down"
    else:
        args.pop("direction", None)
    amount = args.get("amount")
    if amount is not None:
        word = _label(str(amount))
        number = re.search(r"\d+", word)
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            args["amount"] = str(max(1, min(int(round(amount)) or 1, 20))) if amount >= 1 else (
                "half" if amount >= 0.45 else "little")
        elif any(w in word for w in ("little", "bit", "slightly", "small", "قليل", "شوي", "poco", "peu", "beetje",
                                     "klein")):
            args["amount"] = "little"
        elif any(w in word for w in ("half", "نصف", "mitad", "medio", "moitie", "demi", "halve", "half")):
            args["amount"] = "half"
        elif number:
            args["amount"] = str(max(1, min(int(number.group(0)), 20)))
        elif _PLACE_OF.get(word) and not args.get("to"):
            args["to"] = _PLACE_OF[word]
            args.pop("amount")
        else:
            args["amount"] = "page"
    for key in ("to", "panel"):
        if key in args:
            args[key] = " ".join(str(args[key] or "").split())[:200]
            if not args[key]:
                args.pop(key)
    if "keep_going" in args:
        args["keep_going"] = args["keep_going"] is True or str(args["keep_going"]).strip().lower() in ("true", "yes", "1")
        if not args["keep_going"]:
            args.pop("keep_going")
    if "times" in args:
        args["times"] = max(1, min(_words_to_int(args["times"], 3), ROUNDS_MAX))
    return args


def _normalize_press(args: dict[str, Any]) -> dict[str, Any]:
    args = _strip(args, ("text", "kind", "nth", "of", "state", "cookies"), (
        ("name", "text"), ("label", "text"), ("control", "text"), ("button", "text"), ("which", "text"),
        ("title", "text"), ("type", "kind"), ("role", "kind"), ("index", "nth"), ("number", "nth"), ("n", "nth"),
        ("ordinal", "nth"), ("position", "nth"), ("item", "of"), ("card", "of"), ("for", "of"), ("in", "of"),
        ("belongs_to", "of"), ("on", "state"), ("checked", "state"), ("value", "state"), ("cookie", "cookies"),
        ("banner", "cookies"), ("consent", "cookies")))
    kind = _label(str(args.get("kind") or ""))
    kind = {"buttons": "button", "tabs": "tab", "check box": "checkbox", "check": "checkbox", "switch": "checkbox",
            "toggle": "checkbox", "radio button": "radio", "menu item": "menuitem", "menu": "menuitem",
            "links": "link", "dropdown": "list", "drop down": "list", "select": "list", "combobox": "list",
            "listbox": "list", "choice": "option"}.get(kind, kind)
    if kind in KIND_ROLES:
        args["kind"] = kind
    else:
        args.pop("kind", None)
    if "nth" in args:
        nth = _words_to_int(args["nth"])
        if nth:
            args["nth"] = max(-1, min(nth, 200))
        else:
            args.pop("nth")
    state = args.get("state")
    if state is not None:
        word = "on" if state is True else ("off" if state is False else _label(str(state)))
        word = {"true": "on", "checked": "on", "yes": "on", "selected": "on", "false": "off", "unchecked": "off",
                "no": "off"}.get(word, word)
        if word in ("on", "off"):
            args["state"] = word
        else:
            args.pop("state")
    cookies = args.get("cookies")
    if cookies is not None:
        word = _label(str(cookies))
        if cookies is False or not word:
            args.pop("cookies")
        else:
            args["cookies"] = "accept" if web_safe.ASKED_TO_ACCEPT.search(word) and "not" not in word.split() \
                and web_safe.refusal_rank(word) < 0 else "reject"
    for key in ("text", "of"):
        if key in args:
            args[key] = " ".join(str(args[key] or "").split())[:200]
            if not args[key]:
                args.pop(key)
    return args


def _normalize_type(args: dict[str, Any]) -> dict[str, Any]:
    args = _strip(args, ("field", "text", "submit"), (
        ("label", "field"), ("name", "field"), ("into", "field"), ("box", "field"), ("input", "field"),
        ("where", "field"), ("value", "text"), ("content", "text"), ("query", "text"), ("option", "text"),
        ("choose", "text"), ("enter", "submit"), ("send", "submit"), ("press_enter", "submit"), ("search", "submit")))
    for key, limit in (("field", 200), ("text", 2000)):
        if key in args:
            args[key] = str(args[key] if args[key] is not None else "")[:limit]
    if "submit" in args:
        args["submit"] = args["submit"] is True or str(args["submit"]).strip().lower() in ("true", "yes", "1")
        if not args["submit"]:
            args.pop("submit")
    return args


def _describe_scroll(a: dict[str, Any]) -> str:
    where = f'the part "{str(a.get("panel"))[:40]}" of the page in front' if a.get("panel") else "the page in front"
    if a.get("to"):
        return f'Scroll {where} to "{str(a["to"])[:60]}".'
    if a.get("keep_going"):
        return f"Scroll {where} on through its list, loading more."
    return f"Scroll {where} {a.get('direction') or 'down'} ({a.get('amount') or 'page'})."


def _describe_press(a: dict[str, Any]) -> str:
    plan = a.get(PLAN)
    if isinstance(plan, dict) and plan.get("name"):
        return (f'Press the {plan.get("role") or "control"} "{web_safe.shown(plan["name"])}" on '
                f'{web_safe.shown(plan.get("site"), 60) or "the page"}.')
    if a.get("cookies"):
        return "Close the cookie banner on the page in front."
    which = web_safe.shown(a.get("text") or a.get("kind") or "a control")
    return f'Press "{which}"' + (f' of "{web_safe.shown(a["of"], 40)}"' if a.get("of") else "") + " on the page in front."


def _describe_type(a: dict[str, Any]) -> str:
    plan = a.get(PLAN) if isinstance(a.get(PLAN), dict) else {}
    name = web_safe.shown(plan.get("name") or a.get("field") or "a field")
    where = web_safe.shown(plan.get("site"), 60) or "the page in front"
    if plan.get("option"):
        return f'Choose "{web_safe.shown(a.get("text"))}" in the list "{name}" on {where}.'
    return f'Type into "{name}" on {where}' + (" and send it." if a.get("submit") else ".")


def _prepared(plan: Callable[[dict[str, Any], SkillContext], Any]):
    async def prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
        args = {k: v for k, v in args.items() if k != PLAN}  # a plan is only ever made here
        try:
            return await asyncio.to_thread(plan, args, ctx)
        except Exception:
            log.exception("reading the page before a step failed")
            return SkillResult(False, "Not done: something went wrong while reading the page.",
                               _where_it_broke(), error=N_("Something went wrong while reading the page."))
    return prepare


_scroll_skill = FunctionSkill(
    "web.scroll",
    "Scroll the web page in front in ONE checked step: down or up a little, half or a screen, to the top, bottom "
    "or middle, to the part that holds some words, or on through a list that loads more; also inside a panel. Says "
    "what is in view after it. Use this on web pages, never act scroll or screen_job.",
    {"type": "object", "properties": {
        "direction": {"type": "string", "enum": ["down", "up"], "description": "Default down."},
        "amount": {"type": "string", "maxLength": 20,
                   "description": '"little", "half", "page" (default: one screen), or a number of screens ("3").'},
        "to": {"type": "string", "maxLength": 200,
               "description": '"top", "bottom", "middle", or words the page shows ("Pricing", "التعليقات"): it finds '
                              "them, loading more of the page when it has to."},
        "keep_going": {"type": "boolean",
                       "description": "true: go to the end of a list again and again while it loads more."},
        "times": {"type": "integer", "minimum": 1, "maximum": ROUNDS_MAX,
                  "description": "With keep_going: how many times at most (default 3)."},
        "panel": {"type": "string", "maxLength": 200,
                  "description": "Scroll a part of the page that scrolls by itself: its name, or words it shows."},
    }, "additionalProperties": False},
    _threaded(_scroll, "web.scroll", "Nothing may have moved."), _describe_scroll)
_scroll_skill.timeout_s = 40.0  # type: ignore[attr-defined]
_scroll_skill.normalize = _normalize_scroll  # type: ignore[attr-defined]
register(_scroll_skill)
app_rules.judge_by("web.scroll", lambda args, ctx: app_rules.reads_in(front=True))

_press_skill = FunctionSkill(
    "web.press",
    "Press a control ON the web page in front by its words, kind and place, never by a click on a picture: a "
    "button, tab, checkbox, radio, menu item, list or link, also \"the Add button of the second product\". Checks "
    "what changed. Asks the user first unless it only opens a page or shows more (a menu, a tab, the next page).",
    {"type": "object", "properties": {
        "text": {"type": "string", "maxLength": 200,
                 "description": 'The control\'s words, any language: "Show more", "Sort by", "إضافة".'},
        "kind": {"type": "string", "enum": list(KIND_ROLES), "description": "Only controls of this kind."},
        "nth": {"type": "integer", "minimum": -1, "maximum": 200,
                "description": "Among those that fit, in the page's order: 1 = first, -1 = last."},
        "of": {"type": "string", "maxLength": 200,
               "description": 'The item it belongs to, in the user\'s words: "second product", "the one about tea".'},
        "state": {"type": "string", "enum": ["on", "off"], "description": "A checkbox or switch: end in this state."},
        "cookies": {"type": "string", "enum": ["reject", "accept"],
                    "description": 'ONLY when the user asked to get rid of a cookie banner: "reject" takes its most '
                                   'private choice. "accept" only if the user said accept.'},
    }, "additionalProperties": False},
    _threaded(_press, "web.press", "Read the page before saying what it shows."), _describe_press, _risk,
    prepare_fn=_prepared(_plan_press))
_press_skill.timeout_s = 40.0  # type: ignore[attr-defined]
_press_skill.normalize = _normalize_press  # type: ignore[attr-defined]

_type_skill = FunctionSkill(
    "web.type",
    "Type into a field of the web page in front, found by its label or purpose (\"search box\", \"email\"), or "
    "choose an option of a list box; submit true sends it. It asks the user first unless it is the site's own "
    "search box. Never passwords, codes or card numbers: the user types those.",
    {"type": "object", "properties": {
        "field": {"type": "string", "maxLength": 200,
                  "description": 'The field\'s label or what it is for, any language: "search box", "البريد".'},
        "text": {"type": "string", "maxLength": 2000,
                 "description": "What the user said to put there; for a list box the option; a date as YYYY-MM-DD."},
        "submit": {"type": "boolean", "description": "true: send it (Enter in the field)."},
    }, "required": ["field", "text"], "additionalProperties": False},
    _threaded(_type, "web.type", "Read the page before saying what it shows."), _describe_type, _risk_type,
    prepare_fn=_prepared(_plan_type))
_type_skill.timeout_s = 40.0  # type: ignore[attr-defined]
_type_skill.normalize = _normalize_type  # type: ignore[attr-defined]

_judged: set[str] = set()


def switch(on: bool) -> None:
    """Switch pressing and typing by structure on or off for this process (``features.WEB_PRESS_AND_TYPE`` says
    which a release starts with). Off, ``web.press`` and ``web.type`` are not skills at all: no name reaches them.
    Only tests and the real check call this; nothing a user or a model does can."""
    features.WEB_PRESS_AND_TYPE = bool(on)
    # web.pick names its "press" action only while there is one, and the two instructions name the two skills only
    # then. Each is told where it is loaded already; one loaded later reads the switch itself.
    root = __package__.rsplit(".", 1)[0]
    for name in (__package__ + ".web_go", root + ".brain.live.topics", root + ".brain.prompt"):
        said = sys.modules.get(name)
        if said is not None and hasattr(said, "say_press"):
            said.say_press(bool(on))
    for skill in (_press_skill, _type_skill):
        if not on:
            REGISTRY.pop(skill.name, None)
        elif skill.name not in REGISTRY:
            register(skill)
            if skill.name not in _judged:
                _judged.add(skill.name)
                app_rules.judge_by(skill.name, lambda args, ctx: app_rules.reads_in(front=True))


switch(features.WEB_PRESS_AND_TYPE)
