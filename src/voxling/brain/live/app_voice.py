"""The question Voxling asks in its own voice, before a spoken yes can allow a risky step.

The live model speaks in its own words, and text it read (a page, an email) can choose them: it could raise a command,
say "Shall I carry on?", and the user's yes would run it. So for a command, an install, a payment, a password or
something private (``GUARDED``), the app itself says what will happen: fixed words around the question card's own title
and reason, read by the voice Windows has on this PC. Only a yes begun after that counts (``LiveTools``); a click on the
card always does. No fixed word here reads as a yes, because a microphone can hear the loudspeaker.
"""
from __future__ import annotations

import asyncio
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from voxling.core import allow_all
from voxling.core.guest_card import SPOKEN_S
from voxling.core.text import N_

log = logging.getLogger("voxling.live.app_voice")

# "standing": Voxling's own question whether a kind of step shall run without asking from now on (``core.standing``).
GUARDED = ("command", "install", "pay", "credentials", "privacy", "standing")
_FROM_RISK = {"system": "command", "pay": "pay", "credentials": "credentials", "privacy": "privacy",
              "command": "command", "install": "install"}  # the safety gate's words for a step on the screen
_FROM_FACTS = {"pay": "pay", "secret": "credentials"}  # a connected app's tool (``connections.policy.classify``)

GUARDED_STANDING = "standing"
LEAD = N_("Permission needed:")  # tr: said aloud by Voxling, then what it wants to do; as short as it can be
# Not "Allow?": a microphone that hears it writes "Allow", which is a yes.
TAIL = N_("Shall I?")  # tr: said aloud by Voxling at the end of its question; as short as it can be, and never a word that means yes
TOO_LONG = N_("This is too long to read out. Read the card, and press Allow there if you want it.")  # tr: said aloud by Voxling; Allow is the button on the question card
PRESS_ALLOW = N_("Voxling cannot take a spoken answer for this one. Read the card on the screen, and press Allow there if you want this.")  # tr: said aloud; Allow is the button on the question card
# The same for Voxling's own question about a standing permission: its card's yes is "Always allow".
PRESS_ALWAYS = N_("Voxling cannot take a spoken answer for this one. Read the card on the screen, and press Always allow there if you want this.")  # tr: said aloud; Always allow is the button on the question card


def press_sentence(kind: str) -> str:
    """What the user hears when only a click answers a guarded question: it names the button its card has."""
    return PRESS_ALWAYS if kind == "standing" else PRESS_ALLOW


_QUOTED = re.compile("[\"\u201c\u00ab]\\s*(.+?)\\s*[\"\u201d\u00bb]")

SPOKEN_MAX = 330  # characters of what will happen that are read out; more is read on the card
SAY_MAX = 3  # the question is said so many times at most, then only a click counts
SPOKEN_EXTRA_S = SPOKEN_S  # a question said aloud waits this much longer for its answer


def guarded_kind(request: dict, facts: Any = None) -> str:
    """The kind of this question when only the app's own words may ask for a spoken yes, else ""."""
    kind = str(request.get("kind") or "")
    if kind == "risk":
        return _FROM_RISK.get(str(request.get("risk") or ""), "")
    if facts is not None:
        from voxling.connections.policy import classify

        kind = _FROM_FACTS.get(classify(facts), kind)
    return kind if kind in GUARDED else ""


def _facts(request: dict, say: Callable[[str], str]) -> list[str]:
    """What will happen, as short as it can truly be said: the skill's own short form (``Risk.spoken``), else the card's
    title and its reason. A reason that names the thing itself is enough without the title ('"invoice" is a program or
    script file, and opening it runs it.'), and why a setting did not skip the question is only on the card."""
    if request.get("say"):
        return [say(request["say"])]
    title = str(say(request.get("title") or ""))
    why = "" if request.get("by_model") else str(say(request.get("detail") or ""))
    for note in (*allow_all.NOTES.values(), *allow_all.OFF_NOTES.values()):
        why = why.replace(str(say(note)), "")
    named = _QUOTED.search(title)
    if named and why.strip() and named.group(1) in why:
        return [why]
    return [p for p in (title, why) if p.strip()]


def words(request: dict, kind: str) -> tuple[list[tuple[str, str, str]], bool]:
    """([(language, what will happen, the closing question)], whether a spoken answer can count): in the interface
    language, then in English for a PC without a voice for it. Built from the card, never from the model's words."""
    from voxling.ui.i18n import current, tr

    shown = str(request.get("title") or "")
    whole = not request.get("cut") and bool(shown.strip()) and "\u2026" not in f"{shown}{request.get('detail') or ''}" \
        and len(" ".join(_facts(request, str))) <= SPOKEN_MAX
    out = []
    for lang, say in ((current(), tr), ("en", str)):
        if any(lang == had for had, _f, _t in out):
            continue
        facts = say(LEAD)
        for part in _facts(request, say) if whole else ():
            facts += " " + " ".join(part.split()).rstrip(". ") + "."
        out.append((lang, facts, say(TAIL) if whole else say(PRESS_ALWAYS if kind == "standing" else TOO_LONG)))
    return out, whole


class AppVoice:
    """The voice on this PC. ``render`` gives the sound of the first variant that a voice here can read.

    Nothing goes online for it: the words can hold a command or an address."""

    def __init__(self, settings: Any, synth: Callable[[str, float, str], Any] | None = None) -> None:
        self._settings = settings
        self._make = synth
        self._made: dict[str, Any] = {}
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="app-voice")  # a Windows voice belongs to one thread

    def _voice(self, lang: str) -> Any:
        if lang in self._made:
            return self._made[lang]
        from ...voice.tts import WinRTSynth, installed_voices

        chosen = str(getattr(self._settings, "tts_voice", "") or "")
        fits = [v.id for v in installed_voices() if str(v.language).lower().split("-")[0] == lang.split("-")[0]]
        voice = None
        if fits:
            voice = (self._make or WinRTSynth)(chosen if chosen in fits else fits[0],
                                               getattr(self._settings, "tts_rate", 1.0), lang)
        self._made[lang] = voice
        return voice

    def _render(self, variants: list[tuple[str, str, str]]) -> tuple[bytes, bytes, str] | None:
        from .cascade import to_output

        for lang, facts, tail in variants:
            voice = self._voice(lang)
            if voice is None:
                continue
            sounds = [voice.synth(part) for part in (facts, tail)]
            first, last = (to_output(s.pcm, s.rate, s.channels) for s in sounds)
            if first and last:
                return first, last, f"{facts} {tail}"
        return None

    async def render(self, variants: list[tuple[str, str, str]]) -> tuple[bytes, bytes, str] | None:
        """(the sound of what will happen, of the closing question, the words), or None: no voice can say it."""
        try:
            return await asyncio.get_running_loop().run_in_executor(self._pool, self._render, variants)
        except Exception as exc:  # noqa: BLE001 - then only a click counts
            log.warning("the voice on this PC could not say a question: %s", type(exc).__name__)
            return None


__all__ = ["AppVoice", "GUARDED", "guarded_kind", "words"]
