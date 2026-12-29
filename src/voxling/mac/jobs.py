"""Which typed or spoken words are a Mac request, and jobs of several steps.

Every step is one of the commands a person can type, matched here in code. That also holds for a plan the
planning model writes: a step that does not match is refused, and each one still waits for the user's yes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from types import SimpleNamespace
from typing import Callable
from urllib.parse import urlsplit

from ..brain.live.job_worker import JobWorker, GeminiWorkerModel, WorkerError
from ..brain.providers import close_shared_clients, info
from ..brain.providers.openai_provider import OpenAIProvider
from ..core import service, spending
from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt, fmt_n, join
from ..core.types import ChatMessage, ProviderError
from ..ui.first_run import GOOGLE_KEY_HINT, KEY_HELP
from .actions import MacAction, MacActionError, is_open, match_action, one_line, perform_action
from .apps import InstalledApp, match_app, open_installed
from .browser import BrowserError, BrowserRequest, BrowserResult, match_browser_request, open_browser_tabs
from .calendar_event import EventPlan, EventQuestion, match_event, perform_event
from .mail import MailDraft, match_mail, perform_mail
from .plan import VOXLING, told, vendor
from .stories import Stories, match_links
from .summaries import Summaries, match_summaries

MAX_STEPS = 8
MAX_TABS = 20
MAX_REQUEST = 2000
PLAN_S = 65.0
_SEPARATOR = re.compile(r"\s*(?:[;；\n]|[,،]?\s+(?:and then|then|ثم|بعدها|ensuite|puis|después|luego|daarna|dan)\s+|"
                        r"\s+(?:and|et|y|en)\s+(?=open |new |ouvre |abre |nouveau |nuevo |nieuw )|"
                        r"\s+و(?=افتح|أفتح))\s*", re.I)

Step = MacAction | InstalledApp | BrowserRequest | EventPlan | MailDraft


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]

    @property
    def title(self) -> str:
        return fmt_n("Review {n} step", "Review {n} steps", len(self.steps))

    @property
    def details(self) -> list[str]:
        """One entry for each step, with every address it opens."""
        lines = []
        for step in self.steps:
            targets = ([t for t in step.targets if t] if isinstance(step, BrowserRequest)
                       else step.details if isinstance(step, MailDraft) else [])
            lines.append("\n    ".join([str(step.title), *targets]))
        return lines


Request = Step | Stories | Summaries | Plan


@dataclass(frozen=True)
class StepResult:
    text: str
    ok: bool  # it ran: the job may go on
    verified: bool  # its result was looked at, not only asked for
    tabs: BrowserResult | None = None


def match_step(text: str, said: str = "") -> Step | None:
    """One command that can stand in a job. Raises the message for one that is nearly right. ``said``: the user's own
    words, when a planning model wrote ``text``: people, subjects and texts must stand in them."""
    step = match_action(text) or match_event(text, said) or match_mail(text, said)
    if step is not None:
        return step
    try:
        step = match_browser_request(text)
    except BrowserError as exc:
        raise MacActionError(str(exc)) from None
    if step is None:
        return match_app(text)
    return None if step.is_resume else step


def match_local(text: str, *, can_resume: bool = False) -> Request | None:
    """The Mac request in ``text``, or None: then it is a question for the assistant."""
    if len(text.split("\n")) > 1:  # one command on each line; else the line breaks only came along with a pasted sentence
        try:
            chain = local_plan(text)
        except MacActionError:
            chain = None
        if chain is not None:
            return chain
    text = one_line(text)
    found = match_action(text) or match_event(text) or match_mail(text) or match_summaries(text) or match_links(text)
    if found is not None:
        return found
    try:
        browser = match_browser_request(text)
    except BrowserError:
        plan = local_plan(text)
        if plan is None:
            raise
        return plan
    if browser is None:
        return match_app(text) or local_plan(text)
    if browser.is_resume and not can_resume and text.strip().casefold().rstrip(".!?") == "continue":
        return None  # with no tabs waiting, "continue" is only a word
    return browser


def local_plan(text: str) -> Plan | None:
    """A chain of typed commands ("open Notes then open Safari"). Never only its first part."""
    parts = [part.strip(" ,،") for part in _SEPARATOR.split(text.strip(), maxsplit=MAX_STEPS)]
    if len(parts) < 2 or (match_action(parts[0]) is None and not parts[0].lower().startswith("open ")):
        return None
    if len(parts) > MAX_STEPS:
        raise MacActionError(fmt("Choose up to {n} steps.", n=MAX_STEPS))
    steps = [match_step(part) for part in parts]
    if any(step is None for step in steps):
        raise MacActionError(N_("Voxling did not recognize every step, so nothing ran. Try separate commands, or "
                                "Plan a job."))
    return _plan(steps)


def _plan(steps: list[Step]) -> Plan:
    if sum(len(step.targets) for step in steps if isinstance(step, BrowserRequest)) > MAX_TABS:
        raise MacActionError(fmt("Choose up to {n} tabs in one job.", n=MAX_TABS))
    return Plan(tuple(steps))


def run_step(step: Step) -> StepResult:
    """Run one approved step. The words come from what macOS and the app answered, never from a model."""
    try:
        if isinstance(step, BrowserRequest):
            result = open_browser_tabs(step)
            return StepResult(result.summary, result.verified, result.verified, result)
        if isinstance(step, EventPlan):
            return StepResult(perform_event(step), True, False)  # a draft: the user still has to save it
        if isinstance(step, MailDraft):
            return StepResult(perform_mail(step), True, False)  # a draft: the user still has to send it
        text = open_installed(step) if isinstance(step, InstalledApp) else perform_action(step)
        if step.uses_automation:
            return StepResult(text, True, True)  # the app itself answered that it made it
        if is_open(step):
            return StepResult(fmt("{name} is open.", name=step.value), True, True)
        return StepResult(join(text, N_("Voxling could not check that it opened.")), True, False)
    except (MacActionError, BrowserError) as exc:
        return StepResult(str(exc), False, False)
    except Exception:
        return StepResult(N_("Voxling could not tell whether this step worked. Check the app."), False, False)


# --------------------------------------------------------------------------- a plan from the planning model

_APPS = ("Calculator, Notes, Finder, Downloads, Documents, Safari, Mail, Calendar, Reminders, Outlook, Pages, Numbers, "
         "Keynote, Word, Excel, PowerPoint")
_RULE = f"""\
You prepare a plan for Voxling on a Mac. Nothing runs from your answer: the user approves each step.
Call propose with ALL steps of the request in order, then call finish with ok true. Every step is one command in one \
of these forms, in English:
- open X, where X is one of: {_APPS}; or another app the user named, by its own name in the Applications folder
- new X, where X is one of: Word document, Excel workbook, PowerPoint presentation, Pages document, Numbers \
spreadsheet, Keynote presentation, note (each is created empty)
- open N new tabs in Safari
- open https://... (addresses copied exactly from the request, several separated by spaces)
- schedule an event WHEN in CALENDAR called "TITLE", where WHEN is the user's own words for the day and time, copied \
in their language and never worked out by you, and CALENDAR is one of: Apple Calendar, Google Calendar, Outlook.com, \
Outlook on the web, Teams (Apple Calendar when the user named none). When the user named guests, add \
and invite NAMES at the end, with the names or addresses copied from the request
- email NAMES about "SUBJECT" saying "TEXT" in APP, where NAMES, SUBJECT and TEXT are copied word for word from the \
request and APP is one of: Gmail, Outlook on the web, mail app (mail app when the user named none). It opens a draft \
that the user sends. Leave out about or saying when the user gave no subject or text. Never write the text yourself
If any part of the request cannot be written in these forms (writing or changing content, or reading it, for \
example), do not leave it out silently: call finish with ok false. Never add a step, an address, a title or a time \
the user did not give. If propose answers with an error, correct that step once."""


class _OpenAIPlan:
    """OpenAI's text model in the shape the shared worker calls: one answer, no second try."""

    def __init__(self, key: str) -> None:
        self.model = info("openai").default_model
        self.client = OpenAIProvider(self.model, key=key)

    async def next(self, system, tools, contents):
        messages = [ChatMessage("system", _RULE + '\nHere there are no tools: return ONLY JSON, {"steps": ["open Notes"]} '
                                'with the real steps, or {"steps": []} when it cannot be done.'),
                    ChatMessage("user", contents[0]["parts"][0]["text"])]
        raw = "".join([s async for s in self.client.stream(messages, max_tokens=900)])
        found = re.search(r"\{.*\}", raw, re.S)
        steps = json.loads(found[0]).get("steps") if found else None
        return {"parts": [
            {"functionCall": {"name": "propose", "args": {"steps": steps or []}}},
            {"functionCall": {"name": "finish", "args": {"ok": bool(steps)}}},
        ]}, self.client.last_usage

    async def aclose(self) -> None:
        await self.client.aclose()


def _checked(names: object, request: str) -> Plan:
    """The model's steps as a plan, or the reason why they are none."""
    if not isinstance(names, list) or not 1 <= len(names) <= MAX_STEPS or any(type(n) is not str for n in names):
        raise MacActionError(f"Give 1 to {MAX_STEPS} steps as text.")
    if len({n.strip().casefold() for n in names}) != len(names):
        raise MacActionError("The same step is there twice.")
    steps = []
    said = request.casefold()
    for name in names:
        try:
            step = match_step(name, request)
        except EventQuestion:
            raise
        except MacActionError as exc:
            raise MacActionError(f"{name!r}: {exc}") from None
        if step is None:
            raise MacActionError(f"{name!r} is not one of the forms.")
        if isinstance(step, BrowserRequest):
            for target in step.targets:
                if target and (urlsplit(target).hostname or "").removeprefix("www.") not in said:
                    raise MacActionError(f"The user did not give the address {target}.")
        steps.append(step)
    return _plan(steps)


async def prepare_plan(text: str, provider: str, key: str, limits, cancelled: Callable[[], bool], *,
                       make_model=None) -> Plan:
    """Ask the provider's planning model for the steps of ``text``. It gets the words and nothing else."""
    if provider not in ("gemini", "openai", VOXLING) or not key.strip():
        raise MacActionError(N_("Add an API key to plan a job."))
    if not text.strip() or len(text) > MAX_REQUEST:
        raise MacActionError(N_("Describe the job in a few sentences."))
    remember_secret(key)
    try:
        engine = vendor(provider, key)
    except ProviderError as exc:
        raise MacActionError(str(exc)) from None
    if scrub(text) != text:
        raise MacActionError(N_("Remove private keys or numbers before sending."))
    plans: list[Plan] = []
    questions: list[EventQuestion] = []

    async def step(kind, payload):
        args = payload.get("args")
        if kind != "skill" or payload.get("name") != "propose" or not isinstance(args, dict):
            return {"ok": False, "error": "Only propose and finish are available."}
        try:
            plan = _checked(args.get("steps"), text)
        except EventQuestion as exc:  # only the user can answer it
            questions.append(exc)
            return {"ok": False, "error": "The user must be asked. Call finish with ok false."}
        except MacActionError as exc:
            return {"ok": False, "error": str(exc)}
        plans[:] = [plan]
        return {"ok": True, "summary": "The plan waits for the user's review. Nothing ran. Call finish."}

    def book(model, usage, usd):
        spending.record("task", model, usd, tokens_in=usage.input_tokens, tokens_out=usage.output_tokens)

    schema = {"type": "object", "required": ["steps"],
              "properties": {"steps": {"type": "array", "items": {"type": "string"}}}}
    skill = SimpleNamespace(params=schema, summary="Give the whole ordered list of steps for the user's review.")
    gemini = engine == "gemini"
    model = make_model(key) if make_model else (
        GeminiWorkerModel(key, model=info(engine).default_model) if gemini else _OpenAIPlan(key))
    try:
        # A provider of ours books its own calls; the worker's model leaves that to its caller.
        worker = JobWorker(model, system=_RULE, tools=[], skills={"propose": skill}, step=step, max_steps=4,
                           should_stop=lambda: cancelled() or bool(questions) or spending.blocked(limits) is not None,
                           book=book if gemini else None)
        outcome = await _until_stopped(worker.run(text), cancelled)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        raise MacActionError(N_("Planning took too long. Nothing ran. Please try again.")) from None
    except (WorkerError, ProviderError) as exc:
        raise MacActionError(join(_refusal(exc, key, provider), N_("Nothing ran."))) from None
    except Exception:
        raise MacActionError(N_("Voxling could not prepare a plan. Nothing ran.")) from None
    finally:
        try:
            await model.aclose()
        finally:
            await close_shared_clients()
    if questions:
        raise questions[0]
    if outcome is None:
        raise MacActionError(N_("Stopped. Nothing ran."))
    if not plans or outcome.state != "done":
        raise MacActionError(N_("Voxling cannot do every part of this job on a Mac, so nothing ran. It can open apps, "
                                "folders and web addresses, create empty documents, and prepare calendar events and email drafts."))
    return plans[0]


def _refusal(exc: Exception, key: str, provider: str = "gemini") -> str:
    """Why the provider gave no plan. Google's answer comes as a number only (``GeminiWorkerModel``)."""
    if provider == VOXLING:  # the service said why, or it could not be reached
        return told(exc.__cause__ if isinstance(exc.__cause__, ProviderError) else service.plain(key, exc))
    text = scrub(str(exc)).replace(key.strip(), "[redacted]")
    if not isinstance(exc, WorkerError):
        return text
    status = re.search(r"\((\d{3})\)", text)
    if status is None:
        kind = "network"
    else:
        kind = {"429": "billing", "400": "key", "401": "key", "403": "key"}.get(status[1], "network")
    message, hint = KEY_HELP[kind]
    if kind == "network":
        hint = N_("Check your internet connection and try again.")
    elif kind == "key":
        hint = GOOGLE_KEY_HINT
    return join(fmt(message, service="Google"), hint)


async def _until_stopped(work, cancelled: Callable[[], bool]):
    """``work``'s result, or None as soon as the user presses Stop, also in the middle of a request."""
    task = asyncio.ensure_future(work)
    try:
        async with asyncio.timeout(PLAN_S):
            while not task.done():
                await asyncio.wait({task}, timeout=0.1)
                if cancelled():
                    return None
            return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
