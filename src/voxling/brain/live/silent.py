"""The live model answers a request with nothing: Voxling carries on from the user's own words.

Measured on 22 Dec 2026 (``scripts/window_words_bench.py`` with what went over the connection): the service was not
slow. About 2 to 3 s after the words it ended its turn with nothing in it (``generationComplete`` and
``turnComplete``; no sound, no words, no tool call), and often did the same to each note that asked again. It comes in
spells: nine such turns in one run of ten phrases, none in the next. The model did write something: all 12 of these
turns whose tokens were counted cost 56 to 64 output tokens and had no thinking tokens, which none of 92 others did.
Once the end of it came through as words, "setName:apps.window_state}": a call of the ``skill`` tool, written wrongly,
which the service drops without a word.

So an empty turn is taken for what it is, at once (``LiveSession._empty_turn``). The model is asked once more. When
that gets nothing either, ``LiveSession._take_over`` decides here what the words were:

- ``WORK``: they go to the job worker (``task``), which plans and runs the steps with the questions, checks, limits
  and modes of any job. ``OwnJob`` remembers it, so a voice that wakes up late joins it and repeats nothing.
- ``ANSWER``: a question gets a short written answer above the orb (``write``), and the voice is asked to say it.
- ``NOTHING``: words that were not meant for Voxling (a TV, somebody else in the room) start nothing.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..evidence import READ_ONLY_SKILLS

log = logging.getLogger("voxling.live")

WORK, ANSWER, NOTHING, DONE = "work", "answer", "nothing", "done"
WANTED_S = 2.0  # the longest the decision model may take; then the words alone decide
WRITE_S = 6.0  # ... and the written answer
WRITE_TOKENS = 220
WORK_AT = 0.6  # the decision model must be this sure that the words ask for work ...
WORK_AT_ASKED = 0.35  # ... or this sure when they also read as a request (``asked.kind_of``)

# True while Voxling itself starts the job: that call of ``task`` is not one of the live model's.
STARTING: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_starts_own_job", default=False)

SAY_TEXT = ("(Voxling: the user got no spoken answer. This is on their screen now: \"{text}\" Say it to them aloud, with "
            "that meaning and nothing more. Call no tool.)")

_SYSTEM = (
    "You are Voxling, a voice assistant on the user's Windows PC. Your voice did not answer, so your answer is shown to "
    "the user as a short text. Write only that text: one to three short plain sentences in {language}, no markdown, no "
    "greeting, nothing about your voice or about notes. {facts_rule}")
_FROM_KNOWLEDGE = (
    "Answer the user's last words from what you know and from the conversation below. You have no internet, and of the "
    "screen you know only what is below. When the answer needs more (today's facts, a price, what a picture shows), "
    "say in one sentence that you can't tell right now and ask them to say it again. Never claim that anything was done.")
_FROM_NOTE = (
    "Tell the user what the note from Voxling below says, following what it tells you to say and not to say. Add nothing "
    "that is not in it. If it asks the user something, ask it.")


@dataclass
class OwnJob:
    """A job Voxling started from the user's words because the live model answered nothing."""

    heard: int  # how many of the user's lines had been heard: a new line ends this record's say
    note: str = ""  # for the worker: what was said, and the steps that already worked
    outcome: str = ""  # how it ended (``JobOutcome.outcome``), "" while it runs
    worked: set[str] = field(default_factory=set)  # the steps of it that worked (``step_keys``)
    started: asyncio.Event = field(default_factory=asyncio.Event)  # it runs, or it did not start after all

    def did(self, name: str, args: Any, result: Any) -> None:
        if isinstance(result, dict) and result.get("ok") is True:
            self.worked |= step_keys(name, args)

    def repeats(self, name: str, args: Any) -> bool:
        """The live model's own call after this job ended would do again what the job did. After a job that did all of
        it, that is every step that changes something; after one that failed halfway, the steps that worked."""
        keys = step_keys(name, args)
        if not keys:
            return False
        return self.outcome in ("verified", "not_verified") or bool(keys & self.worked)


def step_keys(name: str, args: Any) -> set[str]:
    """What names a step that changes something: the skill, each line of an ``act``, a job. Empty for a look."""
    args = args if isinstance(args, dict) else {}
    if name == "skill":
        skill = str(args.get("name") or "").strip()
        return set() if not skill or skill in READ_ONLY_SKILLS else {skill}
    if name == "act":
        lines = args.get("lines")
        lines = lines.splitlines() if isinstance(lines, str) else lines if isinstance(lines, list) else []
        return {"act " + " ".join(str(line).casefold().split()) for line in lines if str(line).strip()}
    if name == "task":
        return {"task"} if args.get("op") == "delegate" else set()
    return {name} if name in ("screen_job", "undo") else set()


# --------------------------------------------------------------------------- what the words were


def _question(steps: bool) -> list[Any]:
    from ..decide import Question

    out = [Question(
        "wanted", "choice",
        "The assistant heard these latest words and has not reacted. What do they call for?",
        options={
            WORK: "they ask the assistant to do something on the PC, or to look something up in the user's files, apps, "
                  "calendar, mail or on the web for them",
            ANSWER: "they ask or tell the assistant something that it can answer in words alone, from what it knows or "
                    "from the conversation",
            NOTHING: "they are not meant for the assistant (a TV, music, people talking to each other), or are a "
                     "fragment that asks for nothing",
        })]
    if steps:
        out.append(Question(
            "unfinished", "yes_no",
            "Compare the user's request with the steps already done. Is a part of the request still to be done?",
            yes_means="a part of the request has no step that worked for it yet",
            no_means="the steps that worked cover the whole request"))
    return out


def in_code(request: str) -> str:
    """What the words are, with no decision model: only a plain request is work, only a plain question is answered."""
    from . import asked

    kind = asked.kind_of(request)
    if kind in (asked.REQUEST, asked.LOOK):
        return WORK
    return ANSWER if kind in (asked.QUESTION, asked.META) else NOTHING


async def wanted(backend: Any, request: str, lines: Iterable[Any], steps: list[str]) -> str:
    """``WORK``, ``ANSWER``, ``NOTHING``, or ``DONE`` (the steps already did all of it, and only the user was not
    told). ``backend``: the decision model, or None. A request with steps was one: it is work, or done."""
    by_code = WORK if steps else in_code(request)
    if backend is None:
        return by_code
    from ..decide import ask_or_none, yes_no_verdict
    from .asked import talk

    context = talk("(nothing yet)", lines).rsplit("\nThe assistant is about to do", 1)[0]
    if steps:
        context += "\nSteps already done for it:\n" + "\n".join(f"- {line}" for line in steps[-12:])
    try:
        answers = await asyncio.wait_for(ask_or_none(backend, None, context, _question(bool(steps))), WANTED_S)
    except asyncio.TimeoutError:
        log.info("live: the decision model took too long to say what the words were")
        answers = None
    if steps:
        return DONE if yes_no_verdict((answers or {}).get("unfinished")) == "no" else WORK
    answer = (answers or {}).get("wanted")
    if answer is None or answer.refused or not answer.choice:
        return by_code
    work = answer.probabilities.get(WORK, answer.confidence if answer.choice == WORK else 0.0)
    if work >= (WORK_AT_ASKED if by_code == WORK else WORK_AT):
        return WORK
    return NOTHING if answer.choice == NOTHING else ANSWER


def worker_note(lines: Iterable[Any], steps: list[str]) -> str:
    """What the worker reads besides the user's own words: what was said before them, and what is done already."""
    recent = list(lines)[-4:]
    said: list[str] = []
    for i, line in enumerate(recent):
        if line.said:
            said.append(f"Voxling: {line.said[-300:]}")
        said.append(f"User: {line.text[:500]}")
    out = ["The voice assistant did not react, so the request is in the user's own words. If their latest words are not "
           "a request for the assistant, do nothing and finish with ok false."]
    if len(said) > 1:
        out.append("What was said, the latest last (it tells what \"it\", \"that\" or a \"yes\" means; do only what the "
                   "latest words ask):\n" + "\n".join(said))
    done = [line for line in steps[-12:] if not line.startswith("task:")]
    if done:
        out.append("Steps already done for this request; never repeat one that worked:\n"
                   + "\n".join(f"- {line}" for line in done))
    return "\n\n".join(out)


# --------------------------------------------------------------------------- the written answer


async def write(provider: Any, lines: Iterable[Any], *, language: str, note: str = "", screen: str = "") -> str:
    """The text the user reads when the voice says nothing: Voxling's ``note`` in their language, or, without one,
    the answer to their last words. "" when the model gives none. Raises on a failing provider."""
    from ...core.types import ChatMessage

    system = _SYSTEM.format(language=language or "the user's language",
                            facts_rule=_FROM_NOTE if note else _FROM_KNOWLEDGE)
    said: list[str] = []
    for line in list(lines)[-4:]:
        if line.said:
            said.append(f"Voxling: {line.said[-300:]}")
        said.append(f"User: {line.text[:600]}")
    user = "The conversation, the latest last:\n" + "\n".join(said)
    if note:
        user += f"\n\nNote from Voxling: {note[:2000]}"
    elif screen:
        user += f"\n\nThe window in front: {screen[:300]}"
    reply = ""
    async for delta in provider.stream([ChatMessage(role="system", text=system), ChatMessage(role="user", text=user)],
                                       max_tokens=WRITE_TOKENS, effort="low"):
        reply += delta
    text = " ".join(reply.split()).strip().strip('"*`').strip()
    return text if len(text) <= 600 else text[:599].rstrip() + "…"
