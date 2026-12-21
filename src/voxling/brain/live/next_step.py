"""The next concrete step of a request that stopped halfway (Settings > Conversation, ``live_next_step``).

On 21 Dec 2026 three of four multi-step requests ended the same way: one step worked (a search, reading six
articles, saving a workbook), the request check said "unfinished", and the plain reminder ("the request is not
finished yet, continue only the missing steps") moved nothing: Gemini Live answered with words alone or not at
all, twice, and the user was told it could not be finished.

A reminder that names the step does better: "Next step: call skill web.mail_with_files with Desktop\\Book1.xlsx
attached and a summary of it in the body." Only when a reminder is due, the fast text model of the user's own
service (the one that answers checks) reads the request, the steps done so far with their results, and the skill
catalogue, and writes that one step. A request that finishes normally never pays for it.

``plan`` asks; ``repeats_done`` keeps a step that already worked from being named again (unless the skill's own
count check says items are still missing, as when six documents were asked and one made). Only text and the
one model call live here; ``LiveSession`` keeps the state.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable

log = logging.getLogger("voxling.live")

PLAN_S = 6.0  # the planner's answer, at most; past it the plain reminder goes out as before
MAX_TOKENS = 160
STEP_CHARS = 260  # the step as the model hears it
LEFT_CHARS = 140  # what is left, as the user may read it

_SYSTEM = (
    "You plan the next step of a job that an AI assistant does on a Windows PC by calling tools and "
    "background skills. The assistant stopped before the job was finished. Name the ONE next step it should "
    "take now. Rules: never name a step that already worked; use the exact file paths, pages and names the "
    "results give; prefer one background skill that does the rest of the job (for example one that drafts a mail "
    "with files attached) over many small steps; if the results say items are still missing, the step makes "
    "only those. Answer in exactly three lines and nothing else:\n"
    "skill: <the skill name from the list, or act, look, or none>\n"
    "next: <one short imperative sentence for the assistant, with the arguments that matter>\n"
    "left: <what is still left of the job, at most 12 words, in {language}, for the user to read>")


@dataclass(frozen=True)
class NextStep:
    skill: str  # a skill or tool name from the catalogue, or "" (none named)
    text: str  # one sentence for the live model: what to do now, with its arguments
    left: str = ""  # what is still left, for the user, in the interface language ("" if not given)
    ms: float = 0.0


def _one_line(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split()).strip().strip("\"'`*").strip()
    flat = flat.replace('"', "'")
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def context(request: str, steps: Iterable[str], said: str, *, practice: bool = False) -> str:
    """What the planner reads besides the catalogue: the request, the steps with their results, the words."""
    lines = [str(s) for s in steps][-14:]
    done = "\n".join(f"- {line}" for line in lines) or "- (no tool calls yet)"
    text = (f"User's request: {str(request)[:700]}\n"
            f"Steps done so far, with their results (oldest first):\n{done}\n"
            f"Assistant's words while working: {' '.join(str(said or '').split())[-500:]}\n")
    if practice:
        text += ("Practice mode is on: no step really changes anything, each only says what it would do; such a "
                 "step counts as done. Name the next step all the same.\n")
    return text


def parse(reply: str, names: Iterable[str]) -> NextStep | None:
    """The planner's three lines; None when there is no usable step."""
    got: dict[str, str] = {}
    for line in str(reply or "").splitlines():
        key, sep, value = line.partition(":")
        key = key.strip().strip("*`#- ").lower()
        if sep and key in ("skill", "next", "left") and key not in got:
            got[key] = value.strip()
    text = _one_line(got.get("next", ""), STEP_CHARS)
    if len(text) < 8:
        return None
    known = set(names)
    raw = _one_line(got.get("skill", ""), 80).removeprefix("skill ").strip().strip("()")
    skill = raw.split("(")[0].strip()
    if skill.lower() in ("none", "-", "n/a", ""):
        skill = ""
    elif skill not in known:
        log.info("live: the next-step planner named a skill that is not offered; keeping only its sentence")
        skill = ""
    return NextStep(skill=skill, text=text if text.endswith((".", "!", "?", "…")) else text + ".",
                    left=_one_line(got.get("left", ""), LEFT_CHARS))


def repeats_done(step: NextStep, steps: Iterable[str]) -> bool:
    """The step runs a skill that already worked in this request, and nothing says items are still missing
    (the runner's count check: "6 documents asked, 1 made so far ... still missing"). Such a step is never
    named: it would do the same thing again (save the workbook again, open the page again)."""
    if not step.skill:
        return False
    worked = [line for line in steps if line.startswith((f"skill {step.skill}: ok", f"{step.skill}: ok"))]
    if not worked:
        return False
    return not any("still missing" in line for line in worked)


async def plan(provider: Any, request: str, steps: list[str], said: str, catalogue: str, names: Iterable[str],
               *, language: str = "English", practice: bool = False) -> NextStep | None:
    """Ask ``provider`` (the fast text model) for the next step. Raises on a failing provider; the caller
    bounds the time (``PLAN_S``) and falls back to the plain reminder."""
    from ...core.types import ChatMessage

    system = _SYSTEM.format(language=language or "English")
    user = context(request, steps, said, practice=practice)
    if catalogue:
        user = f"Background skills (name(arguments): what it does):\n{catalogue.strip()}\n\n{user}"
    started = time.perf_counter()
    reply = ""
    async for delta in provider.stream([ChatMessage(role="system", text=system), ChatMessage(role="user", text=user)],
                                       max_tokens=MAX_TOKENS, effort="low"):
        reply += delta
    ms = (time.perf_counter() - started) * 1000
    step = parse(reply, names)
    if step is None:
        return None
    return NextStep(step.skill, step.text, step.left, ms)


def plain(text: str) -> str:
    """A step sentence safe inside a note in double quotes."""
    return re.sub(r"\s+", " ", str(text or "")).replace('"', "'").strip()


def spoken(step: NextStep, tools: Iterable[str] = ()) -> str:
    """The step as the reminder names it: the call itself first ("Call skill web.read: ..."), then the sentence. A
    probe on 21 Dec: "Next step: Read the main text of the page" got a long answer from memory and the page opened
    again; the live model calls what is named."""
    text = plain(step.text)
    if not step.skill or re.search(rf"(?<![\w.]){re.escape(step.skill)}(?![\w.])", text):
        return text
    kind = "the tool" if step.skill in set(tools) else "skill"
    return f"Call {kind} {step.skill}: {text}"
