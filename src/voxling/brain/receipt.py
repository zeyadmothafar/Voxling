"""The receipt of a job: what Voxling changed, what it did not do, and where to find the result.

Every skill call the ``SkillRunner`` makes during a job, and every mouse or keyboard step that went through,
lands in the job's ``JobLedger`` (``CURRENT`` names it for the code running the job). At the end of the job
(typed, or a request in a Live conversation) the ledger becomes a receipt: a plain dict the panel shows under
the last message and the History window shows with the run.

    {"id", "practice",
     "changed": [{"text", "checked", "undo", "count", "unasked", "standing", "left_open", "still_running"}],
     "allowed": [{"text", "standing", "count"}] (only when there is one),
     "not_done": [{"text", "why", "still_running", "standing"}],
     "would": [{"text"}], "where": [str], "undo": "ready" | "none", "summary": str, "undo_run": True (an undo)}

* ``changed``: each change in plain words (the skill's own sentence, or the step's text), ``checked`` when a
  read-back or a check of the screen confirmed it (``brain.evidence``), ``undo`` when "Undo that" can put it
  back (``voxling.brain.undo``), ``unasked`` when it was done without its usual question because Allow
  everything was on (``core.allow_all``), ``standing`` when it ran without its question on a permission of the
  user's own (``core.standing``): "always" for a kind they allowed for good, "request" for a yes they gave earlier
  in the same request. Sent messages, typed text, web actions and commands cannot be undone.
* ``allowed``: steps that changed nothing and ran on such a permission (a video summary): the receipt says that
  they ran without a question, too.
  ``left_open`` / ``still_running`` (only when above 0): programs a command started that still run after it,
  left open on purpose (a window the user can see) or not ended after a timeout or a stop (``skills.command``).
* ``not_done``: what failed, or what safety, a permission or the user refused, with the reason.
* ``would``: Practice only. In Practice nothing changes, so ``changed`` stays empty.
* ``where``: files, folders and documents the job made or changed.

The receipt holds no undo data: the history never keeps paths of copies, window handles or snapshots.
"""
from __future__ import annotations

import contextvars
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.text import N_
from .evidence import skill_changes

log = logging.getLogger("voxling.receipt")

# The ledger of the job the running code belongs to (tasks started inside a job inherit it).
CURRENT: contextvars.ContextVar["JobLedger | None"] = contextvars.ContextVar("voxling_job_ledger", default=None)

CHANGED, PRACTICE_STATUS = "done", "practice"
REFUSED_STATUSES = frozenset({"denied", "declined", "off", "refused"})
FAILED_STATUSES = frozenset({"failed", "timeout"})
CANNOT_UNDO = N_("This can't be undone.")  # tr: in a receipt: a change Voxling has no way to reverse
NOT_TRIED = N_("Not tried, because an earlier step did not work.")  # tr: in a receipt: why an undo step did not run
MAX_ITEMS = 40  # items of each kind kept in one receipt
MAX_WHERE = 4


@dataclass
class Entry:
    """One step of a job, as the receipt needs it."""

    skill: str  # "" for a mouse or keyboard step
    what: str  # the step in plain English (the skill's describe(), or the step's text)
    status: str  # the runner's status (done, practice, failed, denied, ...); "done" for a screen step that ran
    changes: bool  # a change, not a read
    verified: bool | None = None  # it read itself back
    why: str = ""  # the error for the user, when it did not happen
    where: list[str] = field(default_factory=list)
    undo: list[dict[str, Any]] | None = None
    at: float = field(default_factory=time.time)
    unasked: bool = False  # done without its usual question because Allow everything was on
    # Done without its question on the user's own permission (``core.standing``): "always" (a kind they allowed for
    # good) or "request" (a yes they gave earlier in this request); "" when it was asked, or needed no question.
    standing: str = ""
    # Programs a command started that still run after it (``skills.command``): left open on purpose (a window
    # the user can see, or a program it was asked to start), or ones Voxling could not end after a timeout or
    # a stop. Both end when Voxling quits.
    left_open: int = 0
    still_running: int = 0


def _where(skill: str, data: Any) -> list[str]:
    """Files, folders and documents a skill's result names."""
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for key in ("path", "folder", "to_folder"):
        value = data.get(key)
        if isinstance(value, str) and value:
            out.append(value)
            break
    paths = data.get("paths")
    if not out and isinstance(paths, list) and paths and isinstance(paths[0], str):
        out.append(str(Path(paths[0]).parent) if len(paths) > 1 else paths[0])
    for key, app in (("workbook", "Excel"), ("document", "Word"), ("presentation", "PowerPoint")):
        value = data.get(key)
        if isinstance(value, str) and value and not out:
            out.append(f"{app}: {value}")
    return out


def _running(skill: str, data: Any) -> dict[str, int]:
    """Programs ``command.run`` left running (only that skill says so: never a connected app's data)."""
    if skill != "command.run" or not isinstance(data, dict):
        return {}
    out = {}
    for key in ("left_open", "still_running"):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 10_000:
            out[key] = value
    return out


class JobLedger:
    """What one job did, step by step. ``parent``: the Live request a delegated job works for, which gets
    every entry too."""

    def __init__(self, parent: "JobLedger | None" = None, *, undoing: bool = False) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.parent = parent
        self.undoing = undoing  # this job is "Undo that": what it changes is not undone again
        self.entries: list[Entry] = []
        self.started = time.time()
        self.questions: dict[str, int] = {}  # the questions this job asked the user, by permission kind
        self._questions_logged: tuple | None = None

    def question(self, kind: str) -> None:
        """The job asked the user a question of this kind (``core.standing``)."""
        self.questions[str(kind)] = self.questions.get(str(kind), 0) + 1
        if self.parent is not None:
            self.parent.question(kind)

    def add(self, entry: Entry) -> None:
        if len(self.entries) < 400:
            self.entries.append(entry)
        if self.parent is not None:
            self.parent.add(entry)

    def skill(self, name: str, what: str, out: dict[str, Any], undo: list[dict[str, Any]] | None,
              read_only: bool = False, unasked: bool = False, standing: tuple[str, str] | None = None) -> None:
        """A skill call the runner finished (``out`` is its result). ``standing``: it ran without its question, on
        ("always" | "request", the permission kind)."""
        status = str(out.get("status") or "failed")
        if status == "cancelled":
            return
        changes = skill_changes(name) and not read_only
        verified = out.get("verified") if isinstance(out.get("verified"), bool) else None
        why = str(out.get("error") or "") if not out.get("ok") else ""
        keep = undo if status == CHANGED and not self.undoing else None
        self.add(Entry(name, " ".join(str(what or name).split())[:200], status, changes, verified, why,
                       _where(name, out.get("data")) if status == CHANGED else [], keep,
                       unasked=bool(unasked and status == CHANGED),
                       # Kept whatever came of the step: one that failed or timed out may still be billed.
                       standing=str(standing[0]) if standing and standing[0] in ("always", "request") else "",
                       **_running(name, out.get("data"))))

    def screen(self, what: str, ok: bool = True, why: str = "", *, unasked: bool = False) -> None:
        """A mouse or keyboard step on the screen (it can't be undone). ``unasked``: it went through without
        its usual question because Allow everything was on."""
        self.add(Entry("", " ".join(str(what or "").split())[:200], CHANGED if ok else "failed", True, None, why,
                       unasked=bool(unasked and ok)))

    def not_done(self, what: str, why: str, *, refused: bool = False) -> None:
        """A step that did not happen; ``refused``: safety, the user's limits (Settings > Apps, the one shared
        window) or the user said no."""
        self.add(Entry("", " ".join(str(what or "").split())[:200], "denied" if refused else "failed", True, None,
                       why))

    @property
    def changed(self) -> bool:
        """It changed something for real."""
        return any(e.changes and e.status == CHANGED for e in self.entries)

    @property
    def empty(self) -> bool:
        return not any(e.changes or e.status != CHANGED for e in self.entries)

    def receipt(self, *, practice: bool = False, confirmed: bool = False) -> dict[str, Any]:
        """The receipt (module docstring). ``confirmed``: a check confirmed every change of the job."""
        out = build_receipt(self.entries, receipt_id=self.id, practice=practice, confirmed=confirmed)
        self._log_questions()
        if self.undoing:
            out["undo_run"] = True  # "What was put back"; its rows are not marked "can't be undone"
        return out


    def _log_questions(self) -> None:
        """How many questions this request asked, and how many steps ran without one on the user's own permission.
        Counts only, once per change: never a step's words."""
        asked = sum(self.questions.values())
        always = sum(1 for e in self.entries if e.standing == "always")
        again = sum(1 for e in self.entries if e.standing == "request")
        now = (asked, always, again)
        if now == self._questions_logged or not any(now):
            return
        self._questions_logged = now
        kinds = ", ".join(f"{k} {n}" for k, n in sorted(self.questions.items()))
        log.info("request %s: %d question(s) asked%s; %d step(s) ran without one on a standing permission, %d on a "
                 "yes given earlier in the request", self.id, asked, f" ({kinds})" if kinds else "", always, again)


def _merge(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same step done several times in a row ("Turn the volume up") is one line with a count."""
    out: list[dict[str, Any]] = []
    for item in items:
        if out and {k: v for k, v in out[-1].items() if k != "count"} == {k: v for k, v in item.items()
                                                                           if k != "count"}:
            out[-1]["count"] = out[-1].get("count", 1) + 1
        else:
            out.append(dict(item))
    return out[:MAX_ITEMS]


def _add_running(item: dict[str, Any], e: Entry) -> None:
    if e.left_open:
        item["left_open"] = e.left_open  # "Left open: n programs it started (they close when Voxling quits)"
    if e.still_running:
        item["still_running"] = e.still_running  # "n programs it started are still running"


def build_receipt(entries: list[Entry], *, receipt_id: str = "", practice: bool = False,
                  confirmed: bool = False) -> dict[str, Any]:
    changed: list[dict[str, Any]] = []
    not_done: list[dict[str, Any]] = []
    would: list[dict[str, Any]] = []
    allowed: list[dict[str, Any]] = []
    where: list[str] = []
    for i, e in enumerate(entries):
        if e.status == PRACTICE_STATUS or (practice and e.status == CHANGED):
            if e.changes:
                would.append({"text": e.what})
            continue
        if e.status == CHANGED:
            if not e.changes:
                if e.standing:  # a read, so nothing changed: it still ran without its question, and that is said
                    allowed.append({"text": e.what, "standing": e.standing})
                continue
            item = {"text": e.what, "checked": bool(e.verified is True or confirmed), "undo": bool(e.undo)}
            if e.unasked:
                item["unasked"] = True  # "Done without asking (Allow everything)"
            if e.standing:
                item["standing"] = e.standing  # "Done without asking: you allowed this for good"
            _add_running(item, e)
            changed.append(item)
            for w in e.where:
                if w not in where:
                    where.append(w)
            continue
        if e.status in REFUSED_STATUSES or e.status in FAILED_STATUSES:
            # A step that failed and then worked on a later try is not "not done".
            if any(later.status == CHANGED and (later.skill == e.skill if e.skill else later.what == e.what)
                   for later in entries[i + 1:]):
                continue
            item = {"text": e.what, "why": e.why, "refused": e.status in REFUSED_STATUSES}
            if e.standing:
                item["standing"] = e.standing  # it was started without its question, and that is said here too
            _add_running(item, e)
            not_done.append(item)
    if practice:
        changed = []
    changed, would = _merge(changed), _merge(would)
    not_done = not_done[:MAX_ITEMS]
    receipt = {
        "id": receipt_id or uuid.uuid4().hex[:10],
        "practice": bool(practice or (would and not changed)),
        "changed": changed,
        "not_done": not_done,
        "would": would,
        "where": where[:MAX_WHERE],
        "undo": "ready" if any(c.get("undo") for c in changed) else "none",
    }
    if allowed and not practice:
        receipt["allowed"] = _merge(allowed)
    receipt["summary"] = spoken_summary(receipt)
    return receipt


def has_content(receipt: dict[str, Any] | None) -> bool:
    return bool(isinstance(receipt, dict) and (receipt.get("changed") or receipt.get("not_done")
                                               or receipt.get("would") or receipt.get("allowed")))


def spoken_summary(receipt: dict[str, Any]) -> str:
    """At most one short English sentence about a receipt, for the model (Live speaks at most this much)."""
    changed = sum(int(c.get("count", 1)) for c in receipt.get("changed", []))
    would = len(receipt.get("would", []))
    missing = len(receipt.get("not_done", []))
    if receipt.get("practice"):
        return f"Practice: nothing changed; it would have done {would} thing{'s' if would != 1 else ''}."
    if not changed and not missing:
        return "Nothing was changed."
    parts = []
    if changed:
        checked = sum(int(c.get("count", 1)) for c in receipt.get("changed", []) if c.get("checked"))
        parts.append(f"{changed} change{'s' if changed != 1 else ''} ({checked} checked)")
    if missing:
        parts.append(f"{missing} not done")
    undo = " Some of it can be undone." if receipt.get("undo") == "ready" else ""
    return ", ".join(parts).capitalize() + "." + undo
