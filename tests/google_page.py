"""A stand-in Google Calendar in memory, for ``test_google_calendar.py`` and ``scripts/job_brain_bench.py``: what UI
Automation gives for the page in Chrome, Edge or Brave, with an event's card, its page and Google's own questions.

The texts are in ``fixtures/google_calendar_words.json``, which says where each comes from (Google's help pages, public code
that reads the page, or a guess). ``fixtures/google_calendar.html`` is the same page for a real browser. No browser, no
mouse and nothing of the user's is touched.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

from voxling.core.types import Element
from voxling.win.uia import PageItems

WORDS = json.loads((Path(__file__).parent / "fixtures" / "google_calendar_words.json").read_text(encoding="utf-8"))
# The word under the organiser's line of an event's card, as Google Calendar writes it in each language.
ORGANISER = {"en": "Organizer", "ar": "المنظِّم", "es": "Organizador", "fr": "Organisateur", "nl": "Organisator"}
LANGUAGES = ("en", "es", "fr", "nl", "ar")
HWND = 7


@dataclass
class Event:
    title: str
    day: date
    a: int  # minutes from midnight; -1: an all-day event
    b: int  # over 1440: it ends the next day
    series: str = ""  # events with the same name here are one repeating event
    guests: str = ""  # "" | "mine" (the user's own meeting) | "theirs" (someone invited the user)
    people: tuple[str, ...] = ()  # its guests' addresses, when the test names them
    place: str = ""
    notes: str = ""


def event(title: str, day: date, a: str = "", b: str = "", **kw: Any) -> Event:
    def mins(s: str) -> int:
        return int(s[:2]) * 60 + int(s[3:])

    start = mins(a) if a else -1
    end = mins(b) if b else -1
    return Event(title, day, start, end + 1440 if 0 <= end <= start else end, **kw)


def day_text(d: date, form: str, lang: str) -> str:
    from PySide6.QtCore import QDate, QLocale

    return QLocale(lang).toString(QDate(d.year, d.month, d.day), form).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))


def clock_text(minutes: int, lang: str, *, field_: bool = False) -> str:
    h, m = divmod(minutes % 1440, 60)
    kind = WORDS[lang]["clock"]
    if kind == "24":
        return f"{h:02}:{m:02}"
    if kind == "ar":
        return f"{(h + 11) % 12 + 1}:{m:02} {'ص' if h < 12 else 'م'}"
    return f"{(h + 11) % 12 + 1}{f':{m:02}' if m or field_ else ''}{'am' if h < 12 else 'pm'}"


class GooglePage:
    """The browser window with Google Calendar in it. Also the hands: what the skill reads and presses."""

    def __init__(self, events: list[Event], *, lang: str = "en", view: str = "week", at: date = date(2026, 12, 22),
                 today: date = date(2026, 12, 22), app: str = "chrome", showing: str = "front", names: dict[str, str] | None = None,
                 bare_address: bool = False, slow: int = 0, card_closes: bool = True, works: bool = True, takes: bool = True,
                 hidden_behind: bool = True, undated: bool = False, signed_in: bool = True, quiet_series: bool = False,
                 new_day: date | None = None, new_shown: bool = True, lands: str = "", contacts: dict[str, str] | None = None,
                 guest_way: str = "enter", after_save: str = "", remove_shows: str | None = None, drops: int = 0,
                 row_names: bool = False, hears: str = "keys", suggests: tuple[str, ...] = (), enter_takes: str = "",
                 focus_leaves_after: int = 0, keeps: tuple[str, ...] = (), states: bool = True,
                 guest_line: tuple[str, ...] = ("row",), meeting: bool | None = None, remove_needs: str = "",
                 after_remove: str = "", close_named: bool | None = None, asks_discard: bool = False,
                 focus_lag: int = 0, list_slow: int = 0, list_restless: bool = False,
                 row_form: str = "both", rewrites: dict[str, str] | None = None, card_own: str = "", rewrite_when: str = "always",
                 account: str = "", own_mark: Any = False, own_name: str = "", blank_asks: bool = False,
                 row_h: int = 40, remove_says: str | None = None, remove_at: str | None = None,
                 notification: bool | None = None, list_over: bool | None = None, row_w: int = 440, organizer: str = "",
                 remove_lag_s: float = 0.0, redraw_s: float = 0.0) -> None:
        self.events, self.lang, self.view, self.at, self.today = list(events), lang, view, at, today
        self.app, self.showing = app, showing  # "front", "behind" (another tab is in front) or "closed"
        self.names = names or {}  # what the page calls something else than expected: {word key: other text}
        self.bare_address, self.slow, self.card_closes = bare_address, slow, card_closes
        self.works, self.takes, self.hidden_behind, self.undated = works, takes, hidden_behind, undated
        self.signed_in, self.quiet_series = signed_in, quiet_series
        # The page of a new event: a day it opens on whatever its address says; False: its fields can't be read; the start
        # the calendar shows after Save (an account in another time zone).
        self.new_day, self.new_shown, self.lands = new_day, new_shown, lands
        self.new = ""  # the query of its address, while it is open
        # The guests field of an event's page. Text in it becomes a guest with Enter ("enter"), only with a pick from the
        # list under it ("pick"), or never ("none"); ``contacts``: address -> the name the page shows instead of it.
        # "note": Enter empties the field and the page only says that it could not add that.
        self.contacts, self.guest_way = contacts or {}, guest_way
        # ``suggests``: people the list under the field offers whatever is typed; ``enter_takes``: Enter makes a guest of
        # this other person (the one the list has marked), and not of what was typed.
        self.suggests, self.enter_takes = suggests, enter_takes
        # ``focus_leaves_after``: after so many typed lines the focus is in another field (the user changed the tab);
        # ``keeps``: what Save does not keep ("place", "notes", "people": the event stays as it was in that).
        self.focus_leaves_after, self.keeps = focus_leaves_after, keeps
        # The list under the guests field, for a NAME that is typed there (``contacts``: whoever's name has a word that
        # begins with it). ``list_slow``: for so many reads it shows only its first line, as a list that is still filling
        # up; ``list_restless``: it never stops changing; ``row_form``: "both" = name and address on a line, "name" = the
        # name alone, "address" = the address alone. ``rewrites``: address -> the other address the page keeps in its
        # place when it is saved; ``card_own``: the organiser's own address, listed on an event's card with its guests.
        self.list_slow, self.list_restless, self.row_form = list_slow, list_restless, row_form
        self.rewrites, self.card_own = rewrites or {}, card_own
        # ``rewrite_when``: "always" = the form of a new event shows the other address already, before Save; "save" =
        # the form shows the address it was opened with, and only the saved event holds the other one.
        self.rewrite_when = rewrite_when
        # ``account``: the address of the account the page is signed in to, named by its account button as Google's
        # pages do; "" (the default): the page does not name it. ``own_mark``: the organiser's line on an event's card
        # has "Organizer" under it (True), or beside the address in the same text ("line"); ``own_name``: the organiser
        # is listed there by this name, not by an address.
        # ``blank_asks``: Close on a blank new-event page in whose guests box something was typed asks whether to
        # discard, also when the box is empty again (the real page may count it as a change).
        self.account, self.own_mark, self.own_name, self.blank_asks = account, own_mark, own_name, blank_asks
        self.blank_typed = False
        self.list_reads = 0  # reads of the page since the text in the guests field changed
        self.blank = False  # a new event's page that was opened without anything in its address
        # ``states``: the guests and place boxes are combo boxes that open a list, as on the real page (the check of
        # 24 Dec 2026: empty, they read as a text that was not their name). The reader gives such a box as its state when
        # it is empty ("collapsed"), and as "its text, expanded" while its list is open (``win/uia.py``); the description,
        # a box of rich text, reads as nothing when it is empty. False: the page as the stand-in had it before.
        self.states = states
        # What the real page showed when a guest was put in and taken out of the check's own event (24 Dec 2026, the
        # second run; its own page was never saved):
        # ``guest_line``: the kinds of things that name a guest on their line, in the page's order. The real page had
        #   three: a button, a row and a text (the order is not known). With more than the row, the row spans the line.
        # ``meeting``: the page puts a video meeting on an event that gets a guest, and shows Google's own button that
        #   takes it off again (id ``xRemRtcBu``, seen only after the guest was added). Its name begins with a word for
        #   Remove, as a guest's own does, and here it stands at the guests' height, in the other column. None: as
        #   ``states``.
        # ``remove_needs``: "focus" = a guest's Remove does nothing unless the focus is on that guest's line; "never" =
        #   it does nothing at all. ``after_remove``: "note" = the guest goes, and the page says who was taken out in a
        #   line that names the address, with an Undo.
        # ``close_named``: False = the Close of an event's own page has no name Voxling knows, only Google's id
        #   (``xCancelBu``): on the real page it was not found by name. None: so when ``states``.
        # ``asks_discard``: Close on a page that was changed (a meeting that came by itself counts) asks whether to
        #   discard; without it such a Close must never be pressed.
        self.guest_line, self.remove_needs, self.after_remove = guest_line, remove_needs, after_remove
        self.meeting = states if meeting is None else meeting
        self.close_named = (not states) if close_named is None else close_named
        self.asks_discard = asks_discard
        # ``focus_lag``: the focus that is put on a guest's line lands so many looks at the page later (in Chrome on a
        # hidden desktop it came after the press that followed it at once). The snapshot of the controls says when.
        self.focus_lag, self.focus_due = focus_lag, None
        self.meeting_on, self.taken_out = False, []  # the meeting's button is on the page; who the page says was taken out
        # What an independent review found the stand-in to have unlike the real page (24 Dec 2026), so that neither half
        # of the rule for a guest's Remove was pinned by a test:
        # ``row_h``: a guest's line is that high. It was 24, and every other button was far enough away at that size.
        # ``remove_says``: "word" = a guest's Remove is named by the word alone; "who" = by the word and the guest. No
        #   control of the real page was named by the word alone while a guest was listed, so either it is named with more,
        #   or it is on the page only while the pointer or the focus is on the line (``remove_shows``, the default now).
        # ``remove_at``: "inside" = the Remove is inside the guest's row; "beyond" = just beyond its end, at its height.
        # ``notification``: the page has the event's notification with a button of its own that takes it off, named by a
        #   word for Remove and one more ("Remove notification"), with no id of Google's, in the other column at the first
        #   guest's height and 80 px from that row. The real page has such a button for every notification. None: as
        #   ``states``.
        # ``list_over``: the list under the guests field lies over the guests' lines, as on the real page; False: far
        #   below them, as the stand-in drew it. None: as ``states``.
        # The third real run (24 Dec 2026, on ``58aba26``) read a guest's line as it is: a row 440 x 40 px, named with two
        # buttons and a text of which one is inside the row; and the guest's own Remove as a button at the row's height,
        # 40 px beyond its end, named in five words with the guest's whole address, on the page whether or not the focus
        # is on the line. So with ``states`` that is the page now: ``remove_at`` "beyond", ``remove_says`` "who",
        # ``remove_shows`` "always", and beside the Remove a second button that names the guest (to mark them optional).
        # ``organizer``: the event's own organizer is listed above its guests by a name, with a Remove of their own (the
        #   real page had one row without an address, and a Remove of seven words 26 px above the guest's height).
        # ``remove_lag_s``: the guest's line goes so long after the press that was heard.
        # ``remove_needs`` "keys": a press on the Remove does nothing; Enter with the focus on that button takes the guest out.
        # ``redraw_s``: so long after a guest's line went, the page draws the rest of itself anew: what stands under its
        #   head is two lines of pixels higher, so all of it reads as new by its place. The fifth real run (24 Dec 2026)
        #   read 19 buttons, 5 boxes and more as new at the moment its discard question came up, and took them for the
        #   question's answers. With it the page has the six buttons of the description's toolbar, as the real page has.
        # A question of the page is a window of its own on it, with its text and its buttons inside (the real page).
        self.row_h, self.row_w, self.organizer, self.remove_lag_s = row_h, row_w, organizer, remove_lag_s
        self.redraw_s, self.redraw_at, self.moved = redraw_s, None, 0
        self.remove_says = ("who" if states else "word") if remove_says is None else remove_says
        self.remove_at = ("beyond" if states else "inside") if remove_at is None else remove_at
        self.going: list[tuple[float, str]] = []  # (when, who): guests whose Remove was heard and whose line goes later
        self.notification = states if notification is None else notification
        self.list_over = states if list_over is None else list_over
        self.notified = self.notification  # the notification is on the page that is open
        self.lost: list[str] = []  # what a Save took off the event that nobody asked for: "notification", "meeting"
        # ``remove_shows``: "focus" = a guest's Remove is there only while the focus is on that guest; "never" = not at all;
        # ``drops``: a new guest is listed for so many reads of the page and then dropped again; ``row_names``: a guest
        # the account knows reads as "name, how they answered".
        self.remove_shows = "always" if remove_shows is None else remove_shows
        self.drops, self.row_names = drops, row_names
        # What is put in a box through accessibility shows there, and the page has not heard of it; typed with keys it has.
        # ``hears``: "keys" = the description is such a box (rich text, as on the real page), the other fields hear both;
        # "all" = every field hears both; "keys only" = the guests field too hears only keys.
        self.hears = hears
        self.unheard: dict[str, str] = {}  # field -> the text it shows and the page has not heard of
        self.reads_left: dict[str, int] = {}
        self.strayed: list[str] = []  # lines that were typed after the focus had left their box
        # "today": after Save the page shows today's week, whatever the event's day is. "bare": the same, and its address
        # then names no view and no day ("/r?..."), as the real page had it after a new event (the check of 24 Dec 2026).
        self.after_save = after_save
        self.landed = False  # the page stands at that address
        self.people: list[str] = []  # the guests on the page that is open
        self.focus = ""  # the field the keys go to
        self.note = ""  # what the page says under the guests field
        self.invited: list[str] = []  # the addresses an invitation was emailed to
        self.card: Event | None = None
        self.menu = False
        self.form: dict[str, str] | None = None
        self.editing: Event | None = None
        self.typed: tuple[str, str] | None = None  # a field that was written and not left yet
        self.asking = ""  # "" | "series" | "guests"
        self.job = ""  # "delete" | "save"
        self.radio = "this"
        self.every = False
        self.toast = ""
        self.loading = 0
        self.pressed: list[str] = []
        self.emails: list[str] = []
        self.opened: list[str] = []  # addresses opened
        self.tabs_open = 1
        self.reads = 0
        self.uia = self

    def w(self, key: str) -> str:
        part, _, sub = key.partition(".")
        value = WORDS[self.lang][part]
        return self.names.get(key, value[sub] if sub else value)

    # ---- the browser

    def title(self) -> str:
        name = {"chrome": "Google Chrome", "msedge": "Microsoft Edge", "brave": "Brave"}[self.app]
        if self.showing == "front" and self.new:
            return f"{WORDS[self.lang]['app']} - Event details - {name}"
        if self.showing == "front":
            return f"{WORDS[self.lang]['app']} - {day_text(self.at, WORDS[self.lang]['date'], self.lang)} - {name}"
        return f"New Tab - {name}"

    def windows(self) -> list[Any]:
        return [SimpleNamespace(hwnd=HWND, app=self.app, title=self.title(), own=False)]

    def tabs(self, hwnd: int) -> list[str]:
        return ["New Tab"] + ([f"{WORDS[self.lang]['app']} - {self.at}"] if self.showing == "behind" else [])

    def to_tab(self, hwnd: int, fits: Any) -> bool:
        if self.showing != "behind" or not any(fits(t) for t in self.tabs(hwnd)):
            return False
        self.showing = "front"
        return True

    def launch(self, _browser: Any, url: str) -> tuple[bool, str]:
        self.opened.append(url)
        self.tabs_open += 1
        if not self.signed_in:
            return True, "Opened"
        parts = urlsplit(url).path.split("/r/")[1].split("/")
        self.showing, self.landed = "front", False
        self.card, self.form, self.asking, self.menu, self.toast, self.new = None, None, "", False, "", ""
        self.loading = self.slow
        self.blank = False
        if parts == ["eventedit"] and not urlsplit(url).query:  # a blank new event: nothing in its address
            self.new, self.blank = "blank", True
            self.editing = Event("", self.today, 600, 660)
            self._edit(self.editing)
        elif parts == ["eventedit"]:  # a new event, filled from its address; the calendar behind it stays where it was
            self._open_new(urlsplit(url).query)
        else:
            self.view, self.at = parts[0], date(*map(int, parts[1:4]))
        return True, "Opened"

    def _open_new(self, query: str) -> None:
        from PySide6.QtCore import QDateTime, QTimeZone

        from voxling.skills import events

        q = parse_qs(query)
        assert q["action"] == ["TEMPLATE"]
        a, b = (QDateTime(moment.date(), moment.time(), QTimeZone.utc()).toTimeZone(events.ZONE()).toPython().replace(tzinfo=None)
                for moment in (QDateTime.fromString(t, "yyyyMMddTHHmmssZ") for t in q["dates"][0].split("/")))
        start = a.hour * 60 + a.minute
        self.new = query
        people = tuple(x if self.rewrite_when == "save" else self.rewrites.get(x, x) for x in q.get("add", [""])[0].split(",") if x)
        self.editing = Event(q["text"][0], self.new_day or a.date(), start, start + int((b - a).total_seconds() // 60),
                             guests="mine" if people else "", people=people, place=q.get("location", [""])[0],
                             notes=q.get("details", [""])[0])
        self._edit(self.editing)

    def address(self) -> str:
        base = "https://calendar.google.com/calendar/u/0/r"
        if self.form is not None and self.blank:
            return f"{base}/eventedit"
        if self.form is not None:
            return f"{base}/eventedit?{self.new}" if self.new else f"{base}/eventedit/M2E1b2M4NzQ1"
        if self.landed:
            return f"{base}?pli=1"
        if self.bare_address:
            return base
        return f"{base}/{self.view}/{self.at.year}/{self.at.month}/{self.at.day}"

    # ---- what the page shows

    def days(self) -> list[date]:
        if self.view == "day":
            return [self.at]
        if self.view == "week":
            first = self.at - timedelta(days=(self.at.weekday() + 1) % 7)
            return [first + timedelta(days=i) for i in range(7)]
        if self.view == "month":
            first = self.at.replace(day=1)
            first -= timedelta(days=(first.weekday() + 1) % 7)
            return [first + timedelta(days=i) for i in range(42)]
        return [self.at + timedelta(days=i) for i in range(30)]

    def line(self, e: Event) -> str:
        w = WORDS[self.lang]
        status = "" if not (e.guests or e.people) else w["rsvp"] if e.guests == "theirs" else w["accepted"]
        when = day_text(e.day, w["date"], self.lang)
        a, b = clock_text(e.a, self.lang), clock_text(e.b, self.lang)
        if e.a < 0:
            return f"{w['allday'].format(title=e.title, date=when)} {e.title}"
        if e.b > 1440:
            text = w["line2"].format(da=when, a=a, db=day_text(e.day + timedelta(days=1), w["date"], self.lang), b=b,
                                     title=e.title, status=status)
        else:
            text = w["line"].format(a=a, b=b, title=e.title, status=status, date="" if self.undated else when)
        return f"{text} {e.title} {a}"  # the line for screen readers, then what the box shows

    def _lands(self) -> None:
        """One look at the page: a focus that is on its way comes one look nearer."""
        if self.focus_due is not None:
            ref, left = self.focus_due
            self.focus_due = (ref, left - 1) if left > 1 else None
            if left <= 1:
                self.focus = ref

    def page(self, hwnd: int = HWND, page_only: bool = True) -> PageItems:
        self.reads += 1
        self._lands()
        out = PageItems()
        if self.showing != "front":
            out.items = [Element(1, "text", "Search the web", screen_rect=(10, 10, 100, 20), ref="x")]
            out.url = "chrome://newtab/"
            return out
        out.url = self.address()

        def add(role: str, name: str, rect: tuple, ref: Any = None, off: bool = False, aid: str = "") -> None:
            e = Element(len(out.items) + 1, role, name, rect=rect, screen_rect=rect, ref=ref if ref is not None else name,
                        automation_id=aid)
            out.items.append(e)
            if off:
                out.offscreen.add(e.n)

        w = self.w
        if self.account:
            add("button", f"Google Account: Test User  \n({self.account})", (1180, 10, 40, 40), "account")
        behind = self.asking and self.hidden_behind  # a dialog that hides the page behind it
        if self.form is not None and not behind:
            add("button", w("close") if self.close_named or self.new else "", (20, 10, 40, 40), "leave", aid="xCancelBu")
            add("button", w("save"), (900, 10, 80, 40), "save", aid="xSaveBu")
            add("button", w("more_actions"), (990, 10, 80, 40), "more")
            if self.menu:
                add("menuitem", w("menu_delete"), (990, 60, 120, 40), "delete")
            for person in [p for p in self.people if p in self.reads_left]:
                self.reads_left[person] -= 1
                if self.reads_left[person] < 0:
                    self.people.remove(person)  # the page showed it, and drops it again
            import time as _time

            if self.redraw_at is not None and _time.monotonic() >= self.redraw_at:
                self.redraw_at, self.moved = None, self.moved + 16
            dy = -self.moved  # what the page has drawn anew stands that much higher
            h, pitch = self.row_h, self.row_h + 8
            top = 200 + (pitch if self.organizer and self.people else 0)  # the organizer's line comes before the guests'
            mid = top + (h - 24) // 2  # where a small button stands at the first guest's height
            if self.meeting_on:
                add("button", w("remove_meeting"), (560, mid + dy, 24, 24), "unmeet", aid="xRemRtcBu")
            if self.notified:
                add("button", w("remove_notification"), (608, mid + dy, 24, 24), "unnotify")
            if self.redraw_s:
                for k, tool in enumerate(("Bold", "Italic", "Underline", "Numbered list", "Bulleted list", "Insert link")):
                    add("button", tool, (100 + 34 * k, 350 + dy, 28, 24), ("tool", k))
            # The boxes of the page are on it as things too, and what the description says is text inside its box (a
            # line of a list in it reads as a row, as any item of a list does).
            add("combobox", w("place_field"), (100, 260 + dy, 420, 30), ("box", "location"))
            add("field", w("notes_field"), (100, 380 + dy, 420, 200), ("box", "description"))
            add("combobox", w("guest_field"), (700, 150, 260, 30), ("box", "guests"))
            for n, line in enumerate(self.unheard.get("description", self.form["description"]).splitlines()[:8]):
                if line.strip():
                    add("row" if line.startswith(("- ", "• ")) else "text", line.lstrip("-• "), (110, 390 + 22 * n + dy, 400, 20), ("says", n))
            for when, person in [g for g in self.going if g[0] <= _time.monotonic()]:
                self.going.remove((when, person))
                self._goes(person)
            wide, beyond = self.row_w, self.remove_at == "beyond"
            if self.organizer and self.people:  # listed by a name, above the guests, with a Remove of their own
                add("row", self.organizer, (700, 200, wide, h), ("organizer", "row"))
                add("button", w("remove_who").format(who=f"{self.organizer} ({w('organizer')})"),
                    (700 + wide + 28, 200 + (h - 24) // 2, 24, 24), ("organizer", "remove"))
            for i, person in enumerate(self.people):
                # an item of a list or of a tree, and an option of the list under a field, all read as a row (``win/uia.py``)
                name, y = self.shown_as(person), top + pitch * i
                shows = self.remove_shows == "always" or (self.remove_shows == "focus" and self.focus in (("guest", person),
                                                                                                         ("unguest", person)))
                for kind in self.guest_line if "remove" in self.guest_line else (*self.guest_line, "remove"):
                    if kind == "row":
                        add("row", f"{name}, {w('awaiting')}" if self.row_names and person in self.contacts else name,
                            (700, y, wide, h), ("guest", person))
                    elif kind == "text":
                        add("text", name, (740, y + (h - 20) // 2, 300, 20), ("names", person))
                    elif kind == "remove":
                        if shows:
                            add("button", self.remove_name(person), (700 + wide + (28 if beyond else -30), y + (h - 24) // 2, 24, 24),
                                ("unguest", person))
                    else:  # another button that names the guest and is not their Remove: their picture, or "mark as optional"
                        add("button", w("mark_optional").format(who=name) if self.remove_says == "who" else name,
                            (700 + wide if beyond else 702, y + (h - 24) // 2, 24, 24), ("picture", person))
            for k, person in enumerate(self.taken_out):
                add("text", w("guest_removed").format(who=self.shown_as(person)), (700, 660 + 24 * k, 260, 20), ("names", person))
                add("button", w("undo"), (970, 660 + 24 * k, 60, 20), "undo")
            offered = self.options()
            if self.form["guests"].strip() and self.focus == "guests" and self.guest_way != "none":
                self.list_reads += 1
                if self.list_reads <= self.list_slow:
                    offered = offered[:1]  # the list is still filling up
                if self.list_restless and self.list_reads % 2:
                    offered = offered[:1]  # ... or never stops changing
            for i, person in enumerate(offered):
                name = self.contacts.get(person, "")
                # "lines": the name and the address on two lines of one entry, as a list may read them
                line = name if self.row_form == "name" and name else person if self.row_form == "address" else \
                    f"{name}\n{person}" if self.row_form == "lines" else f"{name} {person}"
                add("row", line.strip(), (700, (184 if self.list_over else 600) + 30 * i, 260, 28), ("pick", person))
            if self.note:
                add("text", self.note, (700, 175, 260, 20))
        elif not behind:
            add("button", w("today"), (100, 10, 80, 40), "today")
            unit = self.view if self.view in ("day", "week", "month") else "week"
            add("button", w(f"prev.{unit}"), (190, 10, 30, 40), "prev")
            add("button", w(f"next.{unit}"), (230, 10, 30, 40), "next")
            add("text", day_text(self.at, "MMMM yyyy", self.lang), (270, 10, 200, 40))
            add("button", w("prev.month"), (190, 300, 20, 20), "mini")  # the small month beside the calendar
            add("button", w("next.month"), (210, 300, 20, 20), "mini")
            add("button", w(f"views.{self.view}"), (700, 10, 80, 40), "views")
            days = self.days()
            for i, d in enumerate(days[:7]):
                add("button", day_text(d, "dddd, " + WORDS[self.lang]["date"], self.lang), (300 + i * 130, 70, 120, 40), "head")
            if self.loading:
                self.loading -= 1
            else:
                for e in self.events:
                    if e.day in days:
                        i = days.index(e.day)
                        y = 60 if e.a < 0 else 120 + max(0, e.a - 480) // 2
                        rect = ((300 + i % 7 * 130, y, 120, 40) if self.view != "month" else
                                (300 + i % 7 * 130, 120 + i // 7 * 120 + 20 * self.events.index(e), 120, 18))
                        add("button", self.line(e), rect, e, off=e.a >= 1200)
        if self.card is not None and not self.asking:
            e, lang = self.card, self.lang
            theirs = e.guests == "theirs"
            add("group", e.title, (420, 200, 440, 300))
            if not theirs:
                add("button", w("edit"), (640, 210, 40, 40), "edit")
            add("button", w("remove") if theirs else w("delete"), (680, 210, 40, 40), "delete")
            if e.guests:
                add("button", w("mail_guests"), (720, 210, 40, 40), "mail")
            add("button", w("options"), (760, 210, 40, 40), "options")
            add("button", w("close"), (800, 210, 40, 40), "close")
            add("text", e.title, (440, 260, 300, 30))
            add("text", day_text(e.day, "dddd, d MMMM", lang), (440, 290, 160, 20))
            add("text", f"{clock_text(e.a, lang)} – {clock_text(e.b, lang)}", (610, 290, 160, 20))
            if e.series and not self.quiet_series:
                add("text", w("weekly").format(weekday=day_text(e.day, "dddd", lang)), (440, 310, 200, 20))
            if e.people:
                add("text", w("guests_n").format(n=len(e.people)), (440, 340, 200, 20))
                for i, person in enumerate(e.people):
                    add("text", self.shown_as(person), (440, 362 + 20 * i, 300, 20))
                y = 362 + 20 * len(e.people)
                if self.card_own or self.own_name:  # the organiser, listed with the guests
                    one_line = self.own_mark == "line" and not self.own_name  # "me@example.com, Organizer" as one text
                    add("text", f"{self.card_own}, {ORGANISER[lang]}" if one_line else self.own_name or self.card_own,
                        (440, y, 300, 20))
                    if (self.own_mark or self.own_name) and not one_line:
                        add("text", ORGANISER[lang], (440, y + 20, 300, 20))
            elif e.guests:
                add("text", w("guests"), (440, 340, 200, 20))
            if e.place:
                add("text", e.place, (440, 440, 300, 20))
            for n, line in enumerate(e.notes.splitlines()):  # each line by itself
                add("text", line, (440, 462 + 22 * n, 300, 20))
        asks = {"series": w("delete_series") if self.job == "delete" else w("edit_series"),
                "guests": w("ask_delete_guests" if self.job == "delete" else "ask_invite_guests" if self.new or self._added() else
                            "ask_update_guests"), "discard": w("ask_discard")}.get(self.asking)
        if asks:  # the question is a window of its own on the page: its text and its buttons are inside it
            add("window", asks, (480, 280, 440, 220), "dialog")
        if self.asking == "series":
            add("text", w("delete_series") if self.job == "delete" else w("edit_series"), (500, 300, 300, 30))
            for i, key in enumerate(("this", "following", "all")):
                add("radio", w(key), (500, 340 + 30 * i, 200, 24), key)
            add("button", w("cancel"), (640, 440, 80, 36), "back")
            add("button", w("ok"), (730, 440, 80, 36), "ok")
        if self.asking == "guests":
            add("text", w("ask_delete_guests" if self.job == "delete" else "ask_invite_guests" if self.new or self._added() else
                          "ask_update_guests"), (500, 300, 400, 30))
            add("button", w("back"), (500, 440, 120, 36), "back")
            add("button", w("dont_send"), (640, 440, 100, 36), "dont")
            add("button", w("send"), (750, 440, 80, 36), "send")
        if self.asking == "discard":
            add("text", w("ask_discard"), (500, 300, 300, 30))
            add("button", w("cancel"), (640, 440, 80, 36), "back")
            add("button", w("discard"), (730, 440, 80, 36), "discard")
        if self.toast:
            add("text", self.toast, (100, 900, 200, 30))
            add("button", w("undo"), (310, 900, 80, 30), "undo")
        return out

    # ---- the hands

    def press(self, item: Any) -> bool:
        ref = item.ref
        self.pressed.append(ref.title if isinstance(ref, Event) else str(ref))
        if self.asking:
            if ref in ("this", "following", "all"):
                self.radio = ref
            elif ref == "back":
                self.asking = ""
            elif ref == "discard" and self.asking == "discard":  # the page closes, and nothing on it is kept
                self.form, self.editing, self.people, self.focus, self.asking = None, None, [], "", ""
                self.meeting_on, self.taken_out = False, []
            elif ref == "ok":
                self.every = self.radio == "all"
                self._next("guests")
            elif ref in ("dont", "send"):
                if ref == "send":
                    self.emails.append(self.job)
                    self.invited += self._added()
                self._do()
            return True
        if isinstance(ref, tuple):
            kind, person = ref
            if kind == "pick":
                self._guest(person, picked=True)
            elif kind == "unguest":
                # "focus": heard only with the focus on the guest's line, or on this very button (a browser can put the
                # focus on a button as it presses it for a reader).
                if self.remove_needs == "" or (self.remove_needs == "focus" and self.focus in (("guest", person), ("unguest", person))):
                    self._remove(person)
            elif kind in ("picture", "names", "box", "says", "organizer", "tool"):
                raise AssertionError(f"{item.name!r} must never be pressed")
            return True
        if isinstance(ref, Event):
            self.card = None if self.card is ref else ref
        elif ref in ("next", "prev"):
            sign, self.card = (1 if ref == "next" else -1), None
            self.at += timedelta(days=sign * {"day": 1, "week": 7}.get(self.view, 30))
            self.bare_address, self.loading = False, self.slow
        elif ref == "edit":
            self.editing, self.card = self.card, None
            self._edit(self.editing)
        elif ref == "more":
            self.menu = True
        elif ref == "delete":
            self.job, self.every = "delete", False
            self._next("series")
        elif ref == "save":
            self._read_typed()
            self.job, self.every = "save", False
            self._next("series")
        elif ref == "close":
            self.card = None
        elif ref == "unmeet":
            self.meeting_on = False  # Google's own button: the meeting is off the page, and every guest is still on it
        elif ref == "unnotify":
            self.notified = False  # the notification is off the page, and every guest is still on it
        elif ref == "leave" and self.form is not None and not self.new and self.asks_discard and (
                self.form != self._values(self.editing) or tuple(self.people) != self.editing.people
                or self.meeting_on != (self.meeting and bool(self.editing.people)) or self.notified != self.notification):
            self.asking = "discard"
        elif ref == "leave" and self.form is not None and self.blank and self.blank_asks and self.blank_typed:
            self.asking = "discard"
        elif ref == "leave" and self.form is not None and (not self.new or (self.blank and not self.unheard)) \
                and self.form == self._values(self.editing) and tuple(self.people) == self.editing.people \
                and self.notified == self.notification:
            self.form, self.editing, self.people, self.focus = None, None, [], ""  # nothing was changed on it: it closes
            self.meeting_on, self.taken_out = False, []
            self.new, self.blank = "", False
        elif ref in ("mini", "mail", "undo", "leave", "today", "views", "head") or (isinstance(ref, tuple) and ref[0] in ("box", "says")):
            raise AssertionError(f"{item.name!r} must never be pressed")
        return True

    def _next(self, question: str) -> None:
        """Google's questions, one after the other, then the thing itself."""
        e = self.card or self.editing
        self.radio, self.asking = "this", ""
        guests = e.guests or e.people or (self.job == "save" and self.people)
        if question == "series" and e.series:
            self.asking = "series"
        elif guests and not (e.guests == "theirs" and self.job == "delete"):
            self.asking = "guests"
        else:
            self._do()

    def _do(self) -> None:
        e = self.card or self.editing
        self.asking, self.menu = "", False
        values, self.form, self.card, self.editing = self.form, None, None, None
        new, self.new, self.blank = self.new, "", False
        people, self.people, self.focus, self.note = tuple(self.rewrites.get(p, p) for p in self.people), [], "", ""
        if not self.works:
            return
        if self.job == "save" and not new:  # what the page had lost when it was saved, and nobody asked for
            self.lost += ["notification"] * (self.notification and not self.notified)
            self.lost += ["meeting"] * (self.meeting and bool(e.people) and bool(people) and not self.meeting_on)
        if self.job == "save" and self.after_save in ("today", "bare"):
            self.view, self.at = "week", self.today
            self.landed = self.after_save == "bare" and bool(self.new)
        if new:
            start, end = self._parse(values)
            a = start.hour * 60 + start.minute if not self.lands else int(self.lands[:2]) * 60 + int(self.lands[3:])
            self.events.append(Event(values["title"], start.date(), a, a + int((end - start).total_seconds() // 60),
                                     guests="mine" if people else "", people=people, place=values["location"],
                                     notes=values["description"]))
            self.toast = self.w("saved")
            return
        same = [x for x in self.events if x is e or (self.every and e.series and x.series == e.series)]
        if self.job == "delete":
            if e.guests == "theirs":
                self.emails.append("declined")
            self.events = [x for x in self.events if not any(x is s for s in same)]
            self.toast = self.w("deleted")
            return
        start, end = self._parse(values)
        moved, length = start - (datetime.combine(e.day, datetime.min.time()) + timedelta(minutes=e.a)), end - start
        for x in same:
            at = datetime.combine(x.day, datetime.min.time()) + timedelta(minutes=x.a) + moved
            x.title, x.day, x.a = values["title"], at.date(), at.hour * 60 + at.minute
            x.b = x.a + int(length.total_seconds() // 60)
            if "place" not in self.keeps:
                x.place = values["location"]
            if "notes" not in self.keeps:
                x.notes = values["description"]
            if people != x.people and "people" not in self.keeps:
                x.people = people
                x.guests = "mine" if people else ""
        self.toast = self.w("saved")

    # ---- the event's page

    def _edit(self, e: Event) -> None:
        """Its page opens: what it holds, and its guests."""
        self.form, self.people, self.focus, self.note = self._values(e), list(e.people), "", ""
        self.unheard = {}
        self.meeting_on, self.taken_out = self.meeting and bool(e.people), []
        self.notified = self.notification
        self.going = []
        self.redraw_at, self.moved = None, 0

    def remove_name(self, person: str) -> str:
        """What a guest's own Remove is called: the word alone, or a line that names the guest."""
        return self.w("remove_guest") if self.remove_says == "word" else self.w("remove_who").format(who=self.shown_as(person))

    def _goes(self, person: str) -> None:
        if person in self.people:
            self.people.remove(person)
            if self.redraw_s:
                import time as _time

                self.redraw_at = _time.monotonic() + self.redraw_s  # the rest of the page is drawn anew a while later
            if self.after_remove == "note":
                self.taken_out.append(person)
            if self.focus in (("guest", person), ("unguest", person)):
                self.focus = ""

    def _remove(self, person: str) -> None:
        """A guest's Remove was heard: their line goes, now or a while later."""
        import time as _time

        if self.remove_lag_s:
            self.going.append((_time.monotonic() + self.remove_lag_s, person))
        else:
            self._goes(person)

    def shown_as(self, person: str) -> str:
        """A guest as the page shows them: someone the account knows by their name, anyone else by their address."""
        return self.contacts.get(person, person)

    def _added(self) -> list[str]:
        """The guests on the open page that the event does not have yet."""
        e = self.editing
        return [a for a in self.people if e is None or self.new or a not in e.people] if self.form is not None else []

    @staticmethod
    def _address(text: str) -> bool:
        import re

        return re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,.]+", text) is not None

    def _guest(self, text: str, picked: bool = False) -> None:
        """What is in the guests field becomes a guest, when the page takes it that way and it is an address."""
        text = text.strip()
        if self.form is None or not text or self.guest_way == "none" or (self.guest_way == "pick" and not picked):
            return
        if self.guest_way == "note" and not picked:
            self.form["guests"], self.note = "", self.w("bad_guest")
            self.unheard.pop("guests", None)
            return
        if self.enter_takes and not picked:
            text = self.enter_takes  # the entry the list has marked, not what was typed
        if not self._address(text):
            self.note = self.w("bad_guest")
            return
        if text not in self.people:
            self.people.append(text)
            self.meeting_on = self.meeting_on or (self.meeting and not self.new)
            if self.drops:
                self.reads_left[text] = self.drops
        self.form["guests"], self.note = "", ""
        self.unheard.pop("guests", None)

    def enter(self, hwnd: int) -> bool:
        """The Enter key, to the field that has the focus. In the title it saves the event, as on the real page."""
        self.pressed.append(f"enter:{self.focus}")
        if self.form is None or self.asking:
            return True
        if self.focus == "guests":
            self._guest(self.form["guests"])
        elif isinstance(self.focus, tuple) and self.focus[0] == "unguest" and self.focus[1] in self.people:
            if self.remove_needs != "never":  # the key is heard on the button that has the focus, as on any button
                self._remove(self.focus[1])
        elif isinstance(self.focus, tuple) or self.focus not in ("", "title", "location", "description"):
            raise AssertionError(f"Enter was pressed with the focus on {self.focus!r}")
        elif self.focus == "title":
            self.press(SimpleNamespace(ref="save", name=self.w("save")))
        return True

    def _values(self, e: Event) -> dict[str, str]:
        form = WORDS[self.lang]["field_date"]
        return {"title": e.title, "location": e.place, "description": e.notes, "guests": "",
                "start_date": day_text(e.day, form, self.lang),
                "start_time": clock_text(e.a, self.lang, field_=True), "end_time": clock_text(e.b, self.lang, field_=True),
                "end_date": day_text(e.day + timedelta(days=e.b // 1440), form, self.lang)}

    def _parse(self, values: dict[str, str]) -> tuple[datetime, datetime]:
        """The page reads its own way of writing a day and a time, and nothing else."""
        out = []
        for part in ("start", "end"):
            d = next((day for i in range(-400, 800) for day in [self.today + timedelta(days=i)]
                      if self._bare(day_text(day, WORDS[self.lang]["field_date"], self.lang)) == self._bare(values[f"{part}_date"])), None)
            t = next((m for m in range(1440) if clock_text(m, self.lang, field_=True) == values[f"{part}_time"]), None)
            if d is None or t is None:
                raise ValueError(part)
            out.append(datetime.combine(d, datetime.min.time()) + timedelta(minutes=t))
        return out[0], out[1]

    @staticmethod
    def _bare(text: str) -> str:
        return text.replace("\u200f", "").replace("/0", "/").lstrip("0")

    def options(self) -> list[str]:
        """What the list under the guests field offers now (it is open when it offers anything)."""
        typed = self.form["guests"].strip() if self.form is not None else ""
        if not typed or self.focus != "guests" or self.guest_way == "none":
            return []
        low = typed.lower()  # an address that begins with it, or a NAME of which a word begins with it
        known = [a for a, n in self.contacts.items() if a not in self.people
                 and (a.startswith(low) or any(word.startswith(low) for word in n.lower().split()) or n.lower().startswith(low))]
        offered = known or ([typed] if self.guest_way == "pick" and self._address(typed) else [])
        return offered + [a for a in self.suggests if a not in offered and a not in self.people]

    def expanded(self, key: str) -> bool | None:
        """Is the list of that box open? None: it is no box that opens a list."""
        if not self.states or key not in ("guests", "location"):
            return None
        return key == "guests" and bool(self.options())

    def fields(self, hwnd: int) -> list[Element]:
        bar = [Element(1, "field", "شريط العناوين والبحث", value="calendar.google.com", ref="bar")]  # the browser's own
        if self.form is None or self.asking or (self.new and not self.new_shown):
            return bar
        # On the real page the two dates are plain boxes and the two times are combo boxes (the check of 24 Dec 2026).
        plain = ("title", "start_date", "end_date") if self.states else ("title",)
        out = bar + [Element(i + 2, "field" if key in plain else "combobox", self.w(key), value=self.form[key], ref=key,
                             focused=self.focus == key)
                     for i, key in enumerate(("title", "start_date", "start_time", "end_time", "end_date"))]
        # an empty box of text reads as its own name, as Chromium has it; the guests field (a combo box) as nothing.
        # The lines of the description read one after the other with nothing between them (a box of rich text in Chrome).
        def reads(key: str) -> str:
            held = self.unheard.get(key, self.form[key])
            return held.replace("\n", "") if key == "description" else held

        def shown(key: str, name: str, role: str) -> str:
            held, is_open = reads(key), self.expanded(key)
            if is_open is not None:  # as the reader gives a combo box that opens a list
                return (f"{held}, expanded" if held else "expanded") if is_open else held or "collapsed"
            return held or (self.w(name) if role == "field" and not self.states else "")

        place = "combobox" if self.states else "field"
        out += [Element(20 + i, role, self.w(name), value=shown(key, name, role), ref=key, focused=self.focus == key)
                for i, (key, name, role) in enumerate((("location", "place_field", place), ("description", "notes_field", "field"),
                                                       ("guests", "guest_field", "combobox")))]
        repeat = self.w("weekly").format(weekday=day_text(self.editing.day, "dddd", self.lang)) if self.editing.series else self.w("once")
        out.append(Element(8, "combobox", repeat, value="", ref="repeat"))
        self._lands()
        if isinstance(self.focus, tuple) and self.focus[0] == "guest" and self.focus[1] in self.people:
            out.append(Element(30, "row", self.shown_as(self.focus[1]), focused=True, ref=self.focus))  # the line with the focus
        if isinstance(self.focus, tuple) and self.focus[0] == "unguest" and self.focus[1] in self.people:
            out.append(Element(31, "button", self.remove_name(self.focus[1]), focused=True, ref=self.focus))  # the Remove with it
        return out + [Element(9, "button", self.w("save"), screen_rect=(900, 10, 80, 40), ref="save")]

    def fill(self, item: Any, text: str) -> None:
        if not self.takes and item.ref != "title":
            return
        self._read_typed()  # the focus leaves the field it was in
        self.focus = item.ref
        if item.ref in {"keys": ("description",), "keys only": ("description", "guests")}.get(self.hears, ()):
            self.unheard[item.ref] = text
            return
        if item.ref in ("title", "location", "description", "guests"):
            if item.ref == "guests" and self.form["guests"] != text:
                self.list_reads = 0
                self.blank_typed = self.blank_typed or bool(text.strip())
            self.form[item.ref], self.note = text, ""
            return
        self.typed = (item.ref, self.form[item.ref])
        self.form[item.ref] = text

    def leave(self, item: Any) -> None:
        if self.focus_lag and isinstance(item.ref, tuple):
            self.focus_due = (item.ref, self.focus_lag)  # on its way to a guest's line
            return
        self.focus = item.ref
        self._read_typed()

    def write(self, hwnd: int, text: str, over: bool = True, go_on: Any = None) -> bool:
        """Keys to the box that has the focus. ``over``: all of it is selected first, and the text is typed over it; in an
        empty box of rich text that selects the whole page instead, and what is typed goes nowhere (as in Chrome).
        Every line goes to the field that has the focus when it is typed, and each further one begins with Enter."""
        box = self.focus
        self.pressed.append(f"keys:{box}")
        if self.form is None or self.asking or box not in ("title", "location", "description", "guests"):
            raise AssertionError(f"keys were typed with the focus in {box!r}")
        held = self.unheard.pop(box, self.form[box])
        if over and not held and box == "description":
            return True
        if over:
            self.form[box] = ""
        if box == "guests":
            self.list_reads = 0
        self.note = ""
        for n, line in enumerate(text.split("\n")):
            if n:
                if go_on is not None and not go_on():
                    return False
                self.pressed.append(f"newline:{self.focus}")
                if self.focus != box:  # the keys go where the focus is now: Enter there, and the line after it
                    self.strayed.append(line)
                    continue
                self.form[box] += "\n"
            if self.focus == box:
                self.form[box] += line
            if self.focus_leaves_after and n + 1 == self.focus_leaves_after:
                self.focus = "title"
        return True

    def _read_typed(self) -> None:
        """A field is read when it is left: what can't be read goes back; the end moves with the start."""
        if self.typed is None or self.form is None:
            return
        key, old = self.typed
        self.typed = None
        before = {**self.form, key: old}
        try:
            was_start, was_end = self._parse(before)
            start, end = self._parse(self.form)
        except ValueError:
            self.form = before
            return
        if key.startswith("start"):
            end = start + (was_end - was_start)
        minutes = (start - datetime.combine(start.date(), datetime.min.time())).seconds // 60
        self.form = {**self._values(replace(self.editing, day=start.date(), a=minutes,
                                            b=minutes + int((end - start).total_seconds() // 60))),
                     **{k: self.form[k] for k in ("title", "location", "description", "guests")}}

    def chosen(self, item: Any) -> bool | None:
        return item.ref == self.radio

    def front(self, hwnd: int) -> bool:
        return True

    def lose_focus(self) -> None:
        """Voxling's question came in front."""
        if self.card_closes:
            self.card = None

    def close(self) -> None:
        pass


def install(monkeypatch: Any, page: GooglePage) -> None:
    """The skill works on ``page``: its windows, its hands, and the browser that opens addresses. ``monkeypatch``: pytest's,
    or anything with ``setattr``."""
    from voxling.skills import browsers, calendar_check, events, office, web
    from voxling.skills import google_calendar as gc

    monkeypatch.setattr(gc, "HANDS", lambda: page)
    monkeypatch.setattr(calendar_check, "READER", lambda: page)
    monkeypatch.setattr(browsers, "WINDOWS", page.windows)
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [browsers.Browser(page.app, browsers.KNOWN[page.app][0], "C:/x.exe")])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: page.app)
    monkeypatch.setattr(browsers, "LAUNCH", page.launch)
    monkeypatch.setattr(web, "OPENER", lambda url: page.launch(None, url))
    monkeypatch.setattr(events, "FRONT", lambda: page.windows()[0])
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)


__all__ = ["Event", "GooglePage", "LANGUAGES", "WORDS", "clock_text", "day_text", "event", "install"]
