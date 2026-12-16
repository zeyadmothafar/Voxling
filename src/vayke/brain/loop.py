"""The task loop: observe, let the planner write commands, run each line as it
arrives, observe again, until the planner writes ``done`` or ``ask``.

Why it is shaped this way
- Commands run while the model is still writing, so the first click happens
  before the reply is finished.
- Each turn is rebuilt from scratch with only the newest screenshot and
  element list, so the model never acts on a stale picture and the prompt
  stays small.
- A pointer command that follows something which changed the screen is
  skipped and re-planned instead of being fired at old coordinates.
- ``done`` is checked against a fresh screenshot before it is believed. When the
  check disagrees a second time, the task ends as not finished, never as success.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.config import Settings
from ..core.types import (
    ChatMessage,
    Command,
    CommandError,
    ElementTable,
    Frame,
    Provider,
    ProviderError,
    Usage,
    WindowInfo,
    frame_diff,
)
from ..core.text import N_, fmt
from .executor import BrainEvents, Executor, TurnContext
from .history import RunLog
from .prompt import Step, Turn, parse_verdict, system_prompt, user_message, verify_messages

log = logging.getLogger("vayke.brain")

MAX_COMMANDS_PER_TURN = 10
MAX_CHECKS = 2  # a done the screen check disputes twice is reported as not finished
STALE_DIFF = 2.5  # thumbnail mean-abs-diff above which "the screen changed"
SLOW_TURN_S = 8.0  # a planner turn slower than this logs where its time went
SCREEN_CHANGERS = frozenset({"click", "double", "drag", "open", "press"})


@dataclass
class Outcome:
    state: str  # done | failed | stopped | waiting
    summary: str = ""
    question: str = ""  # set when state == "waiting": what the planner asked the user
    usage: Usage = field(default_factory=Usage)
    steps: int = 0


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
    # The decision model for quick yes/no checks (vayke.brain.decide.decision_backend), or None when
    # the fast chat model answers them. Called once per check; may return None.
    decider: Callable[[], Any] | None = None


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
    failed: str = ""  # the error code of the first step that failed
    vias: list[str] = field(default_factory=list)  # how each command that ran was done


class Brain:
    def __init__(self, deps: BrainDeps):
        self.d = deps
        self._stop = asyncio.Event()
        self._task_seq = 0

    # ------------------------------------------------------------------ control

    def stop(self) -> None:
        """Ask the running task to stop. Call on the brain's event loop."""
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    # ------------------------------------------------------------------ public

    async def run(
        self,
        request: str,
        mode: str,
        *,
        lines: list[str] | None = None,
        earlier: list[tuple[str, str]] | None = None,
        provider_spec: str | None = None,
    ) -> Outcome:
        """Run one task to the end. ``lines`` are instant commands (no model)."""
        s = self.d.settings
        self._stop = asyncio.Event()
        self._task_seq += 1
        task_id = f"t-{self._task_seq}"
        spec = provider_spec or s.provider
        started = time.time()
        steps: list[Step] = []
        runlog = RunLog(request, mode, "instant" if lines is not None else spec, enabled=s.history_enabled)
        executor = Executor(
            settings=s,
            capture=self.d.capture,
            elements=self.d.elements,
            shell=self.d.shell,
            input_backend=self.d.input_backend,
            monitor=self.d.monitor,
            gate=self.d.gate,
            events=self.d.events,
        )
        ctx = TurnContext(mode=mode, should_stop=self._stop.is_set)
        self._ctx = ctx

        def publish(state: str = "running", summary: str = "") -> None:
            self.d.events.task(
                {
                    "id": task_id,
                    "title": request.strip().splitlines()[0][:120] if request.strip() else "Task",
                    "mode": mode,
                    "state": state,
                    "steps": [{"text": st.text, "state": st.state, "detail": st.detail} for st in steps],
                    "summary": summary,
                    "started": started,
                }
            )

        publish()
        outcome = Outcome("failed", N_("Something went wrong."))
        try:
            if lines is not None:
                outcome = await self._run_instant(lines, ctx, steps, executor, publish, runlog)
            else:
                outcome = await self._run_planned(
                    request, mode, spec, earlier or [], ctx, steps, executor, publish, runlog
                )
        except asyncio.CancelledError:
            outcome = Outcome("stopped", N_("Stopped."))
        except ProviderError as exc:
            outcome = Outcome("failed", str(exc))
            self.d.events.notice("error", str(exc), exc.hint)
        except Exception as exc:  # never let a bug leave the UI stuck on "running"
            log.exception("task crashed")
            outcome = Outcome("failed", fmt("Vayke hit an internal error ({error}).", error=type(exc).__name__))
            self.d.events.notice("error", outcome.summary, N_("The details are in the log file."))
        finally:
            if self.d.input_backend is not None and ctx.posted_input:
                try:
                    await asyncio.to_thread(self.d.input_backend.release_all)
                except Exception:
                    log.exception("release_all failed")
        outcome.steps = len(steps)
        for st in steps:
            if st.state in ("running", "pending"):
                st.state = "skipped"
        publish(outcome.state, outcome.summary or outcome.question)
        runlog.close(outcome.state, outcome.summary or outcome.question,
                     outcome.usage.input_tokens, outcome.usage.output_tokens)
        ev = self.d.events
        if outcome.state == "done":
            ev.state("done", outcome.summary[:80])
        elif outcome.state == "waiting":
            ev.state("paused", N_("Waiting for your answer"))
        elif outcome.state == "stopped":
            ev.state("paused", N_("Stopped"))
        else:
            ev.state("error", outcome.summary[:80])
        if mode != "guide" or outcome.state != "done":
            ev.release()
        return outcome

    def user_took_over(self) -> bool:
        """The user touched the mouse or keyboard. True if that stops the task."""
        ctx = getattr(self, "_ctx", None)
        if ctx is None or not ctx.posted_input or self._stop.is_set():
            return False
        self._stop.set()
        return True

    # ------------------------------------------------------------------ instant commands

    async def _run_instant(self, lines, ctx, steps, executor, publish, runlog) -> Outcome:
        from ..core.commands import describe, parse_line

        ctx.user_directed = True
        self.d.events.state("working", "")
        ctx.window = await asyncio.to_thread(self.d.shell.foreground)
        try:
            ctx.frame = await asyncio.to_thread(self._grab, ctx.window, self.d.settings.max_edge)
        except Exception:
            ctx.frame = None
        for line in lines:
            if self._stop.is_set():
                return Outcome("stopped", N_("Stopped."))
            try:
                cmd = parse_line(line)
            except CommandError as exc:
                return Outcome("failed", str(exc))
            step = Step(text=describe(cmd, None), raw=line, state="running")
            steps.append(step)
            publish()
            res = await executor.run(cmd, ctx)
            step.state = "ok" if res.ok else "failed"
            step.via, step.error, step.detail = res.via, res.error, res.detail
            runlog.event("step", raw=line, ok=res.ok, via=res.via, error=res.error)
            publish()
            if not res.ok:
                return Outcome("failed", res.detail or N_("That did not work."))
        return Outcome("done", steps[-1].text if steps else N_("Done."))

    # ------------------------------------------------------------------ planned task

    async def _run_planned(self, request, mode, spec, earlier, ctx, steps, executor, publish, runlog) -> Outcome:
        from ..core.commands import GRAMMAR_HELP

        s = self.d.settings
        ev = self.d.events
        provider = self.d.make_provider(spec)  # raises ProviderError with a hint
        usage = Usage()
        system = ChatMessage(role="system", text=system_prompt(mode, provider.coordinate_space, GRAMMAR_HELP))
        notes: list[str] = []
        t0 = time.monotonic()
        max_turns = min(s.max_turns, 4) if mode == "dry-run" else s.max_turns
        turn_i = 0
        empty_turns = 0
        repeats = 0
        last_signature: tuple[str, ...] | None = None
        checks = 0
        said = False
        try:
            while True:
                if self._stop.is_set():
                    return Outcome("stopped", N_("Stopped."), usage=usage)
                if turn_i >= max_turns:
                    return Outcome("failed", N_("I ran out of steps before finishing."), usage=usage)
                if time.monotonic() - t0 > s.max_seconds:
                    return Outcome("failed", N_("That was taking too long, so I stopped."), usage=usage)
                turn_i += 1
                ev.state("thinking", N_("Looking at the screen") if turn_i == 1 else N_("Thinking"))
                turn_started = time.perf_counter()
                frame, table, window = await self._observe()
                observe_s = time.perf_counter() - turn_started
                if s.keep_screenshots and runlog.enabled:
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
                turn = Turn(
                    request=request, frame=frame, table=table, window=window, steps=steps,
                    notes=notes, earlier=earlier, coordinate_space=provider.coordinate_space,
                )
                messages = [system, user_message(turn)]
                notes = []
                acted_before = ctx.acted
                n_before = len(steps)
                tstats = _TurnStats()
                self._turn_stats = tstats
                streamed = time.perf_counter()
                result = await self._run_turn(provider, messages, ctx, steps, executor, publish, runlog)
                stream_s = time.perf_counter() - streamed
                usage.add(provider.last_usage)
                self._log_turn(turn_i, result, tstats, observe_s, stream_s, time.perf_counter() - turn_started)
                said = said or any(st.raw.startswith("say ") for st in steps[n_before:])
                runlog.event("turn", n=turn_i, result=result.kind, ran=result.ran)

                if result.kind == "stopped" or self._stop.is_set():
                    return Outcome("stopped", N_("Stopped."), usage=usage)
                if result.kind == "ask":
                    ev.say(result.text)
                    return Outcome("waiting", question=result.text, usage=usage)
                if result.kind == "done":
                    needs_check = s.verify_done and ctx.acted and mode in ("background", "drive")
                    if needs_check:
                        # Every done is checked, up to MAX_CHECKS times. Success is never announced
                        # while the latest check says the task is not finished.
                        checks += 1
                        ev.state("thinking", N_("Checking the result"))
                        await self._settle(frame)
                        ok, reason = await self._verify(request, result.text, steps, spec, usage)
                        if not ok:
                            left = (reason or "the screen does not show the result yet").rstrip(".")
                            if checks >= MAX_CHECKS:
                                return Outcome("failed", fmt("I am not sure it worked. A check of the screen says: {reason}.",  # tr: {reason} is what a quick look at the screen found, in the model's words
                                                             reason=left), usage=usage)
                            notes.append(
                                "You wrote done, but a check of the screen says the task is not complete: "
                                f"{left}. Continue the task, then write done when the screen shows it finished."
                            )
                            continue
                    if not said and result.text:
                        ev.say(result.text)
                    return Outcome("done", result.text or N_("Done."), usage=usage)

                # ---- the turn ended without done: prepare the next one
                if result.produced == 0:
                    empty_turns += 1
                    if empty_turns >= 2:
                        return Outcome("failed", N_("I did not get any steps I could carry out."), usage=usage)
                    notes.append("Your last reply contained no commands. Reply with command lines only.")
                    continue
                empty_turns = 0
                if mode == "dry-run":
                    notes.append(
                        "This is a dry run, so the screen will not change. Continue the plan from where "
                        "you stopped as if each step worked, then write done."
                    )
                    continue
                if ctx.acted and (ctx.acted != acted_before or result.ran):
                    settled = time.perf_counter()
                    quick = bool(tstats.vias) and all(v.startswith("uia-") for v in tstats.vias)
                    await self._settle(frame, quick=quick)
                    log.info("planner turn %d: settled in %.2f s", turn_i, time.perf_counter() - settled)
                if result.signature and result.signature == last_signature:
                    fresh = await asyncio.to_thread(self._grab_small, frame)
                    if frame_diff(frame, fresh) < 1.0:
                        repeats += 1
                        if repeats >= 2:
                            return Outcome("failed", N_("I got stuck repeating the same step without any effect."), usage=usage)
                        notes.append(
                            "Your last commands were the same as the time before and the screen did not "
                            "change. Try a different approach."
                        )
                else:
                    repeats = 0
                last_signature = result.signature
        finally:
            try:
                await provider.aclose()
            except Exception:
                pass

    async def _run_turn(self, provider, messages, ctx, steps, executor, publish, runlog) -> _TurnResult:
        from ..core.commands import LineBuffer, describe, format_command, is_noise, parse_line, to_frame_px

        s = self.d.settings
        ev = self.d.events
        frame: Frame = ctx.frame
        buf = LineBuffer()
        ran = 0
        produced = 0
        signature: list[str] = []
        screen_may_have_changed = False

        async def handle(line: str) -> _TurnResult | None:
            nonlocal ran, produced, screen_may_have_changed
            if is_noise(line):
                return None
            try:
                cmd: Command = to_frame_px(parse_line(line), provider.coordinate_space, frame.width, frame.height)
            except CommandError as exc:
                produced += 1
                steps.append(Step(text=line.strip()[:80], raw=line.strip()[:200], state="failed",
                                  error="bad_command", detail=str(exc)))
                publish()
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            produced += 1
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
                raw = 'type "(hidden)"' if cmd.n is None else f'type #{cmd.n} "(hidden)"'
                text = N_("Type into the password field")  # tr: a step in the panel's list of what Vayke did
            else:
                raw, text = format_command(cmd), describe(cmd, element)
            step = Step(text=text, raw=raw, state="running")

            # Old coordinates after the screen changed: do not fire, re-plan.
            pointed = cmd.has_point or cmd.n is not None
            if screen_may_have_changed and pointed and cmd.acts and ctx.mode in ("background", "drive"):
                fresh = await asyncio.to_thread(self._grab_small, frame)
                if frame_diff(frame, fresh) > STALE_DIFF:
                    step.state = "skipped"
                    step.detail = "the screen changed first; decide again from the new screenshot"
                    steps.append(step)
                    publish()
                    return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))

            steps.append(step)
            publish()
            if cmd.acts:
                ev.state("working", step.text)
            ran_at = time.perf_counter()
            res = await executor.run(cmd, ctx)
            ts = getattr(self, "_turn_stats", None)
            if ts is not None:
                ts.exec_s += time.perf_counter() - ran_at
                if res.ok:
                    ts.vias.append(res.via or "")
                elif not ts.failed:
                    ts.failed = res.error or "failed"
            if cmd.verb == "type" and ctx.secure_target and not secure:
                # a plain `type` that landed in a focused password field: never keep what was typed
                raw = 'type "(hidden)"' if cmd.n is None else f'type #{cmd.n} "(hidden)"'
                step.raw, step.text = raw, N_("Type into the password field")
            step.state = "ok" if res.ok else "failed"
            step.via, step.error, step.detail = res.via, res.error, res.detail
            runlog.event("step", raw=raw, ok=res.ok, via=res.via, error=res.error, detail=res.detail)
            publish()
            signature.append(raw)
            if self._stop.is_set():
                return _TurnResult("stopped", ran=ran, produced=produced, signature=tuple(signature))
            if not res.ok:
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            ran += 1
            if cmd.verb in SCREEN_CHANGERS:
                screen_may_have_changed = True
            if cmd.acts and ctx.mode in ("background", "drive"):
                await asyncio.sleep(0.06)  # let the app take the input before the next line
            if ran >= MAX_COMMANDS_PER_TURN:
                return _TurnResult("continue", ran=ran, produced=produced, signature=tuple(signature))
            return None

        stream = provider.stream(messages, max_tokens=s.max_tokens, effort=s.effort)
        try:
            async for delta in stream:
                if self._stop.is_set():
                    return _TurnResult("stopped", ran=ran, produced=produced, signature=tuple(signature))
                for line in buf.feed(delta):
                    out = await handle(line)
                    if out is not None:
                        return out
            # A reply cut off by the token limit can end in half a command: never run it.
            if getattr(provider, "last_stop_reason", "") != "length":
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
    def _log_turn(n: int, result: _TurnResult, ts: _TurnStats, observe_s: float, stream_s: float,
                  took: float) -> None:
        """One line per turn: counts, timings and an error code. Never the commands' text."""
        outcome = f"failed ({ts.failed})" if ts.failed else "ok"
        log.info("planner turn %d: %d commands (%d ran), %.2f s, %s, ends with %s", n, result.produced, result.ran,
                 took, outcome, result.kind)
        if took > SLOW_TURN_S:
            log.warning("slow planner turn %d: %.2f s (observe %.2f s, model and steps %.2f s, of which steps "
                        "%.2f s)", n, took, observe_s, stream_s, ts.exec_s)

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
        window = await asyncio.to_thread(self.d.shell.foreground)
        frame = await asyncio.to_thread(self._grab, window, s.max_edge)
        table: ElementTable | None = None
        if self.d.elements is not None and window is not None and not window.elevated:
            try:
                table = await asyncio.wait_for(
                    asyncio.to_thread(self.d.elements.snapshot, frame, window.hwnd, limit=s.element_limit),
                    timeout=5.0,
                )
            except Exception:
                log.warning("element snapshot failed", exc_info=True)
                table = None
        return frame, table, window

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

    async def _settle(self, like: Frame, *, quick: bool = False) -> None:
        """Wait for the screen to react to what we did, then to stop moving.

        ``quick``: every step was a UI Automation action in the background, where nothing animates, so
        one still sample is enough. The next turn observes the screen afresh either way.
        """
        s = self.d.settings
        deadline = time.monotonic() + max(0.3, s.settle_timeout_ms / 1000)
        need = 1 if quick else 2
        await asyncio.sleep(0.22)
        try:
            prev = await asyncio.to_thread(self._grab_small, like)
            stable = 0
            while time.monotonic() < deadline and not self._stop.is_set():
                await asyncio.sleep(0.11)
                cur = await asyncio.to_thread(self._grab_small, like)
                if frame_diff(prev, cur) < 0.4:
                    stable += 1
                    if stable >= need:
                        return
                else:
                    stable = 0
                prev = cur
        except Exception:
            log.warning("settle failed", exc_info=True)

    async def _verify(self, request: str, claimed: str, steps: list[Step], spec: str, usage: Usage) -> tuple[bool, str]:
        """Ask the quick model whether the screen shows the task done. Errors count as yes."""
        s = self.d.settings
        provider = None
        try:
            window = await asyncio.to_thread(self.d.shell.foreground)
            frame = await asyncio.to_thread(self._grab, window, min(s.max_edge, 1024))
            decided = await self._verify_by_decision(request, claimed, steps, frame)
            if decided is not None:
                return decided
            provider = self.d.make_provider(self.d.fast_spec(spec))
            reply = ""
            async for delta in provider.stream(verify_messages(request, claimed, steps, frame), max_tokens=120, effort="low"):
                reply += delta
                if len(reply) > 600:
                    break
            usage.add(provider.last_usage)
            return parse_verdict(reply)
        except Exception:
            log.warning("verification failed; accepting done", exc_info=True)
            return True, ""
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
        done = [st.raw for st in steps if st.state == "ok"][-10:]
        context = (f"A screenshot of a Windows PC.\nTask: {request}\nThe assistant says it finished: {claimed}\n"
                   "Commands that ran:\n" + "\n".join(f"- {r}" for r in done))
        answers = await ask_or_none(backend, frame.jpeg, context, [Question(
            "done", "yes_no", "Looking at the screenshot, is the task complete?",
            yes_means="The screen shows the task finished.", no_means="Something the task needs is missing or not done.")])
        if answers is None:
            return None
        verdict = yes_no_verdict(answers.get("done"))
        if verdict == "yes":
            return True, ""
        if verdict == "no":
            return False, ""  # the caller says "the screen does not show the result yet"
        log.info("decision model unsure whether the task is done; asking the chat model")
        return None
