"""The job worker: a request of several steps runs on a text model, not on the live model.

Why: on ``gemini-4-live`` every reply re-reads the whole conversation (instruction, tools and everything
said: 8-25k tokens), there is no prompt caching (setup refuses ``cacheControl``), and a chain of tool steps
is one reply per step. Measured on 21 Dec 2026 (``scripts/live_cost_bench.py --chains``) a ten-step request
cost about ten live replies. Here the same steps run on ``gemini-4-hydrogen`` through ``generateContent``:
each step only appends to the request, so Google's implicit cache serves everything before it at 5% of
the input price, and the live model gets one note with the outcome (two replies: the hand-off, the answer).

What does not change: every step goes through the session's own ``run_step`` (``LiveTools.call``), so the
safety gate, the questions before risky steps, receipts, evidence for the done-claim guard, the request
check, ``count_check``, private mode, the timing line and the spending ledger see exactly what they see when
the live model calls the tool itself. A step that needs the user's yes ends the job ("waiting"): the live
model asks, and ``confirm`` resumes that step as it always has.

The worker never talks to the user. Its calls are booked in the ledger as this conversation's spend.
"""
from __future__ import annotations

import contextvars
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

import httpx

from ...core.types import Usage
from ...skills import counted, end_state, one_each
from .base import ToolSpec
from .task_record import TaskRecord, is_follow_up, keep

log = logging.getLogger("voxling.live.worker")

MODEL = "gemini-3.5-flash-lite"  # $0.30 a million in, $0.03 cached, $2.50 out (Dec 2026); see the fix log
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
CACHE_URL = "https://generativelanguage.googleapis.com/v1beta/cachedContents"
CACHE_TTL_S = 900  # the instruction and tools, cached for the next jobs of the conversation
# Explicit caching (cachedContents): storage per million tokens an hour (Google's page, 21 Dec 2026). Gemini 4
# models take implicit caching only, which serves a job's later steps but not the next job's first one.
CACHE_STORAGE_USD = {"gemini-3.5-flash-lite": 1.00, "gemini-3.8-flash": 1.00, "gemini-3.6-flash": 1.00}
THINKING = "low"
REQUEST_S = 60.0
MAX_STEPS = 25  # model replies in one job
REPEATS = 2  # the same step with the same arguments: refused after it ran this many times
MAX_RESULT_CHARS = 12_000  # one step's result as the worker sees it (a long file read is cut here)
WORKER_TOOLS = ("rules", "act", "look", "find", "check")
_DROP = frozenset({"minLength", "maxLength", "default", "minItems", "maxItems", "minimum", "maximum"})
FINISH = "finish"
SCREEN = "screen_job"
# The strong worker (Settings > Conversation > "Hand multi-step jobs to a worker"): work in an app no skill covers
# goes to the screen worker (brain/screen_worker.py: it sees the window and its controls and works it step by step),
# which answers this call when that part is done.
SCREEN_SPEC = ToolSpec(
    SCREEN,
    "Hand work inside one app window that no skill covers to Voxling's screen worker (Notepad, Paint, Settings, "
    "Calculator, a program's own dialogs and forms, any page or app shown on the screen): op start, text: that part "
    "of the job in plain words, with every name, number and text it needs. It sees the window, works it and checks "
    "it, then answers with how it went. Dragging, sliders and drawn content always go here.",
    {"type": "object", "properties": {"op": {"type": "string", "enum": ["start"]}, "text": {"type": "string"}},
     "required": ["op", "text"]},
)
BRAIN_RULES = (
    "Plan the whole request first, then do it in as few steps as the results allow: one whole-job skill when one "
    "covers it (its summary says what it does in one call), else one skill per part. Work inside an app or a web "
    "page that no skill covers (a form, a dialog, a list, an app you do not know, Teams' or a web app's own screen) "
    "goes to screen_job with that part of the job, even when the screen note lists its controls: it sees the "
    "window, works it and checks the result. Use act only to open an app or press one key. Never repeat a step "
    "that already worked. Call finish as soon as every part is done or something cannot be done.\n"
    "A follow-up to an earlier task (\"make them longer\", \"email that file\", \"move that event\") works on what "
    "that task made, as Voxling's record of it lists (paths, events, drafts): never search the Desktop or the "
    "user's folders for them. To change documents it made, read them with office.word_read (paths: the record's "
    "paths), write the new texts yourself, then call office.word_rewrite once with every document.\n\n"
)
# True inside the worker's task: its own steps pass the "a job is running" guards, and look sends no picture to
# the live model.
IN_WORKER: contextvars.ContextVar[bool] = contextvars.ContextVar("voxling_in_job_worker", default=False)
# The topics whose rules (topics.py) this job has read. Each job is a conversation of its own.
RULES_READ: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("voxling_job_rules_read", default=None)

FINISH_SPEC = ToolSpec(
    FINISH,
    "End the job. ok true only when the results show every part of the request was done. summary: one or two "
    "plain sentences for the user: what was done, and every fact, number or name they asked for, exactly as the "
    "results gave it. When something failed or could not be checked, say which part.",
    {"type": "object", "properties": {"ok": {"type": "boolean"}, "summary": {"type": "string"}},
     "required": ["ok", "summary"]},
)

PREAMBLE = (
    "You are Voxling's job worker. The live voice assistant handed you one request of the user's; you carry it "
    "out step by step with the tools, then call finish. Nobody hears you and nobody answers you: never ask "
    "questions, never wait for the user, never write speech. Call the next tool straight away; several "
    "independent steps may go in one reply. When a result says needs_confirmation, stop: call finish with ok "
    "false and say what needs the user's yes (Voxling asks them). Use only what the results show: never claim a "
    "step worked unless its result says so, never invent addresses, files or facts. The instructions below are "
    "the voice assistant's: follow every rule about tools, skills, safety and the screen; ignore what they say "
    "about speaking, voice, languages and talking to the user. Here each skill is a function of its own, named "
    "like files.find, with its arguments as fields: where the instructions say to call skill with a name and "
    "args, call that skill's function instead.\n\n"
)


@dataclass
class JobOutcome:
    """How a job ended. ``state``: done | failed | waiting | asking | stopped | unconfirmed. ``asking``: a step
    asked the user something (where to save); the job can go on from there (``JobWorker.resume``)."""

    state: str
    summary: str = ""
    steps: int = 0  # tool calls run
    calls: int = 0  # model replies
    usage: Usage = field(default_factory=Usage)
    usd: float = 0.0
    asking: dict | None = None  # the step result that needs the user's yes ("waiting")
    seconds: float = 0.0
    record: TaskRecord | None = None  # what the job made and touched, step by step (``task_record``)
    end: Any = None  # the look at the end of the job (``skills.end_state.EndState``)

    @property
    def outcome(self) -> str:
        """What the live model may say, worked out from what is there at the end (``skills.end_state``), not from the
        worker's words or from a doubt one step left on the way: verified (everything asked for is there, and every
        change was read back or checked), incomplete (some of it is there, and what is missing is known),
        not_verified (a change nobody could confirm; or the worker never said it was done), failed, asking, waiting,
        stopped."""
        rec = self.record
        if rec is not None and rec.missing and self.state in ("done", "unconfirmed", "failed"):
            return "incomplete" if rec.there else "failed"
        if self.state == "done":
            return "not_verified" if rec is not None and (rec.unverified or self.untaken) else "verified"
        return {"unconfirmed": "not_verified"}.get(self.state, self.state)

    @property
    def untaken(self) -> list[str]:
        """Changes a reading shows did not take."""
        return list(getattr(self.end, "failed", None) or [])


Step = Callable[[str, dict], Awaitable[dict]]


def worker_specs(specs: Sequence[ToolSpec], skills: Any = None) -> list[ToolSpec]:
    """The live tools the worker may use (no talking, mode, privacy, confirm or other jobs), every skill as a
    function of its own with its real arguments, and finish. (The live model's ``skill`` tool takes the arguments
    as JSON written in a string; a text model cut that string short and looped, 21 Dec 2026.)"""
    out = [t for t in specs if t.name in WORKER_TOOLS]
    for name, skill in sorted((skills or {}).items()):
        params = _slim(getattr(skill, "params", None) or {"type": "object", "properties": {}})
        out.append(ToolSpec(name, str(getattr(skill, "summary", "") or name)[:400], params))
    return out + [FINISH_SPEC]


def _slim(schema: Any, top: bool = True) -> Any:
    """A skill's JSON Schema without limits and hidden fields, with long field notes cut (fewer tokens)."""
    if isinstance(schema, list):
        return [_slim(x, False) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in _DROP or k.startswith("x-"):
            continue
        if k == "properties" and isinstance(v, dict):
            v = {pk: _slim(pv, False) for pk, pv in v.items() if not (isinstance(pv, dict) and pv.get("x-unlisted"))}
        elif k == "description" and isinstance(v, str) and not top:
            v = v if len(v) <= 160 else v[:157] + "..."
        else:
            v = _slim(v, False)
        out[k] = v
    return out


def _clip(result: Any) -> dict:
    out = dict(result) if isinstance(result, dict) else {"result": result}
    text = json.dumps(out, ensure_ascii=False, default=str)
    if len(text) <= MAX_RESULT_CHARS:
        return out
    return {"result_cut": text[:MAX_RESULT_CHARS], "note": "The result was longer and is cut here."}


def usage_of(meta: Any) -> Usage:
    """``usageMetadata`` of generateContent -> Usage (input includes the cached part; thoughts are output)."""
    meta = meta if isinstance(meta, dict) else {}

    def n(key: str) -> int:
        try:
            return max(0, int(meta.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    return Usage(input_tokens=n("promptTokenCount") + n("toolUsePromptTokenCount"),
                 output_tokens=n("candidatesTokenCount") + n("thoughtsTokenCount"),
                 cached_tokens=n("cachedContentTokenCount"))


class WorkerError(RuntimeError):
    pass


class GeminiWorkerModel:
    """``generateContent`` with function calling. Stateless: the whole job so far goes every time, which is
    what lets the cache serve all of it but the newest step. On a model with explicit caching
    (``CACHE_STORAGE_USD``) the instruction and tools are cached once per conversation (``CACHE_TTL_S``), so a
    job's first step reads them at the cached price too (measured 21 Dec 2026: without it each job paid ~27k
    tokens in full). Keep one of these for the whole conversation; ``aclose`` at its end."""

    def __init__(self, key: str, model: str = MODEL, *, client: httpx.AsyncClient | None = None,
                 thinking: str = THINKING, clock: Callable[[], float] = time.monotonic) -> None:
        self.key = key
        self.model = model
        self.thinking = thinking
        self._client = client
        self._clock = clock
        self._cache: tuple[str, str, float] | None = None  # (name, what it holds, usable until)
        self._cache_failed = False
        self.extra_usd = 0.0  # cache storage not yet booked (``take_extra``)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            from ...core.private import httpx_guard

            self._client = httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_S, connect=10.0),
                                             event_hooks={"request": [httpx_guard]})
        return self._client

    @staticmethod
    def _tools(tools: Sequence[ToolSpec]) -> list[dict]:
        return [{"functionDeclarations": [
            {"name": t.name, "description": t.description,
             "parametersJsonSchema": t.parameters or {"type": "object", "properties": {}}}
            for t in tools]}]

    def body(self, system: str, tools: Sequence[ToolSpec], contents: list[dict], cache: str = "") -> dict:
        config: dict[str, Any] = {"temperature": 0.2}
        from ..providers.gemini_provider import thinking_levels

        if self.thinking and self.thinking in (thinking_levels(self.model) or ()):
            config["thinkingConfig"] = {"thinkingLevel": self.thinking}
        if cache:
            return {"cachedContent": cache, "contents": contents, "generationConfig": config}
        # AUTO, not ANY: forced calls with every skill's schema are refused ("too many states for serving").
        return {"systemInstruction": {"parts": [{"text": system}]}, "tools": self._tools(tools),
                "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}}, "contents": contents,
                "generationConfig": config}

    def take_extra(self) -> float:
        extra, self.extra_usd = self.extra_usd, 0.0
        return extra

    async def _cached(self, system: str, tools: Sequence[ToolSpec]) -> tuple[str, Usage]:
        """The name of a cache holding this instruction and these tools ("" when there is none), and what
        making one cost now."""
        rate = CACHE_STORAGE_USD.get(self.model)
        if rate is None or self._cache_failed:
            return "", Usage()
        import hashlib

        what = hashlib.sha256((system + json.dumps(self._tools(tools), sort_keys=True)).encode("utf-8")).hexdigest()
        now = self._clock()
        if self._cache is not None and self._cache[1] == what and now < self._cache[2]:
            return self._cache[0], Usage()
        body = {"model": f"models/{self.model}", "systemInstruction": {"parts": [{"text": system}]},
                "tools": self._tools(tools), "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
                "ttl": f"{CACHE_TTL_S}s"}
        try:
            r = await self._http().post(CACHE_URL, headers={"x-goog-api-key": self.key}, json=body)
            data = r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            data = {}
        name = str(data.get("name") or "")
        if not name:
            self._cache_failed = True  # this key or model cannot cache: go on without, as before
            log.info("job worker: no explicit cache (%s)", getattr(locals().get("r"), "status_code", "error"))
            return "", Usage()
        tokens = int((data.get("usageMetadata") or {}).get("totalTokenCount") or 0)
        self.extra_usd += tokens * rate * CACHE_TTL_S / 3600 / 1_000_000
        self._cache = (name, what, now + CACHE_TTL_S - 60)
        return name, Usage(input_tokens=tokens)  # writing it is billed as input once

    async def next(self, system: str, tools: Sequence[ToolSpec], contents: list[dict]) -> tuple[dict, Usage]:
        """One reply: (the model's content, its usage)."""
        cache, made = await self._cached(system, tools)
        body = self.body(system, tools, contents, cache)
        try:
            r = await self._http().post(URL.format(model=self.model), headers={"x-goog-api-key": self.key}, json=body)
            if r.status_code in (400, 403, 404) and cache:  # the cache is gone (expired early, deleted)
                self._cache = None
                r = await self._http().post(URL.format(model=self.model), headers={"x-goog-api-key": self.key},
                                            json=self.body(system, tools, contents))
        except httpx.HTTPError as exc:
            raise WorkerError(f"Google did not answer ({type(exc).__name__}).") from exc
        if r.status_code != 200:
            try:
                why = str((r.json().get("error") or {}).get("message") or "")[:200]
            except ValueError:
                why = ""
            log.warning("job worker: Google refused the request (%s): %s", r.status_code, why)
            raise WorkerError(f"Google refused the request ({r.status_code}).")
        data = r.json()
        cands = data.get("candidates") or []
        content = (cands[0].get("content") if cands else None) or {"role": "model", "parts": []}
        content.setdefault("role", "model")
        content.setdefault("parts", [])
        usage = usage_of(data.get("usageMetadata"))
        usage.input_tokens += made.input_tokens
        return content, usage

    async def aclose(self) -> None:
        cache, self._cache = self._cache, None
        if self._client is not None:
            if cache is not None:
                try:  # stop paying for storage now
                    await self._client.delete(f"https://generativelanguage.googleapis.com/v1beta/{cache[0]}",
                                              headers={"x-goog-api-key": self.key})
                except httpx.HTTPError:
                    pass
            await self._client.aclose()
            self._client = None


def _only_they_can(result: Any) -> bool:
    """The question is to do something themselves, such as a site's check for a human: nothing said before it was asked
    answers it, so the job waits (23 Dec 2026, trial: "save them on the desktop", passed on twice, was taken for the answer)."""
    data = result.get("data") if isinstance(result, dict) else None
    return isinstance(data, dict) and bool(data.get("wall"))


class JobWorker:
    """Runs one request through ``step`` until the model calls finish (or a limit ends it)."""

    def __init__(self, model: Any, *, system: str, tools: Sequence[ToolSpec], step: Step,
                 progress: Callable[[str], None] | None = None, should_stop: Callable[[], bool] | None = None,
                 book: Callable[[str, Usage, float], None] | None = None, max_steps: int = MAX_STEPS,
                 skills: Any = None, describe: Callable[[str, Any], str] | None = None, brain: bool = False,
                 records: list[TaskRecord] | None = None) -> None:
        """``describe``: a skill call's own sentence ("Save the active workbook to Desktop."), for progress.
        ``brain``: the strong worker: it plans first and hands work in an app no skill covers to ``screen_job``,
        and only skill and screen steps are reported as progress (they are the steps a user would name)."""
        self.model = model
        self.brain = brain
        self.describe = describe
        self.system = PREAMBLE + (BRAIN_RULES if brain else "") + (system or "")
        self.rules_read: set[str] = set()  # kept while the job waits for the user's answer
        self.tools = worker_specs(tools, skills)
        if brain:
            self.tools.insert(len(self.tools) - 1, SCREEN_SPEC)
        self.skill_names = frozenset(skills or ())
        self.step = step
        self.progress = progress or (lambda _line: None)
        self.should_stop = should_stop or (lambda: False)
        self.book = book
        self.max_steps = max_steps
        self.paused: list[dict] | None = None  # the job so far, when it stopped to ask the user (``resume``)
        self.request = ""
        self._more: list[str] = []  # requests added while the job runs (``add``)
        self.records = records  # the conversation's task records: this job's goes in when it starts
        self.record = TaskRecord("")
        self._follow_up = False  # the request refers to what an earlier task made
        self._searches_held: set[str] = set()  # searches refused once in a follow-up (``_held_search``)
        # The look at the end (``skills.end_state``): the session does it (it can read the screen and the open apps);
        # a worker with no session behind it compares its own steps' results.
        self._host = getattr(step, "__self__", None)
        self._log: list[end_state.Step] = []  # every step of this job, with its result
        self._begun: Any = None  # what the session knew when the job started: the user's words, the steps before it
        self._sent_back = False  # told once what is missing after it called finish
        self._told = ""  # what the request counts, as the worker was told it (``_counts``)
        self.ended = False  # the job has ended (or is ending): nothing more can join it
        # Before the job ends without having done what was asked, or to ask the user something: what they said meanwhile
        # that goes on with it ("" for nothing; ``LiveTools._newer_words``). None: there is nobody to hear.
        self.newer: Callable[[], Awaitable[str]] | None = None
        self.earlier: list[end_state.Step] = []  # the steps of the earlier jobs for this same work

    def _said(self, name: str, args: dict) -> str:
        if self.describe is None:
            return ""
        try:
            return str(self.describe(name, args) or "")
        except Exception:  # noqa: BLE001 - a sentence for the orb never stops a step
            return ""

    def _cost(self, usage: Usage) -> float:
        from ..prices import text_cost

        return text_cost(getattr(self.model, "model", MODEL), usage)

    async def run(self, request: str, background: str = "") -> JobOutcome:
        self.request = request.strip()
        earlier = [r for r in (self.records or []) if r.files or r.events or r.drafts]
        self._follow_up = bool(earlier) and is_follow_up(self.request)
        self._log, self._sent_back, self._told = [], False, ""
        begin = getattr(self._host, "look_begin", None)
        self._begun = begin() if callable(begin) else None
        if self.earlier and isinstance(self._begun, dict):  # "continue": what the try before made counts as well
            known = {id(x.out) for x in self.earlier}
            self._begun["steps"] = [*self.earlier, *(x for x in self._begun.get("steps") or [] if id(x.out) not in known)]
            self._begun["since"] = min(x.at for x in self._begun["steps"]) - 60.0
        self.record = TaskRecord(" ".join(self.request.split())[:300])
        if self.records is not None:
            keep(self.records, self.record)
        first = f"The request: {request.strip()}"
        first += f"\n\n{told}" if (told := self._counts()) else ""
        if background.strip():
            first = f"{background.strip()}\n\n{first}"
        return await self._go([{"role": "user", "parts": [{"text": first}]}])

    async def resume(self, answer: str) -> JobOutcome:
        """Go on with a job that stopped to ask the user (``paused``), with what they answered: the steps done stay
        done and are not run again."""
        contents, self.paused = self.paused or [], None
        if not contents:
            return await self.run(answer)
        asked, self.record.question = self.record.question, ""
        last = contents[-1]
        last["parts"] = list(last.get("parts") or []) + [{"text": (
            (f"You asked: {asked} " if asked else "") + f"The user answered: {answer.strip()[:600]}. If that answers "
            "it, go on with the job from where it stopped (call the step that asked again now that it is answered); "
            "never redo a step that already worked. If it asks for something else instead, leave this job as it is "
            "and do only what they ask now.")}]
        return await self._go(contents)

    def add(self, text: str) -> bool:
        """The user asked for more while this job runs ("and zip them", or the live model split one request in two):
        it joins this job, read before the worker's next reply, and the one outcome covers both. False when the job
        has ended (its end is on its way)."""
        text = " ".join(str(text or "").split())[:1200]
        if self.ended or not text:
            return False
        self._more.append(text)
        begin = getattr(self._host, "look_begin", None)
        now = begin() if callable(begin) else None
        if isinstance(now, dict) and isinstance(self._begun, dict):  # the look at the end compares with both
            said, had = str(now.get("request") or ""), str(self._begun.get("request") or "")
            if said and said != had:
                self._begun["request"] = said if had and said.startswith(had) else f"{had} {said}".strip()
            self._begun.update({k: now[k] for k in ("job", "asked", "how") if k in now})
        self.request = f"{self.request} {text}".strip()
        return True

    def _counts(self) -> str:
        """What the request counts, in plain words, for the worker before it starts (23 Dec 2026: only the end was compared
        with it); "" when it counts nothing, or when nothing changed since it was told."""
        begun = self._begun if isinstance(self._begun, dict) else {}
        words = str(begun.get("request") or "") or self.request
        asked, how = begun.get("asked"), begun.get("how")
        asked, how = counted.items_asked(words) if asked is None else asked, how or counted.spread(words)
        if not asked and not how:  # "yes, do that": what the job is about stands in its own text
            (asked, how), words = counted.from_job(words, self.request), self.request
        asked = {k: n for k, n in asked.items() if counted.speaks_of(k, self.request)}  # this job may be a part of it
        line = counted.told(asked, how if counted.speaks_of("documents", self.request) else counted.Spread(), words)
        line, self._told = "" if line == self._told else line, line
        return line

    def _only_uses_documents(self) -> bool:
        """The request is about documents that are there ("attach them to an email"): it never makes any by itself. The user's own
        words decide; where they name none, the job's text does."""
        begun = self._begun if isinstance(self._begun, dict) else {}
        words = str(begun.get("request") or "") or self.request
        if begun.get("how") or counted.spread(words):
            return False
        return counted.only_uses("documents", words) or (
            not counted.speaks_of("documents", words) and counted.only_uses("documents", self.request))

    def steps_so_far(self) -> list[end_state.Step]:
        """What was done for this work until now, by the jobs before this one and by this one."""
        known = {id(x.out) for x in self.earlier}
        return [*self.earlier, *(x for x in self._log if id(x.out) not in known)][-60:]

    async def _heard_more(self) -> bool:
        """The job is about to end without having done what was asked: has the user said more for it meanwhile? Then
        it goes on with that, and what was missing before is not told to them."""
        if not self._more and self.newer is not None and not self.should_stop():
            try:
                text = await self.newer()
            except Exception:  # noqa: BLE001 - the job ends as it would have
                log.warning("job worker: listening for more failed", exc_info=True)
                text = ""
            if text and self.add(text):
                log.info("job worker: the user said more while the job was ending; it goes on")
        return bool(self._more)

    @staticmethod
    def _go_on(call: dict) -> dict:
        """The answer to a finish that came before the worker saw what the user asked for meanwhile."""
        resp = {"name": FINISH, "response": {"ok": False, "error": "Not finished: while you worked the user asked for "
                                             "more (below). Do it, then finish."}}
        if call.get("id"):
            resp["id"] = call["id"]
        return {"functionResponse": resp}

    async def _go(self, contents: list[dict]) -> JobOutcome:
        self.ended = False
        try:
            return await self._steps(contents)
        finally:
            self.ended = True

    async def _steps(self, contents: list[dict]) -> JobOutcome:
        started = time.monotonic()
        out = JobOutcome("failed")
        nudged = False
        seen: dict[tuple[str, str], int] = {}
        worked: set[tuple[str, str]] = set()  # the steps that read back what they did
        try:
            while True:
                if self.should_stop():
                    out.state = "stopped"
                    return out
                if out.calls >= self.max_steps:
                    out.state, out.summary = "failed", "The job took too many steps and was stopped before the end."
                    await self._look_at_end(out)
                    return await self._make_missing(out, contents) or out
                if self._more:
                    more, self._more = self._more, []
                    self.request = (self.request + " + " + " / ".join(more))[:2000]
                    self.record.goal = (self.record.goal + " + " + " / ".join(more))[:400]
                    last = contents[-1] if contents and contents[-1].get("role") == "user" else None
                    part = {"text": "While you work, the user also asked (do it as part of this job; finish only when "
                                    "this is done too): " + " / ".join(more)}
                    part["text"] += f"\n{told}" if (told := self._counts()) else ""
                    if last is None:
                        contents.append({"role": "user", "parts": [part]})
                    else:
                        last["parts"] = list(last.get("parts") or []) + [part]
                content, usage = await self.model.next(self.system, self.tools, contents)
                out.calls += 1
                out.usage.input_tokens += usage.input_tokens
                out.usage.output_tokens += usage.output_tokens
                out.usage.cached_tokens += usage.cached_tokens
                take = getattr(self.model, "take_extra", None)
                usd = self._cost(usage) + (take() if callable(take) else 0.0)
                out.usd += usd
                if self.book is not None:
                    self.book(getattr(self.model, "model", MODEL), usage, usd)
                parts = [p for p in content.get("parts") or [] if isinstance(p, dict)]
                calls = [p["functionCall"] for p in parts if isinstance(p.get("functionCall"), dict)]
                contents.append({"role": "model", "parts": parts})  # thought signatures go back as they came
                if not calls:
                    text = " ".join(str(p.get("text") or "") for p in parts if not p.get("thought")).strip()
                    if not nudged:
                        nudged = True
                        contents.append({"role": "user", "parts": [{"text": "Call the next tool, or finish."}]})
                        continue
                    out.state, out.summary = "unconfirmed", text[:600]
                    if not await self._heard_more():
                        await self._look_at_end(out)
                        if (held := await self._make_missing(out, contents)) is not None:
                            out.state, out.summary, out.asking = held.state, held.summary, held.asking
                            return out
                    if self._more:  # the user asked for more during the look: go on
                        out.state, out.summary, out.end = "failed", "", None
                        continue
                    return out
                responses: list[dict] = []
                ended: JobOutcome | None = None
                for call in calls:
                    name = str(call.get("name") or "")
                    args = call.get("args") if isinstance(call.get("args"), dict) else {}
                    if name == FINISH and self._more:  # the user asked for more while it finished: go on
                        responses.append(self._go_on(call))
                        continue
                    if name == FINISH:
                        ok = args.get("ok") is True
                        if not ok and await self._heard_more():  # what was missing, they have just said
                            responses.append(self._go_on(call))
                            continue
                        ended = JobOutcome("done" if ok else "failed", str(args.get("summary") or "")[:800])
                        await self._look_at_end(ended)
                        held = await self._make_missing(ended, contents, call, responses)
                        if held is not None:
                            ended = held
                            break
                        if self._more:  # ... or during the look
                            responses.append(self._go_on(call))
                            ended = None
                            continue
                        left = list(getattr(ended.end, "missing", None) or [])
                        if left and (ok or ended.end.there) and not self._sent_back and out.calls < self.max_steps - 1:
                            self._sent_back = True
                            log.info("job worker: finish was called with %d thing(s) missing; sent back once%s", len(left),
                                     f": {', '.join(ended.end.short)}" if ended.end.short else "")
                            resp = {"name": FINISH, "response": {"ok": False, "error": (
                                f"Not finished. Voxling looked at what is there: {'; '.join(ended.end.there)[:500]}. "
                                f"Still missing: {'; '.join(left)[:500]}. Try once more to make only what is missing, "
                                "then finish. If it can't be made, call finish with ok false and say why.")}}
                            if call.get("id"):
                                resp["id"] = call["id"]
                            responses.append({"functionResponse": resp})
                            ended = None
                            continue
                        break
                    if self.should_stop():
                        out.state = "stopped"
                        return out
                    key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
                    seen[key] = seen.get(key, 0) + 1
                    if seen[key] > REPEATS and key in worked:
                        result = {"ok": True, "status": "done", "already_there": True, "summary": (
                            "This exact step already ran in this job and worked, so it is not run again: it is done. "
                            "Go on with what is left, or call finish.")}
                    elif seen[key] > REPEATS and name != "look":
                        result = {"ok": False, "error": "This exact step already ran; it will not run again. Do the "
                                  "next step differently, or call finish and say what did not work."}
                    elif self.brain and name == "act" and _clicks_in_an_app(args):
                        # 22 Dec 2026 bench: told to use screen_job for an app no skill covers, the worker clicked
                        # with act anyway, each click stopped for the user's yes, and nothing checked the form.
                        result = {"ok": False, "error": (
                            "Not run: clicking, typing and scrolling inside an app goes to screen_job (it sees the "
                            "window, works it and checks the result). Call screen_job with this part of the job in "
                            "plain words. act is only for opening an app or pressing one key.")}
                    elif self._held_search(name, args):
                        result = {"ok": False, "error": (
                            "Not run: this request follows up an earlier task, and Voxling's record says what it made: "
                            f"{self._record_paths()}. Work on those; never search the user's folders for them. Only "
                            "if the user named another file in this request, call this again with the same arguments.")}
                    elif name in self.skill_names:
                        self.progress(self._said(name, args) or _label("skill", {"name": name}))
                        result = await self.step("skill", {"name": name, "args": args})
                    else:
                        if name == SCREEN and self.brain:
                            self.progress(" ".join(("Work on the screen: " + str(args.get("text") or "")).split())[:120])
                        elif not self.brain:
                            self.progress(_label(name, args))
                        result = await self.step(name, args)
                    out.steps += 1
                    self._record(name, args, result)
                    if self._log[-1].verdict is True:
                        worked.add(key)
                    else:
                        worked.discard(key)
                    if isinstance(result, dict) and isinstance(result.get("needs_confirmation"), dict):
                        ended = JobOutcome("waiting", "", asking=result)
                        break
                    resp: dict[str, Any] = {"name": name, "response": _clip(result)}
                    if call.get("id"):
                        resp["id"] = call["id"]
                    responses.append({"functionResponse": resp})
                    if isinstance(result, dict) and result.get("status") == "asking":
                        # "Where should I save it?": the user answers, and the job goes on from here (``resume``)
                        ended = JobOutcome("asking", _question(result), asking=result)
                        for rest in calls[calls.index(call) + 1:]:
                            skipped: dict[str, Any] = {"name": str(rest.get("name") or ""), "response": {
                                "ok": False, "error": "Not run: the job stopped for the user's answer."}}
                            if rest.get("id"):
                                skipped["id"] = rest["id"]
                            responses.append({"functionResponse": skipped})
                        self.paused = contents + [{"role": "user", "parts": responses}]
                        break
                if ended is not None and ended.state == "asking" and not _only_they_can(ended.asking) and await self._heard_more():
                    contents, self.paused, self.record.question = self.paused or contents, None, ""
                    continue  # they answered already: nothing is asked
                if ended is not None:
                    out.state, out.summary, out.asking, out.end = ended.state, ended.summary, ended.asking, ended.end
                    return out
                contents.append({"role": "user", "parts": responses})
        finally:
            out.seconds = time.monotonic() - started
            out.record = self.record
            self.record.outcome = out.outcome
            if out.state in ("done", "failed", "unconfirmed") and (out.summary or "").strip():
                self.record.summary = " ".join(out.summary.split())[:400]

    async def _make_missing(self, out: JobOutcome, contents: list[dict], call: dict | None = None,
                            responses: Sequence[dict] = ()) -> JobOutcome | None:
        """The job wants to end and things the request counts are missing: Voxling makes the ones it can by itself
        (``EndState.todo``), then looks again. 23 Dec 2026: one document was made of six, the worker called finish twice, and
        the user was told that five are missing; the code had known the number and had all six texts.

        None: ``out`` holds how it ended. Else the job stops here for the user: their answer, or their yes."""
        todo = [(n, a) for n, a in list(getattr(out.end, "todo", None) or []) if n in self.skill_names]
        if any(n in one_each.WRITES for n, _a in todo) and self._only_uses_documents():
            # 23 Dec 2026: "attach all six Word documents" was counted as six to make. Never a second set of them.
            log.info("job worker: no documents are made for a request that only uses the ones that are there")
            todo = [(n, a) for n, a in todo if n not in one_each.WRITES]
        if not todo or self._more or self.should_stop():
            return None
        log.info("job worker: %d missing at the end; making them now: %s", len(out.end.missing), ", ".join(n for n, _a in todo))
        before = len(out.end.missing), out.end.text()
        for name, args in todo:
            if self.should_stop():
                return JobOutcome("stopped")
            self.progress(self._said(name, args) or _label("skill", {"name": name}))
            result = await self.step("skill", {"name": name, "args": args})
            self._record(name, args, result)
            result = result if isinstance(result, dict) else {}
            if isinstance(result.get("needs_confirmation"), dict):
                return JobOutcome("waiting", "", asking=result)
            if result.get("status") == "asking":  # "Where should I save them?": the job goes on from here with the answer
                asked = _question(result)
                parts = list(responses)
                if call is not None:
                    parts.append({"functionResponse": {"name": FINISH, "response": {"ok": False, "error": (
                        f"Not finished. Still missing: {'; '.join(out.end.missing)[:400]}. Voxling was making that and has to ask "
                        "the user first. After their answer call finish again: Voxling makes it then.")},
                        **({"id": call["id"]} if call.get("id") else {})}})
                parts = parts or [{"text": "Voxling has to ask the user something before the rest can be made."}]
                self.paused = contents + [{"role": "user", "parts": parts}]
                return JobOutcome("asking", asked, asking=result)
        state, words = out.state, out.summary
        await self._look_at_end(out)
        out.end.rest_made = (len(out.end.missing), out.end.text()) != before
        if out.state == "done" and state == "done" and words and out.end.rest_made:
            out.summary = f"Before Voxling made the last ones itself, the worker said (its numbers no longer hold): {words}"[:800]
        return None

    async def _look_at_end(self, out: JobOutcome) -> None:
        """The job is over: what is there now decides how it ended, not the worker's words, and not a doubt that one
        step left and a later one settled. ``out.end`` holds it, and the record follows it."""
        look = getattr(self._host, "final_look", None)
        try:
            if callable(look):
                end = await look(self._begun, self.request, list(self._log), said_done=out.state == "done")
            else:
                end = await end_state.look(self._log, request=self.request)
        except Exception as exc:  # noqa: BLE001 - the steps' own results stand, as they did before there was a look
            log.warning("job worker: the look at the end failed: %s", type(exc).__name__)
            return
        if end is None:
            return
        out.end = end
        self.record.settle(end)
        if out.state in ("failed", "unconfirmed") and end.complete and end.covered:
            log.info("job worker: ended %s, but all of it is there: done", out.state)
            out.state, out.summary = "done", ""  # its words say it did not work: what is there is told instead

    _SEARCHES = frozenset({"files.find", "files.list", "files.find_and_read"})

    def _held_search(self, name: str, args: dict) -> bool:
        """In a follow-up ("make them longer"), the first search of the user's folders is not run: the record says
        what the earlier task made (21 Dec 2026: "make the summaries more detailed" opened files in an unrelated
        private folder). The same call again runs: the user may have named another file."""
        if not self._follow_up or name not in self._SEARCHES:
            return False
        key = name + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        if key in self._searches_held:
            return False
        self._searches_held.add(key)
        log.info("job worker: a search in a follow-up was held (%s)", name)
        return True

    def _record_paths(self) -> str:
        items: list[str] = []
        for r in (self.records or [])[:-1][-4:]:
            items += r.files + r.events + r.drafts
        return "; ".join(dict.fromkeys(items))[:900] or "nothing recorded"

    def _record(self, name: str, args: dict, result: Any) -> None:
        """A step into the task record, with what it proves (``evidence.skill_verdict`` for a skill, the screen
        worker's own check for a screen job)."""
        from ..evidence import skill_verdict

        res = result if isinstance(result, dict) else {}
        self._log.append(end_state.Step(name, args if isinstance(args, dict) else {}, res, self._said(name, args)))
        verdict: bool | None = None
        if name in self.skill_names:
            verdict = skill_verdict(res)
        elif name == SCREEN:
            verdict = True if res.get("ok") and res.get("status") == "done" else None
        elif name == "act":  # keys and clicks were sent: a change nothing confirmed until a check says yes
            verdict = False if res.get("ok", "error" not in res) is not False else None
        elif name == "check" and str(res.get("answer") or "") == "yes":
            self.record.verified.extend(x for x in self.record.unverified if x not in self.record.verified)
            self.record.unverified.clear()  # the check saw the request done: it proves the changes before it
            return
        try:
            self.record.add_step(name, args, res, self._said(name, args), verdict)
            if res.get("count_short"):  # six documents asked, one made: not done as asked
                short = " ".join(str(res.get("count_check") or "fewer were made than asked").split())[:160]
                if short not in self.record.unverified:
                    self.record.unverified.append(short)
        except Exception:  # noqa: BLE001 - the record never stops a job
            log.debug("job worker: recording a step failed", exc_info=True)


_SCREEN_VERBS = frozenset({"click", "double", "type", "paste", "scroll", "drag", "move", "focus"})


def _clicks_in_an_app(args: dict) -> bool:
    """An act call whose lines work an app's controls (click, type, scroll...), not just open an app or press keys."""
    lines = args.get("lines") if isinstance(args, dict) else None
    if isinstance(lines, str):
        lines = lines.splitlines()
    if not isinstance(lines, list):
        return False
    verbs = {str(line).strip().split(" ", 1)[0].lower() for line in lines if str(line).strip()}
    return bool(verbs & _SCREEN_VERBS)


def _question(result: dict) -> str:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    return " ".join(str(data.get("question") or result.get("error") or result.get("summary") or "").split())[:300]


def _label(name: str, args: dict) -> str:
    """A short, content-free progress line: the tool and the skill, never the arguments."""
    if name == "skill":
        skill = str(args.get("name") or "")
        return f"skill {skill}" if skill.replace(".", "").replace("_", "").isalnum() else "skill"
    return name if name.isalnum() else "step"


def job_note(out: JobOutcome) -> str:
    """The [Voxling] note the live model gets when a job ends (it speaks the outcome from it). It starts with the
    outcome worked out from what is there at the end (``JobOutcome.outcome``) and carries Voxling's record of what the
    job made, so a follow-up knows the files (``task_record``). What is there and what is missing are Voxling's own
    readings; a step that was refused or repeated on the way is never given as a reason."""
    summary = " ".join((out.summary or "").split())
    rec = out.record.brief(600) if out.record is not None and not out.record.empty else ""
    made = f" Record: {rec}" if rec and out.state in ("done", "unconfirmed", "failed") else ""
    there = "; ".join(out.record.there)[:700] if out.record is not None else ""
    outcome = out.outcome
    if out.state == "done" and outcome == "verified":
        bumpy = out.end is not None and bool(out.end.settled or out.end.stumbles or out.end.together or out.end.rest_made)
        said = "" if bumpy and there else summary  # the worker's words may still hold a doubt that is settled
        now = f" There now, read back: {there}." if there and (bumpy or not summary) else ""
        return (f"[Voxling] Outcome verified. The job finished and Voxling checked it: {said or 'all of it is done.'}"
                f"{now}{made} Tell the user in a sentence or two"
                + (" what was made. All of it is there: say nothing about doubts, repeats or refused steps."
                   if bumpy else "."))
    if outcome == "incomplete":
        gone = "; ".join(out.record.missing) if out.record is not None else ""
        why = f" The worker says: {summary}" if out.state == "failed" and summary else ""
        return (f"[Voxling] Outcome incomplete. Made and read back: {there}. Missing: {gone}.{why}{made} Tell the user "
                "in one or two sentences what was made and exactly what is missing (and why, when that is known). "
                "Doubt nothing that was made, give no other reason, and never say all of it is done.")
    if out.state == "done":
        unproven = "; ".join((out.record.unverified if out.record is not None else []) + out.untaken)
        ok = f" Made and read back: {there}." if there else ""
        return (f"[Voxling] Outcome not_verified. The worker says: {summary or 'done.'} But nothing confirmed: "
                f"{unproven or 'its last change'}.{ok}{made} Tell the user what was done and that this one part could not "
                "be checked; never say it is done.")
    if out.state == "waiting" and out.asking:
        ask = out.asking.get("needs_confirmation") or {}
        return ("[Voxling] Outcome waiting. The job stopped before a step that needs the user's yes: "
                f"{str(ask.get('what') or 'a step')[:200]}. Ask them now in a few words; after a yes call confirm "
                f"with id {ask.get('id', '')!s} and approved true (no: approved false). The steps before it are done; "
                "once it has run, do what is left of the request.")
    if out.state == "asking":
        return (f"[Voxling] Outcome asking. The job stopped to ask the user: {out.summary or 'a question'} Ask them "
                "now in a few words. When they answer, call task with op delegate and text: their answer; the job "
                "goes on from where it stopped (its steps so far stay done). If they have said it already, do that now "
                "instead of asking.")
    if out.state == "stopped":
        return "[Voxling] Outcome stopped. The job was stopped."
    ok = f" Made and read back: {there}." if there else ""
    if out.state == "unconfirmed":
        return (f"[Voxling] Outcome not_verified. The job ended, but nothing confirms that it worked: {summary}{ok}{made} "
                "Tell the user what was done and that it is not confirmed; never say it is done.")
    return (f"[Voxling] Outcome failed. The job did not work: {summary or 'it did not finish.'}{ok}{made} Tell the user "
            "plainly what did not happen" + (" and what was made" if there else "") + "; never say it is done. If the user has "
            "said since what was missing, call task with that now instead of telling them this.")
