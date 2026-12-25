"""Where one live request's time went: one ``request timing:`` log line per request.

The session (``session.py``) opens a ``RequestTiming`` when the user finishes a request (spoken or typed)
and closes it when the request is over: a new request replaces it, Esc twice stops it, or the conversation
ends. Closing writes one line of ``key=value`` pairs that ``scripts/request_times.py`` reads::

    request timing: id=3 how=voice end=done total_s=8.42 first_audio_s=1.21 first_tool_s=2.05 tools=3 ...

The line holds times, counts, fixed words and tool names only: never what the user said or typed, what
Voxling said, screen text, file names, paths or tool arguments. Every value is a number, ``-`` or a lower-case
name from a fixed set, so private mode keeps it whole (``core.private.PrivateLogFormatter``).

Times come from the session's clock, as the session sees them:

- the request starts when the user stopped speaking (the speech detector or the service said so), else at
  the last word of it that was transcribed, or when a typed request arrived;
- it ends at the last sign of work on it: the model's last output, a tool ending, a reminder, giving up on
  a reminder, or the end of its audio; when it was cut short (Esc twice, the user talking over it, the
  conversation ending), at that moment;
- in between, each moment counts once: in a tool (``tool_s``), waiting for the user (a question waiting
  for their yes, or the user speaking: ``user_s``), playing Voxling's audio (``audio_s``), or else waiting
  for the model (``model_s``). Audio playback is estimated from what was queued, and cut when it is flushed.

Three fields say where the fixed waiting around a job went (24 Dec 2026: 3 to 6.5 s passed before the first step of
every job, and 2 s and more after its last):

- ``first_step_s``: from the start of the request to the start of its first step, whoever called it: a skill, an
  action on the screen or a look at it; handing the job over (``task``) is not a step;
- ``job_model_s``: the seconds a job's worker waited for its own model (they are inside ``tool_s``);
- ``told_s``: from the end of the request's last step to Voxling's first audio after it: the spoken result.

A job's own line, ``job timing:``, is written by ``LiveTools._worker_job`` when the job ends (``JOB_PREFIX``).
"""
from __future__ import annotations

import re
from typing import Any

PREFIX = "request timing:"
JOB_PREFIX = "job timing:"  # first_step_s, model_s, tail_s, look_s, calls, steps, hedges, quick, end (``parse_job``)
FIELDS = (
    "id", "how", "end", "engine", "model", "total_s", "first_audio_s", "first_tool_s", "tools", "failed",
    "invalid", "retries", "retry_s", "asks", "answers", "early_stops", "reminders", "unanswered", "turn_ends",
    "empty_turns", "own_jobs", "lang_fixes", "done_fixes", "reconnects", "stall_s", "remind_wait_s", "tool_s", "model_s", "audio_s", "user_s", "slowest", "slowest_s",
    "first_step_s", "job_model_s", "told_s",
)
# How a request ended. From the run history (``history.END_STATES``): done, unconfirmed (a change nothing
# confirmed), gave_up (every reminder used), failed, interrupted, waiting; and from here: stopped (Esc
# twice, Stop, or the user took over the mouse or keyboard) and limit (a spending or time limit).
END_STATES = ("done", "unconfirmed", "gave_up", "failed", "interrupted", "waiting", "stopped", "limit")
OUTPUT_BYTES_PER_S = 24_000 * 2  # the model's audio: 24 kHz, 16-bit mono (base.OUTPUT_RATE)
MAX_MARKS = 4_000  # state changes kept for one request; a runaway request keeps its first ones
_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}(?:\.[a-z][a-z0-9_]{0,39})?")


def safe_name(name: Any) -> str:
    """A tool or skill name as it may appear in the line: lower-case letters, digits, ``_`` and one dot."""
    text = str(name or "")
    return text if _NAME.fullmatch(text) else "unknown"


def _word(value: Any) -> str:
    return re.sub(r"[^a-z0-9_.\-]", "", str(value or "").lower())[:60] or "-"


def classify(result: Any) -> str:
    """What a tool result says about the call: ok, ask (it waits for the user's yes), invalid (the call
    itself was wrong: a tool that does not exist, bad or missing arguments) or failed."""
    if not isinstance(result, dict):
        return "failed"
    if "needs_confirmation" in result:
        return "ask"
    if result.get("status") in ("invalid", "unknown") or ("error" in result and "ok" not in result):
        return "invalid"
    ok = result.get("ok", "error" not in result) is not False and result.get("found") is not False
    return "ok" if ok else "failed"


def parse_job(line: str) -> dict[str, str]:
    """The fields of a ``job timing:`` line."""
    return parse(line, JOB_PREFIX)


def parse(line: str, prefix: str = PREFIX) -> dict[str, str]:
    """The fields of a ``request timing:`` line (anything before the prefix is ignored)."""
    at = line.find(prefix)
    if at < 0:
        return {}
    out: dict[str, str] = {}
    for pair in line[at + len(prefix):].split():
        key, sep, value = pair.partition("=")
        if sep and key:
            out[key] = value
    return out


class RequestTiming:
    """The times and counts of one request. Every method takes the session's clock time ``t``."""

    def __init__(self, n: int, how: str, start: float, now: float, *, by_words: bool = False,
                 engine: str = "", state: str = "idle") -> None:
        self.n = n
        self.how = how  # "voice" or "typed"
        self.start = min(start, now)
        self.by_words = by_words  # started at the last transcribed word: later words of it move the start
        engine, _sep, model = str(engine or "").partition(":")
        self.engine, self.model = _word(engine), _word(model)
        self.first_audio: float | None = None
        self.first_tool: float | None = None
        self.tools = self.failed = self.invalid = self.retries = self.asks = self.answers = 0
        self.retry_s = 0.0
        self._failed_at: float | None = None  # a failed or invalid result the next call retries
        self.early_stops = self.reminders = self.unanswered = 0
        self.turn_ends = 0  # Voxling ended the user's turn itself: the request was heard but noise held it open
        self.empty_turns = 0  # turns the service ended with nothing in them, while an answer was owed (silent)
        self.own_jobs = 0  # jobs Voxling started from the user's words because the model answered nothing
        self.reconnects = 0  # the live connection dropped and was restored while this request was open
        self.lang_fixes = 0  # Voxling caught the model speaking another language and corrected it (keep_language)
        self.done_fixes = 0  # the model said "done" after a step that failed or was unconfirmed; corrected (done_claim)
        self.stall_s = self.remind_wait_s = 0.0
        self._remind_at: float | None = None  # a reminder still waiting for the model's answer
        self.turn_open = False  # the model is in the middle of a turn (between output and its end)
        self._replied = False  # the model said or did something for this request
        self.cut_at: float | None = None  # the user spoke over the answer then, and nothing came after it
        self.given_up = False  # no answer came to a reminder, and Voxling went back to listening
        self.last_out = self.start  # the model's last output
        self.last_at = self.start  # the last sign of work on this request
        self._marks: list[tuple[float, str]] = [(self.start, "idle")]
        self._audio: list[list[float]] = []  # [start, end] of Voxling's audio, as queued
        self.slowest, self.slowest_s = "-", 0.0
        self.first_step: float | None = None  # its first step started
        self.last_step_end: float | None = None  # its last step ended
        self.told: float | None = None  # Voxling's first audio after that
        self.job_model_s = 0.0  # what its jobs' worker waited for its own model
        self.mark(now, state)

    # ------------------------------------------------------------------ what happened

    @property
    def replied(self) -> bool:
        return self._replied

    def waiting_on_model(self) -> bool:
        """The model owes this request something: no output yet, a reminder unanswered, or a turn open."""
        return not self.given_up and (not self.replied or self._remind_at is not None or self.turn_open)

    def heard(self, t: float, *, words: bool = False) -> None:
        """A sign the user was still speaking at ``t`` (or stopped at ``t``), before any answer: the
        request starts later. A transcribed word counts only when no speech signal set the start."""
        if self.replied or t <= self.start or (words and not self.by_words):
            return
        if not words:
            self.by_words = False
        self.start = t
        self.last_out = max(self.last_out, t)
        self.last_at = max(self.last_at, t)
        kept = [m for m in self._marks if m[0] > t]
        before = [m for m in self._marks if m[0] <= t]
        self._marks = [(t, before[-1][1] if before else "idle"), *kept]

    def output(self, t: float, kind: str) -> None:
        """The model said or did something: ``audio``, ``text`` or ``tool``."""
        if kind == "audio" and self.first_audio is None:
            self.first_audio = t
        if kind == "audio" and self.told is None and self.last_step_end is not None and t >= self.last_step_end:
            self.told = t
        if kind == "tool" and self.first_tool is None:
            self.first_tool = t
        if self._remind_at is not None:
            self.remind_wait_s += max(0.0, t - self._remind_at)
            self._remind_at = None
        self.turn_open = self._replied = True
        self.given_up = False
        if self.cut_at is not None and t > self.cut_at:
            self.cut_at = None  # it carried on after the interruption
        self.last_out = max(self.last_out, t)
        self.touch(t)

    def tool_call(self, t: float) -> None:
        self.tools += 1
        if self._failed_at is not None:
            self.retries += 1
            self.retry_s += max(0.0, t - self._failed_at)
            self._failed_at = None
        self.output(t, "tool")

    def tool_result(self, t: float, name: str, result: Any, took: float) -> None:
        kind = classify(result)
        if kind == "ask":
            self.asks += 1
        elif kind in ("failed", "invalid"):
            setattr(self, kind, getattr(self, kind) + 1)
            self._failed_at = t
        if self.slowest == "-" or took > self.slowest_s:
            self.slowest, self.slowest_s = safe_name(name), max(0.0, took)
        self.touch(t)

    def step_started(self, t: float) -> None:
        """A step of the request starts: a skill, an action on the screen, a look at it."""
        if self.first_step is None:
            self.first_step = max(t, self.start)

    def step_ended(self, t: float) -> None:
        self.last_step_end, self.told = t, None

    def job(self, model_s: float) -> None:
        """A worker's job of this request ended: the seconds it waited for its model."""
        self.job_model_s += max(0.0, model_s)

    def turn_ended(self, t: float) -> None:
        self.turn_open = False
        self.touch(t)

    def audio(self, t: float, nbytes: int, pending_s: float | None = None) -> None:
        """Audio was queued at ``t``: ``nbytes`` of it, or (when the speaker says) ``pending_s`` queued in all."""
        last = self._audio[-1] if self._audio else None
        playing = last is not None and last[1] > t
        if pending_s is not None:
            end = t + max(0.0, pending_s)
        else:
            end = (last[1] if playing else t) + max(0, nbytes) / OUTPUT_BYTES_PER_S
        if playing:
            last[1] = max(last[1], end)
        elif end > t:
            self._audio.append([t, end])

    def flushed(self, t: float) -> None:
        """Voxling's voice was stopped at ``t``: what was queued after it never played."""
        if self._audio and self._audio[-1][1] > t:
            self._audio[-1][1] = max(self._audio[-1][0], t)

    def interrupted(self, t: float) -> None:
        """The user spoke over the answer at ``t``: Voxling's voice stopped. Unless the model carries on with
        this request afterwards, it ends here, interrupted."""
        self.flushed(t)
        self.cut_at = t
        self.touch(t)

    def reminded(self, t: float) -> None:
        """Voxling reminded the model to carry on (or to answer, or to ask its question)."""
        self.reminders += 1
        if self._remind_at is not None:
            self.unanswered += 1  # the last one got no answer at all
            self.remind_wait_s += max(0.0, t - self._remind_at)
        else:
            self.stall_s += max(0.0, t - self.last_out)
        self._remind_at = t
        self.touch(t)

    def gave_up(self, t: float) -> None:
        """No answer came to the last reminder and Voxling went back to listening at ``t``."""
        if self._remind_at is not None:
            self.unanswered += 1
            self.remind_wait_s += max(0.0, t - self._remind_at)
            self._remind_at = None
        self.given_up = True
        self.touch(t)

    def early_stop(self) -> None:
        """The request check said the model stopped before the request was done."""
        self.early_stops += 1

    def touch(self, t: float) -> None:
        self.last_at = max(self.last_at, t)

    def mark(self, t: float, state: str) -> None:
        """What the session is doing from ``t`` on: ``tool``, ``user`` or ``idle`` (the model, or audio)."""
        if state != self._marks[-1][1] and len(self._marks) < MAX_MARKS:
            self._marks.append((max(t, self._marks[-1][0]), state))

    # ------------------------------------------------------------------ the line

    def end_time(self, t: float, *, cut: bool) -> float:
        if cut:
            return max(self.start, t)
        played = self._audio[-1][1] if self._audio else self.start
        return max(self.start, min(t, max(self.last_at, played)))

    def split(self, end: float) -> dict[str, float]:
        """Seconds in a tool, waiting for the user, playing audio and waiting for the model, from the
        start to ``end``. Each moment counts once."""
        out = {"tool_s": 0.0, "user_s": 0.0, "audio_s": 0.0, "model_s": 0.0}
        marks = [m for m in self._marks if m[0] < end]
        for i, (a, state) in enumerate(marks):
            a = max(a, self.start)
            b = min(marks[i + 1][0] if i + 1 < len(marks) else end, end)
            if b <= a:
                continue
            if state in ("tool", "user"):
                out[f"{state}_s"] += b - a
                continue
            heard = sum(max(0.0, min(b, e) - max(a, s)) for s, e in self._audio)
            out["audio_s"] += heard
            out["model_s"] += (b - a) - heard
        return out

    def finish(self, t: float, end: str, *, cut: bool = False) -> str:
        """Close the request at ``t`` and return its line: ended as ``end``, or, when the user spoke over
        its answer and nothing came after, as interrupted at that moment."""
        if not cut and self.cut_at is not None:
            end, t, cut = "interrupted", min(t, self.cut_at), True
        elif not cut and self.given_up and end in ("done", "unconfirmed"):
            end = "gave_up"
        stop = self.end_time(t, cut=cut)
        if self._remind_at is not None:
            self.unanswered += 1
            self.remind_wait_s += max(0.0, stop - self._remind_at)
            self._remind_at = None
        split = self.split(stop)

        def secs(v: float | None) -> str:
            return "-" if v is None else f"{max(0.0, v):.2f}"

        values: dict[str, Any] = {
            "id": self.n, "how": self.how if self.how in ("voice", "typed") else "voice",
            "end": end if end in END_STATES else "done", "engine": self.engine, "model": self.model,
            "total_s": secs(stop - self.start),
            "first_audio_s": secs(None if self.first_audio is None else self.first_audio - self.start),
            "first_tool_s": secs(None if self.first_tool is None else self.first_tool - self.start),
            "tools": self.tools, "failed": self.failed, "invalid": self.invalid, "retries": self.retries,
            "retry_s": secs(self.retry_s), "asks": self.asks, "answers": self.answers,
            "early_stops": self.early_stops, "reminders": self.reminders, "unanswered": self.unanswered,
            "turn_ends": self.turn_ends, "empty_turns": self.empty_turns, "own_jobs": self.own_jobs,
            "lang_fixes": self.lang_fixes, "done_fixes": self.done_fixes, "reconnects": self.reconnects,
            "stall_s": secs(self.stall_s), "remind_wait_s": secs(self.remind_wait_s),
            **{k: secs(v) for k, v in split.items()},
            "slowest": self.slowest, "slowest_s": secs(self.slowest_s) if self.slowest != "-" else "-",
            "first_step_s": secs(None if self.first_step is None else self.first_step - self.start),
            "job_model_s": secs(self.job_model_s),
            "told_s": secs(None if self.told is None or self.last_step_end is None else self.told - self.last_step_end),
        }
        return PREFIX + " " + " ".join(f"{k}={values[k]}" for k in FIELDS)
