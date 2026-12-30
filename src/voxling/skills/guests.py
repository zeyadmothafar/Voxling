"""Who is invited to a calendar event: every name the user says becomes one email address, and never a guessed one.

24 Dec 2026: the user asked how people can be invited by voice in a way that is reliable: by a name, by a list of names, by
an address of someone outside, with the calendar's own suggestions checked and the user asked when it is not certain.

Each entry of ``attendees`` is settled in this order (``resolve``, then ``lookup``):

1. **an address the user gave**, written or spoken (``spoken_address``): taken as it is;
2. **the user's own people list** (``core.people``, Settings > People): "Sara" takes Sara's address when one person in the
   list is clearly who is meant (``people.match``), however the name is spelled and in whichever script it arrived: a
   request said in Arabic finds a person saved in Latin letters, and the other way round (``core.names``). A full name
   outranks a first name. Two who fit alike, or one whose name is only close ("Mohamed" and "Mahmoud"), are asked about
   by name;
3. **the calendar's own suggestions** (Google Calendar): the name is typed in the guests field of a blank event page, the
   list under it is read once it has stopped changing, and a suggestion is taken only when exactly one fits the name. Its
   own address is read from its line, never built. The field is emptied and the page is closed again; nothing is saved
   on it;
4. **otherwise the user is asked** for the address.

Then one question comes before anything with a guest is saved: the guest card (``card``, ``core.guest_card``,
``ui.guest_card``). It lists the event and every guest with the name that was said, the full address, where the address
comes from and whether an invitation is emailed; a guest without an address has a box to type or paste one in, and a name
that fits several people has their names and addresses to choose from. It comes whatever is switched off or allowed:
inviting someone emails a real person. The skill takes what the card held when the user said yes (``settle``); a guest
who still has no address means that nothing is saved.

After Save the event is opened again and its guest list is held against what was approved, by whole address
(``saved_card``, ``compare``). Done is said only when they are the same.

The people list is never given to a model: a model passes the names the user said, and they are looked up here, on this
PC. The log gets counts and kinds only: never a name or an address.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from voxling.core import card_answer, guest_card
from voxling.core import names as N
from voxling.core import people as P
from voxling.core.text import N_, fmt, join

from . import spoken_address
from .base import SkillContext, SkillResult
from .when import normalize, shown

log = logging.getLogger("voxling.skills.guests")

KEY = "invitees"  # in a prepared plan: the guests, as plain values (``Guest.to_dict``)
TOKEN = "guest_token"  # ... and the token of their card's answers (``core.guest_card``)
GIVEN, LIST, SUGGESTION, TYPED = "given", "list", "suggestion", "typed"  # where an address comes from
PASSED = "passed"  # an address the call carried and the user did not say: offered on the card, never taken
BEFORE = "before"  # typed on the card of this event that an answer took away: this card's question names it
OK, WHICH, UNKNOWN, UNCLEAR = "ok", "which", "unknown", "unclear"
MAX_GUESTS = 50
MAX_OPTIONS = 6
LIST_S = 1.5  # the list under the guests field, before a name counts as one the calendar does not know
LIST_STEADY_S = 1.0  # ... and it is read once it has been the same for so long (0.6 s until the review of 24 Dec 2026)
LIST_MAX_S = 3.5  # a list that is still changing after this is not one to take anything from
LOOKUP_S = 30.0  # the whole look at the calendar's suggestions, its page loading included

NO_ADDRESS = N_("Voxling has no email address for a guest, so nothing was saved.")
NOT_AS_APPROVED = N_("The event was saved, but its guest list is not what you approved.")
USER_SENDS = N_("Voxling sends nothing: the meeting opens with them, and you press Send.")  # tr: under the question "Open the meeting "Lunch" with sam@example.com?" in Outlook or Teams
STAYS_OPEN = N_("Voxling sends nothing: the meeting's form stays open for you to check and send.")  # tr: under the question "Add sam@example.com to "Lunch"?" for a meeting in Outlook or Teams
# Under a question whose guests are the ones of the card that the user just answered with something else than a plain no.
# It never says that a yes can be said: only the card's Yes button invites anyone (fourth review, 25 Dec 2026).
SAME_GUESTS = N_("These are the same guests as before ({n}).")  # tr: under the question of the guest card, when the same guests are asked about a second time; {n} is how many guests
NOT_PRESSED = N_("Guests are invited only with the Yes button on their card, so nothing was saved.")  # tr: why a step did not work
TAB_LEFT = N_("A new-event tab that Voxling opened to look a name up is still open, with nothing saved in it. You can close it.")  # tr: on the guest card and under its question: Voxling opened a blank "new event" page in the browser to read the calendar's suggestions for a guest's name, and could not close it again


# --------------------------------------------------------------------------- one guest


@dataclass
class Guest:
    said: str  # the name or the address as it was said
    address: str = ""  # the one address; "" while it is not known
    source: str = ""  # given | list | suggestion | typed
    name: str = ""  # the name that goes with the address: the list's, or the calendar's own
    options: list[dict[str, str]] = field(default_factory=list)  # several fit, or one that is only alike: name, address, source
    unclear: bool = False  # words that were meant as an address and could not be read

    @property
    def state(self) -> str:
        return OK if self.address else WHICH if self.options else UNCLEAR if self.unclear else UNKNOWN

    def to_dict(self) -> dict[str, Any]:
        return {"said": self.said, "address": self.address, "source": self.source, "name": self.name,
                "options": [dict(o) for o in self.options], "state": self.state}

    @staticmethod
    def of(item: Any) -> "Guest":
        d = item if isinstance(item, dict) else {}
        options = [{k: str(o.get(k) or "") for k in ("name", "address", "source")} for o in d.get("options") or () if isinstance(o, dict)]
        return Guest(str(d.get("said") or ""), str(d.get("address") or ""), str(d.get("source") or ""), str(d.get("name") or ""),
                     options, d.get("state") == UNCLEAR)


_BETWEEN = re.compile(r"\s*[,;،؛]\s*|\s+(?:and|y|e|et|en|و|ثم)\s+")
# Said before a name, and no part of it.
_BEFORE_A_NAME = frozenset("to for add invite also and with please "
                           "الى إلى مع و يا أيضا ايضا كمان ادع ادعو أضف اضف".split())
# The same in Spanish, French and Dutch: only as they are written inside a sentence, in small letters. With a capital
# letter such a word may be a name or an initial ("Con", "En", "A", "Y"), and nothing is taken off a name.
_BEFORE_A_NAME_SMALL = frozenset("a para con y invita tambien también à pour avec et aussi aan voor met en ook".split())


_AND_SIGN = re.compile(r"([^\W\d_]+)(\s*)[&/](\s*)([^\W\d_]+)")


def _two_people(found: re.Match) -> str:
    """"Sara & Omar" and "Sara/Omar" are two people; "R&D team" and "AT&T" are one name. A sign with spaces around it
    stands between two names of two letters or more; written without spaces, between two of three or more."""
    left, right = found.group(1), found.group(4)
    least = 2 if found.group(2) and found.group(3) else 3
    return f"{left}, {right}" if min(len(left), len(right)) >= least else found.group(0)


def _meant_as_address(text: str) -> bool:
    """Words that try to say an address ("sam two lee at example dot com"): not a name to look up."""
    if "@" in text:
        return True
    words = normalize(text)
    at = list(spoken_address._AT_WORD.finditer(words))
    return bool(at) and "." in spoken_address._signs(words[at[-1].end():])


def _a_name(text: str) -> str:
    words = text.split()
    while len(words) > 1 and (words[0].casefold() in _BEFORE_A_NAME or words[0] in _BEFORE_A_NAME_SMALL):
        words = words[1:]
    return " ".join(words)[:P.MAX_NAME]


def split(values: Any) -> list[tuple[str, str]]:
    """What was said, one guest each: (the words, the address they give or ""). An entry may hold several, with commas or
    "and" between them ("Sara and omar at example dot com"): its parts are taken one by one when none of them is a piece of
    an address, so a name is never written into the address that was said after it."""
    out: list[tuple[str, str]] = []
    for raw in values if isinstance(values, (list, tuple)) else [values] if values else []:
        text = " ".join(str(raw or "").split())
        if not text:
            continue
        if "@" not in text:  # "Sara & Omar", "Sara/Omar": two people. Never inside a written address.
            text = _AND_SIGN.sub(_two_people, text)
        parts = [(p, spoken_address.written(p)) for p in (p.strip() for p in _BETWEEN.split(text)) if p]
        if len(parts) > 1 and all(address or not _meant_as_address(p) for p, address in parts):
            out += [(p if address else _a_name(p), address) for p, address in parts]
            continue
        whole = spoken_address.written(text)
        if whole:
            out.append((text, whole))
            continue
        some, unclear = spoken_address.read_all([text])
        if some and not unclear:  # several written addresses in one breath
            out += [(a, a) for a in some]
        else:
            out.append((text if _meant_as_address(text) else _a_name(text), ""))
    return out[:MAX_GUESTS]


# Before words that could be read as a spoken address: they go on with a sentence, and give no address.
_GOES_ON = frozenset("we i they he she you let's lets we'll i'll shall nous je wij ik nosotros yo نحن".split())


def said_lines(ctx: Any) -> tuple[str, ...] | None:
    """The user's own words for the request a call belongs to, line by line; None when they are not known."""
    lines = tuple(str(line) for line in (getattr(ctx, "lines", None) or ()) if str(line).strip())
    if not lines and str(getattr(ctx, "request", "") or "").strip():
        lines = (str(ctx.request),)
    return lines or None


@functools.lru_cache(maxsize=16)
def _said_in(lines: tuple[str, ...]) -> frozenset[str]:
    """Every address that stands in these lines, written or said in words, folded. Kept for the lines of one request:
    it is asked for each guest, when the question is made and again when the step runs."""
    from .google_calendar import addresses_in

    out: set[str] = set()
    for line in dict.fromkeys(" ".join(line.split()) for line in lines):
        out |= {a.rstrip(".!?'’‘،؛؟").casefold() for a in re.findall(r"[^\s<>,;:\"()\[\]\\]+@[^\s<>,;:\"()\[\]\\]+", line)}
        out |= addresses_in(line)
        if not spoken_address._AT_WORD.search(normalize(line)):
            continue
        words = line.split()[:200]
        # Where an "at" stands (one word, or two): only words around one can say an address. None found although the
        # line has one (a form of more words): every stretch is read.
        ats = [i for i in range(len(words)) if spoken_address._AT_WORD.search(normalize(" ".join(words[i:i + 2])))]
        for start in range(len(words)):
            for end in range(start + 3, min(len(words), start + 16) + 1):  # "sam at example.com" is the shortest
                if ats and not any(start <= i < end - 1 for i in ats):
                    continue
                piece = " ".join(words[start:end])
                if start and words[start - 1].casefold().strip(".,;:!?") in _GOES_ON:
                    continue  # "we meet at zoom dot us" tells where, and names no mailbox called "meet"
                # One guest's words only: "sara and omar at example dot com" gives Omar's address, and never one that
                # has Sara's name written into it (``split``).
                if len([p for p in _BETWEEN.split(piece) if p.strip()]) == 1:
                    said = spoken_address.written(piece)
                    if said:
                        out.add(said.casefold())
    return frozenset(out)


def in_words(address: str, lines: Any) -> bool:
    """Did the user give this address themselves: written in one of their lines, or said in words there ("omar at
    example dot com")?"""
    return address.strip().casefold() in _said_in(tuple(str(line) for line in lines or ()))


def resolve(values: Any, *, store: P.PeopleStore | None = None, lines: Any = None, as_passed: bool = False) -> list[Guest]:
    """Steps 1 and 2: an address that was given, then the people list. Each person once.

    ``lines``: the user's own words (``said_lines``). An address counts as given only when it stands in them, written
    or said: one the call carries without that came from the model (review of 24 Dec 2026: the user said "invite
    Sara", an address arrived, and the card called it "the address you gave"). Such an address is never taken. When
    it is someone's in the people list, that person is who the user's own words name: taken when their words name
    exactly that person, asked about when the name fits others too ("Sara", with two of them in the list), and
    otherwise offered on the card like any address they did not say. ``lines`` None: none of their words are known, so
    no address is theirs. ``as_passed``: every address is taken as it stands (taking a guest out, where the address
    must be on the event already)."""
    listed: list[P.Person] | None = None
    out: list[Guest] = []
    todo = split(values)
    while todo:
        said, address = todo.pop(0)
        if guest_card.kept_out(address) or guest_card.kept_out(said):
            # "***@example.com" is what the history of jobs keeps of an address: nobody's, wherever it comes from (a
            # workflow saved from a run, a model that read a past result). The user is asked for the address.
            guest = Guest(said, unclear=True)
        elif address and as_passed:
            guest = Guest(said, address, "")
        elif address and in_words(address, lines):
            guest = Guest(said, address, GIVEN)
        elif address:
            if listed is None:
                listed = _people(store)
            known = next((p for p in listed if P.same_address(p.address, address)), None)
            guest = _as_said(known, lines, listed) if known is not None else None
            if guest is None:
                guest = Guest(said, options=[{"name": known.name if known is not None else "", "address": address,
                                              "source": PASSED}])
        elif _meant_as_address(said):
            guest = Guest(said, unclear=True)
        else:
            if listed is None:
                listed = _people(store)
            guest = _from_list(said, listed)
            if guest.state != OK:
                parts = _apart(said, listed, lines)
                if parts:  # "سارة وعمر", or two names that arrived as one: each is looked up by their own name
                    todo[:0] = [(part, "") for part in parts]
                    continue
                guest = _bare(said, listed) or guest
        if guest.address and any(P.same_address(guest.address, g.address) for g in out):
            continue
        if not guest.address and any(not g.address and P.fold(g.said) == P.fold(guest.said) for g in out):
            continue
        if passed_only(guest) and any(P.same_address(guest.options[0]["address"], g.address) for g in out):
            continue  # the address of someone who is a guest already, by what the user said
        # ... and the other way round: who the user's words give takes the place of their address that was only passed.
        out = [g for g in out if not (guest.address and passed_only(g) and P.same_address(g.options[0]["address"], guest.address))]
        out.append(guest)
    guest_card.remember(a for g in out for a in (g.address, *(o["address"] for o in g.options)))  # kept out of the history
    return out


def _as_said(person: P.Person, lines: Any, listed: list[P.Person]) -> Guest | None:
    """Someone of the people list whose address came with the call, not in the user's words: the guest that the user's
    own words give. Their words name this person in full: that name is looked up as if it had been passed. They name
    the person by the name's beginning ("Sara"): the same, so that a name that fits two people is asked about and
    never settled by the address the model chose. They name nobody like that: None (the address is only offered)."""
    part = ""
    for line in lines or ():
        words = re.findall(r"[^\W\d_]+", str(line))[:200]
        for size in (3, 2, 1):
            for start in range(len(words) - size + 1):
                for run in _runs(words[start:start + size]):
                    how = next((h for _p, h in P.find(run, [person])), "")
                    if how == P.FULL:
                        return _from_list(run, listed)
                    if how == P.PART and len(run) > len(part):
                        part = run
    return _from_list(part, listed) if part else None


def _runs(words: list[str]) -> list[str]:
    """Words of a line as a name, and also without what Arabic writes onto a name: "و" (and), "ل" (to), "ب" (with)."""
    out = [" ".join(words)]
    if words and len(words[0]) > 3 and words[0][0] in "ولب":
        out.append(" ".join([words[0][1:], *words[1:]]))
    return out


def _known(name: str, listed: list[P.Person]) -> bool:
    """Is there someone in the people list to take or to offer for this name?"""
    got = P.match(name, listed)
    return got.person is not None or bool(got.options)


def _with_waw(said: str, listed: list[P.Person]) -> list[str] | None:
    """The names in words that Arabic joins with "و" written onto the next word ("سارة وعمر" is Sara and Omar), or None.

    Many names begin with that letter themselves ("سارة وليد" may be one person). So a word that is a given name as it
    stands, with its و ("وليد", "وائل", "وفاء": ``names.is_given_name``), keeps its letter, and parts the words only
    when every part is then one saved person, clearly. Any other word that begins with it ("وأحمد", "وسارة", "ووليد")
    is "and" and a name: the words are taken apart when a part is someone in the list, or when what follows the و is a
    given name."""
    words = said.split()
    at = [i for i, word in enumerate(words) if i and len(word) > 2 and word.startswith("و")]
    if not at:
        return None
    whole = {i for i in at if N.is_given_name(words[i])}
    follows = any(N.is_given_name(words[i][1:]) for i in at if i not in whole)
    parts, start = [], 0
    for i in at:
        parts.append(" ".join(words[start:i]))
        if i not in whole:
            words[i] = words[i][1:]
        start = i
    parts.append(" ".join(words[start:]))
    if whole:
        return parts if all(P.match(part, listed).person is not None for part in parts) else None
    return parts if follows or any(_known(part, listed) for part in parts) else None


_JOINS = frozenset(P.words("and y e et en و ثم"))


def _said_apart(said: str, lines: Any) -> list[str] | None:
    """Two names that arrived as one ("Sara Ahmed" for "Sara and Ahmed"), told apart by the user's own words: they
    are two people when one of the user's lines has the same words with "and" or a comma between them. None when their
    words do not say so: "Sara Ahmed" may be one person's name."""
    words = said.split()
    if len(words) < 2 or len(words) > 6:
        return None
    cuts: set[int] = set()
    for line in lines or ():
        # The words of the line, and after which of them a comma stands.
        tokens = [(P.fold(t), bool(re.search(r"[,;،؛]$", t))) for t in str(line).split()[:300]]
        tokens = [(t, comma) for t, comma in tokens if t]
        for i in range(len(words) - 1):
            for at, (token, comma) in enumerate(tokens[:-1]):
                # The first of the two may carry what Arabic writes onto a name: "لسارة وأحمد" (to Sara and Ahmed).
                if not (N.same(token, words[i]) or (len(token) > 3 and token[0] in "ولب" and N.same(token[1:], words[i]))):
                    continue
                after = tokens[at + 1][0]
                joined = after in _JOINS and at + 2 < len(tokens) and N.same(tokens[at + 2][0], words[i + 1])
                onto = len(after) > 2 and after.startswith("و") and N.same(after[1:], words[i + 1])
                if joined or onto or (comma and N.same(after, words[i + 1])):
                    cuts.add(i + 1)
    if not cuts:
        return None
    edges = [0, *sorted(cuts), len(words)]
    return [" ".join(words[a:b]) for a, b in zip(edges, edges[1:])]


def _apart(said: str, listed: list[P.Person], lines: Any) -> list[str] | None:
    """The people in words that were passed as one guest and are not one person of the list, or None."""
    return _with_waw(said, listed) or _said_apart(said, lines)


def _bare(said: str, listed: list[P.Person]) -> "Guest | None":
    """A name with what Arabic writes onto it taken off, when that is someone in the people list and the words as
    they stand are nobody: "لسارة" (to Sara), "للسيد" , "بأحمد", "ياسارة". None otherwise: nothing is taken off a name
    the list does not then know."""
    words = said.split()
    if not words or not N.is_arabic(words[0]):
        return None
    first = words[0]
    tries = []
    if len(first) > 3 and first.startswith("لل"):
        tries += ["ال" + first[2:], first[2:]]
    if len(first) > 3 and first[0] in "لبو":
        tries.append(first[1:])
    if len(first) > 4 and first.startswith("يا"):
        tries.append(first[2:])
    for one in tries:
        name = " ".join([one, *words[1:]])
        if _known(name, listed):
            return replace(_from_list(name, listed), said=said)
    return None


def _people(store: P.PeopleStore | None) -> list[P.Person]:
    try:
        return (store or P.PeopleStore()).all()
    except Exception as exc:  # noqa: BLE001 - a list that can't be read is an empty one: the user is asked instead
        log.info("guests: the people list could not be read (%s)", type(exc).__name__)
        return []


def _from_list(said: str, listed: list[P.Person]) -> Guest:
    """The guest a name gives, by the people list: the one person who is clearly meant (``people.match``), with the
    name they are saved under; else the people to ask about; else nobody."""
    got = P.match(said, listed)
    if got.person is not None:
        return Guest(said, got.person.address, LIST, got.person.name)
    return Guest(said, options=[{"name": p.name, "address": p.address, "source": LIST} for p in got.options[:MAX_OPTIONS]])


def to_remove(values: Any, *, store: P.PeopleStore | None = None) -> tuple[list[str], list[str]]:
    """Guests to take out: (their addresses, what was said that gives no single address). An address as it was said, or
    the one person in the people list whom the name fits; nothing else is looked up for taking someone out."""
    found, unclear = [], []
    for g in resolve(values, store=store, as_passed=True):
        (found if g.state == OK else unclear).append(g.address or g.said)
    return found, unclear


async def calendar_browser(args: dict[str, Any], ctx: SkillContext, skill: str) -> Any:
    """The browser a change to a Google Calendar event works in, for the look-up before it: the one that has the calendar
    open (front first), else the one the request's choice of browser gives (``google_calendar.plan`` goes the same way).
    None when that cannot be told: the look-up then finds out by itself, or does not run."""
    from . import google_calendar as gc
    from . import web

    try:
        windows = [w for w in await asyncio.to_thread(gc._browser_windows) if gc.is_calendar_title(w.title)]
        if windows:
            return str(getattr(windows[0], "app", "")).lower() or None
        return (await asyncio.to_thread(web.pick_browser, args, ctx, f"{gc.HOME}/r/eventedit", skill)).browser
    except Exception as exc:  # noqa: BLE001 - no browser, or the user is to choose one: the change itself says so
        log.info("guests: which browser the change works in is not known yet (%s)", type(exc).__name__)
        return None


def named(approved: list[str], by_card: bool) -> str:
    """The guests of a result, by the whole address (as ``with_whom`` when the user approved them on the card)."""
    return with_whom(approved) if by_card else f"Its guests: {_some(approved)}." if approved else ""


def tab_note(looked: Any) -> tuple[str, ...]:
    """For the card's notice: the look-up's own blank page is still open in the browser, or may be (``Looked.page``).
    Said to the user where they answer, since nothing else tells them whose tab that is."""
    return (TAB_LEFT,) if getattr(looked, "page", "") in ("open", "lost") else ()


def passed_only(guest: Guest) -> bool:
    """A guest who has nothing but an address the user did not say."""
    return not guest.address and bool(guest.options) and all(o.get("source") == PASSED for o in guest.options)


# --------------------------------------------------------------------------- step 3: the calendar's own suggestions


@dataclass
class Offered:
    """What the list under the guests field held for a name. ``rows``: (the name on a line, its address)."""

    rows: list[tuple[str, str]] = field(default_factory=list)
    nameless: int = 0  # lines without an address in them, or with two
    nameless_fit: int = 0  # ... of which so many fit the name: someone who can't be told apart from the one with an address
    settled: bool = True  # the list had stopped changing when it was read
    typed: str = ""  # how the name got into the field: fill | keys | "" (it did not)


def read_row(line: str) -> tuple[str, str] | None:
    """(the name, the address) of one line of the list under the guests field: the address as it stands there, and the
    words beside it up to the first comma. None when the line holds no address, or two."""
    from .google_calendar import _bare, addresses_in

    flat = _bare(line)
    found = addresses_in(flat)
    if len(found) != 1:
        return None
    address = next((w.strip(".'’‘") for w in re.split(r"[\s<>(),;:\"«»“”\[\]{}|،؛]+", flat)
                    if "@" in w and w.strip(".'’‘").casefold() in found), "")
    if not address:
        return None
    rest = re.sub(r"[<>()\[\]\"«»“”]", " ", flat.replace(address, " , "))
    name = next((" ".join(p.split()) for p in re.split(r"[,;|،؛]", rest) if p.strip()), "")
    return name[:P.MAX_NAME], address  # what a page writes there goes into a question: no longer than a name in the list


def judge(guest: Guest, offered: Offered) -> Guest:
    """The guest after the calendar's suggestions were read: taken when exactly one line fits the name by whole words and
    the list had stopped changing; several that fit, or lines that are only alike, are for the user to choose from."""
    fits: list[tuple[str, str, str]] = []
    for name, address in offered.rows:
        if not P.is_address(address):
            continue
        # What a page shows is held by the letters alone (``people.fits_written``): another spelling is only offered.
        how = P.fits_written(guest.said, name) if name else ""
        if not name:  # a line that is an address alone: offered when the name is a whole word of it, never taken
            how = P.NEAR if P.fits_written(guest.said, re.sub(r"[._+-]+", " ", address.split("@")[0])) in (P.FULL, P.PART) else ""
        if how and not any(P.same_address(address, a) for _n, a, _h in fits):
            fits.append((name, address, how))
    sure = offered.settled and not offered.nameless_fit and not guest.options
    if len(fits) == 1 and fits[0][2] in (P.FULL, P.PART) and sure:
        return replace(guest, address=fits[0][1], source=SUGGESTION, name=fits[0][0], options=[])
    options = [{"name": n, "address": a, "source": SUGGESTION} for n, a, _h in fits
               if not any(P.same_address(a, o["address"]) for o in guest.options)]
    return replace(guest, options=[*guest.options, *options][:MAX_OPTIONS])


def field_holds(page: Any) -> str:
    """What the guests field of an event's page holds ("" for an empty one, which may read as its own name)."""
    from . import google_calendar as gc

    box = page.named(gc._GUEST_FIELD)
    value = gc.text_in(box).strip() if box is not None else ""  # without the state a box that opens a list reads with
    return "" if box is None or value == " ".join(str(box.name or "").split()) else value


def offered(page: Any, said: str) -> Offered:
    """Type the name in the guests field of an event's page (a ``google_calendar.Page``) and read the list under it.
    Nothing is picked and Enter is not pressed."""
    from . import google_calendar as gc

    _go_on(page)
    box = page.named(gc._GUEST_FIELD, known=True)
    if box is None:
        return Offered(typed="")
    before = page.keys(page.read())
    page.hands.fill(box, said)
    rows, settled = list_under(page, before)
    typed = "fill"
    if not rows:  # a page can show what was put in a field without having heard of it: typed key by key
        if page.focus_on(gc._GUEST_FIELD) is not None and page.hands.write(page.hwnd, said, bool(field_holds(page))):
            rows, settled = list_under(page, before)
            typed = "keys"
    out = Offered(settled=settled, typed=typed)
    for item in rows:
        got = read_row(item.name)
        if got is not None:
            out.rows.append(got)
        else:
            out.nameless += 1
            head = re.split(r"[,;|،؛]", " ".join(item.name.split()))[0]
            out.nameless_fit += bool(P.fits_written(said, head))
    return out


def list_under(page: Any, before: set) -> tuple[list[Any], bool]:
    """(the lines of the list under the field, whether it had stopped changing). A list comes a moment after the name
    and fills up while the calendar looks people up: one line that is there first is not all of it."""
    from . import calendar_change as ch

    start = since = time.monotonic()
    last: tuple[str, ...] | None = None
    while True:
        _go_on(page)
        rows = [i for i in page.new(page.read(), before) if i.role in ("row", "menuitem") and i.enabled and i.name.strip()]
        key, now = tuple(sorted(i.name for i in rows)), time.monotonic()
        if key != last:
            last, since = key, now
        if rows and now - since >= LIST_STEADY_S:
            return rows, True
        if not rows and now - start >= LIST_S:
            return [], True
        if now - start >= LIST_MAX_S or now >= page.end:
            return rows, False
        time.sleep(ch.GAP_S)


def _go_on(page: Any) -> None:
    """Nothing more is typed or read on a page whose job was stopped."""
    from . import calendar_change as ch

    stop = getattr(page, "stop", None)
    if stop is not None and stop.is_set():
        raise ch.Stuck("it was stopped")


def clear_field(page: Any, typed: str = "") -> bool:
    """Empty the guests field again. True once it reads empty. ``typed``: how the name got in (``Offered.typed``)."""
    from . import google_calendar as gc

    # The way the name got in first: a page that heard only the keys still holds the name after an empty text was put
    # in its box, though the box then reads empty (and a page that holds something may ask before it closes).
    for keys in ((True, False) if typed == "keys" else (False, True)):
        if not field_holds(page):
            return True
        _go_on(page)
        box = page.named(gc._GUEST_FIELD)
        if box is None:
            return False
        if not keys:
            page.hands.fill(box, "")
        elif page.focus_on(gc._GUEST_FIELD) is not None:
            page.hands.write(page.hwnd, "", True)
        page.wait(lambda: not field_holds(page), gc.FILL_S)
    return not field_holds(page)


def leave_nothing_typed(page: Any) -> str:
    """A change that got stuck leaves nothing typed in the guests field: an address that never became a guest is taken
    out again, as the real check does, so that the page that stays open holds no half-added guest. When it can't be
    taken out, no job goes on from the page (``Page.final``). What was done, in words for the result ("" for a field
    that held nothing)."""
    try:
        if not field_holds(page):
            return ""
        if clear_field(page):
            page.stands = "its own page is open and NOT saved, and nothing is typed in its guests field"
            log.info("guests: what was typed in the guests field was taken out again")
            return " (Voxling took it out of the guests field again: nothing is typed there now)"
    except Exception:  # noqa: BLE001 - the page is gone, or it was stopped: nothing more is done on it
        pass
    page.final = True
    page.stands = "its own page is open and NOT saved, with text left in its guests field that Voxling could not take out"
    log.info("guests: the guests field still holds text: no job goes on from this page")
    return " (the guests field still holds what was typed: Voxling could not take it out)"


FORM_S = 2.0  # a new event's form is read for its guests this long before it is given up as not listing them


def form_read(items: Any, rows: list[str], approved: list[str], shown_as: dict[str, str] | None = None) -> tuple[list[str], int, Compared]:
    """One reading of an event's form against the approved addresses: (the addresses on it that nobody approved, how
    many approved guests are not on it, the comparison). ``rows``: the lines of the page that can be a guest's
    (``Page.lines``). Nothing is pressed: the real check reads a real page with this, in counts."""
    from . import google_calendar as gc

    got = compare(list(approved), rows, own=account_of(items), shown_as=shown_as)
    by_name = sum(1 for row in rows if not gc.addresses_in(row))  # lines that name someone without an address
    missing = max(0, len(got.missing) - by_name)
    # One address nobody approved, beside every approved guest, may be the user's own as the organiser.
    strange = [] if got.may_be_own and len(got.others) == 1 and not got.missing else list(got.others)
    return strange, missing, got


def form_guests(page: Any, approved: Any, shown_as: dict[str, str] | None = None) -> str:
    """Before Save is pressed on a new event's form: does its guest list hold the approved addresses, and no other?
    "" when it does; else why it is not saved, in words for the result.

    Fifth review (25 Dec 2026): the form was saved as the link filled it, and its guests were compared only afterwards.
    When the page put another address in a guest's place, that address was emailed and the user was told too late. Now
    Save is pressed only when every line of the form's guest list that holds an address holds an approved one (or the
    organiser's own), and every approved guest is on it, by the address or, where the form lists people by a name alone,
    by a line that can be theirs. A strange address is taken out where its line has a Remove; the form is still not
    saved then, because the guest it stood for is missing."""
    from . import calendar_change as ch
    from . import google_calendar as gc

    wanted = [str(a) for a in approved or () if str(a).strip()]
    if not wanted:
        return ""
    end = time.monotonic() + FORM_S
    while True:
        items = page.read()
        strange, missing, got = form_read(items, [str(i.name) for i in page.lines(items)], wanted, shown_as)
        if not (strange or missing) or time.monotonic() >= end:
            break
        time.sleep(2 * ch.GAP_S)
    if not strange and not missing:
        return ""
    log.info("guests: the new event's form is not saved: %d address(es) nobody approved, %d approved guest(s) not on it",
             len(strange), missing)
    taken = []
    for address in strange:
        try:
            if page.remove_guest(address):
                taken.append(address)
        except Exception:  # noqa: BLE001 - no Remove that Voxling knows, or the page went away: it is said, and not saved
            pass
    parts = []
    if strange:
        left = [a for a in strange if a not in taken]
        parts.append(f"the form's guest list holds {_some(strange)}, which the user did NOT approve (the calendar itself put "
                     "it there)" + ("; Voxling took it out again" if taken and not left else
                                    f"; Voxling could not take out {_some(left)}" if left else ""))
    if got.missing:
        parts.append(f"it does not list {_some(got.missing)} by that address")
    return "; ".join(parts)


def _finder(hands: Any, stop: threading.Event | None) -> Any:
    """A blank new-event page of Google Calendar, to read what its guests field suggests. Built here so that the calendar
    modules are loaded only when a name has to be looked up."""
    from . import calendar_change as ch
    from . import events
    from . import google_calendar as gc

    class Finder(gc.Page):
        came = False  # the blank page was seen, with or without a guests field: it is this look-up's own to close

        def arrive(self, was: frozenset) -> bool:
            """Wait for the blank page that was just opened, until it shows its guests field."""
            end = min(self.end, time.monotonic() + gc.LOAD_S)
            while time.monotonic() < end:
                if self.stop is not None and self.stop.is_set():
                    raise ch.Stuck("it was stopped")
                for i, w in enumerate(gc._browser_windows()[:4]):
                    if i and not gc.is_calendar_title(w.title):
                        continue
                    self.use(w)
                    self.read()
                    if self.place is None or self.place.kind != "eventedit" or (w.hwnd, self.page.url) in was:
                        continue
                    self.came = True
                    if self.named(gc._GUEST_FIELD) is not None:
                        return True
                    break
                time.sleep(2 * ch.GAP_S)
            return False

        def holds(self) -> str:
            return field_holds(self)

        def offered(self, said: str) -> Offered:
            return offered(self, said)

        def clear(self, typed: str = "") -> bool:
            return clear_field(self, typed)

    today = events.NOW().date().isoformat()
    return Finder(hands, 0, {"day": today, "title": "", "at": "00:00", "which": ""}, True, stop, seconds=LOOKUP_S)


def _kinds_only(text: str, said: list[str]) -> str:
    """A reason for the log without what the user said: no address, no name that was asked for, nothing in quotes."""
    out = re.sub(r'"[^"\n]*"|“[^”\n]*”|«[^»\n]*»', "<quoted>", text)
    out = re.sub(r"\S*@\S*", "<address>", out)
    for name in sorted((n for n in said if n.strip()), key=len, reverse=True):
        out = re.sub(re.escape(name), "<name>", out, flags=re.I)
    return out[:80]


@dataclass
class Looked:
    """What came of the look at the calendar's suggestions, for the log and the result: counts and kinds only."""

    asked: int = 0  # names that were looked up
    took: int = 0
    offered: int = 0  # names for which there is something to choose from
    # none (no tab was opened) | closed | open (it is there and was left open, with nothing saved) | lost (a tab was
    # opened and its page was never seen: it may still be open)
    page: str = "none"
    why: str = ""
    # What the lists under the field were like, over all the names: counts and kinds, for the real-calendar check.
    rows: int = 0  # lines with an address
    nameless: int = 0  # lines without one
    restless: int = 0  # lists that were still changing when they were read
    typed: tuple[str, ...] = ()  # how each name got into the field: fill | keys | "" (it did not)


async def lookup(guests: list[Guest], args: dict[str, Any], ctx: SkillContext, *, browser: Any = None) -> tuple[list[Guest], Looked]:
    """Step 3, Google Calendar only: the guests whose names are still unknown, looked up in the calendar's own suggestions
    on a blank event page. The page is never saved; its guests field is emptied and it is closed again.

    ``browser``: the browser this job works in (a ``browsers.Browser`` or its key), when the caller has chosen one: the
    blank page opens there, and not in whichever browser has a calendar in front."""
    from . import browsers, web
    from . import calendar_change as ch
    from . import events
    from . import google_calendar as gc

    todo = [i for i, g in enumerate(guests) if g.state == UNKNOWN]
    looked = Looked(asked=len(todo))
    if not todo or ctx.mode not in ("background", "drive"):
        return guests, looked
    address = f"{gc.HOME}/r/eventedit"
    try:
        was = await gc.open_pages()
        key = str(getattr(browser, "key", browser) or "").lower()
        if key and not gc._may_open(key):
            raise web.Refused("the user's settings do not let Voxling use that browser")
        if not key:
            windows = [w for w in await asyncio.to_thread(gc._browser_windows) if gc.is_calendar_title(w.title)]
            key = str(getattr(windows[0], "app", "")).lower() if windows else ""
        browser = next((b for b in browsers.installed() if b.key == key), None)
        if browser is not None:
            ok, _detail = await asyncio.to_thread(browsers.launch, browser, address)
            if not ok:
                raise web.Refused("the calendar did not open")
        else:
            choice = await asyncio.to_thread(web.pick_browser, args, ctx, address, events.NAME)
            if choice.browser is not None and not gc._may_open(choice.browser.key):
                raise web.Refused("the user's settings do not let Voxling use that browser")
            await asyncio.to_thread(web._launch, address, N_("the calendar"), choice)
    except Exception as exc:  # noqa: BLE001 - which browser, a refusal, no browser: the user is asked for the address instead
        looked.why = type(exc).__name__
        log.info("guests: the calendar's suggestions were not looked at (%s)", looked.why)
        return guests, looked
    looked.page = "lost"  # a tab was opened: until its page is seen, nobody knows where it is

    def work(hands: Any, stop: threading.Event) -> list[Guest]:
        out = list(guests)
        finder = _finder(hands, stop)
        try:
            if not finder.arrive(was):
                looked.why = "the page did not show a guests field"
                if finder.came:  # its own blank page, with nothing typed on it: closed again, or said to be open
                    looked.page = "open"
                    finder.leave_page()
                    if finder.left:
                        looked.page = "closed"
                return out
            looked.page = "open"
            for i in todo:
                offered = finder.offered(out[i].said)
                log.info("guests: suggestions for a name: %d line(s) with an address, %d without, %s, typed by %s",
                         len(offered.rows), offered.nameless, "settled" if offered.settled else "still changing",
                         offered.typed or "nothing")
                looked.rows, looked.nameless = looked.rows + len(offered.rows), looked.nameless + offered.nameless
                looked.restless, looked.typed = looked.restless + (not offered.settled), (*looked.typed, offered.typed)
                out[i] = judge(out[i], offered)
                if not finder.clear(offered.typed):
                    looked.why = "the guests field could not be emptied"
                    return out  # its page stays open, not saved
            finder.leave_page()
            if finder.left:
                looked.page = "closed"
        except ch.Stuck as exc:
            looked.why = _kinds_only(str(exc), [g.said for g in guests])
        return out

    try:
        out = await gc._with_hands(work)
    except Exception as exc:  # noqa: BLE001 - a window that went away
        looked.why = type(exc).__name__
        out = guests
    looked.took = sum(1 for i in todo if out[i].state == OK)
    looked.offered = sum(1 for i in todo if out[i].state == WHICH)
    log.info("guests: looked up %d name(s) in the calendar: %d taken, %d to choose from, page %s%s", looked.asked, looked.took,
             looked.offered, looked.page, f" ({looked.why})" if looked.why else "")
    return out, looked


# --------------------------------------------------------------------------- the plan and its question


def scope(ctx: Any, plan: dict[str, Any]) -> tuple[str, str]:
    """(the event a card is for, the request it is asked about for): what binds a card to the one card that may follow
    it (``found``). The event by its calendar, what is done to it, its title and its start; the request by the user's
    own words for the job."""
    start = str(plan.get("start") or "") or f"{plan.get('day') or ''} {plan.get('at') or ''}"
    parts = (plan.get("app"), plan.get("action") or "make", plan.get("title"), start)
    event = hashlib.sha256("\x1f".join(_flat(p) for p in parts).encode("utf-8")).hexdigest()[:24]
    return event, str(getattr(ctx, "request", "") or "")


def found(guests: list[Guest], *, emails: bool | None, notice: tuple[str, ...] = (),
          scope: tuple[str, str] | None = None) -> dict[str, Any]:
    """What goes in a prepared plan: plain values only. ``emails``: whether an invitation is emailed when it is saved
    (None: Voxling sends nothing, the user presses Send); ``notice``: the sentences that say so; ``scope``: the event
    and the request this card is for (``scope``).

    The card of the same event and request before this one may have been taken away by an answer that was no plain
    yes. An address the user typed on it for a guest who is on this one too is that guest's address here: it stands in
    the plan, so the question names it and the card shows it, and a yes invites what both say. It goes nowhere else:
    not to a card of another event or another request, and never into a box behind a question that names another
    address (review of 24 Dec 2026: a mistyped address did that, and a yes to "sara@example.com" invited it)."""
    guests = list(guests)
    token = guest_card.new_token()
    event, job = scope or ("", "")
    again, typed = guest_card.carried(event, job, [g.to_dict() for g in guests])
    for i, text in typed.items():
        now = _answered(guests[i], text, BEFORE)
        if now.address and not P.same_address(now.address, guests[i].address) and not any(
                P.same_address(now.address, g.address) for j, g in enumerate(guests) if j != i):
            guests[i], again = now, False  # its question names another address now: not "the same guests as before"
    guest_card.belongs(token, event, job)
    plan: dict[str, Any] = {KEY: [g.to_dict() for g in guests], TOKEN: token, "guest_emails": emails,
                            "guest_notice": [str(n) for n in notice]}
    guest_card.remember(a for g in guests for a in (g.address, *(o["address"] for o in g.options)))  # also a suggestion's
    if again:
        plan["guest_again"] = True
        log.info("guests: the same %d guest(s) as on the card that was just answered with no plain yes", len(guests))
    return plan


def of(plan: Any) -> list[Guest]:
    return [Guest.of(g) for g in plan.get(KEY) or ()] if isinstance(plan, dict) else []


def addresses(plan: Any) -> list[str]:
    """The addresses that are known so far, in the order the guests were said."""
    return [g.address for g in of(plan) if g.address]


def _one(g: Guest) -> Any:
    if g.state == OK and g.source == BEFORE:
        return fmt("{address} (you typed this on the card before)", address=g.address)  # tr: in a question, a guest's email address that the user typed on the guest card a moment ago, before that card was replaced by this question
    if g.state == OK:
        return g.address if g.source in (GIVEN, TYPED) or not g.name else fmt("{name} ({address})", name=g.name, address=g.address)
    if passed_only(g):
        return fmt("{address} (you did not say this address)", address=g.options[0]["address"])  # tr: in a question, a guest's email address that came with the request and that the user did not say or type
    if g.state == WHICH:
        return fmt("{name} (which one?)", name=g.said)  # tr: in a question, a guest's name that fits more than one person
    if g.state == UNKNOWN:
        return fmt("{name} (not in your people list: no address yet)", name=g.said)  # tr: in a question, a guest whose name is not in the user's saved people list (Settings > People), so Voxling has no email address for them
    return fmt("{name} (no address yet)", name=g.said)  # tr: in a question, a guest whose email address Voxling does not have


def people_text(plan: Any) -> Any:
    """Every guest for the question's title: each address in full, and who has none yet."""
    return join(*[_one(g) for g in of(plan)], sep=", ")


def open_points(plan: Any) -> Any:
    """What the user still has to give, for the line under the question; "" when every guest has an address."""
    parts = []
    guests = of(plan)
    unknown = [g.said for g in guests if g.state == UNKNOWN]
    unclear = [g.said for g in guests if g.state == UNCLEAR]
    if unknown:  # by name, and with the way to have the name be enough next time
        parts.append(fmt("Not in your people list: {names}. Type the email address on the card, or say it. Add them in "
                         "Settings > People and the name is enough next time.", names=", ".join(unknown)))  # tr: under a question about a calendar event's guests; {names} are the guests' names as the user said them; "Settings > People" is the settings page with the user's saved people
    if unclear:
        parts.append(fmt("Voxling has no email address for {names}: type it on the card, or say it.", names=", ".join(unclear)))
    for g in guests:
        if passed_only(g):
            parts.append(fmt("You did not say the address {address}: choose it on the card, or say the right one.",
                             address=g.options[0]["address"]))
        elif g.state == WHICH:
            options = "; ".join(f"{o['name']} <{o['address']}>" if o["name"] else o["address"] for o in g.options)
            if len(g.options) == 1:  # nobody by that very name, and one person whose name is close to it
                parts.append(fmt("\"{name}\" is not in your people list. Did you mean {options}? Choose on the card, or say "
                                 "the address.", name=g.said, options=options))  # tr: under a question about a calendar event's guests; {name} is a guest's name as the user said it, {options} is one saved person with their email address
            else:
                parts.append(fmt("Which {name}: {options}? Choose on the card, or say which.", name=g.said, options=options))
    return join(*parts) if parts else ""


def notice_of(plan: Any) -> Any:
    """Whether an invitation is emailed, as the plan says it (``found``)."""
    from voxling.core.text import marked

    parts = [marked(n) for n in (plan.get("guest_notice") or ())] if isinstance(plan, dict) else []
    return parts[0] if len(parts) == 1 else join(*parts) if parts else ""


def reason(plan: Any) -> Any:
    """The line under the question: what is still open first, then whether an invitation is emailed."""
    points, notice = open_points(plan), notice_of(plan)
    again: Any = ""
    if isinstance(plan, dict) and plan.get("guest_again"):
        again = fmt(SAME_GUESTS, n=len(of(plan)))
    parts = [p for p in (again, points, notice) if p]
    return parts[0] if len(parts) == 1 else join(*parts) if parts else ""


def card(args: dict[str, Any]) -> dict[str, Any] | None:
    """The guest card of a prepared call (the runner asks the skill for it with its question), or None."""
    from . import events

    plan = args.get("_plan") if isinstance(args, dict) else None
    if not isinstance(plan, dict) or not plan.get(KEY) or "ask" in plan or "error" in plan:
        return None
    start = plan.get("new_start") or plan.get("start")
    app = str(plan.get("app") or args.get("app") or "")
    people = [g.to_dict() for g in of(plan)]
    # A guest whose name sounds like a way to say yes: the one phrase per language that counts for this card. Only
    # where a spoken yes approves a card at all, which it does not (``card_answer.SPOKEN_YES``).
    yes = card_answer.safe_yes({"guests": people}) if card_answer.SPOKEN_YES else {}
    return {
        "kind": guest_card.KIND, "token": str(plan.get(TOKEN) or ""),
        "title": str(plan.get("new_title") or plan.get("title") or ""),
        "when": str(shown(datetime.fromisoformat(start))) if start else "",
        # For the card's own line in the interface's language: the start as it is, and which calendar by its key.
        "start": str(start or ""), "app": app,
        "calendar": events.LABELS.get(app, ""), "new": plan.get("action") != "change",
        "notice": list(plan.get("guest_notice") or ()), "emails": plan.get("guest_emails"),
        "guests": people, **({"yes": yes} if yes else {}),
    }


# --------------------------------------------------------------------------- the answer


def _answered(g: Guest, text: str, typed: str = TYPED) -> Guest:
    """A guest with what a box of the card held for them: the address in it takes the place of the one that was there."""
    address = P.box_address(text)  # the rule the card itself reads a box with (``ui.guest_card``)
    if not address:
        return replace(g, address="")  # the box was emptied, or holds no address
    if P.same_address(address, g.address):
        return g
    option = next((o for o in g.options if P.same_address(o["address"], address)), None)
    # An address that came with the call and that the user chose on the card is theirs from the card (with the name of
    # the person in the people list whose address it is, when it is someone's).
    known = option is not None and option["source"] != PASSED
    return replace(g, address=address, source=option["source"] if known else typed,
                   name=option["name"] if option is not None else "", options=[])


class NotPressed(Exception):
    """The card of these guests was not approved with its own Yes button: nobody on it is invited."""


def unpressed(skill: str, nothing: str = "Nothing was saved") -> SkillResult:
    """A step with guests ran without the press of its card's Yes button (``settle``): nothing is saved, and the model
    is told why and what to do."""
    log.info("guests: the card's Yes button was not pressed for this step: nothing is saved")
    return SkillResult(
        False, f"{nothing} and nobody was invited: guests are invited only when the user presses the Yes button on the "
        f"guest card, and it was not pressed for this step. Call {skill} again so that the card comes up, and tell the "
        "user to press Yes on it. Never say that anyone was invited.", {"reason": "card", "saved": False}, error=NOT_PRESSED)


def settle(plan: dict[str, Any]) -> tuple[list[Guest], list[Guest]]:
    """(the guests as the user approved them, the ones who still have no address). The guests are the plan's, which the
    question named, with what this very card held when its Yes was pressed: a typed address takes the place of the one
    that was there. Nothing else comes in here: what was typed on an earlier card is in the plan or nowhere (``found``).

    ``NotPressed`` when this card's own Yes button was not pressed (``guest_card.press``). Four reviews each found a
    way to a yes that was no yes to every guest: a spoken line, an ``act`` line whose question named nobody. So the yes
    is not taken from whoever asked: the one place that turns a card into guests takes it from the card itself, once."""
    token = str(plan.get(TOKEN) or "")
    # What the card held at the press, and nothing typed on it since (``guest_card.press``).
    answers = guest_card.approval(token)
    if answers is None:
        guest_card.drop(token)
        raise NotPressed
    out: list[Guest] = []
    for i, g in enumerate(of(plan)):
        if i in answers:
            g = _answered(g, answers[i])
        if g.address and any(P.same_address(g.address, o.address) for o in out):
            continue
        out.append(g)
    typed = sum(1 for g in out if g.source == TYPED)
    guest_card.remember(g.address for g in out)  # one typed on the card too: kept out of the history
    # For the gate (``core.guest_field``): an event's page that holds one of these may be saved by a job that goes on
    # from where the skill stopped; one that holds any other address may not.
    guest_card.approve((g.address for g in out if g.address), str(plan.get("title") or ""))
    if answers:
        log.info("guests: the card gave %d answer(s): %d typed address(es)", len(answers), typed)
    return out, [g for g in out if g.state != OK]


def unsettled(missing: list[Guest], skill: str, nothing: str = "Nothing was saved") -> SkillResult:
    """Someone still has no address: nothing is saved, and the model is told what to ask."""
    unknown = [g.said for g in missing if g.state != WHICH]
    passed = [g for g in missing if passed_only(g)]
    which = [g for g in missing if g.state == WHICH and not passed_only(g)]
    parts = []
    if unknown:
        names = ", ".join(f'"{n[:60]}"' for n in unknown)
        parts.append(f"Voxling has no email address for {names} (not in the user's people list): ask the user for it, "
                     "naming that person (they can say it or type it), and tell them once that adding the person in "
                     "Settings > People makes the name enough next time. Then call "
                     f"{skill} again with the address in attendees in place of the name")
    for g in passed:
        parts.append(f"the user did not say the address {g.options[0]['address']} in this request, so Voxling does not take "
                     "it. Ask the user for that guest's email address (they can say it, or choose it on the card), then call "
                     f"{skill} again with what they said; never pass an address the user did not say")
    for g in which:
        # Who the name fits is on the card and in the question, never here: a result is kept in the history of a job,
        # and nobody from the people list who was not chosen belongs in it.
        parts.append(f'"{g.said[:60]}" fits {len(g.options)} people, or only someone whose name is alike; the card and its '
                     f"question name them. Ask the user which one, then call {skill} again with that person's full name in "
                     "attendees (or the address, when the user says one)")
    log.info("guests: %d guest(s) without an address after the question (%d to choose, %d not said by the user): nothing is "
             "saved", len(missing), len(which), len(passed))
    question = fmt("What is the email address of {names}? Not in your people list yet: add them in Settings > People and the "
                   "name is enough next time.", names=", ".join(n[:60] for n in unknown)) if unknown else \
        fmt("Which {name} do you mean?", name=which[0].said[:60]) if which else \
        fmt("What is that guest's email address?")
    return SkillResult(False, f"{nothing}: {'; '.join(parts)}. Never guess or build an address.",
                       {"reason": "guest_address", "ask_user": True, "question": str(question), "without_address": len(missing)},
                       error=NO_ADDRESS)


def log_found(guests: list[Guest], where: str) -> None:
    kinds = {k: sum(1 for g in guests if (g.source if g.state == OK else g.state) == k)
             for k in (GIVEN, LIST, SUGGESTION, WHICH, UNKNOWN, UNCLEAR)}
    log.info("guests: %s: %d guest(s): %s", where, len(guests), ", ".join(f"{n} {k}" for k, n in kinds.items() if n) or "none")


# --------------------------------------------------------------------------- after Save


# A word on an event's card that marks the organiser's own line, folded as names are (``people.words``).
_ORGANISER = frozenset(w for text in ("organizer organiser organizers organisers organizador organizadora organizadores "
                                      "organisateur organisatrice organisateurs organisator organisatoren",
                                      "منظم المنظم منظمة المنظمة") for w in P.words(text))


class CardLines(list):
    """The lines of an event's card, with the address of the account the calendar's page is signed in to (``account_of``;
    "" when the page does not name it)."""

    own: str = ""


_ACCOUNT = frozenset(P.words("account cuenta compte konto حساب"))


def account_of(items: Any) -> str:
    """The address of the account a Google page is signed in to, as its account control names it ("Google Account: Name
    (me@example.com)"). "" when the page does not say, or names two.

    Only that control: its name begins with "Google" and the word for an account, and nothing else, before a colon.
    Any button or link with "google" and an address in its name used to count, so a guest whose address has that word in it, or a
    button "Remove x from Google Calendar event", was taken for the user's own account (review of 24 Dec 2026)."""
    from .google_calendar import addresses_in

    found: set[str] = set()
    for item in items or ():
        if getattr(item, "role", "") not in ("button", "link"):
            continue
        head, colon, rest = " ".join(str(getattr(item, "name", "") or "").split()).partition(":")
        words = set(P.words(head.replace("-", " ")))
        if colon and "google" in words and words & _ACCOUNT and words <= {"google", "de", "du", *_ACCOUNT}:
            found |= addresses_in(rest)
    return next(iter(found)) if len(found) == 1 else ""


def _flat(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _marks_organiser(line: str) -> bool:
    """A line of an event's card that holds one address and, beside it, nothing but the word for the organiser:
    "me@example.com, Organizer". A title ("Organizers sync") or a sentence of the description is not that."""
    rest = P.words(re.sub(r"\S*@\S*", " ", line))
    return bool(rest) and all(word in _ORGANISER for word in rest)


async def saved_card(title: str, start: datetime) -> list[str] | None:
    """Open the saved event once more in Google Calendar and give what its card says, line by line (``CardLines``). None
    when it could not be read. Nothing is changed."""
    from . import calendar_change as ch
    from . import google_calendar as gc

    def work(hands: Any, stop: threading.Event) -> list[str] | None:
        day, at = start.date(), f"{start:%H:%M}"
        page = gc.Page(hands, 0, {"day": day.isoformat(), "title": title, "at": at, "which": "", "guests": True, "tell": False},
                       True, stop, seconds=gc.LOOK_S)
        try:
            if not page.attach():
                return None
            got = page.find(title, day, at)
            if got.state != "found" or len(got.entries) != 1:
                return None
            page.end = time.monotonic() + gc.OPEN_S + gc.SETTLE_S + 2.0
            own = account_of(page.read())  # whose calendar this is: their address on the card is no guest
            lines = CardLines(page.texts(page.open()))
            lines.own = own
            return lines
        except ch.Stuck:
            return None

    try:
        return await gc._with_hands(work)
    except Exception as exc:  # noqa: BLE001 - a window that went away
        log.info("guests: the saved event's card could not be read (%s)", type(exc).__name__)
        return None


@dataclass
class Compared:
    """The saved event's guest list against what the user approved."""

    read: bool = False  # its card was read
    listed: list[str] = field(default_factory=list)  # approved, and on the card by the whole address
    by_name: list[str] = field(default_factory=list)  # approved, and on the card by the name the calendar itself gave it
    missing: list[str] = field(default_factory=list)  # approved, and not seen on the card
    # On the card, not approved, not there before, and not the organiser's own (``organiser``).
    others: list[str] = field(default_factory=list)
    # The organiser's own address, where it is known to be that: it stands alone with the card's mark on one line, or
    # it is the address of the account the calendar's page is signed in to.
    organiser: list[str] = field(default_factory=list)
    guests_shown: bool = False  # the card shows guests at all
    # Nothing says whose calendar it is (no such line, no account on the page), and the event's card listed no address
    # before: one address nobody approved may then be the user's own. It is never taken for that silently.
    may_be_own: bool = False
    # Nobody approved them, and they stand only in a line that reads as the event's own title or as a line of its
    # description: a guest's row would read the same, so they are neither the guest list's for sure nor to be passed over.
    in_text: list[str] = field(default_factory=list)
    # Approved, and on the card only in such a line: it may be the guest's row, or the event's own text and no guest.
    in_doubt: list[str] = field(default_factory=list)

    @property
    def strangers(self) -> list[str]:
        """Addresses on the card that nobody approved and that are surely not the user's own: any, where the organiser's
        own is known; two or more, where it is not (at most one can be the user's)."""
        return self.others if self.others and (not self.may_be_own or len(self.others) > 1) else []

    @property
    def unsure(self) -> list[str]:
        """The one address nobody approved that may be the user's own as the organiser: not confirmed either way."""
        return self.others if self.others and not self.strangers else []

    @property
    def same(self) -> bool:
        return self.read and not self.missing and not self.others and not self.in_text and not self.in_doubt

    @property
    def differs(self) -> bool:
        """The card was read and does not show what was approved: someone else is on it, or it shows no guests at all."""
        return self.read and (bool(self.strangers) or bool(self.missing and not self.guests_shown))


def compare(approved: list[str], lines: list[str] | None, *, before: Any = (), shown_as: dict[str, str] | None = None,
            own: str = "", beside: Any = ()) -> Compared:
    """Hold the card's lines against the approved addresses, by whole address. ``before``: the addresses the event's card
    listed before the change; ``shown_as``: address -> the name the calendar itself showed for it (a suggestion's line);
    ``own``: the address of the account the calendar is signed in to (``CardLines.own`` when ``lines`` carries it);
    ``beside``: the event's own title, description and place, where the caller knows them. A line of the card that is
    one of them (or one line of the description) is no line of its guest list, as often as the event's own text has it
    and while it holds no address. One that holds an address is never set aside: a guest's row reads the same. An
    address that stands only in such lines is told as not confirmed, approved (``Compared.in_doubt``) or not
    (``Compared.in_text``); one that stands there oftener than the event's own text has it is on the guest list. Never
    "the list the user approved" (review of 24 Dec 2026: a stranger on the guest list whose address was also a line of
    the description was passed over with it, and an approved guest whose address was one was called not listed).

    Review of 24 Dec 2026: until then one address nobody approved passed as "the organiser's own" wherever it stood, so
    a stranger beside an organiser shown by name was "the same list", and the user's own address beside a guest shown
    by name was "not what was approved". The organiser's own is now only the address that stands alone with the card's
    mark on one line, or the account's address; one that cannot be told is said to be unconfirmed. The mark is never
    taken from the line above or below, from a line with other words (a title, a description) or from a line with
    two addresses: each of those let a stranger pass as the organiser, or made the user's own address a stranger."""
    from .google_calendar import _GUESTS, addresses_in, names_guest

    if lines is None:
        return Compared(missing=list(approved))
    on_card: set[str] = set()
    theirs = {a.casefold() for a in (own or getattr(lines, "own", ""),) if a}
    own_text = Counter(part for text in beside or () for part in {_flat(text), *map(_flat, str(text or "").splitlines())} if part)
    doubt: set[str] = set()  # addresses in a line that reads as the event's own text ...
    sure: set[str] = set()  # ... and in a line that does not: a row of the guest list
    rows = []  # the lines that are not the event's own text
    for line in lines:
        key = _flat(line)
        found = addresses_in(line)
        on_card |= found  # a line that holds an address is never set aside: a guest's row reads the same
        if own_text[key] > 0:  # the title, or a line of the description, as often as the event's own text has it
            own_text[key] -= 1
            doubt |= found
            continue  # ... but it marks no organiser, shows no guests and names nobody: it may be the event's own text
        sure |= found
        rows.append(line)
        if len(found) == 1 and _marks_organiser(line):
            theirs |= found
    lines = rows
    doubt -= sure
    guest_card.remember(on_card)  # what an event's card lists is kept out of the history too
    was = {str(a).casefold() for a in before}
    wanted = {a.casefold() for a in approved}
    # Whose calendar it is is known from the account or from the card's own mark. Else one address nobody approved
    # may be the user's own.
    out = Compared(read=True, may_be_own=not was and not theirs, organiser=sorted((theirs & on_card) - wanted),
                   guests_shown=bool(sure) or any(_GUESTS.search(normalize(line)) for line in lines))
    names = {k.casefold(): v for k, v in (shown_as or {}).items() if v}
    for address in approved:
        key = address.casefold()
        if key in doubt:
            out.in_doubt.append(address)
        elif key in on_card:
            out.listed.append(address)
        elif names.get(key) and any(names_guest(line, address, names[key]) for line in lines):
            out.by_name.append(address)
        else:
            out.missing.append(address)
    out.in_text = sorted(doubt - wanted - was - theirs)
    out.others = sorted(on_card - wanted - was - theirs - set(out.in_text))
    return out


def card_addresses(plan: dict[str, Any]) -> set[str]:
    """The addresses the event's card listed when it was looked at before the question (``plan["card"]``)."""
    from .google_calendar import addresses_in

    out: set[str] = set()
    for mark in plan.get("card") or ():
        if isinstance(mark, (list, tuple)) and len(mark) > 1:
            out |= addresses_in(str(mark[1]))
    return out


def shown_names(guests: list[Guest]) -> dict[str, str]:
    """address -> the name the calendar itself showed for it: only a suggestion's own line pairs a name with an address."""
    return {g.address: g.name for g in guests if g.source == SUGGESTION and g.name}


NAMED = 6  # so many addresses are written out in a result; more are counted


def _some(addresses: Any) -> str:
    addresses = list(addresses)
    return ", ".join(addresses[:NAMED]) + (f" and {len(addresses) - NAMED} more" if len(addresses) > NAMED else "")


def told(compared: Compared, approved: Any = ()) -> str:
    """The comparison in words for the model: what is listed, what is not, and what nobody approved. ``approved``: the
    addresses the event was saved with, named where the list is the same (a result names what was saved)."""
    if not compared.read:
        return ("Its guest list could NOT be read again to compare it with what the user approved (its card did not open). "
                "Tell the user that it was saved and that the guests were not checked; never say that the guests are confirmed.")
    parts = []
    if compared.missing:
        how = ("its card shows no guests at all" if not compared.guests_shown else
               "the card may list them by a name instead" if not compared.others else "not by that address")
        parts.append(f"NOT listed on its card: {', '.join(compared.missing)} ({how})")
    if compared.strangers:
        parts.append(f"listed on its card and NOT approved by the user: {', '.join(compared.strangers)}"
                     + (" (one of them may be the user's own address as the organiser)" if compared.may_be_own else ""))
    if compared.unsure:
        parts.append(f"also listed on its card: {', '.join(compared.unsure)}, which nobody approved; it may be the user's own "
                     "address as the organiser, and neither the card nor the page says so")
    if compared.in_text:
        parts.append(f"its card also holds {', '.join(compared.in_text)}, which nobody approved, in a line that reads as the "
                     "event's own title or description: Voxling can not tell whether that is a guest too")
    if compared.in_doubt:
        parts.append(f"its card holds {', '.join(compared.in_doubt)} only in a line that reads as the event's own title or "
                     "description: Voxling can not tell whether that is the guest's own line")
    if not parts:
        extra = (" Its card also lists the organiser's own address." if compared.organiser else "")
        named = (f" {', '.join(compared.by_name)} {'are' if len(compared.by_name) > 1 else 'is'} listed there by the name "
                 "Google Calendar showed for that address." if compared.by_name else "")
        whom = f": {_some(approved)}" if approved else ""
        return f"Voxling opened the event again and its guest list is the one the user approved, by whole address{whom}.{named}{extra}"
    if compared.differs:
        return ("Voxling opened the event again and its guest list is NOT what the user approved: " + "; ".join(parts)
                + ". Tell the user exactly this, with each address in full, and never say that the guests are done.")
    if not compared.missing:
        return ("Voxling opened the event again, and could not confirm its guest list: " + "; ".join(parts) + ". Tell the "
                "user that it was saved and exactly this, with the address in full; never say that the guests are confirmed.")
    return ("Voxling opened the event again, and could not see every approved guest by the address: " + "; ".join(parts)
            + ". Tell the user that it was saved and which guests could not be checked; never say that they are confirmed.")


def with_whom(approved: list[str]) -> str:
    """The guests in a result, by the whole address: what the user approved on the card, which is what was typed in."""
    return f"Its guests, as the user approved them on the card: {_some(approved)}." if approved else ""


def after_new(out: SkillResult, compared: Compared, approved: list[str]) -> SkillResult:
    """A new event with guests, saved and found: what its card says of the guests decides whether it is done."""
    data = {**out.data, "guests_checked": compared.same, "guests_listed": len(compared.listed) + len(compared.by_name),
            "guests_missing": len(compared.missing), "guests_not_approved": len(compared.strangers),
            "guests_unsure": len(compared.unsure)}
    log.info("guests: after Save: %s; %d of %d approved listed, %d by name, %d other(s), %d the organiser's own",
             "same" if compared.same else "differs" if compared.differs else "not read" if not compared.read else "not all seen",
             len(compared.listed), len(approved), len(compared.by_name), len(compared.others), len(compared.organiser))
    # What its card says of the guests comes first: a result that is told aloud is cut short, and this is the part that
    # decides whether it is done. It names the addresses the event was saved with, as the card held them at the yes:
    # one that was typed on the card is not the one the question named, and the voice must not confirm the old one.
    verdict = told(compared, approved)
    summary = f"{verdict} {out.summary}" if compared.same else f"{verdict} {with_whom(approved)} {out.summary}"
    if compared.same:
        return replace(out, summary=summary, data=data, seen=f"{out.seen}; its card lists the approved guests")
    if compared.differs:
        return replace(out, ok=False, summary=summary, data=data, verified=False, error=NOT_AS_APPROVED,
                       seen=f"{out.seen}; its card does not list the approved guests")
    return replace(out, summary=summary, data=data, verified=None)


__all__ = ["CardLines", "Compared", "Guest", "KEY", "Looked", "Offered", "PASSED", "TOKEN", "account_of", "addresses",
           "after_new", "card", "card_addresses", "clear_field", "compare", "field_holds", "found", "in_words", "judge",
           "list_under", "log_found", "lookup", "notice_of", "of", "offered", "open_points", "passed_only", "people_text",
           "read_row", "reason", "resolve", "said_lines", "saved_card", "settle", "shown_names", "split", "tab_note",
           "to_remove", "told", "unsettled", "with_whom"]
