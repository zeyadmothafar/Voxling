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

import asyncio
import collections
import contextvars
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

import httpx

from ...core import save_place, service
from ...core.redact import json_for_model
from ...core.types import Usage
from ...skills import counted, end_state, one_each
from ..evidence import skill_changes
from .base import ToolSpec
from .task_record import TaskRecord, is_follow_up, keep

log = logging.getLogger("voxling.live.worker")

GOOGLE = "https://generativelanguage.googleapis.com/v1beta"
MODEL = "gemini-3.5-flash-lite"  # $0.30 a million in, $0.03 cached, $2.50 out (Dec 2026); see the fix log
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# The same call as a stream: its first bytes come when the model starts to answer, which is what tells a reply that is
# long from a service that is slow to start (``HEDGE_S``).
STREAM_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
MODEL_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}"  # the model's own entry: a free read
CACHE_URL = "https://generativelanguage.googleapis.com/v1beta/cachedContents"
CACHE_TTL_S = 900  # the instruction and tools, cached for the next jobs of the conversation
# Explicit caching (cachedContents): storage per million tokens an hour (Google's page, 21 Dec 2026). Gemini 4
# models take implicit caching only, which serves a job's later steps but not the next job's first one.
CACHE_STORAGE_USD = {"gemini-3.5-flash-lite": 1.00, "gemini-3.8-flash": 1.00, "gemini-3.6-flash": 1.00}
THINKING = "low"
REQUEST_S = 60.0
# Measured 24 Dec 2026 (scripts/job_start_bench.py, gemini-4-hydrogen, ~30,000 input tokens): the first bytes of a reply
# come after 1.7-3.4 s (median 2.2 s, cached or not), and the reply is whole 0.03 s later; 2 of 16 replies took 5 and
# 13 s to start. No first byte after this long: the same request goes out once more, and whichever starts first counts.
HEDGE_S = 4.0
# A second send is a second bill, so it is kept rare. Only a model whose start times were measured, and for which
# this time is rarely reached, has a time at all. The others are never sent twice: neon started 2 replies after 2.7 and
# 5.2 s the same day (4 s would have sent one of the two again, at $0.09 each), and the lean worker's flash-lite starts
# in 0.7-1.8 s (8 replies) and has not needed it. On a day when replies start slowly the time grows
# with them: never sooner than ``HEDGE_SLOW`` times what this conversation's last replies took to start. And one job
# sends at most ``HEDGES_PER_JOB`` requests a second time. Both sends are booked in full (``JobWorker._steps``).
HEDGE_AFTER_S = {"gemini-4-hydrogen": HEDGE_S}
HEDGE_SLOW = 2.0
HEDGES_PER_JOB = 1
# ... and a conversation at most one, plus one for every ``HEDGE_ONE_IN`` requests it has made: whatever the service
# does, second sends add at most about a tenth to the worker's requests.
HEDGE_ONE_IN = 10
# A request that fails before Google has started to answer is asked once more: a kept connection that a change of
# network cut (it fails within milliseconds), a connection that could not be made, or an answer of "busy". Only while
# the job has waited no longer than ``RETRY_WITHIN_S`` for this reply; after ``RETRY_PAUSE_S`` for a busy answer.
# With a Voxling key a connection that was cut is not asked again: the request may have arrived, and both would count
# in the person's month. One that could not be made at all is (``NEVER_SENT``), and so is one turned away for coming too fast. "Busy" is not: it may have counted.
RETRY_WITHIN_S = 15.0
NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
RETRY_PAUSE_S = 0.5
RETRY_STATUS = (429, 500, 503)
# httpx lets an idle connection go after 5 s, and a new one cost 0.17-0.22 s more than an open one (same day): it
# stays open between the steps of a job and between jobs, and ``warm`` opens it before the first request needs it.
# Google kept an idle connection for the 30, 60 and 85 s tried (scripts/reconnect_probe.py --idle, same day).
KEEPALIVE_S = 90.0
WARM_S = 3.0  # opening it, at most
# The question whether one named step is the whole request, at most. It is asked when the step starts and runs beside
# it, so it adds nothing to a step that takes longer than its answer (0.4-0.9 s).
COVER_S = 2.0
MAX_STEPS = 25  # model replies in one job
REPEATS = 2  # the same step with the same arguments: refused after it ran this many times
MAX_RESULT_CHARS = 12_000  # one step's result as the worker sees it (a long file read is cut here)
WORKER_TOOLS = ("rules", "act", "look", "find", "check")
_DROP = frozenset({"minLength", "maxLength", "default", "minItems", "maxItems", "minimum", "maximum"})
FINISH = "finish"
FINISH_IF_OK = "finish_if_ok"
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

# The end of a job used to cost one more reply of the model after the last step (2.0-2.5 s on 24 Dec 2026), only for it
# to call finish. With this call in the same reply as the last steps, Voxling ends the job itself the moment their
# results are in, when every one of them worked and none left a doubt; else the model is asked, as before.
FINISH_IF_OK_SPEC = ToolSpec(
    FINISH_IF_OK,
    "Add this call after the last step's call, in the same reply, when the calls of this reply are everything the "
    "request still needs and it asks for nothing you would have to put into words yourself (no answer, comparison or "
    "text worked out from the results). If every one of them comes back done and confirmed, Voxling ends the job at "
    "once and reports their results, which saves the user seconds; if one fails, asks, or could not be confirmed, "
    "you get the results and go on as usual. Never alone in a reply, and not instead of a step.",
    {"type": "object", "properties": {}},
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
    "args, call that skill's function instead. When the calls of one reply are all that is left of the request, "
    "add finish_if_ok after them (see its description): the job then ends without another reply from you.\n\n"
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
    # Where the waiting went (seconds; None: there was none): from the start of the job to its first step, in the
    # model's replies, and from the end of its last step to its own end. ``quick``: why no reply of the model was
    # waited for at the start or the end: "named" (the voice named the step), "declared" (finish_if_ok), or both.
    first_s: float | None = None
    model_s: float = 0.0
    tail_s: float | None = None
    quick: str = ""
    hedges: int = 0  # requests sent a second time because the service was slow to start answering
    plan: str = ""  # the user's plan refused a request of this job: what happened and what to do, for the user
    look_s: float = 0.0  # the look at the end: reading back what is there (inside ``tail_s`` when no reply came after)
    # What is there was compared with the user's words and clearly does not cover them, also after one more try: the
    # words it was compared with. The worker's own "done" does not lift that ("" for every other end).
    doubt: str = ""
    # What the user added while it ran and the job ended without reading (its steps ran out, its model went away, a step
    # waits for their yes): they are told that nothing of it was done.
    unread: list[str] = field(default_factory=list)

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
    as JSON written in a string; a text model cut that string short and looped, 21 Dec 2026.)

    A connected app's own tools are not declared: there may be thousands, and their schemas and descriptions are
    the servers' words, sent with every job. The worker finds them with mcp.tools and runs them with mcp.call."""
    from ...connections.skills import McpToolSkill

    out = [t for t in specs if t.name in WORKER_TOOLS]
    for name, skill in sorted((skills or {}).items()):
        if isinstance(skill, McpToolSkill) or getattr(skill, "offered", True) is False:
            continue
        params = _slim(getattr(skill, "params", None) or {"type": "object", "properties": {}})
        out.append(ToolSpec(name, str(getattr(skill, "summary", "") or name)[:400], params))
    return out + [FINISH_IF_OK_SPEC, FINISH_SPEC]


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
        # Voxling's service keeps no cache for one subscriber: a Voxling key goes on without one.
        self._cache_failed = service.is_voxling_key(key)
        self.extra_usd = 0.0  # cache storage not yet booked (``take_extra``)
        # After how long without an answer a request goes out a second time; None: never (``HEDGE_AFTER_S``).
        # With a Voxling key never: both requests could count in the person's month.
        self.hedge_s: float | None = None if service.is_voxling_key(key) else HEDGE_AFTER_S.get(model)
        self.may_hedge = True  # the job's worker says no once the job has had its second sends (``HEDGES_PER_JOB``)
        self.hedges = 0  # requests sent a second time (``_answer``)
        self.requests = 0  # requests made in this conversation (``HEDGE_ONE_IN``)
        self.resend_after = NEVER_SENT if service.is_voxling_key(key) else (httpx.TransportError,)
        self.resends = 0  # requests asked once more after a failure before any answer (``_answer``, ``next``)
        self.first_byte_s: float | None = None  # of the last reply: when the service started to answer
        self._starts: collections.deque[float] = collections.deque(maxlen=5)  # of the last replies
        self._used_at: float | None = None  # when the connection was last used (``warm``)

    def _at(self, url: str) -> str:
        """The usual address, or that of Voxling's service for a Voxling key."""
        return service.base(self.key, GOOGLE) + url.format(model=self.model)[len(GOOGLE):]

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            from ...core.private import httpx_guard

            self._client = httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_S, connect=10.0),
                                             limits=httpx.Limits(max_keepalive_connections=4,
                                                                 keepalive_expiry=KEEPALIVE_S),
                                             event_hooks={"request": [httpx_guard]})
        return self._client

    async def warm(self) -> float | None:
        """Open the connection to Google before a job's first request needs it: a free read of the model's own entry,
        ``WARM_S`` at most. Seconds it took; None when it was open already, or did not answer (nothing depends on
        it: the request opens one itself)."""
        now = time.monotonic()
        if self._used_at is not None and now - self._used_at < KEEPALIVE_S - 10.0:
            return None
        self._used_at = now
        try:
            await asyncio.wait_for(self._http().get(self._at(MODEL_URL),
                                                    headers={"x-goog-api-key": self.key}), WARM_S)
        except (httpx.HTTPError, asyncio.TimeoutError, OSError, RuntimeError):
            self._used_at = None
            return None
        self._used_at = time.monotonic()
        return self._used_at - now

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

    async def _open(self, body: dict) -> httpx.Response:
        """Send one request; the response is open as soon as the service starts to answer."""
        client = self._http()
        request = client.build_request("POST", self._at(STREAM_URL),
                                       headers={"x-goog-api-key": self.key, "content-type": "application/json"},
                                       content=json_for_model(body))
        return await client.send(request, stream=True)

    def hedge_after(self) -> float | None:
        """After how long without an answer the request now going out is sent a second time; None: it is not."""
        if self.hedge_s is None or not self.may_hedge or self.hedges >= 1 + self.requests // HEDGE_ONE_IN:
            return None
        if not self._starts:
            return self.hedge_s
        usual = sorted(self._starts)[len(self._starts) // 2]
        return max(self.hedge_s, HEDGE_SLOW * usual)

    async def _answer(self, body: dict) -> httpx.Response:
        """The open response to ``body``. When the service has not started to answer after ``hedge_after()``, the same
        request goes out a second time and the first that starts counts; the other is let go. A send that fails before
        any answer (the connection was cut, or could not be made) while no other is out is made once more."""
        began = time.monotonic()
        self.requests += 1
        tries = [asyncio.ensure_future(self._open(body))]
        winner: asyncio.Future[httpx.Response] | None = None
        try:
            after = self.hedge_after()
            done, _ = await asyncio.wait(tries, timeout=after)
            if not done:
                self.hedges += 1
                log.info("job worker: no answer after %.1f s; the request goes out a second time", after)
                tries.append(asyncio.ensure_future(self._open(body)))
            failed: BaseException | None = None
            refused: asyncio.Future[httpx.Response] | None = None
            waiting = set(tries)
            while waiting:
                done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception() is not None:
                        failed = t.exception()
                        if (len(tries) == 1 and isinstance(failed, self.resend_after)
                                and time.monotonic() - began < RETRY_WITHIN_S):
                            # 24 Dec 2026 review: a connection kept open for the next job and cut by a change of
                            # network failed within milliseconds, long before the second send, and the job failed.
                            self.resends += 1
                            log.info("job worker: the request failed before any answer (%s); it goes out once more",
                                     type(failed).__name__)
                            tries.append(asyncio.ensure_future(self._open(body)))
                            waiting.add(tries[-1])
                    elif t.result().status_code == 200 or not waiting:
                        winner = t
                        self.first_byte_s = time.monotonic() - began
                        if t.result().status_code == 200:
                            self._starts.append(self.first_byte_s)
                        return t.result()
                    else:
                        refused = t  # its twin may still answer
            if refused is not None:
                winner = refused
                return refused.result()
            assert failed is not None
            raise failed
        finally:
            for t in tries:
                if t is winner:
                    continue
                if not t.done():
                    t.cancel()
                t.add_done_callback(_let_go)

    @staticmethod
    async def _read(r: httpx.Response) -> dict:
        """The whole answer of an open response: the parts of the stream in the order they came (thought signatures
        go back as they came), and its last usage. A body that is not a stream (an error) is read as it is."""
        parts: list[Any] = []
        meta: Any = None
        other: list[str] = []
        chunks = 0
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                other.append(line)
                continue
            try:
                chunk = json.loads(line[5:])
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            chunks += 1
            cands = chunk.get("candidates") or []
            content = (cands[0].get("content") if cands and isinstance(cands[0], dict) else None) or {}
            parts += [x for x in content.get("parts") or [] if isinstance(x, dict)]
            meta = chunk.get("usageMetadata") or meta
            if chunk.get("error"):
                return chunk
        if not chunks:
            try:
                whole = json.loads("\n".join(other))
            except ValueError:
                return {}
            return whole if isinstance(whole, dict) else {}
        return {"candidates": [{"content": {"role": "model", "parts": parts}}], "usageMetadata": meta}

    async def _ask(self, body: dict) -> tuple[int, dict]:
        r = await self._answer(body)
        try:
            return r.status_code, await self._read(r)
        finally:
            await r.aclose()
            self._used_at = time.monotonic()

    async def _asked(self, body: dict) -> tuple[int, dict]:
        """``_ask``, with an error that came inside a stream that had begun as its status (it used to pass for a reply
        with nothing in it, and the worker was told to "call the next tool")."""
        status, data = await self._ask(body)
        error = data.get("error") if isinstance(data, dict) else None
        if status == 200 and isinstance(error, dict) and not data.get("candidates"):
            try:
                status = int(error.get("code") or 500)
            except (TypeError, ValueError):
                status = 500
            status = status if status >= 400 else 500
        return status, data

    async def next(self, system: str, tools: Sequence[ToolSpec], contents: list[dict]) -> tuple[dict, Usage]:
        """One reply: (the model's content, its usage)."""
        with service.own_words(self.key):
            return await self._reply(system, tools, contents)

    async def _reply(self, system: str, tools: Sequence[ToolSpec], contents: list[dict]) -> tuple[dict, Usage]:
        cache, made = await self._cached(system, tools)
        began = time.monotonic()
        try:
            status, data = await asyncio.wait_for(self._asked(self.body(system, tools, contents, cache)), REQUEST_S)
            if status in (400, 403, 404) and cache:  # the cache is gone (expired early, deleted)
                self._cache = None
                status, data = await asyncio.wait_for(self._asked(self.body(system, tools, contents)), REQUEST_S)
            if (status in RETRY_STATUS and time.monotonic() - began < RETRY_WITHIN_S
                    and service.may_send_again(self.key, code=service.code_in(data))):
                # Busy, or a fault on Google's side: nothing was made of the request, so it is asked once more.
                self.resends += 1
                log.info("job worker: Google answered %s; the request is asked once more", status)
                await asyncio.sleep(RETRY_PAUSE_S)
                status, data = await asyncio.wait_for(
                    self._asked(self.body(system, tools, contents, cache if self._cache is not None else "")), REQUEST_S)
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            raise WorkerError(f"Google did not answer ({type(exc).__name__}).") from exc
        if status != 200:
            ours = service.problem(data, status)
            if ours is not None:
                log.warning("job worker: Voxling's service refused the request (%s, %s)", status, getattr(ours, "code", ""))
                raise WorkerError(service.sentence(ours)) from ours
            why = str((data.get("error") or {}).get("message") or "")[:200] if isinstance(data.get("error"), dict) else ""
            log.warning("job worker: Google refused the request (%s): %s", status, why)
            raise WorkerError(f"Google refused the request ({status}).")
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


def _let_go(task: "asyncio.Future[Any]") -> None:
    """A request that lost to its twin, or was cut off: its response is closed, and its failure is nobody's."""
    if task.cancelled() or task.exception() is not None:
        return
    response = task.result()
    close = getattr(response, "aclose", None)
    if not callable(close) or getattr(response, "is_closed", True):
        return
    try:
        asyncio.ensure_future(close()).add_done_callback(lambda t: t.cancelled() or t.exception())
    except RuntimeError:  # the loop is gone
        pass


def _only_they_can(result: Any) -> bool:
    """The question is to do something themselves, such as a site's check for a human: nothing said before it was asked
    answers it, so the job waits (23 Dec 2026, trial: "save them on the desktop", passed on twice, was taken for the answer)."""
    data = result.get("data") if isinstance(result, dict) else None
    return isinstance(data, dict) and bool(data.get("wall"))


NOT_RUN_YET = ("Not run yet: the user said more for this job after you planned this step (below). Read it, then call this "
               "step again, changed where their words change it, or the step that fits now.")
# A question in the middle of a step that has done something already: nobody was asked.
NOT_ASKED = ("The user was not asked and has refused nothing: they said more for this job meanwhile (below). What this step did before "
             "that stands. Read it, change what is there where their words change it, then do the rest of this step.")


def held() -> dict:
    """The result of a step that was not run, because the user said more before its turn came. It is no step of the job."""
    return {"ok": False, "held": True, "status": "off", "error": NOT_RUN_YET}


def _was_held(result: Any) -> bool:
    return isinstance(result, dict) and result.get("held") is True


# The steps that make an email draft or a calendar event.
_NEW_MAIL = frozenset({"web.mail_draft", "web.mail_with_files", "web.email", "office.outlook_draft"})
_NEW_EVENT = frozenset({"office.calendar_event", "web.calendar"})
_MANY = {"mail": re.compile(r"(?<!\w)(?:e ?mails|mails|drafts|messages|correos|mensajes|borradores|courriels|brouillons|e mails|mailtjes|berichten|"
                            r"(?:ال)?(?:ايميلات|رسايل|رسائل|مسودات))(?!\w)"),
         "event": re.compile(r"(?<!\w)(?:events|meetings|appointments|reminders|calls|eventos|reuniones|citas|recordatorios|evenements|reunions|"
                             r"rappels|rendez vous|afspraken|vergaderingen|herinneringen|(?:ال)?(?:مواعيد|اجتماعات|احداث|تذكيرات))(?!\w)")}


def _makes(name: str, args: dict) -> str:
    """"mail" or "event" for a step that makes a new one, "" for any other (one that changes the one that is there too)."""
    if name in _NEW_MAIL:
        return "" if args.get("edit") else "mail"
    return "event" if name in _NEW_EVENT and str(args.get("action") or "make") in ("make", "create") else ""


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
        # The skill steps of one reply, before the first of them runs (``SkillRunner.foresee``): what they will ask
        # of a kind that is not sensitive is asked once, with the first. Set by whoever owns the runner.
        self.foresee: Callable[[list], Any] | None = None
        self.progress = progress or (lambda _line: None)
        self.should_stop = should_stop or (lambda: False)
        self.book = book
        self.max_steps = max_steps
        self.paused: list[dict] | None = None  # the job so far, when it stopped to ask the user (``resume``)
        self.request = ""
        self._more: list[str] = []  # requests added while the job runs (``add``)
        self._joined = False  # something was added: the end is compared with all of the user's words
        self._cover: tuple[tuple, str] | None = None  # ((steps run, the request, in_words), answer) of the last such comparison
        self._refuted = False  # one of them said clearly no
        self._tried_again = False  # ... and the job went on once more for that
        self._no_second = False  # that one more try is under way: what is there is changed, not made a second time
        # A step asked the user while more of their words waited to be read: takes the question back (``LiveTools._withdraw``).
        self.withdraw: Callable[[dict], Awaitable[bool]] | None = None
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
        # The step the voice named for the request, and what is on the screen (text, or a function that reads it when
        # the model is about to be asked): see ``run`` and ``_begin``.
        self._first: tuple[str, dict] | None = None
        self._background: Any = ""
        # Is that one step the whole request? (the user's words, the job's text, the step in words) -> yes or no.
        # The session asks the decision model (``LiveSession.whole_request_done``); with nobody to ask, the model decides.
        self.whole: Callable[[str, str, str], Awaitable[bool]] | None = getattr(self._host, "whole_request_done", None)
        # Before a job ends with no reply of its model after the last step: is everything the request asks for among
        # what Voxling read back at the end? (what was known at the start, the job's text, the end state) -> yes or no
        # (``LiveSession.end_covers``). With nobody to ask, the model reads the results and decides.
        self.covers: Callable[[Any, str, Any], Awaitable[bool]] | None = getattr(self._host, "end_covers", None)
        self._last_end: float | None = None  # when the last step of this job ended
        self._look_s = 0.0  # what the looks at its end took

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

    async def run(self, request: str, background: Any = "", *, first: tuple[str, dict] | None = None) -> JobOutcome:
        """``background``: what is in front, as text, or a function that reads it; it is read right before the model's
        first reply, so after a step the voice named. ``first``: the one skill call the voice named as doing the whole
        request (``task`` with skill and args): it runs at once, with no reply of the model before it. When it
        worked, was read back, and is all the request asked for, the job ends there; in every other case the model
        gets the request with that step and its result, and goes on as in any job."""
        self.request = request.strip()
        self._first = first if first is not None and first[0] in self.skill_names and isinstance(first[1], dict) else None
        self._background = background
        earlier = [r for r in (self.records or []) if r.files or r.events or r.drafts]
        self._follow_up = bool(earlier) and is_follow_up(self.request)
        self._log, self._sent_back, self._told = [], False, ""
        self._joined, self._cover, self._refuted, self._tried_again, self._no_second = False, None, False, False, False
        begin = getattr(self._host, "look_begin", None)
        self._begun = begin() if callable(begin) else None
        if self.earlier and isinstance(self._begun, dict):  # "continue": what the try before made counts as well
            known = {id(x.out) for x in self.earlier}
            self._begun["steps"] = [*self.earlier, *(x for x in self._begun.get("steps") or [] if id(x.out) not in known)]
            self._begun["since"] = min(x.at for x in self._begun["steps"]) - 60.0
        self.record = TaskRecord(" ".join(self.request.split())[:300])
        if self.records is not None:
            keep(self.records, self.record)
        text = f"The request: {request.strip()}"
        text += f"\n\n{told}" if (told := self._counts()) else ""
        return await self._go([{"role": "user", "parts": [{"text": text}]}])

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
        it joins this job, and the one outcome covers both. The step that runs now is let finish; no other step that
        changes something starts before the model has read these words (``_steps``). False when the job has ended (its
        end is on its way)."""
        text = " ".join(str(text or "").split())[:1200]
        if self.ended or not text:
            return False
        self._more.append(text)
        self._joined = True
        if isinstance(self._begun, dict):  # the session's request is this line from now on, and this job does it
            self._begun.setdefault("joined", []).append(text)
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
        resp = {"name": str(call.get("name") or FINISH), "response": {
            "ok": False, "error": "Not finished: while you worked the user asked for more (below). Do it, then finish."}}
        if call.get("id"):
            resp["id"] = call["id"]
        return {"functionResponse": resp}

    def _waits_for_more(self, name: str) -> bool:
        """A step planned before the user said more: one that makes or changes something waits until the model has read
        it (31 Dec 2026: "the information should be inside the pictures" came while the pictures were made, and the deck
        was then built as first planned). A step that only reads runs: it is right either way, and its result is needed."""
        return bool(self._more) and self.changes(name)

    def changes(self, name: str) -> bool:
        """Does this step make or change something? (One that is not known to only read counts.)"""
        return skill_changes(name) if name in self.skill_names else name not in ("rules", "look", "find", "check")

    def holds(self, name: str) -> bool:
        """``_waits_for_more``, asked again when it is this step's turn to run or to ask the user (``LiveTools``)."""
        return not self.ended and self._waits_for_more(name)

    def unread(self) -> list[str]:
        """What the user added and the model has not read."""
        return list(self._more)

    async def _taken_back(self, result: Any) -> bool:
        """The step stopped to ask the user, and they have said more for the job that is not in it: the question goes, and
        comes back with what will really be done. A yes to an email in English approved it while "the subject should be in
        Spanish" was still unread (review of 31 Dec 2026)."""
        if not self._more or self.withdraw is None or self.should_stop():
            return False
        try:
            gone = bool(await self.withdraw(result))
        except Exception:  # noqa: BLE001 - the question stays, and the note tells what was not read
            log.warning("job worker: a question could not be taken back", exc_info=True)
            return False
        if gone:
            log.info("job worker: a step's question waits: the user said more after it was planned")
        return gone

    @staticmethod
    def _held(call: dict) -> dict:
        resp: dict[str, Any] = {"name": str(call.get("name") or ""), "response": {"ok": False, "error": NOT_RUN_YET}}
        if call.get("id"):
            resp["id"] = call["id"]
        return {"functionResponse": resp}

    def _added(self, more: Sequence[str]) -> str:
        """What the user said while the job runs, for the model."""
        return ("While you work, the user also asked (do it as part of this job; finish only when this is done too): "
                + " / ".join(more) + "\nThis can change the request, not only add to it. A step that has not run yet runs the "
                "way they want it now. When a step that has run made something otherwise, change what it made or redo that "
                "step; never leave it as it is, and never make a second one beside it. Two of these lines may say the same "
                "thing: do it once. A remark that asks nothing of the job changes nothing. If something they added cannot "
                "be done, do the rest, then call finish with ok false and say plainly which part was not done.")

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
        self._last_end, self._look_s = None, 0.0
        hedged = int(getattr(self.model, "hedges", 0) or 0)
        try:
            early = await self._begin(contents, out, seen, worked, started)
            if early is not None:
                out.state, out.summary, out.asking, out.end = early.state, early.summary, early.asking, early.end
                return out
            while True:
                if self.should_stop():
                    out.state = "stopped"
                    return out
                if out.calls >= self.max_steps:
                    out.state, out.summary = "failed", "The job took too many steps and was stopped before the end."
                    await self._look_at_end(out)
                    return await self._make_missing(out, contents) or out
                more: list[str] = []
                if self._more:
                    more, self._more = self._more, []
                    self._no_second = False  # they may ask for one more of something
                    self.record.goal = (self.record.goal + " + " + " / ".join(more))[:400]
                    last = contents[-1] if contents and contents[-1].get("role") == "user" else None
                    part = {"text": self._added(more)}
                    part["text"] += f"\n{told}" if (told := self._counts()) else ""
                    if last is None:
                        contents.append({"role": "user", "parts": [part]})
                    else:
                        last["parts"] = list(last.get("parts") or []) + [part]
                asked_at = time.monotonic()
                if hasattr(self.model, "may_hedge"):
                    self.model.may_hedge = out.hedges < HEDGES_PER_JOB
                try:
                    content, usage = await self.model.next(self.system, self.tools, contents)
                except WorkerError:
                    out.model_s += time.monotonic() - asked_at
                    self._more = more + self._more  # no reply came, so nobody has read these
                    if not self._log:
                        raise  # nothing was done: the job failed, as before
                    # Steps of this job have run (the one the voice named runs before any reply): what they made is
                    # read back and told, not lost with the model.
                    log.warning("job worker: its model could not be reached after %d step(s); the job ends with what "
                                "they made", out.steps)
                    out.state = "failed"
                    out.summary = "Voxling's worker could not reach its model, so the job stopped before its end."
                    await self._look_at_end(out)
                    return out
                out.model_s += time.monotonic() - asked_at
                out.calls += 1
                take = getattr(self.model, "take_extra", None)
                usd = self._cost(usage) + (take() if callable(take) else 0.0)
                twins = int(getattr(self.model, "hedges", 0) or 0) - hedged - out.hedges
                # Sent a second time (``GeminiWorkerModel._answer``): the one that was let go is booked like the one
                # that answered, input and output. Google may bill less for a request that was cut off; never more.
                out.hedges += max(0, twins)
                for n in range(1 + max(0, twins)):
                    out.usage.input_tokens += usage.input_tokens
                    out.usage.output_tokens += usage.output_tokens
                    out.usage.cached_tokens += usage.cached_tokens
                    cost = usd if n == 0 else self._cost(usage)
                    out.usd += cost
                    if self.book is not None:
                        self.book(getattr(self.model, "model", MODEL), usage, cost)
                parts = [p for p in content.get("parts") or [] if isinstance(p, dict)]
                calls = [p["functionCall"] for p in parts if isinstance(p.get("functionCall"), dict)]
                asked = list(calls)  # in the order the model made them: their answers go back in that order
                # finish_if_ok speaks for the whole reply: it is read after every other call of it has run, wherever
                # the model put it (a step that followed it used to be dropped when the job ended there).
                calls = ([c for c in calls if str(c.get("name") or "") != FINISH_IF_OK]
                         + [c for c in calls if str(c.get("name") or "") == FINISH_IF_OK])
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
                ran: list[end_state.Step] = []  # the steps of this reply
                declared = False
                if self.foresee is not None and not self._more:
                    ahead = [(str(c.get("name") or ""), c.get("args")) for c in calls
                             if str(c.get("name") or "") in self.skill_names]
                    try:
                        await asyncio.to_thread(self.foresee, ahead)
                    except Exception as exc:  # noqa: BLE001 - without it each step asks for itself
                        log.warning("job worker: looking ahead at this reply's questions failed: %s", type(exc).__name__)
                for call in calls:
                    name = str(call.get("name") or "")
                    args = call.get("args") if isinstance(call.get("args"), dict) else {}
                    if name in (FINISH, FINISH_IF_OK) and self._more:  # the user asked for more while it finished: go on
                        responses.append(self._go_on(call))
                        continue
                    if self._waits_for_more(name):
                        log.info("job worker: a step waits: the user said more after it was planned")
                        responses.append(self._held(call))
                        continue
                    if name == FINISH_IF_OK:
                        # The model said these were the last steps: when each of them worked and none left a doubt,
                        # this is its finish, with the steps' own results for a summary. Else it is asked again.
                        why = _not_proven(ran)
                        if why:
                            log.info("job worker: finish_if_ok did not end the job (%d step(s) in the reply)", len(ran))
                            resp = {"name": FINISH_IF_OK, "response": {"ok": False, "error": (
                                f"Not ended: {why}. Look at the results in this message and go on: do what is left, "
                                "or check what is unsure, then call finish with a summary.")}}
                            if call.get("id"):
                                resp["id"] = call["id"]
                            responses.append({"functionResponse": resp})
                            continue
                        name, args, declared = FINISH, {"ok": True, "summary": self._results_summary()}, True
                    if name == FINISH:
                        ok = args.get("ok") is True
                        if not ok and await self._heard_more():  # what was missing, they have just said
                            responses.append(self._go_on(call))
                            continue
                        summary = str(args.get("summary") or "")[:800]
                        if not declared:  # its own words, maybe written with the step that saved: the true place
                            elsewhere: list[tuple[str, str]] = []
                            for st in self._log:
                                save_place.note_place(elsewhere, st.out)
                            summary = str(save_place.true_place(summary, elsewhere))
                        ended = JobOutcome("done" if ok else "failed", summary)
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
                            resp = {"name": str(call.get("name") or FINISH), "response": {"ok": False, "error": (
                                f"Not finished. Voxling looked at what is there: {'; '.join(ended.end.there)[:500]}. "
                                f"Still missing: {'; '.join(left)[:500]}. Try once more to make only what is missing, "
                                "then finish. If it can't be made, call finish with ok false and say why.")}}
                            if call.get("id"):
                                resp["id"] = call["id"]
                            responses.append({"functionResponse": resp})
                            ended = None
                            continue
                        ended.record = self.record
                        proven = ended.outcome == "verified"
                        covers = ""
                        if declared and proven:
                            covers = await self._cover_word(ended)
                            if covers == "no":
                                # "... and tell me how many PDFs I have": the answer is not among the things, and is not
                                # missing either. Only what is not there with that said is a no.
                                covers = "no" if await self._cover_word(ended, in_words=True) == "no" else ""
                        elif ok and proven and (self._joined or self._refuted):
                            covers = await self._cover_word(ended, in_words=True)
                        if self._more:  # the user asked for more while that was asked: go on
                            responses.append(self._go_on(call))
                            ended = None
                            continue
                        if self.should_stop():
                            out.state = "stopped"
                            return out
                        if covers == "no" and not self._tried_again and out.calls < self.max_steps - 1:
                            self._tried_again = self._no_second = True
                            self._cover = None  # the look after it is a look of its own
                            log.info("job worker: what is there is clearly not all of the request; one more try")
                            responses.append(self._not_that(call, ended))
                            ended = None
                            continue
                        if self._doubted(ended, proven, covers):
                            log.info("job worker: what is there is still not clearly the request; it ends as not sure")
                            ended.state, ended.doubt, ended.end.doubted = "unconfirmed", self._words(), True
                            break
                        if declared:
                            if covers != "yes":
                                # The model has not seen these results yet, and Voxling's look at them leaves a doubt
                                # (or the decision model does not say that they are all the request asks for): it
                                # reads them and decides, as in any job.
                                log.info("job worker: finish_if_ok did not end the job (the look at the end: %s)",
                                         ended.outcome if not proven else "not clearly all of the request")
                                resp = {"name": FINISH_IF_OK, "response": {"ok": False, "error": (
                                    "Not ended: Voxling looked at what is there and could not confirm all of it. Look at "
                                    "the results in this message, check or redo what is unsure, then call finish with a "
                                    "summary.")}}
                                if call.get("id"):
                                    resp["id"] = call["id"]
                                responses.append({"functionResponse": resp})
                                ended = None
                                continue
                            out.quick = "+".join(x for x in (out.quick, "declared") if x)
                        break
                    if self.should_stop():
                        out.state = "stopped"
                        return out
                    if kind := self._second(name, args):
                        log.info("job worker: the one more try would make a second %s; not run", kind)
                        resp = {"name": name, "response": {"ok": False, "error": (
                            "Not run: this request has its " + ("email draft" if kind == "mail" else "calendar event") + " already, and the "
                            "user asked for one. Change that one ("
                            + ("web.mail_draft or office.outlook_draft, with edit true" if kind == "mail" else "office.calendar_event with action change")
                            + "), or call finish with ok false and say what it does not meet.")}}
                        if call.get("id"):
                            resp["id"] = call["id"]
                        responses.append({"functionResponse": resp})
                        continue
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
                        out.first_s = time.monotonic() - started if out.first_s is None else out.first_s
                        result = await self.step("skill", {"name": name, "args": args})
                        self._last_end = time.monotonic()
                    else:
                        if name == SCREEN and self.brain:
                            self.progress(" ".join(("Work on the screen: " + str(args.get("text") or "")).split())[:120])
                        elif not self.brain:
                            self.progress(_label(name, args))
                        out.first_s = time.monotonic() - started if out.first_s is None else out.first_s
                        result = await self.step(name, args)
                        self._last_end = time.monotonic()
                    asks = isinstance(result, dict) and isinstance(result.get("needs_confirmation"), dict)
                    if _was_held(result) or asks and await self._taken_back(result):  # it did not run: no step of this job
                        seen[key] -= 1
                        responses.append(self._held(call))
                        continue
                    out.steps += 1
                    self._record(name, args, result)
                    ran.append(self._log[-1])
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
                        self.paused = contents + [{"role": "user", "parts": _in_order(asked, responses)}]
                        break
                if ended is not None and ended.state == "asking" and not _only_they_can(ended.asking) and await self._heard_more():
                    contents, self.paused, self.record.question = self.paused or contents, None, ""
                    continue  # they answered already: nothing is asked
                if ended is not None:
                    out.state, out.summary, out.asking, out.end = ended.state, ended.summary, ended.asking, ended.end
                    out.doubt = ended.doubt
                    return out
                contents.append({"role": "user", "parts": _in_order(asked, responses)})
        finally:
            out.seconds = time.monotonic() - started
            out.tail_s = None if self._last_end is None else time.monotonic() - self._last_end
            out.look_s = self._look_s
            out.record = self.record
            out.unread = self.unread()
            self.record.outcome = out.outcome
            if out.state in ("done", "failed", "unconfirmed") and (out.summary or "").strip():
                self.record.summary = " ".join(out.summary.split())[:400]

    async def _begin(self, contents: list[dict], out: JobOutcome, seen: dict, worked: set, started: float) -> JobOutcome | None:
        """Before the model's first reply. The step the voice named runs at once (24 Dec 2026: every job waited
        2.3-3.8 s for the model to name a first step that the request had already named). The job ends there only when
        all of this holds: the skill read back what it made (its own word: ``evidence.skill_verdict``); Voxling's look
        at the end calls it verified with something there and nothing missing (that look reads again only what no
        step confirmed, and counts documents, sheets and charts); the decision model said, beside the step, that the
        step is the whole request; and it said, after the step, that everything the request asks for is among what was
        read back (``_covered``). Nothing was added and nobody stopped it meanwhile. Otherwise what is on the screen is
        read, after that step and not before it, and None is returned: the model goes on from here, as in any job."""
        first, self._first = self._first, None
        background, self._background = self._background, ""
        if first is not None and not self.should_stop():
            ended = await self._named_step(first, contents, out, seen, worked, started)
            if ended is not None:
                if ended.state == "asking":
                    self._background = background  # the job goes on with their answer: the screen is read then
                return ended
        try:
            text = str((await background()) if callable(background) else background or "").strip()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the job starts without it
            log.warning("job worker: reading what is in front failed", exc_info=True)
            text = ""
        if text and contents and contents[0].get("role") == "user" and contents[0].get("parts"):
            head = contents[0]["parts"][0]
            head["text"] = f"{text}\n\n{head.get('text') or ''}"
        return None

    async def _named_step(self, first: tuple[str, dict], contents: list[dict], out: JobOutcome, seen: dict, worked: set,
                          started: float) -> JobOutcome | None:
        name, args = first
        out.quick = "named"
        self.progress(self._said(name, args) or _label("skill", {"name": name}))
        out.first_s = time.monotonic() - started
        # Asked now, beside the step, so that its answer is there when the step ends.
        whole = asyncio.ensure_future(self._is_whole(name, args)) if self.whole is not None else None
        try:
            return await self._named_run(name, args, whole, contents, out, seen, worked)
        finally:
            if whole is not None:
                if not whole.done():
                    whole.cancel()
                whole.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def _named_run(self, name: str, args: dict, whole: "asyncio.Future[bool] | None", contents: list[dict],
                         out: JobOutcome, seen: dict, worked: set) -> JobOutcome | None:
        result = await self.step("skill", {"name": name, "args": args})
        self._last_end = time.monotonic()
        asks = isinstance(result, dict) and isinstance(result.get("needs_confirmation"), dict)
        if _was_held(result) or asks and await self._taken_back(result):
            out.quick = ""
            return None  # the user said more first: the model reads that, and plans
        out.steps += 1
        self._record(name, args, result)
        step = self._log[-1]
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
        seen[key] = 1
        if step.verdict is True:
            worked.add(key)
            seen[key] = REPEATS  # it worked and read itself back: the same call again is answered, not run
        res = result if isinstance(result, dict) else {}
        if isinstance(res.get("needs_confirmation"), dict):
            return JobOutcome("waiting", "", asking=result)
        note = ("Voxling has already run one step for this request, the one the voice assistant named: "
                f"{name} with {json.dumps(args, ensure_ascii=False, default=str)[:1500]}. Its result: "
                f"{json.dumps(_clip(result), ensure_ascii=False, default=str)}\nNever run that step again when it "
                "worked. If the request needs more, do the rest; if the step failed or does not fit the request, do "
                "what the request needs. Then finish.")
        head = contents[0]
        head["parts"] = list(head.get("parts") or []) + [{"text": note}]
        if res.get("status") == "asking":
            if not _only_they_can(result) and await self._heard_more():
                self.record.question = ""
                return None  # they answered already: nothing is asked, and the model goes on with it
            self.paused = contents
            return JobOutcome("asking", _question(result), asking=result)
        if not (step.ok and step.verdict is True) or self._more or self.should_stop():
            return None
        done = JobOutcome("done", self._results_summary())
        done.record = self.record
        await self._look_at_end(done)
        if (done.end is None or done.outcome != "verified" or not done.end.there or done.end.missing
                or whole is None or not await whole or await self._cover_word(done) != "yes"):
            log.info("job worker: the step the voice named was not the whole job; the model goes on")
            return None
        if self._more or self.should_stop():
            # 24 Dec 2026 review: "...and email it to Sam" joined the job while its end was read back and asked about;
            # the job ended "done" and those words were dropped. Looked at again after everything that waits.
            log.info("job worker: more was asked (or it was stopped) while the named step's end was checked; no end here")
            return None
        return done

    async def _is_whole(self, name: str, args: dict) -> bool:
        """Is this one step, once it has worked, all the request asks for? ``COVER_S`` at most; no answer is a no."""
        if self.whole is None:
            return False
        begun = self._begun if isinstance(self._begun, dict) else {}
        said = self._said(name, args)
        step = f"{said} ({name} with {json.dumps(args, ensure_ascii=False, default=str)[:900]})" if said else (
            f"{name} with {json.dumps(args, ensure_ascii=False, default=str)[:900]}")
        try:
            return bool(await asyncio.wait_for(self.whole(str(begun.get("request") or ""), self.request, step), COVER_S))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - no answer in time, or no decision model: the worker's model decides
            return False

    async def _covered(self, out: JobOutcome) -> bool:
        """A job is about to end with no reply of its model after its last step. Is everything the request asks for among
        what Voxling read back at the end (``out.end``)? Asked of the decision model after the steps' results are in;
        only a clear yes counts, within ``COVER_S``. No end state, nobody to ask or no answer: no."""
        if self.covers is None or out.end is None:
            return False
        try:
            return bool(await asyncio.wait_for(self.covers(self._begun, self.request, out.end), COVER_S))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - no answer in time: the worker's model reads the results and decides
            return False

    async def _cover_word(self, out: JobOutcome, *, in_words: bool = False) -> str:
        """``_covered`` as "yes", "no" (what is there clearly does not cover the request) or "" (not clear, or nobody to
        say). Asked once for the same steps and words. ``in_words``: the worker's model ends the job and tells the
        user something itself, so an answer that was asked for is not missing among the things."""
        key = (len(self._log), self._words(), in_words)
        if self._cover is not None and self._cover[0] == key and self._cover[1]:
            return self._cover[1]
        if out.end is None or in_words and not out.end.there:
            return ""  # it only read: there is nothing to compare, the answer is in its words
        out.end.in_words, out.end.cover = in_words, ""
        said = "yes" if await self._covered(out) else "no" if out.end.cover == "no" else ""
        self._cover, self._refuted = (key, said), self._refuted or said == "no"
        return said

    def _words(self) -> str:
        """The request in the user's words, with all they added; the job's text when they are not known."""
        begun = self._begun if isinstance(self._begun, dict) else {}
        return str(begun.get("request") or "") or self.request

    def _doubted(self, ended: JobOutcome, proven: bool, covers: str) -> bool:
        """The comparison said clearly no, the job had its one more try, and it says clearly no again. On 31 Dec 2026 a news
        clip about a person was open where their latest interview was asked for (0.15), the worker called finish with no
        further step, and the job ended verified. A second look that is unsure, or that nobody answered, changes nothing:
        the job ends as it does for any unsure look. An end that has something missing, or a change nobody could confirm,
        says so itself."""
        if ended.state == "done":
            return proven and covers == "no"
        end = ended.end  # its own "it did not work": something is there, and what is wrong with it is what it says
        return (self._tried_again and ended.state == "failed" and end is not None and end.cover == "no" and bool(end.there)
                and end.complete)

    def _second(self, name: str, args: dict) -> str:
        """The one more try is about to make a second email draft or calendar event for a request that asks for one: "mail" or
        "event", else "". The same draft with another subject is another call, so ``REPEATS`` does not see it."""
        kind = _makes(name, args) if self._no_second else ""
        if not kind:
            return ""
        begun = self._begun.get("steps") if isinstance(self._begun, dict) else None
        steps = [*(begun or []), *self._log]
        made = [st for st in steps if st.ok and _makes(st.name, st.args) == kind and "needs_confirmation" not in st.out
                and st.out.get("status") in (None, "done")]
        gone = sum(1 for st in steps if st.ok and kind == "event" and st.args.get("action") == "delete")
        if len(made) <= gone:
            return ""
        words = counted.fold(f"{self._words()} {self.request}")
        many = bool(_MANY[kind].search(words)) or int((counted.items_asked(words) or {}).get("emails", 0) if kind == "mail" else 0) > len(made)
        return "" if many and all(self._for_whom(st.args, kind) != self._for_whom(args, kind) for st in made) else kind

    @staticmethod
    def _for_whom(args: dict, kind: str) -> str:
        """Two drafts of one request differ in who they are to, two events in their name or their time."""
        keys = ("to",) if kind == "mail" else ("title", "when", "start", "date", "time")
        return json.dumps([args.get(k) for k in keys], ensure_ascii=False, default=str).casefold()

    def _not_that(self, call: dict, ended: JobOutcome) -> dict:
        resp: dict[str, Any] = {"name": str(call.get("name") or FINISH), "response": {"ok": False, "error": (
            "Not finished. Voxling compared what is there with the request, and it is not what the user asked for, or not all "
            f"of it. There now: {'; '.join(ended.end.there)[:500]}. The request, in their words: \"{_ends(self._words(), 700)}\". "
            "Saying that it is done does not settle this. Try once more: do what brings it closer to their words (the part "
            "that is missing, or another result that fits better), then finish. Change what is there; never make a second one beside "
            "it (a second email draft, calendar event, document or presentation). If there is nothing better, call finish "
            "with ok false and a summary that says what is there now and which part of the request it may not meet.")}}
        if call.get("id"):
            resp["id"] = call["id"]
        return {"functionResponse": resp}

    def _results_summary(self) -> str:
        """What the steps themselves say they did, newest last: the summary of a job that ends with no reply of the
        model after its last step. Each line is a skill's own summary of a call that worked."""
        lines: list[str] = []
        for st in self._log:
            if st.ok and (st.skill or st.name == SCREEN):
                text = " ".join(str(st.out.get("summary") or st.out.get("result") or "").split())[:240]
                if text and text not in lines:
                    lines.append(text)
        return " ".join(lines[-4:])[:800]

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
            asks = isinstance(result, dict) and isinstance(result.get("needs_confirmation"), dict)
            if _was_held(result) or asks and await self._taken_back(result):
                return None  # the user said more first: the job goes on with that
            self._record(name, args, result)
            result = result if isinstance(result, dict) else {}
            if isinstance(result.get("needs_confirmation"), dict):
                return JobOutcome("waiting", "", asking=result)
            if result.get("status") == "asking":  # "Where should I save them?": the job goes on from here with the answer
                asked = _question(result)
                parts = list(responses)
                if call is not None:
                    parts.append({"functionResponse": {"name": str(call.get("name") or FINISH), "response": {"ok": False, "error": (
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
        began = time.monotonic()
        try:
            if callable(look):
                end = await look(self._begun, self.request, list(self._log), said_done=out.state == "done")
            else:
                end = await end_state.look(self._log, request=self.request)
        except Exception as exc:  # noqa: BLE001 - the steps' own results stand, as they did before there was a look
            log.warning("job worker: the look at the end failed: %s", type(exc).__name__)
            return
        finally:
            self._look_s += time.monotonic() - began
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


def _in_order(calls: Sequence[dict], responses: Sequence[dict]) -> list[dict]:
    """The answers to one reply's calls in the order the model made the calls (they are run in another order when
    finish_if_ok was not the last of them). An answer that matches no call keeps its place at the end."""
    left = list(responses)
    out: list[dict] = []
    for c in calls:
        name, cid = str(c.get("name") or ""), c.get("id")
        for r in left:
            fr = r.get("functionResponse") if isinstance(r, dict) else None
            if isinstance(fr, dict) and fr.get("name") == name and (not cid or fr.get("id") == cid):
                left.remove(r)
                out.append(r)
                break
    return out + left


def _not_proven(ran: Sequence[end_state.Step]) -> str:
    """Why the steps of one reply do not end the job by themselves ("" when they do): each worked, none left a
    change that nothing read back, and at least one of them made or changed something and read it back (steps that
    only read leave an answer to be put into words, which is the model's to do)."""
    if not ran:
        return "finish_if_ok came without a step in the same reply"
    for st in ran:
        if not st.ok or st.out.get("status") not in (None, "done") or "needs_confirmation" in st.out:
            return f"{st.name} did not work"
        if st.verdict is False:
            return f"nothing confirmed what {st.name} changed"
    if not any(st.verdict is True for st in ran):
        return "these steps only read, so the answer is yours to give"
    return ""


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


def _ends(text: str, limit: int) -> str:
    """A long request with its middle left out: what was added to it stands at its end."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = limit * 3 // 5
    return f"{text[:head].rstrip()} ... {text[head + 5 - limit:].lstrip()}"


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
    """``_job_note``, and what the user added that the job ended without reading."""
    note = _job_note(out)
    if not out.unread or out.state == "stopped":
        return note
    more = _ends(" / ".join(out.unread), 500).replace('"', "'")
    said = f' While the job ran the user also said: "{more}". The job ended before it could read that: nothing of it was done'
    if out.state == "waiting":
        return note + (f"{said}, and the step that waits does not have it. Tell them so with the question. If they want it that "
                       "way, that is a no to this step (confirm with approved false), and task with all of it.")
    if out.state == "asking":
        return note + f"{said} yet. It is kept, and is done once the job goes on with their answer."
    return note + (f"{said}. Tell the user so, in their words; never say or suggest that it was done. If it can still be done, offer "
                   "to do it now.")


def _job_note(out: JobOutcome) -> str:
    """The [Voxling] note the live model gets when a job ends (it speaks the outcome from it). It starts with the
    outcome worked out from what is there at the end (``JobOutcome.outcome``) and carries Voxling's record of what the
    job made, so a follow-up knows the files (``task_record``). What is there and what is missing are Voxling's own
    readings; a step that was refused or repeated on the way is never given as a reason."""
    summary = " ".join((out.summary or "").split())
    rec = out.record.brief(600) if out.record is not None and not out.record.empty else ""
    made = f" Record: {rec}" if rec and out.state in ("done", "unconfirmed", "failed") else ""
    there = "; ".join(out.record.there)[:700] if out.record is not None else ""
    outcome = out.outcome
    if out.plan and outcome in ("failed", "incomplete", "not_verified"):
        # Not "could not be saved" and not "could not be checked": those are what came of it (27 Dec 2026).
        gone = "; ".join(out.record.missing) if out.record is not None else ""
        said = f" The worker says: {summary}" if out.state == "done" and summary else ""
        return (f"[Voxling] Outcome {outcome}. The user's Voxling plan stopped this job: {out.plan}"
                f"{f' Made and read back: {there}.' if there else ''}{f' Not done: {gone}.' if gone else ''}{said}{made} "
                "Tell the user this reason first, as it is said here, and then in a few words what was made and what is "
                "missing, when that is known. Give no other reason: nothing is wrong with their PC, a file or a page. "
                "Do not start it again, and never say all of it is done.")
    if out.doubt:
        # Never the worker's "found it": told that, the voice said it had opened the latest interview (31 Dec 2026).
        said = f" The worker's own words, which do not settle it: {summary}" if summary else ""
        asked = _ends(out.doubt, 400).replace('"', "'")
        return (f"[Voxling] Outcome not_verified. The job ended, but what is there does not clearly match what the user asked "
                f"for. They asked: \"{asked}\". There now, read back: {there}.{said}{made} Tell the user in one sentence what "
                "is there and which part of their request it may not meet, for example: \"The newest video I found about her "
                "is open, but it may not be an interview.\" Never say it is done, or that it is what they asked for. Do "
                "not start it again unless they ask.")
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
        if ask.get("guests"):
            # A guest card: the yes covers every guest on it, so the question goes to the voice whole, with what it
            # is to say of the guests (``tools.guests_ask``). Never the first 200 characters of it. And no "after a yes
            # call confirm": only the card's own Yes button approves it (fourth review, 25 Dec 2026).
            why = " ".join(str(ask.get("why") or "").split())
            return ("[Voxling] Outcome waiting. The job stopped before a step that needs the user's yes: "
                    f"{str(ask.get('what') or 'a step')[:4000].rstrip('.')}. {why + ' ' if why else ''}"
                    f"{ask.get('ask') or ''} The step runs by itself once they press Yes on the card: call confirm "
                    f"(id {ask.get('id', '')!s}) only with approved false, when they say no. The steps before it are "
                    "done; once it has run, do what is left of the request.")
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
