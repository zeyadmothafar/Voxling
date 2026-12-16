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
question only for the kinds "files" and "system"; deleting, sending, commands,
installing, network and privacy always ask.

One INFO line per call: the skill, its risk level, how long, ok or why not.
Never the arguments or the result.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core.text import N_, fmt
from .base import GROUPS, REGISTRY, Risk, Skill, SkillContext, SkillResult, load_all

log = logging.getLogger("vayke.skills.runner")

DEFAULT_TIMEOUT_S = 60.0
GROUP_TIMEOUT_S: dict[str, float] = {"office": 120.0}
# Kinds whose question the setting "Ask before risky actions" may skip. Everything else always asks.
SKIPPABLE_KINDS = frozenset({"files", "system"})
ALWAYS_ASK_KINDS = frozenset({"delete", "send", "command", "install", "network", "privacy"})
CATALOGUE_BUDGET = 6000  # bytes of skill catalogue in a prompt
MAX_ARGS_TEXT = 20_000  # characters of arguments given as JSON text

Confirm = Callable[[dict], Awaitable[bool]]

# The status of a call, for callers (the executor maps it to its error codes) and the model.
DONE, PRACTICE, INVALID, UNKNOWN, OFF, REFUSED, DENIED, DECLINED, TIMEOUT, FAILED = (
    "done", "practice", "invalid", "unknown", "off", "refused", "denied", "declined", "timeout", "failed")

OFF_ERROR = N_("Background skills are turned off in Settings > Safety.")  # tr: why a step did not work
GUIDE_ERROR = N_("In “Show me how”, Vayke explains and points; it does not do the job itself.")  # tr: why a step did not work
DECLINED_ERROR = N_("You did not allow this step.")  # tr: why a step did not work
NO_ANSWER_ERROR = N_("Nobody answered in time, so Vayke did not do it.")  # tr: why a step did not work
NO_WAY_TO_ASK = N_("This step needs your yes, and Vayke had no way to ask.")  # tr: why a step did not work
INTERNAL_ERROR = N_("That did not work because of a problem inside Vayke.")  # tr: why a step did not work
TIMEOUT_ERROR = N_("That took too long, so Vayke stopped waiting for it.")  # tr: why a step did not work
BAD_ARGS_ERROR = N_("Vayke could not do that as it was asked.")  # tr: why a step did not work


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
    if not isinstance(schema, dict) or not schema:
        return value, ""
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if isinstance(kind, str) else []
    if kinds and not any(_fits_type(k, value) for k in kinds):
        want = " or ".join(_TYPE_WORDS.get(k, k) for k in kinds)
        return value, f"{where} must be {want}."
    if isinstance(value, float) and "integer" in kinds and value.is_integer() and "number" not in kinds:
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
        return raw, ""
    if isinstance(raw, str):
        text = raw.strip()
        if len(text) > MAX_ARGS_TEXT:
            return None, f"args is too long: at most {MAX_ARGS_TEXT} characters."
        if not text:
            return {}, ""
        try:
            value = json.loads(text)
        except ValueError as exc:
            return None, f"args is not valid JSON ({exc.msg} at character {exc.pos})."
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
                hint = args_hint(s.params or {}, upto=upto, types=types)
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
        self.home = home
        self.confirm_timeout_s: float | None = None  # None: confirm_timeout_s + 5 s from the settings

    # ------------------------------------------------------------------ what exists

    @property
    def registry(self) -> dict[str, Skill]:
        if self._registry is not None:
            return self._registry
        return load_all()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "skills_enabled", True))

    def names(self) -> list[str]:
        return sorted(self.registry) if self.enabled else []

    def catalogue(self, budget: int = CATALOGUE_BUDGET) -> str:
        return catalogue(self.registry, budget=budget) if self.enabled else ""

    def describe(self, name: str, args: Any) -> str:
        """The skill's own sentence for a call, or its name when it cannot say."""
        skill = self.registry.get(name)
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
        try:
            out = await self._call(name, args, mode, confirm)
            level = out.get("risk") or "-"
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
            took = time.perf_counter() - started
            status = (out or {}).get("status", FAILED)
            ok = status in (DONE, PRACTICE)
            log.info("skill %s: risk %s, %.2f s, %s", name if known else "unknown", level, took,
                     "ok" if ok and status == DONE else "ok (practice)" if ok else f"failed ({status})")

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
        skill = self.registry.get(name)
        if skill is None:
            near = [n for n in sorted(self.registry) if n.split(".", 1)[0] == name.split(".", 1)[0]][:8]
            hint = f" Skills in that group: {', '.join(near)}." if near else ""
            return self._refuse(name, "-", UNKNOWN, f'There is no skill called "{name[:60]}".{hint}')
        args, error = parse_args_text(raw_args)
        if error or args is None:
            return self._refuse(name, "-", INVALID, f"{error} Nothing was done.")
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
        what = self.describe(name, args)

        if mode not in ("background", "drive", "dry-run", "guide"):
            return self._refuse(name, "-", REFUSED, f'Not done: Vayke does not know the mode "{str(mode)[:20]}".',
                                fmt('Vayke does not know the mode "{mode}", so it will not act.', mode=str(mode)[:20]))
        if mode == "guide":
            return self._refuse(
                name, "-", REFUSED,
                f"Not done: the mode is Show me how, where Vayke never does the job itself. Explain to the user "
                f"how they can do it themselves ({what}), step by step, pointing at the screen with draw. If they "
                "want it done for them, offer to switch to In the background.", GUIDE_ERROR)

        risk = self._risk(skill, args, ctx)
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
        if risk.level == "confirm" and self._must_ask(risk):
            answer = await self._ask(skill, name, what, risk, confirm)
            if answer is not True:
                return answer
        return await self._run(skill, name, args, ctx, risk.level)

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

    def _must_ask(self, risk: Risk) -> bool:
        if self._confirmations():
            return True
        return risk.kind not in SKIPPABLE_KINDS  # "Ask before risky actions" off skips only files and system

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
        return self._result(name, level, DONE if res.ok else FAILED, res)


def short_result(out: dict, limit: int = 1500) -> str:
    """A skill result as one compact line for a planner prompt."""
    keep = {k: v for k, v in out.items() if k in ("ok", "summary", "data", "error")}
    try:
        text = json.dumps(keep, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        text = str(keep.get("summary", ""))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_call(name: str, args: dict) -> str:
    """``describe(args)`` of a registered skill, or ``Use <name>``: for step text outside a runner."""
    skill = REGISTRY.get(name)
    if skill is not None:
        try:
            text = " ".join(str(skill.describe(args)).split())
            if text:
                return text[:120]
        except Exception:
            pass
    return fmt("Use {skill}", skill=name)  # tr: a step in the list of what Vayke did; {skill} is a skill name such as files.write
