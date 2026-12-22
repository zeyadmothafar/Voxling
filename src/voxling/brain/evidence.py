"""The completion contract: Voxling says a job is done only when something checked that it is.

A job that changed nothing (a question answered, a file read) needs no proof. A job that changed something
ends as ``done`` only with evidence, which is one of:

* a skill result that read the change back afterwards: ``verified: true`` and ``seen`` (what it saw), as
  ``SkillResult`` reports it (``voxling.skills.base``);
* a check of the screen (its controls, its text, a picture) that confirms the user's request: the typed
  loop's done check, the Live ``check`` tool or the check Live runs itself after an unproven "done";
* the screen worker's own final check (it ends ``done`` only after one).

Without evidence Voxling says what it did and that it could not confirm it, and the run ends ``unconfirmed``
(or ``gave_up`` when a check found the request not done and no tries were left), never ``done``.

Evidence is judged per change: a mouse or keyboard step, or a skill that changes something and did not read
it back, leaves the job unproven until a later check confirms it.
"""
from __future__ import annotations

from typing import Any

from ..core.text import N_

# The orb's label and the History window's word for how a job that changed something ended.
CHECKED_LABEL = N_("Done ✓ (checked)")  # tr: beside the orb and in History: the job is done and Voxling checked it
UNCONFIRMED_LABEL = N_("Finished, not confirmed")  # tr: beside the orb and in History: Voxling did the steps but could not check that they worked

# Skills that only read, list or describe: they change nothing, so they need no read-back. Every other
# built-in skill changes something (a file, a document, a setting, a window, what plays) and must read it back
# to count as evidence. ``web.video_time`` changes nothing itself: it returns the act lines that seek, and
# those are mouse and keyboard steps a check confirms.
READ_ONLY_SKILLS = frozenset({
    "apps.front", "apps.list",
    "clipboard.read",
    "files.find", "files.list", "files.properties", "files.read",
    "media.now_playing",
    "office.calendar_check", "office.excel_list", "office.excel_read", "office.ppt_read", "office.word_read",
    "system.battery", "system.brightness_get", "system.datetime", "system.displays", "system.info",
    "system.network", "system.power_plans", "system.storage", "system.theme_get", "system.volume_get",
    "system.wifi_networks", "system.wifi_status",
    "web.mail_read", "web.read", "web.video_summary", "web.video_time",
})


def skill_changes(name: str) -> bool:
    """Does a successful call of skill ``name`` change something that needs reading back?"""
    return bool(name) and name not in READ_ONLY_SKILLS


def skill_verdict(out: dict[str, Any] | None) -> bool | None:
    """What a skill call's result (``SkillRunner.call``) proves about its change.

    True: it changed something and read it back. False: it changed something (it says so) and did not read
    it back; or it said it worked but its read-back did not see the change, or it ran out of time (it may
    still finish): the request's change is then unproven until a check confirms it. None: it changed
    nothing (a read, a refusal, a failure, a Practice rehearsal), so it needs no proof."""
    if not isinstance(out, dict):
        return None
    if out.get("verified") is False or out.get("status") == "timeout":
        return False
    if not out.get("ok") or out.get("status") not in (None, "done"):
        return None
    if out.get("verified") is True:
        return True
    data = out.get("data")
    if isinstance(data, dict) and "unconfirmed" in data:
        return False  # the runner marks a change that was not read back (skills.runner._held_to_contract)
    return None


class Proof:
    """The evidence of one job, step by step: changes left unproven, and whether anything was proven.

    ``change(verified)`` records a change (``verified``: it read itself back); ``confirmed()`` records a
    check that saw the user's request done, which proves every change before it."""

    def __init__(self) -> None:
        self.open = 0  # changes since the last confirming check that did not read themselves back
        self.proven = 0  # changes read back, plus checks that confirmed the request

    def change(self, verified: bool) -> None:
        if verified:
            self.proven += 1
        else:
            self.open += 1

    def confirmed(self) -> None:
        self.open = 0
        self.proven += 1

    @property
    def changed(self) -> bool:
        return bool(self.open or self.proven)

    @property
    def complete(self) -> bool:
        """Every change has evidence (vacuously true when nothing changed)."""
        return self.open == 0

    @property
    def checked(self) -> bool:
        """Something changed and every change has evidence: "Done ✓ (checked)"."""
        return self.changed and self.complete


def end_state(proof: Proof) -> str:
    """How a job the model called finished ends in the history (``history.END_STATES``)."""
    return "done" if proof.complete else "unconfirmed"
