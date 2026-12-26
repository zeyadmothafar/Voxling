"""Workflows: something Voxling did, saved under a name and run again on request.

A workflow is an ordered list of steps, each one either a **request** in plain words ("Open Excel")
or a **skill call** with its arguments (``files.sort_desktop {"by": "type"}``). Steps may hold
variables such as ``{date}`` or ``{file}``: the built-in ones are filled from the clock, the others
from the values given when it runs or from the workflow's own defaults.

Workflows live in one JSON file in the data folder (``workflows.json``). They never hold keys,
passwords or what was on the screen: every text is checked with ``core.redact`` before it is kept,
step texts and arguments are short, and arguments named like secrets are refused.

Running one (``WorkflowRun``) hands each step to the brain exactly like a new request: the planner,
the safety gate, per-app permissions and confirmations all apply, so a risky step still asks. A file
has no field that could skip any of that, and an imported file is checked field by field (unknown
fields, a changed checksum and skills whose arguments do not fit are refused). Nothing here runs on
a schedule: a workflow runs only when the user asks for it.

The file is loaded and saved through ``core.safe_file``: a copy is kept beside it, a damaged file is set
aside, and nothing is saved while the file cannot be read.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import difflib
import hashlib
import json
import logging
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core import safe_file
from ..core.commands import SKILL_NAME
from ..core.config import data_dir
from ..core.redact import scrub
from ..core.text import N_, fmt

log = logging.getLogger("voxling.brain.workflows")

FILE_NAME = "workflows.json"
EXPORT_FORMAT = "voxling-workflow"
VERSION = 1
MAX_WORKFLOWS = 200
MAX_STEPS = 30
MAX_NAME = 60
MAX_TEXT = 400  # one request step
MAX_ARGS = 3000  # one skill call's arguments, as JSON text
MAX_VARIABLES = 10
MAX_VALUE = 300
MAX_ALIASES = 6
MAX_IMPORT_BYTES = 512 * 1024

STEP_KINDS = ("request", "skill")
SOURCES = ("job", "description", "template", "imported", "manual", "live", "copy")
# A step may wait for an app connection (Settings > Connections): "connected:todoist", "connected:grok-build".
_ONLY_IF = re.compile(r"connected:[a-z][a-z0-9_-]{1,30}")
_VAR = re.compile(r"\{([^\W\d][\w]{0,23})\}")
# Argument names that would hold a secret: never kept in a workflow.
_SECRET_ARG = re.compile(r"pass(word|wd|phrase)?|secret|token|api_?key|key$|credential|pin$|otp|cvv|card", re.I)

BUILT_IN_VARIABLES = ("date", "time", "weekday", "yesterday", "tomorrow", "month", "year")
# End states (``history.END_STATES``) a workflow run can have.
END_DONE, END_INTERRUPTED, END_FAILED, END_GAVE_UP = "done", "interrupted", "failed", "gave_up"

_lock = threading.RLock()


class WorkflowError(ValueError):
    """A workflow (or a file of them) that cannot be kept or run, with a plain reason."""


# --------------------------------------------------------------------------- the model


@dataclass
class Step:
    kind: str  # request | skill
    text: str = ""  # request: what to ask for, in plain words
    skill: str = ""  # skill: group.action
    args: dict = field(default_factory=dict)
    only_if: str = ""  # "" or "connected:<app id>"

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"kind": self.kind}
        if self.kind == "request":
            out["text"] = self.text
        else:
            out["skill"] = self.skill
            out["args"] = copy.deepcopy(self.args)
        if self.only_if:
            out["only_if"] = self.only_if
        return out

    def label(self) -> str:
        """How the step reads in lists: the request, or the skill call written as a do line."""
        if self.kind == "request":
            return self.text
        return f"{self.skill} {json.dumps(self.args, ensure_ascii=False)}" if self.args else self.skill

    def variables(self) -> list[str]:
        texts = [self.text] if self.kind == "request" else _strings(self.args)
        out: list[str] = []
        for t in texts:
            for name in _VAR.findall(t):
                if name not in out:
                    out.append(name)
        return out


@dataclass
class Workflow:
    id: str
    name: str
    steps: list[Step]
    variables: dict[str, str] = field(default_factory=dict)  # name -> default value ("" = ask)
    aliases: list[str] = field(default_factory=list)
    template: str = ""  # the starter template it came from: its name matches in every language
    source: str = "manual"
    created: float = 0.0
    updated: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "steps": [s.to_dict() for s in self.steps],
            "variables": dict(self.variables), "aliases": list(self.aliases), "template": self.template,
            "source": self.source, "created": round(self.created, 3), "updated": round(self.updated, 3),
        }

    def needed(self) -> list[str]:
        """Variables its steps use that are not built in, in order of first use."""
        out: list[str] = []
        for st in self.steps:
            for v in st.variables():
                if v not in BUILT_IN_VARIABLES and v not in out:
                    out.append(v)
        return out


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def new_id() -> str:
    return uuid.uuid4().hex[:10]


# --------------------------------------------------------------------------- checking


def _secret_free(text: str, where: str) -> str:
    if scrub(text) != text:
        raise WorkflowError(fmt("{where} looks like it holds a password or a key. Workflows never keep those.",  # tr: {where} is a part of a workflow, such as "Step 2"
                                where=where))
    return text


def clean_name(name: Any) -> str:
    text = " ".join(str(name or "").split()).strip(" .:\"'«»“”")
    if not text:
        raise WorkflowError(N_("A workflow needs a name."))
    if len(text) > MAX_NAME:
        raise WorkflowError(fmt("A workflow's name can be at most {n} characters.", n=MAX_NAME))
    return _secret_free(text, N_("The name"))


def _check_args_fit(name: str, args: dict, where: str, registry: dict | None) -> None:
    """When the skill is known, its arguments must fit its parameters (as the runner checks them)."""
    if registry is None:
        return
    skill = registry.get(name)
    if skill is None:
        return
    from ..skills.runner import check_args

    _value, problem = check_args(getattr(skill, "params", {}) or {}, args)
    if problem:
        raise WorkflowError(fmt("{where}: the arguments for {skill} do not fit ({problem}).",  # tr: {where} is "Step 2"; {skill} a skill name; {problem} a technical reason
                                where=where, skill=name, problem=problem))


def _check_secret_args(value: Any, where: str) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if _SECRET_ARG.search(str(k)) and v not in ("", None, False):
                raise WorkflowError(fmt("{where} looks like it holds a password or a key. Workflows never keep those.",
                                        where=where))
            _check_secret_args(v, where)
    elif isinstance(value, list):
        for v in value:
            _check_secret_args(v, where)


def step_from_dict(raw: Any, n: int, *, registry: dict | None = None, strict: bool = True) -> Step:
    """One step from its stored form. ``strict``: unknown fields are refused (imports)."""
    where = fmt("Step {n}", n=n)
    if not isinstance(raw, dict):
        raise WorkflowError(fmt("{where} is not a step.", where=where))
    kind = raw.get("kind")
    allowed = {"kind", "only_if"} | ({"text"} if kind == "request" else {"skill", "args"})
    extra = sorted(set(raw) - allowed)
    if kind not in STEP_KINDS:
        raise WorkflowError(fmt("{where} is neither a request nor a skill call.", where=where))
    if extra and strict:
        raise WorkflowError(fmt("{where} has something Voxling does not know ({fields}), so it was not loaded.",  # tr: {fields} are technical field names
                                where=where, fields=", ".join(str(e)[:20] for e in extra[:3])))
    only_if = raw.get("only_if") or ""
    if only_if and (not isinstance(only_if, str) or not _ONLY_IF.fullmatch(only_if)):
        raise WorkflowError(fmt("{where} has a condition Voxling does not know.", where=where))
    if kind == "request":
        text = raw.get("text")
        if not isinstance(text, str) or not " ".join(text.split()):
            raise WorkflowError(fmt("{where} is empty.", where=where))
        text = " ".join(text.split())
        if len(text) > MAX_TEXT:
            raise WorkflowError(fmt("{where} is too long: a step is one short request.", where=where))
        return Step("request", text=_secret_free(text, where), only_if=only_if)
    name = raw.get("skill")
    args = raw.get("args", {})
    if not isinstance(name, str) or not SKILL_NAME.fullmatch(name):
        raise WorkflowError(fmt("{where} names a skill Voxling does not know.", where=where))
    if not isinstance(args, dict):
        raise WorkflowError(fmt("{where}: a skill's arguments must be an object.", where=where))
    text = json.dumps(args, ensure_ascii=False)
    if len(text) > MAX_ARGS:
        raise WorkflowError(fmt("{where} is too long: a step is one short request.", where=where))
    _secret_free(text, where)
    _check_secret_args(args, where)
    _check_args_fit(name, args, where, registry)
    return Step("skill", skill=name, args=json.loads(text), only_if=only_if)


_WF_FIELDS = {"id", "name", "steps", "variables", "aliases", "template", "source", "created", "updated"}


def workflow_from_dict(raw: Any, *, registry: dict | None = None, strict: bool = True) -> Workflow:
    if not isinstance(raw, dict):
        raise WorkflowError(N_("This is not a workflow."))
    extra = sorted(set(raw) - _WF_FIELDS)
    if extra and strict:
        raise WorkflowError(fmt("The workflow has something Voxling does not know ({fields}), so it was not loaded.",
                                fields=", ".join(str(e)[:20] for e in extra[:3])))
    name = clean_name(raw.get("name"))
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise WorkflowError(N_("A workflow needs at least one step."))
    if len(steps_raw) > MAX_STEPS:
        raise WorkflowError(fmt("A workflow can have at most {n} steps.", n=MAX_STEPS))
    steps = [step_from_dict(s, i + 1, registry=registry, strict=strict) for i, s in enumerate(steps_raw)]
    variables_raw = raw.get("variables") or {}
    if not isinstance(variables_raw, dict) or len(variables_raw) > MAX_VARIABLES:
        raise WorkflowError(N_("The workflow's variables could not be read."))
    variables: dict[str, str] = {}
    for k, v in variables_raw.items():
        if not isinstance(k, str) or not _VAR.fullmatch("{" + k + "}") or k in BUILT_IN_VARIABLES:
            raise WorkflowError(N_("The workflow's variables could not be read."))
        if not isinstance(v, str) or len(v) > MAX_VALUE:
            raise WorkflowError(N_("The workflow's variables could not be read."))
        variables[k] = _secret_free(" ".join(v.split()), fmt("The value of {name}", name="{" + k + "}"))  # tr: {name} is a workflow's value such as {file}
    aliases_raw = raw.get("aliases") or []
    if not isinstance(aliases_raw, list) or len(aliases_raw) > MAX_ALIASES:
        raise WorkflowError(N_("The workflow's other names could not be read."))
    aliases = [clean_name(a) for a in aliases_raw]
    template = raw.get("template") or ""
    if not isinstance(template, str) or (template and template not in TEMPLATES):
        raise WorkflowError(N_("The workflow names a starter template Voxling does not know."))
    source = raw.get("source") or "manual"
    if source not in SOURCES:
        source = "manual"
    wid = raw.get("id")
    if not isinstance(wid, str) or not re.fullmatch(r"[a-z0-9]{4,32}", wid):
        wid = new_id()
    now = time.time()

    def stamp(key: str) -> float:
        v = raw.get(key)
        return float(v) if isinstance(v, (int, float)) and 0 < v < now + 86400 * 365 else now

    return Workflow(wid, name, steps, variables, aliases, template, source, stamp("created"), stamp("updated"))


# --------------------------------------------------------------------------- storage


def store_path() -> Path:
    return data_dir() / FILE_NAME


NOT_READABLE = N_("Your saved workflows can't be opened right now because another program is using the file. "
                  "Nothing was changed. Try again in a moment.")


def _is_store(data: dict) -> bool:
    return isinstance(data.get("workflows", []), list)


def _empty_store(_damaged: bytes) -> dict:
    return {"version": VERSION, "workflows": []}


class WorkflowStore:
    """The saved workflows (``workflows.json`` in the data folder). Every call reads the file again, so
    the Settings page, the controller and a live conversation always agree."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path or store_path()

    def all(self) -> list[Workflow]:
        """The saved workflows. While another program holds the file, the ones in its copy."""
        return self._load()[0]

    def _load(self, *, to_change: bool = False) -> tuple[list[Workflow], bool]:
        """The workflows, and whether an entry could not be read and was left out. ``to_change``: they will be
        saved again, so a file that cannot be opened raises ``WorkflowError`` instead."""
        with _lock:
            got = safe_file.load(self.path, "workflows", valid=_is_store, rescue=_empty_store)
        if got.state == "locked" and to_change:
            raise WorkflowError(NOT_READABLE)
        out: list[Workflow] = []
        left_out = False
        for item in (got.data or {}).get("workflows", []):
            try:
                out.append(workflow_from_dict(item, strict=False))
            except (WorkflowError, TypeError, ValueError, RecursionError):
                left_out = True
                log.warning("a saved workflow could not be read and is left out")
        return out, left_out

    def _change(self) -> list[Workflow]:
        """``all`` for a change that ``_save`` follows. An entry that would be left out of the new file is kept
        in a second file first."""
        items, left_out = self._load(to_change=True)
        if left_out:
            try:
                safe_file.set_aside(self.path)
            except OSError:
                raise WorkflowError(NOT_READABLE) from None
        return items

    def _save(self, items: list[Workflow]) -> None:
        with _lock:
            try:
                safe_file.save(self.path, {"version": VERSION, "workflows": [w.to_dict() for w in items]},
                               valid=_is_store)
            except PermissionError:  # another program holds the file: it is as it was
                raise WorkflowError(NOT_READABLE) from None

    def get(self, wid: str) -> Workflow | None:
        return next((w for w in self.all() if w.id == wid), None)

    def by_name(self, name: str) -> Workflow | None:
        key = name_key(name)
        return next((w for w in self.all() if name_key(w.name) == key), None)

    def add(self, wf: Workflow, *, replace: bool = False) -> Workflow:
        """Keep ``wf``. A workflow of the same name is replaced only with ``replace``."""
        wf = workflow_from_dict(wf.to_dict(), strict=False)  # checked again, whatever made it
        with _lock:
            items = self._change()
            same = [w for w in items if name_key(w.name) == name_key(wf.name) and w.id != wf.id]
            if same and not replace:
                raise WorkflowError(fmt("There is already a workflow called \"{name}\".", name=wf.name))
            items = [w for w in items if w not in same]
            now = time.time()
            wf.updated = now
            for i, w in enumerate(items):
                if w.id == wf.id:
                    wf.created = w.created
                    items[i] = wf
                    break
            else:
                if len(items) >= MAX_WORKFLOWS:
                    raise WorkflowError(fmt("You can keep at most {n} workflows.", n=MAX_WORKFLOWS))
                wf.created = now
                items.append(wf)
            self._save(items)
        return wf

    def update(self, wf: Workflow) -> Workflow:
        return self.add(wf, replace=False)

    def rename(self, wid: str, name: str) -> Workflow:
        wf = self.get(wid)
        if wf is None:
            raise WorkflowError(N_("That workflow is not there any more."))
        wf.name = clean_name(name)
        return self.add(wf)

    def delete(self, wid: str) -> bool:
        with _lock:
            items = self._change()
            kept = [w for w in items if w.id != wid]
            if len(kept) == len(items):
                return False
            self._save(kept)
            return True

    def duplicate(self, wid: str, copy_name: Callable[[str], str] | None = None) -> Workflow:
        wf = self.get(wid)
        if wf is None:
            raise WorkflowError(N_("That workflow is not there any more."))
        names = {name_key(w.name) for w in self.all()}
        base = (copy_name or (lambda n: f"{n} (copy)"))(wf.name)[:MAX_NAME]
        name, n = base, 2
        while name_key(name) in names:
            name, n = f"{base[:MAX_NAME - 4]} {n}", n + 1
        twin = Workflow(new_id(), name, copy.deepcopy(wf.steps), dict(wf.variables), [], "", "copy")
        return self.add(twin)

    def move(self, wid: str, offset: int) -> None:
        """Move a workflow up (negative) or down the list."""
        with _lock:
            items = self._change()
            i = next((k for k, w in enumerate(items) if w.id == wid), None)
            if i is None:
                return
            j = max(0, min(len(items) - 1, i + offset))
            items.insert(j, items.pop(i))
            self._save(items)


# --------------------------------------------------------------------------- export and import


def _check_of(items: list[dict]) -> str:
    canonical = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def export_data(workflows: list[Workflow]) -> dict:
    """What an exported file holds. ``check`` lets an import tell a file that was changed afterwards."""
    items = []
    for w in workflows:
        d = w.to_dict()
        d["source"] = "imported"
        for key in ("id", "created", "updated"):
            d.pop(key, None)
        items.append(d)
    return {"format": EXPORT_FORMAT, "version": VERSION, "workflows": items, "check": _check_of(items)}


def export_file(path: Path, workflows: list[Workflow]) -> None:
    safe_file.write_atomic(Path(path), safe_file.dump(export_data(workflows)))


def parse_import(raw: bytes | str, registry: dict | None = None) -> list[Workflow]:
    """The workflows in an exported file, checked field by field. Raises ``WorkflowError``.

    Refused: anything but Voxling's own format, a file changed after it was exported, unknown fields,
    steps that are not plain requests or skill calls, arguments that do not fit the skill, anything
    that looks like a key. Nothing in the format can skip a confirmation, so there is nothing to strip."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_IMPORT_BYTES:
            raise WorkflowError(N_("This file is too big to be a workflow."))
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise WorkflowError(N_("This file is not a Voxling workflow.")) from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise WorkflowError(N_("This file is not a Voxling workflow.")) from None
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
        raise WorkflowError(N_("This file is not a Voxling workflow."))
    if set(data) - {"format", "version", "workflows", "check"}:
        raise WorkflowError(N_("This file was changed after it was exported, so Voxling did not load it."))
    if data.get("version") != VERSION:
        raise WorkflowError(N_("This workflow file comes from another version of Voxling."))
    items = data.get("workflows")
    if not isinstance(items, list) or not items or len(items) > MAX_WORKFLOWS:
        raise WorkflowError(N_("This file is not a Voxling workflow."))
    if data.get("check") != _check_of(items):
        raise WorkflowError(N_("This file was changed after it was exported, so Voxling did not load it."))
    out = []
    for item in items:
        if isinstance(item, dict) and set(item) & {"id", "created", "updated"}:
            raise WorkflowError(N_("This file was changed after it was exported, so Voxling did not load it."))
        wf = workflow_from_dict(item, registry=registry, strict=True)
        wf.id, wf.source = new_id(), "imported"
        out.append(wf)
    return out


def import_into(store: WorkflowStore, workflows: list[Workflow],
                copy_name: Callable[[str], str] | None = None) -> list[Workflow]:
    """Add imported workflows; one whose name is taken is kept under a new name."""
    added = []
    for wf in workflows:
        names = {name_key(w.name) for w in store.all()}
        base, name, n = wf.name, wf.name, 2
        if name_key(name) in names:
            base = (copy_name or (lambda x: f"{x} (imported)"))(wf.name)[:MAX_NAME]
            name = base
        while name_key(name) in names:
            name, n = f"{base[:MAX_NAME - 4]} {n}", n + 1
        wf.name = name
        added.append(store.add(wf))
    return added


# --------------------------------------------------------------------------- names and phrases

_TASHKEEL = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_ARABIC_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})
# Words that do not tell one workflow from another: "my", "the", "workflow", in each language.
_FILLERS = frozenset("""
my the a an workflow please
mi mis el la los las un una flujo de del
mon ma mes le les l une du des
mijn het een
""".split())


def _fold_said(text: str) -> str:
    """``_fold``, with apostrophes as spaces and runs of spaces as one: how phrases are matched."""
    return " ".join(_fold(text).replace("\u2019", " ").replace("'", " ").split())


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = _TASHKEEL.sub("", text).translate(_ARABIC_FOLD)
    # Latin accents go (démarre = demarre); Arabic letters stay as they are.
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c) or ord(c) > 0x5ff)
    return unicodedata.normalize("NFC", text)


def _words(text: str) -> list[str]:
    folded = re.sub(r"[^\w\s]", " ", _fold(text).replace("'", " ").replace("’", " "))
    out = []
    for w in folded.split():
        if len(w) > 3 and w.startswith("ال"):
            w = w[2:]  # Arabic "the" is part of the word: روتين الصباح = روتين صباح
        if w not in _FILLERS:
            out.append(w)
    return out


def name_key(name: str) -> str:
    """How names are compared: case, accents, Arabic marks, "my" and "the" do not count."""
    return " ".join(_words(name))


def _names_of(wf: Workflow) -> list[str]:
    names = [wf.name, *wf.aliases]
    t = TEMPLATES.get(wf.template)
    if t is not None:
        names += template_names(t["name"])
    return names


def find(workflows: list[Workflow], phrase: str) -> Workflow | None:
    """The workflow ``phrase`` names: exactly (as ``name_key`` compares), else one clearly closest."""
    key = name_key(phrase)
    if not key:
        return None
    for wf in workflows:
        if any(name_key(n) == key for n in _names_of(wf)):
            return wf
    scored = []
    for wf in workflows:
        best = max((difflib.SequenceMatcher(None, key, name_key(n)).ratio() for n in _names_of(wf)), default=0.0)
        scored.append((best, wf))
    scored.sort(key=lambda p: p[0], reverse=True)
    if scored and scored[0][0] >= 0.86 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
        return scored[0][1]
    return None


# The words that start a request to run, rehearse or save a workflow, in every app language. Each
# entry is folded the way _fold folds what the user said (lower case, no accents, Arabic marks gone).
_POLITE = re.compile(
    r"^(?:(?:hey |ok |okay )?voxling[,:]?\s+)?(?:please |can you |could you |would you |من فضلك |لو سمحت |ممكن |"
    r"por favor |puedes |podrias |s il te plait |s il vous plait |peux tu |pouvez vous |alsjeblieft |kun je |"
    r"wil je )*", re.I)
_POLITE_END = re.compile(r"[\s,.!?؟]*(?:please|من فضلك|لو سمحت|por favor|s il te plait|s il vous plait|"
                         r"alsjeblieft|alstublieft)?[\s,.!?؟]*$", re.I)
RUN_WORDS = (
    "run", "start", "begin", "launch", "do", "play",
    "شغل", "شغلي", "ابدا", "نفذ", "نفذي", "اعمل", "اعملي", "شغل لي",
    "ejecuta", "ejecutar", "inicia", "iniciar", "empieza", "empezar", "comienza", "arranca", "lanza", "haz", "corre",
    "lance", "lancer", "demarre", "demarrer", "execute", "executer", "commence", "fais",
    "voer", "draai", "doe", "begin met", "start de",
)
PRACTICE_WORDS = (
    "practice", "practise", "rehearse", "try out", "dry run",
    "تدرب على", "تمرن على", "جرب", "تجربه",
    "practica", "ensaya", "prueba",
    "repete", "entraine toi sur", "teste",
    "oefen", "probeer",
)
_RUN_TAIL = re.compile(r"\s+(?:uit|now|now please|ahora|maintenant|nu|الان|دلوقتي)$")
_WITH = re.compile(r"\s+(?:with|using|con|avec|met|مع|ب)\s+", re.I)


def _strip_polite(text: str) -> str:
    text = _POLITE.sub("", text.strip())
    return _POLITE_END.sub("", text).strip()


def _after(words: tuple[str, ...], text: str) -> str | None:
    for w in sorted({_fold_said(x) for x in words}, key=len, reverse=True):  # folded as what was said is
        if text == w:
            return ""
        if text.startswith(w + " "):
            return text[len(w) + 1:].strip()
    return None


@dataclass
class RunRequest:
    workflow: Workflow
    practice: bool = False
    values: dict[str, str] = field(default_factory=dict)


def _values(workflow: Workflow, text: str) -> dict[str, str] | None:
    """``file budget.xlsx, date 2026-12-01`` -> values for the workflow's variables (None: not that form)."""
    wanted = {name_key(v): v for v in [*workflow.needed(), *BUILT_IN_VARIABLES]}
    out: dict[str, str] = {}
    for part in re.split(r"\s*(?:,|;|\band\b|\by\b|\bet\b|\ben\b|\sو)\s*", text):
        if not part.strip():
            continue
        m = re.match(r"\s*\{?([^\s=:{}]+)\}?\s*(?:=|:|\s)\s*(.+)$", part)
        if not m or name_key(m.group(1)) not in wanted:
            return None
        out[wanted[name_key(m.group(1))]] = m.group(2).strip().strip("\"'«»“”")
    return out or None


def match_run(text: str, workflows: list[Workflow]) -> RunRequest | None:
    """``text`` asks to run (or rehearse) one of ``workflows`` by name, in any app language.

    Only a saved name counts, so "start Excel" stays a normal request unless a workflow is called
    Excel."""
    if not workflows:
        return None
    said = _strip_polite(_fold_said(text))
    said = re.sub(r"[.!?؟]+$", "", said).strip()
    for words, practice in ((PRACTICE_WORDS, True), (RUN_WORDS, False)):
        rest = _after(words, said)
        if not rest:
            continue
        rest = _RUN_TAIL.sub("", rest).strip()
        wf = find(workflows, rest)
        if wf is None and not practice:
            # A name that itself starts with a run word ("Start my workday"), said as it is.
            wf = find(workflows, said)
        if wf is not None:
            return RunRequest(wf, practice)
        for m in _WITH.finditer(rest):  # "run my report with file budget.xlsx"
            wf = find(workflows, rest[:m.start()])
            values = _values(wf, rest[m.end():]) if wf is not None else None
            if wf is not None and values:
                # Values keep the user's own spelling: take them from what was typed, not the folded text.
                return RunRequest(wf, practice, _original_values(text, values))
    return None


def _original_values(text: str, values: dict[str, str]) -> dict[str, str]:
    """The values as typed (case and accents kept) where they can be found in ``text``."""
    out = {}
    for k, v in values.items():
        m = re.search(re.escape(v), unicodedata.normalize("NFKC", text), re.I)
        out[k] = m.group(0) if m else v
    return out


# Saving the job that just finished. "that" refers to the job; "this" and "it" usually mean a
# document ("save this as PDF"), so those count only with the word workflow or routine.
_SAVE_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"^(?:save|keep|store) (?:that|what you (?:just )?did|everything you (?:just )?did)(?: as| under)"
    r"(?: a| my)?(?:(?P<wf> workflow| routine) (?:called|named))? (?P<name>.+)$",
    r"^(?:save|keep|store) (?:this|it|that)(?: as| to| under)(?: a| my)? (?P<wf>workflow|routine) (?:called |named )?"
    r"(?P<name>.+)$",
    r"^(?:احفظ|احفظي|خزن|سجل)(?:ه|ها)? ?(?:ذلك|هذا|هذه|ده|دي|هاد|هيدا|اللي عملته)? ?(?:باسم|تحت اسم|علي انه)"
    r" (?:(?P<wf>سير عمل|روتين) (?:اسمه|باسم) )?(?P<name>.+)$",
    r"^(?:guarda|guardalo|graba) (?:eso )?(?:como|con el nombre(?: de)?) (?:un |mi )?"
    r"(?:(?P<wf>flujo(?: de trabajo)?|rutina) (?:llamad[oa]|que se llame) )?(?P<name>.+)$",
    r"^(?:enregistre|sauvegarde|garde|sauve) (?:ca|cela) (?:comme|sous(?: le nom)?) "
    r"(?:un |une |mon |ma )?(?:(?P<wf>workflow|flux|routine) (?:appelee?|nommee?) )?(?P<name>.+)$",
    r"^(?:sla|bewaar) dat (?:op )?als (?:een |mijn )?(?:(?P<wf>workflow|routine) (?:genaamd|met de naam) )?"
    r"(?P<name>.+?)(?: op)?$",
))
# A name like these is a file, not a workflow: "save that as PDF", "… as report.docx".
_FILE_LIKE = re.compile(r"\.\w{1,5}$|^(?:a |an )?(?:pdf|csv|txt|png|jpe?g|docx?|xlsx?|pptx?|word|excel|powerpoint|"
                        r"image|picture|photo|document|file|copy|draft|template|new file|نسخه|ملف|صوره|"
                        r"archivo|copia|imagen|fichier|copie|bestand|kopie|afbeelding)(?: file| document)?$", re.I)
_CREATE_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"^(?:make|create|add|set up|build|new) (?:a |me a |my |new )*(?:workflow|routine)(?: called| named)? "
    r"(?P<name>.+?)(?: that| which| to|:)\s+(?P<steps>.+)$",
    r"^(?:اعمل|اعملي|انشئ|سوي|سو|اصنع|ضيف|اضف)(?: لي)? (?:سير عمل|روتين)(?: جديد)? (?:اسمه|باسم|بإسم|بعنوان)? ?"
    r"(?P<name>.+?)(?:\s*:|\s+(?:اللي|الذي|التي|يقوم ب|بحيث))\s*(?P<steps>.+)$",
    r"^(?:crea|haz|anade|configura) (?:un |una |mi )?(?:flujo(?: de trabajo)?|rutina|workflow)(?: llamad[oa]| que se llame)? "
    r"(?P<name>.+?)(?: que| para|:)\s+(?P<steps>.+)$",
    r"^(?:cree|fais|ajoute|configure) (?:un |une |mon |ma )?(?:workflow|flux|routine)(?: appelee?| nommee?| qui s appelle)? "
    r"(?P<name>.+?)(?: qui| pour|:)\s+(?P<steps>.+)$",
    r"^(?:maak|voeg) (?:een |mijn )?(?:workflow|routine)(?: genaamd| met de naam| aan)? (?P<name>.+?)(?: die| dat|:)\s+"
    r"(?P<steps>.+)$",
))


@dataclass
class SaveRequest:
    name: str
    steps: list[str] | None = None  # None: from the job that just finished


def match_save(text: str) -> SaveRequest | None:
    """"save that as my morning routine" or "make a workflow called X that opens Excel, then …"."""
    raw = " ".join(unicodedata.normalize("NFKC", text).split())
    folded = _strip_polite(_fold_said(raw))
    folded = re.sub(r"[.!?؟]+$", "", folded).strip()
    for pattern in _CREATE_PATTERNS:
        m = pattern.match(folded)
        if m:
            name = _from_original(raw, m.group("name"))
            steps = split_description(_from_original(raw, m.group("steps")))
            if name and steps:
                return SaveRequest(name, steps)
    for pattern in _SAVE_PATTERNS:
        m = pattern.match(folded)
        if m:
            name = _from_original(raw, m.group("name"))
            name = re.sub(r"^(?:my|mi|mon|ma|mijn)\s+", "", name, flags=re.I).strip(" .\"'«»“”")
            if name and (m.group("wf") or not _FILE_LIKE.search(_fold(name))):
                return SaveRequest(name)
    return None


_PUNCT = " .,:;!?؟،\"'«»“”()"


def _from_original(raw: str, folded_part: str) -> str:
    """The part of what the user typed that ``folded_part`` (from the folded text) came from."""
    words = folded_part.split()
    if not words:
        return ""
    words = [w.strip(_PUNCT) for w in words]
    raw_words = raw.split()
    folded_words = [" ".join(x.strip(_PUNCT) for x in _fold_said(w).split()) for w in raw_words]
    n = len(words)
    for i in range(len(raw_words)):
        joined = " ".join(folded_words[i:]).split()
        if joined[:n] == words:
            # count the raw words that make up those n folded words
            taken, count = 0, 0
            for fw in folded_words[i:]:
                taken += len(fw.split())
                count += 1
                if taken >= n:
                    break
            return " ".join(raw_words[i:i + count]).strip(" .,:;\"'«»“”")
    return folded_part.strip()


# "then" in each language: where a description of steps is cut into steps.
_THEN = re.compile(
    r"\s*(?:;|\n|,?\s+(?:and then|then|after that|afterwards|next|finally|ثم|وبعدين|وبعد كده|بعد ذلك|بعدها|و بعدين|"
    r"luego|despues|y luego|y despues|por ultimo|puis|ensuite|et puis|apres ca|enfin|daarna|en dan|dan|vervolgens|"
    r"tot slot)\s+|،\s*ثم\s+)", re.I)
_COMMA = re.compile(r"\s*[,،]\s*")
_STEP_VERBS = frozenset("""
open opens close closes show shows start starts save saves play plays sort sorts tidy tidies create creates make makes
send sends check checks find finds read reads write writes turn turns set sets mute mutes lock locks put puts move moves
copy copies add adds empty empties clean cleans arrange arranges snap snaps go goes search searches look looks
افتح يفتح اغلق يغلق اقفل يقفل اعرض يعرض شغل يشغل احفظ يحفظ رتب يرتب انشئ ينشئ ابحث يبحث
abre abrir cierra cerrar muestra mostrar guarda guardar ordena crea crear busca pon reproduce
ouvre ouvrir ferme fermer affiche afficher enregistre range trie cree cherche mets joue lance
open sluit toon laat bewaar sla sorteer maak zoek speel zet
""".split())


def split_description(text: str) -> list[str]:
    """"opens Excel, then budget.xlsx, then shows my tasks" -> ["Open Excel", "Open budget.xlsx", …].

    Cuts at "then" (in each language), semicolons and new lines, and at a comma that starts a new
    verb. A piece with no verb of its own borrows the verb before it ("then budget.xlsx")."""
    out: list[str] = []
    for chunk in _THEN.split(text or ""):
        chunk = (chunk or "").strip(" ,.;:")
        if not chunk:
            continue
        pieces = _COMMA.split(chunk)
        merged: list[str] = []
        for p in pieces:
            first = _fold(p.split(" ", 1)[0]) if p.strip() else ""
            if merged and first not in _STEP_VERBS:
                merged[-1] += ", " + p
            else:
                merged.append(p)
        out.extend(m.strip(" ,.;:") for m in merged if m.strip(" ,.;:"))
    steps: list[str] = []
    last_verb = ""
    for piece in out:
        words = piece.split(" ", 1)
        first = _fold(words[0])
        if first in _STEP_VERBS:
            verb = _imperative(words[0])
            piece = verb + (" " + words[1] if len(words) > 1 else "")
            last_verb = verb
        elif last_verb:
            piece = f"{last_verb} {piece}"
        if piece:
            steps.append(piece[0].upper() + piece[1:] if piece[0].islower() else piece)
    return steps[:MAX_STEPS]


_BASE_VERBS = frozenset("""
open close show start save play sort tidy create make send check find read write turn set mute lock put move copy
add empty clean arrange snap go search look
""".split())


def _imperative(word: str) -> str:
    """English third person to an order ("opens" -> "open", "tidies" -> "tidy"); other words as they are."""
    w = word.lower()
    if w in _BASE_VERBS:
        return word
    for suffix, base in (("ies", "y"), ("es", ""), ("s", "")):
        if w.endswith(suffix) and w[: -len(suffix)] + base in _BASE_VERBS:
            return word[: -len(suffix)] + base
    return word


def steps_from_text(lines: list[str]) -> list[Step]:
    """Step texts as the Live model or the editor writes them: a request, or ``do skill.name {json}``."""
    out = []
    for i, line in enumerate(lines):
        line = " ".join(str(line or "").split())
        if not line:
            continue
        m = re.fullmatch(r"(?:do\s+)?([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)\s*(\{.*\})?", line)
        if m and (line.startswith("do ") or m.group(2)):
            try:
                args = json.loads(m.group(2)) if m.group(2) else {}
            except ValueError:
                raise WorkflowError(fmt("Step {n}: the arguments are not valid.", n=i + 1)) from None
            out.append(step_from_dict({"kind": "skill", "skill": m.group(1), "args": args}, i + 1))
        else:
            out.append(step_from_dict({"kind": "request", "text": line}, i + 1))
    return out


def make_workflow(name: str, steps: list[Step], *, source: str = "manual",
                  variables: dict[str, str] | None = None) -> Workflow:
    wf = Workflow(new_id(), clean_name(name), list(steps), dict(variables or {}), source=source)
    if not wf.steps:
        raise WorkflowError(N_("A workflow needs at least one step."))
    for v in wf.needed():
        wf.variables.setdefault(v, "")
    return workflow_from_dict(wf.to_dict(), strict=False)


# --------------------------------------------------------------------------- from a finished job


def steps_from_run(rows: list[dict], request: str = "") -> list[Step]:
    """The steps of a finished run, from its run-history rows.

    A job done by skill calls alone (every acting step a ``do`` line that worked) is kept as those
    calls; anything that clicked or typed is kept as the user's own request(s), which the planner
    works out again next time. Never what Voxling read from the screen."""
    from ..core import guest_card
    from ..core.commands import CommandError, parse_line, skill_call

    title = ""
    for r in rows:
        if r.get("kind") == "start":
            title = str(r.get("title") or "")
            if r.get("provider") == "workflow":  # a workflow's own run: its steps, as requests
                texts = [re.sub(r"^\d+\.\s*", "", str(x.get("raw") or "")) for x in rows if x.get("kind") == "step"]
                # A step that holds a masked address ("***@...") is left out, never kept: nobody has that address.
                # (A workflow's own run keeps its steps as the user wrote them: ``history.RunLog``.)
                texts = [t for t in texts if not guest_card.kept_out(t)]
                out = []
                for t in texts:
                    try:
                        out.append(step_from_dict({"kind": "request", "text": t[:MAX_TEXT]}, len(out) + 1))
                    except WorkflowError:
                        continue
                if out:
                    return out[:MAX_STEPS]
            break
    heard = [str(r.get("text") or "").strip() for r in rows if r.get("kind") == "heard"]
    skills: list[Step] = []
    only_skills = True
    acted = False
    for r in rows:
        if r.get("kind") != "step":
            continue
        raw = str(r.get("raw") or "")
        try:
            cmd = parse_line(raw)
        except CommandError:
            continue
        if cmd.verb in ("say", "ask", "done", "point", "circle", "arrow", "highlight", "clear", "wait"):
            continue
        acted = True
        if cmd.verb != "do" or r.get("ok") is False or guest_card.kept_out(raw):
            # ``kept_out``: a guest's address is not kept in the history, so this call can not be made again from its
            # row. The user's own request is kept instead, and worked out again.
            only_skills = False
            continue
        try:
            name, args = skill_call(cmd)
            skills.append(step_from_dict({"kind": "skill", "skill": name, "args": args}, len(skills) + 1))
        except (CommandError, WorkflowError):
            only_skills = False
    if acted and only_skills and skills:
        return skills[:MAX_STEPS]
    asks = [h for h in heard if _is_request(h)] if heard else []
    texts = asks or [request or title]
    out = []
    for t in texts:
        t = " ".join(t.split())
        if not t:
            continue
        try:
            out.append(step_from_dict({"kind": "request", "text": t[:MAX_TEXT]}, len(out) + 1))
        except WorkflowError:
            continue  # a line with a key in it is left out, never kept
    return out[:MAX_STEPS]


_CHAT = re.compile(r"^(?:yes|yeah|yep|no|nope|ok|okay|thanks|thank you|hi|hello|stop|نعم|اه|ايوه|لا|شكرا|تمام|"
                   r"si|sí|gracias|hola|oui|non|merci|bonjour|ja|nee|dank je|hallo)\b[\s.!?]*$", re.I)


def _is_request(line: str) -> bool:
    words = line.split()
    return len(words) >= 2 and not _CHAT.match(_fold(line)) and not match_save(line) and not line.endswith("?")


# --------------------------------------------------------------------------- starter templates

# Each starter works with what Voxling has today. Names and steps are English (marked for
# translation); ``make_template`` writes them in the language the user reads.
TEMPLATES: dict[str, dict] = {
    "workday": {
        "name": N_("Start my workday"),  # tr: name of a starter workflow
        "about": N_("Opens the apps and files you name, and shows today's Todoist tasks when Todoist is connected."),  # tr: what a starter workflow does
        "steps": [
            {"kind": "request", "text": N_("Open {apps}")},  # tr: a workflow step; keep {apps}: the apps and files the user names
            {"kind": "request", "text": N_("Show my Todoist tasks for today"), "only_if": "connected:todoist"},  # tr: a workflow step
        ],
        "variables": {"apps": ""},
    },
    "tidy": {
        "name": N_("Tidy my desktop"),  # tr: name of a starter workflow
        "about": N_("Sorts the icons on your desktop by type."),  # tr: what a starter workflow does
        "steps": [{"kind": "skill", "skill": "files.sort_desktop", "args": {"by": "type"}}],
        "variables": {},
    },
    "endday": {
        "name": N_("End of day"),  # tr: name of a starter workflow
        "about": N_("Saves your open Word, Excel and PowerPoint files, then closes your apps. It asks first."),  # tr: what a starter workflow does
        "steps": [
            {"kind": "request", "text": N_("Save every open Word, Excel and PowerPoint file")},  # tr: a workflow step
            {"kind": "request", "text": N_("Close my open apps, except Voxling")},  # tr: a workflow step
        ],
        "variables": {},
    },
}
TEMPLATE_LANGUAGES = ("en", "ar", "es", "fr", "nl")


def template_names(english: str) -> list[str]:
    """A starter's name in every language Voxling's interface comes in."""
    names = [english]
    try:
        from ..ui.i18n import load_catalogue

        for code in TEMPLATE_LANGUAGES[1:]:
            name = load_catalogue(code).get(english)
            if name:
                names.append(name)
    except Exception:  # the catalogues are optional here; English always matches
        pass
    return names


def make_template(key: str, translate: Callable[[str], str] = lambda s: s,
                  variables: dict[str, str] | None = None) -> Workflow:
    t = TEMPLATES[key]
    steps = []
    for i, s in enumerate(t["steps"]):
        s = dict(s)
        if s["kind"] == "request":
            s["text"] = translate(s["text"])
        steps.append(step_from_dict(s, i + 1))
    values = dict(t["variables"])
    values.update(variables or {})
    wf = Workflow(new_id(), clean_name(translate(t["name"])), steps, values, template=key, source="template")
    return workflow_from_dict(wf.to_dict(), strict=False)


# --------------------------------------------------------------------------- filling variables


def built_in_values(now: float | None = None) -> dict[str, str]:
    t = time.localtime(now if now is not None else time.time())
    day = 86400
    stamp = time.mktime(t)
    return {
        "date": time.strftime("%Y-%m-%d", t),
        "time": time.strftime("%H:%M", t),
        "weekday": time.strftime("%A", t),
        "yesterday": time.strftime("%Y-%m-%d", time.localtime(stamp - day)),
        "tomorrow": time.strftime("%Y-%m-%d", time.localtime(stamp + day)),
        "month": time.strftime("%B", t),
        "year": time.strftime("%Y", t),
    }


def missing_values(wf: Workflow, values: dict[str, str] | None = None) -> list[str]:
    given = {k: v for k, v in (values or {}).items() if str(v).strip()}
    return [v for v in wf.needed() if not given.get(v) and not wf.variables.get(v, "").strip()]


def _fill_text(text: str, values: dict[str, str]) -> str:
    return _VAR.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _fill_args(value: Any, values: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _fill_text(value, values)
    if isinstance(value, dict):
        return {k: _fill_args(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill_args(v, values) for v in value]
    return value


def filled(step: Step, values: dict[str, str]) -> Step:
    if step.kind == "request":
        return Step("request", text=_fill_text(step.text, values), only_if=step.only_if)
    return Step("skill", skill=step.skill, args=_fill_args(step.args, values), only_if=step.only_if)


def values_for(wf: Workflow, given: dict[str, str] | None = None, now: float | None = None) -> dict[str, str]:
    out = built_in_values(now)
    out.update({k: v for k, v in wf.variables.items() if v.strip()})
    out.update({k: str(v) for k, v in (given or {}).items() if str(v).strip()})
    for k, v in list(out.items()):
        out[k] = scrub(" ".join(str(v).split()))[:MAX_VALUE]
    return out


# --------------------------------------------------------------------------- running

# Set while a workflow step runs: the brain then hands its task views and its end to the workflow
# instead of the panel, and keeps no run-history entry of its own (the workflow keeps one).
STEP_VIEW: contextvars.ContextVar[Callable[[dict], None] | None] = contextvars.ContextVar(
    "voxling_workflow_step", default=None)


@dataclass
class StepReport:
    text: str
    state: str = "pending"  # pending | running | ok | failed | skipped
    detail: str = ""


@dataclass
class WorkflowOutcome:
    state: str  # done | interrupted | failed | gave_up (history.END_STATES)
    summary: str = ""
    failed_step: int | None = None  # 1-based, when a step failed
    reason: str = ""
    steps: list[StepReport] = field(default_factory=list)
    practice: bool = False


def _step_end(outcome: Any) -> tuple[str, str]:
    """(end state, why) of one step's brain outcome."""
    state = getattr(outcome, "state", "failed")
    ended = getattr(outcome, "history_state", None)
    end = ended() if callable(ended) else ("interrupted" if state == "stopped" else state)
    summary = str(getattr(outcome, "summary", "") or "")
    if state == "waiting":
        return END_FAILED, fmt("It needs your answer: {question}",  # tr: why a workflow step stopped; {question} is what Voxling asked
                               question=getattr(outcome, "question", "") or summary)
    if state == "done" and end in (END_DONE, "unconfirmed"):
        return END_DONE, summary
    if end == END_INTERRUPTED or state == "stopped":
        return END_INTERRUPTED, summary
    return (END_GAVE_UP if end == END_GAVE_UP else END_FAILED), summary or N_("That did not work.")


class WorkflowRun:
    """Runs one workflow, a step at a time, through ``brain`` (``Brain.run``).

    ``ask_continue(step_no, step_text, why)`` is asked after a step fails (and before the last); a
    yes goes on with the next step. Without it a failed step ends the run, and the result says which
    step to continue from. ``connected(app_id)`` tells whether an app connection is on."""

    def __init__(self, wf: Workflow, *, brain: Any, events: Any, settings: Any, mode: str,
                 values: dict[str, str] | None = None, start_at: int = 1,
                 ask_continue: Callable[[int, str, str], Awaitable[bool]] | None = None,
                 connected: Callable[[str], bool] | None = None, history: bool = True, drafts: Any = None,
                 task_id: str = "", should_stop: Callable[[], Any] | None = None) -> None:
        """``should_stop()``: checked before each step and when a step was stopped; truthy ends the run.
        A string is the reason shown (such as the spending limit)."""
        self.wf = wf
        self.brain = brain
        self.events = events
        self.settings = settings
        self.mode = mode
        self.values = values_for(wf, values)
        self.start_at = max(1, int(start_at or 1))
        self.ask_continue = ask_continue
        self.connected = connected or app_connected
        self.history = history
        self.drafts = drafts
        self.task_id = task_id or f"wf-{new_id()}"
        self.should_stop = should_stop or (lambda: False)
        self.started = time.time()
        self.reports = [StepReport(describe_step(filled(s, self.values))) for s in wf.steps]
        self._summary = ""

    # -- the panel and the orb
    def _publish(self, state: str = "running", summary: str = "") -> None:
        title = self.wf.name if self.mode != "dry-run" else fmt("{name} (Practice)", name=self.wf.name)  # tr: a workflow's name while it is rehearsed in Practice
        try:
            self.events.task({
                "id": self.task_id, "title": title, "mode": self.mode, "state": state,
                "steps": [{"text": r.text, "state": r.state, "detail": r.detail} for r in self.reports],
                "summary": summary, "started": self.started, "workflow": self.wf.id,
            })
        except Exception:
            log.exception("could not show the workflow's progress")

    def _orb(self, n: int) -> None:
        try:
            self.events.state("working", fmt("Step {n} of {total}", n=n, total=len(self.wf.steps)))  # tr: progress of a workflow beside the orb; keep it short
        except Exception:
            pass

    def _inner_view(self, i: int) -> Callable[[dict], None]:
        def hook(view: dict) -> None:
            steps = view.get("steps") or []
            last = next((s for s in reversed(steps) if s.get("text")), None)
            if last is not None:
                self.reports[i].detail = str(last.get("text", ""))[:160]
            self._publish()
        return hook

    async def _one(self, i: int, step: Step) -> tuple[str, str]:
        from ..core.commands import format_command, skill_command

        token = STEP_VIEW.set(self._inner_view(i))
        try:
            if step.kind == "request":
                outcome = await self.brain.run(step.text, self.mode, drafts=self.drafts)
            else:
                line = format_command(skill_command(step.skill, step.args))
                outcome = await self.brain.run(self.reports[i].text, self.mode, lines=[line], drafts=self.drafts)
        finally:
            STEP_VIEW.reset(token)
        return _step_end(outcome)

    def _stopped(self, n: int, total: int, why_stop: Any, practice: bool, why: str = "") -> WorkflowOutcome:
        return _stopped_outcome(n, total, why_stop, practice, why)

    async def run(self) -> WorkflowOutcome:
        from .history import RunLog

        s = self.settings
        practice = self.mode == "dry-run"
        log_on = bool(self.history and getattr(s, "history_enabled", True))
        runlog = RunLog(self.wf.name, self.mode, "workflow", enabled=log_on)
        runlog.event("note", text=fmt("Workflow with {n} steps", n=len(self.wf.steps)))  # tr: a line in History for a workflow run
        out = WorkflowOutcome(END_DONE, practice=practice)
        total = len(self.wf.steps)
        for i, report in enumerate(self.reports):
            if i + 1 < self.start_at:
                report.state, report.detail = "skipped", N_("Done before")  # tr: a workflow step that was done in an earlier try
        self._publish()
        try:
            for i, raw in enumerate(self.wf.steps):
                n = i + 1
                if n < self.start_at:
                    continue
                report = self.reports[i]
                why_stop = self.should_stop()
                if why_stop:  # Esc twice between two steps, or a spending limit
                    out = self._stopped(n, total, why_stop, practice)
                    break
                step = filled(raw, self.values)
                if step.only_if.startswith("connected:") and not self.connected(step.only_if.split(":", 1)[1]):
                    report.state = "skipped"
                    report.detail = fmt("Skipped: {app} is not connected.",  # tr: why a workflow step was skipped; {app} is an app such as Todoist
                                        app=_app_name(step.only_if.split(":", 1)[1]))
                    runlog.event("step", raw=f"{n}. {report.text}", ok=True, state="skipped", detail=report.detail)
                    self._publish()
                    continue
                report.state = "running"
                report.detail = ""
                self._orb(n)
                self._publish()
                end, why = await self._one(i, step)
                ok = end == END_DONE
                report.state = "ok" if ok else "failed"
                report.detail = (why or "")[:200] if not ok or practice else report.detail
                runlog.event("step", raw=f"{n}. {report.text}", ok=ok, error="" if ok else why[:200])
                self._publish()
                if ok:
                    continue
                if end == END_INTERRUPTED:
                    out = self._stopped(n, total, self.should_stop() or True, practice, why)
                    break
                more = n < total
                if more and self.ask_continue is not None:
                    try:
                        go_on = await self.ask_continue(n, report.text, why)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        go_on = False
                    if go_on:
                        runlog.event("answer", text=N_("Continue"))
                        continue
                out = WorkflowOutcome(end, stopped_at(n, total, report.text, why), n, why, practice=practice)
                break
        except asyncio.CancelledError:
            for r in self.reports:
                if r.state in ("running", "pending"):
                    r.state = "skipped"
            self._publish("stopped", N_("Stopped."))
            runlog.close(END_INTERRUPTED, N_("Stopped."))
            raise
        for r in self.reports:
            if r.state in ("running", "pending"):
                r.state = "skipped"
        if out.state == END_DONE:
            out.summary = (fmt("Practice: rehearsed \"{name}\", {n} steps. Nothing was changed.",  # tr: the end of a rehearsed workflow
                               name=self.wf.name, n=total) if practice else
                           fmt("Finished \"{name}\": {n} steps.", name=self.wf.name, n=total))  # tr: the end of a workflow
        out.steps = self.reports
        panel_state = {END_DONE: "done", END_INTERRUPTED: "stopped"}.get(out.state, "failed")
        self._publish(panel_state, out.summary)
        runlog.close(out.state, out.summary[:350])
        try:
            if out.state == END_DONE:
                self.events.state("done", out.summary[:80])
            elif out.state == END_INTERRUPTED:
                self.events.state("paused", N_("Stopped"))
            else:
                self.events.state("error", out.summary[:80])
        except Exception:
            pass
        return out


def _stopped_outcome(n: int, total: int, why_stop: Any, practice: bool, why: str = "") -> WorkflowOutcome:
    if isinstance(why_stop, str) and why_stop:
        summary = fmt("Stopped at step {n} of {total}: {why}",  # tr: a workflow was stopped before or during a step; {why} is the reason
                      n=n, total=total, why=why_stop.strip().rstrip(".") + ".")
        return WorkflowOutcome(END_INTERRUPTED, summary, n, why_stop, practice=practice)
    return WorkflowOutcome(END_INTERRUPTED, N_("Stopped."), n, why, practice=practice)


def stopped_at(n: int, total: int, text: str, why: str) -> str:
    return fmt("Stopped at step {n} of {total} ({step}): {why}",  # tr: a workflow stopped at a step that failed; {step} is that step, {why} the reason
               n=n, total=total, step=text[:80], why=(why or "").strip().rstrip(".")[:160] + ".")


def describe_step(step: Step) -> str:
    """How a step reads for the user: the request, or what the skill call does."""
    if step.kind == "request":
        return step.text
    try:
        import importlib
        import importlib.util

        from ..skills.base import get
        from ..skills.runner import describe_call

        group = step.skill.split(".", 1)[0]
        if get(step.skill) is None and group.isidentifier() and importlib.util.find_spec(f"voxling.skills.{group}"):
            importlib.import_module(f"voxling.skills.{group}")  # a built-in group not loaded yet registers on import
        return describe_call(step.skill, step.args)
    except Exception:
        return step.label()


def _app_name(app_id: str) -> str:
    try:
        from ..connections.catalog import CURATED

        for spec in CURATED:
            if spec.id == app_id:
                return spec.name
    except Exception:
        pass
    return app_id.capitalize()


def app_connected(app_id: str) -> bool:
    """Whether the app connection ``app_id`` is connected (a command-line app: ready to ask) and switched on now."""
    try:
        from ..connections import manager as M

        mgr = M.current()
        if mgr is None:
            return False
        return mgr.status(app_id).state in (M.CONNECTED, M.RECONNECTING, M.READY) and mgr.config.is_on(app_id)
    except Exception:
        return False
