"""Runs one background skill call for either path (the live tool ``skill`` and
the planner's ``do`` line), with the same checks every time.

    call(name, args, mode=..., confirm=...)
      unknown skill / skills turned off / arguments that do not fit ``params``  -> refused, plain error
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

One INFO line per call: the skill, its risk level, how long, ok or why not.
Never the arguments or the result.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import math
import re
import time
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core import save_place
from ..core.text import N_, fmt, join
from .base import GROUPS, REGISTRY, Risk, Skill, SkillContext, SkillResult, load_all

log = logging.getLogger("vayke.skills.runner")

DEFAULT_TIMEOUT_S = 60.0
GROUP_TIMEOUT_S: dict[str, float] = {"office": 120.0, "images": 180.0}
# Kinds whose question the setting "Ask before risky actions" may skip. Everything else always asks.
SKIPPABLE_KINDS = frozenset({"files", "system"})
ALWAYS_ASK_KINDS = frozenset({"delete", "send", "command", "install", "network", "privacy", "power", "quit"})
CATALOGUE_BUDGET = 6_895  # bytes of skill catalogue in a prompt (room for office.do, office.excel_total_row and the three whole-job skills: the others stay as they were)
MAX_ARGS_TEXT = 20_000  # characters of arguments given as JSON text

Confirm = Callable[[dict], Awaitable[bool]]
# The calls ``call`` is running skipped their question (Allow everything): its receipt says so.
_UNASKED: contextvars.ContextVar[list | None] = contextvars.ContextVar("vayke_skill_unasked", default=None)
# While a call runs: how a whole-job skill (``skills.chains``) runs each of its steps, through this same runner with
# the same mode and the same way to ask the user, so every step gets every check a single call gets.
STEP: contextvars.ContextVar[Callable[[str, Any], Awaitable[dict]] | None] = contextvars.ContextVar(
    "vayke_skill_step", default=None)

# The status of a call, for callers (the executor maps it to its error codes) and the model.
DONE, PRACTICE, INVALID, UNKNOWN, OFF, REFUSED, DENIED, DECLINED, TIMEOUT, FAILED = (
    "done", "practice", "invalid", "unknown", "off", "refused", "denied", "declined", "timeout", "failed")
ASKING = save_place.ASKING  # nothing was done: Vayke first asks where to save (``core.save_place``)

OFF_ERROR = N_("Background skills are turned off in Settings > Safety.")  # tr: why a step did not work
GUIDE_ERROR = N_("In “Show me how”, Vayke explains and points; it does not do the job itself.")  # tr: why a step did not work
DECLINED_ERROR = N_("You did not allow this step.")  # tr: why a step did not work
NO_ANSWER_ERROR = N_("Nobody answered in time, so Vayke did not do it.")  # tr: why a step did not work
NO_WAY_TO_ASK = N_("This step needs your yes, and Vayke had no way to ask.")  # tr: why a step did not work
INTERNAL_ERROR = N_("That did not work because of a problem inside Vayke.")  # tr: why a step did not work
TIMEOUT_ERROR = N_("That took too long, so Vayke stopped waiting for it.")  # tr: why a step did not work
BAD_ARGS_ERROR = N_("Vayke could not do that as it was asked.")  # tr: why a step did not work
NOT_CHANGED_ERROR = N_("Vayke checked afterwards, and the change was not there.")  # tr: why a step did not work: the skill said it worked, but reading the result back showed nothing changed
# For the model, with a change that was not read back (``vayke.brain.evidence``).
UNCONFIRMED_HINT = ("Vayke did not read this change back. Before telling the user it is done, confirm it on the "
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


def check_args(schema: dict[str, Any], value: Any, where: str = "args") -> tuple[Any, str]:
    """``(value, "")`` when ``value`` fits the JSON Schema subset skills use, else ``(value, error)``.

    The subset: type (object, string, integer, number, boolean, array), properties, required,
    additionalProperties (unknown keys are refused unless it is true), enum, minimum, maximum,
    minLength, maxLength, items, minItems, maxItems. Whole floats given for an integer come back as
    ints. Errors are plain sentences the model can act on.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return value, f"{where} must be a finite number."
    if not isinstance(schema, dict) or not schema:
        return value, ""
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if isinstance(kind, str) else []
    if kinds and not any(_fits_type(k, value) for k in kinds):
        want = " or ".join(_TYPE_WORDS.get(k, k) for k in kinds)
        return value, f"{where} must be {want}."
    if (isinstance(value, float) and "integer" in kinds and value.is_integer() and "number" not in kinds
            and abs(value) <= 2 ** 53):  # 1e308 is "an integer" too, and would become a 308-digit count
        value = int(value)
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        options = ", ".join(_show(v) for v in schema["enum"][:12])
        return value, f"{where} must be one of {options}."
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
            return value, f"{where} must be at least {schema['minimum']}."
        if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
            return value, f"{where} must be at most {schema['maximum']}."
    if isinstance(value, str):
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            return value, f"{where} is too long: at most {schema['maxLength']} characters."
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            return value, f"{where} is too short: at least {schema['minLength']} characters."
    if isinstance(value, list):
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            return value, f"{where} has too many items: at most {schema['maxItems']}."
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            return value, f"{where} needs at least {schema['minItems']} items."
        items = schema.get("items")
        if isinstance(items, dict):
            out = []
            for i, item in enumerate(value):
                item, error = check_args(items, item, f"{where}[{i}]")
                if error:
                    return value, error
                out.append(item)
            value = out
    if isinstance(value, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        required = [r for r in schema.get("required", []) if isinstance(r, str)]
        missing = [r for r in required if r not in value]
        if missing:
            return value, f"{where} needs {', '.join(missing)}."
        extra = schema.get("additionalProperties")
        out_obj = {}
        for key, item in value.items():
            sub = props.get(key)
            if sub is None:
                if extra is True or isinstance(extra, dict) or (not props and extra is None):
                    if isinstance(extra, dict):
                        item, error = check_args(extra, item, f"{where}.{key}")
                        if error:
                            return value, error
                    out_obj[key] = item
                    continue
                allowed = ", ".join(props) or "nothing"
                return value, f'{where} has no "{str(key)[:30]}"; it takes {allowed}.'
            item, error = check_args(sub, item, f"{where}.{key}")
            if error:
                return value, error
            out_obj[key] = item
        value = out_obj
    return value, ""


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
    left out; with short types."""
    props = params.get("properties") if isinstance(params, dict) else None
    if not isinstance(props, dict) or not props:
        return ""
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


def catalogue(registry: dict[str, Skill], *, budget: int = CATALOGUE_BUDGET) -> str:
    """The skills for a prompt, grouped by ``GROUPS``: ``name(args): summary``, one per line.

    When it is longer than ``budget`` bytes it is tightened step by step, keeping what the model
    needs most (the names and their arguments): argument types and group descriptions go first,
    then summaries are cut to their first sentence and shortened while optional arguments are
    shown only up to a few per skill (a skill whose arguments are all optional keeps its first ones)."""
    if not registry:
        return ""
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
                                      "office.word_new", "office.excel_to_word", "web.mail_with_files")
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


def _where(exc: BaseException) -> str:
    """``file.py:123`` of the innermost frame: enough to find a bug, nothing about the call."""
    try:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        return f"{Path(frame.filename).name}:{frame.lineno}"
    except Exception:
        return "?"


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
        self.requested_time = requested_time(text)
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
        self.read_document = False
        self.opened_summary = False
        self.opened: set[bytes] = set()
        self.uncertain = False
        self.save = save_place.SaveJob(request)  # where this request's new files go, decided once

    @staticmethod
    def fingerprint(args: dict) -> bytes:
        fields = {k: v for k, v in args.items() if v}
        for key in ("subject", "body"):
            fields[key] = fields.get(key, "").replace("\r\n", "\n").strip()
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).digest()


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
        self.drafts = DraftTracker()
        self._last_deck = ""
        self._deck_time = 0.0
        self.powerpoint_open = _powerpoint_open  # tests replace this
        self.home = home
        self.confirm_timeout_s: float | None = None  # None: confirm_timeout_s + 5 s from the settings
        self._undo_for: dict[int, list[dict]] = {}  # a result's undo calls (SkillResult.undo), until call() notes it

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

    def catalogue(self, budget: int = CATALOGUE_BUDGET) -> str:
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

    async def call(self, name: str, args: Any, *, mode: str, confirm: Confirm | None = None) -> dict:
        """Run one call and return ``SkillResult.for_model()`` plus ``skill``, ``risk`` and ``status``.

        Never raises, except ``CancelledError`` (Esc twice, the conversation ending)."""
        started = time.perf_counter()
        level = "-"
        known = isinstance(name, str) and name in self.registry
        out: dict | None = None
        unasked: list = []
        token = _UNASKED.set(unasked)
        job = save_place.JOB.set(getattr(self.drafts, "save", None))
        step = STEP.set(lambda n, a: self.call(n, a, mode=mode, confirm=confirm))
        try:
            out = await self._call(name, args, mode, confirm)
            level = out.get("risk") or "-"
            self._saved(name, args, out)
            return out
        except asyncio.CancelledError:
            out = {"status": "cancelled"}
            raise
        except Exception as exc:  # a bug here must never reach the event loop
            log.warning("skill runner failed: %s at %s", type(exc).__name__, _where(exc))
            out = self._result(str(name), "-", FAILED, SkillResult(
                False, "It failed because of a problem inside Vayke.", error=INTERNAL_ERROR))
            return out
        finally:
            STEP.reset(step)
            save_place.JOB.reset(job)
            _UNASKED.reset(token)
            undo = self._undo_for.pop(id(out), None) if out is not None else None
            self._note(name, args, out, undo, unasked=bool(unasked))
            took = time.perf_counter() - started
            status = (out or {}).get("status", FAILED)
            ok = status in (DONE, PRACTICE)
            log.info("skill %s: risk %s, %.2f s, %s", (out or {}).get("skill", name) if known else "unknown", level, took,
                     "ok" if ok and status == DONE else "ok (practice)" if ok else f"failed ({status})")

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
        except Exception:  # noqa: BLE001 - never break a call that worked
            log.debug("noting where a call saved failed", exc_info=True)

    def _note(self, name: Any, args: Any, out: dict | None, undo: list[dict] | None, *, unasked: bool = False) -> None:
        """Put a finished call in the receipt of the job it belongs to (``vayke.brain.receipt``)."""
        from ..brain.receipt import CURRENT

        ledger = CURRENT.get()
        if ledger is None or not out or out.get("status") in ("cancelled", ASKING):
            return  # a call that only asked where to save did nothing yet
        try:
            skill = str(out.get("skill") or name or "")
            parsed, _error = parse_args_text(args)
            known = self._skill(skill)
            ledger.skill(skill, self.describe(skill, parsed or {}), out, undo,
                         read_only=bool(getattr(known, "read_only", False)) or skill.startswith("undo.")
                         or out.get("read_only") is True,
                         unasked=unasked)
        except Exception:  # noqa: BLE001 - the receipt must never break a call
            log.debug("noting a skill call for the receipt failed", exc_info=True)

    @staticmethod
    def _result(name: str, level: str, status: str, res: SkillResult) -> dict:
        out = res.for_model()
        out["skill"] = name
        out["risk"] = level
        out["status"] = status
        return out

    def _refuse(self, name: str, level: str, status: str, summary: str, error: str = "") -> dict:
        return self._result(name, level, status, SkillResult(False, summary, error=error or BAD_ARGS_ERROR))

    async def _call(self, name: Any, raw_args: Any, mode: str, confirm: Confirm | None) -> dict:
        name = str(name or "").strip()
        if not self.enabled:
            return self._refuse(name, "-", OFF, "Background skills are turned off in Settings > Safety. "
                                "Do it on the screen instead, or tell the user they can turn them on.", OFF_ERROR)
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
        args, error = parse_args_text(raw_args)
        if error or args is None:
            return self._refuse(name, "-", INVALID, f"{error} Nothing was done.")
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
        tidy = getattr(skill, "normalize", None)  # optional: fix obvious near-misses before checking
        if callable(tidy) and isinstance(args, dict):
            try:
                args = tidy(dict(args))
            except Exception:
                log.debug("normalize failed for %s", name, exc_info=True)
        args, error = check_args(skill.params or {"type": "object"}, args)
        if error:
            # The whole summary and every argument with its type: the catalogue may have shortened them.
            hint = args_hint(skill.params or {})
            about = " ".join(str(skill.summary or "").split())
            return self._refuse(name, "-", INVALID, f"{error} Nothing was done. {name}({hint}): {about}")
        ctx = SkillContext(settings=self.settings, secrets=self.secrets, mode=mode, events=self.events,
                           home=self.home)

        if mode not in ("background", "drive", "dry-run", "guide"):
            return self._refuse(name, "-", REFUSED, f'Not done: Vayke does not know the mode "{str(mode)[:20]}".',
                                fmt('Vayke does not know the mode "{mode}", so it will not act.', mode=str(mode)[:20]))
        if mode == "guide":
            what = self.describe(name, args)
            return self._refuse(
                name, "-", REFUSED,
                f"Not done: the mode is Show me how, where Vayke never does the job itself. Explain to the user "
                f"how they can do it themselves ({what}), step by step, pointing at the screen with draw. If they "
                "want it done for them, offer to switch to In the background.", GUIDE_ERROR)

        if name in save_place.SAVERS:
            # Where a new file goes (Settings > General, "Ask me where to save each time"): decided once per
            # request, in the user's own folders only. A question for the user, or a refusal, runs nothing.
            args, held = await save_place.settle(name, args, ctx, settings=self.settings, mode=mode)
            if held is not None:
                status = ASKING if held.get("data", {}).get("needs_place") else DENIED
                return {**held, "skill": name, "risk": "-", "status": status}

        image_key = None
        if name == "images.generate" and mode != "dry-run":
            image_key = drafts.fingerprint(args)
            if image_key in drafts.images:
                return drafts.images[image_key] or self._refuse(
                    name, "-", REFUSED, "An image request may still complete. Check before requesting another.")
        prepare = getattr(skill, "prepare_fn", None)
        if prepare is not None:
            try:
                prepared = await asyncio.wait_for(prepare(args, ctx), self._timeout(skill))
            except asyncio.TimeoutError:
                return self._refuse(name, "-", TIMEOUT, "Vayke could not finish preparing that step in time.",
                                    TIMEOUT_ERROR)
            if isinstance(prepared, SkillResult):
                return self._result(name, "-", FAILED, prepared)
            args = prepared

        what = self.describe(name, args)
        risk = self._risk(skill, args, ctx)
        # The user's own limits (one shared window, Settings > Apps) come before the skill's risk.
        limit = self._limits(name, args, mode)
        limit_asks = limit.decision == "confirm" and risk.level != "deny"
        if limit.decision == "deny":
            reason = limit.reason or N_("Vayke does not do that.")
            return self._refuse(name, "deny", DENIED, f"Refused, not done: {reason}", reason)
        if limit.decision == "confirm" and risk.level != "deny":
            reasons = (limit.reason, risk.reason) if risk.level == "confirm" and risk.reason else (limit.reason,)
            risk = Risk("confirm", join(*reasons), risk.kind if risk.level == "confirm" else "app")
        if mode == "dry-run":
            note = ""
            if risk.level == "deny":
                note = f" It would be refused: {risk.reason}"
            elif risk.level == "confirm":
                note = f" It would ask the user first: {risk.reason}"
            return self._result(name, risk.level, PRACTICE, SkillResult(
                True, f"Practice: nothing was done. It would: {what}.{note}", data={"practice": True}))

        if risk.level == "deny":
            reason = risk.reason or N_("Vayke does not do that.")
            return self._refuse(name, "deny", DENIED, f"Refused, not done: {reason}", reason)
        if risk.level == "confirm":
            ask, category = self._question(skill, name, args, risk, limit_asks)
            if ask:
                if category:  # Allow everything or "Ask before risky actions" off, and this one is protected
                    from ..core.allow_all import note

                    risk = Risk("confirm", note(category, risk.reason, confirmations_off=not self._allow_all()),
                                risk.kind)
                answer = await self._ask(skill, name, what, risk, confirm)
                if answer is not True:
                    return answer
            elif self._allow_all():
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
        if name in ("office.outlook_draft", "web.email", "web.mail_draft"):
            if drafts.uncertain:
                return self._refuse(name, risk.level, REFUSED,
                                    "A draft may already be open. Check it with the user before trying again.")
            if drafts.read_document and not str(args.get("body") or "").strip() and not args.get("attachments"):
                return self._refuse(name, risk.level, INVALID,
                                    "No window was opened. Provide the full summary in the body field and "
                                    "include the subject in the same call. Omit unknown recipients.")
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
            return out
        out = await self._run(skill, name, args, ctx, risk.level)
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

    def _risk(self, skill: Skill, args: dict, ctx: SkillContext) -> Risk:
        """The skill's own verdict. A skill whose risk check fails is asked about, never run blind."""
        try:
            risk = skill.risk(args, ctx)
        except Exception as exc:
            log.warning("skill %s: risk check failed: %s at %s", skill.name, type(exc).__name__, _where(exc))
            return Risk("confirm", N_("Vayke could not tell how risky this is, so it asks first."))
        if not isinstance(risk, Risk) or risk.level not in ("safe", "confirm", "deny"):
            return Risk("confirm", N_("Vayke could not tell how risky this is, so it asks first."))
        return risk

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
            return Verdict("deny", N_("Vayke could not check your app permissions, so it did not do this."))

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
            return skill_category(name, args, risk.kind, facts=getattr(skill, "facts", None))
        except Exception as exc:  # a check that fails asks
            log.warning("skill %s: the protected-area check failed: %s", name, type(exc).__name__)
            return "unclear"

    async def _ask(self, skill: Skill, name: str, what: str, risk: Risk, confirm: Confirm | None) -> bool | dict:
        """True on a yes; otherwise the refusal to return."""
        if confirm is None:
            return self._refuse(name, "confirm", DECLINED, "Not done: it needs the user's yes and there was no "
                                "way to ask.", NO_WAY_TO_ASK)
        request = {
            "kind": risk.kind or "risk", "title": what, "detail": risk.reason or "",
            "x": None, "y": None, "skill": name,
        }
        limit = self.confirm_timeout_s
        if limit is None:
            limit = max(5.0, float(getattr(self.settings, "confirm_timeout_s", 30) or 30)) + 5.0
        try:
            approved = await asyncio.wait_for(confirm(request), limit)
        except asyncio.TimeoutError:
            return self._refuse(name, "confirm", DECLINED, "Not done: nobody answered in time.", NO_ANSWER_ERROR)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("skill %s: asking the user failed: %s", skill.name, type(exc).__name__)
            approved = False
        if approved is not True:
            return self._refuse(name, "confirm", DECLINED, "Not done: the user did not allow it.", DECLINED_ERROR)
        return True

    async def _run(self, skill: Skill, name: str, args: dict, ctx: SkillContext, level: str) -> dict:
        limit = self._timeout(skill)
        try:
            res = await asyncio.wait_for(skill.run(args, ctx), limit)
        except asyncio.TimeoutError:
            return self._refuse(name, level, TIMEOUT, f"It took longer than {int(limit)} s, so Vayke stopped "
                                "waiting. It may still finish by itself; check before trying again.", TIMEOUT_ERROR)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("skill %s raised %s at %s", name, type(exc).__name__, _where(exc))
            return self._refuse(name, level, FAILED,
                                f"It failed because of a problem inside Vayke ({type(exc).__name__}).", INTERNAL_ERROR)
        if not isinstance(res, SkillResult):
            log.warning("skill %s returned %s instead of a SkillResult", name, type(res).__name__)
            return self._refuse(name, level, FAILED, "It failed because of a problem inside Vayke.", INTERNAL_ERROR)
        res = _held_to_contract(skill, name, res)
        out = self._result(name, level, DONE if res.ok else FAILED, res)
        if res.ok and res.undo:
            if len(self._undo_for) > 64:
                self._undo_for.clear()  # results whose call never came back for them (never in practice)
            self._undo_for[id(out)] = list(res.undo)
        return out


def _held_to_contract(skill: Skill, name: str, res: SkillResult) -> SkillResult:
    """The completion contract (``vayke.brain.evidence``) applied to one result.

    A skill that says it worked while its own read-back did not see the change did not work: it is a
    failure, never a success the model may announce. A change no read-back confirmed says so, so the model
    checks before it says done (or says it could not confirm it)."""
    from ..brain.evidence import skill_changes

    if not res.ok or res.read_only or not skill_changes(name) or getattr(skill, "read_only", False) is True:
        return res  # changed nothing: a read, or a call that only read (a command such as Get-Date)
    if res.verified is False:
        log.info("skill %s said it worked, but its read-back did not see the change", name)
        seen = f" Read back: {res.seen}." if res.seen else ""
        return SkillResult(False, f"Not done: Vayke read it back and the change is not there.{seen} {res.summary}",
                           res.data, error=NOT_CHANGED_ERROR, verified=False, seen=res.seen)
    if res.verified is None:
        data = dict(res.data)
        data["unconfirmed"] = UNCONFIRMED_HINT
        return SkillResult(res.ok, res.summary, data, res.error, verified=None, seen=res.seen, undo=res.undo)
    return res


def _connected_skills() -> dict[str, Skill]:
    """Tools of apps connected through their own MCP servers (``vayke.connections``), as skills."""
    try:
        from ..connections.manager import current
        from ..connections.skills import make_skills

        manager = current()
        return make_skills(manager) if manager is not None else {}
    except Exception as exc:  # noqa: BLE001 - connections must never take the built-in skills down
        log.warning("connected apps' tools could not be listed: %s", type(exc).__name__)
        return {}


def short_result(out: dict, limit: int | None = None) -> str:
    """A compact planner result. Office readers already paginate the document.

    Keep the full page including its continuation fields. A second, arbitrary
    character cutoff can hide the last slides while the summary says all were read.
    """
    if limit is None and out.get("skill") not in ("office.ppt_read", "office.word_read"):
        limit = 1500
    keep = {k: v for k, v in out.items() if k in ("ok", "summary", "data", "error", "verified", "seen")}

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
    return fmt("Use {skill}", skill=name)  # tr: a step in the list of what Vayke did; {skill} is a skill name such as files.write
