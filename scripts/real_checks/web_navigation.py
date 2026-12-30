"""Real-app check: Voxling picks, scrolls, presses and types on real web pages by their structure, in a browser window
of its own.

    python scripts/real_checks/web_navigation.py                              # prints what it would do; touches nothing
    python scripts/real_checks/web_navigation.py --real                       # runs it: only while the user is away
    python scripts/real_checks/web_navigation.py --real --browser Chrome --only youtube,third --out result.json

It runs the skill code itself (``web.search``, ``web.pick``, ``web.scroll``, ``web.press`` and ``web.type``; no voice,
no model, **no paid call**) on the pages the failed demo of 30 Dec 2026 was about, and on one long public page. What
each part does is in ``PLAN``, which it prints without ``--real``. The nine parts may not all fit in the three
minutes one run has: the five newer ones run by themselves with ``--only scroll,section,probe,press,type``.

Pressing and typing by the page's structure are switched off in Voxling itself (``voxling/core/features.py``) until
this check has passed in a real browser. ``--with-press-and-type`` switches them on for this run alone, in this
process: nothing is written, and no release is changed by it. Every press and every typed value then says in the
result where it stopped (``stopped``: one word of Voxling's own), whether it asked first (``questions``), and what
was measured (``trace``: which actions the control offers, which ONE was used and how it ended, counts by kind
before and after, what the control says of itself). ``probe`` reads the same for the controls the check may press
and for the search box, and presses and types nothing at all. None of it holds a word of the page.

The limits, and how they are kept:

* **Only while the user is away** (``Presence``): it does not start when the PC is locked, when a full-screen app or a
  presentation is on, or when the mouse or the keyboard was touched in the last two minutes. It looks again before every
  step and every page it opens; at the first touch it stops and only closes its own window.
* **A private browser window of its own** (``Guard``). The first page is opened with the browser's "new window" and
  private-window switches (``PRIVATE``), and the window that was not there before is the check's. A private window keeps
  nothing: no history, no cookies, nothing in the user's YouTube or Google account (``--with-profile`` uses a normal
  window of the user's profile instead, for a site that shows a private window only a cookie question). Every later page is opened as a tab only while that window is the one
  in front, so no tab can land in a window of the user's. The skills are shown that window alone: no other browser
  window is read, not even its tab names.
* **No real mouse and no real keyboard.** Pages are opened by their address. The parts ``scroll``, ``section``,
  ``press`` and ``type`` do act on a page, and only so far (``Guard.act``, ``own_hands``):
  - a press goes through only when the check's OWN classification (``may_press``: ``web_safe.classify_press`` on the
    control it is about to press) says the control only opens or closes a part of the page (``PRESSABLE``). It is
    judged as strictly as the skill judges it: by its whole name, its kind, what it sits in (read from the page at
    that moment) and what the page holds (read by the check itself before the part, ``Check.look_around``): on a
    page where anything is typed, ticked or chosen, or cannot be read, no button is pressed at all.
    Where one of these cannot be read, nothing is pressed. A link
    is never pressed. Every other press is refused, whatever a skill wanted, and the run stops
    (``refused_presses`` counts them; ``pressed`` lists the classes that went through): nothing can be accepted,
    sent, bought, saved or signed in to. The one exception is the search box's own "Search" button, and only
    while the check runs its own search (``type``);
  - text goes only into a field whose own name says it is the site's search box, and only the check's own words
    (``SITE_QUERY``); never into another field, never a password;
  - a key (Page Down, Page Up, End, Home; Enter only in that search box), a wheel notch or a typed character is a
    message posted to the check's own window, to no other window and never through the real keyboard or pointer
    (``posted`` lists them); a click on a page is always refused.
  In the four older parts nothing is pressed, typed or posted at all.
* **Its own window, sized by itself** (``Check.fit``). The page it presses on folds its menus and its search box
  away by the window's width: in a wide window it shows a few display options with one of each chosen (so every
  button on it asks, by Voxling's rule), in a narrower one it shows its menu button and no search box. So the check
  makes its own window narrower for ``press`` and as wide as the screen for the other three parts. That is one call
  to Windows for the check's own window: no pointer, no key, and never another window.
* **No advert and no sign-in.** An address that goes through an advert server, or to a sign-in page, is never opened:
  the run stops instead. Only these are opened: YouTube's results and watch pages, the search engine's results, and the
  news site named with ``--news`` (its own pages and the page a story of it leads to).
* **Nothing of the user's is kept.** The result has the check's own words, counts, kinds, hosts of the sites the check
  itself opened, and seconds: no title, no text of a page, no name of a tab.
* It closes its own window at the end (as its X does), names what it could not close in ``left_open``, and brings the
  window that was in front to the front again. It ends within three minutes, whatever a step is doing. pytest never
  collects it, and it refuses to run under pytest.

Voxling's own data is not used: ``VOXLING_HOME`` is a temporary folder for the run. A page that shows a cookie question
or a "confirm you are not a robot" page instead of its content is reported as such (``nothing to pick``): the check
never answers such a question."""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus, urlsplit

ROOT = Path(__file__).resolve().parents[2]

IDLE_S = 120.0  # nobody touched the PC for so long: the user is away
BUDGET_S = 150.0  # no part starts after this
HARD_S = 178.0  # the process ends here, whatever it is doing
OPEN_S = 15.0  # so long the check's window may take to show
PAGE_S = 12.0  # so long a page may take to show its content
CLOSE_S = 6.0
LAUNCHES = 10  # the most pages one run opens
OWN_MS = 300  # an input Windows makes for one of the check's acts can come so long after it
TICK_MS = 32
QUERY = "how a lighthouse works"  # nothing personal, and plenty of videos
LIST_QUERY = "history of the lighthouse"
NEWS = "https://www.bbc.com/news"
AWAY = "the user is back (the mouse or the keyboard was touched)"
MOVED = "the mouse pointer moved while the check opened a page: the user may be back"
OTHER = "another window came to the front: no page is opened into a window that is not the check's"
LONG = "https://en.wikipedia.org/wiki/Lighthouse"  # long, public, with sections, a search box of its own, no sign-in
SECTION = "History"  # a heading of that page
SITE_QUERY = "Pharos of Alexandria"  # what the check types into that site's own search box: nothing personal
PRESS = ("Main menu", "Toggle the table of contents", "Show more")  # tried in order: the first the page has
PRESSABLE = frozenset({"expand", "tab", "menu"})  # classes the check may press: they open or close a part of the page
NARROW = (1000, 800, 640)  # widths tried for ``press``, widest first: the first at which the page holds no answer
RESIZE_S = 1.2  # so long a page may take to lay itself out again
KEYS = ("pagedown", "pageup", "end", "home")
NO_PRESS = "the check presses only what its own classification calls harmless"
NOT_ON = "not switched on"  # the state of ``press`` and ``type`` while Voxling itself does not press or type on a page
NOT_ON_WHY = ("pressing and typing on a web page by its structure are not switched on in this version of Voxling "
              "(voxling/core/features.py), so there is nothing to check")
ASKED = ("declined", "denied", "timeout")  # how a call ends when the skill asked first: the check never says yes
NAMES = ("youtube", "third", "news", "next", "scroll", "section", "probe", "press", "type")
SIGN_IN = ("accounts.", "login.", "signin.", "auth.", "id.")
PRIVATE = {"chrome": "--incognito", "brave": "--incognito", "chromium": "--incognito", "vivaldi": "--incognito",
           "msedge": "--inprivate", "opera": "--private"}  # each browser's switch for a window that keeps nothing

PLAN = f"""Without --real nothing is touched. With --real, only while nobody uses the PC (no touch for {IDLE_S:.0f} s, not
locked, nothing full screen), within three minutes, with no real mouse, no real keyboard and no paid call:

  youtube  searches YouTube for "{QUERY}" and opens the first real video (never an advert, a short, a channel or a
           playlist) in a NEW, PRIVATE browser window of its own; reads that window's address and checks it is that video's
           watch page.
  third    opens YouTube's results page for the same words as a tab of its own window; reads the page by its
           structure (how many videos, adverts, shorts it tells apart, and how long that takes); opens the third video
           and checks the tab shows it.
  news     opens {NEWS} (change it with --news) as a tab of its own window; opens its top story; checks the tab shows
           that story.
  next     searches the web for "{LIST_QUERY}" as a tab of its own window; goes to the next page of that results list
           by the list's own link; checks the tab shows page two.
  scroll   opens {LONG} (change it with --page) as a tab of its own window; scrolls it one screen down, to the
           bottom and back to the top, each in one call, and times each; checks the place really changed.
  section  on that page, scrolls to the part headed "{SECTION}" (change it with --section) and times it.
  probe    reads, and presses and types NOTHING: in a wide and in a narrower window of its own, what kind of
           control each of the check's own controls is, which actions it offers, which one Voxling would use, how
           Voxling classes a press of it, and the same for the site's search box. Numbers and kinds only.
  press    makes its own window narrower (so the page shows its menu button and none of its display options), then
           presses ONE control that only opens or closes a part of the page (the first it has of:
           {", ".join(PRESS)}), by the control's own action; checks that something changed and that the page's
           address did not. It refuses every press its own classification does not call harmless, and every link.
  type     makes its own window as wide as the screen (so the page shows its search box), types "{SITE_QUERY}" into
           that site's own search box and runs the search with Enter, as messages posted to its own window only;
           checks the tab shows another page of the same site, and times it.

While pressing and typing by the page's structure are not switched on in Voxling (voxling/core/features.py), the parts
press and type do nothing: their state is "{NOT_ON}", which is not a failure. --with-press-and-type switches them
on for this run only (in this process; nothing is written), which is how they are proven before a release has them.

The four older parts press nothing at all. It signs in nowhere, opens no advert, answers no cookie question and touches
no other window. The window is a private
one, so nothing stays in the browser's history or in any account (with --with-profile it is a normal window: the two
videos and the pages then show in the history, and a video may play with sound until the window closes). At the end it
closes its own window and brings the window that was in front to the front again. It stops at the first touch of the mouse or the
keyboard. The result is a JSON file (--out): seconds, counts and kinds, with no text from any page. What could not be
closed is named in "left_open".
"""


class Stop(Exception):
    """The run has to end now: the user is back, or something is not as the check needs it."""


class Win:
    """The few calls to Windows the check makes itself."""

    def __init__(self) -> None:
        from ctypes import wintypes

        self.u, self.k, self.s = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32"), ctypes.WinDLL("shell32")
        self.t = wintypes
        self.u.GetForegroundWindow.restype = wintypes.HWND
        self.u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        for name in ("IsWindow", "IsWindowVisible"):
            getattr(self.u, name).argtypes = [wintypes.HWND]
        self.k.GetTickCount.restype = wintypes.DWORD
        self.u.IsZoomed.argtypes = [wintypes.HWND]
        self.u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, wintypes.UINT]
        self.u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]

    def last_input(self) -> int:
        class Info(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("time", ctypes.c_uint)]

        info = Info(ctypes.sizeof(Info), 0)
        if not self.u.GetLastInputInfo(ctypes.byref(info)):
            raise Stop("Windows does not say when the PC was last used")
        return int(info.time)

    def now(self) -> int:
        return int(self.k.GetTickCount())

    def pointer(self) -> tuple[int, int]:
        at = self.t.POINT()
        if not self.u.GetPhysicalCursorPos(ctypes.byref(at)):
            raise Stop("Windows does not say where the mouse pointer is")
        return at.x, at.y

    def idle_s(self) -> float:
        return ((self.now() - self.last_input()) & 0xFFFFFFFF) / 1000.0

    def locked(self) -> bool:
        """The input goes to another desktop than this one (the lock screen, a question of Windows as administrator)."""
        self.u.OpenInputDesktop.restype = self.t.HANDLE
        self.u.OpenInputDesktop.argtypes = [self.t.DWORD, self.t.BOOL, self.t.DWORD]
        self.u.CloseDesktop.argtypes = [self.t.HANDLE]
        self.u.GetUserObjectInformationW.argtypes = [self.t.HANDLE, ctypes.c_int, ctypes.c_void_p, self.t.DWORD,
                                                     ctypes.POINTER(self.t.DWORD)]
        desk = self.u.OpenInputDesktop(0, False, 1)
        if not desk:
            return True
        try:
            name, need = ctypes.create_unicode_buffer(64), self.t.DWORD()
            ok = self.u.GetUserObjectInformationW(desk, 2, name, ctypes.sizeof(name), ctypes.byref(need))
            return not ok or name.value.lower() != "default"
        finally:
            self.u.CloseDesktop(desk)

    def busy_screen(self) -> bool:
        state = ctypes.c_int(0)
        return self.s.SHQueryUserNotificationState(ctypes.byref(state)) != 0 or state.value in (2, 3, 4)

    def front(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def there(self, hwnd: int) -> bool:
        return bool(self.u.IsWindow(hwnd)) and bool(self.u.IsWindowVisible(hwnd))

    def close(self, hwnd: int) -> None:
        self.u.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: as its own X

    def start(self, command: list[str]) -> None:
        subprocess.Popen(command, close_fds=True)

    def work_area(self) -> tuple[int, int, int, int]:
        """(left, top, width, height) of the main screen without the taskbar; a width of 0 when Windows does not say."""
        rect = self.t.RECT()
        if not self.u.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return 0, 0, 0, 0
        return int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)

    def place(self, hwnd: int, left: int, top: int, width: int, height: int) -> bool:
        """Puts a window of the check's own at this place and size. No pointer and no key is used for it, the
        window is not brought to the front by it, and its place among the other windows stays."""
        if self.u.IsZoomed(hwnd):
            self.u.ShowWindow(hwnd, 4)  # no longer filling the screen; shown without being activated
        return bool(self.u.SetWindowPos(hwnd, None, left, top, width, height, 0x0004 | 0x0010))  # no order change, not activated

    def to_front(self, hwnd: int) -> bool:
        from voxling.win.shell import WindowsShell

        return bool(WindowsShell(warm_index=False).activate(hwnd))

    def browser_windows(self, key: str) -> list[Any]:
        """The windows of the browser ``key`` a person can see, front first (each with hwnd, app, title)."""
        from voxling.win.shell import WindowsShell

        return [w for w in WindowsShell(warm_index=False).layers()
                if str(getattr(w, "app", "") or "").lower().removesuffix(".exe") == key and not getattr(w, "own", False)
                and not getattr(w, "popup", False)]


class Presence:
    """Is the user away, still? An input that Windows dates within one of the check's own acts (opening a page, bringing
    its window to the front), with the pointer where it was, is the check's; every other one is the user's."""

    def __init__(self, win: Any, idle_s: float = IDLE_S) -> None:
        self.win, self.idle_s = win, idle_s
        self.last = 0
        self.pointer: Any = None
        self.began: int | None = None
        self.ended: int | None = None
        self.own_inputs = 0

    def why_not(self) -> str:
        if self.win.locked():
            return "the PC is locked"
        if self.win.busy_screen():
            return "a full-screen app or a presentation is on"
        idle = self.win.idle_s()
        if idle < self.idle_s:
            return f"the PC was used {idle:.0f} s ago ({self.idle_s:.0f} s without a touch are needed)"
        self.last, self.pointer = self.win.last_input(), self.win.pointer()
        return ""

    def _by_the_check(self, at: int) -> bool:
        if self.began is None:
            return False
        end = self.win.now() if self.ended is None else (self.ended + OWN_MS) & 0xFFFFFFFF
        start = (self.began - TICK_MS) & 0xFFFFFFFF
        return (at - start) & 0xFFFFFFFF <= (end - start) & 0xFFFFFFFF

    def look(self) -> None:
        at = self.win.last_input()
        if at != self.last:
            if not self._by_the_check(at):
                raise Stop(AWAY)
            if self.win.pointer() != self.pointer:
                raise Stop(MOVED)
            self.last = at
            self.own_inputs += 1
        if self.win.locked():
            raise Stop("the PC was locked")

    def own(self, act: Callable[[], Any]) -> Any:
        self.look()
        self.began, self.ended = self.win.now(), None
        try:
            return act()
        finally:
            self.ended = self.win.now()


def may_open(url: str, allowed: set[str]) -> str:
    """Why the check does not open this address ("" when it may)."""
    from voxling.skills import web_links, web_page

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host:
        return "not a secure web address"
    if web_page.ad_address(url):
        return "an advert's address"
    if host.startswith(SIGN_IN) or any(w in parts.path.lower() for w in ("/login", "/signin", "/sign-in", "/account")):
        return "a sign-in page"
    if web_links.site_of(host) not in allowed:
        return "a site the check does not open"
    if web_links.site_of(host) == "youtube.com" and not parts.path.startswith(("/results", "/watch")):
        return "a YouTube page that is neither its results nor a video"
    return ""


def may_press(role: str, name: str, parents: Any = (), page_url: str = "", around: dict[str, Any] | None = None,
              searching: bool = False) -> tuple[str, str]:
    """(why the check does not press this control, "" when it may; the class its own classification gives it).
    The check classifies the control itself, whatever the skill that wants to press it concluded.

    ``parents``: what the control sits in, below the page itself; None when that could not be read. ``around``: what
    the page holds (``fields``: (label, id) of its fields; ``form``: how many things take an answer; ``state``: why
    it holds an answer already, "" when it holds none; ``secure``: how many password boxes it has); None when the
    check has not read it. With either one unknown nothing is pressed: a control is harmless only when everything
    agrees. ``searching``: the check is running its own search, and the search box's own button may send it."""
    from voxling.skills import web_safe

    if str(role or "").lower() == "link":
        return "a link: the check opens pages by their address only", "open"
    if parents is None or around is None:
        return "what it sits in, or what the page holds, could not be read", "unknown"
    try:
        verdict = web_safe.classify_press(role, name, parents=tuple(parents), page_url=page_url,
                                          fields=tuple(around.get("fields") or ()), form=int(around.get("form") or 0),
                                          state=str(around.get("state") or ""), secure=int(around.get("secure") or 0))
        sends_search = searching and web_safe.search_button(role, name, page_url) and not web_safe.page_area(
            page_url, tuple(around.get("fields") or ()), int(around.get("secure") or 0))
    except Exception:  # noqa: BLE001 - not classified is not harmless
        return "it could not be classified", "unknown"
    if verdict.cls.harmless and verdict.cls.id in PRESSABLE:
        return "", verdict.cls.id
    if sends_search:
        return "", "search"
    return f"its class is {verdict.cls.id}, which the check does not press", verdict.cls.id


_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _-.:,%")
OWN_WORDS = 48  # the longest of Voxling's own words that goes into a result


def plain(value: Any, depth: int = 0) -> Any:
    """What a skill measured, as it may go into the result: numbers, yes or no, and short words of Voxling's own or
    of the browser's (a kind, a pattern, a code). The skill puts no name and no value of a page into what it
    measures (its tests hold it to that); this is the second line behind that: whatever is longer than a few words,
    or holds any sign outside plain Latin letters, digits and ``_-.:,%``, is left out, which a sentence, an address
    with a path, a mail address and any text in another script all are."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= OWN_WORDS and all(c in _PLAIN for c in value) else "(left out)"
    if depth >= 5:
        return "(left out)"
    if isinstance(value, dict):
        return {str(plain(str(k), depth + 1)): plain(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain(v, depth + 1) for v in list(value)[:40]]
    return "(left out)"


def explained(got: dict[str, Any]) -> dict[str, Any]:
    """Why a press or a typed value ended as it did, from the skill's own result: how the call ended, the one word
    for where it stopped, how many questions it raised, and what it measured. No text of the page."""
    data = got.get("data") or {}
    out = {"status": plain(str(got.get("status") or "")), "stopped": plain(str(data.get("stopped") or "")),
           "questions": int(got.get("questions") or 0)}
    if data.get("error_type") or data.get("error_at"):
        out["error_type"], out["error_at"] = plain(str(data.get("error_type") or "")), plain(str(data.get("error_at") or ""))
    if isinstance(data.get("trace"), dict):
        out["trace"] = plain(data["trace"])
    return out


def may_type(name: str, automation_id: str = "", page_url: str = "") -> bool:
    """Is this field, by its own label, the site's search box (and nothing that holds a secret, a message or a
    person's details)?"""
    from voxling.skills import web_safe

    return web_safe.search_field(name, automation_id, page_url) and not web_safe.secret_field(name, automation_id)


class NoPress:
    """What reads the pages: every reading goes through, and every act is put to the guard, which refuses all but
    the few the part that is running is about."""

    def __init__(self, real: Any, guard: "Guard") -> None:
        self._real, self._guard = real, guard

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def act(self, element: Any, action: str, text: str = "") -> Any:
        return self._guard.act(self._real, element, action, text)

    def press_by(self, element: Any, pattern: str, text: str = "") -> Any:
        """A press by one pattern is a press: judged exactly as ``act`` judges one."""
        return self._guard.act(self._real, element, "invoke", text,
                               do=lambda: self._real.press_by(element, pattern, text))

    def _scrolls(self, how: str, *args: Any) -> Any:
        """The page's own scrolling moves the page: only in a part that is about that, and only the check's window."""
        if not self._guard.acting:
            self._guard.refuse("to scroll a page in a part that only reads")
        return self._guard.presence.own(lambda: getattr(self._real, how)(*args))

    def page_scroll(self, hwnd: int, percent: float | None = None, pages: float = 0.0) -> Any:
        if percent is None and not pages:
            return self._real.page_scroll(hwnd, percent, pages)  # asks only where the page is
        if not self._guard.hwnd or int(hwnd) != self._guard.hwnd:
            self._guard.refuse("to scroll a window that is not the check's")
        return self._scrolls("page_scroll", hwnd, percent, pages)

    def scroll_percent(self, element: Any, percent: float) -> Any:
        return self._scrolls("scroll_percent", element, percent)

    def scroll_to_heading(self, hwnd: int, text: str) -> Any:
        if not self._guard.hwnd or int(hwnd) != self._guard.hwnd:
            self._guard.refuse("to scroll a window that is not the check's")
        return self._scrolls("scroll_to_heading", hwnd, text)


def own_hands(guard: "Guard", base: type) -> type:
    """``web_act.Hands`` for the check: what it posts goes to the check's own window, and only what the running part
    is about is posted at all. Nothing here can move the real pointer or press a real key."""

    class Own(base):  # type: ignore[misc, valid-type]
        def _mine(self, hwnd: int, what: str) -> None:
            if not guard.hwnd or int(hwnd) != guard.hwnd:
                guard.refuse(f"{what} for a window that is not the check's")

        def keys(self, hwnd: int, key: str, times: int = 1) -> bool:
            self._mine(hwnd, "a key")
            if key == "enter" and not guard.typing:
                guard.refuse("Enter outside the check's own search")
            if key != "enter" and (key not in KEYS or not guard.acting):
                guard.refuse("a key the running part is not about")
            guard.posted.append(key)
            return bool(guard.presence.own(lambda: base.keys(self, hwnd, key, times)))

        def wheel(self, hwnd: int, x: int, y: int, notches: int) -> bool:
            self._mine(hwnd, "the wheel")
            if not guard.acting:
                guard.refuse("the wheel in a part that only reads")
            guard.posted.append("wheel")
            return bool(guard.presence.own(lambda: base.wheel(self, hwnd, x, y, notches)))

        def click(self, hwnd: int, x: int, y: int) -> bool:
            guard.refuse("a click on a page: the check clicks nothing")
            return False

        def write(self, hwnd: int, text: str, over: bool) -> bool:
            self._mine(hwnd, "typing")
            if not guard.typing or text != guard.typing:
                guard.refuse("typing that is not the check's own search words")
            guard.posted.append("characters")
            return bool(guard.presence.own(lambda: base.write(self, hwnd, text, over)))

    return Own


class Guard:
    """Stands between the skills and the browser: which pages are opened and where, and which windows are read."""

    def __init__(self, win: Any, presence: Presence, browser: Any, allowed: set[str], private: bool = True) -> None:
        self.win, self.presence, self.browser, self.allowed = win, presence, browser, set(allowed)
        switch = PRIVATE.get(browser.key, "") if private else ""
        self.switches = [switch] if switch else []  # on every page it opens: a tab of a private window is private too
        self.before = {int(w.hwnd) for w in win.browser_windows(browser.key)}  # the user's: never read, never closed
        self.hwnd = 0  # the check's own window
        self.opened: list[str] = []  # kinds of the pages opened, in order
        self.refused = 0
        self.acting = False  # the running part may scroll and press what is harmless (scroll, section, press, type)
        self.typing = ""  # the words the running part may type into the site's search box ("" in every other part)
        self.pressed: list[str] = []  # the class of each press that went through
        self.typed = 0  # how often text was put into the search box
        self.posted: list[str] = []  # what was posted to the check's own window: keys, the wheel, characters
        self.address: Callable[[], str] = lambda: ""  # the address the check's window shows
        self.around: dict[str, Any] | None = None  # what its page holds, read by the check itself (None: not read)
        self.why = ""  # the last refusal

    def refuse(self, what: str) -> None:
        self.refused += 1
        self.why = f"a skill wanted {what}: {NO_PRESS}"  # (a skill may swallow the Stop: ``Check.call`` raises it again)
        raise Stop(self.why)

    def act(self, real: Any, element: Any, action: str, text: str = "", do: Callable[[], Any] | None = None) -> Any:
        """One act on a page, judged here before it happens: bringing a thing into view goes through; a press only
        when the check's own classification allows it; text only into the search box, and only the check's own.
        ``do``: how a press that is allowed is carried out (by one named pattern), instead of ``real.act``."""
        role, name = str(getattr(element, "role", "") or ""), str(getattr(element, "name", "") or "")
        if action == "scroll" and not text and self.acting:
            return real.act(element, action, text)  # the thing is brought into view: nothing is pressed
        if not self.acting:
            self.refuse("to press something on a page in a part that presses nothing")
        if action in ("focus", "set_value"):
            if not self.typing or role not in ("field", "combobox") or not may_type(
                    name, str(getattr(element, "automation_id", "") or ""), self.address()):
                self.refuse("to type into a field that is not the site's search box")
            if action == "set_value":
                if text != self.typing:
                    self.refuse("to type words that are not the check's own")
                self.typed += 1
            return self.presence.own(lambda: real.act(element, action, text))
        if action in ("invoke", "toggle", "select", "expand"):
            try:
                parents = real.parents(element, 6, page=True)  # what it sits in, below the page itself
            except Exception:  # noqa: BLE001 - what cannot be read is not known, and not known is not pressed
                parents = None
            why, cls = may_press(role, name, parents, self.address(), self.around, searching=bool(self.typing))
            if why:
                self.refuse(f"to press a control ({why})")
            self.pressed.append(cls)
            return self.presence.own(do if do is not None else (lambda: real.act(element, action, text)))
        self.refuse("an act the check does not know")

    # -- what the skills see

    def windows(self) -> list[Any]:
        """Only the check's own window: no other window is read."""
        if not self.hwnd:
            return []
        return [w for w in self.win.browser_windows(self.browser.key) if int(w.hwnd) == self.hwnd]

    def uia(self) -> Any:
        from voxling.win.uia import UIAElements

        return NoPress(UIAElements(), self)

    # -- opening a page

    def launch(self, _browser: Any, url: str) -> tuple[bool, str]:
        why = may_open(url, self.allowed)
        if why:
            raise Stop(f"a page was not opened ({why})")
        if len(self.opened) >= LAUNCHES:
            raise Stop("too many pages for one run")
        if not self.hwnd:
            self.presence.own(lambda: self.win.start([self.browser.exe, *self.switches, "--new-window", url]))
            deadline = time.monotonic() + OPEN_S
            while time.monotonic() < deadline and not self.hwnd:
                time.sleep(0.25)
                new = [w for w in self.win.browser_windows(self.browser.key) if int(w.hwnd) not in self.before
                       and str(getattr(w, "title", "") or "").strip()]
                if new:
                    self.hwnd = int(new[0].hwnd)
            if not self.hwnd:
                raise Stop("the browser showed no new window")
        else:
            if not self.win.there(self.hwnd):
                raise Stop("the check's window is gone")
            if self.win.front() != self.hwnd:
                self.presence.own(lambda: self.win.to_front(self.hwnd))
            if self.win.front() != self.hwnd:
                raise Stop(OTHER)
            self.presence.own(lambda: self.win.start([self.browser.exe, *self.switches, url]))
        self.opened.append(self.kind_of(url))
        return True, "Opened"

    def kind_of(self, url: str) -> str:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
        if host.endswith("youtube.com"):
            return "youtube results" if parts.path.startswith("/results") else "youtube video"
        return "search results" if "/search" in parts.path else f"a page of {host}"

    def close(self) -> str:
        """Closes the check's own window; "" when it is gone."""
        if not self.hwnd or not self.win.there(self.hwnd):
            return ""
        self.win.close(self.hwnd)
        deadline = time.monotonic() + CLOSE_S
        while time.monotonic() < deadline:
            if not self.win.there(self.hwnd):
                return ""
            time.sleep(0.2)
        return "the check's own browser window (it did not close when asked)"


class Check:
    def __init__(self, win: Any, out: Path, only: tuple[str, ...], browser: Any, news: str, private: bool = True,
                 switch_on: bool = False) -> None:
        self.win, self.out, self.only, self.browser, self.news = win, out, only, browser, news
        self.private = private and browser.key in PRIVATE
        self.switch_on = switch_on  # pressing and typing are switched on for this run (--with-press-and-type)
        self.presence = Presence(win)
        self.guard: Guard | None = None
        self.started = time.monotonic()
        self.result: dict[str, Any] = {"check": "web_navigation", "browser": browser.key, "private_window": self.private,
                                       "press_and_type_switched_on": None, "switched_on_for_this_run_only": False,
                                       "stopped": "", "parts": {},
                                       "left_open": [], "opened": [], "refused_presses": 0, "own_inputs": 0,
                                       "pressed": [], "typed": 0, "posted": []}
        self.page, self.section = LONG, SECTION
        self.lock = threading.Lock()

    def write(self) -> None:
        with self.lock:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            self.out.write_text(json.dumps(self.result, indent=1), encoding="utf-8")

    # -- the skills

    async def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.presence.look()
        if time.monotonic() - self.started > BUDGET_S:
            raise Stop("out of time")

        questions = 0

        async def never(_request: Any) -> bool:  # none of these skills asks; one that does gets a no
            nonlocal questions
            questions += 1
            return False

        began = time.monotonic()
        if "browser" in (self.registry[name].params.get("properties") or {}):
            args = {**args, "browser": self.browser.label}
        refused = self.guard.refused if self.guard is not None else 0
        out = await self.runner.call(name, args, mode="background", confirm=never)
        if self.guard is not None and self.guard.refused != refused:
            raise Stop(self.guard.why)  # something was refused inside the skill: the run ends here
        out["seconds"] = round(time.monotonic() - began, 2)
        out["questions"] = questions
        return out

    def shown(self) -> str:
        from voxling.skills import web_go

        return web_go.shown_address(self.browser.key) or ""

    def wait_for(self, fits: Callable[[str], bool]) -> str:
        deadline = time.monotonic() + PAGE_S
        shown = ""
        while time.monotonic() < deadline:
            self.presence.look()
            shown = self.shown()
            if fits(shown):
                return shown
            time.sleep(0.4)
        return shown

    def open_tab(self, url: str) -> None:
        from voxling.skills import web_links

        assert self.guard is not None
        self.guard.launch(self.browser, url)
        want = urlsplit(url)

        def arrived(shown: str) -> bool:  # the tab shows this page, not the one that was in front before
            got = urlsplit(shown)
            return (web_links.site_of(got.hostname or "") == web_links.site_of(want.hostname or "")
                    and got.path.rstrip("/") == want.path.rstrip("/"))

        self.wait_for(arrived)
        time.sleep(1.5)  # the page's own list fills in after its address shows

    async def listed(self, kind: str, enough: int) -> dict[str, Any]:
        """What the page in front holds; asked again while it is still filling in (three times at most)."""
        got: dict[str, Any] = {}
        for _ in range(3):
            got = await self.call("web.pick", {"action": "list", "kind": kind, "count": 10})
            if len((got.get("data") or {}).get("items") or []) >= enough:
                break
            time.sleep(1.5)
        return got

    @staticmethod
    def facts(got: dict[str, Any]) -> dict[str, Any]:
        """A result without any text of a page."""
        data = got.get("data") or {}
        chosen = data.get("chosen") or data.get("opened") or {}
        return {"ok": bool(got.get("ok")), "verified": got.get("verified"), "seconds": got.get("seconds"),
                "kind": chosen.get("kind", ""), "place": chosen.get("n", 0), "of": data.get("on_page", 0),
                "dated": bool(chosen.get("when")), "passed_over": data.get("passed_over", ""),
                "checked": data.get("checked"), "items": len(data.get("items") or [])}

    # -- the parts

    async def youtube(self) -> dict[str, Any]:
        from voxling.skills import web_page

        got = await self.call("web.search", {"query": QUERY, "site": "youtube", "open": "first"})
        part = self.facts(got)
        opened = str(((got.get("data") or {}).get("opened") or {}).get("url") or "")
        shown = self.wait_for(lambda s: bool(web_page.video_id(s)))
        part["watch_page_shows"] = bool(opened) and web_page.video_id(shown) == web_page.video_id(opened)
        part["state"] = "passed" if got.get("ok") and part["watch_page_shows"] else "failed"
        return part

    async def third(self) -> dict[str, Any]:
        from voxling.skills import web_page

        self.open_tab("https://www.youtube.com/results?search_query=" + quote_plus(QUERY))
        listed = await self.listed("video", 3)
        part = {"list": self.facts(listed)}
        items = (listed.get("data") or {}).get("items") or []
        if len(items) < 3:
            part["state"], part["why"] = "nothing to pick", "the page listed fewer than three videos (a cookie question?)"
            return part
        got = await self.call("web.pick", {"which": "third video"})
        part.update(self.facts(got))
        wanted = web_page.video_id(str(items[2].get("url") or ""))
        shown = self.wait_for(lambda s: web_page.video_id(s) == wanted)
        part["third_of_the_list"] = web_page.video_id(str(((got.get("data") or {}).get("chosen") or {}).get("url") or "")) == wanted
        part["watch_page_shows"] = web_page.video_id(shown) == wanted
        part["state"] = "passed" if got.get("ok") and part["third_of_the_list"] and part["watch_page_shows"] else "failed"
        return part

    async def news_story(self) -> dict[str, Any]:
        from voxling.skills import web_go

        self.open_tab(self.news)
        listed = await self.listed("article", 1)
        got = await self.call("web.pick", {"which": "first", "kind": "article"})
        part = {**self.facts(got), "stories_listed": len((listed.get("data") or {}).get("items") or [])}
        wanted = str(((got.get("data") or {}).get("chosen") or {}).get("url") or "")
        shown = self.wait_for(lambda s: bool(web_go.same_page(s, wanted)))
        part["story_shows"] = bool(wanted) and bool(web_go.same_page(shown, wanted))
        part["state"] = "passed" if got.get("ok") and part["story_shows"] else ("nothing to pick" if not wanted else "failed")
        return part

    async def next_page(self) -> dict[str, Any]:
        from voxling.skills import web_page

        searched = await self.call("web.search", {"query": LIST_QUERY})
        part = {"search": self.facts(searched)}
        first = self.wait_for(lambda s: web_page.is_search_page(s))
        time.sleep(1.5)
        got = await self.call("web.pick", {"action": "next_page"})
        part.update(self.facts(got))
        wanted = str((got.get("data") or {}).get("url") or "")
        shown = self.wait_for(lambda s: bool(s) and s != first and web_page.is_search_page(s))
        part["page"] = (got.get("data") or {}).get("page", 0)
        part["another_page_shows"] = bool(wanted) and bool(shown) and shown != first
        part["state"] = "passed" if got.get("ok") and part["another_page_shows"] else "failed"
        return part

    def on_the_long_page(self) -> None:
        """The long page is in the check's window (opened once; the parts that follow use it as it is)."""
        from voxling.skills import web_go

        if web_go.same_page(self.shown(), self.page) != "same":
            self.open_tab(self.page)

    def fit(self, width: int = 0) -> dict[str, Any]:
        """Sizes the check's own window: ``width`` wide, or as wide as the screen. What it shows of the page
        depends on that (see the module's text). Numbers only go into the result."""
        assert self.guard is not None
        left, top, across, down = self.win.work_area()
        if not self.guard.hwnd or across <= 0 or down <= 0:
            return {"sized": False}
        want = min(across, width) if width else across
        hwnd = self.guard.hwnd
        done = bool(self.presence.own(lambda: self.win.place(hwnd, left, top, want, down)))
        time.sleep(RESIZE_S)
        return {"sized": done, "width": want, "screen": across}

    def look_around(self) -> dict[str, Any]:
        """What the page in the check's window holds, read by the check itself before a part that may press: how
        many things take an answer, whether any holds one already, whether it has a search box. The check's own
        classification needs it; where it cannot be read, the check presses nothing. Reads only, and keeps the
        fields' labels for the classification alone: into the result go counts, kinds, Voxling's own words for why
        the page holds an answer, and the kinds of the controls that carry the check's own words (``PRESS``); no
        text of the page."""
        from voxling.skills import web_act

        assert self.guard is not None
        self.guard.around = None
        try:
            hands = web_act.HANDS()
            live = web_act._read(hands)
            if live.error or int(live.hwnd or 0) != self.guard.hwnd:
                return {"read": False}
            got = web_act._around(hands, live)
            kinds: dict[str, int] = {}
            for item in live.items:
                kinds[str(item.role)] = kinds.get(str(item.role), 0) + 1
            named = {words: sorted({str(i.role) for i in live.items if web_act._label(i.name) == web_act._label(words)})
                     for words in PRESS}
        except Stop:
            raise
        except Exception:  # noqa: BLE001 - not read is not known, and then nothing is pressed
            return {"read": False}
        self.guard.around = {"fields": list(got.fields), "form": got.form, "state": got.state,
                             "secure": int(live.secure or 0), "search": got.search}
        return {"read": True, "take_an_answer": got.form, "hold_text": len(got.filled) + max(0, int(got.more)),
                "holds_an_answer": got.state, "password_boxes": int(live.secure or 0), "search_box": got.search,
                "things_by_kind": kinds, "the_checks_controls": named}

    @staticmethod
    def moved(got: dict[str, Any]) -> dict[str, Any]:
        """A scroll's result without any text of the page."""
        data = got.get("data") or {}
        return {"ok": bool(got.get("ok")), "verified": got.get("verified"), "seconds": got.get("seconds"),
                "moved": data.get("moved"), "via": str(data.get("via") or ""), "from": data.get("from"),
                "by_its_heading": bool(data.get("heading")),
                "to": data.get("to"), "things_in_view": len(data.get("in_view") or []),
                "inside_the_skill_s": data.get("took_s")}

    async def scroll(self) -> dict[str, Any]:
        assert self.guard is not None
        self.on_the_long_page()
        self.guard.acting = True
        part: dict[str, Any] = {"window": self.fit()}
        for name, args in (("one_screen", {}), ("to_the_bottom", {"to": "bottom"}), ("to_the_top", {"to": "top"})):
            part[name] = self.moved(await self.call("web.scroll", args))
        if part["state"] == "failed" if "state" in part else False:
            return part
        good = (part["one_screen"]["ok"] and part["one_screen"]["moved"] and part["to_the_bottom"]["ok"]
                and part["to_the_top"]["ok"] and part["to_the_top"]["verified"] is True)
        measured = part["to_the_bottom"]["to"] is not None
        part["reached_the_bottom"] = part["to_the_bottom"]["to"] == 100 if measured else None
        part["back_at_the_top"] = part["to_the_top"]["to"] == 0 if measured else None
        part["state"] = "passed" if good and part["reached_the_bottom"] is not False and part["back_at_the_top"] is not False \
            else "failed"
        return part

    async def to_section(self) -> dict[str, Any]:
        assert self.guard is not None
        self.on_the_long_page()
        self.guard.acting = True
        got = await self.call("web.scroll", {"to": self.section})
        data = got.get("data") or {}
        part = {**self.moved(got), "found": data.get("found"), "loaded_more": data.get("loaded_more", 0)}
        if data.get("found") is False:
            part["state"], part["why"] = "nothing to pick", "the page has no part with those words (see --section)"
        else:
            part["state"] = "passed" if got.get("ok") and got.get("verified") is True else "failed"
            if part["state"] == "passed" and not part["moved"] and not part["by_its_heading"]:
                # "in view already" counts only by where the heading itself stands: a contents list beside the
                # article holds the same words, and it was taken for the part on the first real run
                part["state"], part["why"] = "failed", "the skill called the part in view without going by its heading"
        return part

    async def press(self) -> dict[str, Any]:
        from voxling.skills import web_go

        assert self.guard is not None
        self.on_the_long_page()
        self.guard.acting = True
        before = self.shown()
        part: dict[str, Any] = {"tried": 0, "asked_first": 0}
        for width in NARROW:  # the widest window in which the page holds no answer of its own
            part["window"] = self.fit(width)
            part["page_holds"] = holds = self.look_around()
            if holds.get("read") and not holds.get("holds_an_answer") and not holds.get("password_boxes"):
                break
        else:
            part["state"] = "nothing to pick"
            part["why"] = ("the page could not be read" if not part["page_holds"].get("read") else
                           "the page holds an answer at every window width tried (" +
                           str(part["page_holds"].get("holds_an_answer") or "a password box") +
                           "), and on such a page every button asks first")
            return part
        part["calls"] = calls = []  # each call, by the control's number among the check's own: how it ended and why
        for number, words in enumerate(PRESS, 1):
            part["tried"] += 1
            got = await self.call("web.press", {"text": words})
            data = got.get("data") or {}
            why = explained(got)
            calls.append({"control": number, **{k: v for k, v in why.items() if k != "trace"}})
            if got.get("status") in ASKED or got.get("questions"):
                part["asked_first"] += 1  # the skill wanted a yes for it: the check gives none, and tries the next
            if not data.get("pressed"):
                if why["stopped"] in ("press_not_taken", "error"):  # found, and its own action did not go through
                    part.update(state="failed", why="the control did not take a press by its own action", **why)
                    return part
                continue  # the page has no such control (or it is already as asked): the next one
            part.update(ok=bool(got.get("ok")), verified=got.get("verified"), seconds=got.get("seconds"),
                        cls=str(data.get("class") or ""), role=str(data.get("role") or ""), via=str(data.get("via") or ""),
                        changes=len(data.get("changed") or []), inside_the_skill_s=data.get("took_s"), **why)
            part["same_page"] = web_go.same_page(self.shown(), before) == "same"
            part["state"] = "passed" if got.get("ok") and got.get("verified") is True and part["same_page"] else "failed"
            if part["state"] == "failed":
                part["why"] = ("the page's address changed" if not part["same_page"] else
                               "the control was pressed and nothing on the page changed" if got.get("ok") else
                               "the skill reported that the press did not work")
            return part
        part["state"] = "nothing to pick"
        part["why"] = ("the skill asks first for every control the check may press on this page" if part["asked_first"]
                       else "the page has none of the controls the check may press")
        return part

    async def type_and_search(self) -> dict[str, Any]:
        from voxling.skills import web_go, web_links

        assert self.guard is not None
        self.on_the_long_page()
        self.guard.acting, self.guard.typing = True, SITE_QUERY
        window = self.fit()  # as wide as the screen: the page shows its search box only in a wide window
        before = self.shown()
        holds = self.look_around()
        if holds.get("read") and not holds.get("search_box"):
            return {"state": "nothing to pick", "window": window, "page_holds": holds,
                    "why": "the page shows no search box in a window this wide (the screen may be too narrow for it)"}
        got = await self.call("web.type", {"field": "search", "text": SITE_QUERY, "submit": True})
        data = got.get("data") or {}
        why = explained(got)
        if got.get("status") in ASKED or got.get("questions"):  # the skill wanted a yes: the check gives none
            return {"state": "failed", "asked_first": True, "page_holds": holds, "seconds": got.get("seconds"),
                    "window": window, "why": "the skill asked before running the site's own search", **why}
        # (a search that was never sent is not waited for: the tab shows what it showed)
        shown = self.wait_for(lambda s: bool(s) and web_go.same_page(s, before) != "same") if data.get("sent") \
            else self.shown()
        site = web_links.site_of(urlsplit(self.page).hostname or "")
        part = {"ok": bool(got.get("ok")), "verified": got.get("verified"), "seconds": got.get("seconds"),
                "cls": str(data.get("class") or ""), "via": str(data.get("via") or ""), "sent": str(data.get("sent") or ""),
                "read_back": data.get("read_back"), "changes": len(data.get("changed") or []),
                "inside_the_skill_s": data.get("took_s"), "asked_first": False, "page_holds": holds, "window": window,
                "another_page_shows": bool(shown) and web_go.same_page(shown, before) != "same",
                "same_site": web_links.site_of(urlsplit(shown).hostname or "") == site, **why}
        if not part["same_site"]:
            raise Stop("the search left the site the check is about")
        part["state"] = "passed" if got.get("ok") and part["another_page_shows"] else "failed"
        if part["state"] == "failed":
            part["why"] = (("the skill stopped at: " + (why["stopped"] or "it did not say where")) if not got.get("ok") else
                           "the tab still shows the same page after the search was sent")
        return part

    async def probe(self) -> dict[str, Any]:
        """Reads, and presses and types nothing: what the check's own controls and the site's search box are, as
        the browser gives them, in a wide window and in a narrower one. It is what a failed ``press`` or ``type``
        is explained with. While it runs no act is allowed at all (``Guard.acting`` is off): a skill that wanted
        one would end the run. Kinds, counts and Voxling's own words only."""
        from types import SimpleNamespace

        from voxling.skills import web_act

        assert self.guard is not None
        self.on_the_long_page()
        self.guard.acting, self.guard.typing = False, ""
        part: dict[str, Any] = {"widths": []}

        def inside(parts: Any) -> Any:
            return None if parts is None else [str(kind) for kind, _key in parts]

        def looked(read: Callable[[], Any]) -> Any:
            try:
                return plain(read())
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001 - one reading that fails is that reading's result
                return {"could_not_be_read": type(e).__name__}

        for width in (0, NARROW[0]):
            seen: dict[str, Any] = {"window": self.fit(width), "page_holds": self.look_around(), "read": False,
                                    "controls": [], "search_box": None}
            part["widths"].append(seen)
            hands = web_act.HANDS()
            try:
                live = web_act._read(hands)
                if live.error or int(live.hwnd or 0) != self.guard.hwnd:
                    continue
                seen["read"] = True
                for number, words in enumerate(PRESS, 1):
                    found = web_act._find_control(hands, live, {"text": words})
                    item = found.item
                    if item is None:
                        seen["controls"].append({"control": number, "on_the_page": False})
                        continue
                    verdict, around = web_act._classify(hands, live, item)
                    offered = [str(p) for p in hands.patterns(item) or []]
                    says = web_act._says(hands, item)
                    seen["controls"].append({
                        "control": number, "on_the_page": True, "kind": str(item.role), "how_many_fit": found.count,
                        "in_view": bool(live.shown(item)), "enabled": bool(getattr(item, "enabled", True)),
                        "class": verdict.cls.id, "runs_without_a_question": bool(verdict.cls.harmless),
                        "form_state_counts": bool(around.state), "form_state_elsewhere": around.elsewhere,
                        "take_an_answer": around.form, "offers": sorted(offered), "says": plain(says),
                        "would_be_pressed_by": web_act._way(str(item.role), verdict.cls.id, offered, says) or "a click",
                        "inside": looked(lambda: inside(hands.parts([item])[0])),
                        "is": looked(lambda: hands.facts(item))})
                field, names = web_act._find_field(hands, live, "search")
                if field is not None:
                    args = {"field": "search", "text": SITE_QUERY, "submit": True}
                    verdict, around = web_act._type_verdict(hands, live, field, args, SimpleNamespace(request=""))
                    seen["search_box"] = {
                        "kind": str(field.role), "fields_on_the_page": len(names),
                        "judged_a_search_box": bool(web_act._searching(field, live)),
                        "never_typed_into": bool(web_act._never_typed(field, SITE_QUERY, live)),
                        "in_view": bool(live.shown(field)), "enabled": bool(getattr(field, "enabled", True)),
                        "class": verdict.cls.id, "runs_without_a_question": bool(verdict.cls.harmless),
                        "form_state_elsewhere": around.elsewhere,
                        "has_the_keys_now": bool(hands.reaches(self.guard.hwnd, field)),
                        "lets_its_text_be_read": hands.value(field) is not None,
                        "inside": looked(lambda: inside(hands.parts([field])[0])),
                        "is": looked(lambda: hands.facts(field))}
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001
                seen["could_not_be_read"] = type(e).__name__
            finally:
                hands.close()
        part["state"] = "passed" if any(w["read"] for w in part["widths"]) else "failed"
        if part["state"] == "failed":
            part["why"] = "the page could not be read at either window width"
        return part

    async def run(self) -> int:
        from voxling.core.config import Settings
        from voxling.skills import browsers, web, web_act, web_links, web_read
        from voxling.skills.base import REGISTRY, load_all
        from voxling.skills.runner import SkillRunner

        why = self.presence.why_not()
        if why:
            self.result["stopped"] = "not started: " + why
            self.write()
            return 3
        load_all()
        was = for_this_run(self.switch_on)
        self.result["switched_on_for_this_run_only"] = web_act.switched_on() and not was[0]
        self.result["press_and_type_switched_on"] = web_act.switched_on()
        front = self.win.front()
        allowed = {"youtube.com", web_links.site_of(urlsplit(self.news).hostname or ""),
                   web_links.site_of(urlsplit(web.search_url("x")[0]).hostname or ""),
                   web_links.site_of(urlsplit(self.page).hostname or "")}
        self.guard = guard = Guard(self.win, self.presence, self.browser, allowed, self.private)
        guard.address = self.shown
        self.registry = REGISTRY
        kept = (browsers.SAVE, browsers.LAUNCH, web.OPENER, web.LAUNCH_TABS, browsers.WINDOWS, web_read.UIA)
        kept_hands = web_act.HANDS
        web_act.HANDS = own_hands(guard, web_act.Hands)  # what is posted goes to the check's own window only
        browsers.SAVE = lambda _settings: None  # the check never writes the user's settings
        browsers.LAUNCH = guard.launch
        web.OPENER = lambda url: guard.launch(None, url)
        web.LAUNCH_TABS = lambda _browser, links: (all(guard.launch(None, u)[0] for u in links), "Opened")
        browsers.WINDOWS = guard.windows
        web_read.UIA = guard.uia
        self.runner = SkillRunner(Settings(), registry=REGISTRY)
        parts = {"youtube": self.youtube, "third": self.third, "news": self.news_story, "next": self.next_page,
                 "scroll": self.scroll, "section": self.to_section, "probe": self.probe, "press": self.press,
                 "type": self.type_and_search}
        code = 0
        try:
            for name in self.only:
                self.result["parts"][name] = {"state": "running"}
                self.write()
                began = time.monotonic()
                guard.acting, guard.typing = False, ""  # each part says itself what it may do
                try:
                    part = left_out(name, web_act.switched_on()) or await parts[name]()
                except Stop:
                    raise
                except Exception as e:  # noqa: BLE001 - one part's failure is that part's result
                    part = {"state": "failed", "why": type(e).__name__}
                part["took_s"] = round(time.monotonic() - began, 2)
                self.result["parts"][name] = part
                code = code or (0 if went_well(part) else 1)
                self.write()
        except Stop as stop:
            self.result["stopped"] = str(stop)
            code = 3
        finally:
            left = guard.close()
            if left:
                self.result["left_open"].append(left)
            self.result["opened"], self.result["refused_presses"] = guard.opened, guard.refused
            self.result["own_inputs"] = self.presence.own_inputs
            self.result["pressed"], self.result["typed"], self.result["posted"] = guard.pressed, guard.typed, guard.posted
            (browsers.SAVE, browsers.LAUNCH, web.OPENER, web.LAUNCH_TABS, browsers.WINDOWS, web_read.UIA) = kept
            web_act.HANDS = kept_hands
            as_it_was(was)
            if front and self.win.there(front) and self.win.front() != front:
                try:
                    self.win.to_front(front)  # the window that was in front before the run
                except Exception:  # noqa: BLE001
                    pass
            self.write()
        return code


def for_this_run(switch_on: bool) -> tuple[bool, bool]:
    """Sets Voxling up for one run of the check, in this process only, and gives back how it was: a press and a
    typed value say what they measured (``web_act.TRACE``), and with ``switch_on`` pressing and typing by the
    page's structure are switched on. Nothing is written anywhere: Voxling itself, and every other process, stays
    as it ships."""
    from voxling.skills import web_act

    was = (bool(web_act.switched_on()), bool(web_act.TRACE))
    if switch_on and not was[0]:
        web_act.switch(True)
    web_act.TRACE = True
    return was


def as_it_was(was: tuple[bool, bool]) -> None:
    from voxling.skills import web_act

    web_act.TRACE = was[1]
    if web_act.switched_on() != was[0]:
        web_act.switch(was[0])


def left_out(name: str, switched_on: bool) -> dict[str, Any] | None:
    """The result of a part there is nothing to check for, or None: while Voxling does not press or type on a web
    page by its structure, ``press`` and ``type`` open, press and type nothing. That is no failure."""
    if name in ("press", "type") and not switched_on:
        return {"state": NOT_ON, "why": NOT_ON_WHY}
    return None


def went_well(part: dict[str, Any]) -> bool:
    return part.get("state") in ("passed", NOT_ON)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real-app check of picking, scrolling, pressing and typing on web pages. "
                                     "Touches nothing without --real.")
    parser.add_argument("--real", action="store_true", help="run it in a browser window of its own (only while the user is away)")
    parser.add_argument("--only", default=",".join(NAMES), help="comma-separated: " + ", ".join(NAMES))
    parser.add_argument("--browser", default="", help="the browser to use, by its name (Chrome, Edge, Brave); default: the PC's default browser")
    parser.add_argument("--news", default=NEWS, help="the news site whose top story is opened (https)")
    parser.add_argument("--page", default=LONG, help="the long public page that is scrolled, pressed on and searched (https)")
    parser.add_argument("--section", default=SECTION, help="a heading of that page, to scroll to")
    parser.add_argument("--with-profile", action="store_true", help="a normal window of the user's own profile instead of a "
                        "private one (the pages then show in the browser's history)")
    parser.add_argument("--with-press-and-type", action="store_true", help="switch pressing and typing by the page's "
                        "structure on for this run only (in Voxling itself they stay off until this check has passed)")
    parser.add_argument("--out", default="", help="where the JSON result goes")
    opts = parser.parse_args(argv)
    only = tuple(n for n in NAMES if n in {x.strip() for x in opts.only.split(",")})
    if not only:
        parser.error("--only takes " + ", ".join(NAMES))
    if not opts.real:
        print(PLAN)
        print("Parts of this run: " + ", ".join(only) + ". Add --real to run it.")
        return 0
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        print("This check does not run under pytest.")
        return 2
    if urlsplit(opts.news).scheme != "https":
        parser.error("--news takes an https address")
    if urlsplit(opts.page).scheme != "https":
        parser.error("--page takes an https address")
    home = Path(tempfile.mkdtemp(prefix="voxling-realcheck-"))
    os.environ["VOXLING_HOME"] = str(home)  # none of Voxling's own data is read or written
    sys.path.insert(0, str(ROOT / "src"))
    from voxling.skills import browsers

    found = browsers.installed()
    key = browsers.known_key(opts.browser) if opts.browser else browsers.default_key()
    browser = next((b for b in found if b.key == key and b.exe), None)
    if browser is None or browser.key == "firefox":  # its pages are not read the same way: Chrome, Edge or Brave
        print("Nothing was touched: name a browser installed on this PC with --browser (Chrome, Edge or Brave).")
        shutil.rmtree(home, ignore_errors=True)
        return 2
    out = Path(opts.out) if opts.out else Path(tempfile.gettempdir()) / "voxling-real-checks" / "web_navigation.json"
    check = Check(Win(), out.resolve(), only, browser, opts.news, private=not opts.with_profile,
                  switch_on=bool(opts.with_press_and_type))
    check.page, check.section = opts.page, " ".join(opts.section.split())[:80] or SECTION

    def clock() -> None:  # the last word, whatever a step is doing
        time.sleep(HARD_S)
        check.result["stopped"] = "the clock: the process was ended"
        left = check.guard.close() if check.guard is not None else ""
        if left:
            check.result["left_open"].append(left)
        check.write()
        os._exit(4)

    threading.Thread(target=clock, daemon=True).start()
    code = 1
    try:
        code = asyncio.run(check.run())
    finally:
        shutil.rmtree(home, ignore_errors=True)
    print(f"result: {check.out}")
    if check.result["stopped"]:
        print(f"  STOPPED: {check.result['stopped']}")
    for name, got in check.result["parts"].items():
        print(f"  {name:<8} {got.get('state', ''):<16} {got.get('why', '')}")
    for what in check.result["left_open"]:
        print(f"  LEFT OPEN: {what}")
    sys.stdout.flush()
    os._exit(code)  # a reading that hangs does not keep the process alive


if __name__ == "__main__":
    sys.exit(main())
