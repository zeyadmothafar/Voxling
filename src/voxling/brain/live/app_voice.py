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
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from voxling.core.guest_card import SPOKEN_S
from voxling.core.text import N_

log = logging.getLogger("voxling.live.app_voice")

GUARDED = ("command", "install", "pay", "credentials", "privacy")
_FROM_RISK = {"system": "command", "pay": "pay", "credentials": "credentials", "privacy": "privacy",
              "command": "command", "install": "install"}  # the safety gate's words for a step on the screen
_FROM_FACTS = {"pay": "pay", "secret": "credentials"}  # a connected app's tool (``connections.policy.classify``)

LEADS = {
    "command": N_("Voxling needs your permission for something that runs on this PC."),  # tr: said aloud by Voxling, then what runs
    "install": N_("Voxling needs your permission to change the programs on this PC."),  # tr: said aloud by Voxling, then which program
    "pay": N_("Voxling needs your permission to pay for or order something."),  # tr: said aloud by Voxling, then what
    "credentials": N_("Voxling needs your permission to use a password or sign you in."),  # tr: said aloud by Voxling, then the step
    "privacy": N_("Voxling needs your permission to read or send something private."),  # tr: said aloud by Voxling, then what
}
TAIL = N_("Do you want this?")  # tr: said aloud by Voxling at the end of its question; never use a word that means yes here
TOO_LONG = N_("The rest is too long to read out. Read it on the card, and press Allow there if you want this.")  # tr: said aloud by Voxling; Allow is the button on the question card
PRESS_ALLOW = N_("Voxling cannot take a spoken answer for this one. Read the card on the screen, and press Allow there if you want this.")  # tr: said aloud; Allow is the button on the question card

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


def words(request: dict, kind: str) -> tuple[list[tuple[str, str, str]], bool]:
    """([(language, what will happen, the closing question)], whether a spoken answer can count): in the interface
    language, then in English for a PC without a voice for it. Built from the card, never from the model's words."""
    from voxling.ui.i18n import current, tr

    title, why = request.get("title") or "", "" if request.get("by_model") else request.get("detail") or ""
    whole = not request.get("cut") and len(f"{title} {why}") <= SPOKEN_MAX and "\u2026" not in f"{title}{why}" \
        and bool(str(title).strip())
    out = []
    for lang, say in ((current(), tr), ("en", str)):
        if any(lang == had for had, _f, _t in out):
            continue
        parts = [say(LEADS[kind])]
        if whole:
            parts += [say(p) for p in ((why,) if kind == "install" and why else (title, why)) if str(p).strip()]
        facts = " ".join(" ".join(str(p).split()).rstrip(". ") + "." for p in parts)
        out.append((lang, facts, say(TAIL) if whole else say(TOO_LONG)))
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
