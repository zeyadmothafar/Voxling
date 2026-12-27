"""A stand-in Teams in memory, with the form of a new event in front of its calendar, for ``test_event_form.py``.

What UI Automation gave on 21 to 23 Dec 2026: the full form shows its day as a button that is only a day ("Wed, Dec 23,
2026"), the quick form as one button with the day and both times ("Wed 12/23/2026 6:00 PM - 6:30 PM"); older ones have
fields called "Start date" and "Start time". The names in the other languages are likely translations. The calendar behind
the form, with its days and events, stays readable, as in a web page. Nothing of the user's Teams is touched.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

from tests.google_page import day_text
from tests.test_calendar_change import EventWindow
from tests.test_calendar_check import clock
from voxling.core.types import Element
from voxling.win.uia import PageItems

LABELS = {  # title, start date, start time, end date, end time, Save, the day in the full form, in the quick form, next month
    "en": ("Add title", "Start date", "Start time", "End date", "End time", "Save", "ddd, MMM d, yyyy", "ddd M/d/yyyy", "Next month"),
    "es": ("Agregar un título", "Fecha de inicio", "Hora de inicio", "Fecha de finalización", "Hora de finalización", "Guardar",
           "ddd, d MMM yyyy", "ddd d/M/yyyy", "Mes siguiente"),
    "fr": ("Ajouter un titre", "Date de début", "Heure de début", "Date de fin", "Heure de fin", "Enregistrer", "ddd d MMM yyyy",
           "ddd dd/MM/yyyy", "Mois suivant"),
    "nl": ("Titel toevoegen", "Begindatum", "Begintijd", "Einddatum", "Eindtijd", "Opslaan", "ddd d MMM yyyy", "ddd d-M-yyyy",
           "Volgende maand"),
    "ar": ("إضافة عنوان", "تاريخ البدء", "وقت البدء", "تاريخ الانتهاء", "وقت الانتهاء", "حفظ", "dddd، d MMMM yyyy", "dddd d/M/yyyy",
           "الشهر التالي"),
}
FIELD_DAY = {"en": "M/d/yyyy", "es": "d/M/yyyy", "fr": "dd/MM/yyyy", "nl": "d-M-yyyy", "ar": "d/M/yyyy"}
KINDS = ("fields", "button", "quick")


class TeamsWindow(EventWindow):
    """One window. ``kind``: how its form shows the day; ``opens_on``: a day the form opens on whatever the link says;
    ``lands``: the day Teams puts the saved event on; ``picks``: the small month works; ``unread``: the day's button says
    nothing known; ``cold``: Teams has just started, and does not know the account's time zone until its calendar has shown: a new event's
    form shows the time asked, and what is saved is so many minutes off (27 Dec 2026: 180); ``shifts``: always so many off;
    ``replaces``: a link takes the place of a form that is open (else it is ignored)."""

    def __init__(self, entries=(), *, hwnd=5, kind="button", opens_on=None, lands=None, picks=True, unread=False, saves=True,
                 replaces=True, dead_fields=False, takes_calendar_link=False, takes_view_links=(), cold=0, shifts=0, **kw):
        kw = {"view": "week", "at": date(2026, 12, 23), **kw}
        super().__init__(entries, **kw)
        self.hwnd, self.kind, self.opens_on, self.lands, self.picks = hwnd, kind, opens_on, lands, picks
        self.unread, self.saves, self.replaces, self.dead_fields = unread, saves, replaces, dead_fields
        self.cold, self.shifts = cold, shifts
        self.new: dict[str, Any] | None = None
        self.month: date | None = None  # the small month that is open
        self.links: list[str] = []
        self.calendar_links: list[str] = []  # the Calendar's own link, handed to this window
        self.takes_calendar_link = takes_calendar_link  # False: as a Teams that does nothing for it
        self.view_links: list[str] = []  # links for another view of the app (its Calls, its Files)
        self.takes_view_links = tuple(takes_view_links)  # the views this Teams shows for their link: ("calls",)
        self.guests_in = False

    # -- the form

    def put(self, title: str, day: date, a: int, b: int, kind: str = "", editing: tuple | None = None) -> "TeamsWindow":
        self.new = {"title": title, "day": day, "a": a, "b": b, "kind": kind or self.kind, "editing": editing}
        return self

    def link(self, uri: str) -> None:
        if "/l/entity/" in uri and not uri.endswith("/calendar"):  # another view's link: shown, or nothing is done
            self.view_links.append(uri)
            if uri.rsplit("/", 1)[-1] in self.takes_view_links:
                self.showing = False
            return
        if "/l/entity/" in uri:  # the Calendar's own link: this Teams shows its calendar for it, or does nothing
            self.calendar_links.append(uri)
            if self.takes_calendar_link:
                self.showing = True
            return
        self.links.append(uri)
        if self.new is not None and not self.replaces:
            return
        q = parse_qs(urlsplit(uri.replace("msteams:", "https://teams.microsoft.com", 1)).query)
        start, end = (datetime.fromisoformat(q[k][0]).replace(tzinfo=None) for k in ("startTime", "endTime"))
        self.guests_in = "attendees" in q
        self.off = self.cold or self.shifts
        self.put(q["subject"][0], self.opens_on or start.date(), start.hour * 60 + start.minute, end.hour * 60 + end.minute)

    def _form(self) -> list[tuple]:
        """(role, name, value, rect, ref) of the form's controls."""
        f, (title, sd, st, ed, et, save, full, quick, _next) = self.new, LABELS[self.lang]
        a, b = clock(f["a"], self.lang), clock(f["b"], self.lang)
        out = [("field", title, f["title"], (300, 200, 500, 40), "title")]
        if f["kind"] == "quick":
            out.append(("button", f"{day_text(f['day'], quick, self.lang)} {a} - {b}", "", (300, 260, 400, 32), "when"))
        elif f["kind"] == "fields":
            for i, (key, name, value) in enumerate((("day", sd, day_text(f["day"], FIELD_DAY[self.lang], self.lang)), ("a", st, a),
                                                    ("end", ed, day_text(f["day"], FIELD_DAY[self.lang], self.lang)), ("b", et, b))):
                out.append(("combobox", name, value, (300 + i % 2 * 180, 260 + i // 2 * 50, 160, 32), key))
        else:
            left, right = (300, 480) if self.lang != "ar" else (480, 300)  # from right to left the day is on the right
            text = "Pick" if self.unread else day_text(f["day"], full, self.lang)
            out += [("button", text, "", (left, 260, 160, 32), "when"), ("combobox", st, a, (right, 260, 160, 32), "a"),
                    ("button", text, "", (left, 310, 160, 32), "end"), ("combobox", et, b, (right, 310, 160, 32), "b")]
        return out + [("button", "Send" if self.guests_in else save, "", (700, 140, 80, 32), "Save")]

    def _behind(self) -> list[tuple]:
        """The days of the calendar behind the form: one of them in the very row of the form's start time."""
        monday = date(2026, 12, 21)
        out = [("button", day_text(monday + timedelta(days=i), "dddd, MMMM d, yyyy", "en"), "", (100 + i * 150, 60, 140, 30), "head")
               for i in range(7)]
        return out + [("button", day_text(date(2026, 12, 25), "dddd, MMMM d, yyyy", "en"), "", (900, 262, 140, 30), "head")]

    def fields(self, hwnd):
        if self.new is None:
            out = super().fields(hwnd)
            for i in out:
                i.ref = (self, i.ref)
            return out
        return [Element(i, role, name, value=value or None, rect=r, screen_rect=r, ref=(self, ref))
                for i, (role, name, value, r, ref) in enumerate(self._form() + self._behind(), 1)]

    def page(self, hwnd=0, page_only=False):
        if self.new is None:
            if self.showing:
                self.cold = 0
            out = super().page(hwnd, page_only)
            for i in out.items:
                i.ref = (self, i.ref)
            for i in out.scrollers:
                i.ref = (self, i.ref)
            return out
        out = PageItems()
        rows = self._form() + self._behind()
        if self.month is not None:
            first = self.month - timedelta(days=self.month.weekday())
            rows += [("button", day_text(first + timedelta(days=i), "d, MMMM, yyyy", "en"), "", (300 + i % 7 * 30, 330 + i // 7 * 30, 28, 28),
                      first + timedelta(days=i)) for i in range(42)]
            rows.append(("button", LABELS[self.lang][8], "", (500, 300, 28, 28), "next month"))
        out.items = [Element(i, role, name, rect=r, screen_rect=r, ref=(self, ref)) for i, (role, name, _v, r, ref) in enumerate(rows, 1)]
        return out

    def press(self, item):
        _window, ref = item.ref
        if self.new is None:
            if self.kind != "fields" and item.name == self.w(2) and self.card is not None:  # Edit
                self.pressed.append(item.name)
                (title, d, a, b), self.card = self.card, None
                self.put(title, d, a, b, "button", editing=(title, d, a, b))
                return True
            x, y, w, h = item.screen_rect
            if any(e[0] in item.name for e in self.entries):
                w = max(w, 201)  # a column of the week is narrower than what EventWindow takes for an event
            return super().press(SimpleNamespace(role=item.role, name=item.name, screen_rect=(x, y, w, h), ref=ref))
        self.pressed.append(str(ref))
        if ref == "when" and self.new["kind"] == "quick":
            self.new["kind"] = "button"  # the quick form opens its fields
        elif ref == "when" and self.picks:
            self.month = self.new["day"].replace(day=1)
        elif ref == "next month":
            self.month = (self.month + timedelta(days=32)).replace(day=1)
        elif isinstance(ref, date):
            self.new["day"], self.month = ref, None
        elif ref == "Save":
            assert not self.guests_in, "Send must never be pressed"
            if self.saves:
                self._store()
        elif ref == "head":
            raise AssertionError("the calendar behind the form must never be pressed")
        return True

    def _store(self) -> None:
        f, self.new, self.month = self.new, None, None
        self.entries = [e for e in self.entries if e != f["editing"]]
        day = f["day"] if f["editing"] else self.lands or f["day"]
        off = 0 if f["editing"] else getattr(self, "off", 0)
        self.entries.append((f["title"], day, f["a"] + off, f["b"] + off))
        self.selected = None

    def fill(self, item, text):
        if self.new is None:
            return super().fill(SimpleNamespace(ref=item.ref[1] if isinstance(item.ref, tuple) else item.ref), text)
        ref = item.ref[1]
        if self.dead_fields:
            return None
        if ref == "day":
            order = {"en": "%m/%d/%Y", "nl": "%d-%m-%Y"}.get(self.lang, "%d/%m/%Y")
            self.new["day"] = datetime.strptime(text, order).date()
        elif ref == "a":
            at = next(m for m in range(1440) if clock(m, self.lang).replace(" ", "") == text.replace(" ", ""))
            self.new["a"], self.new["b"] = at, self.new["b"] + at - self.new["a"]
        return None

    def leave(self, item):
        if self.new is None:
            super().leave(item)

    def show(self, item):
        return super().show(item)

    def value(self, item):
        """What one field of the form holds, asked of that field alone (``page`` gives names only)."""
        if self.new is None:
            return None
        ref = item.ref[1] if isinstance(item.ref, tuple) else item.ref
        return next((value for role, _name, value, _rect, key in self._form() if key == ref and role != "button"), None)


class TeamsApp:
    """Teams with one or more windows; also the hands, which act in the window an item is from."""

    def __init__(self, *windows: TeamsWindow, new_window: TeamsWindow | None = None):
        self.windows, self.new_window = list(windows), new_window  # new_window: where a link opens its form
        self.uia = self

    def list(self):
        return [SimpleNamespace(hwnd=w.hwnd, app="ms-teams", title="Calendar | Microsoft Teams", own=False) for w in self.windows]

    def open_link(self, uri, _progid):
        if "/l/entity/" in uri:
            self.windows[0].link(uri)
            return True, ""
        if self.new_window is not None:
            self.new_window.link(uri)
            self.windows.insert(0, self.new_window)
        else:
            self.windows[0].link(uri)
        return True, ""

    def of(self, hwnd):
        return next((w for w in self.windows if w.hwnd == hwnd), None)

    def page(self, hwnd=0, page_only=False):
        w = self.of(hwnd)
        out = w.page(hwnd, page_only) if w is not None else PageItems(error="The window is closed or minimised.")
        return out

    def fields(self, hwnd):
        w = self.of(hwnd)
        return w.fields(hwnd) if w is not None else []

    def press(self, item):
        w = item.ref[0]
        done = w.press(item)
        if w is self.new_window and w.new is None:  # its own window closes, and the event is on the calendar
            self.windows.remove(w)
            self.windows[0].entries += w.entries
            w.entries = []
        return done

    def fill(self, item, text):
        item.ref[0].fill(item, text)

    def leave(self, item):
        (item.ref[0] if isinstance(item.ref, tuple) else self.windows[0]).leave(item)

    def value(self, item):
        window = item.ref[0] if isinstance(item.ref, tuple) else None
        return window.value(item) if hasattr(window, "value") else None

    def show(self, item):
        return item.ref[0].show(item)

    def scroll(self, area, percent=None):
        return area.ref[0].scroll(area, percent)

    def front(self, hwnd):
        return True

    def close(self):
        pass
