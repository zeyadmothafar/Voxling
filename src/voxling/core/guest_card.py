"""The guest card: the one question before anything with a guest is saved, and what the user answers on it.

A calendar skill that would invite people gives the runner a card with its question (``skills.guests.card``): the event, and
every guest with the name that was said, the full address, where the address comes from and whether an invitation is
emailed. The app shows it (``ui.guest_card``) in place of the small question pill, for longer (``TIMEOUT_S``): a guest
without an address has a box on it, where the user types or pastes one, and a name that fits several people has their
names and addresses to choose from.

The yes itself travels like every other yes (``Bridge.confirmAnswered``). What the user typed or chose travels here: the
card puts it under the card's token as it changes (``put``), and the skill takes it once when it runs (``take``). So a
yes pressed on the card counts with what the card holds at that moment.

Only the card's own Yes button approves it (fourth review, 25 Dec 2026). The press leaves a mark under the card's token
(``press``), and the skill takes guests from no card without it (``pressed``, in ``skills.guests.settle``): whatever
says yes on the way (a spoken line, the model's ``confirm``, a workflow, Allow everything, an approval of another card),
nobody is invited by it.

A spoken line that is neither a plain yes nor a plain no takes the card away (``withdraw``): only a new card can be
approved. What was typed on the old one goes to the next card of the same event and the same request, and to no other
(``belongs``, ``carried``): there it is the guest's address in the question itself, so a yes never invites an address that
its question did not name. A spoken yes counts with the card as its question named it: what was typed after that is
read back in a new question first (``peek``, ``seal``).

Addresses that stood on a card are kept out of the history of jobs (``for_history``): they are remembered here, in memory
only, to be masked there.

Pure Python, no Qt. Nothing here is logged or written to a file: an address is someone's.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
import unicodedata
from typing import Any

TIMEOUT_S = 120.0  # a card with a box to type in waits this long for its answer
KEEP_S = 600.0  # an answer nobody took is dropped after this
CARRY_S = 180.0  # what was typed on a card that was taken away counts for the next card of its event this long
SPOKEN_S = 30.0  # a question Voxling says aloud itself waits this much longer
SHOWN_S = 0.6  # a card counts as seen this long after it came up: a yes begun before that was not said to it
OWN_WORDS = ("start", "heard")  # rows of the history that hold the user's own request and lines: stored as they said them
KIND = "guests"
CALENDAR_SKILL = "office.calendar_event"  # ``skills.events.NAME``: a row of the history that names it is a calendar step's
MASK = "***"  # in place of the part of an address before the @, in the history of jobs
MAX_KNOWN = 2000

_lock = threading.Lock()
_answers: dict[str, tuple[float, dict[int, str]]] = {}
_sealed: dict[str, float] = {}  # cards that a spoken yes approved as their question named them: nothing typed later counts
# Cards whose own Yes button was pressed, until the skill takes the press (once): when, and what the card held then.
_pressed: dict[str, tuple[float, dict[int, str]]] = {}
# The addresses a pressed card named, each with the event that card was for (``approve``): (address, the event's title).
_approved: dict[tuple[str, str], float] = {}
_cards: dict[str, tuple[float, str, str]] = {}  # a card's token -> (when, the event it is for, the request it is for)
# What a card that was taken away leaves for the next card of the same event: (when, the request, who was on it, what
# was typed on it by the words that were said for the guest).
_carry: dict[str, tuple[float, str, frozenset[str], dict[str, str]]] = {}
_known: dict[str, None] = {}  # addresses that stood on a card or an event's page, folded; the oldest go first
_ADDRESS = re.compile(r"[^\s<>()\[\]{},;:\"'`|\\/@=]+@((?:[^\s<>()\[\]{},;:\"'`|\\/@=.]+\.)+[^\W\d_]{2,})")


def new_token() -> str:
    return secrets.token_hex(8)


def _old(table: dict, now: float, keep: float = KEEP_S) -> None:
    for key in [k for k, v in table.items() if now - (v if isinstance(v, float) else v[0]) > keep]:
        del table[key]


def put(token: str, answers: dict[int, str]) -> None:
    """The card: what the user typed or chose so far, by each guest's place in the list (whole, each time). Nothing
    once a spoken yes has approved the card as its question named it (``seal``)."""
    if not token:
        return
    now = time.monotonic()
    clean = {int(k): str(v)[:400] for k, v in answers.items()}
    with _lock:
        _old(_answers, now)
        _old(_sealed, now)
        if str(token) not in _sealed:
            _answers[str(token)] = (now, clean)


def press(token: str, answers: dict[int, str] | None = None) -> None:
    """The card's own Yes button was pressed: the one thing that approves a guest card. Called by the card
    (``ui.guest_card``), and by nothing else in the app.

    The press holds what the card held at that moment (``answers``; without it, what the card last ``put``): the skill
    invites exactly that (``approval``). Until the fifth review (25 Dec 2026) the mark was the token alone, and the
    answers were read when the skill ran: text that changed in a box after the press was taken with it."""
    if not token:
        return
    now = time.monotonic()
    with _lock:
        _old(_pressed, now)
        held = answers if answers is not None else _answers.get(str(token), (now, {}))[1]
        _pressed[str(token)] = (now, {int(k): str(v)[:400] for k, v in held.items()})


def approval(token: str) -> dict[int, str] | None:
    """The skill, once: what this card held when its Yes button was pressed; None when it was not pressed, or longer ago
    than ``KEEP_S``. A press approves one run of one card: it is used up here. A card that a spoken yes sealed counts
    only where a spoken yes may approve at all (``card_answer.SPOKEN_YES``), with what it held then."""
    from voxling.core import card_answer

    now = time.monotonic()
    with _lock:
        got = _pressed.pop(str(token or ""), None)
        spoken = _sealed.get(str(token or "")) if card_answer.SPOKEN_YES else None
        if got is not None and now - got[0] <= KEEP_S:
            _answers.pop(str(token or ""), None)
            return dict(got[1])
        if spoken is not None and now - spoken <= KEEP_S:
            held = _answers.pop(str(token or ""), None)
            return dict(held[1]) if held is not None else {}
    return None


def pressed(token: str) -> bool:
    """Was this card's Yes button pressed? As ``approval``, which it uses up."""
    return approval(token) is not None


def approve(addresses: Any, event: str) -> None:
    """The skill, at ``guests.settle``: these addresses were on a card for the event of this title, and its Yes button
    was pressed. For a look at an event's page (``guest_field.strangers``): the page of THAT event that holds such an
    address may be saved by a job that goes on from where the skill stopped. Kept as long as a press is (``KEEP_S``),
    for this run of the app only. A card with no title approves nothing here."""
    now, title = time.monotonic(), _flat(event)
    with _lock:
        _old(_approved, now)
        for address in addresses or ():
            if title and str(address or "").strip():
                _approved[(str(address).strip().casefold(), title)] = now


def approved(event: str) -> set[str]:
    """The addresses that a pressed guest card named for the event of this title, a short while ago. An approval is
    for one event: the same address on another event's page was approved by nobody."""
    now, title = time.monotonic(), _flat(event)
    with _lock:
        _old(_approved, now)
        return {address for address, of in _approved if title and of == title}


def take(token: str) -> dict[int, str]:
    """The skill, once: what the card held when the user said yes. {} when nothing was typed or chosen on it."""
    with _lock:
        got = _answers.pop(str(token or ""), None)
    return dict(got[1]) if got is not None else {}


def peek(token: str) -> dict[int, str]:
    """What the card holds now that its question did not name: what the user typed or chose on it. Nothing is taken."""
    with _lock:
        got = _answers.get(str(token or ""))
    return dict(got[1]) if got is not None else {}


def seal(token: str) -> None:
    """A spoken yes approved this card as its question named it: nothing typed on it from now on reaches the skill."""
    if not token:
        return
    with _lock:
        _answers.pop(str(token), None)
        _sealed[str(token)] = time.monotonic()


def drop(token: str) -> None:
    with _lock:
        _answers.pop(str(token or ""), None)
        _cards.pop(str(token or ""), None)
        _pressed.pop(str(token or ""), None)


def _said(guest: dict) -> str:
    return " ".join(str(guest.get("said") or "").casefold().split())


def _who(guest: dict) -> str:
    """One guest, to know the same list again: the address, or the words that were said while there is none."""
    address = str(guest.get("address") or "").strip().casefold()
    return address or "?" + _said(guest)


def _flat(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def belongs(token: str, event: str, job: str) -> None:
    """This card is for this event, asked about for this request (the user's words for the job): what is typed on it can
    only ever go to another card of the same two."""
    if not token or not event or not _flat(job):
        return
    now = time.monotonic()
    with _lock:
        _old(_cards, now)
        _cards[str(token)] = (now, str(event), _flat(job))


def withdraw(card: Any, said: Any = "") -> None:
    """The user answered a card with something else than a plain yes or no: the card is gone, and nothing on it is
    approved any more. Who was on it and what was typed on it are kept for the next card of the same event and request
    (``carried``); for a card that is bound to none (``belongs``), nothing is kept. ``said``: the line that took it away.
    When it says no, or that something is wrong (``card_answer.rejects``), what was typed is not kept either: an address
    the user has just turned down in words is not named to them again (fourth review, 25 Dec 2026)."""
    from voxling.core import card_answer

    guests = [g for g in (card.get("guests") if isinstance(card, dict) else None) or () if isinstance(g, dict)]
    token = str(card.get("token") or "") if isinstance(card, dict) else ""
    answers = take(token)
    typed = {_said(guests[i]): text for i, text in answers.items() if 0 <= i < len(guests) and _said(guests[i])}
    if card_answer.rejects(said):
        typed = {}
    now = time.monotonic()
    with _lock:
        _pressed.pop(token, None)
        where = _cards.pop(token, None)
        _old(_carry, now, CARRY_S)
        if where is not None:
            _carry[where[1]] = (now, where[2], frozenset(_who(g) for g in guests), typed)


def carried(event: str, job: str, guests: Any) -> tuple[bool, dict[int, str]]:
    """For a new card of ``event``, asked about for the request ``job``, once: (it lists the same guests as the card of
    this event that was just taken away, what was typed on that card for a guest who is on this one too, by their place
    here). (False, {}) for another event, another request (the same one may have more words after it now), or after
    ``CARRY_S``: nothing typed on a card ever reaches a card of something else."""
    now = time.monotonic()
    with _lock:
        was = _carry.pop(str(event or ""), None) if event else None
    guests = [g for g in guests or () if isinstance(g, dict)]
    if was is None or now - was[0] > CARRY_S or not guests or not _flat(job).startswith(was[1]):
        return False, {}
    typed = {i: was[3][_said(g)] for i, g in enumerate(guests) if _said(g) in was[3]}
    return frozenset(_who(g) for g in guests) == was[2], typed


def forget() -> None:
    """Nothing is kept of the cards so far: no card that was taken away, no address to mask (a fresh start, for tests)."""
    with _lock:
        _carry.clear()
        _cards.clear()
        _sealed.clear()
        _pressed.clear()
        _approved.clear()
        _known.clear()


# --------------------------------------------------------------------------- out of the history of jobs


def remember(addresses: Any) -> None:
    """Addresses a calendar step had to do with (a guest's, one offered for a name, one on an event's card): they are
    masked wherever the history of jobs would hold them (``for_history``). In memory only."""
    found = [str(a).strip().casefold() for a in addresses or () if "@" in str(a)]
    if not found:
        return
    with _lock:
        for address in found:
            _known.pop(address, None)
            _known[address] = None
        while len(_known) > MAX_KNOWN:
            del _known[next(iter(_known))]


_UNSEEN = "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"
_BETWEEN = f"[\\s{_UNSEEN}]*"
_AT = "(?:@|\uff20|%40)"


def _squeezed(text: str) -> str:
    """A text with nothing between its letters, to find an address that was written with spaces or unseen marks in it."""
    flat = unicodedata.normalize("NFKC", text).casefold().replace("%40", "@")
    return "".join(c for c in flat if not c.isspace() and c not in _UNSEEN)


def _spread(address: str) -> re.Pattern:
    """An address as it may stand in a line with spaces or unseen marks between its letters, and its @ written out."""
    local, _, domain = address.partition("@")
    return re.compile(_BETWEEN.join(map(re.escape, local)) + _BETWEEN + _AT + _BETWEEN + _BETWEEN.join(map(re.escape, domain)),
                      re.I)


def _spoken(text: str, known: set[str], every: bool) -> str:
    """``text`` with an address that is said in words ("sara at example dot com") masked like a written one."""
    try:
        from voxling.skills import spoken_address  # words only: no part of the skills' machinery is loaded with it
        from voxling.skills.when import normalize
    except Exception:  # noqa: BLE001 - without the reader, what is written is still masked
        return text
    if not spoken_address._AT_WORD.search(normalize(text)):
        return text
    words = text.split(" ")
    out: list[str] = []
    i = 0
    while i < len(words):
        hit = None
        for end in range(min(len(words), i + 16), i + 2, -1):  # the longest stretch that reads as one address
            piece = " ".join(words[i:end]).strip(" .,;:!?\"'()")
            said = spoken_address.written(piece) if piece and "@" not in piece else ""
            if said and "@" in said and (every or said.casefold() in known):
                hit = (end, said)
                break
        if hit is None:
            out.append(words[i])
            i += 1
            continue
        out.append(f"{MASK}@{hit[1].partition('@')[2]}")
        i = hit[0]
    return " ".join(out)


def mask(text: str, *, every: bool = False) -> str:
    """``text`` with the part before the @ masked in each address a calendar step had to do with (``remember``), or in
    every address (``every``). The part after the @ stays: it says which organisation, not who. An address is found
    also with spaces or unseen marks in it, with "%40" or a wide @ for its sign, and said in words."""
    with _lock:
        known = set(_known)
    if not every and not known:
        return text
    if "@" in text or "\uff20" in text or "%40" in text.casefold():
        squeezed = _squeezed(text)
        for address in [a for a in known if a in squeezed]:
            text = _spread(address).sub(lambda m, a=address: f"{MASK}@{a.partition('@')[2]}", text)

        def one(match: re.Match) -> str:
            whole = match.group(0).strip(".'\u2019\u2018").casefold()
            return f"{MASK}@{match.group(1)}" if every or whole in known else match.group(0)

        text = _ADDRESS.sub(one, text)
    return _spoken(text, known, every)


def _names_calendar(value: Any) -> bool:
    if isinstance(value, str):
        return CALENDAR_SKILL in value
    if isinstance(value, dict):
        return any(_names_calendar(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_names_calendar(v) for v in value)
    return False


def _masked(value: Any, every: bool) -> Any:
    if isinstance(value, str):
        return mask(value, every=every)
    if isinstance(value, dict):
        return {k: _masked(v, every) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(v, every) for v in value]
    return value


def for_history(data: dict[str, Any], kind: str = "", own: Any = ()) -> dict[str, Any]:
    """One row of a job's history (``brain.history.RunLog.event``) as it may be written: in a row of a calendar step
    (it names the calendar skill) no address keeps the part before its @; in every other row of Voxling's own (what it
    said, a receipt, the end of the job), the addresses a calendar step had to do with are masked the same way.

    The user's own words are stored as they were said: their request and lines (``OWN_WORDS``), and the fields of a row
    that ``own`` names (a step of a workflow's own run is the request the user wrote for it). They are theirs, the app
    reads them back to do a job again (a workflow, "as last time"), and an address in them is one the user gave."""
    if kind in OWN_WORDS:
        return data
    kept = {k: data[k] for k in own or () if k in data}
    rest = {k: v for k, v in data.items() if k not in kept}
    return {**_masked(rest, _names_calendar(rest)), **kept} if kept else _masked(data, _names_calendar(data))


def kept_out(text: Any) -> bool:
    """Does this hold an address that was masked for the history? Such a step can not be done again from its row, and
    such an address is nobody's: it is never taken as a guest's."""
    return f"{MASK}@" in str(text or "")


def of(request: Any) -> dict | None:
    """The guest card of a question, or None for an ordinary one."""
    card = request.get("card") if isinstance(request, dict) else None
    return card if isinstance(card, dict) and card.get("kind") == KIND else None


def seconds(request: Any, usual: float) -> float:
    """How long a question waits for its answer: the usual time, longer for a guest card, and for one that Voxling
    first says aloud (``spoken``: ``brain.live.app_voice``)."""
    if of(request) is not None:
        return max(float(usual), TIMEOUT_S)
    return float(usual) + (SPOKEN_S if isinstance(request, dict) and request.get("spoken") else 0.0)


__all__ = ["CALENDAR_SKILL", "KIND", "MASK", "SHOWN_S", "TIMEOUT_S", "approval", "approve", "approved", "belongs", "carried", "drop", "for_history", "forget",
           "kept_out", "mask", "new_token", "of", "peek", "press", "pressed", "put", "remember", "seal", "seconds", "take",
           "withdraw"]
