"""One yes for one action: what the user's yes to a risky step covers, and what it does not.

On 22 Dec 2026 one deletion on the screen was asked about four times: the screen model asked, Voxling's own safety
gate asked for the same click, and both asked again for the app's "Delete event?" dialog. A user who said yes to
'Delete "dummy event"' has answered all of that. ``Consent`` holds that one answer for one screen job.

A yes is bound to **a kind of step** (delete, send, pay, ...) and to **the thing** that was picked when it was given
("dummy event, 10:00 PM to 10:30 PM"). It covers:

* the very step that was asked about (the model's question and the gate's are one question);
* the app's own dialog that came up after it ("Delete event?" with its own Delete button), as long as nothing else was
  picked since;
* for a deletion, a retry of it while that same thing is still there. For anything else that acts on other people or
  on money, a retry only when the first try changed nothing at all on the screen: a message is never sent twice on
  one yes.

It covers nothing else: another kind of step, another thing, a thing that cannot be told, a payment dialog that names
an amount the question did not, more than ``MAX_USES`` steps, or anything ``YES_S`` seconds after the yes. It ends
when the thing is gone (the calendar may select the next event by itself, and Delete would then take that one), and
with the job.

``hand_over`` / ``take``: the calendar skill's yes, when its own way did not work and the same deletion goes on as a
screen job. It covers that one event, by its name and start time. When the skill had pressed its button for it already
(``pressed``), the event may be gone before the screen job begins: ``settle`` looks once more with the skill's own look, so
"there is no such event" is not told as a failure.

Pure Python, no Qt, no Windows. Nothing here is logged or kept: names of things on the screen stay in memory.
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from .safety import label_risk

YES_S = 120.0  # how long a yes lasts
MAX_USES = 5  # steps one yes covers after the one it was given for
DIALOG_S = 30.0  # for sending, paying and the like: the app's own dialog must come up this soon
LATE_DIALOG_S = 10.0  # ...and when the thing itself has gone from the screen already
SAFE_TO_RETRY = frozenset({"delete"})  # doing it again while the thing is still there harms nothing
OTHER = "other"  # a question of the model's own about a step no caption names a risk of

_AMOUNT = re.compile(r"(?:[$€£¥₹]\s?\d[\d.,]*|\d[\d.,]*\s?(?:[$€£¥₹]|usd|eur|gbp|sar|aed|egp|qar|kwd|ر\.س|د\.إ|جنيه|ريال))")

# Buttons of an app's own "are you sure?" dialog, folded (``fold``), in the languages Voxling speaks.
_DIALOG = frozenset({
    "yes", "no", "ok", "cancel", "don't delete", "dont delete", "keep", "keep it", "confirm", "continue",
    "نعم", "لا", "موافق", "الغاء", "تاكيد", "متابعه", "عدم الحذف",
    "si", "aceptar", "cancelar", "no eliminar", "confirmar", "continuar",
    "oui", "non", "annuler", "ne pas supprimer", "confirmer", "continuer",
    "ja", "nee", "annuleren", "niet verwijderen", "bevestigen", "doorgaan"})

# Controls that act on what is picked already, so pressing one picks nothing else.
_COMMANDS = frozenset({
    "more", "more options", "more actions", "options", "actions", "edit", "open", "close", "back", "details",
    "view details", "view event", "open event", "show more", "see more", "menu", "context menu", "...", "…",
    "المزيد", "مزيد من الخيارات", "خيارات اخري", "خيارات", "تحرير", "تعديل", "فتح", "اغلاق", "رجوع", "التفاصيل",
    "mas", "mas opciones", "opciones", "editar", "abrir", "cerrar", "atras", "detalles", "ver evento",
    "plus", "plus d'options", "autres options", "modifier", "ouvrir", "fermer", "retour", "details", "afficher l'evenement",
    "meer", "meer opties", "opties", "bewerken", "openen", "sluiten", "terug", "gebeurtenis weergeven"})
# Words a caption adds to its verb: "Delete event", "Send now", "Remove from calendar".
_NOUNS = frozenset(
    "event meeting message mail email item file files series appointment it this all now later the a from my calendar "
    "الحدث حدث الاجتماع اجتماع الرساله رساله العنصر الملف السلسله الكل الان من التقويم "
    "evento reunion mensaje correo elemento archivo serie todo ahora el la del de calendario "
    "evenement message courrier element fichier tout maintenant le l du d calendrier "
    "gebeurtenis afspraak vergadering bericht bestand reeks alles nu de het uit agenda".split())
_COMMAND_ROLES = frozenset({"menuitem", "combobox", "slider", "field"})

_ARABIC = str.maketrans("أإآٱىة", "اااايه")


def fold(text: Any) -> str:
    """Lower case, one space, no accents, marks or invisible characters: how two names are compared."""
    s = unicodedata.normalize("NFKD", str(text or "").casefold().replace("’", "'"))
    s = "".join(c for c in s if not unicodedata.combining(c) and unicodedata.category(c) != "Cf" and c != "ـ")
    return " ".join(unicodedata.normalize("NFC", s).translate(_ARABIC).split())


def is_command(name: str, role: str = "button") -> bool:
    """A control that does something to what is picked ("More options", a menu entry, "Delete event"), not a thing:
    an event called "Delete me" is one."""
    if role in _COMMAND_ROLES or fold(name) in _COMMANDS:
        return True
    return role in ("button", "link") and bool(label_risk(name)) and all(
        w in _NOUNS or label_risk(w) for w in re.findall(r"[^\W_]+", fold(name)))


def is_dialog_button(name: str, kind: str = "") -> bool:
    return fold(name) in _DIALOG or bool(kind and kind != OTHER and label_risk(name) == kind)


def amounts(text: str) -> frozenset[str]:
    """The amounts of money a text names."""
    return frozenset(re.sub(r"\s", "", m) for m in _AMOUNT.findall(str(text or "").casefold()))


@dataclass
class Yes:
    kind: str
    thing: str  # folded name of what it is about; "" = could not be told
    at: float
    step: int = 0  # the step it was given for
    uses: int = 0
    clock: str = ""  # handed over by the calendar skill: the event's start, HH:MM
    app: str = ""  # ... and the calendar it is in (``skills.events.APPS``)
    asked: str = ""  # the question's words (for the amounts in them)
    touched: bool = False  # another thing was picked since
    acted_at: float = 0.0  # when the last step it covered ran
    missed: bool = False  # that step changed nothing on the screen
    gone: bool = False  # the thing went from the screen after that step: it is done, but for a late dialog
    # Handed over by a skill:
    pressed: bool = False  # the skill's own press for it went to the app, and was not seen to work
    look: Callable[[], Awaitable[tuple[bool | None, str]]] | None = None  # is it done? (None: can't tell), what was seen
    skill: str = ""  # the skill, and its step in words, as the receipt has it
    step_text: str = ""

    async def settle(self) -> str:
        """After a job that did not get it done: what the skill's own look saw when it is done after all, else "". Only
        when something was pressed for it; a thing that was never there was not deleted."""
        if self.look is None or not (self.pressed or self.uses):
            return ""
        done, seen = await self.look()
        return seen if done is True else ""


@dataclass
class Consent:
    """The user's yes in one screen job, and what is picked on the screen now."""

    clock: Callable[[], float] = time.monotonic
    yes: Yes | None = None
    thing: str = ""  # the thing picked last, as the screen names it; "" = could not be told
    step: int = 0
    job: str = ""  # the job's own words, folded: which picked thing may be named in the question
    fresh: frozenset[tuple[str, str]] = field(default_factory=frozenset)  # (role, folded name) that came up last

    # ---- what happened on the screen

    def begin(self) -> None:
        """A new step of the model starts."""
        self.step += 1

    def picked(self, name: str, role: str = "button") -> None:
        """A step clicked ``name`` ("" when it could not be told). Pressing a command picks nothing else."""
        if (name or role in _COMMAND_ROLES) and is_command(name, role):
            return
        self.thing = " ".join(str(name or "").split())
        if self.yes is not None and not self._same(self.thing):
            self.yes.touched = True

    def lost(self) -> None:
        """What is picked now cannot be told (keys moved the selection)."""
        self.picked("")

    def looked(self, before: Iterable[Any], after: Iterable[Any], *, changed: bool) -> None:
        """The screen after a step: what came up, and whether a covered action has taken effect."""
        was = {(e.role, fold(e.name)) for e in before}
        now = [e for e in after if e.name]
        names = frozenset((e.role, fold(e.name)) for e in now)
        if not names:
            return  # the controls could not be read just now: that says nothing about what is there
        y = self.yes
        if y is None or y.step != self.step:
            self.fresh = (self.fresh & names) | (names - was)  # a dialog stays new while it waits for its answer
            return
        self.fresh = names - was
        y.missed = not changed
        if not changed or any(is_dialog_button(name, y.kind) for _role, name in self.fresh):
            return  # nothing happened yet, or the app asks its own question about it
        if not y.thing or not any(self._same(e.name) for e in now):
            y.gone = True  # done: the next deletion is another one

    def finished(self) -> bool:
        """What the user said yes to has just been done: the thing went from the screen with this very step."""
        return self.yes is not None and self.yes.gone and self.yes.step == self.step

    # ---- the yes

    def give(self, kind: str, question: str = "") -> None:
        self.yes = Yes(kind or OTHER, fold(self.thing), self.clock(), step=self.step, asked=question,
                       acted_at=self.clock())

    def named(self, name: str = "", role: str = "button") -> str:
        """The thing a command about to be pressed acts on, for the question ("dummy event, 10:00 PM to 10:30 PM"),
        or "" when what was picked last does not read like one."""
        if not self.thing or (name and not is_command(name, role)):
            return ""
        words = re.findall(r"\w+", fold(self.thing))
        known = set(re.findall(r"\w{3,}", self.job))
        return self.thing if len(words) > 2 or any(w in known for w in words) else ""

    def covers(self, kind: str, name: str = "", role: str = "button", *, around: str = "",
               strict: bool = False) -> bool:
        """Has the user already said yes to this step? ``name``/``role``: the control it presses; ``around``: the
        words that came up with it (for the amounts of a payment); ``strict``: the user wants to be asked in this
        app each time, so a yes is good for its own step only."""
        y, now = self.yes, self.clock()
        if y is None:
            return False
        if now - y.at > YES_S:
            self.yes = None
            return False
        kind = kind or OTHER
        if y.step == self.step:  # the same step, asked about by the model and by the gate
            return kind in (y.kind, "delete")  # (a yes to "cancel it and tell them" is one to pressing its Delete)
        if kind == OTHER and self._apps_question(name, role, y):
            kind = y.kind
        if kind != y.kind:
            return False
        if strict or y.kind == OTHER or y.uses >= MAX_USES:
            return False
        same = bool(y.thing) and bool(self.thing) and self._same(self.thing)
        if y.touched and not same:
            return False
        dialog = bool(name) and (role, fold(name)) in self.fresh and is_dialog_button(name, y.kind)
        if y.gone:
            ok = dialog and not y.touched and now - y.acted_at <= LATE_DIALOG_S
        elif y.kind in SAFE_TO_RETRY:
            ok = same or (dialog and not y.touched)
        elif y.missed:
            ok = not y.touched  # the first try did nothing at all
        else:
            ok = dialog and not y.touched and now - y.acted_at <= DIALOG_S
        if ok and y.kind == "pay" and amounts(around) - amounts(y.asked):
            return False
        if ok:
            y.uses += 1
            y.step, y.touched, y.gone, y.acted_at = self.step, False, False, now
        return ok

    def _apps_question(self, name: str, role: str, y: Yes) -> bool:
        """Is this the "Yes" of the app's own dialog about the step the user said yes to, whose button names no risk?
        Not when anything that came up with it names another one ("Send cancellation")."""
        return (y.kind != OTHER and (role, fold(name)) in self.fresh and is_dialog_button(name)
                and not any(label_risk(text) not in ("", None, y.kind) for _role, text in self.fresh))

    def _same(self, name: str) -> bool:
        y = self.yes
        if y is None or not y.thing:
            return False
        got = fold(name)
        if got == y.thing:
            return True
        if not y.clock:
            return False
        # From the calendar skill: the event's own name and its start, in the calendar's words for it.
        from ..skills.calendar_check import clocks_of, title_in

        if title_in(name, y.thing) != "exact":
            return False
        clocks = clocks_of(got.replace(y.thing, " ", 1))
        return not clocks or clocks[0] == y.clock


# --------------------------------------------------------------------------- from the calendar skill to a screen job

_handed: list[Yes] = []


def hand_over(kind: str, thing: str, start: str = "", *, app: str = "", pressed: bool = False,
              look: Callable[[], Awaitable[tuple[bool | None, str]]] | None = None, skill: str = "", step: str = "",
              clock: Callable[[], float] = time.monotonic) -> None:
    """The user said yes to this in a skill that then could not do it: the screen job that goes on with it does not
    ask again. ``app``, ``pressed``, ``look``, ``skill`` and ``step``: see ``Yes``."""
    _handed[:] = [Yes(kind, fold(thing), clock(), step=-1, clock=start, app=app, pressed=pressed, look=look, skill=skill,
                      step_text=step)] if thing and start else []


def take(job: str, *, clock: Callable[[], float] = time.monotonic) -> Yes | None:
    """The yes handed over for ``job`` (it must name the thing, and no other calendar than the one it is in), once."""
    if not _handed:
        return None
    y, text = _handed.pop(), fold(job)
    named = re.search(rf"(?<!\w){re.escape(y.thing)}(?!\w)", text) is not None
    return y if named and 0 <= clock() - y.at <= YES_S and not _elsewhere(y, text) else None


def _elsewhere(y: Yes, job: str) -> bool:
    """Does the job name another calendar than the one the yes was given for? The event of that name in Google Calendar is
    not the one in Teams. "Teams" also names Teams in the browser: which event it is, is checked on the screen."""
    if not y.app:
        return False
    from ..skills.events import named_in

    said = named_in(re.sub(rf"(?<!\w){re.escape(y.thing)}(?!\w)", " , ", job))
    return bool(said) and said.split("_")[0] != y.app.split("_")[0]


def drop() -> None:
    _handed.clear()
