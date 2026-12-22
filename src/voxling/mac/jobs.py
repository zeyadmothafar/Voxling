"""Mac job planning. Only reviewed, typed actions reach the native dispatcher."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from types import SimpleNamespace

from ..brain.live.job_worker import JobWorker, GeminiWorkerModel
from ..brain.providers import close_shared_clients, info
from ..brain.providers.openai_provider import OpenAIProvider
from ..core import spending
from ..core.redact import remember_secret, scrub
from ..core.types import ChatMessage
from .actions import MacAction, MacActionError, match_action, perform_action
from .browser import BrowserRequest, BrowserError, match_browser_request, open_browser_tabs

MAX_ACTIONS = 8
_SEPARATOR = re.compile(r"\s*(?:[;；\n]|[,،]?\s+(?:and then|then|ثم|بعدها|ensuite|puis|después|luego|daarna|dan)\s+|"
                        r"\s+(?:and|et|y|en)\s+(?=open |new |ouvre |abre |nouveau |nuevo |nieuw )|"
                        r"\s+و(?=افتح|أفتح))\s*", re.I)
_ACTIONS = {a.name: a for a in MacAction}
_RULE = ("Only prepare a Mac plan for review. Nothing executes until a user approves the plan. "
         "Use propose once with ALL ordered app actions, then finish. If any part cannot be represented "
         "by the supplied action names, call finish with ok false and no plan. No inferred extra steps, "
         "no repeated steps, no scripts or content. NEW_* creates an empty item only. "
         "Do not convert a request to write content or send anything into an empty document. "
         "The only permitted app actions are " + ", ".join(_ACTIONS) + ".")


@dataclass(frozen=True)
class Plan:
    actions: tuple[MacAction | BrowserRequest, ...]

    @property
    def title(self):
        return f"Review {len(self.actions)} Mac steps"

    @property
    def details(self):
        lines = []
        for i, action in enumerate(self.actions, 1):
            lines.append(f"{i}. {action.title}")
            if isinstance(action, BrowserRequest):
                lines.extend(f"    {t}" for t in action.targets if t)
        return "\n".join(lines)


def split_request(text):
    return [s.strip(" ,،") for s in _SEPARATOR.split(text.strip(), maxsplit=MAX_ACTIONS)]


def local_plan(text: str) -> Plan | None:
    """Recognize complete local chains. Never execute a supported prefix in isolation."""
    parts = split_request(text)
    if len(parts) < 2 or not match_action(parts[0]) and not parts[0].lower().startswith("open "):
        return None
    if len(parts) > MAX_ACTIONS:
        raise MacActionError(f"Choose up to {MAX_ACTIONS} actions.")
    steps = []
    tabs = 0
    for part in parts:
        action = match_action(part) or match_browser_request(part)
        if not action or isinstance(action, BrowserRequest) and action.is_resume:
            raise MacActionError("I could not match every step. Nothing ran. Try separate commands or Plan a job.")
        if isinstance(action, BrowserRequest):
            tabs += len(action.targets)
            if tabs > 20:
                raise MacActionError("Choose up to 20 tabs across this job.")
        steps.append(action)
    return Plan(tuple(steps))


def run_plan(plan, cancelled, progress):
    """Each line is from the local executor, never from a model's finish message."""
    receipts = []
    for i, action in enumerate(plan.actions, 1):
        if cancelled():
            break
        progress(f"{i}/{len(plan.actions)}  {action.title}")
        if cancelled():
            break
        try:
            if isinstance(action, BrowserRequest):
                result = open_browser_tabs(action)
                receipts.append(f"{i}. {result.summary}")
                if not result.verified:
                    break
            else:
                receipts.append(f"{i}. {perform_action(action)}")
        except (MacActionError, BrowserError) as exc:
            receipts.append(f"{i}. {exc}")
            break
        except Exception:
            receipts.append(f"{i}. Could not verify this step. Check the destination.")
            break
    left = len(plan.actions) - len(receipts)
    if left:
        receipts.append(f"{left} remaining step(s) were not started.")
    return "\n".join(receipts)


class _OpenAIPlan:
    """Translate the text provider's bounded list into the shared worker's tool format."""
    def __init__(self, key):
        self.model = info("openai").default_model
        self.client = OpenAIProvider(self.model, key=key)

    async def next(self, system, tools, contents):
        messages = [ChatMessage("system", _RULE + ' Return ONLY JSON {"actions":["NOTES","CALCULATOR"]} '
                                'using the actual requested list. Return {"actions":[]} if unsupported.'),
                    ChatMessage("user", contents[0]["parts"][0]["text"])]
        raw = "".join([s async for s in self.client.stream(messages, max_tokens=600)])
        actions = json.loads(raw).get("actions")
        return {"parts": [
            {"functionCall": {"name": "propose", "args": {"actions": actions}}},
            {"functionCall": {"name": "finish", "args": {"ok": True}}},
        ]}, self.client.last_usage

    async def aclose(self):
        await self.client.aclose()


async def prepare_plan(text, provider, key, limits, cancelled):
    if provider not in ("gemini", "openai") or not key.strip() or not text.strip() or len(text) > 2000:
        raise MacActionError("Choose a provider and give a short job description.")
    remember_secret(key)
    if scrub(text) != text:
        raise MacActionError("Remove private keys or numbers before sending.")
    proposed = []
    invalid = False

    async def step(kind, payload):
        nonlocal invalid
        args = payload.get("args")
        names = args.get("actions") if isinstance(args, dict) else None
        if (kind != "skill" or payload.get("name") != "propose" or proposed or not isinstance(names, list)
                or not 1 <= len(names) <= MAX_ACTIONS or any(type(n) is not str or n not in _ACTIONS for n in names)
                or len(set(names)) != len(names) or set(args) != {"actions"}):
            invalid = True
            return {"ok": False, "error": "Unsupported plan"}
        proposed.extend(_ACTIONS[n] for n in names)
        return {"ok": True, "summary": "Plan queued for review. No actions executed."}

    def book(model, usage, usd):
        spending.record("conversation", model, usd, tokens_in=usage.input_tokens, tokens_out=usage.output_tokens)

    def stopped():
        return cancelled() or spending.blocked(limits) is not None

    schema = {"type": "object", "required": ["actions"], "properties": {"actions": {
        "type": "array", "items": {"type": "string", "enum": list(_ACTIONS)}}}}
    skill = SimpleNamespace(params=schema, summary="Propose the entire ordered list of app actions for review.")
    model = (GeminiWorkerModel(key, model=info(provider).default_model)
             if provider == "gemini" else _OpenAIPlan(key))
    try:
        worker = JobWorker(model, system=_RULE, tools=[], skills={"propose": skill}, step=step,
                           max_steps=3, should_stop=stopped, book=book if provider == "gemini" else None)
        async with asyncio.timeout(65):
            outcome = await worker.run(text)
        if invalid or not proposed or cancelled() or outcome.state != "done":
            raise MacActionError("No complete supported plan. Check your limits or try simpler app actions.")
        return Plan(tuple(proposed))
    except MacActionError:
        raise
    except Exception:
        raise MacActionError("Could not prepare a safe plan. No actions ran.") from None
    finally:
        try:
            await model.aclose()
        finally:
            await close_shared_clients()
