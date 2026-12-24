"""The guest card: the one question before anything with a guest is saved, and what the user answers on it.

A calendar skill that would invite people gives the runner a card with its question (``skills.guests.card``): the event, and
every guest with the name that was said, the full address, where the address comes from and whether an invitation is
emailed. The app shows it (``ui.guest_card``) in place of the small question pill, for longer (``TIMEOUT_S``): a guest
without an address has a box on it, where the user types or pastes one, and a name that fits several people has their
names and addresses to choose from.

The yes itself travels like every other yes (``Bridge.confirmAnswered``). What the user typed or chose travels here: the
card puts it under the card's token as it changes (``put``), and the skill takes it once when it runs (``take``). So a
yes that was spoken counts with what the card held at that moment.

Pure Python, no Qt. Nothing here is logged or written to a file: an address is someone's.
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

TIMEOUT_S = 120.0  # a card with a box to type in waits this long for its answer
KEEP_S = 600.0  # an answer nobody took is dropped after this
KIND = "guests"

_lock = threading.Lock()
_answers: dict[str, tuple[float, dict[int, str]]] = {}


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


def of(request: Any) -> dict | None:
    """The guest card of a question, or None for an ordinary one."""
    card = request.get("card") if isinstance(request, dict) else None
    return card if isinstance(card, dict) and card.get("kind") == KIND else None


def seconds(request: Any, usual: float) -> float:
    """How long a question waits for its answer: the usual time, and longer for a guest card."""
    return max(float(usual), TIMEOUT_S) if of(request) is not None else float(usual)


__all__ = ["KIND", "TIMEOUT_S", "drop", "new_token", "of", "put", "seconds", "take"]
