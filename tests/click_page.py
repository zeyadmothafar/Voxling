"""A stand-in for what UI Automation answers about a Chromium page, for the click that is sent to a window.

Built from runs in a real Chrome on a hidden desktop (24 and 25 Dec 2026), which is where the real proof is
(``tests/test_teams_calendar_click_real.py``). What they showed, and what this stand-in does:

* "What is at this point?" is answered at once from the tree the browser has. That tree knows nothing of a layer that
  is not in it (a plain ``div``, a backdrop hidden from assistive technology), so the first answer for a covered
  button is the button.
* Each question also asks the page itself, in the background. Its answer comes ``latency`` later, never while the page
  is busy, and is what the page shows then. From the next question on it is given for every point inside what the
  page found; for a layer outside the tree the page finds what the layer is in.
* A mouse message that is posted lands on what is on top when it arrives.

No window, no browser, no mouse: nothing of the user's is touched.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from voxling.core.types import Element
from voxling.skills import calendar_check as cc

CONTROL = (10, 100, 80, 50)
AROUND = (0, 0, 400, 400)  # what the control is in (the app's bar)
COVER = (0, 0, 260, 420)


class Page:
    """``cover``: when something lies over the control: None (never), True (all the time), or a function of the page
    that says so now. ``in_tree``: the cover is one the accessibility tree has (a dialog with a button) or not.
    ``busy``: a function of the time since the page began that says whether the page is busy then. ``guesses``: False
    for a provider that always answers with what is on top (no page behind it that answers later)."""

    def __init__(self, *, cover=None, in_tree=False, busy=None, latency=0.003, current=True, guesses=True, answers=True,
                 opens_menu=False, cover_rect=COVER):
        self.cover, self.in_tree, self.busy, self.latency = cover, in_tree, busy, latency
        self.opens_menu = opens_menu  # the control is a button that opens a menu: over its text the page says "what it is in"
        self.cover_rect = cover_rect
        self.current, self.guesses, self.answers = current, guesses, answers
        self.began = time.monotonic()
        self.cache: tuple[str, tuple] | None = None
        self.waiting: list[tuple[float, int, int]] = []
        self.asked: list[tuple[int, int]] = []
        self.sent: list[tuple[str, float, str]] = []  # what was posted, when, and what was on top then
        self.points: list[tuple[int, int]] = []  # where each message went
        self.faces = 0
        self.extra: list[tuple[str, str]] = []  # controls that are on the page besides its own
        self.dialogs: list[tuple[int, int, int, int]] = []  # dialogs that are open besides the cover

    # -- the page itself

    def now(self) -> float:
        return time.monotonic() - self.began

    def covered(self) -> bool:
        return bool(self.cover(self) if callable(self.cover) else self.cover)

    def top(self, x: int, y: int) -> str:
        """What the page shows at the point now, as the page itself would say it."""
        inside = CONTROL[0] <= x < CONTROL[0] + CONTROL[2] and CONTROL[1] <= y < CONTROL[1] + CONTROL[3]
        c = self.cover_rect
        if self.covered() and c[0] <= x < c[0] + c[2] and c[1] <= y < c[1] + c[3]:
            return "cover" if self.in_tree else "around"  # a layer outside the tree: what it is in
        if inside and self.opens_menu and self.on_text(x, y):
            return "around"
        return "control" if inside else "around"

    @staticmethod
    def on_text(x: int, y: int) -> bool:
        """Over the text of the control: its middle half, down to three quarters of its height."""
        return CONTROL[0] + CONTROL[2] // 4 <= x < CONTROL[0] + 3 * CONTROL[2] // 4 and y < CONTROL[1] + 3 * CONTROL[3] // 4

    def under_pointer(self, x: int | None = None, y: int | None = None) -> str:
        """What a mouse message at that point of the control (its middle when left out) lands on now."""
        x, y = (CONTROL[0] + CONTROL[2] // 2, CONTROL[1] + CONTROL[3] // 2) if x is None else (x, y)
        c = self.cover_rect
        return "cover" if self.covered() and c[0] <= x < c[0] + c[2] and c[1] <= y < c[1] + c[3] else "control"

    # -- UI Automation

    def is_current(self, item) -> bool:
        return self.current

    def on_top(self, item, x: int, y: int, then=None) -> bool:
        ok = self._on_top(item, x, y)
        if ok and then is not None:
            then()
        return ok

    def _on_top(self, item, x: int, y: int) -> bool:
        self.asked.append((x, y))
        if not self.guesses:
            return self.top(x, y) == "control"
        now = time.monotonic()
        for due, px, py in [w for w in self.waiting if w[0] <= now]:
            if self.busy is not None and self.busy(self.now()):
                break  # a busy page answers nothing
            found = self.top(px, py)
            self.cache = (found, {"control": CONTROL, "around": AROUND, "cover": COVER}[found])
            self.waiting.remove((due, px, py))
        if self.cache is not None and self.cache[1][0] <= x < self.cache[1][0] + self.cache[1][2] \
                and self.cache[1][1] <= y < self.cache[1][1] + self.cache[1][3]:
            found = self.cache[0]
        else:  # from the tree alone: it has the control, and a cover only when the cover is in it
            inside = CONTROL[0] <= x < CONTROL[0] + CONTROL[2] and CONTROL[1] <= y < CONTROL[1] + CONTROL[3]
            found = ("cover" if self.covered() and self.in_tree else "control") if inside else "around"
        self.waiting.append((now + self.latency, x, y))
        return found == "control"

    def face(self, hwnd, *, page_only=False):
        self.faces += 1
        if not self.answers:
            return None
        controls = [("button", "Chat"), ("button", "Calendar"), *self.extra]
        dialogs = list(self.dialogs)
        if self.covered() and self.in_tree:
            controls.append(("button", "Delete"))
            dialogs.append(COVER)
        return controls, dialogs

    # -- the messages

    def post(self, target: int, what: str, at: int) -> bool:
        x, y = at & 0xFFFF, at >> 16
        self.points.append((x, y))
        self.sent.append((what, self.now(), self.under_pointer(x, y) if what != "cancel" else self.under_pointer()))
        return True

    def got(self, on: str = "") -> list[str]:
        """The messages that were posted, in order; ``on``: only the ones that landed on that ("cover")."""
        return [what for what, _t, top in self.sent if not on or top == on]


def button(n=1, role="button", name="Calendar", rect=CONTROL, aid=""):
    return Element(n, role, name, rect=rect, screen_rect=rect, automation_id=aid, ref=name)


def reader_on(monkeypatch, page: Page, **waits):
    """``WindowReader`` over ``page``, its messages recorded by the page, its waits short."""
    for name, value in {"POINT_S": 0.03, "PROVE_S": 0.25, "HOLD_S": 0.12, "PRIME_S": 0.008, **waits}.items():
        monkeypatch.setattr(cc, name, value)
    monkeypatch.setattr(cc, "_click_target", lambda hwnd, x, y: (int(hwnd), (y & 0xFFFF) << 16 | (x & 0xFFFF), "inner"))
    monkeypatch.setattr(cc, "_post", page.post)
    reader = cc.WindowReader.__new__(cc.WindowReader)
    reader.uia = page
    reader.last_via = reader.last_to = reader.last_why = ""
    return reader


def never(*_a, **_k):
    raise AssertionError("not to be called")


NOTHING = SimpleNamespace(items=[], offscreen=set(), scrollers=[], error="", cut=False, url="")
