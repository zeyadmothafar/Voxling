"""A check of the email skills in the user's real Gmail. It writes one draft of its own and discards it.

    python scripts/real_checks/gmail_draft.py                prints what it would do, and does nothing
    python scripts/real_checks/gmail_draft.py --stand-in     the same steps on a made-up page, in a browser nobody sees
    python scripts/real_checks/gmail_draft.py --real         in the real Gmail: only when the user allowed it and is away

``--real`` runs the skill code itself (``voxling.skills.webmail``; no voice, no Gemini Live; one call of the text model
for the translation) in the browser the user is signed in to Gmail with:

1. a new draft with the subject "Voxling test <a code made in this run>", no recipient, and a body of headings and
   list points written here;
2. the draft read back;
3. the body copied as HTML (what failed twice on 24 Dec 2026), and made again from what the page shows;
4. the body translated to Arabic and read back right to left;
5. the first text brought back;
6. the body cleared and brought back with Ctrl+Z (the skills' way back from a paste that went wrong);
7. three small files, written here into a temporary folder, attached through one file window, and read back;
8. the draft discarded, and looked for in Gmail's drafts.

The user's limits, in their words: "make sure not to send anything to real people or delete or edit existing events or
items". Every screen call of the skills goes through ``Guard``, which lets through only this:

* one address is opened to write the email (it carries the subject and nothing else: no To, Cc or Bcc), and one to
  search the drafts for that subject;
* nothing is opened while another email is being written in a Gmail window (a draft popped out into a window, an
  email being written in a tab that shows): the check stops before it opens its address, and touches nothing;
* keys go only to the browser window that shows a field holding exactly this run's subject. The window is trusted
  only while its title holds this run's code, or its page was seen to show that field half a second ago at most;
  otherwise the page is read again first (a title that stayed the same proves nothing: two emails being written have
  the same one). The keys: Ctrl+A, C, V, Z, Ctrl+Insert, Delete, Backspace and Ctrl+Shift. Never Enter, Tab or
  Space, so no key can reach Send;
* presses go only to the attach button, the formatting and right-to-left buttons and, at the end, the discard button
  of that one draft. A control whose name has a word for "send" is never pressed, and a posted click is not made when
  one lies under it. The real mouse is never used;
* a file window gets only the names of the files written here;
* anything showing as a recipient stops the check, as does a second draft with this subject (nothing is discarded
  then).

Anything else raises ``Stop``: the check goes no further, discards its own draft when it is sure which one that is, and
names what it left behind (its own subject only): once its address was opened the subject is named, unless the draft
was seen to leave the page at the discard button and Gmail's search of the drafts then listed none. The result is JSON: each step's state and seconds, and facts about
the real page in counts, kinds, window classes and timings. No word of the user's mail or screen is in it.

Never collected by pytest, and ``--real`` refuses to run under it. ``tests/test_real_check_gmail.py`` tries the guard
on fakes; ``--stand-in`` tries the whole run in a real browser on a hidden desktop with a clipboard of its own."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 165.0  # the whole check, the discarding included ("it stops within 3 minutes"); then the watchdog ends it
STEPS_S = 120.0  # the steps; the rest is for discarding the draft and looking for it
DISCARD_WAIT_S = 8.0  # the draft going from the page after the discard button
DISCARD_LOOK_S = 4.0  # the draft and its discard button showing again (after a file window closed over the page)
SEARCH_WAIT_S = 18.0  # Gmail showing the search of the drafts
MODEL_WAIT_S = 45.0  # the text model translating twelve short lines
NEEDS_S = {"new": 20.0, "read": 5.0, "copy": 8.0, "translate": 25.0, "restore": 8.0, "undo": 6.0, "attach": 25.0}
SEEN_S = 0.5  # a look that showed this run's subject in one field of the page stands this long for the next key

SUBJECT = "Voxling test"
BODY = """## Voxling test: first part

This draft was written by a check of Voxling. It goes to no one and is discarded at the end.

- First point of the first part
- Second point, with a **bold** word in it
- Third point, with [a link](https://example.com/voxling-test)

## Second part

1. Step one of the second part
2. Step two of the second part
3. Step three of the second part

## Third part

- A longer point: the pier opens on 18 May and costs 7.4 million, 3% under plan.
- The last point of the draft"""
FILES = 3
PLAN = (
    ("new", 'open a new Gmail draft: subject "Voxling test <code>", no recipient, a body of three headings and eight '
            "list points written by this check"),
    ("read", "read the draft back: subject, recipients (none), the body's lines"),
    ("copy", "copy the body as HTML (Ctrl+C, Ctrl+C, Ctrl+Insert) and make it again from what the page shows"),
    ("translate", "translate the body to Arabic (one call of the text model) and read it back right to left"),
    ("restore", "bring the first text back, without the model"),
    ("undo", "clear the body (Ctrl+A, Delete) and bring it back with Ctrl+Z"),
    ("attach", f"attach {FILES} small files written into a temporary folder, through one file window, and read them back"),
    ("discard", "discard that draft, found by its subject (nothing is discarded when two drafts have it)"),
    ("gone", "search Gmail's drafts for the subject and count what is found"),
)
# A control with one of these words in its name is never pressed (the allowed presses are named below; this is the
# second lock). Casefolded, in the languages Gmail may show.
SEND_WORDS = frozenset({"send", "sending", "إرسال", "ارسال", "enviar", "envoyer", "verzenden", "senden", "invia", "inviare"})
# Gmail's button that throws the draft away. Only the English name was seen; the others are from memory.
DISCARD_NAMES = ("discard draft", "تجاهل المسودة", "descartar borrador", "supprimer le brouillon", "concept weggooien",
                 "entwurf verwerfen")
FIELD_ROLES = ("field", "combobox", "document", "edit")
ROW_ROLES = ("row", "listitem", "link", "cell", "gridcell", "dataitem")
LOG_STARTS = ("attach: ", "edit: ", "translate: ", "direction: ", "rtl: ", "the compose page was still changing",
              "cancelling a file dialog")
_MARKS = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")

webmail: Any = None  # voxling.skills.webmail, once ``load`` ran
browsers: Any = None
markup: Any = None
mail_html: Any = None


def load() -> None:
    """Import the skill code (after ``VOXLING_HOME`` is set: it must never be the user's own data)."""
    global webmail, browsers, markup, mail_html
    if webmail is not None:
        return
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from voxling.core import mail_html as html_, mail_markup
    from voxling.skills import browsers as browsers_, webmail as webmail_

    webmail, browsers, markup, mail_html = webmail_, browsers_, mail_markup, html_


class Stop(BaseException):
    """The check goes no further: a limit of the user's would be at risk, or the time is up. Not an ``Exception``, so
    no ``except Exception`` in the skill code swallows it; ``with`` blocks still put the clipboard back."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def new_code() -> str:
    """Eight letters and digits made in this run, with digits among them: a translator leaves such a word alone."""
    while True:
        code = secrets.token_hex(4).upper()
        if sum(c.isdigit() for c in code) >= 3 and any(c.isalpha() for c in code):
            return code


def plain(text: Any) -> str:
    """A control's name to compare with: no marks a reader cannot see, one space between words, casefolded."""
    return " ".join(_MARKS.sub("", str(text or "")).casefold().split())


def send_like(name: str) -> bool:
    return any(word in SEND_WORDS for word in re.split(r"[^\w]+", plain(name)))


def matches(elements: Any, subjects: Any) -> list[Any]:
    """The fields that hold exactly this run's subject (or one this run itself changed it to): what makes a draft this
    check's own, in any language of the page."""
    want = {plain(subjects)} if isinstance(subjects, str) else set(subjects)
    return [e for e in elements if getattr(e, "role", "") in FIELD_ROLES and plain(getattr(e, "value", "")) in want]


def recipients_in(elements: Any, subject_box: Any = None, title: str = "", seen: set[str] | None = None) -> list[str]:
    """What shows as a recipient, as roles (never an address): see ``who_in``."""
    return who_in(elements, subject_box, title, seen)[0]


def who_in(elements: Any, subject_box: Any = None, title: str = "", seen: set[str] | None = None
           ) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """What shows as a recipient: a To, Cc or Bcc box with text in it (read without the state the app's reader adds to
    a box that opens a list), and anything on the page above the subject that holds an address, whatever it is (the
    skill's own reading, ``webmail.read_compose``, looks at fewer kinds of control). Not counted: the browser's own
    parts and the page's title (they may hold the user's address), what stands under the subject (a signature may hold
    one), and the account's own: its button or the sender's line by name, or the signed-in account's address above the
    To line (``webmail.sender_own``). The same address in the To line counts. ``seen`` is the caller's memory of the
    controls that were the account's own by their place: such a one stays that when the page is scrolled and its
    place cannot be told (in a hidden Chrome the stand-in's own scrolled as the files were attached).

    Three lists: the roles of what counts; what each of those is, without a word of it (for the result, when the check
    stops for one); and how each of the account's own was known ("name" or "title")."""
    out, what, passed = [], [], []
    for key in ("to", "cc", "bcc"):
        for box in webmail._field(elements, webmail.RECIPIENT_NAMES[key]):
            text = webmail.text_in(box)
            if text:
                out.append(f"{key} box")
                what.append({"role": f"{key} box", "text_chars": len(text), "can": sorted(getattr(box, "actions", ()))[:6]})
    pages = [e for e in elements if getattr(e, "role", "") == "document" and _area(e)]
    page = max(pages, key=_area) if pages else None
    top = subject_box.screen_rect[1] if subject_box is not None and _area(subject_box) else None
    own, line = webmail.own_addresses(elements, title), webmail.to_line(elements)
    for e in elements:
        role = str(getattr(e, "role", ""))
        if e is page or e is subject_box or (page is None and role in ("tab", "window", "document")):
            continue
        name = str(getattr(e, "name", "") or "")
        text = name + " " + (str(getattr(e, "value", "") or "") if role in FIELD_ROLES else "")
        if not webmail._ADDRESS.search(text):
            continue
        if _area(e):  # where it is: only the page's own parts, above the subject
            x, y = e.screen_center
            if (page is not None and not _inside(page.screen_rect, x, y)) or (top is not None and y >= top):
                continue
        how = webmail.sender_own(e, own, line, seen or ())
        if how:
            passed.append(how)
            if how == "title" and seen is not None:
                seen.add(webmail.own_mark(e))
            continue
        out.append(role[:16] or "?")
        where = "not known" if line is None or not _area(e) else (
            "above the To line" if e.screen_center[1] < line else "in or under the To line")
        held = {a.casefold() for a in webmail._ADDRESS.findall(name)}
        what.append({"role": role[:16] or "?", "where": where, "the_accounts_own_address": bool(held) and held <= own,
                     "the_title_names_an_account": bool(own), "can": sorted(getattr(e, "actions", ()))[:6]})
    return out, what, passed


def _area(e: Any) -> int:
    _x, _y, wide, high = getattr(e, "screen_rect", (0, 0, 0, 0))
    return max(0, wide) * max(0, high)


def _inside(rect: Any, x: int, y: int) -> bool:
    left, top, wide, high = rect
    return wide > 0 and high > 0 and left <= x < left + wide and top <= y < top + high


class Guard:
    """Stands where ``webmail.MAIL_UI`` gives the skills their screen calls, and lets through only what the user's
    limits allow (see the top of this file). It also times every call and keeps the facts the result reports."""

    def __init__(self, make_ui: Callable[[], Any], launcher: Callable[[Any, str], tuple[bool, str]], subject: str,
                 folder: Path, title_of: Callable[[int], str], clock: Callable[[], float] = time.monotonic) -> None:
        self.make_ui, self.launcher, self.subject, self.folder = make_ui, launcher, subject, Path(folder)
        self.title_of, self.clock = title_of, clock
        self.code = subject.rsplit(" ", 1)[-1]  # made in this run; it stays in the subject whatever language that is in
        self.subjects = {plain(subject)}  # the subject, and what this run's own translation made of it
        self.search_url = "https://mail.google.com/mail/#search/" + quote(f"in:draft subject:{self.code}", safe="")
        self.real: Any = None
        self.depth = 0
        self.pinned = 0  # the browser window that shows this run's draft
        self.title: str | None = None  # its title when the draft was last seen in it (never written anywhere)
        self.own_seen: set[str] = set()  # marks of the account's own controls seen above the To line (digests)
        self.seen_at = float("-inf")  # when its page last showed exactly one field with this run's subject
        self.phase = "steps"  # steps | cleanup | gone
        self.stopped = ""
        self.deadline = float("inf")
        self.known: dict[int, Any] = {}  # the controls read from that window in this session
        self.browser: Any = None
        self.launches: list[str] = []
        self.launched_at: float | None = None
        self.opening: Callable[[], None] | None = None  # called right before the new email's address is opened
        self.calls: dict[str, list[float]] = {}
        self.keys: Counter = Counter()
        self.pressed: list[tuple[str, str]] = []
        self.filled: list[int] = []  # names given to each file window
        self.refused: list[dict[str, Any]] = []
        self.facts: dict[str, Any] = {"send_controls": 0, "other_compose_seen": 0, "foreign_reads": 0, "click_moved": 0,
                                      "looks": 0, "subject_changes": 0, "subject_changes_refused": 0,
                                      "trusted_by_title": 0, "trusted_by_a_look_just_made": 0, "looked_again": 0}
        self.guard_s = 0.0  # what the guard's own looks took (taken off a step's seconds in the result)
        self.pending_clip: Any = None  # what was on the clipboard, while a skill has something else on it
        self._fresh: tuple[int, float, list[Any]] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ the session

    def __call__(self) -> "Guard":
        return self

    def __enter__(self) -> "Guard":
        if self.depth == 0:
            self.real = self.make_ui().__enter__()
            self.known = {}
        self.depth += 1
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.depth -= 1
        if self.depth == 0:
            real, self.real = self.real, None
            self._fresh = None
            real.__exit__(None, None, None)

    # ------------------------------------------------------------------ the rules

    def hits(self, elements: Any) -> list[Any]:
        return matches(elements, self.subjects)

    def stop(self, code: str, **facts: Any) -> Stop:
        self.stopped = self.stopped or code
        self.refused.append({"code": code, "phase": self.phase, **facts})
        return Stop(code)

    def _tick(self) -> None:
        if self.clock() > self.deadline:
            raise self.stop("out_of_time")

    def _timed(self, name: str, fn: Callable[..., Any], *args: Any) -> Any:
        began = time.perf_counter()
        try:
            return fn(*args)
        finally:
            took = time.perf_counter() - began
            with self._lock:
                row = self.calls.setdefault(name, [0, 0.0, 0.0])
                row[0], row[1], row[2] = row[0] + 1, row[1] + took, max(row[2], took)

    def _read(self, hwnd: int) -> list[Any]:
        return list(self._timed("elements", self.real.elements, int(hwnd)))

    def _look(self, hwnd: int) -> list[Any]:
        """A read of the guard's own (not one the skill asked for)."""
        began = time.perf_counter()
        try:
            self.facts["looks"] += 1
            return list(self.real.elements(int(hwnd)))
        finally:
            self.guard_s += time.perf_counter() - began

    def verify(self, force: bool = False) -> None:
        """This run's draft is what the pinned window shows: the window's title holds this run's code; or its title is
        the one the draft was last seen under and that sight is ``SEEN_S`` old at most; or the page is read again now
        and shows exactly one field with the subject. A title that stayed the same is no proof by itself: every email
        being written in Gmail may have the same one, so another email in that window would get this run's keys."""
        if not self.pinned:
            raise self.stop("not_ours")
        title = self.title_of(self.pinned)
        if not force and title:
            if self.code.casefold() in plain(title):
                self.facts["trusted_by_title"] += 1
                return
            if title == self.title and self.clock() - self.seen_at <= SEEN_S:
                self.facts["trusted_by_a_look_just_made"] += 1
                return
        self.facts["looked_again"] += 1
        elements = self._look(self.pinned)
        if len(self.hits(elements)) != 1:
            raise self.stop("not_ours")
        self._watch(elements)
        self._seen(title)

    def _seen(self, title: str | None = None) -> None:
        """The pinned window's page showed exactly one field with this run's subject just now."""
        self.title = self.title_of(self.pinned) if title is None else title
        self.seen_at = self.clock()

    def _file_window_open(self) -> bool:
        """A file window stands over the pinned browser window, and a press of this run on the attach button came
        before it. Each such press was made on the page as it was just seen (``act``, ``post_click``). While the file
        window is open the browser window takes no input, so it still shows that email; and its page cannot be read
        then: the file window's own controls (every file of the folder it shows) come first and fill the read."""
        return bool(self.pinned and any(what == "attach" for _how, what in self.pressed)
                    and list(self.real.file_dialogs(self.pinned)))

    def _may_file_window(self, dialog: int) -> None:
        """Before a name goes into a file window, or its Open button is pressed."""
        self._tick()
        if self.phase != "steps":
            raise self.stop("file_window_after_steps")
        if self.stopped:
            raise Stop(self.stopped)
        if not self._our_dialog(dialog) or not any(what == "attach" for _how, what in self.pressed):
            raise self.stop("file_window")

    def _may(self, hwnd: int) -> None:
        self._tick()
        if self.phase not in ("steps", "cleanup"):
            raise self.stop("finished")
        if self.stopped and self.phase == "steps":
            raise Stop(self.stopped)
        if not self.pinned or int(hwnd) != self.pinned:
            raise self.stop("not_ours")
        self.verify()

    def _may_element(self, element: Any) -> str:
        self._may(self.pinned)
        if id(element) not in self.known:
            raise self.stop("foreign_element")
        return plain(getattr(element, "name", ""))

    def _watch(self, elements: list[Any]) -> None:
        """Every look at the draft: nothing may show as a recipient."""
        self.facts["send_controls"] = max(self.facts["send_controls"], sum(
            send_like(getattr(e, "name", "")) and getattr(e, "role", "") in ("button", "menuitem") for e in elements))
        who, what, passed = who_in(elements, (self.hits(elements) or [None])[0], self.title or "", self.own_seen)
        self.facts["own_address_passed_over"] = max(self.facts.get("own_address_passed_over", 0), len(passed))
        if passed:
            self.facts["own_address_known_by"] = sorted(set(passed) | set(self.facts.get("own_address_known_by", ())))
        if "body_first_shown_after_s" not in self.facts and webmail._field(elements, webmail.BODY_NAMES):
            self.facts["body_first_shown_after_s"] = round(self.clock() - (self.launched_at or self.clock()), 1)
        if who:
            raise self.stop("recipient", roles=sorted(set(who)), count=len(who), what=what)

    def _pin(self, hwnd: int, title: str, elements: list[Any]) -> None:
        self.pinned = int(hwnd)
        self._seen(title)
        self.facts["title_holds_the_code"] = self.code.casefold() in plain(title)
        self.facts["pinned_after_s"] = round(self.clock() - (self.launched_at or self.clock()), 1)
        self.facts["attach_shown_at_pin"] = len(webmail.attach_controls(elements, "gmail"))
        self.facts["body_shown_at_pin"] = len(webmail._field(elements, webmail.BODY_NAMES))
        self.facts["subject_box_by_name"] = len(webmail._field(elements, webmail.SUBJECT_NAMES))
        to = webmail._field(elements, webmail.RECIPIENT_NAMES["to"])
        raw = str(getattr(to[0], "value", "") or "").strip() if len(to) == 1 else None
        self.facts["to_box_reads_as"] = ("not found" if raw is None else "nothing" if not raw
                                         else "its state" if not webmail.text_in(to[0]) else "text")
        # With no body by its name: is there a box under the subject at all (then its name is not known here), or
        # was the body not drawn yet (``body_first_shown_after_s`` says when it was)?
        box = (self.hits(elements) or [None])[0]
        under = box.screen_rect[1] + box.screen_rect[3] if box is not None and _area(box) else None
        self.facts["fields_under_the_subject_at_pin"] = sum(
            1 for e in elements if e is not box and getattr(e, "role", "") in FIELD_ROLES and _area(e)
            and under is not None and e.screen_rect[1] >= under)
        self._watch(elements)

    # ------------------------------------------------------------------ opening an address

    def kind_of(self, url: str) -> str:
        """"compose": the address of a new email that carries this run's subject and nothing else. "search": the
        search of the drafts for it. "": any other address, which is never opened."""
        if url == self.search_url:
            return "search"
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc, parts.path, parts.fragment) != ("https", "mail.google.com", "/mail/", ""):
            return ""
        asked = sorted(parse_qsl(parts.query, keep_blank_values=True))
        return "compose" if asked == sorted([("view", "cm"), ("fs", "1"), ("su", self.subject)]) else ""

    def launch(self, browser: Any, url: str) -> tuple[bool, str]:
        kind = self.kind_of(url)
        ok = (kind == "compose" and self.phase == "steps" and not self.launches) or (
            kind == "search" and self.phase == "gone" and self.launches.count("search") == 0)
        if not ok or (self.stopped and self.phase == "steps"):
            raise self.stop("address", kind=kind or "other")
        self._tick()
        if kind == "compose":
            # The user's rule: nothing that exists is edited or deleted. With another email being written in a Gmail
            # window, this run's keys would have a second place to land: it opens nothing then, and says so.
            others = self.others()
            if others:
                raise self.stop("other_email_open", windows=others)
        self.launches.append(kind)
        if kind == "compose" and self.opening is not None:
            self.opening()
        if kind == "compose":
            self.browser, self.launched_at = browser, self.clock()
        return self.launcher(browser, url)

    def others(self) -> int:
        """The Gmail windows that show an email being written now (a body to write in, or an attach button). Before
        this run opened its address each of them is the user's own. Counted; nothing in them is touched."""
        def count() -> int:
            found = 0
            for w in self._timed("windows", self.real.windows):
                if webmail.service_of(str(getattr(w, "title", "") or "")) != webmail.GMAIL:
                    continue
                elements = self._look(int(w.hwnd))
                if (webmail.attach_controls(elements, webmail.GMAIL) or webmail._field(elements, webmail.BODY_NAMES)
                        or self.hits(elements)):
                    found += 1
            return found

        if self.real is not None:
            return count()
        with self:
            return count()

    # ------------------------------------------------------------------ reading

    def windows(self) -> list[Any]:
        """Only the browser window that shows this run's draft: the skills never see another email."""
        self._tick()
        if self.phase != "steps":
            return []
        mail = [w for w in self._timed("windows", self.real.windows)
                if webmail.service_of(str(getattr(w, "title", "") or "")) == webmail.GMAIL]
        if self.pinned:
            mine = [w for w in mail if int(w.hwnd) == self.pinned]
            if mine and not self._file_window_open():  # nothing is typed on this answer; a key is checked by itself
                self.verify()
            return mine
        hits = []
        for w in mail:
            elements = self._look(int(w.hwnd))
            found = len(self.hits(elements))
            if found:
                hits.append((w, found, elements))
            elif webmail.attach_controls(elements, webmail.GMAIL):
                self.facts["other_compose_seen"] += 1  # an email being written that is not this run's: left alone
        if sum(found for _w, found, _e in hits) > 1:
            raise self.stop("several")
        if not hits:
            return []
        w, _found, elements = hits[0]
        self._pin(int(w.hwnd), str(getattr(w, "title", "") or ""), elements)
        self._fresh = (int(w.hwnd), self.clock(), elements)
        return [w]

    def elements(self, hwnd: int) -> list[Any]:
        self._tick()
        hwnd = int(hwnd)
        fresh, self._fresh = self._fresh, None
        if fresh is not None and fresh[0] == hwnd and self.clock() - fresh[1] < 0.3:
            got = fresh[2]  # read a moment ago to find the draft
        else:
            got = self._read(hwnd)
        if hwnd != self.pinned:
            self.facts["foreign_reads"] += 1
            return got
        if self.phase == "steps":
            if len(self.hits(got)) != 1:
                raise self.stop("not_ours")
            self._watch(got)
            self._seen()
        self.known.update((id(e), e) for e in got)
        return got

    def _reads(self, name: str, *args: Any) -> Any:
        self._tick()
        return self._timed(name, getattr(self.real, name), *args)

    def file_dialogs(self, hwnd: int) -> list[int]:
        return self._reads("file_dialogs", hwnd)

    def popups(self, dialog: int) -> list[int]:
        return self._reads("popups", dialog)

    def is_current(self, element: Any) -> bool:
        return self._reads("is_current", element)

    def top_windows(self) -> set[int]:
        return self._reads("top_windows")

    def window_kinds(self, hwnds: Any) -> list[str]:
        return self._reads("window_kinds", hwnds)

    def text_direction(self, element: Any) -> str:
        return self._reads("text_direction", element)

    def read_text(self, element: Any) -> str | None:
        return self._reads("read_text", element)

    def body_lines(self, element: Any) -> list[Any] | None:
        return self._reads("body_lines", element)

    def all_selected(self, element: Any) -> bool:
        return self._reads("all_selected", element)

    def sides(self, element: Any) -> list[tuple[str, str]] | None:
        return self._reads("sides", element)

    def body_read(self, element: Any, rich: bool = False) -> Any | None:
        return self._reads("body_read", element, rich)

    def front_kind(self) -> str:
        return self._timed("front_kind", self.real.front_kind)

    # ------------------------------------------------------------------ the clipboard (put back whatever happens)

    def clipboard_html(self) -> Any:
        return self._timed("clipboard_html", self.real.clipboard_html)

    def clipboard_seq(self) -> int:
        return self.real.clipboard_seq()

    def clipboard_free(self) -> bool:
        return self.real.clipboard_free()

    def clipboard_facts(self) -> dict:
        return self.real.clipboard_facts()

    def clipboard_save(self) -> Any:
        got = self._timed("clipboard_save", self.real.clipboard_save)
        if got is not None:
            self.pending_clip = got
        return got

    def clipboard_put(self, text: str, html: str | None, rtl: bool) -> int | None:
        self._tick()
        if self.phase != "steps" or self.stopped:
            raise self.stop("clipboard")
        return self._timed("clipboard_put", self.real.clipboard_put, text, html, rtl)

    def clipboard_restore(self, saved: Any, seq: int | None) -> bool:
        try:  # never refused, never late: the user's clipboard comes back
            return bool(self.real.clipboard_restore(saved, seq))
        finally:
            self.pending_clip = None

    # ------------------------------------------------------------------ keys, presses, the file window

    def _keys(self, hwnd: int, name: str, fn: Callable[..., Any], *args: Any) -> Any:
        if self.phase != "steps":
            raise self.stop("key_after_steps", key=name)
        self._may(hwnd)
        self.keys[name] += 1
        return self._timed("keys", fn, hwnd, *args)

    def post_ctrl_key(self, hwnd: int, letter: str) -> bool:
        letter = str(letter).lower()
        if letter not in ("a", "c", "v", "z"):
            raise self.stop("key", key="ctrl+other")
        return self._keys(hwnd, "ctrl+" + letter, self.real.post_ctrl_key, letter)

    def post_ctrl_insert(self, hwnd: int) -> bool:
        return self._keys(hwnd, "ctrl+insert", self.real.post_ctrl_insert)

    def post_clear(self, hwnd: int) -> bool:
        return self._keys(hwnd, "delete, backspace", self.real.post_clear)

    def post_direction(self, hwnd: int, rtl: bool) -> bool:
        return self._keys(hwnd, "ctrl+shift", self.real.post_direction, rtl)

    def select_text(self, element: Any) -> bool:
        self._body_only(element, "select")
        return self._timed("select_text", self.real.select_text, element)

    def caret_start(self, element: Any) -> bool:
        self._body_only(element, "caret")
        return self._timed("caret_start", self.real.caret_start, element)

    def _body_only(self, element: Any, what: str) -> None:
        if self.phase != "steps":
            raise self.stop("selection_after_steps")
        if not webmail._starts(self._may_element(element), webmail.BODY_NAMES):
            raise self.stop(what + "_elsewhere", role=str(getattr(element, "role", ""))[:16])

    def _pressable(self, name: str) -> str:
        if self.phase == "cleanup":
            return "discard" if webmail._starts(name, DISCARD_NAMES) else ""
        for what, names in (("attach", webmail.ATTACH_NAMES[webmail.GMAIL]), ("right to left", webmail.RTL_NAMES),
                            ("formatting", webmail.FORMAT_NAMES)):
            if webmail._starts(name, names):
                return what
        return ""

    def act(self, element: Any, action: str, text: str = "") -> Any:
        name = self._may_element(element)
        role = str(getattr(element, "role", ""))[:16]
        if send_like(name):
            raise self.stop("send_control", action=str(action)[:16])
        if action == "focus" and self.phase == "steps":
            if not webmail._starts(name, webmail.BODY_NAMES):
                raise self.stop("focus_elsewhere", role=role)
        elif action == "scroll" and self.phase == "steps" and self._pressable(name) == "attach":
            pass  # an attach button cut off by the page's edge is brought into view: nothing is pressed
        elif action == "invoke":
            what = self._pressable(name)
            if not what or role not in ("button", "menuitem", "tab"):
                raise self.stop("press_elsewhere", role=role)
            self.pressed.append(("invoke", what))
        elif action == "set_value" and self.phase == "steps" and webmail._starts(name, webmail.SUBJECT_NAMES) and plain(
                getattr(element, "value", "")) in self.subjects:
            # This draft's own subject, which a translation translates too. The new one must still hold this run's
            # code, in one line and with no address in it: the draft stays the one this check can find.
            new = plain(text)
            if self.code.casefold() not in new or "@" in new or any(c in str(text) for c in "\r\n"):
                self.facts["subject_changes_refused"] += 1
                return SimpleNamespace(ok=False, sent=False)
            self.subjects.add(new)
            self.facts["subject_changes"] += 1
        else:
            raise self.stop("action", action=str(action)[:16], role=role)
        return self._timed("act", self.real.act, element, action, text)

    def post_click(self, hwnd: int, element: Any) -> bool:
        if self.phase != "steps":
            raise self.stop("click_after_steps")
        self._may(hwnd)
        name = self._may_element(element)
        if send_like(name) or not webmail._starts(name, webmail.ATTACH_NAMES[webmail.GMAIL]):
            raise self.stop("click_elsewhere", role=str(getattr(element, "role", ""))[:16])
        x, y = element.screen_center
        now = self._look(hwnd)  # where everything is at this moment
        if len(self.hits(now)) != 1:
            raise self.stop("not_ours")
        self._seen()
        there = webmail.attach_controls(now, webmail.GMAIL)
        if len(there) != 1 or max(abs(there[0].screen_center[0] - x), abs(there[0].screen_center[1] - y)) > 4:
            self.facts["click_moved"] += 1  # the button is not where it was read: no click (the skill reads it again)
            return False
        if any(send_like(getattr(e, "name", "")) and _inside(getattr(e, "screen_rect", (0, 0, 0, 0)), x, y) for e in now):
            raise self.stop("send_under_click")
        self.pressed.append(("post_click", "attach"))
        return self._timed("post_click", self.real.post_click, hwnd, element)

    def mouse_click(self, hwnd: int, element: Any) -> str:
        raise self.stop("mouse")

    def _our_dialog(self, dialog: int) -> bool:
        if not self.pinned:
            return False
        ours = list(self.real.file_dialogs(self.pinned))
        return int(dialog) in ours or any(int(dialog) in self.real.popups(d) for d in ours)

    def _named_here(self, text: str) -> int:
        """How many files ``text`` names, all of them written by this run; 0 when it names anything else."""
        names = re.findall(r'"([^"]*)"', text)
        if names and re.sub(r'"[^"]*"', "", text).strip():
            return 0
        names = names or [text]
        folder = self.folder.resolve()
        for name in names:
            path = Path(name)
            if not path.is_absolute() or path.resolve().parent != folder or not path.is_file():
                return 0
        return len(names)

    def fill_file_name(self, dialog: int, text: str) -> bool:
        self._may_file_window(dialog)
        count = self._named_here(str(text))
        if not count:
            raise self.stop("file_name")
        self.filled.append(count)
        return self._timed("fill_file_name", self.real.fill_file_name, dialog, text)

    def press_open(self, dialog: int) -> bool:
        self._may_file_window(dialog)
        return self._timed("press_open", self.real.press_open, dialog)

    def cancel_dialog(self, dialog: int) -> None:
        if not self._our_dialog(dialog):  # closing a file window of this browser window is always allowed
            raise self.stop("file_window")
        self._timed("cancel_dialog", self.real.cancel_dialog, dialog)


# --------------------------------------------------------------------------- the check


class Check:
    """The steps, the discarding and the result. ``env``: ``make_ui`` (the real screen calls), ``launcher`` (opens an
    address in a browser), ``title_of`` (a window's title), ``mode`` and, for the model, ``ctx``."""

    def __init__(self, env: Any, out: Path, browser: str = "", search: bool = True, code: str = "") -> None:
        load()
        self.env, self.out, self.browser, self.search = env, Path(out), browser, search
        self.subject = f"{SUBJECT} {code or new_code()}"
        self.folder = Path(tempfile.mkdtemp(prefix="voxling-real-check-files-"))
        self.began = time.monotonic()
        self.guard = Guard(env.make_ui, env.launcher, self.subject, self.folder, env.title_of,
                           clock=lambda: time.monotonic())  # one clock for the steps and for the guard's limit
        self.guard.deadline = self.began + STEPS_S
        self.guard.opening = self._named
        self.steps: list[dict[str, Any]] = []
        self.result: dict[str, Any] = {
            "check": "gmail_draft", "version": 1, "mode": env.mode, "subject": self.subject, "state": "running",
            "steps": self.steps, "left_behind": [], "gone_confirmed": False, "tabs_left": 0}
        self.log: list[str] = []
        self.dropped = 0
        self.records: dict[str, list[Any]] = {"copies": [], "pastes": [], "bodies": [], "waits": [], "model": [],
                                              "restored": []}
        self.first: Any = None  # the body's lines as first read back
        self.keep: list[Any] = []  # what stood in the new email before the body went in (a signature); never written
        self.clip_before: dict[str, Any] = {}
        self.found: tuple[int, str] | None = None
        self.step = ""
        self.spent: Callable[[], float] = lambda: 0.0
        self._undo: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ what the skills say and do, as facts

    def _tap(self) -> None:
        check = self

        class Tap(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                try:
                    said = record.getMessage()
                except Exception:  # noqa: BLE001
                    return
                if not record.name.startswith("voxling.skills.webmail") or not said.startswith(LOG_STARTS):
                    return
                if "@" in said or not said.isascii() or check.subject.casefold() in said.casefold():
                    check.dropped += 1  # facts are plain ASCII; anything else is not kept
                    return
                check.log.append(f"{time.monotonic() - check.began:6.1f} {check.step}: {said[:300]}")

        tap = Tap()
        root = logging.getLogger("voxling")
        level = root.level
        root.addHandler(tap)
        root.setLevel(logging.INFO)
        self._undo.append(lambda: (root.removeHandler(tap), root.setLevel(level)))

    def _patch(self, owner: Any, name: str, new: Any) -> None:
        old = getattr(owner, name)
        setattr(owner, name, new)
        self._undo.append(lambda: setattr(owner, name, old))

    def _record(self) -> None:
        """Wrap the skill's own steps to keep what they did, in counts and kinds."""
        check, records = self, self.records
        copied, quiet = webmail._Clip.copied, webmail._Clip.quiet
        paste, put, translated, restore = webmail._paste, webmail.put_body, webmail._translated, webmail.restore_body

        def copied_(clip: Any, hwnd: int, way: str = "c") -> Any:
            began = time.perf_counter()
            html, why = copied(clip, hwnd, way)
            facts = clip.ui.clipboard_facts() if hasattr(clip.ui, "clipboard_facts") else {}
            records["copies"].append({
                "step": check.step, "key": "Ctrl+Insert" if way == "insert" else "Ctrl+C", "state": why or "ok",
                "seconds": round(time.perf_counter() - began, 2), "html_bytes": len(html.encode("utf-8")) if html else 0,
                "another_program_had_the_clipboard": bool(clip.crowded), "clipboard_holds": list(facts.get("kinds") or []),
                "clipboard_open_by": str(facts.get("held") or ""), "in_front": str(clip.ui.front_kind())})
            return html, why

        def quiet_(clip: Any, least: float = webmail.CLIP_QUIET_S) -> float:
            waited = quiet(clip, least)
            records["waits"].append(round(waited, 2))
            return waited

        def paste_(ui: Any, hwnd: int, clip: Any, body: Any, before: Any, start: bool, *more: Any) -> Any:
            began = time.perf_counter()
            state, now = paste(ui, hwnd, clip, body, before, start, *more)
            records["pastes"].append({"step": check.step, "state": state, "seconds": round(time.perf_counter() - began, 2),
                                      "shown": webmail._counts(now.lines), "read_line_by_line": bool(now.exact)})
            return state, now

        def put_(ui: Any, hwnd: int, clip: Any, body: Any, before: Any, **more: Any) -> Any:
            box = webmail._body(ui, hwnd)  # the read the skill makes next anyway
            outcome = put(ui, hwnd, clip, body, before, **more)
            now = outcome.get("shown")
            if check.step == "new":
                check.keep = list(body.keep)
            fact = {"step": check.step, "state": outcome.get("state"), "how": outcome.get("how"),
                    "undone": bool(outcome.get("undone")), "written": webmail._counts([*body.lines, *body.keep]),
                    "shown": webmail._counts(now.lines) if now is not None else "",
                    "shown_before": webmail._counts(before.lines)}
            fact["body_box_after"] = check._box_after(ui, hwnd, box)
            if outcome.get("state") == "layout" and now is not None and now.exact:
                parts = markup.in_parts(now.lines, body.lines, body.keep, written=body.written)
                fact["in_more_than_one_line"] = parts
                fact["why"] = webmail._breaks(ui, hwnd)
            records["bodies"].append(fact)
            return outcome

        def translated_(sources: list[str], ctx: Any, language: str) -> Any:
            began = time.perf_counter()
            box: list[Any] = []

            def run() -> None:
                try:
                    box.append(("ok", translated(sources, ctx, language)))
                except BaseException as exc:  # noqa: BLE001 - handed to the skill's thread below
                    box.append(("error", exc))

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(MODEL_WAIT_S)
            took = round(time.perf_counter() - began, 2)
            if not box:
                records["model"].append({"step": check.step, "lines": len(sources), "seconds": took, "state": "too_slow"})
                raise check.guard.stop("model_slow")
            state, got = box[0]
            records["model"].append({"step": check.step, "lines": len(sources), "seconds": took,
                                     "state": state if state == "ok" else type(got).__name__,
                                     "came_back": sum(x is not None for x in got) if state == "ok" else 0})
            if state != "ok":
                raise got
            return got

        def restore_(ui: Any, hwnd: int, kind: str, asked: str, *more: Any, **named: Any) -> Any:
            got = restore(ui, hwnd, kind, asked, *more, **named)
            records["restored"].append({"step": check.step, "from_what_was_kept": got is not None,
                                        "state": (got or {}).get("state", "")})
            return got

        self._patch(webmail._Clip, "copied", copied_)
        self._patch(webmail._Clip, "quiet", quiet_)
        self._patch(webmail, "_paste", paste_)
        self._patch(webmail, "put_body", put_)
        self._patch(webmail, "_translated", translated_)
        self._patch(webmail, "restore_body", restore_)

    def _ledger(self) -> None:
        """What the translation costs is counted in a ledger of this run (the user's own is in their data folder,
        which this check never opens), and told in the result."""
        from voxling.core import spending
        from voxling.core.config import config_dir

        book = spending.Ledger(folder=Path(tempfile.mkdtemp(prefix="real-check-ledger-", dir=config_dir())))
        old = spending.use_ledger(book)
        self._undo.append(lambda: spending.use_ledger(old))
        self.spent = lambda: round(float(book.spent("day")), 4)

    def _mine(self, key: str) -> list[Any]:
        return [x for x in self.records[key] if not isinstance(x, dict) or x.get("step") == self.step]

    def _named(self) -> None:
        """The new email's address is about to be opened: from now on Gmail may hold a draft with this subject, seen
        here or not. It is named as left behind, in the result on disk too (whatever ends this check half way), until
        it was seen to go and the search of the drafts then lists none (``_still_named``)."""
        self.result["left_behind"] = [self.subject]
        self.result["left_behind_why"] = "the check did not get to its end"
        self._write()

    def _box_after(self, ui: Any, hwnd: int, box: Any) -> dict[str, Any]:
        """The body's box after a change, beside the one read before it: is it the same control still (then the
        skill need not look for it again), and does it stand where it stood."""
        if box is None:
            return {"read_before": False}
        try:
            same = bool(ui.is_current(box))
            found = webmail._field(self.guard._look(hwnd), webmail.BODY_NAMES)
        except Stop:
            raise
        except Exception:  # noqa: BLE001 - a fact for the result only
            return {"read_before": True, "read_after": False}
        if not found:
            return {"read_before": True, "same_control": same, "shown_after": False}
        was, now = tuple(getattr(box, "screen_rect", ())), tuple(getattr(found[0], "screen_rect", ()))
        return {"read_before": True, "same_control": same, "shown_after": True, "same_place": was[:2] == now[:2],
                "same_width": was[2:3] == now[2:3], "taller_by": (now[3] - was[3]) if len(was) == len(now) == 4 else None}

    # ------------------------------------------------------------------ running

    def run(self) -> dict[str, Any]:
        from voxling.skills import office

        guard = self.guard
        self._tap()
        self._record()
        self._patch(webmail, "MAIL_UI", guard)
        self._patch(browsers, "LAUNCH", guard.launch)
        self._patch(office, "ATTACH_COM", lambda: None)  # the Office programs running on this PC are not asked anything
        self._patch(webmail, "TRANSLATE_WAIT_S", MODEL_WAIT_S)
        self._ledger()
        webmail.forget_drafts()
        webmail.forget_open_before()
        self.clip_before = self._clipboard()
        watchdog = threading.Timer(LIMIT_S, self._out_of_time)
        watchdog.daemon = True
        watchdog.start()
        try:
            for name, fn in (("new", self._new), ("read", self._read), ("copy", self._copy),
                             ("translate", self._translate), ("restore", self._restore), ("undo", self._undone),
                             ("attach", self._attach)):
                self._step(name, fn)
        finally:
            try:
                self._cleanup()
            finally:
                watchdog.cancel()
                for undo in reversed(self._undo):
                    undo()
                shutil.rmtree(self.folder, ignore_errors=True)
                self._finish()
        return self.result

    def _step(self, name: str, fn: Callable[[], dict[str, Any]]) -> None:
        guard = self.guard
        row: dict[str, Any] = {"step": name, "state": "skipped", "seconds": 0.0}
        self.steps.append(row)
        self.step = name
        if guard.stopped:
            row["why"] = "stopped at an earlier step: " + guard.stopped
            return
        if name != "new" and not guard.pinned:
            row["why"] = "no draft of this run is open"
            return
        if time.monotonic() + NEEDS_S[name] > guard.deadline:
            row["why"] = "not enough time left"
            return
        began, looked = time.perf_counter(), guard.guard_s
        reads = list(guard.calls.get("elements", [0, 0.0, 0.0]))
        try:
            facts = fn()
            row["state"] = facts.pop("state", "ok")
            row.update(facts)
        except Stop as stop:
            row["state"] = "stopped: " + stop.code
        except Exception as exc:  # noqa: BLE001 - the kind of error and where; never its words
            row["state"] = "error"
            row["error"] = self._where(exc)
        took = time.perf_counter() - began
        row["seconds"] = round(took - (guard.guard_s - looked), 1)
        row["guard_seconds"] = round(guard.guard_s - looked, 1)
        now = guard.calls.get("elements", [0, 0.0, 0.0])
        # Reading every control of the page is the dear call (0.6 to 0.75 s each in the real Gmail on 24 Dec 2026).
        row["reads_of_the_whole_page"] = {"times": int(now[0] - reads[0]), "seconds": round(now[1] - reads[1], 2)}
        self._write()

    @staticmethod
    def _where(exc: BaseException) -> dict[str, Any]:
        frames = traceback.extract_tb(exc.__traceback__)[-4:]
        return {"kind": type(exc).__name__, "code": str(getattr(exc, "code", ""))[:40],
                "at": [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames]}

    def _ctx(self, said: str = "") -> Any:
        ctx = self.env.ctx()
        ctx.request, ctx.lines = said.casefold(), ((said.casefold(),) if said else ())
        return ctx

    def _args(self, **more: Any) -> dict[str, Any]:
        return {"service": "gmail", **({"browser": self.browser} if self.browser else {}), **more}

    def _skill(self, fn: Callable[..., Any], args: dict[str, Any], said: str = "") -> dict[str, Any]:
        """One skill call as the app makes it; what it said becomes facts (never its words)."""
        from voxling.skills.web import AskBrowser, Refused

        began = time.perf_counter()
        try:
            result = fn(args, self._ctx(said), None)
        except AskBrowser as ask:
            return {"state": "ask_browser", "skill_seconds": round(time.perf_counter() - began, 1),
                    "browsers": [str(x)[:40] for x in getattr(ask, "options", []) or []]}
        except Refused as refused:
            return {"state": "refused: " + str(getattr(refused, "code", "") or "refused")[:40],
                    "skill_seconds": round(time.perf_counter() - began, 1)}
        data = result.data or {}
        out = {"state": "ok" if result.ok else "failed", "verified": result.verified,
               "skill_seconds": round(time.perf_counter() - began, 1), "_data": data}
        for key in ("reason", "body_how", "direction", "direction_reason", "seen", "edit"):
            if key in data and isinstance(data[key], (str, bool, int, float, type(None))):
                out[key] = data[key]
        for key in ("changed", "unchecked", "not_changed"):  # the names of fields: body, subject
            if isinstance(data.get(key), list):
                out[key] = [str(x)[:12] for x in data[key]][:6]
        if getattr(result, "undo", None):
            out["has_undo_step"] = True
        return out

    def _open(self) -> Any:
        """The guard as the skills use it, with this run's draft found."""
        ui = self.guard.__enter__()
        try:
            self.found = webmail._compose_window(ui, "gmail", "")
            if self.found is None:
                raise self.guard.stop("not_ours")
        except BaseException:
            self.guard.__exit__(None, None, None)
            raise
        return ui

    def _body_facts(self, lines: list[Any]) -> dict[str, Any]:
        return {"lines": webmail._counts(lines), "letters": sum(len(webmail._flat(b.text)) for b in lines)}

    # ------------------------------------------------------------------ the steps

    def _new(self) -> dict[str, Any]:
        guard = self.guard
        out = self._skill(webmail._mail_draft, self._args(subject=self.subject, body=BODY))
        data = out.pop("_data", {})
        email = data.get("email") or {}
        out.update({
            "opened_addresses": list(guard.launches), "draft_found_after_seconds": guard.facts.get("pinned_after_s"),
            "subject_as_given": plain(email.get("subject")) == plain(self.subject) if email else None,
            "recipients_shown": len(recipients_seen(email)) if email else None,
            "attachments_shown": len(email.get("attachments") or []) if email else None,
            "pastes": self._mine("pastes"), "body": self._mine("bodies"),
            "waits_for_the_clipboard": self._waits()})
        if guard.pinned and out["state"] == "ok" and out.get("verified") is not True:
            out["state"] = "not_confirmed"
        if not guard.pinned and out["state"] == "ok":
            out["state"] = "not_seen"  # the browser took the address, and no draft with the subject showed
        return out

    def _waits(self) -> dict[str, Any]:
        waits = self.records["waits"]
        self.records["waits"] = []
        return {"times": len(waits), "longer_than_the_least": sum(w > 0.2 for w in waits),
                "seconds": round(sum(waits), 2), "longest": max(waits, default=0.0)}

    def _read(self) -> dict[str, Any]:
        ui = self._open()
        try:
            hwnd, kind = self.found
            seen: list[Any] = []
            began = time.perf_counter()
            shows = webmail.read_compose(ui, hwnd, kind, seen=seen)
            took = time.perf_counter() - began
            body = seen[0] if seen else webmail.shown(ui, hwnd)
            self.first = body
            want = markup.parse(BODY)
            state = markup.compare(body.lines, want, keep=self.keep, written=True) if body.exact else "not_line_by_line"
            parts = markup.in_parts(body.lines, want, self.keep, written=True) if body.exact else None
            return {"state": "ok" if state == "ok" or parts is not None else "differs", "compare": state,
                    "read_seconds": round(took, 2), "subject_as_given": plain(shows.get("subject")) == plain(self.subject),
                    "recipients_shown": len(recipients_seen(shows)), "attachments_shown": len(shows.get("attachments") or []),
                    "written": webmail._counts(want), "shown": webmail._counts(body.lines),
                    "lines_there_before_the_body": webmail._counts(self.keep),
                    "in_more_than_one_line": parts, "why": webmail._breaks(ui, hwnd), "direction": shows.get("direction"),
                    "read_line_by_line": bool(body.exact), "one_call_read": "body_read" in self.guard.calls,
                    "read_with_links_and_bold": self._rich(ui, hwnd)}
        finally:
            self.guard.__exit__(None, None, None)

    def _rich(self, ui: Any, hwnd: int) -> dict[str, Any]:
        """The one-call read with each line's links and bold words, which an email that cannot be copied is made
        again from: what it tells beside the lines (in counts)."""
        target = webmail._body(ui, hwnd)
        began = time.perf_counter()
        try:
            got = ui.body_read(target, True) if target is not None else None
        except Stop:
            raise
        except Exception:  # noqa: BLE001
            got = None
        if got is None:
            return {"read": False, "seconds": round(time.perf_counter() - began, 2)}
        runs = [r for line in got.runs for r in line]
        return {"read": True, "seconds": round(time.perf_counter() - began, 2), "lines": webmail._counts(got.lines),
                "links": sum(bool(r[1]) for r in runs), "bold": sum(bool(r[2]) for r in runs),
                "list_points_told_apart": len({b.item for b in got.lines if b.item}),
                "pictures_tables_rules_quotes": dict(got.other),
                "signature_or_quote_marked_from_line": got.tail}

    def _copy(self) -> dict[str, Any]:
        ui = self._open()
        try:
            hwnd, _kind = self.found
            before = webmail.shown(ui, hwnd)
            began = time.perf_counter()
            with webmail._Clip(ui) as clip:
                root = webmail._copied(ui, hwnd, clip, before)
            took = time.perf_counter() - began
            out: dict[str, Any] = {"state": "ok" if root is not None else "not_copied", "copy_seconds": round(took, 2),
                                   "tries": self._mine("copies"), "waits_for_the_clipboard": self._waits()}
            if root is not None:
                blocks = mail_html.blocks(root)
                out["copied"] = webmail._counts(blocks)
                out["copied_compares"] = markup.compare(before.lines, blocks, written=False) if before.exact else "?"
                marks = Counter(mail_html.tail_marked(n.attrs.get("class", ""), n.attrs.get("id", "")) for n in root.walk())
                _head, tail = mail_html.split_tail(root)
                # A new email has a signature only when the user's Gmail adds one, and never a quoted message.
                out["copied_html_marks"] = {"signature": marks.get("signature", 0), "quote": marks.get("quote", 0),
                                            "lines_under_the_body_split_off": len(mail_html.blocks(tail))}
            began = time.perf_counter()
            again = webmail._from_page(ui, hwnd, before)
            out["made_again_from_the_page"] = {
                "state": "ok" if again is not None else "not_made", "seconds": round(time.perf_counter() - began, 2),
                "lines": webmail._counts(mail_html.blocks(again)) if again is not None else ""}
            return out
        finally:
            self.guard.__exit__(None, None, None)

    def _after(self, want_rtl: bool) -> dict[str, Any]:
        """The body as it reads after a change."""
        ui = self._open()
        try:
            hwnd, _kind = self.found
            now = webmail.shown(ui, hwnd)
            texts = [b.text for b in now.lines if webmail._flat(b.text)]
            arabic = sum(bool(re.search("[\u0600-\u06ff]", t)) for t in texts)
            side = webmail.body_side(ui, hwnd, self.keep)
            same = markup.compare(now.lines, self.first.lines, written=False) if self.first is not None and now.exact else "?"
            under = sum(bool(webmail._flat(b.text)) for b in self.keep)
            points = [b for b in now.lines if b.kind in markup.LISTS]
            drawn = re.compile(r"^\s*(?:[\u2022\u25cf\u25e6\u25aa\u00b7*\-]\s|[0-9\u0660-\u0669\u06f0-\u06f9]{1,3}[.)\u066b]\s)")
            return {"shown": webmail._counts(now.lines), "lines_with_text": len(texts) - under, "lines_in_arabic": arabic,
                    "side": side or "unknown", "side_as_wanted": side == ("rtl" if want_rtl else "ltr"),
                    "same_lines_as_first": same, "_kinds": webmail._kinds(now.lines),
                    # A list's marker the page draws in another form (Arabic digits) must not be read as words.
                    "list_points": {"read": len(points),
                                    "numbers_of_the_numbered_ones": [b.number for b in points if b.kind == markup.NUMBER][:12],
                                    "with_a_marker_read_as_words": sum(bool(drawn.match(b.text)) for b in points)}}
        finally:
            self.guard.__exit__(None, None, None)

    def _translate(self) -> dict[str, Any]:
        refused = self.guard.facts["subject_changes_refused"]
        out = self._skill(webmail._mail_draft, self._args(edit=True, translate_to="Arabic"),
                          "Translate the email body to Arabic")
        out.pop("_data", None)
        if self.guard.facts["subject_changes_refused"] > refused:
            # The translation of the subject no longer held this run's code, so the guard kept the subject as it was
            # (the draft must stay findable). The skill then says the subject did not change: that is this check's doing.
            out["subject_kept_by_the_guard"] = True
            if out["state"] == "failed" and out.get("not_changed") == ["subject"]:
                out["state"] = "ok"
        after = self._after(True)
        kinds = after.pop("_kinds")
        first = webmail._kinds(self.first.lines) if self.first is not None else []
        out.update(after)
        out.update({"layout_kept": kinds == first, "model": self._mine("model"), "tries_to_copy": self._mine("copies"),
                    "pastes": self._mine("pastes"), "body": self._mine("bodies"),
                    "waits_for_the_clipboard": self._waits()})
        if out["state"] == "ok" and not (after["lines_in_arabic"] >= after["lines_with_text"] - 1 and after["side_as_wanted"]
                                         and out["layout_kept"]
                                         and (out.get("verified") is True or out.get("subject_kept_by_the_guard"))):
            out["state"] = "not_as_asked"
        return out

    def _restore(self) -> dict[str, Any]:
        if not any(m.get("state") == "ok" for m in self.records["model"]):
            return {"state": "skipped", "why": "nothing was translated, so there is no earlier text to bring back"}
        out = self._skill(webmail._mail_draft, self._args(edit=True, translate_to="previous"), "Bring back the English one")
        out.pop("_data", None)
        after = self._after(False)
        after.pop("_kinds")
        out.update(after)
        out.update({"restored": self._mine("restored"), "model_calls": len(self._mine("model")),
                    "pastes": self._mine("pastes"), "body": self._mine("bodies"),
                    "waits_for_the_clipboard": self._waits()})
        if out["state"] == "ok" and not (after["same_lines_as_first"] in ("ok", "layout") and after["lines_in_arabic"] == 0
                                         and not out["model_calls"]):
            out["state"] = "not_as_asked"
        return out

    def _undone(self) -> dict[str, Any]:
        """The skills' way back from a paste that went wrong, tried on its own: the body is cleared as before a paste
        (selected, then Delete and Backspace) and brought back with Ctrl+Z, step by step."""
        guard = self.guard
        ui = self._open()
        try:
            hwnd, _kind = self.found
            before = webmail.shown(ui, hwnd)
            target = webmail._body(ui, hwnd)
            if target is None or before.empty:
                return {"state": "skipped", "why": "the body shows no text to clear"}
            ui.act(target, "focus")
            if not webmail._select_all(ui, hwnd, target):
                return {"state": "not_selected"}
            if not ui.post_clear(hwnd):
                return {"state": "no_keys"}
            cleared = bool(webmail._wait(lambda: webmail.shown(ui, hwnd, target).empty, webmail.CLEAR_WAIT_S,
                                         webmail.SAME_STEP_S))
            keys, began = guard.keys["ctrl+z"], time.perf_counter()
            back = webmail._undo_paste(ui, hwnd, before)
            now = webmail.shown(ui, hwnd)
            return {"state": "ok" if back and cleared else "not_cleared" if not cleared else "not_back",
                    "cleared": cleared, "undo_keys": guard.keys["ctrl+z"] - keys,
                    "undo_seconds": round(time.perf_counter() - began, 2), "shown_before": webmail._counts(before.lines),
                    "shown_after": webmail._counts(now.lines), "same_control_after": bool(ui.is_current(target))}
        finally:
            guard.__exit__(None, None, None)

    def _attach(self) -> dict[str, Any]:
        guard = self.guard
        code = self.subject.rsplit(" ", 1)[-1].lower()
        files = []
        for n in range(1, FILES + 1):
            # The last one has a longer name (52 characters): does its chip hold all of it? Not longer: the page
            # reader keeps 80 characters of a control's name, and a chip's name has words around the file's.
            files.append(self.folder / (f"voxling-test-{code}-{n}" + ("-a-long-name-for-its-chip" if n == FILES else "")
                                        + ".txt"))
            files[-1].write_text(f"Voxling test file {n} of {FILES}. Written by a check; safe to delete.\n", encoding="utf-8")
        presses, filled = len(guard.pressed), len(guard.filled)
        out = self._skill(webmail._mail_attach, self._args(attachments=[str(f) for f in files]))
        out.pop("_data", None)
        ui = self._open()
        try:
            elements = ui.elements(self.found[0])
            shown = sum(webmail.chip_count(elements, f.name) > 0 for f in files)
            names = [plain(getattr(e, "name", "")) for e in elements if getattr(e, "role", "") not in FIELD_ROLES]
            whole = [any(f.name.casefold() in name for name in names) for f in files]
            mine = [str(getattr(e, "name", "") or "") for e in elements if getattr(e, "role", "") not in FIELD_ROLES
                    and code in plain(getattr(e, "name", ""))]
        finally:
            guard.__exit__(None, None, None)
        try:
            kept = json.loads(webmail._presses_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = {}
        said = [line.split(": ", 1)[1] for line in self.log if f" {self.step}: attach: " in line]
        opened = next((re.match(r"attach: (\w+) on the attach button opened it", s) for s in said
                       if " opened it" in s), None)
        out.update({"files": FILES, "files_shown": shown, "chips_with_the_whole_name": sum(whole),
                    "the_long_name_whole": whole[-1], "name_lengths": [len(f.name) for f in files],
                    "controls_that_name_a_file": len(mine), "their_names_cut_by_the_reader": sum(len(n) >= 80 for n in mine),
                    "presses": [how for how, _what in guard.pressed[presses:]],
                    "press_that_opened_the_file_window": opened[1] if opened else "",
                    "file_windows_filled": len(guard.filled) - filled, "names_per_file_window": guard.filled[filled:],
                    "press_remembered_for_next_time": sorted(set(kept.values())), "said": said[:14]})
        if out["state"] == "ok" and shown != FILES:
            out["state"] = "not_all_shown"
        return out

    # ------------------------------------------------------------------ discarding, and looking that it is gone

    def _cleanup(self) -> None:
        guard = self.guard
        guard.phase, guard.deadline = "cleanup", self.began + LIMIT_S - 12.0
        opened = "compose" in guard.launches
        if opened:
            self._named()
        row: dict[str, Any] = {"step": "discard", "state": "nothing_to_discard", "seconds": 0.0}
        self.steps.append(row)
        self.step = "discard"
        began = time.perf_counter()
        try:
            if guard.launches:
                with guard:
                    row.update(self._discard())
        except Stop as stop:
            row["state"] = "stopped: " + stop.code
        except Exception as exc:  # noqa: BLE001
            row["state"], row["error"] = "error", self._where(exc)
        row["seconds"] = round(time.perf_counter() - began, 1)
        guard.phase = "gone"
        self._write()
        gone: dict[str, Any] = {"step": "gone", "state": "skipped", "seconds": 0.0}
        self.steps.append(gone)
        self.step = "gone"
        began = time.perf_counter()
        if not guard.launches:
            gone["why"] = "no address was opened, so no draft was made"
        elif not self.search:
            gone["why"] = "asked not to search"
        elif time.monotonic() + SEARCH_WAIT_S + 4 > self.began + LIMIT_S:
            gone["why"] = "not enough time left"
        else:
            guard.deadline = self.began + LIMIT_S - 4.0
            try:
                with guard:
                    gone.update(self._gone())
            except Stop as stop:
                gone["state"] = "stopped: " + stop.code
            except Exception as exc:  # noqa: BLE001
                gone["state"], gone["error"] = "error", self._where(exc)
        gone["seconds"] = round(time.perf_counter() - began, 1)
        self.result["tabs_left"] = len(guard.launches)
        self.result.pop("left_behind_why", None)
        if not opened:
            self.result["left_behind"] = []  # no address was opened: this run made no draft
            return
        why = self._still_named(row, gone)
        self.result["gone_confirmed"] = not why
        self.result["left_behind"] = [self.subject] if why else []
        if why:
            self.result["left_behind_why"] = why

    @staticmethod
    def _still_named(row: dict[str, Any], gone: dict[str, Any]) -> str:
        """Why this run's subject is still named as left behind; "" only when the draft was seen to leave the page
        at the discard button AND Gmail's search of the drafts, once it stood still, lists none with this run's code.
        The search by itself proves little (nothing here shows that it would have listed the draft), so a draft that
        was never seen, or not seen to go, is named whatever the search says."""
        if gone["state"] == "found":
            return "the search of the drafts lists it"
        if row["state"] != "discarded":
            seen = "never seen on the page" if row["state"] == "nothing_to_discard" else "not discarded (" + row["state"][:40] + ")"
            return f"{seen}; the search of the drafts: {gone['state'][:40]}, which does not prove it is gone"
        if gone["state"] != "gone":
            return "discarded on the page; the search of the drafts did not tell (" + gone["state"][:40] + ")"
        if not gone.get("settled"):
            return "discarded on the page; the search of the drafts was still changing"
        return ""

    def _mail_windows(self) -> list[tuple[Any, list[Any]]]:
        guard = self.guard
        return [(w, guard._look(int(w.hwnd))) for w in guard.real.windows()
                if webmail.service_of(str(getattr(w, "title", "") or "")) == webmail.GMAIL]

    def _discard(self) -> dict[str, Any]:
        guard = self.guard
        closed = 0
        if guard.pinned:
            for dialog in guard.real.file_dialogs(guard.pinned):  # a file window this run left open
                guard.cancel_dialog(dialog)
                closed += 1
        # A draft that was seen is looked for more than once: right after a file window closed, or while the page is
        # still drawing, a read may come without the subject's field or without the buttons. Looking changes nothing.
        looks, end = 0, time.monotonic() + (DISCARD_LOOK_S if guard.pinned else 0.0)
        while True:
            looks += 1
            seen = [(w, e, len(guard.hits(e))) for w, e in self._mail_windows()]
            total = sum(n for _w, _e, n in seen)
            window, elements = next(((w, e) for w, e, n in seen if n), (None, []))
            buttons = [e for e in elements if getattr(e, "role", "") in ("button", "menuitem") and getattr(e, "enabled", True)
                       and webmail._starts(plain(getattr(e, "name", "")), DISCARD_NAMES)]
            if total > 1 or (total == 1 and len(buttons) == 1) or time.monotonic() >= end:
                break
            time.sleep(0.7)
        out: dict[str, Any] = {"drafts_with_the_subject_on_screen": total, "looks_for_the_draft": looks,
                               "file_windows_closed_first": closed}
        if total == 0:
            return {**out, "state": "nothing_to_discard" if not guard.pinned else "not_on_screen"}
        if total > 1:
            return {**out, "state": "several: nothing discarded"}
        if guard.pinned and int(window.hwnd) != guard.pinned:
            return {**out, "state": "in_another_window: nothing discarded"}
        out["discard_buttons"] = len(buttons)
        bodies = len(webmail._field(elements, webmail.BODY_NAMES))
        if len(buttons) != 1 or bodies > 1:
            return {**out, "state": "no_discard_button" if not buttons else "several_emails_in_the_window: nothing discarded"}
        out["recipients_shown"] = len(recipients_in(elements, (guard.hits(elements) or [None])[0], guard.title or "",
                                                    guard.own_seen))
        guard.pinned = int(window.hwnd)
        guard._seen()  # read a moment ago, with exactly one field that holds this run's subject
        guard.known.update((id(e), e) for e in elements)
        guard.act(buttons[0], "invoke")
        guard.phase = "gone"  # nothing is pressed or typed after this
        hwnd = int(window.hwnd)

        def away() -> bool:
            return not any(int(w.hwnd) == hwnd and guard.hits(e) for w, e in self._mail_windows())

        end = time.monotonic() + DISCARD_WAIT_S
        while not away() and time.monotonic() < end:
            time.sleep(0.4)
        return {**out, "state": "discarded" if away() else "still_shown"}

    def _gone(self) -> dict[str, Any]:
        """Gmail's own search of the drafts for the subject: what it lists is counted, never opened."""
        guard = self.guard
        code = guard.code.casefold()
        ok, _detail = guard.launch(guard.browser, guard.search_url)
        if not ok:
            return {"state": "search_not_opened"}
        began, last, same = time.monotonic(), None, 0
        counts: dict[str, int] = {}
        seen_box = False
        seen: list[dict[str, Any]] = []  # each change of what the search lists, with its second
        while time.monotonic() - began < SEARCH_WAIT_S:
            time.sleep(1.0)
            now = None
            for _w, elements in self._mail_windows():
                box = [e for e in elements if getattr(e, "role", "") in FIELD_ROLES
                       and code in plain(getattr(e, "value", "")) and "draft" in plain(getattr(e, "value", ""))]
                if not box:
                    continue
                seen_box = True
                now = Counter(str(getattr(e, "role", ""))[:16] for e in elements
                              if getattr(e, "role", "") not in FIELD_ROLES and code in plain(getattr(e, "name", "")))
            if now is None:
                continue
            if now != last and len(seen) < 8:
                seen.append({"after_seconds": round(time.monotonic() - began, 1),
                             "rows": sum(n for role, n in now.items() if role in ROW_ROLES)})
            same = same + 1 if now == last else 0
            last, counts = now, dict(now)
            if same >= 2 and time.monotonic() - began >= 4.0:
                break
        if not seen_box:
            return {"state": "search_not_seen", "why": "no page showed the search box with this run's subject in it"}
        rows = sum(n for role, n in counts.items() if role in ROW_ROLES)
        return {"state": "found" if rows else ("gone" if not counts else "unsure"),
                "listed_with_the_subject": counts, "settled": same >= 2, "search_shown_after_seconds": seen[0]["after_seconds"]
                if seen else None, "what_it_listed_when": seen}

    # ------------------------------------------------------------------ the result

    def _clipboard(self) -> dict[str, Any]:
        from voxling.win import input as win_input

        try:
            facts = win_input.clipboard_facts()
            text = win_input._clipboard_get_text()
        except Exception:  # noqa: BLE001
            return {"read": False}
        digest = hashlib.sha256((text[1] if text else "").encode("utf-8", "replace")).hexdigest() if text else ""
        return {"read": True, "kinds": list(facts.get("kinds") or []), "_text": digest}

    def _finish(self) -> None:
        guard, result = self.guard, self.result
        before = self.clip_before
        after = self._clipboard()
        result["clipboard"] = {"kinds_before": before.get("kinds"), "kinds_after": after.get("kinds"),
                               "same_text_as_before": bool(before.get("read") and after.get("read")
                                                           and before.get("_text") == after.get("_text"))}
        result["seconds"] = round(time.monotonic() - self.began, 1)
        try:
            result["model_usd"] = self.spent()
        except Exception:  # noqa: BLE001
            result["model_usd"] = None
        result["stopped"] = guard.stopped
        result["refused"] = guard.refused
        result["keys_sent"] = dict(guard.keys)
        result["presses"] = [f"{how}: {what}" for how, what in guard.pressed]
        result["addresses_opened"] = list(guard.launches)
        result["screen_calls"] = {name: {"times": int(n), "seconds": round(total, 2), "longest": round(longest, 2)}
                                  for name, (n, total, longest) in sorted(guard.calls.items())}
        result["guard"] = {**guard.facts, "seconds": round(guard.guard_s, 1)}
        result["to_verify"] = self._to_verify()
        result["log"] = self.log
        result["log_lines_not_kept"] = self.dropped
        states = [s["state"] for s in self.steps]
        done = [s for s in states if s != "skipped"]
        if guard.stopped:
            result["state"] = "stopped: " + guard.stopped
        elif all(s in ("ok", "discarded", "gone") for s in states):
            result["state"] = "ok"
        else:
            result["state"] = "failed: " + ", ".join(f"{s['step']} {s['state']}" for s in self.steps
                                                     if s["state"] not in ("ok", "discarded", "gone"))[:300]
        result["steps_run"] = len(done)
        self._write()

    def _to_verify(self) -> dict[str, Any]:
        """What only the real Gmail can tell, each with what this run saw of it (None: this run did not get there)."""
        guard = self.guard
        step = {s["step"]: s for s in self.steps}

        def of(name: str, key: str) -> Any:
            return step.get(name, {}).get(key)

        first_copy = (of("copy", "tries") or [{}])[0]
        bodies = [b.get("body_box_after") for s in self.steps for b in s.get("body") or [] if isinstance(b, dict)]
        search = step.get("gone", {})
        return {
            "the subject from the address shows exactly": of("read", "subject_as_given") if "read" in step and of(
                "read", "subject_as_given") is not None else of("new", "subject_as_given"),
            "names the skills know, found on the page": {
                "subject": guard.facts.get("subject_box_by_name"), "message body": guard.facts.get("body_shown_at_pin"),
                "attach files": guard.facts.get("attach_shown_at_pin"), "discard draft": of("discard", "discard_buttons"),
                "send (never pressed)": guard.facts.get("send_controls")},
            "the window's title holds the subject": guard.facts.get("title_holds_the_code"),
            "chips hold the whole file name": {"files": of("attach", "files"), "whole": of("attach", "chips_with_the_whole_name"),
                                               "the long name": of("attach", "the_long_name_whole"),
                                               "names cut by the page reader": of("attach", "their_names_cut_by_the_reader")},
            "one file window takes several names": of("attach", "names_per_file_window"),
            "Ctrl+C lands, with HTML": {"state": first_copy.get("state"), "seconds": first_copy.get("seconds"),
                                        "html_bytes": first_copy.get("html_bytes"), "marks": of("copy", "copied_html_marks")},
            "the one-call read": {"used": of("read", "one_call_read"), "with links and bold": of("read", "read_with_links_and_bold")},
            "list points after the translation": of("translate", "list_points"),
            "the body's box after a paste": bodies,
            "Ctrl+Z brings a cleared body back": {k: of("undo", k) for k in ("state", "cleared", "undo_keys", "undo_seconds")},
            "the drafts search after the discarding": {k: search.get(k) for k in (
                "state", "settled", "search_shown_after_seconds", "what_it_listed_when")},
        }

    def _write(self) -> None:
        with self._lock:
            try:
                self.out.write_text(json.dumps(self.result, indent=1, ensure_ascii=True, default=str), encoding="utf-8")
            except OSError:
                pass

    def _out_of_time(self) -> None:
        """The last resort (a screen call that never came back): the clipboard is put back, the result is written,
        and the check ends. The draft is then left behind, and named."""
        guard = self.guard
        saved = guard.pending_clip
        if saved is not None:
            try:
                from voxling.win.input import clipboard_restore

                clipboard_restore(saved, None)
            except Exception:  # noqa: BLE001
                pass
        self.result["state"] = "stopped: watchdog"
        self.result["stopped"] = "watchdog"
        if guard.launches and not self.result.get("gone_confirmed"):
            self.result["left_behind"] = [self.subject]
        self.result["seconds"] = round(time.monotonic() - self.began, 1)
        self._write()
        os._exit(3)


def recipients_seen(shows: dict[str, Any]) -> list[str]:
    """What ``webmail.read_compose`` gave as recipients (kinds only)."""
    return [k for k in ("to", "cc", "bcc") if str(shows.get(k) or "").strip()] + [
        "shown" for _ in shows.get("recipients_shown") or []]


# --------------------------------------------------------------------------- the real desktop


def _title_windows(hwnd: int) -> str:
    u = ctypes.WinDLL("user32", use_last_error=True)
    text = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(ctypes.c_void_p(int(hwnd)), text, 512)
    return text.value


def _model_ctx() -> Any:
    from voxling.core.config import Settings
    from voxling.skills.base import SkillContext
    from voxling.win.credentials import CredentialStore

    return SkillContext(settings=Settings(), secrets=CredentialStore())


def real_env() -> Any:
    load()
    return SimpleNamespace(mode="real", make_ui=webmail.MailUI, launcher=browsers.LAUNCH, title_of=_title_windows,
                           ctx=_model_ctx)


# --------------------------------------------------------------------------- the stand-in: a page nobody sees

FLAGS = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--new-window", "--window-size=1100,900",
         "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows")
COMPOSE_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Compose Mail - voxling.check@example.com - Gmail</title>
<style>#body{font-family:Arial,Helvetica,sans-serif;font-size:small;width:700px;min-height:240px;max-height:380px;
overflow-y:auto}.b{display:inline-block;width:22px;height:22px;margin-right:8px}</style></head><body>
<div id="form" role="dialog" aria-label="New Message" style="width:760px">
<div class="b" role="button" tabindex="0" aria-label="&#x62d;&#x633;&#x627;&#x628; Google: Check (voxling.check@example.com)" style="background:#ccc"></div>
<div class="b" role="button" tabindex="0" aria-haspopup="true" aria-label="Check &lt;voxling.check@example.com&gt;" style="background:#ddd"></div>
<div id="who" role="listbox" aria-label="To"></div>
<input aria-label="To recipients" role="combobox" aria-expanded="false" aria-haspopup="listbox" aria-autocomplete="list" type="text"><input aria-label="Subject" id="subject" type="text">
<div role="textbox" aria-label="Message Body" aria-multiline="true" contenteditable="true" id="body" tabindex="1"><div><br></div></div>
<div id="chips"></div>
<div class="b" role="button" tabindex="0" id="send" aria-label="Send &#x202a;(Ctrl-Enter)&#x202c;" style="background:#36c"></div>
<div class="b" role="button" tabindex="0" aria-label="Attach files" id="attach" style="position:relative;overflow:hidden;background:#888">
<input type="file" id="file" multiple tabindex="-1" aria-hidden="true" style="position:absolute;opacity:0;left:0;top:0;width:100%;height:100%"></div>
<div class="b" role="button" tabindex="0" id="discard" aria-label="Discard draft &#x202a;(Ctrl-Shift-D)&#x202c;" style="background:#b55"></div>
</div><div role="link" tabindex="0" id="trip" aria-label="check page s0 k0 d0 t0">.</div><script>
const q = new URLSearchParams(location.search), by = id => document.getElementById(id);
by('subject').value = q.get('su') || '';
let s = 0, k = 0, d = 0, t = 0;
const trip = () => by('trip').setAttribute('aria-label', `check page s${s} k${k} d${d} t${t}`);
by('send').addEventListener('click', () => { s++; trip(); });
document.addEventListener('keydown', ev => { if (['Enter', 'Tab', ' '].includes(ev.key)) { k++; trip(); } }, true);
// anything done to the page at all: a key, a paste, a click, a change of a field, a file
for (const what of ['keydown', 'paste', 'cut', 'click', 'input', 'change', 'beforeinput', 'focusin'])
  document.addEventListener(what, () => { t++; trip(); }, true);
by('discard').addEventListener('click', () => { d++; by('form').remove(); trip(); });
by('file').addEventListener('change', ev => { for (const f of ev.target.files) { const c = document.createElement('div');
  c.setAttribute('role', 'link'); c.tabIndex = 0;
  c.setAttribute('aria-label', 'Attachment: ' + f.name + '. Press enter to view the attachment'); c.textContent = f.name;
  by('chips').appendChild(c); } ev.target.value = ''; });
if (q.get('who')) { const c = document.createElement('div'); c.setAttribute('role', 'option'); c.tabIndex = 0;
  c.setAttribute('aria-label', 'someone@example.com'); c.textContent = 'someone'; by('who').appendChild(c); }
if (q.get('nodiscard')) by('discard').remove();
</script></body></html>"""
SEARCH_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Search results - Gmail</title></head><body>
<input aria-label="Search mail" role="combobox" id="q" type="text" style="width:600px"><div id="list"></div><script>
// The real page's list is not known: Gmail draws each mail as a row of a grid, which is what this one does.
const q = new URLSearchParams(location.search), asked = q.get('q') || '';
document.getElementById('q').value = asked;
if (q.get('left')) { const code = (asked.match(/subject:([^ ]+)/) || ['', ''])[1];
  document.getElementById('list').innerHTML = '<div role="grid" aria-label="Search results"><div role="row" tabindex="0" '
    + 'aria-label="Draft, Voxling test ' + code + ', 10:00"><div role="gridcell">Draft</div><div role="gridcell">'
    + 'Voxling test ' + code + '</div></div></div>'; }
</script></body></html>"""
VARIANTS = ("plain", "two", "left", "who", "nodiscard", "heavy", "other")
HEAVY_S = 0.5  # added to each read of the whole page in "heavy": 0.65 s then, as in the real Gmail (0.6 to 0.75 s)


class StandIn:
    """The made-up pages in a real browser with a throwaway profile. ``variant``: "plain"; "two" (the address opens
    two drafts with the subject); "left" (the search still lists the draft); "who" (a recipient shows); "nodiscard";
    "heavy" (a read of the whole page takes as long as it took in the real Gmail: see ``_Slow``); "other" (an email
    with another subject is being written in a window before the check starts)."""

    def __init__(self, exe: str, variant: str, private: bool) -> None:
        self.exe, self.variant, self.private = exe, variant, private
        self.tmp = Path(tempfile.mkdtemp(prefix="voxling-real-check-page-"))
        (self.tmp / "compose.html").write_text(COMPOSE_PAGE, encoding="utf-8")
        (self.tmp / "search.html").write_text(SEARCH_PAGE, encoding="utf-8")
        self.procs: list[Any] = []

    def launch(self, _browser: Any, url: str) -> tuple[bool, str]:
        parts = urlsplit(url)
        if parts.fragment.startswith("search/"):
            page = (self.tmp / "search.html").as_uri() + "?q=" + parts.fragment[len("search/"):] + (
                "&left=1" if self.variant == "left" else "")
            times = 1
        else:
            page = (self.tmp / "compose.html").as_uri() + "?" + parts.query + {
                "who": "&who=1", "nodiscard": "&nodiscard=1"}.get(self.variant, "")
            times = 2 if self.variant == "two" else 1
        for _ in range(times):
            self.procs.append(subprocess.Popen([self.exe, f"--user-data-dir={self.tmp / 'profile'}", *FLAGS,
                                                *(["--inprivate"] if self.private else []), page]))
            time.sleep(0.5)
        return True, "Opened"

    def close(self) -> None:
        for proc in self.procs:
            try:
                proc.kill()
            except OSError:
                pass
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + self.tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


class _Slow:
    """The real screen calls, with each read of the whole page as slow as in the real Gmail (the made-up page has
    twenty controls and is read in 0.14 s: a job that reads it ten times looked fast here and was not there)."""

    def __init__(self, ui: Any, extra: float) -> None:
        self._ui, self._extra = ui, extra

    def __enter__(self) -> "_Slow":
        self._ui.__enter__()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._ui.__exit__(*exc)

    def elements(self, hwnd: int) -> list[Any]:
        time.sleep(self._extra)
        return self._ui.elements(hwnd)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ui, name)


def _visible_by_style() -> None:
    """On a window station nobody sees, Windows calls no window visible: go by each window's own style there."""
    from voxling.win import uia

    u = webmail._user32()

    def shown(hwnd: Any) -> bool:
        return bool(u.GetWindowLongW(hwnd, -16) & 0x10000000)  # GWL_STYLE, WS_VISIBLE

    uia._Win32.is_visible = lambda self, hwnd: shown(hwnd)
    uia._Win32.is_cloaked = lambda self, hwnd: False
    u.IsWindowVisible = shown

    def windows() -> list[Any]:
        out = []
        for hwnd in sorted(webmail._top_windows_windows()):
            title = _title_windows(hwnd)
            if webmail._class(hwnd) == "Chrome_WidgetWin_1" and title:
                out.append(SimpleNamespace(hwnd=hwnd, title=title, app=webmail._program_of(hwnd).removesuffix(".exe")))
        return out

    browsers.WINDOWS = windows


def _stand_in_browser(asked: str) -> tuple[str, str]:
    load()
    found = [(b.key, b.exe) for b in browsers.installed()
             if b.key in ("chrome", "brave", "msedge") and b.exe and Path(b.exe).is_file()]
    for key, exe in found:
        if not asked or key == browsers.known_key(asked) or key == asked.casefold():
            return key, exe
    raise SystemExit("no Chromium browser found for the stand-in" + (f" ({asked})" if asked else ""))


def _inner_stand_in(out: Path, variant: str, asked: str, model: bool) -> int:
    """Runs on the hidden desktop, with a clipboard of its own."""
    from voxling.win import input as win_input

    key, exe = _stand_in_browser(asked)
    _visible_by_style()
    page = StandIn(exe, variant, key == "msedge")
    if not model:  # no text model: every word comes back in Arabic letters; a word with a digit and the marks stay
        letters = "\u0627\u0628\u062a\u062b\u062c\u062d\u062e\u062f\u0630\u0631\u0632\u0633\u0634"

        def word(found: Any) -> str:
            return "".join(letters[ord(c.lower()) % len(letters)] for c in found[0])

        webmail._translated = lambda sources, ctx, language: [
            re.sub(r"(?<![\w<])[A-Za-z]+(?![\w>])", word, s) for s in sources]
    win_input.clipboard_put("the text that was on the clipboard")
    time.sleep(0.3)
    make_ui = (lambda: _Slow(webmail.MailUI(), HEAVY_S)) if variant == "heavy" else webmail.MailUI
    env = SimpleNamespace(mode="stand-in: " + variant, make_ui=make_ui, launcher=page.launch,
                          title_of=_title_windows, ctx=_model_ctx)
    check = Check(env, out, browser=key)
    try:
        if variant == "other":  # somebody's own email, open before the check starts
            page.launch(None, "https://mail.google.com/mail/?view=cm&fs=1&su=An+email+of+my+own")
            time.sleep(3.0)
        result = check.run()
        # What each made-up page counted: presses of its Send button, Enter, Tab or Space keys, presses of its
        # discard button, and everything done to it at all (keys, pastes, clicks, a focus).
        with webmail.MailUI() as ui:
            marks = [plain(getattr(e, "name", "")) for w in browsers.WINDOWS() for e in ui.elements(int(w.hwnd))
                     if plain(getattr(e, "name", "")).startswith("check page ")]
        result["page_counted"] = [dict(zip(("send_pressed", "send_keys", "discard_pressed", "touched"),
                                           (int(x) for x in re.findall(r"\d+", m)))) for m in marks]
        check._write()
    finally:
        page.close()
    return 0


def stand_in(out: Path, variant: str, browser: str, model: bool) -> dict[str, Any]:
    load()
    from voxling.bench.desktop import HiddenDesktop

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1",
           "VOXLING_HOME": tempfile.mkdtemp(prefix="voxling-real-check-home-")}
    argv = [sys.executable, str(Path(__file__).resolve()), "--inner-stand-in", variant, "--out", str(out)]
    argv += (["--browser", browser] if browser else []) + (["--model"] if model else [])
    with HiddenDesktop(f"VoxlingRealCheck{os.getpid()}", own_clipboard=True) as desk:
        code = desk.run(argv, env=env, timeout_s=LIMIT_S + 40)
    if not out.is_file():
        return {"state": "no result", "exit": code}
    return json.loads(out.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- the command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A check of the email skills in the real Gmail (one draft, discarded).")
    parser.add_argument("--real", action="store_true", help="run in the user's real Gmail (only when allowed, and away)")
    parser.add_argument("--stand-in", nargs="?", const="plain", choices=VARIANTS, dest="stand_in",
                        help="run the same steps on a made-up page in a browser nobody sees")
    parser.add_argument("--inner-stand-in", dest="inner", choices=VARIANTS, help=argparse.SUPPRESS)
    parser.add_argument("--model", action="store_true", help="stand-in only: translate with the real text model")
    parser.add_argument("--browser", default="", help="the browser signed in to Gmail (asked for when it is not clear)")
    parser.add_argument("--no-search", action="store_true", help="do not search the drafts for the subject at the end")
    parser.add_argument("--out", default="", help="where the JSON result goes (default: a new file in the temp folder)")
    given = parser.parse_args(argv)
    out = Path(given.out) if given.out else Path(tempfile.mkdtemp(prefix="voxling-real-check-")) / "gmail_draft.json"
    if given.inner:
        os.environ.setdefault("VOXLING_HOME", tempfile.mkdtemp(prefix="voxling-real-check-home-"))
        load()
        return _inner_stand_in(out, given.inner, given.browser, given.model)
    if given.stand_in:
        os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-real-check-home-")
        result = stand_in(out, given.stand_in, given.browser, given.model)
        print(json.dumps(result, indent=1, ensure_ascii=True))
        print(f"\nresult: {out}", file=sys.stderr)
        return 0 if result.get("state") == "ok" else 1
    if not given.real:
        print("Nothing was done. With --real this check would, in the browser signed in to Gmail:\n")
        for n, (name, what) in enumerate(PLAN, 1):
            print(f"  {n}. {name}: {what}")
        print(f"\nIt stops within {LIMIT_S + 15:.0f} seconds, sends nothing, has no recipient, never presses Send, and touches\n"
              "only the draft it made. While another email is being written in a Gmail window it opens nothing at all.\n"
              "--stand-in runs the same steps on a made-up page in a browser nobody sees.")
        return 0
    if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        print("refused: --real never runs under pytest", file=sys.stderr)
        return 2
    if sys.platform != "win32":
        print("refused: Windows only", file=sys.stderr)
        return 2
    os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-real-check-home-")  # never the user's own data
    load()
    result = Check(real_env(), out, browser=given.browser, search=not given.no_search).run()
    print(json.dumps(result, indent=1, ensure_ascii=True))
    print(f"\nresult: {out}", file=sys.stderr)
    return 0 if result.get("state") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
