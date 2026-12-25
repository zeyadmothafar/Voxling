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

The same silence can follow a step the user was asked about. On 23 Dec 2026 they pressed Allow for a deletion, it ran, and
nothing was said or shown for 12.5 s, until they gave up and spoke. So how such a step ended (``StepEnd``) is owed to the
user until they know it: the voice tells it, or is asked once more to (``TELL_TEXT``), or Voxling writes it above the orb
itself (``LiveSession._watch_ends``). Those words are fixed and translated, not written by a model: they say no more than
Voxling knows.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from ...core import text as texts
from ...core.text import clip, fmt
from ..evidence import READ_ONLY_SKILLS, skill_verdict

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

# How a step ended that the user was asked about.
CONFIRMED, UNCONFIRMED, FAILED, DECLINED = "confirmed", "unconfirmed", "failed", "declined"

WAITING_NOTE = "[Voxling] Outcome waiting."  # how ``job_worker.job_note`` begins when a job stopped at such a question

TELL_TEXT = ("(Voxling: the user has not heard how this ended: \"{text}\"{why} Tell them now, aloud, in one short sentence "
             "with exactly that meaning, then do what is left of their request, if anything.{ask} If you have just told "
             "them, say nothing.)")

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
    step_ok: bool = False  # it stopped at a question, the user said yes, and that step was seen to work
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


@dataclass
class StepEnd:
    """How a step ended that the user allowed or refused, in words that are true whatever the voice does."""

    what: str  # the step, as the card with the question named it
    state: str
    why: str = ""  # for the model: why it did not work
    act: bool = False  # clicks and keys: a look at the screen may still show that they worked
    on_screen: bool = False  # the user can read it: the voice must not tell it as well

    def shown(self) -> str:
        what = clip(texts.recall(self.what) or self.what, 160)  # the text it was made from, to translate it
        if self.state == CONFIRMED:
            return fmt("Done: {what}", what=what)  # tr: above the orb: a step the user allowed is done; {what} is that step, such as 'Delete the note "Dentist"'
        if self.state == DECLINED:
            return fmt("Not done: {what}", what=what)  # tr: above the orb: the user said no to this step, so nothing happened
        if self.state == FAILED:
            return fmt("This step did not work: {what}", what=what)  # tr: above the orb: a step the user allowed was tried and failed
        return fmt("Voxling did this step, but could not check that it worked: {what}", what=what)  # tr: above the orb: e.g. Delete was pressed, but nobody could see whether it is gone

    def seen(self) -> None:
        """A look at the screen shows it done after all."""
        if self.state == UNCONFIRMED:
            self.state = CONFIRMED


def step_end(what: str, out: dict[str, Any], *, approved: bool, skill: str = "") -> StepEnd:
    """What the result of a step the user answered says about it. Only a change that was read back is "done"; one that ran
    out of time may still happen, and clicks and keys prove nothing by themselves."""
    if not approved:
        return StepEnd(what, DECLINED)
    ok = out.get("ok", "error" not in out) is not False
    if "needs_confirmation" in out:
        ok = True  # the step itself went through: the next one of the same call asks now
    if ok:
        verdict = skill_verdict(out) if skill else out.get("verified") is True
        return StepEnd(what, UNCONFIRMED if verdict is False else CONFIRMED, act=not skill)
    if skill and out.get("status") == "timeout":
        return StepEnd(what, UNCONFIRMED)
    return StepEnd(what, FAILED, " ".join(str(out.get("error") or "").split())[:200], act=not skill)


_AND = re.compile(r"(?<!\w)(?:and|then|after that|y|luego|despues|et|puis|ensuite|en|dan|daarna|ثم|وبعدين|بعدين|وبعدها)(?!\w)| و(?=\w{3})")


def asks_for_more(words: str) -> bool:
    """The user's request has several parts, so one step of it is not all of it."""
    from . import asked

    parts = [p for clause in asked.clauses(words) for p in _AND.split(clause)]
    return sum(asked.kind_of(p) in (asked.REQUEST, asked.LOOK) for p in parts if p.strip()) > 1


def tell_text(ends: Iterable[StepEnd], ask: str = "", how: str = "") -> str:
    """The note that asks the voice once more to say how these steps ended. ``ask``: a question that waits as well.
    ``how``: what to say of the guests of a question with a guest card (``tools.guests_ask``); such a question is passed
    on whole, because the user's yes covers every guest in it."""
    ends = list(ends)
    why = " ".join(e.why for e in ends if e.why).replace('"', "'")
    ask = " ".join(ask.split())[:4000 if how else 200].replace('"', "'")
    asking = f" A step is waiting for their answer too, so ask them: \"{ask}?\"" + (f" {how}" if how else "") if ask else ""
    return TELL_TEXT.format(text=" ".join(str(e.shown()) for e in ends).replace('"', "'"),
                            why=f" (What went wrong: {why})" if why else "", ask=asking)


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
