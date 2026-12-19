"""Workflows from typed and hold-to-talk requests, and from Settings > Workflows (``brain.workflows``).

The controller asks ``handle_typed`` about every request before the planner sees it:

- "save that as my morning routine" keeps the job that just finished as a workflow;
- "make a workflow called X that opens Excel, then …" keeps one made from the description;
- "start my morning routine" (or "شغّل روتين الصباح", "practice my morning routine") runs one.

A workflow runs as the controller's task, a step at a time through the brain, so Esc twice, the
safety gate and every confirmation work as for any request. When a step fails, the question pill
asks whether to go on with the next step (no answer is a no).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from .brain import workflows as WF
from .core.text import N_, fmt, fmt_n

if TYPE_CHECKING:
    from .controller import Controller

log = logging.getLogger("voxling.workflows")

LAST_JOB_S = 30 * 60  # "save that" means a job that finished within this long


def display_name(name: str) -> str:
    """A name as it is kept: the user's words, starting with a capital where the script has one."""
    name = " ".join(str(name or "").split())
    return name[:1].upper() + name[1:] if name[:1].islower() else name


class WorkflowControl:
    def __init__(self, controller: "Controller", store: WF.WorkflowStore | None = None) -> None:
        self.c = controller
        self.store = store or WF.WorkflowStore()
        self._last: tuple[str, float] | None = None  # (request, when) of the last job that finished well

    # ------------------------------------------------------------------ what just finished

    def note_finished(self, request: str, outcome: Any) -> None:
        """A typed or spoken request ended. Only one that was done can be saved with "save that"."""
        state = getattr(outcome, "state", "")
        if state == "done" and (request or "").strip():
            self._last = (request.strip(), time.time())
        elif state not in ("waiting",):
            self._last = None

    def _last_request(self) -> str | None:
        if self._last is None or time.time() - self._last[1] > LAST_JOB_S:
            return None
        return self._last[0]

    # ------------------------------------------------------------------ typed requests

    async def handle_typed(self, text: str, gen: int | None = None) -> bool:
        """True when ``text`` was about a workflow (and was handled here)."""
        save = WF.match_save(text)
        if save is not None:
            if save.steps is None and self._last_request() is None:
                return False  # nothing finished to save: maybe a request for the planner after all
            await self._save(save)
            return True
        workflows = await asyncio.to_thread(self.store.all)
        run = WF.match_run(text, workflows)
        if run is None:
            return False
        await self.start(run.workflow, practice=run.practice, values=run.values, gen=gen)
        return True

    def _say(self, level: str, message: str, hint: str = "") -> None:
        self.c.bridge.notice.emit(level, message, hint)

    async def _save(self, save: WF.SaveRequest) -> None:
        from .brain.memory import practicing

        name = display_name(save.name)
        try:
            if save.steps is None:
                request = self._last_request() or ""
                steps = await asyncio.to_thread(self._steps_of_last, request)
                source = "job"
            else:
                steps = WF.steps_from_text(save.steps)
                source = "description"
            wf = WF.make_workflow(name, steps, source=source)
            if practicing(self.c.settings):
                self._say("info", fmt("Practice: nothing is saved, so \"{name}\" was not kept as a workflow.",  # tr: notice in Practice mode after asking to save a workflow
                                      name=wf.name),
                          N_("Switch to another mode and ask again to keep it."))
                return
            wf = await asyncio.to_thread(self.store.add, wf)
        except WF.WorkflowError as exc:
            self._say("warn", str(exc), N_("You can make and change workflows in Settings > Workflows."))
            return
        self._last = None
        log.info("saved a workflow (%d steps, from %s)", len(wf.steps), source)
        self.c.bridge.workflowsChanged.emit()
        self._say("info", fmt_n("Saved \"{name}\" as a workflow with {n} step.",  # tr: notice after a workflow was saved
                                   "Saved \"{name}\" as a workflow with {n} steps.", len(wf.steps), name=wf.name),
                  fmt("Say \"run {name}\" to run it again.", name=wf.name))  # tr: hint: how to run a saved workflow by voice

    def _steps_of_last(self, request: str) -> list[WF.Step]:
        """The finished job's steps: its run-history rows when history is kept, else its request."""
        rows: list[dict] = []
        if getattr(self.c.settings, "history_enabled", True):
            try:
                from .brain.history import list_runs, read_run

                for run in list_runs(limit=5):
                    if run.title.strip() == request and run.state == "done":
                        rows = read_run(run.path)
                        break
            except Exception:
                log.exception("could not read the finished job's history")
        steps = WF.steps_from_run(rows, request) if rows else []
        return steps or WF.steps_from_text([request])

    # ------------------------------------------------------------------ running

    def on_run_requested(self, wid: str, practice: bool) -> None:
        """Run (or rehearse) a workflow from Settings > Workflows. Called on the UI thread."""
        def go() -> None:
            asyncio.ensure_future(self._start_by_id(wid, practice))
        self.c.loop.call_soon_threadsafe(go)

    async def _start_by_id(self, wid: str, practice: bool) -> None:
        wf = await asyncio.to_thread(self.store.get, wid)
        if wf is None:
            self._say("warn", N_("That workflow is not there any more."))
            return
        if self.c.live_running():
            # A conversation is open: its model runs the workflow, so it can talk about how it goes.
            word = "practice" if practice else "run"
            self.c.live.send_text(f"{word} the workflow \"{wf.name}\"")
            return
        await self.start(wf, practice=practice)

    async def start(self, wf: WF.Workflow, *, practice: bool = False, values: dict | None = None,
                    gen: int | None = None, start_at: int = 1) -> None:
        c = self.c
        if c.brain is None:
            self._say("error", N_("Voxling could not start its screen and window access."),
                      N_("Restart Voxling. The log file has details."))
            return
        from .controller import OFFLINE_VENDORS

        if c.settings.vendor() not in OFFLINE_VENDORS and not c.settings.disclosure_accepted:
            self._say("warn", N_("Before Voxling can look at your screen, it needs you to accept what it sends to the AI service."),
                      N_("Finish setup to continue."))
            c.bridge.showOnboardingRequested.emit()
            return
        if self._paid(wf) and c._spending_blocked():
            return  # the day or month limit is used up: nothing paid starts (the notice says so)
        missing = WF.missing_values(wf, values)
        if missing:
            var = missing[0]
            self._say("warn", fmt("\"{name}\" needs a value for {variable} first.",  # tr: a workflow cannot run yet; {variable} is a value it uses, such as {file}
                                  name=wf.name, variable="{" + var + "}"),
                      fmt("Type \"run {name} with {variable} …\", or fill it in in Settings > Workflows.",  # tr: hint; keep {variable}
                          name=wf.name, variable=var))
            return
        mode = "dry-run" if practice else c.settings.mode
        self._last = None
        await c._start_task(wf.name, mode, None, gen=gen,
                            job=lambda m: self._run(wf, m, values or {}, start_at))

    def _paid(self, wf: WF.Workflow) -> bool:
        """A workflow whose requests go to a paid model (skill calls alone cost nothing)."""
        return any(s.kind == "request" for s in wf.steps) and self.c._paid()

    def _on_spending(self, watch: Any, hit: list) -> None:
        """80% of a limit: say so. The limit: say so, stop the step in flight, and end the workflow."""
        from .core import spending

        while (status := watch.take()) is not None:
            message, hint = spending.words(status, ending=status.level == "over")
            self._say("info", message, hint)
            if status.level == "over":
                hit.append(status)
                if self.c.brain is not None:
                    self.c.brain.stop()
                return

    async def _ask_continue(self, n: int, step: str, why: str) -> bool:
        return await self.c._confirm({
            "kind": "workflow",
            "title": fmt("Step {n} did not work: {step}", n=n, step=step[:80]),  # tr: question pill after a workflow step failed
            "detail": fmt("{why} Go on with the next step?", why=(why or "").strip()[:200]),  # tr: question pill after a workflow step failed; {why} is the reason
        })

    async def _run(self, wf: WF.Workflow, mode: str, values: dict, start_at: int) -> None:
        c = self.c
        c.bridge.busyChanged.emit(True)
        out = None
        hit: list = []  # the spending limit reached while it ran
        watch = None
        if self._paid(wf):
            from .core import spending

            loop = asyncio.get_running_loop()
            box: list = []

            def heard() -> None:  # any thread: act on the brain's loop
                if box:
                    loop.call_soon_threadsafe(self._on_spending, box[0], hit)

            watch = spending.Watch(c.settings, conversation=False, notify=heard)
            box.append(watch)

        def stop_why() -> Any:
            return N_("your spending limit was reached") if hit else False  # tr: why a workflow stopped

        try:
            run = WF.WorkflowRun(wf, brain=c.brain, events=c.events, settings=c.settings, mode=mode,
                                 values=values, start_at=start_at, ask_continue=self._ask_continue,
                                 should_stop=stop_why)
            out = await run.run()
            log.info("workflow ended: %s (%d steps)", out.state, len(wf.steps))
        finally:
            if watch is not None:
                watch.close()
            c.bridge.busyChanged.emit(False)
            c.bridge.historyChanged.emit()
        if out is not None and out.state != WF.END_DONE and out.summary:
            self._say("warn" if out.state != WF.END_INTERRUPTED else "info", out.summary)
        c._idle_later(2.5 if out is not None and out.state == WF.END_DONE else 5.0)
