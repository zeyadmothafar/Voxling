"""Which ``act`` calls of the live model go to the screen worker, and what an act leaves to be seen.

Measured 22 Dec 2026 on ``gemini-4-live``: "add a new expense of 42 dollars for Taxi and save it" in an app no skill
covers was handed over in 4 of 9 runs. In the others the model sent one ``act`` with every step in it (click, type, type,
click), without having seen what the first click opens, and said "I've added it" before anything had looked. On a real
form the live model took 15 to 24 s, once with nothing filled in; the screen worker did the same form in 9 s, and it
checks its own result.

The instruction sends such work to ``task``; this is the same rule in code, for the calls the model makes anyway.
``LiveTools._hand_over`` uses it before an ``act`` runs. One plain step ("press OK", "scroll down", "type hello", a search
box and Enter) is never handed over: ``act`` does it in under a second.

Only words and lines are read here; nothing is logged.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from . import asked
from .answers import YES, answer_kind

# Apps that skills or act rules of their own cover (Office, mail, calendars, files, Paint, code editors, web pages).
COVERED = frozenset(
    "excel winword powerpnt outlook olk ms-teams teams mspaint explorer code cursor notepad++ "
    "soffice soffice.bin scalc swriter simpress".split()) | asked._BROWSERS
# What a request can name that lies outside the window in front: then the job worker plans it, not the screen worker.
_HERE = frozenset({"app", "price"})

PLAIN, SEVERAL = "plain", "several"  # what an act did: one plain step, or several that belong together

_TARGET = re.compile(r'@"([^"]*)"|@([\w-]+)')
_TYPES = frozenset({"type", "paste"})
_PRESSES = frozenset({"click", "double", "drag"})
# Keys that only move, select or edit in place: pressing them finishes nothing.
_IDLE_KEYS = frozenset("ctrl shift tab a c x v z y left right up down home end pageup pagedown pgup pgdn backspace delete "
                       "space esc escape win".split())
_ENTER = frozenset({"enter", "return"})
_LAST_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"\s*$')
DONE_ALREADY = "\n(Done for it already, never repeat it: "

NOTE = ("Not run as single clicks: this is several steps in an app no skill covers, so Voxling's {who} does the user's "
        "whole request now and checks the result. Do none of it yourself and don't stop it. If you have not told the user "
        "yet, say in a few words that you're on it. Nothing is done yet: report only from the [Voxling] note that comes "
        "when it ends.")


def covered(app: Any) -> bool:
    """Skills (or act rules of their own) cover the app in front."""
    return str(app or "").strip().lower().removesuffix(".exe") in COVERED


def _keys(rest: str) -> frozenset[str]:
    return frozenset(k.strip().lower() for k in rest.split("+") if k.strip())


def _parts(lines: Any) -> list[tuple[str, str, str]]:
    """(verb, target, rest) of each line; verb "" for a line that says nothing."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    out = []
    for line in lines if isinstance(lines, (list, tuple)) else []:
        verb, _, rest = str(line).strip().partition(" ")
        found = _TARGET.search(rest)
        out.append((verb.lower(), (found.group(1) or found.group(2) or "").casefold() if found else "", rest.strip()))
    return out


def several_steps(lines: Any, *, opened: bool = False) -> bool:
    """The lines type something and then press something with it: a form, a new entry and its Save.

    Not: a search box and Enter, one line typed, clicks alone, a click that only puts the caret in the box typed into
    next. An ``open`` among them stays too: the window it acts in is not the one in front now (``opened``: the lines ran
    already, so that no longer matters)."""
    parts = [p for p in _parts(lines) if p[0] and p[0] != "wait"]
    if any(p[0] == "open" for p in parts) and not opened:
        return False
    places: set[str] = set()  # the boxes typed into, as far as the lines tell them apart
    place = 0
    for i, (verb, target, rest) in enumerate(parts):
        if verb in _TYPES:
            places.add(target or f"#{place}")
        elif verb in _PRESSES or (verb == "press" and target):
            later = next((p for p in parts[i + 1:] if not (p[0] == "press" and _keys(p[2]) == {"ctrl", "a"})), None)
            if verb == "click" and later is not None and later[0] in _TYPES and not later[1]:
                place += 1  # it only puts the caret there
            elif places:
                return True
        elif verb == "focus":
            place += 1
        elif verb == "press":
            keys = _keys(rest)
            if "tab" in keys:
                place += 1
            elif keys & _ENTER and len(keys) == 1:
                if len(places) > 1:
                    return True  # Enter after two boxes sends the form; after one it is a search or a line
            elif places and not keys <= _IDLE_KEYS:
                return True
    return False


def changes(lines: Any) -> bool:
    """The lines open, click, type or press something that can change what is there (not only scroll or point)."""
    return any(verb == "open" or verb in _TYPES or verb in _PRESSES
               or verb == "press" and (target or not _keys(rest) <= _IDLE_KEYS
                                       or _keys(rest) & {"delete", "backspace", "v", "x"})
               for verb, target, rest in _parts(lines))


def beyond(words: str, title: str = "") -> bool:
    """The request names something outside the window in front (a file, an email, a web page, a setting)."""
    return bool(asked.things(asked.fold(words)) - _HERE - asked.things(asked.fold(title)))


def typed(lines: Any) -> list[str]:
    """The texts the lines would type, in order."""
    found = [_LAST_QUOTED.search(rest) for verb, _target, rest in _parts(lines) if verb in _TYPES]
    return [m.group(1).strip() for m in found if m is not None and m.group(1).strip()]


def job_text(lines: Iterable[Any], done: Iterable[str] = (), planned: Any = ()) -> str:
    """The job in the user's own words (``Asked.lines``), "" when there are none. A "yes" or "do that" comes with what
    was said before it. ``planned``: the act lines the live model wanted to run. It heard the user's voice, and the
    written words can be garbled, so what it would have typed goes along when they do not have it. ``done`` names what
    was done for the request already."""
    recent = list(lines)[-4:]
    if not recent:
        return ""
    now = recent[-1]
    text = now.text.strip()
    if asked.kind_of(text) not in (asked.REQUEST, asked.LOOK) or answer_kind(text, "") == YES:
        before: list[str] = []
        for line in recent:
            if line.said:
                before.append(f"Voxling: {line.said[-300:]}")
            if line is not now:
                before.append(f"User: {line.text[:400]}")
        if before:
            text += "\n(Said before it, oldest first; it only tells what those words mean: " + " / ".join(before) + ")"
    heard = asked.fold(text)
    unheard = [x[:120] for x in dict.fromkeys(typed(planned)) if asked.fold(x) not in heard]
    if unheard:
        text += ("\n(Voxling's voice heard this and was about to type: " + "; ".join(f'"{x}"' for x in unheard[:8]) + ". The "
                 "words above are written down by ear and can be garbled: where they are unclear, this is what was meant.)")
    steps = "; ".join(x.strip() for x in done if x.strip())
    if steps:
        text += f"{DONE_ALREADY}{steps[-500:]}.)"
    return text


__all__ = ["DONE_ALREADY", "NOTE", "PLAIN", "SEVERAL", "beyond", "changes", "covered", "job_text", "several_steps", "typed"]
