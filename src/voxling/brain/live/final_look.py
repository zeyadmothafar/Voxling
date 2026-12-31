"""The live session's look at the end of a request: what is there now decides, and one look is enough.

``skills.end_state`` compares what the steps made with the whole request. Here it gets what only the session has: the
user's own words, the steps before a job started, one picture of the window for a change nothing can read back, and
the decision model for what no rule can compare. Three things use the same end state, so they cannot disagree:

* how a worker's job ended (``JobWorker._look_at_end`` -> ``look``);
* the check of whether a request is finished (``LiveSession._judge_with`` -> ``state``, ``still_open``): on 22 Dec 2026
  it saw only cut step lines, said "unfinished" about finished work three times, and each reminder started a second job;
* a job the live model starts again for work that is done (``Asked.before_job`` -> ``already_done``).
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ...skills import end_state
from ..stall import within
from . import hand_over, job_worker

log = logging.getLogger("voxling.live")

# "Email that file to Sam" ends in a filled draft: sending is a step of its own that needs the user's yes. Told only
# "(not sent)", the check called such a request unfinished and the model was pushed to press Send (bench, 22 Dec 2026).
DRAFT_RULE = ("An email is finished here once its draft is filled in and open: Voxling never sends one by itself, the "
              "user does that or is asked first. A draft that is not sent is not something missing.")
ASK_S = 2.5  # the decision model's answer, at most
YES_AT, NO_AT = 0.85, 0.15  # what is there covers the request, or clearly does not
DONE_AT = 0.9  # ... and a request that was handed over is not started for that: a wrong yes would lose it
KEEP = 60  # steps of one request
REQUEST_CHARS = 1200  # of a request, for the decision model: its start and its end, where what was added stands


def _shown(there: list[str], limit: int) -> str:
    """What is there, for the decision model: one line each, with the rule for a draft when there is one."""
    lines = [f"- {line.removesuffix(' (not sent)')}" for line in there[:limit]]
    return "\n".join(lines + ([f"({DRAFT_RULE})"] if any("email draft" in x for x in there) else []))


class FinalLook:
    def __init__(self, session: Any) -> None:
        self.s = session
        self.steps: list[end_state.Step] = []  # of the user's request now
        self.end: end_state.EndState | None = None  # how its last job was left
        self.open: bool | None = None  # the one more look at that end: is something of the request still open?

    def new_request(self) -> None:
        self.steps, self.end, self.open = [], None, None

    def note(self, name: str, args: Any, result: Any) -> None:
        """A finished step of the request, the live model's own or the worker's."""
        if not isinstance(result, dict) or result.get("held") is True:  # not run: the user said more before its turn
            return
        try:
            self.steps.append(self._step(str(name or ""), args, result))
            del self.steps[:-KEEP]
        except Exception:  # noqa: BLE001 - keeping it never stops a step
            log.debug("live: keeping a step for the look at the end failed", exc_info=True)

    def _step(self, name: str, args: Any, result: dict[str, Any]) -> end_state.Step:
        from ...skills.runner import parse_args_text

        args = args if isinstance(args, dict) else {}
        if result.get("skill") or name == "skill":
            inner = parse_args_text(args.get("args"))[0] if name == "skill" else args
            name = str(result.get("skill") or args.get("name") or name)
            args = inner if isinstance(inner, dict) else {}
            describe = getattr(self.s.tools.skills, "describe", None)
            said = describe(name, args) if callable(describe) else ""
            return end_state.Step(name, args, result, str(said or ""))
        return end_state.Step(name, args, result)

    # ------------------------------------------------------------------ a worker's job

    def begin(self) -> dict[str, Any]:
        """What is known when a job starts: the user's words (a request held for their choice, with the answer), and
        what was done for them before it."""
        drafts = getattr(self.s.tools.skills, "drafts", None)
        return {"request": str(getattr(drafts, "request", "") or self.s._job_request or ""), "steps": list(self.steps),
                "asked": getattr(drafts, "asked", None), "how": getattr(drafts, "spread", None),
                "job": self.s._job_request, "since": min([x.at for x in self.steps], default=time.time()) - 60.0}

    async def look(self, begun: Any, job: str, steps: list[end_state.Step], *,
                   said_done: bool = True) -> end_state.EndState | None:
        """The end state of a job, after everything that can settle it: a reading, one picture of the window, and the
        whole request compared in words where the worker and the readings do not agree."""
        begun = begun if isinstance(begun, dict) else {}
        # Not after another question of the user's while it ran. A line that joined the job is no other question, although
        # the session's request is that line now.
        now = str(self.s._job_request or "")
        mine = begun.get("job") == now or bool(now) and any(str(x).startswith(now) for x in begun.get("joined") or [])
        every = [*(begun.get("steps") or []), *steps]
        if mine:  # what the live model did itself for this request while the job ran
            known = {id(x.out) for x in every}
            every = sorted([*every, *(x for x in self.steps if id(x.out) not in known)], key=lambda x: x.at)
        request = begun.get("request") or job
        end = await self._read(every, request, job, float(begun.get("since") or 0.0))
        if end is None:
            return None
        end.heard = list(begun.get("heard") or [])
        end.asked = [request, *(x for x in begun.get("joined") or [] if x not in end.heard)]  # not what the worker may have ignored
        if end.visible and said_done and len(end.visible) == len(end.doubts) and not (end.failed or end.missing):
            if await self.s.look_for(end.visible, job) == "yes":
                end.settled += end.doubts
                end.doubts, end.visible = [], []
        if end.complete and end.there and (end.stumbles or not said_done):
            # The worker says it did not work, or a step failed on the way: does what is there cover the request?
            said = await self.covers(f"{request}\n(The job, in Voxling's words: {job})" if request != job else job, end)
            end.covered = said == "yes" or (said == "" and end.matched and not end.stumbles)
            if said == "no" and said_done:
                end.failed = list(end.stumbles)
        elif end.complete:
            end.covered = said_done
        if mine:
            self.end, self.open = end, None
            if end.complete and end.changed:
                self.s.proven_at_end()
        return end

    async def _read(self, steps: list[end_state.Step], request: str, also: str,
                    since: float) -> end_state.EndState | None:
        look = getattr(self.s.tools.skills, "final_look", None)
        if not callable(look):
            return await end_state.look(steps, request=request, also=also)
        return await look(steps, request=request, also=also, since=since)

    async def read_own(self) -> end_state.EndState | None:
        """The live model's own steps, read back now: before a picture of the screen is asked."""
        if not self.steps:
            return None
        drafts = getattr(self.s.tools.skills, "drafts", None)
        return await self._read(list(self.steps), str(getattr(drafts, "request", "") or self.s._job_request), "",
                                min(x.at for x in self.steps) - 60.0)

    # ------------------------------------------------------------------ in words

    async def covers(self, request: str, end: end_state.EndState, *, again: bool = False) -> str:
        """Is every part of ``request`` in what is there? "yes", "no" or "" (not clear, or no decision model). ``again``: it was
        handed over after the job that made what is there, and may be something that job was asked in other words."""
        from ..decide import Question, ask_or_none

        backend = self.s.tools.decision_backend()
        if backend is None:
            return ""
        q = Question(
            key="covers", kind="yes_no",
            text=("Voxling did a job on the user's PC and then read back what is there now. Compare that with the "
                  "request. Is everything the request asks for there now?"),
            yes_means=("each thing it asks to make, change, open, save, write or draft is among what is there (other "
                       "names, more than was asked, or steps that failed on the way do not matter)"),
            no_means="something it asks for is not among what is there now")
        context = (f"The request: {job_worker._ends(request, REQUEST_CHARS)}\nWhat is there now, read back by Voxling:\n"
                   + _shown(end.there, 14)
                   + ("\nMissing: " + "; ".join(end.missing) if end.missing else "")
                   + ("\n(What the user is only told in words, such as a number or an answer, is not listed and is not missing.)"
                      if end.in_words else "")
                   + ("\n(While the job ran the user also said: \"" + '" / "'.join(x[:200] for x in end.heard[-6:]) + "\". That may not "
                      "have been meant for Voxling. Only what in it plainly changes this request counts; a remark, or anything "
                      "about something else, is no part of the request and is never missing.)" if end.heard and not again else "")
                   + ("\n(The job that made this was asked, in the user's words: \"" + '" / "'.join(x[:300] for x in end.asked[-6:])
                      + "\". When the request above is one of these in other words, it is done.)" if again and len(end.asked) > 1 else ""))
        began = time.perf_counter()
        try:
            answer = (await within(ask_or_none(backend, None, context, [q]), ASK_S) or {}).get("covers")
        except Exception:  # noqa: BLE001 - no answer in time
            answer = None
        p = None if answer is None or answer.refused else answer.yes
        said = "" if p is None else "yes" if p >= (DONE_AT if again else YES_AT) else "no" if p <= NO_AT else ""
        end.cover = said
        log.info("live: does what is there cover the request: %s (%s) in %.0f ms", said or "not clear",
                 "no answer" if p is None else f"{p:.2f}", (time.perf_counter() - began) * 1000)
        return said

    def state(self, steps: list[str]) -> str:
        """What the check of whether a request is finished compares the request with: the end state when a job ended,
        and always what the steps made, from their whole results (their lines are cut short)."""
        if self.end is not None and self.end.there:
            text = "What is there now, read back by Voxling at the end:\n" + _shown(self.end.there, 14)
            if self.end.missing:
                text += "\nMissing: " + "; ".join(self.end.missing)
            return text
        made = end_state.made(self.steps)
        done = "\n".join(f"- {line}" for line in steps[-12:]) or "- (no tool calls)"
        return f"Steps done so far:\n{done}" + ("\nMade so far, from their results:\n" + _shown(made, 10) if made else "")

    def screen_job_done(self, job: str, note: str, settles: dict[str, str] | None = None) -> None:
        """A screen job the live model started by itself was done, and checked: it counts for the request. ``settles``: the
        skill's step it went on with, which no longer counts as not done."""
        n = len(self.steps)
        self.note("screen_job", {"text": job}, {"ok": True, "status": "done", "result": note,
                                                **({"settles": settles} if settles else {})})
        if self.end is not None:
            end_state.settle_with(self.end, self.steps[-1:], self.steps[:-1])
            self.end.there += end_state.made(self.steps[n:] or self.steps[-1:])
        self.open = None  # the look at an earlier end no longer holds

    def done_already(self) -> list[str]:
        """What is there for the request now, by the jobs that ended (nothing is read)."""
        return list(self.end.there) if self.end is not None else end_state.made(self.steps)

    async def _last_end(self) -> end_state.EndState | None:
        """How the request's last job was left: a worker's, or a screen job the live model started by itself."""
        if self.end is None and any(x.name == "screen_job" and x.verdict for x in self.steps):
            return await self.read_own()
        return self.end

    async def still_open(self, request: str) -> bool:
        """The check said a request is unfinished whose job ended with everything there: one more look, compared part
        by part, and its answer stands. False: it is finished, and nothing reminds the model again."""
        end = await self._last_end()
        if end is not None and end.doubted:
            # The job tried once more by itself and the user is told what may not match: their answer decides what comes
            # next. It is still open, and no reminder starts it again.
            self.s._job_stuck = True
            return True
        if end is None or not end.complete or not end.there:
            return True
        if self.open is None:
            said = await self.covers(request, end)
            self.open = not (said == "yes" or (said == "" and end.matched))
            if not self.open:
                log.info("live: the request is finished: all of it is there; no reminder")
        return self.open

    async def already_done(self, job: str) -> str:
        """The note for a job the live model starts again although the user said nothing new and all of it is there;
        "" when it is something else, or when that is not certain."""
        end = await self._last_end()
        job = job.partition(hand_over.DONE_ALREADY)[0]  # what was asked, without what was done for it
        if end is None or not end.complete or not end.there or job_worker.IN_WORKER.get():
            return ""
        if await self.covers(job, end, again=True) != "yes":
            return ""
        log.info("live: a job was not started again: what it asks for is there")
        return (f'Nothing was started: this was taken as done already: "{" ".join(job.split())[:300]}". Say that, so that the user can '
                "ask again if they meant something else. There now, read back by Voxling: "
                f"{'; '.join(end.there)[:600]}. If you have not told the user yet, say in one or two sentences what was "
                "made; it is not a problem and nothing failed. Never start it again unless they ask for more.")
