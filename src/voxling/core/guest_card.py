"""The guest card: the one question before anything with a guest is saved, and what the user answers on it.

A calendar skill that would invite people gives the runner a card with its question (``skills.guests.card``): the event, and
every guest with the name that was said, the full address, where the address comes from and whether an invitation is
emailed. The app shows it (``ui.guest_card``) in place of the small question pill, for longer (``TIMEOUT_S``): a guest
without an address has a box on it, where the user types or pastes one, and a name that fits several people has their
names and addresses to choose from.

The yes itself travels like every other yes (``Bridge.confirmAnswered``). What the user typed or chose travels here: the
card puts it under the card's token as it changes (``put``), and the skill takes it once when it runs (``take``). So a
yes that was spoken counts with what the card held at that moment.

A spoken line that is neither a plain yes nor a plain no takes the card away (``withdraw``): only a new card can be
approved. What was typed on the old one is kept for the next card that has that guest, and the next card knows when it
lists the same guests again (``carried``).

Addresses that stood on a card are kept out of the history of jobs (``for_history``): they are remembered here, in memory
only, to be masked there.

Pure Python, no Qt. Nothing here is logged or written to a file: an address is someone's.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
from typing import Any

TIMEOUT_S = 120.0  # a card with a box to type in waits this long for its answer
KEEP_S = 600.0  # an answer nobody took is dropped after this
CARRY_S = 180.0  # a card that was taken away counts for the next card this long
OWN_WORDS = ("start", "heard")  # rows of the history that hold the user's own request and lines: stored as they said them
KIND = "guests"
CALENDAR_SKILL = "office.calendar_event"  # ``skills.events.NAME``: a row of the history that names it is a calendar step's
MASK = "***"  # in place of the part of an address before the @, in the history of jobs
MAX_KNOWN = 2000

_lock = threading.Lock()
_answers: dict[str, tuple[float, dict[int, str]]] = {}
_withdrawn: tuple[float, frozenset[str], dict[str, str]] | None = None
_known: dict[str, None] = {}  # addresses that stood on a card or an event's page, folded; the oldest go first
_ADDRESS = re.compile(r"[^\s<>()\[\]{},;:\"'`|\\/@=]+@((?:[^\s<>()\[\]{},;:\"'`|\\/@=.]+\.)+[^\W\d_]{2,})")


def new_token() -> str:
    return secrets.token_hex(8)


def put(token: str, answers: dict[int, str]) -> None:
    """The card: what the user typed or chose so far, by each guest's place in the list (whole, each time)."""
    if not token:
        return
    now = time.monotonic()
    clean = {int(k): str(v)[:400] for k, v in answers.items()}
    with _lock:
        for old in [t for t, (at, _a) in _answers.items() if now - at > KEEP_S]:
            del _answers[old]
        _answers[str(token)] = (now, clean)


def take(token: str) -> dict[int, str]:
    """The skill, once: what the card held when the user said yes. {} when nothing was typed or chosen on it."""
    with _lock:
        got = _answers.pop(str(token or ""), None)
    return dict(got[1]) if got is not None else {}


def drop(token: str) -> None:
    with _lock:
        _answers.pop(str(token or ""), None)


def _said(guest: dict) -> str:
    return " ".join(str(guest.get("said") or "").casefold().split())


def _who(guest: dict) -> str:
    """One guest, to know the same list again: the address, or the words that were said while there is none."""
    address = str(guest.get("address") or "").strip().casefold()
    return address or "?" + _said(guest)


def withdraw(card: Any) -> None:
    """The user answered a card with something else than a plain yes or no: the card is gone, and nothing on it is
    approved any more. Who was on it and what was typed on it are kept for the next card (``carried``)."""
    global _withdrawn
    guests = [g for g in (card.get("guests") if isinstance(card, dict) else None) or () if isinstance(g, dict)]
    answers = take(str(card.get("token") or "")) if isinstance(card, dict) else {}
    typed = {_said(guests[i]): text for i, text in answers.items() if 0 <= i < len(guests) and _said(guests[i])}
    with _lock:
        _withdrawn = (time.monotonic(), frozenset(_who(g) for g in guests), typed)


def carried(guests: Any) -> tuple[bool, dict[int, str]]:
    """For a new card, once: (it lists the same guests as the card that was just withdrawn, what was typed on that card
    for a guest who is on this one too, by their place here). (False, {}) when no card was withdrawn lately."""
    global _withdrawn
    with _lock:
        was, _withdrawn = _withdrawn, None
    guests = [g for g in guests or () if isinstance(g, dict)]
    if was is None or time.monotonic() - was[0] > CARRY_S or not guests:
        return False, {}
    typed = {i: was[2][_said(g)] for i, g in enumerate(guests) if _said(g) in was[2]}
    return frozenset(_who(g) for g in guests) == was[1], typed


def forget() -> None:
    """Nothing is kept of the cards so far: no card that was taken away, no address to mask (a fresh start, for tests)."""
    global _withdrawn
    with _lock:
        _withdrawn = None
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


def mask(text: str, *, every: bool = False) -> str:
    """``text`` with the part before the @ masked in each address a calendar step had to do with (``remember``), or in
    every address (``every``). The part after the @ stays: it says which organisation, not who."""
    if "@" not in text:
        return text
    with _lock:
        known = set(_known)

    def one(match: re.Match) -> str:
        whole = match.group(0).strip(".'’‘").casefold()
        return f"{MASK}@{match.group(1)}" if every or whole in known else match.group(0)

    return _ADDRESS.sub(one, text)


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


def for_history(data: dict[str, Any], kind: str = "") -> dict[str, Any]:
    """One row of a job's history (``brain.history.RunLog.event``) as it may be written: in a row of a calendar step
    (it names the calendar skill) no address keeps the part before its @; in every other row of Voxling's own (what it
    said, a receipt, the end of the job), the addresses a calendar step had to do with are masked the same way.

    The user's own request and lines (``OWN_WORDS``) are stored as they were said: they are theirs, the app reads them
    back to do a job again (a workflow, "as last time"), and an address in them is one the user gave."""
    return data if kind in OWN_WORDS else _masked(data, _names_calendar(data))


def kept_out(text: Any) -> bool:
    """Does this hold an address that was masked for the history? Such a step can not be done again from its row."""
    return f"{MASK}@" in str(text or "")


def of(request: Any) -> dict | None:
    """The guest card of a question, or None for an ordinary one."""
    card = request.get("card") if isinstance(request, dict) else None
    return card if isinstance(card, dict) and card.get("kind") == KIND else None


def seconds(request: Any, usual: float) -> float:
    """How long a question waits for its answer: the usual time, and longer for a guest card."""
    return max(float(usual), TIMEOUT_S) if of(request) is not None else float(usual)


__all__ = ["CALENDAR_SKILL", "KIND", "MASK", "TIMEOUT_S", "carried", "drop", "for_history", "forget", "kept_out", "mask",
           "new_token", "of", "put", "remember", "seconds", "take", "withdraw"]
