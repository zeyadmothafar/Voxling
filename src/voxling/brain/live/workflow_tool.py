"""The live model's ``workflow`` tool: list, run, rehearse and save the user's workflows (``brain.workflows``).

A run is a job beside the conversation, like ``task``: it uses the same job slot, so "is it still
running" and "stop" work for it too, and Esc twice ends it. Each step goes through the brain as a new
request, so the safety gate and every confirmation still apply. When a step fails, the model gets a
note saying which step and why, and may run the rest (``from_step``) after the user says so.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ...core.text import N_, fmt
from .. import workflows as WF
from .base import ToolSpec

log = logging.getLogger("voxling.brain.live.workflows")

WORKFLOW_TOOL = "workflow"
ASKED_WITHIN_S = 180.0  # a run needs a line from the user this recent: never unattended
MAX_LISTED = 30

INSTRUCTION = (
    "\nWorkflows: the user can keep something you did as a named workflow and run it again by name, with the "
    "workflow tool. When they ask to run, start or practice a workflow by name (in any language), call workflow "
    "with op run or practice instead of doing the steps yourself, and report how it went only from the [Voxling] note "
    "that comes when it ends. When they ask to save what you just did, call workflow with op save, a short name and "
    "steps: the requests that made up the job, in order, each a short sentence in the user's words, or a skill call "
    "written do skill.name {json}. Never put passwords, keys or anything read from the screen in a step. After a job "
    "of three or more steps that worked, your one closing offer may be to save it as a workflow (\"Want me to save "
    "that as a workflow, so you can run it again by name?\"): at most once in a conversation, and never again after "
    "they say no. Workflows only run when the user asks; never on a schedule.\n"
)


def workflow_spec() -> ToolSpec:
    return ToolSpec(
        WORKFLOW_TOOL,
        "The user's saved workflows: named lists of steps Voxling runs again on request. op list: their names, steps "
        "and the values they need. op run (name; values: JSON object text such as {\"file\": \"budget.xlsx\"} for "
        "values a workflow needs; from_step: to go on after a step failed, once the user says so) runs it step by "
        "step in the background; risky steps still ask the user; a [Voxling] note comes when it ends. op practice "
        "rehearses it without changing anything. op save (name, steps) keeps what was just done, only when the user "
        "asks or agrees. Run a workflow only when the user asks for it.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list", "run", "practice", "save"]},
                "name": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "string"}},
                "values": {"type": "string", "description": 'JSON object text, e.g. {"file": "budget.xlsx"}'},
                "from_step": {"type": "integer"},
            },
            "required": ["op"],
        },
        blocking=False,
    )


class LiveWorkflows:
    """Carries out ``workflow`` calls for ``tools`` (a ``LiveTools``)."""

    def __init__(self, tools: Any, store: WF.WorkflowStore | None = None) -> None:
        self.t = tools
        self.store = store or WF.WorkflowStore()

    # ------------------------------------------------------------------ dispatch

    async def call(self, args: dict) -> dict:
        op = args.get("op")
        if op == "list":
            return await self._list()
        if op in ("run", "practice"):
            return await self._run(args, practice=op == "practice")
        if op == "save":
            return await self._save(args)
        raise ValueError('op must be "list", "run", "practice" or "save".')

    async def _list(self) -> dict:
        items = await asyncio.to_thread(self.store.all)
        if not items:
            return {"workflows": [], "note": "The user has no workflows yet. They can save one by asking you to save "
                                             "what you just did, or in Settings > Workflows."}
        return {"workflows": [
            {"name": w.name, "steps": [s.label()[:160] for s in w.steps],
             **({"needs": WF.missing_values(w)} if WF.missing_values(w) else {})}
            for w in items[:MAX_LISTED]]}

    def _user_asked(self) -> bool:
        line = getattr(self.t, "last_user_line", None)
        return bool(line) and self.t.h.clock() - line[1] <= ASKED_WITHIN_S

    async def _run(self, args: dict, *, practice: bool) -> dict:
        t = self.t
        name = str(args.get("name") or "").strip()[:120]
        items = await asyncio.to_thread(self.store.all)
        wf = WF.find(items, name) if name else None
        if wf is None:
            names = [w.name for w in items[:MAX_LISTED]]
            return {"started": False, "error": f'There is no workflow called "{name}".',
                    "workflows": names or "none yet"}
        try:
            start_at = max(1, int(args.get("from_step") or 1))
        except (TypeError, ValueError):
            start_at = 1
        if start_at > len(wf.steps):
            return {"started": False, "error": f"It has only {len(wf.steps)} steps."}
        if not self._user_asked():
            return {"started": False, "error": "Run a workflow only when the user asks for it."}
        values: dict[str, str] = {}
        raw = args.get("values")
        if raw:
            from ...skills.runner import parse_args_text

            parsed, problem = parse_args_text(raw)
            if parsed is None:
                return {"started": False, "error": f"values: {problem}"}
            values = {str(k): str(v) for k, v in parsed.items() if isinstance(v, (str, int, float))}
        missing = WF.missing_values(wf, values)
        if missing:
            return {"started": False, "needs": missing,
                    "error": "It needs a value for " + ", ".join(missing) + ": ask the user, then run it with values."}
        if t.job_running or t.screen_running:
            return {"started": False, "error": "Another job is still running. Ask for its status or stop it first."}
        await t.drop_pending("moved_on")
        t.h.halted = False  # a new request after Esc twice
        mode = "dry-run" if practice else t.settings.mode
        t.job_text = f"workflow {wf.name}"
        t.job_started = t.h.clock()
        t.job_last = ""
        t.job = asyncio.ensure_future(self._job(wf, mode, values, start_at))
        log.info("live: workflow started (%d steps, practice=%s)", len(wf.steps), mode == "dry-run")
        return {"started": True, "steps": len(wf.steps) - start_at + 1, "practice": mode == "dry-run",
                "note": "Say in a few words that you're starting it. Report how it went only from the [Voxling] note "
                        "that comes when it ends."}

    async def _job(self, wf: WF.Workflow, mode: str, values: dict, start_at: int) -> None:
        t = self.t
        d = t.h.deps
        run = WF.WorkflowRun(wf, brain=d.brain, events=d.events, settings=t.settings, mode=mode, values=values,
                             start_at=start_at, drafts=t.skills.drafts,
                             should_stop=lambda: bool(getattr(t.h, "halted", False)))
        try:
            out = await run.run()
        except asyncio.CancelledError:
            try:
                d.brain.stop()
            except Exception:
                pass
            t.job_last = "The workflow was stopped."
            t._ended("interrupted")
            raise
        except Exception as exc:
            log.warning("workflow job crashed: %s", type(exc).__name__)
            t.job_last = "The workflow failed because of a problem inside Voxling."
            t._ended("failed")
            t.h.note("[Voxling] The workflow failed because of a problem inside Voxling.")
            return
        t._ended(out.state)
        total = len(wf.steps)
        if out.state == WF.END_DONE:
            note = (f'[Voxling] Practice: the workflow "{wf.name}" was rehearsed, {total} steps; nothing was changed.'
                    if out.practice else f'[Voxling] The workflow "{wf.name}" finished: all its steps worked.')
        elif out.state == WF.END_INTERRUPTED:
            note = f'[Voxling] The workflow "{wf.name}" was stopped.'
            # Every step has a report (those before from_step "skipped"): the first not finished is where to go on.
            first = next((k + 1 for k, st in enumerate(out.steps) if k + 1 >= start_at and st.state != "ok"), 0)
            if first:
                ran = first - start_at
                note += (f" {ran} of {total - start_at + 1} step{'s' if total - start_at else ''} of this run finished "
                         f"before the stop. To continue, call workflow with op run, name \"{wf.name}\" and from_step "
                         f"{first}: never from the start, since what finished stays done.")
        else:
            k = out.failed_step or 0
            step = out.steps[k - 1].text[:120] if 0 < k <= len(out.steps) else ""
            note = (f'[Voxling] The workflow "{wf.name}" stopped at step {k} of {total} ({step}): '
                    f'{(out.reason or "it did not work").strip()} Tell the user which step and why, plainly; never say '
                    "it is done.")
            if k < total:
                note += (f' Ask whether to go on with step {k + 1}; only if they say yes, call workflow with op run, '
                         f'name "{wf.name}" and from_step {k + 1}.')
        t.job_last = note.removeprefix("[Voxling] ")
        t.h.note(note)

    async def _save(self, args: dict) -> dict:
        from ...workflow_control import display_name
        from ..memory import practicing

        t = self.t
        if not self._user_asked():
            return {"ok": False, "error": "Save a workflow only when the user asks for it or agrees to it."}
        steps = args.get("steps")
        if isinstance(steps, str):
            steps = [s for s in steps.splitlines() if s.strip()]
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps: the requests that made up the job, in order, each a short sentence; "
                                         "or do skill.name {json} lines."}
        try:
            wf = WF.make_workflow(display_name(str(args.get("name") or "")),
                                  WF.steps_from_text([str(s) for s in steps[:WF.MAX_STEPS]]), source="live")
        except WF.WorkflowError as exc:
            return {"ok": False, "error": str(exc)}
        if practicing(t.settings):
            return {"ok": False, "practice": True,
                    "error": "Practice: nothing is saved, so this workflow was not kept. Tell the user it would be "
                             "saved outside Practice."}
        try:
            wf = await asyncio.to_thread(self.store.add, wf)
        except WF.WorkflowError as exc:
            return {"ok": False, "error": str(exc)}
        log.info("live: saved a workflow (%d steps)", len(wf.steps))
        events = t.h.deps.events
        changed = getattr(events, "workflows_changed", None)
        if callable(changed):
            changed()
        events.notice("info", fmt('Saved "{name}" as a workflow.', name=wf.name),  # tr: notice after a workflow was saved in a conversation
                      N_("You can change it in Settings > Workflows."))
        return {"ok": True, "saved": wf.name, "steps": len(wf.steps),
                "note": f'Tell the user they can say "run {wf.name}" any time.'}
