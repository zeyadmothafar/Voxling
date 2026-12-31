"""Runs one background skill call for either path (the live tool ``skill`` and
the planner's ``do`` line), with the same checks every time.

    call(name, args, mode=..., confirm=...)
      arguments with a certain slip (``file_path`` for ``path``, "5" for 5, "pdf" for ["pdf"], ["x"] for "x")
        -> fixed first, before every check below, with ``args_note`` in the result saying what was read how
      unknown skill / skills turned off / arguments that do not fit ``params``  -> refused, plain error
        (an unknown field is named with the skill's real ones, never dropped)
      mode "guide"    -> refused: the model explains how the user can do it instead
      mode "dry-run"  -> ``describe(args)``, nothing runs (and what it would ask or refuse)
      otherwise ``risk(args, ctx)``:
        deny     -> refused with the reason
        confirm  -> ``await confirm(request)``; runs only on a yes
        safe     -> runs
      run with a timeout (60 s, Office 120 s); every exception becomes a failed result

``confirm`` is the caller's way to ask the user: the live path's spoken-or-click
confirmation, the typed path's pill. The request has the executor's shape:
``{"kind": risk kind, "title": describe(args), "detail": reason, "x": None,
"y": None, "skill": name}``. The setting ``confirmations`` off skips the
question only for the kinds "files" and "system", and not even those when the call
is in a protected area (``allow_all.skill_category``); deleting, sending, commands,
installing, network and privacy always ask. Allow everything (``core.allow_all``)
skips every question except the protected ones (``allow_all.skill_category``:
money, credentials, personal data or files leaving the PC, security, unclear),
which ask whatever ``confirmations`` says; a call done without its question is
marked so in the job's receipt. Settings > Apps "Ask first" always asks.

Standing permissions (``core.standing``): a question of a kind that is not sensitive
(making images, summarizing a video) carries an offer, and the user may answer
"always" to it, on the card or in their own words. From then on that kind runs
without its question, within its bound, and the receipt says so. One request asks
at most once per such kind: a yes covers what the same request still needs of it.
A sensitive kind never carries the offer and never runs on one.

One INFO line per call: the skill, its risk level, how long, ok or why not (for invalid arguments, the
field's name and the kind of problem), and any fixed slips by field name. Never an argument's value or the result.
"""
from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import hashlib
import json
import logging
import math
import re
import time
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core import addresses, features, save_place, standing
from ..core.text import N_, fmt, join, marked
from . import chart_wishes, deck_wishes, one_each
from .base import GROUPS, REGISTRY, Risk, Skill, SkillContext, SkillResult, load_all
from .counted import (EACH, NUMBER_WORDS, ONE, OPEN, Spread, items_asked, names_one_file, one_or_each, rest_of_sentence,
                      spread)

log = logging.getLogger("voxling.skills.runner")

DEFAULT_TIMEOUT_S = 60.0
GROUP_TIMEOUT_S: dict[str, float] = {"office": 120.0, "images": 180.0}
# Kinds whose question the setting "Ask before risky actions" may skip. Everything else always asks.
SKIPPABLE_KINDS = frozenset({"files", "system"})
ALWAYS_ASK_KINDS = frozenset({"delete", "send", "command", "install", "network", "privacy", "power", "quit"})
# The kind of the question asked when a skill's own risk check failed: one the app asks in its own voice
# (``app_voice.GUARDED``), so that a spoken yes counts only after the app itself said what it asks about.
UNSURE_KIND = "privacy"
CATALOGUE_BUDGET_ALL = 8_062  # bytes of skill catalogue in a prompt (room for web.scroll, web.press and web.type, web.pick, images.generate's for_deck, office.calendar_check, office.word_rewrite, office.calendar_event, office.excel_chart's series and separate, office.do, office.excel_total_row, the three whole-job skills, files.find's count, web.mail_read, office.excel_charts_arrange and its layout, apps.install, voxling.settings, connections.setup, all of web.open's arguments, web.read, office.word_many, web.links and web.articles_to_docs, and the summary and language of office.excel_to_word and web.mail_with_files: the others stay as they were)
# Of them, the lines of web.press and web.type, which are skills only while they are switched on (``core.features``).
PRESS_AND_TYPE_LINES = 120
CATALOGUE_BUDGET = CATALOGUE_BUDGET_ALL - (0 if features.WEB_PRESS_AND_TYPE else PRESS_AND_TYPE_LINES)
CHART_WAIT_S = 60.0  # longest wait for a chart the same request is still making (a call sent twice in parallel)
MAX_ARGS_TEXT = 20_000  # characters of arguments given as JSON text
SEVERAL_IN_ONE = N_("This would put several of them in one document, and you asked for one each.")  # tr: why a step did not work

Confirm = Callable[[dict], Awaitable[bool]]
# The calls ``call`` is running skipped their question (Allow everything): its receipt says so.
_UNASKED: contextvars.ContextVar[list | None] = contextvars.ContextVar("voxling_skill_unasked", default=None)
# What standing permissions did for the call ``call`` is running (``core.standing``): ``ran`` ("always" or "request",
# with the kind) when it ran without its question, ``tell`` (the one sentence the user is owed after they said always).
_STANDING: contextvars.ContextVar[dict | None] = contextvars.ContextVar("voxling_skill_standing", default=None)
# What ``_call`` did to the arguments of the call ``call`` is running: ``fixes``, ``problems`` (a refused
# field and the kind of problem) and ``args`` (the fixed arguments, when there were fixes).
_ARGS_INFO: contextvars.ContextVar[dict | None] = contextvars.ContextVar("voxling_skill_args_info", default=None)

# While a call runs: how a whole-job skill (``skills.chains``) runs each of its steps, through this same runner with
# the same mode and the same way to ask the user, so every step gets every check a single call gets.
STEP: contextvars.ContextVar[Callable[[str, Any], Awaitable[dict]] | None] = contextvars.ContextVar(
    "voxling_skill_step", default=None)
# While office.word_many makes its documents: each office.word_new is a new document, never a change to the one
# this conversation made before (``SkillRunner.same_document``).
NEW_EACH: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_new_each", default=False)
# While a whole-job skill runs its own steps: what it makes was decided with the call itself (``SkillRunner._several_in_one``).
_NESTED: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_nested_step", default=False)
# While a whole-job skill prepares after its call has returned (``chains._prepare``: it finds and reads while the
# user is asked where to save): its steps have no way to ask the user, so one that needs a yes is not done.
QUIET: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_quiet_steps", default=False)
# While a call runs: how its skill asks the user one more thing in the middle of it, where what is asked is only known
# then (``skills.teams_guests``: the question before a Teams event is sent to its guests). True only for a yes. It asks
# under every setting, Allow everything too. None: there is no way to ask, so what needs a yes is not done.
ASK: contextvars.ContextVar[Callable[[str, Any, Any], Awaitable[bool]] | None] = contextvars.ContextVar(
    "voxling_ask_more", default=None)
ASK_MORE_S = 40.0  # such a question waits no longer: the skill's own time goes on while it is open
# While a call runs: where a whole-job skill hands in the task it goes on with after its call has returned to ask
# (``SkillRunner.meanwhile``). The runner holds it, so a stop, the end of the conversation or another request ends it.
MEANWHILE: contextvars.ContextVar[Callable[[Any], None] | None] = contextvars.ContextVar(
    "voxling_meanwhile", default=None)

# The status of a call, for callers (the executor maps it to its error codes) and the model.
DONE, PRACTICE, INVALID, UNKNOWN, OFF, REFUSED, DENIED, DECLINED, TIMEOUT, FAILED = (
    "done", "practice", "invalid", "unknown", "off", "refused", "denied", "declined", "timeout", "failed")
ASKING = save_place.ASKING  # nothing was done: Voxling first asks where to save (``core.save_place``)

OFF_ERROR = N_("Background skills are turned off in Settings > Safety.")  # tr: why a step did not work
GUIDE_ERROR = N_("In “Show me how”, Voxling explains and points; it does not do the job itself.")  # tr: why a step did not work
DECLINED_ERROR = N_("You did not allow this step.")  # tr: why a step did not work
NO_ANSWER_ERROR = N_("Nobody answered in time, so Voxling did not do it.")  # tr: why a step did not work
NO_WAY_TO_ASK = N_("This step needs your yes, and Voxling had no way to ask.")  # tr: why a step did not work
NO_GUEST_CARD = N_("Voxling could not show the guest list to ask you, so nothing was saved.")  # tr: why a calendar step with guests did not work: the card that lists the guests could not be made
INTERNAL_ERROR = N_("That did not work because of a problem inside Voxling.")  # tr: why a step did not work
TIMEOUT_ERROR = N_("That took too long, so Voxling stopped waiting for it.")  # tr: why a step did not work
BAD_ARGS_ERROR = N_("Voxling could not do that as it was asked.")  # tr: why a step did not work
# Under a question that is asked once for several things the request is known to need (``SkillRunner.foresee``).
# What a job is known to need, said in numbers on its first question: the yes covers exactly those, and nothing else.
COVERS = N_("This request needs: {what}. Your yes covers exactly that, and nothing more.")  # tr: under a question; {what} is a list such as "Making images (5), Watching and summarizing videos (1)"
ALLOWANCE_WAIT_S = 4.0  # reading a subscriber's allowance again before a step runs on a standing permission
NOT_CHANGED_ERROR = N_("Voxling checked afterwards, and the change was not there.")  # tr: why a step did not work: the skill said it worked, but reading the result back showed nothing changed
# For the model, with a change that was not read back (``voxling.brain.evidence``).
UNCONFIRMED_HINT = ("Voxling did not read this change back. Before telling the user it is done, confirm it on the "
                    "screen (the check tool, where there is one); if you cannot, say what you did and that you "
                    "could not confirm it.")


# --------------------------------------------------------------------------- argument checking

_TYPE_WORDS = {
    "object": "an object", "string": "text", "integer": "a whole number", "number": "a number",
    "boolean": "true or false", "array": "a list",
}


def _fits_type(kind: str, value: Any) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool) or (
            isinstance(value, float) and value.is_integer())
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    if kind == "null":
        return value is None
    return True  # a type this checker does not know is not held against the call


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else f'"{value}"'
    return text if len(text) <= 40 else text[:39] + "…"


# The kinds of problem the log names for a refused field: the field's name and one of these, never its value.
MISSING, WRONG_TYPE, UNKNOWN_FIELD, NOT_AN_OPTION, OUT_OF_RANGE, BAD_LENGTH, BAD_COUNT, GIVEN_TWICE = (
    "missing", "wrong type", "unknown", "not one of the options", "out of range", "wrong length",
    "wrong number of items", "given twice")
NOT_JSON = "not valid JSON"  # the arguments as a whole

# The slips ``check_args`` fixes when it is given a ``fixes`` list: only those whose meaning is certain.
# Each fix is ``(where, how)``: how is "number", "boolean" (text that parses exactly), "list" (one value
# given for a list) or "single" (a list of one given for one value); ``apply_aliases`` adds "alias:<name>".
_NUMBER_TEXT = re.compile(r"[+-]?(?:0|[1-9]\d{0,14})(?:\.\d{1,15})?")
_SEVERAL = re.compile(r"[,;\n]")  # "pdf, docx" may be one item or two: not wrapped, refused


def _coerce(kinds: list, value: Any, shape_ok: bool) -> tuple[Any, str]:
    """``value`` read as one of ``kinds`` when the slip is certain, with how; else ``(value, "")``."""
    if isinstance(value, str):
        for kind in kinds:
            if kind in ("integer", "number") and _NUMBER_TEXT.fullmatch(value):
                number: int | float = float(value) if "." in value else int(value)
                if kind == "integer" and not float(number).is_integer():
                    continue
                return number, "number"
            if kind == "boolean" and value.lower() in ("true", "false"):
                return value.lower() == "true", "boolean"
    if not shape_ok:
        return value, ""
    if ("array" in kinds and value is not None and not isinstance(value, list)
            and not (isinstance(value, str) and _SEVERAL.search(value))):
        return [value], "list"
    if isinstance(value, list) and len(value) == 1 and "array" not in kinds:
        return value[0], "single"
    return value, ""


def _quoted(keys: list) -> str:
    names = [f'"{str(k)[:30]}"' for k in keys[:6]]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def check_args(schema: dict[str, Any], value: Any, where: str = "args", *, fixes: list | None = None,
               report: list | None = None) -> tuple[Any, str]:
    """``(value, "")`` when ``value`` fits the JSON Schema subset skills use, else ``(value, error)``.

    The subset: type (object, string, integer, number, boolean, array), properties, required,
    additionalProperties (unknown keys are refused unless it is true), enum, minimum, maximum,
    minLength, maxLength, items, minItems, maxItems. Whole floats given for an integer come back as
    ints. Errors are plain sentences the model can act on; every unknown key of an object is named at once.

    With a ``fixes`` list, slips whose meaning is certain are fixed and each is appended as
    ``(where, how)`` (see ``_coerce``); a list of values is never wrapped item by item (``["Name", "Age"]``
    for a list of rows may be one row or one column). ``report`` receives ``(field, problem)`` for an error.
    """
    return _check(schema, value, where, fixes, report, shape_ok=True, wrapped=False)


def _check(schema: Any, value: Any, where: str, fixes: list | None, report: list | None, *,
           shape_ok: bool, wrapped: bool) -> tuple[Any, str]:
    def bad(problem: str, error: str, field: str = where) -> tuple[Any, str]:
        if report is not None:
            report.append((field, problem))
        return value, error

    if isinstance(value, float) and not math.isfinite(value):
        return bad(WRONG_TYPE, f"{where} must be a finite number.")
    if not isinstance(schema, dict) or not schema:
        return value, ""
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if isinstance(kind, str) else []
    if kinds and not any(_fits_type(k, value) for k in kinds):
        if fixes is not None:
            candidate, how = _coerce(kinds, value, shape_ok)
            if how:
                more: list = []
                # A value wrapped in a list that still does not fit is refused as it was sent.
                checked, error = _check(schema, candidate, where, more, report if how != "list" else None,
                                        shape_ok=False, wrapped=how == "list")
                if not error:
                    fixes.append((where, how))
                    fixes.extend(more)
                    return checked, ""
                if how != "list":
                    return value, error
        want = " or ".join(_TYPE_WORDS.get(k, k) for k in kinds)
        return bad(WRONG_TYPE, f"{where} must be {want}.")
    if (isinstance(value, float) and "integer" in kinds and value.is_integer() and "number" not in kinds
            and abs(value) <= 2 ** 53):  # 1e308 is "an integer" too, and would become a 308-digit count
        value = int(value)
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        options = ", ".join(_show(v) for v in schema["enum"][:12])
        return bad(NOT_AN_OPTION, f"{where} must be one of {options}.")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
            return bad(OUT_OF_RANGE, f"{where} must be at least {schema['minimum']}.")
        if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
            return bad(OUT_OF_RANGE, f"{where} must be at most {schema['maximum']}.")
    if isinstance(value, str):
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            return bad(BAD_LENGTH, f"{where} is too long: at most {schema['maxLength']} characters.")
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            return bad(BAD_LENGTH, f"{where} is too short: at least {schema['minLength']} characters.")
    if isinstance(value, list):
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            return bad(BAD_COUNT, f"{where} has too many items: at most {schema['maxItems']}.")
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            return bad(BAD_COUNT, f"{where} needs at least {schema['minItems']} items.")
        items = schema.get("items")
        if isinstance(items, dict):
            out = []
            for i, item in enumerate(value):
                # An item is only wrapped inside a list Voxling itself made of one value: "x" for a list
                # of rows is the one cell [["x"]].
                item, error = _check(items, item, f"{where}[{i}]", fixes, report, shape_ok=wrapped, wrapped=False)
                if error:
                    return value, error
                out.append(item)
            value = out
    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = [r for r in schema.get("required", []) if isinstance(r, str)]
        missing = [r for r in required if r not in value]
        extra = schema.get("additionalProperties")
        open_ended = extra is True or isinstance(extra, dict) or (not props and extra is None)
        unknown = [] if open_ended else [key for key in value if key not in props]
        if unknown:  # with any missing field, in one refusal: one retry fixes both
            allowed = ", ".join(props) or "nothing"
            if report is not None:
                report.extend((f"{where}.{key}", UNKNOWN_FIELD) for key in unknown[:3])
                report.extend((f"{where}.{key}", MISSING) for key in missing[:1])
            needs = f"{where} needs {', '.join(missing)}. " if missing else ""
            return value, f"{needs}{where} has no {_quoted(unknown)}; it takes {allowed}."
        if missing:
            return bad(MISSING, f"{where} needs {', '.join(missing)}.", f"{where}.{missing[0]}")
        out_obj = {}
        for key, item in value.items():
            sub = props.get(key)
            if sub is None:
                if isinstance(extra, dict):
                    item, error = _check(extra, item, f"{where}.{key}", fixes, report, shape_ok=True, wrapped=False)
                    if error:
                        return value, error
                out_obj[key] = item
                continue
            item, error = _check(sub, item, f"{where}.{key}", fixes, report, shape_ok=True, wrapped=False)
            if error:
                return value, error
            out_obj[key] = item
        value = out_obj
    return value, ""


# --------------------------------------------------------------------------- slips in argument names

# Other names models write for a field, mapped to the skill's own, applied only where the skill has that
# field and has no field of the other name. Only names whose meaning is certain for that skill: an unknown
# name is refused with the skill's real ones, never dropped (a dropped path could save a file somewhere else).
COMMON_ALIASES: dict[str, str] = {
    "file_path": "path", "filepath": "path", "full_path": "path", "file_paths": "paths", "filepaths": "paths",
}
ARG_ALIASES: dict[str, dict[str, str]] = {
    # "query" and "type" are not here: a name or the file's text? a kind or an extension? Refused, named.
    "files.find": {
        "path": "folder", "directory": "folder", "dir": "folder", "folder_path": "folder", "location": "folder",
        "search_folder": "folder", "root": "folder",
        "extension": "extensions", "file_extension": "extensions", "file_extensions": "extensions",
        "file_type": "extensions", "file_types": "extensions", "filetype": "extensions", "ext": "extensions",
        "pattern": "name", "name_pattern": "name", "filename": "name", "file_name": "name",
        "contains": "text", "content": "text",
        "max_results": "limit", "max": "limit",
        "modified_days": "modified_within_days", "modified_in_last_days": "modified_within_days",
        "within_days": "modified_within_days",
    },
    # "rows", "headers" and "path" are not here: dummy data or values? A save it cannot do? Refused, named.
    "office.excel_new": {
        "data": "values", "cells": "values", "table_values": "values",
        "sheet_name": "sheet", "worksheet": "sheet", "worksheet_name": "sheet",
        "start_cell": "start", "top_left": "start",
    },
    "office.word_new": {
        "file": "path", "filename": "path", "file_name": "path", "save_as": "path", "save_path": "path",
        "save_to": "path", "output_path": "path",
        "content": "text", "contents": "text", "body": "text",
        "document_title": "title", "doc_title": "title",
    },
}


def apply_aliases(name: str, params: dict, args: dict, report: list | None = None) -> tuple[dict, list, str]:
    """``(args, fixes, error)``: known other names of ``name``'s fields (``ARG_ALIASES``) read as the real
    ones, keeping their place. A name given together with its real field is an error: which one was meant?"""
    props = params.get("properties") if isinstance(params, dict) else None
    if not isinstance(props, dict) or not props or not isinstance(args, dict):
        return args, [], ""
    # A connected app's tool is not Voxling's: what its fields mean is not certain, so it gets no other names.
    table = {} if str(name).startswith("mcp.") else {**COMMON_ALIASES, **ARG_ALIASES.get(name, {})}
    if not table:
        return args, [], ""
    out: dict = {}
    fixes: list = []
    for key, value in args.items():
        target = table.get(key) if isinstance(key, str) and key not in props else None
        if target is None or target not in props:
            out[key] = value
            continue
        if target in args or target in out:
            first = target if target in args else next(a for a, how in fixes if how == f"alias:{target}")
            if report is not None:
                report.append((key, GIVEN_TWICE))
            return args, [], (f'args has both "{key}" and "{first}" for {target}; give only one, as {target}.')
        out[target] = value
        fixes.append((key, f"alias:{target}"))
    return out, fixes, ""


class Settled:
    """Arguments after ``settle_args``: fixed (with ``fixes``) or refused (``error``, ``problems``)."""

    __slots__ = ("args", "error", "fixes", "problems")

    def __init__(self, args: Any, error: str, fixes: list, problems: list) -> None:
        self.args, self.error, self.fixes, self.problems = args, error, fixes, problems


def _bare(where: str) -> str:
    return where[5:] if where.startswith("args.") else where


def settle_args(skill: Any, args: dict, *, aliases: bool = True) -> Settled:
    """A skill's arguments as the runner checks them: other names (``apply_aliases``), the skill's own
    ``normalize``, then ``check_args`` with its certain fixes. Field names in ``fixes`` lose ``args.``."""
    params = getattr(skill, "params", None) or {"type": "object"}
    fixes: list = []
    problems: list = []
    if aliases:
        args, fixes, error = apply_aliases(getattr(skill, "name", ""), params, args, problems)
        if error:
            return Settled(args, error, [], problems)
    tidy = getattr(skill, "normalize", None)  # optional: fix obvious near-misses before checking
    if callable(tidy) and isinstance(args, dict):
        before = list(args)
        try:
            tidied = tidy(dict(args))
        except Exception:
            log.debug("normalize failed for %s", getattr(skill, "name", "?"), exc_info=True)
        else:
            if isinstance(tidied, dict):
                gone = [k for k in before if k not in tidied]
                new = [k for k in tidied if k not in before]
                if gone:  # the skill's own normalize read a field under another name: say so too
                    fixes.append((", ".join(map(str, gone)),
                                  "alias:" + ", ".join(map(str, new)) if new else "folded"))
            args = tidied
    found: list = []
    args, error = check_args(params, args, fixes=found, report=problems)
    fixes.extend((_bare(where), how) for where, how in found)
    return Settled(args, error, fixes, [(_bare(field), problem) for field, problem in problems])


_FIX_NOTES = {"number": "{f} was text, read as a number", "boolean": "{f} was text, read as true/false",
              "list": "{f} was one value, read as a list", "single": "{f} was a list of one, read as that value",
              "folded": "{f} was read into the skill's other fields"}
_FIX_LOGS = {"number": "{f} (text as a number)", "boolean": "{f} (text as true/false)",
             "list": "{f} (one value as a list)", "single": "{f} (list of one as the value)",
             "folded": "{f} (read into other fields)"}
_PLAIN_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}(?:(?:\.[A-Za-z_][A-Za-z0-9_]{0,39})|\[\d{1,4}\])*")
ODD_FIELD = "(a field with an odd name)"


def fixes_note(fixes: list) -> str:
    """For the model: what Voxling read differently from how it was written, so it writes it right next time."""
    parts = []
    for field, how in fixes[:8]:
        if how.startswith("alias:"):
            parts.append(f"read {field} as {how[6:]}")
        else:
            parts.append(_FIX_NOTES.get(how, "{f} was adjusted").format(f=field))
    return ("Voxling adjusted the arguments: " + "; ".join(parts) + ". Write them that way next time.") if parts else ""


def _log_field(field: str) -> str:
    """A field's name for the log; a name that is not a plain identifier may be text, so it is not written."""
    names = [part.strip() for part in str(field).split(",")]
    return ", ".join(n if _PLAIN_FIELD.fullmatch(n) else ODD_FIELD for n in names)


def fixes_log(fixes: list) -> str:
    """For the log: field names and the kind of fix, never a value."""
    parts = []
    for field, how in fixes[:8]:
        if how.startswith("alias:"):
            parts.append(f"{_log_field(field)}->{_log_field(how[6:])} (name)")
        else:
            parts.append(_FIX_LOGS.get(how, "{f} (adjusted)").format(f=_log_field(field)))
    return ", ".join(parts)


def _field_help(skill: Any, problems: list) -> str:
    """`` values: <its description>`` for the top-level field a refusal is about (not an unknown one)."""
    if not problems or problems[0][1] in (UNKNOWN_FIELD, GIVEN_TWICE):
        return ""
    top = re.match(r"[A-Za-z_][A-Za-z0-9_]*", str(problems[0][0]))
    props = (getattr(skill, "params", None) or {}).get("properties") or {}
    spec = props.get(top.group(0)) if top and isinstance(props, dict) else None
    about = " ".join(str(spec.get("description") or "").split()) if isinstance(spec, dict) else ""
    return f" {top.group(0)}: {about}" if about else ""


def parse_args_text(raw: Any) -> tuple[dict | None, str]:
    """Arguments as the model sent them: an object, JSON text of one, or nothing."""
    if raw is None or raw == "":
        return {}, ""
    if isinstance(raw, dict):
        try:  # the same size limit as text: an object can carry a megabyte just as well
            size = len(json.dumps(raw, ensure_ascii=False, default=str))
        except (TypeError, ValueError, RecursionError):
            return None, "args contains values that are not plain text, numbers, lists or objects."
        if size > MAX_ARGS_TEXT:
            return None, f"args is too long: at most {MAX_ARGS_TEXT} characters."
        return raw, ""
    if isinstance(raw, str):
        text = raw.strip()
        if len(text) > MAX_ARGS_TEXT:
            return None, f"args is too long: at most {MAX_ARGS_TEXT} characters."
        if not text:
            return {}, ""
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            return None, f"args is not valid JSON ({exc.msg} at character {exc.pos})."
        except (ValueError, RecursionError):
            return None, "args contains an oversized number or too many nested objects."
        if not isinstance(value, dict):
            return None, "args must be a JSON object, such as {\"path\": \"Desktop\"}."
        return value, ""
    return None, "args must be an object."


# --------------------------------------------------------------------------- the catalogue


def _type_hint(spec: dict) -> str:
    if not isinstance(spec, dict):
        return ""
    if isinstance(spec.get("enum"), list) and 0 < len(spec["enum"]) <= 6:
        return "|".join(str(v) for v in spec["enum"])
    kind = spec.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "")
    return {"integer": "int", "number": "num", "boolean": "bool", "array": "list", "object": "obj"}.get(
        str(kind or ""), "")


def args_hint(params: dict, *, upto: int | None = None, types: bool = True) -> str:
    """``path, text, overwrite?:bool`` from a skill's ``params``: every required argument, then
    optional ones marked ``?`` while fewer than ``upto`` are shown (None: all), then ``…`` for any
    left out; with short types. An argument marked ``"x-unlisted": true`` is not listed: the prompt names it
    where it is needed (web.mail_draft's edit), and the catalogue's bytes stay for the other skills."""
    props = params.get("properties") if isinstance(params, dict) else None
    if not isinstance(props, dict) or not props:
        return ""
    props = {k: v for k, v in props.items() if not (isinstance(v, dict) and v.get("x-unlisted"))}
    required = set(params.get("required", []) or [])
    room = None if upto is None else max(0, upto - sum(1 for k in props if k in required))
    parts, left_out = [], False
    for key, spec in props.items():
        if key not in required:
            if room is not None:
                if room <= 0:
                    left_out = True
                    continue
                room -= 1
        hint = _type_hint(spec) if types else ""
        mark = "" if key in required else "?"
        parts.append(f"{key}{mark}:{hint}" if hint else f"{key}{mark}")
    if left_out:
        parts.append("…")
    return ", ".join(parts)


_SENTENCE_END = re.compile(r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)\.\s")


def _first_sentence(text: str, limit: int | None) -> str:
    """The first sentence, cut at a word to at most ``limit`` characters (with ``…``)."""
    text = " ".join((text or "").split())
    if limit is None:
        return text
    m = _SENTENCE_END.search(text)
    if m:
        text = text[: m.start() + 1]
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit - 1)]
    if " " in cut[limit // 2:]:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:(-") + "…"


def catalogue_budget(registry: dict[str, Skill]) -> int:
    """The bytes the catalogue of ``registry`` may take: without web.press and web.type, without their room."""
    switched_on = "web.press" in registry or "web.type" in registry
    return CATALOGUE_BUDGET_ALL - (0 if switched_on else PRESS_AND_TYPE_LINES)


def catalogue(registry: dict[str, Skill], *, budget: int | None = None) -> str:
    """The skills for a prompt, grouped by ``GROUPS``: ``name(args): summary``, one per line.

    When it is longer than ``budget`` bytes it is tightened step by step, keeping what the model
    needs most (the names and their arguments): argument types and group descriptions go first,
    then summaries are cut to their first sentence and shortened while optional arguments are
    shown only up to a few per skill (a skill whose arguments are all optional keeps its first ones)."""
    if not registry:
        return ""
    if budget is None:
        budget = catalogue_budget(registry)
    by_group: dict[str, list[Skill]] = {}
    for skill in registry.values():
        by_group.setdefault(skill.group, []).append(skill)
    order = [g for g in GROUPS if g in by_group] + sorted(g for g in by_group if g not in GROUPS)

    def render(types: bool, upto: int | None, limit: int | None, groups: bool) -> str:
        lines = []
        for group in order:
            head = GROUPS.get(group, "")
            lines.append(f"[{group}] {head}" if groups and head else f"[{group}]")
            for s in sorted(by_group[group], key=lambda s: s.name):
                # Dropping body or the search scope turns a populated draft into
                # a blank window, or a folder lookup into a PC-wide search.
                keep_all = s.name in ("office.outlook_draft", "web.email", "files.find", "office.ppt_read",
                                      "web.calendar", "office.ppt_new", "office.ppt_update",
                                      "images.generate", "office.add_image", "web.video_time",
                                      "web.video_summary", "web.mail_draft", "web.mail_attach",
                                      "office.word_new", "office.excel_to_word", "web.mail_with_files",
                                      "web.open")
                hint = args_hint(s.params or {}, upto=None if keep_all else upto, types=types)
                lines.append(f"{s.name}({hint}): {_first_sentence(str(s.summary or ''), limit)}")
        return "\n".join(lines)

    def fits(text: str) -> bool:
        return len(text.encode("utf-8")) <= budget

    for types, groups in ((True, True), (False, True), (False, False)):
        text = render(types, None, None, groups)
        if fits(text):
            return text
    # A useful sentence about each skill is worth more than its rarely used optional arguments,
    # but the first arguments of a skill are needed to call it at all.
    tries = [(upto, limit) for limit in range(160, 49, -10) for upto in (None, 4, 3)]
    tries += [(upto, limit) for limit in range(45, 19, -5) for upto in (None, 4, 3, 2)]
    for upto, limit in tries:
        text = render(False, upto, limit, False)
        if fits(text):
            return text
    return text


# --------------------------------------------------------------------------- the runner


def _addresses(args: dict) -> list[str]:
    """The web addresses a call was given: its ``url`` and ``urls``, and any other argument that is one."""
    found: list[str] = []
    for key, value in args.items() if isinstance(args, dict) else ():
        for item in value if isinstance(value, list) else [value]:
            if not isinstance(item, str) or not item.strip():
                continue
            if key in ("url", "urls"):
                found += [u for u in re.split(r"[\s,]+(?=https?:)|\s+", item.strip()) if u]
            elif key in ("name", "path", "app", "target") and item.strip().lower().startswith(("http:", "https:")):
                found.append(item.strip())
    return found


def _where(exc: BaseException) -> str:
    """``file.py:123`` of the innermost frame: enough to find a bug, nothing about the call."""
    try:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        return f"{Path(frame.filename).name}:{frame.lineno}"
    except Exception:
        return "?"


def _said_time(text: str) -> str:
    """The one clock time in a request, with its part of the day: "tonight at 8:00" is 20:00, "8 uur vanavond" too."""
    from .calendar_event import requested_time
    from .when import clock_said

    written, read = requested_time(text), clock_said(text)
    if not written:
        return read
    same = read[2:] == written[2:] and read and int(read[:2]) % 12 == int(written[:2]) % 12
    return read if same else written


def _time_words(drafts: Any, heard: str, given: str, now: Any) -> str:
    """The words an event's day and time are read from. When the user said more for the same request ("make it Friday
    at 7", or a second event for the job that runs), all their lines together name two times: the line the call's own
    time comes from counts, else the newest one that says a day and a time."""
    lines = list(getattr(drafts, "lines", None) or [])
    if len(lines) < 2:
        return heard
    from .when import WhenAsk, parse_when

    def start(text: str) -> Any:
        try:
            read = parse_when(text, now)
        except WhenAsk as ask:
            return ask
        except Exception:  # noqa: BLE001 - no time in it
            return None
        return read.start if read.sure else None

    whole = [(line, at) for line in reversed(lines) if (at := start(line)) is not None]
    mine = start(given) if given.strip() else None
    return next((line for line, at in whole if mine is not None and at == mine), whole[0][0] if whole else heard)


# "Make it five", "only three", "four is enough": the number a request asked for, changed.
_NOW_ONLY = re.compile(
    r"(?<!\w)(?:make (?:it|that|them)|only|just|instead|enough|is fine|will do|solo|solamente|que sean|hazlo|bastan?|"
    r"seulement|juste|fais[- ]en|suffi\w+|alleen|maar|slechts|genoeg|maak er|فقط|بس|خليهم|خليها|اجعلهم|اجعلها|يكفي|بدل)(?!\w)")
_BARE_NUMBER = re.compile(r"(?<![\w:.,/-])(\d{1,2})(?![\w:/%-]|[.,]\d| ?(?:am|pm|a\.m|p\.m|o'clock|h\b|uur\b))|(?<!\w)([^\W\d]+)(?!\w)")


def _another_count(text: str, asked: dict[str, int]) -> dict[str, int]:
    """How many of each thing a request asks for after "make it five": the same things, that many."""
    if len(text.split()) > 12 or not _NOW_ONLY.search(text) or re.search(r"(?<!\w)(?:at|a las|à|om|الساعة) \d", text):
        return {}
    found = {int(m.group(1)) if m.group(1) else NUMBER_WORDS.get(m.group(2), 0) for m in _BARE_NUMBER.finditer(text)}
    found = {n for n in found if 2 <= n <= 50}
    return dict.fromkeys(asked, found.pop()) if len(found) == 1 else {}


def _counts_now(before: "DraftTracker", new: "DraftTracker") -> tuple[dict[str, int], Spread]:
    """(how many of each thing, one document for each or one for all) of a request after one more line of it."""
    asked, how = new.asked, new.spread
    if not asked and before.asked:
        asked = _another_count(new.request, before.asked)
    if how.kind == OPEN and before.spread.kind == OPEN and rest_of_sentence(new.request):
        both = f"{before.request.rstrip(' .,;')} {new.request}"
        how = spread(both)
        asked = {**items_asked(both), **asked} if how.kind == EACH else asked
    elif how.kind == OPEN and before.spread.loose:  # "each in a document" was only worked out: "save it as Tech news", "all in one"
        said = one_or_each(new.request)
        if said:
            how = Spread(said)
        elif names_one_file(new.request):
            later = spread(f"{before.request.rstrip(' .,;')} , {new.request}")
            how = later if later.kind == ONE else how
    elif how.kind == EACH and "documents" not in asked:  # "no, a separate one for each"
        n = before.asked.get("documents") or max(before.asked.values(), default=0)
        asked = {**asked, "documents": n} if n else asked
    asked = {**before.asked, **asked}
    if how.kind == ONE:
        asked.pop("documents", None)
    return asked, how if how.kind != OPEN else before.spread


def _dark_theme(text: str) -> dict[str, str]:
    """Resolve an explicit two-colour dark palette locally, including preference notes."""
    if not re.search(r"\bblack\b|أسود|اسود|سوداء", text):
        return {}
    if re.search(r"\b(?:no|avoid|without|don't|except)\b|بدون|لا ", text):
        return {}
    colors = {r"\borange\b|برتقالي": "#FF7900", r"\bblue\b|أزرق|ازرق": "#59ADFF",
              r"\bgreen\b|أخضر|اخضر": "#53D58B", r"\bgold\b|ذهبي": "#FFD05A",
              r"\bred\b|أحمر|احمر": "#FF625A"}
    found = [color for pattern, color in colors.items() if re.search(pattern, text)]
    if len(found) != 1:
        return {}
    return {"background": "#101010", "foreground": "#FFFFFF", "accent": found[0]}


def _powerpoint_open() -> bool:
    from .office import process_running

    try:
        return process_running("POWERPNT.EXE")
    except Exception:  # noqa: BLE001 - never block a request on the process check
        return False


class DraftTracker:
    """One user request, including retries, live actions and delegated work.

    Keep no email text. A cancelled worker can still display its window, so
    while its outcome is uncertain don't let a retry open a second one.
    """

    def __init__(self, request: str = "") -> None:
        from .calendar_event import requested_time

        # A live model sometimes skips files.open and calls ppt_read with only
        # a path. Preserve an explicit open request, never infer it from a
        # document's contents or from the mere presence of a file in Explorer.
        text = " ".join(request.casefold().replace("’", "'").split())
        self.request = text
        self.lines = [text] if text else []  # what was said for it, one by one (``goes_on``, ``add``)
        self.heard: list[tuple[int, str]] = []  # said while its job ran, maybe not for it (``Asked.rest_for``): after which line
        self.unasked: list[str] = []  # lines the job took up by itself (``Asked._taken_up``)
        self.consent = standing.RequestConsent()  # what the user said yes to in this request (``core.standing``)
        self.deck_created = ""
        self.deck_pending = False
        self.deck_revision = bool(re.search(
            r"^(?:in )?(?:arabic|english|بالعربي[ةه]?|بالإنجليزية)(?: please)?[.!?]?$|"
            r"\b(?:translate|revise|restyle|recolor|switch|convert|edit|update|modify|redesign)\b|"
            r"\b(?:make|change|turn|redo|put) (?:it|that|this|the|my|these)\b|"
            r"(?:ترجم|عدّل|عدل|غيّر|غير|اجعله|خليه|حوّل|حول العرض)", text)
            and not re.search(r"\b(?:create|build|make|design|generate) (?:me )?a[n]? |"
                              r"\b(?:another|new|separate|second) (?:\w+ ){0,2}"
                              r"(?:presentation|deck|powerpoint)\b|عرض(?:ا|اً)? (?:جديد|آخر|ثاني)", text))
        self.deck_theme = _dark_theme(text)
        self.style_requested = bool(re.search(r"theme|color|colour|background|palette|لون|ألوان|خلفية|ثيم", text))
        self.images: dict[bytes, dict | None] = {}
        self.requested_time = _said_time(text) if requested_time(text) else ""
        self.calendar_edit = bool(
            re.search(r"\b(?:reschedule|move|fix|correct|change|adjust|edit)\b|عدل|عدّل|غير الوقت", text)
            and not re.search(r"\b(?:create|schedule|make|add|new)\b", text))
        self.calendar_drafts: dict[bytes, dict] = {}
        self.show_deck = bool(re.search(
            r"(?<!the )(?<!an )\b(?:open|bring up|display|show me)\s+(?:(?:the|this|my|that|a)\s+)?"
            r"(?:presentation|power\s?point|deck|slides?|pptx?)\b|"
            r"(?:افتح|إفتح|اعرض|أعرض)(?: لي)? (?:ال)?(?:عرض|بوربوينت|برزنتيشن)", text)
            and not re.search(r"\b(?:don't|do not|never|without|already|in the background)\b|لا |بدون|بالخلفية", text))
        self.shown: dict[Path, bool] = {}
        # "I want the email draft to be in Arabic", "add a professional body", "make it right to left": a change
        # to the email already open, not a new one (20 Dec: a second Gmail draft opened in a new tab).
        self.mail_change = bool(re.search(
            r"\b(?:the|this|that|my|your)\s+(?:email|e-mail|mail|draft|message|body|subject)\b|"
            r"\b(?:change|edit|update|fix|rewrite|translate|replace|add|put|make|set|turn)\b.{0,40}"
            r"\b(?:body|subject|recipient|cc|bcc|text|it|right[- ]to[- ]left|left[- ]to[- ]right|arabic|english)\b|"
            r"\bright[- ]to[- ]left\b|\brtl\b|"
            r"(?:الايميل|الإيميل|المسودة|الرسالة|نص الرسالة|الموضوع|من اليمين|عدل|عدّل|غير|غيّر|ترجم)", text)
            and not re.search(r"\b(?:new|another|second|separate|different|other)\s+(?:\w+\s+){0,3}"
                              r"(?:email|e-mail|mail|draft|message|copy|version)\b|\b(?:copy|copies|duplicate)\b|"
                              r"(?:ايميل|إيميل|رسالة|مسودة)\s+(?:جديد|جديدة|ثاني|ثانية|آخر|اخرى|أخرى)", text))
        # The Word document made earlier in this conversation is the one being talked about: "more detailed", "in
        # Arabic", "put it in a Word document" change it (20 Dec: a second office.word_new made Document2 beside
        # Document1). A new or separate one is made only when asked for; within one request, only when two are asked.
        self.doc_two = bool(re.search(
            r"\b(?:two|2|both|separate|another|second|extra)\b.{0,30}\b(?:documents?|docs?|files?|cop(?:y|ies)|"
            r"versions?)\b|\b(?:a|separate|another)\s+copy\b|\bcop(?:y|ies) of\b|"
            r"(?:مستند|ملف|وثيقة|نسخة)\s*(?:آخر|اخر|ثاني|ثانية|منفصل|منفصلة|أخرى|اخرى)", text))
        self.doc_new = self.doc_two or bool(re.search(
            r"\b(?:new|different|fresh)\s+(?:\w+\s+){0,2}(?:documents?|docs?|files?)\b|"
            r"(?:مستند|ملف|وثيقة)\s*(?:جديد|جديدة)", text))
        self.doc_change = bool(re.search(
            r"\b(?:change|edit|update|fix|rewrite|redo|revise|improve|translate|reformat|format(?:ted|ting)?|expand|"
            r"shorten|lengthen|replace|correct)\b|\bmore\s+(?:detail(?:s|ed)?|information|info|professional|formal|"
            r"clear)\b|\b(?:better|shorter|longer|detailed|clearer|neater|nicer)\b|"
            r"\b(?:make|put|turn|write|place)\s+(?:it|this|that|them|the\s+\w+)\b|"
            r"\bin\s+(?:arabic|english|french|spanish|dutch|german)\b|"
            r"(?:عدل|عدّل|غير|غيّر|ترجم|حسن|حسّن|اجعله|خليه|اكتبه|حطه|ضعه|بالعربي|بالإنجليزي|أكثر|اكثر|تفصيل|مفصل)", text))
        self.doc_add = bool(re.search(r"\b(?:add|append|insert)\b|\bat the end\b|(?:أضف|اضف|ضيف|زود)", text)
                            and not re.search(r"\b(?:detail(?:s|ed)?|instead|rewrite|replace|format(?:ting)?)\b", text))
        # Charts made earlier in this conversation are the ones being talked about: "move them to the right and
        # separate them" moves those (20 Dec: two more office.excel_chart calls put two more charts on top of the
        # first two). A new chart is made only as many times as this request asks for one.
        self.chart_count = _charts_asked(text)
        # ... and what each of them is to hold: "a pie comparing both, and a bar chart for each" is one chart of two
        # series and two of one. The set is judged as a whole, at the end of the job (``end_state``).
        self.charts_wanted = chart_wishes.wishes(text) if self.chart_count else chart_wishes.Wishes()
        self.chart_change = bool(re.search(
            r"\b(?:move|moving|put|place|shift|drag|recolou?r|colou?r|paint|change|edit|update|fix|resize|bigger|"
            r"smaller|larger|separate|apart|spread|arrange|line (?:them |it )?up|align|overlap\w*|side by side|"
            r"next to each other|beside each other|stack|title|legend|labels?|make (?:it|them|the|both|all)|"
            r"turn (?:it|them))\b|(?:حرك|حرّك|انقل|غير|غيّر|لون|افصل|رتب|رتّب|كبر|صغر)", text))
        # "A chart for debts and a chart for assets, separately": one chart per series. A chart made for it that
        # holds several series is not what was asked (21 Dec: one chart had both, and the request check passed it).
        self.charts_separate = (not self.charts_wanted.may_mix if self.charts_wanted
                                else bool(re.search(_CHARTS_SEPARATE, text)))
        self.charts_apart = bool(re.search(
            r"\b(?:separate|apart|spread|arrange|line (?:them |the charts |both )?up|align|overlap\w*|side by side|"
            r"next to each other|beside each other|one (?:under|below|above|beside|next to) (?:the )?(?:other|"
            r"another)|stack(?:ed)?|on top of each other|not on top)\b|(?:افصل|رتب|رتّب|جنب بعض|بجانب بعض|"
            r"متداخل|فوق بعض)", text))
        # "Open the six news at the top, each in a tab, a Word document each": how many of each kind of thing the
        # request asks for, and what its calls made (``SkillRunner._count_note``). 21 Dec 2026: six asked, one made,
        # and nothing told the model so.
        self.asked = items_asked(text)
        # ... whether each item gets a document of its own or one holds them all, and the steps that tell which document
        # holds which (``one_each``). 23 Dec 2026: one document with six summaries, where six were asked for.
        self.spread = spread(text)
        self.did: list[Any] = []
        self.held_docs: set[bytes] = set()  # documents held once because they look like several items in one
        self.counted: dict[str, set[str]] = {}
        self.read_document = False
        self.opened_summary = False
        self.opened: set[bytes] = set()
        self.uncertain = False
        self.save = save_place.SaveJob(request)  # where this request's new files go, decided once

    # What a request's words ask for, by what it is about: a later line that says something about one of these counts
    # for all of it ("make it longer" after "in a new Word document" changes that document).
    _WISHES = (
        ("deck_revision", "deck_theme", "style_requested", "show_deck"),
        ("requested_time", "calendar_edit"),
        ("mail_change",),
        ("doc_two", "doc_new", "doc_change", "doc_add"),
        ("chart_count", "charts_wanted", "chart_change", "charts_separate", "charts_apart"),
    )

    def goes_on(self, line: str, *, made_document: bool = False) -> "DraftTracker":
        """The same request after the user said more for it: an answer, a change, "try again".

        Everything they settled stays (the folder, how many, what they asked for), and what the newest words settle
        again counts from now on. What was opened or made in the earlier try is judged afresh, as they asked.
        ``made_document``: a Word document was made for it already, so "make it longer" means that one."""
        new = DraftTracker(line)
        if not new.request:
            return self
        new.asked, new.spread = _counts_now(self, new)
        for group in self._WISHES:
            if not any(getattr(new, name) for name in group):
                for name in group:
                    setattr(new, name, getattr(self, name))
        new.doc_new = new.doc_new or (self.doc_new and not made_document)
        new.counted, new.did, new.held_docs = self.counted, self.did, self.held_docs
        new.request = f"{self.request} {new.request}".strip()[-4000:]
        new.lines, new.heard, new.unasked = [*self.lines, *new.lines][-12:], self.heard, self.unasked
        new.save = self.save
        new.save.go_on(line, rest=rest_of_sentence(line))
        new.consent = self.consent  # the same request: what they said yes to still stands, and is not asked again
        return new

    def add(self, line: str, *, handed: bool = True) -> None:
        """More work for the job that runs for this request ("and a chart of it too"): it does both. ``handed`` False: the job
        took the line up by itself (``as_handed``)."""
        new = DraftTracker(line)
        if not new.request:
            return
        charts, time_said = self.chart_count + new.chart_count, self.requested_time
        self.asked, self.spread = _counts_now(self, new)
        for group in self._WISHES:
            if any(getattr(new, name) for name in group):
                for name in group:
                    setattr(self, name, getattr(new, name))
        self.request = f"{self.request} {new.request}".strip()[-4000:]
        self.lines = [*self.lines, *new.lines][-12:]
        if not handed:
            self.unasked = [*self.unasked, new.request]
        if new.chart_count:
            self.chart_count, self.charts_wanted = charts, chart_wishes.wishes(self.request)
        if time_said and self.requested_time != time_said:
            self.requested_time = ""  # two events in one job: neither time is the only right one
        self.save.go_on(line, rest=rest_of_sentence(line))

    def as_handed(self) -> tuple[str, list[str]]:
        """``request`` and ``lines`` without what the job took up by itself. "delete it", said while an event is made, is for its
        worker: it does not turn the event that was asked for into one to delete, and the user is asked about it as ever."""
        request, lines = self.request, list(self.lines)
        for text in self.unasked:
            before, found, after = request.rpartition(text)
            if found and text in lines:
                request = " ".join(f"{before} {after}".split())
                lines.remove(text)
        return request, lines

    def in_order(self) -> list[str]:
        """``lines`` with ``heard`` among them, as they were said. Only for how a deck's pictures are laid out: a line that may not
        have been for Voxling never settles whether the user is asked about a step."""
        return [x for n, line in enumerate(self.lines, 1) for x in (line, *(t for at, t in self.heard if at == n))]

    def said(self, line: str) -> None:
        """Something the user said for this request that starts no work of its own: their answer to a guest card that
        was no plain yes ("not Sara, invite bob at example dot com"). It is among their words from now on (``lines``),
        so an address said in it is one they gave; nothing else about the request changes."""
        text = " ".join(str(line or "").casefold().replace("’", "'").split())[:1500]
        if text and self.lines[-1:] != [text]:
            self.lines = [*self.lines, text][-12:]

    @staticmethod
    def fingerprint(args: dict) -> bytes:
        fields = {k: v for k, v in args.items() if v}
        for key in ("subject", "body"):
            fields[key] = fields.get(key, "").replace("\r\n", "\n").strip()
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).digest()


# The request a running job works for, by the runner it runs on: what the user says meanwhile ("what's the weather?")
# is a request of its own, and never swaps the job's folder or its counts under it (``SkillRunner.working_for``).
def _same_request(before: Any, now: Any) -> bool:
    """``now`` is ``before`` going on: the same request, the same place being settled for it (an answer keeps the
    request's ``SaveJob``), or its words with more after them (a typed answer; a line that was no answer)."""
    if now is before:
        return True
    a, b = getattr(before, "save", None), getattr(now, "save", None)
    if a is not None and a is b:
        return True
    was = " ".join(str(getattr(a, "request", "") or getattr(before, "request", "") or "").split()).casefold()
    is_now = " ".join(str(getattr(b, "request", "") or getattr(now, "request", "") or "").split()).casefold()
    return bool(was) and is_now.startswith(was)


_WORKING_FOR: contextvars.ContextVar[tuple[Any, DraftTracker] | None] = contextvars.ContextVar(
    "voxling_working_for", default=None)


class SkillRunner:
    """One per brain or conversation. ``registry`` is for tests: a dict of skills used instead of
    every registered one; ``home`` stands in for the user's profile folder."""

    def __init__(self, settings: Any, secrets: Any = None, events: Any = None, gate: Any = None, *,
                 registry: dict[str, Skill] | None = None, home: Path | None = None) -> None:
        self.settings = settings
        self.secrets = secrets
        self.events = events
        self.gate = gate
        self._registry = registry
        # Work a skill goes on with after its call returned to ask the user (``meanwhile``): the task, and the
        # request it is for.
        self._meanwhile: list[tuple[Any, DraftTracker]] = []
        self.drafts = DraftTracker()
        self.heard = ""  # the user's newest line in a voice conversation (``Asked.line_for``)
        # the request that led to a question about an event's time, the question, and the exact times it named
        self._when_asked: tuple[DraftTracker, str, tuple] | None = None
        self._when_heard: set = set()  # exact times the user was asked about and answered: not asked about again
        self._when_chosen: dict[str, Any] = {}  # a question about an event's time that was answered -> the time they chose
        self._last_deck = ""
        self._deck_time = 0.0
        self.powerpoint_open = _powerpoint_open  # tests replace this
        self.home = home
        self.confirm_timeout_s: float | None = None  # None: confirm_timeout_s + 5 s from the settings
        self._undo_for: dict[int, list[dict]] = {}  # a result's undo calls (SkillResult.undo), until call() notes it
        self.made: list[dict[str, str]] = []  # the files and documents Voxling made in this conversation (``_note_made``)
        # The last email draft Voxling opened in this conversation: (skill, service, when). A later request to change
        # it changes that draft (``edit``) instead of opening a second one.
        self.last_mail: tuple[str, str, float] | None = None
        self.last_mail_files: set[str] = set()  # ... and the names of the files attached to it
        self._made_answered: set[bytes] = set()  # files.find calls the made files answered (a repeat searches the disk)
        # The Word document made in this conversation (``same_document``): its name in Word, when, and the request
        # (``DraftTracker``) that made it or last changed it.
        self.last_doc: dict[str, Any] | None = None
        # The charts made in this conversation (``same_chart``): workbook, sheet, data, name, when, and the request.
        self.charts: list[dict[str, Any]] = []
        # The pages and tabs web.open opened in this conversation (``SkillContext.opened_tabs``).
        self.opened_tabs: dict = {}
        # What was read in this conversation and the addresses found in it (``address_question``).
        self.trail = addresses.Trail()
        # The calls of the latest request that worked and read themselves back (``_repeat_done``).
        self._worked: dict[tuple[str, str], tuple[DraftTracker, dict, dict]] = {}

    # ------------------------------------------------------------------ the request now

    @property
    def drafts(self) -> DraftTracker:
        """The user's request now; inside a running job, the request that job works for."""
        job = _WORKING_FOR.get()
        return job[1] if job is not None and job[0] is self else self._drafts

    @drafts.setter
    def drafts(self, value: DraftTracker) -> None:
        self._drafts = value
        if self._meanwhile:  # the user stopped, or asks for something else: what was kept going for a question ends
            self.stop_meanwhile("another request", keep=value)

    def meanwhile(self, task: Any) -> None:
        """A skill goes on working after its call returned to ask the user something (``chains._prepare``: the
        stories are found, read and summarised while "where should I save them?" is open). The runner holds that
        task for the request it belongs to and ends it when the user stops, the conversation ends, or they ask for
        something else; the answer to the question leaves it running."""
        self._meanwhile = [(t, d) for t, d in self._meanwhile if not t.done()] + [(task, self.drafts)]

    def stop_meanwhile(self, why: str = "stopped", *, keep: DraftTracker | None = None) -> int:
        """End the work kept going behind a question (``meanwhile``). ``keep``: the request now; work that is for
        it stays (the same request with its answer: the voice's, or typed after it). Returns how many ended."""
        left, ended = [], 0
        for task, drafts in self._meanwhile:
            if task.done():
                continue
            if keep is not None and _same_request(drafts, keep):
                left.append((task, drafts))
                continue
            task.cancel()
            ended += 1
        self._meanwhile = left
        if ended:
            log.info("skills: the work behind a question ended (%s; %d task%s)", why, ended, "" if ended == 1 else "s")
        return ended

    @property
    def lines(self) -> tuple[str, ...]:
        """What the user said for the request now, line by line, the newest last. ``heard`` too: a line said while a job runs
        is no part of that job's request until the job takes it up, but the live model's own steps are to follow it."""
        lines = tuple(getattr(self.drafts, "lines", None) or ())
        job, heard = _WORKING_FOR.get(), DraftTracker(self.heard).request if self.heard else ""
        return lines if not heard or lines[-1:] == (heard,) or job is not None and job[0] is self else (*lines, heard)

    def working_for(self, drafts: DraftTracker) -> None:
        """This task (a job's own) works for ``drafts`` until it ends, whatever the user says meanwhile."""
        _WORKING_FOR.set((self, drafts))

    # ------------------------------------------------------------------ what exists

    @property
    def registry(self) -> dict[str, Skill]:
        if self._registry is not None:
            return self._registry
        connected = _connected_skills()
        return {**load_all(), **connected} if connected else load_all()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "skills_enabled", True))

    def names(self) -> list[str]:
        """The skills named to the model. A connected app's tools beyond a bounded few are left out
        (``offered`` False) but stay callable: mcp.tools finds them, mcp.call runs them."""
        if not self.enabled:
            return []
        return sorted(n for n, s in self.registry.items() if getattr(s, "offered", True))

    def catalogue(self, budget: int | None = None) -> str:
        """Built-in skills by group, then the apps connected through their own MCP servers
        (one short line each; ``mcp.tools`` gives the details)."""
        if not self.enabled:
            return ""
        registry = self.registry
        own = {k: v for k, v in registry.items() if getattr(v, "group", "") != "mcp"}
        text = catalogue(own, budget=budget)
        if len(own) != len(registry):
            from ..connections.skills import catalogue as connections_catalogue

            extra = connections_catalogue(registry)
            if extra:
                text = f"{text}\n{extra}" if text else extra
        return text

    def _skill(self, name: str) -> Skill | None:
        """The skill called ``name``: a registered one, or while "Undo that" runs, an undo step."""
        skill = self.registry.get(name)
        if skill is None and isinstance(name, str) and name.startswith("undo."):
            from .undo import UNDO_SKILLS, UNDOING

            if UNDOING.get():
                skill = UNDO_SKILLS.get(name)
        return skill

    def describe(self, name: str, args: Any) -> str:
        """The skill's own sentence for a call, or its name when it cannot say."""
        skill = self._skill(name)
        if skill is None or not isinstance(args, dict):
            return name
        try:
            return " ".join(str(skill.describe(args)).split())[:200] or name
        except Exception:
            return name

    def time_limit(self, name: str) -> float | None:
        """How long a call of this skill may run (seconds), or None for an unknown skill."""
        skill = self.registry.get(name)
        return self._timeout(skill) if skill is not None else None

    def _timeout(self, skill: Skill) -> float:
        own = getattr(skill, "timeout_s", None)
        if isinstance(own, (int, float)) and not isinstance(own, bool) and own > 0:
            return float(own)
        return GROUP_TIMEOUT_S.get(skill.group, DEFAULT_TIMEOUT_S)

    def _confirmations(self) -> bool:
        value = getattr(self.settings, "confirmations", None)
        if value is None:
            value = getattr(self.gate, "confirmations", True)
        return bool(value)

    # ------------------------------------------------------------------ one call

    async def read_only(self, name: str, args: dict) -> SkillResult | None:
        """Run a skill that only reads, for the look at the end of a job (``end_state``): no question, no receipt, no
        line in the record. None for any other skill, or one that is not there."""
        from ..brain.evidence import READ_ONLY_SKILLS

        skill = self.registry.get(name) if name in READ_ONLY_SKILLS else None
        if skill is None:
            return None
        ctx = SkillContext(settings=self.settings, secrets=self.secrets, mode="background", home=self.home)
        return await skill.run(args, ctx)

    def _in_order(self) -> list[str]:
        said = getattr(self.drafts, "in_order", None)
        return said() if callable(said) else list(self.lines)

    async def final_look(self, steps: list, *, request: str = "", also: str = "", since: float = 0.0) -> Any:
        """``end_state.look`` at what these steps made, compared with the request."""
        from . import end_state

        drafts = self.drafts  # its counts follow the user's changes line by line; its words in one piece do not tell those
        mine = {"asked": drafts.asked, "how": drafts.spread, "lines": self._in_order()} if request and request == getattr(drafts, "request", "") else {}
        return await end_state.look(steps, request=request, also=also, call=self.read_only, since=since, **mine)

    async def _repeat_done(self, name: Any, args: Any, out: dict, mode: str) -> dict:
        """The same call again in one request, refused or failed because what it makes is there: done, not a failure.

        Only when the first one worked and read itself back, and a reading now finds it still there; a repeat whose
        own read-back saw no change stays a failure."""
        drafts = self.drafts
        if mode not in ("background", "drive") or not getattr(drafts, "request", "") or not isinstance(out, dict):
            return out
        key = (str(name), json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
        if out.get("ok") and out.get("status") == DONE:
            if out.get("verified") is True:
                if self._worked and next(iter(self._worked.values()))[0] is not drafts:
                    self._worked.clear()
                self._worked[key] = (drafts, out, parse_args_text(args)[0] if not isinstance(args, dict) else args)
            return out
        earlier = self._worked.get(key)
        if (earlier is None or earlier[0] is not drafts or out.get("status") not in (REFUSED, FAILED)
                or out.get("verified") is False):
            return out
        from . import end_state

        before = earlier[1]
        step = end_state.Step(str(before.get("skill") or name), earlier[2] if isinstance(earlier[2], dict) else {}, before)
        if await end_state.read_again(step, self.read_only, 0.0) is not True:
            return out
        log.info("skill %s: the same call again in this request, and what it made is there: done", step.name)
        return {**before, "already_there": True, "summary": (
            f"Already there: this same call worked earlier in this request, and what it made is still there. Nothing "
            f"was done twice; this step is done. {before.get('summary') or ''}").strip()}

    async def _nested(self, name: str, args: Any, *, mode: str, confirm: Confirm | None) -> dict:
        """One step of a whole-job skill (``STEP``): its own sentence goes out as real progress first
        (``skills.progress``: above the orb, and to the live model for a job), then it runs as any call."""
        from . import progress

        progress.step(self.describe(name, args))
        token = _NESTED.set(True)
        try:
            return await self.call(name, args, mode=mode, confirm=confirm)
        finally:
            _NESTED.reset(token)

    async def call(self, name: str, args: Any, *, mode: str, confirm: Confirm | None = None) -> dict:
        """Run one call and return ``SkillResult.for_model()`` plus ``skill``, ``risk`` and ``status``.

        Never raises, except ``CancelledError`` (Esc twice, the conversation ending)."""
        started = time.perf_counter()
        level = "-"
        known = isinstance(name, str) and name in self.registry
        out: dict | None = None
        unasked: list = []
        token = _UNASKED.set(unasked)
        allowed: dict = {}
        allowed_token = _STANDING.set(allowed)
        info: dict = {"fixes": [], "problems": [], "args": None}
        info_token = _ARGS_INFO.set(info)
        job = save_place.JOB.set(getattr(self.drafts, "save", None))
        step = STEP.set(lambda n, a: self._nested(n, a, mode=mode, confirm=None if QUIET.get() else confirm))
        held = MEANWHILE.set(self.meanwhile)
        ask = ASK.set(None if confirm is None or QUIET.get() else
                      lambda skill, title, detail: self._ask_more(skill, title, detail, confirm))
        try:
            out = await self._call(name, args, mode, confirm)
            out = await self._repeat_done(name, args, out, mode)
            out = self._standing_told(out, allowed)
            level = out.get("risk") or "-"
            if info["fixes"]:  # a copy (a result may be kept for a repeat call); its undo steps move with it
                undo = self._undo_for.pop(id(out), None)
                out = {**out, "args_note": fixes_note(info["fixes"])}
                if undo is not None:
                    self._undo_for[id(out)] = undo
            self._saved(name, args if info["args"] is None else info["args"], out)
            save_place.note_earlier(self.opened_tabs)
            self._note_made(out.get("skill") or name, args if info["args"] is None else info["args"], out)
            used = args if info["args"] is None else info["args"]
            self._note_doc(str(out.get("skill") or name or ""), out, parse_args_text(used)[0])
            self._note_did(str(out.get("skill") or name or ""), parse_args_text(used)[0], out)
            self._note_read(str(out.get("skill") or name or ""), parse_args_text(used)[0], out)
            self._count_note(name, out, parse_args_text(used)[0])
            return out
        except asyncio.CancelledError:
            out = {"status": "cancelled"}
            raise
        except Exception as exc:  # a bug here must never reach the event loop
            log.warning("skill runner failed: %s at %s", type(exc).__name__, _where(exc))
            out = self._result(str(name), "-", FAILED, SkillResult(
                False, "It failed because of a problem inside Voxling.", error=INTERNAL_ERROR))
            return out
        finally:
            self._release_chart(info.get("chart_slot"))
            ASK.reset(ask)
            MEANWHILE.reset(held)
            STEP.reset(step)
            save_place.JOB.reset(job)
            _UNASKED.reset(token)
            _STANDING.reset(allowed_token)
            _ARGS_INFO.reset(info_token)
            undo = self._undo_for.pop(id(out), None) if out is not None else None
            self._note(name, args if info["args"] is None else info["args"], out, undo, unasked=bool(unasked),
                       standing_ran=allowed.get("ran"))
            took = time.perf_counter() - started
            status = (out or {}).get("status", FAILED)
            ok = status in (DONE, PRACTICE)
            said = "ok" if ok and status == DONE else "ok (practice)" if ok else f"failed ({status})"
            if status == INVALID and info["problems"]:  # which field, and what kind of problem: never its value
                said = "failed (invalid: " + ", ".join(
                    f"{_log_field(field)} {problem}" for field, problem in info["problems"][:3]) + ")"
            if info["fixes"]:
                said += "; fixed: " + fixes_log(info["fixes"])
            log.info("skill %s: risk %s, %.2f s, %s", (out or {}).get("skill", name) if known else "unknown", level, took,
                     said)

    def _event_words(self, name: str, args: dict) -> dict:
        """A calendar call's day and time from the user's own words: when the model left them out (on 21 Dec
        web.calendar came without its date), or gave another start than the one plain time the user said outright.
        Raises ``WhenAsk`` when the words have two meanings, or they and the model give different times and neither
        is clearly right: the user is asked, a right time is never replaced by a wrong one."""
        from . import events
        from .when import WhenAsk, WhenError, parse_when, question

        drafts = self.drafts
        last = getattr(self, "_when_asked", None)
        if last and last[0] is not drafts:
            self._when_heard.update(last[2])
        heard = getattr(drafts, "request", "") or ""
        if heard and name == "office.calendar_event" and args.get("app") in (None, "", "auto"):
            # "my Gmail calendar" with Teams in front: Google Calendar
            named = events.named_last(self.lines, heard, str(args.get("title") or ""))
            if named:
                args["app"] = named
        title = " ".join(str(args.get("title") or "").casefold().split())
        now = events.NOW()
        words = _time_words(drafts, heard, str(args.get("when") or ""), now)
        if len(title) > 2:  # without the event's name: "called Monday review" is no day
            words = re.sub(rf"(?<!\w){re.escape(title)}(?!\w)", " , ", words)
        said = unclear = None
        try:
            said = parse_when(words, now) if words.strip() else None
        except WhenAsk as exc:
            unclear = exc
        except Exception:  # noqa: BLE001 - WhenError, or words the parser trips on: the model's reading stands
            pass
        plain = said is not None and said.sure and _said_time(words) == f"{said.start:%H:%M}"  # one day, one time
        if name == "web.calendar":
            if plain and args.get("action", "create") == "create" and not (args.get("date") and args.get("start")):
                args.setdefault("action", "create")
                args.setdefault("date", f"{said.start:%Y-%m-%d}")
                args.setdefault("start", f"{said.start:%H:%M}")
                if said.said_length and "duration" not in args:
                    args["duration"] = int((said.end - said.start).total_seconds() // 60)
                log.info("skill web.calendar: the day or time missing from the call came from the user's words")
            return args
        given = str(args.get("when") or "").strip()
        mine = doubt = None
        try:
            mine = parse_when(given, now, args.get("duration")) if given else None
        except WhenAsk as exc:
            doubt = exc
        except Exception:  # noqa: BLE001 - the skill says what is wrong with it
            pass
        if mine is not None and said is not None and mine.start == said.start:
            self._say_day_first(said if said.interpreted else mine)
            return args
        if plain and (mine is None or not said.interpreted):
            self._say_day_first(said)
            log.info("skill office.calendar_event: the day and time %s from the user's words",
                     "were missing; taken" if not given else "differ from the call's; taken")
            args["when"] = f"{said.start:%Y-%m-%d %H:%M}"
            if said.said_length:
                args["duration"] = int((said.end - said.start).total_seconds() // 60)
            return args
        ask: WhenError | None = None
        if mine is not None and said is not None and said.sure and (
                plain or (said.start.date() != mine.start.date() and not getattr(drafts, "calendar_edit", False))):
            both = tuple(sorted((said.start, mine.start)))
            ask = WhenAsk("The user's words and the call give different times.", "two", both)
        elif unclear is not None and unclear.kind == "left":
            # The model worked out a date from words Voxling could not read: check it, unless the rest agrees.
            if mine is not None and re.match(r"\d{4}-\d", given) and given[:10] not in heard and (
                    unclear.reading is None or unclear.reading.start != mine.start):
                ask = WhenAsk("Voxling could not read all of the user's words for the day and time.", "check",
                              (mine.start,))
        elif unclear is not None and (unclear.kind != "past" or mine is None or mine.start < now
                                      or mine.start.time() == unclear.options[0].time()):
            ask = unclear
        before = getattr(self, "_when_asked", None)  # (the request, the question) asked last
        if ask is not None and before and before[0] is not drafts and before[1] == question(ask):
            ask = None  # the user has answered this question, in the same words again: the model's reading stands
        ask = ask or doubt
        if ask is None and before and before[0] is drafts and mine is not None:
            ask = WhenAsk("The user has not answered yet.", "check", (mine.start,))  # the model answered itself
        if ask is not None:
            raise ask
        if mine is not None:
            self._say_day_first(mine)
        return args

    def _time_chosen(self, args: dict) -> dict:
        """The call after the user's answer to "Friday 25 December or Friday 1 January?": what they chose holds for the same
        words from now on (23 Dec 2026: "next Friday at 7" for Teams, and a minute later for Google Calendar)."""
        from . import events
        from .when import WhenError, parse_when

        asked = self._when_asked
        if asked is not None and asked[0] is not self.drafts and asked[2]:
            try:
                start = parse_when(str(args.get("when") or ""), events.NOW()).start
            except (WhenError, ValueError):
                return args
            if start in asked[2]:
                self._when_chosen[asked[1]] = start
        return args

    def _answered_already(self, ask: Any) -> Any:
        """The start the user chose when this very question was asked before, or None."""
        from .when import question

        return self._when_chosen.get(question(ask)) if ask.kind == "two" else None

    def _say_day_first(self, w: Any) -> None:
        """Words that had to be worked out ("next week Tuesday", "tonight at 12"): the user hears the exact day and time
        and says yes before anything is saved. Plain words ("tomorrow at 4pm") are never asked about, nor is a time that
        an answered question already named."""
        from .when import WhenAsk

        if not w.interpreted or w.start in self._when_heard:
            return
        lasts = f" It lasts {int((w.end - w.start).total_seconds() // 60)} minutes: give that duration again." \
            if w.said_length else ""
        raise WhenAsk(f"The day was worked out from the user's words ({w.interpreted}).{lasts}", "check", (w.start,))

    def _ask_when(self, name: str, ask: Any) -> dict:
        """Nothing is made: the user is asked for the day and time."""
        from .when import question

        text = question(ask)
        self._when_asked = (self.drafts, text, tuple(ask.options or ()))
        log.info("skill %s: the day or time was not sure (%s): asking", name, ask.kind)
        return self._result(name, "-", ASKING, SkillResult(
            False, f"Not done and nothing was opened. {ask} Ask the user exactly this one short question, in their "
            f"language: \"{text}\" Never choose for them. After their answer call {name} again with when set to the "
            "exact day and time they chose, as YYYY-MM-DD HH:MM.",
            {"opened": False, "saved": False, "ask_user": True, "reason": "when", "question": text}, error=text))

    # ------------------------------------------------------------------ one thing for each item (``one_each``)

    def _note_did(self, name: str, args: Any, out: dict) -> None:
        """Keep the steps that tell what the request's items are and which document holds which."""
        did = getattr(self.drafts, "did", None)
        if did is None or name not in one_each.TELL or not getattr(self.drafts, "request", ""):
            return
        from .end_state import Step

        did.append(Step(name, args if isinstance(args, dict) else {}, out))
        del did[:-60]

    @staticmethod
    def _where_said(args: dict, ctx: SkillContext, mode: str) -> dict:
        """A new document given only a file name goes where the user said ("on my desktop"), as with office.word_many;
        without a place in their words it goes in Documents, as before."""
        job = save_place.current_job()
        path = str(args["path"]).strip()
        if job is None or re.search(r"[\\/:]", path) or not (job.folder or job.heard or job.places()):
            return args
        try:
            return {**args, "path": str(save_place.resolve(ctx, path, kind="document", exts=("docx", "pdf"), default_ext="docx",
                                                           mode=mode))}
        except (save_place.NeedPlace, save_place.PlaceRefused):
            return args  # nothing clear was said: the skill's own rule

    def _several_in_one(self, name: str, args: dict) -> dict | None:
        """The user wants a document for each item, and this call puts several of them in one: not made, and the call that
        makes them all is named. None: go on. What only looks like it is held once; the same call again makes it."""
        drafts = self.drafts
        n, how = (getattr(drafts, "asked", None) or {}).get("documents", 0), getattr(drafts, "spread", None)
        if n < 2 or how is None or how.kind != EACH or how.also_one or _NESTED.get():
            return None
        many = name in ("office.word_many", "web.articles_to_docs")
        specs = [d for d in args.get("documents") or [] if isinstance(d, dict)] if many else [args]
        if not specs or len(specs) >= n:
            return None
        items = one_each.known_items(drafts.did).of(n)
        docs = one_each.made(drafts.did, items, n, drafts.request)
        if len([d for d in docs if not d.several]) >= n:
            return None  # they all have theirs: this one comes on top
        sure, holds = "", 0
        for spec in specs:
            sure, holds = one_each.holds_several(spec, items, n, drafts.request)
            if not sure and name == "office.word_append" and one_each.adds_another(
                    spec, str(args.get("document") or (self.last_doc or {}).get("name") or ""), docs, items):
                sure, holds = one_each.SURE, 2
            if sure == one_each.SURE or sure and not many:
                break
        else:
            return None
        again = ""
        if sure != one_each.SURE:
            mark = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False, default=str).encode()).digest()
            if mark in drafts.held_docs:
                return None
            drafts.held_docs.add(mark)
            again = " If this really is ONE of them (its parts are about the same item), send the same call again."
        stories = any(x.url for x in items)
        texts = "office.word_many once, with documents: one {title, paragraphs} for each item"
        call = (f"web.articles_to_docs with count {n} (it reads the pages, writes the summaries and makes every document), or {texts}"
                if stories and holds < n else texts + (", with the texts you have just written" if holds >= n else ""))
        ask = ""
        if how.loose and not again:  # nobody said "separate": the way out, so a wrong count can't end the job
            ask = (f" The user did not say \"separate\": the {n} was worked out from \"each\". If their words ask for ONE document, do not send "
                   f"this again: ask them \"One Word document with all {n}, or a separate one for each?\" and nothing else. Their answer decides, "
                   "and then this call is accepted for one.")
        log.info("skill %s: not made: %d documents are asked for, one for each, and this one holds %s", name, n,
                 f"{holds} of them" if again == "" else "as many parts")
        return self._result(name, "-", REFUSED, SkillResult(
            False, f"Not made, and nothing changed: the user asked for {n} Word documents, one for each, and this puts "
            f"{holds} of them in one. Make all {n} now: {call}.{again}{ask}", {"one_each": True, "asked": n, "holds": holds},
            error=SEVERAL_IN_ONE))

    def _count_note(self, name: Any, out: dict, args: Any = None) -> None:
        """The request asked for N of something (documents, tabs, summaries) and this call makes them: say how
        many of the N this request has made so far, so the model goes on, or says so, instead of "done"."""
        try:
            drafts = self.drafts
            asked = getattr(drafts, "asked", None) or {}
            skill = str(out.get("skill") or name or "")
            if not asked or out.get("status") != DONE:
                return
            data = out.get("data") if isinstance(out.get("data"), dict) else {}
            notes, short = [], False
            for kind, n in asked.items():
                label, skills = _COUNTED[kind]
                if skill not in skills:
                    continue
                keys = _made_keys(kind, skill, data, args)
                if not keys and not (skill == "web.articles_to_docs" and _job_touches(kind, data)):
                    continue
                if kind == "documents" and drafts.spread.kind == EACH:  # one that holds several is the document of none
                    items = one_each.known_items(drafts.did).of(n)
                    several = {d.path.casefold() for d in one_each.made(drafts.did, items, n, drafts.request) if d.several}
                    keys = [k for k in keys if k not in several]
                have = drafts.counted.setdefault(kind, set())
                have.update(keys)
                m = len(have)
                if m < n:
                    short = True
                    same = " (the same call again makes only those)" if kind not in ("slides", "sheets", "emails") else ""
                    notes.append(f"{n} {label} asked, {m} made so far in this request: {n - m} still missing. "
                                 f"Make the missing ones{same}, or tell the user "
                                 f"which could not be made and why; never say all {n} are done.")
                else:
                    notes.append(f"{n} {label} asked, {m} made: that count is complete.")
            if notes:
                out["count_check"] = " ".join(notes)
                if short:
                    out["count_short"] = True
                out["summary"] = f"{out.get('summary') or ''} Count: {out['count_check']}".strip()
                log.info("count check: %s %s", skill, "; ".join(
                    f"{k} {len(drafts.counted.get(k, ()))} of {n}" for k, n in asked.items()))
        except Exception:  # noqa: BLE001 - never break a call that worked
            log.debug("the count check failed", exc_info=True)

    @staticmethod
    def _saved(name: Any, args: Any, out: dict) -> None:
        """A file the call saved: the model tells the user where (the receipt shows it with Open folder). A file
        it read or opened is kept for "the same folder as that file"."""
        try:
            parsed, _error = parse_args_text(args)
            save_place.note_result(str(out.get("skill") or name or ""), parsed or {}, out)
            where = save_place.saved_where(str(out.get("skill") or name or ""), out)
            data = out.get("data")
            if where and isinstance(data, dict) and "saved_to" not in data:
                data["saved_to"] = where
                out["summary"] = (f"{out.get('summary') or ''} Tell the user where it was saved, by folder and "
                                  f"file name: {where}").strip()
                asked = save_place.asked_instead(parsed, where)
                if asked:
                    data["asked_path"] = asked
                    out["summary"] += f" That is not where this call said ({asked}): never say it is there."
        except Exception:  # noqa: BLE001 - never break a call that worked
            log.debug("noting where a call saved failed", exc_info=True)

    def _note_made(self, name: Any, args: Any, out: dict) -> None:
        """Remember a file or document the call made, for the rest of the conversation: files.find looks there
        first, and an attachment given by the bare name of one of them means it."""
        try:
            name = str(name or "")
            if out.get("status") != DONE or not (name in save_place.SAVERS or name in _MAKERS):
                return
            data = out.get("data") if isinstance(out.get("data"), dict) else {}
            parsed, _error = parse_args_text(args)
            parsed = parsed or {}
            kind = _MAKERS.get(name) or _MAKERS.get(name.rsplit("_", 1)[0] + "_new", ("", "", ""))
            app, ext, key = kind
            paths = [data.get("path")] + list(data.get("paths") or [])
            saved = [str(p) for p in paths if isinstance(p, str) and Path(p).is_absolute() and Path(p).suffix]
            if key and any(Path(p).suffix.lower() != ".pdf" for p in saved):  # saved now (a PDF of it is not that)
                named = str(parsed.get(key) or "")
                for m in reversed(self.made):
                    if not m["path"] and m["app"] == app and (not named or m["name"] == named):
                        self.made.remove(m)
                        break
            title = ""
            if name == "office.ppt_new" and isinstance(parsed.get("slides"), list) and parsed["slides"]:
                first = parsed["slides"][0]
                title = str(first.get("title") or "") if isinstance(first, dict) else ""
            elif name == "office.word_new":
                title = str(parsed.get("title") or "")
            title = " ".join(title.split())[:80]
            for path in saved:
                self.made = [m for m in self.made if m["path"].casefold() != path.casefold()]
                self.made.append({"path": path, "name": Path(path).name, "app": app, "ext": Path(path).suffix[1:],
                                  "title": title})
            doc = str(data.get(key) or "") if key else ""
            if not saved and doc and name in _MAKERS:
                self.made.append({"path": "", "name": doc, "app": app, "ext": ext, "title": title})
            del self.made[:-MADE_KEPT]
        except Exception:  # noqa: BLE001 - never break a call that worked
            log.debug("noting a made file failed", exc_info=True)

    def _note_saved_first(self, saved: Any) -> None:
        """Documents the mail skills saved while preparing (an attachment named after one never saved): no longer
        never saved, and now files Voxling made."""
        for item in saved if isinstance(saved, list) else []:
            try:
                doc, path = str(item[0]), str(item[1])
            except (TypeError, IndexError):
                continue
            old = next((m for m in self.made if not m["path"] and m["name"] == doc), None)
            if old is not None:
                self.made.remove(old)
            if self.last_doc and self.last_doc.get("name") == doc:
                self.last_doc = {**self.last_doc, "name": Path(path).name}  # Word calls it by its file name now
            self.made = [m for m in self.made if m["path"].casefold() != path.casefold()]
            self.made.append({"path": path, "name": Path(path).name, "app": old["app"] if old else "",
                              "ext": Path(path).suffix[1:], "title": old["title"] if old else ""})
        del self.made[:-MADE_KEPT]

    def _made_find(self, args: dict, folder_given: bool) -> tuple[list[dict], list[dict]]:
        """The files and never-saved documents Voxling made in this conversation that a files.find call asks for:
        by name (the file name, or a document's title) and extensions, inside the folder asked; never for text,
        folders or the current File Explorer folder."""
        if args.get("text") or args.get("scope") or args.get("kind") == "folder" or not self.made:
            return [], []
        pattern = str(args.get("name") or "").strip()
        exts = {str(e).strip().lower().lstrip(".") for e in args.get("extensions") or []} - {""}
        if not pattern and not exts:
            return [], []
        from .files import _name_matcher

        match = _name_matcher(pattern)
        root = str(args.get("folder") or "")
        saved: list[dict] = []
        unsaved: list[dict] = []
        for m in reversed(self.made):  # newest first
            if exts and m["ext"].lower() not in exts:
                continue
            names = [m["name"]] + ([f"{m['title']}.{m['ext']}"] if m["title"] else [])
            if not m["path"]:
                names.append(f"{m['name']}.{m['ext']}")
            if pattern and not any(match(n) for n in names):
                continue
            if m["path"]:
                p = Path(m["path"])
                if root and not _inside(p, root):
                    continue
                if p.is_file():
                    saved.append(m)
            elif not folder_given:
                unsaved.append(m)
        return saved, unsaved

    def _made_answer(self, args: dict, saved: list[dict], unsaved: list[dict]) -> dict:
        """files.find's result from the files Voxling made in this conversation (the disk is not searched)."""
        import datetime as _dt

        matches = []
        for m in saved:
            st = Path(m["path"]).stat()
            matches.append({"path": m["path"], "kind": "file", "size": int(st.st_size),
                            "modified": _dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
        parts = []
        if matches:
            n = len(matches)
            parts.append(f"Found {n} file{'s' if n != 1 else ''} Voxling made in this conversation that match: "
                         + "; ".join(m["path"] for m in matches) + ". Use this full path (to attach it: attachments).")
        for m in unsaved:
            save = {"PowerPoint": "office.ppt_save", "Word": "office.word_save", "Excel": "office.excel_save"}.get(
                m["app"], "its save skill")
            doc, app, title = m["name"], m["app"], m["title"]
            about = f' ("{title}")' if title else ""
            parts.append(f"{doc}{about}, which Voxling made in this conversation, is open in {app} and was "
                         f'never saved, so it is in no folder. To attach it, put "{doc}" in attachments '
                         f"(web.mail_with_files, web.mail_draft or office.outlook_draft): Voxling saves it first. To "
                         f"save it: {save} with its name.")
        parts.append("The disk was not searched: if the user means another file, call files.find again with the "
                     "same arguments.")
        data: dict[str, Any] = {"folder": str(args.get("folder") or ""), "matches": matches, "count": len(matches),
                                "scanned": 0, "complete": True, "stopped": None, "source": "made"}
        if unsaved:
            data["open_unsaved"] = [{"name": m["name"], "app": m["app"], "title": m["title"]} for m in unsaved]
        log.info("files.find: answered by the files Voxling made in this conversation (%d file(s), %d not saved)",
                 len(matches), len(unsaved))
        return self._result("files.find", "safe", DONE, SkillResult(True, " ".join(parts), data))

    def _note(self, name: Any, args: Any, out: dict | None, undo: list[dict] | None, *, unasked: bool = False,
              standing_ran: tuple[str, str] | None = None) -> None:
        """Put a finished call in the receipt of the job it belongs to (``voxling.brain.receipt``)."""
        from ..brain.receipt import CURRENT

        ledger = CURRENT.get()
        if ledger is None or not out or out.get("status") in ("cancelled", ASKING) or out.get("already_there"):
            return  # a call that only asked where to save did nothing yet, a repeat did nothing more
        try:
            skill = str(out.get("skill") or name or "")
            parsed, _error = parse_args_text(args)
            known = self._skill(skill)
            ledger.skill(skill, self.describe(skill, parsed or {}), out, undo,
                         read_only=bool(getattr(known, "read_only", False)) or skill.startswith("undo.")
                         or out.get("read_only") is True,
                         unasked=unasked, standing=standing_ran)
        except Exception:  # noqa: BLE001 - the receipt must never break a call
            log.debug("noting a skill call for the receipt failed", exc_info=True)

    @staticmethod
    def _result(name: str, level: str, status: str, res: SkillResult) -> dict:
        out = res.for_model()
        out["skill"] = name
        out["risk"] = level
        out["status"] = status
        if res.data.get("already_there") is True:
            out["already_there"] = True
        return out

    def _refuse(self, name: str, level: str, status: str, summary: str, error: str = "") -> dict:
        return self._result(name, level, status, SkillResult(False, summary, error=error or BAD_ARGS_ERROR))

    async def _call(self, name: Any, raw_args: Any, mode: str, confirm: Confirm | None) -> dict:
        name = str(name or "").strip()
        if not self.enabled:
            return self._refuse(name, "-", OFF, "Background skills are turned off in Settings > Safety. "
                                "Do it on the screen instead, or tell the user they can turn them on.", OFF_ERROR)
        skill = self._skill(name)
        if skill is None and name.startswith("mcp.") and name.count(".") >= 2 and self._registry is None \
                and mode in ("background", "drive") and await _reach_app(name.split(".")[1]):
            skill = self._skill(name)
        if skill is None and name.startswith("mcp.") and name.count(".") >= 2 and self._registry is None:
            from ..connections.skills import NOT_CONNECTED

            app = name.split(".")[1][:30]
            return self._refuse(name, "-", UNKNOWN, f'"{app}" is not connected now, so its tools cannot be used. '
                                "Tell the user; they can connect it in Settings > Connections.",
                                fmt(NOT_CONNECTED, app=app))
        if skill is None:
            near = [n for n in sorted(self.registry) if n.split(".", 1)[0] == name.split(".", 1)[0]][:8]
            hint = f" Skills in that group: {', '.join(near)}." if near else ""
            return self._refuse(name, "-", UNKNOWN, f'There is no skill called "{name[:60]}".{hint}')
        info = _ARGS_INFO.get()
        if info is None:
            info = {"fixes": [], "problems": [], "args": None}
        args, error = parse_args_text(raw_args)
        if error or args is None:
            info["problems"].append(("args", NOT_JSON if NOT_JSON in error else BAD_LENGTH if "too long" in error else WRONG_TYPE))
            return self._refuse(name, "-", INVALID, f"{error} Nothing was done.")
        # Known other names of the skill's fields (file_path for path) are read as the real ones first, so
        # everything below, the safety checks and the user's approval included, sees what the model meant.
        args, info["fixes"], error = apply_aliases(name, skill.params or {}, args, info["problems"])
        if error:
            return self._refuse(name, "-", INVALID, f"{error} Nothing was done. "
                                f"{name}({args_hint(skill.params or {})})")
        drafts = self.drafts
        if name in ("office.ppt_new", "office.ppt_update"):
            args = dict(args)
            recent = self._last_deck if time.monotonic() - self._deck_time < 900 else ""
            if name == "office.ppt_new" and args.get("separate") is not True:
                # "Make it Arabic" in a new conversation: the deck from before is still open in
                # PowerPoint, so revise the active presentation rather than building a second one.
                open_deck = bool(drafts.deck_revision and not (drafts.deck_created or recent)
                                 and await asyncio.to_thread(self.powerpoint_open))
                if drafts.deck_revision and (drafts.deck_created or recent or open_deck):
                    name = "office.ppt_update"
                    skill = self.registry.get(name)
                    if skill is None:
                        return self._refuse(name, "-", UNKNOWN, "Cannot edit the existing presentation.")
                    args.pop("separate", None)
                    if drafts.deck_created or recent:
                        args.setdefault("presentation", drafts.deck_created or recent)
                elif drafts.deck_created:
                    # The same request made a deck already (often before its pictures were ready): put this
                    # call's slides into that deck rather than refusing, which left the job half done.
                    name = "office.ppt_update"
                    skill = self.registry.get(name)
                    if skill is None:
                        return self._refuse(name, "-", UNKNOWN, "Cannot edit the existing presentation.")
                    args.pop("separate", None)
                    args.setdefault("presentation", drafts.deck_created)
            if name == "office.ppt_update" and drafts.deck_revision and recent:
                args.setdefault("presentation", recent)
            theme = drafts.deck_theme
            if (not theme and name == "office.ppt_new" and not drafts.style_requested and "theme" not in args
                    and getattr(self.settings, "memory_enabled", False)):
                from ..brain.memory import read_preferences

                notes = await asyncio.to_thread(read_preferences)
                for note in reversed(notes.casefold().splitlines()):
                    if re.search(r"presentation|powerpoint|slide|deck|عرض|عروض|شرائح", note):
                        theme = _dark_theme(note)
                        break
            if theme and isinstance(args.get("theme", {}), dict):
                args["theme"] = {**theme, **args.get("theme", {})}
            if "rtl" not in args and isinstance(args.get("slides"), list):
                titles = " ".join(str(s.get("title", "")) for s in args["slides"] if isinstance(s, dict))
                if re.search(r"[\u0621-\u064a]", titles) and not re.search("[a-zA-Z]", titles):
                    args["rtl"] = True
        if name in ("office.ppt_new", "office.ppt_update", "images.generate") and isinstance(args, dict) \
                and ("for_deck" if name == "images.generate" else "image_layout") in ((skill.params or {}).get("properties") or {}):
            # "The text inside the picture", "the picture takes the whole slide": the user's own words choose how
            # a deck's pictures and words go together (30 Dec 2026: they were said and never reached the skill).
            args, put = deck_wishes.settle(name, args, self.lines or (getattr(drafts, "request", "") or "",),
                                             said=self._in_order())
            if put:
                log.info("%s: %s, as the user's words ask", name, put)
        same = False  # "the same event": its day and time are the ones of the event made last
        if name == "office.calendar_event" and isinstance(args, dict):
            from .calendar_check import same_event

            args, same = same_event(args, getattr(self.drafts, "request", "") or "", self.opened_tabs)
        if name == "office.calendar_event" and isinstance(args, dict):
            from .calendar_change import settle_action

            handed = getattr(self.drafts, "as_handed", None) if getattr(self.drafts, "unasked", None) else None
            request, lines = handed() if callable(handed) else (getattr(self.drafts, "request", "") or "", self.lines)
            args, unsaid = settle_action(args, request, self.opened_tabs, lines)
            if unsaid:
                return self._refuse(name, "-", INVALID, unsaid)
        # (deleting or changing an event: the words tell which one, or its new time; ``calendar_change`` reads them)
        if name in ("office.calendar_event", "web.calendar") and isinstance(args, dict) and not same \
                and args.get("action") not in ("delete", "change"):
            from .when import WhenAsk

            try:
                args = self._time_chosen(self._event_words(name, dict(args)))
            except WhenAsk as ask:
                before = self._answered_already(ask)
                if before is None:
                    return self._ask_when(name, ask)
                args = {**args, "when": f"{before:%Y-%m-%d %H:%M}"}
                log.info("skill %s: the user has answered which day they mean by these words: taken", name)
        settled = settle_args(skill, args, aliases=False)
        info["fixes"] = info["fixes"] + settled.fixes
        info["problems"].extend(settled.problems)
        args, error = settled.args, settled.error
        if error:
            # The whole summary and every argument with its type: the catalogue may have shortened them.
            hint = args_hint(skill.params or {})
            about = " ".join(str(skill.summary or "").split())
            return self._refuse(name, "-", INVALID, f"{error}{_field_help(skill, settled.problems)} Nothing was "
                                f"done. {name}({hint}): {about}")
        if info["fixes"]:
            info["args"] = args
        if name in one_each.WRITES and mode in ("background", "drive"):
            try:
                held = self._several_in_one(name, args)
            except Exception as exc:  # noqa: BLE001 - this check never keeps a document from being made
                log.warning("skill %s: the check for several items in one failed: %s at %s", name, type(exc).__name__, _where(exc))
                held = None
            if held is not None:
                return held
        rerouted = ""
        if name == "office.word_new":
            args = {k: v for k, v in args.items() if k != "document"}  # only Voxling names the document to replace
            redirect = self.same_document(args)
            if redirect is not None and self.registry.get(redirect[0]) is not None:
                rerouted, (name, args) = name, redirect
                skill = self.registry[name]
                info["args"] = args
                log.info("skill office.word_new: the Word document of this conversation is still the one meant: "
                         "%s it instead of making another", "adding to" if name == "office.word_append" else "replacing")
        chart_from: dict | None = None
        if name == "office.excel_chart" and mode != "dry-run":
            redirect = await self._chart_decision(args)
            if isinstance(redirect, dict):
                return redirect  # nothing to change, or this request's charts are all made: no more
            if redirect is None and getattr(drafts, "request", ""):
                # Held at once, before anything is awaited: a second call of the same turn (Gemini sends them in
                # parallel) sees this chart as made, and counts it.
                info["chart_slot"] = self._hold_chart(args)
            if redirect is not None and self.registry.get(redirect[0]) is not None:
                chart_from, (name, args) = args, redirect
                skill = self.registry[name]
                info["args"] = args
                log.info("skill office.excel_chart: a chart made in this conversation is the one meant: %s instead "
                         "of adding another", "arranging the charts" if name == "office.excel_charts_arrange"
                         else "changing it")
        if name == "office.excel_charts_arrange" and mode != "dry-run":
            laid, refused = self._arrange_layout(args, chart_from is not None)
            if refused is not None:
                return refused
            if laid is not args:  # the receipt says the layout used
                args = info["args"] = laid
        ctx = SkillContext(settings=self.settings, secrets=self.secrets, mode=mode, events=self.events,
                           home=self.home, made=tuple(m["path"] for m in self.made if m["path"]),
                           opened_tabs=self.opened_tabs, request=getattr(self.drafts, "request", "") or "", lines=self.lines)

        if mode not in ("background", "drive", "dry-run", "guide"):
            return self._refuse(name, "-", REFUSED, f'Not done: Voxling does not know the mode "{str(mode)[:20]}".',
                                fmt('Voxling does not know the mode "{mode}", so it will not act.', mode=str(mode)[:20]))
        if mode == "guide":
            what = self.describe(name, args)
            return self._refuse(
                name, "-", REFUSED,
                f"Not done: the mode is Show me how, where Voxling never does the job itself. Explain to the user "
                f"how they can do it themselves ({what}), step by step, pointing at the screen with draw. If they "
                "want it done for them, offer to switch to In the background.", GUIDE_ERROR)

        if name in ("office.word_save", "office.excel_save", "office.ppt_save") and not args.get("path") \
                and mode != "guide":
            # A document that was never saved has no file to save over (20 Dec: "Saves the changes over the Word file
            # on disk?" was asked for Document2, then it failed "never saved"). It is saved as a new file instead,
            # where this request's new files go: the place the user named ("on my desktop"), or the question.
            from .office import never_saved_file

            hit = await never_saved_file(name, args)
            if hit is not None:
                key, doc, file_name = hit
                args = {**args, key: doc, "path": file_name}
                info["args"] = args
                log.info("skill %s: the document was never saved; saving it as a new file", name)
        if name in ("office.word_save", "office.excel_save", "office.ppt_save") and args.get("path") \
                and mode not in ("guide", "dry-run"):
            # The document's own file, named in full ("save it to Downloads\\Calculations.xlsx", the file it was
            # opened from): saving there is saving in place, which asks nothing (office._save_risk).
            from .office import saves_over_itself

            if await saves_over_itself(name, args, ctx):
                args = {k: v for k, v in args.items() if k not in ("path", "format")}
                info["args"] = args
                log.info("skill %s: the path is the document's own file; saving it in place", name)
        if name == "office.word_new" and args.get("path") and mode in ("background", "drive") and not _NESTED.get():
            there = await asyncio.to_thread(self._where_said, args, ctx, mode)
            if there is not args:
                args = info["args"] = there
        if name in save_place.SAVERS:
            # Where a new file goes (Settings > General, "Ask me where to save each time"): decided once per
            # request, in the user's own folders only. A question for the user, or a refusal, runs nothing.
            given = args
            args, held = await save_place.settle(name, args, ctx, settings=self.settings, mode=mode)
            if held is None and args.get("path") != given.get("path"):
                info["args"] = args  # the receipt and the notes about this file name the path that is used
            if held is not None:
                status = ASKING if held.get("data", {}).get("needs_place") else DENIED
                return {**held, "skill": name, "risk": "-", "status": status}

        image_key = None
        if name == "images.generate" and mode != "dry-run":
            image_key = drafts.fingerprint(args)
            if image_key in drafts.images:
                return drafts.images[image_key] or self._refuse(
                    name, "-", REFUSED, "An image request may still complete. Check before requesting another.")
        folder_given = bool(args.get("folder")) if name == "files.find" else False
        prepare = getattr(skill, "prepare_fn", None)
        if prepare is not None:
            try:
                prepared = await asyncio.wait_for(prepare(args, ctx), self._timeout(skill))
            except asyncio.TimeoutError:
                return self._refuse(name, "-", TIMEOUT, "Voxling could not finish preparing that step in time.",
                                    TIMEOUT_ERROR)
            if isinstance(prepared, SkillResult):
                # An attachment that was never saved needs a place first: a question for the user, not a failure.
                asking = not prepared.ok and (prepared.data or {}).get("needs_place") is True
                return self._result(name, "-", ASKING if asking else FAILED, prepared)
            args = prepared
            self._note_saved_first(args.get(SAVED_FIRST_KEY))

        what = self.describe(name, args)
        risk = self._risk(skill, args, ctx)
        if risk.level == "safe" and not _NESTED.get():  # (a whole job's own steps use the addresses it found)
            why = next(filter(None, (self.address_question(u) for u in _addresses(args))), "")
            if why:
                risk = Risk("confirm", why, "privacy")
        # The user's own limits (one shared window, Settings > Apps) come before the skill's risk.
        limit = self._limits(name, args, mode)
        limit_asks = limit.decision == "confirm" and risk.level != "deny"
        if limit.decision == "deny":
            reason = limit.reason or N_("Voxling does not do that.")
            return self._refuse(name, "deny", DENIED, f"Refused, not done: {reason}", reason)
        if limit.decision == "confirm" and risk.level != "deny":
            reasons = (limit.reason, risk.reason) if risk.level == "confirm" and risk.reason else (limit.reason,)
            risk = Risk("confirm", join(*reasons), risk.kind if risk.level == "confirm" else "app",
                        permission=standing.ASK_FIRST.id)  # the user's own rule: it asks every time
        if mode == "dry-run":
            note = ""
            if risk.level == "deny":
                note = f" It would be refused: {risk.reason}"
            elif risk.level == "confirm" and self._standing_for(risk, limit_asks).run:
                note = " It would run without asking: the user allowed this kind of step."
            elif risk.level == "confirm":
                note = f" It would ask the user first: {risk.reason}"
            return self._result(name, risk.level, PRACTICE, SkillResult(
                True, f"Practice: nothing was done. It would: {what}.{note}", data={"practice": True}))

        if risk.level == "deny":
            reason = risk.reason or N_("Voxling does not do that.")
            return self._refuse(name, "deny", DENIED, f"Refused, not done: {reason}", reason)
        if name == "files.find" and risk.level == "safe" and limit.decision not in ("deny", "confirm"):
            # A file Voxling made in this conversation is answered at once: the whole disk took 10 s on the 19 Dec
            # PC to find nothing (a deck PowerPoint had open, never saved). The same call again searches the disk.
            key = hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).digest()
            if key not in self._made_answered:
                saved, unsaved = await asyncio.to_thread(self._made_find, args, folder_given)
                if saved or unsaved:
                    self._made_answered.add(key)
                    return self._made_answer(args, saved, unsaved)
        if risk.level == "confirm":
            verdict = await self._standing_now(risk, limit_asks)
            ask, category = (False, "") if verdict.run else self._question(skill, name, args, risk, limit_asks)
            if verdict.run:
                # A kind the user allowed for good, or numbers an earlier card of this request named: no question, and
                # the receipt says on what it ran, however the step ends.
                self._consent().ran(verdict.kind, verdict.scope, verdict.size, verdict.run)
                if verdict.run == "always":
                    standing.note_use(verdict.kind, verdict.size)
                ran = _STANDING.get()
                if ran is not None:
                    ran["ran"] = (verdict.run, verdict.kind.id)
                log.info("skill %s: no question (%s, %s)", name,
                         "a standing permission" if verdict.run == "always" else "this request's yes", verdict.kind.id)
            elif ask:
                if category:  # Allow everything or "Ask before risky actions" off, and this one is protected
                    from ..core.allow_all import note

                    risk = dataclasses.replace(risk, reason=note(category, risk.reason,
                                                                  confirmations_off=not self._allow_all()))
                if verdict.note:  # allowed for good, and asked all the same: the question says why
                    risk = dataclasses.replace(risk, reason=join(risk.reason, verdict.note))
                answer = await self._ask(skill, name, what, risk, confirm, args, verdict)
                if answer is not True:
                    return answer
                self._consent().ran(verdict.kind, verdict.scope, verdict.size, "asked")
            else:
                self._consent().ran(verdict.kind, verdict.scope, verdict.size, "asked")  # (a setting skipped the question)
                if self._allow_all():
                    held = _UNASKED.get()
                    if held is not None:
                        held.append(name)
        # Preparation and user confirmation can take seconds. Don't carry an
        # earlier operating mode or permission through a switch to rehearsal.
        if not self.enabled:
            return self._refuse(name, "-", OFF, OFF_ERROR, OFF_ERROR)
        current = getattr(self.settings, "mode", mode)
        if current == "guide":
            return self._refuse(name, "-", REFUSED, GUIDE_ERROR, GUIDE_ERROR)
        if current == "dry-run":
            return self._result(name, risk.level, PRACTICE, SkillResult(
                True, f"Practice: nothing was done. It would: {what}.", data={"practice": True}))
        if image_key is not None:
            if image_key in drafts.images:
                return drafts.images[image_key] or self._refuse(
                    name, "-", REFUSED, "An image request may still complete. Check before requesting another.")
            drafts.images[image_key] = None
            result = await self._run(skill, name, args, ctx, risk.level)
            drafts.images[image_key] = result
            return result
        if name == "office.ppt_new":
            if drafts.deck_pending or (drafts.deck_created and not args.get("separate")):
                return self._refuse(name, "-", REFUSED, "A presentation may already be open. Check it first.")
            drafts.deck_pending = True
        if name == "web.calendar":
            from .calendar_event import clock_time

            try:
                args["start"] = clock_time(args["start"])
            except ValueError as exc:
                return self._refuse(name, risk.level, INVALID, str(exc))
            if drafts.requested_time and drafts.requested_time != args["start"]:
                return self._refuse(name, risk.level, INVALID,
                                    f"The user's time was {drafts.requested_time}. Use it exactly, without "
                                    "subtracting the time zone offset. No event opened.")
            if args["action"] == "create":
                if drafts.calendar_edit:
                    return self._refuse(name, risk.level, INVALID,
                                        "For a correction use action=edit and update the existing event.")
                key = drafts.fingerprint(args)
                if key in drafts.calendar_drafts:
                    return drafts.calendar_drafts[key]
                result = await self._run(skill, name, args, ctx, risk.level)
                if result["ok"]:
                    drafts.calendar_drafts[key] = result
                return result
        deck = None
        if (name == "office.ppt_read" and args.get("path") and not args.get("presentation")
                and args.get("show", drafts.show_deck)):
            from .office import OfficeError, _PPT_READ_TYPES, _source_file

            # Validate the document type BEFORE requesting a shell launch. A
            # bare name must keep referring to the same file after focus moves.
            try:
                deck = await asyncio.wait_for(asyncio.to_thread(
                    _source_file, args["path"], ctx, _PPT_READ_TYPES, "PowerPoint"), self._timeout(skill))
            except OfficeError as exc:
                return self._refuse(name, risk.level, FAILED, str(exc.message), exc.message)
            except asyncio.TimeoutError:
                return self._refuse(name, risk.level, TIMEOUT, TIMEOUT_ERROR, TIMEOUT_ERROR)
            args["path"] = str(deck)
            if deck not in drafts.shown:
                opened = await self.call("files.open", {"path": str(deck)}, mode=mode, confirm=confirm)
                if opened["status"] != DONE:
                    return {**opened, "skill": name}
                drafts.shown[deck] = bool(opened.get("data", {}).get("foreground"))
        if name in ("office.outlook_draft", "web.mail_draft") and not args.get("edit") and self._same_mail(name, args):
            log.info("skill %s: the draft from this conversation is open and the request changes it: editing it",
                     name)
            args["edit"] = True
            had = set(self.last_mail_files)
            rest = [f for f in args.get("attachments") or [] if Path(str(f)).name.casefold() not in had]
            if rest:
                args["attachments"] = rest
            else:
                args.pop("attachments", None)  # already attached to that draft: never twice
        if name in ("office.outlook_draft", "web.mail_draft") and args.get("edit"):
            out = await self._run(skill, name, args, ctx, risk.level)
            if out["ok"] and self.last_mail is not None:
                self.last_mail = (self.last_mail[0], self.last_mail[1], time.monotonic())
                self.last_mail_files |= {Path(str(f)).name.casefold() for f in args.get("attachments") or []}
            return out
        if name in ("office.outlook_draft", "web.email", "web.mail_draft"):
            if drafts.uncertain:
                return self._refuse(name, risk.level, REFUSED,
                                    "A draft may already be open. Check it with the user before trying again.")
            if drafts.read_document and not str(args.get("body") or "").strip() and not args.get("attachments"):
                return self._refuse(name, risk.level, INVALID,
                                    "No window was opened. Provide the full summary in the body field and "
                                    "include the subject in the same call. Omit recipients the user did not name.")
            key = drafts.fingerprint(args)
            if key in drafts.opened:
                return self._result(name, risk.level, DONE, SkillResult(
                    True, "This draft was already opened for review. No second email was created or sent.",
                    {"already_opened": True}))
            # A model can rephrase the same summary when switching from a
            # direct call to the declared tool. Do not claim the new wording
            # was applied or open another unaddressed copy of this document.
            summary = drafts.read_document and not any(args.get(field) for field in ("to", "cc", "bcc", "attachments"))
            if summary and drafts.opened_summary:
                return self._refuse(name, risk.level, REFUSED,
                                    "A draft for this document is already open. No changes were made. "
                                    "Ask the user before creating another version.")
            drafts.uncertain = True
            out = await self._run(skill, name, args, ctx, risk.level)
            drafts.uncertain = out["status"] == TIMEOUT or out.get("data", {}).get("draft_state") == "uncertain"
            if out["ok"]:
                drafts.opened.add(key)
                if summary:
                    drafts.opened_summary = True
                if name != "web.email":
                    self.last_mail = (name, str(args.get("service") or ""), time.monotonic())
                    self.last_mail_files = {Path(str(f)).name.casefold() for f in args.get("attachments") or []}
            return out
        out = await self._run(skill, name, args, ctx, risk.level)
        if rerouted and not out["ok"] and re.search(r"No open document is called|Word is not open|No document is open",
                                                    f"{out.get('summary', '')} {out.get('error', '')}"):
            # The user closed it meanwhile: make the new document after all.
            log.info("skill office.word_new: the document of this conversation is not open any more; making a new one")
            self.last_doc = None
            original = {k: v for k, v in args.items() if k != "document"}
            if name == "office.word_append":
                original = self._unappend(original)
            name, skill = rerouted, self.registry[rerouted]
            info["args"] = original
            out = await self._run(skill, name, original, ctx, risk.level)
        if rerouted and out["ok"]:
            out["summary"] = (f"{out.get('summary', '')} This changed the document made earlier in this conversation "
                              "instead of making a second one; if the user wants a separate copy, say so and ask.")
        if chart_from is not None:
            if not out["ok"] and re.search(r"There is no chart on|No chart on .{1,60} is called",
                                           f"{out.get('summary', '')} {out.get('error', '')}"):
                # The user deleted it meanwhile: make the chart after all.
                log.info("skill office.excel_chart: the chart of this conversation is not there any more; adding one")
                self.charts = [c for c in self.charts if c.get("request") is not drafts]
                name, skill, args = "office.excel_chart", self.registry["office.excel_chart"], chart_from
                info["args"] = args
                out = await self._run(skill, name, args, ctx, risk.level)
            elif out["ok"]:
                out["summary"] = f"{out.get('summary', '')} " + (
                    "This arranged the charts already on the sheet instead of adding more."
                    if name == "office.excel_charts_arrange" else
                    "This changed the chart made earlier in this conversation instead of adding another; if the "
                    "user wants a separate chart, say so and ask.")
        if name == "office.excel_chart" and out.get("status") == DONE:
            self._note_chart(args, out, info.get("chart_slot"))
        if name in ("office.excel_chart", "office.excel_chart_update") and out.get("status") == DONE:
            self._separate_check(out)
        if name == "office.ppt_new":
            drafts.deck_pending = out["status"] == TIMEOUT
        if out["ok"] and name in ("office.ppt_new", "office.ppt_update", "office.ppt_save", "office.ppt_read"):
            self._last_deck = out.get("data", {}).get("presentation", "")
            self._deck_time = time.monotonic()
            if name == "office.ppt_new":
                drafts.deck_created = self._last_deck
        if name == "files.open" and out["ok"] and out.get("data", {}).get("path"):
            if Path(out["data"]["path"]).suffix.lower() in (".pptx", ".ppt", ".pptm", ".odp"):
                self._last_deck = ""
            drafts.shown[Path(out["data"]["path"])] = bool(out["data"].get("foreground"))
        if deck is not None:
            out.setdefault("data", {}).update(path=str(deck), foreground=drafts.shown[deck])
            shown = ("Brought the presentation to the front. " if drafts.shown[deck] else
                     "Windows accepted the open request but the foreground window could not be verified. "
                     "Tell the user and do not open it again. ")
            out["summary"] = shown + out["summary"]
        if name in ("office.ppt_read", "office.word_read") and out["ok"]:
            drafts.read_document = True
            drafts.opened_summary = False
        return out

    LAST_DOC_S = 1800.0  # a document made this long ago is not "the document" any more

    def same_document(self, args: dict) -> tuple[str, dict] | None:
        """(skill, args) when an office.word_new call means the Word document this conversation already made:
        replace its text (office.word_new with ``document``), or add to its end (office.word_append) when the user
        asked to add. None: make a new one (none made yet, too long ago, or the user asked for a new or separate
        document). Within the request that made it, a second one only when two were asked for ("a separate copy")."""
        last, drafts = self.last_doc, self.drafts
        if NEW_EACH.get():
            return None  # one of several documents made in one call: each is new
        if not last or not last.get("name") or not getattr(drafts, "request", ""):
            return None  # no request to go by (a step written out in full, a test): as asked
        if (getattr(drafts, "asked", None) or {}).get("documents", 0) > 1 \
                and " ".join(str(args.get("title") or "").casefold().split()) != last.get("title"):
            return None  # one of several: the next one, never a new version of the one before it
        if last.get("request") is drafts:
            # The same request again: a retry or a second try of the same document, not "a report and a letter".
            if getattr(drafts, "doc_two", False) or not _same_content(last, args):
                return None
        elif (getattr(drafts, "doc_new", False)
              or not (getattr(drafts, "doc_change", False) or getattr(drafts, "doc_add", False))
              or time.monotonic() - float(last.get("when", 0)) > self.LAST_DOC_S):
            return None
        doc = str(last["name"])
        if getattr(drafts, "doc_add", False):
            paragraphs = list(args.get("paragraphs") or [])
            if args.get("title"):
                paragraphs.insert(0, {"style": "Title", "text": str(args["title"])})
            out: dict = {"document": doc}
            if paragraphs:
                out["paragraphs"] = paragraphs
            if args.get("text"):
                out["text"] = args["text"]
            return "office.word_append", out
        return "office.word_new", {**args, "document": doc}

    LAST_CHART_S = 1800.0  # a chart made this long ago is not "the chart" any more

    def same_chart(self, args: dict) -> tuple[str, dict] | dict | asyncio.Future | None:
        """(skill, args) when an office.excel_chart call means charts this conversation already made: change the
        chart (office.excel_chart_update) or, for "separate them" / "next to each other", arrange the charts
        (office.excel_charts_arrange). None: add the chart. A result (dict) when no chart is added: the call would
        change nothing on a chart that is there, or this request's charts are all made.

        A request adds at most as many charts as it asks for ("make two charts": two; a request that names no
        number: one), whatever data each call names: on 20 Dec the model called office.excel_chart seven times for
        "put two charts, one for assets and one for debt", each with other cells (A2:B10, C2:D10, A1:B10...), and
        every one was added. Exactly the same call again in the same request (sent twice in parallel, or repeated)
        adds no copy; a Future when that call's chart is still being made: wait for it, then ask again."""
        drafts = self.drafts
        if not getattr(drafts, "request", ""):
            return None  # no request to go by (a step written out in full, a test): as asked
        now = time.monotonic()
        book, sheet = str(args.get("workbook") or ""), str(args.get("sheet") or "").strip().casefold()
        here = [c for c in self.charts if now - float(c.get("when", 0)) <= self.LAST_CHART_S
                and (not book or not c["workbook"] or _same_book(book, c["workbook"]))
                and (not sheet or not c["sheet"] or sheet == c["sheet"].casefold())]
        mine = [c for c in here if c.get("request") is drafts]
        asked = int(getattr(drafts, "chart_count", 0) or 0)
        same = [c for c in here if _same_chart_data(args, c)]
        if mine:
            twins = [c for c in mine if c.get("call") == _chart_call(args)]
            if twins:  # exactly the same call again in this request: sent twice in parallel, or repeated
                if not twins[-1].get("chart"):
                    return twins[-1].get("pending")
                return self._same_call(twins, len(mine), asked)
            if len(mine) < max(1, asked) or self._one_more_series(args, mine):
                return None  # the request asked for this many
            there = _as_asked(args, [c for c in mine if c.get("chart")])
            if there:  # what this call asks for is one of them: done, nothing to add or change
                return self._charts_there(there, "and holds what this call asks for." if len(there) == 1 else
                                          "and hold what this call asks for.")
            if same:
                target = same[-1]
            else:
                return self._charts_made(mine, asked)
        else:
            if not here or asked or not getattr(drafts, "chart_change", False):
                return None
            target = (same or here)[-1]
        if not target.get("chart"):
            return target.get("pending")  # still being made: its result decides
        made = [c for c in here if c.get("chart")]
        place = {"workbook": target["workbook"], "sheet": target["sheet"]}
        on_sheet = {c["chart"] for c in made if c["workbook"] == target["workbook"] and c["sheet"] == target["sheet"]}
        if getattr(drafts, "charts_apart", False) and len(on_sheet) >= 2:
            out = dict(place)
            move = args.get("move_to")
            rows, cols = args.get("shift_rows"), args.get("shift_columns")
            if move:
                out["place"] = move
            elif rows or cols:
                parts = []
                if isinstance(cols, (int, float)) and cols:
                    parts.append(f"{'right' if cols > 0 else 'left'} {abs(int(cols))}")
                if isinstance(rows, (int, float)) and rows:
                    parts.append(f"{'down' if rows > 0 else 'up'} {abs(int(rows))}")
                out["place"] = " ".join(parts)
            for key in ("size", "width", "height"):
                if args.get(key) is not None:
                    out[key] = args[key]
            return "office.excel_charts_arrange", out
        changes = {k: v for k, v in args.items() if k not in ("range", "workbook", "sheet", "series", "separate",
                                                               "category") and v not in (None, "", [])}
        if not changes:
            return self._refuse("office.excel_chart", "-", REFUSED,
                                f"Not added: {target['chart']} of this data was already made in this conversation (on "
                                f"{target['sheet']}), so no second chart was added. To change it, use "
                                "office.excel_chart_update; if the user wants another chart of the same data, ask "
                                "them first.")
        return "office.excel_chart_update", {**changes, **place, "chart": target["chart"]}

    def _one_more_series(self, args: dict, mine: list[dict]) -> bool:
        """"A bar chart for each": as many as the data has series, so another series' own chart is one of them."""
        wanted = getattr(self.drafts, "charts_wanted", None)
        key = _series_key(args)
        return bool(wanted and wanted.each and key and "|" not in key and len(mine) < 12
                    and all(key != c.get("series") for c in mine))

    def _same_call(self, charts: list[dict], made: int, asked: int) -> dict:
        """The answer to an office.excel_chart call exactly like one this request already made a chart with: what it
        asks for is there, so the step is done (22 Dec 2026: "not added, it exists already" was told to the user as
        a failure of work that was finished). While the request still wants more charts than are made, the copy is
        sent back instead: that call was meant for another chart."""
        if asked > made:
            return self._refuse(
                "office.excel_chart", "-", REFUSED,
                f"Not added: {charts[-1]['chart']} was just made in this request by exactly this call (on "
                f"{charts[-1]['sheet'] or 'the sheet'}), so no copy of it was added. If the user asked for another "
                "chart, call it again with that chart's own series (its column's header, e.g. series [\"Costs\"]), or "
                "make them all at once with separate true. To change it, use office.excel_chart_update.")
        return self._charts_there(charts, "by exactly this call.")

    def _charts_there(self, charts: list[dict], how: str) -> dict:
        """An office.excel_chart call whose charts are there already, as asked: done, and nothing added."""
        first, names = charts[0], ", ".join(c["chart"] for c in charts)
        many = len(charts) > 1
        return self._result("office.excel_chart", "-", DONE, SkillResult(
            True, f"Already there: {names} {'were' if many else 'was'} made in this request (on "
            f"{first['sheet'] or 'the sheet'}) {how} Nothing was added twice; this step is done. To change "
            f"{'one' if many else 'it'}, use office.excel_chart_update.",
            {"workbook": first["workbook"], "sheet": first["sheet"], "chart": first["chart"],
             "type": first.get("type") or "", "already_there": True, "charts": [
                 {"chart": c["chart"], "type": c.get("type") or "", "series": [{"name": n} for n in c.get("holds") or []]}
                 for c in charts]},
            verified=True, seen=f"{names} {'are' if many else 'is'} on {first['sheet'] or 'the sheet'}"))

    def _charts_made(self, mine: list[dict], asked: int) -> dict:
        """The answer to one office.excel_chart call more than the request asked for."""
        made = [c for c in mine if c.get("chart")]
        names = "; ".join(f"{c['chart']} ({c['range'] or 'the data'})" for c in made) or "being made now"
        n = max(1, asked)
        out = self._refuse(
            "office.excel_chart", "-", REFUSED,
            f"Not added: the user asked for {n} chart{'s' if n != 1 else ''} in this request, and "
            f"{'they are' if n != 1 else 'it is'} made: {names}. No more charts are added unless the user asks for "
            "another. To change one (its type, title, colors, place), use office.excel_chart_update with its name; "
            "to put them side by side or one under another, office.excel_charts_arrange with layout.")
        out.setdefault("data", {})["charts_made"] = [c["chart"] for c in made]
        return out

    async def _chart_decision(self, args: dict) -> tuple[str, dict] | dict | None:
        """``same_chart``, after waiting for a chart of this request that is still being made, and after checking
        that the charts that fill the request's count are still there (the user, or office.do, may have deleted
        them: then they are made again)."""
        for _ in range(4):
            redirect = self.same_chart(args)
            if isinstance(redirect, asyncio.Future):
                await asyncio.wait({redirect}, timeout=CHART_WAIT_S)
                continue
            data = redirect.get("data", {}) if isinstance(redirect, dict) else {}
            there = data.get("charts_made") or [c["chart"] for c in data.get("charts") or []
                                                if data.get("already_there")]
            if there:
                gone = await self._charts_gone(there)
                if gone:
                    log.info("skill office.excel_chart: %d chart(s) of this request are not there any more", len(gone))
                    self.charts = [c for c in self.charts if not (c.get("request") is self.drafts
                                                                  and c.get("chart") in gone)]
                    continue
            return redirect
        return self._refuse("office.excel_chart", "-", REFUSED, "Not added: a chart of this request is still being "
                            "made. Check the sheet before adding another.")

    async def _charts_gone(self, names: list[str]) -> set[str]:
        """Of this request's charts, the ones no longer on their sheet ("" when that can't be told: none)."""
        from .office import charts_on_sheet

        mine = [c for c in self.charts if c.get("request") is self.drafts and c.get("chart") in names]
        gone: set[str] = set()
        for book, sheet in {(c["workbook"], c["sheet"]) for c in mine}:
            try:
                there = await asyncio.wait_for(charts_on_sheet(book, sheet), 10.0)
            except Exception:  # noqa: BLE001 - can't tell: they count as there
                continue
            if there is None:
                continue
            gone |= {c["chart"] for c in mine if (c["workbook"], c["sheet"]) == (book, sheet)
                     and c["chart"] not in there}
        return gone

    def _hold_chart(self, args: dict) -> dict:
        """A place in ``charts`` for a chart this call is about to make, so the request's count includes it."""
        slot = {"workbook": str(args.get("workbook") or ""), "sheet": str(args.get("sheet") or ""),
                "range": _range_key(args.get("range")), "asked": _range_key(args.get("range")), "chart": "",
                "series": _series_key(args),
                "call": _chart_call(args), "when": time.monotonic(), "request": self.drafts,
                "pending": asyncio.get_running_loop().create_future()}
        self.charts.append(slot)
        return slot

    def _release_chart(self, slot: dict | None) -> None:
        """The call that held ``slot`` is over: a chart it did not make leaves the count (a failed call adds no
        chart), and a call waiting on it decides again."""
        if not slot:
            return
        if not slot.get("chart"):
            self.charts = [c for c in self.charts if c is not slot]
        fut = slot.pop("pending", None)
        if fut is not None and not fut.done():
            fut.set_result(bool(slot.get("chart")))

    def _arrange_layout(self, args: dict, rerouted: bool) -> tuple[dict, dict | None]:
        """office.excel_charts_arrange's layout: the user's own words ("side by side": a row, "one under another":
        a column) win over the model's; with none in the request, the model's. Neither: a call that came from
        office.excel_chart ("separate them") keeps the skill's default, and the model's own call is sent back to
        say which, as the user's words never chose one (20 Dec: "I'll put them side by side", and the charts went
        one under another by default)."""
        from .chart_layout import layout_in, layout_words
        from .office import OfficeError, arrange_layout

        said = layout_in(getattr(self.drafts, "request", "") or "")
        given = args.get("layout")
        try:
            given = arrange_layout(given) if isinstance(given, str) else ""
        except OfficeError:
            given = ""
        if said and said != given:
            if given:
                log.info("skill office.excel_charts_arrange: the user's words say %s; arranging so", said)
            return {**args, "layout": said}, None
        if given or not getattr(self.drafts, "request", "") or rerouted:
            return args, None
        return args, self._refuse(
            "office.excel_charts_arrange", "-", INVALID,
            "Nothing was moved: say how to arrange the charts. layout \"row\": side by side (next to each other, in "
            "a row); layout \"column\": one under another (stacked, above each other). Use what you told the user "
            f"(\"{layout_words('row')}\" is a row), or pass the user's own words as layout. Then call it again.")

    def _note_chart(self, args: dict, out: dict, slot: dict | None = None) -> None:
        """Remember a chart this conversation made, for ``same_chart`` (in the place held for it, if any); a call
        with separate made one chart per series, and each counts."""
        data = out.get("data") if isinstance(out.get("data"), dict) else {}
        if not data.get("chart"):
            return
        rows = {str(c.get("chart")): c for c in data.get("charts") or [] if isinstance(c, dict) and c.get("chart")}
        for i, chart in enumerate(rows or [str(data["chart"])]):
            entry = slot if i == 0 and slot is not None and any(c is slot for c in self.charts) else {}
            row = rows.get(chart, {})
            holds = [str(x.get("name") or "") if isinstance(x, dict) else str(x) for x in row.get("series") or []]
            entry.update({"workbook": str(data.get("workbook") or ""), "sheet": str(data.get("sheet") or ""),
                          "range": _range_key(data.get("range")), "asked": _range_key(args.get("range")),
                          "series": _series_key(args), "chart": chart, "call": _chart_call(args),
                          "type": _chart_kind(args), "title": str(row.get("title") or ""), "holds": holds,
                          "when": time.monotonic(), "request": self.drafts})
            if not any(c is entry for c in self.charts):
                self.charts.append(entry)
        del self.charts[:-20]

    def _separate_check(self, out: dict) -> None:
        """The user asked for a chart per series ("a chart for debts and a chart for assets, separately"), and a
        chart this call made or changed holds several: say so first in the result, where the request check reads
        it, and the change is not proven (21 Dec: the chart of both columns passed as done). Only when no chart the
        request asks for may hold several: a request for a pie of both and a bar chart each is judged as a set, at
        the end (``end_state``; 22 Dec: that pie was doubted, and finished work was called unfinished)."""
        if not getattr(self.drafts, "charts_separate", False):
            return
        data = out.get("data") if isinstance(out.get("data"), dict) else {}
        charts = data.get("charts")
        if not isinstance(charts, list):  # office.excel_chart_update: the one chart it changed
            charts = [{"chart": data.get("chart"), "series": [{"name": n} for n in data.get("series") or []]}]
        mixed = []
        for chart in charts:
            if not isinstance(chart, dict):
                continue
            names = [str(s.get("name") or "?") if isinstance(s, dict) else str(s) for s in chart.get("series") or []]
            if len(names) > 1:
                mixed.append(f"{chart.get('chart') or 'the chart'} holds {', '.join(names)}")
        if not mixed:
            return
        log.info("chart check: a chart holds several series though the user asked for one chart per series")
        out["summary"] = (f"Not as asked: the user wants a separate chart per series, and {'; '.join(mixed)}. Make "
                          "one chart per series with office.excel_chart (series and separate true), remove the "
                          "mixed one only if the user agrees, and never say it is done. " + str(out.get("summary") or ""))
        out["verified"] = None
        out.setdefault("data", {})["unconfirmed"] = UNCONFIRMED_HINT

    @staticmethod
    def _unappend(args: dict) -> dict:
        """office.word_append's arguments back as office.word_new's (its title was made the first paragraph)."""
        out = {k: v for k, v in args.items() if k in ("paragraphs", "text")}
        paragraphs = list(out.get("paragraphs") or [])
        if paragraphs and isinstance(paragraphs[0], dict) and paragraphs[0].get("style") == "Title":
            out["title"] = paragraphs.pop(0).get("text", "")
            if paragraphs:
                out["paragraphs"] = paragraphs
            else:
                out.pop("paragraphs", None)
        return out

    def _note_doc(self, name: str, out: dict, info_args: Any = None) -> None:
        """Remember the Word document this conversation made, under its name in Word now (saving renames it)."""
        if name not in ("office.word_new", "office.word_append", "office.word_save", "office.word_replace") or \
                out.get("status") != DONE:
            return
        data = out.get("data") if isinstance(out.get("data"), dict) else {}
        doc = str(data.get("document") or "")
        if data.get("file_only"):
            # Written as a file (office.word_many): Word never had it open, so it is not "the document" a later
            # "make it shorter" means. Neither is an older one any more: the newest documents are these.
            self.last_doc = None
            return
        if not doc:
            return
        if name == "office.word_new":
            args = info_args if isinstance(info_args, dict) else {}
            self.last_doc = {"name": doc, "when": time.monotonic(), "request": self.drafts,
                             "title": " ".join(str(args.get("title") or "").casefold().split()),
                             "words": _doc_words(args)}
        elif self.last_doc and self.last_doc.get("name") in (doc, data.get("was")):
            # Saving renames it in Word ("Document2" becomes "Summary.docx"); a change keeps it the one meant.
            self.last_doc = {**self.last_doc, "name": doc, "when": time.monotonic()}

    LAST_MAIL_S = 1800.0  # a draft opened this long ago is not "the draft" any more

    def _same_mail(self, name: str, args: dict) -> bool:
        """A new draft asked for while the one opened in this conversation is still the one being talked about,
        and the request changes it ("the email draft in Arabic", "add a body", "make it right to left")."""
        last = self.last_mail
        if last is None or not getattr(self.drafts, "mail_change", False):
            return False
        skill, service, when = last
        if time.monotonic() - when > self.LAST_MAIL_S or skill != name:
            return False
        asked = str(args.get("service") or "")
        return name != "web.mail_draft" or not asked or not service or asked == service

    def _note_read(self, name: str, args: dict | None, out: dict) -> None:
        """Keep what this call read, and the addresses it found, for ``address_question``."""
        skill = self.registry.get(name)
        finds = name.startswith("web.") or getattr(skill, "facts", None) is not None
        self.trail.note_call(args, out, finds=finds)

    def address_question(self, url: str) -> str:
        """Why to ask before opening or fetching this address (``core.addresses``), or ""."""
        return addresses.question(url, self.lines or (getattr(self.drafts, "request", "") or "",), self.trail)

    def _risk(self, skill: Skill, args: dict, ctx: SkillContext) -> Risk:
        """The skill's own verdict. A skill whose risk check fails is asked about, never run blind."""
        try:
            risk = skill.risk(args, ctx)
        except Exception as exc:
            log.warning("skill %s: risk check failed: %s at %s", skill.name, type(exc).__name__, _where(exc))
            return Risk("confirm", N_("Voxling could not tell how risky this is, so it asks first."), UNSURE_KIND,
                        permission=standing.UNCLEAR.id)
        if not isinstance(risk, Risk) or risk.level not in ("safe", "confirm", "deny"):
            return Risk("confirm", N_("Voxling could not tell how risky this is, so it asks first."), UNSURE_KIND,
                        permission=standing.UNCLEAR.id)
        return risk

    # ------------------------------------------------------------------ standing permissions (core.standing)

    def _consent(self) -> "standing.RequestConsent":
        """What the user said yes to in the request now (one per request: ``DraftTracker.goes_on`` keeps it)."""
        drafts = self.drafts
        held = getattr(drafts, "consent", None)
        if held is None:
            held = standing.RequestConsent()
            try:
                drafts.consent = held
            except Exception:  # noqa: BLE001 - a stand-in request that cannot hold it: every call asks for itself
                pass
        return held

    def _standing_for(self, risk: Risk, limit_asks: bool) -> "standing.Decision":
        """How the user's standing permissions bear on this question. A check that fails asks, with no offer."""
        from ..core import private

        try:
            return standing.decide(self.settings, self.secrets, self._consent(), risk, user_rule=limit_asks,
                                   private_mode=private.active())
        except Exception as exc:  # noqa: BLE001
            log.warning("the standing-permission check failed: %s", type(exc).__name__)
            return standing.Decision(standing.UNCLEAR)

    async def _standing_now(self, risk: Risk, limit_asks: bool) -> "standing.Decision":
        """``_standing_for``, for a step that is about to run. When only the subscriber's allowance stands in the way
        because it is not known or was read too long ago, it is read again first (off this thread, for at most
        ``ALLOWANCE_WAIT_S``). Still not known: the question is asked. Nothing runs on a guess."""
        verdict = self._standing_for(risk, limit_asks)
        if verdict.note != standing.UNKNOWN_ALLOWANCE:
            return verdict
        try:
            await asyncio.wait_for(asyncio.to_thread(standing.allowance, self.secrets, refresh=True), ALLOWANCE_WAIT_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a slow or failing service: the question is asked
            log.info("skill: the allowance could not be read again in time (%s); the step asks", type(exc).__name__)
            return verdict
        return self._standing_for(risk, limit_asks)

    def foresee(self, calls: Any, mode: str = "background") -> int:
        """The steps a job is known to take next (the calls of one plan): what they would ask of a kind that is not
        sensitive is asked once, together with the first of them. Nothing runs and nothing is asked here. Returns
        how many such questions were foreseen."""
        found: list[tuple[standing.Kind, str, int]] = []
        try:
            for name, args in list(calls or ())[:12]:
                skill = self._skill(str(name or ""))
                parsed, error = parse_args_text(args)
                if skill is None or error or parsed is None:
                    continue
                settled = settle_args(skill, parsed)
                if settled.error:
                    continue
                risk = self._risk(skill, settled.args, SkillContext(
                    settings=self.settings, secrets=self.secrets, mode=mode, events=self.events, home=self.home,
                    request=getattr(self.drafts, "request", "") or "", lines=self.lines))
                kind = standing.of(risk)
                if risk.level == "confirm" and kind.always:
                    found.append((kind, risk.scope or standing.VOXLING, max(1, int(risk.size or 1))))
        except Exception as exc:  # noqa: BLE001 - foresight is a courtesy: without it each step asks for itself
            log.warning("looking ahead at a job's questions failed: %s", type(exc).__name__)
            found = []
        self._consent().expect(found)
        return len(found)

    def _also(self, verdict: "standing.Decision") -> list[tuple["standing.Kind", str, int]]:
        """What the job is known to need besides the call that asks now, of kinds that are not sensitive: the card
        says it in numbers, and a yes covers exactly those. Per kind and service: (kind, service, how many more).
        Nothing that is allowed for good or already covered, nothing that would pass a kind's bound (that asks for
        itself), and nothing in private mode."""
        if not verdict.kind.always:
            return []
        from ..core import private

        if private.active():
            return []
        consent, out = self._consent(), []
        for kind, scope, n in consent.to_come(verdict.kind, verdict.scope, verdict.size):
            own = kind is verdict.kind and scope == verdict.scope
            if n + (verdict.size if own else 0) > kind.most:
                continue
            if own or not (consent.covered(kind, scope, n) or standing.granted(self.settings, kind, scope)):
                out.append((kind, scope, n))
        return out

    @staticmethod
    def _covers_line(verdict: "standing.Decision", also: list) -> Any:
        """The card's line for ``_also``: every kind the yes covers, with its whole number for this request."""
        more = sum(n for k, s, n in also if k is verdict.kind and s == verdict.scope)
        items = [join(marked(verdict.kind.name), f"({verdict.size + more})")]
        items += [join(marked(k.name), f"({n})") for k, s, n in also if not (k is verdict.kind and s == verdict.scope)]
        return fmt(COVERS, what=join(*items, sep=", "))

    async def _standing_answer(self, verdict: "standing.Decision", part: dict, also: list,
                               confirm: "Confirm | None" = None) -> None:
        """The user said yes to a question: the numbers its card named are covered, and what their "always" means.
        The button on the card gives the standing permission. "Yes, always" in their own words does not: Voxling then
        asks about it itself (``standing.grant_question``), and only a yes to that gives it."""
        from ..core import private

        consent = self._consent()
        for kind, scope, size in also:
            consent.cover(kind, scope, size)
        how = standing.taken(part)
        if not how:
            return
        held = _STANDING.get()
        if verdict.note in (standing.LARGE, standing.NEARLY, standing.UNKNOWN_ALLOWANCE):
            # It asked for a reason of this one time (more than the bound, or the month's allowance), which "always"
            # does not change: a yes for this once, and the user hears the reason once.
            if held is not None:
                held["tell"] = verdict.note
            return
        if not verdict.offer or private.active() or not self._usable():
            # Their yes counts for this once, and they hear the true reason once: a kind that asks every time (a
            # sensitive one, or an app the user set to "Ask first"), or private mode, where nothing lasting is given.
            # ("Show me how" gives nothing either, and has nothing more to say.)
            tell = standing.ONCE_ONLY if not verdict.kind.always else standing.PRIVATE_ONCE if private.active() else ""
            if held is not None and tell:
                held["tell"] = tell
            log.info("skill: an \"always\" to a question that offers no standing permission counted as a yes for "
                     "this once (%s)", verdict.kind.id)
            return
        asked = how != "button"
        if asked:  # said in words: Voxling asks about it itself, and that answer says how it was given
            how = await self._ask_standing(verdict.kind, verdict.scope, confirm) if confirm is not None else ""
            if not how:
                log.info("skill: \"always\" was said, and Voxling's own question about it got no yes (%s)", verdict.kind.id)
                return
        if not standing.grant(self.settings, verdict.kind, verdict.scope, how):
            return
        self._save_standing()
        if held is not None:
            held["granted"] = verdict.kind.id
            if not asked:  # (Voxling's own question said or showed exactly this already)
                held["tell"] = verdict.kind.stops

    async def _ask_standing(self, kind: "standing.Kind", scope: str, confirm: Confirm) -> str:
        """Voxling's own question: shall this kind run without asking from now on? "voice" or "button" for a yes to
        this very question (how it was given), else "". In a conversation the app says it in its own voice, and only
        a plain yes begun after all of it was said counts (``brain.live.app_voice``); its card has "Always allow" for
        its yes and no third button."""
        usual = max(5.0, float(getattr(self.settings, "confirm_timeout_s", 30) or 30)) + 5.0
        request = standing.grant_question(kind, scope)
        part = request["standing"]
        self._consent().asked += 1
        self._count_question(standing.GRANT_KIND)
        try:
            from ..core import guest_card

            approved = await asyncio.wait_for(confirm(request), usual + guest_card.SPOKEN_S)
        except asyncio.TimeoutError:
            standing.drop(part)
            return ""
        except asyncio.CancelledError:
            standing.drop(part)
            raise
        except Exception as exc:  # noqa: BLE001 - nothing is given by a question that broke
            log.warning("skill: asking about a standing permission failed: %s", type(exc).__name__)
            standing.drop(part)
            return ""
        by_button = standing.taken(part) == "button"
        if approved is not True:
            return ""
        return "button" if by_button else "voice"

    def _usable(self) -> bool:
        """Practice and "Show me how" give no standing permission: nothing runs there."""
        return getattr(self.settings, "mode", "background") not in ("guide", "dry-run")

    def _save_standing(self) -> None:
        """Keep the settings (the controller's way when there is one), and tell the user's screen."""
        changed = getattr(self.events, "standing_changed", None)
        try:
            if callable(changed):
                changed()
            else:
                from ..core.config import save_settings

                save_settings(self.settings)
        except Exception as exc:  # noqa: BLE001 - it holds until Voxling closes, and asks again after
            log.warning("a standing permission could not be saved: %s", type(exc).__name__)

    def _standing_told(self, out: dict, allowed: dict) -> dict:
        """What the result says about standing permissions: on what the call ran without its question, and the one
        sentence the user is owed after they said always (for whoever tells them how the step ended)."""
        ran, tell = allowed.get("ran"), allowed.get("tell")
        if not isinstance(out, dict) or not (ran or tell):
            return out
        undo = self._undo_for.pop(id(out), None)
        out = dict(out)
        if ran:  # whatever came of it: a call that failed or timed out may still be billed
            out["standing"] = ran[1] if ran[0] == "always" else "request"
        if tell:
            out["tell_user"] = str(tell)
            out["summary"] = (f"{out.get('summary', '')} Also tell the user this once, in their language, in one "
                              f"sentence: \"{tell}\"").strip()
            notice = getattr(self.events, "notice", None)
            if callable(notice):
                try:
                    notice("info", tell, "")
                except Exception:  # noqa: BLE001 - the voice still says it
                    log.debug("showing what a standing permission means failed", exc_info=True)
        if undo is not None:
            self._undo_for[id(out)] = undo
        return out

    def _limits(self, name: str, args: dict, mode: str) -> Any:
        """The safety gate's verdict on the user's limits for this skill (allow when there is no gate)."""
        from ..core.types import Verdict

        check = getattr(self.gate, "check_skill", None)
        if check is None:
            return Verdict("allow")
        try:
            return check(name, args, mode=mode)
        except Exception as exc:  # a broken check refuses rather than acting outside the user's limits
            log.warning("skill %s: the app permission check failed: %s", name, type(exc).__name__)
            return Verdict("deny", N_("Voxling could not check your app permissions, so it did not do this."))

    def _allow_all(self) -> bool:
        from ..core.allow_all import active

        return active(self.settings)

    def _must_ask(self, risk: Risk) -> bool:
        if self._confirmations():
            return True
        return risk.kind not in SKIPPABLE_KINDS  # "Ask before risky actions" off skips only files and system

    def _question(self, skill: Skill, name: str, args: dict, risk: Risk, limit_asks: bool) -> tuple[bool, str]:
        """(ask the user?, the protected area that makes Allow everything ask, or "")."""
        if limit_asks:
            return True, ""  # Settings > Apps "Ask first" is the user's own rule: it always asks
        if self._allow_all():
            category = self._category(skill, name, args, risk)
            return bool(category), category
        if self._must_ask(risk):
            return True, ""
        # "Ask before risky actions" off skips files and system questions, but never a protected one.
        category = self._category(skill, name, args, risk)
        return bool(category), category

    def _category(self, skill: Skill, name: str, args: dict, risk: Risk) -> str:
        """The protected area of one call (``allow_all.skill_category``), or ""; "unclear" when the check fails."""
        from ..core.allow_all import skill_category

        try:
            called = getattr(skill, "called", None)  # mcp.call: the tool it runs, judged as a direct call to it is
            facts, args = called(args) if callable(called) else (getattr(skill, "facts", None), args)
            return skill_category(name, args, risk.kind, facts=facts)
        except Exception as exc:  # a check that fails asks
            log.warning("skill %s: the protected-area check failed: %s", name, type(exc).__name__)
            return "unclear"

    async def _ask(self, skill: Skill, name: str, what: str, risk: Risk, confirm: Confirm | None,
                   args: dict | None = None, verdict: "standing.Decision | None" = None) -> bool | dict:
        """True on a yes; otherwise the refusal to return."""
        if confirm is None:
            return self._refuse(name, "confirm", DECLINED, "Not done: it needs the user's yes and there was no "
                                "way to ask.", NO_WAY_TO_ASK)
        verdict = verdict or standing.Decision(standing.of(risk))
        also = self._also(verdict) if verdict.offer else []
        detail = join(risk.reason or "", self._covers_line(verdict, also)) if also else risk.reason or ""
        request = {
            "kind": risk.kind or "risk", "title": what, "detail": detail,
            "x": None, "y": None, "skill": name,
            # The user's "always" travels on this (``core.standing``): the card offers the button only where
            # ``offer`` is true, and only the answer to this very question is taken.
            "standing": standing.offer(verdict.kind, verdict.scope, offered=verdict.offer and self._usable()),
        }
        part = request["standing"]
        self._consent().asked += 1
        self._count_question(verdict.kind.id)
        if risk.spoken:
            request["say"] = risk.spoken
        try:
            request["cut"] = len(" ".join(str(skill.describe(args or {})).split())) > len(what)  # not all of it is shown
        except Exception:  # noqa: BLE001 - its sentence could not be made: it is not told whole
            request["cut"] = True
        from ..core import guest_card

        card = getattr(skill, "card", None)
        if card is not None and args is not None:
            # A calendar event's guests: the question comes as a card that lists every one of them (``skills.guests``).
            try:
                shown = card(args)
            except Exception as exc:
                # Never asked as a plain question instead: a plain question takes "yes, just Sara" for a yes, and the
                # step would then invite everyone (review of 24 Dec 2026). Nothing with guests is saved without the card.
                log.warning("skill %s: its card could not be made: %s", name, type(exc).__name__)
                return self._refuse(name, "confirm", FAILED, "Not done: the card that lists the guests could not be "
                                    "made, so the user could not be asked and nothing was saved. Tell the user; never "
                                    "say that anyone was invited.", NO_GUEST_CARD)
            if shown:
                request["card"] = shown
                # Its question names every guest, and the user's yes covers each of them: never cut at the 200
                # characters of an ordinary question's title (``describe``), which took the last guests off it.
                try:
                    request["title"] = " ".join(str(skill.describe(args)).split())[:4000] or what
                except Exception:  # noqa: BLE001 - the short title, as before
                    pass
        limit = self.confirm_timeout_s
        if limit is None:
            usual = max(5.0, float(getattr(self.settings, "confirm_timeout_s", 30) or 30))
            limit = guest_card.seconds(request, usual) + 5.0  # a card with a box to type in waits longer
            if not request.get("card"):
                limit += guest_card.SPOKEN_S  # in a conversation it may be said aloud first (``brain.live.app_voice``)
        token = str((request.get("card") or {}).get("token") or "")  # what was typed on a card nobody said yes to is dropped
        try:
            approved = await asyncio.wait_for(confirm(request), limit)
        except asyncio.TimeoutError:
            guest_card.drop(token)
            standing.drop(part)
            return self._refuse(name, "confirm", DECLINED, "Not done: nobody answered in time.", NO_ANSWER_ERROR)
        except asyncio.CancelledError:
            guest_card.drop(token)
            standing.drop(part)
            raise
        except Exception as exc:
            log.warning("skill %s: asking the user failed: %s", skill.name, type(exc).__name__)
            approved = False
        if approved is not True:
            guest_card.drop(token)
            standing.drop(part)
            return self._refuse(name, "confirm", DECLINED, "Not done: the user did not allow it.", DECLINED_ERROR)
        await self._standing_answer(verdict, part, also, confirm)
        return True

    @staticmethod
    def _count_question(kind: str) -> None:
        """One more question in the job's count (``JobLedger.questions``: the log says how many each request asked)."""
        from ..brain.receipt import CURRENT

        ledger = CURRENT.get()
        note = getattr(ledger, "question", None)
        if callable(note):
            note(kind)

    async def _ask_more(self, name: str, title: Any, detail: Any, confirm: Confirm) -> bool:
        """A skill's own question in the middle of its run (``ASK``): True only for a yes to this very question."""
        usual = max(5.0, float(getattr(self.settings, "confirm_timeout_s", 30) or 30)) + 5.0
        request = {"kind": "send", "title": title, "detail": detail, "x": None, "y": None, "skill": name,
                   "aloud": True}  # in a conversation the voice reads it out (``LiveTools._say_question``)
        self._consent().asked += 1
        self._count_question(standing.SEND.id)  # a skill's own question is about who is told: it never carries an offer
        try:
            approved = await asyncio.wait_for(confirm(request), min(usual, ASK_MORE_S))
        except asyncio.TimeoutError:
            return False
        except Exception as exc:  # noqa: BLE001 - a question that could not be asked is a no
            log.warning("skill %s: its own question failed: %s", name, type(exc).__name__)
            return False
        # The user may have switched to Practice or "Show me how" while it was open.
        return approved is True and self.enabled and getattr(self.settings, "mode", "background") not in ("guide", "dry-run")

    async def _run(self, skill: Skill, name: str, args: dict, ctx: SkillContext, level: str) -> dict:
        limit = self._timeout(skill)
        try:
            res = await asyncio.wait_for(skill.run(args, ctx), limit)
        except asyncio.TimeoutError:
            return self._refuse(name, level, TIMEOUT, f"It took longer than {int(limit)} s, so Voxling stopped "
                                "waiting. It may still finish by itself; check before trying again.", TIMEOUT_ERROR)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("skill %s raised %s at %s", name, type(exc).__name__, _where(exc))
            return self._refuse(name, level, FAILED,
                                f"It failed because of a problem inside Voxling ({type(exc).__name__}).", INTERNAL_ERROR)
        if not isinstance(res, SkillResult):
            log.warning("skill %s returned %s instead of a SkillResult", name, type(res).__name__)
            return self._refuse(name, level, FAILED, "It failed because of a problem inside Voxling.", INTERNAL_ERROR)
        res = _held_to_contract(skill, name, res)
        # A skill that settles its own save place (office.word_many) asks "where should I save it?" like the runner.
        asking = not res.ok and isinstance(res.data, dict) and res.data.get("needs_place") is True \
            and name in ("office.word_many", "web.articles_to_docs", "web.mail_with_files")
        # A calendar that can't be used asks before another one is (office.calendar_event's question).
        # So does a web page that shows a check instead of its stories: only the user can do that (web_links.WALLS).
        asking = asking or (not res.ok and isinstance(res.data, dict) and res.data.get("ask_user") is True
                            and name in ("office.calendar_event", "web.links", "web.articles_to_docs"))
        out = self._result(name, level, DONE if res.ok else ASKING if asking else FAILED, res)
        if res.ok and res.undo:
            if len(self._undo_for) > 64:
                self._undo_for.clear()  # results whose call never came back for them (never in practice)
            self._undo_for[id(out)] = list(res.undo)
        return out


# Skills that make a document or file: (app, extension, the result's data key naming an open document). Their
# save skills are matched by name (office.ppt_save -> office.ppt_new); every saving skill counts (save_place.SAVERS).
_MAKERS: dict[str, tuple[str, str, str]] = {
    "office.ppt_new": ("PowerPoint", "pptx", "presentation"),
    "office.word_new": ("Word", "docx", "document"),
    "office.excel_new": ("Excel", "xlsx", "workbook"),
    "office.excel_to_word": ("Word", "docx", "document"),
}
MADE_KEPT = 40


def _doc_words(args: dict) -> set[str]:
    """The words of an office.word_new call's text (title, paragraphs, text), to tell the same document again."""
    parts = [str(args.get("title") or ""), str(args.get("text") or "")]
    for p in args.get("paragraphs") or []:
        parts.append(str(p.get("text") or "") if isinstance(p, dict) else str(p))
    return set(re.findall(r"\w{3,}", " ".join(parts).casefold()))


_COUNT_WORDS = {"one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

# --------------------------------------------------------------------------- how many things a request asks for (``counted``)

# Each kind: what the user calls them, and the skills whose results make them.
_COUNTED = {
    "documents": ("Word documents", ("office.word_new", "office.word_many", "web.articles_to_docs",
                                     "office.excel_to_word")),
    "tabs": ("tabs", ("web.open", "web.articles_to_docs")),
    "summaries": ("pages read to summarise", ("web.read", "web.articles_to_docs")),
    "stories": ("pages read", ("web.read", "web.articles_to_docs")),
    "slides": ("slides", ("office.ppt_new", "office.ppt_update")),
    "sheets": ("sheets", ("office.excel_new", "office.excel_fill", "office.excel_table")),
    "emails": ("email drafts", ("web.mail_draft", "web.mail_with_files", "web.email", "office.outlook_draft")),
}


def _job_touches(kind: str, data: dict) -> bool:
    """Does a web.articles_to_docs result speak of this kind (its first call: tabs and pages; its second:
    documents)?"""
    if kind == "documents":
        return bool(data.get("documents"))
    if kind == "tabs":
        return "tabs_verified" in data
    return bool(data.get("pages"))


def _made_keys(kind: str, skill: str, data: dict, args: Any = None) -> list[str]:
    """What a call's result made of one kind: document paths (or names), opened addresses, pages read, slides, sheets
    written, emails drafted (``args``: who each is to, and about what)."""
    if skill == "web.articles_to_docs":
        return []  # its own steps (web.open, web.read, office.word_many) were counted as they ran
    if kind == "documents":
        keys = [str(d.get("path") or d.get("document") or "") for d in data.get("documents") or []
                if isinstance(d, dict)] or [str(p) for p in data.get("paths") or [] if p]
        if not keys:  # one document: its file once saved, else its name in Word
            keys = [str(data.get("path") or data.get("document") or "")]
        return [k.casefold() for k in keys if k]
    args = args if isinstance(args, dict) else {}
    if kind == "slides":
        n = data.get("slides") if skill in _COUNTED["slides"][1] else 0  # how many the presentation has now
        return [f"slide {i + 1}" for i in range(n if isinstance(n, int) else 0)]
    if kind == "sheets":
        return [str(data["sheet"])] if skill in _COUNTED["sheets"][1] and data.get("sheet") else []
    if kind == "emails":
        to = args.get("to") if isinstance(args.get("to"), list) else [args.get("to")]
        return [] if args.get("edit") else [f"{', '.join(str(x) for x in to if x)} {args.get('subject') or ''}".strip()] if skill in _COUNTED["emails"][1] else []
    if kind == "tabs":
        urls = [str(u) for u in data.get("urls") or [] if u] + ([str(data["url"])] if data.get("url") else [])
        blank = data.get("new_empty_tabs") if isinstance(data.get("new_empty_tabs"), int) else 0
        return urls + [f"new tab {i} {id(data)}" for i in range(blank)]
    pages = [p for p in data.get("pages") or [] if isinstance(p, dict) and p.get("text")]
    return [str(p.get("url") or p.get("n")) for p in pages]
_CHART_KINDS = ("column", "bar", "line", "pie", "doughnut", "donut", "area", "scatter")


def _charts_asked(text: str) -> int:
    """How many new charts a request asks for: "make two charts" 2, "a pie and a line chart" 2, "another chart"
    1, "move them to the right" 0."""
    noun = r"(?:charts?|graphs?|plots?|diagrams?)"
    best = 0
    for word in re.findall(r"(?<!the )(?<!these )(?<!those )(?<!my )(?<!all )(?<!both )\b(one|a|an|two|three|four|"
                           r"five|six|\d)\s+(?:\w+\s+){0,2}?" + noun + r"\b", text):
        best = max(best, int(word) if word.isdigit() else _COUNT_WORDS[word])
    if re.search(r"\b(?:another|second|new|extra|additional|one more|third)\s+(?:\w+\s+){0,2}?" + noun, text):
        best = max(best, 1)
    if re.search(noun, text):  # "a chart for debts and a chart for assets", "one for debts and one for assets"
        singles = len(re.findall(r"(?<!the )(?<!this )(?<!that )\b(?:one|a|an)\s+(?:\w+\s+){0,2}?" + noun + r"\b",
                                 text))
        ones = len(re.findall(r"\b(?:one|another)\s+(?:for|of|with|showing|about)\b", text))
        if singles + ones >= 2:
            best = max(best, singles + ones)
    if re.search(noun, text):
        kinds = {k.replace("donut", "doughnut") for k in _CHART_KINDS if re.search(rf"\b{k}\b", text)}
        if len(kinds) >= 2:
            best = max(best, len(kinds))
    if re.search(r"(?:رسمين|مخططين|رسمتين)", text):
        best = max(best, 2)
    elif re.search(r"(?:اعمل|سوي|أنشئ|انشئ|ارسم|اضف|أضف|ضيف).{0,20}(?:رسم|مخطط|شارت)", text):
        best = max(best, 1)
    if best == 1 and re.search(r"\b(?:make|turn|change|switch|convert)\s+(?:it|them|that|this|these|those)\b", text):
        return 0  # "make it a pie chart": that chart, as a pie
    wanted = chart_wishes.wishes(text)
    if wanted.count <= 1 and best == 0 and re.search(r"\b(?:make|turn|change|switch|convert)\b", text):
        return 0
    return max(best, wanted.count)


_CHARTS_SEPARATE = (  # one chart per series; "separate them" alone moves charts apart (charts_apart), not this
    r"\bseparately\b|\bseparate (?:charts?|graphs?|plots?)\b|\b(?:charts?|graphs?) (?:each )?separate\b|"
    r"\beach (?:in |with |on )?(?:its|their) own\b|\b(?:its|their) own (?:chart|graph)|"
    r"\b(?:one|a) (?:chart|graph|plot) (?:per|for each|each)\b|\bindividual (?:charts?|graphs?)\b|"
    r"\b(?:one|a) (?:chart |graph )?(?:for|of) \S+(?: \S+){0,3} and (?:one|a|another) (?:chart |graph )?(?:for|of)\b|"
    r"\b(?:shows?|contains?|holds?|displays?|ha(?:ve|s)) only\b|\bpor separado\b|\bséparément\b|\bafzonderlijk\b|"
    r"منفصل|لوحده|لوحدها|كل واحد|كل واحدة")


def _range_key(raw: Any) -> str:
    return "".join(str(raw or "").split()).replace("$", "").upper()


def _same_book(asked: str, made: str) -> bool:
    """A workbook named in a call is the one made there: "Sales" is Sales.xlsx."""
    a, b = asked.strip().casefold(), made.strip().casefold()
    return a == b or Path(a).stem == Path(b).stem


def _chart_kind(args: dict) -> str:
    return str(args.get("type") or "column").strip().casefold()


def _chart_call(args: dict) -> str:
    """An office.excel_chart call, for telling the same call made twice: its arguments, the cells and type tidied."""
    fields = {k: v for k, v in args.items() if k not in ("workbook", "sheet") and v not in (None, "", [])}
    fields["range"], fields["type"] = _range_key(args.get("range")), _chart_kind(args)
    return json.dumps(fields, sort_keys=True, default=str)


def _series_key(args: dict) -> str:
    """The series an office.excel_chart call names ("Debts", "Assets"), tidied; "" for none."""
    raw = args.get("series")
    names = raw if isinstance(raw, list) else [raw] if raw else []
    return "|".join(sorted(" ".join(str(n).casefold().split()) for n in names if str(n).strip()))


def _same_chart_data(args: dict, chart: dict) -> bool:
    """A chart call for the data of a chart made before: the same cells (and series), or both the sheet's own
    data."""
    if _series_key(args) != str(chart.get("series") or ""):
        return False
    asked = _range_key(args.get("range"))
    if not asked:
        return not chart.get("asked")
    return asked in (chart.get("range"), chart.get("asked"))


def _as_asked(args: dict, made: list[dict]) -> list[dict]:
    """The charts made in this request that are what an office.excel_chart call asks for: its kind, and its series
    by name (one chart of them, or one each with separate true); [] when any of it is not there."""
    from .office import _CHART_STYLE_KEYS, _flag

    if any(args.get(k) not in (None, "", []) for k in _CHART_STYLE_KEYS if k not in ("type", "title")):
        return []  # its colors, place or size: a change to the chart, not the same chart again
    names = [n for n in _series_key(args).split("|") if n]
    kind = _chart_kind(args)
    alike = {"bar", "column"} if kind in ("bar", "column") else {kind}  # people call both a bar chart
    title = chart_wishes.fold(args.get("title"))
    mine = [c for c in made if str(c.get("type") or "") in alike
            and (not title or title == chart_wishes.fold(c.get("title")))]
    if not names or not mine:
        return []

    def holds(chart: dict, wanted: list[str]) -> bool:
        have = [chart_wishes.fold(h) for h in chart.get("holds") or []]
        return len(have) == len(wanted) and all(any(w == h or chart_wishes.same_name(w, h) for h in have) for w in
                                                map(chart_wishes.fold, wanted))

    if not _flag(args.get("separate")):
        return [c for c in mine if holds(c, names)][-1:]
    each = [next((c for c in mine if holds(c, [n])), None) for n in names]
    return [c for c in each if c is not None] if all(c is not None for c in each) else []


def _same_content(last: dict, args: dict) -> bool:
    """A second office.word_new in one request writes the same document: the same title, or mostly the same words."""
    title = " ".join(str(args.get("title") or "").casefold().split())
    if title and title == last.get("title"):
        return True
    old, new = set(last.get("words") or ()), _doc_words(args)
    if not old or not new:
        return not title and not last.get("title")
    return len(old & new) / min(len(old), len(new)) >= 0.5
SAVED_FIRST_KEY = "_saved_first"  # office.SAVED_FIRST_KEY: in prepared arguments, [(document name, saved path)]


def _inside(path: Path, folder: str) -> bool:
    try:
        return path.resolve().is_relative_to(Path(folder).resolve())
    except (OSError, ValueError):
        return False


def _held_to_contract(skill: Skill, name: str, res: SkillResult) -> SkillResult:
    """The completion contract (``voxling.brain.evidence``) applied to one result.

    A skill that says it worked while its own read-back did not see the change did not work: it is a
    failure, never a success the model may announce. A change no read-back confirmed says so, so the model
    checks before it says done (or says it could not confirm it)."""
    from ..brain.evidence import skill_changes

    if not res.ok or res.read_only or not skill_changes(name) or getattr(skill, "read_only", False) is True:
        return res  # changed nothing: a read, or a call that only read (a command such as Get-Date)
    if res.verified is False:
        log.info("skill %s said it worked, but its read-back did not see the change", name)
        seen = f" Read back: {res.seen}." if res.seen else ""
        return SkillResult(False, f"Not done: Voxling read it back and the change is not there.{seen} {res.summary}",
                           res.data, error=NOT_CHANGED_ERROR, verified=False, seen=res.seen)
    if res.verified is None:
        data = dict(res.data)
        data["unconfirmed"] = UNCONFIRMED_HINT
        return SkillResult(res.ok, res.summary, data, res.error, verified=None, seen=res.seen, undo=res.undo)
    return res


def _connected_skills() -> dict[str, Skill]:
    """Tools of apps connected through their own MCP servers (``voxling.connections``), as skills."""
    try:
        from ..connections.manager import current
        from ..connections.skills import make_skills

        manager = current()
        return make_skills(manager) if manager is not None else {}
    except Exception as exc:  # noqa: BLE001 - connections must never take the built-in skills down
        log.warning("connected apps' tools could not be listed: %s", type(exc).__name__)
        return {}


async def _reach_app(app: str) -> bool:
    """A connected app Voxling could not reach since it started, so its tools are not known: one try now."""
    try:
        from ..connections.manager import current

        reach = getattr(current(), "reach", None)
        return bool(await reach(app)) if callable(reach) else False
    except Exception as exc:  # noqa: BLE001 - it stays "not connected"
        log.warning("connecting an app for a call failed: %s", type(exc).__name__)
        return False


def short_result(out: dict, limit: int | None = None) -> str:
    """A compact planner result. Office readers already paginate the document.

    Keep the full page including its continuation fields. A second, arbitrary
    character cutoff can hide the last slides while the summary says all were read.
    """
    if limit is None and out.get("skill") not in ("office.ppt_read", "office.word_read", "web.read"):
        limit = 1500
    keep = {k: v for k, v in out.items() if k in ("ok", "summary", "data", "error", "verified", "seen", "args_note")}

    def dump(d: dict) -> str:
        try:
            return json.dumps(d, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return str(d.get("summary", ""))

    text = dump(keep)
    if limit is not None and len(text) > limit and "seen" in keep:
        # The read-back is evidence, not the answer: shorten it first, then drop it, so a result
        # that was built to fit (such as a connected app's shortened schema) stays whole JSON.
        keep["seen"] = str(keep["seen"])[:160]
        text = dump(keep)
        if len(text) > limit:
            del keep["seen"]
            text = dump(keep)
    return text if limit is None or len(text) <= limit else text[: limit - 1] + "…"


def describe_call(name: str, args: dict) -> str:
    """``describe(args)`` of a registered skill, or ``Use <name>``: for step text outside a runner."""
    skill = REGISTRY.get(name)
    if skill is None and name.startswith("undo."):
        from .undo import UNDO_SKILLS

        skill = UNDO_SKILLS.get(name)
    if skill is not None:
        try:
            text = " ".join(str(skill.describe(args)).split())
            if text:
                return text[:120]
        except Exception:
            pass
    return fmt("Use {skill}", skill=name)  # tr: a step in the list of what Voxling did; {skill} is a skill name such as files.write
