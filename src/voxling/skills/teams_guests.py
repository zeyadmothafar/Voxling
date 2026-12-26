"""Guests for an event that is in Teams already (office.calendar_event, action "change" with ``attendees``).

On 25 Dec 2026 "add someone to the event in my Teams calendar" was answered with "not built", while a new event could have
guests from the start. The event is found, asked about and opened as every other change there (``calendar_change``); here
is what is new:

1. **The guest card** (``planned``): who they are, by a typed or said address or a name in Settings > People. Only its own
   Yes button approves it (``guests.settle``), as everywhere.
2. **Fill** (``Event.fill_in``): the event's own form, opened from its card; each address goes into the attendees field, and
   becomes a guest by the list's own entry for exactly that address, else by Enter. A guest counts only once the form
   names that very address outside its fields (or the name on the entry that held it) and the field is empty again.
3. **The question before it is sent** (``_asked``): saving an event with guests sends them an update in Teams, whatever
   its button is called, so the button counts as a Send: always asked about, under every setting, naming the guests and
   saying that the people already in it may be told too. One yes covers this event and these guests for ten minutes
   (``core.guest_field``). A no takes everything back: the form is shut without saving.
4. **Send** (``Event.send``): the form is read again from the start; it must be what the user said yes to.
5. **Look again** (``Event.read_back``): the event is found on the calendar and its guests are read from its card, else
   from its page. "Added" is said only when the guest was seen there.

No mouse, ever: the controls' own actions, and for the attendees field keys posted to the very control that was read to
have the focus a moment before. The real form's attendees box is no field but a group the page made itself
(``Event._box_group``): it is typed in, and never filled, because that would take out the guests who are in it. Anything that does not read as expected ends it with nothing sent, and no screen job goes
on from it.

What the real Teams calls these controls is known only in part (docs/fix-log.md): the names are matched in five languages,
and a form that shows no attendees field Voxling knows is left as it was.

The log gets structure only: never a title, a name or an address.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable

from voxling.core import guest_field
from voxling.core.text import N_, fmt, join

from . import calendar_change as ch
from . import calendar_check as cc
from . import event_form, events, guests, spoken_address
from . import google_calendar as gc
from .base import SkillContext, SkillResult
from .when import normalize, shown

log = logging.getLogger("voxling.skills.teams_guests")

APPS = ch.TEAMS
FILL_S, EACH_S, FILL_MOST_S = 18.0, 4.0, 30.0  # opening the form, and so much more for each guest, up to so long
SEND_S = 15.0  # reading it again, pressing its button and seeing it close
BACK_S = 10.0  # opening the saved event to read its guests
SHUT_S = 6.0  # leaving the form without saving
PICK_S = 1.5  # the list under the attendees field: a directory answers later than the field
GUEST_S = 2.5  # an address in the field becoming a guest

SENDS = N_("Teams sends them the invitation when the event is saved. Voxling asks you once more right before that.")  # tr: on the card that lists the guests to add to an event in Microsoft Teams
GOES_OUT = N_("\"{title}\", {when}: Teams sends the invitation to {guests}.")  # tr: a question before a calendar event is sent; {title} is the event, {guests} are email addresses
IF_OTHERS = N_("If other people are in it already, they may be told about the change too.")  # tr: under the same question, when Voxling could not see other people in the event
THEIRS = N_("Someone else made this meeting, so only they can add guests to it.")  # tr: why a step did not work
NOT_CONFIRMED = N_("Voxling sent the change, but could not see the guest on the event.")  # tr: why a step did not work

_w = ch._words
_SEND = _w("send|send update|send updates|send invite|send invitation|save and send|save|save changes",
           "إرسال|إرسال التحديث|إرسال تحديث|إرسال الدعوة|حفظ وإرسال|حفظ",
           "enviar|enviar actualización|enviar actualizaciones|enviar invitación|guardar y enviar|guardar",
           "envoyer|envoyer la mise à jour|envoyer une mise à jour|envoyer les mises à jour|envoyer l'invitation|"
           "enregistrer et envoyer|enregistrer",
           "verzenden|update verzenden|updates verzenden|uitnodiging verzenden|opslaan en verzenden|opslaan")
# What shuts the form without saving. Never "Cancel" alone: on the user's own meeting it can cancel the meeting.
_SHUT = _w("close|back|go back", "إغلاق|رجوع", "cerrar|atrás|volver", "fermer|retour", "sluiten|terug")
_DISCARD = _w("discard|discard changes|don't save|don’t save|leave without saving", "تجاهل|تجاهل التغييرات|عدم الحفظ",
              "descartar|descartar cambios|no guardar", "ignorer|ignorer les modifications|ne pas enregistrer",
              "negeren|wijzigingen negeren|niet opslaan")
# The real question (the fifth real run, 26 Dec 2026) has no such button: "Discard changes", "Are you sure you want to discard changes to
# this event?", OK and Cancel. An OK is that answer only beside its own words (``discard_question``). The other languages' words are
# not from the real Teams: where they are others, nothing is answered.
OK = _w("ok|okay", "موافق", "aceptar", "ok|d'accord", "ok")
CANCEL = _w("cancel", "إلغاء", "cancelar", "annuler", "annuleren")
_THROWS = (r"discard (?:your |the |these )?changes|descartar (?:los |tus |sus )?cambios|"
           r"(?:ignorer|abandonner|annuler) (?:les |vos )?modifications|(?:de |uw |je )?wijzigingen (?:negeren|verwijderen|annuleren)|"
           r"(?:تجاهل|الغاء) (?:هذه )?التغييرات")
_ASKS_DISCARD = re.compile(
    rf"(?:(?:are you sure you want to|do you want to|(?:estas|esta) seguro de que (?:quieres|quiere|desea|deseas)|"
    rf"(?:voulez-vous|etes-vous sur de vouloir)|(?:weet u|weet je) zeker dat (?:u|je)|هل (?:انت متاكد من|تريد)(?: انك تريد)?) )?"
    rf"(?:{_THROWS})(?: (?:to|in|of) this (?:event|meeting)| (?:en|de) (?:este|esta) (?:evento|reunion)| (?:de|a) cet evenement|"
    rf" (?:in|van) deze gebeurtenis| wilt| علي هذا الحدث| في هذا الحدث)?")
_OPTIONAL = re.compile(r"optional|opcional|facultatif|optionele|اختياري")
# The form of an event that repeats says so. Not the bare "Repeat" or "Does not repeat", which every form has.
_REPEATS = re.compile(
    r"(?<!\w)(?:occurs every|repeats (?:every|daily|weekly|monthly|yearly)|(?:edit|view|open) (?:the )?series|part of a series|"
    r"se repite (?:cada|todos)|(?:editar|ver) (?:la )?serie|se répète (?:tous|toutes|chaque)|se repete (?:tous|toutes|chaque)|"
    r"(?:modifier|afficher) la serie|wordt elke|herhaalt (?:elke|zich)|reeks (?:bewerken|weergeven)|"
    r"يتكرر كل|تحرير السلسله|عرض السلسله)(?!\w)")
_ENTRY = ("row", "menuitem")  # an entry of a list reads as a row (``google_calendar.Page.offered``)
_BOXES = ("field", "combobox", "document")


def discard_question(items: list[Any]) -> tuple[Any, Any] | None:
    """(what throws the changes away, what goes back to the form) of Teams' own question with an OK and a Cancel; None for any
    other: its own text has to ask that, and there has to be one of each. The caller sees to it that a dialog is open."""
    texts = [ch.normalize(str(i.name or "")).strip(" .?!؟¿") for i in items if i.role == "text"]
    if not any(_ASKS_DISCARD.fullmatch(t) for t in texts):
        return None
    ok, cancel = ([i for i in items if i.role == "button" and i.enabled and ch._flat(i.name) in names] for names in (OK, CANCEL))
    return (ok[0], cancel[0]) if len(ok) == len(cancel) == 1 else None


class Hands(gc.Hands):
    """The window's hands, with keys that go to one control only: posted to the window that takes its keys, and only while
    the focus is read to be on that very control. No real keyboard, and no mouse."""

    def _target(self, item: Any) -> int:
        if self.focused(item) is not True:
            return 0
        try:
            target = int(self.uia.key_window(item) or 0)
        except Exception:  # noqa: BLE001
            return 0
        return target if target and self.focused(item) is True else 0  # once more, as near to the key as can be

    def enter_in(self, item: Any) -> bool:
        target = self._target(item)
        return bool(target) and self.enter(target)

    def inside(self, item: Any) -> list[dict[str, Any]]:
        """``item`` and what is in it, unnamed things too (``UIAElements.inside``): reads only."""
        return list(self.uia.inside(item))

    def escape_in(self, item: Any) -> bool:
        """Escape, for the box with the day and the times (``calendar_change._Window.fold``)."""
        return self._key_in(item, 0x1B)

    def tab_in(self, item: Any) -> bool:
        return self._key_in(item, 0x09)

    def _key_in(self, item: Any, vk: int) -> bool:
        from . import webmail

        target = self._target(item)
        return bool(target) and bool(webmail._post_keys_windows(target, [
            (msg, vk, webmail._key_lparam(vk, msg == webmail.WM_KEYUP)) for msg in (webmail.WM_KEYDOWN, webmail.WM_KEYUP)], ()))

    def write_in(self, item: Any, text: str, over: bool) -> bool:
        target = self._target(item)
        return bool(target) and self.write(target, text, over)


HANDS: Callable[[], Any] = Hands


@dataclass
class Form:
    """The filled form as the user is asked about it: what ``Event.send`` must find again."""

    added: list[str] = field(default_factory=list)
    there: list[str] = field(default_factory=list)  # asked for, and a guest already
    listed: set[str] = field(default_factory=set)  # every address on the form's window
    before: set[str] = field(default_factory=set)  # ... before the new guests
    shown: dict[str, str] = field(default_factory=dict)  # address -> the name of the entry that was picked for it
    others: bool = False  # other people are in it already
    people: list[str] = field(default_factory=list)  # who can be removed from it, as its Remove buttons name them
    items: Counter = field(default_factory=Counter)  # the window's controls, by kind and name
    opened_from: set | None = None  # ``_Window.form_before``
    boxed: bool = False  # its attendees field was read: it must be there, and empty, when the form is sent
    names: list[str] = field(default_factory=list)  # who is in it already, for the question before a move (``teams_move``)


class Event(ch._Window):
    """One event in Teams: its form filled with new guests, sent, and read back."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.edit_on_page = True
        self.hands = event_form._Read(self.hands, self.page_only, None)
        self.form = Form()
        self.group: Any = None  # the page's own attendees box, where it is no field (``_box_group``)
        self.asked = ""  # what showed after Send and did not go away, as the window words it (``question``)
        self.pills: list[str] = []  # who is in that box, as its things are named
        self.offers: set[tuple] = set()  # what the list under the field offered: an entry there is no guest

    # -- reading the form

    def own(self, items: list[Any]) -> list[Any]:
        """What came with the form, without what lies inside another of its boxes: an address in the description is no
        guest. The page itself can read as a box too; one that holds the attendees field is that."""
        fresh = self.new(items, self.form_before or set())
        box = self.box()
        rect = box.screen_rect if box is not None else (0, 0, 0, 0)
        around = [i.screen_rect for i in items if i.role in _BOXES and i.screen_rect[2] > 0
                  and i.screen_rect != rect and not (rect[2] and ch._within(rect, i.screen_rect))]
        return [i for i in fresh if i.role not in _BOXES and not any(ch._within(i.screen_rect, r) for r in around)]

    def box(self) -> Any:
        """The attendees field (the required ones), or None. Two that can be it: none."""
        if self.group is None:
            found = self._box_field()
            if found is not None:
                return found
        return self._box_group()

    def _box_group(self) -> Any:
        """The attendees box as the real Teams has it (25 Dec 2026): no field, but a group with the name, which takes the
        text itself or has one part, without a name, that does. Its guests are things in it. None: no such group, more than
        one, or nothing in it that says it takes text."""
        look = getattr(self.hands, "inside", None)
        if look is None:
            return None
        rows = look(self.group) if self.group is not None else []
        if not rows:
            self.group, self.pills = self._named_group(), []
            rows = look(self.group) if self.group is not None else []
        takers = [n for n, r in enumerate(rows) if r["takes"] and r["element"].role != "text"]
        takers = [n for n in takers if not any(u in takers for u in self._ups(rows, n))]
        if len(takers) != 1:
            return None
        me = takers[0]
        around = {me, *self._ups(rows, me)}

        def pill(n: int) -> bool:
            e = rows[n]["element"]
            return n not in around and e.role != "text" and bool(e.name) and guest_field.flat(e.name) not in guest_field.NAMES

        self.pills = [r["element"].name for n, r in enumerate(rows) if pill(n) and not any(pill(u) for u in self._ups(rows, n))]
        taker = rows[me]["element"]
        if taker.role in ("field", "combobox"):
            text = self.hands.value(taker) or ""
        else:  # what stands in it and belongs to no guest: typed, and not a guest yet
            text = " ".join(r["element"].name for n, r in enumerate(rows) if r["element"].role == "text" and me in self._ups(rows, n)
                            and not any(pill(u) for u in self._ups(rows, n)) and guest_field.flat(r["element"].name) not in guest_field.NAMES)
        return replace(taker, role="field", name=self.group.name, value=text.strip())

    @staticmethod
    def _ups(rows: list[dict[str, Any]], n: int) -> list[int]:
        """What row ``n`` is in, the nearest first."""
        out = []
        while (n := rows[n]["up"]) >= 0:
            out.append(n)
        return out

    def _named_group(self) -> Any:
        named = [i for i in self.read() if i.role == "group" and guest_field.flat(i.name) in guest_field.NAMES]
        named = [i for i in named if not _OPTIONAL.search(normalize(i.name))] or named
        inner = [i for i in named if not any(o is not i and ch._within(o.screen_rect, i.screen_rect) and
                                             o.screen_rect[2] * o.screen_rect[3] < i.screen_rect[2] * i.screen_rect[3] for o in named)]
        return inner[0] if len(inner) == 1 else None

    def wake(self) -> Any:
        """The attendees field, where its group shows one only once it has the focus: the group is given it by UI
        Automation's own SetFocus, no click and no key. None: there is none then either."""
        box = self.box()
        if box is None and self.group is not None:
            self.hands.leave(self.group)
            box = self.wait(self.box, ch.FILL_S)
        return box

    def _box_field(self) -> Any:
        found = []
        for e in self.hands.fields(self.hwnd):
            if e.role not in ("field", "combobox") or getattr(e, "secure", False):
                continue
            name = guest_field.flat(e.name)
            if name in guest_field.NAMES or any(name.startswith(n + " ") for n in guest_field.NAMES if " " in n):
                found.append(e)
        found = [e for e in found if not _OPTIONAL.search(normalize(e.name))] or found
        inner = [e for e in found if not any(o is not e and ch._within(o.screen_rect, e.screen_rect) and
                                             o.screen_rect[2] * o.screen_rect[3] < e.screen_rect[2] * e.screen_rect[3] for o in found)]
        return inner[0] if len(inner) == 1 else None

    def holds(self, box: Any) -> str:
        """The text in the attendees field; "" when it only shows its own name or state."""
        text = box.value
        if self.group is not None:
            return guest_field.typed_in(_With(box.name, text))  # read with it: what is no guest's (``_box_group``)
        if not text and hasattr(self.hands, "value"):  # read from the page: names only (``event_form._from_page``)
            try:
                text = self.hands.value(box)
            except Exception:  # noqa: BLE001
                text = None
        return guest_field.typed_in(_With(box.name, text))

    def naming(self, items: list[Any], address: str) -> list[Any]:
        """What on the form names that guest, beside its boxes and the list under the field."""
        also = self.form.shown.get(address.casefold(), "")
        return [i for i in self.own(items) if (i.role, i.name) not in self.offers and gc.names_guest(i.name, address, also)]

    def open_form(self) -> bool:
        """Is the event's form still there? Also when all that shows of it is the box with its times."""
        return bool({"title", "start time"} & set(ch._form_fields(self.hands.fields(self.hwnd)))) or self.box() is not None

    def dialog_open(self) -> bool:
        """Does the window say that a dialog is open in it? False also when it can't be asked."""
        tell = getattr(self.hands, "dialogs", None)
        return bool(tell(self.hwnd, self.page_only)) if callable(tell) else False

    def addresses(self, items: list[Any]) -> set[str]:
        return {a for i in self.own(items) for a in gc.addresses_in(i.name)}

    def people(self, items: list[Any]) -> list[str]:
        """What the form's "Remove <someone>" buttons say (a guest who shows by a name alone has one too), and who is in a
        box the page made itself."""
        return sorted(self.pills) + sorted(i.name for i in self.own(items) if i.role == "button" and ch._REMOVE_ONE.match(ch._flat(i.name)))

    # -- filling it

    def fill_in(self, start: datetime, title: str, wanted: list[str]) -> str:
        """The form with the new guests in it, unsaved: "ready", "same" when all of them were guests already and nothing
        else changes, "series" when it repeats and that was not asked about. Raises ``Stuck``."""
        found, _read = self.filled(start, title)
        if found is None:
            return "series"
        if self.says_series():
            return "series"
        if self.plan.get("which") == "all" and not self.chose:
            raise ch.Stuck("Teams did not offer to change every event of the series, only this one")
        if self.wake() is None:
            raise ch.Stuck("its form shows no attendees field that Voxling knows")
        items = self.read()
        if self.holds(self.box()):
            raise ch.Stuck("its attendees field holds text already that nobody has added")
        form = self.form
        form.opened_from, form.boxed = self.form_before, True
        form.before = self.addresses(items)
        # (The organiser's own line, which says so, is the user's: nobody else.)
        theirs = {a for i in self.own(items) if not guests._marks_organiser(i.name) for a in gc.addresses_in(i.name)}
        form.others = found.guests or bool(theirs) or bool(self.pills) or bool(
            ch._page_guests(self.new(items, self.form_before or set()), [e for e in self.hands.fields(self.hwnd)
                                                                         if e.role in ("field", "combobox") and self.holds(e)], self.title))
        for address in wanted:
            (form.added if self.add_guest(address) else form.there).append(address)
            strangers = {a for a in self.addresses(self.read()) - form.before
                         if not any(spoken_address.same(a, b) for b in wanted)}
            if strangers:
                raise ch.Stuck("its form lists someone after that whom nobody asked for")
        if not form.added and ch._unchanged(self.plan):
            return "same"
        self.until(self.button, GUEST_S)  # the real form has no Send before something was changed in it
        self.right(start, title)
        now = self.read()
        form.listed, form.people = self.addresses(now), self.people(now)
        form.items = Counter((i.role, i.name) for i in now)
        if self.button(now) is None:
            raise ch.Stuck("its form shows no one Send or Save that Voxling can press")
        return "ready"

    def says_series(self) -> bool:
        """The form of an event that repeats, when the user was not asked which of them is meant."""
        items = self.read()
        return not self.plan.get("which") and any(
            _REPEATS.search(normalize(i.name)) for i in self.new(items, self.form_before or set())
            if normalize(i.name) != normalize(self.title))

    def right(self, start: datetime, title: str) -> None:
        """The form reads as it should: its name, its start (and its end where that changes), every guest, and nothing left in
        the field. Else ``Stuck``."""
        if self.reads_right(start, title)[0] is not True:
            raise ch.Stuck("its form does not read as the event that was opened")
        items, box = self.read(), self.box()
        if self.form.boxed and (box is None or self.holds(box)):
            raise ch.Stuck("its attendees field is not empty, or can't be read any more")
        if not all(self.naming(items, a) for a in [*self.form.added, *self.form.there]):
            raise ch.Stuck("its form does not list every guest any more")

    def add_guest(self, address: str) -> bool:
        """True once the form lists the guest; False when it did already. Raises ``Stuck``: nothing is saved then."""
        items = self.read()
        if self.naming(items, address):
            return False
        before = Counter((i.role, i.name) for i in items)
        self.offers = set()

        def typed() -> Any:
            box = self.box()
            return box if box is not None and gc.same_address(self.holds(box), address) else None

        # A box of the page's own is only ever typed in: text that is put in it takes the place of the guests who are there.
        for keys in (True,) if self.group is not None else (False, True):
            if keys:  # once more, key by key: a page can show what was put in a field without having heard of it
                box = self.focus_on()
                if box is None or self.group is not None and self.holds(box) or not self.hands.write_in(box, address, bool(self.holds(box))):
                    break
            else:
                self.hands.fill(self.box(), address)
            if self.wait(typed, ch.FILL_S) is not None and self.becomes_guest(address, before, typed):
                return True
        if typed() is not None and self.others(self.read(), before, address):
            raise ch.Stuck("the list under its attendees field offers other people than this address, so Enter was not pressed "
                           "(it could take one of them)")
        raise ch.Stuck("the address did not become a guest in its attendees field" if typed() is not None else
                       "its attendees field did not take the address")

    def wait(self, ready: Callable[[], Any], seconds: float) -> Any:
        end = min(self.end, time.monotonic() + seconds)
        while True:
            if self.stop is not None and self.stop.is_set():
                raise ch.Stuck("it was stopped")
            got = ready()
            if got or time.monotonic() >= end:
                return got or None
            time.sleep(ch.GAP_S)

    def focus_on(self) -> Any:
        """The attendees field with the focus read to be in it, or None."""
        box = self.box()
        if box is None:
            return None
        if self.hands.focused(box) is not True:
            self.hands.leave(box)  # ``leave`` puts the focus on what it is given

        def on() -> Any:
            now = self.box()
            return now if now is not None and self.hands.focused(now) is True else None

        return self.wait(on, ch.FILL_S)

    @staticmethod
    def fresh(now: list[Any], before: Counter) -> list[Any]:
        """What is there more often than before, by kind and name: things that only moved are none."""
        left, out = Counter(before), []
        for i in now:
            if left[(i.role, i.name)] > 0:
                left[(i.role, i.name)] -= 1
            else:
                out.append(i)
        return out

    def others(self, now: list[Any], before: Counter, address: str) -> list[Any]:
        """Entries of the list under the field that are not exactly this address: Enter could take one of them."""
        return [i for i in self.fresh(now, before) if i.role in _ENTRY and i.enabled and i.name.strip()
                and gc.addresses_in(i.name) != {address.casefold()}]

    def offered(self, now: list[Any], before: Counter, address: str) -> Any:
        """The one entry that holds exactly this address and no other."""
        fits = [i for i in self.fresh(now, before) if i.enabled and gc.addresses_in(i.name) == {address.casefold()}]
        rows = [i for i in fits if i.role in _ENTRY] or [i for i in fits if i.role == "button"]
        return rows[0] if len(rows) == 1 else None

    def becomes_guest(self, address: str, before: Counter, typed: Callable[[], Any]) -> bool:
        for way in ("pick", "enter"):
            if way == "pick":
                option = self.until(lambda now: self.offered(now, before, address), PICK_S)
                if option is None:
                    continue
                self.offers |= {(i.role, i.name) for i in self.fresh(self.page.items, before) if i.role in _ENTRY}
                self.offers.add((option.role, option.name))
                if self.hands.press(option) is False:
                    continue
                name = " ".join(w for w in re.split(r"[\s<>(),;]+", option.name) if w and not gc.same_address(w, address))
            else:
                if self.others(self.read(), before, address):
                    return False
                box = self.focus_on()
                # Read again right before the key: Enter with nothing typed, or anywhere else, can send the form.
                if box is None or typed() is None or not self.hands.enter_in(box):
                    continue
                name = ""
            if self.until(lambda now, n=name: self.is_guest(now, before, address, n), GUEST_S):
                return True
            if typed() is None:
                raise ch.Stuck("the address left its attendees field, and the form does not list it as a guest")
        return False

    def is_guest(self, now: list[Any], before: Counter, address: str, picked: str) -> bool:
        """The field is empty and the form names exactly this address, or, after a pick, the name on the entry that held
        it. Nothing else is proof."""
        box = self.box()
        if box is None or self.holds(box):
            return False
        if self.naming(now, address):
            return True
        if picked:
            fresh = {id(i) for i in self.fresh(now, before)}
            for i in self.own(now):
                head = re.split(r",| \(", " ".join(i.name.split()))[0].strip()
                if id(i) in fresh and (i.role, i.name) not in self.offers and len(head) > 1 \
                        and (normalize(picked) + " ").startswith(normalize(head) + " "):
                    self.form.shown[address.casefold()] = head
                    return True
        return False

    # -- sending it, or not

    def button(self, items: list[Any]) -> Any:
        """The form's one button that sends or saves it; None when there is none, or more than one.

        The real form's Send is in two parts with one name (25 Dec 2026): the button, and beside it the one that opens its
        options, which is never pressed. They are told by their own actions: the first is pressed, the other opens."""
        found = [i for i in self.new(items, self.form_before or set()) if i.role in ("button", "menuitem") and i.enabled
                 and ch._flat(i.name) in _SEND]
        tell = getattr(self.hands, "patterns", None)
        if tell is not None:
            acts = [set(tell(i)) for i in found]
            found = [i for i, can in zip(found, acts) if "ExpandCollapse" not in can and ("Invoke" in can or len(found) == 1)]
        return found[0] if len(found) == 1 else None

    def question(self, before: Counter) -> str:
        """What is there since Send was pressed, while the form is still open or the calendar is not back: the words of it, for
        the user. Nothing in it is ever pressed: who is told, and how, is for them to say. "" when nothing new shows."""
        now = self.read()
        if not self.open_form() and cc.view_of(self.page, events.NOW().date()) is not None:
            return ""  # the calendar is there: the form closed, and whatever is new is the calendar's
        fresh = [i for i in self.fresh(now, before) if i.role in ("text", "button", "radio", "checkbox", "link", "menuitem") and i.name.strip()]
        if not any(i.role != "text" for i in fresh):
            return ""
        log.info("teams guests: %d new thing(s) showed after Send, %d to press; none was pressed", len(fresh),
                 sum(1 for i in fresh if i.role != "text"))
        return " / ".join(dict.fromkeys(" ".join(i.name.split())[:80].replace('"', "'") for i in fresh))[:300]

    def send(self, start: datetime, title: str) -> bool:
        """The form that the user said yes to, sent. Read again from the start: they had time to change it. True when it
        closed; False when it is still open after the press, or something asks there (``asked``). Raises ``Stuck`` with
        nothing pressed."""
        self.form_before = self.form.opened_from
        items = self.read()
        self.right(start, title)
        if self.addresses(items) != self.form.listed or self.people(items) != self.form.people:
            raise ch.Stuck("its form lists other people now than the ones that were asked about")
        asks = [i for i in self.fresh(items, self.form.items) if i.role == "button"
                and ch._flat(i.name) in ch._KEEP | ch._AGREE | _DISCARD]
        if asks:
            raise ch.Stuck("a question of Teams is open over its form")
        button = self.button(items)
        if button is None:
            raise ch.Stuck("its form shows no one Send or Save that Voxling can press")
        was = Counter((i.role, i.name) for i in items)
        self.commit(button, "Send")
        closed = bool(self.wait(lambda: not self.open_form(), ch.FORM_S))
        if closed:  # the calendar takes a moment to be drawn again
            self.until(lambda _now: cc.view_of(self.page, events.NOW().date()) is not None, ch.OPEN_S)
        self.asked = self.question(was)  # a question can also hide the form it is about
        closed = closed and not self.asked
        log.info("teams guests: the form was sent (a %s of %d word(s)); it %s", button.role, len(button.name.split()),
                 "closed" if closed else "is still open")
        return closed

    def leave(self) -> str:
        """The form shut with nothing saved, by its own Close or Discard: "" when it is gone, else how it was left. It
        answers one question only, the app's "discard the changes?", with its Discard, or its OK (``discard_question``)."""
        if self.form_before is None:
            return ""

        def there() -> bool:  # its form, or its page as one to read (which has no fields): the calendar is not back yet
            return self.open_form() or cc.view_of(self.page, events.NOW().date()) is None or self.dialog_open()

        seen: Counter = Counter()
        try:
            self.fold()  # the box with the times hides the form's own Close
            for names in (_SHUT, _DISCARD, _DISCARD):
                now = self.read()
                if not there():
                    return ""
                hits = [i for i in self.new(now, self.form_before) if i.role == "button" and i.enabled and ch._flat(i.name) in names]
                asked = {id(i) for i in self.fresh(now, seen)} if seen else set()
                hit = next((i for i in hits if id(i) in asked), None) or (hits[0] if hits else None)  # its question's own first
                question = discard_question(now) if self.dialog_open() else None
                hit = question[0] if question is not None else hit
                seen = Counter((i.role, i.name) for i in now)
                if hit is None or self.hands.press(hit) is False:
                    continue
                if self.until(lambda _now: not there(), ch.OPEN_S / 2):
                    return ""
            if not self.open_form():
                if not self.dialog_open():
                    return ""
                log.info("teams guests: a dialog stands over the form, which was left open, unsaved")
                return "a dialog of Teams is still open there, and nothing was saved: the user closes it without saving"
            # It stays: the new guests come out again, so that nobody sends it to them by a later Save.
            out = [self.take_out(a) for a in self.form.added]
            box = self.box()
            if box is not None and self.holds(box) and self.group is None:
                self.hands.fill(box, "")
        except ch.Stuck:
            out = [False]
        log.info("teams guests: the form could not be shut and was left open, unsaved")
        return "its form is still open and NOT saved" + ("" if all(out) and out else
                                                         ", and the new guest may still be in it") + ": the user closes it without saving"

    def take_out(self, address: str) -> bool:
        """The guest out of the unsaved form again, by the Remove that names exactly them. True when the form does not
        list them any more."""
        also = self.form.shown.get(address.casefold(), "")
        mine = [i for i in self.own(self.read()) if i.role == "button" and gc.remove_kind(i.name, address, also) == "named"]
        if len(mine) == 1:
            self.hands.press(mine[0])
        elif not mine and self.box() is not None and len(self.pills) == 1 and gc.names_guest(self.pills[0], address, also):
            # A box of the page's own whose guests have no Remove, with this one guest and nobody else in it: emptied.
            box = self.focus_on()
            if box is not None and len(self.pills) == 1:
                self.hands.write_in(box, "", True)
        return bool(self.until(lambda now: not self.naming(now, address), GUEST_S))

    # -- afterwards

    def read_back(self) -> list[str] | None:
        """What the saved event says of its guests: its card, and its own page where the card does not name them all. The
        page is shut again. None when neither could be read."""
        try:
            card = self.open()
        except ch.Stuck:
            return None
        lines = [i.name for i in card if i.role not in _BOXES and i.name.strip()]
        also = self.form.shown
        wanted = [*self.form.added, *self.form.there]
        if all(any(gc.names_guest(line, a, also.get(a.casefold(), "")) for line in lines) for a in wanted):
            return lines
        way = ch._pick(card, ch._OPEN) or ch._pick(card, ch._EDIT)
        if way is None:
            return lines
        self.form_before = self.keys(self.read())
        self.offers = set()
        if self.hands.press(way) is False:
            return lines
        self.until(lambda now: all(self.naming(now, a) for a in wanted), ch.FORM_S / 2)
        lines += [i.name for i in self.own(self.read()) if i.name.strip()]
        if self.leave():
            log.info("teams guests: the event's page that was opened to read its guests is still open; nothing was changed on it")
        return lines


@dataclass
class _With:
    name: str
    value: Any


@dataclass
class Came:
    """What came of one stretch of work in the window."""

    state: str  # ready | same | series | stuck | sent | open
    why: str = ""  # stuck: why; open: what Teams shows after Send
    left: str = ""  # how the form was left, "" when it is shut
    form: Form = field(default_factory=Form)
    look: Any = None  # after sending: what the calendar shows (``cc.Look``)
    lines: list[str] | None = None  # ... and what the event says of its guests


# --------------------------------------------------------------------------- the plan


def planned(plan: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """The plan of a change that adds guests, with the guest card that goes with its question; or why it can't be done."""
    label = events.LABELS.get(plan["app"], "Teams")
    who = f"{ch._what(plan)} in {label}"
    if plan.get("invited"):
        return ch._error(f"Nothing was changed: {who} is a meeting that someone else made, and only its organiser adds guests. "
                         "Do not go on with a screen job for this: tell the user.", THEIRS, app=plan["app"], found=True, reason="theirs")
    if int(plan.get("copies") or 1) > 1:
        return ch._error(f"Nothing was changed: {who} is there {plan['copies']} times at that very time, so it can't be told which "
                         "one is meant. Do not go on with a screen job for this: tell the user, and ask them to give one of them "
                         "another name or time.", ch.NOT_CHANGED, app=plan["app"], found=True, reason="copies")
    guests.log_found(guests.of(plan), "a change in Teams")
    plan.update(guests.found(guests.of(plan), emails=False, notice=(SENDS, ch.ALSO_TOLD) if plan.get("guests") else (SENDS,),
                             scope=guests.scope(ctx, plan)))
    left = {k: plan.pop(k) for k in ("remove", "new_place", "new_details") if k in plan}
    if left:
        plan["left"] = left
    return plan


# --------------------------------------------------------------------------- the run


def _event(hands: Any, plan: dict[str, Any], stop: threading.Event, seconds: float, form: Form | None = None) -> Event:
    hands.front(plan["hwnd"])
    out = Event(hands, plan["hwnd"], plan, plan["page_only"], stop, seconds=seconds)
    if form is not None:
        out.form, out.form_before = form, form.opened_from
    return out


def _shut(event: Event) -> str:
    event.end = time.monotonic() + SHUT_S
    return event.leave()


def _fill(plan: dict[str, Any], start: datetime, title: str) -> Callable[[Any, threading.Event], Came]:
    def work(hands: Any, stop: threading.Event) -> Came:
        event = _event(hands, plan, stop, min(FILL_MOST_S, FILL_S + EACH_S * len(plan["add"])))
        try:
            state, why = event.fill_in(start, title, list(plan["add"])), ""
        except ch.Stuck as exc:
            state, why = "stuck", str(exc)
        return Came(state, why, "" if state == "ready" else _shut(event), event.form)

    return work


def _leave(plan: dict[str, Any], form: Form) -> Callable[[Any, threading.Event], str]:
    return lambda hands, stop: _shut(_event(hands, plan, stop, SHUT_S, form))


def _send(plan: dict[str, Any], start: datetime, title: str, form: Form) -> Callable[[Any, threading.Event], Came]:
    def work(hands: Any, stop: threading.Event) -> Came:
        event = _event(hands, plan, stop, SEND_S, form)
        try:
            closed = event.send(start, title)
        except ch.Stuck as exc:
            if not event.sent:
                return Came("stuck", str(exc), _shut(event), form)
            closed = not event.open_form()
        if not closed:
            return Came("open", why=event.asked, form=form)
        day, at = start.date(), f"{start:%H:%M}"
        got = cc.look(hands, plan["hwnd"], title, day, at, page_only=plan["page_only"], fresh=True, stop=stop)
        lines = None
        if got.state == "found":
            after = {**plan, "title": title, "day": day.isoformat(), "at": at, "card": None}
            lines = _event(hands, after, stop, BACK_S, Form(added=form.added, there=form.there, shown=form.shown)).read_back()
        return Came("sent", form=form, look=got, lines=lines)

    return work


async def _asked(plan: dict[str, Any], start: datetime, title: str, form: Form) -> bool:
    """The question before the event is sent. No way to ask is a no."""
    from voxling.core import guest_card

    from . import runner

    everyone = sorted({a.casefold() for a in [*form.added, *form.there]} | form.listed)
    # Whether others are in it stands in the question, so it is part of what a yes covers.
    key = ("teams event", plan["hwnd"], normalize(title), start.isoformat(), form.others)
    guest_card.remember(everyone)
    if guest_field.covered(key, everyone):
        return True
    ask = runner.ASK.get()
    if ask is None:
        return False
    words = fmt(GOES_OUT, title=ch._short(title), when=shown(start), guests=guest_field.named(form.added or everyone))
    parts = [words, ch.ALSO_TOLD if form.others else IF_OTHERS]
    if not await ask(ch.NAME, guest_field.ASK_SEND, join(*parts)):
        return False
    guest_field.cover(key, everyone)
    return True


async def add(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any]) -> SkillResult:
    """The approved guests on the event, with its new name and time when they change too (``calendar_change._change``)."""
    start, title = datetime.fromisoformat(plan["new_start"]), plan["new_title"]
    label, what = events.LABELS.get(plan["app"], "Teams"), ch._what(plan)
    began = time.monotonic()
    data = {**data, "added": [], "sent": False}
    came = await ch._in_window(_fill(plan, start, title), HANDS)
    log.info("teams guests: the form: %s in %.1f s; %d new, %d there already, others in it: %s", came.state,
             time.monotonic() - began, len(came.form.added), len(came.form.there), came.form.others)
    if came.state == "series":
        question = ch._late_question(plan, "series")
        ch._remember_question(ctx, action="change", app=plan["app"], title=plan["title"], kind="series", options=[ch._option(plan)],
                              question=question)
        return await ch.run({ch.PLAN: ch._ask(question, "it is a repeating event", dict(data))}, ctx)
    if came.state == "same":
        return SkillResult(True, f"Nothing to change in {what} in {label}: {_names(came.form.there)} already in it. Nothing was saved "
                           f"or sent.{_stands(came.left)}", data, verified=True, seen="the event's own form lists the guest")
    if came.state == "ready" and not await _asked(plan, start, title, came.form):
        from .runner import DECLINED_ERROR

        left = await ch._in_window(_leave(plan, came.form), HANDS)
        return SkillResult(False, f"Not changed: Voxling asked before sending {what} to its guests, and did not get a yes. Nothing was "
                           f"saved, and nobody was told.{_stands(left)} Do not try again and do not go on with a screen job: tell the "
                           "user.", {**data, "reason": "declined"}, error=DECLINED_ERROR)
    if came.state == "ready":
        came = await ch._in_window(_send(plan, start, title, came.form), HANDS)
    if came.state == "stuck":
        return SkillResult(False, f"Not changed: {came.why}. Nothing was saved, and nobody was told.{_stands(came.left)} Do NOT go on "
                           "with a screen job for this and do not try again: tell the user what happened, and that the guest is not "
                           "on the event.", {**data, "reason": "stuck"}, error=ch.NOT_CHANGED)
    return _after(plan, ctx, data, came, start, title, label)


def _names(addresses: list[str]) -> str:
    return f"{ch._listed(addresses)} {'are' if len(addresses) > 1 else 'is'}"


def _stands(left: str) -> str:
    return f" But {left}: tell them so." if left else ""


def _after(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any], came: Came, start: datetime, title: str,
           label: str) -> SkillResult:
    """What is said once the form's button was pressed: only what was seen on the event afterwards."""
    form, what = came.form, ch._what(plan)
    added = ch._listed(form.added)
    if came.state == "open":
        # A question can hide the form it is about, so "still open" is said only where nothing else shows.
        now = f'and Teams now shows this instead of the calendar: "{came.why}". Voxling pressed nothing in it' if came.why else \
            "and its form is still open: Teams may be asking something there"
        return SkillResult(True, f"Voxling pressed Send for {what} in {label}, {now}. It could not be confirmed that "
                           f"{added or 'the change'} went in. Never say it is done: ask the user to look at Teams, and do not press "
                           "anything there for them.", {**data, "sent": None}, verified=None,
                           seen="Teams asks something after Send" if came.why else "the event's form is still open")
    data = {**data, "saved": True, "sent": True}
    cc.remember(ctx, plan["app"], title, start, minutes=int(plan.get("new_minutes") or plan["minutes"] or 0), saved=True)
    seen = cc.seen_text(came.look, title, start.date())
    if came.look.state in ("absent", "other_time"):
        return SkillResult(False, f"Sent the change to {what} in {label}, but the calendar does not show it as asked: {seen}. Tell the "
                           "user what the calendar shows; never say that the guest was added.", data, verified=False, seen=seen,
                           error=NOT_CONFIRMED)
    wanted = [*form.added, *form.there]
    compared = guests.compare(wanted, came.lines, before=form.before, shown_as=form.shown, beside=(title,))
    now = f' It is now "{title}" on {shown(start)}.' if not ch._unchanged(plan) else ""
    if compared.same:
        data["added"] = form.added
        there = f" {_names(form.there)} in it already." if form.there else ""
        return SkillResult(True, f"Added {added} to {what} in {label} and sent it, as the user agreed; Voxling opened the event again and "
                           f"it lists {'them' if len(form.added) > 1 else 'that guest'}.{now}{there} Tell the user the address in full, "
                           "so that they can correct it.", data, verified=True, seen=f"the event lists {ch._listed(wanted)}") if added else \
            SkillResult(True, f"Changed {what} in {label} and sent it to its guests, as the user agreed.{now}{there}", data,
                        verified=True, seen=seen)
    if compared.strangers:
        return SkillResult(False, f"Sent the change to {what} in {label}, but the event now lists {ch._listed(compared.strangers)}, whom "
                           "nobody approved. Tell the user exactly this, with each address in full.", data, verified=False,
                           seen="the event lists a guest nobody approved", error=ch.NOT_CHANGED)
    missing = compared.missing or compared.in_doubt
    why = ("the event could not be opened again to read its guests" if not compared.read else
           f"the event was opened again and does not show {ch._listed(missing)}" if missing else
           f"the event also lists {ch._listed(compared.others or compared.in_text)}, which may be the user's own address")
    return SkillResult(True, f"Sent {what} in {label} with {ch._listed(wanted)} in its form, as the user agreed, but it could not be "
                       f"confirmed: {why}.{now} Never say that the guest was added: tell the user that it was sent and could not be "
                       "confirmed, and to look at the event.", data, verified=None, seen=why)
