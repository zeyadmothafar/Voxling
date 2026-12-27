"""The task loop: observe, let the planner write commands, run each line as it
arrives, observe again, until the planner writes ``done`` or ``ask``.

Why it is shaped this way
- Commands run while the model is still writing, so the first click happens
  before the reply is finished.
- Each turn is rebuilt from scratch with only the newest screenshot and
  element list, so the model never acts on a stale picture and the prompt
  stays small.
- A command that follows something which changed the screen (or may have: a
  window, menu or dialog opening) is skipped and re-planned instead of being
  fired at old coordinates or into a window that is not there yet.
- ``done`` is checked against a fresh screenshot before it is believed. When the
  check disagrees a second time, the task ends as not finished, never as success.
  A job done only through background skills (``do`` lines) is not checked against
  the screen: the skill's own result says what happened, and the screen may not show it.
- A ``do`` line runs a background skill (``voxling.skills``) through the executor's
  ``SkillRunner``; its result (summary and small data) goes into the next turn's
  progress lines so the planner can use what it found.

Where the time goes, and what keeps it short
- The planner model's reply is most of a turn. ``settings.planner_speed`` picks
  the model and how hard it thinks (``providers.planner_profile``); "fast" (and a
  short one-step request under "balanced") starts on the vendor's fast model and
  moves to the main model for the rest of the job at the first sign of trouble.
- Fewer turns: the planner may batch every step that opens nothing and may write
  ``done`` right after the steps that finish the job (the screen check still runs).
  After ``open`` the settle waits for the new window instead of declaring a still
  screen settled before the app has appeared, which used to cost a whole turn.
- The next observation (screenshot and element list) is read while the settle
  confirms the screen is still, and an unchanged screen is not read again.
- One INFO line per turn says where its time went (never any screen text).
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core import save_place, service, spending
from ..core.branding import is_subscriber
from ..core.config import Settings
from ..core.types import (
    ChatMessage,
    Command,
    CommandError,
    Element,
    ElementTable,
    Frame,
    Provider,
    ProviderError,
    Usage,
    WindowInfo,
    frame_diff,
)
from ..core.text import N_, fmt
from ..skills.runner import DraftTracker
from ..win.handback import give_back
from .executor import BrainEvents, Executor, TurnContext
from .evidence import CHECKED_LABEL, UNCONFIRMED_LABEL, Proof, skill_verdict
from .history import RunLog
from .stall import look, within
from .receipt import CANNOT_UNDO, NOT_TRIED, has_content
from .undo import ALREADY_UNDONE, CANNOT_UNDO_ANY, NOTHING_TO_UNDO, UNDONE
from .prompt import Step, Turn, parse_verdict, system_prompt, user_message, verify_messages
from .workflows import STEP_VIEW

log = logging.getLogger("voxling.brain")
DONE_YES_AT = 0.9  # the decision model's P(yes) that counts as "the screen shows it done"

MAX_COMMANDS_PER_TURN = 16  # a whole form (fields, a checkbox, the button) fits in one reply
MAX_CHECKS = 2  # a done the screen check disputes twice is reported as not finished
STALE_DIFF = 2.5  # thumbnail mean-abs-diff above which "the screen changed"
WINDOW_S = 2.0  # asking Windows which window is in front
PICTURE_S = 6.0  # one picture of the screen
VERIFY_S = 15.0  # the quick model's look at the end of a task (a model on this PC: VERIFY_LOCAL_S)
VERIFY_LOCAL_S = 90.0
SECRET_WAIT_S = 3.0  # how long a turn waits for the window in front to be checked for password fields
SECRETS_UNKNOWN = N_("Voxling could not check the window in front for password fields, so it did not look at the "
                     "screen. Try again in a moment.")
STILL_DIFF = 0.4  # below this two samples count as the same still screen
SLOW_TURN_S = 8.0  # a planner turn slower than this is marked slow in its log line
SCREEN_CHANGERS = frozenset({"click", "double", "drag", "open", "press", "do"})  # do: a skill may open a window
OPEN_WAIT_S = 2.5  # how long `open` may take to show its window
OPENER_WAIT_S = 0.5  # how long a click or key that may open a menu or dialog may take to show it
# Steps that can fail because of what the model wrote: on the fast model, the main model takes over.
MODEL_ERRORS = frozenset({"bad_command", "no_element", "stale_element", "element_disabled", "no_target", "failed"})
# Key combinations that edit or move within the same window; any other ctrl/alt/win combination may
# open something (ctrl+s, ctrl+o, ctrl+p, alt+f4, win+e ...).
_EDIT_KEYS = frozenset({"a", "c", "x", "v", "z", "y", "b", "i", "u", "home", "end", "left", "right", "up", "down",
                        "backspace", "delete", "pageup", "pagedown"})  # not enter: ctrl+enter often sends
_OPENER_ROLES_NOT = frozenset({"field", "document", "checkbox", "radio", "cell", "row", "text", "slider", "image"})
_SEQUENCE_WORDS = re.compile(r"\b(then|after that|afterwards|next|also|finally|and save|and send|and close)\b")
# In Practice nothing of Voxling's touches the mouse or keyboard, so only a key press or a click is the user
# taking over; a pointer move or a scroll is them watching. Never in the first moments of the run: the
# click or key that sent the request may still be arriving.
DRY_RUN_TAKEOVER = frozenset({"key", "mouse_button"})
DRY_RUN_ARM_S = 1.0


@dataclass
class Outcome:
    state: str  # done | failed | stopped | waiting
    summary: str = ""
    question: str = ""  # set when state == "waiting": what the planner asked the user
    usage: Usage = field(default_factory=Usage)
    steps: int = 0
    ended: str = ""  # how the run history records it, when ``state`` does not say (history.END_STATES)
    # state "done" only: what proves it (brain.evidence). True: it changed something and a read-back or a check
    # confirmed every change. A done without proof of its changes has ended="unconfirmed".
    checked: bool = False
    receipt: dict | None = None  # what the job changed, did not do, and where (brain.receipt)

    @property
    def unconfirmed(self) -> bool:
        return self.state == "done" and self.ended == "unconfirmed"

    def history_state(self) -> str:
        """How the run history records this outcome (``history.END_STATES``)."""
        if self.ended:
            return self.ended
        return "interrupted" if self.state == "stopped" else self.state


@dataclass
class BrainDeps:
    settings: Settings
    capture: Any  # CaptureBackend
    elements: Any  # ElementsBackend | None
    shell: Any  # ShellBackend
    input_backend: Any  # InputBackend | None
    monitor: Any  # InputMonitor | None
    gate: Any  # SafetyGate
    events: BrainEvents
    make_provider: Callable[[str], Provider]
    fast_spec: Callable[[str], str]
    # The decision model for quick yes/no checks (voxling.brain.decide.decision_backend), or None when
    # the fast chat model answers them. Called once per check; may return None.
    decider: Callable[[], Any] | None = None
    secrets: Any = None  # SecretStore, handed to background skills (voxling.skills)
    # The background skills to offer: None for every registered one (voxling.skills.load_all); tests
    # pass a dict of their own.
    skills: Any = None


@dataclass
class _TurnResult:
    kind: str  # continue | done | ask | stopped
    text: str = ""
    ran: int = 0
    produced: int = 0  # command lines seen (run, failed or skipped)
    signature: tuple[str, ...] = ()


@dataclass
class _TurnStats:
    """Where one planner turn's time went, for the log (never any screen content or text)."""

    exec_s: float = 0.0
    first_line_s: float | None = None  # from the request to the first complete command line
    failed: str = ""  # the error code of the first step that failed
    errors: list[str] = field(default_factory=list)  # every failed step's error code
    vias: list[str] = field(default_factory=list)  # how each command that ran was done
    acted: int = 0  # acting commands that ran
    opened: bool = False  # an `open` ran (the settle then waits for its window)
    produced: int = 0  # lines seen so far (a provider error after any of them is never retried)
    skipped: int = 0


@dataclass
class _Obs:
    frame: Frame
    table: ElementTable | None
    window: WindowInfo | None
    how: str = "read"  # read | early (read while the settle finished) | same (screen unchanged, reused)


@dataclass(eq=False)
class _Run:
    """One ``Brain.run`` in progress. Several can overlap (a typed task and a conversation's job):
    each has its own stop event, so stopping one never detaches another from ``Brain.stop``."""

    brain: "Brain"
    stop: asyncio.Event
    ctx: TurnContext
    setting: str  # settings.mode when the run started: a change after that is the user switching mid-task
    started: float = field(default_factory=time.monotonic)
    secret_typed: bool = False  # a password was typed: the run's file is scrubbed again at the end


# The run the current asyncio task belongs to (tasks started inside a run inherit it).
_RUN: contextvars.ContextVar[_Run | None] = contextvars.ContextVar("voxling_brain_run", default=None)


@dataclass
class _Planner:
    """The model the planner is using now, and how it got there."""

    spec: str
    effort: str
    provider: Provider
    speed: str  # fast | balanced | careful
    main_spec: str  # the user's main model: where "fast" hands over to
    main_effort: str
    handed_over: bool = False  # the fast model handed over to the main model
    limited: bool = False  # the main model refused (rate limit, service trouble): stay on the fast model
    rescued: bool = False  # a refused turn already moved to the other model once in this job


def simple_request(request: str) -> bool:
    """A short request with one step or two (type a name and press Search; open Notepad). The fast
    model starts these even under "balanced"; anything longer goes to the main model."""
    text = " ".join((request or "").split()).lower()
    if not text or len(text) > 120 or "\n" in (request or "").strip():
        return False
    if _SEQUENCE_WORDS.search(text):
        return False
    sentences = [p for p in re.split(r"[.!?;]+\s*", text) if p.strip()]
    return len(sentences) <= 1 and text.count(",") <= 1 and text.count(" and ") <= 1


def _opens_something(cmd: Command, element: Element | None) -> float:
    """How long to wait for what this command may open (0: it opens nothing)."""
    if cmd.verb == "open":
        return OPEN_WAIT_S
    if cmd.verb in ("click", "double"):
        if cmd.button == "right" or cmd.verb == "double" or cmd.count >= 2:
            return OPENER_WAIT_S
        if element is not None and element.role in _OPENER_ROLES_NOT:
            return 0.0
        return OPENER_WAIT_S  # a button, menu, link, tab, or something not in the list
    if cmd.verb == "press":
        keys = set(cmd.keys or ())
        mods = keys & {"ctrl", "alt", "win"}
        rest = keys - {"ctrl", "alt", "win", "shift"}
        if keys in ({"enter"}, {"escape"}):
            return OPENER_WAIT_S
        if mods == {"ctrl"} and rest and rest <= _EDIT_KEYS:
            return 0.0
        if mods:
            return OPENER_WAIT_S
    return 0.0


class Brain:
    def __init__(self, deps: BrainDeps):
        from ..skills.runner import SkillRunner

        self.d = deps
        self._runs: list[_Run] = []
        self._idle = asyncio.Event()  # what ``_stop`` is outside any run: never set
        self._task_seq = 0
        self.skills = SkillRunner(deps.settings, deps.secrets, deps.events, deps.gate, registry=deps.skills)

    # ------------------------------------------------------------------ control

    def stop(self) -> None:
        """Ask every running task to stop. Call on the brain's event loop."""
        for run in list(self._runs):
            run.stop.set()

    @property
    def _stop(self) -> asyncio.Event:
        """The stop event of the run this code is part of."""
        run = _RUN.get()
        return run.stop if run is not None and run.brain is self else self._idle

    @property
    def stopping(self) -> bool:
        run = _RUN.get()
        if run is not None and run.brain is self:
            return run.stop.is_set()
        return any(r.stop.is_set() for r in self._runs)

    # ------------------------------------------------------------------ public

    async def run(
        self,
        request: str,
        mode: str,
        *,
        lines: list[str] | None = None,
        earlier: list[tuple[str, str]] | None = None,
        provider_spec: str | None = None,
        speed: str | None = None,
        drafts: DraftTracker | None = None,
        undo: bool = False,
    ) -> Outcome:
        """Run one task to the end. ``lines`` are instant commands (no model).

        ``speed`` ("fast", "balanced", "careful") overrides ``settings.planner_speed`` for this task.
        ``undo``: put back what the last job changed (``brain.undo``); ``request`` is only its title.
        """
        s = self.d.settings
        stop = asyncio.Event()
        ctx = TurnContext(mode=mode, should_stop=stop.is_set, proof=Proof(), request=request)
        me = _Run(self, stop, ctx, setting=s.mode)
        self._runs.append(me)
        token = _RUN.set(me)
        kind = spending.set_kind_token("task")  # its model calls are booked as a task, even inside a conversation
        try:
            return await self._run(me, request, mode, lines=lines, earlier=earlier, provider_spec=provider_spec,
                                   speed=speed, drafts=drafts, undo=undo)
        finally:
            spending.reset_kind(kind)
            _RUN.reset(token)
            if me in self._runs:
                self._runs.remove(me)

    async def _run(self, me: _Run, request: str, mode: str, *, lines, earlier, provider_spec, speed,
                   drafts, undo: bool = False) -> Outcome:
        from ..skills.undo import UNDOING
        from .receipt import CURRENT as LEDGER, JobLedger
        from .undo import JOURNAL

        # The job's receipt: a job a Live request delegated also reports to that request's (an undo never does:
        # it is its own run, and is never itself undone).
        parent = None if undo else LEDGER.get()
        ledger = JobLedger(parent=parent, undoing=undo)
        ledger_token = LEDGER.set(ledger)
        undo_token = UNDOING.set(undo)
        try:
            return await self._run_job(me, request, mode, lines=lines, earlier=earlier, provider_spec=provider_spec,
                                       speed=speed, drafts=drafts, undo=undo, ledger=ledger, top=parent is None,
                                       journal=JOURNAL)
        finally:
            UNDOING.reset(undo_token)
            LEDGER.reset(ledger_token)

    async def _run_job(self, me: _Run, request: str, mode: str, *, lines, earlier, provider_spec, speed,
                       drafts, undo: bool, ledger: Any, top: bool, journal: Any) -> Outcome:
        s = self.d.settings
        ctx = me.ctx
        self._task_seq += 1
        task_id = f"t-{self._task_seq}"
        spec = provider_spec or s.provider
        started = time.time()
        steps: list[Step] = []
        undoing = journal.take() if undo else None
        if undo:
            lines = undoing.lines() if undoing is not None and not undoing.undone else []
        receipt: dict | None = None
        # A step of a workflow (brain.workflows): the workflow shows the progress and keeps the history.
        step_view = STEP_VIEW.get()
        runlog = RunLog(request, mode, "undo" if undo else "instant" if lines is not None else spec,
                        enabled=s.history_enabled and step_view is None)
        executor = Executor(
            settings=s,
            capture=self.d.capture,
            elements=self.d.elements,
            shell=self.d.shell,
            input_backend=self.d.input_backend,
            monitor=self.d.monitor,
            gate=self.d.gate,
            events=self.d.events,
            skills=self.skills,
        )
        self.skills.gate = self.d.gate  # the controller rebuilds the gate when settings change
        self.skills.settings = s
        self.skills.drafts = drafts or DraftTracker(request)
        if lines is not None and drafts is None:
            self.skills.drafts.save.literal = True  # typed-out steps (quick commands, undo): their paths as written
        self._ctx = ctx  # the latest run's (kept for callers that look at it)

        def publish(state: str = "running", summary: str = "") -> None:
            view = {
                "id": task_id,
                "title": request.strip().splitlines()[0][:120] if request.strip() else "Task",
                "mode": ctx.mode,  # the user may have switched mid-task
                "state": state,
                "steps": [{"text": st.text, "state": st.state, "detail": st.detail} for st in steps],
                "summary": summary,
                "started": started,
            }
            if receipt is not None:
                view["receipt"] = receipt
            (step_view or self.d.events.task)(view)

        publish()
        outcome = Outcome("failed", N_("Something went wrong."))
        try:
            if undo and not lines:
                outcome = self._nothing_to_undo(undoing, ledger)
            elif lines is not None:
                outcome = await self._run_instant(lines, ctx, steps, executor, publish, runlog)
            else:
                outcome = await self._run_planned(
                    request, mode, spec, earlier or [], ctx, steps, executor, publish, runlog, speed
                )
        except asyncio.CancelledError:
            outcome = Outcome("stopped", N_("Stopped."))
        except ProviderError as exc:
            # A connection that dropped mid-reply cut the job off; any other provider error failed it.
            dropped = getattr(exc, "kind", "") == "stream"
            outcome = Outcome("failed", str(exc), ended="interrupted" if dropped else "")
            self.d.events.notice("error", str(exc), exc.hint)
        except Exception as exc:  # never let a bug leave the UI stuck on "running"
            from ..win.capture import SecretsUnknown

            if isinstance(exc, SecretsUnknown):
                log.info("task stopped: the window in front could not be checked for password fields")
                outcome = Outcome("failed", SECRETS_UNKNOWN)
                self.d.events.notice("warn", SECRETS_UNKNOWN, "")
            else:
                log.exception("task crashed")
                outcome = Outcome("failed", fmt("Voxling hit an internal error ({error}).", error=type(exc).__name__))
                self.d.events.notice("error", outcome.summary, N_("The details are in the log file."))
        finally:
            if self.d.input_backend is not None and ctx.posted_input:
                try:
                    await asyncio.to_thread(self.d.input_backend.release_all)
                except Exception:
                    log.exception("release_all failed")
                await give_back(self.d.input_backend)  # the task ended: the pointer goes back now
        outcome.steps = len(steps)
        for st in steps:
            if st.state in ("running", "pending"):
                st.state = "skipped"
        if undo and undoing is not None and lines:
            done = sum(1 for st in steps if st.state == "ok")
            for line in lines[len(steps):]:
                ledger.not_done(self._describe_line(line), NOT_TRIED)  # after a step that did not work
            for what in undoing.cannot:
                ledger.not_done(what, CANNOT_UNDO)
            if ctx.mode in ("background", "drive"):
                journal.finished(undoing, done)
            if outcome.state == "done" and ctx.mode in ("background", "drive"):
                outcome.summary = UNDONE if not outcome.unconfirmed else outcome.summary
        receipt = ledger.receipt(practice=ctx.mode == "dry-run" or mode == "dry-run", confirmed=outcome.checked)
        if not undo and top and ctx.mode in ("background", "drive"):
            journal.record(ledger)
        if not has_content(receipt):
            receipt = None
        outcome.receipt = receipt
        if receipt is not None:
            runlog.event("receipt", **receipt)
        publish(outcome.state, outcome.summary or outcome.question)
        runlog.close(outcome.history_state(), outcome.summary or outcome.question,
                     outcome.usage.input_tokens, outcome.usage.output_tokens, checked=outcome.checked)
        if me.secret_typed:
            try:
                await asyncio.to_thread(_rescrub, runlog)
            except asyncio.CancelledError:
                pass  # stopped meanwhile: the scrub still finishes in its thread, and the end below must run
        ev = self.d.events
        if step_view is not None:
            pass  # the workflow says how its step went
        elif outcome.unconfirmed:
            ev.state("paused", UNCONFIRMED_LABEL)  # never the green check without proof
        elif outcome.state == "done":
            ev.state("done", CHECKED_LABEL if outcome.checked else outcome.summary[:80])
        elif outcome.state == "waiting":
            ev.state("paused", N_("Waiting for your answer"))
        elif outcome.state == "stopped":
            ev.state("paused", N_("Stopped"))
        else:
            ev.state("error", outcome.summary[:80])
        if ctx.mode != "guide" or outcome.state != "done":
            ev.release()
        return outcome

    def _describe_line(self, line: str) -> str:
        from ..core.commands import parse_line

        try:
            return self._describe(parse_line(line), None)
        except Exception:  # noqa: BLE001
            return line[:80]

    @staticmethod
    def _nothing_to_undo(job: Any, ledger: Any) -> Outcome:
        """"Undo that" with nothing it can put back: say why, and list what cannot be undone."""
        if job is None:
            return Outcome("done", NOTHING_TO_UNDO)
        if job.undone:
            return Outcome("done", ALREADY_UNDONE)
        for what in job.cannot:
            ledger.not_done(what, CANNOT_UNDO)
        return Outcome("failed", CANNOT_UNDO_ANY, ended="gave_up")

    def user_took_over(self, kind: str = "", *, real: bool = True) -> bool:
        """The user touched the mouse or keyboard (``kind`` as the input hooks name it: key,
        mouse_button, wheel, mouse_move; "" when not known). True if that stops a task.

        A task that posted real input stops on any of it (with ``real``; without it, the pointer keeper
        pauses such a task instead, ``win.handback``). A Practice run (nothing real is posted) stops
        on a key press or a click once it has been running for a moment."""
        took = False
        now = time.monotonic()
        for run in list(self._runs):
            if run.stop.is_set():
                continue
            ctx = run.ctx
            practice = (ctx.mode == "dry-run" and kind in DRY_RUN_TAKEOVER
                        and now - run.started >= DRY_RUN_ARM_S)
            if (real and ctx.posted_input) or practice:
                run.stop.set()
                took = True
        return took

    def _follow_setting(self, ctx: TurnContext) -> str:
        """The mode for the next turn. A switch the user made mid-task applies when it does less:
        to Practice or "Show me how", or from "Use my mouse" to "In the background". A switch to more
        waits for the next task."""
        run = _RUN.get()
        now = self.d.settings.mode
        if run is not None and run.brain is self and now != run.setting:
            if (now in ("dry-run", "guide") and ctx.mode in ("background", "drive")) or (
                    now == "background" and ctx.mode == "drive"):
                ctx.mode = now
        return ctx.mode

    def _secret_typed(self) -> None:
        run = _RUN.get()
        if run is not None and run.brain is self:
            run.secret_typed = True

    # ------------------------------------------------------------------ instant commands

    async def _run_instant(self, lines, ctx, steps, executor, publish, runlog) -> Outcome:
        from ..core.commands import parse_line
        from ..core.instant import WITHOUT_SKILLS, describe_instant

        if not getattr(self.d.settings, "skills_enabled", True):
            lines = [WITHOUT_SKILLS.get(line, line) for line in lines]
        ctx.user_directed = True
        self.d.events.state("working", "")
        ctx.window = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
        try:
            ctx.frame = await look(self._grab, ctx.window, self.d.settings.max_edge, limit_s=PICTURE_S, name="picture")
        except Exception:
            ctx.frame = None
        # The same line several times in a row ("volume up" is five key presses) is one step.
        runs: list[tuple[str, int]] = []
        for line in lines:
            if runs and runs[-1][0] == line:
                runs[-1] = (line, runs[-1][1] + 1)
            else:
                runs.append((line, 1))
        for line, times in runs:
            if self._stop.is_set():
                return Outcome("stopped", N_("Stopped."))
            try:
                cmd = parse_line(line)
            except CommandError as exc:
                return Outcome("failed", str(exc))
            # In the user's language: what they asked for, not the key that does it.
            step = Step(text=describe_instant(line) or self._describe(cmd, None), raw=line, state="running")
            steps.append(step)
            publish()
            stopped = False
            for done in range(times):
                if done and self._stop.is_set():
                    stopped = True
                    break
                ctx.skill_out = None
                res = await executor.run(cmd, ctx)
                _record_proof(ctx, cmd, res, skill_out=ctx.skill_out, literal=True)
                if not res.ok:
                    break
            if cmd.verb == "type" and ctx.secure_target:
                # It landed in a password field: never keep what was typed (a short one is not scrubbed).
                self._secret_typed()
                line = 'type "(hidden)"' if cmd.n is None else f'type #{cmd.n} "(hidden)"'
                step.raw, step.text = line, N_("Type into the password field")
            step.state = "ok" if res.ok else "failed"
            step.via, step.error, step.detail = res.via, res.error, res.detail
            _note_screen_step(ctx, cmd, step, res, instant=True)
            runlog.event("step", raw=line, ok=res.ok, via=res.via, error=res.error,
                         **({"unasked": True} if getattr(res, "unasked", False) else {}))
            publish()
            if not res.ok:
                return Outcome("failed", res.detail or N_("That did not work."))
            if stopped:
                return Outcome("stopped", N_("Stopped."))
        said = steps[-1].text if steps else N_("Done.")
        proof = ctx.proof
        if proof is not None and not proof.complete:
            # A skill changed something and did not read it back: say so, never a plain "done".
            return Outcome("done", fmt("{done} I could not confirm that it worked.", done=said),  # tr: {done} is what Voxling did, such as "Set the volume to 40%."
                           ended="unconfirmed")
        return Outcome("done", said, checked=bool(proof is not None and proof.checked))

    # ------------------------------------------------------------------ choosing the model

    def _speed_for(self, request: str, speed: str | None) -> str:
        from .providers.catalog import PLANNER_SPEEDS

        if speed in PLANNER_SPEEDS:
            return speed  # type: ignore[return-value]
        chosen = getattr(self.d.settings, "planner_speed", "balanced")
        if chosen not in PLANNER_SPEEDS:
            chosen = "balanced"
        if chosen == "balanced" and simple_request(request):
            return "fast"  # it hands over to the main model at the first sign of trouble
        return chosen

    def _new_planner(self, spec: str, speed: str) -> _Planner:
        from .providers.catalog import planner_profile

        s = self.d.settings
        main_spec, main_effort = planner_profile(spec, s, "careful" if speed == "careful" else "balanced")
        use_spec, effort = planner_profile(spec, s, speed, fast_spec=self.d.fast_spec)
        provider = self.d.make_provider(use_spec)  # raises ProviderError with a hint
        if use_spec == main_spec:
            speed = "careful" if speed == "careful" else "balanced"
        return _Planner(use_spec, effort, provider, speed, main_spec, main_effort)

    async def _switch(self, planner: _Planner, spec: str, effort: str) -> None:
        provider = self.d.make_provider(spec)
        old, planner.provider = planner.provider, provider
        planner.spec, planner.effort = spec, effort
        try:
            await old.aclose()
        except Exception:
            pass

    async def _hand_over(self, planner: _Planner, why: str) -> None:
        """The fast model got something wrong: the main model plans the rest of this job."""
        if planner.speed != "fast" or planner.handed_over or planner.limited or planner.spec == planner.main_spec:
            return
        try:
            await self._switch(planner, planner.main_spec, planner.main_effort)
        except ProviderError:
            log.warning("planner: the main model is not usable; staying on the fast model")
            return
        planner.handed_over = True
        log.info("planner: the main model takes over (%s)", why)

    async def _on_service_error(self, planner: _Planner, exc: ProviderError) -> bool:
        """The planner model refused before writing anything: rate limited (HTTP 429) or the service in
        trouble (5xx), after the adapter's own retry. Carry on with the other model of the same service
        (each has its own quota): the fast one for the main one, or the other way round. Once per job.
        True when the turn can be tried again."""
        from .providers.catalog import planner_profile

        status = exc.status or 0
        if planner.rescued or not (status == 429 or status >= 500):
            return False
        if not service.may_send_again(getattr(planner.provider, "_key", ""), exc):
            return False  # it may have counted in the subscriber's month: not a second time
        if planner.spec == planner.main_spec:
            spec, effort = planner_profile(planner.main_spec, self.d.settings, "fast", fast_spec=self.d.fast_spec)
        else:
            spec, effort = planner.main_spec, planner.main_effort
        if spec == planner.spec:
            return False
        try:
            await self._switch(planner, spec, effort)
        except ProviderError:
            return False
        planner.rescued = True
        planner.limited = spec != planner.main_spec  # never hand back to the model that refused
        planner.handed_over = spec == planner.main_spec
        log.info("planner: %s answered HTTP %d; %s carries on", "the main model" if planner.limited else
                 "the fast model", status, "the fast model" if planner.limited else "the main model")
        return True

    # ------------------------------------------------------------------ planned task

    async def _run_planned(self, request, mode, spec, earlier, ctx, steps, executor, publish, runlog,
                           speed=None) -> Outcome:
        from ..core.commands import GRAMMAR_HELP

        s = self.d.settings
        ev = self.d.events
        planner = self._new_planner(spec, self._speed_for(request, speed))
        usage = Usage()
        notes: list[str] = []
        t0 = time.monotonic()
        max_turns = min(s.max_turns, 4) if mode == "dry-run" else s.max_turns
        skills = self._skill_catalogue()
        from .memory import _local_spec, allowed, model_context

        personal: dict[bool, str] = {}  # what the model may know about the user, for a local / an online model
        turn_i = 0
        empty_turns = 0
        repeats = 0
        last_signature: tuple[str, ...] | None = None
        checks = 0
        said = False
        early: _Obs | None = None  # the next observation, read while the last settle finished
        last: _Obs | None = None
        acted_total = 0  # acting commands that ran in this job
        acted_at_last = -1  # acted_total when ``last`` was read
        try:
            while True:
                if self._stop.is_set():
                    return Outcome("stopped", N_("Stopped."), usage=usage)
                if turn_i >= max_turns:
                    return Outcome("failed", N_("I ran out of steps before finishing."), usage=usage, ended="gave_up")
                if time.monotonic() - t0 > s.max_seconds:
                    return Outcome("failed", N_("That was taking too long, so I stopped."), usage=usage, ended="gave_up")
                turn_i += 1
                was, mode = mode, self._follow_setting(ctx)
                if mode == "dry-run" and was != "dry-run":
                    max_turns = min(max_turns, turn_i + 3)  # switched to Practice: a rehearsal is short
                ev.state("thinking", N_("Looking at the screen") if turn_i == 1 else N_("Thinking"))
                turn_started = time.perf_counter()
                obs = early
                early = None
                if obs is None and last is not None and acted_total == acted_at_last:
                    obs = await self._unchanged(last)  # nothing acted since: the same screen needs no new read
                if obs is None:
                    frame, table, window = await self._observe()
                    obs = _Obs(frame, table, window)
                frame, table, window = obs.frame, obs.table, obs.window
                last, acted_at_last = obs, acted_total
                observe_s = time.perf_counter() - turn_started
                if s.keep_screenshots and runlog.enabled and obs.how != "same":
                    await self._keep_screenshot(runlog, frame, table, window)
                if ctx.window is not None and window is not None and window.hwnd != ctx.window.hwnd:
                    ctx.recent_text = ""  # typed text belongs to the window it was typed in
                ctx.frame, ctx.table, ctx.window, ctx.activated = frame, table, window, False
                if self.d.elements is not None and not (table is not None and table.elements):
                    why = str(getattr(self.d.elements, "last_error", "") or "")
                    if why:
                        notes.append(
                            f"The controls of this window could not be read ({why[:160]}) "
                            "Work from the screenshot and use coordinates."
                        )
                turn_notes, notes = notes, []
                acted_before = ctx.acted
                n_before = len(steps)
                tstats = _TurnStats()
                self._turn_stats = tstats
                streamed = time.perf_counter()
                while True:
                    provider = planner.provider
                    context = []
                    if allowed(s, planner.spec):
                        # Excerpts of conversations held with a model on this PC never go to an
                        # online one, so each kind gets its own.
                        local = _local_spec(s, planner.spec)
                        if local not in personal:
                            personal[local] = await asyncio.to_thread(model_context, s, planner.spec, request)
                        if personal[local] and allowed(s, planner.spec):
                            context = [personal[local]]
                    # Earlier requests go only to a model the privacy settings let see them: asked for
                    # this turn's model, as a fast cloud model may plan for a model on this PC.
                    shared_earlier = earlier if earlier and allowed(s, planner.spec, history=True) else []
                    system = ChatMessage(role="system",
                                         text=system_prompt(mode, provider.coordinate_space, GRAMMAR_HELP,
                                                            skills=skills, subscriber=is_subscriber(self.d.secrets)))
                    turn = Turn(
                        request=request, frame=frame, table=table, window=window, steps=steps,
                        notes=turn_notes + context, earlier=shared_earlier, coordinate_space=provider.coordinate_space,
                    )
                    try:
                        result = await self._run_turn(provider, [system, user_message(turn)], ctx, steps,
                                                      executor, publish, runlog, planner.effort)
                    except ProviderError as exc:
                        if tstats.produced == 0 and await self._on_service_error(planner, exc):
                            continue
                        raise
                    break
                stream_s = time.perf_counter() - streamed
                usage.add(provider.last_usage)
                mode = ctx.mode  # a step may have followed a switch to Practice or "Show me how"
                acted_total += tstats.acted
                said = said or any(st.raw.startswith("say ") for st in steps[n_before:])
                runlog.event("turn", n=turn_i, result=result.kind, ran=result.ran)
                timing = {"observe": observe_s, "how": obs.how, "reply": stream_s, "settle": 0.0, "check": 0.0}

                if result.kind == "stopped" or self._stop.is_set():
                    self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                    return Outcome("stopped", N_("Stopped."), usage=usage)
                if result.kind == "ask":
                    self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                    ev.say(result.text)
                    return Outcome("waiting", question=result.text, usage=usage)
                if result.kind == "done":
                    # The completion contract (brain.evidence): a change that no read-back confirmed is checked
                    # on the screen. A job whose every change read itself back needs no screenshot check.
                    proof: Proof = ctx.proof
                    # The model may write this sentence with its last steps, before it knows where a file went.
                    closing = save_place.true_place(result.text, ctx.elsewhere, self.skills.home)
                    unproven = mode in ("background", "drive") and not proof.complete
                    needs_check = s.verify_done and unproven
                    unsure = unproven and not needs_check  # the check is turned off: nothing can confirm it
                    if needs_check:
                        # Every done is checked, up to MAX_CHECKS times. Success is never announced
                        # while the latest check says the task is not finished.
                        checks += 1
                        ev.state("thinking", N_("Checking the result"))
                        checked = time.perf_counter()
                        if tstats.acted:  # the steps before done must show first
                            early = await self._settle(frame, opened=tstats.opened, prefetch=True)
                        timing["settle"] = time.perf_counter() - checked
                        ok, reason = await self._verify(request, closing, steps, spec, usage,
                                                        frame=early.frame if early is not None else None)
                        timing["check"] = time.perf_counter() - checked - timing["settle"]
                        self._log_turn(turn_i, result, tstats, timing, planner, turn_started,
                                       verdict={True: "yes", False: "no"}.get(ok, "unsure"))
                        if ok is True:
                            proof.confirmed()
                        elif ok is None:
                            unsure = True  # the check could not tell: done is not confirmed
                        else:
                            left = (reason or "the screen does not show the result yet").rstrip(".")
                            if checks >= MAX_CHECKS:
                                return Outcome("failed", fmt("I am not sure it worked. A check of the screen says: {reason}.",  # tr: {reason} is what a quick look at the screen found, in the model's words
                                                             reason=left), usage=usage, ended="gave_up")
                            notes.append(
                                "You wrote done, but a check of the screen says the task is not complete: "
                                f"{left}. Continue the task, and write done only when the new screenshot shows "
                                "it finished."
                            )
                            await self._hand_over(planner, "done disputed")
                            continue
                    else:
                        self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                    early = None
                    if unsure:
                        # Never a plain "done" without proof: what was done, and that it is not confirmed.
                        line = fmt("{done} I could not confirm that it worked.", done=closing or N_("Done."))  # tr: {done} is what Voxling did, such as "Moved the chart."
                        ev.say(line)
                        return Outcome("done", line, usage=usage, ended="unconfirmed")
                    if closing and (not said or closing != result.text):  # (said already, but with the wrong place)
                        ev.say(closing)
                    return Outcome("done", closing or N_("Done."), usage=usage, checked=proof.checked)

                # ---- the turn ended without done: prepare the next one
                if result.produced == 0:
                    self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                    empty_turns += 1
                    if empty_turns >= 2:
                        return Outcome("failed", N_("I did not get any steps I could carry out."), usage=usage, ended="gave_up")
                    notes.append("Your last reply contained no commands. Reply with command lines only.")
                    await self._hand_over(planner, "empty reply")
                    continue
                empty_turns = 0
                if mode == "dry-run":
                    self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                    notes.append(
                        "This is a dry run, so the screen will not change. Continue the plan from where "
                        "you stopped as if each step worked, then write done."
                    )
                    continue
                if ctx.acted and (ctx.acted != acted_before or result.ran):
                    settled = time.perf_counter()
                    quick = bool(tstats.vias) and all(v.startswith("uia-") for v in tstats.vias)
                    early = await self._settle(frame, quick=quick, opened=tstats.opened, prefetch=True)
                    timing["settle"] = time.perf_counter() - settled
                self._log_turn(turn_i, result, tstats, timing, planner, turn_started)
                mistakes = [e for e in tstats.errors if e in MODEL_ERRORS]
                if mistakes:
                    await self._hand_over(planner, f"a step failed: {mistakes[0]}")
                if result.signature and result.signature == last_signature:
                    fresh = await look(self._grab_small, frame, limit_s=PICTURE_S, name="picture")
                    if frame_diff(frame, fresh) < 1.0:
                        repeats += 1
                        if repeats >= 2:
                            return Outcome("failed", N_("I got stuck repeating the same step without any effect."), usage=usage, ended="gave_up")
                        notes.append(
                            "Your last commands were the same as the time before and the screen did not "
                            "change. Try a different approach."
                        )
                        await self._hand_over(planner, "repeated itself")
                else:
                    repeats = 0
                last_signature = result.signature
        finally:
            try:
                await planner.provider.aclose()
            except Exception:
                pass

    def _describe(self, cmd: Command, element: Element | None) -> str:
        """Step text: a ``do`` line in its skill's own words, anything else as ``commands.describe`` says."""
        from ..core.commands import describe, skill_call

        if cmd.verb == "do":
            try:
                name, args = skill_call(cmd)
                return self.skills.describe(name, args)
            except Exception:
                pass
        return describe(cmd, element)

    def _skill_catalogue(self) -> str:
        """The background skills for the planner prompt ("" when they are off or none loaded)."""
        try:
            return self.skills.catalogue()
        except Exception as exc:
            log.warning("the skill catalogue could not be built: %s", type(exc).__name__)
            return ""

    async def _run_turn(self, provider, messages, ctx, steps, executor, publish, runlog,
                        effort: str | None = None) -> _TurnResult:
        from ..core.commands import LineBuffer, format_command, is_noise, parse_line, to_frame_px

        s = self.d.settings
        ev = self.d.events
        frame: Frame = ctx.frame
        buf = LineBuffer()
        ran = 0
        produced = 0
        signature: list[str] = []
        screen_may_have_changed = False
        wait_for: float = 0.0  # the last step may have opened something: wait for it before the next one
        before_opener: Frame | None = None  # the screen just before that step
        ts = getattr(self, "_turn_stats", None)
        asked = time.perf_counter()

        def skip(step: Step) -> _TurnResult:
            step.state = "skipped"
            step.detail = "the screen changed first; decide again from the new screenshot"
            steps.append(step)
            if ts is not None:
                ts.skipped += 1
            publish()
            return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))

        async def handle(line: str) -> _TurnResult | None:
            nonlocal ran, produced, screen_may_have_changed, wait_for, before_opener
            if is_noise(line):
                return None
            if ts is not None and ts.first_line_s is None:
                ts.first_line_s = time.perf_counter() - asked
            try:
                cmd: Command = to_frame_px(parse_line(line), provider.coordinate_space, frame.width, frame.height)
            except CommandError as exc:
                produced += 1
                if ts is not None:
                    ts.produced, ts.errors = produced, ts.errors + ["bad_command"]
                steps.append(Step(text=line.strip()[:80], raw=line.strip()[:200], state="failed",
                                  error="bad_command", detail=str(exc)))
                publish()
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            produced += 1
            if ts is not None:
                ts.produced = produced
            if cmd.verb == "done":
                return _TurnResult("done", cmd.text, ran=ran, produced=produced, signature=tuple(signature))
            if cmd.verb == "ask":
                return _TurnResult("ask", cmd.text, ran=ran, produced=produced, signature=tuple(signature))

            element = None
            if ctx.table is not None:
                if cmd.n is not None:
                    element = ctx.table.get(cmd.n)
                elif cmd.has_point:
                    element = ctx.table.at(int(cmd.x), int(cmd.y))
            secure = bool(element is not None and element.secure)
            if cmd.verb == "type" and element is None and ctx.table is not None:
                secure = any(e.secure and e.focused for e in ctx.table.elements)  # typing into the focused field
            if secure and cmd.verb == "type":
                self._secret_typed()
                raw = 'type "(hidden)"' if cmd.n is None else f'type #{cmd.n} "(hidden)"'
                text = N_("Type into the password field")  # tr: a step in the panel's list of what Voxling did
            else:
                raw, text = format_command(cmd), self._describe(cmd, element)
            step = Step(text=text, raw=raw, state="running")

            live = ctx.mode in ("background", "drive")
            skill = cmd.verb == "do"  # a background skill does not depend on what the screen shows
            if cmd.acts and live and wait_for > 0 and not skill:
                # The last step may have opened a window, menu or dialog that the model has not seen:
                # wait a moment for it, and if it came, plan the rest from a new screenshot.
                if await self._changed_since(before_opener or frame, ctx.window, wait_for):
                    return skip(step)
                wait_for, before_opener = 0.0, None
            # Old coordinates after the screen changed: do not fire, re-plan.
            pointed = cmd.has_point or cmd.n is not None
            if screen_may_have_changed and pointed and cmd.acts and live:
                fresh = await look(self._grab_small, frame, limit_s=PICTURE_S, name="picture")
                if frame_diff(frame, fresh) > STALE_DIFF:
                    return skip(step)

            opens = _opens_something(cmd, element) if cmd.acts and live and not skill else 0.0
            if opens:
                try:  # what it may open is told apart from what earlier steps of this reply changed
                    before_opener = await look(self._grab_small, frame, limit_s=PICTURE_S, name="picture")
                except Exception:
                    before_opener = None
            steps.append(step)
            publish()
            if cmd.acts:
                ev.state("working", step.text)
            ran_at = time.perf_counter()
            ctx.skill_out = None
            res = await executor.run(cmd, ctx)
            _record_proof(ctx, cmd, res, skill_out=ctx.skill_out if skill else None, literal=False)
            if skill and ctx.skill_out is not None:
                from ..skills.runner import short_result

                step.result = short_result(ctx.skill_out)  # what the skill found, for the next turn
                save_place.note_place(ctx.elsewhere, ctx.skill_out)
                ctx.skill_out = None
            if ts is not None:
                ts.exec_s += time.perf_counter() - ran_at
                if res.ok:
                    ts.vias.append(res.via or "")
                    if cmd.acts:
                        ts.acted += 1
                        ts.opened = ts.opened or cmd.verb == "open"
                else:
                    ts.failed = ts.failed or res.error or "failed"
                    ts.errors.append(res.error or "failed")
            if cmd.verb == "type" and ctx.secure_target and not secure:
                # a plain `type` that landed in a focused password field: never keep what was typed
                self._secret_typed()
                raw = 'type "(hidden)"' if cmd.n is None else f'type #{cmd.n} "(hidden)"'
                step.raw, step.text = raw, N_("Type into the password field")
            step.state = "ok" if res.ok else "failed"
            step.via, step.error, step.detail = res.via, res.error, res.detail
            _note_screen_step(ctx, cmd, step, res)
            runlog.event("step", raw=raw, ok=res.ok, via=res.via, error=res.error, detail=res.detail,
                         **({"unasked": True} if getattr(res, "unasked", False) else {}))
            publish()
            signature.append(raw)
            if self._stop.is_set():
                return _TurnResult("stopped", ran=ran, produced=produced, signature=tuple(signature))
            if not res.ok:
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            ran += 1
            if cmd.verb in SCREEN_CHANGERS:
                screen_may_have_changed = True
            if cmd.acts and live and not skill:
                wait_for = opens
                await asyncio.sleep(0.06)  # let the app take the input before the next line
            if ran >= MAX_COMMANDS_PER_TURN:
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            return None

        stream = provider.stream(messages, max_tokens=s.max_tokens, effort=effort or s.effort)
        try:
            async for delta in stream:
                if self._stop.is_set():
                    return _TurnResult("stopped", ran=ran, produced=produced, signature=tuple(signature))
                for line in buf.feed(delta):
                    out = await handle(line)
                    if out is not None:
                        return out
            # The last line is run only when the reply really ended. One cut off (the token limit, a
            # filter, a dropped connection) can end in half a command: never run it.
            if getattr(provider, "last_stop_reason", "end") == "end":
                for line in buf.flush():
                    out = await handle(line)
                    if out is not None:
                        return out
        finally:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception:
                    pass
        return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))

    @staticmethod
    def _log_turn(n: int, result: _TurnResult, ts: _TurnStats, timing: dict, planner: _Planner,
                  started: float, verdict: str = "") -> None:
        """One line per turn: counts, timings, the model and an error code. Never the commands' text."""
        took = time.perf_counter() - started
        outcome = f"failed ({ts.failed})" if ts.failed else "ok"
        first = f"{ts.first_line_s:.2f} s" if ts.first_line_s is not None else "none"
        extra = f", check {timing['check']:.2f} s ({verdict})" if verdict else ""
        log.info("planner turn %d: %d commands (%d ran), %.2f s%s, %s, ends with %s; observe %.2f s (%s), "
                 "first line %s, reply %.2f s, steps %.2f s, settle %.2f s%s, %d skipped; %s at %s effort",
                 n, result.produced, result.ran, took, " (slow)" if took > SLOW_TURN_S else "", outcome,
                 result.kind, timing["observe"], timing["how"], first, timing["reply"] - ts.exec_s, ts.exec_s,
                 timing["settle"], extra, ts.skipped, planner.spec.partition(":")[2] or planner.spec, planner.effort)

    # ------------------------------------------------------------------ looking at the screen

    def _display_for(self, window: WindowInfo | None):
        display_at = getattr(self.d.capture, "display_at", None)
        if window is None or display_at is None or window.rect[2] <= 0:
            return None
        x, y, w, h = window.rect
        try:
            return display_at(x + w // 2, y + h // 2)
        except Exception:
            return None

    def _grab(self, window: WindowInfo | None, max_edge: int) -> Frame:
        s = self.d.settings
        return self.d.capture.grab(self._display_for(window), max_edge=max_edge, quality=s.jpeg_quality)

    async def _grab_checked(self, window: WindowInfo | None, max_edge: int) -> Frame:
        """``_grab``, waiting up to ``SECRET_WAIT_S`` while the window in front cannot be checked for
        password fields yet (a busy app, a page still loading): no picture of it is taken meanwhile."""
        from ..win.capture import SecretsUnknown

        deadline = time.monotonic() + SECRET_WAIT_S
        while True:
            try:
                return await look(self._grab, window, max_edge, limit_s=PICTURE_S, name="picture")
            except SecretsUnknown:
                if time.monotonic() >= deadline or self._stop.is_set():
                    raise
            await asyncio.sleep(0.25)
            window = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")

    def _grab_small(self, like: Frame) -> Frame:
        """A cheap frame of the same display, for change detection only."""
        display = None
        for d in self.d.capture.displays():
            if d.id == like.display_id:
                display = d
                break
        return self.d.capture.grab(display, max_edge=320, quality=30)

    async def _observe(self) -> tuple[Frame, ElementTable | None, WindowInfo | None]:
        s = self.d.settings
        window = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
        frame = await self._grab_checked(window, s.max_edge)
        table: ElementTable | None = None
        if self.d.elements is not None and window is not None and not window.elevated:
            try:
                table = await look(self.d.elements.snapshot, frame, window.hwnd, limit=s.element_limit,
                                   limit_s=5.0, name="controls")
            except Exception:
                log.warning("element snapshot failed", exc_info=True)
                table = None
        return frame, table, window

    async def _unchanged(self, last: _Obs) -> _Obs | None:
        """``last`` again when the same window is in front and the screen has not moved since."""
        try:
            window = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
            if window is None or last.window is None or (window.hwnd, window.title, tuple(window.rect)) != (
                    last.window.hwnd, last.window.title, tuple(last.window.rect)):
                return None
            fresh = await look(self._grab_small, last.frame, limit_s=PICTURE_S, name="picture")
        except Exception:
            return None
        if frame_diff(last.frame, fresh) >= 1.0:
            return None
        return _Obs(last.frame, last.table, window, "same")

    async def _changed_since(self, like: Frame, window: WindowInfo | None, limit_s: float) -> bool:
        """Wait up to ``limit_s`` for the screen to change from ``like`` or another window to come to
        the front. True as soon as either happens."""
        deadline = time.monotonic() + limit_s
        hwnd = window.hwnd if window is not None else None
        while not self._stop.is_set():
            try:
                fg = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
                if hwnd is not None and fg is not None and fg.hwnd != hwnd:
                    return True
                fresh = await look(self._grab_small, like, limit_s=PICTURE_S, name="picture")
                if frame_diff(like, fresh) > STALE_DIFF:
                    return True
            except Exception:
                return True  # cannot tell: re-plan rather than act blind
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.08)
        return True

    async def _keep_screenshot(self, runlog: RunLog, frame: Frame, table: ElementTable | None,
                               window: WindowInfo | None) -> None:
        """Save a small copy of the frame with the run (Settings > Privacy), never while a password field has focus."""
        if table is None:
            return  # the controls could not be read, so a focused password field cannot be ruled out
        if any(e.secure and e.focused for e in table.elements):
            return
        focused = getattr(self.d.elements, "focused_element", None)
        if focused is not None and window is not None:
            try:
                el = await asyncio.to_thread(focused, frame, window.hwnd)
            except Exception:
                return
            if el is not None and el.secure:
                return
        await asyncio.to_thread(runlog.screenshot, frame.jpeg)

    async def _settle(self, like: Frame, *, quick: bool = False, opened: bool = False,
                      prefetch: bool = False) -> _Obs | None:
        """Wait for the screen to react to what we did, then to stop moving.

        ``quick``: every step was a UI Automation action in the background, where nothing animates, so
        one still sample is enough. ``opened``: an ``open`` ran, so first wait (up to OPEN_WAIT_S) for
        its window to come to the front or the screen to change: a new app takes a moment to appear,
        and a still screen before that is not "settled".

        ``prefetch``: once the screen looks still, read the next observation (screenshot and element
        list) while the last still sample is confirmed. Returned when the screen did not move while it
        was read (so it is what a fresh read would give); otherwise None and the caller reads afresh.
        """
        s = self.d.settings
        deadline = time.monotonic() + max(0.3, s.settle_timeout_ms / 1000)
        need = 1 if quick else 2
        early: asyncio.Task | None = None
        at_start: Frame | None = None
        try:
            if opened:
                start = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
                await self._changed_since(like, start, OPEN_WAIT_S)
                deadline = time.monotonic() + max(0.3, s.settle_timeout_ms / 1000)
            await asyncio.sleep(0.22)
            prev = await look(self._grab_small, like, limit_s=PICTURE_S, name="picture")
            stable = 0
            while time.monotonic() < deadline and not self._stop.is_set():
                await asyncio.sleep(0.11)
                cur = await look(self._grab_small, like, limit_s=PICTURE_S, name="picture")
                if frame_diff(prev, cur) < STILL_DIFF:
                    stable += 1
                    if stable >= need:
                        break
                    if prefetch and early is None:
                        at_start = cur
                        early = asyncio.ensure_future(self._observe())
                else:
                    stable = 0
                    if early is not None:  # it moved after all: that read is out of date
                        early.cancel()
                        early, at_start = None, None
                prev = cur
        except Exception:
            log.warning("settle failed", exc_info=True)
        except BaseException:  # cancelled (Esc twice): the read started meanwhile must not run on
            if early is not None:
                early.cancel()
            raise
        if early is None or at_start is None:
            return None
        try:
            frame, table, window = await early
            after = await look(self._grab_small, like, limit_s=PICTURE_S, name="picture")
            fg = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        if frame_diff(at_start, after) >= STILL_DIFF:
            return None
        if (fg is None) != (window is None) or (fg is not None and window is not None and fg.hwnd != window.hwnd):
            return None
        return _Obs(frame, table, window, "early")

    async def _verify(self, request: str, claimed: str, steps: list[Step], spec: str, usage: Usage, *,
                      frame: Frame | None = None) -> tuple[bool | None, str]:
        """Ask the quick model whether the screen shows the task done: True, False, or None when the check
        failed or could not tell (that confirms nothing: ``brain.evidence``).

        ``frame``: a screenshot taken once the screen had settled after the last step (the settle's
        early read), so none needs taking again."""
        s = self.d.settings
        provider = None
        try:
            if frame is None or not frame.jpeg:
                window = await look(self.d.shell.foreground, limit_s=WINDOW_S, name="window")
                frame = await look(self._grab, window, min(s.max_edge, 1024), limit_s=PICTURE_S, name="picture")
            decided = await self._verify_by_decision(request, claimed, steps, frame)
            if decided is not None:
                return decided
            provider = self.d.make_provider(self.d.fast_spec(spec))
            asked = provider

            async def answer() -> str:
                reply = ""
                async for delta in asked.stream(verify_messages(request, claimed, steps, frame), max_tokens=120, effort="low"):
                    reply += delta
                    if len(reply) > 600:
                        break
                return reply

            reply = await within(answer(), VERIFY_LOCAL_S if getattr(provider, "local", False) is True else VERIFY_S,
                                 what="the look at the end of a task", logger=log)
            usage.add(provider.last_usage)
            return parse_verdict(reply)
        except Exception:
            log.warning("verification failed; the result is not confirmed", exc_info=True)
            return None, ""
        finally:
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:
                    pass

    async def _verify_by_decision(self, request: str, claimed: str, steps: list[Step],
                                  frame: Frame) -> tuple[bool, str] | None:
        """The done check through the decision model. None when there is none, it failed, or it is
        unsure (P(yes) between 0.4 and 0.6): the quick chat model then checks, with a reason."""
        from .decide import Question, ask_or_none, yes_no_verdict

        make = self.d.decider
        if make is None or frame is None or not frame.jpeg:
            return None
        try:
            backend = make()
        except Exception as exc:
            log.warning("the decision model is not usable (%s)", type(exc).__name__)
            return None
        if backend is None:
            return None
        done = [st.raw for st in steps if st.state == "ok"][-16:]
        context = (f"A screenshot of a Windows PC.\nTask: {request}\nThe assistant says it finished: {claimed}\n"
                   "Commands that ran:\n" + "\n".join(f"- {r}" for r in done))
        # A job across several apps ends with only the last one on screen: the earlier parts cannot be
        # seen now, and must not make a finished job look unfinished (two such "no"s fail the job).
        answers = await ask_or_none(backend, frame.jpeg, context, [Question(
            "done", "yes_no",
            "Looking at the screenshot and the commands that ran, is the task complete? Parts of the task done "
            "in other windows may not be visible now: judge what the screenshot can show.",
            yes_means="The screen shows the task, or its last part, finished fully and exactly: nothing on it "
                      "shows a step missing or wrong, nothing duplicated, no old content left beside the new, in the "
                      "language and direction asked for.",
            no_means="The screenshot shows that something the task needs is missing, wrong, doubled or not done "
                     "yet.")])
        if answers is None:
            return None
        # "Done" needs near certainty (the user: "only when it's 99% sure"): a lukewarm yes asks the chat model.
        verdict = yes_no_verdict(answers.get("done"), yes_at=DONE_YES_AT)
        if verdict == "yes":
            return True, ""
        if verdict == "no":
            return False, ""  # the caller says "the screen does not show the result yet"
        log.info("decision model unsure whether the task is done; asking the chat model")
        return None


def _record_proof(ctx: TurnContext, cmd: Command, res: Any, *, skill_out: dict | None, literal: bool) -> None:
    """Add one step that ran to the job's evidence (``brain.evidence``).

    A skill's change counts as proven when it read itself back. A mouse or keyboard step the model chose is a
    change only a check can confirm; one the user typed as an instant line is the input they asked for, so it
    needs no proof of its own. Practice and "Show me how" change nothing."""
    proof = ctx.proof
    if proof is None or ctx.mode not in ("background", "drive"):
        return
    if cmd.verb == "do":
        verdict = skill_verdict(skill_out)  # a read-back that saw no change counts, even on a failed step
        if verdict is not None:
            proof.change(verdict)
    elif cmd.acts and not literal and (getattr(res, "ok", False) or getattr(res, "sent", False)):
        proof.change(False)  # one that raised after it was sent may have changed something too


_CHANGING_VERBS = frozenset({"click", "double", "drag", "type", "press", "open"})
_REFUSALS = frozenset({"denied", "cancelled", "refused"})  # executor error codes: not done because not allowed


def _note_screen_step(ctx: TurnContext, cmd: Command, step: Step, res: Any, *, instant: bool = False) -> None:
    """A mouse or keyboard step in the job's receipt (``brain.receipt``). One that went through is a change on the
    screen, which cannot be undone. One that safety or the user's limits refused (Settings > Apps, the one shared
    window), or that the user did not allow, is "not done"; so is a quick command that failed (it ends the job;
    the planner tries a failed step another way, so its failures are not listed). Skills note themselves;
    Practice and "Show me how" change nothing."""
    from .receipt import CURRENT

    ledger = CURRENT.get()
    if ledger is None or cmd.verb == "do":
        return
    error = str(getattr(res, "error", "") or "")
    if not getattr(res, "ok", False):
        if error in _REFUSALS or instant:
            ledger.not_done(step.text, str(getattr(res, "detail", "") or ""), refused=error in _REFUSALS)
        return
    if cmd.verb not in _CHANGING_VERBS:
        return  # a pointer move, a scroll or a focus changes nothing
    if ctx.mode not in ("background", "drive") or getattr(res, "via", "") == "dry-run":
        return
    ledger.screen(step.text, unasked=bool(getattr(res, "unasked", False)))


def _rescrub(runlog: RunLog) -> None:
    """Scrub a finished run's file again. A password learned while the task ran (``remember_secret``,
    when it was typed into a password field) may sit in rows written before that, such as the
    request in the first row."""
    from ..core.redact import scrub
    from .history import history_lock, read_run

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return scrub(value)
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    if not runlog.enabled:
        return
    path = runlog.path
    with history_lock:
        if not path.exists():
            return  # cleared meanwhile
        rows = read_run(path)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text("".join(json.dumps(clean(r), ensure_ascii=False, default=str) + "\n" for r in rows),
                           encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            log.warning("a run could not be scrubbed again", exc_info=True)
