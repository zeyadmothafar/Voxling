"""A stand-in Teams whose events have guests, for ``test_teams_add_guest.py``: the event's form with an attendees field, the
list under it, a line for each guest, its Send, and the question before changes are thrown away.

How the real Teams names and draws these is known only in part, so each way it could be is a switch here. ``made`` is the
event's page as the real Teams showed it on 25 Dec 2026: one button for the day and the times, which reads "collapsed"; the
attendees in a box the page made itself, a group with a name and no field, each guest a group in it with no Remove that has a
name; and no Send before something was changed. Send comes a moment after the change, in two parts of one name: the button, and the
one that opens its options; with nobody in the event it is called Save. Opening the button with the day and the times shows a
dialog, and nothing of the form behind it can be read then: no title, no Save, no Close, and not that button (the real run of 25 Dec 2026,
23:55). In it: three comboboxes, "Start date", "Start time" and "End time", which list no Invoke, and a text and a button of the same
name beside each; and no button that shuts it. Escape shuts it, and throws away what was put in it (the second real run, 26 Dec 2026).
What makes it keep that is not known, so each way is a switch (``keeps``). ``question``: what the page asks after Send instead of closing; ``veils``: the form can't be read
behind it. ``sends``: how many plain Sends it has. Nothing of the
user's Teams is touched; every name and address is made up, at example.com.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from tests.google_page import day_text
from tests.teams_page import FIELD_DAY, LABELS, TeamsWindow
from tests.test_calendar_check import clock
from voxling.core.types import Element

NAMES = {  # the attendees field, the button of an event with guests, the button that shuts the form
    "en": ("Add required attendees", "Send update", "Close"),
    "es": ("Agregar asistentes necesarios", "Enviar actualización", "Cerrar"),
    "fr": ("Ajouter des participants obligatoires", "Envoyer la mise à jour", "Fermer"),
    "nl": ("Vereiste deelnemers toevoegen", "Update verzenden", "Sluiten"),
    "ar": ("إضافة الحضور المطلوبين", "إرسال التحديث", "إغلاق"),
}

MADE = {"en": "Invite required attendees", "es": "Invitar a asistentes necesarios", "fr": "Inviter des participants obligatoires",
        "nl": "Vereiste deelnemers uitnodigen", "ar": "دعوة الحضور المطلوبين"}  # the box's name where the page made it
SEND = {"en": "Send", "es": "Enviar", "fr": "Envoyer", "nl": "Verzenden", "ar": "إرسال"}  # ... and its button's
SEND_AFTER_S = 0.1


REAL_QUESTION = ("Discard changes", "Are you sure you want to discard changes to this event?", "OK", "Cancel")
OTHER_QUESTION = ("Discard your changes?", "Discard", "Keep editing")


class GuestWindow(TeamsWindow):
    """``guests``: the people already in the events, by the event's title. ``known``: address -> name of the ones the
    list under the field offers by name. ``offers``: other people whom the list offers for whatever is typed. ``lists``:
    the list offers an address nobody knows as it is. ``enters``: Enter takes what is typed. ``deaf``: text that is put in
    the field is shown and not heard (keys are). ``card``: what the event's card says of its guests: "address", "name",
    "count" or "nothing". ``loses``: a guest who is sent and not kept. ``slips``: someone else gets in with a guest.
    ``asks``: the question before changes are thrown away; ``shuts``: the form can be shut. ``to_read``: "Open" shows a page
    with no fields, and its own Edit opens the form. ``echo``: what is typed also stands under the field as plain text, which
    is no entry of a list and can't be pressed. ``to_read="field"``: that page shows the title in a field, and the time as text.
    ``keeps``: what makes that dialog keep what it shows: "enter" and "tab" in a field, "list" (an entry of a field's own list of
    times, or a day of its small month), or the end of the dialog by the focus on the form's title ("title") or on the app's Calendar
    button ("away"), or by the button that opened it ("button"). ``list_by``: what opens those lists: the field's own "expand", the "button"
    beside it, or "nothing". ``shuts_itself``: the dialog shuts when it has kept something. ``steps``: the minutes between two entries.
    ``keeps_day``: what makes it keep the day: "tab" and "enter" in its field, or "list" (a day of the small month). Enter there opens that
    small month too, which keeps the focus until it is shut (the fourth real run, 26 Dec 2026); ``month_shuts``: by what: "escape" in it, its
    "field" or its "button".
    ``hides``: when that dialog hides the form behind it: "at once"; "late", a moment after its fields show (the third real run, 26 Dec
    2026); or "never": then only ``dialogs`` tells that it is open.
    ``asks_by``: what the question about unsaved changes says and offers: as the real one (26 Dec 2026), with an OK and a Cancel.
    ``slides``: so many readings after it opens that question still moves to its place (the sixth real run, 26 Dec 2026, 02:42).
    ``dmy``: English dates with the day first ("8/1/2027"), as a Windows set that way has them. ``sticks``: Escape does not shut the
    dialog with the times; "keys": but it shuts when the focus goes to the app's own Calendar button beside it. ``lists_first``: so many lists are open in it, and each takes an Escape. ``unfolds``: what opening the button with
    the day and the times shows: "dialog" (as above), "beside" (its fields, under it), "instead" (its fields
    in its place), "nothing". ``lags``: that button goes on saying the old ones until it is shut. ``shown_only``: text that is put
    in those fields is shown and not heard (keys are); "always": keys are not heard either. ``strays``: the start time that the
    page takes for whatever is put in.
    ``when_after``: the day and the times come so many seconds after the title. ``field``: the form shows the attendees field."""

    MADE = False  # what ``made`` is when it is not said: the tests run with both

    def __init__(self, entries=(), *, made=None, question=(), veils=False, sends=1, unfolds="dialog", lags=False, shown_only="",
                 dmy=False, sticks=False, lists_first=0, keeps=("enter",), list_by="expand", shuts_itself=False, steps=30, hides="at once", asks_by=REAL_QUESTION, slides=0,
                 keeps_day=("tab", "list"), month_shuts=("escape", "field", "button"),
                 strays=None, guests_of=None, known=None, offers=(), lists=True, enters=True, deaf=False,
                 card="address", loses=(), slips="", asks=True, shuts=True, to_read=False, field=True, button="", stays=False,
                 repeats="", echo=False, when_after=0.0, **kw):
        super().__init__(entries, **kw)
        self.people = {t: list(p) for t, p in (guests_of or {}).items()}
        self.known, self.offers, self.lists, self.enters = dict(known or {}), tuple(offers), lists, enters
        self.deaf, self.card_says, self.loses, self.slips = deaf, card, tuple(loses), slips
        self.asks, self.shuts, self.to_read, self.has_field, self.stays = asks, shuts, to_read, field, stays
        self.button, self.repeats, self.echo, self.when_after, self.opened_at = button, repeats, echo, when_after, 0.0
        self.made = self.MADE if made is None else made
        self.question, self.veils, self.sends, self.questioned, self.changed_at = tuple(question), veils, sends, False, 0.0
        self.unfolds, self.lags, self.shown_only, self.strays = unfolds, lags, shown_only, strays
        self.dmy, self.sticks, self.lists_first = dmy, sticks, lists_first
        self.strays_to = None  # the day that the page takes for whatever is put in
        self.keeps, self.list_by, self.shuts_itself, self.steps = tuple(keeps), list_by, shuts_itself, steps
        self.asks_by, self.slides, self.moving = asks_by, slides, 0
        self.keeps_day, self.month_shuts = tuple(keeps_day), tuple(month_shuts)
        self.hides, self.over_at = hides, 0.0  # when the dialog opened
        self.list_of, self.kept = "", {}  # the field whose list is open; the form as the dialog found it, or was told to keep it
        self.when_left = False  # those fields are heard only once the focus goes to another one of them; Escape is no such thing
        self.redraws = False  # leaving one of those fields writes all of them anew: text put in the next one before that is lost
        self.unfolded, self.when_shown = False, {}  # the fields for the day and the times; what they show and the page has not heard
        self.text = ""  # what the attendees field shows
        self.heard = ""  # ... and what the page has heard of it
        self.chips: list[str] = []  # the guests on the open form
        self.focus = ""
        self.throwing = self.reading = False
        self.bare: set[str] = set()  # guests whose line has no Remove button
        self.sent: list[tuple[str, tuple[str, ...]]] = []  # what Send sent: the event's title, its guests
        self.keys: list[str] = []
        self.done: list[str] = []  # presses on the form, by what they were
        self.meddle = None  # called when Voxling's question comes up: the user, or Teams, changes something meanwhile

    def lose_focus(self):
        super().lose_focus()
        if self.new is not None and self.meddle is not None:
            self.meddle(self)

    # -- what it shows

    def label(self, who: str) -> str:
        return self.known.get(who, who)

    def put(self, *a, **kw):
        super().put(*a, **kw)
        if self.made and self.new["b"] <= self.new["a"]:
            self.new["b"] += 1440  # it ends after midnight
        self.chips = list(self.people.get(self.new["title"], ()))
        self.text = self.heard = self.focus = ""
        self.questioned = self.unfolded = False
        self.when_shown = {}
        if self.made and self.new["editing"]:
            self.new["kind"] = "quick"
        self.was = (list(self.chips), dict(self.new))
        self.reading, self.opened_at = self.to_read, time.monotonic()
        return self

    def options(self) -> list[str]:
        if not self.heard:
            return []
        out = [f"{self.known[self.heard]}, {self.heard}"] if self.heard in self.known else [self.heard] if self.lists else []
        return [*self.offers, *out]

    def covered(self) -> bool:
        """The dialog with the day and the times is open."""
        return self.new is not None and self.unfolded and self.unfolds == "dialog"

    def covers(self) -> bool:
        """... and hides everything behind it."""
        return self.covered() and (self.hides == "at once" or self.hides == "late" and time.monotonic() - self.over_at >= 0.12)

    def dialogs(self, hwnd=0, page_only=False):
        asks = self.new is not None and (self.throwing or self.questioned)
        return [(300, 260, 500, 300)] if asks or self.covered() else []

    def _behind(self):
        return [] if self.covers() or self.throwing and self.unfolds == "dialog" and self.made else super()._behind()

    def _day(self, d, quick=False):
        form = LABELS[self.lang][7] if quick else FIELD_DAY[self.lang]
        return day_text(d, form.replace("M/d", "d/M") if self.dmy else form, self.lang)

    def _form(self):
        over = []
        if self.covered():
            rows = [*(self._when_rows() if self.covers() else []), ("button", "Calendar", "", (4, 200, 60, 56), "shell"),
                    ("radio", "Friday 8:00 PM - 9:00 PM 1 hour", "", (300, 600, 300, 40), "suggested"),
                    ("checkbox", "All day", "", (300, 560, 80, 20), "all day")]
            if self.list_of in ("a", "b"):
                rows += [("row", clock(m, self.lang) + (" (30 mins)" if self.list_of == "b" and m == 1170 else ""), "",
                          (300, 700 + i * 30, 160, 28), ("time", m)) for i, m in enumerate(range(0, 1440, self.steps))]
            if self.covers():
                return rows
            over = rows
        if self.throwing and self.made and self.unfolds == "dialog":
            *texts, yes, no = self.asks_by
            y, self.moving = 340 + 7 * self.moving, max(0, self.moving - 1)
            return [*(("text", t, "", (600, y - 70 + 30 * i, 300, 30), "ask") for i, t in enumerate(texts)),
                    ("button", yes, "", (600, y, 80, 30), "discard"), ("button", no, "", (700, y, 100, 30), "keep")]
        box, send, close = NAMES[self.lang]
        title = next(r for r in super()._form() if r[4] == "title")
        if self.reading:
            shown = title if self.reading == "field" else ("text", title[2], "", (300, 200, 500, 40), "read title")
            return [shown, ("button", self.w(2), "", (700, 140, 80, 32), "edit"),
                    ("button", close, "", (900, 140, 60, 32), "close")]
        drawn = not self.new["editing"] or time.monotonic() - self.opened_at >= self.when_after
        rows = [r for r in super()._form() if r[4] != "Save" and (drawn or r[4] == "title")]
        page = self.made and bool(self.new["editing"])
        asked = [("text" if i == 0 else "button", q, "", (600, 300 + i * 40, 300, 30), "after send") for i, q in enumerate(self.question)] \
            if self.questioned else []
        if asked and self.veils:
            return asked
        if page:
            rows = [r for r in rows if r[4] != "when"] + (self._when_rows() if drawn else [])
        save = self.button or (send if self.chips else super()._form()[-1][1])
        if not page:
            rows.append(("button", save, "", (700, 140, 80, 32), "Save"))
        elif (self.chips, self.new) == self.was:
            self.changed_at = 0.0
        else:
            self.changed_at = self.changed_at or time.monotonic()
            if time.monotonic() - self.changed_at >= SEND_AFTER_S:
                name = self.button or (SEND[self.lang] if self.chips else super()._form()[-1][1])
                rows += [("button", name, "", (700 - 90 * i, 140, 80, 32), "Save") for i in range(self.sends)]
                rows.append(("button", name, "", (780, 140, 24, 32), "send options"))
                if self.chips:
                    rows.append(("button", f"{len(self.chips)} people are available", "", (820, 300, 200, 32), "people"))
        rows += asked
        if self.shuts:
            rows.append(("button", close, "", (900, 140, 60, 32), "close"))
        if self.has_field and page:
            rows.append(("group", MADE[self.lang], "", (300, 420, 500, 400), "guests"))
            rows += [("text", self.text or MADE[self.lang], "", (310, 424, 200, 24), "typed")] if self.text or not self.chips else []
        elif self.has_field:
            rows.append(("combobox", box, self.text or "collapsed", (300, 420, 500, 32), "guests"))
        rows += [("field", "Description", "ask old@example.com", (300, 700, 500, 200), "notes"),
                 ("text", "ask old@example.com", "", (310, 710, 200, 20), "notes text")]
        if self.repeats:
            rows.append(("text", self.repeats, "", (300, 380, 300, 20), "repeats"))
        for i, who in enumerate(self.chips):
            if page:
                rows += [("group", self.label(who), "", (310, 460 + i * 30, 200, 24), f"pill {who}"),
                         ("text", self.label(who), "", (314, 462 + i * 30, 190, 20), f"pill text {who}")]
                continue
            rows.append(("text", self.label(who), "", (300, 460 + i * 30, 200, 24), f"chip {who}"))
            if who not in self.bare:
                rows.append(("button", f"Remove {self.label(who)}", "", (520, 460 + i * 30, 24, 24), f"remove {who}"))
        rows += [("row", o, "", (300, 1000 + i * 40, 400, 36), f"option {o}") for i, o in enumerate(self.options())]
        if self.echo and self.heard:
            rows.append(("text", self.heard, "", (300, 960, 400, 24), "echo"))
        if self.throwing:
            rows += [("text", "Discard your changes?", "", (600, 300, 300, 30), "ask"),
                     ("button", "Discard", "", (600, 340, 80, 30), "discard"), ("button", "Keep editing", "", (700, 340, 100, 30), "keep")]
        return rows + over

    def _when_rows(self):
        """The one button for the day and the times, and what opening it shows."""
        def says(f):
            end = f["day"] + timedelta(days=f["b"] // 1440)
            day = lambda d: self._day(d, quick=True)  # noqa: E731
            return (f"{day(f['day'])} {clock(f['a'], self.lang)} - " + (f"{day(end)} " if end != f["day"] else "")
                    + clock(f["b"] % 1440, self.lang))

        f, (_t, sd, st, ed, et, *_rest) = self.new, LABELS[self.lang]
        seen = self.covered() and not self.covers()  # the form's own button, beside the dialog
        out = [] if self.unfolded and self.unfolds in ("instead", "dialog") and not seen else [
            ("button", says(self.kept if seen else self.was[1] if self.lags and self.unfolded else f), "expanded" if self.unfolded else "collapsed",
             (300, 260, 400, 32), "when")]
        if self.unfolded and self.unfolds != "nothing":
            day = self._day
            for i, (ref, name, value) in enumerate((("day", sd, day(f["day"])), ("a", st, clock(f["a"], self.lang)),
                                                    ("end", ed, day(f["day"] + timedelta(days=f["b"] // 1440))),
                                                    ("b", et, clock(f["b"] % 1440, self.lang)))):
                if self.unfolds == "dialog":
                    if ref == "end":
                        continue
                    out += [("text", name, "", (300 + i % 2 * 180, 280 + i // 2 * 50, 160, 20), "caption"),
                            ("button", name, "", (440 + i % 2 * 180, 300 + i // 2 * 50, 20, 32), f"{ref} opens")]
                out.append(("combobox", name, self.when_shown.get(ref, value), (300 + i % 2 * 180, 300 + i // 2 * 50, 160, 32), ref))
        return out

    def _store(self):
        super()._store()
        title, day, a, b = self.entries.pop()
        self.entries.append((title, day, a, b % 1440))

    def _hears(self, ref, text):
        """A field for the day or a time as the page takes it: the end moves with the start."""
        self.when_shown.pop(ref, None)
        f = self.new
        if ref in ("day", "end"):
            way = "%d/%m/%Y" if self.dmy else {"en": "%m/%d/%Y", "nl": "%d-%m-%Y"}.get(self.lang, "%d/%m/%Y")
            day = datetime.strptime(text, way).date()
            if ref == "day":
                f["day"] = day if self.strays_to is None else self.strays_to
            else:
                f["b"] = (day - f["day"]).days * 1440 + f["b"] % 1440
            return
        at = next((m for m in range(1440) if clock(m, self.lang).replace(" ", "") == text.replace(" ", "")), None)
        assert at is not None, f"{text!r} is not how this page writes a time"
        if ref == "a":
            at = at if self.strays is None else self.strays
            f["a"], f["b"] = at, f["b"] + at - f["a"]
        else:
            f["b"] = at + (1440 if at <= f["a"] else 0)

    def expand(self, item):
        """The one own action that this page hears from a button that opens something."""
        if self.covered() and item.ref[1] in ("day", "day opens") and self.month:
            self.done.append(f"month by {item.ref[1]}")
            if {"day": "field", "day opens": "button"}[item.ref[1]] in self.month_shuts:
                self.month, self.focus = None, "day"
            return True
        if self.covered() and item.ref[1] == "day opens":
            if self.list_by == "button":
                self._list("day")
            return True
        if self.covered() and item.ref[1] in ("a", "b", "day", "when"):
            if item.ref[1] == "when":  # the button behind the dialog
                self.done.append("button behind")
                if "button" in self.keeps:
                    self._keep()
                    self._end()
            elif self.list_by == "expand":
                self._list(item.ref[1])
            return True
        assert item.ref[1] == "when", f"{item.ref[1]} is not to be opened"
        self.done.append("open when")
        self.unfolded = not self.unfolded
        self.kept, self.list_of, self.over_at = dict(self.new), "", time.monotonic()
        return True

    def _list(self, ref):
        self.done.append(f"list {ref}")
        if ref == "day":
            self.month, self.focus = self.new["day"].replace(day=1), self.new["day"]
        else:
            self.list_of = ref

    def _keep(self, what=""):
        """``what``: "day" or "time" alone; all of it when the dialog itself is left."""
        self._left("")
        old, self.kept = self.kept, dict(self.new)
        if what == "day":
            self.kept.update(a=old["a"], b=old["b"])
        elif what == "time":
            self.kept.update(day=old["day"])

    def _end(self):
        """The dialog is shut: the form is as it was told to keep it."""
        self.new.update(self.kept)
        self.unfolded, self.when_shown, self.list_of, self.month = False, {}, "", None

    def _key(self, item, key):
        assert self.focused(item) and item.ref[1] in ("day", "a", "end", "b"), f"{key} goes to a field of that dialog only"
        self.done.append(key)
        if key in (self.keeps_day if item.ref[1] == "day" else self.keeps):
            self._keep("day" if item.ref[1] == "day" else "time")
            if self.shuts_itself:
                self._end()
        if key == "enter" and item.ref[1] == "day" and self.covered():
            self._list("day")
        return True

    def tab_in(self, item):
        return self._key(item, "tab")

    def escape_in(self, item):
        """Escape in a field that has the focus: a list that is open takes it, then the dialog. On the form itself it would ask
        whether the changes are to be thrown away."""
        assert self.focused(item) and (item.ref[1] in ("day", "a", "end", "b") or self.month and isinstance(item.ref[1], date)), \
            "Escape goes to a field of that dialog only, or to its small month"
        self.done.append("escape")
        if isinstance(item.ref[1], date):
            if "escape" in self.month_shuts:
                self.month, self.focus = None, "day"
            return True
        if self.lists_first or self.list_of or self.month:
            self.lists_first, self.list_of, self.month = max(0, self.lists_first - 1), "", None
        elif not self.sticks and self.unfolds == "dialog":
            self._end()
        elif not self.sticks:
            self.unfolded, self.when_shown = False, {}
        return True

    def fields(self, hwnd):
        out = super().fields(hwnd)
        if self.new is not None:
            for i in out:
                i.focused = i.ref[1] == self.focus
        return out

    def page(self, hwnd=0, page_only=False):
        out = super().page(hwnd, page_only)
        if self.new is None and self.card is not None and self.card_says != "nothing":
            who = self.people.get(self.card[0], [])
            lines = [f"{len(who)} attendees"] if self.card_says == "count" and who else \
                [self.known.get(w, w) if self.card_says == "name" else w for w in who]
            for i, line in enumerate(lines):
                rect = (300, 600 + i * 30, 200, 24)
                out.items.append(Element(3000 + i, "text", line, rect=rect, screen_rect=rect, ref=(self, line)))
        return out

    # -- what is done to it

    def press(self, item):
        ref = item.ref[1]
        if self.new is None:
            return super().press(item)
        self.done.append(str(ref))
        assert ref != "echo", "a bare text can't be pressed"
        assert ref != "shell", "the app's Calendar button is not pressed over an open form"
        assert ref not in ("send options", "after send", "people"), "neither Send's options nor the app's question is ever pressed"
        assert ref not in ("suggested", "all day"), "nothing of that is ever pressed"
        if isinstance(ref, tuple) and ref[0] == "time":
            self._hears(self.list_of, clock(ref[1], self.lang))
            self.list_of = ""
            if "list" in self.keeps:
                self._keep("time")
                if self.shuts_itself:
                    self._end()
            return True
        if self.covered() and str(ref).endswith(" opens"):
            if self.list_by == "button":
                self._list(ref.split()[0])
            return True
        if ref == "when" and self.made and self.new["editing"]:
            return True  # its default action says "done", and the page hears nothing (Chromium)
        if ref == "edit":
            self.reading = False
        elif ref == "close" and (self.reading or not self.asks or (self.chips, self.new) == self.was):
            self.new = None
            self.selected = None
        elif ref == "close":
            self.throwing, self.moving = True, self.slides
        elif ref == "keep":
            self.throwing = False
        elif ref == "discard":
            self.new, self.throwing, self.selected = None, False, None
        elif isinstance(ref, str) and ref.startswith("option "):
            self.takes(ref[7:])
        elif isinstance(ref, str) and ref.startswith("remove "):
            self.chips.remove(ref[7:])
        elif ref == "Save":
            assert not self.throwing, "nothing is sent from behind a question"
            assert not self.covered(), "nor while the dialog with the times is open: what is in it is not the form's yet"
            title = self.new["title"]
            if self.stays or self.question:
                self.questioned = bool(self.question)
                return True
            self.sent.append((title, tuple(self.chips)))
            self.people[title] = [c for c in self.chips if c not in self.loses]
            self._store()
        else:
            done = super().press(item)
            if isinstance(ref, date) and self.covered():
                self.focus = "day"
                self.when_shown.pop("day", None)
                if "list" in self.keeps_day:
                    self._keep("day")
            return done
        return True

    def takes(self, option: str) -> None:
        got = re.findall(r"\S+@\S+", option)
        self.chips.append(got[-1].strip(",") if got else option)
        if self.slips:
            self.chips.append(self.slips)
        self.text = self.heard = ""

    def inside(self, item):
        """The box the page made itself and what is in it (``UIAElements.inside``)."""
        if self.new is None or item.ref[1] != "guests" or item.role != "group" and not self.made:
            return []
        out = []

        def add(i, role, name, rect, ref, up, kinds):
            mine = ref == "guests"
            out.append({"element": Element(i, role, name, rect=rect, screen_rect=rect, ref=(self, ref)), "up": up, "takes": mine,
                        "focusable": mine or role != "text" and bool(name), "focused": mine and self.focus == "guests", "kinds": kinds})
            return len(out) - 1

        for i, (role, name, _v, rect, ref) in enumerate(self._form(), 1):
            if str(ref) in ("guests", "typed"):
                add(i, role, name, rect, ref, -1 if ref == "guests" else 0, ["Text", "TextEdit"])
            elif str(ref).startswith("pill ") and role == "group":  # each in a group without a name that can be pressed
                add(500 + i, "text", "", rect, "space", 0, ["Text", "TextEdit"])
                wrap = add(600 + i, "group", "", rect, "wrap", 0, ["Invoke"])
                who = add(i, role, name, rect, ref, wrap, [])
                add(700 + i, "text", name, rect, "pill text", who, ["Text", "TextEdit"])
        return out

    def patterns(self, item):
        ref = item.ref[1] if isinstance(item.ref, tuple) else item.ref
        return {"Save": ["Invoke", "LegacyIAccessible"], "when": ["ExpandCollapse", "LegacyIAccessible"] if self.made else ["Invoke"],
                "send options": ["ExpandCollapse", "LegacyIAccessible"], **{r: ["ExpandCollapse", "LegacyIAccessible"] for r in (
                    "day", "a", "b", "day opens")}, "a opens": ["Invoke"], "b opens": ["Invoke"]}.get(ref, [])

    def fill(self, item, text):
        if self.new is not None and item.ref[1] == "guests":
            assert not self.made, "text that is put in this box takes the place of the guests who are in it"
            self.text, self.focus = text, "guests"
            self.heard = "" if self.deaf else text
            return None
        if self.new is not None and item.ref[1] == "title":
            self.new["title"] = text
            return None
        if self.new is not None and self.unfolded and item.ref[1] in ("day", "a", "end", "b"):
            left, self.focus = self.focus, item.ref[1]
            if self.redraws and left != self.focus and left in ("day", "a", "end", "b"):
                return None
            if self.shown_only or self.when_left:
                self._left(item.ref[1])
                self.when_shown[item.ref[1]] = text
            else:
                self._hears(item.ref[1], text)
            return None
        return super().fill(item, text)

    def _left(self, to):
        """The focus goes to ``to``: what the other fields show is heard, on a page that hears it then."""
        for ref in [r for r in self.when_shown if self.when_left and r != to]:
            self._hears(ref, self.when_shown[ref])

    def leave(self, item):
        if self.covered() and isinstance(self.focus, date) and self.month:
            return None  # the small month keeps the focus
        if self.new is not None:
            self._left(item.ref[1])
            self.focus = item.ref[1]
            way = {"shell": "away", "title": "title"}.get(self.focus)
            if self.covered() and way in self.keeps:
                self._keep()
                self._end()
            elif self.focus == "shell" and self.sticks == "keys":
                self._end()
            return None
        return super().leave(item)

    def focused(self, item):
        return self.new is not None and item.ref[1] == self.focus

    def value(self, item):
        if self.new is not None and item.ref[1] == "guests":
            return self.text or "collapsed"
        return super().value(item)

    def write_in(self, item, text, over):
        if self.new is not None and self.unfolded and item.ref[1] in ("day", "a", "end", "b"):
            assert self.focused(item) and over, "keys go to the field that has the focus, over what it holds"
            self.keys.append(item.ref[1])
            if self.shown_only == "always":
                self.when_shown[item.ref[1]] = text
            else:
                self._hears(item.ref[1], text)
            return True
        assert self.focused(item) and item.ref[1] == "guests", "keys go to the attendees field only"
        if self.made and over:
            assert not text and len(self.chips) == 1, "what is selected in this box is the guests too"
            self.chips.clear()
        self.keys.append("text")
        self.text = self.heard = text
        return True

    def select(self, item):
        return False

    def enter_in(self, item):
        if self.covered():
            return self._key(item, "enter")
        assert self.focused(item) and item.ref[1] == "guests", "Enter anywhere else can send the form"
        assert self.text, "Enter in an empty field"
        self.keys.append("enter")
        if self.offers:
            self.takes(self.offers[0])
        elif self.enters and self.heard:
            self.takes(self.heard)
        return True


def window(app="ms-teams", title="Calendar | Microsoft Teams"):
    return SimpleNamespace(hwnd=5, app=app, title=title, own=False)
